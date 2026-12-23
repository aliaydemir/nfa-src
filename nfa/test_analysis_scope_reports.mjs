// Exercise the real scope module and report handlers with a small published
// inventory. The server responses, browser widgets and DOM are local stubs.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const read = file => readFileSync(new URL('../html/' + file, import.meta.url), 'utf8');
const devices = [
    {hostname:'leaf-a', role:'compute_p1_leaf', state:'commissioning'},
    {hostname:'leaf-b', role:'compute_p1_leaf', state:'handed_over'},
    {hostname:'leaf-c', role:'compute_p2_leaf', state:'commissioning'},
    {hostname:'leaf-d', role:'ns_leaf', state:'commissioning'}
];
const selected = {fabric:'EW', plane:'EW-P1', state:'commissioning'};
const report = 'Created on 2026-01-01 00-00-00\n' + devices.map(({hostname}, i) =>
    '=== ' + hostname.toUpperCase() + ' ===\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n' +
    'swp1 Pass gpu-' + i + ' eth1 gpu-' + i + ' eth1 UP\n').join('');
const settle = () => new Promise(resolve => setImmediate(resolve));
const between = (source, start, end) => {
    const first = source.indexOf(start), last = source.indexOf(end, first);
    assert.ok(first >= 0 && last > first, start);
    return source.slice(first, last);
};

function element(id) {
    const attributes = new Map(), classes = new Set();
    return {
        id, dataset:{}, style:{}, value:'', textContent:'', children:[], options:[{outerHTML:''}],
        get rows() { return this.children; },
        classList:{add:k=>classes.add(k), remove:k=>classes.delete(k), contains:k=>classes.has(k),
            toggle:(k,on)=>on ? classes.add(k) : classes.delete(k)},
        setAttribute:(k,v)=>attributes.set(k,v), getAttribute:k=>attributes.get(k),
        hasAttribute:k=>attributes.has(k), removeAttribute:k=>attributes.delete(k),
        addEventListener(type, fn) { this[type] = fn; }, querySelectorAll:()=>[], querySelector:()=>null,
        closest:()=>null, insertRow:()=>({insertCell:()=>({})}),
        append(child) { this.children.push(...(child.fragment ? child.children : [child])); },
        appendChild(child) { this.append(child); }, insertBefore(child) { this.append(child); }, removeChild(){},
        insertAdjacentHTML(_,html) { this.innerHTML += html; },
        replaceChildren() { this.children = []; }, click() {}
    };
}

function frame({scope = selected, cable = false, failed = false} = {}) {
    const nodes = new Map(), events = [], requests = [], exports = [];
    const get = id => {
        if (!nodes.has(id)) nodes.set(id,element(id));
        return nodes.get(id);
    };
    const document = Object.assign(element('document'), {
        head:element(), body:element(), documentElement:element(), getElementById:get,
        createElement:element, createDocumentFragment:()=>({...element(), fragment:true}),
        dispatchEvent:e=>events.push(e.type)
    });
    const ctx = vm.createContext({
        document, console:{warn(){},log(){},error:console.error}, AbortController, CustomEvent:class { constructor(type) {this.type = type;} },
        MutationObserver:class { observe() {} disconnect() {} },
        Option:class { constructor(text,value) { Object.assign(this,{text,value,dataset:{}}); } },
        setTimeout:fn=>{ setImmediate(fn); }, clearTimeout(){}, addEventListener(){},
        localStorage:{getItem:()=>null}, sessionStorage:{
            getItem:key=>key === 'nfa_analysis_scope' ? JSON.stringify(scope) : null, removeItem(){}
        },
        NFAAuth:{checkWithRetry:async()=>true, isAdmin:()=>false, isCable:()=>cable, inCableCheck:()=>cable},
        Blob:class { constructor(parts) {this.csv = parts.join('');} },
        URL:{createObjectURL:blob=>{exports.push(blob.csv); return 'blob:fake';},revokeObjectURL(){}},
        fetch:async path=>{
            requests.push(path);
            if (path.endsWith('lldp_results.ini')) return {ok:true, headers:{get:()=>''}, text:async()=>report};
            if (path.startsWith('/tracking-api')) return {ok:!failed, json:async()=>({success:!failed,devices})};
            return {ok:false};
        }
    });
    ctx.window = ctx;
    vm.runInContext(read('css/analysis-scope.js'),ctx);
    const tracking = () => requests.filter(path=>path.startsWith('/tracking-api')).length;
    return {ctx,document,get,exports,events,tracking};
}

