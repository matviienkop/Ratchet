"""Pinned review peers, independent model identities and trusted runner errors."""
import json
import re

from .store import CardError

PROVIDERS = {"hermes-usage": "openai-codex", "claude-json": "anthropic"}
EXTERNAL = {"quota", "auth", "provider_unavailable", "provider_refused"}
TIERS = ("standard", "advanced", "frontier")


class AttestationError(ValueError):
    """The runner could not prove which model reviewed the candidate."""


class ProviderUnavailable(Exception):
    """The pinned provider did not serve the review; the runner answered through another one."""


def identity(model):
    name = re.sub(r"-\d+[km]$", "", (model or "").strip().lower())
    name = name.removesuffix("[1m]").rsplit("/", 1)[-1]
    gpt = re.fullmatch(r"gpt-[0-9]+(?:\.[0-9]+)*-(astra|sol|terra|luna)(?:-.*)?", name)
    claude = re.fullmatch(r"claude-(opus|fable|sonnet|haiku)(?:-.*)?", name)
    return (gpt or claude).group(1) if gpt or claude else name


VENDORS = {"astra": "openai", "sol": "openai", "terra": "openai", "luna": "openai",
           "opus": "anthropic", "fable": "anthropic", "sonnet": "anthropic", "haiku": "anthropic"}


def vendor(model, provider):
    """Who trains the model. OpenRouter and other gateways serve other vendors' models."""
    return VENDORS.get(identity(model), provider)


def same_route(a, b):
    """Routes and recorded attempts match on model and provider; one model may run on several providers."""
    return a.get("model") == b.get("model") and provider(a) == provider(b)


def authors(state, config):
    result = {identity(e["model"]) for e in state["log"]
              if e.get("event") in {"worker.model", "model.attempt"} and e.get("lane") == "coder" and e.get("model")}
    if config.get("author_model"):
        result.add(identity(config["author_model"]))
    return result


def provider(route):
    """The provider a route is pinned to: explicit, or implied by its runtime receipt format."""
    return route.get("provider") or PROVIDERS.get(route.get("output"))


def routes(member):
    # A peer without its own provider inherits the one implied by its output, not the primary's.
    return [member, *[{**{k: v for k, v in member.items() if k != "provider"}, **peer}
                      for peer in member.get("fallbacks", [])]]


def _check_provider(route):
    pinned = route.get("provider")
    if pinned is not None and (not isinstance(pinned, str) or not pinned.strip()):
        raise CardError("A review route provider must be a provider name.")
    if route.get("output") == "claude-json" and provider(route) != "anthropic":
        raise CardError("A Claude Code review route runs on provider anthropic; use hermes-usage for another provider.")
    argv = route.get("argv") if isinstance(route.get("argv"), list) else []
    if route.get("output") != "hermes-usage":
        return
    named = None
    for index, arg in enumerate(argv):
        if arg == "--provider" and index + 1 < len(argv):
            named = argv[index + 1]
        elif isinstance(arg, str) and arg.startswith("--provider="):
            named = arg.split("=", 1)[1]
    is_hermes = bool(argv) and isinstance(argv[0], str) and argv[0].rsplit("/", 1)[-1] == "hermes"
    if (named or (pinned and is_hermes)) and named != provider(route):
        raise CardError(f"Review route {route.get('model')} must run Hermes with --provider {provider(route)}.")


def validate(member):
    tier = member.get("tier", "frontier")
    peers = member.get("fallbacks", [])
    if tier not in TIERS or not isinstance(peers, list):
        raise CardError("Review tier must be standard, advanced or frontier, and fallbacks must be a list.")
    _check_provider(member)
    # The same model may be listed again on another provider; a model is never listed twice on one provider.
    seen = {(identity(member.get("model")), provider(member))}
    for index, peer in enumerate(peers):
        if not isinstance(peer, dict) or set(peer) - {"provider"} != {"model", "output", "tier", "argv"}:
            raise CardError("A fallback must pin model, output, tier, argv and an optional provider.")
        _check_provider(peer)
        route = {**{k: v for k, v in member.items() if k != "provider"}, **peer}
        if (not isinstance(peer["model"], str) or not peer["model"].strip()
                or peer["output"] not in PROVIDERS or (identity(peer["model"]), provider(route)) in seen
                or (index == 0 and provider(route) == provider(member)) or peer["tier"] not in TIERS
                or TIERS.index(peer["tier"]) < TIERS.index(tier)
                or not isinstance(peer["argv"], list) or not peer["argv"]
                or not all(isinstance(a, str) and a for a in peer["argv"])):
            raise CardError("A fallback must pin a peer of equal or higher tier and its command, not repeat a model on "
                            "the same provider, and the first fallback must use another provider.")
        seen.add((identity(peer["model"]), provider(route)))


def _sdk_model_rejected(line, model):
    prefix = "[claude-code:unrecognized_model] "
    if not line.startswith(prefix):
        return False
    try:
        detail = json.loads(line[len(prefix):])
    except ValueError:
        return False
    return (isinstance(detail, dict) and isinstance(model, str)
            and detail.get("model") == model and detail.get("query_source") == "sdk")


