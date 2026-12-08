import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "docker/builder/builder"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Builder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        (cls.root / "repo").mkdir()
        cls.port = free_port()
        env = {"BUILDER_PORT": str(cls.port), "BUILDER_ROOT": str(cls.root), "BUILDER_MAX_TIMEOUT": "30"}
        with patch.dict(os.environ, env):
            spec = importlib.util.spec_from_file_location("builderd", ROOT / "docker/builder/builderd.py")
            cls.daemon = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.daemon)
        cls.daemon.GRACE = 1
        cls.server = cls.daemon.ThreadingHTTPServer(("127.0.0.1", cls.port), cls.daemon.Handler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.temp.cleanup()

    def run_client(self, *args, cwd=None, timeout=60):
        return subprocess.run([sys.executable, str(CLIENT), *args], cwd=cwd or self.root / "repo",
                              env={**os.environ, "BUILDER_PORT": str(self.port)},
                              capture_output=True, text=True, timeout=timeout)

    def test_streams_output_and_exit_code_from_the_working_directory(self):
        result = self.run_client("sh", "-c", "pwd; echo err >&2; exit 3")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.strip(), str(self.root / "repo"))
        self.assertEqual(result.stderr.strip(), "err")

    def test_passes_only_the_given_variables(self):
        result = subprocess.run([sys.executable, str(CLIENT), "-e", "GIVEN=yes", "--", "sh", "-c",
                                 'echo "$GIVEN:${LEAKED:-none}"'], cwd=self.root / "repo",
                                env={**os.environ, "BUILDER_PORT": str(self.port), "LEAKED": "secret"},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.stdout.strip(), "yes:none")

    def test_refuses_a_directory_outside_the_root(self):
        with tempfile.TemporaryDirectory() as outside:
            result = self.run_client("true", cwd=outside)
        self.assertEqual(result.returncode, 125)
        self.assertIn("cwd must be inside", result.stderr)

    def test_reports_a_missing_program(self):
        result = self.run_client("no-such-program-for-builder")
        self.assertEqual(result.returncode, 125)
        self.assertIn("cannot start", result.stderr)

    def test_timeout_kills_the_process_group(self):
        marker = self.root / "repo" / "child.pid"
        result = self.run_client("--timeout", "1", "--", "sh", "-c", f"sleep 30 & echo $! > {marker}; wait")
        self.assertEqual(result.returncode, 143)
        self.assertIn("timed out", result.stderr)
        self.assert_dead(int(marker.read_text()))

    def test_client_disconnect_kills_the_command(self):
        marker = self.root / "repo" / "orphan.pid"
        client = subprocess.Popen([sys.executable, str(CLIENT), "sh", "-c", f"echo $$ > {marker}; sleep 30"],
                                  cwd=self.root / "repo", env={**os.environ, "BUILDER_PORT": str(self.port)},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if marker.exists() and marker.read_text().strip():
                break
            time.sleep(0.05)
        client.kill()
        client.wait()
        self.assert_dead(int(marker.read_text()))

    def test_unreachable_builder_exits_125(self):
        result = subprocess.run([sys.executable, str(CLIENT), "true"], cwd=self.root / "repo",
                                env={**os.environ, "BUILDER_PORT": str(free_port())},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 125)
        self.assertIn("unreachable", result.stderr)

    def assert_dead(self, pid):
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail(f"process {pid} is still running")


if __name__ == "__main__":
    unittest.main()
