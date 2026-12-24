"""Validate takes the device list of a whole fabric, which does not fit in a URL."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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
            "print(json.dumps({'files': sorted(os.listdir(folder)), 'topology': '--no-topology' not in sys.argv}))\n")
        self.generated = self.root / "ansible/files/generated_config_folder"
        self.generated.mkdir(parents=True)
        self.devices = [f"rack{number:03d}-leaf01" for number in range(20)]
        for device in self.devices:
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
        self.assertEqual(reply["result"], {"files": [name + ".yaml" for name in wanted], "topology": False})
        self.assertEqual(len(reply["generate_state"]["missing_devices"]), 400)

    def test_the_list_in_the_url_still_works(self):
        reply = self.validate("action=validate&devices=" + quote(",".join(self.devices[:2])))
        self.assertEqual(reply["result"]["files"], [name + ".yaml" for name in self.devices[:2]])
        everything = self.validate()
        self.assertEqual((len(everything["result"]["files"]), everything["result"]["topology"]), (20, True))

    def test_a_post_without_devices_does_not_validate_everything(self):
        for body in ("", "devices=", "other=1"):
            with self.subTest(body=body):
                self.assertEqual(self.validate(body=body), {"success": False, "error": "No devices in the request"})


if __name__ == "__main__":
    unittest.main()
