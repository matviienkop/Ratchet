#!/usr/bin/env python3
"""Apply container configuration without replacing persistent runtime state."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import sys

sys.path.insert(0, "/opt/hermes")
import hermes_yaml as yaml

DATA = Path("/opt/data")
# Sections the environment owns whole: keys dropped from it must not survive in config.yaml on the volume.
OWNED = ("mcp_servers",)


def object_env(name):
    try:
        value = json.loads(os.environ.get(name, "{}"))
    except ValueError:
        raise ValueError(f"{name} must contain a JSON object") from None
    if not isinstance(value, dict):
        raise ValueError(f"{name} must contain a JSON object")
    return value


def merge(base, overlay):
    result = dict(base)
    for key, value in overlay.items():
        result[key] = merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def review_tools(config):
    """Tools the review Hermes runs after a turn may call besides its own. That review cannot edit an
    installed ai-dev skill, so it records the lesson instead."""
    section = config.get("auxiliary")
    section = section.get("background_review") if isinstance(section, dict) else None
    tools = section.get("extra_tools") if isinstance(section, dict) else None
    return list(dict.fromkeys([*(tools if isinstance(tools, list) else []), "ratchet_lesson"]))


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def persistent_path(name, default):
    path = Path(os.environ.get(name, default)).expanduser()
    if not path.is_absolute() or not path.resolve().is_relative_to(DATA.resolve()):
        raise ValueError(f"{name} must point inside /opt/data; move its data onto the persistent volume")
    return path


def git_identity(names):
    """The one identity commits go out under, for every place git looks for it.

    Hermes runs a profile's git with HOME set to the profile's own `home` directory, so an identity in
    /opt/data/.gitconfig alone is invisible to a worker and to the review gate of its lane."""
    name, email = (os.environ.get(key, "").strip() for key in ("RATCHET_GIT_NAME", "RATCHET_GIT_EMAIL"))
    if not name and not email:
        return []
    if not name or not email:
        raise ValueError("Set RATCHET_GIT_NAME and RATCHET_GIT_EMAIL together")
    # Only a `home` that exists: Hermes switches a profile's HOME to that directory as soon as it is there,
    # which would hide credentials kept under /opt/data from a profile that works without one.
    homes = [DATA / ("" if profile == "default" else f"profiles/{profile}") / "home" for profile in names]
    homes = [DATA, *(home for home in homes if home.is_dir())]
    return [(home / ".gitconfig", key, value) for home in homes for key, value in (("user.name", name), ("user.email", email))]


def configure():
    if os.environ.get("HERMES_HOME", str(DATA)) != str(DATA):
        raise ValueError("Set HERMES_HOME=/opt/data and mount the persistent volume there")
    paths = [persistent_path(name, default) for name, default in (
        ("AI_DEV_HOME", "/opt/data/.ai-dev"),
        ("AI_DEV_WORKSPACE", "/opt/data/ai-dev/workspace"),
        ("CLAUDE_CONFIG_DIR", "/opt/data/.claude"),
        ("CODEX_HOME", "/opt/data/.codex"),
        ("XDG_CONFIG_HOME", "/opt/data/.config"),
        ("XDG_DATA_HOME", "/opt/data/.local/share"),
        ("XDG_STATE_HOME", "/opt/data/.local/state"),
        ("XDG_CACHE_HOME", "/opt/data/.cache"),
        ("TERMINAL_CWD", "/opt/data/ai-dev/workspace"),
    )]
    common = object_env("RATCHET_CONFIG_JSON")
    overrides = object_env("RATCHET_PROFILE_CONFIG_JSON")
    profiles = os.environ.get("RATCHET_PROFILES", "default:planner coder:coder reviewer:reviewer").split()
    names = []
    for item in profiles:
        name, sep, role = item.partition(":")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or not sep or role not in ("planner", "coder", "reviewer"):
            raise ValueError("RATCHET_PROFILES must contain NAME:planner, NAME:coder or NAME:reviewer")
        names.append(name)
    if set(overrides) - set(names) or any(not isinstance(v, dict) for v in overrides.values()):
        raise ValueError("RATCHET_PROFILE_CONFIG_JSON must map configured profile names to objects")
    pending = []
    for name in names:
        path = DATA / ("" if name == "default" else f"profiles/{name}") / "config.yaml"
        if not path.resolve().is_relative_to(DATA.resolve()):
            raise ValueError(f"Configuration for {name} must stay inside /opt/data")
        current = yaml.safe_load(path.read_text()) if path.exists() else {}
        if current is None:
            current = {}
        if not isinstance(current, dict):
            raise ValueError(f"Invalid configuration object for profile {name}")
        override = overrides.get(name, {})
        config = merge(merge(current, common), override)
        for key in OWNED:
            if key in common or key in override:
                config[key] = merge(common.get(key, {}), override.get(key, {}))
        config = merge(config, {"kanban": {"auto_decompose": False},
                                "terminal": {"cwd": str(paths[-1])},
                                "auxiliary": {"background_review": {"extra_tools": review_tools(config)}}})
        pending.append((path, yaml.safe_dump(config, sort_keys=False)))
    identity = git_identity(names)
    if "--validate-only" in sys.argv:
        return
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)
    for path, content in pending:
        write(path, content)
    for path, key, value in identity:
        subprocess.run(["git", "config", "--file", str(path), "--replace-all", key, value], check=True, capture_output=True)


if __name__ == "__main__":
    try:
        configure()
    except (ValueError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as error:
        # Parser errors can include credentials from the input document.
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        raise SystemExit(f"[ratchet] configuration failed: {message}")
