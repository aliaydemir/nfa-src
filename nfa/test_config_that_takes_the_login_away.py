#!/usr/bin/env python3
"""A configuration for a switch that would lock somebody out is named, and not applied to a running switch.

Since Cumulus Linux 5.9 NVUE deletes an account of its own that a configuration does not name, and it
writes the keys of an account from the configuration alone. Upload said "Uploaded" and Re-deploy
"Config applied" of such a file, and nobody could log in to the switch any more. "nv config show"
prints a password as *, and a file made of that took the one of the switch away, without a word.
"""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import test_provision_ipv6_deploy as deploy  # noqa: E402

OWN = "AAAAC3NzaC1lZDI1NTE5AAAAIOfNfaItself"
NOBODY = "- set:\n    system: {hostname: leaf-v4}\n"


def config(name, *keys, password=""):
    rows = "".join(f", k{number}: {{key: {key}, type: ssh-ed25519}}" for number, key in enumerate(keys))[2:]
    return f"- set:\n    system:\n      hostname: leaf-v4\n      aaa:\n        user:\n          {name}: {{role: system-admin, {password}ssh: {{authorized-key: {{{rows}}}}}}}\n"


STAR = {"password": "hashed-password: '*', "}


class LoginTests(unittest.TestCase):
    for method in ("run_command", "action"):
        locals()[method] = deploy.DeploymentTests.__dict__[method]

    def setUp(self):
        deploy.DeploymentTests.setUp(self)
        self.script.write_text(self.original_script.replace('KEY="ssh-ed25519 AAAA test"', f'KEY="ssh-ed25519 {OWN} nfa@provision"'))
        self.api["get_ssh_key_info"] = lambda: (f"ssh-ed25519 {OWN} nfa@provision", "ed25519", "id_ed25519.pub")
        self.api["next_deploy_order"] = iter(range(1, 99)).__next__
        self.api["claim_deploy_order"] = lambda *_args: None

    def upload(self, content):
        reply = self.action("action_upload_generated_config", {"filename": "leaf-v4.yaml", "content": content})
        self.assertTrue(reply["success"], reply)
        return reply["login_loss"]

    def test_what_takes_the_login_away(self):
        for content, loss in ((NOBODY, ["account"]), ("set: {system: {aaa: {user: {}}}}\n", ["account"]), (config("cumulus"), []), (config("cumulus", "AAAAadmin", OWN), []),
                              (config("cumulus", "AAAAadmin"), ["key"]), (config("admin", "AAAAadmin", **STAR), []), ("set: {system: {aaa: {user: {cumulus: }}}}\n", []),
                              (config("cumulus", **STAR), ["password"]), (config("cumulus", "AAAAadmin", **STAR), ["key", "password"]),
                              (config("cumulus", password="hashed-password: $6$salt$hash, "), [])):
            self.assertEqual(self.upload(content), loss, content)
            preview = self.action("action_list_generated_configs", {"hostname": "leaf-v4"})
            self.assertEqual((preview["account"], preview["login_loss"]), ("cumulus", loss), content)
        # A ZTP script without a key of NFA has none to lose
        self.script.write_text(self.original_script.replace('KEY="ssh-ed25519 AAAA test"', 'KEY=""'))
        self.assertEqual(self.upload(config("cumulus", "AAAAadmin")), [])

    def test_a_synchronization_names_the_files(self):
        source = self.root / "project/files/generated_config_folder"
        source.mkdir(parents=True)
        for name, content in (("leaf-v4", NOBODY), ("leaf-v6", config("cumulus", "AAAAadmin", **STAR)), ("leaf-link", config("cumulus", **STAR)), ("spine-1", NOBODY)):
            (source / f"{name}.yaml").write_text(content)
        with deploy.mock.patch.dict(deploy.os.environ, {"ANSIBLE_DIR": str(self.root / "project")}):
            reply = self.action("action_sync_generated_configs", {})
        self.assertEqual((reply["copied"], reply["login_loss"]), (4, {"account": ["leaf-v4.yaml", "spine-1.yaml"], "key": ["leaf-v6.yaml"], "password": ["leaf-link.yaml", "leaf-v6.yaml"]}), reply)

    def redeploy(self, content):
        """(the answer, what the switch was sent)"""
        self.calls.clear()
        device = dict(self.devices[1], config_filename="leaf-v4.yaml", deploy_order=1)
        reply = self.api["deploy_config_to_device"](device, "", content.encode())
        return reply, "".join(kwargs.get("input") or "" for argv, kwargs in self.calls if "ssh" in argv)

    def test_a_running_switch_keeps_its_login(self):
        reply, sent = self.redeploy(config("cumulus", "AAAAadmin"))
        self.assertEqual((reply["success"], sent), (False, ""))
        self.assertIn("leaf-v4.yaml has keys for cumulus without that of NFA", reply["error"])
        for content in (config("cumulus"), config("cumulus", OWN), config("admin")):
            reply, sent = self.redeploy(content)
            self.assertEqual((reply["success"], "nv show system aaa user" in sent, "/etc/shadow" in sent), (True, False, False), reply)

    def test_an_account_that_nvue_knows_is_not_deleted(self):
        _reply, sent = self.redeploy(NOBODY)
        commands = [line for line in sent[sent.index("TMP="):].splitlines() if "cleanup" not in line]
        for known in (True, False):
            with self.subTest(known=known), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for name, text in (("sudo", 'exec "$@"'), ("nv", 'echo "$*" >> "%s"; [ "$1 $2" != "config apply" ] || [ -z "$REFUSES" ] || { echo "Error: refused" >&2; exit 1; }; [ "$1" != show ] || %s' % (
                        root / "calls", "echo role" if known else "{ echo Error >&2; exit 1; }"))):
                    (root / name).write_text("#!/bin/bash\n" + text + "\n")
                    (root / name).chmod(0o755)
                (root / "script").write_text("\n".join(["set -eu", *commands]) + "\n")
                ran = self.real_run(["bash", str(root / "script")], env={"PATH": f"{root}:/usr/bin:/bin"}, capture_output=True, text=True, timeout=20)
                calls = (root / "calls").read_text().splitlines()
                self.assertEqual(calls[0], "show system aaa user cumulus --applied")
                if known:
                    self.assertEqual((ran.returncode, calls[1:]), (43, []))
                    self.assertIn("leaf-v4.yaml names no account under system aaa user. NVUE would delete cumulus, and nobody could log in any more. Nothing was changed.", ran.stderr)
                else:
                    self.assertEqual((ran.returncode, calls[2:], "NFA_CONFIG_OK" in ran.stdout), (0, ["config apply -y", "config save"], True), ran.stderr)
                    (root / "calls").unlink()
                    ran = self.real_run(["bash", str(root / "script")], env={"PATH": f"{root}:/usr/bin:/bin", "REFUSES": "1"}, capture_output=True, text=True, timeout=20)
                    self.assertEqual((ran.returncode, (root / "calls").read_text().splitlines()[2:], ran.stderr), (1, ["config apply -y", "config detach"], "Error: refused\n"))

    def test_a_star_is_no_password(self):
        """NVIDIA's own code: "hashed-password value '*' for user cumulus will prevent password login", a warning since 5.13"""
        _reply, sent = self.redeploy(config("cumulus", **STAR))
        commands = [line for line in sent[sent.index("TMP="):].splitlines() if "cleanup" not in line]
        for shadow, kept in (("root:*:1::::::\ncumulus2:$6$other:1::::::\ncumulus:$6$salt$ofTheSwitch:1::::::\n", ["set system aaa user cumulus hashed-password $6$salt$ofTheSwitch"]),
                             ("root:*:1::::::\n", [])):
            with self.subTest(shadow=shadow), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                # sudo writes its arguments into the log of the switch
                for name, text in (("sudo", 'echo "$*" >> "%s"; exec "$@"' % (root / "logged")), ("nv", 'echo "$*" >> "%s"' % (root / "calls"))):
                    (root / name).write_text("#!/bin/bash\n" + text + "\n")
                    (root / name).chmod(0o755)
                (root / "shadow").write_text(shadow)
                (root / "script").write_text("\n".join(["set -eu", *commands]).replace("/etc/shadow", str(root / "shadow")) + "\n")
                ran = self.real_run(["bash", str(root / "script")], env={"PATH": f"{root}:/usr/bin:/bin"}, capture_output=True, text=True, timeout=20)
                calls = (root / "calls").read_text().splitlines()
                self.assertEqual((ran.returncode, calls[0].startswith("config replace "), calls[1:]), (0, True, [*kept, "config apply -y", "config save"]), ran.stderr)
                self.assertNotIn("ofTheSwitch", (root / "logged").read_text())


if __name__ == "__main__":
    unittest.main()
