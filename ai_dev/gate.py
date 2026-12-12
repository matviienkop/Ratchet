"""Policy for the board tools: a card moves only when the evidence for its current tree exists."""

import os
from pathlib import Path
import re

from . import gitio, policy as policies, release, review, verify, findings, recovery
from .store import ID, Card, CardError, identity

ROLES = ("planner", "coder", "reviewer")
BOARD_TOOLS = ("kanban_request_review", "kanban_complete", "kanban_request_changes")
# The same three transitions exist on the Hermes command line, where no hook sees their arguments.
CLI_TRANSITION = re.compile(r"\bhermes\b[^\n;&|]*?\bkanban(?:\s+--board(?:\s+|=)\S+)?\s+(complete|request-review|request-changes)\b")


def role(env=None, plugin_dir=None):
    """The lane this profile works in. The `role` file the installer wrote next to the plugin decides;
    AI_DEV_ROLE is only a fallback, because a worker inherits its parent's environment."""
    env = os.environ if env is None else env
    value = None
    if plugin_dir:
        try:
            value = (Path(plugin_dir) / "role").read_text().strip()
        except OSError:
            value = None
    value = value or env.get("AI_DEV_ROLE")
    return value if value in ROLES else None


SKILL_TOOLS = ("skill_manage", "write_file", "patch")
_PATCHED_FILE = re.compile(r"^\*\*\* (?:(?:Update|Add|Delete) File|Move to): (.+)$", re.M)


def skill_edit(tool_name, args, plugin_dir):
    """Refuse an edit of an installed ai-dev skill: the next install replaces it. The lesson is recorded instead.
    Applies in every lane and outside cards, because the review Hermes runs after a turn edits skills too."""
    if tool_name not in SKILL_TOOLS or not plugin_dir:
        return None
    from . import lessons
    args = args or {}
    if tool_name == "skill_manage":
        operations = args.get("operations") if isinstance(args.get("operations"), list) else [args]
        names = {str(op.get("name") or "").rsplit("/", 1)[-1] for op in operations if isinstance(op, dict)}
        root = lessons.hermes_root({"AI_DEV_PLUGIN_DIR": str(plugin_dir)})
        skills = sorted(name for name in names if ID.fullmatch(name) and lessons.copies(name, root))
    else:
        paths = [args.get("path"), *_PATCHED_FILE.findall(str(args.get("patch") or ""))]
        found = {lessons.managed_skill(Path(path.strip()).expanduser()) for path in paths
                 if isinstance(path, str) and Path(path.strip()).expanduser().is_absolute()}
        skills = sorted(directory.name for directory in found if directory)
    if not skills:
        return None
    return (f"ai-dev gate: `{skills[0]}` is installed from the ai-dev repository, so an edit here is replaced at the "
            f"next start. Record the lesson with ratchet_lesson(skill=\"{skills[0]}\", kind=..., rule=..., "
            "evidence=...) or `ai-dev-card lesson add`: it applies at once as a provisional rule and reaches the "
            "repository through a reviewed pull request. Do not recreate the skill under another name.")


NATIVE_CONTRACT = re.compile(r"(?:https://github\.com/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/pull/\d+)?")
CLI_KANBAN = re.compile(r"\bhermes\b[\s\S]*?\bkanban\b")
CLI_CONTRACT = re.compile(r"--completion-contract(?:\s+|=)[\"']?([^\s\"';&|]+)")


def completion_contract(tool_name, args):
    """Refuse a native pull-request contract for a repository whose policy has `pr_ci`.

    Hermes completes such a card only on repository-required status checks, answers `missing` where the
    branch has none, and cannot change the contract of an existing card. `pr_ci` already checks the named
    workflow on the exact head, so the card is created `local-only`."""
    args = args if isinstance(args, dict) else {}
    if tool_name == "kanban_create":
        values = [args.get("completion_contract")]
    elif tool_name == "terminal":
        # Every contract named in the command: a title may hold `;` or `&`, and one line may create two cards.
        command = str(args.get("command") or "")
        values = CLI_CONTRACT.findall(command) if CLI_KANBAN.search(command) else []
    else:
        return None
    workflows = policies.pr_ci_workflows() if any(isinstance(value, str) for value in values) else {}
    for value in values:
        match = NATIVE_CONTRACT.fullmatch(value) if isinstance(value, str) else None
        workflow = workflows.get(match[1].lower()) if match else None
        if workflow:
            break
    else:
        return None
    return (f"ai-dev gate: the policy checks `{workflow}` on the pull request head of {match[1]} (`pr_ci`), and that "
            "is the completion evidence for this repository. Create the card with completion_contract=\"local-only\". "
            "The native OWNER/REPO contract passes only on repository-required status checks, and Hermes cannot "
            "change it on an existing card.")


