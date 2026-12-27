// BGP page: the Uptime column sorts by the age of a session, whatever format
// FRR prints it in. After a year FRR writes "01y00w0d". The sort did not read
// years, so the oldest sessions stood among those that had just come up,
// which is where one looks for a session that was reset. Minutes behind days
// and hours, and seconds, were not read either.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('bgp_analyzer.py', import.meta.url), 'utf8');
const start = source.indexOf('function compareBGPUptime(');
const compare = vm.runInNewContext('(' + source.slice(start, source.indexOf('function compareBGPState(', start))
    .trim().replaceAll('\\\\', '\\') + ')');

test('sessions sort from the youngest to the oldest', () => {
    const byAge = ['00:00:07', '00:00:41', '00:30:45', '23:59:59', '1d00h00m', '3d02h05m', '3d02h41m',
        '01w0d00h', '02w2d20h', '51w6d23h', '01y00w0d', '01y02w3d', '02y00w1d'];
    const mixed = [...byAge].sort((a, b) => a.localeCompare(b)).reverse();
    assert.deepEqual(mixed.sort(compare), byAge);
    for (let i = 1; i < byAge.length; i++) assert.ok(compare(byAge[i - 1], byAge[i]) < 0, `${byAge[i - 1]} < ${byAge[i]}`);
});

test('a session that never came up stays behind all others', () => {
    assert.deepEqual(['never', '01y00w0d', '00:00:07'].sort(compare), ['00:00:07', '01y00w0d', 'never']);
});
