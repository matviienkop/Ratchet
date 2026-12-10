# Install ai-dev

For a container, build the image with `docker/build.sh` instead: see [docker/README.md](docker/README.md). The steps below are for a host install.

Run everything as the account that runs Hermes, on the host of its local terminal backend. Requirements: Python 3.11 or newer, Git, a Hermes build with Kanban (0.21.5 or newer), and one Hermes profile per lane.

## 1. Profiles

A lane is a role on the board. Each lane is a Hermes profile with its own model.

| Lane | Does | Model |
| --- | --- | --- |
| planner | Talks to the owner, writes the contract, creates cards | the profile the owner chats with, usually `default` |
| coder | Implements and verifies | the coding model |
| reviewer | Reviews, confirms blockers, settles the round | a model from another family than the coder's |

```sh
hermes profile create coder --clone
hermes profile create reviewer --clone
hermes -p default tools enable kanban --platform telegram
```

Set each profile's model with `hermes -p NAME setup` or its `config.yaml`.

Give the account one git identity before the first card. It is either the owner's own, or the name the owner gave the bot:

```sh
git config --global user.name "NAME"
git config --global user.email "ADDRESS"
```

Without an identity a worker invents one for each commit, a different one per profile, and a squash merge adds a co-author line for each. With the owner's address, which the code host links to the account that merges, no co-author line appears. With a bot name and an address of its own, every squash carries one line with that name. The gate refuses review for a card whose commits carry an author that is neither the configured identity nor known on the base branch.

## 2. Programs, plugin and skills

```sh
git clone git@github.com:matviienkop/Ratchet.git ~/ai-dev-source
python3 ~/ai-dev-source/hermes/install.py \
    --profile default:planner --profile coder:coder --profile reviewer:reviewer --enable
```

Add `--workspace DIR` when the profile uses the onboarding tools: it is the root where `ai-dev project create` keeps registered projects, and the launchers export it as `AI_DEV_WORKSPACE`.

The installer copies the programs to `~/.local/share/ai-dev`, puts launchers into `~/.local/bin`, and installs into each profile the `ai-dev-gate` plugin with its lane and the skills for that lane. It never overwrites a file it did not create. `--enable` runs `hermes plugins enable ai-dev-gate` per profile; without it, do that yourself.

Upgrading from ai-dev 1.x: add `--remove-legacy` to delete the old `ai-dev-journal` plugin and the `development-run` and `code-review` skills, then remove the old recovery cron jobs (`hermes cron list`, names start with `ai-dev-recover-`).

To update later: `git -C ~/ai-dev-source pull` and run the installer again.

Hermes stops a plugin hook after 30 seconds and blocks the tool call it guarded (`plugins.hook_callback_timeout`, Hermes 0.21.5 `hermes_cli/plugins.py`). The gate reads GitHub when a card with `pr_ci` completes, and several slow answers in a row can pass that limit. For the coder and reviewer profiles raise it: `hermes -p NAME config set plugins.hook_callback_timeout 120`.

## 3. Policy

Copy [examples/policy.json](examples/policy.json) to `~/.ai-dev/policy.json` and edit it: the checks per repository, the review settings. A root-owned `/etc/ai-dev/policy.json` takes precedence, and a worker cannot edit it.

```sh
ai-dev-card doctor
```

## 4. Board

```sh
hermes kanban boards create panasms --name "PaNasMs" --default-workdir /path/to/main/repository
```

`--default-workdir` is the repository that worktree cards branch from. A card for another repository passes its path at creation.

Turn off the Hermes auto-decomposer for the profile that runs the gateway:

```sh
hermes config set kanban.auto_decompose false
```

With the default `true`, the dispatcher splits every card that lands in `triage` into new cards with an auxiliary model (Hermes 0.21.5 `gateway/kanban_watchers_common.py`, `hermes_cli/kanban_decompose.py`). A coding card that enters `triage` after a block loop is then re-planned outside its contract, and its children run without the gate. The setting is read on every dispatcher tick, so no restart is needed.

## 5. Board in the browser

The Hermes dashboard shows the boards in its Kanban tab (Hermes 0.21.5 `plugins/kanban/dashboard`). To keep it running on the bot's host:

