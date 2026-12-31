import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, Generate / Diff / Deploy of the selected device. The diff and
// deploy playbooks exit 0 for a switch they could not reach, so the page reads
// the summary box of the run, like Fabric Deploy does: "Synchronized" and
// "Deploy Complete" are said only for a device the run compared or applied.
// A failed Generate or Deploy shows the Ansible output under the one-line
// reason of the backend.

const read = name => fs.readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const page = read('fabric-config.html');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const HOST = 'leaf-a1';
const BOX = title => `╔════════════════════════════════════════════╗\n║ ${title.padEnd(42)} ║\n╚════════════════════════════════════════════╝\n`;
const RECAP = (stats = 'ok=4    changed=0    unreachable=0    failed=0    skipped=0    rescued=0    ignored=1') =>
    '\nPLAY RECAP *********************************************************************\n' +
    'localhost                  : ok=2    changed=0    unreachable=0    failed=0    skipped=0    rescued=0    ignored=0   \n' +
    `\u001b[0;32m${HOST.padEnd(26)}\u001b[0m : ${stats}   \n`;

// The summary of playbooks/diff_switch_configs.yaml, with the colour codes the CGI forces
const diffLog = ({ noChanges = 0, changes = 0, unreachable = 0, noResult = 0 }) =>
    `\u001b[0;32mok: [localhost] => {}\u001b[0m\n\nMSG:\n\n${BOX('CONFIG DIFF SUMMARY:')}\n` +
    `  TOTAL:   1 switches\n  ✓ No changes:   ${noChanges}\n  ✗ With changes:   ${changes}\n` +
    (unreachable ? `  ⚠ Unreachable:   ${unreachable}\n` : '') +
    (noResult ? `  ⚠ No diff result:   ${noResult}\n` : '') +
    (unreachable ? `\n${BOX('UNREACHABLE SWITCHES:')}\n⚠ ${HOST}\n` : '') +
    (noResult ? `\n${BOX('SWITCHES WITHOUT DIFF RESULT:')}\n⚠ ${HOST} (reachable but diff did not complete)\n` : '') +
    (changes ? `\n${BOX('SWITCHES WITH CHANGES:')}\n✗ ${HOST}: 3 changes (+2 -1)\n    - set:\n    + set:\n` : '') +
    RECAP();

// The summary of playbooks/deploy_switch_configs.yaml
const deployLog = ({ deployed = 0, unreachable = 0, failed = 0, names = true, recap = RECAP() }) =>
    `\u001b[0;32mok: [localhost] => {}\u001b[0m\n\nMSG:\n\n${BOX('DEPLOY SUMMARY:')}\n  TOTAL:   1 switches\n  ✓ Deployed:   ${deployed}\n` +
    (failed ? `  ✗ Failed:   ${failed}\n` : '') +
    (unreachable ? `  ⚠ Unreachable:   ${unreachable}\n` : '') +
    '\n  Backups + diff audit logs: backups/20260101-000000/\n' +
    (failed && names ? `\n${BOX('FAILED SWITCHES:')}\n✗ ${HOST}: apply failed\n` : '') +
    (unreachable && names ? `\n${BOX('UNREACHABLE SWITCHES:')}\n⚠ ${HOST}\n` : '') +
    recap;

// The page with HOST selected; answer(action) is the JSON of every request
function loadPage(answer) {
    const elements = {}, calls = [];
    const element = id => elements[id] || (elements[id] = {
        textContent: '', innerHTML: '', className: '', value: '', style: {}, dataset: {},
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {},
    });
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} }, URLSearchParams,
        setTimeout: fn => { fn(); return 0; }, clearTimeout() {},
        window: { location: { search: '' }, addEventListener() {} },
        NFAAuth: { check: async () => false, isAdmin: () => true },
        document: { getElementById: element, addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
            createElement: () => element('new'), body: element('body') },
        fetch: async (url, options = {}) => {
            const action = new URLSearchParams(String(url).split('?')[1]).get('action');
            calls.push([action, options.method || 'GET']);
            return { status: 200, ok: true, json: async () => answer(action) };
        },
    });
    vm.runInContext(script, context);
    vm.runInContext(`selectedDevice = '${HOST}'`, context);
    const modal = () => ({
        title: element('output-modal-title').textContent,
        type: element('output-modal-header').className.replace('output-modal-header ', ''),
        html: String(element('output-modal-content').innerHTML),
        text: String(element('output-modal-content').innerHTML).replace(/<[^>]+>/g, '')
            .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'),
    });
    return { context, calls, run: code => vm.runInContext(code, context), modal };
}

