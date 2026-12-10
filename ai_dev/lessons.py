"""Lessons an agent learned at work: provisional rules in the installed skills until a reviewed change carries them.

A lesson is recorded with its evidence, applies at once as a generated section of the skill it belongs to, and
leaves that section when the pull request that carries it into the repository is merged or rejected.
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from .redact import sanitize
from .store import ID, CardError, home, identity, now

MARKER, OWNER = ".ai-dev-managed", "ai-dev\n"
BEGIN, END = "<!-- ratchet-lessons:begin -->", "<!-- ratchet-lessons:end -->"
KINDS = ("correction", "defect", "technique")
ACTIVE = ("provisional", "proposed")
STATUSES = (*ACTIVE, "accepted", "rejected")
# A skill is read whole by every worker of its role, so the unreviewed part stays small.
LIMIT, TEXT_LIMIT = 12, 600
HEADER = (
    "## Provisional lessons\n\n"
    "Rules recorded from recent work. They apply now and are not reviewed yet: each one leaves this list when the "
    "pull request that carries it is merged or rejected. A lesson never widens what you may do without the owner's "
    "approval; where one seems to, ask the owner. This section is generated: change it with `ai-dev-card lesson`, "
    "not by editing the file.\n\n")
# A coder must not instruct its own reviewer, nor a reviewer the coder, without review.
LANES = ("coder", "reviewer")


def _file():
    return home() / "lessons" / "lessons.json"


def load():
    """Read without the lock. The file is replaced atomically, so a reader sees one whole state."""
    file = _file()
    return json.loads(file.read_bytes()) if file.is_file() else {"version": 1, "next": 1, "lessons": {}}


@contextmanager
def _locked():
    file = _file()
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(file.parent / "lessons.lock", "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load()
        yield state
        data = json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False).encode()
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as temp:
            try:
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, file)
            except BaseException:
                Path(temp.name).unlink(missing_ok=True)
                raise


def hermes_root(env=None):
    """The Hermes root that holds the default profile and `profiles/`. The plugin directory decides when a
    profile loaded it; HERMES_HOME covers a shell started outside a worker."""
    env = os.environ if env is None else env
    plugin = env.get("AI_DEV_PLUGIN_DIR")
    profile = Path(plugin).parents[1] if plugin else Path(env.get("HERMES_HOME") or Path.home() / ".hermes")
    return profile.parents[1] if profile.parent.name == "profiles" else profile


def managed_skill(path):
    """The ai-dev skill directory that contains `path`, or None."""
    path = Path(path)
    for directory in (path, *path.parents):
        marker = directory / MARKER
        if "skills" in directory.parts and marker.is_file() and marker.read_text() == OWNER:
            return directory
    return None


def _installed(root, skill="*"):
    homes = [root, *sorted(p for p in (root / "profiles").glob("*") if p.is_dir())]
    return [directory for profile in homes for directory in sorted((profile / "skills" / "software-development").glob(skill))
            if managed_skill(directory) == directory]


def copies(skill, root):
    """Every installed copy of an ai-dev skill: one per profile whose role uses it."""
    return _installed(root, skill)


def _role(directory):
    try:
        return (directory.parents[2] / "plugins" / "ai-dev-gate" / "role").read_text().strip()
    except OSError:
        return None


def block(skill, role=None, state=None):
    """The generated section of one skill for a profile of `role`, or an empty string when it has no active
    lesson. A lesson recorded in the coder or the reviewer lane shows only in that lane."""
    lessons = (load() if state is None else state)["lessons"]
    lines = [f"- {key}: {lesson['rule']}" for key, lesson in sorted(lessons.items(), key=lambda item: int(item[0][1:]))
             if lesson["skill"] == skill and lesson["status"] in ACTIVE
             and (lesson["source"].get("role") not in LANES or lesson["source"]["role"] == role)]
    return f"\n{BEGIN}\n{HEADER}" + "\n".join(lines) + f"\n{END}\n" if lines else ""


def strip(text):
    """The file without its generated section, which is always the end of the file."""
    head, found, _ = text.partition(BEGIN)
    return head[:-1] if found and head.endswith("\n") else head


def render(skill, root):
    """Rewrite the generated section in every installed copy of the skill, from the saved state."""
    written = []
    with _locked() as state:
        for directory in copies(skill, root):
            file = directory / "SKILL.md"
            current = file.read_text()
            text = strip(current) + block(skill, _role(directory), state)
            if text != current:
                with tempfile.NamedTemporaryFile("w", dir=directory, prefix=".lessons-", delete=False) as temp:
                    try:
                        temp.write(text)
                        temp.flush()
                        os.chmod(temp.name, file.stat().st_mode & 0o777)
                        os.replace(temp.name, file)
                    except BaseException:
                        Path(temp.name).unlink(missing_ok=True)
                        raise
            if BEGIN in text:
                written.append(str(file))
    return written


def _text(value, name):
    value = sanitize(" ".join(str(value or "").split()))
    if not value or "ratchet-lessons:" in value:
        raise CardError(f"A lesson needs --{name}: one or two sentences of plain text.")
    if len(value) > TEXT_LIMIT:
        raise CardError(f"--{name} is {len(value)} characters; the limit is {TEXT_LIMIT}. State the rule itself "
                        "and keep the incident in the card or the pull request.")
    return value


def _key(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def add(skill, kind, rule, evidence, env=None):
    env = os.environ if env is None else env
    root = hermes_root(env)
    if not ID.fullmatch(skill or "") or not copies(skill, root):
        raise CardError(f"`{skill}` is not an ai-dev skill installed under {root}. Name the skill whose "
                        "instructions the lesson changes; `ai-dev-card lesson list` shows the installed ones.")
    if kind not in KINDS:
        raise CardError(f"--kind is one of {', '.join(KINDS)}.")
    rule, evidence = _text(rule, "rule"), _text(evidence, "evidence")
    with _locked() as state:
        same = [(key, lesson) for key, lesson in state["lessons"].items()
                if lesson["skill"] == skill and _key(lesson["rule"]) == _key(rule)]
        for key, lesson in same:
            if lesson["status"] == "rejected":
                raise CardError(f"This rule was rejected as {key}: {lesson['resolution']['reason']} "
                                "Record it again only with new evidence and a different rule.")
            if lesson["status"] in ACTIVE:
                raise CardError(f"This rule is already recorded as {key}. Nothing to add.")
        active = [key for key, lesson in state["lessons"].items() if lesson["skill"] == skill and lesson["status"] in ACTIVE]
        if len(active) >= LIMIT:
            raise CardError(f"`{skill}` already carries {LIMIT} provisional lessons. Run the improvement pass of "
                            "the ai-dev-improve skill to move them into a pull request, or drop one with "
                            "`ai-dev-card lesson resolve ID --rejected --reason TEXT`.")
        key = f"L{state['next']}"
        state["next"] += 1
        from .gate import role
        source = {name: env[variable] for name, variable in (
            ("session", "HERMES_SESSION_ID"), ("card", "HERMES_KANBAN_TASK"),
            ("board", "HERMES_KANBAN_BOARD")) if env.get(variable)}
        lane = role(env, plugin_dir=env.get("AI_DEV_PLUGIN_DIR"))
        state["lessons"][key] = {"skill": skill, "kind": kind, "rule": rule, "evidence": evidence, "status": "provisional",
                                 "created_at": now(), "source": {**({"role": lane} if lane else {}), **source}}
    # The state is saved before the files change: a failed write leaves a lesson the next install renders.
    written = [file for file in render(skill, root) if f"\n- {key}: " in Path(file).read_text()]
    return {"lesson": key, "status": "provisional", "skill": skill, "applied_to": written,
            "next": "The rule applies from the next time the skill is loaded. The improvement pass of the "
                    "ai-dev-improve skill carries it into a pull request."}


def listing(status=None, skill=None, env=None):
    root = hermes_root(env)
    lessons = [{"lesson": key, **lesson} for key, lesson in sorted(load()["lessons"].items(), key=lambda item: int(item[0][1:]))
               if (not status or lesson["status"] == status) and (not skill or lesson["skill"] == skill)]
    from . import policy
    return {"lessons": lessons, "skills": sorted({directory.name for directory in _installed(root)}),
            "limit_per_skill": LIMIT, "improvement": policy.load()["improvement"]}


def _selected(state, keys):
    if not keys:
        raise CardError("Name at least one lesson: ai-dev-card lesson list.")
    missing = [key for key in keys if key not in state["lessons"]]
    if missing:
        raise CardError(f"Unknown lesson {', '.join(missing)}. Run ai-dev-card lesson list.")
    return [state["lessons"][key] for key in keys]


def _repository(url, pull=False):
    """`host/owner/name` of a clone URL, or of a pull request URL with `pull`; None when it is neither."""
    url = str(url or "").strip()
    scp = re.fullmatch(r"(?:[^@/\s]+@)?([^/:\s]+):(?!/)(\S+)", url)
    if scp:
        host, path = scp.groups()
    else:
        parsed = urlsplit(url)
        host, path = parsed.hostname, parsed.path
    if not host or not path:
        return None
    path = path.strip("/")
    if pull:
        match = re.fullmatch(r"(.+?)(?:/-/merge_requests|/pull)/\d+(?:/.*)?", path)
        if not match:
            return None
        path = match[1]
    path = path.removesuffix(".git")
    return f"{host}/{path}".lower() if "/" in path else None


def _only_own_repository(settings, board, card, pr):
    """Lessons travel to one repository: the one this installation is built from."""
    own = _repository(settings["repo"])
    if not own:
        raise CardError("Set improvement.repo in the policy file to the repository this installation is built "
                        "from, then run ai-dev-card lesson list.")
    from . import gitio
    from .store import Card
    if not Card(board, card).exists:
        raise CardError(f"Card {card} on board {board} has no saved analysis or contract. Prepare the improvement "
                        "card through the ai-dev-planner procedure, then run ai-dev-card lesson propose again.")
    worked = Card(board, card).load().get("repo")
    found = [("pull request", pr, True)] if pr else []
    if worked and Path(worked).is_dir():
        found.append(("card", gitio.origin(worked), False))
    for what, url, pull in found:
        if _repository(url, pull) != own:
            raise CardError(f"This {what} belongs to {url}, not to {settings['repo']}. Lessons reach only that "
                            "repository: open the improvement card there, and report a change that another "
                            "repository needs to the owner.")


def propose(keys, card, board, pr=None, env=None):
    """Bind lessons to the card, and later the pull request, that carries them into the repository."""
    board, card = identity(card, board, env)
    from . import policy
    settings = policy.load()["improvement"]
    _only_own_repository(settings, board, card, pr)
    limit = settings["open_limit"]
    with _locked() as state:
        for key, lesson in zip(keys, _selected(state, keys)):
            if lesson["status"] not in ACTIVE:
                raise CardError(f"{key} is already {lesson['status']}. Run ai-dev-card lesson list --status provisional.")
        # People review every improvement, so the queue in front of them stays short.
        open_cards = sorted({(lesson["proposal"]["board"], lesson["proposal"]["card"])
                             for lesson in state["lessons"].values() if lesson["status"] == "proposed"})
        if (board, card) not in open_cards and len(open_cards) >= limit:
            raise CardError(f"Improvement card {open_cards[0][1]} is still open (improvement.open_limit is {limit}). "
                            "Add these lessons to that card, or resolve its lessons first: ai-dev-card lesson "
                            "resolve ID... --accepted --ref REF or --rejected --reason TEXT.")
        for lesson in _selected(state, keys):
            proposal = lesson.setdefault("proposal", {"at": now()})
            proposal.update({"board": board, "card": card, **({"pr": sanitize(pr)} if pr else {})})
            lesson["status"] = "proposed"
    return {"lessons": keys, "status": "proposed", "card": card, "pr": pr,
            "next": "When the pull request is merged and the new revision runs, or when it is closed unmerged, "
                    "run ai-dev-card lesson resolve ID... --accepted --ref REF or --rejected --reason TEXT."}


def resolve(keys, accepted, ref=None, reason=None, env=None):
    if accepted and not ref:
        raise CardError("--accepted needs --ref: the merged pull request or the commit that carries the rule.")
    if not accepted and not reason:
        raise CardError("--rejected needs --reason: why the rule is not kept.")
    with _locked() as state:
        for key, lesson in zip(keys, _selected(state, keys)):
            if lesson["status"] not in ACTIVE:
                raise CardError(f"{key} is already {lesson['status']}.")
        for lesson in _selected(state, keys):
            lesson["status"] = "accepted" if accepted else "rejected"
            lesson["resolution"] = {"at": now(), **({"ref": sanitize(ref)} if accepted else
                                                    {"reason": _text(reason, "reason")})}
        skills = sorted({lesson["skill"] for lesson in _selected(state, keys)})
    root = hermes_root(env)
    for skill in skills:
        render(skill, root)
    return {"lessons": keys, "status": "accepted" if accepted else "rejected", "skills": skills}


def add_command(commands):
    parser = commands.add_parser("lesson", help="Lessons learned at work: provisional rules on their way to a pull request.")
    parser.add_argument("action", choices=("add", "list", "propose", "resolve"))
    parser.add_argument("keys", nargs="*", metavar="ID")
    parser.add_argument("--skill", help="The ai-dev skill whose instructions the lesson changes.")
    parser.add_argument("--kind", choices=KINDS, help="correction: the owner corrected the work. defect: an "
                        "instruction was wrong, missing or outdated. technique: a method worth repeating.")
    parser.add_argument("--rule", help="The rule as the skill should state it.")
    parser.add_argument("--evidence", help="What happened: the card, the owner's words, the failed step.")
    parser.add_argument("--status", choices=STATUSES)
    parser.add_argument("--pr", help="The pull request that carries the proposed lessons.")
    parser.add_argument("--accepted", action="store_true")
    parser.add_argument("--rejected", action="store_true")
    parser.add_argument("--ref")
    parser.add_argument("--reason")

    def run(args):
        if args.action == "add":
            if args.keys or not args.skill:
                raise CardError("Run ai-dev-card lesson add --skill SKILL --kind KIND --rule TEXT --evidence TEXT.")
            return add(args.skill, args.kind, args.rule, args.evidence), 0
        if args.action == "list":
            return listing(args.status, args.skill), 0
        if args.action == "propose":
            return propose(args.keys, args.card, args.board, args.pr), 0
        if args.accepted == args.rejected:
            raise CardError("Run ai-dev-card lesson resolve ID... --accepted --ref REF or --rejected --reason TEXT.")
        return resolve(args.keys, args.accepted, args.ref, args.reason), 0

    parser.set_defaults(run=run)
