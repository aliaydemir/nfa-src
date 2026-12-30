// Archive, "compare with": the second list always counted as the older one. Whoever chose
// the older day first saw the cables that had been repaired as green, new problems.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/archive.html', import.meta.url), 'utf8');
const between = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));

test('green is new and red is gone, whichever day was chosen first', async () => {
    const files = { 'Problems-2026-12-01--08-00.ini': 'both\nrepaired since', 'Problems-2026-12-02--08-00.ini': 'both\nbroken since' };
    const [older, newer] = Object.keys(files);
    for (const [first, second] of [[older, newer], [newer, older]]) {
        const elements = { compareDropdown: { value: second }, diffTitle: {}, diffContainer: { classList: { add() {}, remove() {} } } };
        let shown;
        const context = vm.createContext({ document: { getElementById: id => elements[id] }, compareToken: 0, currentFileName: first, currentFileText: files[first],
            fetch: async url => ({ ok: true, text: async () => files[url.split('/').pop()] }), showError: text => { throw new Error(text); }, record: (...pair) => { shown = pair; } });
        vm.runInContext(between('function formatFileLabel(', 'function listFiles()') + between('function handleCompareSelection()', 'function displayDiff(')
            + 'function displayDiff(oldText, newText) { record(oldText, newText); }', context);
        context.handleCompareSelection();
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(shown, [files[older], files[newer]]);
        assert.equal(elements.diffTitle.textContent, '2026-12-02 08:00 vs 2026-12-01 08:00');
    }
});
