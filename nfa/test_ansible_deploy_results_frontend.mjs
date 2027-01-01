import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../html/fabric-deploy.html', import.meta.url), 'utf8');
const scriptStart = html.indexOf('<script>\n        let devices');
const script = html.slice(scriptStart + '<script>'.length, html.indexOf('</script>', scriptStart));

const HOUR = 3600 * 1000;
const NOW = Date.parse('2026-01-05T10:00:00Z');
const SCAN_CACHE = 'fabricDeploy_scanCache';
const DEPLOY_CLEARED = 'fabricDeploy_deployCleared';
const plain = value => JSON.parse(JSON.stringify(value));

// Runs the whole inline script of the Deploy page in a vm with stub elements,
// a fake clock and an in-memory localStorage.
function loadPage({ store = {}, now = NOW, serverCache = null } = {}) {
    const clock = { now };
    // deployStatus: what deploy-status answers (a function, called per poll)
    const server = { cache: serverCache, deployStatus: null };
    const elements = {};
    const element = id => elements[id] || (elements[id] = {
        textContent: '', innerHTML: '', className: '', title: '', value: '', style: {}, children: [],
        classList: { add() {}, remove() {}, toggle() {} },
        querySelector: () => null, addEventListener() {},
        appendChild(child) { this.children.push(child); },
    });
    class FakeDate extends Date {
        constructor(...args) { if (args.length) super(...args); else super(clock.now); }
        static now() { return clock.now; }
    }
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} }, Date: FakeDate, URLSearchParams,
        setTimeout: () => 0, setInterval: () => 0, clearInterval() {},
        localStorage: {
            getItem: key => (key in store ? store[key] : null),
            setItem: (key, value) => { store[key] = String(value); },
            removeItem: key => { delete store[key]; },
        },
        document: {
            visibilityState: 'visible', addEventListener() {},
            getElementById: id => (id === 'diff-popup-modal' ? null : element(id)),
            querySelectorAll: () => [], querySelector: () => null,
            createElement: () => ({ className: '', textContent: '' }),
        },
        fetch: async url => {
            if (String(url).includes('action=deploy-status') && server.deployStatus) {
                return { status: 200, json: async () => server.deployStatus() };
            }
            if (!String(url).includes('/fabric-scan-cache.json')) throw new Error('unexpected request ' + url);
            return { ok: server.cache !== null, text: async () => (server.cache === null ? '' : JSON.stringify(server.cache)) };
        },
    });
    vm.runInContext(script + `
        globalThis.marks = () => JSON.stringify({ scan: [...scanModifiedDevices].sort(), git: [...gitModifiedDevices].sort() });
        globalThis.setMarks = (scan, git = []) => {
            scanModifiedDevices = new Set(scan); gitModifiedDevices = new Set(git); rebuildModifiedDevices();
        };
        globalThis.setDevices = hosts => { devices = { lab: hosts.map(hostname => ({ hostname })) }; renderDeviceList(); };
    `, context);
    return {
        context, clock, server, store, elements,
        marks: () => JSON.parse(context.marks()),
        // Lines the page wrote to the output panel, as "[class] text"
        output: () => element('output-area').children.map(span => `[${span.className}] ${span.textContent.replace(/\n$/, '')}`),
        stored: key => (key in store ? JSON.parse(store[key]) : undefined),
        bodyText: () => element('validate-modal-body').innerHTML.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
    };
}

// ---- synthetic playbook output ----
const box = title => ['╔════════════════════════════════════════════╗', `║ ${(title + ':').padEnd(42)} ║`,
    '╚════════════════════════════════════════════╝', ''];
const count = n => String(n).padStart(3);
function recap(host, stats = {}) {
    const s = { ok: 12, changed: 1, unreachable: 0, failed: 0, skipped: 2, rescued: 0, ignored: 0, ...stats };
    return `${host.padEnd(26)} : ok=${s.ok}   changed=${s.changed}    unreachable=${s.unreachable}    failed=${s.failed}    ` +
        `skipped=${s.skipped}    rescued=${s.rescued}    ignored=${s.ignored}   `;
}
const RECAP = 'PLAY RECAP *********************************************************************';

function deploySummary({ deployed, failed = [], unreachable = [], failedCount = failed.length, unreachableCount = unreachable.length }) {
    const lines = [...box('DEPLOY SUMMARY'),
        `  TOTAL: ${count(deployed + failed.length + unreachable.length)} switches`, `  ✓ Deployed: ${count(deployed)}`];
    if (failedCount) lines.push(`  ✗ Failed: ${count(failedCount)}`);
    if (unreachableCount) lines.push(`  ⚠ Unreachable: ${count(unreachableCount)}`);
    lines.push('', '  Backups + diff audit logs: backups/20260105-100000/');
    if (failed.length) lines.push('', ...box('FAILED SWITCHES'), ...failed.map(host => `✗ ${host}: nv config apply returned 1`));
    if (unreachable.length) lines.push('', ...box('UNREACHABLE SWITCHES'), ...unreachable.map(host => `⚠ ${host}`));
    return lines;
}
function deployLog(summary, recapLines) {
    const head = summary
        ? ['TASK [Display Deploy Summary] **************************************************', 'ok: [localhost] => {}', '', 'MSG:', '',
            ...deploySummary(summary), '']
        : ['TASK [nvue_yaml : Apply config] ***********************************************', 'fatal: [leaf1]: FAILED! => {}', '',
            'NO MORE HOSTS LEFT *************************************************************', ''];
    return [...head, RECAP, ...recapLines, ''].join('\n');
}
function diffLog({ inSync = 0, changed = [], unreachable = [], noResult = [], summary = true }) {
    const lines = ['TASK [Display Diff Summary] ****************************************************', 'ok: [localhost] => {}', '', 'MSG:', ''];
    if (summary) {
        lines.push(...box('CONFIG DIFF SUMMARY'),
            `  TOTAL: ${count(inSync + changed.length + unreachable.length + noResult.length)} switches`,
            `  ✓ No changes: ${count(inSync)}`, `  ✗ With changes: ${count(changed.length)}`);
        if (unreachable.length) lines.push(`  ⚠ Unreachable: ${count(unreachable.length)}`);
        if (noResult.length) lines.push(`  ⚠ No diff result: ${count(noResult.length)}`);
        if (unreachable.length) lines.push('', ...box('UNREACHABLE SWITCHES'), ...unreachable.map(host => `⚠ ${host}`));
        if (noResult.length) {
            lines.push('', ...box('SWITCHES WITHOUT DIFF RESULT'), ...noResult.map(host => `⚠ ${host} (reachable but diff did not complete)`));
        }
        if (changed.length) {
            lines.push('', ...box('SWITCHES WITH CHANGES'),
                ...changed.flatMap(host => [`✗ ${host}: 3 changes (+2 -1)`, '    - set:', '        mtu: 9000', '    + set:', '        mtu: 9216', '']));
        }
    }
    return [...lines, '', RECAP, recap('localhost', { ok: 2, changed: 0, skipped: 0 }), ''].join('\n');
}
// What ansible prints with colours on: every line of the task output wrapped in SGR codes.
const coloured = log => log.split('\n').map(line => (/^(PLAY|TASK) /.test(line) ? line : `\x1b[0;32m${line}\x1b[0m`)).join('\n');