async function diff(reply) {
    const p = loadPage(() => reply);
    await p.run('runDiff()');
    return p.modal();
}

// Deploy as the backend runs it: a detached job, then deploy-status
async function deploy(status) {
    const p = loadPage(action => (action === 'deploy' ? { success: true, started: true, job_id: 'deploy-20260101-000000-1' } : status));
    await p.run(`executeDeployment('${HOST}')`);
    assert.deepEqual(p.calls, [['deploy', 'POST'], ['deploy-status', 'GET']]);
    return p.modal();
}

// Deploy answered in one reply (a backend without deploy jobs)
async function deploySync(reply) {
    const p = loadPage(() => reply);
    await p.run(`executeDeployment('${HOST}')`);
    return p.modal();
}

async function generate(reply) {
    const p = loadPage(() => reply);
    await p.run('runGenerate()');
    return p.modal();
}

const done = (output, extra = {}) => ({ success: true, done: true, exit_code: 0, total_len: output.length, output, ...extra });

// ---- Diff ------------------------------------------------------------------------

test('Diff: an unreachable device is not called synchronized', async () => {
    const modal = await diff({ success: true, output: diffLog({ unreachable: 1 }) });
    assert.equal(modal.title, `Not Checked - ${HOST}`);
    assert.equal(modal.type, 'warning');
    assert.ok(modal.text.startsWith(`${HOST} was unreachable, so its running configuration was not compared. ` +
        'It is NOT known to be synchronized. Run Diff again once it is reachable.\n\n'), modal.text.slice(0, 200));
    // the log of the run follows the explanation
    assert.match(modal.text, /UNREACHABLE SWITCHES:/);
    assert.doesNotMatch(modal.title + modal.text, /Synchronized|No Changes/);
});

test('Diff: a device without a diff result is not called synchronized', async () => {
    const modal = await diff({ success: true, output: diffLog({ noResult: 1 }) });
    assert.equal(modal.title, `Not Checked - ${HOST}`);
    assert.equal(modal.type, 'warning');
    assert.ok(modal.text.startsWith(`${HOST} answered but the diff did not complete, so its running configuration was not compared. ` +
        'It is NOT known to be synchronized. Check the log below.\n\n'), modal.text.slice(0, 200));
    assert.match(modal.text, /SWITCHES WITHOUT DIFF RESULT:/);
    assert.doesNotMatch(modal.title + modal.text, /Synchronized|No Changes/);
});

test('Diff: a run without a summary box says nothing about the device', async () => {
    for (const output of [RECAP(), '', 'With changes: 0\n' + RECAP()]) {
        const modal = await diff({ success: true, output });
        assert.equal(modal.title, `Diff Finished - ${HOST}`);
        assert.equal(modal.type, 'warning');
        assert.ok(modal.text.startsWith('The diff finished but printed no summary this page can read, so it does not say ' +
            `whether ${HOST} is synchronized. Check the log below.\n\n`), modal.text.slice(0, 200));
        assert.doesNotMatch(modal.title + modal.text, /Synchronized|No Changes/);
    }
});

test('Diff: a compared device without changes is synchronized', async () => {
    const modal = await diff({ success: true, output: diffLog({ noChanges: 1 }) });
    assert.equal(modal.title, `Synchronized - ${HOST}`);
    assert.equal(modal.type, 'success');
    assert.match(modal.text, /No Changes - Synchronized/);
});

test('Diff: a compared device with changes shows them', async () => {
    const modal = await diff({ success: true, output: diffLog({ changes: 1 }) });
    assert.equal(modal.title, `Changes Detected - ${HOST}`);
    assert.equal(modal.type, 'warning');
    assert.match(modal.text, /Pending Changes: 3/);
    assert.match(modal.text, new RegExp(`${HOST}: 3 change\\(s\\) \\(\\+2 -1\\)`));
    assert.doesNotMatch(modal.text, /CONFIG DIFF SUMMARY/);
});

