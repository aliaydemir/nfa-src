import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../html/inventory.html', import.meta.url), 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]).join('\n');

function page(handler) {
    const elements = new Map();
    function element(id) {
        if (!elements.has(id)) {
            const classes = new Set();
            elements.set(id, { innerHTML: '', textContent: '', className: '', disabled: false, style: {},
                classList: { add: value => classes.add(value), remove: value => classes.delete(value), contains: value => classes.has(value) } });
        }
        return elements.get(id);
    }
    const calls = [];
    const context = vm.createContext({
        document: { getElementById: element, querySelectorAll: () => [], addEventListener: () => {} },
        window: { confirm: () => true }, URLSearchParams, Blob, FormData, setTimeout,
        fetch: async (url, options = {}) => {
            const query = new URL(url, 'http://nfa.test').searchParams;
            const call = { action: query.get('action'), query, body: options.body, options };
            calls.push(call);
            return { ok: true, status: 200, json: async () => handler(call) };
        },
    });
    vm.runInContext(script, context);
    return { context, element, calls };
}

function preview(overrides = {}) {
    return { success: true, version: 'v1', filename: 'rack.csv',
        rows: [{ hostname: 'switch-01', rack: 'C1', unit: '6-7', match: 'matched', conflict: false }],
        counts: { total: 1, matched: 1, unmatched: 0, conflicts: 0 }, conflicts: [], warnings: [],
        token: 'reviewed-v1', can_activate: true, ...overrides };
}

test('locations upload opens a preview without activating the mapping', async () => {
    const p = page(call => {
        if (call.action === 'upload') return { success: true, version: 'v1', filename: 'rack.csv' };
        if (call.action === 'list') return { success: true, versions: { locations: [{ version: 'v1', filename: 'rack.csv', summary: { total_locations: 1 } }] } };
        if (call.action === 'preview-locations') return preview();
        throw new Error('Unexpected action: ' + call.action);
    });
    const file = new Blob(['Hostname,Rack,U-Pos\nswitch-01,C1,6-7'], { type: 'text/csv' });
    file.name = 'rack.csv';
    await p.context.uploadDesign('locations', { files: [file], value: 'rack.csv' });
    assert.deepEqual(p.calls.map(c => c.action), ['upload', 'list', 'preview-locations']);
    assert.equal(p.element('pw-locations').classList.contains('show'), true);
    assert.equal(p.element('btn-apply-locations').disabled, false);
    assert.match(p.element('list-locations').innerHTML, /Preview/);
    assert.doesNotMatch(p.element('list-locations').innerHTML, /Use as Design/);
});

test('Use Mapping requires a preview token and sends the reviewed version only once', async () => {
    const p = page(call => {
        if (call.action === 'preview-locations') return preview();
        if (call.action === 'activate') return { success: true };
        if (call.action === 'list') return { success: true, versions: {} };
        throw new Error('Unexpected action: ' + call.action);
    });
    await p.context.applyLocationMapping();
    assert.equal(p.calls.length, 0);
    await p.context.activate('locations', 'v1');
    assert.equal(p.calls[0].action, 'preview-locations');
    await Promise.all([p.context.applyLocationMapping(), p.context.applyLocationMapping()]);
    const activations = p.calls.filter(c => c.action === 'activate');
    assert.equal(activations.length, 1);
    assert.deepEqual(JSON.parse(activations[0].body), { kind: 'locations', version: 'v1', confirm: 'reviewed-v1' });
    assert.equal(p.element('pw-locations').classList.contains('show'), false);
});

test('conflicts are shown and cannot be applied, even if can_activate is inconsistent', async () => {
    const p = page(() => preview({
        rows: [{ hostname: 'switch-01', rack: 'C2', unit: '6-7', match: 'matched', conflict: true }],
        counts: { total: 1, matched: 1, unmatched: 0, conflicts: 1 },
        conflicts: [{ hostname: 'switch-01', message: 'P2P has C1 / U6-7, mapping has C2 / U6-7' }],
    }));
    await p.context.previewLocations('v1');
    assert.match(p.element('location-preview-conflicts').innerHTML, /P2P has C1/);
    assert.match(p.element('location-preview-rows').innerHTML, /Conflicting locations/);
    assert.equal(p.element('btn-apply-locations').disabled, true);
    await p.context.applyLocationMapping();
    assert.equal(p.calls.length, 1);
});