```sh
sudo install -m 644 hermes/hermes-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable hermes-dashboard.service
```

The unit binds `0.0.0.0:9119`. Hermes refuses a non-loopback bind without an auth provider, so set a login first: `dashboard.basic_auth.username` and `dashboard.basic_auth.password_hash` in the gateway profile's `config.yaml` (`plugins/dashboard_auth/basic`, hash with its `hash_password`), then `sudo systemctl start hermes-dashboard`. The dashboard can also move cards and edit configuration; run the work through the planner chat and use the board for reading.

## 6. Restart

Restart the Hermes gateway. The dispatcher runs inside it, and workers load plugins and skills when they start.

Then follow [the first live run](docs/operations.md#first-live-run).

## External tracker synchronization

For projects using GitHub Projects, Linear or Jira Cloud, run the bridge continuously under the account that owns the Hermes board and project credentials. The [systemd service](hermes/ai-dev-tracker.service) uses CT105's account, default installer prefix and workspace. Create the workspace root with that account if this is a fresh installation. For other installations, adjust `User`, `Group`, `HOME` and the three absolute paths in `ExecStart` to match the launcher's location, registered workspace and shared Kanban home.

From the source checkout, as an operator with systemd administration access:

```sh
install -m 0644 hermes/ai-dev-tracker.service /etc/systemd/system/ai-dev-tracker.service
systemctl daemon-reload
systemctl enable --now ai-dev-tracker.service
systemctl is-active ai-dev-tracker.service
journalctl -u ai-dev-tracker.service -n 20
```

The bridge discovers durable bindings created by the planner. The [tracker registration reference](hermes/skills/project-onboarding/references/trackers.md) covers credentials and provider status mappings. To inspect a single reconciliation, run `ai-dev-tracker WORKSPACE_ROOT watch --kanban-home HERMES_ROOT --once` under the same account. A one-shot pass also applies outstanding tracker updates.


## Stage messages and reviewer capacity waits

For the standard Linux service account, install the stage delivery service and the reviewer-capacity wake timer alongside the gateway. Adjust the account and executable paths for a custom deployment.

```sh
install -m 0644 hermes/ai-dev-notifications.service hermes/ai-dev-recovery.service hermes/ai-dev-recovery.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ai-dev-notifications.service ai-dev-recovery.timer
```

Container deployments can run `ai-dev-card notifications --watch` with the owner profile and call `ai-dev-card recovery-wake` once a minute under the same account. Both use the shared card store.

### Subscription peers on a dedicated Hermes 0.21.5 host

Verify the account's model catalog and test a short turn for each peer. Install the official `claude-subscription-directsdk` provider into each participating Hermes profile. Keep Claude Code authenticated as the service user. On the dedicated, pinned Hermes checkout run `hermes/enable-subscription-fallback.sh /path/to/hermes-agent` as that user. Add `--openrouter` after the path to follow the subscriptions with each lane's own model and Opus 5.5 through OpenRouter; add the OpenRouter key to Hermes first, and set `review.openrouter: true` in the policy for the review panel. This replaces the fallback list for default, coder and reviewer. It retains the primary models and effort. The planner, the coder and the review coordinator all use Opus 5.5 as their peer, so a turn that moves to the other provider keeps a model of the same class. These are role assignments, not measured equivalence.

This optional integration applies a checksum-checked guard to the native fallback handler. The chain is used in two cases: the provider is unavailable (quota, rate limit, overload, server error, timeout, missing model, authentication), or its safety filter refused the request. A refused request goes to the peer unchanged; it is never reworded to pass the same filter. Hermes also asks for the chain without naming a reason after an empty or malformed response, a provider rate-limit notice and a content filter that ended the reply; the guard lets those through. A failure with any other named reason stays with the primary model. A review panel slot follows the same rule: a refusal moves the slot to its approved peer on another provider, and with no peer left the round may settle with a single reviewer. Configure gateway systemd `ExecStartPre=/usr/bin/python3 /path/to/ai-dev/hermes/availability-fallback.py /path/to/hermes-agent` to check the guard at startup. Requalify the handler when upgrading Hermes before enabling fallback on another revision. Card workers record API route attempts and classified failures from the Hermes API request hooks. The review panel has separate reservations and runtime model checks.

### Subscriptions and OpenRouter on Hermes 0.23.4

Hermes 0.23.4 serves Claude subscriptions through its `anthropic` provider. It reads the Claude Code login from `$CLAUDE_CONFIG_DIR/.credentials.json`, so one `claude` login covers both the Claude Code review route and the `anthropic` lane fallback. A deployment keeps its lane routes in its `ratchet-config.json`, for example the Codex subscription first, then the Claude subscription, then the same models through OpenRouter. Hermes skips a fallback whose provider has no credentials. The availability guard above is checksum-pinned to Hermes 0.21.5 and is not applied on 0.23.4, so the native chain switches on any failure Hermes treats as a fallback trigger. Card workers still record the model that actually answered, and review excludes that family.

### Container images

`docker/kubernetes.yaml` is an example Deployment. This repository builds the two images it runs:

- `ratchet-bot` (`docker/Dockerfile`) also carries `docker/token-broker.py` for the `tokens` sidecar and the
  `builder` client. The broker alone holds the GitHub App, Linear app, Snowflake, RabbitMQ, MySQL MCP and login-API
  credentials: it keeps gh's hosts file and the project tracker credentials fresh, and proxies the Linear,
  Snowflake, MySQL, RabbitMQ and login APIs (`LOGIN_ROUTES`) on `127.0.0.1:8002`, so the Ratchet container never
  sees those keys. The module docstring lists every variable.
- `ratchet-builder` (`docker/builder`) holds the project toolchains: Temurin 25, Maven, Node 21/22/24 through fnm,
  pnpm and yarn through corepack, uv with Python 3.12 and 3.13, gitleaks, kustomize, kubeconform, actionlint,
  shellcheck and the Docker CLI with compose. The Ratchet container runs `builder CMD` in its current directory
  through `builderd` on `127.0.0.1:8003`; only variables given with `-e NAME=VALUE` reach the command. A
  deployment can extend the image with its own helpers, such as a script that starts its CI services.

`.github/workflows/image.yml` builds both images. A deployment repository can pin them by tag and roll them out
its own way.

## Lifecycle analysis datasets

Install the collector timer under the same account and shared card home as the gateway. Adjust the supplied unit's account, environment and launcher path for a custom deployment.

```sh
install -m 0644 hermes/ai-dev-analytics.service hermes/ai-dev-analytics.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ai-dev-analytics.timer
systemctl start ai-dev-analytics.service
journalctl -u ai-dev-analytics.service -n 20
```

For containers, schedule `ai-dev-card analytics collect` every fifteen minutes and once after startup. The [dataset reference](docs/analytics.md) describes the ten-day window, fields, coverage limits and the boundary with retained operational evidence. The improvement pass that reads it runs only once it is scheduled, see below.

### Native inspection tool

The enabled gate plugin registers `ratchet_inspect` in the `ratchet` toolset. Enable that toolset for each participating profile through `hermes tools` if the profile uses an explicit toolset selection. Verify that the model's tool list contains `ratchet_inspect` before relying on it. The copied role skills keep CLI fallback instructions for existing profiles.

The tool uses the Hermes process's Python interpreter and the installed Ratchet prefix, so it does not depend on the shell PATH. It preserves the worker environment and returns the CLI exit code with redacted output. This stage exposes status, history and doctor only. It does not replace mutation commands, skill installation, redaction or provider routing.

Native handlers bind the role and plugin path at registration, because loading another profile can change process environment variables. From planner chat, pass `workspace` when inspecting a card outside the current working tree.

### Lessons and the improvement pass

The plugin also registers `ratchet_lesson` and refuses edits of the installed ai-dev skills; a lesson recorded through it applies as a provisional rule until a reviewed pull request carries it. To let the review Hermes runs after a turn record lessons, add `ratchet_lesson` to `auxiliary.background_review.extra_tools` in each profile's `config.yaml` (the container image does this on every start). Set `improvement.repo` and `improvement.reviewers` in the policy file, register that repository like any project repository, and schedule the pass with `hermes cron create`. [Lessons and self-improvement](docs/self-improvement.md) has the commands, the limits and what is not enforced.