async function generated(settings) {
    const f = frame(settings), {ctx, document, get} = f;
    // An older rendered alias is deliberately identical to the selected
    // switch. A stale canonical key must still be rejected.
    const rows = [...devices.map(d=>d.hostname.toUpperCase()),'stale'].map(deviceKey =>
        Object.assign(element(), {dataset:{deviceKey,status:'excellent'}, cells:[{textContent:'leaf-a'}]}));
    const table = get('ber-table');
    table.tHead = {rows:[{cells:[{textContent:'Device'}]}]};
    table.querySelectorAll = ()=>rows;
    document.querySelector = selector=>get(selector.slice(1));
    document.querySelectorAll = selector=>selector === 'table' ? [table] :
        selector === '#ber-table tbody > tr' ? rows :
        selector === 'tbody tr.nfa-lifecycle-hidden' ? rows.filter(r=>r.classList.contains('nfa-lifecycle-hidden')) : [];
    ctx.location = {pathname:'/monitor-results/ber-analysis.html'};
    ctx.parent = {NFAAnalysisScope:ctx.NFAAnalysisScope};
    delete ctx.NFAAnalysisScope;
    vm.runInContext(read('lifecycle-scope.js'),ctx);
    await settle();
    const download = () => {
        let stopped = false;
        document.click({target:{closest:()=>({id:'download-csv'})}, preventDefault(){}, stopImmediatePropagation(){stopped=true;}});
        return stopped;
    };
    return {...f,rows,download};
}

test('a generated report reads its parent scope, updates cards and bounds CSV before the native click handler', async () => {
    const f = await generated();
    assert.equal(f.get('total-ports').textContent,'1');
    assert.equal(f.get('excellent-ports').textContent,'1');
    assert.deepEqual(f.events,['nfa-scope-ready']);
    assert.equal(f.download(),false);
    assert.deepEqual(f.rows.filter(r=>!r.hidden).map(r=>r.dataset.deviceKey),['LEAF-A']);
    await settle();
    assert.equal(f.rows.some(r=>r.hidden),false);
    assert.ok(f.rows[1].classList.contains('nfa-lifecycle-hidden'));
});

test('an empty intersection stays empty and failed verification blocks the report and CSV', async () => {
    const empty = await generated({scope:{plane:'EW-P9'}});
    assert.equal(empty.get('total-ports').textContent,'0');
    assert.ok(empty.rows.every(r=>r.classList.contains('nfa-lifecycle-hidden')));
    const error = await generated({failed:true});
    assert.ok(error.document.body.classList.contains('nfa-lifecycle-failed'));
    assert.equal(error.download(),true);
    assert.deepEqual(error.events,['nfa-scope-ready']);
    assert.equal((await generated({cable:true})).tracking(),0);
});

async function results(settings) {
    const f = frame(settings), {ctx,get} = f, html = read('lldp.html');
    const rowConnectionMap = new WeakMap();
    f.document.querySelectorAll = () => get('lldp-data').children;
    Object.assign(ctx, {
        allConnections:[], pendingConnectionsRender:null, LLDP_STATUS_PRIORITY:{},
        currentFilter:'ALL', rowConnectionMap, flushPendingConnectionsRender(){},
        deviceAliasLc:{}, portAliasLc:{}, p2pNamesOn:true,
        selectedDevices:[], currentFilter:'ALL',
        updateSummaryCards(){}, setupSummaryCardEvents(){}, populateDeviceList(){}, initDeviceSearch(){},
        renderConnectionsTable(rows) {
            f.rows = rows;
            for (const record of rows) {
                const row = element();
                rowConnectionMap.set(row,record);
                get('lldp-data').append(row);
            }
        },
        setLastUpdated(){}, showFallbackContent:err=>{f.error=err;}
    });
    vm.runInContext(read('wiring-report.js') +
        between(html,"let p2pDesignStatus = 'loading';",'function escHtml(v)') +
        between(html,'function parseAndDisplayLLDPData(data)','function showFallbackContent(error)') +
        between(html,'const lldpSession =','// Generic table sorting functionality') +
        between(html,'function renderedConnectionsInTableOrder()','// ===== Device Search Functions =====') +
        "p2pDesignStatus = 'absent'; deviceLocationsStatus = 'ready';",ctx);
    if (settings.deferLoad) return f;
    await ctx.loadLLDPData();
    assert.equal(get('download-csv').disabled,!!settings.failed);
    ctx.downloadCSV();
    return f;
}

