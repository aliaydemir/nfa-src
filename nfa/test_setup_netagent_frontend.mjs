// Setup > NetAgent: what the step shows of an installation, and that an
// install is an upload followed by a job whose log is followed to its end.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/setup.html', import.meta.url), 'utf8');

function slice(from, to) {
    const start = page.indexOf(from);
    const end = page.indexOf(to, start);
    assert.ok(start > 0 && end > start, from);
    return page.slice(start, end);
}

function harness({ replies = [], upload = { success: true, path: '/tmp/nfa-upload-src.abc123.tar.gz' }, confirm = true } = {}) {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, { textContent: '', style: {}, value: '', disabled: false, files: [], scrollTop: 0, scrollHeight: 10 });
        return elements.get(id);
    };
    const posts = [], statuses = new Map(), timers = [];
    const context = {
        document: { getElementById: element },
        location: { hostname: 'nfa.example' },
        window: { confirm: () => confirm },
        setStatus: (id, message, kind) => statuses.set(id, { message, kind }),
        setTimeout: fn => { timers.push(fn); return timers.length; },
        uploadOfflinePackage: async (file, progress) => { progress(50, 100); return upload; },
        fetch: async (url, options) => {
            posts.push(JSON.parse(options.body));
            const next = replies.shift();
            if (next instanceof Error) throw next;
            return { json: async () => next };
        },
    };
    vm.createContext(context);
    vm.runInContext(slice('/* ---- Add-on: NetAgent', '/* ---- A container without volumes'), context);
    return {
        context, posts, element, timers,
        status: () => statuses.get('na-status'),
        text: id => element(id).textContent,
    };
}

const flush = () => new Promise(resolve => setImmediate(resolve));

const installed = { success: true, docker: false, installed: true, version: '1.3.0', directory: '/home/nfa/netagent', unit: true, service: 'active', port: 8787 };

