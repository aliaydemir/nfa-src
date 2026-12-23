import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import Matrix from '../html/cabling-matrix.js';
import Layout from '../html/topology/v2-layout.js';
import V3 from '../html/topology/v3-layout.js';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const lldp = read('lldp.html');
function part(source, from, to) {
    const start = source.indexOf(from);
    const end = source.indexOf(to, start + 1);
    assert.ok(start >= 0 && end > start, from);
    return source.slice(start, end);
}
function link(localDevice, localPort, expectedDevice, expectedPort) {
    return {localDevice, localPort, expectedDevice, expectedPort, actualDevice:expectedDevice,
        actualPort:expectedPort, lldpStatus:'Pass', portStatus:'UP'};
}

test('Results and Matrix prefer active P2P in Cable Check and retain static-only support', async () => {
    const design = port => ({connections:[{source_name:'leaf', source_port:'swp1',
        dest_name:'spine', dest_port:port}]});
    const connection = link('leaf', 'swp1', 'spine', 'swp2');
    const context = vm.createContext({AbortController, setTimeout, clearTimeout, location:{protocol:'https:'}, allConnections:[connection],
        deviceAliasLc:{}, deviceAliasRevLc:{}, portAliasLc:{}, portAliasRevLc:{},
        document:{getElementById:()=>null}, refreshOpenLldpDetails(){}, NFAAuth:{isCable:()=>true}});
    vm.runInContext(read('wiring-report.js') +
        part(lldp, "let p2pDesignStatus = 'loading';", 'async function loadTransceiverInventory()'), context);
    assert.match(read('matrix.html'), /fetchActiveP2pDesign\(signal\)/);
    for (const [status, payload, expected] of [
        [200, {success:true, published:false, design:design('swp2')}, 'swp2'],
        [200, {success:true, design:{connections_by_type:{EW:design('swp2').connections}}}, 'swp2'],
        [200, {success:false, error:'no active p2p design'}, null],
        [403, null, null], [500, null, null], [404, null, 'swp1'],
    ]) {
        context.fetch = async url => {
            if (url === '/inventory-api.sh?action=active-design&kind=p2p')
                return {ok:status === 200, status, json:async ()=>payload};
            assert.equal(url, '/monitor-results/active-p2p.json');
            return {ok:true, json:async ()=>design('swp1')};
        };
        await context.loadP2pDesign();
        assert.equal(context.activeP2pDesignFor(connection)?.peer_port || null, expected, 'Results');
        if (status === 403 || status === 500) {
            assert.equal(vm.runInContext('p2pDesignStatus', context), 'unavailable');
            await assert.rejects(context.fetchActiveP2pDesign(), /unavailable/);
            continue;
        }
        assert.equal(vm.runInContext('p2pDesignStatus', context), expected ? 'ready' : 'absent');
        const plan = await context.fetchActiveP2pDesign();
        assert.equal(plan?.connections[0].dest_port || null, expected, 'Matrix');
    }
    let finish;
    context.fetch = () => new Promise(resolve => { finish = resolve; });
    const older = context.loadP2pDesign();
    context.fetch = async () => ({ok:true, json:async ()=>({success:true, design:design('swp2')})});
    await context.loadP2pDesign();
    finish({ok:true, json:async ()=>({success:true, design:design('swp1')})});
    await older;
    assert.equal(context.activeP2pDesignFor(connection).peer_port, 'swp2');

    context.location.protocol = 'file:';
    context.fetch = async url => {
        assert.equal(url, '/monitor-results/active-p2p.json');
        return {ok:true, json:async ()=>design('swp1')};
    };
    await context.loadP2pDesign();
    assert.equal(context.activeP2pDesignFor(connection).peer_port, 'swp1');
    const grouped = {connections_by_type:{EW:design('swp2').connections}};
    context.fetch = async () => ({ok:true,json:async()=>grouped});
    await context.loadP2pDesign();
    assert.equal(context.activeP2pDesignFor(connection).connection_type,'EW');
    assert.equal(grouped.connections,undefined);
    grouped.connections_by_type.bad = 'invalid';
    await assert.rejects(context.fetchActiveP2pDesign(), /Invalid P2P/);
});

