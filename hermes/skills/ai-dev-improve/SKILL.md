---
name: ai-dev-improve
description: Turn recorded lessons and repeated failures into one reviewed pull request against the repository this installation is built from, and close each lesson when people merge or reject it.
---

# Improve the workflow

A lesson recorded with `ratchet_lesson` or `ai-dev-card lesson add` already applies as a provisional rule of its skill. This pass moves lessons into the repository, where the lanes review them and people decide. Run it on its schedule, when the owner asks, and after a card that ended with an owner correction.

You prepare and coordinate. You do not merge the pull request, deploy it or resolve a lesson as accepted before people merged it.

## Gather

1. Run `ai-dev-card lesson list`. It returns the lessons, the installed skills and the `improvement` settings: `repo`, `reviewers` and `open_limit`. With no `repo`, stop and ask the owner to set `improvement.repo` in the policy file.
2. Settle what is already proposed. For each `proposed` lesson read its pull request.
   - Merged, and the installed skill or program already contains the merged change: `ai-dev-card lesson resolve ID... --accepted --ref PR_URL`.
   - Merged, but this installation still runs the earlier revision: leave it; the provisional rule covers the gap.
   - Closed without a merge: `ai-dev-card lesson resolve ID... --rejected --reason TEXT` with the reviewer's reason.
3. Read the lanes that record no lessons themselves. Run `ai-dev-card analytics collect` and read the dataset it names. Look for a finding confirmed on more than one card, the same gate refusal repeated across cards, and a check or diagnosis that fails the same way more than once. Record each pattern you keep as a lesson of kind `defect`, with the cards as evidence, so it is tracked like the others.

## Distill

Work through the `provisional` lessons and decide each one. A pass that proposes nothing is a valid result.

- Group lessons that state one rule. A rule seen once stays provisional until it recurs, unless the owner stated it (`correction`).
- Reject what should not reach the repository, with `lesson resolve ID --rejected --reason TEXT`: the current text or code already covers it; it describes one incident and not a class of work; it is a fact about one project, which is not a rule of this workflow (report it to the owner as a proposal for that project's rules and say so in the reason).
- Choose the layer. A failure a program can detect becomes a gate, policy or check change with a test. An instruction for a role becomes skill text. Depth that is needed only sometimes goes to a `references/` file of that skill.
- Write the rule for the class of work. Replace or tighten the sentence that was wrong; do not append the story of the incident. State how many lines the change adds to each skill.
- A change that removes or relaxes an owner approval, a gate or a review rule is the owner's decision. Put the question to the owner with the evidence before you dispatch anything.

## Propose

Open one card in `improvement.repo` through the ai-dev-planner procedure: analysis, plan, contract, then dispatch under the authority this pass was given. This pass opens pull requests in that repository and nowhere else. When a lesson needs a change in another repository, such as a project's code, its deployment configuration or the policy file, describe the change to the owner and leave it to them. Add these criteria to the contract:

- the pull request description lists every lesson it carries with its evidence;
- each changed rule reads as a general instruction, with no incident detail, credential, customer data or session excerpt;
- a code or policy change has a test;
- the merged wording says what the provisional lesson says, or the description explains the difference.

Bind the lessons: `ai-dev-card --board BOARD --card CARD lesson propose ID...`, and again with `--pr URL` once the pull request exists. The command refuses a card or a pull request of another repository, and a second open improvement card beyond `open_limit`; add the lessons to the open card or wait for it. The coder and the reviewer work the card like any other.

## Hand to people

When the review round is accepted and the required checks are green, post in the owner conversation: the pull request link, each lesson with its evidence, and what changes in behaviour after the merge. Ask the people named in `improvement.reviewers` to review it and merge it. Hold the card at the owner checkpoint before a merge described in ai-dev-planner. An approval of a command in chat is not a review of the pull request.

## Close

After people merged it and this installation runs the new revision, resolve the lessons as accepted; after a rejection, as rejected with the reason. Report once in the owner conversation: what was accepted, what was rejected and why, and what stays provisional.

## Language and style

Everything that stays outside the chat is written in English: card text, the pull request, commit messages, documentation. Chat messages to the owner use the owner's language. Run both kinds of text through the `unslop` skill before you post or send them.
