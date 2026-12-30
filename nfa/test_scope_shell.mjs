import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = file => readFileSync(new URL('../html/' + file, import.meta.url), 'utf8');
const index = read('index.html');
const shell = index.slice(index.indexOf('const LIFECYCLE_SCOPED_REPORTS'), index.indexOf('async function initAuth'));
const devices = [
    {hostname: 'a', role: 'compute_p2_leaf', state: 'commissioning'},
    {hostname: 'b', role: 'compute_p1_spine', state: 'handed_over'},
    {hostname: 'c', role: 'oob_tor', state: 'commissioning'}
];

async function mount({admin = true, pathname = '/start.html', offline = false} = {}) {
    const elements = new Map(), storage = new Map(), visits = [];
    const element = () => ({
        children: [], hidden: false, textContent: '', style: {}, dataset: {}, focus() {},
        classList: {contains: () => false, toggle() {}},
        setAttribute(name, value) { this[name] = value; },
        removeAttribute(name) { delete this[name]; },
        addEventListener(name, callback) { this['on' + name] = callback; },
        showModal() { this.open = true; }, close() { this.open = false; },
        replaceChildren() { this.children = []; },
        append(child) { this.children.push(child); },
        querySelector() { return this.children.find(x => x['aria-pressed'] === 'true'); }
    });
    const el = key => {
        if (!elements.has(key)) elements.set(key, element());
        return elements.get(key);
    };
    el('tracking-view-button').hidden = el('scope-manage').hidden = el('scope-progress').hidden = true;
    const frame = el('content-iframe');
    frame.contentWindow = {location: {pathname, reload: () => visits.push('reload')},
        openHandoverScope: value => visits.push({...value}), addEventListener() {}};
    frame.contentDocument = {head: {appendChild: item => visits.push(item.src)}, documentElement: {dataset: {}},
        getElementById: () => null, createElement: element, addEventListener() {}};
    const ctx = vm.createContext({
        window: null, document: {getElementById: el, createElement: element, activeElement: {closest: () => null},
            querySelector: () => el('provision'), querySelectorAll: () => []},
        NFAAuth: {isAdmin: () => admin}, sessionStorage: {
            getItem: k => storage.get(k) ?? null, setItem: (k,v) => storage.set(k,v)
        },
        addEventListener() {}, AbortController, URLSearchParams, setTimeout() {}, clearTimeout() {},
        fetch: async () => ({ok: !offline, json: async () => ({success: true, devices})})
    });
    ctx.window = ctx;
    vm.runInContext(read('css/analysis-scope.js') + '\n' + shell + '\n' + read('css/analysis-scope-dialog.js'), ctx);
    ctx.addTrackingViewControl();
    await new Promise(resolve => setImmediate(resolve));
    const click = key => el(key).onclick({preventDefault() {}});
    const choose = (key, label) => el('scope-' + key).children.find(button => button.textContent === label).onclick();
    return {el, ctx, visits, frame, click, choose, api: ctx.NFAAnalysisScope, open: () => click('tracking-view-button')};
}

test('the login page in the frame is no report and is not filtered', async () => {
    const h = await mount({pathname: '/monitor-results/ber-analysis.html'});
    h.api.save({fabric: 'EW'});
    h.frame.contentDocument.getElementById = id => (id === 'login-btn' ? {} : null);
    vm.runInContext('installLifecycleScope()', h.ctx);
    assert.equal(h.el('scope-progress').hidden, true);
    assert.deepEqual(h.visits, []);
    h.frame.contentDocument.getElementById = () => null;
    vm.runInContext('installLifecycleScope()', h.ctx);
    assert.match(h.visits[0], /^\/lifecycle-scope\.js/);
});

test('the page of the address is covered before it is loaded when a scope is active', async () => {
    const cover = index.slice(index.indexOf('        if (scopedReportPath(new URL('), index.indexOf('        // Add active state management'));
    const covered = async (page, scope) => {
        const h = await mount();
        h.api.save(scope);
        h.ctx.URL = URL;
        h.ctx.location = {origin: 'http://nfa.example'};
        h.ctx.pageInAddress = () => page;
        vm.runInContext(cover, h.ctx);
        return !h.el('scope-progress').hidden;
    };
    const compute = {fabric: 'ew', plane: '', state: ''};
    assert.equal(await covered('/monitor-results/ber-analysis.html', compute), true);
    assert.equal(await covered('/monitor-results/ber-analysis.html', {}), false);
    assert.equal(await covered('/start.html', compute), false);
});