test('unmatched hostnames stay visible and can be explicitly activated', async () => {
    const p = page(() => preview({
        rows: [{ hostname: '<unknown>', rack: 'C&1', unit: '6-7', match: 'unmatched', conflict: false }],
        counts: { total: 1, matched: 0, unmatched: 1, conflicts: 0 }, warnings: ['Hostname <unknown> is not in devices.yaml'],
    }));
    await p.context.previewLocations('v1');
    assert.match(p.element('location-preview-rows').innerHTML, /Unmatched hostname/);
    assert.match(p.element('location-preview-rows').innerHTML, /&lt;unknown&gt;/);
    assert.match(p.element('location-preview-warnings').innerHTML, /&lt;unknown&gt;/);
    assert.equal(p.element('btn-apply-locations').disabled, false);
});

test('late previews cannot replace a newer version or reopen a closed preview', async () => {
    const pending = new Map();
    const p = page(call => new Promise(resolve => pending.set(call.query.get('version'), resolve)));
    const old = p.context.previewLocations('v1');
    await new Promise(resolve => setImmediate(resolve));
    const recent = p.context.previewLocations('v2');
    await new Promise(resolve => setImmediate(resolve));
    pending.get('v2')(preview({ version: 'v2', filename: 'new.csv', token: 'v2-token' }));
    await recent;
    pending.get('v1')(preview());
    await old;
    assert.equal(p.element('location-preview-name').textContent, 'new.csv');
    const closed = p.context.previewLocations('v3');
    await new Promise(resolve => setImmediate(resolve));
    p.context.clearLocationPreview();
    pending.get('v3')(preview({ version: 'v3' }));
    await closed;
    assert.equal(p.element('pw-locations').classList.contains('show'), false);
    assert.equal(p.element('btn-apply-locations').disabled, true);
});

test('a stale or failed activation requires a new preview before another attempt', async () => {
    const p = page(call => call.action === 'preview-locations' ? preview()
        : { success: false, error: 'confirm token missing or stale' });
    await p.context.previewLocations('v1');
    await p.context.applyLocationMapping();
    await p.context.applyLocationMapping();
    assert.equal(p.calls.filter(c => c.action === 'activate').length, 1);
    assert.equal(p.element('btn-apply-locations').disabled, true);
    assert.match(p.element('st-location-preview').textContent, /Preview the mapping again/);
});

