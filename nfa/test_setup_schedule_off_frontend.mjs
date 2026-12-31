// Setup > Run: the schedule selects show and save "off", the parallelism selects
// offer the sizes above 1000, and each card has its own unsaved edits.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/setup.html', import.meta.url), 'utf8');
const reply = data => ({ ok: true, status: 200, json: async () => data });

function slice(from, to) {
    const start = page.indexOf(from);
    const end = page.indexOf(to, start);
    assert.ok(start > 0 && end > start, from);
    return page.slice(start, end);
}

// The select as the page declares it: its option values, and the first one
// selected until something else is chosen.
function declaredSelect(id) {
    const markup = slice(`<select id="${id}"`, '</select>');
    const options = [...markup.matchAll(/<option value="(\d+)"/g)].map(match => ({ value: match[1] }));
    assert.ok(options.length > 0, id);
    return { options, value: options[0].value };
}

function harness(replies) {
    const elements = new Map([
        ['sched-nfa', declaredSelect('sched-nfa')],
        ['sched-getconf', declaredSelect('sched-getconf')],
        ['sched-fabric-scan', declaredSelect('sched-fabric-scan')],
        ['volatile-note', { style: {}, children: [], replaceChildren() { this.children = []; }, append(...parts) { this.children.push(...parts); } }],
    ]);
    for (const id of ['par-monitor', 'par-lldp', 'par-assets', 'par-getconfigs']) {
        const select = { children: [], replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); if (child.selected) this.value = child.value; } };
        elements.set(id, select);
    }
    // The cards as the page declares them, with the fields that are in each.
    for (const markup of slice('data-step-key="run"', '<div class="su-panel"').split('<div class="sched-card"').slice(1)) {
        const tags = [...markup.matchAll(/<(input|select|button)\b[^>]*\bid="([^"]+)"[^>]*>/g)];
        const card = { listeners: {}, addEventListener(type, run) { this.listeners[type] = run; },
            querySelectorAll: wanted => tags.filter(([, tag]) => wanted.split(', ').includes(tag)).map(([, , id]) => elements.get(id)) };
        for (const [text, , id] of tags) {
            if (!elements.has(id)) elements.set(id, { value: '', checked: false });
            Object.assign(elements.get(id), { id, type: /type="checkbox"/.test(text) ? 'checkbox' : '', closest: () => card });
        }
    }
    const edit = (id, values) => { Object.assign(elements.get(id), values); elements.get(id).closest().listeners.change(); };
    const posts = [], statuses = new Map();
    const context = {
        document: { getElementById: id => elements.get(id) || null, createElement: () => ({ style: {} }) },
        setStatus: (id, message, kind) => statuses.set(id, { message, kind }),
        schedLoaded: true, parallelLoaded: true,
        fetch: async (url, options = {}) => {
            posts.push(JSON.parse(options.body));
            return reply(replies.shift());
        },
    };
    vm.createContext(context);
    vm.runInContext(slice('// The cards of the Run step, by their Save button', 'let '), context);
    vm.runInContext(slice('/* ---- Cards of the Run step ---- */', '/* ---- A container without volumes'), context);
    vm.runInContext(slice('async function checkContainerStorage()', '/* ---- Docker detection for the Update step'), context);
    vm.runInContext(slice('const PARALLEL_IDS', '/* ---- Step 7: Notifications & Alerting (notifications.yaml)'), context);
    vm.runInContext(slice('async function loadHostname()', 'async function loadSchedules()'), context);
    vm.runInContext(slice('    RUN_CARDS.forEach(function (id) {\n        const card', '    // The staleness warning'), context);
    return { context, posts, elements, edit, status: id => statuses.get(id), dirty: () => vm.runInContext('[...runDirty]', context) };
}

test('nothing of step 8 can be changed or saved before the stored values are there', async () => {
    const h = harness([{ success: true, nfa_minutes: 15 }, { success: false, error: 'busy' }]);
    const fields = [...h.elements].filter(([, field]) => field.closest);
    assert.ok(fields.length > 30);
    assert.deepEqual(fields.filter(([, field]) => field.disabled !== true).map(([id]) => id), []);
    await h.context.loadSchedules();
    assert.deepEqual(fields.filter(([, field]) => !field.disabled).map(([id]) => id).sort(),
        ['save-sched-btn', 'sched-fabric-scan', 'sched-getconf', 'sched-nfa']);
    await h.context.loadCollectionOptions();
    assert.equal(h.elements.get('co-skip-lldp').disabled, true);
    assert.match(h.status('co-status').message, /busy.*Reopen this step/);
});

