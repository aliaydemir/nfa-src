import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = file => fs.readFileSync(new URL('../html/' + file, import.meta.url), 'utf8');
const page = read('provision.html');
const start = page.indexOf('// ===================== GLOBAL STATE');
const provision = page.slice(start, page.indexOf('</script>', start));
const library = read('css/analysis-scope.js');
const link = '?tab=handover&fabric=EW&plane=EW-P2&state=commissioning';
const devices = [
    {hostname: 'leaf-1', role: 'compute_p1_leaf'},
    {hostname: 'leaf-2', role: 'compute_p2_leaf', ip: '192.0.2.2'},
    {hostname: 'spine-2', role: 'compute_p2_spine'},
    {hostname: 'leaf-3', role: 'compute_p2_leaf'},
    {hostname: 'other', role: 'ns_leaf'},
];
const settle = () => new Promise(resolve => setImmediate(resolve));

// Run the real auth gate, tab handler, scope library and tracking code. Only
// unrelated Provision startup tasks, the network and browser DOM are stubbed.
function harness({search = link, admin = true} = {}) {
    const elements = new Map(), requests = [], events = [];
    let ready;
    function el(id) {
        if (!elements.has(id)) elements.set(id, {
            value: '', style: {}, dataset: {}, classes: new Set(),
            classList: {add: key => el(id).classes.add(key), remove: key => el(id).classes.delete(key)},
            addEventListener(name, callback) { this[name] = callback; },
            replaceChildren(...options) { this.options = options; },
            add(option) { this.options.push(option); },
        });
        return elements.get(id);
    }
    const tab = el('handoverButton');
    tab.dataset.tab = 'handover';
    const ctx = vm.createContext({
        document: {
            body: {}, getElementById: el,
            addEventListener(name, callback) { if (name === 'DOMContentLoaded') ready = callback; },
            querySelectorAll: selector => selector === '.tab-btn' ? [tab] : [],
            querySelector: selector => selector === '.tab-btn[data-tab="handover"]' ? tab : null,
        },
        window: {
            addEventListener() {}, location: {search},
            parent: {dispatchEvent: event => events.push(event.type)},
        },
        NFAAuth: {check: async () => true, isAdmin: () => admin},
        URLSearchParams, Event, setTimeout() {}, setInterval() {},
        Option: class {constructor(text, value) { Object.assign(this, {text, value}); }},
    });
    vm.runInContext(library, ctx);
    vm.runInContext(provision, ctx);
    for (const fn of ['loadDiscoverySettings', 'loadDiscoveryCache', 'checkExpiredDeployments',
        'loadGeneratedConfigs', 'loadDeviceList', 'loadKnownRoles', 'checkDHCPStatus', 'showToast']) {
        ctx[fn] = () => {};
    }
    let handedOver = ['leaf-3'];
    ctx.apiCall = async (action, payload) => {
        requests.push({action, payload});
        if (action === 'save-tracking') handedOver = payload.handed_over_switches;
        return {success: true, devices, revision: 'rev', handed_over_switches: handedOver};
    };
    const names = () => Array.from(ctx.filteredTrackingDevices(), d => d.hostname);
    return {ctx, el, requests, events, names, open: ctx.window.openHandoverScope,
        async init() { await ready(); await settle(); }};
}

test('admin link opens only the requested group without selecting or saving switches', async () => {
    const h = harness();
    await h.init();
    assert.ok(h.el('tab-handover').classes.has('active'));
    assert.deepEqual(h.names(), ['leaf-2', 'spine-2']);
    assert.deepEqual(h.el('trackingFabricFilter').options.map(o => o.text), ['All fabrics', 'Compute (EW)', 'NS']);
    assert.deepEqual(h.el('trackingPlaneFilter').options.map(o => o.value), ['all', 'EW-P1', 'EW-P2']);
    assert.equal(h.el('trackingStatTotal').textContent, 3);
    assert.equal(h.el('trackingStatCommissioning').textContent, 2);
    assert.equal(h.el('trackingStatHandedOver').textContent, 1);
    assert.equal(h.el('trackingStatSelected').textContent, 0);
    assert.equal(h.el('handoverSelectAll').disabled, false);
    assert.deepEqual(h.requests.map(r => r.action), ['get-tracking']);
    assert.deepEqual(h.events, []);
});

