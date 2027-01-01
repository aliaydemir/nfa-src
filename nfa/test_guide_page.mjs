// The Guide (html/guide.html) is README.md, DOCKER.md and CHANGELOG.md as they are:
// the page turns the files into chapters, a table of contents and a search, and
// html/guide/map.json says which part belongs to which task and to which page
// of NFA. Nothing of the documents is written a second time, so the tests run
// the page's own code on the files of this checkout: a heading that is
// renamed, or a link that leads nowhere, fails here and not in front of a
// reader.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const file = name => fs.readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const page = file('html/guide.html');
const engine = page.slice(page.indexOf('/* ── guide engine: begin'), page.indexOf('/* ── guide engine: end'));

// The page loads marked from the NFA that serves it; so does the test.
const context = vm.createContext({});
vm.runInContext(file('html/css/marked.min.js'), context);
vm.runInContext(engine, context);
const E = context.GuideEngine;
const marked = context.marked;

const books = Array.from(E.BOOKS, book => E.buildBook(book, file(book.file)));
const [readme, docker, changelog] = books;
const map = JSON.parse(file('html/guide/map.json'));
const at = hash => E.locate(books, E.parseRoute(hash));
const numbers = book => Array.from(book.chapters, chapter => chapter.number).filter(Boolean);
const chapter = (book, number) => book.chapters.find(item => item.number === number);

