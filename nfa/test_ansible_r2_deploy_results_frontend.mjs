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
const DEPLOY_JOB = 'fabricDeploy_activeJob';

// Runs the whole inline script of the Deploy page in a vm with stub elements,
// a fake clock and an in-memory localStorage (the harness of
// test_ansible_deploy_results_frontend.mjs).
function loadPage({ store = {}, now = NOW, serverCache = null } = {}) {
    const clock = { now };
    const server = { cache: serverCache };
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
        globalThis.summaryHint = () => SUMMARY_CONTRACT_HINT;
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

function deploySummary({ deployed, unreachable = [], unreachableCount = unreachable.length }) {
    const lines = [...box('DEPLOY SUMMARY'), `  TOTAL: ${count(deployed + unreachable.length)} switches`, `  ✓ Deployed: ${count(deployed)}`];
    if (unreachableCount) lines.push(`  ⚠ Unreachable: ${count(unreachableCount)}`);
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
// total: what the TOTAL line says; by default the hosts the summary accounts for.
function diffLog({ inSync = 0, changed = [], unreachable = [], noResult = [], summary = true, total = null, ran = [] }) {
    const lines = ['TASK [Display Diff Summary] ****************************************************', 'ok: [localhost] => {}', '', 'MSG:', ''];
    if (summary) {
        lines.push(...box('CONFIG DIFF SUMMARY'),
            `  TOTAL: ${count(total ?? inSync + changed.length + unreachable.length + noResult.length)} switches`,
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
    // ran: the hosts a play of the run targeted; the real recap lists each of them.
    return [...lines, '', RECAP, ...ran.map(host => recap(host)), recap('localhost', { ok: 2, changed: 0, skipped: 0 }), ''].join('\n');
}

async function runDiff(log, selected) {
    const page = loadPage();
    page.context.setDevices(selected);
    Object.assign(page.context, { getSelectedDevices: () => selected, runAnsibleJob: async () => ({ success: true, output: log }) });
    await page.context.runDiff();
    return page;
}
async function runScan(log, all, marked) {
    const page = loadPage();
    page.context.setDevices(all);
    page.context.setMarks(marked);
    page.context.runAnsibleJob = async () => ({ success: true, output: log });
    await page.context.scanFabric();
    return page;
}

// ---- a failed Generate, Diff or Config Scan ----
// The shape deploy-status answers for a job that exited non-zero: the log AND an error line.
const FAILED_LOG = ['TASK [nvue_yaml : Fail on dangling profile references] *************************', 'fatal: [leaf1]: FAILED! => {}', '',
    'MSG:', '', "leaf1: dangling profile reference(s) found - vrf 'default': unknown bgp_profile 'UNDERLAY_TYPO'.", '',
    RECAP, recap('leaf1', { failed: 1 }), ''].join('\n');
const failedJob = kind => ({ success: false, output: FAILED_LOG, error: `${kind} failed with exit code 2`, exit_code: 2 });

test('a failed Generate, Diff or Config Scan prints the job log and then the error line', async () => {
    for (const [run, kind, headline] of [['runGenerate', 'Generate', 'Generation failed!'], ['runDiff', 'Diff', 'Diff failed!'],
        ['scanFabric', 'Diff', 'Scan failed!']]) {
        const page = loadPage();
        page.context.setDevices(['leaf1', 'leaf2']);
        page.context.setMarks(['leaf2']);
        Object.assign(page.context, { getSelectedDevices: () => ['leaf1', 'leaf2'], runAnsibleJob: async () => failedJob(kind) });
        await page.context[run]();
        const output = page.output();
        assert.ok(output.includes(`[error] ${headline}`), run);
        assert.ok(output.some(line => line.includes("unknown bgp_profile 'UNDERLAY_TYPO'")), `${run} dropped the job log`);
        // The verdict is the last line of the auto-scrolled panel.
        assert.equal(output.at(-1), `[error] ${kind} failed with exit code 2`, run);
        assert.ok(output.indexOf(`[error] ${headline}`) < output.findIndex(line => line.includes('UNDERLAY_TYPO')), run);
        // A failed run decides nothing: no mark changes, no result window, no scan stored.
        assert.deepEqual(page.marks().scan, ['leaf2'], run);
        assert.equal(page.elements['validate-modal-title'], undefined, run);
        assert.equal(page.stored(SCAN_CACHE), undefined, run);
    }
});

test('a failure without a log prints its error once', async () => {
    const locked = 'Another operation is in progress. Try again shortly.';
    for (const [result, expected] of [
        [{ success: false, locked: true, error: locked }, locked],
        [{ success: false, output: '', error: 'Unknown or expired job' }, 'Unknown or expired job'],
        [{ success: false }, 'Unknown error'],
    ]) {
        const page = loadPage();
        page.context.setDevices(['leaf1']);
        Object.assign(page.context, { getSelectedDevices: () => ['leaf1'], runAnsibleJob: async () => result });
        await page.context.runGenerate();
        const output = page.output();
        assert.deepEqual(output.slice(-2), ['[error] Generation failed!', `[error] ${expected}`]);
        assert.equal(output.filter(line => line.includes(expected)).length, 1);
    }
});

test('a clean Generate still prints its log under the success line', async () => {
    const page = loadPage();
    page.context.setDevices(['leaf1']);
    const log = ['TASK [nvue_yaml : Render] ***', 'changed: [leaf1]', '', RECAP, recap('leaf1'), ''].join('\n');
    Object.assign(page.context, { getSelectedDevices: () => ['leaf1'], runAnsibleJob: async () => ({ success: true, output: log }) });
    await page.context.runGenerate();
    const output = page.output();
    assert.equal(output[2], '[success] Generation completed successfully!');
    assert.ok(output.includes('[info] TASK [nvue_yaml : Render] ***'));
    assert.ok(!output.some(line => line.startsWith('[error]')));
});

// ---- a project whose playbooks print no summary box ----
const HINT = 'The playbook exited 0 but did not print the summary box this page reads, on lines of its own. ' +
    'Until this project\'s playbooks print it, runs started here cannot update pending marks - see "Playbook output NFA reads" in the README.';
const NO_DEPLOY_SUMMARY = '[warning] This run printed no deploy summary, so it does not say which devices were applied. ' +
    'Pending marks were left unchanged - run Config Scan to refresh them.';
// Exit 0, clean recap, no box. ignored=1: a host the playbook skipped is "clean" too.
const NO_BOX_LOG = ['TASK [Apply] ***', 'changed: [leaf1]', 'changed: [leaf2]', '', RECAP, recap('leaf1'), recap('leaf2', { ignored: 1 }), ''].join('\n');

test('the hint in the page is the text these tests expect', () => {
    assert.equal(loadPage().context.summaryHint(), HINT);
});

test('a clean run of a playbook that prints no deploy summary keeps the marks and names the cause', () => {
    const page = loadPage();
    const hosts = ['leaf1', 'leaf2'];
    page.context.setDevices(hosts);
    page.context.setMarks(hosts);
    page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, hosts, NO_BOX_LOG);
    assert.deepEqual(page.marks().scan, hosts);
    assert.deepEqual(page.output(), ['[warning] Deployment finished (exit code 0).', NO_DEPLOY_SUMMARY, '[warning] ' + HINT]);
    assert.equal(page.stored(DEPLOY_CLEARED), undefined);
    assert.equal(page.stored(SCAN_CACHE), undefined);
});

test('an aborted rollout gets no hint about the playbook', () => {
    const page = loadPage();
    const hosts = ['leaf1', 'leaf2'];
    page.context.setDevices(hosts);
    page.context.setMarks(hosts);
    const canary = deployLog(null, [recap('leaf1', { failed: 1 }), recap('leaf2', { ok: 5, changed: 0 })]);
    page.context.finalizeDeploy({ success: false, done: true, exit_code: 2, error: 'Deploy failed with exit code 2' }, hosts, canary);
    assert.deepEqual(page.marks().scan, hosts);
    assert.ok(page.output().includes(NO_DEPLOY_SUMMARY));
    assert.ok(!page.output().some(line => line.includes('did not print the summary box')));
    // A resumed job whose start is unknown is not taken for a clean exit either.
    const direct = loadPage();
    direct.context.setDevices(hosts);
    direct.context.applyDeployOutcome(hosts, NO_BOX_LOG);
    assert.ok(!direct.output().some(line => line.includes('did not print the summary box')));
});

test('a summary box that is there but does not add up gets no hint; one escaped into a single line does', () => {
    const hosts = ['leaf1', 'leaf2', 'tor1'];
    const twoCountedOneNamed = deployLog({ deployed: 1, unreachable: ['tor1'], unreachableCount: 2 },
        [recap('leaf1'), recap('leaf2'), recap('tor1', { ignored: 1 })]);
    const moreCleanThanDeployed = deployLog({ deployed: 1 }, [recap('leaf1'), recap('leaf2')]);
    // Default stdout callback: the whole message is one JSON-escaped line.
    const escaped = ['TASK [Display Deploy Summary] ***', 'ok: [localhost] => {',
        '    "msg": ' + JSON.stringify(deploySummary({ deployed: 2 }).join('\n')), '}', '', RECAP, recap('leaf1'), recap('leaf2'), ''].join('\n');
    for (const [log, hinted] of [[twoCountedOneNamed, false], [moreCleanThanDeployed, false], [escaped, true]]) {
        const page = loadPage();
        page.context.setDevices(hosts);
        page.context.setMarks(hosts);
        page.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, hosts, log);
        assert.deepEqual(page.marks().scan, hosts);
        assert.ok(page.output().includes(NO_DEPLOY_SUMMARY));
        assert.equal(page.output().includes('[warning] ' + HINT), hinted);
    }
});

test('the synchronous deploy path names the cause as well', async () => {
    const page = loadPage();
    const hosts = ['leaf1', 'leaf2'];
    page.context.setDevices(hosts);
    page.context.setMarks(hosts);
    Object.assign(page.context, {
        getSelectedDevices: () => hosts, checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => ({ success: true, output: NO_BOX_LOG }),
    });
    await page.context.runDeploy();
    assert.deepEqual(page.marks().scan, hosts);
    const output = page.output();
    assert.ok(output.includes('[warning] Deployment finished.'));
    assert.ok(output.indexOf(NO_DEPLOY_SUMMARY) >= 0 && output.indexOf('[warning] ' + HINT) === output.indexOf(NO_DEPLOY_SUMMARY) + 1);

    const failed = loadPage();
    failed.context.setDevices(hosts);
    Object.assign(failed.context, {
        getSelectedDevices: () => hosts, checkGenerateState: async () => null, confirmAsync: async () => true,
        ansibleApiCall: async () => ({ success: false, output: NO_BOX_LOG, error: 'Deploy failed with exit code 2' }),
    });
    await failed.context.runDeploy();
    assert.ok(failed.output().includes(NO_DEPLOY_SUMMARY));
    assert.ok(!failed.output().includes('[warning] ' + HINT));
});

test('Diff and Config Scan without a diff summary name the cause and decide nothing', async () => {
    const diff = await runDiff(diffLog({ summary: false }), ['leaf1', 'leaf2']);
    const diffOutput = diff.output();
    const diffLine = diffOutput.indexOf('[warning] The diff finished but printed no summary, so nothing can be said about these devices.');
    assert.ok(diffLine >= 0);
    assert.equal(diffOutput[diffLine + 1], '[warning] ' + HINT);
    assert.equal(diff.elements['validate-modal-title'], undefined);

    const scan = await runScan(diffLog({ summary: false }), ['leaf1', 'leaf2'], ['leaf1']);
    const scanOutput = scan.output();
    const scanLine = scanOutput.indexOf('[error] The scan finished but the diff printed no summary. Pending marks were left unchanged.');
    assert.ok(scanLine >= 0);
    assert.equal(scanOutput[scanLine + 1], '[warning] ' + HINT);
    assert.deepEqual(scan.marks().scan, ['leaf1']);
    assert.equal(scan.stored(SCAN_CACHE), undefined);
});

// ---- a listed device the diff playbook does not target ----
const NOT_TARGETED = 'not targeted by the diff playbook (outside its host group)';

test('Config Scan does not call a device the playbook did not target synchronized', async () => {
    // Three devices listed, the host group of the playbook holds two: TOTAL 2.
    const log = diffLog({ inSync: 2, ran: ['leaf1', 'leaf2'] });
    const page = await runScan(log, ['leaf1', 'leaf2', 'srv-01'], ['srv-01']);
    const output = page.output();
    assert.ok(!output.some(line => line.includes('devices are synchronized!')));
    assert.ok(output.includes('[success] Synchronized: 2 device(s)'));
    assert.ok(output.includes(`[warning] Not checked: 1 device(s) - ${NOT_TARGETED}: srv-01`));
    // Not checked is not in sync: the earlier mark of that device stays.
    assert.ok(output.includes('[warning] Earlier pending mark kept on: srv-01'));
    assert.deepEqual(page.marks().scan, ['srv-01']);
    assert.equal(page.elements['validate-modal-title'].textContent, 'Diff Results - Incomplete');
    assert.equal(page.bodyText(), '⚠ Not All Devices Checked Devices Checked: 2 of 3 Not targeted by the diff playbook (not checked): 1 srv-01');
});

test('a Diff of a device the playbook does not target reports that device, not the fallback list', async () => {
    // No play matched: the summary falls back to the whole group, all "unreachable".
    const alone = await runDiff(diffLog({ unreachable: ['leaf1', 'leaf2'] }), ['srv-01']);
    assert.ok(!alone.output().some(line => line.includes('synchronized')));
    assert.ok(alone.output().includes('[warning] No changes on the devices that answered.'));
    assert.ok(alone.output().includes(`[warning] Not checked: 1 of 1 device(s) - ${NOT_TARGETED}: srv-01`));
    assert.ok(!alone.output().some(line => line.startsWith('[warning] Not checked') && line.includes('leaf1')));
    assert.equal(alone.bodyText(), '⚠ Not All Devices Checked Devices Checked: 0 of 1 Not targeted by the diff playbook (not checked): 1 srv-01');

    const mixed = await runDiff(diffLog({ inSync: 1, ran: ['leaf1'] }), ['leaf1', 'srv-01']);
    assert.ok(!mixed.output().some(line => line.includes('All devices are synchronized!')));
    assert.ok(mixed.output().includes(`[warning] Not checked: 1 of 2 device(s) - ${NOT_TARGETED}: srv-01`));
    assert.ok(mixed.bodyText().startsWith('⚠ Not All Devices Checked Devices Checked: 1 of 2'));

    // With a change found, the device that was not targeted is still reported.
    const changed = await runDiff(diffLog({ changed: ['leaf1'], unreachable: ['tor1'], ran: ['leaf1', 'tor1'] }), ['leaf1', 'tor1', 'srv-01']);
    assert.ok(changed.output().includes('[warning] Found changes on 1 device(s)'));
    assert.ok(changed.output().includes(`[warning] Not checked: 2 of 3 device(s) - unreachable: tor1; ${NOT_TARGETED}: srv-01`));
    assert.ok(changed.bodyText().includes('Devices Checked: 1 of 3 Devices with Changes: 1 Unreachable (not checked): 1 tor1 ' +
        'Not targeted by the diff playbook (not checked): 1 srv-01'));
});

test('a not targeted device that cannot be named is still counted and keeps every earlier mark', async () => {
    // The recap names no host: TOTAL 2 of 3 sent, but which one is unknown.
    const page = await runScan(diffLog({ inSync: 2 }), ['leaf1', 'leaf2', 'srv-01'], ['leaf2']);
    assert.deepEqual(page.marks().scan, ['leaf2']);
    assert.ok(page.output().includes(`[warning] Not checked: 1 device(s) - ${NOT_TARGETED}: 1`));
    assert.ok(page.output().includes('[warning] Earlier pending mark kept on: leaf2'));
    assert.ok(!page.output().some(line => line.includes('devices are synchronized!')));
});

test('a run that covers every device sent reports nothing as not targeted', async () => {
    const plain = value => JSON.parse(JSON.stringify(value));
    const { context } = loadPage();
    const all = ['leaf1', 'leaf2', 'tor1'];
    const log = diffLog({ inSync: 1, changed: ['leaf1'], unreachable: ['tor1'], ran: all });
    assert.deepEqual(plain(context.parseDiffOutcome(log, all)), { changes: 1, unreachable: ['tor1'], noResult: [], notTargeted: [],
        unreachableCount: 1, noResultCount: 0, notTargetedCount: 0, uncheckedCount: 1, namesComplete: true });
    // The same log read without the list that was sent, and one without a TOTAL line.
    assert.deepEqual(plain(context.parseDiffOutcome(log)), plain(context.parseDiffOutcome(log, all)));
    assert.equal(context.parseDiffOutcome(log.replace(/^ {2}TOTAL:.*\n/m, ''), [...all, 'srv-01']).notTargetedCount, 0);
    // A playbook that checks more hosts than were asked for hides nothing.
    assert.equal(context.parseDiffOutcome(diffLog({ inSync: 5, ran: all }), all).notTargetedCount, 0);
    // Unchecked names that do not add up are left alone: nothing is concluded from them.
    const short = diffLog({ inSync: 1, unreachable: ['tor1'] }).replace('⚠ Unreachable:   1', '⚠ Unreachable:   2');
    const unsure = plain(context.parseDiffOutcome(short, [...all, 'srv-01']));
    assert.equal(unsure.namesComplete, false);
    assert.equal(unsure.notTargetedCount, 0);
    assert.equal(unsure.uncheckedCount, 2);

    const page = await runScan(diffLog({ inSync: 3, ran: all }), all, ['leaf1']);
    assert.ok(page.output().includes('[success] All 3 devices are synchronized!'));
    assert.deepEqual(page.marks().scan, []);
    assert.equal(page.bodyText(), '✓ All Devices Synchronized Devices Checked: 3');
});

test('a TOTAL of only the compared devices, as older diff playbooks print it, is read the same way', async () => {
    const all = ['leaf1', 'leaf2', 'tor1'];
    const log = diffLog({ inSync: 1, changed: ['leaf2'], unreachable: ['tor1'], total: 2, ran: all });
    const page = await runScan(log, all, ['leaf1', 'tor1']);
    // leaf1 is in sync now, tor1 was not checked and keeps its mark.
    assert.deepEqual(page.marks().scan, ['leaf2', 'tor1']);
    assert.equal(page.elements['synced-devices'].textContent, 1);
    assert.ok(page.output().includes('[warning] Not checked: 1 device(s) - unreachable: tor1'));

    // More devices than the recap names stays a contradiction.
    const wrong = await runScan(diffLog({ inSync: 2, changed: ['leaf2'], unreachable: ['tor1'], total: 3, ran: all }), all, ['leaf1']);
    assert.deepEqual(wrong.marks().scan, ['leaf1']);
    assert.equal(wrong.stored(SCAN_CACHE), undefined);
});

test('a summary of the whole group does not hide the result of the devices a run was sent to', async () => {
    // Older playbooks list the devices outside the selection as unreachable; the recap names the selection only.
    const others = ['leaf3', 'tor1'];
    const page = await runDiff(diffLog({ inSync: 1, changed: ['leaf2'], unreachable: others, ran: ['leaf1', 'leaf2'] }), ['leaf1', 'leaf2']);
    assert.ok(page.output().includes('[warning] Found changes on 1 device(s)'));
    assert.ok(!page.output().some(line => line.startsWith('[warning] Not checked')));

    const deploy = (deployed, unreachable, lines) => {
        const run = loadPage();
        run.context.setDevices(['leaf1', 'leaf2', ...others]);
        run.context.setMarks(['leaf1', 'leaf2', 'tor1']);
        run.context.finalizeDeploy({ success: true, done: true, exit_code: 0 }, ['leaf1', 'leaf2'], deployLog({ deployed, unreachable }, lines));
        return run.marks().scan;
    };
    const both = [recap('leaf1'), recap('leaf2')];
    assert.deepEqual(deploy(2, others, both), ['tor1']);
    assert.deepEqual(deploy(1, ['leaf2', ...others], [recap('leaf1'), recap('leaf2', { ok: 2, ignored: 1 })]), ['leaf2', 'tor1']);
    // Fewer deployed than the recap shows clean stays a contradiction.
    assert.deepEqual(deploy(1, others, both), ['leaf1', 'leaf2', 'tor1']);
});

test('Validate sends the device list of a whole fabric in the request body', async () => {
    const page = loadPage();
    const selected = Array.from({ length: 600 }, (_, i) => `rack${String(i).padStart(3, '0')}-leaf01`);
    const requests = [];
    Object.assign(page.context, {
        getSelectedDevices: () => selected, encodeURIComponent,
        fetch: async (url, options = {}) => {
            requests.push([options.method || 'GET', url, options.body]);
            return { json: async () => ({ success: true, result: { valid: true, files: [], summary: { total_files: 600, valid_files: 600 } } }) };
        },
    });
    await page.context.runValidate();
    assert.deepEqual(requests, [['POST', '/edit-config?action=validate', 'devices=' + encodeURIComponent(selected.join(','))]]);
    assert.equal(page.elements['validate-modal-title'].textContent, 'Validation Passed');
});

// ---- a scan cache written by an earlier page version ----
test('a scan cache left by an earlier page version does not hide the server scan', async () => {
    const hosts = ['leaf1', 'leaf2', 'leaf3'];
    const serverCache = { timestamp: NOW - 7 * HOUR, pendingDevices: ['leaf1'] };
    // No source: the earlier version wrote this after a deploy, with the marks that deploy cleared.
    const legacy = pending => JSON.stringify({ timestamp: NOW - HOUR / 2, pendingDevices: pending, totalDevices: 3 });

    const page = loadPage({ serverCache, store: { [SCAN_CACHE]: legacy([]) } });
    page.context.setDevices(hosts);
    assert.equal(await page.context.applyScanCache(), true);
    assert.deepEqual(page.marks().scan, ['leaf1']);
    // The age shown is that of the server scan, and it looks as stale as it is.
    assert.equal(page.elements['last-updated'].textContent, 'Last scan: 7h 0m ago');
    assert.equal(page.elements['pending-changes'].style.opacity, '0.6');
    assert.equal(page.store[SCAN_CACHE], legacy([]));

    // It can add a mark, never remove one.
    const adding = loadPage({ serverCache, store: { [SCAN_CACHE]: legacy(['leaf2']) } });
    await adding.context.applyScanCache();
    assert.deepEqual(adding.marks().scan, ['leaf1', 'leaf2']);
    assert.equal(adding.elements['last-updated'].textContent, 'Last scan: 7h 0m ago');

    // Without a server scan it is the only scan result there is.
    for (const cache of [null, { timestamp: NOW - 7 * HOUR }]) {
        const alone = loadPage({ serverCache: cache, store: { [SCAN_CACHE]: legacy(['leaf2']) } });
        assert.equal(await alone.context.applyScanCache(), true);
        assert.deepEqual(alone.marks().scan, ['leaf2']);
        assert.equal(alone.elements['last-updated'].textContent, 'Last scan: 30m ago');
    }

    // Older than the server scan, it is not read at all.
    const older = loadPage({ serverCache: { timestamp: NOW - HOUR / 4, pendingDevices: ['leaf1'] }, store: { [SCAN_CACHE]: legacy(['leaf2']) } });
    await older.context.applyScanCache();
    assert.deepEqual(older.marks().scan, ['leaf1']);

    // A deploy from this page after the server scan still clears the host it applied.
    const deployed = loadPage({ serverCache, store: { [SCAN_CACHE]: legacy(['leaf2']), [DEPLOY_CLEARED]: JSON.stringify({ leaf1: NOW - HOUR / 4 }) } });
    await deployed.context.applyScanCache();
    assert.deepEqual(deployed.marks().scan, ['leaf2']);
});

// The record without a source is also what a Config Scan of the earlier version stores.
test('a mark of the earlier version\'s record is weighed against a deploy by the time of that record', async () => {
    const hosts = ['leaf1', 'leaf2', 'leaf3'];
    const open = async (serverCache, legacy, cleared) => {
        const page = loadPage({ serverCache, store: { [SCAN_CACHE]: JSON.stringify(legacy), [DEPLOY_CLEARED]: JSON.stringify(cleared) } });
        page.context.setDevices(hosts);
        assert.equal(await page.context.applyScanCache(), true);
        page.context.updateSummaryCards();
        return page;
    };
    const nightly = { timestamp: NOW - 7 * HOUR, pendingDevices: ['leaf1'] };
    const laterScan = { timestamp: NOW - HOUR / 2, pendingDevices: ['leaf2'], totalDevices: 3 };

    // leaf2 was deployed an hour ago and the scan after it found it changed again.
    const rescanned = await open(nightly, laterScan, { leaf2: NOW - HOUR });
    assert.deepEqual(rescanned.marks().scan, ['leaf1', 'leaf2']);
    assert.equal(rescanned.elements['pending-changes'].textContent, 2);
    assert.equal(rescanned.elements['synced-devices'].textContent, '-');
    assert.equal(rescanned.elements['last-updated'].textContent, 'Last scan: 7h 0m ago');
    // The deploy is still newer than the server scan, so its record stays.
    assert.deepEqual(rescanned.stored(DEPLOY_CLEARED), { leaf2: NOW - HOUR });

    // The same host in both: the deploy clears the mark of the server scan, not the one of the later record.
    const again = await open({ timestamp: NOW - 8 * HOUR, pendingDevices: ['leaf1'] },
        { timestamp: NOW - HOUR, pendingDevices: ['leaf1'], totalDevices: 3 }, { leaf1: NOW - 3 * HOUR });
    assert.deepEqual(again.marks().scan, ['leaf1']);
    assert.equal(again.elements['pending-changes'].textContent, 1);
    assert.equal(again.elements['synced-devices'].textContent, '-');

    // A deploy after the record clears its mark.
    const deployedLater = await open(nightly, laterScan, { leaf2: NOW - HOUR / 6 });
    assert.deepEqual(deployedLater.marks().scan, ['leaf1']);
    const bothDeployed = await open(nightly, laterScan, { leaf1: NOW - HOUR / 6, leaf2: NOW - HOUR / 6 });
    assert.deepEqual(bothDeployed.marks().scan, []);

    // A deploy older than the server scan clears nothing and its record goes.
    const stale = await open(nightly, laterScan, { leaf1: NOW - 8 * HOUR, leaf2: NOW - 8 * HOUR });
    assert.deepEqual(stale.marks().scan, ['leaf1', 'leaf2']);
    assert.deepEqual(stale.stored(DEPLOY_CLEARED), {});
});

test('the marks of the earlier version\'s record are as new as that record for a scan and for a deploy', async () => {
    const hosts = ['leaf1', 'leaf2', 'leaf3'];
    // This tab took the nightly scan and ran a clean Config Scan two hours ago.
    const page = loadPage({ serverCache: { timestamp: NOW - 8 * HOUR, pendingDevices: [] }, now: NOW - 2 * HOUR });
    page.context.setDevices(hosts);
    await page.context.applyScanCache();
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 3, ran: hosts }) });
    await page.context.scanFabric();
    assert.deepEqual(page.marks().scan, []);
    // A tab of the earlier version scans an hour later and finds leaf3 changed.
    page.store[SCAN_CACHE] = JSON.stringify({ timestamp: NOW - HOUR, pendingDevices: ['leaf3'], totalDevices: 3 });
    // This tab scans again and cannot reach leaf3: the mark of the other scan is an earlier mark.
    page.clock.now = NOW;
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 2, unreachable: ['leaf3'], ran: hosts }) });
    await page.context.scanFabric();
    assert.deepEqual(page.marks().scan, ['leaf3']);
    assert.ok(page.output().includes('[warning] Earlier pending mark kept on: leaf3'));

    // A deploy that started before that scan does not clear what the scan found after it.
    const started = NOW - 3 * HOUR;
    const resumed = loadPage({ serverCache: { timestamp: NOW - 8 * HOUR, pendingDevices: ['leaf1'] },
        store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - HOUR, pendingDevices: ['leaf1'], totalDevices: 3 }) } });
    resumed.context.setDevices(hosts);
    await resumed.context.applyScanCache();
    resumed.context.applyDeployOutcome(['leaf1'], deployLog({ deployed: 1 }, [recap('leaf1')]), started, true);
    assert.deepEqual(resumed.marks().scan, ['leaf1']);
    assert.ok(resumed.output().includes('[warning] Pending mark kept on: leaf1 - a scan that finished after this deploy started reported a difference.'));
    const reloaded = loadPage({ serverCache: resumed.server.cache, store: resumed.store, now: NOW + 60 * 1000 });
    await reloaded.context.applyScanCache();
    assert.deepEqual(reloaded.marks().scan, ['leaf1']);

    // A deploy started after the record clears the mark, as it does for any scan.
    const later = loadPage({ serverCache: { timestamp: NOW - 8 * HOUR, pendingDevices: ['leaf1'] },
        store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - HOUR, pendingDevices: ['leaf1'], totalDevices: 3 }) } });
    later.context.setDevices(hosts);
    await later.context.applyScanCache();
    later.context.applyDeployOutcome(['leaf1'], deployLog({ deployed: 1 }, [recap('leaf1')]), NOW, true);
    assert.deepEqual(later.marks().scan, []);
    const afterDeploy = loadPage({ serverCache: later.server.cache, store: later.store, now: NOW + 60 * 1000 });
    await afterDeploy.context.applyScanCache();
    assert.deepEqual(afterDeploy.marks().scan, []);
});

