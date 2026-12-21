# Directory Integrity

Directory Integrity watches **one directory per agent**. It reads file contents
to detect changes, tracks ownership and mode, and reports changes in batches.
It never quarantines, repairs, deletes or uploads the files. The ordinary swarm
account needs directory read and traversal plus file read access. Adding this
agent grants no new privileges.

## Deploy with Phoenix

1. Install the matching MatrixOS and Phoenix changes together. The progress
   schema adds `directory_scan` and `directory_notify`. Include a `hive.alert`
   recipient such as Alert Recorder in the deployment.
2. Add **directory_integrity** to the workspace. Enter the exact, existing Linux
   directory under `/var/www/<site>`, `/srv/www/<site>`,
   `/sites/<site>/public_html` or `/sites/<site>/releases/<release>`.
   No wildcards or trailing slash. Each root component must be a real directory.
   If public_html points to a release, select the actual release directory.
   Update the target when switching releases. The agent stays on its configured
   path. Start with a small, stable directory that excludes logs and caches.
3. Leave signed requesters blank for scheduled scans only. The default period
   is 300 seconds. Save and deploy. In the agent log, check for a complete
   baseline and a SHA-256 fingerprint. A successful scan says the **observer**
   could read this directory. It cannot establish another agent's access or
   prove that Tripwire's event loop is functioning.
4. For restart checks, independently review the known-good files and enter
   the resulting fingerprint in **Known-good SHA-256**. Save and redeploy.
   Without this pin the first complete scan after every process start becomes
   the new baseline. Never approve a fingerprint solely because it appeared
   after an alert.

## Interpreting observations

The digest covers relative names, modes, owners, groups, SHA-256 of regular
files and link text. Child links are never followed. File timestamps alone do
not trigger alerts. ACLs, extended attributes, special-file contents and remote
mount behavior are outside this check. A rename appears as removal plus addition.
Each complete scan compares with the previous complete scan, and separately
with the configured pin. A change may be a normal deployment. A pin mismatch
on the first complete scan also triggers a warning. Unchanged scans do not
repeat it. Check the agent log for up to eight escaped names per change type
and the new digest. The alert contains counts and pin status, never file data.

Scans are periodic observations, not atomic snapshots or a forensic archive.
Changes reverted between passes can be missed. Keep live event monitoring
enabled if that matters. A scan becomes incomplete on access failure, a detected
race, a different filesystem device, or a limit (10,000 entries including root,
24 directory levels, 256 MiB of file data, 45 seconds checked between reads).
Use local filesystems. A blocked system call can outlast the budget.
Failed passes preserve the previous snapshot. A new failure reason and
subsequent return of scan access each generate a notice. Access recovery alone
says nothing about the integrity of the files.

`directory_scan` reports work and access failures, independently of file changes.
`directory_notify` reports handoff to the swarm's alert endpoints, not delivery
to a phone. Up to 32 notices wait in memory during outages. The queue and
per-file snapshots do not survive restart. Overflow is logged.

## Optional signed requests

Add trusted agent UIDs individually (up to 32) to this observer. Use the
deployment's signed packet transport and send a standard command packet to
the specific observer advertising `hive.directory.check@cmd_check_directory`.
The exact content has four fields.

| Field | Value |
| --- | --- |
| request_id | Fresh 32-character lowercase hex UUID |
| issued_at | Integer Unix seconds within the past minute, allowing 5 seconds of clock skew |
| target | Observer UID |
| boot_id | Current universe reboot_uuid |

The observer requires a verified IdentityObject and uses its sender UID.
It accepts no path or callback field. It queues one request at a time,
limits acceptance to one per 10 seconds, and rejects repeated sender/request
pairs for 70 seconds in the current process. The fixed `cmd_directory_result`
reply goes to the verified requester. Verify the responder's identity and
correlate request_id. Results contain a status and counts with pin state, or
an incomplete status with a reason. A missing reply is unknown. This protocol
does not require a separate MCP server.

For a local AI client, grant `directory.check` to this observer's exact UID
in [Directory Reflex](../directory_reflex/README.md). Phoenix adds the paired
bridge UID at deployment. Leave the manual requester list blank unless
independent swarm agents also need direct access.
