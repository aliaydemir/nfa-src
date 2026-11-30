"""action=image serves repository files; opened as a page they must stay inert.

An SVG is a document when the browser navigates to it (a link, a redirect from
another site, a typed address). Served from the NFA origin without a sandbox
its script runs in the admin's session and can call any action.
"""
import subprocess
import unittest

from test_ansible_editor_root_git import AnsibleEditorCgiCase, CGI_TOOLS, CGI_TOOLS_REASON

SVG = (b'<svg xmlns="http://www.w3.org/2000/svg"><text y="20">topology</text>'
       b"<script>fetch('/ansible-api?action=deploy&amp;host=all',{method:'POST'})</script></svg>\n")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@unittest.skipUnless(CGI_TOOLS, CGI_TOOLS_REASON)
class ImageSandboxTests(AnsibleEditorCgiCase):
    def setUp(self):
        super().setUp()
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "topology.svg").write_bytes(SVG)
        (self.repo / "docs" / "rack.png").write_bytes(PNG)
        self.git("init", "-q")
        self.commit_all()

    def image(self, name):
        env = {**self.env, "REQUEST_METHOD": "GET", "QUERY_STRING": f"action=image&file={name}",
               "CONTENT_LENGTH": "", "EDITOR_ROOT": str(self.repo)}
        proc = subprocess.run(["bash", str(self.cgi)], env=env, capture_output=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        head, _, body = proc.stdout.partition(b"\n\n")
        headers = {}
        for line in head.decode().splitlines():
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
        return headers, body

    def assert_inert(self, headers):
        directives = [d.strip().split() for d in headers.get("content-security-policy", "").split(";") if d.strip()]
        sandbox = [d for d in directives if d[0] == "sandbox"]
        self.assertEqual(sandbox, [["sandbox"]], headers)          # no allow-scripts, no allow-same-origin
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")

    def test_svg_is_served_unchanged_but_sandboxed(self):
        headers, body = self.image("docs/topology.svg")
        self.assertEqual(headers.get("content-type"), "image/svg+xml")
        self.assertNotIn("status", headers)
        self.assertEqual(body, SVG)
        self.assert_inert(headers)

    def test_raster_images_carry_the_same_headers(self):
        headers, body = self.image("docs/rack.png")
        self.assertEqual(headers.get("content-type"), "image/png")
        self.assertEqual(body, PNG)
        self.assert_inert(headers)

    def test_refusals_are_unchanged(self):
        headers, body = self.image("docs/missing.svg")
        self.assertEqual(headers.get("status"), "404 Not Found")
        headers, body = self.image("README.md")
        self.assertEqual(headers.get("status"), "403 Forbidden")
        self.assertEqual(body.strip(), b"Unsupported image type")


if __name__ == "__main__":
    unittest.main()