test('a file that was generated again and not deployed is not synchronized, also after a reload', async () => {
    const hosts = ['leaf1', 'leaf2', 'leaf3'], generated = { leaf1: 'a1', leaf2: 'b1', leaf3: 'c1' }, store = {};
    const nightly = { timestamp: NOW - 7 * HOUR, pendingDevices: [], checkedDevices: hosts, files: { ...generated } };
    const open = async serverCache => {
        const page = loadPage({ serverCache, store });
        Object.assign(page.context, { checkGenerateState: async () => ({ stale_devices: [], missing_devices: [], generated: { ...generated } }),
            getSelectedDevices: () => ['leaf2'], getHiddenSelectedDevices: () => [], confirmAsync: async () => true });
        page.context.setDevices(hosts);
        await page.context.applyScanCache();
        page.context.updateSummaryCards();
        await page.context.findOldFiles();
        return page;
    };
    const cards = page => [page.elements['pending-changes'].textContent, page.elements['synced-devices'].textContent,
        page.elements['old-files-note'].style.display === 'none' ? '' : page.elements['old-files-note'].textContent];
    const LEFT = 'Neither pending nor synchronized: 1 device(s): leaf2. The last Config Scan did not compare them, or their files are newer. Run it again.';
    assert.deepEqual(cards(await open(nightly)), [0, 3, '']);
    generated.leaf2 = 'b2';
    const page = await open(nightly);
    assert.deepEqual(cards(page), [0, 2, LEFT]);
    // A scan of an earlier version does not say what it compared
    assert.deepEqual(cards(await open({ ...nightly, files: undefined })), [0, 3, '']);

    // A Deploy that failed there sends nothing; one that was applied makes it what the device has
    page.context.ansibleApiCall = async () => ({ success: false, output: deployLog({ deployed: 0, unreachable: ['leaf2'] }, [recap('leaf2', { ok: 0, unreachable: 1 })]) });
    await page.context.runDeploy();
    assert.deepEqual(cards(page), [0, 2, LEFT]);
    page.context.ansibleApiCall = async () => ({ success: true, output: deployLog({ deployed: 1 }, [recap('leaf2')]) });
    await page.context.runDeploy();
    assert.deepEqual(cards(page), [0, 3, '']);
    assert.deepEqual(cards(await open(nightly)), [0, 3, '']);
    generated.leaf2 = 'b3';
    const again = await open(nightly);
    assert.deepEqual(cards(again), [0, 2, LEFT]);

    // The same for a Deploy that goes on after a reload of the page
    store[DEPLOY_JOB] = JSON.stringify({ job_id: 'j1', hosts: ['leaf2'], started: NOW - HOUR, files: { leaf2: 'b3' } });
    again.context.pollDeployStatus = (_job, selected, started) => again.context.applyDeployOutcome(selected, deployLog({ deployed: 1 }, [recap('leaf2')]), started, true);
    again.context.resumeDeployJob();
    assert.deepEqual(cards(again), [0, 3, '']);

    // Sent although it is older than its variables: what it lacks is still to come
    generated.leaf3 = 'c9';
    const anyway = await open(nightly);
    anyway.context.checkGenerateState = async () => ({ stale_devices: ['leaf3'], missing_devices: [], generated: { ...generated } });
    anyway.context.getSelectedDevices = () => ['leaf3'];
    await anyway.context.findOldFiles();
    const before = cards(anyway);
    assert.deepEqual(before.slice(0, 2), [0, 2]);
    anyway.context.ansibleApiCall = async () => ({ success: true, output: deployLog({ deployed: 1 }, [recap('leaf3')]) });
    await anyway.context.runDeploy();
    assert.deepEqual(cards(anyway), before);
    generated.leaf3 = 'c1';

    // And a Config Scan of this page says what it compared
    generated.leaf3 = 'c2';
    const scanned = await open(nightly);
    assert.deepEqual(cards(scanned), [0, 2, LEFT.replace('leaf2', 'leaf3')]);
    scanned.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 3, ran: hosts }) });
    await scanned.context.scanFabric();
    assert.deepEqual(cards(await open(nightly)), [0, 3, '']);
    assert.deepEqual(scanned.stored(SCAN_CACHE).files, generated);

    // A colleague deployed another file, and a later scan compared that one: what this browser sent once is not on the switch any more
    const later = { ...nightly, timestamp: NOW + HOUR, files: { ...generated, leaf2: 'b4' } };
    assert.deepEqual(cards(await open(later)), [0, 2, LEFT]);
});

