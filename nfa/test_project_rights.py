#!/usr/bin/env python3
"""The web pages can work in the Ansible project, and nobody loses anything by it.

Seen on real servers: a project connected in Setup could be read and never
saved, with "ready" on the page. An account whose group is "domain users" got no
page that could save, not even from the installer. A backups/ folder that a
deploy in the shell had made private stopped every deploy of the page. And the
installer replaced the project's own git hooks, those of Git LFS for one, and
opened private keys, which ssh does not use any more then. A project that Setup
accepts and the installer does not, such as /etc/ansible, ended every update.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "nfa/open-project.sh"
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
SETUP = (ROOT / "html/setup-api.sh").read_text(encoding="utf-8")
ME = pwd.getpwuid(os.getuid()).pw_name
KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\ninvented\n-----END OPENSSH PRIVATE KEY-----\n"


def mode(path):
    return oct(path.stat().st_mode & 0o777)


@unittest.skipUnless(sys.platform == "linux", "GNU find and ACLs")
class OpenProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT)  # /tmp of a container may know no ACL
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "my project"
        for name, folder, file in (("inventory/host_vars/leaf1.yaml", 0o755, 0o644), ("roles/x/tasks.yaml", 0o700, 0o600),
                                   ("backups/run1/leaf1.yaml", 0o700, 0o600), ("files/id_demo", 0o755, 0o600)):
            path = self.project / name
            path.parent.mkdir(parents=True)
            path.write_text(KEY if name.endswith("id_demo") else "x: 1\n")
            path.chmod(file)
            path.parent.chmod(folder)
        (self.project / "backups").chmod(0o700)
        self.outside = self.root / "outside"
        self.outside.write_text("x")
        self.outside.chmod(0o600)
        (self.project / "link").symlink_to(self.outside)

    def open(self, account, **environment):
        return subprocess.run([str(HELPER), str(self.project), account], capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.root / "home"), **environment})

    def assert_private_things_stay_private(self):
        self.assertEqual(mode(self.project / "backups/run1"), "0o700")
        self.assertEqual(mode(self.project / "backups/run1/leaf1.yaml"), "0o600")
        self.assertEqual(mode(self.project / "files/id_demo"), "0o600")
        self.assertEqual(mode(self.outside), "0o600")

    def test_a_group_of_the_web_server_gets_the_right(self):
        for path in (self.project, *self.project.rglob("*")):
            os.chown(path, -1, os.getgid(), follow_symlinks=False)
        self.assertEqual(self.open(ME).returncode, 0)
        for name in ("inventory/host_vars", "roles/x", "backups"):
            # With s: what the shell makes there would else belong to its own
            # group, and "domain users" could write in .git
            self.assertEqual((self.project / name).stat().st_mode & 0o2070, 0o2070, name)
        self.assertEqual((self.project / "inventory/host_vars/leaf1.yaml").stat().st_mode & 0o070, 0o060)
        self.assertEqual((self.project / "roles/x/tasks.yaml").stat().st_mode & 0o070, 0o060)
        self.assert_private_things_stay_private()
        # After a pull in a shell that is not in this group yet, chmod would take the s from each folder: it is called for what lacks the right
        tools, called = self.root / "tools", self.root / "called"
        tools.mkdir()
        (tools / "chmod").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >> {called}\nexec /bin/chmod "$@"\n')
        (tools / "chmod").chmod(0o755)
        (self.project / "inventory/new.sh").write_text("x")
        (self.project / "inventory/new.sh").chmod(0o764)
        self.open(ME, PATH=f"{tools}:{os.environ['PATH']}")
        self.assertEqual(called.read_text().splitlines(), ["g+rwX", "./inventory/new.sh"])
        self.assertEqual((self.project / "inventory/new.sh").stat().st_mode & 0o777, 0o774)

    def rights(self, name):
        shown = subprocess.run(["getfacl", "-pcE", str(self.project / name)], capture_output=True, text=True)
        return shown.stdout.split()

    def need_acls(self):
        if not shutil.which("setfacl") or subprocess.run(
                ["setfacl", "-m", "u:nobody:r", str(self.outside)], capture_output=True).returncode:
            self.skipTest("no ACLs here")
        subprocess.run(["setfacl", "-b", str(self.outside)], check=True)

    def test_beside_another_group_the_right_goes_to_the_web_server_alone(self):
        self.need_acls()
        for _ in range(2):  # an update opens it again
            self.assertEqual(self.open("nobody").returncode, 0)
            for name in (".", "inventory/host_vars", "roles/x", "backups"):
                self.assertIn("user:nobody:rwx", self.rights(name), name)
                self.assertIn("mask::rwx", self.rights(name), name)
                # What one of the two makes, the other can change
                self.assertIn("default:user:nobody:rwx", self.rights(name), name)
                self.assertIn("default:user:%s:rwx" % ME, self.rights(name), name)
            self.assertIn("group::r-x", self.rights("inventory/host_vars"))
            self.assertIn("group::---", self.rights("roles/x"))
            self.assertNotIn("user:nobody:rwx", self.rights("backups/run1"))
            self.assert_private_things_stay_private()
            # A file made since then has the x of the default ACL behind its
            # mask. Ansible runs an inventory that is executable.
            (self.project / "inventory/inventory.ini").touch()
            for name in ("inventory/host_vars/leaf1.yaml", "roles/x/tasks.yaml"):
                self.assertIn("user:nobody:rw-", self.rights(name), name)
        self.open("nobody")
        self.assertIn("mask::rw-", self.rights("inventory/inventory.ini"))
        self.assertFalse(os.access(self.project / "inventory/inventory.ini", os.X_OK))

    def test_what_its_owner_closes_stays_closed_for_the_group(self):
        # chmod changes the mask of an ACL only. The next `git pull` lifted it,
        # and everybody in "domain users" could read the vault again.
        self.need_acls()
        self.open("nobody")
        for name, closed in (("inventory/host_vars/leaf1.yaml", 0o600), ("inventory/host_vars", 0o700)):
            self.assertNotIn("group::---", self.rights(name))
            (self.project / name).chmod(closed)
        self.open("nobody")
        for name in ("inventory/host_vars/leaf1.yaml", "inventory/host_vars"):
            self.assertIn("group::---", self.rights(name), name)
            self.assertIn("other::---", self.rights(name), name)
        self.assertIn("user:nobody:rw-", self.rights("inventory/host_vars/leaf1.yaml"))
        self.assertIn("user:nobody:rwx", self.rights("inventory/host_vars"))

    def test_the_password_of_the_vault_is_not_opened(self):
        # The web server could read it after each update, and "Commit" on the
        # page takes everything it can read into git
        private = [self.project / name for name in ("vault pass", ".dev", ".prod")]
        shared = self.project / "shared"
        for path in (*private, shared):
            path.write_text("secret\n")
            path.chmod(0o640 if path == shared else 0o600)
        for path in (self.project, *self.project.rglob("*")):
            os.chown(path, -1, os.getgid(), follow_symlinks=False)
        for setting in ("vault_password_file=vault pass\nvault_identity_list = dev@.dev , prod@.prod ; two\n",
                        "vault_password_file = %s\n  vault_identity_list=prod@.prod,dev@.dev\n" % (self.project / "vault pass")):
            (self.project / "ansible.cfg").write_text("[defaults]\n" + setting)
            self.assertEqual(self.open(ME).returncode, 0)
            self.assertEqual([mode(path) for path in private], ["0o600"] * 3, setting)
        self.assertEqual(shared.stat().st_mode & 0o070, 0o060)      # its owner has shared it
        self.assertEqual((self.project / "ansible.cfg").stat().st_mode & 0o070, 0o060)

    def test_every_file_goes_by_its_own_group(self):
        self.need_acls()
        others = [gid for gid in os.getgroups() if gid != os.getgid()]
        if not others:
            self.skipTest("this account has one group only")
        os.chown(self.project, -1, others[0])
        group = subprocess.run(["id", "-G", "nobody"], capture_output=True, text=True).stdout.split()
        self.assertNotIn(str(others[0]), group)
        fake = self.root / "bin"
        fake.mkdir()
        # The web server is a member of the group of the folder, not of the files
        (fake / "id").write_text('#!/bin/bash\n[ "$1" = -G ] && echo %d || exec /usr/bin/id "$@"\n' % others[0])
        (fake / "id").chmod(0o755)
        self.open("nobody", PATH=str(fake) + os.pathsep + os.environ["PATH"])
        self.assertEqual(self.project.stat().st_mode & 0o070, 0o070)
        self.assertIn("group::r--", self.rights("inventory/host_vars/leaf1.yaml"))
        self.assertIn("user:nobody:rw-", self.rights("inventory/host_vars/leaf1.yaml"))

    def test_a_key_is_not_opened_for_a_moment_either(self):
        # Cut off in that moment it would have stayed open for good
        tools = self.root / "bin"
        tools.mkdir()
        for name in ("chmod", "setfacl"):
            (tools / name).write_text('#!/bin/bash\nprintf "%%s\\n" "$@" >> %s\n' % (self.root / "touched"))
            (tools / name).chmod(0o755)
        self.open(ME, PATH=str(tools) + os.pathsep + os.environ["PATH"])
        touched = (self.root / "touched").read_text().splitlines()
        self.assertIn("./files", touched)
        self.assertEqual([name for name in touched if "id_demo" in name or "run1" in name or "link" in name], [])

    def test_a_home_directory_is_never_opened(self):
        # The keys and the .ssh of the account are in it: sshd refuses the login then
        for home in (self.project, self.project / "home/of/nfa"):
            home.mkdir(parents=True, exist_ok=True)
            before = {str(path): mode(path) for path in self.project.rglob("*") if not path.is_symlink()}
            for account in (ME, "nobody"):
                with self.subTest(home=home, account=account):
                    result = self.open(account, HOME=str(home))
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("home directory", result.stderr)
            self.assertEqual({str(path): mode(path) for path in self.project.rglob("*") if not path.is_symlink()}, before)


@unittest.skipIf(os.getuid() == 0, "root can write everywhere")
class ConnectedInSetupTests(unittest.TestCase):
    """`get-ansible` and `set-ansible`, with an open-project.sh that says how it was called."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.project = self.home / "demo"
        (self.project / "playbooks").mkdir(parents=True)
        (self.project / "inventory").mkdir()
        (self.project / "inventory/inventory.ini").write_text("")
        (self.home / "other").mkdir()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(subprocess.run, ["chmod", "-R", "u+rwx", str(self.root)])
        self.web_server = "www-data"
        self.helper = self.root / "open-project.sh"
        self.write_helper('chmod -R u+w "$1"')
        tools = self.root / "bin"
        tools.mkdir()
        # The account NFA runs as is this one
        (tools / "sudo").write_text('#!/bin/bash\n[[ "$*" == "-n -H -u nfa-service /usr/bin/bash "* ]] || exit 9\n'
                                    'shift 5; HOME=%s exec bash "$@"\n' % self.home)
        (tools / "sudo").chmod(0o755)
        self.path = str(tools) + os.pathsep + os.environ["PATH"]

    def write_helper(self, does):
        self.helper.write_text('#!/bin/bash\necho "$#:$1:$2" >> %s\n%s\n' % (self.root / "called", does))
        self.helper.chmod(0o755)

    def ask(self, action, **post):
        block = SETUP[SETUP.index("# The web pages save in the Ansible project as this account.\n"):
                      SETUP.index("# ─── Action: read dashboard instance name ───")]
        own = "path, pwd.getpwuid(os.getuid()).pw_name, *PROJECT_FOLDERS"
        self.assertEqual(block.count(own), 1)
        block = block.replace(own, "path, %r, *PROJECT_FOLDERS" % self.web_server)     # one account plays both here
        saved = {"ANSIBLE_DIR": str(self.project), "EDITOR_ROOT": str(self.project)}
        names = dict(os=os, sys=sys, json=json, pwd=pwd, shlex=shlex, subprocess=subprocess, action=action, post_data=post,
                     nfa_user="nfa-service", nfa_dir=str(self.root), read_conf=lambda: saved,
                     write_conf=lambda values: saved.update(values) or True, WRITE_CONF_DIVERGED_ERROR="")
        output, before = io.StringIO(), dict(os.environ)
        os.environ["PATH"] = self.path
        real = os.path.expanduser
        os.path.expanduser = lambda path: str(self.home) if path == "~nfa-service" else real(path)
        try:
            with contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
                exec(block, names)
        finally:
            os.environ.clear()
            os.environ.update(before)
            os.path.expanduser = real
        called = self.root / "called"
        return json.loads(output.getvalue()), called.read_text().split() if called.exists() else []

    def read_only(self):
        for folder in (self.project / "inventory", self.project):
            folder.chmod(0o555)

    def test_a_project_the_pages_cannot_write_is_opened(self):
        self.read_only()
        answer, called = self.ask("set-ansible", ansible_dir=str(self.project))
        self.assertEqual(called, ["2:%s:%s" % (self.project, ME)])
        self.assertEqual((answer["success"], answer["ready"], answer["warnings"]), (True, True, []))

    def test_one_they_can_write_is_left_alone(self):
        answer, called = self.ask("set-ansible", ansible_dir=str(self.project))
        self.assertEqual((called, answer["ready"]), ([], True))

    def test_without_success_it_is_not_called_ready(self):
        self.read_only()
        self.write_helper("exit 1")
        answer, called = self.ask("set-ansible", ansible_dir=str(self.project))
        self.assertEqual((len(called), answer["success"], answer["ready"]), (1, True, False))
        self.assertIn("cannot write to this directory", answer["warnings"][0])
        self.assertEqual(len(answer["warnings"]), 2)
        for warning, account in zip(answer["warnings"], ("www-data", "nfa-service")):
            self.assertTrue(warning.endswith(
                "sudo -u %s bash -s %s %s < %s" % (ME, self.project, account, self.helper)), warning)
        answer, _ = self.ask("get-ansible")
        self.assertFalse(answer["ready"])
        self.assertTrue(answer["warnings"][0].startswith("The web service cannot write"), answer)

    def test_a_project_closed_to_the_account_of_the_playbooks_is_not_called_ready(self):
        # A colleague has opened it for the web server: the pages save, and no
        # playbook could run
        sudo = self.root / "bin/sudo"
        stub = sudo.read_text()
        for rights, says in ((0o555, "cannot write to this directory"),
                             (0, "cannot enter this directory or a folder above it")):
            # As the account of NFA finds it
            sudo.write_text(stub.replace("shift 5; ", "shift 5; chmod %o %s; " % (rights, self.project)).replace(
                "exec bash", "bash") + "code=$?; chmod 755 %s; exit $code\n" % self.project)
            for action in ("set-ansible", "get-ansible"):
                with self.subTest(action=action, says=says):
                    answer, called = self.ask(action, ansible_dir=str(self.project))
                    self.assertEqual((called, answer["ready"], len(answer["warnings"])), ([], False, 1), answer)
                    self.assertIn("he account nfa-service %s: Generate, Diff and Deploy cannot run" % says,
                                  answer["warnings"][0])

    def test_what_the_web_server_owns_is_not_closed_to_the_playbooks(self):
        # A first deploy of an earlier version left backups/ private. It is
        # handed over before the next run: no reason to ask for a command
        backups = self.project / "backups"
        backups.mkdir()
        sudo = self.root / "bin/sudo"
        sudo.write_text(sudo.read_text().replace("shift 5; ", "shift 5; chmod 0 %s; " % backups).replace(
            "exec bash", "bash") + "code=$?; chmod 700 %s; exit $code\n" % backups)
        self.web_server = ME
        answer, called = self.ask("set-ansible", ansible_dir=str(self.project))
        self.assertEqual((called, answer["ready"], answer["warnings"]), ([], True, []))

    def test_a_folder_of_deploys_that_is_closed_is_opened_as_well(self):
        backups = self.project / "backups"
        backups.mkdir()
        backups.chmod(0)
        self.write_helper('chmod 700 "$1/backups"')
        answer, called = self.ask("set-ansible", ansible_dir=str(self.project))
        self.assertEqual((len(called), answer["ready"]), (1, True))

    def test_a_directory_without_an_inventory_is_refused_as_it_is(self):
        other = self.home / "other"
        other.chmod(0o555)
        answer, called = self.ask("set-ansible", ansible_dir=str(other))
        self.assertEqual((called, answer["success"]), ([], False))

    def test_a_project_below_a_closed_folder_is_not_opened_in_vain(self):
        closed = self.home / "closed"
        shutil.copytree(self.project, closed / "demo")
        closed.chmod(0)
        # The account of NFA can enter it, the web server cannot
        sudo = self.root / "bin/sudo"
        sudo.write_text(sudo.read_text().replace("shift 5; HOME=", "shift 5; chmod 700 %s; HOME=" % closed).replace(
            "exec bash", "bash") + "code=$?; chmod 0 %s; exit $code\n" % closed)
        answer, called = self.ask("set-ansible", ansible_dir=str(closed / "demo"))
        self.assertEqual((called, answer["success"]), ([], False))
        self.assertIn("cannot enter this directory or a folder above it", answer["error"])
        answer, _ = self.ask("set-ansible", ansible_dir=str(self.home / "nowhere"))
        self.assertIn("Directory not found", answer["error"])

    def test_projects_are_found_in_a_home_the_web_server_cannot_list(self):
        # The service account lists its home itself
        self.assertEqual(self.ask("get-ansible")[0]["candidates"], [str(self.project)])
        self.assertNotIn("os.listdir(home)", SETUP)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def run_block(self, block, **environment):
        sudo = 'sudo() { [[ "$1" != -u ]] || shift 2; "$@"; }\n'
        result = subprocess.run(["bash", "-euc", sudo + block], text=True, capture_output=True, timeout=20,
                                env={"PATH": os.environ["PATH"], "HOME": str(self.root), **environment})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_hooks_of_the_project_stay_and_old_ones_of_nfa_are_replaced(self):
        project, nfa = self.root / "project", self.root / "my nfa"
        nfa.mkdir()
        (nfa / "open-project.sh").write_text('#!/bin/bash\necho "$1 $2" >> %s\n' % (self.root / "called"))
        (nfa / "open-project.sh").chmod(0o755)
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        hooks = project / ".git/hooks"
        lfs = '#!/bin/sh\ncommand -v git-lfs >/dev/null 2>&1 || exit 2\ngit lfs post-merge "$@"\n'
        (hooks / "post-merge").write_text(lfs)
        (hooks / "post-checkout").write_text(
            "#!/bin/bash\n# Fix permissions after git pull/merge\n"
            'chmod -R g+rw "$(git rev-parse --show-toplevel)" 2>/dev/null || true\n')
        start = INSTALL.index('    if [[ -d "$ANSIBLE_DIR/.git" ]]; then\n        echo "  Setting up git hooks')
        block = INSTALL[start:INSTALL.index("    fi\n\n", start) + 7]
        for _ in range(2):  # an update finds what the last one left
            said = self.run_block(block, ANSIBLE_DIR=str(project), NFA_USER=ME, NFA_INSTALL_DIR=str(nfa))
            self.assertIn("Keeping the project's own git hook post-merge", said)
            self.assertIn("Git hook created: post-checkout", said)
            self.assertEqual((hooks / "post-merge").read_text(), lfs)
        subprocess.run([str(hooks / "post-checkout")], cwd=project, check=True)
        self.assertEqual((self.root / "called").read_text(), "%s www-data\n" % project)
        # Somebody added a line to the hook of NFA: it is theirs now
        added = (hooks / "post-checkout").read_text() + 'git lfs post-checkout "$@"\n'
        (hooks / "post-checkout").write_text(added)
        self.run_block(block, ANSIBLE_DIR=str(project), NFA_USER=ME, NFA_INSTALL_DIR=str(nfa))
        self.assertEqual((hooks / "post-checkout").read_text(), added)
        # Or they let it start a script of their own
        own = added.replace(str(nfa).replace(" ", "\\ "), "/srv/ours").replace(
            "open-project.sh", "rights.sh", 1).rsplit("git lfs", 1)[0]
        self.assertIn("helper=/srv/ours/rights.sh\n", own)
        (hooks / "post-checkout").write_text(own)
        self.run_block(block, ANSIBLE_DIR=str(project), NFA_USER=ME, NFA_INSTALL_DIR=str(nfa))
        self.assertEqual((hooks / "post-checkout").read_text(), own)
        (hooks / "post-checkout").write_text("\n".join(added.splitlines()[:-1]) + "\n")
        shutil.rmtree(nfa)  # NFA was uninstalled
        subprocess.run([str(hooks / "post-checkout")], cwd=project, check=True)

    @unittest.skipIf(os.getuid() == 0, "root can write everywhere")
    def test_the_installer_names_the_folder_that_stays_closed(self):
        # `sudo git pull` made it, for one: the owner of the project cannot open it
        project, nfa = self.root / "my project", self.root / "nfa"
        (project / "inventory/host_vars").mkdir(parents=True)
        nfa.mkdir()
        (nfa / "open-project.sh").write_text("#!/bin/bash\n")
        (nfa / "open-project.sh").chmod(0o755)
        start = INSTALL.index('    "$NFA_INSTALL_DIR/open-project.sh" "$ANSIBLE_DIR" www-data || true\n')
        block = "open_project_git() { :; }\n" + self.closed_in_project() + INSTALL[start:INSTALL.index("    fi\n", start) + 7]
        folder = project / "inventory/host_vars"
        self.addCleanup(folder.chmod, 0o755)
        for rights, says in ((0o755, "  www-data can write in the project\n"),
                             (0o555, "  [!] www-data cannot write in %s: the Fabric pages cannot save there\n" % folder)):
            folder.chmod(rights)
            self.assertEqual(self.run_block(block, ANSIBLE_DIR=str(project), NFA_INSTALL_DIR=str(nfa)), says)

    @staticmethod
    def closed_in_project():
        start = INSTALL.index("closed_in_project() {\n")
        return INSTALL[start:INSTALL.index("\n}\n", start) + 3]

    @unittest.skipIf(os.getuid() == 0, "root can write everywhere")
    def test_the_installer_says_when_the_playbooks_cannot_work_in_the_project(self):
        # They run as the account of NFA. /etc/ansible was open to www-data only.
        project = self.root / "project"
        (project / "inventory").mkdir(parents=True)
        self.addCleanup(project.chmod, 0o755)
        start = INSTALL.index("# Setup connects a project of somebody else, too\n")
        block = self.closed_in_project() + INSTALL[start:INSTALL.index("\nfi\n", start) + 4]
        said = dict(ADMIN_UPDATE="false", NFA_USER="noc", NFA_INSTALL_DIR="/home/noc/nfa")
        self.assertEqual(self.run_block(block, ANSIBLE_DIR=str(project), **said), "")
        self.assertEqual(self.run_block(block, ANSIBLE_DIR="NoNe", **said), "")
        project.chmod(0o555)
        self.assertEqual(self.run_block(block, ANSIBLE_DIR=str(project), **said), (
            "  [!] noc cannot write in {0}: Generate, Diff and Deploy run as this account. This opens it:\n"
            "      sudo -u {1} bash -s {0} noc < /home/noc/nfa/open-project.sh\n").format(project, ME))

    def test_what_the_pages_made_goes_to_the_account_of_the_playbooks_first(self):
        # open-project.sh can open what its account owns, nothing else
        steps = [INSTALL.index(line) for line in (
            '    sudo chown -hR --from=www-data "$NFA_USER" "$ANSIBLE_DIR" 2>/dev/null || true\n',
            '    "$NFA_INSTALL_DIR/open-project.sh" "$ANSIBLE_DIR" www-data || true\n')]
        self.assertLess(*steps)

    def test_an_update_does_not_put_another_project_in_the_place_of_a_missing_one(self):
        # A share that was not mounted, the closed home of a colleague: the
        # pages showed the next best project of the home from then on, and
        # Deploy would have sent that one to the switches.
        for folder in ("inventory", "playbooks"):
            (self.root / "other" / folder).mkdir(parents=True)
        start = INSTALL.index("    # Update mode: use ANSIBLE_DIR from sourced config")
        block = INSTALL[start:INSTALL.index("else\n    # Fresh mode", start)] + 'echo "$ANSIBLE_DIR|$EDITOR_ROOT"\n'
        for saved, connected in (("/mnt/share/ansible", "/mnt/share/ansible"), ("NoNe", "NoNe"),
                                 (str(self.root / "other"), str(self.root / "other"))):
            with self.subTest(saved=saved):
                said = self.run_block(block, ADMIN_UPDATE="false", NFA_USER="noc", _SAVE_ANSIBLE_DIR=saved)
                self.assertEqual(said.splitlines()[-1], "%s|%s" % (connected, connected))
        self.assertIn("noc does not find the Ansible project /mnt/share/ansible; it stays connected", self.run_block(
            block, ADMIN_UPDATE="false", NFA_USER="noc", _SAVE_ANSIBLE_DIR="/mnt/share/ansible"))
        # Nor does it take the nightly scan away, which no page brings back
        start = INSTALL.index("_include_fabric_cron=false\n")
        block = INSTALL[start:INSTALL.index("\nfi\n", start) + 4] + "echo $_include_fabric_cron\n"
        (self.root / "no playbooks").mkdir()
        for project, scan in ((self.root / "other", "true"), ("/mnt/share/ansible", "true"),
                              (self.root / "no playbooks", "false"), ("NoNe", "false"), ("", "false")):
            with self.subTest(project=project):
                self.assertEqual(self.run_block(block, ANSIBLE_DIR=str(project), NFA_INSTALL_DIR=str(
                    self.root)).splitlines()[-1], scan)

    def test_a_project_the_installer_may_not_change_does_not_end_an_update(self):
        # Setup connects /etc/ansible, too: every update of NFA failed from then on
        guards = "".join(INSTALL[INSTALL.index("\n%s() {\n" % name):INSTALL.index("\n}\n", INSTALL.index("\n%s() {\n" % name)) + 3]
                         for name in ("canonical_path", "guard_managed_path", "guard_recursive_target"))
        start = INSTALL.index("_ansible_rights=true\n")
        block = guards + INSTALL[start:INSTALL.index("# Configure Ansible directory permissions", start)]
        block += '\necho "$ANSIBLE_DIR|$EDITOR_ROOT|$_ansible_rights"'

        def end(mode, folder):
            result = subprocess.run(["bash", "-euc", block], text=True, capture_output=True, timeout=20,
                                    env={"PATH": os.environ["PATH"], "HOME": "/home/noc", "ADMIN_UPDATE": "false",
                                         "INSTALL_MODE": mode, "ANSIBLE_DIR": folder, "EDITOR_ROOT": folder})
            return result.returncode, (result.stdout.splitlines() or [""])[-1]
        for folder in ("/etc/ansible", "/home/colleague/ansible", "/home/noc"):
            with self.subTest(folder=folder):
                self.assertEqual(end("update", folder), (0, "%s|%s|false" % (folder, folder)))
                self.assertEqual(end("fresh", folder), (1, ""))
        for mode in ("update", "fresh"):
            self.assertEqual(end(mode, "/home/noc/ansible"), (0, "/home/noc/ansible|/home/noc/ansible|true"))

    def test_an_update_leaves_the_date_of_the_inventory(self):
        # With a new one the assets count as older than the inventory, and every
        # analysis started on a page fails until the next full collection.
        kept, installed = self.root / "kept", self.root / "nfa"
        kept.mkdir(), installed.mkdir()
        (kept / "devices.yaml").write_text("devices: {}\n")
        os.utime(kept / "devices.yaml", (1_700_000_000, 1_700_000_000))
        start = INSTALL.index('    if [[ -f "$_preserved_dir/devices.yaml" ]]; then\n')
        self.run_block(INSTALL[start:INSTALL.index("    fi\n", start) + 7],
                       _preserved_dir=str(kept), NFA_INSTALL_DIR=str(installed))
        self.assertEqual((installed / "devices.yaml").stat().st_mtime, 1_700_000_000)


if __name__ == "__main__":
    unittest.main()