def reserve(state, config, rnd, member, reserved):
    entry = rnd["panel"].get(member["name"], {})
    error_class = entry.get("error_class")
    if (error_class == "process_failure" and entry.get("status") == "unavailable"
            and entry.get("provider") == "anthropic"
            and any(provider(r) == "anthropic" and r["output"] == "claude-json" and r["model"] == entry.get("model")
                    for r in routes(member))):
        # Apply the same rule to exact runner receipts already saved before this fix.
        saved = re.fullmatch(r"exit [1-9][0-9]*: (.+)", entry.get("reason", ""))
        if saved and _sdk_model_rejected(saved.group(1), entry.get("model")):
            error_class = "provider_unavailable"
    if error_class not in EXTERNAL | {"identity_conflict"}:
        return None
    # Another slot's models stay excluded by family; this slot may retry its own model through another provider.
    name = member["name"]
    used = reserved | authors(state, config) | {identity(m.get("model")) for m in config["panel"] if m["name"] != name}
    tried = {(identity(member.get("model")), provider(member))}
    previous_provider = entry.get("provider") if error_class in EXTERNAL else None
    # A gateway serving a refused model applies the vendor's own filter; the slot asks other models from then on.
    refused = [entry, *rnd.get("panel_attempts", {}).get(name, [])]
    used.update(identity(a.get("model") or (a.get("runtime") or {}).get("model"))
                for a in refused if a.get("error_class") == "provider_refused")
    for slot, history in rnd.get("panel_attempts", {}).items():
        for attempt in history:
            if slot != name or not attempt.get("provider"):
                used.add(identity(attempt["model"]))
            else:
                tried.add((identity(attempt["model"]), attempt["provider"]))
    for slot, lane in rnd["panel"].items():
        model = lane.get("runtime", {}).get("model") or (lane.get("model") if slot == name else None)
        if slot != name:
            used.add(identity(lane.get("runtime", {}).get("model")))
        elif model:
            tried.add((identity(model), lane.get("runtime", {}).get("provider") or lane.get("provider")))
    return next((r for r in routes(member)[1:] if identity(r["model"]) not in used
                 and (identity(r["model"]), provider(r)) not in tried
                 and provider(r) != previous_provider), None)


def excused(state, config, rnd, member):
    """A slot whose last route failed outside the candidate and that has no approved peer left to try."""
    entry = rnd["panel"].get(member["name"], {})
    return (entry.get("status") == "unavailable" and entry.get("error_class") in EXTERNAL
            and reserve(state, config, rnd, member, set()) is None)


def runner_failure(done, member, usage):
    """Only runner stderr or an explicitly unsuccessful runtime envelope can authorize fallback."""
    body = done.stderr.decode(errors="replace") if done.returncode else ""
    failed = bool(done.returncode)
    try:
        envelope = (json.loads(usage.read_bytes()) if member.get("output") == "hermes-usage"
                    else json.loads(done.stdout) if member.get("output") == "claude-json" else {})
        if isinstance(envelope, dict) and (envelope.get("is_error") is True or envelope.get("failed") is True):
            failed = True
            body += " " + str(envelope.get("error") or envelope.get("failure") or envelope.get("error_message") or "")
            # Claude may put the CLI's own API error in the result field. Ordinary model
            # prose, including an unsuccessful max-turns result, is never an outage receipt.
            driver_error = envelope.get("result")
            if (member.get("output") == "claude-json" and isinstance(driver_error, str)
                    and re.match(r"^(?:API Error:|API Error [45]|You've hit your limit|Not logged in)", driver_error, re.I)):
                body += " " + driver_error
    except (ValueError, OSError):
        pass
    if not failed:
        return None
    if done.returncode and member.get("output") == "claude-json":
        for line in done.stderr.decode(errors="replace").splitlines():
            if _sdk_model_rejected(line, member.get("model")):
                return "provider_unavailable", f"provider_unavailable (exit {done.returncode}): {line[-350:]}"
    for kind, pattern in (
        # The provider declined this request. Another provider judges it by its own rules.
        ("provider_refused", r"content_policy_blocked|safety filter (?:refused|rejected)|content was flagged|content.policy.violation"),
        ("quota", r"\b(?:402|429)\b|rate.limit|quota|usage.limit|credit balance|insufficient.credits|payment.required|limit reached|hit your limit"),
        ("auth", r"\b(?:401|403)\b|unauthenticated|invalid.api.key|not logged in|authentication.error|token.expired|expired.token|invalid.bearer.token"),
        ("provider_unavailable", r"\b(?:500|502|503|504)\b|overloaded|model.not.found|service.unavailable|model.{0,60}(?:unavailable|does not exist)|not a valid model id|connection refused"),
    ):
        if re.search(pattern, body, re.I):
            return kind, f"{kind} (exit {done.returncode}): {body[-350:].strip()}"
    return "process_failure", f"exit {done.returncode}: {body[-350:].strip()}"
