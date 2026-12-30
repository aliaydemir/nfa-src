#!/usr/bin/env python3
"""Playbooks started from the pages run as the account of NFA.

They ran as the web server, which has no key for the switches: a project that
worked in a shell and in the nightly scan called every switch unreachable on
the page. And what that account left in the project stood in the way of the other.
"""

import grp
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from nfa.test_dhcp_multi_pool import shell_function

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "html/ansible-api.sh").read_text(encoding="utf-8")
JOB = API[API.index("FABRIC_LOCK_DIR="):API.index("# Fix git directory permissions")] + "".join(
    shell_function(API, name) for name in ("json_response", "acquire_deploy_lock", "hand_over_project",
                                           "start_ansible_job", "run_diff", "run_generate"))
JOB += re.search(r"(?m)^RUN_PLAYBOOK=.*\n", API)[0]

# What it sees of itself, and the folder of the plan it was given
FAKE_PLAYBOOK = """
import json, os, sys, time
names = ("HOME", "LC_ALL", "ANSIBLE_FORCE_COLOR", "ANSIBLE_COLLECTIONS_PATH", "OF_THE_WEB_SERVER")
beside = os.path.dirname(sys.argv[1]) if sys.argv[1].startswith("/") else ""
print("SEEN " + json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "stdin": sys.stdin.read(),
                            "env": {name: os.environ.get(name) for name in names},
                            "beside": [os.listdir(beside), oct(os.stat(beside).st_mode & 0o777)] if beside else None}))
if "deploy" in sys.argv[1]:
    os.makedirs("backups/run-1")
    open("backups/run-1/leaf1-result.json", "w").write(json.dumps({"host": "leaf1", "playbook": "deploy",
        "status": "applied", "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
if "private" in sys.argv[1]:
    os.makedirs("files/generated_config_folder")
    os.chmod("files/generated_config_folder", 0o755)
    for name, mode in (("leaf1", 0o600), ("leaf2", 0o644)):
        os.close(os.open("files/generated_config_folder/%s.yaml" % name, os.O_CREAT | os.O_WRONLY, mode))
if os.path.exists("recap"):
    print(open("recap", encoding="utf-8").read())
sys.exit(int(open("exit-code").read()) if os.path.exists("exit-code") else 0)
"""


