"""The nightly scan keeps the pending mark of devices it could not check."""

import grp
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CRON = (ROOT / "nfa" / "fabric-scan-cron.sh").read_text(encoding="utf-8")
BOX = "╔════════════════════════════════════════════╗\n║ {:<42} ║\n╚════════════════════════════════════════════╝\n\n"
RECAP = "\nPLAY RECAP *********************************************************************\n"


def diff_output(changed=(), unreachable=(), no_result=(), in_sync=0, colour=False):
    """Text the diff playbook prints for its summary task and the recap."""
    total = len(changed) + len(unreachable) + len(no_result) + in_sync
    text = BOX.format("CONFIG DIFF SUMMARY:")
    text += f"  TOTAL: {total:3d} switches\n  ✓ No changes: {in_sync:3d}\n  ✗ With changes: {len(changed):3d}\n"
    if unreachable:
        text += f"  ⚠ Unreachable: {len(unreachable):3d}\n"
    if no_result:
        text += f"  ⚠ No diff result: {len(no_result):3d}\n"
    if unreachable:
        text += "\n" + BOX.format("UNREACHABLE SWITCHES:")
        text += "".join(f"⚠ {host}\n" for host in unreachable)
    if no_result:
        text += "\n" + BOX.format("SWITCHES WITHOUT DIFF RESULT:")
        text += "".join(f"⚠ {host} (reachable but diff did not complete)\n" for host in no_result)
    if changed:
        text += "\n" + BOX.format("SWITCHES WITH CHANGES:")
        text += "".join(f"✗ {host}: 3 changes (+2 -1)\n    - set:\n        mtu: 9000\n" for host in changed)
    if colour:
        text = "".join(f"\x1b[0;32m{line}\x1b[0m\n" for line in text.splitlines())
    return "TASK [Display Diff Summary] ****************************************************\n" + text + RECAP