test('a non-admin cannot open Handover via URL, queued request or existing frame', async () => {
    const h = harness({admin: false});
    h.open({fabric: 'NS'});
    await h.init();
    assert.equal(h.open({fabric: 'EW'}), false);
    assert.match(h.ctx.document.body.innerHTML, /Access denied/);
    assert.deepEqual(h.requests, []);
});

test('a delayed tracking response uses the most recent frame request without a second load', async () => {
    const h = harness();
    const request = h.ctx.apiCall;
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    h.ctx.apiCall = async action => { const data = await request(action); await pending; return data; };
    await h.init();
    h.open({fabric: 'EW', plane: 'EW-P1'});
    release();
    await settle();
    assert.deepEqual(h.names(), ['leaf-1']);
    assert.equal(h.requests.length, 1);
    assert.equal(h.el('trackingStatSelected').textContent, 0);
    // The name of a scope goes into the search box, where it can be seen and changed.
    h.open({name: 'SPINE'});
    await settle();
    assert.equal(h.el('trackingSearch').value, 'SPINE');
    assert.deepEqual(h.names(), ['spine-2']);
    h.open({fabric: 'NS'});
    assert.equal(h.el('trackingSearch').value, '');
});

test('the name of a scope stays in the box and means the hostname', async () => {
    const h = harness({search: '?tab=handover&fabric=all&plane=all&state=all&name=leaf'});
    // The page empties the search boxes that nobody has touched, 0.2 and 0.8 seconds after it has opened:
    // "8 of 55" became "55 of 55", and Select All Filtered took them all
    const box = h.el('trackingSearch'), timers = [], listed = h.ctx.document.querySelectorAll;
    box.readOnly = true;
    h.ctx.document.querySelectorAll = selector => (selector.includes('search-filter') ? [box] : listed(selector));
    h.ctx.setTimeout = callback => { timers.push(callback); };
    devices.push({hostname: 'gate-1', ip: '192.0.2.99', role: 'leaf', fabric: 'NS', plane: 'NS', state: 'commissioning'});
    try {
        await h.init();
        timers.forEach(callback => callback());
        assert.equal(box.value, 'leaf');
        // gate-1 has the role leaf: a search finds it, the scope does not
        assert.deepEqual(h.names(), ['leaf-1', 'leaf-2', 'leaf-3']);
        box.value = 'lea';
        assert.deepEqual(h.names(), ['gate-1', 'leaf-1', 'leaf-2', 'leaf-3', 'other']);
        box.value = 'leaf';
        h.open({fabric: 'NS', name: ''});
        await settle();
        assert.deepEqual([box.value, h.names()], ['', ['other']]);
    } finally {
        devices.pop();
    }
});

// The scope "pod2" stood in the box and listed two switches; one letter more, and there was none
test('a display name is found while it is typed on', async () => {
    const h = harness({search: '?tab=handover&fabric=all&plane=all&state=all&name=pod2'});
    h.ctx.fetch = async () => ({ok: true, json: async () => ({devices: {'leaf-1': 'POD2-A', 'leaf-2': 'POD2-B', other: 'pod1'}})});
    await h.init();
    await settle();
    const box = h.el('trackingSearch');
    assert.deepEqual([box.value, h.names()], ['pod2', ['leaf-1', 'leaf-2']]);
    for (const [typed, found] of [['pod2-', ['leaf-1', 'leaf-2']], ['POD2-b', ['leaf-2']], ['pod', ['leaf-1', 'leaf-2', 'other']], ['leaf-3', ['leaf-3']], ['pod3', []]]) {
        box.value = typed;
        assert.deepEqual(h.names(), found, typed);
    }
});

test('missing scope script cannot open an unfiltered Handover table', async () => {
    const h = harness();
    delete h.ctx.window.NFAAnalysisScope;
    await h.init();
    assert.match(h.el('handoverBody').innerHTML, /filters could not load/);
    assert.deepEqual(h.requests, []);
});

test('frame navigation preserves edits and existing selections, including while authentication is pending', async () => {
    const h = harness();
    h.open({fabric: 'NS'});
    await h.init();
    assert.deepEqual(h.names(), ['other']);
    h.ctx.selectAllTrackingFiltered(true);
    h.el('trackingPasteHostnames').value = 'leaf-1';
    h.el('ztpEditor').value = 'local changes';
    vm.runInContext('bindingsModified = true;', h.ctx);
    assert.ok(h.open({fabric: 'EW', plane: 'EW-P9'}));
    await settle();
    assert.deepEqual(h.names(), []);
    assert.equal(h.el('btnTrackingSelectFiltered').disabled, true);
    assert.match(h.el('trackingListInfo').textContent, /1 selected outside/);
    assert.equal(h.el('trackingPasteHostnames').value, 'leaf-1');
    assert.equal(h.el('ztpEditor').value, 'local changes');
    assert.equal(vm.runInContext('bindingsModified', h.ctx), true);
    assert.deepEqual(h.requests.map(r => r.action), ['get-tracking','get-tracking']);
});

