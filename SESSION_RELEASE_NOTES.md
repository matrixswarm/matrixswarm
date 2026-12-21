# Phoenix reliability sweep, test terminal and safer Railgun deployment

## December 21, 2026 — Session updates and offline alerts

- Choose **Live (classic)** for an older MatrixOS deployment. The new **Live**
  and **On demand** controls require updated Phoenix and MatrixOS agents.
  Each session has its own setting. On demand requests one verified tree at
  connection. Use **Refresh tree** and **Read logs once** for another snapshot.
  After a reconnect, refresh the tree manually. Authorized alerts still arrive
  in either mode while connected. An unconfirmed mode needs a retry.
- Use **Saved tree** in normal mode to open a deployment without connecting.
  Select the original Telegram, Discord or email relay and choose **Decrypt
  saved alert**. This requires the original deployment credentials. An older
  vault can show a flat list. Offline views do not report current agent health.
- Switching between agents keeps the tree in place. Quiet WebSockets use
  ping and pong frames. MatrixOS wakes on completed inbox writes and falls
  back to timed directory checks where filesystem notifications are unavailable.
- Log Streamer waits for its first service catalog. Heartbeat inspection retries
  one atomic replacement. Global Alarm requests go only to the selected agent.
  The email relay admits messages in order and logs rejected overflow.
- Existing Tripwire workspaces can add the MatrixOS core and agents folders
  from Watch Paths. This does not request extra grants or enable quarantine.

## October 6, 2026 — Log monitoring and Windows session embedding

- Add a signed, read-only Log Monitor panel for Log Health, with bounded
  in-memory events, search, severity filters, display pause and an access check.
- Add explicit Ask Oracle requests with an editable excerpt preview, bounded
  payloads, pinned reply identity and timeout handling. Suggestions are displayed
  as text; no actions are executed. Log excerpts may reach Oracle's AI provider.
- Add Log Health's workspace upgrade controls, signing constraint and targeted
  service routes. Deploy updated Phoenix and MatrixOS sources together.
- Add a Log Watcher editor for collector names, server file paths, line limits
  and numbered or dated rotation. Existing workspace settings are retained.
- Populate digest selections from deployed collectors and report missing or
  unreadable files. Tail reads accept regular files and have a per-file byte cap.
- Align Ubuntu metadata with Railgun's exact-file allowlist for syslog and mail
  logs; reject unsupported editor paths before deployment. This does not add
  strict per-agent Linux isolation. Exact-file grants do not automatically cover
  rotated siblings or replacement files.
- Correct Windows embedded session ownership for Qt dialogs while retaining the
  window type needed for native drops. Use Qt's numeric embedding event because
  PyQt6 does not expose its named enum member.

Validation for this update: Python syntax, metadata JSON and Git whitespace
checks; operator-reported live Log Watcher digest collection and stable Phoenix
use after the embedding correction. No automated tests were added or run for
this update. Oracle analysis, sleep/resume and native drag-and-drop still need
dedicated validation. The Terminal and permission limitations below remain.

## Phoenix Terminal status

**Phoenix Terminal is experimental, currently in the testing phase, and not ready
for production use.** This includes its Terminal Mode integration. Use disposable
test vaults and non-production swarms while the feature is developed and validated.
Commands, workflows, and interfaces may change.

## Known agent permission limitations

Some operations in Tripwire, Ghostwire, and other agents remain unavailable under
the current operating-system permissions. Successful startup does not establish
that every configured resource can be monitored or every function can run.

Work is ongoing toward explicit, narrowly scoped permissions for each agent that
survive reloads. Strict per-agent isolation and automatic permission provisioning
are not complete. We prioritize security over convenience; this release does not
grant broad root access or relax system permissions to work around these limits.

## Summary

This change set strengthens Phoenix's first-run, persistence, editor, deployment,
and Qt worker boundaries. It adds a separate offline process-test terminal and
durable Railgun request receipts, restores explicit Clown Car source selection,
and adds success-only cleanup of previous matching deployment records.

The objective is to expose failures that an established developer vault or a
happy-path deployment can conceal. Tests deliberately exercise cancellation,
rejected writes, stale callbacks, missing prerequisites, and connection loss.
Passing this suite is not a claim of full GUI parity or release certification.

## Vault and workspace integrity

- Exercise creation, unlock, wrong-password/corrupt-input handling, persistence,
  rotation and reopening in fresh processes with disposable encrypted vaults.
- Serialize background workspace writes, retain accepted edits, and publish saved
  state only after successful persistence. Keep the GUI responsive during writes.
- Reject overlapping synchronous mutations while background writes are pending.
- Preserve live registry/workspace state when a transaction is rejected.
- Guard closed vaults and late dialog/hardware callbacks; prevent active-vault
  password rotation from racing accepted writes.
- Recheck deployment cleanup and persist it under one reentrant writer lock.
  The encrypted file writer flushes/fsyncs and atomically replaces its file;
  in-memory state advances only after persistence is acknowledged.

## Graph, registry and editors

- Repair autosave paths for graph reparenting, requirements and branch deletion.
- Preserve configuration/service metadata across editor saves and keep edited
  structures detached from caller-owned data until accepted.
- Restore the currently assigned registry selection when inspecting constraints.
- Validate malformed editor values instead of silently accepting defaults.
- Add safe exception-location diagnostics at audited GUI boundaries, without
  logging exception payloads or secrets.
