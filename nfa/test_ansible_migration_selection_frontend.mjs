import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const migration = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
const fragment = (start, end) => migration.slice(migration.indexOf(start), migration.indexOf(end, migration.indexOf(start)));
const stubElements = () => { const els = {}; return id => els[id] || (els[id] = { textContent: '', innerHTML: '', value: '', style: {}, classList: { add() {}, remove() {}, toggle() {} } }); };
const PORTS = ['swp1', 'swp2', 'swp3', 'swp42', 'swp43'];

// Five selected ports of one device; the Step 1 filter shows only swp42 and swp43.
function migrationPage(extra = {}) {
    const el = stubElements(); const confirms = [];
    const rows = PORTS.map((name, idx) => ({ device: 'leaf1', section: 'interfaces', name, desc: '',
        profile: 'P1', managed: true, checked: true, evidence: '', shape: 's', peerNum: null, portNum: null, design: null, idx }));
    const context = vm.createContext({ $: el, escapeHtml: v => String(v), portRows: rows, mode: 'migrate', mappings: { P1: 'P2' },
        activeProfiles: null, facetShapes: null, facetRacks: null, facetSUs: null, facetRanges: { pmin: '', pmax: '', omin: '', omax: '' },
        portFilterRe: /^swp4/, selectedDevices: new Set(['leaf1']), designRackOf: () => '(none)', designSUOf: () => '(none)',
        currentPlan: null, showAlert() {}, showLoading() {}, confirmAsync: async m => { confirms.push(m); return false; },
        fetch: async () => { throw new Error('nothing may be written'); }, ...extra });
    vm.runInContext('function rowsOfMode() { return portRows.filter(r => r.managed === (mode === "migrate")); }' +
        fragment('    function distinctProfiles(rows)', '    function renderProfileChips()') +
        fragment('    function rowVisible(r)', '    function matchCellHtml(r)') +
        fragment('    function setFilteredChecked(on)', '    // ---------- Step 2: mapping') +
        fragment('    function computePlan()', '    function renderApplyResults('), context);
    return { context, el, confirms, rows };
}

test('Step 1 says how many selected ports the filters hide', () => {
    const { context, el } = migrationPage();
    context.updateStep1Cards();
    assert.equal(el('c1-checked').textContent, 5);
    assert.equal(el('c1-checked-label').textContent, 'Ports selected (3 not shown by filters)');
    context.portFilterRe = null;
    context.updateStep1Cards();
    assert.equal(el('c1-checked').textContent, 5);
    assert.equal(el('c1-checked-label').textContent, 'Ports selected');
});

test('Step 1 says how many selected devices the device search hides', () => {
    const { context, el } = migrationPage({ selectedDevices: new Set(['edge-tor-01', 'EDGE-TOR-02', 'core-01', 'pod-leaf-01']) });
    context.updateStep1Cards();
    assert.equal(el('c1-devices-label').textContent, 'Devices selected');
    el('device-search').value = 'edge-tor';
    context.updateStep1Cards();
    assert.equal(el('c1-devices').textContent, 4);
    assert.equal(el('c1-devices-label').textContent, 'Devices selected (2 not shown by search)');
});

test('the two card labels the page updates exist in the markup', () => {
    assert.ok(migration.includes('<div class="card-label" id="c1-devices-label">Devices selected</div>'));
    assert.ok(migration.includes('<div class="card-label" id="c1-checked-label">Ports selected</div>'));
});

test('selections keep accumulating across filters: "Clear filtered" leaves the hidden ports selected', () => {
    const { context, el, rows } = migrationPage({ renderPortTable() { context.updateStep1Cards(); } });
    context.setFilteredChecked(false);
    assert.deepEqual(rows.filter(r => r.checked).map(r => r.name), ['swp1', 'swp2', 'swp3']);
    assert.equal(el('c1-checked-label').textContent, 'Ports selected (3 not shown by filters)');
});

test('the plan still holds every selected port and counts the hidden ones', async () => {
    const { context, confirms } = migrationPage();
    const plan = context.computePlan();
    assert.equal(plan.hidden, 3);
    assert.equal(plan.unmapped, 0);
    assert.deepEqual(JSON.parse(JSON.stringify(plan.entries.map(e => Object.keys(e)))), Array(5).fill(['device', 'section', 'name', 'old', 'new']));
    assert.deepEqual(JSON.parse(JSON.stringify(plan.changes)), { leaf1: { bonds: {}, interfaces: Object.fromEntries(
        PORTS.map(n => [n, { old: 'P1', new: 'P2' }])) } });
    await context.applyPlan(false);
    assert.equal(confirms[0], 'Write 5 port-profile change(s) into 1 host_vars file(s)?\n\nleaf1' +
        '\n\nNote: 3 of these 5 port(s) are not shown by the current Step 1 filters (they were selected under an earlier filter). ' +
        'Check the preview table before applying.' +
        '\n\nThis edits Ansible intent only - nothing touches the switches until you Deploy.');
    context.portFilterRe = null;
    await context.applyPlan(false);
    assert.equal(confirms[1], 'Write 5 port-profile change(s) into 1 host_vars file(s)?\n\nleaf1' +
        '\n\nThis edits Ansible intent only - nothing touches the switches until you Deploy.');
});

test('every facet value can be switched off once "+N more" is opened', () => {
    const el = stubElements();
    const rows = [];
    for (let i = 0; i < 18; i++) for (let k = 0; k <= 18 - i; k++) rows.push({ managed: true, shape: 'g' + String(i).padStart(2, '0'), profile: 'P', design: null });
    const context = vm.createContext({ $: el, escapeHtml: v => String(v), portRows: rows, mode: 'migrate', designName: '',
        activeProfiles: null, facetShapes: null, facetRacks: null, facetSUs: null, facetRanges: { pmin: '', pmax: '', omin: '', omax: '' },
        portFilterRe: null, renderPortTable() {} });
    vm.runInContext('function rowsOfMode() { return portRows; }' +
        fragment('    function facetCounts(', '    function distinctProfiles(') +
        fragment('    function rowVisible(r)', '    function matchCellHtml(r)') +
        '; globalThis.expanded = facetExpanded;', context);
    const chips = () => [...el('facet-box').innerHTML.matchAll(/data-facet="shape" data-value="([^"]*)"/g)].map(m => m[1]);
    context.renderFacets();
    assert.equal(chips().length, 14);
    assert.match(el('facet-box').innerHTML,
        /<span class="chip" data-facet-more="shape" title="Show every value so each one can be switched on or off">\+4 more<\/span>/);
    // What the facet-box click handler does for the "+N more" chip
    assert.ok(migration.includes(
        "if (el && el.dataset.facetMore) { facetExpanded.add(el.dataset.facetMore); renderFacets(); return; }"));
    context.expanded.add('shape');
    context.renderFacets();
    assert.equal(chips().length, 18);
    assert.doesNotMatch(el('facet-box').innerHTML, /data-facet-more/);
    for (const value of chips().slice(1)) context.toggleFacetChip('shape', value);
    assert.deepEqual([...new Set(rows.filter(context.rowVisible).map(r => r.shape))], ['g00']);
});

test('a new port list, a mode switch and a new migration close the opened facet lists again', () => {
    for (const [start, end] of [['    function resetWizard()', '    async function startNewMigration()'],
                                ['    async function loadPorts()', '    // ---------- P2P design enrichment'],
                                ['    async function setMode(m)', '    // ---------- Facets']]) {
        assert.match(fragment(start, end), /facetShapes = facetRacks = facetSUs = null;\n\s+facetExpanded\.clear\(\);/);
    }
});