@unittest.skipUnless(shutil.which("flock"), "flock is required for runtime locking")
class FabricScanCronUncheckedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tools = self.root / "bin"
        self.tools.mkdir()
        # A copy of the script that an installed NFA configuration cannot
        # point at a real project or web root.
        self.cron = self.root / "fabric-scan-cron.sh"
        self.cron.write_text(CRON.replace("/usr/local/bin/nfa-config", str(self.root / "no-nfa-config")),
                             encoding="utf-8")
        self.playbook_output = self.root / "playbook-output.txt"
        self.playbook_status = self.root / "playbook-status.txt"
        self.playbook_status.write_text("0")
        # Stand-in for ansible-playbook: replays a prepared output, reaches nothing.
        playbook = self.tools / "ansible-playbook"
        self.seen = self.root / "seen"
        playbook.write_text('#!/bin/bash\necho "$PWD|$*|$ANSIBLE_COLLECTIONS_PATH" > %s\n'
                            'cat "$CRON_PLAYBOOK_OUTPUT"\nexit "$(cat "$CRON_PLAYBOOK_STATUS")"\n' % self.seen)
        playbook.chmod(0o755)
        hosts = self.root / "repo" / "inventory" / "host_vars"
        hosts.mkdir(parents=True)
        for host in ("leaf1", "leaf2", "leaf3", "tor1"):
            (hosts / f"{host}.yaml").write_text("{}\n")
        self.web = self.root / "web"
        self.web.mkdir()
        self.cache = self.web / "fabric-scan-cache.json"
        self.environment = dict(
            os.environ,
            WEB_ROOT=str(self.web),
            ANSIBLE_DIR=str(self.root / "repo"),
            NFA_DIR=str(ROOT / "nfa"),
            FABRIC_LOCK_DIR=str(self.root / "locks"),
            FABRIC_LOCK_GROUP=grp.getgrgid(os.getgid()).gr_name,
            CRON_PLAYBOOK_OUTPUT=str(self.playbook_output),
            CRON_PLAYBOOK_STATUS=str(self.playbook_status),
            PATH=str(self.tools) + os.pathsep + os.environ["PATH"])
        self.environment.pop("FABRIC_LOCK_FILE", None)

    def run_cron(self, output, **extra_env):
        self.playbook_output.write_text(output, encoding="utf-8")
        return subprocess.run(["bash", str(self.cron)], env=dict(self.environment, **extra_env),
                              capture_output=True, text=True, timeout=15)

    def pending(self):
        return json.loads(self.cache.read_text())["pendingDevices"]

    def previous_cache(self, devices):
        self.cache.write_text(json.dumps({"timestamp": 1700000000000, "pendingDevices": devices}))

    def deploy_result(self, run, host, **fields):
        """A per-host result file as the deploy playbook leaves it in backups/<run>/."""
        result = dict({"host": host, "playbook": "deploy", "status": "applied", "deploy_timestamp": run}, **fields)
        path = self.root / "repo" / "backups" / run / f"{host}-result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=4) + "\n")
        return path

    def test_the_scan_finds_the_collections_that_the_pages_find(self):
        # The project had brought them with it, in collections/: Diff on the
        # page worked, and the scan of every night did not know the module
        self.assertEqual(self.run_cron(diff_output(in_sync=4), HOME="/home/noc").returncode, 0)
        project = str(self.root / "repo")
        self.assertEqual(self.seen.read_text(), "%s|playbooks/diff_switch_configs.yaml|%s/collections:"
                         "/home/noc/.ansible/collections:/usr/share/ansible/collections\n" % (project, project))

    def test_mark_older_than_an_applied_deploy_does_not_come_back(self):
        # previous_cache() is stamped 2023-11-14T22:13:20Z; tor1 was deployed the next morning.
        self.previous_cache(["tor1", "leaf3"])
        self.deploy_result("20231114-090000", "tor1", status="failed", finished_utc="2023-11-14T09:00:40Z")
        self.deploy_result("20231115-080000", "tor1", finished_utc="2023-11-15T08:00:40Z")
        self.deploy_result("20231115-080000", "leaf2", finished_utc="2023-11-15T08:00:41Z")
        result = self.run_cron(diff_output(changed=["leaf1"], unreachable=["tor1"], no_result=["leaf3"], in_sync=1))
        self.assertEqual(result.returncode, 0, result.stderr)
        # leaf3 has no deploy on record and keeps its mark.
        self.assertEqual(sorted(self.pending()), ["leaf1", "leaf3"])
        self.assertIn("2 device(s) could not be checked (unreachable or no diff result); "
                      "kept 1 earlier pending mark(s)", result.stderr)
        self.assertIn("1 earlier pending mark(s) not kept: deployed after the previous scan", result.stderr)

    def test_incomplete_or_simultaneous_restore_prevents_clearing_pending(self):
        self.deploy_result("20231115-080000", "tor1", finished_utc="2023-11-15T08:00:40Z")
        restore = self.deploy_result("20231115-090000", "tor1", playbook="restore", status="restored",
                                     finished_utc="2023-11-15T08:00:40Z")
        for content in (restore.read_text(), '{"playbook": "restore",', '{"finished_utc": "unknown"}'):
            with self.subTest(content=content):
                self.previous_cache(["tor1"])
                restore.write_text(content)
                result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.pending(), ["tor1"])

    def test_mark_stays_when_no_applied_deploy_is_newer_than_it(self):
        cases = {
            "deployed before the scan": [("20231114-090000", dict(finished_utc="2023-11-14T09:00:40Z"))],
            "deploy failed": [("20231115-080000", dict(status="failed", finished_utc="2023-11-15T08:00:40Z"))],
            "restored after the deploy": [("20231115-080000", dict(finished_utc="2023-11-15T08:00:40Z")),
                                          ("20231115-090000", dict(playbook="restore", finished_utc="2023-11-15T09:00:40Z"))],
            "failed after the deploy": [("20231115-080000", dict(finished_utc="2023-11-15T08:00:40Z")),
                                        ("20231115-090000", dict(status="failed", finished_utc="2023-11-15T09:00:40Z"))],
            "no finish time": [("20231115-080000", dict())],
            "finish time unreadable": [("20231115-080000", dict(finished_utc="tomorrow"))],
        }
        for label, results in cases.items():
            with self.subTest(label):
                shutil.rmtree(self.root / "repo" / "backups", ignore_errors=True)
                self.previous_cache(["tor1"])
                for run, fields in results:
                    self.deploy_result(run, "tor1", **fields)
                result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.pending(), ["tor1"])
                self.assertIn("kept 1 earlier pending mark(s)", result.stderr)
                self.assertNotIn("not kept", result.stderr)
        with self.subTest("result file is not JSON"):
            shutil.rmtree(self.root / "repo" / "backups", ignore_errors=True)
            self.previous_cache(["tor1"])
            self.deploy_result("20231115-080000", "tor1").write_text("{not json")
            result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
            self.assertEqual(self.pending(), ["tor1"])
        with self.subTest("another host with a longer name was deployed"):
            shutil.rmtree(self.root / "repo" / "backups", ignore_errors=True)
            self.previous_cache(["tor1"])
            self.deploy_result("20231115-080000", "lab-tor1", finished_utc="2023-11-15T08:00:40Z")
            result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
            self.assertEqual(self.pending(), ["tor1"])

    def test_unchecked_devices_keep_their_mark_and_checked_ones_lose_it(self):
        mixed = dict(changed=["leaf1"], unreachable=["tor1"], no_result=["leaf3"], in_sync=1)
        for label, extra_env, colour in (("utf8", {"LC_ALL": "C.UTF-8"}, False),
                                         ("posix", {"LC_ALL": "C", "LANG": "C"}, False),
                                         ("coloured", {"LC_ALL": "C"}, True)):
            with self.subTest(label):
                self.previous_cache(["leaf3", "tor1", "leaf2"])
                result = self.run_cron(diff_output(colour=colour, **mixed), **extra_env)
                self.assertEqual(result.returncode, 0, result.stderr)
                # leaf2 was checked and is in sync; leaf3 and tor1 were not checked.
                self.assertEqual(sorted(self.pending()), ["leaf1", "leaf3", "tor1"])
                self.assertEqual(len(self.pending()), 3)
                self.assertIn("2 device(s) could not be checked (unreachable or no diff result); "
                              "kept 2 earlier pending mark(s)", result.stderr)
                cache = json.loads(self.cache.read_text())
                self.assertEqual(sorted(cache), ["checkedDevices", "files", "pendingDevices", "timestamp"])
                self.assertEqual(cache["checkedDevices"], ["leaf1", "leaf2"])
                self.assertGreater(cache["timestamp"], 1700000000000)

    def test_it_says_which_generated_file_was_compared(self):
        """As html/edit-config.sh names it: a file generated afterwards, with other content, was not compared."""
        folder = self.root / "repo" / "files" / "generated_config_folder"
        folder.mkdir(parents=True)
        for name, text in (("leaf1.yaml", "a"), ("leaf1.yml", "not this one"), ("leaf2.yml", "b"), ("tor1.yaml", "c")):
            (folder / name).write_text(text)
        result = self.run_cron(diff_output(changed=["leaf1"], unreachable=["tor1"], in_sync=2))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.cache.read_text())["files"], {
            host: hashlib.sha256(text).hexdigest()[:16] for host, text in (("leaf1", b"a"), ("leaf2", b"b"))})
        self.assertIn("hashlib.sha256(handle.read()).hexdigest()[:16]", (ROOT / "html" / "edit-config.sh").read_text())

    def test_unreachable_device_without_an_earlier_mark_is_not_added(self):
        self.previous_cache(["leaf2"])
        result = self.run_cron(diff_output(changed=["leaf1"], unreachable=["tor1"], in_sync=2))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["leaf1"])
        self.assertIn("1 device(s) could not be checked", result.stderr)
        self.assertIn("kept 0 earlier pending mark(s)", result.stderr)

    def test_without_a_previous_cache_only_changed_devices_are_written(self):
        for content in (None, "{not json", "[]"):
            with self.subTest(content=content):
                if content is None:
                    self.cache.unlink(missing_ok=True)
                else:
                    self.cache.write_text(content)
                result = self.run_cron(diff_output(changed=["leaf1"], unreachable=["tor1"], no_result=["leaf3"]))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.pending(), ["leaf1"])

    def test_contradictory_sections_leave_the_entire_previous_cache_untouched(self):
        self.previous_cache(["tor1"])
        before = self.cache.read_bytes()
        result = self.run_cron(diff_output(changed=["leaf2"], unreachable=["leaf2"], in_sync=1))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.cache.read_bytes(), before)

    def test_failed_or_entirely_skipped_recap_cannot_clear_a_mark(self):
        self.previous_cache(["leaf1"])
        before = self.cache.read_bytes()
        for stats in ("ok=0 skipped=8", "ok=1 failed=1", "ok=3 unreachable=1"):
            result = self.run_cron(diff_output(in_sync=1) + "leaf1 : " + stats + "\n")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.cache.read_bytes(), before)

    def test_untargeted_hosts_keep_marks_and_stay_out_of_checked_devices(self):
        (self.root / "repo/inventory/inventory.ini").write_text("[leaf]\nleaf1\nleaf2\n[tor]\ntor1\n")
        self.previous_cache(["tor1", "leaf1"])
        result = self.run_cron(diff_output(in_sync=2) +
                               "leaf1 : ok=12 changed=0\nleaf2 : ok=12 changed=0\nlocalhost : ok=2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["tor1"])
        self.assertEqual(json.loads(self.cache.read_text())["checkedDevices"], ["leaf1", "leaf2"])

    def test_wrong_host_or_future_deploy_cannot_clear_unchecked_host(self):
        path = self.deploy_result("20231115-080000", "tor1")
        for host, stamp in (("leaf1", "2023-11-15T08:00:40Z"), ("tor1", "2099-12-25T13:47:40Z")):
            path.write_text(json.dumps(dict(host=host, finished_utc=stamp, status="applied", playbook="deploy")))
            self.previous_cache(["tor1"])
            result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.pending(), ["tor1"])

    def test_ini_hosts_need_no_host_vars_file(self):
        for name in ("hosts", "inventory.ini"):
            with self.subTest(name):
                inventory = self.root / "repo" / "inventory" / name
                inventory.write_text("[leaf]\nleaf1 ansible_host=192.0.2.1\n[spine]\n"
                                     "spine1:2222 ansible_host=192.0.2.2\nspine2\n"
                                     "[fabric:children]\nspine\n[spine:vars]\nansible_user=me\n")
                self.previous_cache(["spine2"])
                result = self.run_cron(diff_output(changed=["leaf1", "spine1"], unreachable=["spine2"]))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.pending(), ["leaf1", "spine1", "spine2"])

    def test_expanded_ini_ranges_keep_changes_and_unchecked_hosts(self):
        inventory = self.root / "repo" / "inventory" / "inventory.ini"
        for pattern, changed, unchecked in (
            ("leaf[1:3]", "leaf1", "leaf2"),
            ("spine[01:03]:2222", "spine01", "spine02"),
            ("[a:c]-leaf", "a-leaf", "b-leaf"),
        ):
            with self.subTest(pattern=pattern):
                inventory.write_text(f"[leaf]\n{pattern}\n[tor]\ntor1\n")
                self.previous_cache([unchecked, "tor1"])
                third = {"leaf1": "leaf3", "spine01": "spine03", "a-leaf": "c-leaf"}[changed]
                recap = "".join(f"{host} : ok=1\n" for host in [changed, unchecked, third, "tor1"])
                result = self.run_cron(diff_output(changed=[changed], unreachable=[unchecked], in_sync=2) + recap)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.pending(), [changed, unchecked])

    def test_range_without_named_recap_does_not_clear_an_earlier_mark(self):
        (self.root / "repo/inventory/inventory.ini").write_text("[leaf]\nleaf[1:3]\n[tor]\ntor1\n")
        self.previous_cache(["tor1"])
        result = self.run_cron(diff_output(changed=["leaf2"], in_sync=2))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["leaf2", "tor1"])
        self.assertEqual(json.loads(self.cache.read_text())["checkedDevices"], ["leaf2"])

    def test_name_outside_the_inventory_is_ignored(self):
        self.previous_cache(["ghost", "tor1"])
        result = self.run_cron(diff_output(unreachable=["ghost", "tor1"], in_sync=3))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["tor1"])

    def test_recap_cannot_claim_clean_hosts_if_it_omits_the_only_change(self):
        (self.root / "repo/inventory/inventory.ini").write_text("[leaf]\nleaf1\nleaf2\n")
        self.previous_cache(["leaf2"])
        result = self.run_cron(diff_output(changed=["tor1"], in_sync=1) +
                               "leaf1 : ok=12 changed=0\nleaf2 : ok=12 changed=0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["leaf2"])
        self.assertEqual(json.loads(self.cache.read_text())["checkedDevices"], [])

    def test_double_recap_or_truncated_host_cannot_clear_previous_cache(self):
        clean = diff_output(in_sync=4)
        for output in (clean + diff_output(changed=["leaf2"], in_sync=3),
                       clean + diff_output(changed=["leaf2"], in_sync=3).split(RECAP)[0],
                       clean + "leaf2 : ok=",
                       clean + "leaf2 : ok=2 changed=0 unrea"):
            self.previous_cache(["leaf2"])
            self.assertNotEqual(self.run_cron(output).returncode, 0)
            self.assertEqual(self.pending(), ["leaf2"])

    def test_fully_checked_scan_clears_every_earlier_mark_silently(self):
        self.previous_cache(["leaf2", "tor1"])
        result = self.run_cron(diff_output(in_sync=4))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), [])
        self.assertNotIn("could not be checked", result.stderr)

    def test_zero_exit_is_not_enough_to_publish_a_scan(self):
        valid = diff_output(changed=["leaf1"], unreachable=["tor1"], in_sync=2)
        for output in ("skipping: no hosts matched" + RECAP, diff_output(),
                       valid.split(RECAP)[0], valid.replace("✗ leaf1:", "✗ ??:"),
                       valid.replace("⚠ tor1", ""), valid.replace("TOTAL:   4", "TOTAL:   5"),
                       diff_output(changed=["leaf1", "leaf1"])):
            with self.subTest(output=output):
                self.previous_cache(["tor1"])
                before = self.cache.read_bytes()
                result = self.run_cron(output)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.cache.read_bytes(), before)
                self.assertIn("keeping existing cache", result.stderr)

    def test_total_of_only_the_compared_hosts_is_read_like_the_newer_form(self):
        # Older diff playbooks list the unreachable switches on top of TOTAL.
        self.previous_cache(["leaf2", "tor1"])
        output = diff_output(changed=["leaf1"], unreachable=["tor1"], in_sync=2)
        result = self.run_cron(output.replace("TOTAL:   4", "TOTAL:   3"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pending(), ["leaf1", "tor1"])
        self.assertEqual(json.loads(self.cache.read_text())["checkedDevices"], ["leaf1", "leaf2", "leaf3"])

    def test_partial_write_and_failed_publication_leave_cache_intact(self):
        self.previous_cache(["tor1"])
        before = self.cache.read_bytes()
        for tool, script in (("tee", 'printf "{" > "$1"; exit 1'),
                             ("tee", 'printf "{" > "$1"; exit 0'),
                             ("chown", "exit 1"), ("chmod", "exit 1"), ("mv", "exit 1")):
            with self.subTest(tool=tool, script=script):
                command = self.tools / tool
                command.write_text("#!/bin/bash\n" + script + "\n")
                command.chmod(0o755)
                try:
                    result = self.run_cron(diff_output(changed=["leaf1"], in_sync=3))
                finally:
                    command.unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot publish", result.stderr)
                self.assertEqual(self.cache.read_bytes(), before)
                self.assertFalse(list(self.web.glob("fabric-scan-cache.json.tmp.*")))

    def test_failed_playbook_keeps_the_old_cache(self):
        self.previous_cache(["leaf2"])
        before = self.cache.read_text()
        self.playbook_status.write_text("2")
        result = self.run_cron(diff_output(unreachable=["tor1"], in_sync=3))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.cache.read_text(), before)


if __name__ == "__main__":
    unittest.main()
