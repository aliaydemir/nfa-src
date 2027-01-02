#!/usr/bin/env python3
"""The Guide, html/guide.html: README.md, DOCKER.md and CHANGELOG.md inside NFA.

The page shows the two documents as they are. An install, the image and an
update made from inside a container copy them from the source to guide/
beside the page; nothing of their text is kept a second time, so a change to
a document is in the Guide of the release that carries it. The page needs no
login and nothing from outside the NFA that serves it.

These tests hold the page, the places that copy the documents, the web
server and the ways into the Guide together. What the page makes of the two
documents (chapters, anchors, search, the map of pages) is tested with the
page's own code in test_guide_page.mjs.
"""

from __future__ import annotations

from pathlib import Path
import json
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


PAGE = read("html/guide.html")
INDEX = read("html/index.html")
LOGIN = read("html/login.html")
SITE = read("etc/nginx/sites-available/nfa")
INSTALL = read("install.sh")
DOCKERFILE = read("docker/Dockerfile")
LAYOUT = read("docker/app-layout.sh")
README = read("README.md")
DOCUMENTS = ("README.md", "DOCKER.md", "CHANGELOG.md")


def flat(text):
    """Prose as one line: wrapped sentences compare regardless of the wrap."""
    return re.sub(r"\s*\n\s*", " ", text)