test('the step is part of Setup and loads its state when it is opened', () => {
    assert.match(page, /\{ key:'netagent', label:'NetAgent', +desc:'[^']+', group:'Add-ons', optional:true \}/);
    assert.ok(page.includes("if (key === 'netagent') loadNetAgent();"));
    assert.ok(page.includes('<div class="su-panel" data-step-key="netagent">'));
});

test('after a reload of the page an install is followed on, and its log is there', async () => {
    assert.ok(page.includes("if (key === 'netagent' && !naLogShown) { naLogShown = true; naResume(); }"));
    const h = harness({ replies: [{ success: true, running: true, job_id: 'a', log: 'copying' }, { success: true, done: true, ok: true, log: 'login: admin' }, installed] });
    await h.context.naResume();
    assert.deepEqual([h.text('na-output'), h.status().message, h.element('na-install-btn').disabled], ['copying', 'Installing\u2026', true]);
    h.timers.shift()();
    await flush(); await flush();
    assert.deepEqual([h.text('na-output'), h.status().kind, h.element('na-install-btn').disabled], ['login: admin', 'ok', false]);
    // The state answers after the log: the buttons were open again, and did nothing
    const late = harness({ replies: [{ success: true, running: true, job_id: 'a', log: 'copying' }, installed] });
    const state = late.context.naResume().then(() => late.context.naShow(installed));
    await state;
    assert.deepEqual(['na-install-btn', 'na-file', 'na-remove-btn', 'na-refresh-btn'].map(id => late.element(id).disabled), [true, true, true, true]);
    // One that ended before: the log, and nothing to wait for
    const ended = harness({ replies: [{ success: true, done: true, ok: true, running: false, log: 'login: admin' }] });
    await ended.context.naResume();
    assert.deepEqual([ended.text('na-output'), ended.status(), ended.timers.length], ['login: admin', undefined, 0]);
    const never = harness({ replies: [{ success: true, done: false, running: false, log: '' }] });
    await never.context.naResume();
    assert.deepEqual([never.text('na-output'), never.timers.length], ['', 0]);
});

test('a host without NetAgent offers the install and no link', async () => {
    const h = harness({ replies: [{ success: true, docker: false, installed: false, unit: false, service: 'inactive', port: 8787 }] });
    await h.context.loadNetAgent();
    assert.deepEqual(h.posts, [{ action: 'netagent-status' }]);
    assert.equal(h.text('na-installed'), 'no');
    assert.equal(h.text('na-service'), 'not installed');
    assert.equal(h.element('na-link').style.display, 'none');
    assert.equal(h.text('na-install-btn'), 'Upload & install');
    assert.equal(h.element('na-remove-btn').style.display, 'none');
});

test('a running NetAgent shows its version, a link to its web UI and the removal', async () => {
    const h = harness({ replies: [installed] });
    await h.context.loadNetAgent();
    assert.equal(h.text('na-installed'), 'NetAgent 1.3.0 in /home/nfa/netagent');
    assert.equal(h.text('na-service'), 'active');
    assert.equal(h.element('na-link').href, 'http://nfa.example:8787/');
    assert.equal(h.element('na-link').style.display, '');
    assert.equal(h.text('na-install-btn'), 'Upload & upgrade');
    assert.equal(h.element('na-remove-btn').style.display, '');
});

test('a service that is not running gets no link', async () => {
    const h = harness({ replies: [{ ...installed, service: 'failed' }] });
    await h.context.loadNetAgent();
    assert.equal(h.text('na-service'), 'failed');
    assert.equal(h.element('na-link').style.display, 'none');
});

test('an image that cannot run NetAgent says so and offers nothing', async () => {
    const h = harness({ replies: [{ success: true, docker: true, installed: false, error: 'This image cannot run NetAgent: update the container.' }] });
    await h.context.loadNetAgent();
    assert.equal(h.element('na-docker').style.display, 'block');
    assert.equal(h.text('na-docker'), 'This image cannot run NetAgent: update the container.');
    assert.equal(h.element('na-body').style.display, 'none');
});

test('in a container the step installs, and says what NetAgent needs from outside', async () => {
    const state = { success: true, docker: false, container: true, installed: true, version: '1.3.0', directory: '/home/nfa/netagent', unit: true, service: 'active', port: 8787 };
    const kept = harness({ replies: [{ ...state, volume: true }] });
    await kept.context.loadNetAgent();
    assert.equal(kept.element('na-body').style.display, '');
    assert.equal(kept.element('na-container').style.display, 'block');
    assert.equal(kept.element('na-container').className, 'note');
    assert.match(kept.text('na-container'), /answers on port 8787 of the container, which has to be published \(-p 8787:8787\) unless the container is on the network of the host; published on another host port, it is that port to open\. It is kept in the volume on \/home\/nfa\/netagent\.$/);
    // What is true of a host with systemd is not shown here.
    assert.equal(kept.element('na-native-note').style.display, 'none');
    assert.equal(kept.text('na-service'), 'active');
    assert.equal(kept.element('na-link').href, 'http://nfa.example:8787/');

    const lost = harness({ replies: [{ ...state, volume: false }] });
    await lost.context.loadNetAgent();
    assert.equal(lost.element('na-container').className, 'note danger-note');
    assert.match(lost.text('na-container'), /No volume is mounted on \/home\/nfa\/netagent: NetAgent, its reports and its settings are lost when the container is created again\. See NetAgent in DOCKER\.md\.$/);
});

test('the link and the container note use the port NetAgent is set to', async () => {
    const h = harness({ replies: [{ ...installed, port: 9441 }] });
    await h.context.loadNetAgent();
    assert.equal(h.element('na-link').href, 'http://nfa.example:9441/');
    const c = harness({ replies: [{ ...installed, container: true, volume: true, port: 9441 }] });
    await c.context.loadNetAgent();
    assert.match(c.text('na-container'), /answers on port 9441 of the container, which has to be published \(-p 9441:9441\)/);
    assert.equal(c.element('na-link').href, 'http://nfa.example:9441/');
});

test('a service that runs another NetAgent is shown and left alone', async () => {
    const h = harness({ replies: [{ ...installed, installed: false, version: '', foreign: '/opt/other/netagent' }] });
    await h.context.loadNetAgent();
    assert.equal(h.element('na-install-btn').disabled, true);
    assert.equal(h.element('na-file').disabled, true);
    assert.equal(h.element('na-remove-btn').disabled, true);
    assert.deepEqual(h.status(), { message: 'netagent.service runs /opt/other/netagent, not /home/nfa/netagent/netagent: that NetAgent was not installed from this page. Update or remove it where it is installed.', kind: 'info' });
    // A refresh that ends leaves the buttons as they are.
    h.context.naSetBusy(false);
    assert.equal(h.element('na-install-btn').disabled, true);
    assert.equal(h.element('na-remove-btn').disabled, true);

    const own = harness({ replies: [installed] });
    await own.context.loadNetAgent();
    assert.equal(own.element('na-install-btn').disabled, false);
    assert.equal(own.element('na-remove-btn').disabled, false);
});

test('on a host the container note is hidden and the systemd note shown', async () => {
    const h = harness({ replies: [installed] });
    await h.context.loadNetAgent();
    assert.equal(h.element('na-container').style.display, 'none');
    assert.equal(h.element('na-native-note').style.display, '');
});

test('install uploads the archive, starts the job and follows its log to the end', async () => {
    const h = harness({ replies: [
        { success: true, job_id: 'a'.repeat(32) },
        { success: true, done: false, log: '=== NetAgent install ===' },
        { success: true, done: true, ok: true, exit_code: 0, log: '=== NetAgent install ===\nnetagent 1.3.0' },
        installed,
    ] });
    h.element('na-file').files = [{ name: 'netagent.tar.gz', size: 2 * 1048576 }];
    await h.context.installNetAgent();
    await flush();                     // the first poll is not waited for
    assert.deepEqual(h.posts.slice(0, 2), [
        { action: 'netagent-install', path: '/tmp/nfa-upload-src.abc123.tar.gz' }, { action: 'netagent-log' }]);
    assert.equal(h.element('na-install-btn').disabled, true);
    assert.equal(h.text('na-output'), '=== NetAgent install ===');
    await h.timers.shift()();          // the next poll
    await flush();
    assert.equal(h.text('na-output'), '=== NetAgent install ===\nnetagent 1.3.0');
    assert.deepEqual(h.status(), { message: 'NetAgent is installed ✓', kind: 'ok' });
    assert.equal(h.element('na-install-btn').disabled, false);
    assert.equal(h.posts.at(-1).action, 'netagent-status');
    assert.equal(h.text('na-installed'), 'NetAgent 1.3.0 in /home/nfa/netagent');
});

test('a failed install says so with its exit status and frees the buttons', async () => {
    const h = harness({ replies: [
        { success: true, job_id: 'a'.repeat(32) },
        { success: true, done: true, ok: false, exit_code: 1, log: 'ERROR: the archive lacks web/login.html' },
        { success: true, docker: false, installed: false, unit: false },
    ] });
    h.element('na-file').files = [{ name: 'netagent.tar.gz', size: 100 }];
    await h.context.installNetAgent();
    await flush();
    assert.deepEqual(h.status(), { message: 'The install failed (exit 1); the log above says where.', kind: 'err' });
    assert.equal(h.element('na-install-btn').disabled, false);
});

test('an install that the restart of the server ended is not waited for', async () => {
    const h = harness({ replies: [
        { success: true, job_id: 'a'.repeat(32) },
        { success: true, done: false, running: true, job_id: 'a'.repeat(32), log: 'unpacking' },
        { success: true, done: false, running: false, job_id: 'a'.repeat(32), log: 'unpacking' },
    ] });
    h.element('na-file').files = [{ name: 'netagent.tar.gz', size: 100 }];
    await h.context.installNetAgent();
    await flush();
    assert.equal(h.element('na-install-btn').disabled, true);
    await h.timers.shift()();
    await flush();
    assert.match(h.status().message, /^The install was interrupted/);
    assert.equal(h.element('na-install-btn').disabled, false);
    assert.equal(h.timers.length, 0);
});

test('nothing is started without a file, after a refused upload or a refused start', async () => {
    const none = harness();
    await none.context.installNetAgent();
    assert.deepEqual(none.posts, []);
    assert.equal(none.status().message, 'Choose the NetAgent archive (.tar.gz) first.');

    const refusedUpload = harness({ upload: { success: false, error: 'Upload is not a valid .tar.gz (gzip) file.' } });
    refusedUpload.element('na-file').files = [{ name: 'x.zip', size: 10 }];
    await refusedUpload.context.installNetAgent();
    assert.deepEqual(refusedUpload.posts, []);
    assert.equal(refusedUpload.status().message, 'Not installed: Upload is not a valid .tar.gz (gzip) file.');

    const busy = harness({ replies: [{ success: false, conflict: true, error: 'Another netagent job is already active' }] });
    busy.element('na-file').files = [{ name: 'netagent.tar.gz', size: 10 }];
    await busy.context.installNetAgent();
    assert.equal(busy.status().message, 'Not installed: Another netagent job is already active');
    assert.equal(busy.element('na-install-btn').disabled, false);
});

test('the service is removed only after a confirmation, and the answer is shown', async () => {
    const declined = harness({ confirm: false });
    await declined.context.removeNetAgent();
    assert.deepEqual(declined.posts, []);

    const h = harness({ replies: [{ success: true, docker: false, installed: true, version: '1.3.0', directory: '/home/nfa/netagent', unit: false, service: 'inactive', message: 'The service was stopped and removed. NetAgent\'s files were kept.' }] });
    await h.context.removeNetAgent();
    assert.deepEqual(h.posts, [{ action: 'netagent-uninstall', confirm: true }]);
    assert.equal(h.text('na-service'), 'not installed');
    assert.equal(h.status().message, 'The service was stopped and removed. NetAgent\'s files were kept.');
});

test('a git checkout is shown as one and takes no archive', async () => {
    const h = harness({ replies: [{ ...installed, checkout: true }] });
    await h.context.loadNetAgent();
    assert.equal(h.text('na-installed'), 'NetAgent 1.3.0 in /home/nfa/netagent (git checkout)');
    assert.equal(h.element('na-install-btn').disabled, true);
    assert.equal(h.element('na-file').disabled, true);
    assert.match(h.status().message, /^This NetAgent is a git checkout: update it with NetAgent itself/);
    h.element('na-file').files = [{ name: 'netagent.tar.gz', size: 10 }];
    await h.context.installNetAgent();
    assert.equal(h.posts.length, 1);   // the status only: nothing was uploaded or started
    assert.equal(h.element('na-remove-btn').style.display, '');
});