const ONE_UNREACHABLE = deployLog({ deployed: 1, unreachable: ['tor1'] }, [recap('leaf1'), recap('tor1', { ignored: 1 })]);
const BOTH_UNREACHABLE = diffLog({ unreachable: ['leaf1', 'tor1'] });

// ---- deploy ----
test('a host the deploy summary lists as unreachable is not applied, clean recap or not', () => {
    const { context } = loadPage();
    const expected = { summary: true, applied: ['leaf1'], failed: [], unreachable: ['tor1'], noResult: [] };
    assert.deepEqual(plain(context.parseDeployOutcome(ONE_UNREACHABLE, ['leaf1', 'tor1'])), expected);
    assert.deepEqual(plain(context.parseDeployOutcome(coloured(ONE_UNREACHABLE), ['leaf1', 'tor1'])), expected);
    // The recap alone still calls both hosts clean.
    assert.deepEqual([...context.parseRecapCleanHosts(ONE_UNREACHABLE)].sort(), ['leaf1', 'tor1']);
});

test('exit code 0 with an unreachable host keeps its mark and says so', () => {
    const page = loadPage();
    page.context.setDevices(['leaf1', 'tor1']);
    page.context.setMarks(['leaf1', 'tor1']);
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['leaf1', 'tor1'], ONE_UNREACHABLE);
    assert.deepEqual(page.marks().scan, ['tor1']);
    const output = page.output();
    assert.ok(output.includes('[warning] Deployment finished (exit code 0), but not every selected device was deployed.'));
    assert.ok(output.includes('[warning] Applied: 1 of 2 device(s).'));
    assert.ok(output.includes('[error] Unreachable - NOT deployed (1): tor1'));
    assert.ok(output.includes('[warning] Pending marks were kept for the devices that were not applied.'));
    assert.ok(!output.some(line => line.includes('Deployment completed')));
    assert.equal(page.elements['pending-changes'].textContent, 1);
    // The deploy is remembered on its own; it never rewrites the scan cache.
    assert.equal(page.stored(SCAN_CACHE), undefined);
    assert.deepEqual(page.stored(DEPLOY_CLEARED), { leaf1: NOW });
});

test('an aborted rollout prints no summary, so no mark is cleared', () => {
    // Canary failed: the hosts of the batches that never started end with failed=0.
    const canary = deployLog(null, [recap('leaf1', { failed: 1 }), recap('leaf2', { ok: 5, changed: 0 }), recap('leaf3', { ok: 5, changed: 0 })]);
    // Pre-flight validation failed on the first host: nothing was touched.
    const preflight = deployLog(null, [recap('leaf1', { failed: 1 }), recap('tor1', { ok: 3, changed: 0 })]);
    for (const [log, hosts] of [[canary, ['leaf1', 'leaf2', 'leaf3']], [preflight, ['leaf1', 'tor1']]]) {
        const page = loadPage();
        page.context.setDevices(hosts);
        page.context.setMarks(hosts);
        page.context.finalizeDeploy({ success: false, done: true, exit_code: 2, error: 'Deploy failed with exit code 2' }, hosts, log);
        assert.deepEqual(page.marks().scan, hosts);
        const output = page.output();
        assert.ok(output.includes('[error] Deployment finished with errors (exit code 2).'));
        assert.ok(output.includes('[warning] This run printed no deploy summary, so it does not say which devices were applied. ' +
            'Pending marks were left unchanged - run Config Scan to refresh them.'));
        assert.equal(page.stored(DEPLOY_CLEARED), undefined);
        assert.equal(page.stored(SCAN_CACHE), undefined);
    }
});

test('a deploy that applied every selected device clears their marks', () => {
    const page = loadPage();
    page.context.setDevices(['leaf1', 'leaf2', 'leaf3']);
    page.context.setMarks(['leaf1', 'leaf2', 'leaf3']);
    const log = coloured(deployLog({ deployed: 2 }, [recap('leaf1'), recap('leaf2')]));
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['leaf1', 'leaf2'], log);
    assert.deepEqual(page.marks().scan, ['leaf3']);
    assert.deepEqual(page.output(), ['[success] Deployment completed (exit code 0).']);
    assert.deepEqual(page.stored(DEPLOY_CLEARED), { leaf1: NOW, leaf2: NOW });
});