test('a Config Scan of this page is stored with its source and still outranks an older server scan', async () => {
    const hosts = ['leaf1', 'leaf2', 'leaf3'];
    const serverCache = { timestamp: NOW - 7 * HOUR, pendingDevices: ['leaf1'] };
    const page = loadPage({ serverCache, store: { [SCAN_CACHE]: JSON.stringify({ timestamp: NOW - HOUR / 2, pendingDevices: [], totalDevices: 3 }) } });
    page.context.setDevices(hosts);
    await page.context.applyScanCache();
    assert.deepEqual(page.marks().scan, ['leaf1']);
    page.context.runAnsibleJob = async () => ({ success: true, output: diffLog({ inSync: 3, ran: hosts }) });
    await page.context.scanFabric();
    assert.deepEqual(page.stored(SCAN_CACHE), { timestamp: NOW, pendingDevices: [], checkedDevices: hosts, files: {}, totalDevices: 3, source: 'fabric-scan' });
    assert.deepEqual(page.marks().scan, []);

    const reloaded = loadPage({ serverCache, store: page.store, now: NOW + 60 * 1000 });
    assert.equal(await reloaded.context.applyScanCache(), true);
    assert.deepEqual(reloaded.marks().scan, []);
    assert.equal(reloaded.elements['last-updated'].textContent, 'Last scan: 1m ago');
});