def decide(tool_name, args, env=None, lane=None):
    """None lets the call through. A string blocks it and tells the worker what to do instead."""
    env = os.environ if env is None else env
    task = env.get("HERMES_KANBAN_TASK")
    if not task or lane not in ("coder", "reviewer"):
        return None
    if tool_name == "terminal":
        moved = CLI_TRANSITION.search(str((args or {}).get("command") or ""))
        if not moved:
            return None
        return (f"ai-dev gate: `hermes kanban {moved[1]}` from the terminal skips the evidence check. Use the board "
                f"tool kanban_{moved[1].replace('-', '_')} instead.")
    if tool_name not in BOARD_TOOLS:
        return None
    target = (args or {}).get("task_id")
    if target and target != task:
        return None
    try:
        return _coder(tool_name, env) if lane == "coder" else _reviewer(tool_name, env, args or {})
    except CardError as error:
        return f"ai-dev gate: {error}"
    except Exception as error:  # A policy that cannot be evaluated must not wave the call through.
        return f"ai-dev gate could not evaluate this call ({type(error).__name__}: {error}). Run `ai-dev-card status`."


def _card(env):
    board, card = identity(env=env)
    workspace = env.get("HERMES_KANBAN_WORKSPACE")
    if not workspace:
        raise CardError("This card has no workspace. Coding cards need a worktree workspace.")
    workspace = gitio.repo_root(workspace)
    settings = policies.load(repo=gitio.main_repo(workspace), origin=gitio.origin(workspace))
    state = Card(board, card).load()
    if state["contract"]:
        verify.scenario_evidence(state["contract"], settings)
        from . import intake
        problem = intake.issue(state, settings, workspace)
        if problem:
            raise CardError(problem)
        from .preflight import issue
        problem = issue(state, settings)
        if problem:
            raise CardError(problem)
    return state, settings, gitio.snapshot(workspace)


def _attribution(env, state):
    """Commits go out under the one configured identity, with no line that credits another agent, model or tool."""
    workspace = gitio.repo_root(env["HERMES_KANBAN_WORKSPACE"])
    problems = gitio.attribution(workspace, state["base"]) if state.get("base") else []
    if not problems:
        return None
    return ("ai-dev gate: " + "; ".join(problems[:4]) + ". Commit under the git identity configured for this "
            "account and write no Co-authored-by line yourself. Rewrite the card's commits, for example `git rebase "
            f"{state['base'][:12]} --exec 'git commit --amend --no-edit --reset-author'`, edit a message that "
            "carries such a line, then push the branch with `--force-with-lease`.")


def _coder(tool_name, env):
    if tool_name == "kanban_complete":
        return ("ai-dev gate: a coding card finishes through review. Run `ai-dev-card verify`, then call "
                "kanban_request_review.")
    if tool_name == "kanban_request_changes":
        return "ai-dev gate: only the reviewer returns a card for changes."
    state, settings, tree = _card(env)
    if not state["contract"]:
        return ("ai-dev gate: this card has no contract. Run `ai-dev-card contract set --file FILE`, then "
                "`ai-dev-card verify`.")
    issue = review.repair_tree_issue(state, tree)
    if issue:
        return "ai-dev gate: " + issue
    for kind in ("verification", "review"):
        issue = recovery.correction_issue(state, settings, kind)
        if issue:
            return "ai-dev gate: " + issue
    rnd = state["rounds"][-1] if state["rounds"] else {}
    if rnd.get("tree") == tree and rnd.get("outcome") in ("changes", "owner") and not review.pending_supersession(state):
        return "ai-dev gate: this candidate already failed review. Apply the diagnosed correction and run ai-dev-card verify."
    if verify.passing_receipt(state, settings, tree, "pre_review"):
        return _attribution(env, state)
    last = verify.last_for(state, tree, "pre_review", settings)
    if last and not last["passed"]:
        return (f"ai-dev gate: the last verification of this tree ended as {last['result']}. Run "
                "`ai-dev-card recover verification` and complete the diagnosis before retrying; "
                "for an environment failure see `ai-dev-card status`.")
    return ("ai-dev gate: no passing verification exists for the working tree as it is now. Run "
            "`ai-dev-card verify` and request review only after it passes.")