test('saving one card leaves the unsaved edits of the others marked', async () => {
    const ok = { success: true, hostname: 'lab', monitor: 100, lldp: 100, assets: 100, getconfigs: 100, enabled: false };
    const h = harness(Array(12).fill(ok));
    for (const load of ['loadHostname', 'loadCableCheck', 'loadSchedules', 'loadParallel', 'loadCollectionOptions', 'loadTransceiverFw']) await h.context[load]();
    assert.deepEqual([...h.dirty()], []);
    h.edit('sched-fabric-scan', { value: '900' });
    h.edit('nfa-hostname', { value: 'core' });
    h.edit('co-skip-routes', { checked: true });
    await h.context.saveHostname();
    assert.deepEqual([...h.dirty()], ['save-sched-btn', 'save-collect-btn']);
    await h.context.saveSchedules();
    await h.context.saveCollectionOptions();
    assert.deepEqual([...h.dirty()], []);
});

test('every card sends only what was changed on this page, and keeps what was changed during the save', async () => {
    const stored = { success: true, hostname: 'lab', monitor: 100, lldp: 100, assets: 100, getconfigs: 100, enabled: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *',
        getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300, skip_models: 'SN2700', unknown_model_policy: 'skip', max_parallel: 10, min_interval: 1800, ssh_timeout: 300 };
    for (const [load, save, button, field, change, sent, later] of [
        ['loadSchedules', 'saveSchedules', 'save-sched-btn', 'sched-fabric-scan', { value: '900' }, { action: 'set-schedules', fabric_scan_seconds: 900 }, ['sched-nfa', { value: '30' }]],
        ['loadParallel', 'saveParallel', 'save-parallel-btn', 'par-lldp', { value: '250' }, { action: 'set-parallel', lldp: 250 }, ['par-monitor', { value: '50' }]],
        ['loadTransceiverFw', 'saveTransceiverFw', 'save-tfw-btn', 'tfw-min-interval', { value: '60' }, { action: 'set-transceiver-fw', min_interval: 60 }, ['tfw-skip-models', { value: 'SN2700 SN5600' }]],
        ['loadCableCheck', 'saveCableCheck', 'save-cable-check-btn', 'cable-check-enabled', { checked: false }, { action: 'set-cable-check', enabled: false }, ['cable-check-enabled', { checked: true }]],
        ['loadPublicExports', 'savePublicExports', 'save-public-exports-btn', 'public-exports-enabled', { checked: false }, { action: 'set-public-exports', enabled: false }, ['public-exports-enabled', { checked: true }]],
        ['loadHostname', 'saveHostname', 'save-hostname-btn', 'nfa-hostname', { value: 'core' }, { action: 'set-hostname', hostname: 'core' }, ['nfa-hostname', { value: 'core-2' }]],
    ]) {
        const h = harness([stored, { ...stored, hostname: 'core' }, { success: false, error: 'busy' }]);
        await h.context[load]();
        h.edit(field, change);
        const saving = h.context[save]();
        h.edit(...later);
        await saving;
        assert.deepEqual(h.posts.at(-1), sent);
        assert.deepEqual([...h.dirty()], [button], save);
        assert.equal(h.elements.get(later[0])[Object.keys(later[1])[0]], Object.values(later[1])[0], save);
        // A save that failed leaves the mark, and the next one sends the change again
        await h.context[save]();
        assert.deepEqual(Object.keys(h.posts.at(-1)).length, 2);
        assert.deepEqual([...h.dirty()], [button], save);
    }
});

test('the skip options send only what was changed on this page', async () => {
    const h = harness([{ success: true, skip_l1: true }, { success: true }, { success: true }]);
    await h.context.loadCollectionOptions();
    h.edit('co-skip-routes', { checked: true });
    h.edit('co-skip-l1', { checked: false });
    const saving = h.context.saveCollectionOptions();
    h.edit('co-skip-assets', { checked: true });
    await saving;
    assert.deepEqual(h.posts.at(-1), { action: 'set-collection-options', skip_l1: false, skip_routes: true });
    // Ticked while the save was on its way: still unsaved
    assert.deepEqual([...h.dirty()], ['save-collect-btn']);
    await h.context.saveCollectionOptions();
    assert.deepEqual(h.posts.at(-1), { action: 'set-collection-options', skip_assets: true });
    assert.deepEqual([...h.dirty()], []);
});

