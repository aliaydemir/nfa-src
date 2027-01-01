// The page copies each switch of the answer, and drew its table from the copy. "sudo asks for a
// password" was in the answer since 0.1.84 and in the table as well, but not in the copy: nobody
// ever saw it, and the tests of both ends were right.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/assets.html', import.meta.url), 'utf8');
const slice = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));

test('what the table reads of a switch is what the page keeps of the answer', () => {
    const context = vm.createContext({});
    vm.runInContext(slice('    function assetText(', '    async function fetchAndDisplayAssetResults(') +
        slice('    function assetEpoch(', '    // Last Seen in the viewer'), context);
    const copy = row => context.normalizeAssetReport({ success: true, rows: [row] }).rows[0];
    const table = slice('    function generateAssetTable(', '        // Update summary cards');
    const read = [...new Set([...table.matchAll(/\basset\.(\w+)/g)].map(match => match[1]))];
    assert.ok(read.length > 10);
    assert.deepEqual(read.filter(key => !(key in copy({}))), []);
    const notes = row => { const { sudo_password_required, neighbors_see_it } = copy(row); return [sudo_password_required, neighbors_see_it]; };
    assert.deepEqual([notes({}), notes({ sudo_password_required: true, neighbors_see_it: true }), notes({ neighbors_see_it: 'yes' })],
        [[false, false], [true, true], [false, false]]);
});