test('a newer nightly scan only retires browser marks it checked or a deploy cleared', async () => {
    const store = {
        [SCAN_CACHE]: JSON.stringify({source:'fabric-scan', timestamp:NOW-2*HOUR, pendingDevices:['leaf1','leaf2','leaf3']}),
        [DEPLOY_CLEARED]: JSON.stringify({leaf3:NOW-1.5*HOUR})
    };
    const serverCache = {timestamp:NOW-HOUR, checkedDevices:['leaf1'], pendingDevices:[]};
    const page = loadPage({store, serverCache});
    page.context.setDevices(['leaf1','leaf2','leaf3']);
    await page.context.applyScanCache();
    page.context.updateSummaryCards();
    assert.deepEqual(page.marks().scan, ['leaf2']);
    assert.equal(page.elements['synced-devices'].textContent, 1);
    const later = loadPage({store, serverCache:{timestamp:NOW,checkedDevices:[],pendingDevices:[]}});
    await later.context.applyScanCache();
    assert.deepEqual(later.marks().scan, ['leaf2']);
});

test('inconsistent web scans cannot clear marks, and changed is a valid hostname', async () => {
    const hosts = ['leaf1','changed'];
    const valid = diffLog({inSync: 1, changed:['changed'], ran:hosts});
    for (const log of [valid.replace('✗ changed: 3 changes (+2 -1)', ''),
                        valid.replace(/^ *TOTAL:.*$/m, ''), valid.split('PLAY RECAP')[0],
                        valid.replace(/With changes:\s+1/, 'With changes: 2'),
                        diffLog({inSync:3}),
                        diffLog({inSync:2, ran:['leaf1']}),
                        diffLog({inSync:2, ran:['leaf1', 'other']}),
                        diffLog({inSync:1, changed:['changed'], ran:['leaf1', 'other']}),
                        diffLog({changed:['changed'], unreachable:['changed'], ran:hosts})]) {
        const page = await runScan(log, hosts, ['leaf1']);
        assert.deepEqual(page.marks().scan, ['leaf1']);
        assert.equal(page.stored(SCAN_CACHE), undefined);
        assert.ok(!page.bodyText().includes('All Devices Synchronized'));
    }
    const page = await runScan(valid, hosts, ['leaf1']);
    assert.deepEqual(page.marks().scan, ['changed']);
    assert.equal(page.elements['pending-changes'].textContent, 1);
});