class OneSourceTests(unittest.TestCase):
    def test_the_page_reads_the_documents_from_beside_it(self):
        self.assertIn("{ key: 'readme', file: 'README.md', title: 'NFA' }", PAGE)
        self.assertIn("{ key: 'docker', file: 'DOCKER.md', title: 'Docker' }", PAGE)
        self.assertIn("{ key: 'changelog', file: 'CHANGELOG.md', title: 'Changelog' }", PAGE)
        # Everything the page asks of the NFA that serves it.
        asked = set(re.findall(r"\bread\(\s*('[^']*'(?:\s*\+\s*[\w.]+)?)\s*\)", PAGE))
        self.assertEqual(asked, {"'/guide/' + book.file", "'/guide/map.json'", "'/VERSION'"})
        # ... through one function, and in no other way.
        self.assertEqual(PAGE.count("fetch("), 1)
        self.assertIn("return fetch(url).then(", PAGE)
        for other in ("XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import("):
            self.assertNotIn(other, PAGE, other)

    def test_no_copy_of_the_documents_is_kept_under_html(self):
        # What a commit of this tree holds or would take up: the map alone.
        kept = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "html/guide"],
                              cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(kept, ["html/guide/map.json"])
        # A copy made to look at the page in a checkout stays out of a commit.
        self.assertIn("html/guide/*.md\n", read(".gitignore"))
        # The map names places; it carries none of the text.
        self.assertLess(len(read("html/guide/map.json")), 12000)

    def test_install_copies_them_after_the_pages(self):
        pages = INSTALL.index('sudo cp -r html/* "$WEB_ROOT/"\n')
        first = INSTALL.index('sudo cp README.md "$WEB_ROOT/guide/README.md"\n')
        second = INSTALL.index('    sudo cp DOCKER.md "$WEB_ROOT/guide/DOCKER.md"\n')
        third = INSTALL.index('    sudo cp CHANGELOG.md "$WEB_ROOT/guide/CHANGELOG.md"\n')
        owner = INSTALL.index('sudo chown -R "$NFA_USER:www-data" "${_web_entries[@]}"\n')
        self.assertLess(pages, first)
        self.assertLess(first, second)
        # What NFA has in the web root is given to the service account after they are there.
        self.assertLess(second, third)
        self.assertLess(third, owner)
        self.assertRegex(INSTALL[third:owner], r"printf '%s\\0' \* VERSION guide ")
        self.assertIn('sudo mkdir -p "$WEB_ROOT/guide"\n', INSTALL[pages:first])
        # README.md is part of every source tree install.sh takes.
        self.assertIn('"README.md",', INSTALL)
        self.assertIn('for name in ("install.sh", "uninstall.sh", "VERSION", "README.md"):', INSTALL)

    def test_an_uninstall_takes_the_guide_away(self):
        uninstall = read("uninstall.sh")
        targets = uninstall[uninstall.index("WEB_TARGETS=("):uninstall.index("WEB_DIRS=(")]
        dirs = uninstall[uninstall.index("WEB_DIRS=("):]
        dirs = dirs[:dirs.index(")\n")]
        self.assertIn('"$WEB_ROOT/guide.html"', targets)
        # The directory with the documents and the map, as a whole.
        self.assertIn('"$WEB_ROOT/guide"', dirs)

    def test_native_rollback_restores_the_documents_and_map_together(self):
        functions = [re.search(rf'^{name}\(\) \{{\n.*?^\}}', INSTALL, re.S | re.M).group()
                     for name in ('snapshot_managed_tree', 'restore_managed_tree')]
        copy = INSTALL[INSTALL.index('echo "  - Copying html/*'):INSTALL.index('# A development tree can carry')]
        script = '\n'.join(['set -e', 'root_run() { "$@"; }', 'sudo() { "$@"; }',
                            'WEB_ROOT="$PWD/www"', 'UPDATE_ROLLBACK_DIR="$PWD/backup"', *functions,
                            'snapshot_managed_tree "$PWD/html" "$WEB_ROOT" web true', copy,
                            'restore_managed_tree "$WEB_ROOT" web'])
        for previous in ((), DOCUMENTS):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                web = root / 'www/guide'
                web.mkdir(parents=True)
                (root / 'html/guide').mkdir(parents=True)
                (root / 'html/guide/map.json').write_text('new')
                for name in DOCUMENTS:
                    (root / name).write_text('new')
                for name in ('map.json', *previous):
                    (web / name).write_text('old')
                result = subprocess.run(['bash', '-c', script], cwd=root,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({p.name: p.read_text() for p in web.iterdir()},
                                 {name: 'old' for name in ('map.json', *previous)})

    def test_the_image_copies_them(self):
        self.assertIn("COPY html/ /var/www/html/\n"
                      "COPY VERSION /var/www/html/\n"
                      "# The Guide (guide.html) shows the documents of this release.\n"
                      "COPY README.md /var/www/html/guide/\n"
                      "COPY DOCKER.md /var/www/html/guide/\n"
                      "COPY CHANGELOG.md /var/www/html/guide/\n", DOCKERFILE)
        # *.md is kept out of the build context; the documents are let in
        # again, and nothing after that takes them out.
        ignore = read(".dockerignore").splitlines()
        self.assertIn("*.md", ignore)
        for name in DOCUMENTS:
            self.assertGreater(ignore.index("!" + name), ignore.index("*.md"), name)
        after = ignore[ignore.index("!README.md"):]
        self.assertFalse([line for line in after if not line.startswith("!") and "md" in line.lower()])

    def test_an_update_from_inside_a_container_copies_them(self):
        recipe = re.search(r"(?m)^recipe\(\) \{\n(.*?)^\}\n", LAYOUT, re.S).group(1).split("\n")
        lines = [line.strip() for line in recipe]
        version = lines.index("copy VERSION /var/www/html/")
        self.assertEqual(lines[version + 1:version + 4], [f"copy {name} /var/www/html/guide/" for name in DOCUMENTS])
        # Before the step that sets the modes of the web root.
        self.assertLess(version + 3, lines.index("step web_permissions"))


class SelfContainedTests(unittest.TestCase):
    def test_nothing_is_loaded_from_another_place(self):
        # What the page itself loads, down to where its own script begins.
        markup = PAGE[:PAGE.index("/* ── guide engine: begin")]
        loaded = re.findall(r"<(?:script|link|img|iframe|source)\b[^>]*?\s(?:src|href)=\"([^\"]*)\"", markup)
        self.assertEqual(sorted(loaded), [
            "/css/marked.min.js", "/css/prism-bash.min.js", "/css/prism-json.min.js",
            "/css/prism-vsc-dark.css", "/css/prism-yaml.min.js", "/css/prism.min.js",
            "/css/theme.js", "/png/nfa-mark.svg"])
        for path in loaded:
            self.assertTrue((ROOT / "html" / path.lstrip("/")).is_file(), path)
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["'](?:https?:)?//""", PAGE))
        self.assertIsNone(re.search(r"https?://", PAGE))
        self.assertNotIn("@import", PAGE)
        self.assertIsNone(re.search(r"url\(", PAGE))
        # A picture of a document is shown only when NFA carries it itself.
        self.assertIn("/^(?:\\.\\/)?html\\/(png\\/", PAGE)
        self.assertEqual(re.findall(r"'<(?:img|iframe|script|link|source)\b[^']*'", PAGE), ["'<img src=\"'"])
        self.assertIn("const source = imageSource(href);", PAGE)

    def test_it_needs_no_login(self):
        self.assertNotIn("/css/auth.js", PAGE)
        self.assertNotIn("auth-api", PAGE)
        gate = re.search(r"location ~ \^/\(\?:setup\|provision[^\n]*\\\.html\$ \{", SITE).group(0)
        self.assertNotIn("guide", gate)
        self.assertNotIn("/guide", "".join(re.findall(r"location [^\n]*\{\n\s*auth_request[^\n]*", SITE)))

    def test_the_web_server_sends_the_documents_as_text(self):
        head = "location ~ ^/guide/[A-Za-z0-9_-]+\\.(?:md|json)$ {\n"
        self.assertEqual(SITE.count(head), 1)
        block = SITE[SITE.index(head):]
        block = block[:block.index("}")]
        for line in ("default_type text/plain;", "charset utf-8;", "try_files $uri =404;", "etag on;",
                     'add_header Cache-Control "public, no-cache";'):
            self.assertIn(line, block)
        # text/plain is among what the server compresses.
        self.assertRegex(SITE, r"gzip_types text/plain ")
        served = re.compile(r"^/guide/[A-Za-z0-9_-]+\.(?:md|json)$")
        for path in ("/guide/README.md", "/guide/DOCKER.md", "/guide/CHANGELOG.md", "/guide/map.json"):
            self.assertTrue(served.match(path), path)
        for path in ("/guide.html", "/guide/x.sh", "/guide/../devices.md", "/guide/sub/x.md", "/README.md"):
            self.assertFalse(served.match(path), path)

    def test_it_is_drawn_like_the_pages_of_the_shell(self):
        # Dark, with the theme of the shell turned over it like every page.
        self.assertIn('<script src="/css/theme.js"></script>', PAGE)
        self.assertIn("background: #1e1e1e;", PAGE)
        self.assertNotIn("data-theme-own", PAGE)

    def test_the_documents_that_are_missing_are_named(self):
        self.assertIn("if (!state.books.length) {", PAGE)
        self.assertIn("An install, an update and a new image copy them to guide/ in the web root", PAGE)


