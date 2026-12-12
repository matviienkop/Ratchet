# Container image

The image is an official Hermes Agent release with Ratchet on top. It runs the same parts as a host install: the Hermes gateway with its Kanban dispatcher, the gate plugin and skills in every lane, and the three Ratchet services.

## Build

```sh
docker/build.sh
```

The script builds Hermes `v0.23.6` with Claude Code `2.1.332` and runs the smoke test. Set `HERMES_VERSION=latest` explicitly to try the newest Hermes release. The tag names both versions, for example `ratchet-bot:hermes-0.23.4-ratchet-245d13d46971`. `ratchet-bot:latest` points to the same build.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HERMES_VERSION` | `v0.23.6` | A Hermes release tag such as `v0.23.6`. `latest` resolves to the newest release. |
| `HERMES_IMAGE` | `nousresearch/hermes-agent` | Repository of the base image. |
| `IMAGE` | `ratchet-bot` | Name of the image to build, with its registry. |
| `CLAUDE_CODE_VERSION` | `2.1.332` | npm version of Claude Code. Empty leaves it out. |

`--push` pushes both tags after the smoke test. `--if-missing` does nothing when the registry already has the tag. `--no-smoke` skips the test.

## Published image

The workflow `.github/workflows/image.yml` builds on GitHub and publishes to the GitHub Container Registry as `ghcr.io/OWNER/ratchet-bot`. A pull request gets the unit tests from `.github/workflows/tests.yml`; it builds the image, without publishing, only when it changes `docker/`, `.dockerignore` or the workflow itself. Every push to `main` that changes the code builds and publishes.

| Event | What happens |
| --- | --- |
| Push to `main` that touches the code or the image files | Unit tests, build, smoke test, publish. |
| Daily schedule | The same, with `--if-missing`: builds the configured version only if its tag is absent. |
| Manual run | The same, with the Hermes release you enter. |
| Pull request | Unit tests, build and smoke test. Nothing is published. |

Each publication pushes the full tag and moves `latest`. Deploy by the full tag.

The default Hermes and Claude versions are pinned. Base tags and apt packages are still resolved at build time, so builds are not byte-for-byte reproducible. Deploy a published image by digest when exact contents matter. Ratchet hooks into Hermes plugin hooks and board tools, so a new Hermes release can break it. The smoke test checks that the plugin loads and the board works. It does not run a model, so it cannot show that a card passes the gates.

## What the image adds

- The Ratchet source in `/opt/ratchet`, root-owned and read-only.
- GitHub CLI from its own apt repository. Hermes pull request acceptance needs 2.48 or newer.
- Claude Code, which runs the Anthropic reviewer of the default review panel.
- `jq`.
- A boot hook, `/etc/cont-init.d/03-ratchet`.
- Three supervised services: `ratchet-notifications`, `ratchet-tracker` and `ratchet-recovery`.

Project toolchains are not in the image. Build a project image from this one and add what the project's checks need:

```dockerfile
FROM ratchet-bot:hermes-0.23.4-ratchet-245d13d46971
USER root
RUN apt-get update && apt-get install -y --no-install-recommends golang && rm -rf /var/lib/apt/lists/*
```

## State and the boot hook

Hermes keeps everything mutable in `/opt/data`, which is its home directory and a volume. Ratchet's state is there too:

| Path | Content |
| --- | --- |
| `/opt/data/kanban`, `/opt/data/state.db` | Boards and conversations. |
| `/opt/data/.ai-dev` | Card store with contracts, receipts and evidence, and `policy.json`. |
| `/opt/data/ai-dev/workspace` | Registered projects, their clones and worktrees. |
| `/opt/data/auth.json` | Provider logins. |
| `/opt/data/profiles/NAME` | One Hermes profile per lane. |

The plugin, the skills and the Ratchet programs also live under `/opt/data`, because Hermes loads them from the profile directories. A volume would therefore keep an old copy after an image update. The boot hook prevents that. On every start it creates the profiles that are missing, runs `hermes/install.py` from `/opt/ratchet`, enables the plugin in each profile and turns off the Kanban auto-decomposer. The image decides which Ratchet version runs. A failed hook stops the container.

| Variable | Default | Meaning |
| --- | --- | --- |
| `RATCHET_PROFILES` | `default:planner coder:coder reviewer:reviewer` | Profiles and their lanes, as `NAME:ROLE` pairs. |
| `AI_DEV_WORKSPACE` | `/opt/data/ai-dev/workspace` | Root of registered projects. |
| `RATCHET_INSTALL` | `1` | Disabling installation is rejected so a volume cannot retain stale bot code. |

The Hermes variables still apply, for example `HERMES_UID`, `HERMES_GID` and `HERMES_DASHBOARD`.

## Run

```sh
docker run -d --name ratchet -v ratchet-data:/opt/data ratchet-bot:latest
```

The default command is `gateway run`. Start the container as root, the image default: Hermes drops to its own user after the boot hooks.

Configuration comes from outside the image:

- **Policy.** Mount it read-only at `/etc/ai-dev/policy.json`. A root-owned file there wins over the one in the volume, so a worker cannot relax it.
- **Secrets.** Provide tokens for the code host and the chat gateway as files or environment variables. Subscription logins for model providers refresh their tokens and need a writable place, so they stay in the volume.
- **Git identity.** Set `RATCHET_GIT_NAME` and `RATCHET_GIT_EMAIL`: the owner's, or the bot's own name. See `INSTALL.md` for the difference. Every start writes them into `/opt/data/.gitconfig` and into the `home/.gitconfig` of each profile that has a `home` directory, because Hermes runs such a profile's git with that directory as HOME. An identity only in `/opt/data/.gitconfig` is invisible to the workers and to the review gate.
- **Models.** Each profile's `config.yaml` is in the volume. Set the models once with `hermes -p NAME setup` or write the files before the first start.

## Kubernetes

- One replica. The boards are SQLite files with file locks, and a chat gateway reads its updates in one place. Use a StatefulSet with `replicas: 1` or a Deployment with the `Recreate` strategy.
- A ReadWriteOnce block volume at `/opt/data`. Do not put it on a network file system.
- The container must be PID 1. With an injected init process Hermes skips its supervisor, and the boot hook and the Ratchet services do not run.
- Workers run as processes in the same container. Size CPU and memory for the project's builds and tests.
- Stands are reached through drivers under `/etc/ai-dev/stands`. Mount them read-only with their keys, or run checks that need isolation another way.

## Smoke test

```sh
docker/smoke.sh ratchet-bot:latest v0.23.6
```

It starts the image on an empty volume and checks the Hermes version, GitHub CLI, Claude Code, the plugin and skills in three profiles, `ai-dev-card doctor`, and the two always-on services. Then it creates a board, removes the container, starts a new one on the same volume and checks that the board is still there.

## Persistent state and environment configuration

Mount a named Docker volume or a Kubernetes PVC at `/opt/data` on every run. An
anonymous Docker volume is not automatically reattached when you recreate the
container. Back up the volume before an image upgrade. Deleting a PVC or volume
still deletes its data.

The image supplies Hermes, Ratchet, bundled plugins, skills and dependencies.
The boot hook refreshes Ratchet-managed program, plugin and skill directories
from the image. Do not store project edits in those directories or modify the
bot inside a running container. Add required project toolchains and additional
bundled plugins to a derived image.

Repositories and worktrees belong under `/opt/data/ai-dev/workspace`. Cards,
receipts and evidence live in `/opt/data/.ai-dev`; Hermes databases, logs,
profiles and refreshed provider tokens remain under `/opt/data`. Claude Code,
Codex and XDG paths also default to this volume. Scratch files in `/tmp` and
supervisor files in `/run` are disposable. Arbitrary commands can still write
elsewhere; registering a repository or creating a worktree outside the volume
will not make that path persistent.

`docker/configure.py` applies these inputs on each boot, before Ratchet services
start:

| Variable | Meaning |
| --- | --- |
| `RATCHET_CONFIG_JSON` | JSON object merged into every profile's `config.yaml`. |
| `RATCHET_PROFILE_CONFIG_JSON` | JSON object mapping profile names to configuration overrides. |
| `RATCHET_PROFILES` | Profiles and roles to install. Defaults to `default:planner coder:coder reviewer:reviewer`. |
| `RATCHET_GIT_NAME`, `RATCHET_GIT_EMAIL` | The git identity of the account, written for every profile at each start. Set both or neither. |
| `AI_DEV_WORKSPACE` | Repository root inside `/opt/data`. |
| `AI_DEV_HOME` | Card and evidence store inside `/opt/data`. |
| `TERMINAL_CWD` | Initial terminal directory inside `/opt/data`. Defaults to the standard workspace path. Set it too if changing `AI_DEV_WORKSPACE`. |

Precedence is existing configuration, then common JSON, then profile JSON.
Unspecified settings survive; lists are replaced. Removing an env override
leaves its last saved value in the volume. Supply the replacement value to
change it. Ratchet always disables `kanban.auto_decompose` and sets
`terminal.cwd` from `TERMINAL_CWD`. Auth files are never merged or replaced by
this configurator. Invalid JSON, unknown profiles and state paths outside the
volume stop startup. Generated YAML files have mode `0600`.

Pass provider and integration credentials through their native Hermes env
variables from a Secret, such as `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`GH_TOKEN` and `TELEGRAM_BOT_TOKEN`. Subscription authentication can use Hermes'
`HERMES_AUTH_JSON_BOOTSTRAP` on the first start. Hermes preserves the resulting
`auth.json`, including refreshed tokens, on later starts. Claude subscription
login has its own persistent directory at `/opt/data/.claude`. Never put
credentials into a Docker build argument or a ConfigMap.

Use a read-only ConfigMap file for `/etc/ai-dev/policy.json`. It keeps the gate
policy outside worker-writable state. Mount SSH keys and other file-based
credentials from Secrets. These mounted files are reconstructed by Kubernetes;
they do not need a second copy on the PVC.

See `docker/kubernetes.yaml` for one replica, a PVC, ConfigMap and Secret env
references. Create `ratchet-policy` with the project's real `policy.json`,
`ratchet-secrets` with the required credentials, and `ratchet-registry` with
GHCR pull credentials in the deployment namespace. Choose a block-backed
StorageClass and replace the image revision before applying it. Changes to env
ConfigMaps or Secrets require a pod restart. This example does not deploy or
configure any existing cluster.

## Upgrade verification

The smoke test preserves a Kanban card, staged and untracked repository files,
a linked worktree, provider-auth fixtures and local settings across container
replacement. It changes env settings on the second boot and checks that they
apply while the other data survives. It also checks that stale managed Ratchet
code is refreshed from the image.

To test an upgrade from an older image instead of recreating the same image:

```sh
RATCHET_PREVIOUS_IMAGE=your-previous-image docker/smoke.sh your-new-image v0.23.6
```

The test uses an isolated temporary volume and removes it afterwards. It starts
`sleep` under the normal supervisor rather than connecting to a chat or calling
a model. Gateway connectivity and a complete task need a separate configured
acceptance run. Test fixtures contain no real credentials.

Hermes v0.23.4 can report `pnpm: not installed or outdated`. Its official
runtime image intentionally ships the prebuilt TUI without pnpm, as described
in `/opt/hermes/Dockerfile`. This warning is separate from Ratchet installation
and does not establish a failed gateway or persistence check.