test('unchecked devices are excluded from synchronized even after a reload', async () => {
    const hosts = ['leaf1', 'leaf2'];
    for (const output of [diffLog({inSync:1, unreachable:['leaf2'], ran:hosts}),
                          diffLog({inSync:1, noResult:['leaf2'], ran:hosts}),
                          diffLog({inSync:1, ran:['leaf1']})]) {
        const page = await runScan(output, hosts, []);
        assert.equal(page.elements['synced-devices'].textContent, 1);
        const reopened = loadPage({ store: page.store });
        reopened.context.setDevices([...hosts, 'new-switch']);
        await reopened.context.applyScanCache();
        reopened.context.updateSummaryCards();
        assert.equal(reopened.elements['synced-devices'].textContent, 1);
    }
});

test('a failed cron read cannot convert a confirmed difference to synchronized', async () => {
    const hosts = ['leaf1', 'leaf2'];
    for (const pendingDevices of [hosts, ['leaf2']]) {
        const store = { [SCAN_CACHE]: JSON.stringify({ source: 'fabric-scan', timestamp: NOW-2*HOUR,
            pendingDevices, checkedDevices: hosts }) };
        const page = loadPage({store, serverCache: {timestamp: NOW-HOUR, pendingDevices:['leaf1'], checkedDevices:['leaf1']}});
        await page.context.applyScanCache();
        assert.deepEqual(page.marks().scan, hosts);
        const offline = loadPage({store});
        offline.context.setDevices(hosts);
        await offline.context.applyScanCache();
        offline.context.updateSummaryCards();
        assert.deepEqual(offline.marks().scan, hosts);
        assert.equal(offline.elements['synced-devices'].textContent, 0);
        assert.deepEqual(offline.stored(SCAN_CACHE).checkedDevices, ['leaf1']);
    }
});

