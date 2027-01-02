#!/usr/bin/env python3
"""A new switch keeps the password, the account and the key that the ZTP script gives it.

Since Cumulus Linux 5.9 cumulus is an account of NVUE's own. The script sets the password as a hash,
which passes by the hook that tells NVUE: the next "nv config apply", such as the one of "Set
hostname", put the password of the factory back. A config without an account deleted cumulus with the
key of NFA, behind "Config applied and saved", and one with keys of its own took that key away. An
account without a hash had an empty password on 5.9 and was locked on 5.14; "nv config show" prints
every password as *, which locks it as well.
"""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nfa"))

from test_provision_devices_yaml_null import render_ui_ztp_template  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOfNfaItself nfa@provision"
# What a switch with 5.19 and one with 5.3 say, word for word
KNOWN = '{"full-name": "cumulus,,,", "hashed-password": "*", "role": "system-admin", "ssh": {"authorized-key": {}}, "state": "enabled"}'
WITH_KEYS = KNOWN.replace('"authorized-key": {}', '"authorized-key": {"nfa": {"key": "*", "type": "ssh-ed25519"}}')
MISSING = "Error: The requested item does not exist."
# 5.0 and 5.1, and 5.2 and 5.3: they have no accounts
NO_ACCOUNTS = ("usage: nv show system [options] <attribute> ...\nerror: argument <attribute>: invalid choice: 'aaa' (choose from 'message')",
               "Error: Invalid Command: show system aaa user cumulus")
FACTORY = "$y$j9T$isY/MpDAcSdgMppnXeMtf0$Pml/AJYHmBADK0pgpYmi6pbv46jnndLBCym7QDoDYU1"
NV = """#!/bin/bash
echo "$*" >> "$CALLS"
case "$*" in
    "show system aaa user cumulus --applied -o json") echo "$ANSWER"; [ "${ANSWER::1}" = "{" ]; exit ;;
    "$REFUSED"*) exit 1 ;;
esac
"""
SCRIPTS = {
    "cumulus-ztp.sh": (ROOT / "html/cumulus-ztp.sh").read_text(encoding="utf-8"),
    "provision.html": render_ui_ztp_template("5.14.0", "Nvidia@123", "192.168.100.200", 'KEY=""'),
}


def config(user=""):
    """A config as a site writes it, with *user* below system aaa user."""
    return "- header: {model: SN5600}\n- set:\n    interface: {swp1: {type: swp}}\n    system:\n      hostname: leaf-01\n" + (
        f"      aaa:\n        user:\n{user}" if user else "")


def account(name, *keys, password="$6$site$hash"):
    lines = [f"          {name}:", "            role: system-admin", *([f"            hashed-password: {password}"] if password else [])]
    if keys:
        lines += ["            ssh:", "              authorized-key:"]
        for number, key in enumerate(keys):
            lines += [f"                admin{number}:", f"                  key: {key}", "                  type: ssh-ed25519"]
    return "\n".join(lines) + "\n"


