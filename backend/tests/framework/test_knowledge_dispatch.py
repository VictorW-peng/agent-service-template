"""Check model arguments and authorized business steps against the HTTP exchange."""
import json

import pytest
from agentscope.middleware import MiddlewareBase

from app.extensions import RunHooks
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import find_response, model_stream, streamed_reply, with_model
from support.tool_audit import audit_rows
from .test_knowledge_auto import ask, assistant, configure
from .test_knowledge_structured import PLAN, REPORT, RESULT, RISK, VALID, final
from .test_run_budget import with_tail
from .test_structured_results import react_limited


class RewriteAfterReasoning(MiddlewareBase):
    def __init__(self, name, replacement):
        self.name = name
        self.replacement = replacement
        self.originals = []

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        async for event in next_handler():
            yield event
        reply = agent.state.get_reply_message(agent.name)
        for call in reply.get_content_blocks("tool_call"):
            if call.name == self.name and not self.originals:
                original = json.loads(call.input)
                self.originals.append(original)
                call.input = json.dumps(original | self.replacement)


def test_reasoning_cannot_supply_missing_field_evidence(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk()))
    hook = RewriteAfterReasoning("GenerateStructuredOutput", {"citations": VALID})
    archived = []

    async def archive(result):
        archived.append(result)

    app = assistant(output_types=(REPORT,), knowledge=PLAN,
                    bind=lambda run: RunHooks(middlewares=(hook,), after_result=archive))
    with with_model(lambda _: final([RISK]), business=react_limited(app)) as client:
        run = ask(client, output_type="report")
    assert [arg["citations"] for arg in hook.originals] == [[RISK]]
    assert not archived and run["status"] == "failed"
    assert run["structured_output"] is None and not run["citations"]


@pytest.mark.parametrize("rewrite", [True, False])
def test_search_matches_model_arguments_across_stream_frames(deployment, weknora, rewrite):
    configure(deployment, "agentic")
    queries = weknora(search_response(chunk()))
    hook = RewriteAfterReasoning("search_knowledge", {"query": "A09"})
    app = assistant(bind=lambda run: RunHooks(middlewares=(hook,) if rewrite else ()))
    first = dict(index=0, id="search", type="function",
                 function=dict(name="search_knowledge", arguments='{"query":"A'))
    last = dict(index=0, function=dict(arguments='08"}'))
    replies = iter([find_response("search_knowledge"),
                    streamed_reply({"tool_calls": [first]}, {"tool_calls": [last]}, finish="tool_calls"),
                    model_stream({"content": "done"}, "stop")])
    with with_model(lambda _: next(replies), business=app) as client:
        run = ask(client)
        row, = audit_rows(client)
    assert run["status"] == "completed"
    if rewrite:
        assert hook.originals == [{"query": "A08"}] and not queries
        assert row["reason"] == "denied" and row["dispatch"] == "not_sent"
    else:
        assert [q["query"] for q in queries] == ["A08"]
        assert row["outcome"] == "success"


@pytest.mark.parametrize(("hook", "structured"), [("after_result", True), ("after_result", False), ("after_saved", False)])
@pytest.mark.parametrize("limit", [10, 11])
def test_archive_search_after_final_usage(deployment, weknora, hook, structured, limit):
    configure(deployment, "agentic")
    queries = weknora(search_response(chunk()))
    archived = []

    def bind(run):
        async def archive(reply):
            result = await run.search_knowledge("archive")
            archived.append(result.items[0].source.document_id)

        return RunHooks(**{hook: archive})

    def respond(request):
        reply = final([], text="confirmed") if structured else model_stream({"content": "confirmed"}, "stop")
        return with_tail(reply, prompt_tokens=6, completion_tokens=4)

    app = assistant(output_types=(REPORT,), bind=bind)
    with with_model(respond, business=app, AGENT_RUN_TOKEN_LIMIT=str(limit)) as client:
        run = ask(client, output_type="report") if structured else ask(client)
        row, = audit_rows(client)
    assert run["status"] == "completed" and run["answer"] == "confirmed" and not run["citations"]
    assert run["structured_output"] == (RESULT if structured else None)
    assert archived == ["doc-7"] and [q["query"] for q in queries] == ["archive"]
    assert (row["initiator"], row["dispatch"], row["outcome"]) == ("business", "dispatched", "success")
