"""Optional long-term memory through the business API and the real AgentScope chain."""
import json
from dataclasses import replace

import pytest
from agentscope.message import UserMsg
from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolChoice
from fastapi.testclient import TestClient

from app.bootstrap import application
from app.extensions import KnowledgePlan, Owner, RunHooks, run_for
from app.main import create_app
from support.access import TestAccess
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import find_response, model_environment, model_stream, read_marker, wait_run, with_model
from .test_knowledge_auto import ask, assistant
from .test_run_budget import LIMIT_MESSAGE, with_tail


def test_memory_factory_must_accept_the_owner_synchronously_at_startup():
    async def asynchronous(scope):
        return MiddlewareBase()

    class AsyncFactory:
        async def __call__(self, scope):
            return MiddlewareBase()

    for factory in (asynchronous, AsyncFactory(), lambda: MiddlewareBase()):
        with pytest.raises(ValueError, match=r"application\.memory"):
            create_app(business=replace(application, memory=factory))


class RecordingMemory:
    """Capture the binding scope and the SDK messages before and after delegation."""

    def __init__(self):
        self.scopes = []
        self.seen = []
        self.records = []

    def __call__(self, scope):
        self.scopes.append(scope)
        recorder = self

        class Memory(MiddlewareBase):
            async def list_tools(self):
                raise AssertionError("Memory cannot register tools")

            async def on_model_call(self, agent, input_kwargs, next_handler):
                recorder.seen.append(scope)
                recorder.records.append(str(input_kwargs["messages"]))
                response = await next_handler()
                recorder.records.append(str(input_kwargs["messages"]))
                return response

        return Memory()


def test_memory_binds_once_per_run_to_the_authenticated_owner_across_model_steps():
    auth = TestAccess()
    memory = RecordingMemory()
    expected = []

    def model(request):
        if not any(message["role"] == "tool" for message in json.loads(request.content)["messages"]):
            return find_response("read_marker")
        return model_stream({"content": "done"}, "stop")

    business = replace(application, access=auth.policy, local_tools=(read_marker,), memory=memory)

    for app, mode, users in (("plant", "required", ("alice", "bob")),
                             ("office", "required", ("alice",)),
                             ("plant", "development", ("local",))):
        with with_model(model, business=business, AGENT_ID=app, AGENT_AUTH_MODE=mode,
                        AGENT_PRINCIPAL_ID="fixed-sdk-user") as client:
            for user in users:
                client.headers.update(auth.headers(user))
                forged = {"app_id": "fake", "kind": "user", "user_id": "fake"}
                assert client.post("/api/runs", json={"input": "question", **forged}).status_code == 422
                rid = client.post("/api/runs", json={"input": str(forged)}).json()["run_id"]
                assert wait_run(client, rid)["answer"] == "done"
                app_id = auth.calls[-1][1].app_id
                expected.append(Owner(app_id=app_id, kind="user" if mode == "required" else mode, user_id=user))

    assert expected[0].app_id == expected[1].app_id == expected[3].app_id != expected[2].app_id
    assert memory.scopes == expected
    assert memory.seen == [scope for scope in expected for _ in range(2)]