class EntryPointTests(unittest.TestCase):
    def test_the_menu_has_the_guide_for_everyone(self):
        entry = re.search(r'<a href="guide\.html"[^>]*>', INDEX).group(0)
        self.assertIn('target="content-iframe"', entry)
        self.assertIn('class="menu-item"', entry)
        self.assertNotIn("admin-only-menu", entry)
        self.assertIn('onclick="openGuide(event)"', entry)
        self.assertIn('<span class="menu-text">Guide</span>', INDEX)

    def test_the_question_mark_opens_the_part_for_the_page_on_screen(self):
        self.assertIn('<button class="sidebar-toggle help-toggle" id="page-help" type="button" '
                      'onclick="openGuide(event, true)" title="Help for this page">', INDEX)
        body = INDEX[INDEX.index("function openGuide(event, direct) {"):INDEX.index("function toggleSidebar() {")]
        self.assertIn("page = at.pathname + at.search;", body)
        self.assertIn("(page ? (direct ? '#for/' : '#from/') + encodeURIComponent(page) : '#start')", body)
        # The guide takes both, and keeps which part belongs to which page.
        self.assertIn("for (const view of ['search', 'for', 'from']) {", PAGE)
        self.assertIn("const pages = state.map.pages || {};", PAGE)
        # The "?" leaves no step behind it: Back leads to the page again.
        self.assertIn("history.replaceState(null, '', target ? '#' + target.to : '#start');", PAGE)
        self.assertIn("back.addEventListener('click', function () { history.back(); });", PAGE)

    def test_the_login_page_links_to_the_guide(self):
        self.assertIn('<a class="film-link" href="/guide.html" target="_blank" rel="noopener">', LOGIN)

    def test_opened_on_its_own_the_guide_leads_to_nfa(self):
        self.assertIn('<a id="open-nfa" href="/" hidden>Open NFA</a>', PAGE)
        self.assertIn("if (!framed) document.getElementById('open-nfa').hidden = false;", PAGE)


class MapFileTests(unittest.TestCase):
    def test_the_map_is_tasks_and_pages(self):
        guide_map = json.loads(read("html/guide/map.json"))
        self.assertEqual(sorted(guide_map), ["pages", "start"])
        self.assertIsInstance(guide_map["start"], list)
        self.assertIsInstance(guide_map["pages"], dict)


class ReadmeTests(unittest.TestCase):
    def test_the_readme_says_where_the_guide_is(self):
        text = flat(README)
        self.assertIn("as its **Guide** (menu **Guide**, the link under the login form, or `/guide.html`)", text)
        self.assertIn("The **?** at the head of the sidebar opens the part of the Guide that belongs "
                      "to the page on screen.", text)
        self.assertIn("It needs no login and no network beyond that NFA.", text)

    def test_the_readme_names_it_among_what_is_public(self):
        public = flat(README[README.index("### login-protected paths:"):README.index("### login attempt limit:")])
        self.assertIn("The Guide (`/guide.html` and the four files it reads under `/guide/`) always is", public)


if __name__ == "__main__":
    unittest.main()
