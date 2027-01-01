// An analysis page waits for the run it asked for. Two clicks for the same
// analysis replace each other while they wait, so the run of the later one
// answers both pages; an earlier run answers neither.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SOURCE = fs.readFileSync(path.join(ROOT, 'html/css/analysis-guard.js'), 'utf8');

const EARLIER = '1796540000123456788.4242.111.7246.1';
const OWN = '1796540000123456789.4242.111.7246.1';
const LATER = '1796540000123456790.77.9.7246.1';

function page(files) {
    const missing = { ok: false, status: 404, text: async () => '', headers: { get: () => null } };
    const context = {
        window: {}, localStorage: { getItem: () => null, setItem() {} }, console,
        document: {
            getElementById: () => null, createElement: () => ({}), querySelector: () => null,
            querySelectorAll: () => [], head: { appendChild() {} }, body: { setAttribute() {} },
        },
        setTimeout: callback => setImmediate(callback),
        fetch: async url => {
            const name = url.split('?')[0].replace('/monitor-results/', '');
            const body = files[name] && files[name].shift();
            if (!body) return missing;
            return {
                ok: true, status: 200, headers: { get: () => null },
                text: async () => body, json: async () => JSON.parse(body),
            };
        },
    };
    context.window.location = { pathname: '/start.html' };
    vm.runInNewContext(SOURCE, context);
    return context.window.waitForNfaAnalysisCompletion;
}

const marker = (status, id, reason = '') =>
    `status=${status}\nscope=bgp\npipeline_id=${id}\nreason=${reason}\n`;
const scoped = states => page({ '.analysis-state/bgp.status': states })(
    null, { scope: 'bgp', pipelineId: OWN, timeoutMs: 300 });

test('the run of a later click for the same analysis answers this page', async () => {
    const done = await scoped([marker('current', EARLIER), marker('collecting', LATER), marker('current', LATER)]);
    assert.equal(done.pipeline_id, LATER);
    assert.equal((await scoped([marker('current', OWN)])).pipeline_id, OWN);
    await assert.rejects(scoped([marker('stale', LATER, 'no switch answered')]), /no switch answered/);
});

test('an earlier run and one of the schedule answer nobody', async () => {
    const others = Array.from({ length: 5000 }, (_, i) =>
        marker(i % 2 ? 'current' : 'stale', i % 3 ? EARLIER : '20261224T100000Z-4242'));
    await assert.rejects(scoped(others), /did not complete before the timeout/);
});

test('a full run is matched in the same way', async () => {
    const full = id => id.replace(/1$/, '0');
    const manifest = id => JSON.stringify({ status: 'current', pipeline_complete: true, pipeline_id: id });
    const wait = states => page({ '.nfa-current.json': states })(
        null, { pipelineId: full(OWN), timeoutMs: 300 });
    assert.equal((await wait([manifest(full(EARLIER)), manifest(full(LATER))])).pipeline_id, full(LATER));
    await assert.rejects(wait([manifest(full(EARLIER))]), /did not complete before the timeout/);
});

test('a card that filters the table is reached by keyboard, one that only shows a number is not', () => {
    const element = (names, cursor) => ({ attributes: {}, pressed: 0, cursor, matches: selector => names.some(name => selector.includes(name)),
        hasAttribute(name) { return name in this.attributes; }, setAttribute(name, value) { this.attributes[name] = value; },
        addEventListener(name, run) { this[name] = run; }, click() { this.pressed++; } });
    const all = [element(['.sortable'], 'default'), element([], 'pointer'), element([], 'default'), element(['[onclick]'], 'default')];
    const from = SOURCE.indexOf('    function enableKeyboardActivation('), to = SOURCE.indexOf("    document.querySelectorAll('.sortable').forEach(", from);
    vm.runInNewContext(SOURCE.slice(from, to), { document: { querySelectorAll: () => all }, getComputedStyle: one => ({ cursor: one.cursor }) });
    assert.deepEqual(all.map(one => one.attributes.tabindex), ['0', '0', undefined, '0']);
    for (const key of ['Enter', ' ', 'Tab']) all[1].keydown({ key, preventDefault() {} });
    assert.equal(all[1].pressed, 2);
});
