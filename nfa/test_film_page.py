#!/usr/bin/env python3
"""The 3D film, html/film/pulse.html: one page that needs nothing from outside NFA.

It opens from the About dialog and from the login page. Signed in, it draws
the fabric of the NFA that serves it from three documents NFA already
publishes; signed out it draws an example. Its end card shows the installed
version and leads back to NFA. These tests keep the page self-contained and
keep the URLs it reads together with the nginx locations that serve them.

The login page also shows the film itself: with ?ambient the same page is a
wordless loop of the example fabric, in a frame behind the form. That mode
reads nothing, costs less than the film, and tells the login page when it
cannot run, which then looks as it did without it.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILM = ROOT / "html" / "film" / "pulse.html"
INDEX = ROOT / "html" / "index.html"
LOGIN = ROOT / "html" / "login.html"
SITE = (ROOT / "etc" / "nginx" / "sites-available" / "nfa").read_text(encoding="utf-8")

# Everything the film asks of the NFA that serves it.
READS = {
    "/VERSION",
    "/auth-api?action=check",
    "/topology/topology.js?_=",
    "/lldp_results/export_json",
    "/predictive/export_json",
}
# Everything the backdrop of the login page (?ambient) asks of it: nothing.
# Anyone can open the login page, so it never draws the fabric of this NFA.
AMBIENT_READS = set()
FETCHED = r"""fetchWithin\(\s*['"]([^'"]+)['"]"""


class SelfContainedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = FILM.read_text(encoding="utf-8")

    def test_the_film_lives_in_the_web_root(self):
        self.assertTrue(FILM.is_file())
        self.assertFalse((ROOT / "presentation" / "nfa-pulse-3d.html").exists())

    def test_nothing_is_loaded_from_another_place(self):
        page = self.page
        self.assertIsNone(re.search(r"https?://", page))
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["']//""", page))
        self.assertIsNone(re.search(r"<script[^>]*\ssrc\s*=", page, re.I))
        self.assertIsNone(re.search(r"<link\b", page, re.I))
        self.assertIsNone(re.search(r"<(?:img|iframe|audio|video|source|object|embed)\b", page, re.I))
        self.assertNotIn("@import", page)
        self.assertIsNone(re.search(r"url\(", page))
        self.assertIsNone(re.search(r"\bimport\s*\(", page))

    def test_it_reads_five_things_of_this_nfa_and_nothing_else(self):
        page = self.page
        self.assertEqual(set(re.findall(FETCHED, page)), READS)
        # One fetch, inside fetchWithin, and no other way to the network.
        self.assertEqual(len(re.findall(r"\bfetch\(", page)), 1)
        self.assertIn("credentials: 'same-origin'", page)
        for other in ("XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "localStorage", "document.cookie"):
            with self.subTest(other=other):
                self.assertNotIn(other, page)

    def test_the_fabric_is_read_only_after_sign_in(self):
        body = self.page[self.page.index("async function loadModel()"):self.page.index("async function boot()")]
        check = body.index("/auth-api?action=check")
        self.assertIn("auth.authenticated !== true) return { model: exampleModel()", body)
        for url in ("/topology/topology.js", "/lldp_results/export_json", "/predictive/export_json"):
            with self.subTest(url=url):
                self.assertLess(check, body.index(url))

    def test_nginx_serves_every_url_it_reads(self):
        self.assertIn("location = /auth-api {", SITE)
        self.assertIn("location = /lldp_results/export_json {", SITE)
        self.assertIn("location = /predictive/export_json {", SITE)
        self.assertIn(r"location ~* ^/(?:css/|png/|monaco/|topology/).+\.(?:js|", SITE)
        # The installer and the image put VERSION next to the pages.
        self.assertIn('sudo cp VERSION "$WEB_ROOT/"', (ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("COPY VERSION /var/www/html/", (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8"))

    def test_the_page_itself_is_not_behind_the_admin_gate(self):
        gate = re.search(r"location ~ \^/\(\?:([a-z|-]+)\)\\\.html\$ \{", SITE)
        self.assertIsNotNone(gate)
        self.assertNotIn("film", gate.group(1).split("|"))
        self.assertNotIn("pulse", gate.group(1).split("|"))

    def test_the_end_card_shows_the_version_and_the_way_back(self):
        page = self.page
        self.assertIn("ver: VERSION ? 'NFA ' + VERSION : ''", page)
        self.assertRegex(page, r'<a id="back" href="/" hidden>Back to NFA</a>')
        # The way back is offered only when an NFA served the page.
        self.assertIn("if (VERSION) $('back').hidden = false;", page)
        self.assertIn("window.opener", page)


class BackdropTests(unittest.TestCase):
    """?ambient: the film as the backdrop of the login page."""

    @classmethod
    def setUpClass(cls):
        cls.page = FILM.read_text(encoding="utf-8")
        cls.block = cls.page[cls.page.index("// <ambient>"):cls.page.index("// </ambient>")]
        # Where the script ends in this mode: nothing below it runs.
        cls.leaves = cls.page.index("if (AMBIENT) { ambient(); return; }")

    def test_it_reads_nothing_of_this_nfa(self):
        page, block = self.page, self.block
        self.assertLess(self.page.index("// <ambient>"), self.leaves)
        self.assertEqual(set(re.findall(FETCHED, block)), AMBIENT_READS)
        for word in ("fetch", "loadModel", "liveModel", "boot(", "XMLHttpRequest", "VERSION"):
            with self.subTest(word=word):
                self.assertNotIn(word, block)
        # The script is left before the code that reads the fabric, and no
        # request is made above that point either.
        self.assertLess(self.leaves, page.index("async function fetchWithin("))
        self.assertLess(self.leaves, page.index("async function loadModel()"))
        self.assertIsNone(re.search(r"\bfetch(?:Within)?\(", page[:self.leaves]))
        # What it draws is the film's own example.
        self.assertIn("MODEL = exampleModel(); LAY = layoutModel(MODEL);", block)

    def test_it_has_no_words_no_sound_and_nothing_to_press(self):
        page, block = self.page, self.block
        for section in ("   Captions, labels, HUD\n", "   Sound: a small synthesizer, scored to the film\n", "   Player\n"):
            with self.subTest(section=section.strip()):
                self.assertLess(self.leaves, page.index(section))
        # Keys, pointers and the wheel are heard by the player alone.
        heard = list(re.finditer(r"addEventListener\('(?:key|pointer|mouse|wheel|click|dblclick|touch)", page))
        self.assertGreaterEqual(len(heard), 10)
        for listener in heard:
            self.assertGreater(listener.start(), self.leaves)
        # The captions, the HUD, the player and the title screen leave the page.
        self.assertIn("for (const id of ['cues', 'labels', 'hud', 'ui', 'intro']) $(id).remove();", block)
        for word in ("Sound", "AudioContext", "fullscreen"):
            with self.subTest(word=word):
                self.assertNotIn(word, block)

    def test_it_is_a_loop_of_formations_the_film_has(self):
        block = self.block
        states = re.search(r"const AMBIENT_STATES = \[(.*?)\n\];", block, re.S).group(1)
        shown = re.findall(r"to: '(\w+)'", states)
        self.assertEqual(shown, ["nfa", "fabric", "collect", "fabric", "nfa"])
        # Few stay on a login page for long: it opens on the name, and the
        # loop ends on the name so that its seam does not show.
        self.assertIn("  { at: 0, to: 'nfa' },\n", states)
        self.assertIn("if (START_T === null) at = 0;\n    state = 'on'; tell('ready');", block)
        self.assertIn("upload(F); upload(V.collect); upload(buildText(false)); uploadSeeds();", block)
        # One turn of the camera a loop: where it ends is where it began.
        self.assertIn("az: 90 + 360 * (t - NAME_T) / LOOP - 38 * Math.sin(TAU * (t - NAME_T) / LOOP)", block)
        self.assertIn("const draw = t => drawFrame(t % LOOP, false, t % (LOOP * 36));", block)

    def test_it_costs_less_than_the_film(self):
        page = self.page
        self.assertIn("const ND = AMBIENT ? N / 2 : N;", page)
        self.assertIn("gl.drawArrays(gl.POINTS, 0, ND);", page)
        self.assertIn("const DPR_CAP = AMBIENT ? 1.5e6 : 3.4e6;", page)
        self.assertIn("Math.min(devicePixelRatio || 1, AMBIENT ? 1.5 : 2)", page)
        self.assertIn("while (mips.length < (AMBIENT ? 4 : 6)", page)
        self.assertIn("powerPreference: AMBIENT ? 'low-power' : 'high-performance'", page)
        self.assertIn("if (last && now - last < 30) return;", self.block)

    def test_it_rests_unseen_and_stands_still_on_request(self):
        block = self.block
        unseen = re.search(r"const unseen = \(\) => ([^\n]+)", block).group(1)
        self.assertIn("document.hidden", unseen)
        self.assertIn("frameElement && !frameElement.getClientRects().length", unseen)
        self.assertIn("if (unseen()) { last = 0; return; }", block)
        still = block[block.index("matchMedia('(prefers-reduced-motion: reduce)').matches"):]
        self.assertIn("state = 'still'; draw(at); tell('ready');\n    return;", still[:still.index("const frame = now")])

    def test_it_gives_up_where_it_cannot_be_drawn_smoothly(self):
        page, block = self.page, self.block
        # No WebGL2, or a software renderer: before a single shader is compiled.
        self.assertIn("failIfMajorPerformanceCaveat: AMBIENT", page)
        refused = page.index("/swiftshader|llvmpipe|softpipe|software|basic render/i.test(name)")
        self.assertLess(page.index("if (!gl) throw new Error("), refused)
        self.assertLess(refused, page.index("PP = program(VS_P, FS_P);"))
        self.assertRegex(block, r"catch \(e\) \{[^}]*state = 'off'; tell\('off'\); return; \}")
        # Slow frames: the first second is timed, waiting for the GPU.
        self.assertIn("LIMIT_MS = 25;", block)
        self.assertIn("gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);", block)
        self.assertIn("if (ms > LIMIT_MS) { state = 'off'; tell('off'); return; }", block)

    def test_it_speaks_only_to_the_page_that_frames_it(self):
        self.assertIn("parent.postMessage({ nfaFilm: what }, location.origin)", self.block)
        self.assertEqual(self.page.count("postMessage("), 1)

    def test_the_film_itself_is_as_it_was(self):
        # What the backdrop changes in a frame is asked for by name.
        page = self.page
        self.assertIn("const cam = AMBIENT ? camAmbient(t, clock) : camAt(t)", page)
        self.assertIn("f1('uPulse', AMBIENT ? 0 : pulse(t)); f1('uBeat', AMBIENT ? coreBeat(clock, st) : 0);", page)
        self.assertIn("gl.uniform2f(C.uCtr, AMBIENT ? .5 + cam.sx / 2 : .5, .5);", page)
        self.assertIn("gl.uniform1f(C.uLB, film ? TR.lb(t) : AMBIENT ? -1 : .085);", page)
        self.assertIn("function drawFrame(t, film, clock = t) {", page)
        self.assertIn("const DURATION = 126, N = 80000,", page)


class LoginBackdropTests(unittest.TestCase):
    """The login page: the form on the right, the film's loop behind it."""

    @classmethod
    def setUpClass(cls):
        cls.page = LOGIN.read_text(encoding="utf-8")
        cls.head = cls.page[:cls.page.index("</head>")]

    def test_the_film_is_a_frame_of_this_nfa_that_nobody_can_reach(self):
        page = self.page
        self.assertEqual(re.findall(r"<iframe\b[^>]*>", page),
                         ['<iframe id="film" title="Background animation" aria-hidden="true" tabindex="-1">'])
        # Its address is set by the page, once, and is the film's own.
        self.assertEqual(re.findall(r"\.src\s*=\s*([^;]+);", page),
                         ["'/film/pulse.html?ambient&right=' + Math.round(window.innerWidth - card.getBoundingClientRect().left)"])
        self.assertRegex(page, r"\.film-stage iframe \{[^}]*pointer-events: none;")
        # Anyone may load that address: nginx has no rule of its own for it.
        self.assertNotIn("film", SITE)

    def test_the_form_never_waits_for_the_film(self):
        page = self.page
        # The frame comes after the form and is asked for once the page has
        # loaded and the browser is idle.
        self.assertLess(page.index("</form>"), page.index('<div class="film-stage">'))
        self.assertIn("if (document.readyState === 'complete') soon();\n"
                      "            else window.addEventListener('load', soon);", page)
        self.assertIn("window.requestIdleCallback(start, {timeout: 1500})", page)
        # The form keeps the focus it asks for, and its own script, the last
        # of the page, knows nothing of the film.
        self.assertIn('id="username" name="username" placeholder="Enter username" required autofocus>', page)
        last = page[page.rindex("<script>"):]
        self.assertIn("async function handleLogin(event)", last)
        self.assertNotIn("film", last)

    def test_the_form_is_where_it_stays_before_the_first_paint(self):
        page, head = self.page, self.head
        self.assertLess(head.index('<script src="/css/theme.js"></script>'), head.index("classList.add('film')"))
        self.assertIn("if (window.WebGL2RenderingContext && !backdrop && Date.now() - gaveUp > 7 * 864e5) {\n"
                      "                document.documentElement.classList.add('film');", head)
        # Should the film's address ever answer with the login page, that
        # copy does not frame itself again.
        self.assertIn("backdrop = !!window.frameElement && window.frameElement.id === 'film';", head)
        # A wide window docks the form to the right; a narrow one is as before.
        self.assertRegex(head, r"(?m)^        \.film-stage \{\n            display: none;\n        \}")
        wide = head[head.index("@media (min-width: 900px) {"):head.index("</style>")]
        self.assertIn("html.film body {\n                justify-content: flex-end;", wide)
        self.assertRegex(wide, r"html\.film \.film-stage \{\n                display: block;")
        self.assertRegex(wide, r"\.film-stage iframe \{[^}]*opacity: 0;")
        self.assertRegex(wide, r"html\.film-on \.film-stage iframe \{\n                opacity: 1;")
        self.assertIn("var wide = window.matchMedia('(min-width: 900px)');", page)
        self.assertIn("if (frame.getAttribute('src') || !wide.matches || !root.classList.contains('film')) return;", page)

    def test_a_film_that_cannot_run_leaves_the_plain_page(self):
        page = self.page
        self.assertIn("if (event.source !== frame.contentWindow || event.origin !== window.location.origin || !event.data) return;", page)
        self.assertIn("if (event.data.nfaFilm === 'ready') {\n                    root.classList.add('film-on');", page)
        off = page[page.index("event.data.nfaFilm === 'off'"):page.index("if (document.readyState === 'complete') soon();")]
        self.assertIn("root.classList.remove('film', 'film-on');", off)
        self.assertIn("frame.parentNode.removeChild(frame);", off)
        # It is not tried again for a week.
        self.assertIn("localStorage.setItem('nfa.film.off', String(Date.now()))", off)
        self.assertIn("gaveUp = parseInt(localStorage.getItem('nfa.film.off'), 10) || 0;", self.head)

    def test_the_login_page_loads_nothing_from_another_place(self):
        page = self.page
        self.assertIsNone(re.search(r"""(?:src|href|action)\s*=\s*["'](?:https?:)?//""", page))
        self.assertNotIn("@import", page)
        self.assertIsNone(re.search(r"url\(", page))


class ScoreTests(unittest.TestCase):
    """What the film tells, in which order, and how long it says it is."""

    @classmethod
    def setUpClass(cls):
        cls.page = FILM.read_text(encoding="utf-8")

    def test_the_chapters_follow_one_another(self):
        page = self.page
        starts = dict(re.findall(r"(\w+): (\d+)", re.search(r"const AT = \{([^}]*)\};", page).group(1)))
        self.assertEqual(list(starts), ["nfa", "reach", "verify", "analyze", "foresee", "tell", "find", "prov", "change", "scale", "see", "fin"])
        times = [int(v) for v in starts.values()]
        self.assertEqual(times, sorted(set(times)))
        self.assertLess(times[-1], 126)
        names = re.findall(r"\[(?:0|AT\.\w+), '(\w+)'\]", page[page.index("const CHAPTERS = ["):page.index("const chapterAt")])
        self.assertEqual(names, ["Pulse", "NFA", "Reach", "Verify", "Analyze", "Foresee", "Tell", "Find", "Provision", "Change", "Scale", "See", "Fin"])
        # Every formation the score names is built, and one follows another
        # only after it has arrived.
        states = re.search(r"const STATES = \[(.*?)\n\];", page, re.S).group(1)
        shown = re.findall(r"to: '(\w+)'", states)
        self.assertEqual(shown, ["fabric", "warn", "nfa", "core", "collect", "lldp", "layers", "corr", "noise", "trend", "tell0", "tell",
                                 "find0", "find", "prov0", "prov1", "prov2", "chg0", "chg1", "chg2", "chg3", "galaxy", "cards", "final"])
        at = lambda v: float(starts[v[3:]]) if v.startswith("AT.") else float(v)
        spans = [(at(a), float(d)) for a, d in re.findall(r"\{ at: ([\w.]+), to: '\w+', dur: ([\d.]+)", states)]
        for (start, dur), (after, _) in zip(spans, spans[1:]):
            self.assertLessEqual(start + dur, after + 1e-9)

    def test_the_length_is_the_same_wherever_it_is_given(self):
        seconds = int(re.search(r"const DURATION = (\d+),", self.page).group(1))
        length = f"{seconds // 60}:{seconds % 60:02d}"
        self.assertEqual(length, "2:06")
        self.assertIn(f'<span id="time">0:00 / {length}</span>', self.page)
        self.assertIn(f"A 3D film &middot; {length}</div>", self.page)
        index = INDEX.read_text(encoding="utf-8")
        self.assertIn(f"A {length} 3D film about NFA", index)
        self.assertIn(f"Watch the film · {length}</button>", index)
        self.assertIn(f"Watch the {length} film</a>", LOGIN.read_text(encoding="utf-8"))
        self.assertIn(f"**Pulse**, a {length} 3D film", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_what_the_film_invents_is_called_an_example(self):
        page = self.page
        # Provisioning and the deploy are never read from this NFA: the
        # readout says so all through them, on any fabric.
        self.assertIn("return `PROVISION · ${t < 75.6 ? 'POWER ON' : t < 78.3 ? 'DHCP' : t < 82.6 ? 'ZTP' : 'DISCOVER · BASE CONFIG'} · EXAMPLE`;", page)
        self.assertIn("`DIFF · ${nd} WOULD CHANGE · EXAMPLE`", page)
        self.assertIn("`DEPLOY · ${nd} CHANGED · EXAMPLE`", page)
        # On this NFA's own fabric the alert and the answer are marked too,
        # and so is a drifted switch that no finding named.
        self.assertIn("ex = model.live ? ' · ILLUSTRATIVE' : ''", page)
        self.assertIn("dn = lay.drift.sw.name + (lay.drift.example && model.live ? ' · example' : '')", page)
        self.assertIn("curves, alerts, provisioning and changes are illustrative", page)


class EntryPointTests(unittest.TestCase):
    def test_the_about_dialog_opens_the_film_in_a_window_of_its_own(self):
        index = INDEX.read_text(encoding="utf-8")
        self.assertIn('id="about-film" onclick="openFilm()"', index)
        self.assertIn("window.open('/film/pulse.html', 'nfa-film')", index)
        modal = index[index.index('<div id="about-modal"'):]
        self.assertIn("openFilm()", modal[:modal.index("</div>\n    </div>")])

    def test_the_login_page_links_to_the_film(self):
        login = LOGIN.read_text(encoding="utf-8")
        self.assertIn('<a class="film-link" href="/film/pulse.html" target="_blank" rel="noopener">', login)


if __name__ == "__main__":
    unittest.main()
