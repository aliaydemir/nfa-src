// Setup > Run: the schedule selects show and save "off", and the parallelism
// selects offer the sizes above 1000.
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
        ['save-sched-btn', { disabled: true }],
        ['save-parallel-btn', { disabled: true }],
    ]);
    for (const id of ['par-monitor', 'par-lldp', 'par-assets', 'par-getconfigs']) {
        const select = { children: [], replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); } };
        elements.set(id, select);
    }
    const posts = [], statuses = new Map();
    const context = {
        document: { getElementById: id => elements.get(id) || null, createElement: () => ({ style: {} }) },
        setStatus: (id, message, kind) => statuses.set(id, { message, kind }),
        schedLoaded: true, parallelLoaded: true, runSettingsDirty: true,
        fetch: async (url, options = {}) => {
            posts.push(JSON.parse(options.body));
            return reply(replies.shift());
        },
    };
    vm.createContext(context);
    vm.runInContext(slice('async function loadSchedules()', '/* ---- A container without volumes'), context);
    vm.runInContext(slice('async function checkContainerStorage()', '/* ---- Docker detection for the Update step'), context);
    vm.runInContext(slice('async function loadParallel()', 'async function saveParallel()'), context);
    return { context, posts, elements, status: id => statuses.get(id) };
}

test('a schedule that is off is shown as the off choice, not as a custom expression', async () => {
    const h = harness([{ success: true, nfa_minutes: 0, nfa_cron: '0 0 31 2 *', getconf_hours: 0, getconf_cron: '0 0 31 2 *' }]);
    await h.context.loadSchedules();
    assert.equal(h.elements.get('sched-nfa').value, '0');
    assert.equal(h.elements.get('sched-getconf').value, '0');
    assert.deepEqual(h.status('sched-status'), { message: '', kind: 'info' });
});

test('an expression no choice stands for is still reported as custom', async () => {
    const h = harness([{ success: true, nfa_minutes: null, nfa_cron: '7 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *' }]);
    await h.context.loadSchedules();
    assert.match(h.status('sched-status').message, /collection "7 \* \* \* \*" is not one of the presets/);
    assert.equal(h.elements.get('sched-getconf').value, '12');
});

test('saving off sends 0 and says off instead of the cron expression', async () => {
    const h = harness([{ success: true, nfa_cron: '0 0 31 2 *', getconf_cron: '0 */12 * * *' }]);
    h.elements.get('save-sched-btn').disabled = false;
    h.elements.get('sched-nfa').value = '0';
    h.elements.get('sched-getconf').value = '12';
    await h.context.saveSchedules();
    assert.deepEqual(h.posts, [{ action: 'set-schedules', nfa_minutes: 0, getconf_hours: 12, fabric_scan_seconds: 300 }]);
    assert.equal(h.status('sched-status').message, 'Saved ✓  (NFA: off, get-conf: 0 */12 * * *, fabric scan: every 5 min)');
});

test('the parallelism selects offer 1250, 1500 and 2000 and keep a value in between', async () => {
    const h = harness([{ success: true, monitor: 750, lldp: 2000, assets: 1750, getconfigs: 100 }]);
    await h.context.loadParallel();
    const values = id => h.elements.get(id).children.map(option => Number(option.value));
    const chosen = id => h.elements.get(id).children.filter(option => option.selected).map(option => Number(option.value));
    assert.deepEqual(values('par-monitor'), [50, 100, 150, 200, 250, 300, 500, 750, 1000, 1250, 1500, 2000]);
    assert.deepEqual(chosen('par-monitor'), [750]);
    assert.deepEqual(chosen('par-lldp'), [2000]);
    assert.deepEqual(values('par-assets'), [50, 100, 150, 200, 250, 300, 500, 750, 1000, 1250, 1500, 1750, 2000]);
    assert.deepEqual(chosen('par-assets'), [1750]);
});

test('the fabric scan interval is shown, saved in seconds, and a value outside the choices is named', async () => {
    const h = harness([
        { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 900 },
        { success: true, nfa_cron: '*/10 * * * *', getconf_cron: '0 */12 * * *' },
        { success: true, nfa_minutes: 10, nfa_cron: '*/10 * * * *', getconf_hours: 12, getconf_cron: '0 */12 * * *', fabric_scan_seconds: 123 },
    ]);
    await h.context.loadSchedules();
    assert.equal(h.elements.get('sched-fabric-scan').value, '900');
    assert.equal(h.status('sched-status').message, '');
    h.elements.get('save-sched-btn').disabled = false;
    await h.context.saveSchedules();
    assert.equal(h.posts[1].fabric_scan_seconds, 900);
    assert.match(h.status('sched-status').message, /fabric scan: every 15 min\)$/);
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
    assert.match(text(warned), /^This container keeps its settings, SSH keys, results only inside itself\. No volume is mounted for them/);
    assert.match(text(warned), /Persistent deployment in DOCKER\.md\.$/);
    for (const reply of [{ success: true, docker: false, volatile: [] }, { success: true, docker: true, volatile: [] }, { success: false }]) {
        assert.equal((await shown(reply)).style.display, 'none');
    }
});
