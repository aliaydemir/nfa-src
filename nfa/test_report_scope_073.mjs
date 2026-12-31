// Exercise the report scripts against a small DOM with one selected switch.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import test from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
function between(src, start, end) {
    const i = src.indexOf(start), j = src.indexOf(end, i + start.length);
    assert.ok(i >= 0 && j > i, start);
    return src.slice(i, j);
}
const scope = between(read('html/lifecycle-scope.js'), 'function canonicalText(', 'function clearScope(');
const selected = 'leaf-08', other = 'leaf-09';
function element(textContent = '') {
    const attrs = new Map(), classes = new Set();
    return {
        textContent, style:{}, dataset:{}, children:[], closest:()=>null,
        get rows() { return this.children; }, get cells() { return this.children; },
        classList:{add:k=>classes.add(k), remove:k=>classes.delete(k), contains:k=>classes.has(k),
            toggle:(k,on)=>on ? classes.add(k) : classes.delete(k)},
        getAttribute:k=>attrs.get(k), hasAttribute:k=>attrs.has(k), setAttribute:(k,v)=>attrs.set(k,v),
        querySelector:()=>null, querySelectorAll:()=>[], click(){}, removeChild(){},
        append(...items) { this.children.push(...items); }, appendChild(item) { this.append(item); },
        replaceChildren(...items) { this.children=items; }
    };
}
function frame() {
    const ids = new Map(), rows = [], table = element();
    const get = id => {
        if (!ids.has(id)) ids.set(id, element());
        return ids.get(id);
    };
    table.tHead = {rows:[{cells:[element('Device')]}]};
    table.querySelectorAll = () => rows;
    const lists = {table:[table], '#bgp-data > tr':rows, 'tr.mh-row':rows, '#evpn-mh-table > tbody > tr.mh-row':rows};
    const document = {
        getElementById:id=>id === 'mh-filter-empty' ? null : get(id), createTextNode:element,
        body:element(), createElement:()=>element(), querySelector:s=>get(s.slice(1)),
        querySelectorAll:s=>lists[s] || []
    };
    const ctx = vm.createContext({
        document, window:{}, allRows:rows, URLSearchParams, HIDDEN_CLASS:'nfa-lifecycle-hidden',
        GLOBAL_CLASS:'nfa-lifecycle-global-only', console:{log(){}, error:console.error},
        state:{selected:new Set([selected]), byName:new Map([selected,other].map(d=>[d,d]))},
        nfaCSV:csv => {ctx.csv = csv;},
        URL:{createObjectURL:()=>'', revokeObjectURL(){}}
    });
    vm.runInContext(scope, ctx);
    function add(dataset, cells) {
        const row = element();
        row.dataset = dataset;
        row.closest = () => table;
        row.append(...cells.map(element));
        row.querySelectorAll = () => row.cells;
        rows.push(row);
        return row;
    }
    const visible = () => rows.filter(row=>!row.classList.contains(ctx.HIDDEN_CLASS)
        && !row.classList.contains('tf-hidden') && row.style.display !== 'none');
    return {ctx, add, get, lists, rows, table, visible};
}

const bgp = read('nfa/bgp_analyzer.py');
function neighbors() {
    const f = frame();
    for (const deviceKey of [selected, other]) {
        f.add({deviceKey, health:'warning', state:'established'},
            [deviceKey, 'peer1', 'swp1', 'ESTABLISHED', '65001', '00:30:00', '10/10', '1/1', '11/0', 'WARNING']);
    }
    f.ctx.filterTables();
    f.ctx.updateBGP();
    Object.assign(f.ctx, {clearBgpDetailRows(){}, deviceSearchActive:false});
    vm.runInContext(between(bgp, 'function filterNeighbors(', 'function clearFilter('), f.ctx);
    return f;
}

