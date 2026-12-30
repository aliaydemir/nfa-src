// The four reports with one row a port (PFC/ECN, BER, link flap, optical)
// on a fabric of 50,000 ports, and the BGP report with a row for every
// neighbor and address family: they ask row-window.js for a window of rows,
// and their sort reads each row once.
//
// Before, every comparison read its two cells again from the page and built
// a collator of its own, and BER, flap and optical moved the rows back one
// at a time. The order a sort gives must not have changed by that: here the
// real analyzers build the pages from invented ports and neighbors, each page's own
// sort runs in node:vm on the rows it rendered, and the result is compared
// with a stable sort by the comparisons the pages had before.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const WINDOW_SCRIPT = '/css/row-window.js?v=20261205-rw-1';

const built = spawnSync('python3', ['-c', `
import contextlib, io, json, os, sys, tempfile
from unittest import mock
sys.path.insert(0, ${JSON.stringify(new URL('.', import.meta.url).pathname)})
for name in ('NFA_ASSETS_FILE', 'NFA_DEVICES_FILE', 'NFA_COLLECTION_STATUS_FILE',
             'NFA_PIPELINE_ID', 'MONITOR_DATA_MAX_AGE_MINUTES'):
    os.environ.pop(name, None)

HOSTS = ('leaf-b', 'leaf-a', 'spine-10', 'spine-2')
PORTS = ('swp10', 'swp2', 'swp1', 'swp3s1', 'swp3s0', 'eth0')
pages = {}
quiet = io.StringIO()
with contextlib.redirect_stdout(quiet), tempfile.TemporaryDirectory() as tmp:
    import process_pfc_ecn_data as pfc
    base = {key: 0 for key in ('ecn_marked_frames', 'tx_frames', 'tx_uc_buffer_discards',
                               'rx_pause_frames', 'tx_pause_frames')}
    records = []
    for h, host in enumerate(HOSTS):
        for p, port in enumerate(PORTS):
            current = dict(base)
            current['tx_frames'] = 1000 + 37 * p + h
            if (h + p) % 3 == 0:
                current['ecn_marked_frames'] = 5 * (p + 1)
            if (h * p) % 4 == 1:
                current['rx_pause_frames'] = 3 + h
            if p == 4:
                # A counter the switch did not report: a cell without a sort key.
                current['tx_pause_frames'] = None
            records.append(pfc.build_port_record(
                host, port, current, {'timestamp': 1000, 'counters': base}, 1600))
    pages['pfc'] = pfc.render_report(records, expected_hosts=len(HOSTS), current_hosts=len(HOSTS))

    # BER: /proc/net/dev of three collections, through the collector's own path.
    import process_ber_data
    from pathlib import Path
    HEADER = ("Inter-|   Receive                                                |  Transmit\\n"
              " face |bytes    packets errs drop fifo frame compressed multicast|"
              "bytes    packets errs drop fifo colls carrier compressed\\n")
    def capture(h, cycle):
        lines = ["    lo: 1000 10 0 0 0 0 0 0 1000 10 0 0 0 0 0 0"]
        for p, port in enumerate(PORTS):
            packets = cycle * (1000000 + 50000 * p + 7000 * h)
            errors = cycle * (0, 0, 2, 30, 0, 400)[p] * (h % 2)
            drops = cycle * (0, 5, 0, 0, 11, 0)[p] * (1 if h < 2 else 0)
            lines.append(f"{port:>6}: {packets * 1000} {packets} {errors} {drops} 0 0 0 0 "
                         f"{packets * 1000} {packets} {errors} {drops} 0 0 0 0")
        return HEADER + "\\n".join(lines) + "\\n"
    data = Path(tmp) / 'monitor-results' / 'ber-data'
    data.mkdir(parents=True)
    for cycle in (1, 2, 3):
        for h, host in enumerate(HOSTS):
            (data / f'{host}_interface_errors.txt').write_text(capture(h, cycle))
        assert process_ber_data.process_ber_data_files(str(data)), quiet.getvalue()
    pages['ber'] = (data.parent / 'ber-analysis.html').read_text(encoding='utf-8')

    from link_flap_analyzer import LinkFlapAnalyzer
    flap = LinkFlapAnalyzer(os.path.join(tmp, 'flap'))
    now = 1796460000
    with mock.patch('link_flap_analyzer.time.time', return_value=now - 600):
        for host in HOSTS:
            for port in PORTS:
                flap.update_carrier_transitions(f'{host}:{port}', 4)
    with mock.patch('link_flap_analyzer.time.time', return_value=now):
        for h, host in enumerate(HOSTS):
            for p, port in enumerate(PORTS):
                flap.update_carrier_transitions(f'{host}:{port}', 4 + (0, 2, 0, 14, 1, 0)[p] * (h % 2))
        target = os.path.join(tmp, 'link-flap-analysis.html')
        flap.export_flap_data_for_web(target)
    pages['flap'] = open(target, encoding='utf-8').read()

    from optical_analyzer import OpticalAnalyzer
    def module(temperature, bias):
        lines = ['Identifier : 0x19 (OSFP 8X Pluggable Transceiver)', 'Vendor name : NVIDIA',
                 'Vendor PN : MMS4X00-NM-T', 'Revision compliance : Rev. 5.1',
                 f'Module temperature : {temperature:.2f} degrees C / 100.00 degrees F',
                 'Module voltage : 3.2703 V']
        for lane in range(1, 5):
            lines += [f'Laser tx bias current (Channel {lane}) : {bias} mA',
                      f'Transmit avg optical power (Channel {lane}) : 1.6211 mW / 2.10 dBm',
                      f'Rcvr signal avg optical power (Channel {lane}) : 1.6300 mW / 2.12 dBm']
        for kind, value in (('high alarm', 500.0), ('low alarm', 100.0),
                            ('high warning', 480.0), ('low warning', 120.0)):
            lines.append(f'Laser bias current {kind} threshold : {value} mA')
        return '\\n'.join(lines) + '\\n'
    optical = OpticalAnalyzer(os.path.join(tmp, 'optical'), load_history=False)
    for h, host in enumerate(HOSTS):
        for p, port in enumerate(PORTS):
            optical.update_optical_stats(f'{host}:{port}', module(40.0 + 3 * p + h, 330.0 + 2 * p))
    target = os.path.join(tmp, 'optical-analysis.html')
    optical.export_optical_data_for_web(target)
    pages['optical'] = open(target, encoding='utf-8').read()

    from bgp_analyzer import BGPAnalyzer
    HEAD = ("\\nIPv4 Unicast Summary:\\nBGP router identifier 192.0.2.1, local AS number 65001 VRF default vrf-id 0\\n\\n"
            "Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd PfxSnt Desc\\n")
    UPTIMES = ('00:00:07', '3d02h41m', '02w2d20h', '01y00w0d', 'never', '00:30:45')
    def bgp_page(hosts, ports):
        bgp = BGPAnalyzer(tempfile.mkdtemp(dir=tmp))
        for h, host in enumerate(hosts):
            rows = [f"spine-{(p * 7 + h) % 12}({port}) 4 {65100 + p} {1000 + 37 * p + h} {900 + p} 9 {p % 2} 0 {UPTIMES[p % 6]} "
                    f"{'Active' if UPTIMES[p % 6] == 'never' else 10 * p + h} {5 + p} N/A" for p, port in enumerate(ports)]
            bgp.update_bgp_stats(host, HEAD + "\\n".join(rows) + "\\n")
        target = os.path.join(tmp, 'bgp-analysis.html')
        bgp.export_bgp_data_for_web(target)
        return open(target, encoding='utf-8').read()
    pages['bgp'] = bgp_page(HOSTS, PORTS)
    pages['bgpLarge'] = bgp_page([f'leaf-{h}' for h in range(21)], [f'swp{p}' for p in range(1, 101)])
print(json.dumps(pages))
`], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
assert.equal(built.status, 0, built.stderr);
const pages = JSON.parse(built.stdout);

const PAGES = {
    pfc: { rowClass: 'port-row', table: 'ports' },
    ber: { rowClass: 'ber-row', table: 'ber-table', sort: 'sortBERTable', deferred: 'ber-deferred-rows' },
    flap: { rowClass: 'flap-row', table: 'flap-table', sort: 'sortFlapTable', deferred: 'flap-deferred-rows' },
    optical: { rowClass: 'detail-parent', table: 'optical-table', sort: 'sortOpticalTable', deferred: 'optical-deferred-rows' },
    bgp: { rowClass: 'bgp-row', table: 'bgp-table', sort: 'sortBGPTable' },
};

const decode = text => text
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#x27;|&#39;/g, "'").replace(/&mdash;/g, '—').replace(/&nbsp;/g, ' ')
    .replace(/&#(\d+);/g, (_all, code) => String.fromCodePoint(Number(code)))
    .replace(/&amp;/g, '&');
const text = fragment => decode(fragment.replace(/<[^>]*>/g, ''));
const attributes = source => {
    const found = {};
    for (const [, name, value] of source.matchAll(/([\w-]+)="([^"]*)"/g)) found[name] = decode(value);
    return found;
};
const camel = name => name.replace(/^data-/, '').replace(/-(\w)/g, (_all, letter) => letter.toUpperCase());

// The data rows of a page as the page's script meets them: cells with their
// text, their data attributes and the first span inside them.
function renderedRows(html, rowClass) {
    const rows = [];
    const pattern = new RegExp(`<tr class="${rowClass}"([^>]*)>([\\s\\S]*?)</tr>`, 'g');
    for (const [, rowAttributes, inner] of html.matchAll(pattern)) {
        const cells = Array.from(inner.matchAll(/<td([^>]*)>([\s\S]*?)<\/td>/g), ([, cellAttributes, body]) => {
            const dataset = {};
            for (const [name, value] of Object.entries(attributes(cellAttributes))) {
                if (name.startsWith('data-')) dataset[camel(name)] = value;
            }
            const span = body.match(/<span[^>]*>([\s\S]*?)<\/span>/);
            return {
                textContent: text(body), dataset,
                querySelector: selector => (selector === 'span' && span ? { textContent: text(span[1]) } : null),
            };
        });
        const rowData = attributes(rowAttributes);
        rows.push({
            cells, name: rowData['data-port'] || rowData['data-port-key'] || `${cells[0].textContent.trim()}:${cells[1].textContent.trim()}`,
            classList: { contains: name => name === rowClass },
        });
    }
    return rows;
}

const headersOf = (html, tableId) => {
    const table = html.slice(html.indexOf(`id="${tableId}"`));
    const head = table.slice(0, table.indexOf('</thead>'));
    return Array.from(head.matchAll(/<th class="sortable"([^>]*)>/g), ([, source], index) => {
        const found = attributes(source);
        return { column: found['data-column'] === undefined ? index : Number(found['data-column']), type: found['data-type'] };
    });
};

// A stable sort by `compare`, in the direction asked for, as the old loop did.
const reference = (rows, compare, descending) => rows
    .map((item, index) => ({ item, index }))
    .sort((a, b) => (descending ? -compare(a.item, b.item) : compare(a.item, b.item)) || a.index - b.index)
    .map(entry => entry.item.name);

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

for (const [kind, { rowClass, table }] of Object.entries(PAGES)) {
    test(`${kind}: the table asks for a window of its data rows and loads the module once`, () => {
        const html = pages[kind];
        const tag = html.match(new RegExp(`<table[^>]*id="${table}"[^>]*>`))[0];
        assert.equal(attributes(tag)['data-row-window'], rowClass);
        // (The BER collector takes switch ports only, not eth0.)
        assert.ok(renderedRows(html, rowClass).length >= 20, 'the page renders the invented ports');
        assert.equal(html.split(`<script src="${WINDOW_SCRIPT}"></script>`).length - 1, 1);
        assert.equal(html.split('row-window.js').length - 1, 1);
        assert.ok(html.indexOf('/css/table-filter.js') < html.indexOf(WINDOW_SCRIPT));
        // The page itself knows nothing of the window: its filters and its
        // CSV export go on working on every row.
        assert.doesNotMatch(html.replace('tr.rw-hidden { display: none !important; }', ''), /rw-hidden|RowWindow/);
    });
}

test('the module the pages name is the one that is installed with them', () => {
    const source = fs.readFileSync(new URL('../html/css/row-window.js', import.meta.url), 'utf8');
    assert.match(source, /table\[data-row-window\]/);
});

test('bgp: the rows behind the window are rendered hidden, so that the page opens with the window only', () => {
    const module = fs.readFileSync(new URL('../html/css/row-window.js', import.meta.url), 'utf8');
    const window = Number(module.match(/var PAGE_ROWS = (\d+);/)[1]);
    const rows = Array.from(pages.bgpLarge.matchAll(/<tr class="(bgp-row[^"]*)"/g), match => match[1]);
    assert.equal(rows.length, 2100);
    assert.deepEqual(rows.map(name => name === 'bgp-row rw-hidden'), rows.map((_name, index) => index >= window));
    // The rule stands in the page: the module comes at its end.
    assert.ok(pages.bgpLarge.indexOf('tr.rw-hidden { display: none !important; }') < pages.bgpLarge.indexOf('<tbody id="bgp-data">'));
});

// The LLDP and the transceiver page build their rows from data, 500 at a time.
// Without a window the browser laid out the growing table again for each part.
const BUILT_IN_THE_PAGE = {
    lldp: ['id="lldp-table"', 'function buildConnectionRow(', 'function appendConnectionsChunk(', name => `row.classList.add('${name}');`],
    transceiver: ['data-filterable', 'const rowHtml = (m, i) => {', 'tbody.innerHTML = filtered.slice(', name => `<tr class="${name}" `],
};
for (const [page, [mark, from, to, given]] of Object.entries(BUILT_IN_THE_PAGE)) {
    test(`${page}: the page names the rows it builds for the window, and loads the module once`, () => {
        const html = fs.readFileSync(new URL(`../html/${page}.html`, import.meta.url), 'utf8');
        const tag = html.match(/<table[^>]*>/g).find(table => table.includes(mark));
        const rowClass = attributes(tag)['data-row-window'];
        assert.ok(rowClass && html.slice(html.indexOf(from), html.indexOf(to)).includes(given(rowClass)));
        // The details under a row are none of them.
        assert.match(html, /\.className = '(lldp-)?detail-row';/);
        assert.equal(html.split(`<script src="${WINDOW_SCRIPT}"></script>`).length - 1, 1);
        assert.ok(html.indexOf('<script src="/css/table-filter.js') < html.indexOf(WINDOW_SCRIPT));
    });
}

test('transceiver: the export of an Analysis Scope has the rows behind the window too', async () => {
    const source = fs.readFileSync(new URL('../html/lifecycle-scope.js', import.meta.url), 'utf8');
    const cut = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
    // A row says how it is hidden, if at all: rw-hidden is outside the window.
    const row = (name, hiddenBy) => ({
        name, hidden: false, classList: { contains: value => value === hiddenBy },
        shown: !hiddenBy || hiddenBy === 'detail-row',
    });
    const rows = [row('drawn'), row('details', 'detail-row'), row('behind the window', 'rw-hidden'), row('filtered', 'tf-hidden')];
    let csv;
    const context = vm.createContext({
        state: { scope: 'commissioning' }, analysis: null, setTimeout() {},
        scopedRows: () => rows,
        getComputedStyle: item => ({ display: item.shown ? 'table-row' : 'none' }),
        window: {
            RowWindow: { isWindowed: item => item.classList.contains('rw-hidden') },
            nfaTransceiverCSVHeaders: () => ['Device'], nfaTransceiverFields: item => [item.name],
        },
        nfaCSV: (text) => { csv = text; },
        URL: { createObjectURL: () => '', revokeObjectURL() {} },
        document: { createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } },
    });
    vm.runInContext(cut('function csvEscape(', 'function prepareScopedCSV('), context);
    vm.runInContext('downloadTransceiverScope({});', context);
    assert.equal(csv, '"Device"\n"drawn"\n"behind the window"\n');
});

// ---- BER, link flap, optical, BGP: the sort is a function of the page ------

function pageWithRows(kind) {
    const { rowClass, table: tableId, sort } = PAGES[kind];
    const html = pages[kind];
    const scripts = Array.from(
        html.matchAll(/<script(?![^>]*\bsrc=)(?![^>]*text\/html)[^>]*>([\s\S]*?)<\/script>/g),
        match => match[1]);
    assert.ok(scripts.some(script => script.includes('function ' + sort)));
    const stub = () => ({
        style: {}, textContent: '', value: '', dataset: {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        addEventListener() {}, appendChild() {}, querySelectorAll: () => [], querySelector: () => null,
        remove() {},
    });
    const tbody = {
        rows: renderedRows(html, rowClass),
        moves: 0,
        querySelectorAll(selector) { return selector === 'tr.' + rowClass ? [...this.rows] : []; },
        appendChild(node) {
            this.moves += 1;
            for (const row of node.items || [node]) {
                const at = this.rows.indexOf(row);
                if (at !== -1) this.rows.splice(at, 1);
                this.rows.push(row);
            }
        },
        set innerHTML(value) { assert.equal(value, ''); this.rows = []; },
    };
    const tableNode = { ...stub(), querySelector: selector => (selector === 'tbody' ? tbody : null) };
    const chain = new Proxy(function () {}, {
        get: (_target, key) => (key === Symbol.toPrimitive ? () => '' : chain),
        apply: () => chain,
    });
    const context = vm.createContext({
        window: { addEventListener() {} }, console, $: chain, jQuery: chain,
        setTimeout() {}, clearTimeout() {}, requestAnimationFrame() {},
        fetch: () => new Promise(() => {}),
        localStorage: { getItem: () => null, setItem() {} },
        sessionStorage: { getItem: () => null, setItem() {} },
        location: { pathname: `/${kind}-analysis.html`, search: '', hash: '' },
        navigator: {},
        document: {
            getElementById: id => (id === tableId ? tableNode : stub()),
            querySelector: () => null, querySelectorAll: () => [],
            addEventListener() {}, createElement: stub, body: stub(),
            createDocumentFragment: () => ({ items: [], appendChild(row) { this.items.push(row); } }),
        },
    });
    for (const script of scripts) vm.runInContext(script, context);
    return { context, tbody, headers: headersOf(html, tableId), sort };
}

const cellText = (row, column, spans) => {
    const cell = row.cells[column];
    const own = cell.textContent.trim();
    return spans ? (cell.querySelector('span')?.textContent || own) : own;
};

// The comparison each column type had before, on two rows.
function comparisonBefore(kind, context, type, column) {
    const texts = spans => (a, b) => [cellText(a, column, spans), cellText(b, column, spans)];
    const byHelper = (helper, spans = false) => (a, b) => context[helper](...texts(spans)(a, b));
    const byText = (a, b) => collator.compare(...texts(false)(a, b));
    const common = { string: byText, port: byHelper('comparePort') };
    const perPage = {
        ber: {
            'ber-status': byHelper('compareBERStatus', true),
            'ber-value': byHelper('compareBERValue'),
            number(a, b) {
                const number = row => {
                    const cell = row.cells[column];
                    const raw = cell.dataset.sort !== undefined ? cell.dataset.sort : cell.textContent.trim();
                    return parseFloat(String(raw).replace(/,/g, ''));
                };
                const [first, second] = [number(a), number(b)];
                if (isNaN(first) && isNaN(second)) return 0;
                if (isNaN(first)) return 1;
                if (isNaN(second)) return -1;
                return first - second;
            },
            time(a, b) {
                const [first, second] = [a.cells[column].dataset.sort, b.cells[column].dataset.sort];
                if (first !== undefined && second !== undefined) return parseFloat(first) - parseFloat(second);
                return cellText(a, column).localeCompare(cellText(b, column));
            },
        },
        flap: {
            'flap-status': byHelper('compareFlapStatus', true),
            number: (a, b) => context.flapCellNumber(a, column) - context.flapCellNumber(b, column),
        },
        optical: {
            'optical-health': byHelper('compareOpticalHealth', true),
            'optical-power': byHelper('compareOpticalValue'),
            temperature: byHelper('compareOpticalValue'),
            voltage: byHelper('compareOpticalValue'),
            current: byHelper('compareOpticalValue'),
        },
        bgp: {
            'bgp-state': byHelper('compareBGPState', true),
            'bgp-health': byHelper('compareBGPHealth', true),
            uptime: byHelper('compareBGPUptime'),
            ratio: byHelper('compareRatio'),
            flaps: byHelper('compareFlaps'),
            number: (a, b) => parseInt(cellText(a, column)) - parseInt(cellText(b, column)),
        },
    };
    return perPage[kind][type] || common[type];
}

for (const kind of ['ber', 'flap', 'optical', 'bgp']) {
    test(`${kind}: every sortable column sorts as it did, in both directions`, () => {
        const { context, tbody, headers, sort } = pageWithRows(kind);
        assert.ok(headers.length >= 8);
        const types = new Set();
        for (const { column, type } of headers) {
            const compare = comparisonBefore(kind, context, type, column);
            assert.ok(compare, `no comparison known for a ${type} column`);
            types.add(type);
            for (const direction of ['asc', 'desc']) {
                const expected = reference(tbody.rows, compare, direction === 'desc');
                const movesBefore = tbody.moves;
                vm.runInContext(`${sort}(${column}, ${JSON.stringify(direction)}, ${JSON.stringify(type)});`, context);
                assert.deepEqual(tbody.rows.map(row => row.name), expected, `${type} column ${column} ${direction}`);
                // The rows go back as one fragment, not one at a time.
                assert.equal(tbody.moves - movesBefore, 1);
            }
        }
        // The invented ports reach every kind of column the page has.
        assert.ok(types.has('string') && types.has('port') && types.size >= 4, [...types].join(','));
    });

    test(`${kind}: a column the sort moves the rows by is not one value on every port`, () => {
        // Otherwise the test above would pass on a sort that does nothing.
        const { tbody, headers } = pageWithRows(kind);
        const varied = headers.filter(({ column }) => new Set(tbody.rows.map(row => cellText(row, column, true))).size > 1);
        assert.ok(varied.length >= 4, `${varied.length} columns differ between the ports`);
    });
}

test('a row without a value is last, the highest value first or the lowest', () => {
    // "Highest first" on the frame errors began with the thousands of ports that have none.
    for (const [kind, wanted] of [['ber', ['number', 'ber-value']], ['optical', ['optical-power', 'temperature', 'voltage', 'current']]]) {
        const { context, tbody, headers, sort } = pageWithRows(kind);
        const columns = headers.filter(({ type }) => wanted.includes(type));
        assert.deepEqual([...new Set(columns.map(({ type }) => type))].sort(), [...wanted].sort());
        for (const { column, type } of columns) {
            tbody.rows.forEach((row, index) => Object.assign(row.cells[column], index % 5 === 2
                ? { textContent: 'N/A', dataset: type === 'number' ? { sort: '' } : {} }
                : { textContent: `${index % 7}.5`, dataset: type === 'number' ? { sort: `${index % 7}.5` } : {} }));
            for (const direction of ['asc', 'desc']) {
                vm.runInContext(`${sort}(${column}, '${direction}', '${type}');`, context);
                const values = tbody.rows.map(row => parseFloat(cellText(row, column))), first = values.findIndex(Number.isNaN);
                assert.ok(first > 0 && values.slice(first).every(Number.isNaN), `${kind} ${type} ${direction}: ${values}`);
                assert.deepEqual(values.slice(0, first), values.slice(0, first).sort((a, b) => (direction === 'asc' ? a - b : b - a)));
            }
        }
    }
});

test('hardware: a row without a value is last, the highest value first or the lowest', () => {
    const source = fs.readFileSync(new URL('./generate_hardware_html.py', import.meta.url), 'utf8');
    const start = source.indexOf('function sortHardwareTable(');
    const body = { rows: ['98.0°C', 'N/A', '—', '108.0°C', '62.0°C', '9.5°C'].map(textContent => ({ cells: [{ textContent, querySelector: () => null }] })),
        querySelectorAll() { return this.rows; }, appendChild(row) { this.rows = [...this.rows.filter(other => other !== row), row]; } };
    const context = vm.createContext({ removeDetailRows() {}, compareHardwareStatus() {},
        document: { getElementById: () => ({ querySelector: () => body }), querySelectorAll: () => [] } });
    vm.runInContext(source.slice(start, source.indexOf('function compareHardwareStatus(', start)), context);
    for (const [direction, expected] of [['desc', ['108.0°C', '98.0°C', '62.0°C', '9.5°C']], ['asc', ['9.5°C', '62.0°C', '98.0°C', '108.0°C']]]) {
        for (const type of ['number', 'power']) {
            vm.runInContext(`sortHardwareTable(0, '${direction}', '${type}');`, context);
            assert.deepEqual(body.rows.slice(0, 4).map(row => row.cells[0].textContent), expected);
        }
    }
});

// ---- PFC/ECN: the sort is inside the page's own closure --------------------

test('pfc: every sortable column sorts as it did, in both directions', () => {
    const html = pages.pfc;
    const start = html.indexOf('let rowsAppendedSinceSort = false;');
    const end = html.indexOf('headers.forEach((header, index) => header.addEventListener(\'click\'');
    assert.ok(start !== -1 && end > start);
    const rows = renderedRows(html, 'port-row');
    const headers = headersOf(html, 'ports').map(({ type }) => ({ dataset: { type } }));
    assert.ok(headers.length >= 10);
    let order = rows;
    let moves = 0;
    const context = vm.createContext({
        headers,
        dataRows: () => [...order],
        removeDetailRows() {},
        body: { appendChild(fragment) { moves += 1; order = fragment.items; } },
        document: { createDocumentFragment: () => ({ items: [], appendChild(row) { this.items.push(row); } }) },
    });
    vm.runInContext(html.slice(start, end), context);

    let variedColumns = 0;
    headers.forEach((header, column) => {
        const numeric = header.dataset.type === 'number';
        const key = row => row.cells[column].dataset.sort ?? '';
        if (new Set(rows.map(key)).size > 1) variedColumns += 1;
        for (const direction of [1, -1]) {
            // Rows without a key stay last in both directions.
            const compare = (a, b) => {
                const [first, second] = [key(a), key(b)];
                if (first === '' && second === '') return 0;
                if (first === '') return 1;
                if (second === '') return -1;
                if (numeric) return (Number(first) - Number(second)) * direction;
                return collator.compare(first, second) * direction;
            };
            const expected = reference(order, compare, false);
            const before = moves;
            vm.runInContext(`sortRows(${column}, ${direction});`, context);
            assert.deepEqual(order.map(row => row.name), expected, `column ${column} direction ${direction}`);
            assert.equal(moves - before, 1);
        }
    });
    assert.ok(variedColumns >= 5, `${variedColumns} columns differ between the ports`);
});

test('no sort of these pages compares with a collator of its own or reads the page in a comparison', () => {
    const sources = {
        pfc: [fs.readFileSync(new URL('process_pfc_ecn_data.py', import.meta.url), 'utf8'), 'function sortRows(', 'headers.forEach((header, index)'],
        ber: [fs.readFileSync(new URL('ber_analyzer.py', import.meta.url), 'utf8'), 'function sortBERTable(', 'function comparePort('],
        flap: [fs.readFileSync(new URL('link_flap_analyzer.py', import.meta.url), 'utf8'), 'function sortFlapTable(', 'function flapCellNumber('],
        optical: [fs.readFileSync(new URL('optical_analyzer.py', import.meta.url), 'utf8'), 'function sortOpticalTable(', 'function comparePort('],
        bgp: [fs.readFileSync(new URL('bgp_analyzer.py', import.meta.url), 'utf8'), 'function sortBGPTable(', 'function comparePort('],
    };
    for (const [kind, [source, from, to]] of Object.entries(sources)) {
        const start = source.indexOf(from);
        const body = source.slice(start, source.indexOf(to, start));
        assert.ok(body.length > 200, kind);
        const comparison = body.slice(body.indexOf('keyed.sort('));
        assert.ok(comparison.length > 50, `${kind}: the rows are sorted by what was read of them`);
        assert.doesNotMatch(comparison, /\.cells\[|textContent|querySelector|\.dataset\./, kind);
        assert.doesNotMatch(body, /localeCompare\([^)]*\{/, kind);
        assert.match(body, /sortCollator\.compare\(/, kind);
    }
});

test('a number of the BER table breaks behind a comma, not between two digits', () => {
    // 14,000,000 frames stood as "14,000,00" and "0" in the narrow column.
    const rows = pages.ber.match(/<tr class="ber-row"[^]*?<\/tr>/g).join('');
    const cells = [...rows.matchAll(/<td(?: data-sort="[^"]*")?>([^<]*\d,(?:<wbr>)?\d[^]*?)<\/td>/g)].map(match => match[1]);
    assert.ok(cells.length > 0, 'the page has a number over a thousand');
    for (const cell of cells) assert.doesNotMatch(cell, /\d,\d/, cell);
});

test('flap: a window that cannot be measured is empty in the CSV, not 0', () => {
    const start = pages.flap.indexOf('const count = cell =>'), end = pages.flap.indexOf('const rowData = [', start);
    assert.ok(start !== -1 && end > start);
    const cell = (textContent, value) => ({ textContent, dataset: value === undefined ? {} : { value } });
    const count = vm.runInNewContext(`(() => { ${pages.flap.slice(start, end)} return count; })()`);
    assert.deepEqual([cell(' \u2014 ', '0'), cell('3', '3'), cell('0', '0'), cell('7')].map(count), ['', '3', '0', '7']);
    assert.equal((pages.flap.slice(end, end + 1200).match(/count\(cells\[[3-6]\]\)/g) || []).length, 4);
});