async function matrix(settings) {
    const f = frame(settings), {ctx,get} = f;
    ctx.NFACablingMatrix = {init:api=>({
        refresh() { f.rows = api.rows(); api.onDraw(f.rows.length); }, exportRows:api.rows
    })};
    vm.runInContext(read('wiring-report.js') + between(read('matrix.html'),"'use strict';",'</script>'),ctx);
    await settle();
    get('cm-export').onclick();
    return f;
}

for (const load of [results,matrix]) {
    test(load.name+' scopes local LLDP ports before rendering and bypasses tracking in Cable Check',async ()=>{
        const view = await load({});
        assert.deepEqual(Array.from(view.rows,r=>r.localDevice),['LEAF-A']);
        assert.deepEqual(view.events,['nfa-scope-ready']);
        assert.equal(view.tracking(),1);
        if (load === results) assert.equal(view.ctx.totalConnections,1);
        assert.deepEqual(view.exports[0].trim().split('\r\n').slice(1).map(s=>s.split(',')[0]),['LEAF-A']);
        const cable = await load({cable:true});
        assert.equal(cable.tracking(),0);
        assert.equal(cable.rows.length,4);
        assert.equal((await load({scope:{plane:'EW-P9'}})).rows.length,0);
        const error = await load({failed:true});
        assert.equal(error.rows,undefined);
        assert.equal(error.exports.length,0);
        assert.deepEqual(error.events,['nfa-scope-ready']);
    });
}

test('BMC scopes the reporting switch before counting, device options and CSV and clears a failed refresh', async ()=>{
    const {ctx,get,exports} = frame();
    const shared = createRequire(import.meta.url)('../html/css/bmc.js');
    get('bmc-table').parentElement = {after(){}};
    get('bmc-table').tBodies = [get('bmc-rows')];
    const rows = devices.map(({hostname},i)=>({switch:hostname,port:'swp1',hostname:'server-'+i,status:i ? 'PORT_DOWN':'MATCH'}));
    vm.runInContext(read('css/bmc-results.js'),ctx);
    await ctx.NFABMCResults.initResults({...shared, apiRequest:async()=>({rows}),download:(_,csv)=>exports.push(csv)});
    assert.equal(get('bmc-total').textContent,1);
    assert.equal(get('bmc-match').textContent,1);
    assert.equal(get('bmc-problem').textContent,0);
    assert.deepEqual(get('deviceSearch').children.flatMap(group=>group.children.map(o=>o.value)),['leaf-a','server-0']);
    get('bmc-export').click();
    assert.match(exports[0],/leaf-a/);
    assert.doesNotMatch(exports[0],/leaf-[b-d]/);
    ctx.fetch = async()=>{throw new Error('offline');};
    await get('bmc-refresh').click();
    assert.equal(get('bmc-export').disabled,true);
    assert.equal(get('bmc-rows').rows.length,0);
    assert.equal(get('bmc-total').textContent,0);
    assert.match(get('bmc-error').textContent,/offline/);
});

test('transceiver scope works before or after the inventory and prevents truncated exports',async ()=>{
    for (const scopeFirst of [true,false]) {
        const {ctx,get} = frame(), modules = [];
        for (let i=1; i<=501; i++) {
            modules.push({device:'LEAF-A', port:'swp'+i, part_number:'PN1', fw_version:'v1'});
        }
        modules.push({device:'LEAF-C', port:'swp1', part_number:'PN1', fw_version:'v2'});
        ctx.fetch = async()=>({json:async()=>({modules})});
        const queued = new Map();
        ctx.requestAnimationFrame = fn=>{queued.set(fn,fn);return fn;};
        ctx.cancelAnimationFrame = fn=>queued.delete(fn);
        vm.runInContext(between(read('transceiver.html'),'let allModules = [];','</script>'),ctx);
        const apply = () => ctx.nfaScopeTransceivers(new Set(['leaf-a']));
        if (scopeFirst) apply();
        await ctx.loadData();
        if (!scopeFirst) apply();
        assert.equal(get('total-ports').textContent,501);
        assert.equal(get('mixed-fw').textContent,0);
        assert.equal(get('download-csv').disabled,true);
        for (const fn of queued.values()) fn();
        assert.equal(get('download-csv').disabled,false);
        assert.doesNotMatch(get('module-table').innerHTML,/LEAF-C/);
        assert.equal(ctx.nfaTransceiverFields({dataset:{idx:'500'}})[0],'LEAF-A');
    }
});