test('Scope, topology and Matrix agree on generated groups and site-prefixed plane names', async () => {
    const cases = [
        ['be-p1-leaf-01', 'be/be-p1', 'leaf', 'EW-P1'],
        ['be-p2-leaf-01', 'be/be-p2', 'leaf', 'EW-P2'],
        ['leaf-b', 'EW/2', 'leaf', 'EW-P2'],
        ['leaf-c', 'EW 2', 'leaf', 'EW-P2'],
        ['leaf-d', 'BK 2', 'leaf', 'EW-P2'],
        ['dc-01-ew-p2-leaf-01', '', 'leaf', 'EW-P2'],
        ['ew2-leaf-01', '', 'ew2_leaf', 'EW-P2'],
        ['ew-p2-leaf-02', '', 'compute_p2_leaf', 'EW-P2'],
        ['ew-p2-leaf-08', 'EW/Pod1', 'leaf', ''],
        ['dc01-ew-p2-leaf-09', 'be/Pod 1', 'leaf', ''],
        ['ew-p2-leaf-10', 'EW/Rail 7', 'leaf', 'EW-P2'],
    ];
    const data = {nodes: cases.map(([name,group]) => ({
        name, group, icon:'switch', layerSortPreference:22, managed:true
    }))};
    const window = {};
    const fetch = async () => ({ok:true, text: async () => 'var topologyData = ' + JSON.stringify(data) + ';'});
    vm.runInNewContext(read('css/analysis-scope.js'), {window, fetch});
    const scope = await window.NFAAnalysisScope.enrich(cases.map(([hostname,,role]) => ({hostname,role})));
    const {planeOf} = V3.facets(Layout.buildModel(data));
    const nodes = Matrix.topology(data, '', Layout, V3);
    for (const [name,,,expected] of cases) {
        const device = scope.find(d => d.hostname === name);
        const [cable] = Matrix.buildLinks([link(name, 'swp1', 'gpu-01', 'eth1')], {nodes});
        assert.deepEqual([device.fabric, device.plane, planeOf.get(name) || '', cable.fabric, cable.plane],
                         ['EW', expected, expected, 'EW', expected], name);
        assert.equal(cable.compute, Boolean(expected), name);
        if (name.startsWith('be-')) assert.equal(cable.rail, '1');
    }
});

// Render the actual pager and drive the registered button listeners. Track just
// the DOM state needed for the matrix and the side panel, without a browser.
function renderMatrix(rows, rack) {
    const ids = new Map();
    function element() {
        return {
            children:[], dataset:{}, style:{setProperty() {}}, classList:{toggle() {}},
            set id(value) { ids.set(value, this); },
            append(node) { this.children.push(node); },
            replaceChildren() { this.children = []; },
            setAttribute(key, value) { this[key] = value; },
            addEventListener(key, fn) { this[key] = fn; },
            options:[], add(option) { this.options.push(option.value); }, querySelectorAll() { return []; },
        };
    }
    const panel = element();
    panel.id = 'cm-panel';
    const document = {createElement:element, getElementById:id => ids.get(id)};
    const self = {};
    vm.runInNewContext(read('css/analysis-scope.js'), {window:self});
    vm.runInNewContext(read('cabling-matrix.js'), {self, document, Option:class {
        constructor(label, value) { this.value = value; }
    }});
    const matrix = self.NFACablingMatrix.init({
        rows:() => rows, rack, device:x => x, port:x => x, report:() => undefined, onDraw() {}
    });
    matrix.refresh();
    function nodes(cls, parent=panel) {
        return parent.children.flatMap(n => [
            ...(n.className?.split(' ').includes(cls) ? [n] : []), ...nodes(cls,n)
        ]);
    }
    return {
        rackFilter: () => nodes('cm-select').find(el => el.dataset.field === 'rack'),
        cells: () => nodes('cm-cell'),
        open: () => nodes('cm-open'),
        page(axis, step) {
            const pager = nodes('cm-pager').find(p => p.children[1].textContent.startsWith(axis));
            const button = pager.children[step > 0 ? 2 : 0];
            assert.equal(button.disabled, false);
            button.click();
        }
    };
}

test('matrix rack options and row filtering use the same case-insensitive identity', () => {
    const racks = {'gpu-1':'R1', 'gpu-2':'r1', 'gpu-3':'R2'};
    const view = renderMatrix([1,2,3].map(i => link('ew-p1-leaf-01','swp'+i,'gpu-'+i,'eth1')),
                              name=>racks[name]);
    const selector = view.rackFilter();
    assert.deepEqual(selector.options, ['', 'R1', 'R2']);
    selector.value = 'R1';
    selector.change();
    assert.equal(view.cells().length, 2);
});

test('an empty intersection has no stale link or Results action', () => {
    const rows = Array.from({length:33}, (_,i) => {
        const j = (i % 16) + 1;
        return link('ns-leaf-'+(i+1),'swp'+j,'ns-spine-'+(i === 32 ? 17 : j),'swp'+(i+1));
    });
    const view = renderMatrix(rows);
    assert.equal(view.open().length, 1);
    view.page('Rows',1);
    assert.equal(view.cells().length, 0);
    assert.equal(view.open().length, 0);
    view.page('Columns',1);
    assert.equal(view.cells().length, 1);
    assert.equal(view.open().length, 1);
});

