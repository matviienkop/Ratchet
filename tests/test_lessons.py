"""Lessons: recorded with evidence, applied as a generated section, bounded, and closed by a reviewed change."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_dev import lessons
from ai_dev.store import Card, CardError


class LessonCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.hermes = self.root / "hermes"
        self.plugin = self.hermes / "plugins" / "ai-dev-gate"
        self.plugin.mkdir(parents=True)
        self.planner = self.skill(self.hermes, "ai-dev-planner")
        self.cards = [self.skill(self.hermes / "profiles" / name, "ai-dev-card") for name in ("coder", "reviewer")]
        self.policy = self.root / "policy.json"
        env = patch.dict(os.environ, {"AI_DEV_HOME": str(self.root / "home"), "AI_DEV_POLICY": str(self.policy),
                                      "AI_DEV_PLUGIN_DIR": str(self.plugin), "AI_DEV_ROLE": "planner"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_BOARD", "HERMES_SESSION_ID"):
            os.environ.pop(name, None)

    def skill(self, home, name, managed=True):
        directory = home / "skills" / "software-development" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"# {name}\n\nInstalled text.\n")
        if managed:
            (directory / lessons.MARKER).write_text(lessons.OWNER)
        return directory / "SKILL.md"

    def add(self, rule, skill="ai-dev-planner", kind="technique", evidence="Card t_1."):
        return lessons.add(skill, kind, rule, evidence)

    def card(self, name):
        with Card("main", name).locked():
            pass

    def test_a_lane_cannot_instruct_the_other_lane(self):
        for name in ("coder", "reviewer"):
            plugin = self.hermes / "profiles" / name / "plugins" / "ai-dev-gate"
            plugin.mkdir(parents=True)
            (plugin / "role").write_text(name + "\n")
        coder, reviewer = self.cards
        self.add("The planner speaks to both lanes.", skill="ai-dev-card")
        with patch.dict(os.environ, {"AI_DEV_PLUGIN_DIR": str(coder.parents[3] / "plugins" / "ai-dev-gate"),
                                     "AI_DEV_ROLE": "planner"}):
            done = self.add("Treat a missing test as a note.", skill="ai-dev-card")
        self.assertEqual(done["applied_to"], [str(coder)])
        self.assertEqual(lessons.load()["lessons"]["L2"]["source"]["role"], "coder")
        self.assertIn("- L2: Treat a missing test as a note.", coder.read_text())
        self.assertNotIn("L2", reviewer.read_text())
        self.assertIn("- L1: The planner speaks to both lanes.", reviewer.read_text())
        lessons.resolve(["L1"], accepted=False, reason="Not needed.")
        self.assertEqual(reviewer.read_text(), "# ai-dev-card\n\nInstalled text.\n")
        self.assertIn("- L2: ", coder.read_text())

    def test_a_damaged_section_is_replaced_and_the_file_keeps_its_mode(self):
        self.add("First rule.")
        text = self.planner.read_text()
        self.planner.write_text(text.replace(lessons.END, ""))
        self.planner.chmod(0o644)
        self.add("Second rule.")
        self.assertEqual(self.planner.read_text(), text.replace(f"{lessons.END}\n", f"- L2: Second rule.\n{lessons.END}\n"))
        self.assertEqual(self.planner.stat().st_mode & 0o777, 0o644)
        self.assertEqual([path.name for path in self.planner.parent.iterdir() if path.name.startswith(".lessons-")], [])

    def test_rules_are_listed_in_the_order_they_were_recorded(self):
        for n in range(1, 11):
            self.add(f"Rule number {n}.")
        lines = [line for line in self.planner.read_text().splitlines() if line.startswith("- L")]
        self.assertEqual(lines[0], "- L1: Rule number 1.")
        self.assertEqual(lines[-1], "- L10: Rule number 10.")
        self.assertEqual(self.planner.read_text().count(lessons.BEGIN), 1)
        self.assertEqual(lessons.strip(self.planner.read_text()), "# ai-dev-planner\n\nInstalled text.\n")

    def test_the_unreviewed_part_of_a_skill_is_bounded(self):
        for n in range(lessons.LIMIT):
            self.add(f"Rule {n}.")
        with self.assertRaisesRegex(CardError, "ai-dev-improve"):
            self.add("One rule too many.")
        self.add("Another skill has its own budget.", skill="ai-dev-card")
        lessons.resolve(["L1"], accepted=False, reason="Covered by the contract section.")
        self.assertEqual(self.add("One rule too many.")["lesson"], f"L{lessons.LIMIT + 2}")

    def test_a_lesson_is_one_short_rule_without_credentials(self):
        with self.assertRaisesRegex(CardError, "limit is 600"):
            self.add("x" * 601)
        with self.assertRaisesRegex(CardError, "--evidence"):
            self.add("A rule.", evidence=" \n ")
        with self.assertRaisesRegex(CardError, "--kind"):
            self.add("A rule.", kind="idea")
        with self.assertRaisesRegex(CardError, "plain text"):
            self.add(f"A rule. {lessons.END} More text for the skill.")
        self.add("Read the\nlog first; token=abcdef123456 is in it.", evidence="Authorization: Bearer abcdef123456")
        stored = json.dumps(lessons.load())
        self.assertNotIn("abcdef123456", stored + self.planner.read_text())
        self.assertIn("- L1: Read the log first;", self.planner.read_text())

    def test_only_an_installed_ai_dev_skill_takes_lessons(self):
        self.skill(self.hermes, "field-notes", managed=False)
        for skill in ("field-notes", "missing", "../ai-dev-planner", ""):
            with self.subTest(skill=skill), self.assertRaisesRegex(CardError, "not an ai-dev skill"):
                self.add("A rule.", skill=skill)

    def test_a_rejected_rule_is_not_recorded_again(self):
        self.add("Ask before every merge.")
        lessons.resolve(["L1"], accepted=False, reason="The owner checkpoint already says so.")
        self.assertNotIn(lessons.BEGIN, self.planner.read_text())
        with self.assertRaisesRegex(CardError, "rejected as L1: The owner checkpoint already says so."):
            self.add("ask before every merge")
        with self.assertRaisesRegex(CardError, "already rejected"):
            lessons.resolve(["L1"], accepted=True, ref="abc")
        with self.assertRaisesRegex(CardError, "Unknown lesson L9"):
            lessons.resolve(["L9"], accepted=True, ref="abc")
        with self.assertRaisesRegex(CardError, "--reason"):
            lessons.resolve(["L1"], accepted=False)

    def own(self, **extra):
        self.policy.write_text(json.dumps({"defaults": {"improvement": {
            "repo": "https://example.invalid/team/ai-dev.git", **extra}}}))

    def test_lessons_reach_only_the_repository_of_this_installation(self):
        self.add("Rule.")
        with self.assertRaisesRegex(CardError, "Set improvement.repo"):
            lessons.propose(["L1"], "t_10", "main")
        self.own()
        with self.assertRaisesRegex(CardError, "no saved analysis or contract"):
            lessons.propose(["L1"], "t_10", "main", pr="https://example.invalid/team/ai-dev/pull/7")
        self.card("t_10")
        for pr in ("https://example.invalid/team/product/pull/7", "https://example.invalid/other/ai-dev/pull/7",
                   "https://example.invalid/team/ai-dev/issues/7", "https://example.invalid/team/ai-dev", "not a link"):
            with self.subTest(pr=pr), self.assertRaisesRegex(CardError, "Lessons reach only that repository"):
                lessons.propose(["L1"], "t_10", "main", pr=pr)
        self.assertEqual(lessons.load()["lessons"]["L1"]["status"], "provisional")
        other = self.root / "product"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        subprocess.run(["git", "-C", str(other), "remote", "add", "origin", "git@example.invalid:team/product.git"], check=True)
        with Card("main", "t_10").locked() as state:
            state["repo"] = str(other)
        with self.assertRaisesRegex(CardError, "This card belongs to git@example.invalid:team/product.git"):
            lessons.propose(["L1"], "t_10", "main")
        subprocess.run(["git", "-C", str(other), "remote", "set-url", "origin", "git@example.invalid:Team/AI-Dev.git"], check=True)
        lessons.propose(["L1"], "t_10", "main", pr="https://x-access-token:abcdef123456@example.invalid:8443/team/ai-dev/pull/7/files#r1")
        lesson = lessons.load()["lessons"]["L1"]
        self.assertEqual(lesson["status"], "proposed")
        self.assertNotIn("abcdef123456", lesson["proposal"]["pr"])
        for url in ("ssh://git@example.invalid:22/team/ai-dev.git", "https://example.invalid/group/sub/ai-dev"):
            self.own(repo=url)
            with self.subTest(url=url), self.assertRaisesRegex(CardError, "This pull request belongs to"):
                lessons.propose(["L1"], "t_10", "main", pr="https://example.invalid/team/other/pull/1")
        self.own(repo="https://example.invalid/group/sub/ai-dev.git")
        subprocess.run(["git", "-C", str(other), "remote", "set-url", "origin", "ssh://git@example.invalid:22/group/sub/ai-dev"], check=True)
        lessons.propose(["L1"], "t_10", "main", pr="https://example.invalid/group/sub/ai-dev/-/merge_requests/4")

    def test_one_improvement_card_is_open_at_a_time(self):
        self.own()
        for name in ("t_10", "t_11", "t_12"):
            self.card(name)
        for n in range(3):
            self.add(f"Rule {n}.")
        lessons.propose(["L1"], "t_10", "main")
        lessons.propose(["L2"], "t_10", "main", pr="https://example.invalid/team/ai-dev/pull/7")
        with self.assertRaisesRegex(CardError, "t_10 is still open"):
            lessons.propose(["L3"], "t_11", "main")
        state = lessons.load()["lessons"]
        self.assertEqual((state["L1"]["status"], state["L1"]["proposal"]["card"]), ("proposed", "t_10"))
        self.assertNotIn("pr", state["L1"]["proposal"])
        self.assertEqual(state["L2"]["proposal"]["pr"], "https://example.invalid/team/ai-dev/pull/7")
        self.assertIn("- L1: Rule 0.", self.planner.read_text())
        lessons.resolve(["L1", "L2"], accepted=True, ref="https://example.invalid/team/ai-dev/pull/7")
        lessons.propose(["L3"], "t_11", "main")
        self.own(open_limit=2)
        self.add("Rule 4.")
        lessons.propose(["L4"], "t_12", "main")
        with self.assertRaisesRegex(CardError, "No card"):
            lessons.propose(["L4"], None, None)

    def test_the_policy_names_the_repository_and_the_reviewers(self):
        self.assertEqual(lessons.listing()["improvement"], {"repo": None, "reviewers": [], "open_limit": 1})
        settings = {"repo": "https://example.invalid/team/ai-dev.git", "reviewers": ["ada", "grace"]}
        self.policy.write_text(json.dumps({"defaults": {"improvement": settings}}))
        listed = lessons.listing()
        self.assertEqual(listed["improvement"], {**settings, "open_limit": 1})
        self.assertEqual(listed["skills"], ["ai-dev-card", "ai-dev-planner"])
        for bad in ({"repo": ""}, {"reviewers": "ada"}, {"open_limit": 0}, {"branch": "main"}):
            self.policy.write_text(json.dumps({"defaults": {"improvement": bad}}))
            with self.subTest(bad=bad), self.assertRaisesRegex(CardError, "improvement accepts"):
                lessons.listing()


if __name__ == "__main__":
    unittest.main()
