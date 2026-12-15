// Setup → Update NFA in a container.
//
// A container cannot replace its image, and the step used to show only the
// way on the host. The files of NFA in a container can be replaced, though:
// the step now offers the update there as well, with the notes that belong
// to it (the container restarts, the image stays what it is), says what
// stands in its way where it cannot be used, and keeps the way on the host
// below it. The functions are cut out of setup.html and run against a stub
// page.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../html/setup.html', import.meta.url), 'utf8');
const cut = (from, to) => {
    const start = html.indexOf(from);
    assert.ok(start > 0, `${from} is missing from setup.html`);
    return html.slice(start, html.indexOf(to, start));
};
const source = cut('let updateInContainer = false;', 'async function loadAnsible(')
    + cut('function setUpdateButtons(', 'function cancelUpdateLogRequest(')
    + cut('async function pollUpdateLog(', '/* ---- Schedules')
    + cut('function updateProgressText() {', 'async function updateNFA() {');
const IDS = ['update-docker', 'update-bare', 'update-native-notes', 'update-inplace-notes',
    'update-backup-row', 'offline-backup-row', 'update-inplace-warning', 'update-inplace-versions',
    'update-inplace-source', 'update-output', 'update-host-required', 'update-host-commands',
    'update-host-copy-status'];
const HINT = html.match(/<pre id="update-output" class="run-output">([^<]*)<\/pre>/)[1].replace('&hellip;', '\u2026');

function page(answer) {
    const elements = new Map(IDS.map(id => [id, {
        style: { display: 'unset' }, textContent: '', children: [],
        replaceChildren() { this.children = []; },
        appendChild(child) { this.children.push(child); },
    }]));
    const context = vm.createContext({
        navigator: {},
        setStatus(id, message, state) {
            const el = elements.get(id);
            if (el) Object.assign(el, { textContent: message, state });
        },
        document: {
            getElementById: id => elements.get(id) || null,
            createElement: () => ({ textContent: '' }),
        },
        fetch: async () => {
            if (answer instanceof Error) throw answer;
            return { json: async () => answer };
        },
    });
    vm.runInContext(source, context);
    const shown = id => elements.get(id).style.display;
    const warnings = () => elements.get('update-inplace-warning').children.map(child => child.textContent);
    return { context, elements, shown, warnings, run: code => vm.runInContext(code, context) };
}

const usable = { blocked: '', source: 'https://aliaydemir.com/nfa-src.tar.gz' };

test('a native installation sees the step as it was', async () => {
    const view = page({ success: true, docker: false, volatile: [] });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-docker'), 'none');
    assert.equal(view.shown('update-host-required'), 'none');
    assert.equal(view.shown('update-bare'), 'block');
    assert.equal(view.shown('update-native-notes'), 'block');
    assert.equal(view.shown('update-inplace-notes'), 'none');
    // The backup rows are flex rows; shown, they stay that.
    assert.equal(view.shown('update-backup-row'), 'flex');
    assert.equal(view.shown('offline-backup-row'), 'flex');
    assert.equal(view.shown('update-inplace-warning'), 'none');
    assert.equal(view.run('updateInContainer'), false);
    assert.match(view.run('updateProgressText()'), /the UI may blink while services restart/);
});

test('a container that can take a release gets the update, with its own notes', async () => {
    const view = page({ success: true, docker: true, volatile: [], inplace: usable });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-bare'), 'block');
    assert.equal(view.shown('update-inplace-notes'), 'block');
    assert.equal(view.shown('update-native-notes'), 'none');
    // The backup of the native installer is not offered.
    assert.equal(view.shown('update-backup-row'), 'none');
    assert.equal(view.shown('offline-backup-row'), 'none');
    // The way on the host stays on the page, for the image itself.
    assert.equal(view.shown('update-docker'), 'block');
    assert.equal(view.shown('update-host-required'), 'none');
    assert.equal(view.shown('update-inplace-warning'), 'none');
    assert.equal(view.shown('update-inplace-versions'), 'none');
    assert.equal(view.elements.get('update-inplace-source').textContent, usable.source);
    assert.equal(view.run('updateInContainer'), true);
    assert.match(view.run('updateProgressText()'), /the container restarts; this page reconnects when it is back/);
});

