from support.runs import model_stream, wait_run, with_model


def test_decision_rejects_replacement_input_and_legacy_history_is_empty():
    with with_model(lambda request: model_stream({"content": "ok"}, "stop")) as client:
        ids = client.post("/api/runs", json={"input": "question"}).json()
        rid = ids["run_id"]
        run = wait_run(client, rid)
        assert run["pending_confirmation"] is None and run["confirmations"] == []
        path = f"/api/runs/{rid}/confirmations/missing"
        for body in ({}, {"decision": None}, {"decision": "yes"}, {"decision": "approve", "args": {}}):
            assert client.post(path, json=body).status_code == 422
        assert client.post(path + "?extra=1", json={"decision": "approve"}).status_code == 422
        assert client.post(path, json={"decision": "approve"}).status_code == 404