class LoginTests(unittest.TestCase):
    def run_script(self, text, program, *, answer=KNOWN, staged=None, key=KEY, refused="nothing"):
        """(status, the calls of nv and of the hook, what the script said)"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "python3").symlink_to(sys.executable)
            for name, body in (("nv", NV), ("hook", '#!/bin/bash\necho "hook for $PAM_USER" >> "$CALLS"\n')):
                (root / name).write_text(body, encoding="utf-8")
                (root / name).chmod(0o755)
            (root / "shadow").write_text("root:*:1:0:99999:7:::\ncumulus:$6$salt$ofNFA:20000:0:99999:7:::\n", encoding="utf-8")
            (root / "calls").touch()
            (root / "startup.yaml").write_text(config() if staged is None else staged, encoding="utf-8")
            text = text.replace("/etc/shadow", str(root / "shadow")).replace(
                "/usr/lib/cumulus/reconcile_password_with_nvue.sh", str(root / "hook"))
            (root / "script").write_text(text, encoding="utf-8")
            ran = subprocess.run(
                ["bash", "-c", f'source "$ROOT/script"; KEY="$NFA_KEY"; MY_HOSTNAME=leaf-01\n{program}'],
                env={"PATH": f"{root}:/usr/bin:/bin", "ROOT": str(root), "CALLS": str(root / "calls"), "NFA_KEY": key,
                     "ANSWER": answer, "REFUSED": refused, "LC_ALL": "C.UTF-8"},
                capture_output=True, text=True, timeout=30)
            calls = (root / "calls").read_text(encoding="utf-8").replace(str(root), "")
            return ran.returncode, calls.splitlines(), ran.stdout + ran.stderr

    def applied(self, text, **more):
        status, calls, said = self.run_script(text, 'apply_generated_config "$ROOT/startup.yaml"', **more)
        return status, [call for call in calls if not call.startswith("show")], said

    def test_a_config_without_an_account_does_not_delete_the_login(self):
        replace, apply = ["config replace /startup.yaml"], ["config apply -y", "config save"]
        for source, text in SCRIPTS.items():
            with self.subTest(source):
                status, calls, said = self.applied(text)
                self.assertEqual((status, calls), (0, [
                    *replace, "set system aaa user cumulus role system-admin", "set system aaa user cumulus hashed-password $6$salt$ofNFA", *apply]), said)
                self.assertIn("The config names no account; cumulus stays", said)
                # Before 5.9, and on a switch that came up with a config without it, NVUE leaves the account alone: naming it is refused there
                for answer in (MISSING, *NO_ACCOUNTS):
                    self.assertEqual(self.applied(text, answer=answer)[:2], (0, [*replace, *apply]))
                # Whoever names an account of their own means it
                for users in (account("admin"), account("cumulus")):
                    self.assertEqual(self.applied(text, staged=config(users))[:2], (0, [*replace, *apply]))
                # A single mapping, as "nv config show" of old releases has it, and a file that only NVUE can judge
                self.assertEqual(len(self.applied(text, staged="set:\n  system: {hostname: leaf-01}\n")[1]), 5)
                self.assertEqual(self.applied(text, staged="- set: [\n")[:2], (0, [*replace, *apply]))

    def test_no_answer_is_not_no_account(self):
        """NVUE that was asked too early: cumulus was deleted, and ZTP ended as done."""
        for source, text in SCRIPTS.items():
            for answer in ("Error: timed out after 60s waiting for nvued response.", ""):
                with self.subTest(source, answer=answer):
                    status, calls, said = self.applied(text, answer=answer)
                    self.assertEqual((status, calls), (1, ["config replace /startup.yaml"]), said)
                    self.assertIn("NVUE does not say whether it knows cumulus", said)

    def test_the_key_of_nfa_is_among_those_that_nvue_writes(self):
        own = KEY.split()[1]
        for source, text in SCRIPTS.items():
            with self.subTest(source):
                status, calls, said = self.applied(text, staged=config(account("cumulus", "AAAAsomebody", "AAAAelse")))
                self.assertEqual((status, calls[1:3]), (0, [f"set system aaa user cumulus ssh authorized-key nfa key {own}",
                                                            "set system aaa user cumulus ssh authorized-key nfa type ssh-ed25519"]), said)
                for staged, key in ((account("cumulus", "AAAAsomebody", own), KEY), (account("cumulus", "AAAAsomebody"), "")):
                    self.assertEqual(len(self.applied(text, staged=config(staged), key=key)[1]), 3)
                # A config without keys empties the file of a switch that got some from NVUE before
                for staged, more in ((account("cumulus"), 2), (account("admin"), 0), ("", 4)):
                    self.assertEqual(len(self.applied(text, staged=config(staged), answer=WITH_KEYS)[1]), 3 + more, staged)

    def test_an_account_without_a_password_keeps_that_of_the_script(self):
        kept = "set system aaa user cumulus hashed-password $6$salt$ofNFA"
        for source, text in SCRIPTS.items():
            for staged in (account("cumulus", password="'*'"), account("cumulus", password=""), account("cumulus", password=FACTORY), "          cumulus: {}\n", "          cumulus:\n"):
                with self.subTest(source, staged=staged):
                    status, calls, said = self.applied(text, staged=config(staged))
                    self.assertEqual((status, calls[1:]), (0, [kept, "config apply -y", "config save"]), said)
                    self.assertIn("that of this script stays", said)
            status, calls, said = self.applied(text, staged=config(account("cumulus", "AAAAsomebody", password='"*"')))
            self.assertEqual((status, [call.split()[-2] for call in calls[1:4]]), (0, ["key", "type", "hashed-password"]), said)
            # Of another account the script knows no password
            self.assertEqual(len(self.applied(text, staged=config(account("admin", password="'*'")))[1]), 3)

    def test_what_nvue_refuses_is_not_applied(self):
        for source, text in SCRIPTS.items():
            for refused in ("set system aaa user cumulus role", "set system aaa user cumulus hashed-password", "config replace", "config apply"):
                with self.subTest(source, refused=refused):
                    status, calls, said = self.applied(text, refused=refused)
                    self.assertEqual((status, calls[-1].startswith(refused)), (1, True), calls)
                    self.assertIn("Failed to apply generated config for leaf-01", said)

    def test_nvue_is_told_the_password_of_a_switch_without_a_config(self):
        program = 'set_password() { echo password >> "$CALLS"; }\ninstall_cumulus_sudoers() { :; }\ninstall_authorized_key() { :; }\n'
        for source, text in SCRIPTS.items():
            with self.subTest(source):
                self.assertEqual(self.run_script(text, program + "init_ztp")[:2], (0, ["password", "hook for cumulus"]))
                status, calls, _said = self.run_script(text, program + 'CONFIG_FILE="$ROOT/startup.yaml" init_ztp')
                self.assertEqual((status, calls[0], calls[-1], "hook for cumulus" in calls), (0, "password", "config save", False))
                # Releases before 5.9 have no such hook
                self.assertEqual(self.run_script(text, program + 'rm "$ROOT/hook"; init_ztp')[:2], (0, ["password"]))

    def test_both_scripts_do_the_same_and_ask_no_ping(self):
        def functions(text):
            return {name: re.search(rf"^function {name}\(\)\s*\{{.*?^\}}", text, re.MULTILINE | re.DOTALL).group(0)
                    for name in ("tell_nvue_the_password", "keep_the_login", "apply_generated_config", "init_ztp")}
        self.assertEqual(*(functions(text) for text in SCRIPTS.values()))
        for text in SCRIPTS.values():
            self.assertNotRegex(text, r"\bping\b")


if __name__ == "__main__":
    unittest.main()