test('failed and unreachable hosts are named and only the applied host is cleared', () => {
    const log = deployLog({ deployed: 1, failed: ['leaf2'], unreachable: ['tor1'] },
        [recap('leaf1'), recap('leaf2', { rescued: 1 }), recap('tor1', { ignored: 1 })]);
    const page = loadPage();
    assert.deepEqual(plain(page.context.parseDeployOutcome(log, ['leaf1', 'leaf2', 'tor1'])),
        { summary: true, applied: ['leaf1'], failed: ['leaf2'], unreachable: ['tor1'], noResult: [] });
    page.context.setDevices(['leaf1', 'leaf2', 'tor1']);
    page.context.setMarks(['leaf1', 'leaf2', 'tor1']);
    page.context.finalizeDeploy({ success: false, done: true, exit_code: 2 }, ['leaf1', 'leaf2', 'tor1'], log);
    assert.deepEqual(page.marks().scan, ['leaf2', 'tor1']);
    const output = page.output();
    assert.ok(output.includes('[error] Deployment finished with errors (exit code 2).'));
    assert.ok(output.includes('[warning] Applied: 1 of 3 device(s).'));
    assert.ok(output.includes('[error] Unreachable - NOT deployed (1): tor1'));
    assert.ok(output.includes('[error] Failed (1): leaf2'));
});

test('a selected host the run says nothing about is reported and keeps its mark', () => {
    const log = deployLog({ deployed: 1 }, [recap('leaf1')]);
    const page = loadPage();
    page.context.setDevices(['leaf1', 'leaf2']);
    page.context.setMarks(['leaf1', 'leaf2']);
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['leaf1', 'leaf2'], log);
    assert.deepEqual(page.marks().scan, ['leaf2']);
    assert.ok(page.output().includes('[warning] No result reported (1): leaf2'));
});

test('a summary that does not add up, or cannot be read, clears nothing', () => {
    const twoCountedOneNamed = deployLog({ deployed: 1, unreachable: ['tor1'], unreachableCount: 2 },
        [recap('leaf1'), recap('leaf2'), recap('tor1', { ignored: 1 })]);
    const moreCleanThanDeployed = deployLog({ deployed: 1 }, [recap('leaf1'), recap('leaf2')]);
    // Default stdout callback: the whole message is one JSON-escaped line.
    const escaped = ['TASK [Display Deploy Summary] ***', 'ok: [localhost] => {',
        '    "msg": ' + JSON.stringify(deploySummary({ deployed: 2 }).join('\n')), '}', '', RECAP, recap('leaf1'), recap('leaf2'), ''].join('\n');
    for (const log of [twoCountedOneNamed, moreCleanThanDeployed, escaped]) {
        const page = loadPage();
        const hosts = ['leaf1', 'leaf2', 'tor1'];
        assert.deepEqual(plain(page.context.parseDeployOutcome(log, hosts)),
            { summary: false, applied: [], failed: [], unreachable: [], noResult: hosts });
        page.context.setDevices(hosts);
        page.context.setMarks(hosts);
        page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, hosts, log);
        assert.deepEqual(page.marks().scan, hosts);
        const output = page.output();
        assert.equal(output[0], '[warning] Deployment finished (exit code 0).');
        assert.ok(output[1].startsWith('[warning] This run printed no deploy summary'));
        assert.equal(page.stored(DEPLOY_CLEARED), undefined);
    }
});

test('the synchronous deploy path applies the same rule', async () => {
    const page = loadPage();
    page.context.setDevices(['leaf1', 'tor1']);
    page.context.setMarks(['leaf1', 'tor1']);
    Object.assign(page.context, {
        getSelectedDevices: () => ['leaf1', 'tor1'], checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => ({ success: true, output: ONE_UNREACHABLE }),
    });
    await page.context.runDeploy();
    assert.deepEqual(page.marks().scan, ['tor1']);
    const output = page.output();
    assert.ok(output.includes('[warning] Deployment finished, but not every selected device was deployed.'));
    assert.ok(output.includes('[error] Unreachable - NOT deployed (1): tor1'));
    assert.ok(!output.includes('[success] Deployment completed!'));
    assert.equal(page.stored(SCAN_CACHE), undefined);
    assert.deepEqual(page.stored(DEPLOY_CLEARED), { leaf1: NOW });

    const clean = loadPage();
    clean.context.setDevices(['leaf1']);
    clean.context.setMarks(['leaf1']);
    Object.assign(clean.context, {
        getSelectedDevices: () => ['leaf1'], checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => ({ success: true, output: deployLog({ deployed: 1 }, [recap('leaf1')]) }),
    });
    await clean.context.runDeploy();
    assert.deepEqual(clean.marks().scan, []);
    assert.ok(clean.output().includes('[success] Deployment completed!'));
});

test('a clean deploy clears the scan mark and leaves the uncommitted mark', () => {
    const page = loadPage();
    page.context.setDevices(['spine1', 'leaf1', 'leaf2', 'leaf3']);
    page.context.setMarks(['spine1', 'leaf1', 'leaf2'], ['spine1', 'leaf2']);
    const log = deployLog({ deployed: 1 }, [recap('spine1', { ok: 41, changed: 6 })]);
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['spine1'], log);
    assert.deepEqual(page.marks(), { scan: ['leaf1', 'leaf2'], git: ['leaf2', 'spine1'] });
    const list = page.elements['device-list'].innerHTML;
    const uncommitted = '<span class="modified-badge" title="host_vars has uncommitted changes (git). Not a comparison with the device.">uncommitted</span>';
    assert.ok(list.includes(`<span class="device-name">spine1${uncommitted}</span>`));
    // A scan mark, alone or together with a git mark, keeps the word "modified".
    assert.ok(list.includes('<span class="device-name">leaf1<span class="modified-badge">modified</span></span>'));
    assert.ok(list.includes('<span class="device-name">leaf2<span class="modified-badge">modified</span></span>'));
    assert.ok(list.includes('<span class="device-name">leaf3</span>'));
    assert.equal(page.elements['pending-changes'].textContent, 3);
});