test('an established neighbor with a queue warning counts as a problem in the scoped card and CSV', () => {
    const {ctx, get, rows, table} = neighbors();
    assert.equal(get('established-neighbors').textContent, '1');
    assert.equal(get('down-neighbors').textContent, '1');
    assert.equal(get('health-ratio').textContent, '0.0%');
    get('bgp-table').querySelector = () => table;
    ctx.window.NFALifecycleScope = {label:()=> 'EW-P2'};
    // prepareScopedCSV sets display:none for the duration of the native export.
    for (const row of rows) if (row.classList.contains(ctx.HIDDEN_CLASS)) row.style.display = 'none';
    vm.runInContext(between(bgp, 'function downloadCSV()', '</script>').replaceAll('\\\\','\\'), ctx);
    ctx.downloadCSV();
    assert.match(ctx.csv, /^# Analysis Scope: EW-P2$/m);
    assert.match(ctx.csv, /^# Health Ratio: 0\.0%$/m);
    assert.match(ctx.csv, /^# Exported rows: 1$/m);
    assert.doesNotMatch(ctx.csv, /all neighbors|leaf-09/);
    assert.match(ctx.csv, /^leaf-08,.*WARNING/m);
    rows[0].cells[9].textContent = 'HEALTHY';
    ctx.updateBGP();
    assert.equal(get('health-ratio').textContent, '100.0%');
});

test('the BGP problem card reports only matching neighbors in the current scope', () => {
    const {ctx, get, visible} = neighbors();
    ctx.filterNeighbors('DOWN');
    assert.equal(visible().length, 1);
    assert.match(get('filter-text').textContent, /^Showing 1 /);
});

test('a BGP card counts visible rows without permanently hiding column-filtered matches', () => {
    const {ctx, get, rows, visible} = neighbors();
    rows[0].classList.add('tf-hidden');
    ctx.filterNeighbors('DOWN');
    assert.equal(visible().length, 0);
    assert.match(get('filter-text').textContent, /^Showing 0 /);
    rows[0].classList.remove('tf-hidden');
    assert.deepEqual(visible().map(r=>r.dataset.deviceKey), [selected]);
});

test('a log search with its only hit outside scope reports zero matches', () => {
    const {ctx, add, get, table, visible} = frame();
    for (const deviceKey of [selected, other]) add({deviceKey}, [deviceKey]);
    ctx.filterTables();
    ctx.document.querySelector = () => table;
    ctx.deviceSearchActive = false;
    ctx.logData = {[other]:{critical:[{message:'kernel error'}]}};
    const source = read('nfa/process_log_data.py');
    ctx.toggleLogDetails = () => assert.fail('nothing to open');
    vm.runInContext(between(source, "let messageText = ''", 'function resetMessageSearch(') + between(source, 'function filterByMessage(', 'function toggleLogDetails('), ctx);
    ctx.filterByMessage('kernel');
    assert.equal(visible().length, 0);
    assert.match(get('filter-text').textContent, /^Showing 0 /);
});

test('a text search in the logs opens the lines that have it, not only their switches', () => {
    // "password is required": three warnings of the switch opened, and none of them had it
    const {ctx, add, get, table} = frame();
    add({deviceKey: selected}, [selected]);
    ctx.document.querySelector = () => table;
    const lines = ['port swp1 is down', 'sudo: a password is required', 'link flap on swp3'].map(message => ({message, severity: 'warning'}));
    Object.assign(ctx, {deviceSearchActive: false, logData: {[selected]: {warning: lines, error: [{message: 'fan 2 stopped'}]}}, AGE_LABELS: {unknown: 'age unknown'}});
    const node = tag => ({tag, style: {}, children: [], textContent: '', appendChild(child) { this.children.push(child); }, hasChildNodes() { return this.children.length > 0; },
        replaceChildren(fragment) { this.children = fragment.children; }});
    ctx.document.createElement = node;
    ctx.document.createDocumentFragment = node;
    const details = get(`details-${selected}-warning`), content = Object.assign(get(`content-${selected}-warning`), node());
    const source = read('nfa/process_log_data.py');
    vm.runInContext(between(source, "let messageText = ''", 'function resetMessageSearch(') + between(source, 'function filterByMessage(', '// Generic table sorting functionality'), ctx);
    const shown = () => content.children.filter(child => child.children.length && child.style.display !== 'none').length;
    const errors = get(`details-${selected}-error`);
    Object.assign(get(`content-${selected}-error`), node());
    const open = text => {
        details.style.display = errors.style.display = 'none';
        ctx.filterByMessage(text);
        if (!text) ctx.toggleLogDetails(selected, 'warning');       // with a text they are open without a click
        assert.deepEqual([details.style.display, errors.style.display], ['table-row', 'none']);
        assert.equal(content.children.at(-1).style.display, content.children.at(-1).textContent ? '' : 'none');    // no empty bar
        return [shown(), content.children.at(-1).textContent];
    };
    assert.deepEqual(open('Password is'), [1, '2 more without "password is"']);
    assert.deepEqual(open('swp'), [2, '1 more without "swp"']);
    assert.deepEqual(open(''), [3, '']);
    assert.match(source, /entries\.filter\(lineMatches\)\.forEach\(entry => \{\n\s+csvContent \+=/);
});

test('SSH Setup keeps the failed retry target visible alongside successful in-scope results', () => {
    const {ctx, get, table, rows, visible} = frame();
    const assets = read('html/assets.html');
    const opening = assets.slice(0, assets.indexOf('<tbody id="sshResultsBody"')).split('<table').at(-1).split('>')[0];
    for (const [attr] of opening.matchAll(/data-[\w-]+/g)) table.setAttribute(attr, '');
    vm.runInContext(between(assets, 'function assetText(', 'function normalizeAssetReport(') +
        between(assets, 'function statusIcon(', 'function finishSSHSetupControls('), ctx);
    ctx.renderSSHSetupResults({results:[
        {hostname:selected,ip:'192.0.2.1',send_key:'ok',sudo_fix:'ok'},
        {hostname:other,ip:'192.0.2.2',send_key:'fail',sudo_fix:'fail'}
    ]});
    rows.push(...get('sshResultsBody').rows);
    ctx.filterTables();
    assert.equal(visible().length, 2);
    assert.deepEqual(Array.from(ctx.sshSetupFailedDevices), ['192.0.2.2']);
    assert.equal(visible()[1].dataset.ip, ctx.sshSetupFailedDevices[0]);
});

test('VLAN counts merge Duplicate IP and APIPA rows, including old HTML with a VNI on the next line', () => {
    const {ctx, get, lists, add} = frame();
    const ip = add({devices:selected,kind:'confirmed'}, ['critical','vlan 10VNI 10010']);
    const apipa = add({devices:selected}, ['warning', selected, 'vlan 10']);
    lists['#ipt > tbody > tr'] = [ip];
    lists['#apt > tbody > tr'] = [apipa];
    lists['.summary-card'] = [{querySelector:s=>s === '.metric-label' ? element('VLANs with findings') : get('count')}];
    ctx.filterTables();
    ctx.updateDuplicate();
    assert.equal(get('count').textContent, '1');
    ip.dataset.vlan = '11';
    ctx.updateDuplicate();
    assert.equal(get('count').textContent, '2');
});

// Render the template so braces and JS escapes have the browser's values.
const evpn = execFileSync('python3', ['-B','-c',`
from datetime import datetime, timezone
from process_evpn_mh_data import render_report
print(render_report([], coverage_status='current', coverage_failures={}, generated_at=datetime.now(timezone.utc)))
`], {cwd:fileURLToPath(new URL('.', import.meta.url)), encoding:'utf8'});

for (const device of [selected, other]) {
    test('three-PE EVPN segment shows both DFs and reconciles ?device=' + device, () => {
        const {ctx, get, add, visible} = frame();
        const select = get('deviceSearch');
        select.parentElement = element();
        select.options = ['', selected, other].map(value=>({value}));
        const row = add({esi:'segment', devices:'leaf-06 leaf-07 leaf-08', status:'critical'},
            ['', '', '', '', 'segment', 'gpu', '', '', '200215', 'CRITICAL']);
        const selectors = ['.cell-device','.cell-peer','.cell-local-bond','.cell-peer-bond','','','.cell-df','.cell-lacp'];
        row.querySelector = key=>row.cells[selectors.indexOf(key)];
        // A previously aliased peer must not override the new, multi-peer CSV value.
        Object.assign(row.cells[1].dataset, {p2pOrig:'leaf-07', p2pKey:'leaf-07', p2pApplied:'true'});
        ctx.window.NFAP2P = {canonicalText:cell=>cell.dataset.p2pOrig || cell.textContent};
        const location = {pathname:'/evpn-mh-analysis.html', search:'?device=' + device + '&status=critical', hash:''};
        let url = location.pathname + location.search;
        Object.assign(ctx, {location, history:{replaceState(a,b,target){url=target;}}, MH_DETAILS:{segment:[
            {hostname:'leaf-06',df:true,df_preference:50000},
            {hostname:'leaf-07',non_df:true,df_preference:40000},
            {hostname:selected,df:true,df_preference:40000}
        ]}});
        vm.runInContext(between(evpn, 'function selectedSides(', 'function onDeviceChange(') +
            between(evpn, 'function downloadCSV(', 'async function runAnalysis('), ctx);
        ctx.applyQuery();
        ctx.filterRows();
        ctx.window.nfaScopeEvpn?.(ctx.state.selected);
        ctx.filterTables();
        for (const id of ['critical-es', 'warning-es']) get(id).id = id;
        ctx.updateEvpnMh();
        // The cards of the two statuses count the scope too, and a problem
        // among them is not green.
        assert.deepEqual(['critical-es', 'warning-es'].map(id => [get(id).textContent, get(id).classList.contains('found')]),
            [['1', true], ['0', false]]);
        assert.equal(select.value, device === selected ? selected : '');
        assert.equal(url.includes('device='), device === selected);
        assert.match(url, /status=critical/);
        assert.equal(get('total-es').textContent,'1');
        const label = ctx.document.querySelector('#total-es-label');
        assert.equal(label.textContent, 'Local Ethernet Segments');
        row.dataset.status = 'partial_data';                    // one of its switches was not read: on no other card
        ctx.updateEvpnMh();
        assert.equal(label.textContent, 'Local Ethernet Segments (1 partial data)');
        row.dataset.status = 'critical';
        assert.equal(visible().length, 1);
        assert.equal(row.cells[0].textContent, selected);
        assert.equal(row.cells[1].textContent, 'leaf-06, leaf-07');
        ctx.downloadCSV();
        assert.match(ctx.csv, /^"leaf-08","leaf-06, leaf-07",.*"DF 40000 \/ DF 50000 \/ non-DF 40000"/m);
    });
}

test('Predictive keeps scoped totals beyond the row limit and keeps errors unavailable', async () => {
    const {ctx, get, lists} = frame();
    const html = read('html/predictive.html');
    lists['.metric[id^="kpi-"]'] = ['warning','critical','devices','scored'].map(id=>get('kpi-' + id));
    ctx.buildTableRows = () => {};
    ctx.isRowVisible = () => true;
    get('risk-tbody').querySelectorAll = () => [];
    vm.runInContext(between(html, 'function updateVisibleCount()', 'function updateFilterBanner()'), ctx);
    const pending = [];
    ctx.fetch = () => new Promise(resolve => pending.push(resolve));
    vm.runInContext(between(html, 'async function loadData()', '// Summary card click filtering'), ctx);
    const response = report => ({ok:true, headers:{get:()=> 'application/json'}, json:async()=>report});
    const old = ctx.loadData(), fresh = ctx.loadData();
    pending[1](response({
        truncated:true, rows:[{device:other}], counts:{critical:1, warning:1},
        by_device:{[selected]:{scored:1, warning:1, physical:1},[other]:{scored:1, critical:1}}
    }));
    await fresh;
    pending[0](response({counts:{},rows:[]}));
    await old;
    ctx.updatePredictive();
    assert.equal(get('kpi-critical').textContent, '0');
    assert.equal(get('kpi-warning').textContent, '1');
    assert.equal(get('kpi-devices').textContent, '1');
    assert.equal(get('kpi-scored').textContent, '1');
    assert.match(get('meta-line').textContent, /partial results/i);
    assert.match(get('footer-count').textContent, /0 of 0 loaded rows .* 1 actionable in scope/);

    const legacy = ctx.loadData();
    pending[2](response({truncated:true, counts:{warning:1}, rows:[]}));
    await legacy;
    ctx.updatePredictive();
    assert.equal(get('kpi-warning').textContent, '—');

    const unavailable = ctx.loadData();
    pending[3]({ok:false, status:503});
    await unavailable;
    ctx.updatePredictive();
    assert.equal(get('kpi-devices').textContent, '—');
    assert.match(get('meta-line').textContent, /503/);
});
