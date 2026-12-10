# Lessons and self-improvement

Hermes reviews a conversation after a turn and edits skills with what it learned. For skills it owns, that works as designed. The ai-dev skills are installed from this repository on every start, so an edit made on the volume changed behaviour without review and was replaced at the next start. Lessons replace those edits: a rule is recorded with its evidence, applies at once, and reaches the repository through a pull request that the lanes review and people merge.

## Life of a lesson

| Status | Meaning | Rendered in the skill |
| --- | --- | --- |
| `provisional` | Recorded. Applies as a provisional rule. | yes |
| `proposed` | Bound to the card, and later the pull request, that carries it. | yes |
| `accepted` | People merged the change and the installation runs it. | no |
| `rejected` | Not kept; the reason is stored and the same rule is refused later. | no |

Lessons live in `AI_DEV_HOME/lessons/lessons.json`, shared by every profile. Each one names the ai-dev skill it belongs to, a kind (`correction`, `defect` or `technique`), the rule, the evidence, and the role, session and card that recorded it. Rule and evidence are single paragraphs of at most 600 characters and pass the credential redaction before they are stored.

Active lessons of a skill are written into the installed copies of its `SKILL.md` as a generated section between `<!-- ratchet-lessons:begin -->` and `<!-- ratchet-lessons:end -->`, always at the end of the file. A lesson recorded by the planner or from a shell shows in every copy. A lesson recorded in the coder lane shows only in coder profiles, and one recorded in the reviewer lane only in reviewer profiles: the two lanes share `ai-dev-card`, and neither may instruct the other without review. The lane comes from the `role` file the installer wrote next to the plugin. The section says that the rules are unreviewed and that a lesson never widens what the agent may do without the owner's approval. `hermes/install.py` writes the same section into the fresh copy, so lessons survive a restart and a new revision until each one is resolved. A skill carries at most 12 active lessons; the next one is refused until the improvement pass has moved some into a pull request.

## Recording

```sh
ai-dev-card lesson add --skill ai-dev-planner --kind correction --rule TEXT --evidence TEXT
ai-dev-card lesson list [--status STATUS] [--skill SKILL]
ai-dev-card --board BOARD --card CARD lesson propose ID... [--pr URL]
ai-dev-card lesson resolve ID... --accepted --ref REF
ai-dev-card lesson resolve ID... --rejected --reason TEXT
```

The native tool `ratchet_lesson` in the `ratchet` toolset runs `lesson add`. The gate plugin refuses `skill_manage`, `write_file` and `patch` when they target an installed ai-dev skill, and its message names `ratchet_lesson`. The refusal applies in every lane and outside cards. Skills that ai-dev did not install stay under Hermes' own maintenance.

`lesson propose` accepts only a card worked in `improvement.repo` and a pull request of that repository: lessons reach the repository the installation is built from and no other. It also refuses a new improvement card while `improvement.open_limit` cards are open, so the queue in front of the reviewers stays short. `lesson list` also returns the `improvement` settings and the installed ai-dev skills.

## The improvement pass

The planner skill `ai-dev-improve` describes the pass: settle proposed lessons against their pull requests, read the analytics dataset for patterns in the coder and reviewer lanes, distill the provisional lessons, open one card in `improvement.repo`, and ask `improvement.reviewers` for review once the lanes accepted the change. The planner never merges or deploys it. See [lifecycle analysis datasets](analytics.md) for the dataset.

Policy, in `defaults` of the policy file:

```json
{"defaults": {"improvement": {"repo": "https://github.com/OWNER/REPO.git", "reviewers": ["NAME"], "open_limit": 1}}}
```

Register that repository as a project repository with its checks like any other. Protect its default branch so that the account the lanes use cannot merge: the repository holds the gate that judges their own work.

Schedule the pass with Hermes cron in the planner profile, delivered to the owner conversation:

```sh
hermes cron create --name ratchet-improve --skill ai-dev-improve --deliver TARGET '0 15 * * 1' 'Run the improvement pass of the ai-dev-improve skill.'
```

## Setup

The container image admits the tool on every start (`docker/configure.py`). On a host install add it to each profile's `config.yaml` and restart the gateway:

```yaml
auxiliary:
  background_review:
    extra_tools:
      - ratchet_lesson
```

The `ratchet` toolset must be enabled for the platform the planner talks on, as for `ratchet_inspect`; Hermes admits a listed tool to the review only when the conversation already has it.

## Supported Hermes surfaces

Verified against Hermes 0.23.6 source:

- `agent/background_review.py`: the review after a turn runs under a tool whitelist (`_review_tool_whitelist`) of the skill and memory tools plus `auxiliary.background_review.extra_tools`. `load_background_review_settings` disables it for Kanban workers, which is why the coder and reviewer lanes record lessons only explicitly or through the improvement pass.
- `agent/tool_executor.py`: `_dispatch_authorized_once` runs the `pre_tool_call` hooks for every tool call, including those of the review.
- `tools/skill_manager_tool.py`: `skill_manage` takes `operations`, each with `name` and `action`; the flat shape with top-level `name` is still accepted.
- `tools/file_tools.py`: `write_file` and `patch` take `path`; a V4A `patch` names its files in `*** Update File:` lines.

## What is not enforced

- A terminal command can still change an installed skill, and so can `write_file` or `patch` with a relative path. The next install copies such a file aside (`--keep-edits`) and replaces it.
- A terminal command can also write the lessons file directly. Workers run commands as the same user, as they do for the card store.
- When the lessons file cannot be read, the installer warns and installs the skills without the section, and the check of skill edits lets the call through instead of stopping every file write.
- Nothing checks that a rule is true or useful. The limits keep the unreviewed part small; review happens in the pull request.
- `lesson resolve --accepted` trusts the caller. A wrong call removes a provisional rule early; it cannot add one.
