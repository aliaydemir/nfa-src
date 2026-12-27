// "Last Updated" is the time of the data, not the time a page was opened. The
// archive showed the clock of the browser, with an empty archive as well, and
// the BMC page the time of its own request as long as nothing was collected.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../html/' + path, import.meta.url), 'utf8');

async function archive(names) {
    const page = read('archive.html');
    const elements = {};
    const one = id => (elements[id] ??= { textContent: '', appendChild() {} });
    const context = vm.createContext({
        document: { getElementById: one, createElement: () => ({ cloneNode() { return {}; } }) },
        // What nginx lists for the folder, not in the order of the times.
        fetch: async () => ({ ok: true, text: async () => names.map(name => `<a href="${name}">${name}</a>`).join('\n') }),
        DOMParser: class {
            parseFromString(html) {
                return { querySelectorAll: () => Array.from(html.matchAll(/href="([^"]+)"/g), m => ({ href: 'http://nfa/hstr/' + m[1] })) };
            }
        },
        location: { hash: '' }, console, showEmptyState() {}, showError(message) { throw new Error(message); },
    });
    vm.runInContext(page.slice(page.indexOf('function formatFileLabel('), page.indexOf('function handleFileSelection()')), context);
    context.listFiles();
    await new Promise(resolve => setImmediate(resolve));
    return one('last-updated').textContent;
}

test('the archive shows the time of its newest result', async () => {
    assert.equal(await archive(['../', 'Problems-2026-12-01--09-10.ini', 'Problems-2026-12-03--16-20.ini', 'Problems-2026-12-02--23-50.ini']),
        '2026-12-03 16:20 (server time)');
});

test('an empty archive has no time', async () => {
    assert.equal(await archive(['../']), 'N/A');
});

test('the BMC page shows the time of the observations only', () => {
    assert.match(read('css/bmc-results.js'), /'Last Updated: ' \+ timestamp\(data\.observed_at\);/);
    const source = read('css/bmc.js');
    const timestamp = vm.runInNewContext('(' + source.slice(source.indexOf('function timestamp(value) {'),
        source.indexOf('let editor = null;')).trim() + ')');
    assert.equal(timestamp(null), 'Never');
});