// ---- diff ----
// A job that exited non-zero carries the log and an error line, as
// deploy-status answers it; a result with the log alone does not occur.
const jobResult = (success, log) => (success ? { success, output: log }
    : { success, output: log, error: 'Diff failed with exit code 2', exit_code: 2 });

async function runDiff(log, selected, success = true) {
    const page = loadPage();
    page.context.setDevices(selected);
    Object.assign(page.context, { getSelectedDevices: () => selected, runAnsibleJob: async () => jobResult(success, log) });
    await page.context.runDiff();
    return page;
}

test('a diff that reached no device is not called synchronized', async () => {
    const outcome = plain(loadPage().context.parseDiffOutcome(BOTH_UNREACHABLE));
    // notTargeted: devices that were sent but that no play of the run covered
    // (none here: parseDiffOutcome is called without the list that was sent).
    assert.deepEqual(outcome, { changes: 0, unreachable: ['leaf1', 'tor1'], noResult: [], notTargeted: [], unreachableCount: 2, noResultCount: 0,
        notTargetedCount: 0, uncheckedCount: 2, namesComplete: true });
    for (const log of [BOTH_UNREACHABLE, coloured(BOTH_UNREACHABLE)]) {
        const page = await runDiff(log, ['leaf1', 'tor1']);
        const output = page.output();
        assert.ok(!output.some(line => line.includes('All devices are synchronized!')));
        assert.ok(output.includes('[warning] No changes on the devices that answered.'));
        assert.ok(output.includes('[warning] Not checked: 2 of 2 device(s) - unreachable: leaf1, tor1'));
        assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Incomplete');
        assert.equal(page.elements['validate-modal-header'].className, 'validate-modal-header warning');
        assert.match(page.bodyText(), /^⚠ Not All Devices Checked Devices Checked: 0 of 2 Unreachable \(not checked\): 2 leaf1, tor1$/);
    }
});

test('a diff with changes also reports the devices it could not check', async () => {
    const log = diffLog({ inSync: 1, changed: ['leaf1'], unreachable: ['tor1'], noResult: ['leaf3'] });
    const page = await runDiff(log, ['leaf1', 'leaf2', 'leaf3', 'tor1']);
    const output = page.output();
    assert.ok(output.includes('[warning] Found changes on 1 device(s)'));
    assert.ok(output.includes('[warning] Not checked: 2 of 4 device(s) - unreachable: tor1; no diff result: leaf3'));
    assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Changes Detected');
    const body = page.bodyText();
    assert.ok(body.includes('Devices Checked: 2 of 4'));
    assert.ok(body.includes('Devices with Changes: 1'));
    assert.ok(body.includes('Unreachable (not checked): 1 tor1'));
    assert.ok(body.includes('No diff result (not checked): 1 leaf3'));
});

test('a fully checked diff keeps its wording and modal', async () => {
    const synced = await runDiff(diffLog({ inSync: 2 }), ['leaf1', 'leaf2']);
    assert.ok(synced.output().includes('[success] All devices are synchronized!'));
    assert.ok(!synced.output().some(line => line.includes('Not checked')));
    assert.equal(synced.elements['validate-modal-title'].textContent, 'Diff Results - Synchronized');
    assert.equal(synced.elements['validate-modal-header'].className, 'validate-modal-header success');
    assert.equal(synced.bodyText(), '✓ All Devices Synchronized Devices Checked: 2');

    const changed = await runDiff(diffLog({ inSync: 1, changed: ['leaf1'] }), ['leaf1', 'leaf2']);
    assert.ok(changed.output().includes('[warning] Found changes on 1 device(s)'));
    assert.equal(changed.elements['validate-modal-title'].textContent, 'Diff Results - Changes Detected');
    assert.ok(changed.bodyText().startsWith('⚠ Changes Detected Devices Checked: 2 Devices with Changes: 1'));

    const failed = await runDiff('fatal: playbook error', ['leaf1'], false);
    assert.ok(failed.output().includes('[error] Diff failed!'));
});

test('a Config Scan calls no device synchronized whose generated file is old', async () => {
    // A port profile changed in group_vars, the banner asked for a scan, and it said "All 3 devices are synchronized!"
    const hosts = ['leaf1', 'leaf2', 'fw1'];
    for (const stale of [['leaf1'], []]) {
        const page = loadPage();
        page.context.setDevices(hosts);
        Object.assign(page.context, { runAnsibleJob: async () => jobResult(true, diffLog({ inSync: 3 })), fetch: async () => ({ ok: true, text: async () => '',
            json: async () => ({ success: true, generate_state: { needs_generate: true, stale_devices: stale, missing_devices: ['fw1'] } }) }) });
        await page.context.scanFabric();
        const old = stale.length > 0;
        assert.equal(page.output().includes('[success] All 3 devices are synchronized!'), !old);
        assert.equal(page.output().includes('[warning] No changes against files that are older than the variables or templates, or not there. Run Generate first.'), old);
        assert.equal(/1 generated file\(s\) are older than the variables or templates.*: leaf1/.test(page.bodyText()), old, page.bodyText());
        assert.doesNotMatch(page.bodyText(), /no generated file yet/);      // a firewall never has one
        assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify([...checkedDevices].sort())', page.context)), old ? ['fw1', 'leaf2'] : ['fw1', 'leaf1', 'leaf2']);
    }
});

test('the recap line of a switch that failed is not green', () => {
    const page = loadPage();
    page.context.appendFormattedOutput([recap('leaf1', { failed: 1 }), recap('leaf2', { unreachable: 1 }), recap('leaf3'), 'fatal: [leaf1]: FAILED! => {}'].join('\n'));
    assert.deepEqual(page.elements['output-area'].children.map(span => span.className), ['error', 'error', 'success', 'error']);
});

