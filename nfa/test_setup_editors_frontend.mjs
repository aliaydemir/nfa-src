// Setup, cards 1, 3, 4 and 5: unsaved text is not replaced without a question, and a
// file in another encoding can be repaired on the page.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/setup.html', import.meta.url), 'utf8');
const slice = (from, to) => {
    const start = page.indexOf(from), end = page.indexOf(to, start);
    assert.ok(start > 0 && end > start, from);
    return page.slice(start, end);
};

function harness({ answer = true, reply = {}, commands = true } = {}) {
    const elements = new Map(), statuses = new Map(), questions = [], inserted = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, { value: '', placeholder: '', listeners: {}, addEventListener(type, run) { this.listeners[type] = run; },
            setRangeText(text) { this.value += text; } });
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, execCommand: (name, ui, text) => { if (commands) { element('ta-devices').value += text; inserted.push(text); } return commands; } },
        window: { confirm: text => { questions.push(text); return answer; } },
        setStatus: (id, message, kind) => statuses.set(id, `${kind}: ${message}`), markDone() {}, refreshDirtyMarkers() {}, loadKeyDevices() {},
        fetch: async () => ({ ok: true, json: async () => reply }), readEditorResponse: response => response.json(),
        FileReader: class { readAsText(file) { this.onload({ target: { result: file.text } }); } },
    });
    vm.runInContext(slice('const FILES = {', '\n};') + '\n};\nglobalThis.FILES = FILES;\n' + slice('async function loadFile(key, force)', 'function downloadFile(key)')
        + slice('function uploadFile(key, input)', '/* ---- Step 5: Display aliases'), context);
    return { context, element, questions, inserted, devices: context.FILES.devices, status: () => statuses.get('st-devices'),
        upload(text, name = 'other.yaml') { const input = { files: [{ name, text }], value: name }; context.uploadFile('devices', input); return input; } };
}

test('an upload over unsaved text asks, and keeps the text after a no', () => {
    for (const answer of [false, true]) {
        const h = harness({ answer });
        h.upload('first');
        assert.deepEqual([h.element('ta-devices').value, h.questions.length], ['first', 0]);
        const input = h.upload('second');
        assert.match(h.questions[0], /unsaved edits of devices\.yaml with "other\.yaml"/);
        assert.deepEqual([h.element('ta-devices').value, input.value], [answer ? 'second' : 'first', '']);
    }
});

test('a file in another encoding says so, on the server as from this computer', async () => {
    const h = harness({ reply: { success: true, content: '# \uFFFDi\uFFFDli\n', revision: 'r1', undecodable: 'devices.yaml is not saved as UTF-8. Correct it.' } });
    await h.context.loadFile('devices', false);
    assert.match(h.status(), /^err: devices\.yaml is not saved as UTF-8/);
    // With the revision of the file as it is, so that Save works
    assert.deepEqual([h.devices.loaded, h.devices.revision], [true, 'r1']);
    h.upload('# \uFFFD\n', 'list.yaml');
    assert.match(h.status(), /^err: "list\.yaml" is not saved as UTF-8/);
    h.upload('# ok\n');
    assert.match(h.status(), /^info: Loaded "other\.yaml"/);
});

test('a session that has ended says how to go on, and other errors stay as they are', async () => {
    const context = vm.createContext({});
    vm.runInContext(slice('async function readEditorResponse(', 'async function loadFile(key, force)'), context);
    const read = (status, data) => context.readEditorResponse({ ok: status < 400, status, json: async () => data }).then(reply => reply.error);
    assert.match(await read(401, { success: false, error: 'Not authenticated' }), /Sign in in another tab, then save again/);
    assert.equal(await read(403, { success: false, error: 'Admin access required' }), 'Admin access required');
    assert.match(await read(502, null), /^HTTP 502/);
});

test('a conflict tells how to keep the own text before the reload', async () => {
    const h = harness({ reply: { success: false, conflict: true, error: 'Configuration changed.' } });
    Object.assign(h.devices, { loaded: true, revision: 'r1' });
    await h.context.saveFile('devices');
    assert.match(h.status(), /Your text was kept: Download it, then Reload/);
    assert.match(slice('async function saveAliases', 'function splitAliasBulkLine'), /Your text was kept: Download it, then Reload/);
});

test('Tab writes two spaces in a way that the browser can undo', () => {
    for (const commands of [true, false]) {
        const h = harness({ commands });
        vm.runInContext(slice('    Object.keys(FILES).forEach(function (key) {\n        const cfg = FILES[key];\n        const ta', '    // Keep the rail\'s unsaved-change dots'), h.context);
        let stopped = 0;
        h.element('ta-devices').listeners.keydown({ key: 'Tab', preventDefault: () => stopped++ });
        assert.deepEqual([h.element('ta-devices').value, stopped, h.devices.dirty, h.inserted.length], ['  ', 1, true, commands ? 1 : 0]);
    }
});

test('a step opens at its title, however far the one before it was scrolled', () => {
    const shown = [], panels = ['devices', 'keys', 'run'].map(key => ({ dataset: { stepKey: key }, classList: { toggle(name, on) { if (on) panels.open = key; } } }));
    const context = vm.createContext({ STEPS: panels.map(panel => ({ key: panel.dataset.stepKey })), current: 0, uninstallCommitted: false, uninstallStarting: false,
        document: { querySelectorAll: which => (which === '.su-panel' ? panels : []), getElementById: () => ({ style: {} }),
            querySelector: which => ({ scrollIntoView() { shown.push(`${which} of ${panels.open}`); } }) } });
    vm.runInContext(slice('function goStep(i) {', '    // Lazy-load file editors') + '}', context);
    context.goStep(0);
    assert.deepEqual(shown, []);            // the page has just been opened: its top stays in sight
    context.goStep(1); context.goStep(2);
    assert.deepEqual(shown, ['.su-panel.active h2 of keys', '.su-panel.active h2 of run']);
});