test('Diff: the short form of the README shows the number of changes and the log with the changed lines', async () => {
    const lines = `TASK [Show the difference]\n${HOST}\n-  description: old\n+  description: new <b>\n`;
    const modal = await diff({ success: true, output: lines + diffLog({ changes: 1 }).replace(/: 3 changes .*\n.*\n.*\n/, ': 63 changes\n') });
    assert.equal(modal.title, `Changes Detected - ${HOST}`);
    assert.match(modal.text, /Pending Changes: 63/);
    assert.match(modal.text, /\+  description: new <b>/);
});

// ---- A change that Generate has not seen -------------------------------------------

const OLD = 'older than the variables or templates it is made of: the latest changes are not in it. Run Generate first.';
const valid = { valid: true, files: [], summary: { total_files: 1, valid_files: 1, invalid_files: 0, total_errors: 0, total_warnings: 0 } };
const state = names => ({ success: true, valid: true, generate_state: { stale_devices: names, missing_devices: [], needs_generate: names.length > 0 }, result: valid });

test('Validate and Diff of an old file do not say that all is well', async () => {
    for (const [names, titles, type] of [[[HOST], ['Old File Validated', `Old File Compared - ${HOST}`], 'warning'], [['leaf-b2'], ['Validation Passed', `Synchronized - ${HOST}`], 'success']]) {
        const p = loadPage(action => action === 'validate' ? state(names) : { success: true, output: diffLog({ noChanges: 1 }) });
        for (const [i, run] of ['runValidate()', 'runDiff()'].entries()) {
            await p.run(run);
            assert.deepEqual([p.modal().title, p.modal().type, p.modal().text.includes(OLD)], [titles[i], type, type === 'warning']);
        }
    }
});

test('Deploy asks about an old file, and about one that is not there', async () => {
    for (const [answer, title, note] of [
        [state([HOST]), 'Deploy an Old File?', OLD],
        [{ success: false, needs_generate: true, error: 'Generated config directory not found.' }, 'Deploy an Old File?', `${HOST} has no generated file yet. Run Generate first.`],
        [state([]), 'Confirm Deploy', ''], [{ success: false, error: 'busy' }, 'Confirm Deploy', '']]) {
        const p = loadPage(() => answer);
        await p.run('runDeploy()');
        const question = p.run("document.getElementById('confirm-modal-message').innerHTML").replace(/<[^>]+>/g, '');
        assert.equal(p.run("document.getElementById('confirm-modal-title').textContent"), title);
        assert.ok(question.includes(note) && question.includes('Are you sure you want to deploy'), question);
        assert.equal(question.startsWith('Are you sure'), !note);
        assert.deepEqual(p.calls, [['validate', 'GET']], 'nothing is deployed before the answer');
    }
});

test('Deploy says that somebody has generated again since the Diff', async () => {
    let now = 'aa';
    const p = loadPage(action => action === 'validate' ? { ...state([]), generate_state: { stale_devices: [], missing_devices: [], generated: { [HOST]: now } } }
        : { success: true, output: diffLog({ noChanges: 1 }) });
    const asked = async () => { await p.run('runDeploy()'); return p.run("document.getElementById('confirm-modal-message').innerHTML"); };
    assert.doesNotMatch(await asked(), /Generated again/);      // no Diff yet
    await p.run('runDiff()');
    assert.doesNotMatch(await asked(), /Generated again/);
    now = 'bb';
    assert.match(await asked(), /Generated again since your Diff, with other content\. Run <strong>Diff<\/strong> to see what is sent\./);
});

test('Diff: a failed run is Diff Failed with its output', async () => {
    const modal = await diff({ success: false, output: 'fatal: [leaf-a1]: FAILED!', error: 'Diff failed with exit code 2' });
    assert.equal(modal.title, 'Diff Failed');
    assert.equal(modal.type, 'error');
    assert.equal(modal.text, 'fatal: [leaf-a1]: FAILED!');
});

test('Diff: the device name in the summary is shown as text', async () => {
    const p = loadPage(() => ({}));
    const name = '<img src=x onerror=alert(1)>';
    p.context.showDiffSummaryModal(`${BOX('SWITCHES WITH CHANGES:')}\n✗ <b>x</b>: 1 changes (+1 -0)\n    + set:\n`, 1, name);
    assert.doesNotMatch(p.modal().html, /<img|<b>/);
    assert.ok(p.modal().html.includes('&lt;img src=x onerror=alert(1)&gt;'), p.modal().html);
    assert.ok(p.modal().html.includes('✗ &lt;b&gt;x&lt;/b&gt;: 1 change(s) (+1 -0)'), p.modal().html);
});

