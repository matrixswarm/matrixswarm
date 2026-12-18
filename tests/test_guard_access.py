"""Guard access is explicit, account-wide and reversible."""
import base64
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "phoenix"))
from matrix_gui.modules.railgun import remote_shell as shell

WATCH = "/sites/example/public_html/module/Wip"
PLUGIN = "/var/www/blog/wp-content/plugins"


def capabilities():
    return shell.derive_runtime_capabilities([
        dict(name="tripwire_lite", universal_id="tw", config={"watch_paths": [
            {"path": WATCH, "grant_read": True}, "/var/www/other"]}),
        dict(name="wordpress_plugin_guard", universal_id="wp",
             config=dict(plugin_dir=PLUGIN, grant_read=True, use_agent_snapshots=True)),
    ])


class GuardPlanTests(unittest.TestCase):
    def test_same_plan_after_vault_reload(self):
        caps = capabilities()
        self.assertEqual(shell.deployment_runtime_capabilities({"runtime_capabilities": caps}), caps)
        self.assertNotIn("quarantine", caps)
        self.assertEqual([r["path"] for r in caps["guard_reads"]], [WATCH, PLUGIN])
        self.assertFalse(any("WRITE" in x for x in shell.describe_runtime_capabilities(caps)))
        self.assertNotIn("guard_reads", shell.derive_runtime_capabilities([
            dict(name="tripwire_lite", config={"watch_paths": [WATCH]}),
            dict(name="wordpress_plugin_guard", config={"plugin_dir": PLUGIN}),
            dict(name="wordpress_plugin_guard", enabled=False, config={"grant_read": True}),
        ]))

    def test_unmanaged_web_watch_is_advisory_and_grants_nothing(self):
        caps = shell.derive_runtime_capabilities([dict(name="tripwire_lite", config={
            "watch_paths": [WATCH, {"path": "/matrix/agents"}, {"path": WATCH}]})])
        self.assertEqual(caps["watch_checks"], [WATCH])
        self.assertNotIn("guard_reads", caps)
        with patch.object(shell, "_root_shell", side_effect=lambda script: script):
            cmd = shell.build_remote_matrixd_command(action="start", universe="fixture",
                linux_user="matrix-fixture", runtime_capabilities=caps)
        self.assertIn("[TRIPWIRE][WARNING]", cmd)
        self.assertNotIn("matrix-guard-access --check", cmd)
        with self.assertRaises(ValueError):
            shell.validate_runtime_capabilities(dict(caps, watch_checks=["/tmp/test"]))

    def test_reject_invalid_and_implicit_grants(self):
        for override in ({"path": "/etc"}, {"path": WATCH+"/../other"}, {"path": "/sites/site"},
                         {"kind": "write"}, {"files": "false"}, {"mode": "rwx"}, {"uid": "bad/id"}):
            caps = capabilities()
            caps["guard_reads"][0].update(override)
            with self.subTest(override=override), self.assertRaises(ValueError):
                shell.validate_runtime_capabilities(caps)
        for cfg in ({"grant_read": "true"}, {"grant_read": True, "plugin_dir": "/var/www/site"},
                    {"snapshot_root": "/opt/swarm/site", "use_agent_snapshots": True}):
            with self.assertRaises(ValueError):
                shell.derive_runtime_capabilities(dict(name="wordpress_plugin_guard", universal_id="wp", config=cfg))

    def test_preflight_before_stop_and_cleanup_on_failure(self):
        caps = capabilities()
        with patch.object(shell, "_root_shell", side_effect=lambda script: script):
            cmd = shell.build_remote_matrixd_command(action="restart", universe="fixture",
                linux_user="matrix-fixture", runtime_capabilities=caps)
        self.assertLess(cmd.index("matrix-guard-access --check-replacement"), cmd.index("matrixd kill"))
        self.assertIn("trap 'guard_cleanup' EXIT", cmd)
        self.assertLess(cmd.index("matrixd boot"), cmd.index("trap - EXIT"))
        self.assertNotIn("NOPASSWD: /matrix/.venv/bin/python3 -I -B /matrix/scripts/matrix-guard-access", cmd)
        plan = next(line for line in cmd.splitlines() if "matrix-guard-access --check" in line)
        self.assertEqual(json.loads(base64.b64decode(plan.split()[-2])), caps["guard_reads"])
        if shutil.which("sh"):
            subprocess.run(["sh", "-n"], input=cmd, text=True, check=True)


