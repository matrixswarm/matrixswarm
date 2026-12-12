# WordPress Plugin Guard

The guard compares plugin files to an approved set of SHA-256 hashes. It reports missing, changed and untracked plugins. **Approve** and **Mark Clean** change the trusted hashes. **Archive known-good copy** saves the files themselves. Neither archiving nor restoring changes the hashes you trust.

## Set up in Phoenix

1. Choose the real WordPress plugin directory and a unique site ID. Keep **Enforce** and **Block New** off during setup. Review the actual settings in **Show Status** because saved enforcement settings can survive a restart.
2. Verify plugins against a trusted release before approving them. The guard needs read access for scans. Keep the baseline directory outside the web root. Existing snapshot overrides stay in use.
3. To permit containment and recovery, select **Allow Railgun to provision plugin quarantine**. Save the editor to update existing service roles. Deploy the updated MatrixOS and directive together using Railgun. Check the account, agent ID and exact approved path before accepting. The directory must end in `wp-content/plugins` below `/sites/<site>/public_html` or `/var/www/<site>`.
4. In **Plugin Guard**, select **Show Status**. For a verified plugin, select **Archive known-good copy** and confirm. Check the new receipt under **Pristine archives**. Repeat after each verified upgrade. The guard does not determine whether an archived copy is safe.

**Block New** quarantines untracked plugins. **Enforce** also quarantines tracked plugins with a confirmed integrity change. Either can interrupt the site. An unreadable baseline or an inconclusive comparison needs operator review. Failed quarantine produces a critical alert. Read-only mode disables changes.

## Recover a plugin

1. Review the incident and verify that the backup predates the unwanted change. If the suspect directory is still present, quarantine it and check the receipt. No restore can overwrite an occupied destination.
2. Select **Restore archive** under **Pristine archives**. Confirm the receipt and plugin. The service restores a separate copy and retains the archive and any quarantined evidence.
3. Refresh and verify the site and the plugin hashes. If the recovered plugin differs from the approved baseline, enforcement can quarantine it again. A **Restore** action under **Quarantined plugins** puts that suspect version back and consumes its receipt. Use it only after verifying a false positive.

## Server storage and limits

Phoenix sends signed approvals for individual archive and restore operations. The Linux helper stores file contents and a SQLite journal under `/var/lib/matrixswarm/quarantine`. The copy stays on the server. Keep independent backups and protect the server volume. These files have root-only directory access with no additional application encryption.

Tripwire Lite and Plugin Guard share this service. Each grant is limited to an agent and approved paths. The service requires the same mount for the site and storage. It rejects symlinks inside plugin trees, multiply linked files, special files, nested mounts and attempts to change a pinned release. A root-owned `public_html` alias to `releases/<release>` is supported. Redeploy after changing the release. A receipt from a different root or parent directory requires administrator review.

Allow for the 20-second helper deadline, 512 MiB content limit and 20,000 entries per tree. Phoenix pages through the service's 100 most recent prioritized receipts per agent, with active items first. Older records stay on disk. A timeout or a pending record needs administrator review before retrying. Check available disk space and arrange retention separately. Removing the Railgun grant preserves saved evidence and archives.
