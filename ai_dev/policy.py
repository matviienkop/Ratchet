"""Operator-owned settings: checks, budgets and review rules per repository."""

import json
import os
from pathlib import Path
import re

from .store import CardError, home
from . import release, review_routes

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
STAGES = ("pre_review", "post_review")
SYSTEM_FILE = Path("/etc/ai-dev/policy.json")
OPENAI_PANEL = {"name": "openai-astra", "model": "gpt-6-astra", "output": "hermes-usage",
                "focus": "Trace user-visible contracts, callers, compatibility and test assertions.",
                "argv": ["hermes", "--safe-mode", "--provider", "openai-codex", "-m", "gpt-6-astra",
                         "--reasoning", "medium", "-t", "file"]}
CLAUDE_PANEL = {"name": "anthropic-opus", "model": "claude-opus-5-5", "output": "claude-json",
                "focus": "Trace failure paths, state, concurrency, permissions and recovery.",
                "argv": ["claude", "-p", "--safe-mode", "--restricted", "--strict-mcp-config",
                         "--tools", "Read,Grep,Glob", "--no-session-persistence", "--model",
                         "claude-opus-5-5", "--effort", "medium", "--output-format", "json"]}
def peer(primary, model):
    return {"model": model, "output": primary["output"], "tier": "frontier",
            "argv": [model if arg == primary["model"] else arg for arg in primary["argv"]]}


OPENAI_PANEL["fallbacks"] = [peer(CLAUDE_PANEL, "claude-fable-5-2"), peer(OPENAI_PANEL, "gpt-6.2-sol")]
CLAUDE_PANEL["fallbacks"] = [peer(OPENAI_PANEL, "gpt-6.2-astra"), peer(OPENAI_PANEL, "gpt-6.2-sol")]


def openrouter_model(model):
    """The OpenRouter ID of a subscription model, or None when OpenRouter has no fixed name for it."""
    claude = re.fullmatch(r"claude-([a-z]+)-(\d+)-(\d+)", model or "")
    if claude:
        return f"anthropic/claude-{claude.group(1)}-{claude.group(2)}.{claude.group(3)}"
    return f"openai/{model}" if re.fullmatch(r"gpt-[0-9][0-9.]*-[a-z]+", model or "") else None


def through_openrouter(route):
    model = openrouter_model(route.get("model"))
    if not model:
        return None
    argv = ["hermes", "--safe-mode", "--provider", "openrouter", "-m", model, "--reasoning", "medium", "-t", "file"]
    return {"model": model, "output": "hermes-usage", "provider": "openrouter",
            "tier": route.get("tier", "frontier"), "argv": argv}


def with_openrouter(member):
    """Follow every route of a slot with the same model through OpenRouter."""
    if (not isinstance(member, dict) or member.get("provider") == "openrouter"
            or not isinstance(member.get("fallbacks", []), list)
            or not all(isinstance(f, dict) for f in member.get("fallbacks", []))):
        return member
    chain = []
    for route in (member, *member.get("fallbacks", [])):
        if route is not member:
            chain.append(route)
        alternate = None if route.get("provider") == "openrouter" else through_openrouter(route)
        if alternate and alternate["model"] not in {r["model"] for r in member.get("fallbacks", [])}:
            chain.append(alternate)
    return {**member, "fallbacks": chain}
DEFAULTS = {
    "project": None,
    "target_branch": None,
    "checks": [],
    "check_timeout": 900,
    "base_probe": True,
    "preflight": None,
    "require_task_analysis": False,
    "max_defect_failures": 5,
    "max_attempts": 5,
    "delivery": "local",
    "release": None,
    "pr_ci": None,
    "require_scenario_evidence": True,
    "improvement": {"repo": None, "reviewers": [], "open_limit": 1},
    "review": {"max_rounds": 5, "author_model": None, "primary_model": None, "reviewer": "reviewer", "panel": [OPENAI_PANEL, CLAUDE_PANEL], "panel_required": True,
               "openrouter": False, "panel_timeout": 1200, "max_prompt_bytes": 400_000, "confirm_timeout": 600, "reproduction_adapter": []},
}


