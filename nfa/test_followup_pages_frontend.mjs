// Page follow-ups of the login check on /configs/, /hstr/ and /monitor-results/.
//
// Those trees are now answered only after a CGI session gate, so every such
// request needs a free fcgiwrap worker for a moment. A page that keeps as many
// device commands in flight as there are workers starves that gate for every
// logged-in user, so the pages' own fan-outs have to stay below the default
// worker count. The remaining tests cover page texts and error handling that
// went stale with the same change set. The real page code is run in node:vm.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));

function fragment(source, start, end) {
    const from = source.indexOf(start);
    assert.notEqual(from, -1, 'not found: ' + start);
    const to = source.indexOf(end, from);
    assert.notEqual(to, -1, 'not found: ' + end);
    return source.slice(from, to);
}

// Worker count of an installation that sets nothing: the container
// entrypoint default and the native systemd drop-in.
function defaultWorkers() {
    const container = read('docker/docker-entrypoint.sh')
        .match(/^NFA_FCGI_WORKERS="\$\{NFA_FCGI_WORKERS:-(\d+)\}"$/m);
    const native = read('etc/systemd/system/fcgiwrap.service.d/nfa-workers.conf')
        .match(/^ExecStart=\/usr\/sbin\/fcgiwrap -f -c (\d+)$/m);
    assert.ok(container, 'container default worker count not found');
    assert.ok(native, 'native default worker count not found');
    return Math.min(Number(container[1]), Number(native[1]));
}

// fetch stub: every request stays open across an event-loop turn, and the
// highest number of requests open at once is kept per API action.
function trackedFetch(reply) {
    const calls = [], open = {}, peak = {};
    const fetch = async (url, options = {}) => {
        const query = new URL(url, 'http://nfa.test').searchParams;
        const call = { action: query.get('action'), hostname: query.get('hostname'),
            body: options.body ? JSON.parse(options.body) : null };
        calls.push(call);
        open[call.action] = (open[call.action] || 0) + 1;
        peak[call.action] = Math.max(peak[call.action] || 0, open[call.action]);
        try {
            await settle();
            const data = reply(call);
            return { ok: true, status: 200, json: async () => data };
        } finally {
            open[call.action]--;
        }
    };
    return { fetch, calls, peak: action => peak[action] || 0 };
}

function stubElements() {
    const elements = new Map();
    return id => {
        if (!elements.has(id)) {
            const classes = new Set();
            elements.set(id, {
                value: '', textContent: '', innerHTML: '', className: '', style: {}, disabled: true,
                classList: { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) },
                querySelector: () => ({ className: '', textContent: '', innerHTML: '' }),
            });
        }
        return elements.get(id);
    };
}

const devices = Array.from({ length: 10 }, (_, i) => `leaf-${i + 1}`);

test('Commands page keeps fewer device commands in flight than the default worker pool', async () => {
    const script = read('html/commands.html').match(/<script>([\s\S]*?)<\/script>/)[1];
    const net = trackedFetch(call => ({ success: true, output: 'up ' + call.body.device }));
    const element = stubElements();
    const context = vm.createContext({
        console, setTimeout, clearTimeout, AbortController, fetch: net.fetch,
        document: { getElementById: element, addEventListener() {} },
    });
    vm.runInContext(script, context);
    const pool = vm.runInContext('POOL', context);
    vm.runInContext(`${JSON.stringify(devices)}.forEach(name => selected.add(name))`, context);
    await context.runOnTarget('uptime');

    assert.ok(Number.isInteger(pool) && pool >= 1);
    assert.ok(pool < defaultWorkers(), `POOL ${pool} leaves no fcgiwrap worker free`);
    assert.equal(net.peak('run-device-command'), pool);
    assert.deepEqual(net.calls.map(c => c.body.device).sort(), [...devices].sort());
    assert.match(element('resSummary').innerHTML, /OK: 10\b/);
    assert.match(element('resSummary').innerHTML, /Started: <span class="s-val">\d{4}-\d\d-\d\d \d\d:\d\d:\d\d<\/span>/);
});

// A switch takes one command at a time. The page itself, a colleague or a command that was stopped can hold it for half a minute.
function commandsPage(reply) {
    const net = trackedFetch(reply), element = stubElements(), waits = [], went = [];
    const context = vm.createContext({ console, clearTimeout() {}, AbortController, fetch: net.fetch,
        setTimeout: (done, ms) => { if (ms < 10000) { waits.push(ms); setImmediate(done); } return 0; },
        NFAAuth: { redirectToLogin: () => went.push('login') }, document: { getElementById: element, addEventListener() {} } });
    vm.runInContext(read('html/commands.html').match(/<script>([\s\S]*?)<\/script>/)[1], context);
    return { context, element, net, waits, went, run: async () => { vm.runInContext("selected.add('leaf-1')", context); await context.runOnTarget('uptime'); } };
}

test('Commands waits for a switch that still answers another command, and goes to the login page without a session', async () => {
    let asked = 0;
    const page = commandsPage(() => (++asked < 9 ? { success: false, error_code: 'device_busy', error: 'busy' } : { success: true, output: 'up 3 days' }));
    await page.run();
    assert.match(page.element('resSummary').innerHTML, /OK: 1\b/);
    assert.ok(page.waits.reduce((sum, ms) => sum + ms, 0) > 15000);
    const never = commandsPage(() => ({ success: false, error_code: 'device_busy', error: 'busy' }));
    await never.run();
    assert.ok(never.waits.reduce((sum, ms) => sum + ms, 0) >= 30000, 'no command holds a switch longer');

    const ended = commandsPage(() => ({ success: false, error: 'Not authenticated' }));
    ended.context.fetch = async () => ({ status: 401, ok: false, json: async () => ({ success: false, error: 'Not authenticated' }) });
    await ended.run();
    assert.deepEqual(ended.went, ['login']);
});

test('Commands selects what its list shows for a name that was pasted with a blank', () => {
    const page = commandsPage(() => ({}));
    vm.runInContext("allHostnames = ['leaf-1', 'spine-1']; devicesByGroup = { leafs: ['leaf-1'] };", page.context);
    page.element('deviceSearch').value = 'Leaf-1 ';
    assert.deepEqual([...vm.runInContext('allFilteredNames()', page.context)], ['leaf-1']);
    assert.deepEqual([...vm.runInContext("groupFilteredNames('leafs')", page.context)], ['leaf-1']);
});