test('existing design cards retain activation, while active locations remain previewable', () => {
    const p = page(() => ({ success: true }));
    const version = { version: 'v1', filename: "rack's mapping.csv", summary: {} };
    p.context.renderVersions('p2p', [version]);
    p.context.renderVersions('ipam', [version]);
    p.context.renderVersions('locations', [{ ...version, active: true }]);
    assert.match(p.element('list-p2p').innerHTML, /Use as Design/);
    assert.match(p.element('list-ipam').innerHTML, /Use as Design/);
    assert.match(p.element('list-locations').innerHTML, /Preview/);
    assert.match(p.element('list-locations').innerHTML, /Active/);
    assert.doesNotMatch(p.element('list-locations').innerHTML, />Del</);
    assert.match(p.element('list-p2p').innerHTML, /rack&#39;s mapping.csv/);
});

test('P2P location warnings are visible without changing its activation workflow', async () => {
    const p = page(call => call.action === 'activate'
        ? { success: true, warnings: ['Ambiguous locations were omitted.'], conflicts: [{ hostname: 'switch-01', message: 'switch-01: C1 conflicts with C2' }] }
        : { success: true, versions: {} });
    await p.context.activate('p2p', 'p2p-v1');
    assert.deepEqual(JSON.parse(p.calls[0].body), { kind: 'p2p', version: 'p2p-v1' });
    assert.match(p.element('st-p2p').textContent, /Active design set/);
    assert.match(p.element('st-p2p').textContent, /Ambiguous locations were omitted/);
    assert.match(p.element('st-p2p').textContent, /C1 conflicts with C2/);
});

// ---- What the server says about a plan stands in its card --------------------

const PLAN = { version: 'v2', filename: 'plan.xlsx', summary: { total_connections: 0 } };
function plans(answers = {}, versions = [PLAN]) {
    const p = page(call => call.action === 'list' ? { success: true, versions: { p2p: versions } } : { success: true, ...answers[call.action] });
    p.element('val-kind').value = 'p2p';
    p.asked = [];
    p.context.window.confirm = text => { p.asked.push(text); return p.agree !== false; };
    return p;
}
const file = Object.assign(new Blob(['x']), { name: 'plan.xlsx' });

test('the warnings of an upload are readable before the plan is used', async () => {
    const notes = ["sheet 'Old' is hidden in the workbook", ...Array.from({ length: 8 }, (_, n) => 'note ' + n)];
    const p = plans({ upload: { filename: 'plan.xlsx', warnings: notes } });
    await p.context.uploadDesign('p2p', { files: [file], value: 'x' });
    const card = p.element('st-p2p');
    assert.equal(card.className, 'status info');
    assert.match(card.textContent, /^Uploaded plan\.xlsx\. Click "Use as Design" to activate\.\n• sheet 'Old' is hidden in the workbook\n• note 0\n/);
    assert.match(card.textContent, /\n• and 3 more; Validate shows them$/);
    const quiet = plans({ upload: { filename: 'plan.xlsx' } });
    await quiet.context.uploadDesign('p2p', { files: [file], value: 'x' });
    assert.equal(quiet.element('st-p2p').className, 'status ok');
});

test('a plan without a cable replaces the active one only after a question', async () => {
    const p = plans({}, [PLAN, { version: 'v1', filename: 'good.xlsx', summary: { total_connections: 439 } }]);
    await p.context.loadVersions();
    const [empty, good] = [...p.element('list-p2p').innerHTML.matchAll(/onclick="(activate\([^"]*)"/g)].map(match => match[1].replaceAll('&quot;', '"'));
    p.agree = false;
    await vm.runInContext(empty, p.context);
    assert.match(p.asked[0], /^NFA has read no cable in this file\./);
    assert.deepEqual(p.calls.map(call => call.action), ['list']);
    await vm.runInContext(good, p.context);
    assert.equal(p.asked.length, 1);
    assert.equal(p.calls[1].action, 'activate');
});

test('the card of an address plan counts everything that was read', () => {
    const { context } = plans({}, []);
    const card = context.summaryChips('ipam', { total_records: 330, fabric: 24, hosts: 224, subnets: 2, l3_links: 80 });
    assert.deepEqual([...card.matchAll(/>([^<]+)</g)].map(match => match[1]), ['330 records', '24 fabric', '224 hosts', '2 subnets', '80 links']);
});

test('a plan with warnings alone is not green', async () => {
    for (const [severities, expected] of [[[], 'status ok'], [['warning', 'warning'], 'status info'], [['warning', 'error'], 'status err']]) {
        const p = plans({ validate: { report: { issues: severities.map(severity => ({ severity, kind: 'x', message: 'y' })), counts: { total_records: 3 }, warnings: [] } } });
        await p.context.runValidate();
        assert.equal(p.element('st-val').className, expected);
    }
});

test('another plan takes the report of the one before away, and an empty one is not called valid', async () => {
    const report = counts => ({ report: { issues: [], counts, warnings: ['no cabling sheet was recognised'] } });
    const p = plans({ validate: report({ total_records: 0 }), activate: { warnings: ['the unit is no unit'], conflicts: [{ message: 'two places for leaf-01' }] } });
    await p.context.runValidate();
    assert.match(p.element('val-report').innerHTML, /NFA has read no record in this design/);
    assert.doesNotMatch(p.element('val-report').innerHTML, /No structural issues found/);
    assert.deepEqual([p.element('st-val').className, p.element('st-val').textContent], ['status err', '0 issue(s), 1 parser warning(s)']);
    p.element('val-kind').value = 'ipam';
    await p.context.activate('p2p', 'v1');
    assert.notEqual(p.element('val-report').innerHTML, '');        // the report of the other design
    p.element('val-kind').value = 'p2p';
    await p.context.activate('p2p', 'v1');
    assert.equal(p.element('val-report').innerHTML, '');
    // Every note once
    assert.equal(p.element('st-p2p').textContent, 'Active design set.\n• the unit is no unit\n• two places for leaf-01');
});