test('Diff and Validate name the files that are older than the variables or templates', async () => {
    // Both read what Generate has written: a change that is not in it was "All Devices Synchronized".
    const hosts = Array.from({ length: 12 }, (_, n) => 'leaf' + (n + 1));
    const state = { needs_generate: true, stale_devices: hosts.slice(0, 11), missing_devices: ['<b>leaf12'] };
    const summary = { total_files: 1, valid_files: 1, invalid_files: 0, total_errors: 0, total_warnings: 0 };
    for (const [answer, titles] of [[state, ['Diff Results - Old Files', 'Old Files Validated']], [{ needs_generate: false, stale_devices: [], missing_devices: [] }, ['Diff Results - Synchronized', 'Validation Passed']]]) {
        const page = loadPage();
        page.context.setDevices(hosts);
        Object.assign(page.context, { getSelectedDevices: () => hosts, runAnsibleJob: async () => jobResult(true, diffLog({ inSync: 12 })),
            fetch: async () => ({ json: async () => ({ success: true, generate_state: answer, result: { valid: true, summary, files: [] } }) }) });
        for (const [run, title] of [['runDiff', titles[0]], ['runValidate', titles[1]]]) {
            await page.context[run]();
            assert.equal(page.elements['validate-modal-title'].textContent, title);
            const old = answer === state;
            assert.equal(page.elements['validate-modal-header'].className, 'validate-modal-header ' + (old ? 'warning' : 'success'));
            assert.equal(/11 generated file\(s\) are older than the variables or templates they are made of.*: leaf1, leaf2, .*leaf10 and 1 more/.test(page.bodyText()), old, page.bodyText());
            assert.equal(page.elements['validate-modal-body'].innerHTML.includes('1 device(s) have no generated file yet: &lt;b&gt;leaf12'), old);
            assert.equal(page.bodyText().includes('Synchronized'), !old && run === 'runDiff');
        }
        assert.equal(page.output().some(line => line.includes('All devices are synchronized!')), answer !== state);
    }
});

test('a diff without a summary says so and opens no result modal', async () => {
    const page = await runDiff(diffLog({ summary: false }), ['leaf1', 'leaf2']);
    assert.ok(page.output().includes('[warning] The diff finished but printed no summary, so nothing can be said about these devices.'));
    assert.ok(!page.output().some(line => line.includes('synchronized')));
    assert.equal(page.elements['validate-modal-title'], undefined);
});

// ---- Config Scan ----
async function runScan(log, all, marked, success = true) {
    const page = loadPage();
    page.context.setDevices(all);
    page.context.setMarks(marked);
    page.context.runAnsibleJob = async () => jobResult(success, log);
    await page.context.scanFabric();
    return page;
}

test('Config Scan keeps the mark of a device it could not reach', async () => {
    const page = await runScan(BOTH_UNREACHABLE, ['leaf1', 'tor1'], ['tor1']);
    assert.deepEqual(page.marks().scan, ['tor1']);
    assert.deepEqual(page.stored(SCAN_CACHE).pendingDevices, ['tor1']);
    assert.equal(page.stored(SCAN_CACHE).timestamp, NOW);
    const output = page.output();
    assert.ok(output.includes('[success] Synchronized: 0 device(s)'));
    assert.ok(output.includes('[warning] Not checked: 2 device(s) - unreachable: leaf1, tor1'));
    assert.ok(output.includes('[warning] Earlier pending mark kept on: tor1'));
    assert.ok(!output.some(line => line.includes('devices are synchronized!')));
    assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Incomplete');
    assert.equal(page.elements['pending-changes'].textContent, 1);
});

test('Config Scan clears checked devices only and counts the rest as not checked', async () => {
    const log = diffLog({ inSync: 1, changed: ['leaf1'], unreachable: ['tor1'], noResult: ['leaf3'] });
    const page = await runScan(coloured(log), ['leaf1', 'leaf2', 'leaf3', 'tor1'], ['leaf2', 'leaf3', 'tor1']);
    assert.deepEqual(page.marks().scan, ['leaf1', 'leaf3', 'tor1']);
    assert.deepEqual(page.stored(SCAN_CACHE).pendingDevices.sort(), ['leaf1', 'leaf3', 'tor1']);
    const output = page.output();
    assert.ok(output.includes('[warning] Pending Changes: 1 device(s)'));
    assert.ok(output.includes('[success] Synchronized: 1 device(s)'));
    assert.deepEqual(output.filter(line => line.includes('•')), ['[warning]   • leaf1']);
    assert.ok(output.includes('[warning] Not checked: 2 device(s) - unreachable: tor1; no diff result: leaf3'));
    assert.ok(output.includes('[warning] Earlier pending mark kept on: leaf3, tor1'));
    assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Changes Detected');
    assert.ok(page.bodyText().includes('Devices Checked: 2 of 4 Devices with Changes: 1'));
});

test('Config Scan keeps every earlier mark when the unchecked names do not add up', async () => {
    const log = diffLog({ inSync: 1, unreachable: ['tor1'] }).replace('⚠ Unreachable:   1', '⚠ Unreachable:   2');
    const page = await runScan(log, ['leaf1', 'leaf2', 'tor1'], ['leaf2']);
    assert.deepEqual(page.marks().scan, ['leaf2']);
    assert.ok(page.output().includes('[warning] Earlier pending mark kept on: leaf2'));
});

test('a fully checked Config Scan clears earlier marks and keeps its wording', async () => {
    const page = await runScan(diffLog({ inSync: 2 }), ['leaf1', 'leaf2'], ['leaf1', 'leaf2']);
    assert.deepEqual(page.marks().scan, []);
    assert.deepEqual(page.stored(SCAN_CACHE).pendingDevices, []);
    assert.ok(page.output().includes('[success] All 2 devices are synchronized!'));
    assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Synchronized');
});

