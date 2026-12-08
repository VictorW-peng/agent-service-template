"""Exercise the running production service with a deterministic local model."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request, urlopen


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = payload["messages"][-1]
        if last["role"] == "tool":
            delta = {"role": "assistant", "content": last["content"]}
            reason = "stop"
        else:
            call = {"index": 0, "id": "clock", "type": "function",
                    "function": {"name": "get_current_time", "arguments": "{}"}}
            delta = {"role": "assistant", "tool_calls": [call]}
            reason = "tool_calls"
        chunk = {"id": "probe", "model": "test", "created": 1, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())


if __name__ == "__main__":
    model = HTTPServer(("127.0.0.1", 18743), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:8000"
    health = json.load(urlopen(url + "/api/health", timeout=8))
    assert health["app"].startswith("delivery-test-") and health["model_configured"]
    assert (health["version"], health["template_version"]) == ("1.0.0", "0.1.0")
    page = urlopen(url + "/", timeout=8).read().decode()
    asset = re.search(r'src="(/assets/[^"]+)"', page).group(1)
    assert urlopen(url + asset, timeout=8).status == 200
    body = json.dumps({"messages": [{"role": "user", "content": "UTC?"}]}).encode()
    for accept in ("application/json", "text/event-stream"):
        req = Request(url + "/api/runs", data=body, headers={"Content-Type": "application/json", "Accept": accept})
        with urlopen(req, timeout=30) as response:
            if accept == "application/json":
                reply = json.load(response)
                assert reply["answer"] and any(t["type"] == "tool_output" for t in reply["tools"])
            else:
                events = [json.loads(line[6:]) for line in response if line.startswith(b"data: ")]
                assert events[-1]["type"] == "done" and any(e["type"] == "tool_output" for e in events)
    print("Production page, asset, health, JSON, SSE and clock tool passed")
