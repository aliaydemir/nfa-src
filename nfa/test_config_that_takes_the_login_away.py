#!/usr/bin/env python3
"""A configuration for a switch that would lock somebody out is named, and not applied to a running switch.

Since Cumulus Linux 5.9 NVUE deletes an account of its own that a configuration does not name, and it
writes the keys of an account from the configuration alone. Upload said "Uploaded" and Re-deploy
"Config applied" of such a file, and nobody could log in to the switch any more. An account without a
hash had an empty password on 5.9 and was locked later, and "nv config show" prints every password
and key as *.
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


def config(name, *keys, password="hashed-password: $6$salt$hash, "):
    rows = "".join(f", k{number}: {{key: {key}, type: ssh-ed25519}}" for number, key in enumerate(keys))[2:]
    return f"- set:\n    system:\n      hostname: leaf-v4\n      aaa:\n        user:\n          {name}: {{role: system-admin, {password}ssh: {{authorized-key: {{{rows}}}}}}}\n"


STAR, NONE = {"password": "hashed-password: '*', "}, {"password": ""}
FACTORY = {"password": "hashed-password: $y$j9T$isY/MpDAcSdgMppnXeMtf0$Pml/AJYHmBADK0pgpYmi6pbv46jnndLBCym7QDoDYU1, "}
# The words of a switch
MISSING = "Error: The requested item does not exist."
KNOWN = '{"hashed-password": "*", "role": "system-admin", "ssh": {"authorized-key": {%s}}, "state": "enabled"}'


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
                              (config("cumulus", "AAAAadmin"), ["key"]), (config("admin", "AAAAadmin", **STAR), ["other"]), ("set: {system: {aaa: {user: {cumulus: }}}}\n", ["password"]),
                              (config("cumulus", **NONE), ["password"]), (config("cumulus", **FACTORY), ["password"]), (config("cumulus", "AAAAadmin", **STAR), ["key", "password"]),
                              (config("cumulus", "'*'", OWN, **STAR), ["hidden", "password"])):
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
        reply, sent = self.redeploy(config("cumulus", "'*'"))
        self.assertEqual((reply["success"], sent), (False, ""))
        self.assertIn("leaf-v4.yaml has * as a key of cumulus, as nv config show prints it, and NVUE refuses such a file.", reply["error"])
        # Nothing to ask the switch, and nothing to keep
        reply, sent = self.redeploy(config("cumulus", OWN))
        self.assertEqual((reply["success"], "nv show system aaa user" in sent, "/etc/shadow" in sent), (True, False, False), reply)

    def on_switch(self, content, answer, refuses="", shadow="cumulus:$6$salt$ofTheSwitch:1::::::\n"):
        """(status, the calls of nv, what it said, what sudo wrote into the log) of Re-deploy on a switch that answers so"""
        _reply, sent = self.redeploy(content)
        commands = [line for line in sent[sent.index("TMP="):].splitlines() if "cleanup" not in line]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "answer").write_text(answer)
            (root / "shadow").write_text(shadow)
            for name, text in (("sudo", 'echo "$*" >> "%s/logged"; exec "$@"' % root), ("nv", """echo "$*" >> "%s/calls"
[ "$1" != show ] || { cat "%s/answer"; grep -q "^{" "%s/answer"; exit; }
[ "$1 $2" != "config apply" ] || [ -z "$REFUSES" ] || { echo "Error: refused" >&2; exit 1; }""" % (root, root, root))):
                (root / name).write_text("#!/bin/bash\n" + text + "\n")
                (root / name).chmod(0o755)
            (root / "script").write_text("\n".join(["set -eu", *commands]).replace("/etc/shadow", str(root / "shadow")) + "\n")
            ran = self.real_run(["bash", str(root / "script")], env={"PATH": f"{root}:/usr/bin:/bin", "REFUSES": refuses}, capture_output=True, text=True, timeout=20)
            calls = [call for call in (root / "calls").read_text().splitlines()]
            self.assertEqual("NFA_CONFIG_OK" in ran.stdout, ran.returncode == 0)
            return ran.returncode, [call.split(" /tmp/")[0] for call in calls], ran.stderr, (root / "logged").read_text()

    ASKED, APPLIED = "show system aaa user cumulus --applied -o json", ["config replace", "config apply -y", "config save"]

    def test_an_account_that_nvue_knows_is_not_deleted(self):
        for content, reason in ((NOBODY, "leaf-v4.yaml names no account under system aaa user. NVUE would delete cumulus, and nobody could log in any more. Nothing was changed."),
                                (config("admin"), "leaf-v4.yaml names accounts under system aaa user, and cumulus, with which NFA logs in, is not among them: NVUE would delete it. Nothing was changed.")):
            status, calls, said, _logged = self.on_switch(content, KNOWN % "")
            self.assertEqual((status, calls), (43, [self.ASKED]), said)
            self.assertIn(reason, said)
            for answer in (MISSING, "error: argument <attribute>: invalid choice: 'aaa' (choose from 'message')", "Error: Invalid Command: show system aaa user cumulus"):
                self.assertEqual(self.on_switch(content, answer)[:3], (0, [self.ASKED, *self.APPLIED], ""), answer)
            for answer in ("Error: timed out after 60s waiting for nvued response.", ""):
                status, calls, said, _logged = self.on_switch(content, answer)
                self.assertEqual((status, calls), (43, [self.ASKED]), said)
                self.assertIn("NVUE does not say whether it knows cumulus. Nothing was changed: " + answer, said)
        self.assertEqual(self.on_switch(NOBODY, MISSING, refuses="1")[:3], (1, [self.ASKED, "config replace", "config apply -y", "config detach"], "Error: refused\n"))

    def test_keys_that_only_the_switch_has_are_not_lost(self):
        """NVUE 5.14 and 5.19 empty the key file of an account whose configuration has no keys any more."""
        status, calls, said, _logged = self.on_switch(config("cumulus"), KNOWN % '"nfa": {"key": "*", "type": "ssh-ed25519"}')
        self.assertEqual((status, calls), (43, [self.ASKED]), said)
        self.assertIn("NVUE has keys for cumulus on this switch and leaf-v4.yaml has none.", said)
        for answer in (KNOWN % "", MISSING):
            self.assertEqual(self.on_switch(config("cumulus"), answer)[:3], (0, [self.ASKED, *self.APPLIED], ""))

    def test_an_account_without_a_password_keeps_that_of_the_switch(self):
        """NVIDIA's own code: "hashed-password value '*' for user cumulus will prevent password login", a warning since 5.13"""
        others = "root:*:1::::::\ncumulus2:$6$other:1::::::\n"
        for password in (STAR, NONE, FACTORY):
            for shadow, kept in ((others + "cumulus:$6$salt$ofTheSwitch:1::::::\n", ["set system aaa user cumulus hashed-password $6$salt$ofTheSwitch"]), (others, [])):
                status, calls, said, logged = self.on_switch(config("cumulus", OWN, **password), MISSING, shadow=shadow)
                self.assertEqual((status, calls), (0, ["config replace", *kept, "config apply -y", "config save"]), said)
                # sudo writes its arguments into the log of the switch
                self.assertNotIn("ofTheSwitch", logged)


if __name__ == "__main__":
    unittest.main()
