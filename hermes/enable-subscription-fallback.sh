#!/bin/sh
# Dedicated Hermes instance with active Codex and Claude subscriptions. With --openrouter the
# subscriptions are followed by the same models through OpenRouter.
set -eu
source_root=${1:?Pass the Hermes source checkout}
openrouter=${2:-}
case "$openrouter" in ""|--openrouter) ;; *) echo "usage: $0 HERMES_SOURCE [--openrouter]" >&2; exit 2 ;; esac
script_dir=$(cd "$(dirname "$0")" && pwd)
python3 "$script_dir/availability-fallback.py" "$source_root"
peer=claude-opus-5-5
routed() {
    PYTHONPATH="$script_dir/.." python3 -c 'import sys; from ai_dev.policy import openrouter_model; print(openrouter_model(sys.argv[1]) or "")' "$1"
}
# Resolve every lane first so a failure leaves all profiles unchanged.
chains=
for lane in default coder reviewer; do
    if [ "$lane" = default ]; then
        set --
    else
        set -- -p "$lane"
    fi
    chain="{\"provider\":\"claude-subscription-directsdk-experimental\",\"model\":\"$peer\"}"
    if [ -n "$openrouter" ]; then
        out=$(hermes "$@" config get model.default) || { echo "Cannot read the $lane model" >&2; exit 1; }
        primary=$(printf '%s\n' "$out" | tail -n 1)
        model=$(routed "$primary")
        [ -n "$model" ] || { echo "No OpenRouter ID for $lane model $primary" >&2; exit 1; }
        chain="$chain,{\"provider\":\"openrouter\",\"model\":\"$model\"}"
        if [ "$primary" != "$peer" ]; then
            chain="$chain,{\"provider\":\"openrouter\",\"model\":\"$(routed "$peer")\"}"
        fi
    fi
    chains="$chains$lane=[$chain]
"
done
printf %s "$chains" | while IFS= read -r line; do
    lane=${line%%=*}
    if [ "$lane" = default ]; then
        hermes config set fallback_providers "${line#*=}"
    else
        hermes -p "$lane" config set fallback_providers "${line#*=}"
    fi
done
