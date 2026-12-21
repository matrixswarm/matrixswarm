# Directory Reflex

Give a local AI client on the swarm host access to specific read-only jobs.
One bridge handles one client pairing. The directory is a mailbox. The
separate [Directory Integrity](../directory_integrity/README.md) agent
monitors files and can run independently.

| Job | Required agent | Result |
| --- | --- | --- |
| `system.health` | `system_health` | CPU, memory and root filesystem usage percentages |
| `alerts.summary` | `alert_recorder` | Verified alert counts by severity since that recorder started |
| `directory.check` | `directory_integrity` | Scan status, change counts and pin state for the observer's configured root |

Zero alerts only means the recorder has counted none. An unchanged scan
compares against the last complete observation. Check the pin separately.
No job accepts arguments, paths, commands, arbitrary destinations or callback
names. Replies exclude file names, file contents and raw alert text.

## Pair the accounts once

1. Install the matching MatrixOS and Phoenix changes. Use a Linux host with
   local POSIX ACLs, `/usr/bin/setfacl`, procfs and a trusted Python interpreter
   with the MatrixOS `cryptography` dependency. Use two existing, distinct
   non-root accounts. In this example the client runs as `local-ai` and the
   universe runs as `matrix-phoenix`. Replace these names and the interpreter
   path to match your installation.
2. From a trusted release of this directory, install the standalone helper
   and provision a fresh pair as administrator. Keep the helper and Python
   environment outside either account's write access.

   ```sh
   sudo mkdir -p /usr/local/libexec
   sudo install -o root -g root -m 0755 exchange.py /usr/local/libexec/matrix-reflex.py
   sudo /matrix/.venv/bin/python3 -I -B /usr/local/libexec/matrix-reflex.py provision local-ai-1 local-ai matrix-phoenix
   ```

   The command creates `/var/lib/matrix-reflex/local-ai-1` and refuses to
   replace an existing pair. Only the public JSON goes to stdout. The two
   Ed25519 private keys stay in separate account-owned mode 0600 files.
   Never paste those files into Phoenix or an AI prompt.
3. Add `directory_reflex` and the desired workers in Workspace. In Phoenix
   Registry create a `reflex_pair`, paste the public JSON, and enter the
   exact worker UID for each permitted job. Leave the remaining jobs blank.
   Enable signed requests and save. Assign this Registry entry to the bridge's
   `reflex_pair` constraint. Deploy and Railgun the updated swarm. The compiler
   checks each target's type and assigns the bridge UID to the corresponding
   service allowlist. Directory Integrity retains any other explicit signed
   requesters configured in its own editor.
4. Run the following **as the client account**. A local AI tool adapter can
   call the same helper with a fixed pair and a job selected from the table.

   ```sh
   /matrix/.venv/bin/python3 -I -B /usr/local/libexec/matrix-reflex.py request local-ai-1 system.health
   ```

   The client verifies the signed, correlated reply before printing JSON.
   Exit 0 means `ok`. Exit 2 carries a signed `denied`, `busy`, `timeout` or
   `unavailable`. A runtime failure or missing verified reply exits 1. Treat
   missing data as unknown. The bridge allows 30 seconds for the worker and
   the client waits 45 seconds by default. Larger directory scans may overrun
   that deadline. Space directory requests at least 11 seconds apart.

## Trust and revocation

The bridge checks the pinned public record, file owner, signature, request ID
and freshness. Requests expire after 60 seconds. Replay receipts survive
bridge restarts for at least 180 seconds. Replies are eligible for cleanup
after five minutes while the bridge is running. Mailbox data is signed
plaintext. Keep it local and bound disk usage for the client account.

Each receiving handler checks the verified sender UID in Matrix's
`IdentityObject` against its own allowlist before doing work. This identifies
the immediate bridge. The external AI is authenticated separately by the
bridge. The bridge checks the worker's verified identity and pending job
before returning a limited response. For a future service, use a fixed
handler, a separate explicit grant and a strict result schema. The reusable
gate lives in `core/python_core/mixin/reflex_service.py`.

The Linux account is the key boundary. Processes sharing the swarm account
can access the bridge key, and processes sharing the client account can
request its jobs. Use a dedicated universe account for stronger separation.
Use a unique pairing per bridge across universes on the host.

To revoke, disable the pairing or remove grants in Registry, then **deploy
and Railgun again**. Saving Registry alone leaves running grants in place.
Stop the active bridge first if immediate revocation is required. To rotate
keys, provision a new pair name and update Registry. Retire the old mailbox
and keys as administrator once no deployment uses them. Never reuse the old
Linux UIDs while the old mailbox is present.
