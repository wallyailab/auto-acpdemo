import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


STATE_PATH = Path(os.environ.get("STATE_PATH", "/data/demo-state.json"))


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type="text/plain; charset=utf-8"):
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/healthz" or self.path == "/readyz":
            self._send(200, "ok\n")
        elif self.path == "/metrics":
            self._send(200, "acp_demo_up 1\n")
        elif self.path == '/version':
            self._send(200, os.environ.get('DEMO_VERSION', 'v1') + '\n')
        elif self.path == '/cgi-bin/config':
            config_path = Path('/demo-config/DEMO_MESSAGE')
            secret_path = Path('/demo-secret/DEMO_SECRET')
            result = {
                'config_matches': os.environ.get('DEMO_MESSAGE') == 'ACP demo configuration' and config_path.exists() and config_path.read_text() == 'ACP demo configuration',
                'secret_env_matches': bool(os.environ.get('DEMO_SECRET')),
                'secret_file_matches': secret_path.exists() and bool(os.environ.get('DEMO_SECRET')) and secret_path.read_text() == os.environ.get('DEMO_SECRET'),
            }
            self._send(200, json.dumps(result), 'application/json')
        elif self.path == "/state":
            self._send(200, STATE_PATH.read_text() if STATE_PATH.exists() else "{}\n", "application/json")
        else:
            body = {"service": os.environ.get("DEMO_SERVICE", "acp-demo"), "message": os.environ.get("DEMO_MESSAGE", "ACP demo web"), "version": os.environ.get("DEMO_VERSION", "1.0")}
            self._send(200, json.dumps(body, ensure_ascii=False) + "\n", "application/json")

    def do_POST(self):
        if self.path != "/state":
            self._send(404, "not found\n")
            return
        length = int(self.headers.get("Content-Length", "0"))
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_bytes(self.rfile.read(length))
        self._send(201, "saved\n")

    def log_message(self, format, *args):
        print(format % args, flush=True)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