test('the engine is the block of the page between its two marks', () => {
    assert.ok(engine.length > 5000);
    assert.equal(typeof E.buildBook, 'function');
    assert.deepEqual(Array.from(E.BOOKS, book => [book.key, book.file]), [['readme', 'README.md'], ['docker', 'DOCKER.md'], ['changelog', 'CHANGELOG.md']]);
    // Nothing in it touches the page: it runs here without one.
    assert.doesNotMatch(engine, /\bdocument\.|\bwindow\.|\blocation\.|\bfetch\(/);
});

test('each document becomes chapters, its own list of contents left out', () => {
    assert.equal(readme.docTitle, 'NFA · Network Fabric Assistant');
    assert.equal(docker.docTitle, 'Docker deployment guide');
    for (const book of books) {
        assert.equal(book.chapters[0].id, '', book.key);
        assert.equal(book.chapters[0].name, 'Overview', book.key);
        assert.ok(!book.chapters.some(item => /^contents$/i.test(item.name)), book.key);
        // A link to the list leads to where the document begins.
        if (book !== changelog) assert.equal(E.resolve(book, 'contents').chapter, book.chapters[0]);
    }
    // Every numbered chapter of the README, in its order.
    const written = Array.from(file('README.md').matchAll(/^## \[([0-9]+[a-z]?)\] /gm), found => found[1]);
    assert.ok(written.length >= 30, written.length);
    assert.deepEqual(numbers(readme), written);
    // What follows the last "## " of the Docker guide is its last chapter.
    assert.equal(docker.chapters[docker.chapters.length - 1].name, 'Useful Docker commands');
});

test('the changelog has a chapter for each release, the newest on top', () => {
    assert.equal(changelog.docTitle, 'Changelog');
    const releases = Array.from(changelog.chapters.slice(1), item => /^(NFA|LLDPq) (\d+)\.(\d+)\.(\d+|x) upgrade notes$/.exec(item.name));
    assert.ok(releases.length >= 7 && releases.every(Boolean));
    const rank = ([, product, ...parts]) => parts.reduce((sum, part) => sum * 1000 + (Number(part) || 0), product === 'NFA' ? 1 : 0);
    assert.deepEqual(releases.map(rank), releases.map(rank).sort((a, b) => b - a));
    // The one that this checkout is, or is going to be, has its notes
    const [major, minor, patch] = file('VERSION').trim().split('.').map(Number), newest = releases[0].slice(2).map(Number);
    assert.deepEqual(newest.slice(0, 2), [major, minor]);
    assert.ok(newest[2] >= patch, `no notes of ${file('VERSION').trim()}`);
    assert.match(E.renderChapter(changelog, changelog.chapters[0]), /href="#readme\/05-update"/);       // a link to the manual stays in the guide
    assert.equal(at('#changelog/nfa-0184-upgrade-notes').chapter.name, 'NFA 0.1.84 upgrade notes');
    assert.doesNotMatch(file('README.md'), /^#+ .*upgrade notes$/m);
});

test('a chapter is called what the list of contents of its document calls it', () => {
    assert.equal(chapter(readme, '09').name, 'CLI tools');
    assert.equal(chapter(readme, '08').name, 'SSH setup');
    assert.equal(chapter(readme, '02d').name, 'Tracepath');
    assert.equal(chapter(readme, '14').name, 'Provision');
    // A chapter the list does not name keeps its heading.
    assert.equal(docker.chapters.find(item => item.id === 'https').name, 'HTTPS');
});

test('02a, 02b and so on are below 02, and 03a to 03c below 03', () => {
    const below = number => Array.from(chapter(readme, number).children, item => item.number);
    const lettered = numbers(readme).filter(number => /^02[a-z]$/.test(number));
    assert.ok(lettered.length >= 15, lettered.length);
    assert.deepEqual(lettered.slice(0, 3), ['02a', '02b', '02c']);
    assert.deepEqual(below('02'), lettered);
    assert.deepEqual(below('03'), ['03a', '03b', '03c']);
    assert.equal(chapter(readme, '02d').parent, chapter(readme, '02'));
    assert.equal(chapter(readme, '05').parent, null);
});

test('a heading has the anchor GitHub gives it', () => {
    const slugs = {
        '[02d] tracepath': '02d-tracepath',
        '[02c] device details & command runner': '02c-device-details--command-runner',
        'DHCP/ONIE provisioning': 'dhcponie-provisioning',
        'web UI (recommended — works in Docker too)': 'web-ui-recommended--works-in-docker-too',
        'endpoint_hosts (optional)': 'endpoint_hosts-optional',
        'default credentials:': 'default-credentials',
        'LLDP display-alias labels (?p2p=1)': 'lldp-display-alias-labels-p2p1',
    };
    for (const [heading, slug] of Object.entries(slugs)) assert.equal(E.slugOf(heading), slug);
    for (const anchor of ['02c-device-details--command-runner', 'lldp-display-alias-labels-p2p1',
        'endpoint_hosts-optional', 'web-ui-recommended--works-in-docker-too', 'default-credentials']) {
        assert.ok(readme.anchors.has(anchor), anchor);
    }
    for (const anchor of ['dhcponie-provisioning', 'management-vrf', 'direct-docker-run', 'three-examples']) {
        assert.ok(docker.anchors.has(anchor), anchor);
    }
    // A heading that is there more than once is numbered from the second on.
    const features = Array.from(readme.anchors.keys()).filter(anchor => /^features(-\d+)?$/.test(anchor));
    assert.deepEqual(features, ['features', 'features-1', 'features-2', 'features-3']);
    assert.equal(readme.anchors.get('features-1').chapter, chapter(readme, '02d'));
});

test('an anchor leads to its chapter, and to its heading in it', () => {
    assert.equal(at('#readme/02d-tracepath').chapter, chapter(readme, '02d'));
    assert.equal(at('#readme/02d-tracepath').section, '');
    const deep = at('#docker/management-vrf');
    assert.equal(deep.chapter.id, 'quick-start');
    assert.equal(deep.section, 'management-vrf');
    assert.equal(at('#docker').chapter, docker.chapters[0]);
    // Typed by hand with one hyphen where GitHub writes two.
    assert.equal(at('#readme/14-provision-ztp-device-management').chapter, chapter(readme, '14'));
    assert.equal(at('#readme/11-alerts-notifications').found, true);
    // An anchor alone, as a link written for GitHub has it.
    assert.equal(at('#02d-tracepath').chapter, chapter(readme, '02d'));
    assert.equal(at('#updating').book, docker);
    // What is not there: the beginning of the book that was named, or nothing.
    const missing = at('#readme/no-such-heading');
    assert.equal(missing.found, false);
    assert.equal(missing.chapter, readme.chapters[0]);
    assert.equal(at('#no-such-heading-anywhere'), null);
});

test('the address after the # says what is shown', () => {
    const route = hash => JSON.parse(JSON.stringify(E.parseRoute(hash)));
    assert.deepEqual(route(''), { view: 'start' });
    assert.deepEqual(route('#start'), { view: 'start' });
    assert.deepEqual(route('#readme'), { view: 'chapter', book: 'readme', anchor: '' });
    assert.deepEqual(route('#docker/updating'), { view: 'chapter', book: 'docker', anchor: 'updating' });
    assert.deepEqual(route('#search/management%20vrf'), { view: 'search', value: 'management vrf' });
    assert.deepEqual(route('#for/%2Flldp.html'), { view: 'for', value: '/lldp.html' });
    assert.deepEqual(route('#from/%2Fmonitor-results%2Fevpn-mh-analysis.html%3Fview%3Dmlag'),
        { view: 'from', value: '/monitor-results/evpn-mh-analysis.html?view=mlag' });
    // What cannot be decoded is taken as it was typed.
    assert.deepEqual(route('#search/100%'), { view: 'search', value: '100%' });
});

// Every link and picture of a document, wherever it stands.
function linksOf(markdown) {
    const found = [];
    (function walk(tokens) {
        for (const token of tokens || []) {
            if (token.type === 'link' || token.type === 'image') found.push(token);
            walk(token.tokens);
            walk(token.items);
            for (const cell of token.header || []) walk(cell.tokens);
            for (const row of token.rows || []) for (const cell of row) walk(cell.tokens);
        }
    })(marked.lexer(markdown));
    return found;
}

test('every link of the two documents leads somewhere in the guide', () => {
    let inside = 0;
    for (const book of books) {
        for (const token of linksOf(file(book.file))) {
            if (token.type === 'image') {
                const source = E.imageSource(token.href);
                assert.ok(source, `${book.file}: picture ${token.href} is not one NFA carries`);
                assert.ok(fs.existsSync(new URL('../html' + source, import.meta.url)), source);
                continue;
            }
            const target = E.linkTarget(token.href, book.key);
            if (target.kind === 'guide') {
                inside++;
                const hit = at(target.hash);
                assert.ok(hit && hit.found, `${book.file}: [${token.text}](${token.href}) names no heading`);
            } else if (target.kind === 'none') {
                // A file of the source tree that is no part of the guide is
                // shown as text. Name it here when a document gets another.
                assert.ok(['LICENSE'].includes(token.href), `${book.file}: (${token.href}) leads nowhere`);
            } else {
                assert.match(target.href, /^(https?:\/\/|mailto:)/);
            }
        }
    }
    assert.ok(inside > 60, inside);
});

test('a link of a document is followed inside the guide', () => {
    const target = (href, book) => JSON.parse(JSON.stringify(E.linkTarget(href, book)));
    assert.deepEqual(target('#02d-tracepath', 'readme'), { kind: 'guide', hash: '#readme/02d-tracepath' });
    assert.deepEqual(target('#updating', 'docker'), { kind: 'guide', hash: '#docker/updating' });
    assert.deepEqual(target('DOCKER.md#management-vrf', 'readme'), { kind: 'guide', hash: '#docker/management-vrf' });
    assert.deepEqual(target('README.md', 'docker'), { kind: 'guide', hash: '#readme' });
    assert.deepEqual(target('CHANGELOG.md#lldpq-431-upgrade-notes', 'readme'), { kind: 'guide', hash: '#changelog/lldpq-431-upgrade-notes' });
    assert.deepEqual(target('https://example.com/a', 'readme'), { kind: 'external', href: 'https://example.com/a' });
    for (const href of ['javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'data:text/html,x', '/setup-api.sh?action=x',
        'LICENSE', '//example.com/x', 'vbscript:x', '']) {
        assert.deepEqual(target(href, 'readme'), { kind: 'none' }, href);
    }
    assert.equal(E.imageSource('html/png/nfa-banner.png'), '/png/nfa-banner.png');
    for (const src of ['https://example.com/x.png', '/png/x.png', 'html/png/../../etc/x.png', 'html/x.png', 'data:image/png;base64,AAAA']) {
        assert.equal(E.imageSource(src), null, src);
    }
});

test('raw HTML in a document is shown as the text it is', () => {
    const book = E.buildBook({ key: 'readme', file: 'README.md', title: 'NFA' }, [
        '# Title', '',
        'intro <script>alert(1)</script> <img src=x onerror=alert(2)> [a](javascript:alert(3)) [b](/setup-api.sh?x)',
        '![far](https://example.com/x.png) ![near](html/png/nfa-banner.png)', '',
        '## Next `<b>`', '',
        '<div onclick="x()">block</div>', '',
        '### Deeper <i>one</i>', '',
        '```bash', 'echo "<script>"', '```', '',
    ].join('\n'));
    const html = Array.from(book.chapters, item => E.renderChapter(book, item)).join('\n');
    assert.doesNotMatch(html, /<script|<div onclick|<i>|<b>|<img src=x|<a href=|javascript:|setup-api/i);
    assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
    assert.match(html, /&lt;div onclick=&quot;x\(\)&quot;&gt;block&lt;\/div&gt;/);
    assert.deepEqual(Array.from(html.matchAll(/<img [^>]*>/g), found => found[0]), ['<img src="/png/nfa-banner.png" alt="near">']);
    assert.match(html, /<h3 id="readme\/deeper-one">/);
    assert.match(html, /<code class="language-bash">echo &quot;&lt;script&gt;&quot;\n<\/code>/);
    // A heading is named by what a reader sees of it.
    assert.equal(book.chapters[1].name, 'Next <b>');
    assert.equal(book.chapters[1].id, 'next-b');
});

test('a chapter is drawn with the anchors of its book and a way to copy code', () => {
    const html = E.renderChapter(docker, at('#docker/three-examples').chapter);
    assert.match(html, /<h3 id="docker\/three-examples">Three examples<a class="anchor" href="#docker\/three-examples"/);
    assert.match(html, /<h4 id="docker\/management-vrf">/);
    assert.match(html, /<div class="table-wrap"><table>/);
    assert.match(html, /<div class="code"><button class="copy" type="button">Copy<\/button><pre><code class="language-bash">/);
    // Links of the document: inside the guide, to the other document, outside.
    assert.match(html, /<a href="#docker\/first-time-setup">First-time setup<\/a>/);
    assert.match(html, /<a href="#readme\/[^"]+">/);
    assert.match(html, /<a class="ext" href="https:\/\/[^"]+" target="_blank" rel="noopener noreferrer">/);
    // The chapter's own "## " heading is the title of the page, not part of it.
    assert.doesNotMatch(html, /<h[12][ >]/);
});

// The text runs of a chapter as a reader's browser has them: a phrase is
// marked only where it stands in one run. Code that is coloured is cut into
// many runs, so it does not count.
function runs(book, item) {
    return E.renderChapter(book, item)
        .replace(/<code class="language-[^"]*">[\s\S]*?<\/code>/g, '')
        .split(/<[^>]*>/)
        .map(piece => piece.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").toLowerCase());
}

function checkTarget(name, target) {
    const to = typeof target === 'string' ? target : target.to;
    const route = E.parseRoute('#' + to);
    if (route.view === 'search') {
        assert.equal(typeof target, 'string', name);
        assert.ok(E.search(books, route.value, 40).total > 0, `${name}: the guide says nothing about "${route.value}"`);
        return;
    }
    assert.equal(route.view, 'chapter', name);
    assert.ok(books.some(book => book.key === route.book), `${name}: ${to} names no document`);
    const hit = E.locate(books, route);
    assert.ok(hit && hit.found, `${name}: ${to} names no heading`);
    // The anchor as GitHub writes it, not one that is only close to it.
    assert.ok(!route.anchor || hit.book.anchors.has(route.anchor), `${name}: ${to} is not the exact anchor`);
    if (typeof target !== 'string') {
        assert.deepEqual(Object.keys(target).sort(), ['find', 'to'], name);
        const phrase = target.find.toLowerCase();
        assert.ok(runs(hit.book, hit.chapter).some(run => run.includes(phrase)),
            `${name}: "${target.find}" is not in ${to} as one run of text`);
    }
}

test('every card of the start page leads to a heading', () => {
    const titles = [];
    assert.ok(map.start.length >= 4);
    for (const group of map.start) {
        assert.ok(group.group && group.cards.length, JSON.stringify(group).slice(0, 60));
        for (const card of group.cards) {
            assert.deepEqual(Object.keys(card).sort(), ['text', 'title', 'to']);
            assert.ok(card.title.trim() && card.text.trim(), card.to);
            titles.push(card.title);
            checkTarget(card.title, card.to);
        }
    }
    assert.equal(new Set(titles).size, titles.length);
    // Both ways of running NFA are among the first things a reader is shown.
    const first = Array.from(map.start[0].cards, card => card.to);
    assert.ok(first.includes('readme/00-quick-start'));
    assert.ok(first.some(to => to.startsWith('docker/')));
});

test('every page of the menu has its part of the guide', () => {
    const index = file('html/index.html');
    const menu = Array.from(index.matchAll(/<a href="([^"]+)"[^>]*target="content-iframe"/g), found => found[1])
        .filter(href => href !== 'guide.html')
        .map(href => (href.startsWith('/') ? href : '/' + href));
    assert.ok(menu.length >= 40, menu.length);
    for (const href of menu) assert.ok(Object.hasOwn(map.pages, href), `${href} has no entry in html/guide/map.json`);
    for (const [path, target] of Object.entries(map.pages)) {
        assert.match(path, /^\/[A-Za-z0-9_./-]+\.html(\?[a-z]+=[a-z]+)?$/);
        assert.ok(fs.existsSync(new URL('../html' + path.replace(/\?.*$/, ''), import.meta.url)) || path.startsWith('/monitor-results/'), path);
        checkTarget(path, target);
    }
    // A page that is opened with a question keeps its own part.
    assert.notDeepEqual(map.pages['/monitor-results/evpn-mh-analysis.html?view=mlag'], map.pages['/monitor-results/evpn-mh-analysis.html']);
});

test('Wiring opens Matrix after Results and its help goes to the matrix section', () => {
    const index = file('html/index.html');
    const wiring = index.split('<div class="group-title">WIRING</div>')[1].split('</div>')[0];
    const entries = Array.from(wiring.matchAll(/<a href="([^"]+)"[^>]*>[\s\S]*?<\/a>/g));
    assert.deepEqual(entries.slice(0, 3).map(match => match[1]), ['lldp.html', 'matrix.html', 'bmc.html']);
    assert.match(entries[1][0], /target="content-iframe"/);
    assert.match(entries[1][0], /class="menu-item"/);
    assert.match(entries[1][0], /class="menu-text">Matrix<\/span>/);
    assert.match(index, /const LIFECYCLE_SCOPED_REPORTS = new Set\(\[[^\]]*'\/matrix\.html'/);
    assert.deepEqual(map.pages['/matrix.html'], { to: map.pages['/lldp.html'], find: 'Cabling Matrix' });
});

test('the search finds the heading that says it first', () => {
    const first = query => E.search(books, query, 40).blocks[0];
    assert.equal(first('tracepath').chapter, chapter(readme, '02d'));
    assert.equal(first('tracepath').top, true);
    assert.equal(first('management vrf').anchor, 'management-vrf');
    assert.equal(first('Default Credentials').anchor, 'default-credentials');
    assert.equal(first('updating').book, 'docker');
    // Every word has to be there, in one section.
    assert.equal(E.search(books, 'tracepath zzzqqq', 40).total, 0);
    assert.equal(E.search(books, 'zzzqqq', 40).total, 0);
    assert.equal(E.search(books, 'a', 40).total, 0);
    assert.equal(E.search(books, '   ', 40).total, 0);
    // A word that is in many places: all are counted, the first few shown.
    const many = E.search(books, 'lldp', 10);
    assert.ok(many.total > 10);
    assert.equal(many.blocks.length, 10);
    // What is shown of a place has the word in it.
    const block = first('route-table metrics');
    assert.match(E.snippet(block.text, E.words('route-table metrics')).toLowerCase(), /route-table metrics/);
    assert.ok(E.snippet(block.text, E.words('route-table metrics')).length < 260);
});

test('a word that is looked for is marked as it is written', () => {
    const pattern = E.wordPattern(['a.b', 'c+']);
    assert.equal('xa.bx axb c+'.replace(pattern, '[$1]'), 'x[a.b]x axb [c+]');
    assert.equal(E.wordPattern([]), null);
    assert.deepEqual(Array.from(E.words('  Management   VRF ')), ['management', 'vrf']);
});