test('fabric, plane, status, role and search compose for Select All Filtered and explicit confirmation', async () => {
    const h = harness();
    await h.init();
    h.el('trackingRoleFilter').value = 'compute_p2_leaf';
    assert.deepEqual(h.names(), ['leaf-2']);
    h.el('trackingSearch').value = '192.0.2.9';
    assert.deepEqual(h.names(), []);
    h.el('trackingSearch').value = '192.0.2.2';
    h.ctx.selectAllTrackingFiltered(true);
    h.open({fabric: 'NS'});
    await settle();
    h.ctx.previewTrackingMove('handed_over');
    assert.match(h.el('trackingPreviewSummary').innerHTML, /1 outside/);
    assert.equal(h.el('trackingPreviewList').textContent, 'leaf-2');
    assert.deepEqual(h.requests.map(r => r.action), ['get-tracking','get-tracking']);
    await h.ctx.saveTrackingMove();
    assert.equal(h.requests[2].action, 'save-tracking');
    assert.deepEqual(Array.from(h.requests[2].payload.handed_over_switches), ['leaf-2', 'leaf-3']);
    assert.deepEqual(h.events, ['nfa-handover-changed']);
    assert.deepEqual(h.names(), ['other']);
    h.open({fabric: 'EW', plane: 'EW-P2', state: 'handed_over'});
    await settle();
    assert.deepEqual(h.names(), ['leaf-2', 'leaf-3']);
    h.el('trackingFabricFilter').value = 'NS';
    h.ctx.changeTrackingFabric();
    assert.equal(h.el('trackingPlaneFilter').value, 'all');
    assert.equal(h.el('trackingPlaneFilter').hidden, true);
    assert.deepEqual(h.names(), []);
    h.ctx.setTrackingStateFilter('all');
    assert.deepEqual(h.names(), ['other']);
});

test('Manage Handover refreshes an existing table after another admin moves a switch', async () => {
    const h = harness();
    await h.init();
    assert.deepEqual(h.names(), ['leaf-2', 'spine-2']);
    h.ctx.apiCall = async () => ({success:true, devices, revision:'rev2', handed_over_switches:['leaf-2', 'leaf-3']});
    h.open({fabric:'EW', plane:'EW-P2', state:'commissioning'});
    await settle();
    assert.deepEqual(h.names(), ['spine-2']);
    assert.equal(vm.runInContext('trackingRevision', h.ctx), 'rev2');
});

test('Handover looks for changes whenever its tab opens, and its list stays usable meanwhile', async () => {
    const h = harness({search: '?tab=handover'});
    await h.init();
    h.ctx.toggleTrackingSelection('leaf-2', true);
    let list = devices, drawn = 0, answer;
    const {renderTracking} = h.ctx;
    h.ctx.renderTracking = () => { drawn++; return renderTracking(); };
    h.ctx.apiCall = async () => { await new Promise(resolve => { answer = resolve; }); return {success: true, devices: list, revision: 'rev', handed_over_switches: ['leaf-3']}; };
    // A colleague added a switch in another tab
    for (const [next, redrawn] of [[devices, 0], [[...devices, {hostname: 'leaf-9', role: 'compute_p2_leaf'}], 1], [devices, 1]]) {
        list = next;
        drawn = 0;
        h.ctx.onTabSwitch('handover');
        await settle();
        assert.equal(h.el('btnTrackingSelectFiltered').disabled, false);
        assert.doesNotMatch(h.el('handoverBody').innerHTML, /Loading/);
        answer();
        await settle(); await settle();
        assert.deepEqual([drawn, h.names().includes('leaf-9')], [redrawn, next.length > devices.length]);
        assert.equal(vm.runInContext('[...trackingSelected].join()', h.ctx), 'leaf-2');
    }
    // No answer: the list that is there stays
    h.ctx.apiCall = async () => ({success: false, error: 'busy'});
    h.ctx.onTabSwitch('handover');
    await settle();
    assert.equal(h.names().length, devices.length);
});

