"""Validate takes the device list of a whole fabric, which does not fit in a URL."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]


class ValidateDeviceListTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        web = self.root / "web"
        web.mkdir()
        cgi = (ROOT / "html/edit-config.sh").read_text(encoding="utf-8")
        self.cgi = web / "edit-config.sh"
        self.cgi.write_text(cgi.replace("/usr/local/bin/nfa-config", str(self.root / "no-nfa-config")), encoding="utf-8")
        (web / "auth-guard.sh").write_text("require_admin() { :; }\n")
        # Stand-in for the validator: reports the files it was given.
        (self.root / "nv-validate.py").write_text(
            "import json, os, sys\n"
            "folder = sys.argv[sys.argv.index('--dir') + 1]\n"
            "reply = {'files': sorted(os.listdir(folder))}\n"
            "if '--topology-dir' in sys.argv:\n"
            "    reply['beside'] = sorted(os.listdir(sys.argv[sys.argv.index('--topology-dir') + 1]))\n"
            "print(json.dumps(reply))\n")
        self.generated = self.root / "ansible/files/generated_config_folder"
        self.generated.mkdir(parents=True)
        self.devices = [f"rack{number:03d}-leaf01" for number in range(20)]
        host_vars = self.root / "ansible/inventory/host_vars"
        host_vars.mkdir(parents=True)
        for number, device in enumerate(self.devices):
            (host_vars / f"{device}.{'yml' if number % 2 else 'yaml'}").write_text("{}\n")
            (self.generated / f"{device}.yaml").write_text("- set: {}\n")

    def validate(self, query="action=validate", body=None):
        environment = dict(os.environ, ANSIBLE_DIR=str(self.root / "ansible"), NFA_DIR=str(self.root),
                           WEB_ROOT=str(self.root / "web"), QUERY_STRING=query,
                           REQUEST_METHOD="GET" if body is None else "POST")
        environment.pop("CONTENT_LENGTH", None)
        if body is not None:
            environment["CONTENT_LENGTH"] = str(len(body))
        reply = subprocess.run([shutil.which("bash"), str(self.cgi)], input=(body or "").encode(), env=environment,
                               capture_output=True, timeout=60)
        return json.loads(reply.stdout.decode().split("\n\n", 1)[1])

    def test_a_posted_list_validates_those_devices_only(self):
        wanted = self.devices[:3]
        # Names without a generated config only make the list as long as that of a whole fabric.
        names = wanted + [f"rack{number:03d}-tor-without-config" for number in range(100, 500)]
        body = "devices=" + quote(",".join(names))
        self.assertGreater(len(body), 8192)
        reply = self.validate(body=body)
        self.assertEqual(reply["result"], {"files": [name + ".yaml" for name in wanted], "beside": [name + ".yaml" for name in self.devices]})
        self.assertEqual(len(reply["generate_state"]["missing_devices"]), 400)

    def test_the_list_in_the_url_still_works(self):
        reply = self.validate("action=validate&devices=" + quote(",".join(self.devices[:2])))
        self.assertEqual(reply["result"]["files"], [name + ".yaml" for name in self.devices[:2]])
        everything = self.validate()
        self.assertEqual((len(everything["result"]["files"]), "beside" in everything["result"]), (20, False))

    def test_a_device_that_is_gone_is_no_neighbor(self):
        """The generated file of a switch that got another name has the loopback of the switch."""
        (self.generated / "rack000-old-name.yaml").write_text("- set: {}\n")
        self.assertNotIn("rack000-old-name.yaml", self.validate("action=validate&devices=" + self.devices[0])["result"]["beside"])

    def test_variables_in_a_folder_are_those_of_a_device_too(self):
        host_vars = self.root / "ansible/inventory/host_vars"
        (host_vars / f"{self.devices[1]}.yml").unlink()
        (host_vars / self.devices[1]).mkdir()
        (host_vars / self.devices[1] / "main.yml").write_text("{}\n")
        for path in self.generated.iterdir():
            os.utime(path, (time.time() + 60,) * 2)
        reply = self.validate("action=validate&devices=" + self.devices[0])
        self.assertIn(self.devices[1] + ".yaml", reply["result"]["beside"])
        self.assertEqual(reply["generate_state"]["stale_devices"], [])
        os.utime(host_vars / self.devices[1] / "main.yml", (time.time() + 120,) * 2)
        self.assertEqual(self.validate()["generate_state"]["stale_devices"], [self.devices[1]])

    def test_every_device_of_the_inventory_is_a_neighbor(self):
        """One has its variables in NAME.json, one in NAME, and others only those of a group."""
        shutil.copy(ROOT / "nfa/fabric_inventory.py", self.root)
        host_vars = self.root / "ansible/inventory/host_vars"
        for number, (old, new) in enumerate(((".yaml", ".json"), (".yml", ""))):
            (host_vars / (self.devices[number] + old)).rename(host_vars / (self.devices[number] + new))
        for device in self.devices[2:6]:
            for path in host_vars.glob(device + ".y*ml"):
                path.unlink()
        beside = lambda: self.validate("action=validate&devices=" + self.devices[7])["result"]["beside"]
        everybody = [name + ".yaml" for name in self.devices]
        self.assertEqual(beside(), everybody[:2] + everybody[6:])
        (self.root / "ansible/inventory/hosts").write_text(
            f"[leafs]\n{self.devices[2]}:2222 ansible_host=192.0.2.1\nrack[003:004]-leaf01  # new\n[leafs:vars]\n{self.devices[5]}=1\n")
        self.assertEqual(beside(), everybody[:5] + everybody[6:])

    def test_a_host_file_without_an_extension_makes_its_file_old(self):
        path = self.root / "ansible/inventory/host_vars" / self.devices[1]
        path.with_name(path.name + ".yml").rename(path)
        os.utime(path, (time.time() + 60,) * 2)
        self.assertEqual(self.validate("action=validate&state=only")["generate_state"]["stale_devices"], [self.devices[1]])

    def test_a_group_file_without_an_extension_makes_the_files_old(self):
        group_vars = self.root / "ansible/inventory/group_vars"
        group_vars.mkdir()
        for name, old in (("all", True), ("leafs.json", True), ("notes.txt", False)):
            with self.subTest(name):
                (group_vars / name).write_text("{}\n")
                os.utime(group_vars / name, (time.time() + 60,) * 2)
                self.assertEqual(self.validate("action=validate&state=only")["generate_state"]["needs_generate"], old)
                (group_vars / name).unlink()

    def test_a_template_that_a_pull_brought_makes_the_files_old(self):
        """A changed template, and Diff said "All Devices Synchronized": only the variables counted."""
        for name, old in (("roles/nvue_yaml/templates/bgp.j2", True), ("roles/nvue_yaml/templates/parts/port.j2", True), ("templates/base.j2", True),
                          ("roles/nvue_yaml/defaults/main.yml", True), ("roles/nvue_yaml/vars/main.yml", True), ("roles/nvue_yaml/README.md", False),
                          ("roles/nvue_yaml/tasks/main.yml", False), ("roles/nvue_yaml/templates/.bgp.j2.swp", False)):
            with self.subTest(name):
                path = self.root / "ansible" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x\n")
                os.utime(path, (time.time() + 60,) * 2)
                state = self.validate("action=validate&state=only")["generate_state"]
                self.assertEqual((state["needs_generate"], len(state["stale_devices"])), (old, len(self.devices) if old else 0))
                path.unlink()

    def test_the_files_of_one_commit_are_of_one_age(self):
        """A project with its generated files in git: after each clone all of them were "older than the variables", by a millisecond."""
        project = self.root / "ansible"
        for name in ("roles/nvue_yaml/templates/bgp.j2", "inventory/group_vars/all.yaml", f"inventory/host_vars/{self.devices[0]}.yaml"):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("a: 1\n")
        begun = time.time() - 100
        order = sorted(str(path) for path in project.rglob("*") if path.is_file()) + sorted(str(path) for path in self.generated.glob("*.yaml"))
        for number, path in enumerate(sorted(order, key=lambda name: "generated" not in name)):       # as git writes them
            os.utime(path, (begun + number / 1000,) * 2)
        state = lambda: self.validate("action=validate&state=only")["generate_state"]["stale_devices"]
        saved = project / f"inventory/host_vars/{self.devices[0]}.yaml"
        for repository in (project, self.root):                     # the project, or a folder above it
            with self.subTest(repository=repository.name):
                git = lambda *command, at=begun - 50: subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.invalid", "-C", str(repository), *command], check=True,
                                                                     capture_output=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_COMMITTER_DATE": f"{int(at)} +0000"})
                git("init", "-q")
                git("add", "-A", str(project))
                git("commit", "-q", "-m", "all of it")
                self.assertEqual(state(), [])
                # Somebody saves in the seconds after a Generate, as soon as it lets him: Config Scan said "synchronized", and his Deploy left it out
                saved.write_text("a: 2\n")
                os.utime(saved, (begun + 3,) * 2)
                self.assertEqual(state(), [self.devices[0]])
                # And commits it at once: git knows the file then, and it was called as old as the generated one
                git("add", "-A", str(project))
                git("commit", "-q", "-m", "his change", at=begun + 4)
                self.assertEqual(state(), [self.devices[0]])
                saved.write_text("a: 1\n")
                git("commit", "-q", "-a", "-m", "and back, somewhere else", at=begun + 1)
                os.utime(saved, (begun + 3,) * 2)                   # a pull has written it
                self.assertEqual(state(), [])
                os.utime(saved, (begun + 20,) * 2)
                self.assertEqual(state(), [self.devices[0]])
                os.utime(saved, (begun + 0.05,) * 2)
                shutil.rmtree(repository / ".git")
        self.assertEqual(state(), self.devices)                     # no git, so no clone: whatever is newer was saved
        for path in project.rglob("*"):
            if path.is_file():
                os.utime(path, (begun,) * 2)
        for device in self.devices[:2]:                             # a plan of the Migration: only the first of them was old
            os.utime(next((project / "inventory/host_vars").glob(f"{device}.*")), (begun + 3,) * 2)
        self.assertEqual(state(), self.devices[:2])
        os.utime(saved, (begun + 3,) * 2)
        (project / ".git").write_text("gitdir: nowhere\n")
        self.assertEqual(state(), [])                               # git says nothing: as after a clone

    def test_the_state_says_which_file_it_is(self):
        one, two, three = self.devices[:3]
        state = lambda: self.validate(f"action=validate&state=only&devices={one},{two},{three}")["generate_state"]["generated"]
        (self.generated / f"{three}.yaml").unlink()
        before = state()
        self.assertEqual((set(before), before[one] == before[two], before[one] == before[three]), ({one, two, three}, True, False))
        (self.generated / f"{one}.yaml").write_text("- set: {a: 1}\n")
        after = state()
        self.assertNotEqual(after.pop(one), before.pop(one))
        self.assertEqual(after, before)

    def test_the_state_alone_starts_no_validation(self):
        (self.root / "nv-validate.py").write_text("raise SystemExit('not asked for')\n")
        (self.generated / f"{self.devices[1]}.yaml").unlink()
        reply = self.validate("action=validate&state=only&devices=" + ",".join(self.devices[:2]))
        self.assertEqual(set(reply), {"success", "generate_state"})
        self.assertEqual((reply["generate_state"]["missing_devices"], reply["generate_state"]["needs_generate"]), ([self.devices[1]], True))

    def test_a_post_without_devices_does_not_validate_everything(self):
        for body in ("", "devices=", "other=1"):
            with self.subTest(body=body):
                self.assertEqual(self.validate(body=body), {"success": False, "error": "No devices in the request"})


if __name__ == "__main__":
    unittest.main()
