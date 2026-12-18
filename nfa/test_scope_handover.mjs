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
    ctx.apiCall = async (action, payload) => {
        requests.push({action, payload});
        return {success: true, devices, revision: 'rev', handed_over_switches: payload?.handed_over_switches || ['leaf-3']};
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
    assert.deepEqual(h.names(), []);
    assert.equal(h.el('btnTrackingSelectFiltered').disabled, true);
    assert.match(h.el('trackingListInfo').textContent, /1 selected outside/);
    assert.equal(h.el('trackingPasteHostnames').value, 'leaf-1');
    assert.equal(h.el('ztpEditor').value, 'local changes');
    assert.equal(vm.runInContext('bindingsModified', h.ctx), true);
    assert.equal(h.requests.length, 1);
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
    h.ctx.previewTrackingMove('handed_over');
    assert.match(h.el('trackingPreviewSummary').innerHTML, /1 outside/);
    assert.equal(h.el('trackingPreviewList').textContent, 'leaf-2');
    assert.equal(h.requests.length, 1);
    await h.ctx.saveTrackingMove();
    assert.equal(h.requests[1].action, 'save-tracking');
    assert.deepEqual(Array.from(h.requests[1].payload.handed_over_switches), ['leaf-2', 'leaf-3']);
    assert.deepEqual(h.events, ['nfa-handover-changed']);
    assert.deepEqual(h.names(), ['other']);
    h.open({fabric: 'EW', plane: 'EW-P2', state: 'handed_over'});
    assert.deepEqual(h.names(), ['leaf-2', 'leaf-3']);
    h.el('trackingFabricFilter').value = 'NS';
    h.ctx.changeTrackingFabric();
    assert.equal(h.el('trackingPlaneFilter').value, 'all');
    assert.equal(h.el('trackingPlaneFilter').hidden, true);
    assert.deepEqual(h.names(), []);
    h.ctx.setTrackingStateFilter('all');
    assert.deepEqual(h.names(), ['other']);
});