const SCHEDULES = { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300 };
const OFF = { nfa_minutes: 0, nfa_cron: '0 0 31 2 *' };

test('a save whose answer was lost: the value that was put back goes out as well', async () => {
    // It was the one the page had read, so nothing was sent. "Saved", and the collection stayed off.
    const h = harness([SCHEDULES, { success: false, error: 'HTTP 504' }, SCHEDULES]);
    await h.context.loadSchedules();
    h.edit('sched-nfa', { value: '0' });
    const saving = h.context.saveSchedules();
    assert.equal(h.elements.get('save-sched-btn').disabled, true);       // one save at a time
    await saving;
    assert.equal(h.elements.get('save-sched-btn').disabled, false);
    h.edit('sched-nfa', { value: '10' });
    await h.context.saveSchedules();
    assert.deepEqual(h.posts.at(-1), { action: 'set-schedules', nfa_minutes: 10 });
    assert.deepEqual([...h.dirty()], []);
});

test('after a save the card shows what somebody else has changed meanwhile, and keeps what was typed here', async () => {
    const h = harness([SCHEDULES, { ...SCHEDULES, ...OFF, getconf_hours: 24, getconf_cron: '0 0 * * *', fabric_scan_seconds: 3600 }, SCHEDULES]);
    await h.context.loadSchedules();
    h.edit('sched-getconf', { value: '24' });
    await h.context.saveSchedules();
    assert.deepEqual(h.posts.at(-1), { action: 'set-schedules', getconf_hours: 24 });
    assert.equal(h.status('sched-status').message, 'Saved ✓  (NFA: off, get-conf: 0 0 * * *, fabric scan: every 60 min)');
    assert.deepEqual(['sched-nfa', 'sched-getconf', 'sched-fabric-scan'].map(id => h.elements.get(id).value), ['0', '24', '3600']);
    // On again: a change now, and sent
    h.edit('sched-nfa', { value: '10' });
    await h.context.saveSchedules();
    assert.deepEqual(h.posts.at(-1), { action: 'set-schedules', nfa_minutes: 10 });
});

test('a schedule that is off is shown as the off choice, not as a custom expression', async () => {
    const h = harness([{ success: true, nfa_minutes: 0, nfa_cron: '0 0 31 2 *', getconf_hours: 0, getconf_cron: '0 0 31 2 *' }]);
    await h.context.loadSchedules();
    assert.equal(h.elements.get('sched-nfa').value, '0');
    assert.equal(h.elements.get('sched-getconf').value, '0');
    assert.deepEqual(h.status('sched-status'), { message: '', kind: 'info' });
});