test('NS aliases work with and without explicit topology groups', () => {
    for (const prefix of ['fe', 'converged', 'front-end', 'north-south']) {
        for (const group of [prefix, '']) {
            const name = prefix+'-leaf-01';
            const nodes = Matrix.topology({nodes:[{name, group, icon:'switch', managed:true}]},'',Layout,V3);
            const [cable] = Matrix.buildLinks([link(name,'swp1','gpu-01','eth1')], {nodes});
            assert.equal(cable.fabric, 'NS');
        }
    }
});

test('33×17 LLDP matrix reaches leaf 33 and spine 17 in both paging orders', () => {
    const rows = [];
    for (let leaf=1; leaf<=33; leaf++) {
        for (let spine=1; spine<=17; spine++) {
            rows.push(link('ns-leaf-'+leaf,'swp'+spine,'ns-spine-'+spine,'swp'+leaf));
        }
    }
    for (const [first, second, count] of [['Rows','Columns',16], ['Columns','Rows',32]]) {
        const view = renderMatrix(rows);
        assert.equal(view.cells().length, 512);
        view.page(first,1);
        assert.equal(view.cells().length, count);
        view.page(second,1);
        assert.equal(view.cells().length, 1);
        assert.match(view.cells()[0].title, /^ns-leaf-33 \/ swp17 → ns-spine-17 \/ swp33 /);
        assert.equal(view.cells()[0]['aria-pressed'], 'true');
        view.page(second,-1);
        assert.equal(view.cells().length, count);
        view.page(first,-1);
        assert.equal(view.cells().length, 512);
    }
});

function search() {
    const events = new Map();
    const changes = [];
    const select = {
        select2(options) {
            this.match = options.matcher;
            events.set('change.select2', () => changes.push('select2'));
        },
        off(name) {
            for (const key of events.keys()) if (key === name || key.startsWith(name+'.')) events.delete(key);
            return this;
        },
        on(name, listener) { events.set(name,listener); },
        val() { return this.selection; },
        choose(selection) {
            this.selection = selection;
            for (const listener of events.values()) listener.call(this);
        }
    };
    const $ = () => select;
    $.trim = s => s.trim();
    const init = part(lldp, 'function initDeviceSearch()', 'function byDeviceName(');
    vm.runInNewContext(init + 'initDeviceSearch();', {
        $, _suppressDeviceChange:false, applyDeviceFilter:names => changes.push(names)
    });
    return {select, changes};
}

test('LLDP search matches switch and host options within groups by name and alias', () => {
    const {select} = search();
    for (const text of ['ew-p2-leaf-01','gpu-srv-01']) {
        const child = {text,element:{dataset:{alias:'TEST-X'}}};
        const group = {text:'Group', children:[child,{text:'other'}]};
        for (const term of [text.toUpperCase(), text.slice(1), 'test-x']) {
            const result = select.match({term},group);
            assert.deepEqual(Array.from(result.children), [child]);
        }
        assert.equal(select.match({term:'missing'},group), null);
        assert.equal(select.match({term:''},group).children.length, 2);
    }
});

test('LLDP select and unselect notify both Select2 and the device filter', () => {
    const {select, changes} = search();
    select.choose(['ew-p2-leaf-01']);
    select.choose([]);
    assert.deepEqual(changes, ['select2',['ew-p2-leaf-01'],'select2',[]]);
});

test('a P2P alias toggle keeps the same twenty selected rows in the column filter', () => {
    const context = vm.createContext({p2pNamesOn:true});
    vm.runInContext(read('wiring-report.js'), context);
    vm.runInContext(part(lldp, 'function setAliasedCell(', 'function loadDisplayAliases('), context);
    vm.runInContext(part(read('css/table-filter.js'), 'var NON_DATA_RE', 'var FUNNEL_SVG'), context);
    const device = 'ew-p2-leaf-01';
    const rows = Array.from({length:21}, (_, index) => ({
        device:index < 20 ? device : 'another-device',
        parentElement:{tagName:'TBODY'}, cells:[{dataset:{},removeAttribute() {}}],
        classList:{toggle(name, hidden) { if (name === 'tf-hidden') this.hidden = hidden; }}
    }));
    const table = {id:'lldp',tBodies:[{rows}]};
    for (const on of [true,false,true]) {
        context.p2pNamesOn = on;
        for (const row of rows) context.setAliasedCell(row.cells[0],row.device,{[device]:'TEST-LEAF-X'});
        const state = context.getState(table);
        if (!state.filters.size) state.filters.set(0,new Set([context.cellValue(rows[0],0)]));
        context.applyFilters(table);
        assert.equal(rows[0].cells[0].dataset.filterLabel,on ? 'TEST-LEAF-X' : device);
        assert.deepEqual(rows.filter(row => !row.classList.hidden),rows.slice(0,20));
    }
});