@unittest.skipUnless(sys.platform.startswith("linux") and Path("/usr/bin/setfacl").is_file(),
                     "Linux POSIX ACL tools required")
class GuardACLTests(unittest.TestCase):
    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("guard_access", str(ROOT / "matrixos/scripts/matrix-guard-access"))
        self.helper = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.helper)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.helper.STATE = self.home / "journal"
        self.helper.STATE.mkdir()
        self.account = self.helper.pwd.struct_passwd(("matrix-fixture", "", 60001, 60001, "", "/", "/bin/false"))
        self.entries = capabilities()["guard_reads"]
        self.helper.validate(self.entries)
        for idx, entry in enumerate(self.entries):
            root = self.home / str(idx)
            root.mkdir(mode=0o700)
            entry["path"] = str(root)
        self.first = self.entries[0]["path"]
        self.helper.check_as = lambda account, entry, shallow=False: not shallow

    def apply(self, entries):
        self.helper.reconcile(self.account, "fixture", entries)

    def acl(self, path):
        with self.helper.directory(path) as fd:
            return self.helper.acl(fd)

    def test_apply_repeat_shrink_and_remove(self):
        original = self.acl(self.first)
        self.apply(self.entries)
        self.apply(self.entries)
        self.assertIn("user:60001:r-x", self.acl(self.first))
        self.apply(self.entries[1:])
        self.assertEqual(self.acl(self.first), original)
        self.apply([])
        self.assertEqual(self.acl(self.entries[1]["path"]), original)
        self.assertFalse(list(self.helper.STATE.iterdir()))

    def test_existing_unmanaged_read_is_preserved(self):
        subprocess.run(["setfacl", "-m", "u:60001:r-x", self.first], check=True)
        before = self.acl(self.first)
        self.helper.check_as = lambda *a, **kw: True
        self.apply(self.entries[:1])
        self.apply([])
        self.assertEqual(self.acl(self.first), before)
        self.assertFalse(list(self.helper.STATE.iterdir()))

    def test_recursive_replacement_cannot_borrow_old_child_grant(self):
        parent = dict(self.entries[0], recursive=True)
        child = dict(parent, path=self.first + "/child", recursive=False)
        Path(child["path"]).mkdir(mode=0o700)
        self.apply([child])
        journal = next(self.helper.STATE.glob("*.json"))
        before = journal.read_bytes(), self.acl(child["path"])
        # The current swarm can read everything until its grants are revoked.
        self.helper.check_as = lambda *args, **kwargs: True

        def check(entries):
            self.helper.reconcile(self.account, "fixture", entries, check_only=True)

        with self.assertRaisesRegex(ValueError, "lose child access.*child"):
            check([parent])
        check([dict(parent, recursive=False)])
        check([parent, child])
        sibling = self.first + "-other"
        Path(sibling).mkdir()
        check([dict(parent, path=sibling)])
        self.assertEqual(before, (journal.read_bytes(), self.acl(child["path"])))
        self.apply([parent, child])
        self.apply([])
        self.assertNotIn("user:60001:", self.acl(child["path"]))

    def test_replacement_needs_original_parent_traversal_only(self):
        child = dict(self.entries[0], path=self.first + "/child")
        Path(child["path"]).mkdir()
        for mode in (0o700, 0o701):
            os.chmod(self.first, mode)
            self.apply(self.entries[:1])
            with patch.object(self.helper, "check_as", return_value=True):
                def preflight():
                    self.helper.reconcile(self.account, "fixture", [child], check_only=True)
                if mode == 0o700:
                    with self.assertRaisesRegex(ValueError, "lose parent traversal"):
                        preflight()
                else:
                    preflight()
            self.apply([])

    def test_check_only_probes_existing_grant_and_retains_it(self):
        self.apply(self.entries)
        before = self.acl(self.first)
        with patch.object(self.helper, "check_as", side_effect=ValueError("child access required")):
            with self.assertRaisesRegex(ValueError, "child access"):
                self.helper.reconcile(self.account, "fixture", self.entries, check_only=True)
        self.assertEqual(before, self.acl(self.first))
        self.apply([])

    def test_failed_probe_rolls_back(self):
        def check(account, entry, shallow=False):
            if not shallow:
                raise ValueError("unreadable plugin file")
            return False
        self.helper.check_as = check
        with self.assertRaisesRegex(ValueError, "unreadable"):
            self.apply(self.entries)
        for entry in self.entries:
            self.assertNotIn("user:60001:", self.acl(entry["path"]))
        self.assertFalse(list(self.helper.STATE.iterdir()))

    def test_no_mask_widening_no_admin_overwrite(self):
        subprocess.run(["setfacl", "-m", "u:60002:r--", self.first], check=True)
        before = self.acl(self.first)
        with self.assertRaisesRegex(ValueError, "mask"):
            self.apply(self.entries)
        self.assertEqual(self.acl(self.first), before)
        subprocess.run(["setfacl", "-m", "u:60002:r-x", self.first], check=True)
        self.apply(self.entries)
        subprocess.run(["setfacl", "-m", "u:60003:r-x", self.first], check=True)
        edited = self.acl(self.first)
        with self.assertRaisesRegex(ValueError, "journal"):
            self.apply([])
        self.assertEqual(self.acl(self.first), edited)

    def test_release_alias_is_strict_and_revocation_uses_original_directory(self):
        logical = "/sites/blog/public_html/module/Wip"
        physical = "/sites/blog/releases/v1/module/Wip"
        with patch.object(self.helper, "directory") as directory, \
                patch.object(self.helper.os, "stat") as stat, patch.object(self.helper.os, "fstat") as fstat, \
                patch.object(self.helper.os, "readlink") as readlink:
            directory.return_value.__enter__.return_value = 77
            stat.return_value.st_mode = 0o120777
            fstat.return_value.st_mode = 0o40755
            fstat.return_value.st_uid = stat.return_value.st_uid = 0
            readlink.return_value = "releases/v1"
            self.assertEqual(self.helper.physical_root(logical), physical)
            for bad in ("/tmp", "../other", "releases/..", "releases/a/b"):
                readlink.return_value = bad
                with self.assertRaises(ValueError):
                    self.helper.physical_root(logical)
            readlink.return_value = "releases/v1"
            stat.return_value.st_uid = 999
            with self.assertRaises(ValueError):
                self.helper.physical_root(logical)
        original = self.acl(self.first)
        with patch.object(self.helper, "physical_root", return_value=self.first):
            self.apply([dict(self.entries[0], path=logical)])
        with patch.object(self.helper, "physical_root", side_effect=AssertionError("alias reused")):
            self.apply([])
        self.assertEqual(self.acl(self.first), original)

    def test_nested_requests_require_explicit_child_and_revoke_both(self):
        child = Path(self.first) / "child"
        child.mkdir(mode=0o700)
        original = self.acl(str(child))
        self.apply(self.entries[:1])
        self.assertEqual(self.acl(str(child)), original)
        self.apply([])
        self.helper.check_as = lambda account, entry, shallow=False, **kwargs: not shallow
        self.apply([dict(self.entries[0], path=str(child)), self.entries[0]])
        self.assertIn("user:60001:r-x", self.acl(str(child)))
        self.apply([])
        self.assertEqual(self.acl(str(child)), original)

    def test_no_follow_or_replacement(self):
        self.apply(self.entries)
        backup = self.home / "original"
        os.rename(self.first, backup)
        os.symlink(backup, self.first)
        with self.assertRaises(OSError):
            self.apply([])
        os.unlink(self.first)
        os.mkdir(self.first, 0o700)
        with self.assertRaisesRegex(ValueError, "journal"):
            self.apply([])
        self.assertNotIn("user:60001:", self.acl(self.first))
