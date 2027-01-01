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
        vm.runInContext(between('function formatFileLabel(', 'function listFiles()') + between('function handleCompareSelection()', '// A row names its port')
            + 'function displayDiff(oldText, newText) { record(oldText, newText); }', context);
        context.handleCompareSelection();
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(shown, [files[older], files[newer]]);
        assert.equal(elements.diffTitle.textContent, '2026-12-02 08:00 vs 2026-12-01 08:00');
    }
});

// A row names no switch, and the head of the table is the same for all of them: a cable of leaf-04
// that was broken since stood under the heading of the border above it.
test('a changed row stands under the heading of its own switch', () => {
    const page_ = vm.createContext({ document: {
        createDocumentFragment: () => ({ rows: [], appendChild(node) { if (node.textContent !== undefined) this.rows.push([node.className, node.textContent]); } }),
        createElement: () => ({}), getElementById: () => ({ appendChild(fragment) { page_.shown = fragment.rows; } }) } });
    vm.runInContext(between('function sectionsOf(', 'function displayLLDPResults('), page_);
    const head = ['-----', 'Port Status Exp-Nbr', '-----'];
    const report = switches => ['Created on today', '', ...Object.entries(switches).flatMap(([name, rows]) => ['=== ' + name + ' ===', '', ...head, ...rows, ''])].join('\n');
    const old = report({ 'border-01': ['swp10 Fail fw-01'], 'leaf-02': ['swp1 Fail srv-1'], 'leaf-09': ['swp7 Fail srv-7', 'swp1 Fail srv-1'] });
    const now = report({ 'border-01': ['swp10 Fail fw-01'], 'leaf-04': ['swp3 Fail spine-2', 'swp4 Fail spine-1'], 'leaf-09': ['swp1 Fail srv-1'] });
    page_.displayDiff(old, now);
    const under = {};
    let heading = '';
    for (const [color, text] of page_.shown) {
        if (text.slice(2).startsWith('=== ')) heading = text;
        else if (/swp/.test(text)) (under[heading] ||= []).push(color + ' ' + text);
    }
    assert.deepEqual(under, {
        '  === border-01 ===': ['dim   swp10 Fail fw-01'],
        '- === leaf-02 ===': ['tomato - swp1 Fail srv-1'],
        '+ === leaf-04 ===': ['green + swp3 Fail spine-2', 'green + swp4 Fail spine-1'],
        '  === leaf-09 ===': ['tomato - swp7 Fail srv-7', 'dim   swp1 Fail srv-1'],
    });
    // Nothing is left out or told twice
    const lines = sign => page_.shown.filter(([, text]) => text[0] !== sign).map(([, text]) => text.slice(2)).sort();
    assert.deepEqual([lines('+'), lines('-')], [old.split('\n').sort(), now.split('\n').sort()]);
});
