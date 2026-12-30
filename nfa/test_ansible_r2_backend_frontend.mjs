import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, after a VRF was removed from a device: a warning that comes
// with the successful reply is shown as text, and the route-leak references
// are called removed only when the backend wrote that clean-up. The page's
// inline script runs in node:vm.

const inline = file => fs.readFileSync(new URL('../html/' + file, import.meta.url), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1];

class Element {
    constructor() {
        this.value = ''; this.textContent = ''; this.innerHTML = ''; this.style = {}; this.disabled = false;
        this.dataset = {};
        this.classList = { add() {}, remove() {}, contains: () => false };
    }
    addEventListener() {}
}

// Fabric Config with a device selected; respond(call) answers every fetch,
// the output modal and the refresh are recorded instead of touching the DOM.
function fabricConfig(respond) {
    const elements = new Map(), alerts = [], calls = [], modals = [], events = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        console, URLSearchParams, setTimeout,
        alert: text => alerts.push(String(text)),
        // init() returns before it loads anything
        NFAAuth: { check: async () => false, isAdmin: () => false },
        window: { location: { search: '' }, open() {} },
        document: {
            getElementById: element, addEventListener() {}, body: new Element(),
            querySelector: selector => element('qs:' + selector),
            querySelectorAll: () => [],
        },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            return { ok: true, status: 200, json: async () => respond(call) };
        },
        recordModal: (title, content, type) => modals.push({ title, content, type }),
        recordEvent: name => events.push(name),
    });
    vm.runInContext(inline('fabric-config.html'), context);
    const run = code => vm.runInContext(code, context);
    run(`
        selectedDevice = 'leaf-a';
        showOutputModal = (title, content, type) => recordModal(title, content, type);
        selectDevice = async () => recordEvent('selectDevice');
    `);
    return { alerts, calls, modals, events, run };
}

async function removeVrf(reply) {
    const page = fabricConfig(() => reply);
    page.run(`confirmUnassignVrf('blue')`);
    await page.run('confirmUnassignVrfAction()');
    assert.deepEqual(page.calls, [{ action: 'unassign-vrf', body: { device: 'leaf-a', vrf: 'blue' } }]);
    assert.deepEqual(page.alerts, []);
    assert.equal(page.modals.length, 1);
    assert.equal(page.modals[0].title, 'VRF Removed');
    // the device is reloaded: the VRF is gone from its host_vars either way
    assert.deepEqual(page.events, ['selectDevice']);
    return page.modals[0];
}

test('Fabric Config shows the warning of a successful VRF removal as text', async () => {
    const warning = 'VRF is still defined in group_vars; leaking references were kept: group_vars/edge/<b>x</b>.yaml';
    const modal = await removeVrf({ success: true, leaking_removed: false, remaining_devices: 0,
        group_vars_definitions: ['group_vars/edge/<b>x</b>.yaml'], warning });
    assert.equal(modal.type, 'warning');
    assert.ok(modal.content.includes('"blue" removed from leaf-a'));
    assert.ok(modal.content.includes(
        '⚠ VRF is still defined in group_vars; leaking references were kept: group_vars/edge/&lt;b&gt;x&lt;/b&gt;.yaml'));
    assert.ok(!modal.content.includes('<b>'));
    assert.ok(!modal.content.includes('Leaking references also removed'));
    assert.ok(modal.content.includes('Run <strong>Generate</strong>, then <strong>Deploy</strong>, to apply changes.'));
});

test('Fabric Config does not call the leaking references removed when the clean-up failed', async () => {
    for (const leaking_removed of [true, false]) {
        const modal = await removeVrf({ success: true, leaking_removed, remaining_devices: 0,
            leaking_cleanup_failed: true,
            warning: "leak cleanup failed: [Errno 13] Permission denied: 'bgp_profiles.yaml'" });
        assert.equal(modal.type, 'warning');
        assert.ok(modal.content.includes('"blue" removed from leaf-a'));
        assert.ok(!modal.content.includes('Leaking references also removed'));
        // The clean-up may have failed before it read the file: the text
        // does not claim that a reference exists
        assert.ok(modal.content.includes(
            '⚠ Leaking references to "blue" could not be checked or removed in group_vars/all/bgp_profiles.yaml '
            + '(leak cleanup failed: [Errno 13] Permission denied: &#39;bgp_profiles.yaml&#39;). '
            + 'If "blue" is still listed under route_import.from_vrf there, remove it before you deploy.'));
        assert.ok(!modal.content.includes('NOT removed'));
    }
});

test('Fabric Config keeps the plain success of a VRF removal without a warning', async () => {
    const cleaned = await removeVrf({ success: true, leaking_removed: true, remaining_devices: 0 });
    assert.equal(cleaned.type, 'success');
    assert.ok(cleaned.content.includes('✓ Leaking references also removed from BGP profiles'));
    assert.ok(!cleaned.content.includes('⚠'));

    const kept = await removeVrf({ success: true, leaking_removed: false, remaining_devices: 2 });
    assert.equal(kept.type, 'success');
    assert.ok(kept.content.includes('"blue" removed from leaf-a'));
    assert.ok(!kept.content.includes('Leaking references'));
    assert.ok(!kept.content.includes('⚠'));
});
