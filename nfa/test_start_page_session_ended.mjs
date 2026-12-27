// A start page that is left open leads to the login page when its session has
// ended. It showed the last numbers for two minutes and then N/A beside the time
// of the last report, never said why, and went on asking every five seconds.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/start.html', import.meta.url), 'utf8');
const start = page.indexOf('async function readDashboardMarkerState()');
const reader = page.slice(start, page.indexOf('async function readDashboardPipelineState()', start));

async function read(answer) {
    let checks = 0;
    const context = vm.createContext({
        noCacheUrl: url => url, parsePipelineMarker: text => ({ status: text }),
        NFAAuth: { check() { checks++; } },
        fetch: async () => { if (!answer) throw new TypeError('no network'); return { ok: answer.status === 200, text: async () => answer.text, ...answer }; },
    });
    vm.runInContext(reader, context);
    return { ...await context.readDashboardMarkerState(), checks };
}

test('an ended session is checked, which leads to the login page', async () => {
    const { reliable, checks } = await read({ status: 401 });
    assert.equal(checks, 1);
    assert.equal(reliable, false);
});

test('nothing else asks for the session', async () => {
    for (const answer of [{ status: 404 }, { status: 200, text: 'collecting' }, { status: 500 }, { status: 502 }, null]) {
        assert.equal((await read(answer)).checks, 0, JSON.stringify(answer));
    }
});