test('an expression no choice stands for is still reported as custom', async () => {
    const h = harness([{ success: true, nfa_minutes: null, nfa_cron: '7 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300 },
        { success: true, nfa_minutes: 5, nfa_cron: '*/5 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300 }]);
    await h.context.loadSchedules();
    assert.match(h.status('sched-status').message, /collection "7 \* \* \* \*" is not one of the presets; saving replaces it/);
    assert.equal(h.elements.get('sched-getconf').value, '12');
    await h.context.saveSchedules();
    assert.deepEqual(h.posts.at(-1), { action: 'set-schedules', nfa_minutes: Number(h.elements.get('sched-nfa').value) });
});

test('a server without a cron line of NFA says that nothing runs by itself', async () => {
    const h = harness([{ success: true, cron_file: '/etc/crontab', nfa_minutes: null, nfa_cron: '', getconf_hours: null, getconf_cron: '', fabric_scan_seconds: 300 }]);
    await h.context.loadSchedules();
    assert.equal(h.status('sched-status').kind, 'err');
    assert.match(h.status('sched-status').message, /no line of NFA in \/etc\/crontab that Setup can change\. Without one nothing is collected by itself/);
    // The line of get-conf alone: the card showed "every 12 hours" and said nothing
    const other = harness([{ success: true, cron_file: '/etc/cron.d/nfa', nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: null, getconf_cron: '', fabric_scan_seconds: 300 },
        { success: true, cron_file: '/etc/cron.d/nfa', nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: null, getconf_cron: '', fabric_scan_seconds: 900 }]);
    await other.context.loadSchedules();
    const gone = 'cron has no line of get-conf in /etc/cron.d/nfa that Setup can change. Without one no configuration is fetched by itself: run install.sh again, or restart the container.';
    assert.deepEqual(other.status('sched-status'), { kind: 'err', message: gone });
    other.edit('sched-fabric-scan', { value: '900' });
    await other.context.saveSchedules();
    assert.deepEqual(other.posts.at(-1), { action: 'set-schedules', fabric_scan_seconds: 900 });
    // A save of something else does not turn it green
    assert.deepEqual(other.status('sched-status'), { kind: 'err', message: 'Saved ✓  (NFA: */10 * * * *, get-conf: unknown, fabric scan: every 15 min). ' + gone });
});

test('saving off sends 0 and says off instead of the cron expression', async () => {
    const h = harness([{ success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300 },
        { success: true, nfa_minutes: 0, nfa_cron: '0 0 31 2 *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 300 }]);
    await h.context.loadSchedules();
    h.edit('sched-nfa', { value: '0' });
    await h.context.saveSchedules();
    assert.deepEqual(h.posts.at(-1), { action: 'set-schedules', nfa_minutes: 0 });
    assert.equal(h.status('sched-status').message, 'Saved ✓  (NFA: off, get-conf: 0 */12 * * *, fabric scan: every 5 min)');
});

test('the parallelism selects offer 1250, 1500 and 2000 and keep a value in between', async () => {
    const h = harness([{ success: true, monitor: 750, lldp: 2000, assets: 1750, getconfigs: 100 }, { success: true, monitor: 750, lldp: 2000, assets: 500, getconfigs: 100 }]);
    await h.context.loadParallel();
    const values = id => h.elements.get(id).children.map(option => Number(option.value));
    const chosen = id => h.elements.get(id).children.filter(option => option.selected).map(option => Number(option.value));
    assert.deepEqual(values('par-monitor'), [50, 100, 150, 200, 250, 300, 500, 750, 1000, 1250, 1500, 2000]);
    assert.deepEqual(chosen('par-monitor'), [750]);
    assert.deepEqual(chosen('par-lldp'), [2000]);
    assert.deepEqual(values('par-assets'), [50, 100, 150, 200, 250, 300, 500, 750, 1000, 1250, 1500, 1750, 2000]);
    assert.deepEqual(chosen('par-assets'), [1750]);
    // 1750 is no preset: chosen again while the save of 500 is on its way, it has to be in the list still
    h.edit('par-assets', { value: '500' });
    const saving = h.context.saveParallel();
    h.edit('par-assets', { value: '1750' });
    await saving;
    assert.ok(values('par-assets').includes(1750));
    assert.equal(h.elements.get('par-assets').value, '1750');
    assert.deepEqual([...h.dirty()], ['save-parallel-btn']);
});

test('the fabric scan interval is shown, saved in seconds, and a value outside the choices is named', async () => {
    const h = harness([
        { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 900 },
        { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 1800 },
        { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 123 },
    ]);
    await h.context.loadSchedules();
    assert.equal(h.elements.get('sched-fabric-scan').value, '900');
    assert.equal(h.status('sched-status').message, '');
    h.edit('sched-fabric-scan', { value: '1800' });
    await h.context.saveSchedules();
    assert.equal(h.posts[1].fabric_scan_seconds, 1800);
    assert.match(h.status('sched-status').message, /fabric scan: every 30 min\)$/);
    await h.context.loadSchedules();
    assert.match(h.status('sched-status').message, /fabric scan every 123 s is not one of the presets/);
});

test('a container without volumes is named; a native install, mounted volumes and no answer say nothing', async () => {
    const text = note => note.children.map(part => typeof part === 'string' ? part : part.textContent).join('');
    const shown = async reply => {
        const h = harness([reply]);
        await h.context.checkContainerStorage();
        return h.elements.get('volatile-note');
    };
    const warned = await shown({ success: true, docker: true, volatile: ['settings', 'SSH keys', 'results'] });
    assert.equal(warned.style.display, 'block');
    assert.match(text(warned), /^This container keeps its settings, SSH keys, results only inside itself\. No volume is mounted for them, so creating the container again by hand discards them\./);
    assert.match(text(warned), /The update on the Docker host moves them to volumes\./);
    assert.match(text(warned), /Persistent deployment in DOCKER\.md\.$/);
    for (const reply of [{ success: true, docker: false, volatile: [] }, { success: true, docker: true, volatile: [] }, { success: false }]) {
        assert.equal((await shown(reply)).style.display, 'none');
    }
});
