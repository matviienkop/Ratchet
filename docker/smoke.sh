#!/usr/bin/env bash
# Start the image on an empty volume, check what the boot hook installed, restart the
# container on the same volume and check that the state is still there.
#
#   docker/smoke.sh IMAGE [HERMES_VERSION]
set -euo pipefail

image=${1:?usage: docker/smoke.sh IMAGE [HERMES_VERSION]}
expected=${2:-}
first_image=${RATCHET_PREVIOUS_IMAGE:-$image}
boot_image=$first_image
model=smoke-before
name="ratchet-smoke-$$"
volume="ratchet-smoke-$$"

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT

in_container() { docker exec -u hermes -e HOME=/opt/data -w /opt/data "$name" sh -ec "$1"; }

start() {
    docker run -d --name "$name" -v "$volume:/opt/data" \
        -e RATCHET_CONFIG_JSON="{\"model\":{\"default\":\"$model\"}}" \
        -e RATCHET_PROFILE_CONFIG_JSON='{"coder":{"model":{"default":"smoke-coder"}}}' \
        "$boot_image" sleep 900 >/dev/null
    for _ in $(seq 1 90); do
        if docker logs "$name" 2>&1 | grep '\[ratchet\] revision .* installed' >/dev/null; then
            return 0
        fi
        if [ "$(docker inspect -f '{{.State.Running}}' "$name")" != true ]; then
            break
        fi
        sleep 2
    done
    docker logs "$name" 2>&1 | tail -40 >&2
    echo "The boot hook did not finish." >&2
    return 1
}

check() {
    in_container '
        mkdir -p /opt/data/.ai-dev
        test -f /opt/data/.ai-dev/policy.json ||
            printf "%s\n" "{\"defaults\": {\"checks\": [{\"name\": \"unit\", \"argv\": [\"true\"]}]}}" > /opt/data/.ai-dev/policy.json
        hermes --version | sed -n 1p
        gh --version | sed -n 1p
        if command -v claude >/dev/null; then claude --version | sed -n 1p; fi
        python3 - <<PY
import json, re, subprocess
version = subprocess.run(["gh", "--version"], capture_output=True, text=True, check=True).stdout
major, minor = map(int, re.search(r"gh version (\d+)\.(\d+)", version).groups())
assert (major, minor) >= (2, 48), version
doctor = json.loads(subprocess.run(["ai-dev-card", "doctor"], capture_output=True, text=True).stdout)
assert doctor["problems"] == [], doctor["problems"]
PY
        for home in /opt/data /opt/data/profiles/coder /opt/data/profiles/reviewer; do
            test -f "$home/plugins/ai-dev-gate/plugin.yaml"
            test -d "$home/skills/software-development"
        done
        test -f /opt/data/skills/software-development/ai-dev-planner/SKILL.md
        test -f /opt/data/profiles/coder/skills/software-development/ai-dev-card/SKILL.md
        for profile in "" "-p coder" "-p reviewer"; do
            hermes $profile plugins list 2>/dev/null | grep -i "ai-dev-gate" | grep -qi "enabled"
        done
        test "$(hermes config get kanban.auto_decompose 2>/dev/null | tr -d "[:space:]" | tr A-Z a-z)" = false
    '
    for service in ratchet-notifications ratchet-recovery; do
        docker exec "$name" /command/s6-svstat "/run/service/$service" | grep '^up' >/dev/null
    done
}

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
docker run --rm --entrypoint /opt/hermes/.venv/bin/python \
    --mount "type=bind,source=$root,target=/test,readonly" -w /test "$image" \
    -m unittest discover -s tests -p test_container_config.py

start
if [ -n "$expected" ] && [ "$first_image" = "$image" ]; then
    in_container 'hermes --version' | grep "${expected#v}" >/dev/null
fi
check
in_container '
    hermes kanban boards create smoke --name Smoke >/dev/null
    hermes kanban --board smoke create "Persistence marker" >/dev/null
    printf marker > /opt/data/.ai-dev/smoke-marker
    mkdir -p /opt/data/ai-dev/workspace/smoke-repo
    cd /opt/data/ai-dev/workspace/smoke-repo
    git init -q
    git -c user.name=Smoke -c user.email=smoke@example.invalid commit --allow-empty -qm initial
    printf uncommitted > tracked-later.txt
    git add tracked-later.txt
    printf untracked > local.txt
    git worktree add -qb smoke-work ../smoke-work
    printf worktree-change > ../smoke-work/local.txt
    printf "{\"smoke\":\"rotated-token\"}\n" > /opt/data/auth.json
    mkdir -p /opt/data/.claude /opt/data/.codex
    printf claude-state > /opt/data/.claude/smoke-state
    printf codex-state > /opt/data/.codex/smoke-state
    /opt/hermes/.venv/bin/python - <<PYTHON
from pathlib import Path
import sys
sys.path.insert(0, "/opt/hermes")
import hermes_yaml as yaml
p = Path("/opt/data/config.yaml")
c = yaml.safe_load(p.read_text())
c["smoke_preserved"] = "operator-setting"
p.write_text(yaml.safe_dump(c))
PYTHON
    printf stale > /opt/data/.local/share/ai-dev/ai_dev/workflow.sha256
'

docker rm -f "$name" >/dev/null
boot_image=$image
model=smoke-after
start
check
in_container '
    hermes kanban --board smoke list | grep -q "Persistence marker"
    test "$(cat /opt/data/.ai-dev/smoke-marker)" = marker
    cd /opt/data/ai-dev/workspace/smoke-repo
    test "$(cat tracked-later.txt)" = uncommitted
    git diff --cached --name-only | grep -qx tracked-later.txt
    test "$(cat local.txt)" = untracked
    git -C ../smoke-work status --porcelain | grep -q local.txt
    test "$(cat ../smoke-work/local.txt)" = worktree-change
    test "$(cat /opt/data/.claude/smoke-state)" = claude-state
    test "$(cat /opt/data/.codex/smoke-state)" = codex-state
    test "$(cat /opt/data/.local/share/ai-dev/ai_dev/workflow.sha256)" != stale
    /opt/hermes/.venv/bin/python - <<PYTHON
import json
from pathlib import Path
import sys
sys.path.insert(0, "/opt/hermes")
import hermes_yaml as yaml
assert json.loads(Path("/opt/data/auth.json").read_text())["smoke"] == "rotated-token"
root = yaml.safe_load(Path("/opt/data/config.yaml").read_text())
assert root["model"]["default"] == "smoke-after"
assert root["smoke_preserved"] == "operator-setting"
coder = yaml.safe_load(Path("/opt/data/profiles/coder/config.yaml").read_text())
assert coder["model"]["default"] == "smoke-coder"
assert coder["kanban"]["auto_decompose"] is False
PYTHON
'
echo "Smoke test passed for ${image}"