def policy_file():
    """A root-owned file wins, so a worker running as the service account cannot relax it."""
    override = os.environ.get("AI_DEV_POLICY")
    if override:
        return Path(override)
    return SYSTEM_FILE if SYSTEM_FILE.is_file() else home() / "policy.json"


def validate_checks(checks, where):
    if not isinstance(checks, list):
        raise CardError(f"{where}: checks must be a list.")
    seen = set()
    for check in checks:
        if not isinstance(check, dict) or set(check) - {"name", "argv", "timeout", "stage", "stand"}:
            raise CardError(f"{where}: a check accepts name, argv, timeout, stage and stand.")
        name, argv = check.get("name"), check.get("argv")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in seen:
            raise CardError(f"{where}: each check needs a unique lowercase name.")
        seen.add(name)
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise CardError(f"{where}: check {name} needs argv as a nonempty list of strings.")
        if check.get("stage", "pre_review") not in STAGES:
            raise CardError(f"{where}: check {name} stage must be one of {', '.join(STAGES)}.")
        timeout = check.get("timeout")
        if timeout is not None and (type(timeout) is not int or timeout < 1):
            raise CardError(f"{where}: check {name} timeout must be a positive integer.")
        stand = check.get("stand")
        if stand is not None and (not isinstance(stand, str) or not NAME.fullmatch(stand)):
            raise CardError(f"{where}: check {name} has an invalid stand name.")
    return checks


def merge(base, extra):
    result = dict(base)
    for key, value in extra.items():
        result[key] = merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def pr_ci_workflows():
    """OWNER/REPO in lowercase -> the workflow `pr_ci` checks there, over `defaults` and every repository entry."""
    try:
        raw = json.loads(policy_file().read_bytes())
    except (OSError, ValueError):
        return {}
    entries = [raw.get("defaults"), *(raw.get("repos") or {}).values()] if isinstance(raw, dict) else []
    rules = [entry.get("pr_ci") for entry in entries if isinstance(entry, dict)]
    return {rule["repository"].lower(): rule.get("ci_workflow") for rule in rules
            if isinstance(rule, dict) and isinstance(rule.get("repository"), str)}