test('the hint in the empty output is the one of where NFA runs', async () => {
    assert.match(HINT, /^Click "Update NFA" to git pull \+ reinstall/);
    const native = page({ success: true, docker: false });
    native.elements.get('update-output').textContent = HINT;
    await native.context.checkDockerForUpdate();
    assert.equal(native.elements.get('update-output').textContent, HINT);

    const container = page({ success: true, docker: true, inplace: usable });
    container.elements.get('update-output').textContent = HINT;
    await container.context.checkDockerForUpdate();
    assert.equal(container.elements.get('update-output').textContent,
        'Click "Update NFA" to download the release and put it into this container, or upload it below; the output is shown here\u2026');

    // The log of an update is never replaced by a hint.
    const busy = page({ success: true, docker: true, inplace: usable });
    busy.elements.get('update-output').textContent = '=== NFA Update ===\n';
    await busy.context.checkDockerForUpdate();
    assert.equal(busy.elements.get('update-output').textContent, '=== NFA Update ===\n');
});

test('a container that runs another NFA than its image says so', async () => {
    const view = page({ success: true, docker: true, inplace: { ...usable, version: '0.1.10', image_version: '0.1.9', data_version: '0.1.10', behind_data: false } });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-inplace-versions'), 'block');
    assert.equal(view.elements.get('update-inplace-versions').textContent,
        'This container runs NFA 0.1.10; its image is NFA 0.1.9. Creating the container again returns it to NFA 0.1.9.');
    assert.equal(view.shown('update-inplace-warning'), 'none');
});

test('what stands in the way is shown, and only the way on the host is offered', async () => {
    const blocked = 'This container keeps its settings inside itself: nothing is mounted on /home/nfa/nfa/config.';
    const view = page({ success: true, docker: true, inplace: { blocked, source: usable.source } });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-bare'), 'none');
    assert.equal(view.shown('update-docker'), 'block');
    assert.equal(view.shown('update-inplace-warning'), 'block');
    assert.equal(view.shown('update-host-required'), 'none');
    assert.deepEqual(view.warnings(), [blocked]);
    assert.equal(view.run('updateInContainer'), false);
});

test('only an image blocker offers commands on entry or when starting an update', async () => {
    const blocked = 'This image predates in-place updates.';
    const view = page({ docker: true, inplace: { blocked, host_update_required: true } });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-host-required'), 'block');
    assert.equal(view.shown('update-bare'), 'none');
    assert.deepEqual(view.warnings(), [blocked]);
    view.context.updateStartFailed({ docker: true, error: 'Mount config first.', host_update_required: false });
    assert.equal(view.shown('update-host-required'), 'none');
    assert.deepEqual(view.warnings(), ['Mount config first.']);
    view.context.updateStartFailed({ docker: true, error: blocked, host_update_required: true });
    assert.equal(view.shown('update-host-required'), 'block');
});

test('live and reopened refused jobs show copy only for the image requirement in either request order', async () => {
    for (const action of ['pollUpdateLog()', 'showUpdateLog()']) {
        for (const environmentFirst of [true, false]) {
            const view = page({ docker: true, inplace: usable });
            const status = [], marks = [];
            const log = { success: true, done: true, ok: false, job_id: 'job1', exit_code: 3,
                log: 'ERROR: NFA 0.1.70 needs a newer image', host_update_required: true };
            Object.assign(view.context, {
                updatePollEpoch: 1, updatePollTimer: null, updateJobId: 'job1', updateActive: true,
                fetchUpdateLog: async () => log, clearUpdatePolling() {},
                setStatus: (id, message, state) => status.push([id, message, state]),
                markDone: (name, done) => marks.push([name, done]),
            });
            if (environmentFirst) await view.context.checkDockerForUpdate();
            await view.run(action);
            if (!environmentFirst) await view.context.checkDockerForUpdate();
            assert.equal(view.shown('update-host-required'), 'block');
            assert.equal(view.shown('update-bare'), 'block');
            assert.equal(view.elements.get('update-output').textContent, log.log);
            assert.match(status.at(-1)[1], /Docker Host Update Required/);
            assert.deepEqual(marks, [['update', false]]);
            view.context.showUpdateEnvironment(true, { blocked: 'Config volume required' });
            assert.equal(view.shown('update-host-required'), 'none');
            view.context.showUpdateEnvironment(true, usable);
            view.context.setUpdateButtons(true);
            assert.equal(view.shown('update-host-required'), 'none');
            log.host_update_required = false;
            await view.run(action);
            assert.equal(view.shown('update-host-required'), 'none');
            assert.doesNotMatch(status.at(-1)[1], /Docker Host Update Required/);
        }
    }
});

