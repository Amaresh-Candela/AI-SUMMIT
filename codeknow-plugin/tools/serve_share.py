"""Serve the share folder: git repos via `git http-backend` (smart HTTP, so shallow clones work),
/k/... forwarded to the codeknow team server, other files as static. One port, so one tunnel covers all.

  python serve_share.py <share-folder> [port] [team-server-port]   (binds 127.0.0.1; put a tunnel in front of it)
"""
import http.client
import http.server
import os
import subprocess
import sys

ROOT = os.path.abspath(sys.argv[1])
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8767
TEAM_PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8766


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def _is_git(self):
        path = self.path.split("?", 1)[0]
        return ".git/" in path and (path.endswith(("/info/refs", "/git-upload-pack")))

    def do_GET(self):
        if self.path.startswith("/k/"):
            return self._team()
        if self._is_git():
            return self._git()
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/k/"):
            return self._team()
        if self._is_git():
            return self._git()
        self.send_error(405)

    def _team(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() in ("content-type", "accept", "accept-encoding", "user-agent")}
        try:
            conn = http.client.HTTPConnection("127.0.0.1", TEAM_PORT, timeout=60)
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse()
            payload = r.read()
        except OSError:
            return self.send_error(502, "team server not running")
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("content-length", "transfer-encoding", "connection", "server", "date"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _git(self):
        path, _, query = self.path.partition("?")
        if path.endswith("/git-receive-pack") or "git-receive-pack" in query:
            return self.send_error(403, "read-only")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        env = dict(os.environ,
                   GIT_PROJECT_ROOT=ROOT, GIT_HTTP_EXPORT_ALL="1",
                   REQUEST_METHOD=self.command, PATH_INFO=path, QUERY_STRING=query,
                   CONTENT_TYPE=self.headers.get("Content-Type", ""), CONTENT_LENGTH=str(len(body)),
                   REMOTE_ADDR=self.client_address[0], SERVER_PROTOCOL="HTTP/1.1")
        if self.headers.get("Content-Encoding"):
            env["HTTP_CONTENT_ENCODING"] = self.headers["Content-Encoding"]
        if self.headers.get("Git-Protocol"):
            env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
        out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
        head, _, payload = out.partition(b"\r\n\r\n")
        if not _:
            head, _, payload = out.partition(b"\n\n")
        status, headers = 200, []
        for line in head.decode("latin-1").splitlines():
            k, _, v = line.partition(":")
            if k.lower() == "status":
                status = int(v.strip().split()[0])
            elif k:
                headers.append((k, v.strip()))
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
