// Step 4 of the Inventory page: where the roles of devices.yaml come from.
// The choice goes with the preview and with the apply, so that what is
// written is what was shown, and the page says which source was used.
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
            elements.set(id, { innerHTML: '', textContent: '', className: '', value: '', disabled: false, style: {},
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

const drafted = (roles) => ({
    success: true, preview: 'devices: {}\n', token: 'shown', target: 'devices.yaml', skipped: [],
    diff: { added: [], removed: [], changed: [] }, source_version: 'v1.json', roles,
});

test('the page offers the Ansible inventory first and the IPAM design', () => {
    assert.match(html, /<select class="kind-sel" id="dev-roles" onchange="onDeviceRolesChange\(\)"/);
    assert.match(html, /<option value="ansible" selected>Roles: Ansible inventory, then IPAM<\/option>\s*<option value="ipam">Roles: IPAM design<\/option>/);
    assert.ok(html.indexOf('id="dev-roles"') < html.indexOf('id="btn-prev-devices"'));
});

test('the question before topology.dot is replaced names the cables that go', async () => {
    let stats = { edges: 24, dropped: 439, present: 439 };
    const p = page(call => (call.query.get('mode') === 'apply' ? { success: true } : { success: true, preview: 'graph {}', token: 'shown', stats, warnings: [] })), asked = [];
    p.context.window.confirm = text => { asked.push(text); return true; };
    await p.context.preview('topology');
    await p.context.applyArtifact('topology');
    assert.match(asked[0], /^Set this as the expected topology\?.*\n\n439 of the 439 cables that it has now are not in the new one\.$/s);
    stats = { edges: 440, dropped: 0, present: 439 };
    await p.context.preview('topology');
    await p.context.applyArtifact('topology');
    assert.doesNotMatch(asked[1], /cables/);
});

test('the chosen source goes with the preview and with the apply', async () => {
    const p = page(call => (call.query.get('mode') === 'apply' ? { success: true, message: 'saved' }
        : drafted({ wanted: call.query.get('roles'), inventory: 'inventory.ini', devices: 3, from_inventory: 2, renamed: [] })));
    p.element('dev-roles').value = 'ansible';
    await p.context.preview('devices');
    p.element('dev-roles').value = 'ipam';
    await p.context.preview('devices');
    await p.context.applyArtifact('devices');
    assert.deepEqual(p.calls.map(call => [call.action, call.query.get('mode'), call.query.get('roles')]), [
        ['generate-devices', 'preview', 'ansible'], ['generate-devices', 'preview', 'ipam'],
        ['generate-devices', 'apply', 'ipam']]);
    // The other generators are not sent the option.
    await p.context.preview('topology-config');
    assert.equal(p.calls.at(-1).query.get('roles'), null);
});

test('another source takes the preview and its token away', async () => {
    const p = page(() => drafted({ wanted: 'ansible', inventory: 'inventory.ini', devices: 1, from_inventory: 1, renamed: [] }));
    await p.context.preview('devices');
    assert.equal(p.element('ta-devices').value, 'devices: {}\n');
    p.context.onDeviceRolesChange();
    assert.equal(p.element('ta-devices').value, '');
    await p.context.applyArtifact('devices');
    assert.equal(p.calls.length, 1, 'nothing is applied without a new preview');
    assert.equal(p.element('st-devices').textContent, 'Re-preview before applying.');
});

test('the page says where the roles came from', async () => {
    const cases = [
        [{ wanted: 'ansible', inventory: 'inventory.ini', devices: 56, from_inventory: 54, renamed: [] },
            'roles: 54 of 56 from inventory.ini, IPAM or hostname used for 2 without a unique group · from v1.json'],
        [{ wanted: 'ansible', inventory: 'inventory.ini', devices: 56, from_inventory: 54,
            renamed: [{ hostname: 'ns-leaf-01', role: 'ns_leaf', ipam: 'tan_leaf' }] },
            'roles: 54 of 56 from inventory.ini, IPAM or hostname used for 2 without a unique group, 1 named differently in the IPAM design · from v1.json'],
        [{ wanted: 'ansible', inventory: '', devices: 56, from_inventory: 0, renamed: [] },
            'roles: IPAM design (no Ansible inventory found) · from v1.json'],
        // inventory/hosts holds a YAML inventory: it is not read, and not named as the source.
        [{ wanted: 'ansible', inventory: '', not_ini: 'hosts', devices: 56, from_inventory: 0, renamed: [] },
            'roles: IPAM design (inventory/hosts is not an INI inventory) · from v1.json'],
        [{ wanted: 'ipam', inventory: '', devices: 56, from_inventory: 0, renamed: [] }, 'roles: IPAM design · from v1.json'],
    ];
    for (const [roles, text] of cases) {
        const p = page(() => drafted(roles));
        await p.context.preview('devices');
        assert.equal(p.element('stat-devices').textContent, text);
    }
});

test('a role the design names differently is listed, as text', async () => {
    const p = page(() => drafted({ wanted: 'ansible', inventory: 'hosts', devices: 1, from_inventory: 1,
        renamed: [{ hostname: 'ns-leaf-01', role: 'ns_leaf', ipam: '<b>tan</b>' }] }));
    await p.context.preview('devices');
    const shown = p.element('diff-devices').innerHTML;
    assert.ok(shown.includes('Role from the Ansible inventory, named differently in the IPAM design: 1'));
    assert.ok(shown.includes('ns-leaf-01 @ns_leaf (IPAM: &lt;b&gt;tan&lt;/b&gt;)'));
    assert.ok(!shown.includes('<b>tan'));
});