test('draft counts, plane reset and Cancel do not change the applied report scope', async () => {
    const h = await mount({pathname:'/matrix.html'});
    h.open();
    h.choose('fabric','Compute (EW)');
    h.choose('plane','EW-P2');
    h.choose('state','Handed Over');
    assert.equal(h.el('scope-count').textContent, '0 / 3');
    assert.equal(h.el('scope-apply').disabled, false);
    h.click('scope-apply');
    assert.equal(h.el('tracking-view-current').textContent, 'EW-P2 · Handed Over');
    assert.equal(h.el('tracking-view-total').textContent, '0/3');
    assert.deepEqual(h.visits, ['reload']);
    h.open();
    h.choose('fabric','OOB');
    assert.equal(h.el('scope-planes').hidden, true);
    h.choose('state','All statuses');
    assert.equal(h.el('scope-count').textContent, '1 / 3');
    h.click('scope-reset');
    assert.equal(h.el('scope-count').textContent, '3 / 3');
    h.click('scope-cancel');
    assert.equal(h.api.read().plane, 'EW-P2');
    assert.deepEqual(h.visits, ['reload']);
});

test('Manage Handover carries the draft without applying it, including in an existing editor', async () => {
    const h = await mount();
    h.open();
    h.choose('fabric','Compute (EW)');
    h.choose('plane','EW-P2');
    h.click('scope-manage');
    assert.equal(h.frame.src,'provision.html?tab=handover&fabric=EW&plane=EW-P2&state=all');
    assert.equal(h.api.active(h.api.read()),false);
    h.frame.contentWindow.location.pathname = '/provision.html';
    h.open();
    h.choose('fabric','OOB');
    h.click('scope-manage');
    assert.deepEqual(h.visits,[{fabric:'OOB',plane:'all',state:'all'}]);
    assert.equal(h.api.active(h.api.read()),false);
});

test('a part of the name narrows every count, is applied with Enter and goes to Handover', async () => {
    const h = await mount({pathname: '/monitor-results/ber-analysis.html'});
    const type = value => { h.el('scope-name').value = value; h.el('scope-name').oninput({target: h.el('scope-name')}); };
    h.open();
    assert.equal(h.el('scope-name').value, '');
    type('B');
    assert.equal(h.el('scope-count').textContent, '1 / 3');
    assert.equal(h.el('scope-explain').textContent, '“B”');
    // The counts of the choices are those of this name, too.
    const counts = field => Object.fromEntries(h.el('scope-' + field).children.map(b => [b.textContent, b.children[0].textContent]));
    assert.deepEqual(counts('fabric'), {'All': 1, 'Compute (EW)': 1, OOB: 0});
    h.choose('fabric', 'Compute (EW)');
    assert.deepEqual(counts('plane'), {'All planes': 1, 'EW-P1': 1, 'EW-P2': 0});
    // Another letter does not take the blank or the focus away: the box is not written.
    type('b ');
    assert.equal(h.el('scope-name').value, 'b ');
    h.click('scope-manage');
    assert.equal(h.frame.src, 'provision.html?tab=handover&fabric=EW&plane=all&state=all&name=b');
    assert.equal(h.api.active(h.api.read()), false);
    h.open();
    type('b');
    h.el('scope-apply').click = () => h.click('scope-apply');
    let kept = 0;
    h.el('scope-name').onkeydown({key: 'x', preventDefault() { kept++; }});
    assert.deepEqual([h.visits, kept], [[], 0]);
    // The closed dialog gives the focus back to its button, which the same key pressed: it was open again.
    h.el('scope-name').onkeydown({key: 'Enter', preventDefault() { kept++; }});
    assert.deepEqual([h.visits, kept], [['reload'], 1]);
    assert.equal(h.api.read().name, 'b');
    assert.equal(h.el('tracking-view-current').textContent, '“b”');
    h.open();
    assert.equal(h.el('scope-name').value, 'b');
    h.click('scope-reset');
    assert.equal(h.el('scope-name').value, '');
    assert.equal(h.el('scope-count').textContent, '3 / 3');
});

