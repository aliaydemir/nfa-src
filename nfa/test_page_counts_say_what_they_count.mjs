// A number on a page says what it counts: the two of a page that differ from those of another one were taken for a fault.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => fs.readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const inlineFunction = (page, name) => {
    const start = page.indexOf(`function ${name}(`);
    assert.ok(start > 0, name);
    const indent = page.slice(page.lastIndexOf('\n', start) + 1, start).match(/^ */)[0];
    return page.slice(start, page.indexOf(`\n${indent}}\n`, start) + indent.length + 2);
};

test('a host that is only in the Ansible inventory is not a missing device', () => {
    for (const name of ['device.html', 'dev-conf.html']) {
        const context = vm.createContext({});
        vm.runInContext(inlineFunction(read(name), 'deviceCountText'), context);
        assert.equal(context.deviceCountText(55, 56, 1), '55 devices, 1 only in Ansible', name);
        assert.equal(context.deviceCountText(54, 56, 1), '54/55 devices, 1 only in Ansible');
        assert.equal(context.deviceCountText(4, 4, 0), '4 devices');
        assert.equal(context.deviceCountText(3, 4, 0), '3/4 devices');
    }
});

test('Device Configs says that nothing was collected yet, and not "select a device" over an empty list', () => {
    const page = read('dev-conf.html'), texts = new Map();
    const element = () => ({ dataset: {}, style: {}, classList: { add() {}, remove() {} }, children: [], appendChild() {}, querySelectorAll: () => [], value: '' });
    const context = vm.createContext({ document: { getElementById: id => { if (!texts.has(id)) texts.set(id, element()); return texts.get(id); }, createElement: element },
        escapeHtml: text => text, toggleGroup() {}, selectDevice() {}, filterDevices() {} });
    for (const name of ['deviceCountText', 'renderDeviceList']) vm.runInContext(inlineFunction(page, name), context);
    const shown = (devices, total, selected = null) => {
        vm.runInContext(`var devices = ${JSON.stringify(devices)}, deviceGroups = { leaf: devices }, groupOrder = ['leaf'], totalDeviceCount = ${total}, ansibleOnlyCount = 0, selectedDevice = ${JSON.stringify(selected)}; renderDeviceList()`, context);
        return [texts.get('deviceCount').textContent, texts.get('contentSubtitle')?.textContent];
    };
    assert.deepEqual(shown([], 55), ['0/55 devices', 'No configuration has been collected yet: press Collect Configs']);
    assert.deepEqual(shown(['leaf-01'], 55), ['1/55 devices', 'Select a device to view configuration']);
    texts.get('contentSubtitle').textContent = 'Collected 2027-01-01 12:00:00';
    assert.deepEqual(shown(['leaf-01'], 55, 'leaf-01')[1], 'Collected 2027-01-01 12:00:00');
});

test('the question before a new support bundle goes on, it does not say Delete', () => {
    const page = read('device.html'), elements = new Map(), asked = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, { textContent: '', classList: { add() {}, remove() {} }, querySelector: () => null });
        return elements.get(id);
    };
    const context = vm.createContext({ document: { getElementById: element, addEventListener() {}, removeEventListener() {} },
        handleConfirmModalKeydown() {}, confirmCallback: null, confirmPreviouslyFocused: null,
        getDeviceRequestContext: () => ({ device: 'leaf-01' }), executeGenerateClSupport: () => asked.push('started') });
    for (const name of ['showConfirmModal', 'generateClSupport']) vm.runInContext(inlineFunction(page, name), context);
    vm.runInContext('generateClSupport()', context);
    assert.equal(element('confirm-modal-button').textContent, 'Continue');
    assert.match(element('confirm-modal-message').textContent, /any older bundles on leaf-01 are removed/);
    context.showConfirmModal('Delete cl-support Bundle', 'Sure?', () => {});
    assert.equal(element('confirm-modal-button').textContent, 'Delete');
});

test('a file in the zip of all configurations has the time at which it was collected', async t => {
    const zone = process.env.TZ;
    process.env.TZ = 'America/New_York';        // JSZip writes the hours of UTC, and they are read as local ones
    t.after(() => { if (zone === undefined) delete process.env.TZ; else process.env.TZ = zone; });
    // A switch that had not answered for three weeks had the configuration of today
    const added = [], done = [], element = { innerHTML: '', click() {} };
    const context = vm.createContext({ files: ['leaf-01.txt', 'leaf-02.txt', 'leaf-01.yaml'], setTimeout() {}, alert: text => done.push(text),
        document: { getElementById: () => element, createElement: () => element }, URL: { createObjectURL: () => '' },
        JSZip: class { file(...args) { added.push(args); } generateAsync() { done.push('zip'); return Promise.resolve({}); } },
        fetch: async url => ({ ok: true, text: async () => 'nv set system\n',
            headers: { get: () => url.includes('leaf-01') ? 'Thu, 10 Dec 2026 08:00:00 GMT' : null } }) });
    vm.runInContext(inlineFunction(read('dev-conf.html'), 'downloadAllConfigs'), context);
    context.downloadAllConfigs('txt');
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(done, ['zip']);
    assert.deepEqual(added.map(([name, text, options]) => [name, text, options.date && new Date(options.date).toISOString()]), [
        ['leaf-01.txt', 'nv set system\n', '2026-12-10T03:00:00.000Z'], ['leaf-02.txt', 'nv set system\n', undefined]]);
});

test('the numbers of ports and links say what they take', () => {
    // 583 ports, 144 links and 439 links are the same cabling
    for (const name of ['lldp.html', 'start.html']) assert.match(read(name), /Total Ports<\/div>\s*<div class="card-sub">switch ports in the plan, two for a cable between switches</);
    assert.match(read('start.html'), /Links Checked<\/div>\s*<div class="card-sub">cables between two switches</);
    for (const name of ['topology/v3.html', 'topology/v2.html', 'topology/cyto-app.js']) assert.match(read(name), /Links: every cable once, those to servers and firewalls too/);
    assert.match(read('timeline.html'), /A bar has the color of its worst event/);
});