@unittest.skipUnless(shutil.which("flock") and shutil.which("setsid"), "flock and setsid are required for detached jobs")
class PlaybookAccountTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "my project"
        (self.project / "playbooks").mkdir(parents=True)
        for name in ("diff_switch_configs", "generate_switch_nvue_yaml_configs"):
            (self.project / "playbooks" / (name + ".yaml")).touch()
        (self.root / "state").mkdir()
        tools = self.root / "bin"
        tools.mkdir()
        # The account of NFA: its home, and nothing of the environment of the pages
        self.home = self.root / "home of noc"
        self.home.mkdir()
        for name, text in (("sudo", '#!/bin/bash\n[ "$2" != chown ] || { echo "$*" >> "%s/handed-over"; exit 0; }\n'
                                    '[[ "$1 $2 $3 $4 $5" == "-n -H -u noc /usr/bin/bash" ]] || exit 9\n'
                                    'shift 4\nexec env -i PATH="$PATH" HOME="%s" "$@" 9>&-\n' % (self.root, self.home)),
                           ("setfacl", '#!/bin/bash\necho "$*" >> "%s/acl"\n' % self.root),
                           ("ansible-playbook", "#!%s\n%s" % (sys.executable, FAKE_PLAYBOOK))):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.environment = {
            "PATH": "%s:%s" % (tools, os.environ["PATH"]), "HOME": "/var/lib/nfa/ansible-www", "OF_THE_WEB_SERVER": "1",
            "FABRIC_LOCK_DIR": str(self.root / "locks"), "FABRIC_LOCK_GROUP": grp.getgrgid(os.getgid()).gr_name,
            "ANSIBLE_HOME": str(self.root / "state"), "NFA_DIR": str(ROOT / "nfa"), "NFA_USER": "noc",
            "ANSIBLE_DIR": str(self.project)}

    def shell(self, text):
        done = subprocess.run(["bash", "-c", JOB + "\n" + text], env=self.environment, cwd=self.project,
                              text=True, capture_output=True, timeout=20)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def job(self, *arguments):
        answer = self.shell("acquire_deploy_lock || exit 1\nstart_ansible_job " + " ".join(arguments))
        self.assertTrue(answer.get("started"), answer)
        files = self.root / "state/deploy-jobs" / answer["job_id"]
        deadline = time.monotonic() + 15
        while not Path(str(files) + ".rc").exists() and time.monotonic() < deadline:
            time.sleep(.02)
        return Path(str(files) + ".rc").read_text().strip(), Path(str(files) + ".log").read_text()

    @staticmethod
    def seen(log):
        return [json.loads(line[5:]) for line in log.splitlines() if line.startswith("SEEN ")]

    def expected(self, *arguments):
        return {"args": list(arguments), "cwd": str(self.project), "stdin": "", "beside": None, "env": {
            "HOME": str(self.home), "LC_ALL": "C.UTF-8", "ANSIBLE_FORCE_COLOR": "true", "OF_THE_WEB_SERVER": None,
            "ANSIBLE_COLLECTIONS_PATH":
                "%s/collections:%s/.ansible/collections:/usr/share/ansible/collections" % (self.project, self.home)}}

    def test_generate_confirms_a_file_that_stays_the_same(self):
        """Ansible does not touch an equal file: "older than the variables, run Generate first", after every Generate."""
        folder = self.project / "files/generated_config_folder"
        folder.mkdir(parents=True)
        names = ("leaf1.yaml", "Leaf.02.dc1.yml", "leaf3.yaml", "leaf4.yaml", "leaf5.yaml")
        for name in names:
            (folder / name).write_text("- set: {}\n")
            os.utime(folder / name, (1_700_000_000, 1_700_000_000))
        colour = "\x1b[0;32m%s\x1b[0m : \x1b[0;32mok=%s   \x1b[0m \x1b[0;33mchanged=0    \x1b[0m unreachable=%s    failed=%s    skipped=0    rescued=0    ignored=0   \n"
        recap = [("leaf1", 3, 0, 0), ("Leaf.02.dc1", 2, 0, 0), ("leaf3", 1, 0, 1), ("leaf4", 0, 1, 0), ("localhost", 3, 0, 0), ("gone", 3, 0, 0)]
        (self.project / "recap").write_text("ok: [leaf5] : ok=1 changed=0 unreachable=0 failed=0 skipped=0\nPLAY RECAP *****\n" + "".join(colour % row for row in recap))
        started = time.time()
        code, log = self.job("generate", "playbooks/generate_switch_nvue_yaml_configs.yaml", "''")
        self.assertEqual(code, "0")
        self.assertIn("PLAY RECAP", log)
        self.assertEqual([name for name in names if (folder / name).stat().st_mtime >= started - 1], ["leaf1.yaml", "Leaf.02.dc1.yml"])
        self.assertEqual(sorted(os.listdir(folder)), sorted(names))
        # A diff confirms nothing, and the code of a Generate that failed stays its own
        os.utime(folder / "leaf1.yaml", (1_700_000_000, 1_700_000_000))
        self.job("diff", "playbooks/diff_switch_configs.yaml", "leaf1")
        self.assertEqual((folder / "leaf1.yaml").stat().st_mtime, 1_700_000_000)
        (self.project / "exit-code").write_text("2")
        self.assertEqual(self.job("generate", "playbooks/generate_switch_nvue_yaml_configs.yaml", "leaf1")[0], "2")

    def test_a_job_runs_in_the_project_as_the_account_of_nfa(self):
        code, log = self.job("diff", "playbooks/x.yaml", "leaf1,localhost")
        self.assertEqual((code, self.seen(log)), ("0", [self.expected("playbooks/x.yaml", "-l", "leaf1,localhost")]))
        # Without a limit it is a run for every switch
        code, log = self.job("generate", "playbooks/x.yaml", "''")
        self.assertEqual((code, self.seen(log)), ("0", [self.expected("playbooks/x.yaml")]))

    def test_so_do_the_answers_that_wait_for_the_playbook(self):
        for call, arguments in (("run_diff leaf1", ("playbooks/diff_switch_configs.yaml", "-l", "leaf1,localhost")),
                                ("run_generate leaf1", ("playbooks/generate_switch_nvue_yaml_configs.yaml", "-l",
                                                        "leaf1,localhost")),
                                ("run_generate all", ("playbooks/generate_switch_nvue_yaml_configs.yaml",))):
            with self.subTest(call=call):
                answer = self.shell(call)
                self.assertTrue(answer["success"], answer)
                self.assertEqual(self.seen(answer["output"]), [self.expected(*arguments)])

    @unittest.skipIf(os.getuid() == 0, "as root it is the container")
    def test_what_the_web_server_made_is_handed_over_before_each_run(self):
        # A pull on the page, or a run of an earlier version: only the owner of
        # a file can give it the mode that a playbook asks for
        me = pwd.getpwuid(os.getuid()).pw_name
        old_run = self.project / "backups/run-1/leaf1.yaml"
        old_run.parent.mkdir(parents=True)
        for path, mode in ((old_run, 0o600), (self.project / "group_vars.yaml", 0o644), (self.project / "private", 0o600)):
            path.write_text("x")
            path.chmod(mode)
        (self.root / "outside").write_text("x")
        (self.root / "outside").chmod(0o600)
        (self.project / "link").symlink_to(self.root / "outside")
        old_run.parent.chmod(0o750)     # git could enter it, and ended at the first file it could not read
        for start in (lambda: self.job("diff", "playbooks/x.yaml"), lambda: self.shell("run_diff leaf1"),
                      lambda: self.shell("run_generate all")):
            (self.root / "handed-over").unlink(missing_ok=True)
            start()
            self.assertEqual((self.root / "handed-over").read_text(),
                             "-n chown -hR --from=%s noc %s\n" % (me, self.project))
        self.assertEqual([oct(path.stat().st_mode & 0o777) for path in (
            old_run.parent, old_run, self.project / "group_vars.yaml", self.project / "private", self.root / "outside")],
            ["0o700", "0o600", "0o664", "0o600", "0o600"])

    def test_the_shell_of_the_account_and_the_page_find_the_same_ansible(self):
        own = self.home / ".local/bin/ansible-playbook"     # of pip install --user, or pipx
        own.parent.mkdir(parents=True)
        own.write_text("#!%s\nprint('MINE')\n%s" % (sys.executable, FAKE_PLAYBOOK))
        own.chmod(0o755)
        # Those that the project brought along come first in any case
        for setting, path in (("", self.expected()["env"]["ANSIBLE_COLLECTIONS_PATH"]),
                              ("[defaults]\ncollections_path = ./ours:~/theirs   ; two\n", "%s/collections:./ours:~/theirs" % self.project),
                              ("[defaults]\ncollections_paths=./ours\n", "%s/collections:./ours" % self.project)):
            (self.project / "ansible.cfg").write_text(setting)
            code, log = self.job("diff", "playbooks/x.yaml")
            self.assertEqual((code, "MINE\n" in log, self.seen(log)[0]["env"]["ANSIBLE_COLLECTIONS_PATH"]), ("0", True, path))

    def test_the_web_server_can_read_and_replace_what_a_role_generated(self):
        # The modes that a playbook asks for shut the pages out of the folder
        self.assertEqual(self.job("generate", "playbooks/private.yaml")[0], "0")
        # By name: the right of the group behind the ACL may be that of a whole company
        self.assertEqual(sorted((self.root / "acl").read_text().splitlines()), [
            "-m g::-,u:www-data:r files/generated_config_folder/leaf1.yaml",
            "-m g::rx,u:www-data:rwx files/generated_config_folder"])

    def test_ssh_can_use_a_key_that_an_earlier_version_opened(self):
        # The web server used the key of somebody else. For its owner ssh asks
        # that nobody else can read it, and every switch would be unreachable.
        def write(name, mode, text="-----BEGIN OPENSSH PRIVATE KEY-----\ninvented\n"):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
            return path
        opened, pulled = write("keys/id_ed25519", 0o660), write("keys/of a pull", 0o644)
        others = [write("keys/id_ed25519.pub", 0o664, "ssh-ed25519 AAAA\n"), write("inventory/x.yaml", 0o664, "# BEGIN PRIVATE KEY\n")]
        code, log = self.job("diff", "playbooks/x.yaml")
        self.assertEqual((code, sorted(line for line in log.splitlines() if line.startswith("[i]"))), ("0", [
            "[i] A private key that others could read is private now: keys/id_ed25519",
            "[i] A private key that others could read is private now: keys/of a pull"]))
        self.assertEqual([oct(path.stat().st_mode & 0o777) for path in (opened, pulled, *others)], ["0o600", "0o600", "0o664", "0o664"])
        self.assertNotIn("[i]", self.job("diff", "playbooks/x.yaml")[1])

    def test_the_plan_of_the_bounce_lies_in_a_folder_of_its_own(self):
        # Ansible loads modules, plugins and variables that lie beside a
        # playbook: in /tmp anybody could have put them there
        (self.project / "inventory/host_vars").mkdir(parents=True)
        (self.project / "inventory/host_vars/leaf1.yaml").write_text("interfaces:\n  swp1: {sw_port_profile: new}\n")
        (self.project / ".migrations").mkdir()
        (self.project / ".migrations/plan-1.json").write_text(json.dumps({"id": "plan-1", "changes": {"leaf1": {
            "applied": [{"section": "interfaces", "name": "swp1", "new": "new"}]}}}))
        code, log = self.job("deploy", "playbooks/deploy.yaml", "leaf1,localhost", "plan-1")
        self.assertEqual(code, "0", log)
        deploy, bounce = self.seen(log)
        self.assertEqual(deploy, self.expected("playbooks/deploy.yaml", "-l", "leaf1,localhost"))
        plan = Path(bounce["args"][0])
        self.assertEqual((bounce["beside"], bounce["args"][1:]), ([[plan.name], "0o700"], ["-l", "leaf1,localhost"]))
        self.assertFalse(plan.parent.exists())

    @unittest.skipIf(os.getuid() == 0, "root can write everywhere")
    def test_a_project_closed_to_that_account_says_how_to_open_it(self):
        self.addCleanup(self.project.chmod, 0o755)
        me = pwd.getpwuid(os.getuid()).pw_name
        says = "sudo -u %s bash -s %s/my\\ project %s < %s/open-project.sh\n" % (me, self.root, me, ROOT / "nfa")
        (self.project / "exit-code").write_text("2")
        code, log = self.job("diff", "playbooks/x.yaml")
        self.assertEqual((code, says in log), ("2", False))  # it failed for another reason
        self.project.chmod(0o555)
        code, log = self.job("diff", "playbooks/x.yaml")
        self.assertEqual((code, len(self.seen(log)), log.count(says)), ("2", 1, 1), log)
        self.project.chmod(0)
        done = subprocess.run([str(ROOT / "nfa/run-playbook.sh"), str(self.project), "x.yaml"], text=True,
                              env=self.environment, capture_output=True, timeout=20)
        self.assertEqual((done.returncode, done.stdout), (1, "[!] %s, the account that runs the playbooks, "
                                                          "cannot enter this directory or a folder above it\n" % me))


if __name__ == "__main__":
    unittest.main()