test('copy uses fixed commands and works on HTTP or leaves the text selected on denial', async () => {
    for (const mode of ['clipboard', 'http', 'denied', 'blocked', 'unsupported']) {
        const view = page({ docker: true, inplace: { blocked: 'Old image', host_update_required: true } });
        const commands = view.elements.get('update-host-commands');
        const result = view.elements.get('update-host-copy-status');
        const copied = [];
        Object.assign(commands, {
            value: 'sample command', focus() {}, select() { this.selected = true; },
        });
        if (mode !== 'http') view.context.navigator.clipboard = {
            async writeText(text) {
                if (mode !== 'clipboard') throw Error('denied');
                copied.push(text);
            },
        };
        view.context.document.execCommand = cmd => {
            assert.equal(cmd, 'copy');
            assert.equal(commands.selected, true);
            if (mode === 'blocked') return false;
            if (mode === 'unsupported') throw Error('unavailable');
            copied.push(commands.value);
            return true;
        };
        await view.context.checkDockerForUpdate();
        assert.deepEqual(copied, []);
        await view.context.copyDockerHostCommands();
        if (mode === 'blocked' || mode === 'unsupported') {
            assert.deepEqual(copied, []);
            assert.equal(result.state, 'err');
            assert.match(result.textContent, /Ctrl\+C/);
            assert.equal(commands.selected, true);
        } else {
            assert.deepEqual(copied, [commands.value]);
            assert.equal(result.state, 'ok');
        }
    }
});

test('a container created again from an older image is told to update again', async () => {
    const view = page({ success: true, docker: true, inplace: { ...usable, version: '0.1.9', image_version: '0.1.9', data_version: '0.1.10', behind_data: true } });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-bare'), 'block');
    assert.deepEqual(view.warnings(), [
        'This container runs NFA 0.1.9, but its data was last used by NFA 0.1.10: it was created again from an older image, or an update did not start. Update it again here, or load the newer image on the host.',
    ]);
    assert.equal(view.shown('update-inplace-versions'), 'none');
});

test('an update that was taken out again says why', async () => {
    const reason = 'NFA 0.1.10 did not get as far as its web server when it was started; NFA 0.1.9 was put back.';
    const view = page({ success: true, docker: true, inplace: { ...usable, behind_data: true, version: '0.1.9', data_version: '0.1.10', last: { state: 'failed', from: '0.1.9', to: '0.1.10', reason } } });
    await view.context.checkDockerForUpdate();
    const lines = view.warnings();
    assert.equal(lines.length, 2);
    assert.match(lines[0], /^This container runs NFA 0\.1\.9, but its data was last used by NFA 0\.1\.10/);
    assert.equal(lines[1], 'The last update: ' + reason);
    // An update that went well leaves no warning.
    const fine = page({ success: true, docker: true, inplace: { ...usable, last: { state: 'active', to: '0.1.10' } } });
    await fine.context.checkDockerForUpdate();
    assert.deepEqual(fine.warnings(), []);
});

test('old files that could not be put back yet are named as well', async () => {
    const reason = 'NFA 0.1.10 could not be put in place (no room); NFA 0.1.9 stays. Putting NFA 0.1.9 back failed as well (no room). It is tried again when the container is started again; creating the container again on the host returns it to the NFA of its image.';
    const view = page({ success: true, docker: true, inplace: { ...usable, last: { state: 'restoring', from: '0.1.9', to: '0.1.10', reason } } });
    await view.context.checkDockerForUpdate();
    assert.deepEqual(view.warnings(), ['The last update: ' + reason]);
    assert.equal(view.shown('update-inplace-warning'), 'block');
});