def load(repo=None, origin=None):
    """Defaults, then the file's `defaults`, then the entry for this repository path or origin URL."""
    path = policy_file()
    try:
        raw = json.loads(path.read_bytes())
    except FileNotFoundError:
        raw = {}
    except ValueError as error:
        raise CardError(f"Policy file {path} is not valid JSON: {error}") from error
    if not isinstance(raw, dict) or set(raw) - {"defaults", "repos"}:
        raise CardError(f"Policy file {path} accepts only `defaults` and `repos`.")
    result = merge(DEFAULTS, raw.get("defaults") or {})
    repos = raw.get("repos") or {}
    for key in (origin, str(repo) if repo else None):
        if key and isinstance(repos.get(key), dict):
            result = merge(result, repos[key])
    unknown = set(result) - set(DEFAULTS)
    if unknown:
        raise CardError(f"Policy file {path} has unknown settings: {', '.join(sorted(unknown))}.")
    if result["release"] is not None:
        release.validate(result["release"])
    if result["pr_ci"] is not None:
        release.validate_pr_ci(result["pr_ci"])
    if type(result["require_task_analysis"]) is not bool:
        raise CardError("Set require_task_analysis to true or false in project policy; run ai-dev-card doctor.")
    if type(result["require_scenario_evidence"]) is not bool:
        raise CardError("Set require_scenario_evidence to true or false in the policy, then run ai-dev-card doctor.")
    improvement = result["improvement"]
    if (not isinstance(improvement, dict) or set(improvement) != set(DEFAULTS["improvement"])
            or not (improvement["repo"] is None or (isinstance(improvement["repo"], str) and improvement["repo"].strip()))
            or not isinstance(improvement["reviewers"], list)
            or not all(isinstance(r, str) and r.strip() for r in improvement["reviewers"])
            or type(improvement["open_limit"]) is not int or improvement["open_limit"] < 1):
        raise CardError(f"Policy file {path}: improvement accepts repo (a repository URL), reviewers (a list of "
                        "names) and open_limit (a positive integer); run ai-dev-card doctor.")
    from .preflight import validate as validate_preflight
    validate_preflight(result["preflight"])
    validate_checks(result["checks"], f"Policy file {path}")
    review = result["review"] = dict(result["review"])
    if set(review) - set(DEFAULTS["review"]):
        raise CardError(f"Policy file {path} has unknown review settings.")
    adapter = review["reproduction_adapter"]
    if (not isinstance(adapter, list) or any(not isinstance(a, str) or not a for a in adapter)
            or (adapter and not Path(adapter[0]).is_absolute())):
        raise CardError("review.reproduction_adapter needs an absolute executable and optional arguments; run ai-dev-card doctor.")
    for key in ("max_rounds", "panel_timeout", "max_prompt_bytes", "confirm_timeout"):
        if type(review[key]) is not int or review[key] < 1:
            raise CardError(f"Policy file {path}: review.{key} must be a positive integer.")
    for key in ("check_timeout", "max_defect_failures", "max_attempts"):
        if type(result[key]) is not int or result[key] < 1:
            raise CardError(f"Policy file {path}: {key} must be a positive integer.")
    for key in ("author_model", "primary_model"):
        if review[key] is not None and (not isinstance(review[key], str) or not review[key].strip()):
            raise CardError(f"Policy file {path}: review.{key} must be a model ID.")
    if not isinstance(review["reviewer"], str) or not NAME.fullmatch(review["reviewer"]):
        raise CardError(f"Policy file {path}: review.reviewer must name a profile.")
    if not isinstance(review["panel"], list) or type(review["panel_required"]) is not bool:
        raise CardError(f"Policy file {path}: review.panel needs a list and panel_required a boolean.")
    if type(review["openrouter"]) is not bool:
        raise CardError(f"Policy file {path}: review.openrouter must be true or false.")
    if review["openrouter"]:
        review["panel"] = [with_openrouter(m) for m in review["panel"]]
    if review["panel_required"] and len(review["panel"]) != 2:
        raise CardError(f"Policy file {path}: strict review requires two independent panel commands; remove the old single-reviewer panel override.")
    seen = {review["reviewer"]}
    for member in review["panel"]:
        if (not isinstance(member, dict) or set(member) - {"name", "argv", "output", "model", "provider", "focus", "tier", "fallbacks"}
                or not isinstance(member.get("name"), str) or not NAME.fullmatch(member["name"])
                or ("focus" in member and not isinstance(member["focus"], str))
                or ("model" in member and (not isinstance(member["model"], str) or not member["model"].strip()))
                or not isinstance(member.get("argv"), list) or not member["argv"]
                or not all(isinstance(a, str) and a for a in member["argv"])
                or member.get("output", "json") not in ("json", "claude-json", "hermes-usage")):
            raise CardError(f"Policy file {path}: a panel reviewer needs name, argv and optional output (json or claude-json).")
        if review["panel_required"] and (not member.get("model") or member.get("output") not in ("claude-json", "hermes-usage")):
            raise CardError(f"Policy file {path}: strict panel reviewers need a pinned model and a runtime usage receipt.")
        review_routes.validate(member)
        if member["name"] in seen:
            raise CardError(f"Policy file {path}: reviewer identities must be distinct.")
        seen.add(member["name"])
    if review["panel_required"] and len({review_routes.identity(m["model"]) for m in review["panel"]}) != 2:
        raise CardError("Strict review requires two distinct primary model identities.")
    result["source"] = str(path)
    return result