test('a second summary in a later task invalidates the entire scan', async () => {
    const hosts = ['leaf1', 'leaf2'];
    const clean = diffLog({inSync:2, ran:hosts});
    const dirty = diffLog({inSync:1, changed:['leaf2'], ran:hosts});
    for (const stats of [{ok:0,skipped:8}, {failed:1}, {unreachable:1}]) {
        const page = await runScan(clean.replace(recap('leaf2'), recap('leaf2',stats)), hosts, ['leaf2']);
        assert.deepEqual(page.marks().scan, ['leaf2']);
        assert.equal(page.stored(SCAN_CACHE), undefined);
    }
    for (const [first, second] of [[clean, dirty], [dirty, clean]]) {
        const page = await runScan(first.split(RECAP)[0] + second, hosts, ['leaf2']);
        assert.deepEqual(page.marks().scan, ['leaf2']);
        assert.equal(page.stored(SCAN_CACHE), undefined);
    }
});

test('contradictory totals, invalid names and all-skipped recaps never clear deploy marks', () => {
    const hosts = ['leaf1', 'leaf2'];
    const lines = hosts.map(h => recap(h));
    const clean = deployLog({deployed:2}, lines);
    for (const output of [
        clean.replace(/TOTAL:\s+2/, 'TOTAL: 1'), deployLog({deployed:3}, lines),
        deployLog({deployed:1, unreachable:['other']}, lines),
        deployLog({deployed:0, unreachable:['leaf2','leaf2']}, lines),
        deployLog({deployed:2}, [...lines, recap('other')]),
        deployLog({deployed:2}, [...lines, recap('leaf2',{ok:0,changed:0,skipped:8})]),
        deployLog({deployed:2}, [recap('leaf1'), recap('leaf2',{ok:0,changed:0,skipped:8})])
    ]) {
        const page = loadPage();
        page.context.setDevices(hosts);
        page.context.setMarks(hosts);
        page.context.finalizeDeploy({success:true, done:true, exit_code:0}, hosts, output);
        assert.deepEqual(page.marks().scan, hosts);
        assert.equal(page.stored(DEPLOY_CLEARED), undefined);
    }
});