test('operators can filter reports without opening Handover or reloading Fabric', async () => {
    const h = await mount({admin:false});
    h.open();
    h.choose('fabric','OOB');
    assert.equal(h.el('scope-manage').hidden,true);
    h.click('scope-manage');
    assert.equal(h.frame.src,undefined);
    h.click('scope-apply');
    h.ctx.installLifecycleScope();
    assert.deepEqual(h.visits,[]);
    h.frame.contentWindow.location.pathname = '/monitor-results/bgp-analysis.html';
    h.ctx.installLifecycleScope();
    assert.match(h.visits[0], /^\/lifecycle-scope\.js\?v=/);
    assert.equal(h.frame.style.visibility,'hidden');
    h.frame.contentWindow.location.pathname = '/lldp.html';
    h.frame.contentDocument.documentElement.dataset.nfaScopeReady = '1';
    h.ctx.installLifecycleScope();
    assert.equal(h.frame.style.visibility,'');
    assert.equal(h.visits.length,1);
});

test('an inventory failure leaves Reset available without silently broadening a saved group', async () => {
    const h = await mount({offline:true});
    h.api.save({fabric:'EW',plane:'EW-P2'});
    h.open();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.el('scope-apply').disabled,true);
    assert.equal(h.api.read().plane,'EW-P2');
    h.click('scope-reset');
    assert.equal(h.el('scope-apply').disabled,false);
    h.click('scope-apply');
    assert.equal(h.api.active(h.api.read()),false);
});

test('offline topology with hostname-only clues hides unverified counts and blocks only affected scopes', async () => {
    const h = await mount({pathname:'/bmc.html'});
    const rows = [{hostname:'ew-p1-leaf-01',role:'leaf',state:'commissioning'}, devices[1]];
    let online = false;
    h.ctx.fetch = async url => url.startsWith('/tracking-api')
        ? {ok:true, json:async () => ({success:true, devices:rows})}
        : {ok:online, text:async () => '{"nodes":[]}'};
    h.api.save({fabric:'EW',plane:'EW-P1'});
    h.open();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.el('tracking-view-total').textContent, '');
    assert.equal(h.el('scope-count').textContent, '');
    assert.equal(h.el('scope-plane').querySelector().children[0].textContent, '—');
    assert.match(h.el('scope-explain').textContent, /Topology unavailable/);
    assert.equal(h.el('scope-apply').disabled, true);
    h.click('scope-apply');
    assert.deepEqual(h.visits, []);
    await assert.rejects(h.api.selection(), /Topology unavailable/);
    h.choose('state', 'Handed Over');
    assert.equal(h.el('scope-count').textContent, '1 / 2');
    assert.equal(h.el('scope-apply').disabled, false);
    h.click('scope-reset');
    assert.equal(h.el('scope-count').textContent, '2 / 2');
    h.click('scope-cancel');
    online = true;
    h.open();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.el('tracking-view-total').textContent, '2/2');
    assert.equal(h.el('scope-apply').disabled, false);
});

test('a scope change cannot reload or navigate away from an open report editor', async () => {
    for (const [path, editor] of [['bmc', null], ['lldp', 'portAliasModal'], ['lldp', 'topologyEditorModal'],
                                    ['assets', 'devicesEditorModal'], ['assets', 'sshSetupModal']]) {
        const h = await mount({pathname: '/' + path + '.html'});
        const child = h.frame.contentWindow;
        child.NFABMC = {hasUnsavedChanges: () => !editor};
        h.frame.contentDocument.getElementById = id => id === editor ? {style: {display: 'flex'}} : null;
        h.open();
        h.choose('fabric', 'OOB');
        h.click('scope-apply');
        assert.equal(h.api.active(h.api.read()), false, path);
        assert.equal(h.frame.style.visibility, undefined);
        assert.deepEqual(h.visits, []);
        assert.equal(h.el('tracking-view-modal').open, true);
        assert.match(h.el('scope-explain').textContent, /editor/i);
        h.click('scope-manage');
        assert.equal(h.frame.src, undefined);
        h.click('scope-cancel');
        child.NFABMC = undefined;
        h.frame.contentDocument.getElementById = () => null;
        h.open();
        h.choose('fabric', 'OOB');
        h.click('scope-apply');
        assert.deepEqual(h.visits, ['reload']);
    }
});

test('applying the same active scope rechecks report membership, even at equal counts', async () => {
    const h = await mount({pathname:'/monitor-results/bgp-analysis.html'});
    h.api.save({fabric:'EW', plane:'EW-P2', state:'commissioning'});
    const incoming = devices.map(d => ({ ...d, hostname:'other-' + d.hostname }));
    h.ctx.fetch = async () => ({ok:true, json:async () => ({success:true, devices:incoming})});
    h.open();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.el('scope-count').textContent, '1 / 3');
    h.click('scope-apply');
    assert.deepEqual(h.visits, ['reload']);
});
