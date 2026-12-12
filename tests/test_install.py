"""Installing into Hermes profiles, and the plugin as Hermes would load it."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_dev import stands
from ai_dev.redact import sanitize
from ai_dev.store import Card, CardError

spec = importlib.util.spec_from_file_location("ai_dev_install", ROOT / "hermes" / "install.py")
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)

spec = importlib.util.spec_from_file_location("ai_dev_fallback", ROOT / "hermes" / "availability-fallback.py")
fallback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fallback)


class PluginActivation(unittest.TestCase):
    def test_retried_only_after_configuration_conflict(self):
        for error, expected in [
            ("plugin configuration changed while preparing publication; retry", "enabled"),
            ("dependency conflict", "failed"),
        ]:
            with self.subTest(error=error), patch.object(install.shutil, "which", return_value="hermes"), patch.object(
                install.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 1, "", error), subprocess.CompletedProcess([], 0, "", "")
                ]
            ) as run:
                self.assertIn(expected, install.enable_plugin("coder"))
                self.assertEqual(run.call_count, 2 if expected == "enabled" else 1)


class Context:
    def __init__(self):
        self.hooks = {}
        self.tools = {}

    def register_tool(self, **entry):
        self.tools[entry["name"]] = entry

    def register_hook(self, name, callback):
        self.hooks[name] = callback


class FallbackGuard(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        (self.root / "agent").mkdir()
        self.file = self.root / "agent" / "chat_completion_helpers.py"
        self.clean = "def try_activate_fallback(agent, reason=None, reset_at=None):\n" + fallback.ANCHOR + "    return True\n"
        import hashlib
        patcher = patch.object(fallback, "EXPECTED", hashlib.sha256(self.clean.encode()).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_guard_lets_a_safety_refusal_reach_the_peer(self):
        self.file.write_text(self.clean)
        fallback.install(self.root)
        patched = self.file.read_text()
        self.assertEqual(patched, self.clean.replace(fallback.ANCHOR, fallback.GUARD + fallback.ANCHOR))
        self.assertIn('"content_policy_blocked"', fallback.GUARD)
        self.assertIn('"rate_limit"', fallback.GUARD)
        allowed = eval(fallback.GUARD.split("not in ", 1)[1].split(":\n", 1)[0])
        self.assertIn(None, allowed)
        self.assertNotIn("format_error", allowed)
        fallback.install(self.root)
        self.assertEqual(self.file.read_text(), patched)

    def test_earlier_guard_is_replaced_and_unknown_source_is_refused(self):
        for earlier in fallback.PREVIOUS:
            self.file.write_text(self.clean.replace(fallback.ANCHOR, earlier + fallback.ANCHOR))
            fallback.install(self.root)
            text = self.file.read_text()
            self.assertEqual(text.count("ai-dev:"), 1)
            self.assertIn(fallback.GUARD + fallback.ANCHOR, text)
        self.assertEqual(len(fallback.PREVIOUS), 2)
        self.file.write_text(self.clean + "# another Hermes revision\n")
        with self.assertRaisesRegex(ValueError, "Unknown Hermes fallback"):
            fallback.install(self.root)


class Install(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.hermes = self.root / "hermes"
        for name in ("coder", "reviewer"):
            (self.hermes / "profiles" / name).mkdir(parents=True)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("AI_DEV_ROLE", "AI_DEV_PLUGIN_DIR", "HERMES_KANBAN_TASK", "HERMES_SESSION_ID"):
            os.environ.pop(name, None)
        os.environ["AI_DEV_HOME"] = str(self.root / "home")

    def run_install(self, *extra):
        argv = ["--prefix", str(self.root / "prefix"), "--bin", str(self.root / "bin"),
                "--hermes-root", str(self.hermes), "--profile", "default:planner",
                "--profile", "coder:coder", "--profile", "reviewer:reviewer", *extra]
        with patch("builtins.print"), patch("sys.stderr"):
            return install.main(argv)

    def plugin(self, profile):
        home = self.hermes if profile == "default" else self.hermes / "profiles" / profile
        path = home / "plugins" / "ai-dev-gate" / "__init__.py"
        spec = importlib.util.spec_from_file_location("installed_gate_" + profile, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_profiles_get_their_lane_and_the_programs_run_from_the_prefix(self):
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(self.run_install(), 0)
        coder = self.hermes / "profiles" / "coder"
        self.assertEqual((coder / "plugins/ai-dev-gate/role").read_text(), "coder\n")
        self.assertEqual((coder / "plugins/ai-dev-gate/prefix").read_text().strip(), str((self.root / "prefix").resolve()))
        self.assertTrue((coder / "skills/software-development/ai-dev-card/SKILL.md").is_file())
        self.assertNotIn("ai-dev commands", (coder / "skills/software-development/unslop/SKILL.md").read_text())
        self.assertFalse((coder / "skills/software-development/ai-dev-planner").exists())
        planner = self.hermes / "skills/software-development"
        self.assertTrue((planner / "ai-dev-planner/SKILL.md").is_file())
        self.assertTrue((planner / "ai-dev-planner/references/task-analysis.md").is_file())
        template = json.loads((planner / "ai-dev-planner/references/analysis-template.json").read_text())
        self.assertEqual(template["readiness"], "needs_input")
        research = planner / "ai-dev-research/references"
        templates = json.loads((research / "mcp-templates.json").read_text())["mcp_servers"]
        # Which sources get a template is a documentation choice. What every template must hold is that
        # copying it grants nothing: disabled, no tool selected, secrets only as references.
        self.assertTrue(templates)
        self.assertTrue(all(not c["enabled"] and c["tools"]["include"] == [] for c in templates.values()))
        secrets = [v for c in templates.values() for k, v in [*c.get("env", {}).items(), *c.get("headers", {}).items()]
                   if k == "Authorization" or k.endswith("_TOKEN")]
        self.assertTrue(all("${" in v for v in secrets), secrets)
        self.assertIn("--disable-write", templates["project_grafana_local"]["args"])
        self.assertTrue(templates["project_linear"]["url"].endswith("/readonly"))
        self.assertFalse((coder / "skills/software-development/ai-dev-research").exists())
        self.assertTrue((planner / "project-onboarding/references/research.md").is_file())
        self.assertIn(str((self.root / "bin").resolve()), (planner / "ai-dev-planner/SKILL.md").read_text())
        done = subprocess.run([str(self.root / "bin" / "ai-dev-card"), "doctor"], capture_output=True, text=True,
                              env={**os.environ, "AI_DEV_HOME": str(self.root / "home")})
        self.assertEqual(json.loads(done.stdout)["version"], "2.0.0")
        from ai_dev.analytics import workflow_fingerprint
        self.assertEqual((self.root / "prefix/ai_dev/workflow.sha256").read_text().strip(), workflow_fingerprint())

    def test_skill_edits_are_kept_before_the_fresh_copy(self):
        self.assertEqual(self.run_install(), 0)
        skill = self.hermes / "skills/software-development/ai-dev-planner/SKILL.md"
        skill.write_text(skill.read_text() + "\nA lesson the agent wrote.\n")
        (skill.parent / "notes.md").write_text("new file\n")
        edits = self.root / "edits"
        self.assertEqual(self.run_install("--keep-edits", str(edits)), 0)
        kept = edits / "default" / "ai-dev-planner"
        self.assertIn("A lesson the agent wrote.", (kept / "SKILL.md").read_text())
        self.assertEqual((kept / "notes.md").read_text(), "new file\n")
        self.assertNotIn("A lesson the agent wrote.", skill.read_text())
        self.assertFalse((edits / "coder").exists())
        self.assertEqual(self.run_install("--keep-edits", str(self.root / "edits2")), 0)
        self.assertFalse((self.root / "edits2").exists())

    def test_a_lesson_applies_in_every_copy_and_survives_the_next_install(self):
        self.run_install()
        module, context = self.plugin("default"), Context()
        module.register(context)
        record = context.tools["ratchet_lesson"]["handler"]
        copies = [self.hermes / "profiles" / name / "skills/software-development/ai-dev-card/SKILL.md"
                  for name in ("coder", "reviewer")]
        installed = copies[0].read_text()
        rule = "Keep the pull request a draft until the newest head has green CI."
        lesson = {"skill": "ai-dev-card", "kind": "correction", "rule": rule,
                  "evidence": "Owner on t_1: the pull request was marked ready before CI finished."}
        done = json.loads(record(lesson, session_id="s_1"))
        self.assertEqual(done["exit_code"], 0, done)
        self.assertEqual(done["result"]["lesson"], "L1")
        for copy in copies:
            self.assertIn("- L1: " + rule, copy.read_text())
        self.assertNotIn("ratchet-lessons", (self.hermes / "skills/software-development/ai-dev-planner/SKILL.md").read_text())
        again = json.loads(record({**lesson, "rule": rule.lower().rstrip(".")}))
        self.assertIn("already recorded as L1", again["error"])
        self.assertIn("error", json.loads(record({**lesson, "skill": "systematic-debugging"})))
        self.assertIn("error", json.loads(record({**lesson, "evidence": " "})))

        from ai_dev import lessons
        self.assertEqual(lessons.load()["lessons"]["L1"]["source"], {"role": "planner", "session": "s_1"})
        module, context = self.plugin("coder"), Context()
        module.register(context)
        own = json.loads(context.tools["ratchet_lesson"]["handler"]({**lesson, "rule": "Run the linter before verify."}))
        self.assertEqual(own["result"]["applied_to"], [str(copies[0])])
        self.assertNotIn("L2", copies[1].read_text())
        edits = self.root / "edits"
        self.assertEqual(self.run_install("--keep-edits", str(edits)), 0)
        self.assertFalse(edits.exists())
        self.assertIn("- L1: " + rule, copies[1].read_text())
        self.assertIn("- L2: Run the linter before verify.", copies[0].read_text())
        self.assertNotIn("L2", copies[1].read_text())
        (self.root / "home" / "lessons" / "lessons.json").write_text("{")
        self.assertEqual(self.run_install("--keep-edits", str(edits)), 0)
        self.assertEqual([copy.read_text() for copy in copies], [installed, installed])
        (self.root / "home" / "lessons" / "lessons.json").unlink()
        json.loads(record(lesson))
        with Card("default", "t_9").locked():
            pass

        card = str(self.root / "bin/ai-dev-card")
        (self.root / "home" / "policy.json").write_text(json.dumps(
            {"defaults": {"improvement": {"repo": "https://example.invalid/team/ai-dev.git"}}}))
        proposed = subprocess.run([card, "--card", "t_9", "lesson", "propose", "L1", "--pr",
                                   "https://example.invalid/team/ai-dev/pull/3"],
                                  capture_output=True, text=True)
        self.assertEqual(json.loads(proposed.stdout)["status"], "proposed", proposed.stderr)
        self.assertIn("- L1: " + rule, copies[0].read_text())
        refused = subprocess.run([card, "lesson", "resolve", "L1", "--accepted"], capture_output=True, text=True)
        self.assertIn("--ref", refused.stderr)
        subprocess.run([card, "lesson", "resolve", "L1", "--accepted", "--ref", "abc123"], check=True, capture_output=True)
        self.assertEqual([copy.read_text() for copy in copies], [installed, installed])
        listed = json.loads(subprocess.run([card, "lesson", "list"], capture_output=True, text=True).stdout)
        self.assertEqual((listed["lessons"][0]["status"], listed["lessons"][0]["proposal"]["card"]), ("accepted", "t_9"))
        self.assertEqual(listed["lessons"][0]["proposal"]["board"], "default")
        self.assertIn("ai-dev-card", listed["skills"])

    def test_installed_plugin_turns_a_skill_edit_into_a_lesson(self):
        self.run_install()
        module, context = self.plugin("default"), Context()
        module.register(context)
        check = context.hooks["pre_tool_call"]
        planner = self.hermes / "skills/software-development/ai-dev-planner"
        refused = check(tool_name="skill_manage", args={"operations": [
            {"name": "ai-dev-planner", "action": "patch", "old_string": "a", "new_string": "b"}]})
        self.assertEqual(refused["action"], "block")
        self.assertIn('ratchet_lesson(skill="ai-dev-planner"', refused["message"])
        self.assertEqual(check(tool_name="write_file", args={"path": str(planner / "SKILL.md"), "content": "x"})["action"], "block")
        own = self.hermes / "skills/software-development/field-notes"
        own.mkdir()
        self.assertIsNone(check(tool_name="skill_manage", args={"operations": [{"name": "field-notes", "action": "patch"}]}))
        self.assertIsNone(check(tool_name="write_file", args={"path": str(own / "SKILL.md"), "content": "x"}))

    def test_installed_plugin_keeps_a_native_contract_off_a_repository_with_pr_ci(self):
        self.run_install()
        module, context = self.plugin("default"), Context()
        module.register(context)
        check = context.hooks["pre_tool_call"]
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({"repos": {"https://github.com/example/backend.git": {
            "delivery": "pr", "pr_ci": {"repository": "example/backend", "branch": "main", "ci_workflow": "build.yml"}}}}))
        with patch.dict(os.environ, {"AI_DEV_POLICY": str(policy)}):
            os.environ.pop("HERMES_KANBAN_TASK", None)
            refused = check(tool_name="kanban_create", args={"title": "x", "completion_contract": "example/backend"})
            self.assertEqual(refused["action"], "block")
            self.assertIn('completion_contract="local-only"', refused["message"])
            self.assertIsNone(check(tool_name="kanban_create", args={"title": "x", "completion_contract": "local-only"}))
            self.assertIsNone(check(tool_name="kanban_create", args={"title": "x"}))
            policy.write_text("{")
            self.assertIsNone(check(tool_name="kanban_create", args={"title": "x", "completion_contract": "example/backend"}))

    def test_onboarding_tools_get_the_workspace_default(self):
        self.assertEqual(self.run_install("--workspace", str(self.root / "projects")), 0)
        launcher = (self.root / "bin" / "ai-dev").read_text()
        self.assertIn("AI_DEV_WORKSPACE", launcher)
        (self.root / "projects").mkdir()
        done = subprocess.run([str(self.root / "bin" / "ai-dev"), "project", "status", "--project", "ghost"],
                              capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "AI_DEV_WORKSPACE"})
        self.assertNotIn("AI_DEV_WORKSPACE", done.stderr)

    def test_installed_plugin_blocks_board_tools_and_ignores_everything_else(self):
        self.run_install()
        module, context = self.plugin("coder"), Context()
        module.register(context)
        self.assertIn("ratchet_inspect", context.tools)
        self.assertEqual(os.environ["AI_DEV_ROLE"], "coder")
        check = context.hooks["pre_tool_call"]
        self.assertIsNone(check(tool_name="kanban_complete", args={}, task_id=""))
        os.environ.update(HERMES_KANBAN_TASK="t_1", HERMES_KANBAN_WORKSPACE=str(self.root / "missing"),
                          AI_DEV_HOME=str(self.root / "home"))
        self.assertIsNone(check(tool_name="terminal", args={"command": "ls"}, task_id="s"))
        notice = context.hooks["pre_llm_call"]
        notice(model="writer", session_id="session", user_message="secret prompt")
        notice(model="writer", session_id="session")
        from ai_dev.store import Card
        state = Card("default", "t_1").load()
        self.assertEqual(state["routes"]["coder"]["model"], "writer")
        self.assertEqual(len(state["log"]), 1)
        self.assertNotIn("secret prompt", json.dumps(state))
        refused = check(tool_name="kanban_complete", args={}, task_id="s")
        self.assertEqual(refused["action"], "block")
        self.assertIn("through review", refused["message"])
        self.assertEqual(check(tool_name="kanban_request_review", args={})["action"], "block")

    def test_native_inspection_matches_cli_and_preserves_worker_context(self):
        self.run_install()
        module, context = self.plugin("coder"), Context()
        module.register(context)
        os.environ.update(AI_DEV_HOME=str(self.root / "state"), HERMES_KANBAN_TASK="t_native",
                          HERMES_KANBAN_BOARD="test", HERMES_KANBAN_WORKSPACE=str(self.root))
        handler = context.tools["ratchet_inspect"]["handler"]
        for operation in ("status", "history", "doctor"):
            expected = subprocess.run([str(self.root / "bin/ai-dev-card"), operation],
                                      capture_output=True, text=True)
            actual = json.loads(handler({"operation": operation}))
            self.assertEqual(actual["exit_code"], expected.returncode)
            if expected.returncode == 0:
                self.assertNotIn("error", actual)
            self.assertEqual(actual["result"], sanitize(json.loads(expected.stdout)))
        status = json.loads(handler({"operation": "status"}))["result"]
        self.assertEqual((status["card"], status["board"], status["role"]), ("t_native", "test", "coder"))
        os.environ["AI_DEV_ROLE"] = "reviewer"
        os.environ["AI_DEV_PLUGIN_DIR"] = str(self.hermes / "profiles/reviewer/plugins/ai-dev-gate")
        bound = json.loads(handler({"operation": "doctor"}))["result"]
        self.assertEqual(bound["role"], "coder")
        other = json.loads(handler({"operation": "status", "card": "t_other", "board": "other"}))["result"]
        self.assertEqual((other["card"], other["board"]), ("t_other", "other"))
        with patch("ai_dev.hermes_tools.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "{}", "")
            handler({"operation": "status", "workspace": str(self.root / "work tree")})
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--workspace") + 1], str(self.root / "work tree"))
            self.assertEqual(run.call_args.kwargs["env"]["AI_DEV_ROLE"], "coder")

    def test_native_inspection_rejects_commands_and_returns_cli_errors(self):
        from ai_dev.hermes_tools import inspect_card
        with patch("ai_dev.hermes_tools.subprocess.run") as run:
            for args in ({"operation": "verify"}, {"operation": "status", "card": "--help"},
                         {"operation": "history", "limit": True}, {"operation": "history", "limit": 101}):
                self.assertIn("error", json.loads(inspect_card(args)))
            run.assert_not_called()
        os.environ["AI_DEV_HOME"] = str(self.root / "state")
        result = json.loads(inspect_card({"operation": "status", "card": "invalid;card"}))
        self.assertNotEqual(result["exit_code"], 0)
        self.assertIn("Invalid card", result["error"])

    def test_a_broken_install_fails_closed(self):
        self.run_install()
        module = self.plugin("reviewer")
        (self.hermes / "profiles/reviewer/plugins/ai-dev-gate/prefix").write_text(str(self.root / "nowhere") + "\n")
        os.environ["HERMES_KANBAN_TASK"] = "t_1"
        with patch.dict(sys.modules):
            for name in [n for n in sys.modules if n == "ai_dev" or n.startswith("ai_dev.")]:
                del sys.modules[name]
            with patch.object(sys, "path", [p for p in sys.path if Path(p).resolve() != ROOT]):
                refused = module.check(tool_name="kanban_complete", args={})
        self.assertEqual(refused["action"], "block")
        self.assertIn("not usable", refused["message"])

    def test_foreign_files_are_kept_and_legacy_ones_removed_on_request(self):
        foreign = self.hermes / "profiles/coder/skills/software-development/ai-dev-card"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("someone else's")
        self.assertEqual(self.run_install(), 1)
        self.assertEqual((foreign / "SKILL.md").read_text(), "someone else's")
        self.assertFalse((self.hermes / "plugins" / "ai-dev-gate").exists())
        self.assertFalse((self.root / "prefix").exists())
        (foreign / "SKILL.md").unlink()
        foreign.rmdir()
        old = self.hermes / "profiles/coder/plugins/ai-dev-journal"
        old.mkdir(parents=True)
        (old / install.MARKER).write_text(install.OWNER)
        kept = self.hermes / "profiles/reviewer/skills/software-development/code-review"
        kept.mkdir(parents=True)
        self.assertEqual(self.run_install("--remove-legacy"), 0)
        self.assertFalse(old.exists())
        self.assertTrue(kept.exists())

    def test_missing_profile_is_named(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = install.main(["--hermes-root", str(self.hermes), "--profile", "ghost:coder",
                                 "--prefix", str(self.root / "p"), "--bin", str(self.root / "b")])
        self.assertEqual(code, 1)
        self.assertIn("hermes profile create ghost", errors.getvalue())


class Helpers(unittest.TestCase):
    def test_a_stand_must_be_registered_by_root(self):
        with tempfile.TemporaryDirectory() as scratch, patch.object(stands, "ROOT", Path(scratch)):
            driver = Path(scratch) / "project" / "vm"
            driver.parent.mkdir()
            driver.write_text("#!/bin/sh\n")
            driver.chmod(0o755)
            if os.geteuid() != 0:
                with self.assertRaisesRegex(CardError, "Untrusted"):
                    stands.registered("project", "vm")
                self.assertEqual(stands.available("project"), [])
            with self.assertRaises(CardError):
                stands.registered("project", "../vm")

    def test_credentials_are_redacted(self):
        self.assertEqual(sanitize("api_key=abcd1234efgh"), "api_key=[redacted]")
        self.assertEqual(sanitize({"token": "abcd1234"}), {"token": "[redacted]"})


if __name__ == "__main__":
    unittest.main()


class SubscriptionFallbackScript(unittest.TestCase):
    def run_script(self, *args, fail_lane=None):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        (root / "hermes").mkdir()
        (root / "ai_dev").symlink_to(ROOT / "ai_dev")
        (root / "hermes" / "enable-subscription-fallback.sh").write_bytes(
            (ROOT / "hermes" / "enable-subscription-fallback.sh").read_bytes())
        (root / "hermes" / "availability-fallback.py").write_text("")
        (root / "bin").mkdir()
        log = root / "calls.jsonl"
        hermes = root / "bin" / "hermes"
        hermes.write_text(f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
with open({str(log)!r}, "a") as out:
    out.write(json.dumps(args) + "\\n")
if "get" in args:
    if {fail_lane!r} and args[:2] == ["-p", {fail_lane!r}]:
        sys.exit(1)
    print("warning line on stdout")
    print({{"coder": "gpt-6.2-astra", "reviewer": "gpt-6-astra"}}.get(args[1] if args[0] == "-p" else "", "gpt-6.2-sol"))
""")
        hermes.chmod(0o755)
        env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
        done = subprocess.run(["sh", str(root / "hermes" / "enable-subscription-fallback.sh"), "/hermes-src", *args],
                              env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return done, {tuple(c[:2]) if c[0] == "-p" else ("default",): json.loads(c[-1]) for c in calls if "set" in c}

    def test_subscriptions_only_by_default(self):
        done, chains = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(set(map(len, chains.values())), {1})

    def test_openrouter_follows_each_lane_model_and_the_peer(self):
        done, chains = self.run_script("--openrouter")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([f["model"] for f in chains[("-p", "coder")]],
                         ["claude-opus-5-5", "openai/gpt-6.2-astra", "anthropic/claude-opus-5.5"])
        self.assertEqual([f["provider"] for f in chains[("default",)]],
                         ["claude-subscription-directsdk-experimental", "openrouter", "openrouter"])
        self.assertEqual(chains[("default",)][1]["model"], "openai/gpt-6.2-sol")

    def test_an_unreadable_lane_changes_no_profile(self):
        done, chains = self.run_script("--openrouter", fail_lane="coder")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(chains, {})

    def test_unknown_flag_is_refused(self):
        self.assertEqual(self.run_script("--other")[0].returncode, 2)
