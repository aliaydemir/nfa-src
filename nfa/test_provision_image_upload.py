"""The upload of an OS image on Provision: what arrives, what is refused, and what it needs of the disk.

It stood on the disk four times while it ran, twice of it in /tmp, which is half of the memory on Ubuntu 26.04.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_provision_ipv6_deploy as provision  # noqa: E402

NAME = "cumulus-linux-5.19.0-mlx-amd64.bin"
IMAGE = b"#!/bin/sh\r\nexit\r\n--edge--\r\n" + bytes(range(256)) * 700


class ImageUploadTests(unittest.TestCase):
    def setUp(self):
        host = provision.DeploymentTests()          # its files and functions, without its tests
        host.setUp()
        self.addCleanup(host.doCleanups)
        self.api, self.uploads, self.web = host.api, host.uploads, host.web
        self.before = set(os.listdir(self.uploads))

    def upload(self, content=IMAGE, name=NAME, end=b"\r\n--edge--\r\n", more=0):
        form = b'--edge\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n\r\n' % name.encode() + content + end
        with tempfile.TemporaryFile(dir=self.web.parent) as body, contextlib.redirect_stdout(io.StringIO()) as said:
            body.write(form)
            body.seek(0)
            request = {"CONTENT_TYPE": "multipart/form-data; boundary=edge", "CONTENT_LENGTH": str(len(form) + more), "PROVISION_UPLOAD_FD": str(body.fileno())}
            with mock.patch.dict(os.environ, request), self.assertRaises(SystemExit):
                self.api["action_upload_os_image"]()
        return json.loads(said.getvalue())

    def left(self):
        return set(os.listdir(self.uploads)) - self.before

    def test_an_image_arrives_without_any_room_in_tmp(self):
        with mock.patch.object(tempfile, "tempdir", "/nowhere"):
            self.assertEqual(self.upload(), {"success": True, "message": "Uploaded " + NAME, "size": len(IMAGE)})
        self.assertEqual((self.web / NAME).read_bytes(), IMAGE)
        self.assertEqual((self.uploads / NAME).stat().st_mode & 0o777, 0o664)
        self.assertEqual(self.left(), {NAME})

    def test_what_is_no_whole_image_leaves_nothing(self):
        for why, given in {
            "closing boundary missing": {"end": b""},
            "Incomplete upload body": {"more": 5},
            "empty OS image": {"content": b""},
            "Only .bin, .img, .iso allowed": {"name": "notes.txt"},
            "reserved": {"name": "onie-installer.bin"},
        }.items():
            with self.subTest(why):
                answer = self.upload(**given)
                self.assertFalse(answer["success"])
                self.assertIn(why, answer["error"])
                self.assertEqual(self.left(), set())

    def test_what_a_restart_left_behind_goes_with_the_next_upload(self):
        gone = [".tmpab12cd.upload", ".%s.upload-12-%s" % (NAME, "0a" * 16)]
        kept = [".tmpzz99zz.upload.bin", ".%s.rollback-12-%s" % (NAME, "0a" * 16), "image.upload", ".now.upload"]
        for name in gone + kept:
            (self.uploads / name).write_bytes(b"half")
            if name != ".now.upload":
                os.utime(self.uploads / name, (time.time() - 90000,) * 2)
        self.assertTrue(self.upload()["success"])
        self.assertEqual(self.left(), {NAME, *kept})

    def test_a_folder_of_somebody_else_is_repaired_on_the_way(self):
        def sudo(argv, **kwargs):
            self.assertEqual(argv[0], "sudo")
            return subprocess.CompletedProcess(argv, 0 if argv[1] == "chown" else subprocess.call(argv[1:]))
        self.uploads.chmod(0o555)
        self.addCleanup(self.uploads.chmod, 0o755)
        if os.access(self.uploads, os.W_OK):
            self.skipTest("root may write everywhere")
        with mock.patch("subprocess.run", side_effect=sudo):
            self.assertEqual(self.upload()["size"], len(IMAGE))
        self.assertEqual((self.web / NAME).read_bytes(), IMAGE)
        self.assertEqual(self.left(), {NAME})


if __name__ == "__main__":
    unittest.main()
