"""Preview the local chat prototypes: python docs/prototype/preview.py [port]."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).parent
WEB_APP = ROOT / "web-app.html"
ENTRIES = ROOT / "chat-entries.html"


class PrototypePage(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        parts = path.split("/")
        is_conversation = len(parts) == 3 and parts[1] == "chat" and bool(parts[2])
        if path in ("/", "/web-app.html") or is_conversation:
            body = WEB_APP.read_bytes()
        elif path in ("/embedded", "/entries", "/chat-entries.html"):
            body = ENTRIES.read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", type=int, default=4178)
    with ThreadingHTTPServer(("127.0.0.1", parser.parse_args().port), PrototypePage) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        print(f"Standalone ChatPage : {base}/", flush=True)
        print(f"Embedded Entries    : {base}/embedded", flush=True)
        server.serve_forever()
