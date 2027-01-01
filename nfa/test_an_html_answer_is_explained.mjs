// The web server answers in HTML when NFA does not: a long work that it did not wait for, an update, a large file, an ended
// session. Every page showed "Unexpected token '<', "<html>"... is not valid JSON" then.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

class Answer extends Response {}        // not the one that the other tests use
const shared = readFileSync(new URL('../html/css/auth.js', import.meta.url), 'utf8');
const start = shared.indexOf('// An HTML page where JSON was asked for');
vm.runInNewContext(shared.slice(start, shared.indexOf('const NFAAuth = {')), { Response: Answer });
const ask = (body, status, type) => new Answer(body, { status, headers: { 'Content-Type': type } }).json().then(data => data, error => `${error.message}`);

test('a page of the web server in place of JSON is explained', async () => {
    const page = '<html>\r\n<head><title>504 Gateway Time-out</title></head>';
    for (const [status, words] of [[401, /session has ended/], [413, /larger than/], [502, /does not answer \(HTTP 502\)/], [503, /HTTP 503/],
        [504, /may still go on/], [200, /\(HTTP 200\)/], [500, /\(HTTP 500\)/]]) assert.match(await ask(page, status, 'text/html'), words);
});

test('an answer of NFA stays as it is, and so does a broken one', async () => {
    assert.deepEqual(await ask('{"success": false, "error": "no"}', 403, 'application/json'), { success: false, error: 'no' });
    assert.deepEqual(await ask('{"success": true}', 200, 'text/html'), { success: true });
    assert.match(await ask('{"success": tr', 200, 'application/json'), /JSON/);
});

test('an answer that somebody has broken off stays one', async () => {
    const stop = new AbortController(), body = new ReadableStream({ start(out) { stop.signal.addEventListener('abort', () => out.error(stop.signal.reason)); } });
    const waits = new Answer(body, { status: 504, headers: { 'Content-Type': 'text/html' } }).json();
    stop.abort();
    await assert.rejects(waits, { name: 'AbortError' });
});