test('Config Scan without a diff summary leaves marks and cache alone', async () => {
    const page = await runScan(diffLog({ summary: false }), ['leaf1', 'leaf2'], ['leaf1']);
    assert.deepEqual(page.marks().scan, ['leaf1']);
    assert.equal(page.stored(SCAN_CACHE), undefined);
    assert.ok(page.output().includes('[error] The scan finished but the diff printed no summary. Pending marks were left unchanged.'));
    assert.ok(!page.output().some(line => line.includes('SCAN COMPLETE')));

    const failed = await runScan('fatal: playbook error', ['leaf1', 'leaf2'], ['leaf1'], false);
    assert.deepEqual(failed.marks().scan, ['leaf1']);
    assert.ok(failed.output().includes('[error] Scan failed!'));
});

// ---- scan cache ----
test('a deploy outranks only the scans that are older than it', async () => {
    const scanTime = NOW - 2 * HOUR;
    const serverCache = { timestamp: scanTime, pendingDevices: ['leaf1', 'leaf2', 'leaf3'] };
    const newer = loadPage({ serverCache, store: { [DEPLOY_CLEARED]: JSON.stringify({ leaf1: scanTime + HOUR }) } });
    assert.equal(await newer.context.applyScanCache(), true);
    assert.deepEqual(newer.marks().scan, ['leaf2', 'leaf3']);
    // The age shown is the age of the scan, and an old scan still looks stale.
    assert.equal(newer.elements['last-updated'].textContent, 'Last scan: 2h 0m ago');
    assert.equal(newer.elements['pending-changes'].style.opacity, '0.6');
    assert.deepEqual(newer.stored(DEPLOY_CLEARED), { leaf1: scanTime + HOUR });

    const older = loadPage({ serverCache, store: { [DEPLOY_CLEARED]: JSON.stringify({ leaf1: scanTime - HOUR, leaf2: scanTime + HOUR }) } });
    await older.context.applyScanCache();
    assert.deepEqual(older.marks().scan, ['leaf1', 'leaf3']);
    assert.deepEqual(older.stored(DEPLOY_CLEARED), { leaf2: scanTime + HOUR });

    const unreadable = loadPage({ serverCache, store: { [DEPLOY_CLEARED]: '[1, 2' } });
    await unreadable.context.applyScanCache();
    assert.deepEqual(unreadable.marks().scan, ['leaf1', 'leaf2', 'leaf3']);
});

test('a deploy never creates or re-stamps the scan cache', async () => {
    const applied = deployLog({ deployed: 1 }, [recap('leaf1')]);
    const done = { success: true, done: true, exit_code: 0 };

    // No scan has ever run: a deploy, failed or not, leaves no scan behind.
    const fresh = loadPage();
    fresh.context.setDevices(['leaf1']);
    fresh.context.finalizeDeploy({ success: false, done: true, exit_code: 2 }, ['leaf1'], '');
    fresh.context.finalizeDeploy(done, ['leaf1'], applied);
    assert.equal(fresh.stored(SCAN_CACHE), undefined);
    assert.equal(await loadPage({ store: fresh.store }).context.applyScanCache(), false);

    // An old scan stays old: same timestamp, same stale warning after a reload.
    const scanTime = NOW - 6 * HOUR;
    const local = JSON.stringify({ timestamp: scanTime, pendingDevices: ['leaf1', 'leaf2'], totalDevices: 2 });
    const page = loadPage({ store: { [SCAN_CACHE]: local } });
    page.context.setDevices(['leaf1', 'leaf2']);
    await page.context.applyScanCache();
    page.context.finalizeDeploy(done, ['leaf1'], applied);
    assert.equal(page.store[SCAN_CACHE], local);
    assert.deepEqual(page.marks().scan, ['leaf2']);
    const reloaded = loadPage({ store: page.store, now: NOW + 2 * 60 * 1000 });
    await reloaded.context.applyScanCache();
    assert.deepEqual(reloaded.marks().scan, ['leaf2']);
    assert.equal(reloaded.elements['last-updated'].textContent, 'Last scan: 6h 2m ago');
    assert.equal(reloaded.elements['pending-changes'].style.opacity, '0.6');
});

test('a later nightly scan is not hidden by a tab that deployed in between', async () => {
    const page = loadPage({ serverCache: { timestamp: NOW - 30 * HOUR, pendingDevices: ['leaf1', 'leaf2'] } });
    page.context.setDevices(['leaf1', 'leaf2', 'tor1']);
    await page.context.applyScanCache();
    // The nightly scan finds a third device; the tab stays open and deploys leaf1 later.
    page.server.cache = { timestamp: NOW - 6 * HOUR, pendingDevices: ['leaf1', 'leaf2', 'tor1'] };
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['leaf1'], deployLog({ deployed: 1 }, [recap('leaf1')]));
    const reloaded = loadPage({ store: page.store, serverCache: page.server.cache, now: NOW + 5 * 60 * 1000 });
    await reloaded.context.applyScanCache();
    assert.deepEqual(reloaded.marks().scan, ['leaf2', 'tor1']);
    assert.equal(reloaded.elements['last-updated'].textContent, 'Last scan: 6h 5m ago');
});

test('the newer of the server scan and the local Config Scan still wins', async () => {
    const olderServer = loadPage({
        serverCache: { timestamp: NOW - 5 * HOUR, pendingDevices: ['leaf1'] },
        // source: what a Config Scan of this page writes. A record without it
        // comes from an earlier page version and does not replace the server
        // scan (test_ansible_r2_deploy_results_frontend.mjs).
        store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - HOUR / 2, pendingDevices: ['leaf2'], source: 'fabric-scan' }) },
    });
    await olderServer.context.applyScanCache();
    assert.deepEqual(olderServer.marks().scan, ['leaf2']);
    assert.equal(olderServer.elements['last-updated'].textContent, 'Last scan: 30m ago');

    const newerServer = loadPage({
        serverCache: { timestamp: NOW - HOUR / 2, pendingDevices: ['leaf1'] },
        store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - 5 * HOUR, pendingDevices: ['leaf2'] }) },
    });
    await newerServer.context.applyScanCache();
    assert.deepEqual(newerServer.marks().scan, ['leaf1']);
});

