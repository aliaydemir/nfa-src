// A report without rows says why in one line inside its table ("No optical
// modules with diagnostics were found ..."). The sort of the optical and the
// BGP report left that line out of the rows it moves, emptied the table and
// put back only the others: one click on a column header and the page was
// blank, with nothing left to say that this is not an error. Here the real
// analyzers build both pages without any data, and each page's own sort runs
// on the line they rendered.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import vm from 'node:vm';

const built = spawnSync('python3', ['-c', `
import contextlib, io, json, os, sys, tempfile
sys.path.insert(0, ${JSON.stringify(new URL('.', import.meta.url).pathname)})
for name in ('NFA_ASSETS_FILE', 'NFA_DEVICES_FILE', 'NFA_COLLECTION_STATUS_FILE',
             'NFA_PIPELINE_ID', 'MONITOR_DATA_MAX_AGE_MINUTES'):
    os.environ.pop(name, None)
pages = {}
with contextlib.redirect_stdout(io.StringIO()), tempfile.TemporaryDirectory() as tmp:
    from bgp_analyzer import BGPAnalyzer
    from optical_analyzer import OpticalAnalyzer
    target = os.path.join(tmp, 'optical-analysis.html')
    OpticalAnalyzer(os.path.join(tmp, 'optical'), load_history=False).export_optical_data_for_web(target)
    pages['optical'] = open(target, encoding='utf-8').read()
    target = os.path.join(tmp, 'bgp-analysis.html')
    BGPAnalyzer(os.path.join(tmp, 'bgp')).export_bgp_data_for_web(target)
    pages['bgp'] = open(target, encoding='utf-8').read()
print(json.dumps(pages))
`], { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
assert.equal(built.status, 0, built.stderr);
const pages = JSON.parse(built.stdout);

const REPORTS = {
    optical: { table: 'optical-table', sort: 'sortOpticalTable' },
    bgp: { table: 'bgp-table', sort: 'sortBGPTable' },
};

for (const [kind, { table: tableId, sort }] of Object.entries(REPORTS)) {
    test(`${kind}: sorting a table without rows keeps the line that says why`, () => {
        const html = pages[kind];
        const table = html.slice(html.indexOf(`id="${tableId}"`));
        const rows = table.slice(0, table.indexOf('</table>')).match(/<tr class="empty-row"><td[^>]*>[^<]+<\/td><\/tr>/g);
        assert.equal(rows?.length, 1, 'the page renders one line and no data rows');
        const line = {
            textContent: rows[0].replace(/<[^>]*>/g, ''),
            classList: { contains: name => name === 'empty-row' },
        };
        const tbody = {
            rows: [line],
            querySelectorAll: () => [],
            appendChild(node) {
                for (const row of node.items || [node]) this.rows = [...this.rows.filter(r => r !== row), row];
            },
            set innerHTML(value) { assert.equal(value, ''); this.rows = []; },
        };
        const context = vm.createContext({
            document: {
                getElementById: id => (id === tableId ? { querySelector: () => tbody } : null),
                querySelectorAll: () => [],
                createDocumentFragment: () => ({ items: [], appendChild(row) { this.items.push(row); } }),
            },
        });
        const start = html.indexOf(`function ${sort}(`);
        const detail = html.match(/function (removeDetailRows|clearBgpDetailRows)\(\) \{[\s\S]*?\n        \}/)[0];
        vm.runInContext('let rowsAppendedSinceSort = false; const sortCollator = new Intl.Collator();\n' + detail
            + html.slice(start, html.indexOf('\n        function ', start + 1)), context);

        const headers = [...table.slice(0, table.indexOf('</thead>')).matchAll(/<th class="sortable"([^>]*)>/g)]
            .map(([, source], index) => ({ column: Number(source.match(/data-column="(\d+)"/)?.[1] ?? index), type: source.match(/data-type="([^"]+)"/)[1] }));
        assert.ok(headers.length >= 8);
        for (const { column, type } of headers) {
            for (const direction of ['asc', 'desc']) {
                vm.runInContext(`${sort}(${column}, ${JSON.stringify(direction)}, ${JSON.stringify(type)});`, context);
                assert.deepEqual(tbody.rows.map(row => row.textContent), [line.textContent], `column ${column} ${direction}`);
            }
        }
    });
}
