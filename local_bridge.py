"""Loopback compatibility bridge for Magpie versions without page MCP."""

import json
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer

from bi import ROOT
from server import dashboard, import_excel


HOST = "127.0.0.1"
PORT = 38456
ORIGIN = f"http://{HOST}:{PORT}"
OPERATIONS = {"dashboard": dashboard, "import_excel": import_excel}
FILES = {
    "/": ("index.html", "text/html"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/tokens.css": ("tokens.css", "text/css"),
    "/base.css": ("base.css", "text/css"),
}


class Bridge(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{PORT}" or self.path not in FILES:
            self.send_error(404)
            return
        filename, content_type = FILES[self.path]
        self.respond(200, content_type, (ROOT / filename).read_bytes())

    def do_POST(self):
        if (self.headers.get("Host") != f"{HOST}:{PORT}" or
                self.headers.get("Origin") != ORIGIN or
                self.headers.get_content_type() != "application/json" or self.path != "/bi"):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError("请求大小无效")
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict):
                raise ValueError("请求格式无效")
            operation = OPERATIONS.get(request.get("tool"))
            if operation is None or not isinstance(request.get("args"), dict):
                raise ValueError("请求的操作无效")
            self.respond_json(200, {"payload": operation(**request["args"])})
        except (ValueError, TypeError) as error:
            self.respond_json(400, {"error": str(error)})
        except Exception:
            logging.exception("Local BI request failed")
            self.respond_json(500, {"error": "本地 BI 执行失败，请查看桥接日志"})

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def respond_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.respond(status, "application/json", body)

    def respond(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer((HOST, PORT), Bridge) as server:
        server.serve_forever()