// ---- a scan the tab has not seen yet ----
test('Config Scan also keeps the marks of a scan that finished after the page was loaded', async () => {
    const scanned = diffLog({ inSync: 1, changed: ['leaf1'], unreachable: ['tor1'] });
    const page = loadPage();
    page.context.setDevices(['leaf1', 'leaf2', 'tor1']);
    assert.equal(await page.context.applyScanCache(), false);
    // The nightly scan marks leaf2 and tor1 while this tab stays open.
    page.server.cache = { timestamp: NOW - 6 * HOUR, pendingDevices: ['leaf2', 'tor1'] };
    page.context.runAnsibleJob = async () => ({ success: true, output: scanned });
    await page.context.scanFabric();
    // tor1 could not be checked and keeps the nightly mark; leaf2 was checked and is in sync.
    assert.deepEqual(page.marks().scan, ['leaf1', 'tor1']);
    assert.ok(page.output().includes('[warning] Earlier pending mark kept on: tor1'));
    assert.deepEqual(page.stored(SCAN_CACHE).pendingDevices.sort(), ['leaf1', 'tor1']);
    // Only the marks are taken over; the old scan's stale warning is not raised.
    assert.equal(page.elements['pending-changes'].title, '');
    assert.equal(page.elements['pending-changes'].style.opacity, '1');
    const reloaded = loadPage({ store: page.store, serverCache: page.server.cache, now: NOW + 60 * 1000 });
    await reloaded.context.applyScanCache();
    assert.deepEqual(reloaded.marks().scan, ['leaf1', 'tor1']);

    // A device this browser deployed after that nightly scan is not marked again.
    const deployed = loadPage({ serverCache: { timestamp: NOW - 30 * HOUR, pendingDevices: [] },
        store: { [DEPLOY_CLEARED]: JSON.stringify({ tor1: NOW - HOUR }) } });
    deployed.context.setDevices(['leaf1', 'leaf2', 'tor1']);
    await deployed.context.applyScanCache();
    deployed.server.cache = { timestamp: NOW - 6 * HOUR, pendingDevices: ['leaf2', 'tor1'] };
    deployed.context.runAnsibleJob = async () => ({ success: true, output: scanned });
    await deployed.context.scanFabric();
    assert.deepEqual(deployed.marks().scan, ['leaf1']);
    assert.ok(!deployed.output().some(line => line.includes('Earlier pending mark kept')));

    // The tab's own mark stays an earlier mark: the nightly scan does not list
    // tor2, and the tab cannot tell whether that scan checked it.
    const held = loadPage({ serverCache: { timestamp: NOW - 20 * HOUR, pendingDevices: [] },
        store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - 10 * HOUR, pendingDevices: ['tor2'], totalDevices: 4 }) } });
    held.context.setDevices(['leaf1', 'leaf2', 'tor1', 'tor2']);
    await held.context.applyScanCache();
    assert.deepEqual(held.marks().scan, ['tor2']);
    held.server.cache = { timestamp: NOW - 6 * HOUR, pendingDevices: ['leaf2', 'tor1'] };
    held.context.runAnsibleJob = async () =>
        ({ success: true, output: diffLog({ inSync: 1, changed: ['leaf1'], unreachable: ['tor1', 'tor2'] }) });
    await held.context.scanFabric();
    assert.deepEqual(held.marks().scan, ['leaf1', 'tor1', 'tor2']);
    assert.ok(held.output().includes('[warning] Earlier pending mark kept on: tor2, tor1'));
});

test('Config Scan notes which files it has compared, and calls none synchronized that is old', async () => {
    const page = loadPage({});
    page.context.setDevices(['leaf1', 'leaf2', 'leaf3']);
    page.context.checkGenerateState = async () => ({ stale_devices: ['leaf2', 'leaf3'], generated: { leaf1: 'aa', leaf2: 'bb' } });
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 2, changed: ['leaf1'] }) });
    await page.context.scanFabric();
    // Its window is called "Diff Results", and a Deploy after it did not say that somebody had generated again
    assert.equal(vm.runInContext('JSON.stringify(diffedFiles)', page.context), '{"leaf1":"aa","leaf2":"bb"}');
    const said = page.output().join('\n');
    assert.match(said, /Synchronized: 0 device\(s\)/);
    assert.match(said, /Generated files older than the variables or templates: 2 device\(s\)\. Run Generate first\./);
    // One that this run could not reach has not been compared
    page.context.checkGenerateState = async () => ({ stale_devices: [], generated: { leaf1: 'cc', leaf2: 'dd' } });
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 2, unreachable: ['leaf2'] }) });
    await page.context.scanFabric();
    assert.equal(vm.runInContext('JSON.stringify(diffedFiles)', page.context), '{"leaf1":"cc","leaf2":"bb"}');
});

test('a scan older than the marks this tab holds does not bring a mark back', async () => {
    const page = loadPage({ serverCache: { timestamp: NOW - 6 * HOUR, pendingDevices: ['tor1'] } });
    page.context.setDevices(['leaf1', 'tor1']);
    await page.context.applyScanCache();
    assert.deepEqual(page.marks().scan, ['tor1']);
    // The browser cannot store the scan; the tab still knows what it found.
    page.context.localStorage.setItem = () => { throw new Error('storage is full'); };
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 2 }) });
    await page.context.scanFabric();
    assert.deepEqual(page.marks().scan, []);
    page.clock.now = NOW + HOUR;
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 1, unreachable: ['tor1'] }) });
    await page.context.scanFabric();
    assert.deepEqual(page.marks().scan, []);
    assert.ok(!page.output().some(line => line.includes('Earlier pending mark kept')));
});

// ---- when a deploy counts as newer than a scan ----
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve)); };
const DEPLOY_JOB = 'fabricDeploy_activeJob';

