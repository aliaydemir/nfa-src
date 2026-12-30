// The Event Timeline reads its events again while it is open. When it got no
// answer (an ended session, a server that is being updated) it dropped every
// event and said that no event had been recorded yet.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/timeline.html', import.meta.url), 'utf8');
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
    .find(text => text.includes('async function loadEvents'));

function element() {
    return {
        style: {}, innerHTML: '', textContent: '', tBodies: [{ rows: [] }], tHead: { rows: [{ cells: [] }] },
        classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
        addEventListener() {}, setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
        querySelectorAll() { return []; }, querySelector() { return element(); }, closest() { return null; },
    };
}

async function open(answer) {
    const elements = {}, one = key => (elements[key] ??= element());
    const seen = { checks: 0, answer };
    const context = vm.createContext({
        document: { getElementById: one, querySelector: one, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible',
            documentElement: { dataset: {} }, dispatchEvent() {} }, CustomEvent: class {},
        window: { addEventListener() {}, NFAAnalysisScope: { selection: async () => ({ scope: null, names: null }) } }, console, setInterval() {}, NFAAuth: { check() { seen.checks++; } }, fetch: async url => seen.answer(url),
    });
    vm.runInContext(script, context);
    await new Promise(resolve => setTimeout(resolve, 20));   // the page reads once by itself
    return Object.assign(seen, {
        again: async next => { seen.answer = next; await context.loadEvents(); },
        events: () => vm.runInContext('allEvents.length', context),
        banner: () => (one('freshnessBanner').style.display === 'none' ? '' : one('freshnessBanner').innerHTML),
    });
}

const now = Math.floor(Date.now() / 1000);
const EVENTS = 2 * page.match(/^  \{ domain: /gm).length;   // two of each kind
const events = url => ({ ok: true, status: 200, json: async () => (url.includes('/events/')
    ? { events: [{ ts: now - 60, device: 'leaf-01', kind: 'link-flap' }, { ts: now - 90, device: 'leaf-02', kind: 'link-flap' }] }
    : { completed_at: new Date().toISOString() }) });
const refused = status => () => ({ ok: false, status, json: async () => { throw new SyntaxError('no JSON'); } });

test('events that were read stay when the server gives no answer', async () => {
    const timeline = await open(events);
    assert.equal(timeline.events(), EVENTS);
    assert.equal(timeline.banner(), '');
    for (const nothing of [refused(502), () => { throw new TypeError('Failed to fetch'); }]) {
        await timeline.again(nothing);
        assert.equal(timeline.events(), EVENTS);
        assert.match(timeline.banner(), /could not be read \((HTTP 502|Failed to fetch)\), what is shown here was read before/);
    }
    await timeline.again(events);
    assert.equal(timeline.events(), EVENTS);
    assert.equal(timeline.banner(), '');
    assert.equal(timeline.checks, 0);
});

test('an ended session leads to the login page', async () => {
    const timeline = await open(events);
    await timeline.again(refused(401));
    assert.equal(timeline.checks, 1);
    assert.equal(timeline.events(), EVENTS);
});

test('only an answer that there is none says so', async () => {
    const timeline = await open(refused(404));
    assert.match(timeline.banner(), /No event sidecars found yet/);
    const unread = await open(refused(500));
    assert.match(unread.banner(), /could not be read \(HTTP 500\)\. This page tries again/);
});