test('late opening LLDP success or failure cannot replace a completed check or reopen CSV', async () => {
    for (const staleError of [false, true]) {
        const f = await results({deferLoad:true}), {ctx,get} = f;
        let settleOld, count = 0;
        const real = ctx.fetch;
        const header = '=== leaf-a ===\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n';
        const old = 'Created on 2026-12-20 01-00-00\n' + header + 'swp1 Pass gpu-old eth1 gpu-old eth1 UP\n';
        const fresh = 'Created on 2026-12-20 01-01-00\n' + header + 'swp1 Fail gpu-old eth1 None None DOWN\n';
        const times = [];
        ctx.setLastUpdated = value => times.push(value);
        ctx.fetch = async url => {
            if (!url.endsWith('lldp_results.ini')) return real(url);
            const opening = ++count === 1;
            return {ok:true, text:() => opening ? new Promise((resolve,reject) => {
                settleOld = () => staleError ? reject(new Error('timeout')) : resolve(old);
            }) : Promise.resolve(fresh)};
        };
        const pending = ctx.loadLLDPData();
        await settle();
        await ctx.loadLLDPData();
        settleOld();
        await pending;
        ctx.downloadCSV();
        assert.equal(f.error,undefined);
        assert.equal(get('download-csv').disabled,false);
        assert.equal(f.rows.length,1);
        assert.match(f.exports[0],/,DOWN,.*FAILED/);
        assert.doesNotMatch(f.exports[0],/SUCCESS/);
        assert.deepEqual(times,['2026-12-20 01-01-00']);
        assert.deepEqual(f.events,['nfa-scope-ready']);
    }
});

test('a resumed LLDP check inherits the Matrix filter before the opening request completes', async () => {
    const {ctx} = frame({cable:true});
    const selection = {devices:['leaf-a'],card:'FAILED'};
    let onLoad, snapshot;
    Object.assign(ctx, {
        addEventListener:(_event,fn)=>{onLoad=fn;},
        takeWiringSelection:()=>selection, STATUS_FILTERS:{FAILED:{}},
        selectedDevices:[], currentFilter:'ALL', deviceSearchActive:false,
        updateP2pToggleUI(){}, initTableSorting(){}, loadDisplayAliases:async()=>{},
        loadLLDPData:()=>new Promise(()=>{}), loadP2pDesign(){}, loadDeviceLocations(){}, loadTransceiverInventory(){},
        lldpJob:{retrackStored(){snapshot={devices:ctx.selectedDevices,card:ctx.currentFilter};}}
    });
    vm.runInContext(between(read('lldp.html'),"window.addEventListener('load', function()", '// ===== Topology Editor Functions'),ctx);
    onLoad();
    await settle();
    assert.deepEqual(snapshot,selection);
    assert.equal(ctx.deviceSearchActive,true);
});

