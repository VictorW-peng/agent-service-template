"""Preview the local chat prototype: python preview.py [port]."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


PAGE = Path(__file__).with_name("web-app.html")


class PrototypePage(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        parts = path.split("/")
        is_conversation = len(parts) == 3 and parts[1] == "chat" and bool(parts[2])
        if path != "/" and not is_conversation:
            self.send_error(404)
            return
        body = PAGE.read_bytes()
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
        print(f"Prototype: http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