test('the Command Runner of Details shows what came before a deadline, and the end of a long failure', async () => {
    const source = askSwitch() + fragment(read('html/device.html'), '        async function runCommand(cmd) {', '        function runVrfCommand(');
    const run = async (answers, status = 200) => {
        const element = stubElements(), went = [], shown = [];
        element('commandOutput').scrollIntoView = () => {};
        const context = vm.createContext({ console, Date, setTimeout: done => setImmediate(done), commandRequestId: 0, getDeviceRequestContext: () => ({ device: 'leaf-1', generation: 1 }),
            isCurrentDeviceRequest: () => true, NFAAuth: { redirectToLogin: () => went.push('login') }, document: { getElementById: element, querySelectorAll: () => [] },
            fetch: async () => { shown.push(element('cmdResult').textContent); return { ok: status === 200, status, json: async () => (answers.length > 1 ? answers.shift() : answers[0]) }; } });
        vm.runInContext(source, context);
        await context.runCommand('sudo dmesg');
        return { text: element('cmdResult').textContent, went, shown };
    };
    const busy = { success: false, error_code: 'device_busy', error: 'Another command is already running on this device' };
    const waited = await run([busy, busy, { success: true, output: 'fine' }]);
    assert.deepEqual([waited.text, waited.shown], ['fine', ['Running...', ...Array(2).fill('Running... the switch still answers another command')]]);
    assert.equal((await run([{ success: false, timed_out: true, error: 'Command timed out (30s)', output: 'line 1\nline 2' }])).text, 'Error: Command timed out (30s)\n\nline 1\nline 2');
    const long = 'x'.repeat(3000) + '\nthe reason';
    assert.equal((await run([{ success: false, error: long.slice(0, 1000), output: long, error_output: '' }])).text, long);
    assert.equal((await run([{ success: false, error: 'Command is not allowed' }])).text, 'Error: Command is not allowed');
    assert.deepEqual((await run([{ success: false }], 401)).went, ['login']);
});

// What a page of Details asks a switch goes through this
const askSwitch = () => fragment(read('html/device.html'), '        let switchTurn = ', '        function setElementMessage(');

// "No bundle found", four seconds after "started", and the bundle of the incident had been deleted before
test('cl-support keeps the old bundle until the new one is there, and says why none was made', async () => {
    const source = askSwitch() + fragment(read('html/device.html'), '        let clsupportFilePath = null;', '        async function checkClSupportStatus(');
    const OLD = '/var/support/cl_support_leaf-1_20261230_101500.txz', NEW = '/var/support/cl_support_leaf-1_20261231_060000.txz';
    const generate = async ({ after, log, busy, reload, then, leaves }) => {
        const element = stubElements(), sent = [], kept = new Map(), notes = [];
        let tick = null, started = false, clock = 0;
        const globals = () => ({ console, encodeURIComponent, setTimeout: done => setImmediate(done), Date: { now: () => (clock += 9000) }, clsupportRequestId: 0,
            sessionStorage: { getItem: key => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: key => kept.delete(key) }, clsupportOperationId: 0, showNotification: text => notes.push(text), showConfirmModal() {},
            setInterval: run => { tick = run; return 1; }, clearInterval() { tick = null; }, getDeviceRequestContext: () => ({ device: 'leaf-1', generation: 1 }),
            isCurrentDeviceRequest: () => !(leaves && sent.length), window: { addEventListener() {} }, document: { getElementById: element },
            fetch: async (url, options) => {
                const command = JSON.parse(options.body).command || new URL(url, 'http://nfa.test').searchParams.get('action');
                sent.push(command);
                if (command === 'start-clsupport') started = true;
                const answer = command.startsWith('ls ') ? (busy ? { success: false, error_code: 'device_busy', error: 'busy' }
                    : { success: true, output: (started ? after : [OLD]).join('\r\n') + '\r\n' })
                    : command.startsWith('pgrep') ? { success: false, exit_code: 1, output: '' } : command.startsWith('cat') ? { success: true, output: log } : { success: true };
                return { ok: true, status: 200, json: async () => answer };
            } });
        const context = vm.createContext(globals());
        vm.runInContext(source, context);
        if (then === 'early') {
            // Generate, while the tab still says "Checking...": that look knows nothing of it
            const look = context.loadClSupportStatus({ device: 'leaf-1', generation: 1 });
            await Promise.all([context.executeGenerateClSupport({ device: 'leaf-1', generation: 1 }), look]);
            return element('clsupportStatus').textContent;
        }
        await context.executeGenerateClSupport({ device: 'leaf-1', generation: 1 });
        if (then === 'back') leaves = busy = false;
        if (then === 'other switch') await context.executeGenerateClSupport({ device: 'leaf-2', generation: 1 });
        if (then) for (const _look of [1, 2]) await context.loadClSupportStatus({ device: 'leaf-1', generation: 1 });
        else if (reload) {
            const again = vm.createContext(globals());
            vm.runInContext(source, again);
            await again.loadClSupportStatus({ device: 'leaf-1', generation: 1 });
        } else if (tick) await tick();
        return { sent, notes, status: element('clsupportStatus').textContent, path: element('clsupportFilePath').textContent, shown: element('clsupportResult').style.display };
    };
    const well = await generate({ after: [NEW, OLD] });
    assert.deepEqual([well.status, well.path, well.shown], ['Bundle ready, made 2026-12-31 06:00 by the clock of the switch', NEW, 'block']);
    assert.deepEqual(well.sent.filter(command => /rm/.test(command)), [`sudo rm -f "${OLD}"`]);
    assert.ok(well.sent.indexOf('start-clsupport') < well.sent.findIndex(command => /rm/.test(command)));

    const failed = await generate({ after: [OLD], log: 'nohup: ignoring input\nsudo: cl-support: command not found\n' });
    assert.deepEqual([failed.status, failed.path, failed.shown],
        ['No new bundle was made. The switch says: sudo: cl-support: command not found. Below is the one from before.', OLD, 'block']);
    assert.deepEqual(failed.sent.filter(command => /rm/.test(command)), []);
    const nothing = await generate({ after: [], log: '' });
    assert.deepEqual([nothing.status, nothing.shown], ['No new bundle was made. The switch does not say why.', 'none']);

    // F5 in the minutes it takes: "Bundle ready" in green, with the old one; and the old ones stayed on the switch
    const lost = await generate({ after: [OLD], log: 'tar: No space left on device\n', reload: true });
    assert.equal(lost.status, 'No new bundle was made. The switch says: tar: No space left on device. Below is the one from before.');
    const found = await generate({ after: [NEW, OLD], reload: true });
    assert.deepEqual([found.path, found.sent.filter(command => /rm/.test(command))], [NEW, [`sudo rm -f "${OLD}"`]]);

    // The reason was said once, behind the tab that was open; the next look said "Bundle ready" in green
    for (const then of ['again', 'other switch']) {
        assert.equal((await generate({ after: [OLD], log: 'tar: No space left on device\n', then })).status, lost.status, then);
        const made = await generate({ after: [NEW, OLD], then });
        assert.deepEqual([made.status, made.sent.filter(command => /rm/.test(command))], [well.status, [`sudo rm -f "${OLD}"`]], then);
    }
    assert.equal(await generate({ after: [OLD], log: '', then: 'early' }), 'Generating... (2-5 minutes)');

    // Three switches for one case, and on to the next one at once: two of three were never started, and nobody said so
    const left = await generate({ after: [NEW, OLD], leaves: true });
    assert.deepEqual([left.sent.includes('start-clsupport'), left.notes], [true, []]);
    const missed = await generate({ after: [NEW], busy: true, leaves: true });
    assert.deepEqual([missed.sent.includes('start-clsupport'), missed.notes], [false, ['cl-support of leaf-1 was not started: busy']]);
    // That note was there for a second, and back on the switch its tab said "Bundle ready" in green, of the old one
    const back = await generate({ after: [OLD], busy: true, leaves: true, then: 'back' });
    assert.deepEqual([back.status, back.sent.includes('start-clsupport')], ['cl-support was not started: busy. Below is the one from before.', false]);

    const busy = await generate({ after: [NEW], busy: true });
    assert.deepEqual([busy.status, busy.sent.includes('start-clsupport')], ['Error: busy', false]);
});

