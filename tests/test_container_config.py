import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import patch

try:
    sys.path.insert(0, "/opt/hermes")
    import hermes_yaml as yaml
except ImportError:
    yaml = None


@unittest.skipUnless(yaml, "Run these tests with the Hermes image and its hermes_yaml module")
class ContainerConfig(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("container_config", Path(__file__).resolve().parents[1] / "docker/configure.py")
        self.config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.config)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config.DATA = self.root
        env = {"HERMES_HOME": str(self.root), "RATCHET_PROFILES": "default:planner coder:coder"}
        for name in ("AI_DEV_HOME", "AI_DEV_WORKSPACE", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
                     "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "TERMINAL_CWD"):
            env[name] = str(self.root / name.lower())
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, env, clear=True).start()

    def test_overlay_preserves_state_and_reapplies_on_restart(self):
        config = self.root / "config.yaml"
        config.write_text("model:\n  default: old\n  provider: configured\ncustom: retained\n")
        auth = self.root / "auth.json"
        auth.write_text('{"token":"refreshed"}')
        os.environ["RATCHET_CONFIG_JSON"] = json.dumps({"model": {"default": "new"}})
        os.environ["RATCHET_PROFILE_CONFIG_JSON"] = json.dumps({"coder": {"model": {"default": "coder"}}})
        self.config.configure()
        result = yaml.safe_load(config.read_text())
        self.assertEqual(result["model"], {"default": "new", "provider": "configured"})
        self.assertEqual(result["custom"], "retained")
        self.assertFalse(result["kanban"]["auto_decompose"])
        self.assertEqual(result["auxiliary"]["background_review"]["extra_tools"], ["ratchet_lesson"])
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(yaml.safe_load((self.root / "profiles/coder/config.yaml").read_text())["model"]["default"], "coder")
        os.environ["RATCHET_CONFIG_JSON"] = '{"model":{"default":"updated"}}'
        self.config.configure()
        self.assertEqual(yaml.safe_load(config.read_text())["model"]["default"], "updated")
        self.assertEqual(auth.read_text(), '{"token":"refreshed"}')

    def test_review_after_a_turn_may_record_a_lesson(self):
        config = self.root / "config.yaml"
        config.write_text("auxiliary:\n  background_review:\n    model: small\n    extra_tools:\n      - propose\n")
        os.environ["RATCHET_CONFIG_JSON"] = "{}"
        self.config.configure()
        self.config.configure()
        review = yaml.safe_load(config.read_text())["auxiliary"]["background_review"]
        self.assertEqual(review, {"model": "small", "extra_tools": ["propose", "ratchet_lesson"]})
        config.write_text("auxiliary: off\n")
        self.config.configure()
        self.assertEqual(yaml.safe_load(config.read_text())["auxiliary"]["background_review"]["extra_tools"], ["ratchet_lesson"])

    def test_environment_owns_mcp_servers(self):
        config = self.root / "config.yaml"
        config.write_text("mcp_servers:\n  old:\n    url: http://old\n  kept:\n    url: http://x\n"
                          "    headers:\n      Authorization: Bearer ${GONE}\n")
        os.environ["RATCHET_CONFIG_JSON"] = "{}"
        os.environ["RATCHET_PROFILE_CONFIG_JSON"] = json.dumps(
            {"default": {"mcp_servers": {"kept": {"url": "http://127.0.0.1:8002/mcp"}}}})
        self.config.configure()
        self.assertEqual(yaml.safe_load(config.read_text())["mcp_servers"],
                         {"kept": {"url": "http://127.0.0.1:8002/mcp"}})
        coder = self.root / "profiles/coder/config.yaml"
        coder.parent.mkdir(parents=True, exist_ok=True)
        coder.write_text("mcp_servers:\n  manual:\n    url: http://manual\n")
        self.config.configure()
        self.assertEqual(yaml.safe_load(coder.read_text())["mcp_servers"], {"manual": {"url": "http://manual"}})

    def test_git_identity_reaches_the_account_and_every_profile_home(self):
        self.config.configure()
        self.assertFalse((self.root / ".gitconfig").exists())
        with patch.dict(os.environ, {"RATCHET_GIT_NAME": "Bot"}), self.assertRaises(ValueError):
            self.config.configure()
        own = self.root / "profiles/coder/home/.gitconfig"
        own.parent.mkdir(parents=True)
        own.write_text("[user]\n\temail = stale@example.invalid\n\temail = older@example.invalid\n[alias]\n\tst = status\n")
        with patch.dict(os.environ, {"RATCHET_GIT_NAME": "Bot", "RATCHET_GIT_EMAIL": "bot@example.invalid"}):
            with patch.object(sys, "argv", ["configure.py", "--validate-only"]):
                self.config.configure()
            self.assertFalse((self.root / ".gitconfig").exists())
            self.config.configure()
            self.assertFalse((self.root / "home").exists())
            (self.root / "home").mkdir()
            self.config.configure()
        for path in (self.root / ".gitconfig", self.root / "home/.gitconfig", own):
            with self.subTest(path=path):
                read = lambda key: subprocess.run(["git", "config", "--file", str(path), "--get-all", key],
                                                  check=True, capture_output=True, text=True).stdout.split()
                self.assertEqual((read("user.name"), read("user.email")), (["Bot"], ["bot@example.invalid"]))
        self.assertIn("st = status", own.read_text())

    def test_rejects_invalid_input_before_writes(self):
        for value in ('[]', '{"secret":"do-not-print",', 'null'):
            with self.subTest(value=value), patch.dict(os.environ, {"RATCHET_CONFIG_JSON": value}):
                with self.assertRaises(ValueError) as error:
                    self.config.configure()
                self.assertNotIn("do-not-print", str(error.exception))
                self.assertFalse((self.root / "config.yaml").exists())

    def test_rejects_state_outside_volume_and_symlink_escape(self):
        with patch.dict(os.environ, {"AI_DEV_WORKSPACE": "/tmp/not-persistent"}):
            with self.assertRaises(ValueError):
                self.config.configure()
        (self.root / "escape").symlink_to("/tmp", target_is_directory=True)
        with patch.dict(os.environ, {"AI_DEV_WORKSPACE": str(self.root / "escape/repo")}):
            with self.assertRaises(ValueError):
                self.config.configure()

    def test_rejects_unknown_profile_and_traversal(self):
        for env in ({"RATCHET_PROFILE_CONFIG_JSON": '{"typo":{}}'},
                    {"RATCHET_PROFILES": "../outside:coder"}):
            with patch.dict(os.environ, env), self.assertRaises(ValueError):
                self.config.configure()