test('conflicting rack mapping overrides P2P fallback in Matrix tray groups',async()=>{
    const {ctx,get} = frame({cable:true});
    const matrix = createRequire(import.meta.url)('../html/cabling-matrix.js');
    const connections = [1,2].map(i=>({source_name:'leaf-a',source_port:'swp'+i,dest_name:'gpu-0'+i,
        dest_port:'eth1',dest_rack:'R1',dest_ru:String(i),compute_tray_id:'TRAY1'}));
    const text = 'Created on 2026-01-01 00-00-00\n=== leaf-a ===\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n' +
        connections.map(c=>c.source_port+' Fail '+c.dest_name+' eth1 '+c.dest_name+' eth2 UP\n').join('');
    let conflicts = [{hostname:'GPU-01'}], links, outage = false;
    ctx.fetch = async path=>({ok:!(outage && path.includes('device-locations')),headers:{get:()=>''},text:async()=>text,json:async()=>
        path.includes('active-design') ? {success:true,design:{connections}} :
        path.includes('device-locations') ? {success:true,locations:{},conflicts} : {}});
    ctx.NFACablingMatrix = {init:api=>({refresh() {
        links = matrix.buildLinks(api.rows(),{rackFor:api.rack,designFor:api.design});
    }})};
    vm.runInContext(read('wiring-report.js') + between(read('matrix.html'),"'use strict';",'</script>'),ctx);
    await settle();
    const trays = () => matrix.groups(links).filter(g=>g.kind==='Compute tray');
    assert.ok(links,get('cm-status').textContent);
    assert.equal(links[0].rack,'');
    assert.deepEqual(links[0].locationConflicts,['gpu-01']);
    assert.deepEqual(trays().map(g=>[g.label,g.wrong]),[['R1 / TRAY1',1]]);
    outage = true;
    await get('cm-refresh').onclick();
    assert.equal(links.length,2);
    assert.deepEqual(trays(),[]);
    assert.equal(links[0].rack,'');
    assert.equal(get('cm-status').hidden,false);
    assert.match(get('cm-status').textContent,/locations unavailable/i);
    outage = false;
    await get('cm-refresh').onclick();
    assert.deepEqual(trays().map(g=>[g.label,g.wrong]),[['R1 / TRAY1',1]]);
    assert.equal(get('cm-status').hidden,true);
    conflicts = [];
    await get('cm-refresh').onclick();
    assert.deepEqual(trays().map(g=>[g.label,g.wrong]),[['R1 / TRAY1',2]]);
});

test('BMC preserves a missing host until explicitly cleared and never exports unrelated mappings', async()=>{
    const {ctx,get,exports} = frame();
    const shared = createRequire(import.meta.url)('../html/css/bmc.js');
    get('bmc-table').parentElement = {after(){}};
    get('bmc-table').tBodies = [get('bmc-rows')];
    let rows = [0,1].map(i=>({switch:'leaf-a',port:'swp'+(i+1),hostname:'server-'+i,status:'MATCH'}));
    vm.runInContext(read('css/bmc-results.js'),ctx);
    await ctx.NFABMCResults.initResults({...shared, apiRequest:async()=>({rows}),download:(_,csv)=>exports.push(csv)});
    const picker = get('deviceSearch');
    picker.selectedOptions = [{value:'server-0'}];
    picker.change();
    get('bmc-export').click();
    assert.match(exports[0],/server-0/);
    rows = rows.slice(1);
    await get('bmc-refresh').click();
    const selected = picker.children.flatMap(group=>group.children).filter(option=>option.selected);
    assert.deepEqual(selected.map(o=>o.value),['server-0']);
    assert.match(selected[0].text,/not in report/);
    assert.equal(get('bmc-rows').rows.length,0);
    assert.equal(get('bmc-export').disabled,true);
    get('bmc-export').click();
    assert.equal(exports.length,1);
    get('clearSearchBtn').click();
    get('bmc-export').click();
    assert.match(exports[1],/server-1/);
});

test('BMC readiness and export work while optional aliases are pending', async()=>{
    const {ctx,get,exports} = frame();
    const shared = createRequire(import.meta.url)('../html/css/bmc.js');
    get('bmc-table').parentElement = {after(){}};
    get('bmc-table').tBodies = [get('bmc-rows')];
    const rows = [{switch:'leaf-a',port:'swp1',hostname:'server-0',status:'MATCH'}];
    const real = ctx.fetch;
    let finishAliases, ready = false;
    ctx.fetch = path => path === '/display-aliases.json' ? new Promise(resolve=>{finishAliases=resolve;}) : real(path);
    vm.runInContext(read('css/bmc-results.js'),ctx);
    const init = ctx.NFABMCResults.initResults({...shared,apiRequest:async()=>({rows}),download:(_,csv)=>exports.push(csv)})
        .then(()=>{ready=true;});
    await settle();
    assert.equal(ready,true);
    get('bmc-export').click();
    assert.match(exports[0],/server-0/);
    finishAliases({ok:true,json:async()=>({devices:{'server-0':'Host-A'}})});
    await init;
    await settle();
    get('bmc-export').click();
    assert.match(exports[1],/Host-A/);
});
