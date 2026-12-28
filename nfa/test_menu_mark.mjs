// The sidebar of index.html marks the page that is open in the frame.
//
// Only a click on an entry moved the mark: after a card of the start page, or
// after "back" of the browser, the menu showed another page than the frame.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../html/index.html', import.meta.url), 'utf8');
const source = html.match(/^ {8}function markOpenPage\(\) \{\n[\s\S]*?\n {8}\}\n/m)[0];
const base = 'http://nfa.example/';
const hrefs = [...html.matchAll(/<a href="([^"]+)"[^>]*target="content-iframe"[^>]*class="menu-item/g)].map(match => match[1]);

function marked(from, address) {
    const entries = hrefs.map(href => ({ href: new URL(href, base).href, on: href === from, classList: null }));
    for (const entry of entries) entry.classList = { toggle(name, on) { assert.equal(name, 'active'); entry.on = on; } };
    const frame = { contentWindow: { get location() { if (!address) throw new Error('another site'); return new URL(address, base); } } };
    vm.runInNewContext(source + 'markOpenPage();', { URL, document: { getElementById: () => frame, querySelectorAll: () => entries } });
    return entries.filter(entry => entry.on).map(entry => entry.href.slice(base.length - 1));
}

test('the menu has entries to mark', () => {
    assert.ok(hrefs.length > 30, String(hrefs.length));
    assert.match(html, /addEventListener\('load', markOpenPage\)/);
});

test('every entry is marked when its page is in the frame, and it alone', () => {
    for (const href of hrefs) assert.deepEqual(marked('start.html', href), [new URL(href, base).href.slice(base.length - 1)]);
});

test('a filter or a part of a page does not lose its entry', () => {
    assert.deepEqual(marked('start.html', '/monitor-results/bgp-analysis.html?state=down'), ['/monitor-results/bgp-analysis.html']);
    assert.deepEqual(marked('start.html', '/monitor-results/evpn-mh-analysis.html?view=mlag'), ['/monitor-results/evpn-mh-analysis.html?view=mlag']);
    assert.deepEqual(marked('start.html', '/monitor-results/evpn-mh-analysis.html'), ['/monitor-results/evpn-mh-analysis.html']);
    assert.deepEqual(marked('start.html', '/guide.html#from/%2Flldp.html'), ['/guide.html']);
});

test('a page without an entry leaves the mark where the reader came from', () => {
    assert.deepEqual(marked('assets.html', '/monitor-results/leaf-01.html'), ['/assets.html']);
    assert.deepEqual(marked('assets.html', null), ['/assets.html']);
});