test('a container that does not say what it can do is sent to the host', async () => {
    const view = page({ success: true, docker: true, volatile: [] });
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-bare'), 'none');
    assert.equal(view.shown('update-docker'), 'block');
    assert.deepEqual(view.warnings(), [
        'This container did not say whether a release can be put into it. Update on the host that runs it, with the steps under Updating in DOCKER.md.',
    ]);
});

test('no answer at all leaves the native view', async () => {
    const view = page(new Error('offline'));
    await view.context.checkDockerForUpdate();
    assert.equal(view.shown('update-bare'), 'block');
    assert.equal(view.shown('update-docker'), 'none');
    assert.equal(view.shown('update-inplace-warning'), 'none');
});

test('text from the server is shown as text', async () => {
    const view = page({ success: true, docker: true, inplace: { blocked: '<img src=x onerror=alert(1)>', source: usable.source } });
    await view.context.checkDockerForUpdate();
    assert.deepEqual(view.warnings(), ['<img src=x onerror=alert(1)>']);
    assert.doesNotMatch(source, /innerHTML/);
});

test('the page has what the functions switch, in the order it is read', () => {
    for (const id of IDS) assert.equal(html.split(`id="${id}"`).length, 2, id);
    const order = ['id="update-inplace-warning"', '<div id="update-bare">', 'id="update-inplace-notes"',
        'id="update-native-notes"', 'id="update-backup-row"', 'id="update-btn"', 'id="offline-backup-row"',
        '<div id="update-docker"'].map(mark => html.indexOf(mark));
    assert.deepEqual(order, [...order].sort((a, b) => a - b));
    const notes = cut('id="update-inplace-notes"', 'id="update-native-notes"');
    assert.match(notes, /puts the files of the newer release into this container and starts the container again/);
    assert.match(notes, /The image is left as it is: a container that is created again runs the NFA of its image/);
    assert.match(notes, /A release that needs a new image says so in the output and is installed on the host/);
    assert.match(notes, /the <strong>container restarts<\/strong>/);
    assert.match(notes, /a restart policy of <code>unless-stopped<\/code> \(<code>--restart unless-stopped<\/code> in the guide\) or <code>always<\/code>/);
    assert.match(notes, /with <code>on-failure<\/code> or without a policy it stays down/);
    assert.match(notes, /stays down until it is started on the host with <code>docker start<\/code>/);
    assert.match(notes, /A release that does not start is taken out again at the start after it/);
    // Both statuses of a running update are chosen by where it runs.
    assert.equal(html.split("setStatus('update-status', updateProgressText(), 'info');").length, 3);
});

test('a committed native update with a failed web health check stays visible after reopening', async () => {
    const pollSource = cut('async function pollUpdateLog(', '/* ---- Schedules');
    for (const action of ['pollUpdateLog()', 'showUpdateLog()']) {
        const statuses = [], marks = [];
        const context = vm.createContext({
            updatePollEpoch: 1, updatePollTimer: null, updateJobId: 'job1', updateActive: true,
            document: { getElementById: () => ({ scrollHeight: 1, scrollTop: 0, clientHeight: 1 }) },
            setUpdateButtons() {}, clearUpdatePolling() {}, showDockerHostCommands() {},
            setStatus: (id, message, state) => statuses.push([id, message, state]),
            markDone: (name, done) => marks.push([name, done]),
            fetchUpdateLog: async () => ({
                success: true, done: true, ok: false, job_id: 'job1', web_unhealthy: true,
                exit_code: 69, log: 'NFA files installed. The authentication API is unavailable.',
            }),
        });
        await vm.runInContext(pollSource + '\n' + action, context);
        assert.equal(statuses.length, 1);
        assert.match(statuses[0][1], /authentication API/);
        assert.equal(statuses[0][2], 'err');
        assert.deepEqual(marks, [['update', false]]);
    }
});

test('Setup shows an unconfirmed data version until the next successful confirmation', async () => {
    const reason = 'Could not record NFA 0.1.10 beside its data';
    const inplace = { ...usable, last: { state: 'unconfirmed', reason } };
    const view = page({ success: true, docker: true, inplace });
    await view.context.checkDockerForUpdate();
    assert.deepEqual(view.warnings(), [reason]);
    view.context.showUpdateEnvironment(true, { ...usable, last: { state: 'active' } });
    assert.deepEqual(view.warnings(), []);
});