test('failed Handover refresh leaves old rows and selections unavailable until a valid response', async () => {
    const h = harness();
    await h.init();
    h.ctx.selectAllTrackingFiltered(true);
    const original = h.ctx.apiCall;
    for (const failed of [{success:false, error:'Temporary failure'}, null,
                           {success:true, devices}, {success:true, revision:'stale'}]) {
        h.ctx.apiCall = async () => failed;
        await h.ctx.loadTracking(true);
        h.ctx.selectAllTrackingFiltered(true);
        h.ctx.toggleTrackingSelection('leaf-2', true);
        h.ctx.previewTrackingMove('handed_over');
        assert.match(h.el('handoverBody').innerHTML, /Error/);
        assert.deepEqual(h.names(), []);
        for (const key of ['btnTrackingSelectFiltered','handoverSelectAll','btnTrackingPaste',
                           'btnMoveToHandedOver','btnMoveToCommissioning']) {
            assert.equal(h.el(key).disabled, true, key);
        }
        assert.equal(h.el('btnTrackingRefresh').disabled, false);
        assert.equal(h.el('trackingStatTotal').textContent, '—');
        assert.equal(vm.runInContext('trackingSelected.size', h.ctx), 0);
    }
    h.ctx.apiCall = original;
    await h.ctx.loadTracking(true);
    assert.equal(h.el('btnTrackingSelectFiltered').disabled, false);
    assert.deepEqual(h.names(), ['leaf-2', 'spine-2']);
});

test('opening another scope invalidates the old preview and requires explicit confirmation', async () => {
    const h = harness();
    await h.init();
    h.ctx.toggleTrackingSelection('leaf-2', true);
    h.ctx.previewTrackingMove('handed_over');
    assert.equal(h.el('trackingPreviewModal').style.display, 'flex');
    h.open({fabric:'NS'});
    await settle();
    assert.deepEqual(h.names(), ['other']);
    assert.equal(h.el('trackingPreviewModal').style.display, 'none');
    assert.equal(h.el('btnConfirmTrackingMove').disabled, true);
    assert.equal(h.el('trackingPreviewList').textContent, '');
    await h.ctx.saveTrackingMove();
    assert.deepEqual(h.requests.map(r => r.action), ['get-tracking','get-tracking']);
    h.ctx.previewTrackingMove('handed_over');
    assert.equal(h.el('btnConfirmTrackingMove').disabled, false);
    assert.equal(h.el('trackingPreviewList').textContent, 'leaf-2');
    assert.match(h.el('trackingPreviewSummary').innerHTML, /1 outside/);
});

test('a new shell preview wins over a slow in-flight Handover read', async () => {
    const h = harness();
    let release;
    h.ctx.apiCall = async () => new Promise(resolve => { release = resolve; });
    await h.init();
    h.ctx.apiCall = async () => ({success:true, devices, revision:'new', handed_over_switches:['leaf-2','leaf-3']});
    h.open({fabric:'EW', plane:'EW-P2', state:'commissioning'}, {refresh:true});
    await settle();
    release({success:true, devices, revision:'old', handed_over_switches:['leaf-3']});
    await settle();
    assert.deepEqual(h.names(), ['spine-2']);
    assert.equal(vm.runInContext('trackingRevision', h.ctx), 'new');
});

test('Handover uses full DNS names ignoring case and one final dot but keeps inventory spelling', async () => {
    const h = harness();
    await h.init();
    await h.ctx.applyTrackingPayload({
        devices:[{hostname:'leaf-01.'}, {hostname:'leaf-02'}, {hostname:'leaf.a.test.'}, {hostname:'leaf.b.test'}],
        handed_over_switches:['LEAF.A.TEST'],
        switches:{'Leaf.A.Test':{changed_by:'operator'}},
    });
    h.el('trackingPasteHostnames').value = 'LEAF-01 leaf-02. LEAF.A.TEST leaf.a.test. leaf.b.test..';
    h.ctx.selectPastedTrackingHostnames();
    assert.deepEqual(Array.from(vm.runInContext('trackingSelected', h.ctx)), ['leaf-01.', 'leaf-02', 'leaf.a.test.']);
    const devices = vm.runInContext('trackingDevices', h.ctx);
    const device = devices.find(d => d.hostname === 'leaf.a.test.');
    assert.equal(device.state, 'handed_over');
    assert.equal(device.changed_by, 'operator');
    assert.equal(devices.find(d => d.hostname === 'leaf.b.test').state, 'commissioning');
    assert.equal(h.requests.some(r => r.action === 'save-tracking'), false);
});