test('JSON gateway failures are retried without forgetting an active deployment', async () => {
    for (const status of [502, 503]) {
        const key = 'fabricDeploy_activeJob';
        const job = { job_id: 'deploy-123', hosts: ['leaf1'], started: NOW };
        const page = loadPage({store: {[key]:JSON.stringify(job)}});
        let attempts=0;
        page.context.setTimeout = cb => cb();
        page.context.fetch = async () => {
            attempts++;
            return {status, json: async () => ({success:false,error:'Temporarily unavailable'})};
        };
        await page.context.pollDeployStatus(job.job_id,job.hosts,NOW);
        assert.ok(attempts > 1);
        assert.deepEqual(page.stored(key), job);
    }
});

test('a newer cron result can retire its own mark without dropping an independent browser mark', async () => {
    const hosts = ['leaf1','leaf2'];
    const p = loadPage({serverCache:{timestamp:NOW-HOUR,pendingDevices:['leaf2'],checkedDevices:hosts}});
    p.context.setDevices(hosts);
    await p.context.applyScanCache();
    assert.deepEqual(p.marks().scan, ['leaf2']);
    p.context.runAnsibleJob = async () => ({success:true, output:diffLog({inSync:1,unreachable:['leaf2'],ran:hosts})});
    await p.context.scanFabric();
    assert.deepEqual(p.marks().scan, ['leaf2']);
    assert.deepEqual(p.stored(SCAN_CACHE).browserMarks, []);
    p.server.cache = {timestamp:NOW+1,pendingDevices:[],checkedDevices:['leaf1']};
    await p.context.applyScanCache();
    assert.deepEqual(p.marks().scan, []);
    const log = diffLog({inSync:2,ran:hosts}).split(recap('leaf2'))[0]+'leaf2 : ok=2 changed=0 unrea';
    assert.deepEqual((await runScan(log,hosts,['leaf2'])).marks().scan, ['leaf2']);
    const single=diffLog({inSync:1,ran:['leaf2']}).split(recap('leaf2'))[0]+'leaf2 : ok=';
    assert.deepEqual((await runScan(single,['leaf2'],['leaf2'])).marks().scan, ['leaf2']);
});