- Separate generic SSH credentials from Matrix SSH agent configuration with a
  composed assignment editor/provider and SSH constraint output.
- Improve workspace refresh and close behavior around pending saves/callbacks.

## Deployment preparation and Clown Car

- Add an explicit MatrixOS source selector to deployment options, displaying the
  remembered location. A new explicit root does not silently fall back to an old
  checkout for missing agents.
- Validate every required embedded source, support correction/cancellation, and
  remember verified roots only after a complete successful selection.
- Isolate compiler inputs and per-attempt certificate maps. Required dependency,
  AUTOGEN, resolution and injection failures now block partial deployments.
- Persist a new deployment before dispatch; rejected persistence prevents launch.
- A preparation success means dispatch, not proven remote swarm health.

## Railgun responsiveness and retry safety

- Harden preparation/upload cancellation, single-attempt workers, timeout/error
  handling and deferred dialog destruction while workers are running.
- Move MatrixD Control connection, capability checks, command dispatch and sealed
  envelope upload off the GUI thread. Transfer session ownership only after worker
  completion. Block overlapping operations and handle late cancellation safely.
- Bound output draining per Qt turn and treat remote output as plain text in the
  control poller. Release both resources even if one cleanup step fails.
- Preserve host-key pinning and sealed SSH-stdin boot transport.
- Add the root-owned `matrix-railgun-request` helper with durable, hash/status-only
  receipts and a per-universe active lock. Complete input must arrive before the
  stop/provision/boot operation begins.
- Repeated completed requests return historical outcomes without repeating boot.
  Changed content under the same ID is rejected. Interrupted outcomes retain a
  lock and require operator reconciliation, not blind replay or lock deletion.
- Persist original request identity/options/target for an explicit initial retry.
- Start and Restart automatically save a fresh operation identity. Their arrow
  menus recover the last matching control request from the cockpit session; Start
  also offers recovery of the original saved deployment launch. Recovery keeps
  the original flags and identity and refuses changed deployments or replaced
  requests. The manual new-operation checkbox and standalone retry button are
  removed.
- Missing helper fails before stopping the old universe. Updated MatrixOS must be
  installed before using this new path.

## Default-checked previous-deployment cleanup

- Deployment options default to removing previous matching vault records after
  successful fresh completion. Users can opt out.
- Require both exact universe and normalized literal target IP, with SSH port as
  an additional separation boundary. Same-name universes on other servers remain.
- Delete only unchanged records captured before launch. Keep the new deployment,
  later-created entries, edited records, and legacy records without a saved IP.
- Require exit=0 plus a fresh completion receipt matching this request. Historical
  replay, cancellation, failure and missing receipt never trigger cleanup.
- Require the original vault to remain active; recheck and write within one locked
  transaction. Busy/closed vaults or failed writes retain old records and report a
  cleanup warning without turning remote success into a false deployment failure.
- This removes vault records only, never server files or running universes.
  It does not archive the removed records; retain a vault backup if history matters.
- The updated helper emits the completion marker. Older helpers can finish a boot
  but will leave records untouched until updated. Fresh exit=0 proves command
  completion, not ongoing health of every child agent.

## Separate diagnostic test terminal and CI

- Add `phoenix_test_terminal`, separate from the production application, with
  per-section help, diagnostic contracts, machine-readable reports and an explicit
  coverage ledger. Use real offscreen Qt, encryption and disposable files where
  practical; mark simulated transports and untested behavior honestly.
- Guard test writes/network/subprocess access and reject skipped, empty, invalid,
  timed-out or failed results as full certification. Reports are not overwritten.
- Cover vault, cold start, graph, workspace, registry, editors, SSH, deployment,
  Railgun, panels, startup and alerts. These are partial mappings, not every dialog.
- Add Windows/Linux process CI and align security CI dependencies with Qt tests.
  Run trusted Linux shell/prctl checks on the disposable CI runner outside the
  test terminal's no-subprocess guard. Remote CI results remain to be observed.
- Update source-layout assertions for the new worker and bounded polling design.
- Make unsupported Operator status metrics return unavailable on Windows rather
  than raising missing-API errors; retain Linux behavior.

## Verification and known limits

- Harness self-tests: 21 passed during the session.
- All six Railgun groups pass, including cleanup scope, cancellation/replay gates,
  rejected persistence, and locked transform/persistence checks.
- Final broad suite: 523 tests, no failures/errors, four explicit Windows skips.
  Atomic cleanup checks verify the recheck and persistence share the writer lock.
- Full process sweep recorded 60 passing stages and a failing deployment group;
  stale source-layout assertions were repaired and the targeted rerun has only
  the two outstanding POSIX/Linux skips. Preserve the original failed report.
- User-supplied live logs show both normal and embedded-Matrix launches with
  exit=0, including an embedded Matrix HASH OK. Latest supplied log shows a fresh
  receipt and removal of two matching old vault records, server files unchanged.
- Remaining gaps: actual Linux CI results, packaged clean-machine first-run,
  physical hardware, power-loss durability, comprehensive live golden-swarm tests
  and complete editor/panel parity. No blanket production certification.
- No production server actions were performed by the automated local tests.

## Commit scope

Includes the session's source fixes, tests, harness, CI and this description.
Excludes the local `graph-save-repro.json` artifact. No credentials/private keys
or local vaults are intended for the commit. No push or PR mutation is included.
