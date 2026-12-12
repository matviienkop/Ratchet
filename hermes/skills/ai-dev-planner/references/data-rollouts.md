# Rollouts that touch stored data

Use this when a change runs a schema migration, gives stored rows a new meaning, deletes or rewrites rows in bulk, or needs measurements on a staging system before it may merge. It extends the rollout section of the planner skill; the project's deploy and rollback runbook still decides the commands.

## Before choosing the change

- Put a sparse fixture of old rows into the database integration suite before choosing a query path. Measure rows examined or handler steps as well as latency: a correct result with a clean `EXPLAIN` can still scan the whole table.
- For repeated chunked deletes on a table of mixed states, reproduce both a batch with eligible rows and the last batch that finds none, with old ineligible rows present. Each iteration can rescan and lock the same rows it does not delete, and the final scan can be the worst one.
- `EXPLAIN` of an equivalent SELECT is an estimate. The real statement's rows examined and lock time come only from running it on an authorized, representative fixture.
- Check the optimizer's choice with both the old and the new index present. Keep an old index that a rollback needs until its consumers and its storage cost are assessed.
- When you compare an index with a rewrite of rows, report the estimated table size apart from the unknown number of rows to rewrite, and call index size and build time unmeasured until a representative build has run.
- If the safe path breaks an approved limit, such as no schema change or one pull request, hold the card and ask for a scope decision.
- Prefer a compatibility release and a writer release that deploy separately when a rollback needs an intermediate version. If the owner requires one pull request, the fallback on the same image is an acceptance gate with a measurement, not an assumption.
- Test both writer modes and both rollback directions against old and new rows. A startup log shows the configured mode, not that new rows were written in it. An old image can start cleanly and still leave rows in the new format unprocessed, so do not promote until the rollback route has worked.
- Name the exact switch, the restart and the reversal. A flag that needs a change in another repository is not a one-repository path unless that change is authorized too. Pausing all work is containment, not a rollback.

## Measuring on staging

- A branch deploy is a write to staging. Read the repository workflow for how a branch is deployed and who occupies staging now.
- Before dispatching a branch that runs a migration at pod start, check that an operator can interrupt the database operation or terminate the pod after the GitOps bump, or record the owner's acceptance of a long uninterruptible build on staging. Cancelling the build workflow stops nothing that already runs in the cluster.
- Check both the effective access rights and the tool policy for the exact DDL, deploy and stop operations. A reported widening of access rights does not lift a standing read-only or no-DDL rule. If the two conflict, run the permitted read-only checks, keep the card blocked and name the policy change or the operator that is needed.
- An acceptance of risk on staging does not carry over to production.
- Build a representative synthetic fixture and an authorized path for events and cleanup before the measurement: a nearly empty table measures neither DDL time nor query latency. Make identifiers plainly synthetic. Never copy real personal data or provider credentials.
- Before copied production data sits under a live staging worker, read every consumer of the flags that are meant to keep it inert: selection, scheduled purges, queue handlers, callbacks and reports, and every path that can flip such a flag back. Stop the worker or restore into an isolated target until the copy is sanitized, then read back in aggregate that nothing in it can be processed or purged.
- While a shared server takes a large restore or index build, pause other fixture writes and cleanup even when each fits its own size limit. Leave an inert, uniquely named fixture only with a recorded obligation to remove it.
- For an acceptance test of concurrent writes, drive the application's own ingestion path, not direct SQL, and show the overlap from statement start and end times across sessions or from lock metrics. Calls submitted together are not proof of overlap. Say so when only direct SQL was exercised.
- Record DDL time, measured bytes, disk headroom, lock waits and concurrent-write behaviour as manual evidence. Mark a figure that an operator supplied or that could not be read. Never derive an index size from stale table statistics.
- A queue event counts as delivered when the consuming worker's log and the database result show it, not when the broker acknowledged the routing.
- When an approval prompt times out, ask again. Do not reach the same effect through another tool.
- Close the fixture before cleanup: stop its processing, delete rows in bounded batches scoped by the synthetic identifiers, and read back zero rows for each. Keep personal fields, tokens and raw payloads out of cards, tickets, pull requests, logs and chat.

## Production migration

- An online index build still needs a size and time test on staging, disk headroom, limits for metadata locks and concurrent writes, a stop plan per table and an exact approval before production DDL.
- Before each table's migration, have the operator look at long-running statements on that table and arrange an authorized way to clear them. Online DDL still waits behind a long statement until the lock wait timeout fails it.
- Watch the pod's migration start and completion and the schema-history validation that follows: one failed migration row can make every restart crash. On a failure stop, report the state of the pod, the database and the process list, and get an exact repair decision before changing history, killing queries, restarting or rolling back.
- A chunked rewrite of rows still updates indexes. It needs a count of eligible rows, bounded transactions and an exact approval before production writes.
- When the owner drives a rollout one instance at a time, do not advance it for them. At each step sample the active statements and locks against the agreed stop rules, then read the migration ledger, the index columns, the pod image, readiness and restart count, and post that checkpoint in the originating thread.
- A process list sample is not a statement history. Tell the expected migration statement from unrelated long statements, and keep the owner's capacity readings apart from your own SQL and cluster checks. Ask for timestamped fresh readings at each admission gate: an unchanged stale cloud metric shows neither growth nor headroom.
- At the end sweep every database's migration row and index metadata with bounded queries, and check every pod and the workload's current and update revisions before you say the fleet converged.

## Behaviour that shows only at a later window

When acceptance needs behaviour at a future processing window, readiness is not proof of service. Capture each mode's event time and the first processed item as the window opens, and leave the ticket blocked until that check is recorded. A healthy pod and a configured window do not show that work began on time.

For a later cross-check, correlate bounded logs, flags and state rows with a per-pod counter. A row's `updated_at` may be overwritten by later processing, so its minimum is only the earliest surviving timestamp. The first positive sample of a scraped counter bounds the time and does not fix it. Say which latencies you reconstructed, which have only bounds and which the operator reported.