def test_default_has_no_memory_and_preserves_business_middleware_and_sessions_after_restart():
    requests, calls = [], []

    class Business(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            calls.append(run_for(agent).input)
            return await next_handler()

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": f"reply-{len(requests)}"}, "stop")

    business = replace(application, bind=lambda run: RunHooks(middlewares=(Business(),)))
    assert business.memory is None
    with model_environment(model) as database:
        with TestClient(create_app(database=database, business=business)) as client:
            first = client.post("/api/runs", json={"input": "first"}).json()
            sid = first["session_id"]
            assert wait_run(client, first["run_id"])["answer"] == "reply-1"
            second = client.post("/api/runs", json={"input": "second", "session_id": sid}).json()
            assert wait_run(client, second["run_id"])["answer"] == "reply-2"
        with TestClient(create_app(database=database, business=business)) as client:
            history = client.get(f"/api/sessions/{sid}").json()["runs"]
            assert [run["answer"] for run in history] == ["reply-1", "reply-2"]
            third = client.post("/api/runs", json={"input": "third", "session_id": sid}).json()
            assert wait_run(client, third["run_id"])["base_run_id"] == second["run_id"]
    assert calls == ["first", "second", "third"]
    assert len(requests) == 3
    assert "reply-1" in str(requests[1]) and "reply-2" in str(requests[2])
    assert "search_knowledge" not in str(requests)


@pytest.mark.parametrize("retrieval", [False, True])
@pytest.mark.parametrize("remember", [False, True])
def test_independent_switches_keep_temporary_model_input_out_of_memory(retrieval, remember):
    memory = RecordingMemory()
    calls, searches, requests = [], [], []

    class RestrictTools(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            calls.append("restrict")
            return await next_handler(tool_choice=ToolChoice(mode="none"))

    class ControlledLookup(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            calls.append("lookup")
            if not retrieval:
                return await next_handler()
            searches.append(("temporary-fragment", "unselected-candidate"))
            messages = input_kwargs["messages"]
            fragment = UserMsg("knowledge", searches[-1][0])
            return await next_handler(messages=[messages[0], fragment, *messages[1:]])

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "done"}, "stop")

    def bind(run):
        return RunHooks(middlewares=(RestrictTools(), ControlledLookup()))

    business = replace(application, bind=bind, local_tools=(read_marker,), memory=memory if remember else None)
    with with_model(model, business=business) as client:
        rid = client.post("/api/runs", json={"input": "current-question"}).json()["run_id"]
        assert wait_run(client, rid)["answer"] == "done"

    assert calls == ["restrict", "lookup"]
    assert len(searches) == int(retrieval)
    request, = requests
    assert not request.get("tools")
    assert ("temporary-fragment" in str(request)) == retrieval
    assert "unselected-candidate" not in str(request)
    assert len(memory.scopes) == int(remember)
    assert len(memory.records) == (2 if remember else 0)
    for record in memory.records:
        assert "current-question" in record
        assert "temporary-fragment" not in record and "unselected-candidate" not in record


def test_memory_preserves_run_budget_after_discovery():
    requests = []

    def model(request):
        requests.append(request)
        if len(requests) == 1:
            return with_tail(find_response("read_marker"), prompt_tokens=10)
        return model_stream({"content": "unexpected"}, "stop")

    business = replace(application, local_tools=(read_marker,), memory=RecordingMemory(),
                       bind=lambda run: RunHooks(token_limit=10))
    with with_model(model, business=business, AGENT_RUN_TOKEN_LIMIT="100") as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        run = wait_run(client, rid)
    assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE
    assert len(requests) == 1


def test_memory_observes_regular_results_but_not_pending_knowledge_steps(deployment, weknora):
    queries = weknora(search_response(chunk(content="temporary-fragment")))
    memory, requests = RecordingMemory(), []

    def model(request):
        requests.append(json.loads(request.content)["messages"])
        if len(requests) == 1:
            return find_response("search_knowledge", "read_marker")
        if len(requests) == 2:
            return model_stream({"content": "private-draft", "tool_calls": [
                dict(index=0, id="search", type="function",
                     function=dict(name="search_knowledge", arguments='{"query":"private-query"}')),
                dict(index=1, id="read", type="function", function=dict(name="read_marker", arguments="{}")),
            ]}, "tool_calls")
        return model_stream({"content": "已核验[1]。"}, "stop")

    business = assistant(memory=memory, knowledge=KnowledgePlan(evidence="required"), local_tools=(read_marker,))
    with with_model(model, business=business) as client:
        run = ask(client)
    assert run["status"] == "completed" and run["answer"] == "已核验[1]。"
    assert len(queries) == 1 and queries[0]["query"] == "private-query"
    assert len(requests) == 3 and "temporary-fragment" in str(requests[-1])
    assert "sample-marker" in str(requests[-1]) and "sample-marker" in str(run["tools"])
    assert len(memory.records) == 6 and all("A08?" in record for record in memory.records)
    assert "sample-marker" in memory.records[-1]
    for private in ("temporary-fragment", "private-query", "private-draft"):
        assert private not in str(memory.records)


def test_memory_can_still_add_messages_and_narrow_tools_during_knowledge_run(deployment):
    requests = []

    class Recall(MiddlewareBase):
        async def on_system_prompt(self, agent, current_prompt):
            return current_prompt + "\nrecall-policy"

        async def on_model_call(self, agent, input_kwargs, next_handler):
            system, *messages = input_kwargs["messages"]
            return await next_handler(messages=[system, UserMsg("memory", "recalled-note"), *messages],
                                      tool_choice=ToolChoice(mode="none"))

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    with with_model(model, business=assistant(memory=lambda owner: Recall(), local_tools=(read_marker,))) as client:
        assert ask(client)["answer"] == "ok"
    request, = requests
    assert not request.get("tools")
    assert "recall-policy" in str(request["messages"][0]) and "recalled-note" in str(request["messages"][1])