// ---- Deploy ----------------------------------------------------------------------

test('Deploy: exit code 0 with the device unreachable is not Deploy Complete', async () => {
    const modal = await deploy(done(deployLog({ unreachable: 1 })));
    assert.equal(modal.title, `Not Deployed - ${HOST}`);
    assert.equal(modal.type, 'error');
    assert.ok(modal.text.startsWith(`${HOST} was unreachable: nothing was deployed and it still runs its previous configuration. ` +
        'Run Deploy again once it is reachable.\n\n'), modal.text.slice(0, 200));
    assert.match(modal.text, /UNREACHABLE SWITCHES:/);
    assert.doesNotMatch(modal.title + modal.text, /Deploy Complete|deployed successfully/);
});

test('Deploy: exit code 0 without a readable deploy summary is not Deploy Complete', async () => {
    // no box at all, no output, and boxes that do not add up: a count without its
    // names, and "Deployed: 0" over a recap that ends clean for the device
    for (const output of [RECAP(), '', deployLog({ unreachable: 1, names: false }), deployLog({ deployed: 0 })]) {
        const modal = await deploy(done(output));
        assert.equal(modal.title, `Deploy Finished - ${HOST}`);
        assert.equal(modal.type, 'warning');
        assert.ok(modal.text.startsWith('The run ended with exit code 0 but printed no deploy summary this page can read, ' +
            `so it does not say whether ${HOST} was deployed. Check the log below, then run Diff.\n\n`), modal.text.slice(0, 200));
    }
});

