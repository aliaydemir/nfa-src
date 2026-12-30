#!/usr/bin/env python3
"""Names that others choose stay text, whatever is in them.

A BGP neighbor sends its own host name. On the page of a switch it was written
into the HTML as it came: a neighbor could run a script in the browser of an
administrator.
"""

import re
import subprocess
import tempfile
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


if __name__ == "__main__":
    unittest.main()
