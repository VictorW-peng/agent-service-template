"""Run inside the production app container, before and after a Compose restart."""
import json
import re
import sys
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request, urlopen

# Exercise the browser's same-origin proxy, including SSE and deep links.
URL = "http://web"


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert not payload.get("tools"), "the default deployment must expose zero model tools"
        previous = any(m["role"] == "assistant" and "probe first answer" in str(m["content"])
                       for m in payload["messages"])
        answer = "probe second answer" if previous else "probe first answer"
        self.reply({"role": "assistant", "content": answer}, "stop")

    def reply(self, delta, reason):
        chunk = {"id": "probe", "model": "test", "created": 1, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())


def get(path):
    with urlopen(URL + path, timeout=8) as response:
        return json.load(response)


def turn(input_text, sid=None, cursor=None, *, tool_statuses=()):
    body = {"input": input_text}
    if sid:
        body["session_id"] = sid
    req = Request(URL + "/api/runs", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=8) as response:
        assert response.status == 202
        ids = json.load(response)
    rid = ids["run_id"]
    sid = ids["session_id"]
    with urlopen(URL + f"/api/sessions/{sid}/events?after={cursor or sid + ':0'}", timeout=20) as response:
        assert response.headers.get_content_type() == "text/event-stream"
        text = []
        for line in response:
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            assert (event["session_id"], event["run_id"]) == (sid, rid)
            if event["type"] == "answer.delta":
                text.append(event["text"])
            if event["type"] == "run.ended":
                break
        else:
            raise AssertionError("stream ended before run.ended")
    run = get("/api/runs/" + rid)
    assert run["status"] == "completed", run
    assert [tool["status"] for tool in run["tools"]] == list(tool_statuses), run
    assert run["answer"] == "".join(text)
    return run


if __name__ == "__main__":
    with ExitStack() as stack:
        model = stack.enter_context(HTTPServer(("127.0.0.1", 18743), Model))
        thread = threading.Thread(target=model.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(model.shutdown)
        if len(sys.argv) == 1:
            health = get("/api/health")
            with urlopen("http://127.0.0.1:8000/api/health", timeout=8) as response:
                assert json.load(response) == health
            assert health["app"].startswith("delivery-test-") and health["model_configured"]
            assert (health["version"], health["template_version"]) == ("1.0.0", "0.1.0")
            assert get("/api/app")["tools"] == []
            with urlopen(URL + "/", timeout=8) as response:
                asset = re.search(r'src="(/assets/[^"]+)"', response.read().decode()).group(1)
            with urlopen(URL + asset, timeout=8) as response:
                assert response.status == 200
            first = turn("first probe")
            assert first["answer"] == "probe first answer"
            print(first["session_id"], first["run_id"])
        else:
            sid, rid = sys.argv[1:]
            snapshot = get("/api/sessions/" + sid)
            assert snapshot["context_head_run_id"] == rid
            assert [r["answer"] for r in snapshot["runs"]] == ["probe first answer"]
            with urlopen(URL + "/chat/" + sid, timeout=8) as response:
                assert response.headers.get_content_type() == "text/html"
            second = turn("continue after restart", sid, snapshot["cursor"])
            assert second["answer"] == "probe second answer" and second["base_run_id"] == rid
            with urlopen(Request(URL + "/api/sessions/" + sid, method="DELETE"), timeout=8) as response:
                assert response.status == 204
