import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import timeout
import sys

from . import encoding, request, static, streaming
from .errors import RequestError, StorageError
from .service import Service


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def send(self, status, blob, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(blob)

    def route(self):
        path, params = request.target(self.path)
        if path.startswith(request.PREFIX):
            action = path.removeprefix(request.PREFIX)
            if self.command == "POST":
                if action in request.STREAM_ACTIONS:
                    body = request.raw_body(self.headers, self.rfile, streaming.MAX_BODY)
                else:
                    body = request.body(self.headers, self.rfile)
                result = self.server.service.command(action, body)
            else:
                result = self.server.service.query(action, params)
            if result is not None:
                if isinstance(result, bytes):
                    return 200, result, "application/octet-stream"
                return 200, encoding.canonical(result), "application/json; charset=utf-8"
        elif self.command == "GET":
            asset = static.asset(path)
            if asset:
                return 200, *asset
        raise RequestError(404, "not_found", "入口不存在")

    def respond(self):
        try:
            response = self.route()
        except RequestError as error:
            response = error.status, encoding.canonical(error.body), "application/json; charset=utf-8"
        except timeout:
            return
        try:
            self.send(*response)
        except (BrokenPipeError, ConnectionResetError, timeout):
            pass

    do_GET = respond
    do_POST = respond

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = False


def main():
    parser = argparse.ArgumentParser(description="启动余振采样卷")
    parser.add_argument("--volume", type=Path, default=Path(".afterring"))
    parser.add_argument("--port", type=int, default=8798)
    args = parser.parse_args()
    try:
        service = Service(args.volume.resolve())
    except (StorageError, OSError) as error:
        print(f"采样卷启动失败：{error}", file=sys.stderr)
        return 2
    try:
        with Server(("127.0.0.1", args.port), Handler) as server:
            server.service = service
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