test('a deploy is recorded with the time the job started', async () => {
    const hosts = ['leaf1', 'leaf2'];
    const log = deployLog({ deployed: 2 }, [recap('leaf1'), recap('leaf2')]);
    const page = loadPage({ serverCache: { timestamp: NOW - 30 * HOUR, pendingDevices: hosts } });
    page.context.setDevices(hosts);
    await page.context.applyScanCache();
    let savedJob;
    page.server.deployStatus = () => {
        savedJob = page.stored(DEPLOY_JOB);
        page.clock.now = NOW + 20 * 60 * 1000;   // the rollout takes 20 minutes
        return { success: true, done: true, exit_code: 0, total_len: log.length, output: log };
    };
    Object.assign(page.context, {
        getSelectedDevices: () => hosts, checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => ({ success: true, started: true, job_id: 'deploy-1' }),
    });
    await page.context.runDeploy();
    assert.deepEqual(savedJob, { job_id: 'deploy-1', hosts, started: NOW, files: {} });
    assert.equal(page.stored(DEPLOY_JOB), undefined);
    assert.deepEqual(page.marks().scan, []);
    assert.deepEqual(page.stored(DEPLOY_CLEARED), { leaf1: NOW, leaf2: NOW });

    // Same for a backend that answers synchronously.
    const sync = loadPage();
    sync.context.setDevices(['leaf1']);
    sync.context.setMarks(['leaf1']);
    Object.assign(sync.context, {
        getSelectedDevices: () => ['leaf1'], checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => {
            sync.clock.now = NOW + 20 * 60 * 1000;
            return { success: true, output: deployLog({ deployed: 1 }, [recap('leaf1')]) };
        },
    });
    await sync.context.runDeploy();
    assert.deepEqual(sync.marks().scan, []);
    assert.deepEqual(sync.stored(DEPLOY_CLEARED), { leaf1: NOW });
});

test('a job resumed after a later scan does not hide what that scan found', async () => {
    const hosts = ['leaf1', 'leaf2'];
    const log = deployLog({ deployed: 2 }, [recap('leaf1'), recap('leaf2')]);
    const done = () => ({ success: true, done: true, exit_code: 0, total_len: log.length, output: log });
    // The job ran while the tab was closed; the nightly scan after it found leaf1 pending again.
    const started = NOW - 20 * HOUR;
    const serverCache = { timestamp: NOW - 6 * HOUR, pendingDevices: ['leaf1'] };
    const page = loadPage({ serverCache, store: { [DEPLOY_JOB]: JSON.stringify({ job_id: 'deploy-1', hosts, started }) } });
    page.context.setDevices(hosts);
    await page.context.applyScanCache();
    page.server.deployStatus = done;
    page.context.resumeDeployJob();
    await settle();
    const output = page.output();
    assert.ok(output.includes('[success] Deployment completed (exit code 0).'));
    assert.ok(output.includes('[warning] Pending mark kept on: leaf1 - a scan that finished after this deploy started reported a difference.'));
    assert.deepEqual(page.marks().scan, ['leaf1']);
    assert.equal(page.elements['pending-changes'].textContent, 1);
    assert.deepEqual(page.stored(DEPLOY_CLEARED), { leaf1: started, leaf2: started });
    const reloaded = loadPage({ serverCache, store: page.store, now: NOW + 10 * 60 * 1000 });
    await reloaded.context.applyScanCache();
    assert.deepEqual(reloaded.marks().scan, ['leaf1']);
    assert.equal(reloaded.elements['last-updated'].textContent, 'Last scan: 6h 10m ago');

    // The scan is older than the job: the deploy clears the mark, as before.
    const older = loadPage({ serverCache: { timestamp: started - HOUR, pendingDevices: ['leaf1'] },
        store: { [DEPLOY_JOB]: JSON.stringify({ job_id: 'deploy-1', hosts, started }) } });
    older.context.setDevices(hosts);
    await older.context.applyScanCache();
    older.server.deployStatus = done;
    older.context.resumeDeployJob();
    await settle();
    assert.deepEqual(older.marks().scan, []);
    assert.ok(!older.output().some(line => line.includes('Pending mark kept on')));

    // A legacy job with no start time cannot be ordered against a newer scan.
    const legacy = loadPage({ serverCache, store: { [DEPLOY_JOB]: JSON.stringify({ job_id: 'deploy-1', hosts }) } });
    legacy.context.setDevices(hosts);
    await legacy.context.applyScanCache();
    legacy.server.deployStatus = done;
    legacy.context.resumeDeployJob();
    await settle();
    assert.deepEqual(legacy.marks().scan, ['leaf1']);
    assert.equal(legacy.stored(DEPLOY_CLEARED), undefined);
    assert.ok(legacy.output().some(line => line.includes('no start time')));
});

// ---- group header ----
test('the group header does not call an uncommitted device modified', () => {
    const page = loadPage();
    page.context.setDevices(['leaf1', 'leaf2', 'leaf3']);
    const header = (scan, git) => {
        page.context.setMarks(scan, git);
        page.context.renderDeviceList();
        return page.elements['device-list'].innerHTML
            .match(/<span class="group-name">lab<\/span>([\s\S]*?)<span class="group-count">3<\/span>/)[1].trim();
    };
    const uncommitted = n => '<span class="modified-badge" title="host_vars has uncommitted changes (git). ' +
        `Not a comparison with the device.">${n} uncommitted</span>`;
    assert.equal(header([], ['leaf1']), uncommitted(1));
    assert.equal(header(['leaf2'], []), '<span class="modified-badge">1 modified</span>');
    // leaf2 has both marks and counts once, as modified.
    assert.equal(header(['leaf2', 'leaf3'], ['leaf1', 'leaf2']), '<span class="modified-badge">2 modified</span>' + uncommitted(1));
    assert.equal(header([], []), '');
});
