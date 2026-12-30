#!/usr/bin/env python3
"""Names that others choose stay text, whatever is in them.

A BGP neighbor sends its own host name, a server its LLDP name. On the page of
a switch the first one was written into the HTML as it came: a neighbor could
run a script in the browser of an administrator. A digit like the two in "m²"
in the second one stopped the map and the cable check of the whole fabric.
"""

import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MONITOR = (ROOT / "monitor.sh").read_text(encoding="utf-8")
KEEP = re.search(r"^keep_own_tags\(\) \{\n.*?^\}\n", MONITOR, re.M | re.S)[0]
SECTION = MONITOR[MONITOR.index('echo "===HTML_OUTPUT_START==="'):MONITOR.index('echo "===HTML_OUTPUT_END==="')]


def kept(text):
    with tempfile.NamedTemporaryFile() as body:
        body.write(text.encode("utf-8", "surrogateescape"))
        body.flush()
        return subprocess.run(["bash", "-c", KEEP + 'keep_own_tags "$1"', "test", body.name],
                              capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape")


class Tags(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.found, self.data = [], ""
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.data += data


class PageOfASwitchTests(unittest.TestCase):
    def test_every_tag_that_the_collector_writes_is_kept(self):
        written = {re.sub(r"color:%s", "color:lime", tag.replace('\\"', '"').replace("<\\/", "</"))
                   for tag in re.findall(r"<\\?/?[a-z][^<>]*>", SECTION)}
        self.assertGreater(len(written), 12)
        for tag in sorted(written):
            self.assertEqual(kept(f"a {tag} b\n"), f"a {tag} b\n")

    def test_the_host_name_of_a_neighbor(self):
        for name in ("<img src=x onerror=alert(1)>", "<script>alert(1)</script>", "</pre><svg/onload=alert(1)>",
                     '<span style="color:red;" onmouseover="alert(1)">', '<font color="#b57614" onclick=alert(1)>',
                     '<span style="color:red;background:url(x)">', "<pre style=x>", "<a href=javascript:alert(1)>x</a>",
                     "<<h1>script>", "<img src=x onerror=alert(1)", "<IMG SRC=x>", "\x01img src=x onerror=alert(1)\x02"):
            row = f'<span style="color:steelblue;">swp1</span> {name}(10.0.0.1) 4 65001 Established\n'
            page = Tags(kept(row))
            self.assertTrue({tag for tag, _attrs in page.found} <= {"span", "h1", "h3", "pre", "font"}, (name, page.found))
            for _tag, attrs in page.found:
                self.assertTrue(set(attrs) <= {"style", "color"}, (name, attrs))
                self.assertRegex(attrs.get("style", "color:x;"), r"^color:[a-z]+;$")

    def test_the_rest_of_the_page_is_as_the_switch_sent_it(self):
        text = ('<h1></h1><h1><font color="#b57614">Port Status leaf-01</font></h1><h3></h3>\n'
                '<span style="color:steelblue;">swp1</span> to R&amp;D &lt;rack 5&gt; 100% \\1 & ü \udcff end\n\n  two  spaces\n')
        self.assertEqual(kept(text), text)
        self.assertEqual(kept("a < b > c"), "a &lt; b &gt; c")
        self.assertEqual(kept(""), "")

    def test_the_page_is_made_with_it(self):
        self.assertIn('! keep_own_tags "$bundle_stage/html.body" >> "$html_temp"', MONITOR)
        self.assertNotRegex(MONITOR, r'cat "\$bundle_stage/html\.body"')


class MapTests(unittest.TestCase):
    def test_a_name_with_a_digit_that_is_no_number(self):
        for module in ("generate_topology", "generate_topology_full"):
            source = (ROOT / f"{module}.py").read_text(encoding="utf-8")
            rule = re.search(r'topology_data\["nodes"\]\.sort\(key=(lambda .*)\)\n', source)[1]
            names = [{"name": name} for name in ("srv-10", "leaf-1²", "srv-9", "①", "srv-٣", "Leaf-2", "leaf-1", "x²y3")]
            self.assertEqual([row["name"] for row in sorted(names, key=eval(rule, {"re": re}))][:3],
                             ["leaf-1", "leaf-1²", "Leaf-2"])


class PortNameTests(unittest.TestCase):
    """The name of a port is what the switch sends, too."""
    NAME = "swp9<img/src=x/onerror=alert(1)>"

    def page(self, module, function, folder, text, neighbors=None):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root, "monitor-results", folder)
            data.mkdir(parents=True)
            Path(root, "assets.ini").write_text(
                time.strftime("Created on %Y-%m-%d %H-%M-%S\n") +
                "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\nleaf-01 192.0.2.1 aa S M R 2d OK now\n")
            for name, content in text.items():
                (data / name).write_text(content)
            Path(root, "lldp-results").mkdir()
            Path(root, "lldp-results/lldp_neighbors.json").write_text(json.dumps({"neighbors": {"leaf-01": neighbors or {}}}))
            done = subprocess.run([sys.executable, "-B", "-c", f"import {module}; {module}.{function}()"], cwd=root,
                                  env={**os.environ, "PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
                                  capture_output=True, text=True)
            pages = [path.read_text() for path in Path(root, "monitor-results").glob("*.html")]
            self.assertEqual(len(pages), 1, done.stdout + done.stderr)
            return pages[0]

    def test_link_flap_page(self):
        page = self.page("process_flap_data", "process_carrier_transition_files", "flap-data", {
            "leaf-01_carrier_transitions.txt": f"=== CARRIER TRANSITIONS ===\nswp1:2\n{self.NAME}:7\n"})
        self.assertIn(f"<td>{html.escape(self.NAME)}</td>", page)
        # In the data of its script "<img" is a string
        self.assertNotIn("<img", re.sub(r"<script>.*?</script>", "", page, flags=re.S))

    def test_optical_page(self):
        page = self.page("process_optical_data", "process_optical_data_files", "optical-data", {
            "leaf-01_optical.txt": "=== OPTICAL DIAGNOSTICS ===\n" + "".join(
                f"--- Interface: {name}\n__NFA_OPTICAL_LINK__:up\nIdentifier : 0x18 (QSFP-DD)\n"
                "Module temperature : 91.00 degrees C / 195.80 degrees F\nModule temperature high alarm threshold : 80.00 degrees C\n"
                for name in ("swp1", self.NAME))})
        self.assertIn(f"<td>{html.escape(self.NAME)}</td>", page)
        # In the data of its script "<img" is a string
        self.assertNotIn("<img", re.sub(r"<script>.*?</script>", "", page, flags=re.S))

    def test_the_neighbor_on_the_ber_page(self):
        """Every server that is plugged in sends an LLDP name and the name of its port."""
        counters = "Inter-|   Receive  |  Transmit\n face |bytes packets errs\n" + "".join(
            f"  {port}: 1000000 1000 0 0 0 0 0 0 1000000 1000 0 0 0 0 0 0\n" for port in ("swp1", "swp2"))
        page = self.page("process_ber_data", "process_ber_data_files", "ber-data", {
            "leaf-01_interface_errors.txt": counters,
        }, neighbors={"swp1": {"device": self.NAME, "port": "eth0"}, "swp2": {"device": "srv-01", "port": self.NAME}})
        self.assertEqual(page.count(f"<td>{html.escape(self.NAME)}</td>"), 2)
        self.assertNotIn("<img", re.sub(r"<script>.*?</script>", "", page, flags=re.S))

    def test_a_name_does_not_open_a_script_in_the_script_of_a_page(self):
        """After "<!--<script>" a browser reads past the next end of a script: the page had no filters and no details."""
        name = "swp9<!--<script>"
        page = self.page("process_flap_data", "process_carrier_transition_files", "flap-data", {
            "leaf-01_carrier_transitions.txt": f"=== CARRIER TRANSITIONS ===\n{name}:7\n"})
        self.assertNotIn(name, page)
        for file in sorted(ROOT.glob("*.py")):
            if not file.name.startswith("test_"):
                self.assertNotRegex(file.read_text(encoding="utf-8"), r"""\.replace\(\s*(["'])</\1""", file.name)


if __name__ == "__main__":
    unittest.main()