test('late status replies and resumed jobs without start timestamps cannot supersede newer state', async () => {
    const key='fabricDeploy_activeJob', hosts=['leaf1'];
    const p=loadPage({serverCache:{timestamp:NOW-HOUR,pendingDevices:hosts,checkedDevices:hosts}});
    p.context.setDevices(hosts);
    await p.context.applyScanCache();
    p.context.localStorage.setItem(key,JSON.stringify({job_id:'A',hosts}));
    p.context.fetch=async()=>{
        p.context.localStorage.setItem(key,JSON.stringify({job_id:'B',hosts}));
        return {status:200,json:async()=>({success:true,done:true,exit_code:0,output:deployLog({deployed:1},[recap('leaf1')])})};
    };
    p.context.resumeDeployJob();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(p.stored(key).job_id,'B');
    assert.deepEqual(p.marks().scan, hosts);
    assert.equal(p.stored(DEPLOY_CLEARED),undefined);
    const log=deployLog({deployed:1},[recap('leaf1')]).replace(/^.*TOTAL:.*$/m,'');
    p.context.finalizeDeploy({success:true,done:true,exit_code:0},hosts,log,NOW);
    assert.ok(p.output().some(line=>line.includes('missing TOTAL')));
    assert.deepEqual(p.marks().scan, hosts);
});