def _reviewer(tool_name, env, args):
    if tool_name == "kanban_request_review":
        return "ai-dev gate: a reviewer ends with kanban_complete, kanban_request_changes or kanban_block."
    state, settings, tree = _card(env)
    if review.pending_supersession(state):
        return ("ai-dev gate: the historical review verdict is not actionable after evidence supersession. "
                "Run `ai-dev-card verify`, then open a fresh round with `ai-dev-card review brief`.")
    rnd = state["rounds"][-1] if state["rounds"] else None
    if not rnd or rnd["tree"] != tree or rnd["outcome"] is None:
        return ("ai-dev gate: this tree has no settled review round. Run `ai-dev-card review brief`, run "
                "`ai-dev-card review panel`, confirm blocker candidates and run `ai-dev-card review settle`.")
    issue = review.independent_evidence(state, settings["review"], rnd)
    if issue:
        return "ai-dev gate: " + issue
    outcome = rnd["outcome"]
    post_checks = verify.checks_for(settings, state["contract"], "post_review")
    post_passed = not post_checks or verify.passing_receipt(state, settings, tree, "post_review")
    post_last = verify.last_for(state, tree, "post_review", settings) if post_checks else None
    post_defect = post_checks and verify.post_review_defect(state, settings, tree)
    if tool_name == "kanban_request_changes":
        for kind in ("verification", "review"):
            issue = recovery.correction_issue(state, settings, kind)
            if issue:
                return "ai-dev gate: " + issue
        if outcome == "changes" or (outcome == "accept" and post_defect):
            return None
        if outcome == "accept":
            late = any((e["status"] == "confirmed" and e.get("sources")) or findings.inline_pending(e) for e in state["ledger"].values())
            if late:
                if any(r["tree"] == tree and r.get("run") == (env.get("HERMES_KANBAN_RUN_ID") or env.get("HERMES_SESSION_ID")) for r in state.get("late_returns", [])):
                    return None
                return "ai-dev gate: record the bounded late return with ai-dev-card finding return --reason TEXT."
            return "ai-dev gate: the round settled as accept, no blocker is confirmed. Call kanban_complete."
        return "ai-dev gate: the review round cap is reached. Run ai-dev-card recover review."
    if outcome != "accept":
        return (f"ai-dev gate: the round settled as {outcome}, not accept. "
                + ("Call kanban_request_changes with the fix brief." if outcome == "changes"
                   else "Run ai-dev-card recover review for the next action."))
    if post_passed:
        if not verify.passing_receipt(state, settings, tree, "pre_review"):
            return "ai-dev gate: current pre-review checks have no passing receipt. Run ai-dev-card verify."
        issue = findings.completion_issue(state)
        if issue:
            return "ai-dev gate: " + issue
        board, task = identity(env=env)
        verify.manual_evidence(Card(board, task), state, tree)
        rule = release.selected(state["contract"], settings)
        if rule:
            receipt = state.get("release_receipt") or {}
            if receipt.get("tree") != tree or receipt.get("rule") != rule:
                return ("ai-dev gate: this card ends at verified package publication. Follow its approved merge "
                        "and publish procedure, then run " + release.CHECK)
            if (args.get("metadata") or {}).get("published_pr") != receipt["pr"]:
                return "ai-dev gate: call kanban_complete with metadata.published_pr=" + receipt["pr"]
        elif settings["delivery"] == "pr" and settings.get("pr_ci"):
            release.require_pr_ci(state, settings, tree, (args.get("metadata") or {}).get("published_pr"))
        return None
    if post_defect:
        return ("ai-dev gate: a post-review check failed on this change. Call kanban_request_changes(reason=...) "
                "with the failing check and its log.")
    if post_last:
        return ("ai-dev gate: post-review checks could not run cleanly (environment). Repair it and run "
                "`ai-dev-card verify --stage post_review` again. Follow the recovery section of the ai-dev-card skill.")
    return "ai-dev gate: post-review checks have not passed on this tree. Run `ai-dev-card verify --stage post_review`."
