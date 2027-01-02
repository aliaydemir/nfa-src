import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VRF page, VXLAN Int column: the L3VNI VLAN is set per device, so the column
// shows every value the report resolved and how many devices of the VRF carry it.
// A value that a device has only as the VRF's own vxlan_int key is marked: the
// role renders the vxlan_int mapping, not that key.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

function load() {
    const content = { innerHTML: '' };
    const context = vm.createContext({
        document: { getElementById: () => content, addEventListener() {} },
    });
    vm.runInContext(script, context);
    return { context, content };
}

const tors = Array.from({ length: 12 }, (_, i) => `tor-${String(i + 1).padStart(2, '0')}`);

test('a value on some devices shows its coverage and names the devices without it', () => {
    const html = load().context.renderVxlanInt({
        devices: ['edge-02', ...tors, 'edge-01'],
        vxlan_int_devices: { 4060: tors },
    });
    assert.match(html, /<span class="badge badge-gray">vlan4060_l3<\/span>/);
    assert.match(html, />12 of 14 devices</);
    assert.match(html, /title="Not set on: edge-01, edge-02"/);
});

test('a value on every device shows the badge alone', () => {
    const html = load().context.renderVxlanInt({ devices: tors, vxlan_int_devices: { 4060: tors } });
    assert.equal(html, '<span class="badge badge-gray">vlan4060_l3</span>');
});

test('no value shows a dash', () => {
    const { context } = load();
    assert.equal(context.renderVxlanInt({ devices: tors, vxlan_int_devices: {} }), '-');
    assert.equal(context.renderVxlanInt({ devices: tors }), '-');
});

test('several values are each shown with the devices that carry them', () => {
    const html = load().context.renderVxlanInt({
        devices: ['leaf-01', 'leaf-02', 'leaf-03'],
        vxlan_int_devices: { 4061: ['leaf-02'], 4060: ['leaf-01'] },
    });
    const lines = html.split('<br>');
    assert.equal(lines.length, 2);
    assert.match(lines[0], /vlan4060_l3.*title="Set on: leaf-01">1 of 3 devices</);
    assert.match(lines[1], /vlan4061_l3.*title="Set on: leaf-02">1 of 3 devices</);
});

test('a value that is only the VRF key on some devices is marked as not in the mapping', () => {
    // Create VRF pins leaf-01 in the mapping; Assign VRFs copies the key alone to leaf-02
    const { context } = load();
    const html = context.renderVxlanInt({
        devices: ['leaf-01', 'leaf-02'],
        vxlan_int_devices: { 4002: ['leaf-01', 'leaf-02'] },
        vxlan_int_vrf_key_only: ['leaf-02'],
    });
    assert.match(html, /^<span class="badge badge-gray">vlan4002_l3<\/span> <span [^>]*title="[^"]*the top-level vxlan_int mapping has no entry on: leaf-02">not in vxlan_int mapping on 1 device<\/span>$/);
    const partly = context.renderVxlanInt({
        devices: ['leaf-01', 'leaf-02', 'leaf<03>'],
        vxlan_int_devices: { 4002: ['leaf-01', 'leaf<03>'] },
        vxlan_int_vrf_key_only: ['leaf<03>'],
    });
    assert.match(partly, />2 of 3 devices<\/span> <span [^>]*no entry on: leaf&lt;03&gt;">not in vxlan_int mapping on 1 device<\/span>$/);
    const none = context.renderVxlanInt({
        devices: ['leaf-01', 'leaf-02'],
        vxlan_int_devices: { 4002: ['leaf-01', 'leaf-02'] },
        vxlan_int_vrf_key_only: [],
    });
    assert.equal(none, '<span class="badge badge-gray">vlan4002_l3</span>');
});

test('device names and values are escaped', () => {
    const html = load().context.renderVxlanInt({
        devices: ['leaf-01', 'leaf<02>'],
        vxlan_int_devices: { '40"60': ['leaf-01'] },
    });
    assert.match(html, /title="Not set on: leaf&lt;02&gt;"/);
    assert.match(html, /vlan40&quot;60_l3/);
});

test('another L3VNI on some devices is shown with them, the most common one first', () => {
    const { context } = load();
    const red = { l3vni: 4002, devices: ['leaf-01', 'leaf-02', 'leaf-03'] };
    const lines = context.renderL3vni({ ...red, l3vni_devices: { 4001: ['leaf-02'], 4002: ['leaf-01', 'leaf-03'] } }).split('<br>');
    assert.equal(lines.length, 2);
    assert.match(lines[0], /^4002 <span [^>]*title="Set on: leaf-01, leaf-03">2 of 3 devices<\/span>$/);
    assert.match(lines[1], /^4001 <span [^>]*title="Set on: leaf-02">1 of 3 devices<\/span>$/);
    assert.equal(context.renderL3vni({ ...red, l3vni_devices: { 4002: red.devices } }), '4002');
    assert.match(context.renderL3vni({ ...red, l3vni_devices: { 4002: ['leaf-01'] } }), /^4002 <span [^>]*title="Not set on: leaf-02, leaf-03">1 of 3 devices</);
    assert.equal(context.renderL3vni({ name: 'default', l3vni: null, devices: ['leaf-01'], l3vni_devices: {} }), '-');
});

test('the table puts the resolved value in the VXLAN Int column', () => {
    const { context, content } = load();
    const vrfs = {
        default: { name: 'default', l3vni: null, devices: ['leaf-01'], vxlan_int: null, vxlan_int_devices: {} },
        oob: { name: 'oob', l3vni: 60000, devices: ['leaf-01', 'leaf-02'], vxlan_int: 4060,
            vxlan_int_devices: { 4060: ['leaf-01'] } },
    };
    vm.runInContext(`vrfData = ${JSON.stringify(vrfs)}; renderTable();`, context);
    const cells = [...content.innerHTML.matchAll(/<tr class="expandable"[\s\S]*?<\/tr>/g)]
        .map(row => [...row[0].matchAll(/<td>([\s\S]*?)<\/td>/g)].map(m => m[1].trim()));
    assert.equal(cells.length, 2);
    assert.equal(cells[0][3], '-');
    assert.match(cells[1][3], /^<span class="badge badge-gray">vlan4060_l3<\/span> <span [^>]*title="Not set on: leaf-02">1 of 2 devices<\/span>$/);
});
