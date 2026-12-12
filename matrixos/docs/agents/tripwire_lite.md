# Tripwire Lite

Tripwire Lite watches Linux filesystem events with inotify. A file matches when
its extension is suspicious or when it has a nonempty extension outside a
configured allowlist. Review both extension lists before enabling enforcement.
An ordinary deployment of PHP files can trigger the same rules as an intrusion.

## Set permissions in Phoenix

1. In **Watch Paths**, select readable directories and choose whether to watch
   subdirectories. Directory watches are sufficient to detect new files. Use
   `watch_files` only where the agent also has file read permission.
2. Begin with **Dry run** on. With **Enforce** off, Tripwire logs detections.
   With **Enforce** on, dry runs also send alerts.
3. In **Quarantine permissions**, enter one approved absolute directory per line.
   Choose the narrowest required subtree of `/sites/<site>/public_html` or
   `/var/www/<site>`. An empty list requests no permission. Watch paths and
   historical storage settings never grant permission to move files.
4. Save and redeploy with Railgun. Review each requested directory and the
   Tripwire agent ID before accepting. Existing workspaces with the individual
   restore role acquire the archive role when you save the updated editor.
5. Check **Refresh Status**. To quarantine matching files automatically,
   enable **Enforce** and turn **Dry run** off. Watches outside approved
   roots stay in detection mode. An attempted quarantine without a working
   service or grant raises a critical `quarantine_failed` alert. Failure alerts
   have their own cooldown. Cooldowns limit notifications only.

For example, this configuration requests monitoring alone. Add
`/var/www/blog/uploads` to `quarantine_roots` only after reviewing the rules.

```json
{
  "watch_paths": [
    {"path": "/var/www/blog/uploads", "recursive": true, "watch_dirs": true, "watch_files": false}
  ],
  "quarantine_roots": [],
  "suspicious_extensions": [".php", ".phtml"],
  "dry_run": true,
  "enforce": true
}
```

## Review, archive and restore

The **Quarantine** tab displays service receipts and up to 20 recent local
failures from the current agent run. **Inspect** shows metadata including
the original path and the service digest. Failed or pending operations are
ineligible for restore. If the service times out, refresh before acting again.

Use **Archive known-good file** only after independently verifying the file.
Enter the absolute server path and explicitly confirm the capture. The service
copies the existing file under the approved root and leaves the original in
place. The archive label reflects the operator's judgment. Capture is manual.

**Restore** operates on one receipt at a time. Check the original path,
digest, and file provenance before confirming. Phoenix signs the approval.
The service refuses to overwrite an existing destination. Restoring a
quarantined file consumes its active receipt. A known-good archive remains
available for later restores. New writes still trigger monitoring.

The administrator-owned service requires the approved directory and quarantine
storage to be on the same mount. The swarm account needs no general write access
to the site. Old `quarantine_root` directories and historical alert files remain
in place and are outside this service journal. Manage these separately as an
administrator.

The panel pages through up to 100 service receipts, with active items first.
Older records remain on the server. Review [server storage and limits](./wordpress_plugin_guard.md#server-storage-and-limits)
before enabling the service. A local archive shares the site's server and needs
an independent backup.