test('Deploy: a device the summary reports as deployed is Deploy Complete', async () => {
    const output = deployLog({ deployed: 1 });
    const modal = await deploy(done(output));
    assert.equal(modal.title, `Deploy Complete - ${HOST}`);
    assert.equal(modal.type, 'success');
    // the log alone, as before
    assert.equal(modal.text, output.replace(/\u001b\[[0-9;]*m/g, ''));
});

test('Deploy: a device the summary lists as failed is Deploy Failed', async () => {
    const modal = await deploy(done(deployLog({ failed: 1 })));
    assert.equal(modal.title, `Deploy Failed - ${HOST}`);
    assert.equal(modal.type, 'error');
    assert.ok(modal.text.startsWith(`The deploy summary lists ${HOST} as failed. See FAILED SWITCHES in the log below.\n\n`),
        modal.text.slice(0, 200));
});

test('Deploy: a device the summary does not report as deployed is not Deploy Complete', async () => {
    // the count alone does not make this device applied: its recap line is missing, or reports a failed task
    for (const output of [deployLog({ deployed: 1, recap: '' }),
        deployLog({ deployed: 1, recap: RECAP('ok=4    changed=0    unreachable=0    failed=1') })]) {
        const modal = await deploy(done(output));
        assert.equal(modal.title, `Deploy Finished - ${HOST}`);
        assert.equal(modal.type, 'warning');
        assert.ok(modal.text.startsWith(`The deploy summary does not report ${HOST} as deployed. Check the log below, then run Diff.\n\n`),
            modal.text.slice(0, 200));
    }
});

test('Deploy: a failed job is Deploy Failed and shows the reason and the Ansible output', async () => {
    const modal = await deploy({ success: false, done: true, exit_code: 2, total_len: 99, error: 'Deploy failed with exit code 2',
        output: 'fatal: [leaf-a1]: FAILED! => {\nMSG:\nPre-flight validation failed (rc=1).' });
    assert.equal(modal.title, `Deploy Failed - ${HOST}`);
    assert.equal(modal.type, 'error');
    assert.equal(modal.text, 'Deploy failed with exit code 2\n\nfatal: [leaf-a1]: FAILED! => {\nMSG:\nPre-flight validation failed (rc=1).');
});

test('Deploy: a result answered in one reply is read the same way', async () => {
    let modal = await deploySync({ success: true, output: deployLog({ unreachable: 1 }) });
    assert.equal(modal.title, `Not Deployed - ${HOST}`);
    assert.equal(modal.type, 'error');

    modal = await deploySync({ success: true, output: deployLog({ deployed: 1 }) });
    assert.equal(modal.title, `Deploy Complete - ${HOST}`);
    assert.equal(modal.type, 'success');

    modal = await deploySync({ success: false, error: 'Deploy failed with exit code 2', output: 'fatal: [leaf-a1]: FAILED!' });
    assert.equal(modal.title, `Deploy Failed - ${HOST}`);
    assert.equal(modal.text, 'Deploy failed with exit code 2\n\nfatal: [leaf-a1]: FAILED!');
});

// ---- failure text ------------------------------------------------------------------

test('Generate: a failed run shows the reason and the Ansible output that names the cause', async () => {
    const cause = 'Task failed: svi_ports.j2: vlan 200 (profile VLAN_A_200) has even_ip/odd_ip but the side of the pair ' +
        'this switch is on cannot be decided: evpn_mh.df_preference 50000 is neither 40000 (even_ip) nor 10000 (odd_ip)';
    const modal = await generate({ success: false, error: 'Generate failed with exit code 2',
        output: `PLAY [Generate Switch Configs] ***\n\u001b[0;31mfatal: [leaf-a1 -> localhost]: FAILED! => {\u001b[0m\n${cause}\nPLAY RECAP ***` });
    assert.equal(modal.title, 'Generate Failed');
    assert.equal(modal.type, 'error');
    assert.ok(modal.text.startsWith('Generate failed with exit code 2\n\nPLAY [Generate Switch Configs]'), modal.text);
    assert.ok(modal.text.includes(cause), modal.text);
});

test('a failure with only one of the two texts shows that one, and without any the fallback', async () => {
    const locked = 'Another config edit, deploy, diff, or generate is already running. Try again shortly.';
    assert.equal((await generate({ success: false, locked: true, error: locked })).text, locked);
    assert.equal((await generate({ success: false, output: 'X' })).text, 'X');
    assert.equal((await generate({ success: false })).text, 'Unknown error');
    assert.equal((await deploy({ success: false, done: true, exit_code: 3 })).text, 'Deploy failed (exit 3)');
    assert.equal((await deploySync({ success: false })).text, 'Unknown error');
    // a lock held by another run is not a failed deploy
    const busy = await deploySync({ success: false, locked: true, error: locked });
    assert.deepEqual([busy.title, busy.type, busy.text], ['Busy', 'warning', locked]);
});

test('the Ansible output of a failure is shown as text', async () => {
    for (const modal of [
        await generate({ success: false, error: 'Generate failed with exit code 2', output: '<img src=x onerror=1>' }),
        await deploy({ success: false, done: true, exit_code: 2, error: 'Deploy failed with exit code 2', output: '<img src=x onerror=1>' }),
        await deploy(done('<img src=x onerror=1>')),
        await diff({ success: true, output: '<img src=x onerror=1>' }),
    ]) {
        assert.ok(modal.html.includes('&lt;img src=x onerror=1&gt;'), modal.html);
        assert.doesNotMatch(modal.html, /<img/);
    }
});

// ---- the same reading as Fabric Deploy -----------------------------------------------

function pageFunction(source, name) {
    const match = source.match(new RegExp('function ' + name + '\\('));
    assert.ok(match, 'function not found: ' + name);
    let depth = 0, end = source.indexOf('{', source.indexOf(')', match.index));
    for (; end < source.length; end++) {
        if (source[end] === '{') depth++;
        else if (source[end] === '}' && --depth === 0) break;
    }
    return source.slice(match.index, end + 1);
}

test('older summaries that count or list other devices still give the result of this one', async () => {
    // TOTAL without the unreachable device on top of it.
    let modal = await diff({ success: true, output: diffLog({ unreachable: 1 }).replace('TOTAL:   1', 'TOTAL:   0') });
    assert.equal(modal.title, `Not Checked - ${HOST}`);
    // The whole group: the devices this run was not sent to are listed as unreachable.
    const group = (log, counted) => log.replace('TOTAL:   1', 'TOTAL:   3')
        .replace(counted, `$&\n  ⚠ Unreachable:   2`)
        .replace('PLAY RECAP', '║ UNREACHABLE SWITCHES:                      ║\n⚠ other-1\n⚠ other-2\n\nPLAY RECAP');
    modal = await diff({ success: true, output: group(diffLog({ noChanges: 1 }), /With changes: +0/) });
    assert.equal(modal.type, 'success');
    modal = await deploy(done(group(deployLog({ deployed: 1 }), /Deployed: +1/)));
    assert.equal(modal.title, `Deploy Complete - ${HOST}`);
});

test('a single switch cannot be confirmed by a conflicting summary or an incomplete recap', async () => {
    const clean = diffLog({ noChanges: 1 });
    const applied = deployLog({ deployed: 1 });
    const skipped = RECAP('ok=0 changed=0 unreachable=0 failed=0 skipped=8');
    const extra = '\nother : ok=3 changed=0 unreachable=0 failed=0\n';
    const conflict = '\n' + HOST + ' : ok=0 changed=0 unreachable=0 failed=0 skipped=8\n';
    const nextTask = '\nTASK [second summary] *********************\n';
    for (const output of [clean + extra, clean + conflict, clean + nextTask + diffLog({ changes: 1 }), clean.replace(RECAP(), skipped),
        clean.replace('failed=0    skipped=0    rescued=0    ignored=1', 'failed=1'),
        clean.replace('TOTAL:   1', 'TOTAL:   2'), clean.replace(HOST, 'other')]) {
        const modal = await diff({ success: true, output });
        assert.equal(modal.title, `Diff Finished - ${HOST}`);
        assert.equal(modal.type, 'warning');
    }
    for (const output of [applied + extra, applied + conflict, applied + nextTask + deployLog({ failed: 1 }), applied.replace(RECAP(), skipped),
        applied.replace('TOTAL:   1', 'TOTAL:   2'), deployLog({ failed: 1 }).replace(HOST, 'other')]) {
        const modal = await deploy(done(output));
        assert.equal(modal.title, `Deploy Finished - ${HOST}`);
        assert.equal(modal.type, 'warning');
    }
});

test('the summary of a run is read like Fabric Deploy reads it', () => {
    const parsers = (source, names) => {
        const context = vm.createContext({});
        vm.runInContext(names.map(name => pageFunction(source, name)).join('\n'), context);
        return context;
    };
    const names = ['parseRunSummary', 'parseDiffOutcome', 'parseRecapCleanHosts', 'parseDeployOutcome'];
    const config = parsers(page, names);
    const deployPage = parsers(read('fabric-deploy.html'), ['parseAnsiOutput', ...names]);

    const diffLogs = [diffLog({ noChanges: 1 }), diffLog({ changes: 1 }), diffLog({ unreachable: 1 }), diffLog({ noResult: 1 }), RECAP(), ''];
    for (const log of diffLogs) {
        const [here, there] = [config.parseDiffOutcome(log), deployPage.parseDiffOutcome(log)];
        assert.equal(here === null, there === null);
        if (!here) continue;
        for (const key of ['changes', 'unreachableCount', 'noResultCount']) assert.equal(here[key], there[key], key);
    }
    const deployLogs = [deployLog({ deployed: 1 }), deployLog({ unreachable: 1 }), deployLog({ failed: 1 }),
        deployLog({ unreachable: 1, names: false }), deployLog({ deployed: 1, recap: '' }),
        deployLog({ deployed: 1, recap: RECAP('ok=0 changed=0 unreachable=0 failed=0 skipped=8') }),
        deployLog({ deployed: 1 }).replace('TOTAL:   1', 'TOTAL:   2'),
        deployLog({ deployed: 1 }) + '\nother : ok=3 changed=0 unreachable=0 failed=0\n',
        deployLog({ deployed: 1 }) + '\n' + HOST + ' : ok=0 changed=0 unreachable=0 failed=0 skipped=8\n',
        deployLog({ failed: 1 }).replace(HOST, 'other'), RECAP(), ''];
    for (const log of deployLogs) {
        const [here, there] = [config.parseDeployOutcome(log, [HOST]), deployPage.parseDeployOutcome(log, [HOST])];
        for (const key of ['summary', 'applied', 'failed', 'unreachable']) {
            assert.deepEqual(JSON.parse(JSON.stringify(here[key])), JSON.parse(JSON.stringify(there[key])), key);
        }
    }
});
