"""Run commands for the Ratchet container inside the builder container.

POST /run with {"argv": [...], "cwd": "/opt/data/...", "env": {...}, "timeout": seconds} answers with
newline-delimited JSON frames: {"o": text} for stdout, {"e": text} for stderr and a last
{"exit": code} (128 + signal for a killed process). The command runs in its own process group,
which is killed when it times out or the client disconnects. Only loopback is served.
"""
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("BUILDER_PORT", "8003"))
ROOT = os.path.realpath(os.environ.get("BUILDER_ROOT", "/opt/data"))
MAX_TIMEOUT = int(os.environ.get("BUILDER_MAX_TIMEOUT", "7200"))
GRACE = 10


def log(message):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} builderd {message}", flush=True)


def kill(process):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(GRACE)
            return
        except subprocess.TimeoutExpired:
            continue


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def reject(self, status, message):
        body = json.dumps({"error": message}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.reject(200, "ok")
        else:
            self.reject(404, "not found")

    def do_POST(self):
        if self.path != "/run":
            self.reject(404, "not found")
            return
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            argv = request["argv"]
            cwd = os.path.realpath(request.get("cwd") or ROOT)
            env = request.get("env") or {}
            timeout = min(int(request.get("timeout") or MAX_TIMEOUT), MAX_TIMEOUT)
            if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
                raise ValueError("argv must be a non-empty list of strings")
            if not (isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
                raise ValueError("env must map strings to strings")
            if cwd != ROOT and not cwd.startswith(ROOT + os.sep):
                raise ValueError(f"cwd must be inside {ROOT}")
            if not os.path.isdir(cwd):
                raise ValueError(f"cwd does not exist: {cwd}")
        except (ValueError, KeyError, TypeError) as error:
            self.reject(400, str(error))
            return
        try:
            process = subprocess.Popen(argv, cwd=cwd, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError as error:
            self.reject(400, f"cannot start {argv[0]}: {error.strerror}")
            return
        log(f"start pid={process.pid} cwd={cwd} argv={argv[:6]} timeout={timeout}")
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        lock = threading.Lock()
        gone = threading.Event()

        def frame(payload):
            data = (json.dumps(payload) + "\n").encode()
            with lock:
                if gone.is_set():
                    return
                try:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()
                except OSError:
                    gone.set()

        def pump(stream, key):
            for chunk in iter(lambda: stream.read1(65536), b""):
                frame({key: chunk.decode(errors="replace")})

        def watch_client():
            # A closed connection reads as end of stream; the client sends nothing after its request.
            while process.poll() is None and not gone.is_set():
                ready, _, _ = select.select([self.connection], [], [], 1)
                if ready:
                    try:
                        if not self.connection.recv(1, 0x2):  # MSG_PEEK
                            gone.set()
                    except OSError:
                        gone.set()

        pumps = [threading.Thread(target=pump, args=(process.stdout, "o"), daemon=True),
                 threading.Thread(target=pump, args=(process.stderr, "e"), daemon=True)]
        for thread in pumps:
            thread.start()
        threading.Thread(target=watch_client, daemon=True).start()
        deadline = time.monotonic() + timeout
        reason = None
        while process.poll() is None:
            if gone.is_set():
                reason = "client disconnected"
            elif time.monotonic() > deadline:
                reason = f"timed out after {timeout}s"
            if reason:
                kill(process)
                break
            time.sleep(0.2)
        for thread in pumps:
            thread.join(GRACE)
        code = process.wait()
        code = 128 - code if code < 0 else code
        if reason:
            frame({"e": f"builder: {reason}, process group killed\n"})
        frame({"exit": code})
        with lock:
            if not gone.is_set():
                try:
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass
        log(f"end pid={process.pid} exit={code}{' (' + reason + ')' if reason else ''}")


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    log(f"listening on 127.0.0.1:{PORT}, root {ROOT}")
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