// Another switch in the list, or the Back button: the capture was stopped and deleted, and nobody asked
test('Details asks before it gives up a running capture', async () => {
    const page = read('html/device.html'), asked = [], went = [], pushed = [];
    let popped = null, there = 'leaf-2';
    const context = vm.createContext({ URL, activeCaptureContext: { device: 'leaf-1' }, deviceName: 'leaf-1', getDeviceNameFromLocation: () => there, showNoDeviceSelection: () => went.push('list'),
        showConfirmModal: (title, message, callback, button) => asked.push({ title, message, callback, button }),
        window: { location: { href: 'http://nfa.test/device.html?device=leaf-2' }, history: { pushState: (_state, _title, url) => pushed.push(url) },
            addEventListener: (name, run) => { if (name === 'popstate') popped = run; } } });
    vm.runInContext(fragment(page, '        function askToLeaveCapture(', '            // Re-clicking the already-selected device') + '            went.push(nextDevice);\n        }\n', Object.assign(context, { went }));
    context.selectDevice('leaf-2');
    assert.deepEqual([asked.length, asked[0].button, went.length], [1, 'Leave', 0]);
    assert.match(asked[0].message, /running on leaf-1\. When you leave the switch it is stopped, and its file is deleted/);
    asked[0].callback();
    assert.deepEqual(went, ['leaf-2']);
    vm.runInContext(fragment(page, "        window.addEventListener('popstate'", '        // Tab switching with lazy loading'), context);
    popped();
    assert.deepEqual([asked.length, went, pushed], [2, ['leaf-2'], ['/device.html?device=leaf-1']]);    // the address stays that of the switch that is shown
    there = '';     // the first switch since the menu: Back did nothing, and asked nothing
    popped();
    assert.deepEqual([asked.length, went], [3, ['leaf-2']]);
    asked[2].callback();
    assert.deepEqual([went, pushed.at(-1)], [['leaf-2', 'list'], '/device.html']);
    there = 'leaf-2';
    context.activeCaptureContext = null;
    popped();
    assert.deepEqual(went, ['leaf-2', 'list', 'leaf-2']);
    assert.match(page, /if \(clsupportPollingInterval \|\| clsupportStarting \|\| activeCaptureContext\) \{\n\s+e\.preventDefault\(\)/);
});

// "Command is not allowed from Device Details": the button of every "nv set" that Ask-AI suggests led there
test('a suggested change is copied and the Console opens, a check goes to Commands', async () => {
    const opened = [], copied = [];
    const element = () => ({ children: [], appendChild(child) { this.children.push(child); } });
    const context = vm.createContext({ document: { createElement: element }, navigator: {}, fallbackCopyText: text => copied.push(text),
        openInConsole: device => opened.push(['console', device]), encodeURIComponent, window: { location: {} } });
    vm.runInContext(fragment(read('html/ai.html'), 'function renderFixes(fixes) {', 'function openInCommands('), context);
    context.openInCommands = (device, command) => opened.push(['commands', device, command]);
    const fixes = [['leaf-1', 'nv set interface swp5 link state up'], ['leaf-1', 'nv config apply'], ['leaf-2', 'nv show interface swp5'], ['leaf-3', 'sudo journalctl -n 50']];
    const buttons = context.renderFixes(fixes.map(([device, command]) => ({ device, command }))).children;
    assert.deepEqual(buttons.map(button => button.children[2].textContent), ['Copy, open Console ›', 'Copy, open Console ›', 'Run in Commands ›', 'Run in Commands ›']);
    for (const button of buttons) await button.onclick();
    assert.deepEqual(copied, ['nv set interface swp5 link state up', 'nv config apply']);
    assert.deepEqual(opened, [['console', 'leaf-1'], ['console', 'leaf-1'], ['commands', ...fixes[2]], ['commands', ...fixes[3]]]);
    const label = command => context.renderFixes([{ device: 'leaf-1', command }]).children[0].children[2].textContent;
    assert.deepEqual(['nv config show -o commands', 'nv config diff', 'sudo systemctl status frr', 'ip link show swp1'].map(label), Array(4).fill('Run in Commands ›'));
    assert.deepEqual(['nv unset interface swp5', 'nv action clear', 'nv config history', 'sudo systemctl restart frr', 'sudo ifreload -a', 'sudo ip link set swp1 up'].map(label), Array(6).fill('Copy, open Console ›'));
    // The server says it, and knows more: "Run in Commands" stood beside `clear bgp`, which Commands refuses
    const known = (command, reads) => context.renderFixes([{ device: 'leaf-1', command, reads }]).children[0].children[2].textContent;
    assert.deepEqual([known('sudo vtysh -c "clear bgp *"', false), known('nv show vrf', false), known('sudo l1-show swp1', true)], ['Copy, open Console ›', 'Copy, open Console ›', 'Run in Commands ›']);
});

test('a suggestion for a group does not end in an empty Console', () => {
    const said = [], opened = [], hint = { textContent: '', style: { display: 'none' } };
    const context = vm.createContext({ allTargets: ['leaf-1', 'Leaf-2'], groupOrder: ['leafs', 'spines'], collapsed: {}, HOST_TARGET: '__host__', openTarget: target => opened.push(target),
        inventoryLoadedSuccessfully: true, switchTo: id => opened.push(id),
        renderList: () => opened.push('list'), showToast: text => said.push(text), document: { getElementById: () => hint } });
    vm.runInContext(fragment(read('html/console.html'), '    function openAsked(', '    async function loadDevices('), context);
    const PASTE = 'The command is on the clipboard: review it, then paste it.';
    context.openAsked('leaf-2', true);
    assert.deepEqual([opened, said], [['Leaf-2'], [PASTE]]);
    context.openAsked('Leafs', true);
    // The session of Leaf-2 was in front, with the cursor in it, and would have taken the paste
    assert.deepEqual([opened, context.collapsed.leafs, said.at(-1)], [['Leaf-2', 'list', null], false, `leafs is a group: open its switches one by one on the left. ${PASTE}`]);
    assert.deepEqual([hint.textContent, hint.style.display], [said.at(-1), '']);
    context.openAsked('leaf-9', false);
    assert.equal(said.at(-1), 'leaf-9 is not in the list. Select a target on the left to open a session.');
    context.openAsked('leaf-1', false);
    context.openAsked(null, false);
    assert.deepEqual([opened, said.length], [['Leaf-2', 'list', null, null, 'leaf-1'], 3]);
    context.inventoryLoadedSuccessfully = false;
    context.openAsked('leaf-9', false);
    assert.equal(said.at(-1), 'The list of the switches could not be read.');
});

test('a live capture that never began does not end in green, and a double click on Start does not hit Stop', async () => {
    const page = read('html/device.html');
    const end = async (said, cleanup = async () => {}) => {
        const element = stubElements(), active = { device: 'leaf-1', generation: 1 };
        const context = vm.createContext({ activeCaptureContext: active, liveCaptureFile: 'x', invalidateCaptureStartIntents() {}, isCurrentCapture: () => true, releaseCaptureContext() {},
            isCurrentDeviceRequest: () => true, showNotification() {}, cleanupCaptureRemote: cleanup, document: { getElementById: element } });
        element('liveOutput').textContent = said;
        vm.runInContext(fragment(page, '        async function stopLiveCapture(', '        // ===================== LOG TAIL'), context);
        await context.stopLiveCapture();
        return [element('captureStatus').textContent, element('captureStatus').style.color];
    };
    assert.deepEqual(await end('tcpdump: swp99: No such device exists\n(SIOCGIFHWADDR: No such device)'), ['Capture failed', '#f44336']);
    assert.deepEqual(await end('Initializing...'), ['Capture failed', '#f44336']);
    assert.deepEqual(await end('tcpdump: listening on swp1, link-type EN10MB (Ethernet)\n0 packets captured'), ['Capture complete', '#76b900']);
    assert.deepEqual(await end('tcpdump: listening on swp1', async () => { throw new Error('gone'); }), ['Capture complete - cleanup failed', '#f44336']);
    const waits = [], button = { style: {} }, context = vm.createContext({ setTimeout: (done, wait) => waits.push([done, wait]) });
    vm.runInContext(fragment(page, '        function showStopButton(', '        // A switch takes one command'), context);
    context.showStopButton(button);
    assert.deepEqual([button.disabled, waits[0][1]], [true, 700]);
    waits[0][0]();
    assert.equal(button.disabled, false);
    assert.equal(page.match(/showStopButton\(btnStop/g).length, 2);
});

// "Capture failed - no data written", beside "892 packets captured": a colleague had pressed Delete All PCAP
test('Delete All PCAP leaves the file of a capture that is running', async () => {
    const source = fragment(read('html/device.html'), '        async function executeDeleteAllPcap(', '        // Store the generated cl-support file path');
    const MINE = '/tmp/capture_leaf-1_20261231-060000_aa.pcap', THEIRS = '/tmp/capture_leaf-1_20261231-061000_bb.pcap';
    const remove = async (running, listed = { success: true, output: `${MINE}\r\n${THEIRS}\r\n` }) => {
        const element = stubElements(), sent = [];
        const context = vm.createContext({ captureFileOperationId: 0, capturePcapPath: null, capturePcapSourceDevice: null, showNotification() {}, document: { getElementById: element },
            getDeviceRequestContext: () => ({ device: 'leaf-1', generation: 1 }), isCurrentDeviceRequest: () => true,
            runOnDevice: async (_device, command) => {
                sent.push(command);
                return command.startsWith('pgrep') ? running : command.startsWith('find') ? listed : { success: true };
            } });
        vm.runInContext(source, context);
        await context.executeDeleteAllPcap();
        return [element('captureStatus').textContent, sent.slice(1)];
    };
    assert.deepEqual(await remove({ success: false, exit_code: 1, output: '' }), ['All PCAP files deleted', ['sudo rm -f /tmp/capture_*.pcap']]);
    const busy = `812 sudo timeout 30 tcpdump -U -i eth0 -nnnn -w ${THEIRS} port 22\n814 tcpdump -U -i eth0 -nnnn -w ${THEIRS} port 22\n`;
    assert.deepEqual(await remove({ success: true, output: busy }), ['All PCAP files deleted but 1: a capture is running on this switch',
        ['find /tmp -name "capture_*.pcap"', `sudo rm -f "${MINE}"`]]);
    // One made by hand: the server refuses to delete it by its name, and those behind it stayed too
    assert.deepEqual(await remove({ success: true, output: busy }, { success: true, output: `/tmp/capture_by-hand.pcap\r\n${MINE}\r\n${THEIRS}\r\n` }),
        ['All PCAP files deleted but 1: a capture is running on this switch. 1 with another name can go when it is over', ['find /tmp -name "capture_*.pcap"', `sudo rm -f "${MINE}"`]]);
    assert.deepEqual(await remove({ success: false, error: 'ssh: no route to host', exit_code: 255 }), ['Error: ssh: no route to host', []]);
    // "All PCAP files deleted but 1", and all of them were still there: the switch had been busy when it was asked for the list
    assert.deepEqual(await remove({ success: true, output: busy }, { success: false, error_code: 'device_busy', error: 'busy' }), ['Error: busy', ['find /tmp -name "capture_*.pcap"']]);
});

const migration = read('html/fabric-migration.html');

// Runs fragments of the Fabric Migration page and records the limit of every
// fetchPool() call the page makes.
function migrationPage(reply, globals, fragments) {
    const net = trackedFetch(reply);
    const limits = [];
    const context = vm.createContext({
        console, fetch: net.fetch, $: stubElements(), escapeHtml: value => String(value),
        showAlert() {}, showLoading() {}, ...globals,
    });
    vm.runInContext(fragment(migration, '    async function fetchPool(', '    // ---------- Description tokenizer'), context);
    for (const [start, end] of fragments) vm.runInContext(fragment(migration, start, end), context);
    const fetchPool = context.fetchPool;
    context.fetchPool = (items, limit, fn) => { limits.push(limit); return fetchPool(items, limit, fn); };
    return { context, net, limits };
}

test('Fabric Migration verify runs its device commands through fetchPool below the default worker pool', async () => {
    const vlans = { NEW: 20, OLD: 10 };
    const applied = Object.fromEntries(devices.map(dev => [dev, { applied: [{ name: 'swp1', new: 'NEW', old: 'OLD' }] }]));
    const { context, net, limits } = migrationPage(call => {
        if (call.action !== 'run-device-command') throw new Error('Unexpected action: ' + call.action);
        if (call.body.device === 'leaf-2') return { success: false, error: 'ssh failed' };
        if (call.body.device === 'leaf-3') throw new Error('network down');
        return { success: true, output: 'port              vlan-id\nswp1              20 PVID Egress Untagged\n' };
    }, {
        appliedPlan: { changes: applied }, planDevices: () => devices,
        profileInfo: name => ({ vlan: vlans[name] ?? null }), checkArpInTargetVrfs: async () => {},
    }, [['    function parseBridgeVlan(', '    async function checkArpInTargetVrfs(']]);
    await context.runVerification();

    assert.equal(limits.length, 1);
    assert.ok(limits[0] >= 1 && limits[0] < defaultWorkers(), `limit ${limits[0]} leaves no fcgiwrap worker free`);
    assert.equal(net.peak('run-device-command'), limits[0]);
    assert.deepEqual(net.calls.map(c => c.body),
        devices.map(device => ({ device, command: 'sudo bridge vlan show' })));

    // Same result as the unbounded fan-out: one row per device in plan order,
    // a failed or unreachable device is reported and does not stop the others
    const rows = [...context.$('verify-table-body').innerHTML.matchAll(
        /<td>([^<]*)<\/td>[\s\S]*?<span class="status-pill [^"]*">([^<]*)<\/span>/g)].map(m => [m[1], m[2]]);
    assert.deepEqual(rows, devices.map(dev => [dev,
        dev === 'leaf-2' ? 'NO DATA - ssh failed' : dev === 'leaf-3' ? 'NO DATA - network down' : 'PASS']));
    assert.equal(context.$('c5-pass').textContent, '8/10');
    assert.equal(context.$('c5-warn').textContent, 2);
});

test('Fabric Migration bounds the device lookups of a loaded plan the same way', async () => {
    const changes = Object.fromEntries(devices.map(dev => [dev, { applied: [{ name: 'swp1' }] }]));
    const steps = [];
    const { context, net, limits } = migrationPage(call => {
        if (call.action === 'get-migration-plan') {
            return { success: true, plan: { id: 'plan-1', name: 'p', created: '', total_applied: 10, changes } };
        }
        if (call.action !== 'get-device') throw new Error('Unexpected action: ' + call.action);
        if (call.hostname === 'leaf-4') return { success: false, error: 'Device file not found' };
        if (call.hostname === 'leaf-5') throw new Error('network down');
        return { success: true, hostname: call.hostname, port_profiles: { P: { owner: call.hostname } } };
    }, {
        appliedPlan: null, deviceData: { 'leaf-1': { cached: true } }, portProfiles: {}, vlanProfilesData: {},
        closePlansModal() {}, goStep: step => steps.push(step),
    }, [['    function planDevices() {', '    function buildDeployScope() {'],
        ['    async function loadPlan(id) {', '    // ---------- Rack patterns']]);
    await context.loadPlan('plan-1');

    assert.equal(limits.length, 1);
    assert.ok(limits[0] >= 1 && limits[0] < defaultWorkers(), `limit ${limits[0]} leaves no fcgiwrap worker free`);
    const lookups = net.calls.filter(c => c.action === 'get-device').map(c => c.hostname);
    assert.equal(net.peak('get-device'), limits[0]);
    // Each is asked as it is now, also one that the page has already; failed lookups leave no entry
    assert.deepEqual(lookups, devices);
    assert.deepEqual(Object.keys(context.deviceData).sort(),
        devices.filter(dev => dev !== 'leaf-4' && dev !== 'leaf-5').sort());
    assert.equal(context.deviceData['leaf-1'].cached, undefined);
    assert.match(context.portProfiles.P.owner, /^leaf-\d+$/);
    assert.equal(context.$('rollback-btn').disabled, false);
    assert.deepEqual(steps, [5]);
});

test('a loaded plan says which of its ports are not on its profile any more', async () => {
    // Rolled back last week, loaded, generated, deployed: "This will apply the new access VLANs", "Deployed 1/1"
    const changes = { 'leaf-1': { applied: [{ section: 'interfaces', name: 'swp1', old: 'BLUE', new: 'RED' }, { section: 'interfaces', name: 'swp2', old: 'BLUE', new: 'RED' }] } };
    for (const [now, text] of [['BLUE', '1 port(s) are not on the profile of this plan in host_vars any more (rolled back, or changed since): leaf-1 swp1 (now BLUE). '],
        ['', 'leaf-1 swp1 (now no profile). '], ['RED', null]]) {
        const { context } = migrationPage(call => call.action === 'get-migration-plan'
            ? { success: true, plan: { id: 'plan-1', name: 'p', created: '', total_applied: 2, changes } }
            : { success: true, hostname: call.hostname, config: { interfaces: { swp1: now ? { sw_port_profile: now } : {}, swp2: { sw_port_profile: 'RED' } } } }, {
            appliedPlan: null, deviceData: { 'leaf-1': { config: { interfaces: { swp1: { sw_port_profile: 'RED' } } } } }, portProfiles: {}, vlanProfilesData: {},
            closePlansModal() {}, goStep() {},
        }, [['    function planDevices() {', '    function buildDeployScope() {'], ['    async function loadPlan(id) {', '    // ---------- Rack patterns']]);
        await context.loadPlan('plan-1');
        const banner = context.$('loaded-plan-banner').innerHTML;
        assert.equal(/any more/.test(banner), text !== null, banner);
        if (text) assert.ok(banner.includes(text), banner);
    }
});

test('ZTP flow page shows the password step the saved script runs', () => {
    const flow = read('html/nfa-ztp-new-device-flow.html');
    assert.ok(flow.includes(
        `<span class="step-code">echo 'cumulus:$6$&lt;salt&gt;$&lt;hash&gt;' | chpasswd -e</span>`));
    // No clear-text "chpasswd" form is left on the page
    assert.deepEqual([...flow.matchAll(/chpasswd[^<]*/g)].map(m => m[0]), ['chpasswd -e']);
    assert.match(flow, /SHA-512 crypt hash/);
    // What Save writes (hash_ztp_password_lines)
    assert.ok(read('html/provision-api.sh').includes(`return "%secho 'cumulus:%s' | chpasswd -e" % (`));
});

const telemetry = read('html/telemetry.html');
const fabricApi = read('html/fabric-api.sh');

// fetch stub: a streamed NDJSON response carrying the given lines
function ndjsonFetch(lines) {
    const ndjson = lines.map(line => JSON.stringify(line)).join('\n') + '\n';
    return async () => {
        let sent = false;
        const read = async () => {
            if (sent) return { done: true };
            sent = true;
            return { done: false, value: new TextEncoder().encode(ndjson) };
        };
        return { ok: true, status: 200, body: { getReader: () => ({ read }) } };
    };
}

// Enable/Disable Telemetry progress log for the given per-device results
async function telemetryLog(results) {
    const log = [];
    const context = vm.createContext({
        TextDecoder,
        addLogEntry: (message, type, device) => log.push({ message, type, device }),
        // The server ends with a line of its own; an answer without one is a connection that broke
        fetch: ndjsonFetch([...results, { complete: true, success: results.filter(result => result.success).length, failed: results.filter(result => !result.success).length }]),
    });
    vm.runInContext(fragment(telemetry, '        async function readNdjsonStream(',
        '        // Stream check-telemetry-capability'), context);
    vm.runInContext(fragment(telemetry, '        async function streamTelemetryCommands(',
        '        async function enableTelemetry()'), context);
    const counts = await context.streamTelemetryCommands(results.map(result => result.device),
        ['nv set system telemetry enable on', 'nv config apply -y'], 'Telemetry enabled');
    return { log, counts: { ...counts } };  // copied out of the vm realm for deepEqual
}

// The sentences run-telemetry-commands prints when it refuses a device, by
// exit code (pending_guard is a run of adjacent Python string literals).
function refusalMessages() {
    const guard = [...fragment(fabricApi, 'pending_guard = (', '\n)\n').matchAll(/^\s*"(.*)"$/gm)]
        .map(m => m[1]).join('').replaceAll('\\"', '"');
    return Object.fromEntries([...guard.matchAll(/echo "([^"]+)" >&2; exit (\d+)/g)].map(m => [m[2], m[1]]));
}

test('Telemetry: a stale revision on NFA\'s own apply no longer asks for a manual detach', async () => {
    // The hint relies on the backend detaching its own staged change
    assert.ok(fabricApi.includes(`'{ rc=$?; nv config detach >/dev/null 2>&1; exit $rc; }'`));

    const nvue = 'Error: Stale revision 12, the applied configuration has changed';
    const { log, counts } = await telemetryLog([
        { device: 'leaf-1', success: false, error: nvue },
        { device: 'leaf-2', success: true, output: '' },
        { device: 'leaf-3', success: true, output: '', note: 'without AI Ethernet Stats' },
    ]);
    assert.deepEqual(counts, { success: 2, failed: 1 });
    assert.deepEqual(log[1], { message: 'Telemetry enabled', type: 'success', device: 'leaf-2' });
    assert.deepEqual(log[2], { message: 'Telemetry enabled without AI Ethernet Stats', type: 'success', device: 'leaf-3' });
    const { message, type, device } = log[0];
    assert.deepEqual([type, device], ['error', 'leaf-1']);
    assert.ok(message.startsWith('Failed: ' + nvue), message);
    assert.match(message, /NFA detached its own staged change, retry$/);
    assert.doesNotMatch(message, /Pending config exists|run "nv config detach"/);
});

test('Telemetry: a device refused for pending changes shows the backend sentence unchanged', async () => {
    const refusals = refusalMessages();
    assert.deepEqual(Object.keys(refusals).sort(), ['3', '4']);
    for (const sentence of Object.values(refusals)) {
        // Changes that were pending before are the operator's: nothing was
        // detached, so the detach/retry hint must not be attached to these
        assert.match(sentence, /nothing was changed/);
        assert.doesNotMatch(sentence, /Stale revision/);
        for (const error of [sentence, 'Error: NVUE did not answer\n' + sentence,
            'Error: Stale revision\n' + sentence]) {
            const { log, counts } = await telemetryLog([{ device: 'leaf-1', success: false, error }]);
            assert.deepEqual(counts, { success: 0, failed: 1 });
            assert.deepEqual(log, [{ message: 'Failed: ' + error, type: 'error', device: 'leaf-1' }]);
        }
    }
});

test('Telemetry: what a device printed reaches the progress log as text, never as markup', async () => {
    // Stand-in DOM that keeps apart what a browser would parse as HTML and
    // what it would show as text
    const parsed = [];
    const createElement = tag => ({
        tag, className: '', nodes: [],
        set innerHTML(html) { parsed.push(html); },
        set textContent(text) { this.nodes = [String(text)]; },
        get textContent() {
            return this.nodes.map(node => typeof node === 'string' ? node : node.textContent).join('');
        },
        append(...nodes) { this.nodes.push(...nodes); },
        appendChild(node) { this.nodes.push(node); },
    });
    const progress = createElement('div');
    const context = vm.createContext({
        TextDecoder,
        document: { createElement, getElementById: id => { assert.equal(id, 'progressLog'); return progress; } },
    });
    vm.runInContext(fragment(telemetry, '        function addLogEntry(',
        '        async function enableTelemetry()'), context);

    // ssh stderr of a device, passed on by run_on_device and by the capability check
    const markup = '<img src=x onerror=alert(1)>';
    const stderr = `bash: ${markup}: command not found`;
    const stale = `Error: Stale revision 12 ${markup}`;
    context.fetch = ndjsonFetch([
        { device: 'leaf-1', status: 'error', detail: stderr },
        { device: 'leaf-2', status: 'supported', detail: '' },
        { done: true },
    ]);
    await context.streamCapabilityCheck(['leaf-1', 'leaf-2']);
    context.fetch = ndjsonFetch([
        { device: 'leaf-1', success: false, error: stderr },
        { device: 'leaf-2', success: false, error: stale },
        { device: 'leaf-3', success: true, output: '' },
        { complete: true, success: 1, failed: 2 },
    ]);
    await context.streamTelemetryCommands(['leaf-1', 'leaf-2', 'leaf-3'], ['nv config apply -y'], 'Telemetry enabled');
    context.addLogEntry('Enabled: 1, Failed: 2', 'info');

    assert.deepEqual(parsed, []);
    assert.deepEqual(progress.nodes.map(entry => [entry.className, entry.textContent]), [
        ['log-entry error', `[leaf-1] Check failed: ${stderr}`],
        ['log-entry success', '[leaf-2] Telemetry export supported'],
        ['log-entry error', `[leaf-1] Failed: ${stderr}`],
        ['log-entry error', `[leaf-2] Failed: ${stale} - NFA detached its own staged change, retry`],
        ['log-entry success', '[leaf-3] Telemetry enabled'],
        ['log-entry info', 'Enabled: 1, Failed: 2'],
    ]);
    // The device label is still its own element, the one the style sheet colours
    const label = progress.nodes[0].nodes[0];
    assert.deepEqual([label.tag, label.className, label.textContent], ['span', 'device', '[leaf-1]']);
    assert.match(telemetry, /^        \.log-entry \.device \{$/m);
});

// Configs page: listFiles() with the given /configs/ response
async function configsListing(response) {
    const state = { extracted: 0, shown: 0, errors: [] };
    const count = { textContent: '2/2 devices' };
    const context = vm.createContext({
        files: ['leaf-1.txt', 'leaf-1.yaml'],
        console: { error: (...args) => state.errors.push(args) },
        document: { getElementById: id => { assert.equal(id, 'deviceCount'); return count; } },
        DOMParser: class {
            parseFromString(html) {
                const links = [...html.matchAll(/<a href="([^"]*)"/g)].map(m => ({ getAttribute: () => m[1] }));
                return { querySelectorAll: () => links };
            }
        },
        fetch: async url => { assert.equal(url, '/configs/'); return response; },
        extractDevices: () => { state.extracted++; }, loadConfig: () => { state.shown++; },
    });
    vm.runInContext(fragment(read('html/dev-conf.html'), '        function listFiles() {',
        '        function extractDevices() {'), context);
    context.listFiles();
    await settle();
    return { files: Array.from(context.files), count: count.textContent, ...state };
}

test('Configs page reads the device list from a successful /configs/ listing', async () => {
    const body = '<html><body><pre><a href="../">../</a>\n<a href="leaf-2.txt">leaf-2.txt</a>\n' +
        '<a href="leaf-2.yaml">leaf-2.yaml</a></pre></body></html>';
    const page = await configsListing({ ok: true, status: 200, text: async () => body });
    assert.deepEqual(page.files, ['leaf-2.txt', 'leaf-2.yaml']);
    assert.deepEqual([page.extracted, page.shown], [1, 1]);
    assert.equal(page.errors.length, 0);
    assert.equal(page.count, '2/2 devices');
});

test('LLDP Problems does not call it well when not one port was checked', async () => {
    const show = async (report) => {
        const area = { innerHTML: '', textContent: '' };
        const context = vm.createContext({
            refreshTimer: 0, retryCount: 0, hasRenderedData: false, REFRESH_INTERVAL_MS: 1, clearTimeout() {}, setTimeout() {},
            setLastUpdated() {}, displayLLDPResults() { area.textContent = 'table'; }, inScope: report => report, scopeReady() {},
            window: { NFAAnalysisScope: { selection: async () => ({ scope: null, names: null }) } },
            document: { getElementById: id => id === 'scope-label' ? {} : area },
            fetch: async () => ({ ok: true, headers: new Map(), text: async () => report }),
        });
        vm.runInContext(fragment(read('html/lldp-problem.html'), '        function scheduleNextFetch(',
            '        function parseReportTimestamp(') + fragment(read('html/lldp-problem.html'),
            '        function showNothingChecked(', '        function displayLLDPResults('), context);
        context.fetchAndDisplayLLDPResults();
        await settle();
        return area.textContent || area.innerHTML;
    };
    const news = count => `Created on 2026-01-01 00-00-00\n\nGood news, there are no problematic ports among the ${count} checked...\n`;
    assert.match(await show(news(0)), /^Collection complete\. No ports matched the cabling plan.* Assets names the switches that did not answer\.$/);
    assert.match(await show(news(10)), /No problems detected!/);
    assert.match(await show('Created on 2026-01-01 00-00-00\n\nGood news, there are no problematic ports...\n'), /No problems detected!/);
    assert.equal(await show('Created on 2026-01-01 00-00-00\n\n=== leaf-1 ===\nswp1 Fail a b c d UP\n'), 'table');
});

test('Configs page names the format that is there when the other one was not collected', () => {
    const content = { innerHTML: '' };
    const context = vm.createContext({
        files: ['leaf-1.yaml'], selectedDevice: 'leaf-1', selectedFormat: 'txt', configRequestId: 0,
        resetConfigView() {}, escapeHtml: text => text,
        document: { getElementById: id => (id === 'configContent' ? content : { style: {} }) },
    });
    vm.runInContext(fragment(read('html/dev-conf.html'), '        function loadConfig() {',
        '        function displayConfig('), context);
    context.loadConfig();
    assert.match(content.innerHTML, /not found: leaf-1\.txt\. Only the YAML of this device was collected\.</);
    context.selectedDevice = 'leaf-2';
    context.loadConfig();
    assert.match(content.innerHTML, /not found: leaf-2\.txt</);
});

test('Configs page says when the configuration was collected', async () => {
    const elements = {}, headers = new Map([['Last-Modified', 'Fri, 25 Dec 2026 03:00:00 GMT']]);
    const element = id => elements[id] ??= { style: {}, textContent: '' };
    const context = vm.createContext({
        files: ['leaf-1.txt'], selectedDevice: 'leaf-1', selectedFormat: 'txt', configRequestId: 0, currentConfigContent: '',
        showLoading() {}, hideLoading() {}, displayConfig() {}, escapeHtml: text => text, document: { getElementById: element },
        fetch: async () => ({ ok: true, headers, text: async () => 'nv set system hostname leaf-1' }),
    });
    vm.runInContext(fragment(read('html/dev-conf.html'), '        function resetConfigView() {', '        function displayConfig('), context);
    const subtitle = async () => { context.loadConfig(); await settle(); return element('contentSubtitle').textContent; };
    assert.equal(await subtitle(), 'Collected ' + new Date('2026-12-25T03:00:00Z').toLocaleString('sv-SE'));
    headers.clear();
    assert.equal(await subtitle(), 'Configuration file');
    context.selectedFormat = 'yaml';
    assert.equal(await subtitle(), 'Configuration file');
});

test('Configs page keeps the open groups and the chosen device when a collection brings a new list', () => {
    // Just enough of a page for the list
    class Node {
        constructor() { this.className = ''; this.dataset = {}; this.style = {}; this.children = []; this.value = ''; }
        set innerHTML(text) { if (!text) this.children = []; }
        appendChild(node) { node.parentNode = this; this.children.push(node); }
        get classList() {
            const names = () => this.className.split(' ');
            return { contains: name => names().includes(name), toggle: name => { this.className = names().includes(name) ? names().filter(n => n !== name).join(' ') : this.className + ' ' + name; } };
        }
        get nextElementSibling() { return this.parentNode.children[this.parentNode.children.indexOf(this) + 1]; }
        querySelectorAll() { return this.children.map(group => group.children[0]).filter(header => !header.classList.contains('collapsed')); }
    }
    const list = new Node(), others = new Node();
    const context = vm.createContext({
        devices: ['leaf-1', 'leaf-2', 'spine-1'], deviceGroups: { leaf: ['leaf-1', 'leaf-2'], spine: ['spine-1'] }, groupOrder: ['leaf', 'spine'],
        totalDeviceCount: 0, ansibleOnlyCount: 0, selectedDevice: null, escapeHtml: text => text, selectDevice() {}, filterDevices() {},
        document: { getElementById: id => (id === 'deviceList' ? list : others), createElement: () => new Node() },
    });
    vm.runInContext(fragment(read('html/dev-conf.html'), '        function renderDeviceList() {', '        function filterDevices() {'), context);
    const state = () => list.children.map(group => group.children.map(part => part.className).concat(group.children[1].children.map(item => item.className)));
    context.renderDeviceList();
    assert.deepEqual(state()[0], ['group-header collapsed', 'group-devices collapsed', 'device-item', 'device-item']);
    list.children[0].children[0].onclick();
    context.selectedDevice = 'leaf-2';
    context.renderDeviceList();
    assert.deepEqual(state()[0], ['group-header', 'group-devices', 'device-item', 'device-item selected']);
    assert.deepEqual(state()[1], ['group-header collapsed', 'group-devices collapsed', 'device-item']);
});

test('Configs page reports a refused or failed /configs/ request instead of an empty device list', async () => {
    for (const [status, body] of [
        [401, '<html><body><form id="loginForm"></form></body></html>'],
        [401, '<html><body><a href="/login.html">Sign in</a></body></html>'],
        [500, '<html><body><h1>500 Internal Server Error</h1></body></html>'],
    ]) {
        const page = await configsListing({ ok: false, status, text: async () => body });
        assert.equal(page.count, 'Error loading devices');
        assert.equal(page.errors.length, 1);
        // The device tree already on screen is neither emptied nor rebuilt
        assert.equal(page.extracted, 0);
        assert.deepEqual(page.files, ['leaf-1.txt', 'leaf-1.yaml']);
    }
});

// Configs page: Collect Configs with the given answers of /trigger-configs
function collectPage(answers) {
    const elements = {};
    const element = id => elements[id] ??= { style: {}, textContent: '', className: '', hidden: true, disabled: false };
    const state = { asked: [], lists: 0, screens: [] };
    let clock = 0;
    const context = vm.createContext({
        document: { getElementById: element },
        Date: class extends Date { static now() { return clock; } },
        listFiles: () => { state.lists++; },
        // A pause between two questions: what the page shows meanwhile
        setTimeout: (resolve, delay) => {
            state.screens.push([element('collectResult').textContent, element('btn-collect').disabled]);
            clock += delay;
            setImmediate(resolve);
        },
        fetch: async (url, options = {}) => {
            state.asked.push([options.method || 'GET', url]);
            const answer = answers.length > 1 ? answers.shift() : answers[0];
            if (answer instanceof Error) throw answer;
            const { http = 200, ...body } = answer;
            return { ok: http === 200, status: http, json: async () => body };
        },
    });
    vm.runInContext(fragment(read('html/dev-conf.html'), "        let collectRequest = '';",
        '        async function applyRoleAwareControls() {'), context);
    const finished = async () => {
        for (let turn = 0; turn < 3; turn++) await settle();
        for (let turn = 0; turn < 2000 && element('btn-collect').disabled; turn++) await settle();
        const line = element('collectResult');
        return { text: line.textContent, kind: line.className, shown: !line.hidden,
            button: element('collect-text').textContent, disabled: element('btn-collect').disabled };
    };
    return { context, state, finished };
}

test('Configs page says that the collection it asked for worked', async () => {
    const { context, state, finished } = collectPage([
        { status: 'started', request: '1796540000.5.7' },
        { status: 'queued' },
        { status: 'running', attempt: 1, attempts: 3 },
        new Error('connection lost'),
        { status: 'success', attempt: 1, attempts: 3, updated_at: 1796540100 },
    ]);
    await context.collectConfigs();
    const end = await finished();
    assert.match(end.text, /^Collected from every device at .+\.$/);
    assert.deepEqual([end.kind, end.shown, end.button, end.disabled],
        ['collect-result success', true, 'Collect Configs', false]);
    assert.deepEqual(state.asked[0], ['POST', '/trigger-configs']);
    assert.deepEqual(new Set(state.asked.slice(1).map(String)), new Set(['GET,/trigger-configs?request=1796540000.5.7']));
    assert.deepEqual(state.screens, [
        ['Waiting for the nfa-trigger service to start the collection...', true],
        ['Collecting the configurations of all devices, attempt 1 of 3...', true],
        ['Collecting the configurations of all devices, attempt 1 of 3...', true],
    ]);
    assert.equal(state.lists, 1);
});

test('Configs page names what was not collected', async () => {
    const cause = 'Not collected from 1 of 55 device(s): leaf-07. Their last good files were kept.';
    const { context, state, finished } = collectPage([
        { status: 'started', request: '1796540000.5.7' },
        { status: 'waiting', attempt: 0, attempts: 3, retry_in: 12 },
        { status: 'running', attempt: 3, attempts: 3 },
        { status: 'failure', attempt: 3, attempts: 3, detail: cause },
    ]);
    await context.collectConfigs();
    const end = await finished();
    assert.deepEqual([end.text, end.kind, end.disabled],
        [`Given up after 3 attempts: ${cause}`, 'collect-result error', false]);
    assert.equal(state.screens[0][0], 'Another collection is running. This one follows in 12 seconds.');

    // Between two attempts the button is free: a new click starts at once
    const paused = collectPage([
        { status: 'started', request: '1796540000.5.7' },
        { status: 'retrying', attempt: 1, attempts: 3, retry_in: 28, detail: 'No switch configurations were collected' },
    ]);
    await paused.context.collectConfigs();
    const between = await paused.finished();
    vm.runInContext("collectRequest = ''", paused.context);
    assert.deepEqual([between.text, between.kind, between.disabled], [
        'Attempt 1 of 3: No switch configurations were collected. Next attempt in 28 seconds.',
        'collect-result warning', false]);
    // What the attempt could collect is listed, once
    assert.equal(paused.state.lists, 1);
});

test('Configs page does not wait for ever, and shows a refusal beside the button', async () => {
    const silent = collectPage([{ status: 'started', request: '1796540000.5.7' }, { status: 'queued' }]);
    await silent.context.collectConfigs();
    const end = await silent.finished();
    assert.match(end.text, /^No answer from the nfa-trigger service for 15 minutes\./);
    assert.deepEqual([end.kind, end.disabled], ['collect-result error', false]);
    assert.ok(silent.state.asked.length > 170 && silent.state.asked.length < 190, String(silent.state.asked.length));

    const refused = collectPage([{ http: 403, success: false, error: 'Admin role required' }]);
    await refused.context.collectConfigs();
    const answer = await refused.finished();
    assert.deepEqual([answer.text, answer.disabled, refused.state.asked.length], ['Admin role required', false, 1]);
});

test('Configs page follows a collection that still runs when it is opened', async () => {
    const running = collectPage([
        { status: 'running', request: '1796540000.5.7', attempt: 1, attempts: 3, age: 40 },
        { status: 'running', attempt: 1, attempts: 3 },
        { status: 'success', attempt: 1, attempts: 3, updated_at: 1796540100 },
    ]);
    await running.context.resumeCollection();
    assert.match((await running.finished()).text, /^Collected from every device/);
    assert.deepEqual(running.state.asked[0], ['GET', '/trigger-configs']);

    for (const old of [{ status: 'none' }, { status: 'success', request: '1.2', age: 5 },
        { status: 'running', request: '1.2', attempt: 1, attempts: 3, age: 4000 }]) {
        const page = collectPage([old]);
        await page.context.resumeCollection();
        assert.deepEqual([(await page.finished()).shown, page.state.asked.length], [false, 1]);
    }
});
