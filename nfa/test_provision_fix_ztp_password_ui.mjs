// Quick Settings must not show, lose or re-type the stored ZTP password.
//
// cumulus-ztp.sh now stores the cumulus password as a crypt hash
// ("echo 'cumulus:<hash>' | chpasswd -e"), so the page can no longer read it
// back into the password field. The real functions are run out of
// provision.html against a stub DOM: a blank field has to keep the stored
// line byte for byte (also when the template is regenerated), a typed
// password has to replace either form, and after a save the editor has to
// show what the server stored instead of the clear text that was submitted.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/provision.html', import.meta.url), 'utf8');
const addresses = fs.readFileSync(new URL('../html/css/ip-address.js', import.meta.url), 'utf8');
const shipped = fs.readFileSync(new URL('../html/cumulus-ztp.sh', import.meta.url), 'utf8');
const start = page.indexOf('// ===================== GLOBAL STATE');
const script = page.slice(start, page.indexOf('</script>', start));

// Every "$" of the hash has to survive the page's string handling.
const HASHED_LINE = `echo 'cumulus:$6$saltSALT./012345$${'Qh'.repeat(43)}' | chpasswd -e`;
const BUILT_IN_DEFAULT = page.match(/const pwRaw = [^\n]*\|\| '([^']+)';/)[1];

function savedScript(passwordLine, version = 3) {
    const filled = shipped
        .replace('__TARGET_OS_VERSION__', '5.16.0')
        .replace('__IMAGE_SERVER_IP__', '192.0.2.250')
        .replace('NFA_ZTP_TEMPLATE_VERSION=3', `NFA_ZTP_TEMPLATE_VERSION=${version}`);
    let found = false;
    const replaced = filled.replace(/^(\s*)echo '[^'\n]*' \| chpasswd(?: -e)?$/m,
        (_match, indent) => { found = true; return indent + passwordLine; });
    assert.ok(found, 'the shipped template has no set-password line');
    return replaced;
}

function passwordLines(content) {
    return content.split('\n').filter(line => line.includes('chpasswd')).map(line => line.trim());
}

function harness(content) {
    const elements = new Map();
    const events = [], requests = [], confirmations = [];
    let reply = { success: true };
    function element(id) {
        if (!elements.has(id)) elements.set(id, {
            value: '', checked: false, disabled: false, style: {}, textContent: '', innerHTML: '',
            placeholder: '', dataset: {}, classList: { add() {}, remove() {} },
            focus() {}, click() {}, appendChild() {},
        });
        return elements.get(id);
    }
    const context = vm.createContext({
        document: { getElementById: element, addEventListener() {}, querySelectorAll() { return []; }, querySelector: element, createElement: element },
        window: { addEventListener() {} }, console, setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    });
    vm.runInContext(addresses, context);
    vm.runInContext(script, context);
    context.showToast = (message, kind) => events.push({ message, kind });
    context.showConfirmModal = (title, message, callback) => confirmations.push({ title, message, callback });
    context.apiCall = async (action, payload) => { requests.push({ action, payload }); return reply; };
    vm.runInContext('ztpLoaded = true; ztpRevision = "original";', context);
    // What loadZTPScript does once the script arrived.
    element('ztpEditor').value = content;
    element('ztpEditor').ztpSaved = content;
    context.parseQuickSettings(content);
    return {
        context, element, events, requests, confirmations,
        editor: () => element('ztpEditor').value,
        type(password) { element('ztpPassword').value = password; },
        replyWith(value) { reply = {revision:'saved', ...value}; },
    };
}

test('ONIE rollback remains available after the upgrade worker fails to launch', async () => {
    const h = harness(savedScript(HASHED_LINE));
    const job = {id:'job', complete:true, devices:[], alias_rollback_failed:true};
    h.context.renderUpgradeTable = () => {};
    h.context.attachUpgradeJob(job);
    const cancel = h.element('btnCancelUpgrade');
    assert.equal(cancel.style.display, '');
    assert.equal(cancel.textContent, 'Retry ONIE rollback');
    assert.equal(h.element('btnStartUpgrade').disabled, true);
    h.replyWith({success:true, job:{...job, alias_rollback_failed:false}});
    await h.context.cancelUpgradeJob();
    assert.equal(h.requests.at(-1).action, 'upgrade-cancel');
    assert.equal(h.events.at(-1).kind, 'success');
    assert.equal(cancel.style.display, 'none');
    assert.equal(h.element('btnStartUpgrade').disabled, false);
});

test('image upload shows the ZTP effect before sending bytes and reports the new selection', async () => {
    const active = 'cumulus-linux-5.16.0-mlx-amd64.bin';
    for (const name of [active, active.replace('-mlx-', '-mlnx-')]) {
        const h = harness(savedScript(HASHED_LINE));
        let sent = 0;
        Object.assign(h.context, {
            apiCall: async () => ({success:true, active_image:sent ? name : active, images:[]}),
            fetch: async () => { sent++; return {json:async () => ({success:true})}; },
            FormData: class {append() {}},
            syncZtpImageBinding: async () => {},
        });
        const input = {files:[{name, size:1000}], value:name};
        await h.context.uploadImage(input);
        assert.equal(input.value, '');
        assert.equal(sent, 0);
        const confirm = h.confirmations[0];
        assert.ok(confirm.message.includes(name) && confirm.message.includes(active));
        assert.match(confirm.message, /immediately/);
        await confirm.callback();
        assert.equal(sent, 1);
        assert.ok(h.events.at(-1).message.includes(active + ' → ' + name));
    }
});

test('an image that the server refuses for its name is not uploaded first', async () => {
    const reserved = /'\.', '(onie-installer)'/.exec(fs.readFileSync(new URL('../html/provision-api.sh', import.meta.url), 'utf8'))[1];
    for (const name of ['image (1).bin', '.hidden.bin', reserved + '-x86_64.bin', 'notes.txt']) {
        const h = harness(savedScript(HASHED_LINE));
        h.context.apiCall = async () => assert.fail('nothing is asked');
        await h.context.uploadImage({files: [{name, size: 1000}], value: name});
        assert.equal(h.confirmations.length, 0);
        assert.match(h.events.at(-1).message, /^Rename .* before the upload/);
    }
});

test('an image that the web server would refuse for its size is not uploaded, and the page says where to put it', async () => {
    const nginx = fs.readFileSync(new URL('../etc/nginx/sites-available/nfa', import.meta.url), 'utf8');
    const most = Number(/location = \/provision-api\.sh \{[^}]*client_max_body_size (\d+)m;/.exec(nginx)[1]) * 1048576;
    const name = 'cumulus-linux-5.19.0-mlx-amd64.bin', h = harness(savedScript(HASHED_LINE));
    h.context.apiCall = async () => ({success: true, images: []});
    await h.context.uploadImage({files: [{name, size: most}], value: name});
    assert.match(h.confirmations[0].message, /has 2048 MB.*\/var\/www\/html\/provision-uploads/);
    assert.equal(h.confirmations[0].callback, null);
    await h.context.uploadImage({files: [{name, size: most - 1048576}], value: name});         // the form around it has room
    assert.equal(typeof h.confirmations[1].callback, 'function');
});

test('an upload holds the page while it runs, also when it fails', async () => {
    const name = 'cumulus-linux-5.19.0-mlx-amd64.bin', h = harness(savedScript(HASHED_LINE));
    const running = () => vm.runInContext('imageUploads', h.context);
    let during;
    Object.assign(h.context, { FormData: class { append() {} },
        fetch: async () => { during = running(); throw new Error('no answer'); } });
    await h.context.uploadConfirmedImage({name, size: 1000}, '');
    assert.equal(h.events.at(-1).message, 'Upload failed: no answer');
    assert.deepEqual([during, running()], [1, 0]);
    assert.match(page, /'beforeunload', \(e\) => \{\n {4}if \(imageUploads \|\| unsavedDrafts\(\)\)/);
});

test('saved first-match v3 lookup offers a migration without editing the script', () => {
    const current = savedScript(HASHED_LINE);
    const old = current.replace(/^function find_config_url\(\)\s*\{[\s\S]*?^\}/m,
        'function find_config_url(){\n    for extension in yaml yml; do\n' +
        '        printf \'%s\\n\' "$url"\n        return 0\n    done\n}');
    const h = harness(old);
    assert.equal(h.context.ztpTemplateNeedsUpgrade(old), true);
    assert.equal(h.editor(), old);
    assert.equal(h.context.ztpTemplateNeedsUpgrade(current), false);
    h.context.applyQuickSettings();
    assert.equal(h.confirmations.length, 1);
    assert.equal(h.editor(), old);
    h.confirmations[0].callback();
    assert.match(h.editor(), /Conflicting YAML files/);
    assert.deepEqual(passwordLines(h.editor()), [HASHED_LINE]);
});

test('a saved script that gives a config to every installer gets the check, and keeps what somebody added', async () => {
    const own = '    ntp_server=192.0.2.123   # our own addition';
    const current = savedScript(HASHED_LINE).replace('function init_ztp(){\n', 'function init_ztp(){\n' + own + '\n');
    const old = current.replace(/^ *if \[ -n "\$CONFIG_FILE" \] && ! grep -qx[\s\S]*?^ *fi\n/m, '');
    assert.ok(old.length < current.length && old.includes('-t "$CONFIG_FILE"') && old.includes(own));
    const h = harness(old);
    assert.equal(h.context.ztpTemplateNeedsUpgrade(old), false);
    h.context.applyQuickSettings();
    assert.equal(h.confirmations.length, 0);
    assert.equal(h.editor(), current);
    assert.match(h.events.at(-1).message, /the script repaired, which fails on switches that come with a release before Cumulus 5\.9/);
    // "Use for ZTP" says so before it saves
    const image = harness(old);
    image.replyWith({success: true, content: old, images: []});
    await image.context.useImageForZTP('cumulus-linux-5.19.0-mlx-amd64.bin');
    assert.match(image.confirmations[0].message, /is repaired, which fails on switches that come with a release before Cumulus 5\.9\./);
    await image.confirmations[0].callback();
    const sent = image.requests.find(request => request.payload?.content);
    assert.equal(sent.payload.content, current.replace('CUMULUS_TARGET_RELEASE=5.16.0', 'CUMULUS_TARGET_RELEASE=5.19.0'));
    // The awk of these releases knew no mapping as it was written, in a script of any age
    const before = current.replace(/ *# The awk of Cumulus Linux 5\.0 to 5\.8.*\n/, '').replace('/^[A-Za-z0-9_.:-]+$/', '/^[[:alnum:]_.:-]+$/')
        .replace('/^[A-Za-z0-9][A-Za-z0-9_.-]*$/', '/^[[:alnum:]][[:alnum:]_.-]*$/').replace('/^[ \\t]*(#|$)/', '/^[[:space:]]*(#|$)/');
    assert.equal(before.match(/value ~ \/\^\[\[:alnum:\]|^ *\/\^\[\[:space:\]/gm).length, 3);
    const after = h.context.withOldInstallerCheck(before);
    assert.equal(after, current.replace(/ *# The awk of Cumulus Linux 5\.0 to 5\.8.*\n/, ''));
    // A script that has it is left alone, and so is one without that place
    for (const script of [current, '#!/bin/bash\necho custom\n']) assert.equal(h.context.withOldInstallerCheck(script), script);
});

test('a script saved by an earlier version keeps the login of NFA once it is applied again', async () => {
    const own = '    ntp_server=192.0.2.123   # our own addition';
    const current = savedScript(HASHED_LINE).replace('function init_ztp(){\n', 'function init_ztp(){\n' + own + '\n');
    // As every release up to 0.1.88 wrote it
    const ping = '        ping_until_reachable "$IMAGE_SERVER_PING_TARGET" || return 1\n';
    const old = current.replace(/^function tell_nvue_the_password\(\)[\s\S]*?(?=^function apply_generated_config\(\))/m, '').replace(' ! keep_the_login "$staged" ||', '')
        .replace('    else\n        tell_nvue_the_password\n', '').replace(/(^ *echo "Version mismatch: .*\n)/m, found => found + ping);
    assert.ok(old.length < current.length - 2000 && !/nvue_the_password|keep_the_login/.test(old) && old.includes(own + '\n') && old.includes(ping));
    const h = harness(old);
    assert.match(h.element('ztpPasswordStatus').innerHTML, /puts the factory password back\. Apply to Script, then Save/);
    assert.equal(h.context.ztpTemplateNeedsUpgrade(old), false);
    h.context.applyQuickSettings();
    assert.equal(h.confirmations.length, 0);
    assert.equal(h.editor(), current);
    assert.match(h.events.at(-1).message, /which loses the password of cumulus on Cumulus 5\.9 and later, installs nothing where a firewall drops ping \(unsaved/);
    const image = harness(old);
    image.replyWith({success: true, content: current, images: []});
    await image.context.useImageForZTP('cumulus-linux-5.19.0-mlx-amd64.bin');
    await image.confirmations[0].callback();
    assert.equal(image.requests.find(request => request.payload?.content).payload.content, current.replace('CUMULUS_TARGET_RELEASE=5.16.0', 'CUMULUS_TARGET_RELEASE=5.19.0'));
    assert.doesNotMatch(image.element('ztpPasswordStatus').innerHTML, /factory password/);
    // A script of their own, which may apply its config in another way, stays as it is; the note stands there as well
    const custom = old.replace('! nv config replace "$staged" ||', '! my_own_replace "$staged" ||').replace(ping, '');
    assert.equal(h.context.repairedZtpScript(custom), custom);
    assert.equal(h.context.ztpScriptFaults(custom) + h.context.ztpScriptFaults(current), '');
    assert.match(harness(custom).element('ztpPasswordStatus').innerHTML, /factory password back\. This script has been edited there and NFA cannot repair it: clear the editor, press Apply to Script/);
    h.element('ztpEditor').ztpSaved = custom;
    assert.match(h.context.configLoginNotes({account: ['a.yaml']}), /The ZTP script keeps the account only when it is made anew, for it has been edited\./);
    h.element('ztpEditor').ztpSaved = old;
    assert.match(h.context.configLoginNotes({account: ['a.yaml']}), /The ZTP script keeps the account once it was applied and saved again\./);
});

test('a new model keeps a release that knows it, by one list in the script and beside the target', () => {
    const block = text => text.slice(text.indexOf('# "nvidia,sn5610"'), text.indexOf('function init_ztp(){'));
    const step = text => text.match(/^ *STAYS=[\s\S]*?^ *fi\n/m)[0];
    const own = '    ntp_server=192.0.2.123   # our own addition';
    const current = savedScript(HASHED_LINE).replace('function init_ztp(){\n', 'function init_ztp(){\n' + own + '\n');
    const h = harness(current);
    // The packaged script and the one that the page writes say the same
    const written = h.context.generateZTPTemplate('5.9.3', 'x', '192.0.2.250', '');
    assert.ok(block(shipped).length > 1500);
    assert.deepEqual([block(written), step(written)], [block(shipped), step(shipped)]);
    // A script that was saved before gets it, and keeps what somebody added
    const old = current.replace(block(current), '').replace(step(current), '');
    assert.ok(!old.includes('STAYS') && old.includes(own));
    const saved = harness(old);
    saved.context.applyQuickSettings();
    assert.equal(saved.editor(), current);
    assert.match(saved.events.at(-1).message, /the script repaired, which takes a new model down to a release that does not know it \(unsaved — click Save\)$/);
    // Where somebody has changed the install step NFA cannot put it in. "Applied" was all that the button said
    const changed = harness(old.replace('function init_ztp(){', 'function my_own(){ :; }\nfunction init_ztp () {'));
    changed.context.applyQuickSettings();
    assert.ok(!changed.editor().includes('STAYS'));
    assert.match(changed.events.at(-1).message, /applied to script.*The check of the model is not in it: see the note below the target release$/);
    assert.equal(h.context.ztpScriptFaults(current), '');
    for (const script of ['#!/bin/bash\necho custom\n', old.replace('function init_ztp(){', 'function my_own(){')]) assert.equal(h.context.withModelCheck(script), script);
    // Which models that are stands beside the target
    const note = release => h.context.ztpTargetNote(release);
    assert.equal(note('5.9.3'), 'A new switch that comes with a later release is taken down to 5.9.3. Not a model that needs a later one, SN2201-M (5.11.0), SN5610 (5.13.1), ' +
        "SN6600-LD (5.18.2), and none that is missing in NVIDIA's list of minimum releases: it keeps its release. sudo journalctl -u ztp on the switch " +
        'says why, and whether that release takes a configuration that was written for 5.9.3.');
    assert.match(note('5.0.1'), /later one, SN4410, SN4600, SN4600C, SN4700 \(5\.1\.0\), SN2201 \(5\.2\.0\), SN5600 \(5\.8\.0\)/);
    assert.match(note('5.19.0'), /^A new switch that comes with a later release is taken down to 5\.19\.0, but not a model that is missing in NVIDIA's list of minimum releases: it keeps/);
    assert.deepEqual([note(''), note('__TARGET_OS_VERSION__'), note('5.9')], ['', '', '']);
    h.element('ztpTargetOS').value = '5.10.0';
    h.context.noteZtpTarget();
    assert.match(h.element('ztpTargetNote').textContent, /taken down to 5\.10\.0\./);
    // A script that was saved before does not do that: after an update the note said it all the same
    for (const [script, then] of [[old, /Press Apply to Script, then Save\.$/], [old.replace('function init_ztp(){', 'function my_own(){'), /Press Apply to Script, then Save\.$/],
        [old.replace('if [ "$CUMULUS_TARGET_RELEASE" != "$CUMULUS_CURRENT_RELEASE" ]; then', 'if [[ "$CUMULUS_TARGET_RELEASE" != "$CUMULUS_CURRENT_RELEASE" ]]; then'), /Somebody has changed it there, and NFA cannot add the check: empty the editor/]]) {
        h.element('ztpEditor').ztpSaved = script;
        h.context.noteZtpTarget();
        assert.match(h.element('ztpTargetNote').textContent, /^The saved script takes each new switch with a later release down to its target, also a model/);
        assert.match(h.element('ztpTargetNote').textContent, then);
    }
    for (const [script, then] of [['#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\nnv config replace /tmp/own.yaml\n', /^$/], ['', /taken down to 5\.10\.0\./]]) {
        h.element('ztpEditor').ztpSaved = script;
        h.context.noteZtpTarget();
        assert.match(h.element('ztpTargetNote').textContent, then);
    }
});

test('the free addresses of a pool are counted again after a save and when the tab is opened', async () => {
    const h = harness(savedScript(HASHED_LINE));
    const shown = { outerHTML: h.context.dhcpFreeHtml({ free: 0, addresses: 40 }) };
    assert.match(shown.outerHTML, /#ff9800.*Make the range longer.*>0 of 40 addresses free</);
    assert.doesNotMatch(h.context.dhcpFreeHtml({}), /addresses|Make the range/);
    const card = (net, place) => ({ querySelector: name => name === '[data-free]' ? place : { value: `192.0.2.${net + (name.includes('end') ? 9 : 0)}` } });
    h.context.dhcpPoolCards = () => [card(10, shown)];
    vm.runInContext("_dhcpRevision = 'r2'; apiCall = async () => ({ success: true, revision: answered, pools: [[10, 60], [30, 0], [50, 7]].map(([net, free]) => " +
        "({ range_start: `192.0.2.${net}`, range_end: `192.0.2.${net + 9}`, free, addresses: 100 })) })", h.context);
    h.context.answered = 'r3';      // somebody else has changed the pools: the cards are of another state
    await h.context.countFreeAddresses();
    assert.match(shown.outerHTML, />0 of 40/);
    h.context.answered = 'r2';
    await h.context.countFreeAddresses();
    assert.match(shown.outerHTML, /#888.*>60 of 100 addresses free</);
    // The second card was removed and the range of another one typed anew, and nobody has saved yet: the last one had the number of the second pool
    const last = { outerHTML: '' }, typed = { outerHTML: '' };
    h.context.dhcpPoolCards = () => [card(10, shown), card(50, last), card(70, typed)];
    await h.context.countFreeAddresses();
    assert.match(last.outerHTML, />7 of 100 addresses free</);
    assert.doesNotMatch(typed.outerHTML, /addresses free/);
    assert.match(page, /else countFreeAddresses\(\);/);
    assert.match(page, /await countFreeAddresses\(\);\n\s*showToast\(data\.message \|\| 'DHCP config saved/);
});

test('a config that takes the login of NFA away is named after the upload, the synchronization and before a deployment', async () => {
    const h = harness(savedScript(HASHED_LINE));
    assert.equal(h.context.configLoginNotes(undefined) + h.context.configLoginNotes({}), '');
    const names = ['a', 'b', 'c', 'd', 'e', 'f', 'g'].map(name => `leaf-${name}.yaml`);
    const notes = h.context.configLoginNotes({account: names, key: ['<x>.yaml']}, 'netadmin');
    assert.match(notes, /leaf-a\.yaml, .*leaf-e\.yaml<\/strong> and 2 more: no account under <code>system aaa user<\/code>\. .* deletes netadmin /);
    assert.match(notes, /<strong>&lt;x&gt;\.yaml<\/strong>: keys for netadmin, and that of NFA is not among them/);
    assert.match(h.context.configLoginNotes({other: ['a.yaml'], hidden: ['b.yaml']}), /a\.yaml<\/strong>: accounts under <code>system aaa user<\/code>, and cumulus is not among them\..*b\.yaml<\/strong>: a key of cumulus is <code>\*<\/code>.* NVUE refuses the whole file\./);
    assert.doesNotMatch(notes, /applied and saved again/);
    h.element('ztpEditor').ztpSaved = '#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\n';
    assert.match(h.context.configLoginNotes({account: names}), /The ZTP script keeps the account once it was applied and saved again\./);
    h.context.loadGeneratedConfigs = async () => {};
    h.replyWith({success: true, message: 'Synced 2 config(s) from /x', copied: 2, login_loss: {key: ['leaf-a.yaml']}});
    await h.context.syncGeneratedConfigs();
    assert.match(h.confirmations.at(-1).message, /^Synced 2 config\(s\) from \/x<br><br><strong>leaf-a\.yaml<\/strong>: keys for cumulus/);
    h.replyWith({success: true, message: 'Synced 2 config(s) from /x', copied: 2, login_loss: {}});
    await h.context.syncGeneratedConfigs();
    assert.equal(h.confirmations.length, 1);
    h.context.fetch = async (_url, request) => ({json: async () => ({success: true, login_loss: JSON.parse(request.body).filename === 'leaf-a.yaml' ? ['account'] : []})});
    await h.context.uploadGeneratedConfigs({files: ['leaf-a.yaml', 'leaf-b.yaml'].map(name => ({name, text: async () => 'set: {}'})), value: 'x'});
    assert.match(h.confirmations.at(-1).message, /^2 config\(s\) uploaded\.<br><br><strong>leaf-a\.yaml<\/strong>: no account/);
    h.replyWith({success: true, filename: 'leaf-a.yaml', config_sha256: 'ab', account: 'netadmin', login_loss: ['key', 'password']});
    await h.context.deployGeneratedConfig('leaf-a', '192.0.2.1', '', '');
    assert.match(h.confirmations.at(-1).message, /fully replaced\.<\/span><br><br><strong>leaf-a\.yaml<\/strong>: keys for netadmin.*<br><br><strong>leaf-a\.yaml<\/strong>: no password of netadmin, or <code>\*<\/code>.*, or that of the factory\./);
    h.replyWith({success: true, filename: 'leaf-a.yaml', config_sha256: 'ab', account: 'netadmin', login_loss: []});
    await h.context.deployGeneratedConfig('leaf-a', '192.0.2.1', '', '');
    assert.match(h.confirmations.at(-1).message, /fully replaced\.<\/span>$/);
});

test('a switch whose ZTP script still works has not failed, and a failure names its own reason', () => {
    const { context } = harness(savedScript(HASHED_LINE));
    const device = { ip: '192.0.2.10', device_type: 'provisioned', identity_verified: true, identity_error: 'Verified by MAC' };
    const waits = context.renderPostProvisionBadge({ ...device, ztp_script_runs: true, post_provision: 'failed', post_provision_overall: 'waiting',
        post_provision_error: 'ZTP is still at work', post_provision_actions: { base_config: 'blocked', ztp_disable: 'blocked' } });
    assert.match(waits, /title="ZTP is still at work">ZTP runs</);
    assert.match(context.renderPostProvisionBadge({ ...device, ztp_failed: true, post_provision_overall: 'waiting', post_provision_error: 'The ZTP script has failed', post_provision_actions: {} }),
        /badge-error".*title="The ZTP script has failed">ZTP failed</);
    const failed = { post_provision_overall: 'failed', post_provision_error: 'No answer', post_provision_actions: { ztp_disable: 'failed' } };
    assert.match(context.renderPostProvisionBadge({ ...device, ...failed }), /title="No answer">Failed</);
    assert.match(context.renderPostProvisionBadge({ ...device, ...failed, identity_verified: false, identity_error: 'MAC mismatch' }), /title="MAC mismatch"/);
});

test('a stored hash is reported as set and never put into the field', () => {
    const h = harness(savedScript(HASHED_LINE));
    assert.equal(h.element('ztpPassword').value, '');
    assert.match(h.element('ztpPasswordStatus').innerHTML, /Password is set/);
    assert.match(h.element('ztpPasswordStatus').innerHTML, /hash/);
    assert.match(h.element('ztpPassword').placeholder, /leave blank to keep/);
    assert.equal(h.element('ztpTargetOS').value, '5.16.0');
    assert.equal(h.element('ztpImageServer').value, '192.0.2.250');
});

test('a clear-text password saved by an earlier version is not shown either', () => {
    const h = harness(savedScript("echo 'cumulus:Old$ecret1' | chpasswd"));
    assert.equal(h.element('ztpPassword').value, '');
    assert.match(h.element('ztpPasswordStatus').innerHTML, /clear text/);
    assert.match(h.element('ztpPasswordStatus').innerHTML, /Save the script/);
    assert.doesNotMatch(h.element('ztpPasswordStatus').innerHTML, /Old\$ecret1/);
    assert.match(h.element('ztpPassword').placeholder, /leave blank to keep/);
});

test('a script without a password line keeps the old default-password prompt', () => {
    const h = harness('#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\n# Edit this script from the Provision page\n');
    assert.equal(h.element('ztpPassword').value, '');
    assert.equal(h.element('ztpPassword').placeholder, 'Default password');
    assert.match(h.element('ztpPasswordStatus').innerHTML, /No password line/);
});

test('a previous status is replaced when another script is loaded', () => {
    const h = harness(savedScript(HASHED_LINE));
    h.type('typed but never applied');
    h.context.parseQuickSettings('#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\n');
    assert.equal(h.element('ztpPassword').value, '');
    assert.equal(h.element('ztpPassword').placeholder, 'Default password');
});

test('a blank field keeps the stored hash byte for byte', () => {
    const before = savedScript(HASHED_LINE);
    const h = harness(before);
    assert.equal(h.context.applyQuickSettings(), true);
    assert.equal(h.editor(), before);
    assert.deepEqual(passwordLines(h.editor()), [HASHED_LINE]);
});

test('a blank field keeps a legacy clear-text line for the server to hash on save', () => {
    const legacy = "echo 'cumulus:Old$ecret1' | chpasswd";
    const before = savedScript(legacy);
    const h = harness(before);
    assert.equal(h.context.applyQuickSettings(), true);
    assert.equal(h.editor(), before);
});

test('a typed password replaces a stored hash with the form the server hashes', () => {
    const h = harness(savedScript(HASHED_LINE));
    h.type("N3w $& it's");
    assert.equal(h.context.applyQuickSettings(), true);
    assert.deepEqual(passwordLines(h.editor()), ["echo 'cumulus:N3w $& it'\\''s' | chpasswd"]);
    assert.ok(!h.editor().includes('$6$saltSALT'));
});

test('a typed password replaces a legacy clear-text line as before', () => {
    const h = harness(savedScript("echo 'cumulus:Old$ecret1' | chpasswd"));
    h.type('Fresh1');
    assert.equal(h.context.applyQuickSettings(), true);
    assert.deepEqual(passwordLines(h.editor()), ["echo 'cumulus:Fresh1' | chpasswd"]);
});

test('regenerating a legacy template carries the stored hash over, dollars intact', () => {
    const h = harness(savedScript(HASHED_LINE, 2));
    assert.equal(h.context.applyQuickSettings(), false);
    assert.equal(h.confirmations.length, 1);
    assert.match(h.confirmations[0].message, /password/);
    h.confirmations[0].callback();
    assert.match(h.editor(), /# NFA_ZTP_TEMPLATE_VERSION=3\n/);
    assert.deepEqual(passwordLines(h.editor()), [HASHED_LINE]);
    assert.ok(!h.editor().includes(BUILT_IN_DEFAULT));
    assert.match(h.editor(), /\n {8}echo 'cumulus:\$6\$/);
});

test('the confirmed upgrade path used by "Use for ZTP" keeps the stored hash too', () => {
    const h = harness(savedScript(HASHED_LINE, 2));
    assert.equal(h.context.applyQuickSettings(null, true), true);
    assert.match(h.editor(), /# NFA_ZTP_TEMPLATE_VERSION=3\n/);
    assert.deepEqual(passwordLines(h.editor()), [HASHED_LINE]);
});

test('regenerating a legacy template with a typed password uses the typed one', () => {
    const h = harness(savedScript(HASHED_LINE, 2));
    h.type('Typed1');
    h.context.applyQuickSettings(null, true);
    assert.deepEqual(passwordLines(h.editor()), ["echo 'cumulus:Typed1' | chpasswd"]);
});

test('quick settings edit the active assignment and reset missing values on reload', () => {
    const before = savedScript(HASHED_LINE)
        .replace('CUMULUS_TARGET_RELEASE=', '# CUMULUS_TARGET_RELEASE=5.1\n    CUMULUS_TARGET_RELEASE=')
        .replace(/IMAGE_SERVER_HOSTNAME=\S+/, 'IMAGE_SERVER_HOSTNAME="192.0.2.250"');
    const h = harness(before);
    assert.equal(h.element('ztpImageServer').value, '192.0.2.250');
    h.element('ztpTargetOS').value = '5.16.1';
    assert.equal(h.context.applyQuickSettings(), true);
    assert.match(h.editor(), /# CUMULUS_TARGET_RELEASE=5\.1\n +CUMULUS_TARGET_RELEASE=5\.16\.1/);
    h.context.parseQuickSettings('# custom');
    assert.equal(h.element('ztpImageServer').value, '');
    assert.equal(h.element('ztpTargetOS').value, '');
    assert.equal(h.context.ztpSetting('VAR=x\nVAR=y', 'VAR'), null);
});

test('image selection cannot silently replace a site script', async () => {
    const original = '#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\necho SITE_LOGIC\n';
    const h = harness(original);
    await h.context.useImageForZTP('cumulus-linux-5.16.0-mlx-amd64.bin');
    assert.equal(h.requests.length, 0);
    h.element('ztpTargetOS').value = '5.16.0';
    h.element('ztpImageServer').value = '192.0.2.250';
    assert.equal(h.context.applyQuickSettings(), false);
    assert.match(h.confirmations[0].message, /will be replaced/);
    assert.equal(h.editor(), original);
});

test('a script whose server nobody has set is not called ready for the switches', async () => {
    // "ZTP now uses ..." was the answer, and every new switch stopped at __IMAGE_SERVER_IP__.
    const h = harness(shipped), image = 'cumulus-linux-5.16.0-mlx-amd64.bin';
    assert.deepEqual([h.element('ztpTargetOS').value, h.element('ztpImageServer').value], ['', '']);
    await h.context.useImageForZTP(image);
    assert.match(h.events.at(-1).message, /Enter the image server/);
    // An empty field is no address of an example either.
    for (const [os, server, said] of [['', '192.0.2.250', /Enter the target OS version/], ['5.16.0', '', /Enter the image server/], ['5.16.0', 'a b', /Invalid image server/]]) {
        h.element('ztpTargetOS').value = os;
        h.element('ztpImageServer').value = server;
        assert.equal(h.context.applyQuickSettings(), false);
        assert.match(h.events.at(-1).message, said);
    }
    assert.deepEqual([h.editor(), h.requests.length, h.confirmations.length], [shipped, 0, 0]);
    h.element('ztpImageServer').value = '192.0.2.250';
    assert.equal(h.context.applyQuickSettings(), true);
    assert.match(h.editor(), /IMAGE_SERVER_HOSTNAME=192\.0\.2\.250\n +CUMULUS_TARGET_RELEASE=5\.16\.0\n/);
});

test('a saved script that installs another key than that of NFA says so', () => {
    const own = 'ssh-ed25519 AAAAnew nfa@server', state = key => ({ success: true, public_key: key, key_type: 'ed25519', key_file: 'id_ed25519' });
    for (const [inScript, key, note] of [['ssh-ed25519 AAAAold x', own, /installs another key/], ['', own, /installs no key/],
        ['ssh-ed25519 AAAAnew other comment', own, /^$/], ['ssh-ed25519 AAAAold x', '', /^$/]]) {
        const h = harness(savedScript(HASHED_LINE).replace('KEY=""', () => `KEY="${inScript}"`));
        h.context.showSSHKeyState(state(key));
        assert.match(h.element('ztpKeyNote').textContent, note, inScript);
        // Applied and saved, the note goes.
        h.element('ztpEditor').ztpSaved = savedScript(HASHED_LINE).replace('KEY=""', () => `KEY="${key}"`);
        h.context.syncSavedZtpSettings(h.element('ztpEditor').ztpSaved);
        assert.equal(h.element('ztpKeyNote').textContent, '');
    }
});

test('a script that never had a password still gets the built-in default', () => {
    const h = harness('#!/bin/bash\n# CUMULUS-AUTOPROVISIONING\n# Edit this script from the Provision page\n');
    h.element('ztpTargetOS').value = '5.16.0';
    h.element('ztpImageServer').value = '192.0.2.250';
    assert.equal(h.context.applyQuickSettings(), true);
    // Written in the form the server turns into a hash when the script is saved.
    assert.deepEqual(passwordLines(h.editor()), [`echo 'cumulus:${BUILT_IN_DEFAULT}' | chpasswd`]);
});

test('after a save the editor shows the stored script and the field is cleared', async () => {
    const submitted = savedScript("echo 'cumulus:Typed1' | chpasswd");
    const stored = savedScript(HASHED_LINE);
    const h = harness(savedScript(HASHED_LINE));
    h.type('Typed1');
    h.element('ztpEditor').value = submitted;
    h.replyWith({ success: true, message: 'ZTP script saved', content: stored });
    assert.equal(await h.context.saveZTPScript(), true);
    assert.deepEqual(JSON.parse(JSON.stringify(h.requests)), [{ action: 'save-ztp-script', payload: { content: submitted, revision: 'original' } }]);
    assert.equal(h.editor(), stored);
    assert.ok(!h.editor().includes('Typed1'));
    assert.equal(h.element('ztpPassword').value, '');
    assert.match(h.element('ztpPasswordStatus').innerHTML, /stored as a hash/);
    assert.deepEqual(h.events.at(-1), { message: 'ZTP script saved', kind: 'success' });
});

test('a typed password that was never applied is kept in the field and reported after a save', async () => {
    // Typed in Quick Settings, then the editor's Save without "Apply to Script":
    // the editor still carries the old hash, so that is what the server stores.
    const stored = savedScript(HASHED_LINE);
    const h = harness(stored);
    h.type('BrandNew1');
    h.replyWith({ success: true, message: 'ZTP script saved', content: stored });
    assert.equal(await h.context.saveZTPScript(), true);
    assert.deepEqual(passwordLines(h.requests[0].payload.content), [HASHED_LINE]);
    assert.equal(h.element('ztpPassword').value, 'BrandNew1');
    assert.equal(h.events.length, 1);
    assert.equal(h.events[0].kind, 'error');
    assert.match(h.events[0].message, /typed password was NOT applied/);
    assert.match(h.events[0].message, /Apply to Script/);
    assert.ok(!h.events[0].message.includes('BrandNew1'));
    // Doing what the message says stores the typed password and clears the field.
    assert.equal(h.context.applyQuickSettings(), true);
    assert.deepEqual(passwordLines(h.editor()), ["echo 'cumulus:BrandNew1' | chpasswd"]);
    assert.equal(await h.context.saveZTPScript(), true);
    assert.equal(h.element('ztpPassword').value, '');
    assert.deepEqual(h.events.at(-1), { message: 'ZTP script saved', kind: 'success' });
});

test('a password changed again after "Apply to Script" is not treated as applied', async () => {
    const h = harness(savedScript(HASHED_LINE));
    h.type('First1');
    assert.equal(h.context.applyQuickSettings(), true);
    h.type('Second2');
    h.replyWith({ success: true, message: 'ZTP script saved', content: savedScript(HASHED_LINE) });
    assert.equal(await h.context.saveZTPScript(), true);
    assert.equal(h.element('ztpPassword').value, 'Second2');
    assert.equal(h.events.at(-1).kind, 'error');
    assert.match(h.events.at(-1).message, /NOT applied/);
});

test('apply then save clears the field for quoted passwords and regenerated templates', async () => {
    for (const [version, confirmed] of [[3, false], [2, true]]) {
        const h = harness(savedScript(HASHED_LINE, version));
        h.type("  N3w $& it's  ");
        assert.equal(h.context.applyQuickSettings(null, confirmed), true);
        assert.deepEqual(passwordLines(h.editor()), ["echo 'cumulus:N3w $& it'\\''s' | chpasswd"]);
        h.replyWith({ success: true, message: 'ZTP script saved', content: savedScript(HASHED_LINE) });
        assert.equal(await h.context.saveZTPScript(), true);
        assert.equal(h.element('ztpPassword').value, '');
        assert.deepEqual(h.events.at(-1), { message: 'ZTP script saved', kind: 'success' });
    }
});

test('a save with a blank field reports plain success', async () => {
    const stored = savedScript(HASHED_LINE);
    const h = harness(stored);
    h.replyWith({ success: true, message: 'ZTP script saved', content: stored });
    assert.equal(await h.context.saveZTPScript(), true);
    assert.equal(h.element('ztpPassword').value, '');
    assert.deepEqual(h.events, [{ message: 'ZTP script saved', kind: 'success' }]);
});

test('a failed save leaves the editor and the typed password alone', async () => {
    const submitted = savedScript("echo 'cumulus:Typed1' | chpasswd");
    const h = harness(savedScript(HASHED_LINE));
    h.type('Typed1');
    h.element('ztpEditor').value = submitted;
    h.replyWith({ success: false, error: 'ZTP script was not saved: Could not hash the cumulus password' });
    assert.equal(await h.context.saveZTPScript(), false);
    assert.equal(h.editor(), submitted);
    assert.equal(h.element('ztpPassword').value, 'Typed1');
    assert.match(h.events.at(-1).message, /Could not hash/);
});

test('the stored-line pattern accepts both forms and nothing else', () => {
    const pattern = vm.runInNewContext(script.match(/const ZTP_PASSWORD_LINE = (\/.*\/m);/)[1]);
    assert.ok(pattern.test("    echo 'cumulus:Plain1' | chpasswd"));
    assert.ok(pattern.test(`        ${HASHED_LINE}`));
    assert.ok(!pattern.test("    echo 'root:Plain1' | chpasswd"));
    assert.ok(!pattern.test("    # echo 'cumulus:Plain1' | chpasswd"));
    assert.ok(!pattern.test("    echo 'cumulus:Plain1' | chpasswd -c SHA512"));
});

test('a failed reload preserves the site script and blocks apply and save', async () => {
    const script = savedScript(HASHED_LINE) + '\n# SITE\n';
    for (const failure of [{success:false}, {success:true,ztp_script:{success:false}}]) {
        const h = harness(script);
        h.replyWith(failure);
        await h.context.loadZTPScript();
        assert.equal(h.context.applyQuickSettings(), false);
        assert.equal(await h.context.saveZTPScript(), false);
        assert.equal(h.editor(), script);
        assert.equal(h.requests.some(r => r.action === 'save-ztp-script'), false);
    }
});

test('slow save retains newer edits but advances the revision for the next save', async () => {
    const script = savedScript(HASHED_LINE);
    const h = harness(script);
    h.replyWith({success:true, content:script, revision:'updated'});
    const pending = h.context.saveZTPScript();
    h.element('ztpEditor').value += '\n# NEWER';
    assert.equal(await pending, true);
    assert.match(h.editor(), /NEWER$/);
    await h.context.saveZTPScript();
    assert.equal(h.requests.at(-1).payload.revision, 'updated');
    assert.match(h.requests.at(-1).payload.content, /NEWER$/);
});

test('a late local edit cannot silently revert a server-side image selection', async () => {
    const script = savedScript(HASHED_LINE);
    const h = harness(script);
    h.replyWith({success:true, content:script + '\n# changed image', revision:'updated'});
    const pending = h.context.saveZTPScript('cumulus-linux-5.16.0-site.bin');
    h.element('ztpEditor').value += '\n# NEWER';
    await pending;
    assert.match(h.editor(), /NEWER$/);
    assert.equal(await h.context.saveZTPScript(), false);
    assert.equal(h.requests.length, 1);
});

test('upload and deletion update only the binding line and keep unrelated edits', async () => {
    const old = 'CUMULUS_IMAGE_NAME=""\n', bound = 'CUMULUS_IMAGE_NAME="site.bin"\n';
    for (const [before, after] of [[old, bound], [bound, old]]) {
        const h = harness(before);
        h.element('ztpEditor').ztpSaved = before;
        h.element('ztpEditor').value += '# draft\n';
        h.replyWith({success:true, content:after, revision:'updated'});
        await h.context.syncZtpImageBinding();
        await h.context.saveZTPScript();
        assert.equal(h.requests[1].payload.content, after + '# draft\n');
        assert.equal(h.requests[1].payload.revision, 'updated');
    }
});

test('Use for ZTP selects the exact image even when both candidates have the same release', async () => {
    const h = harness(savedScript(HASHED_LINE));
    const first = 'cumulus-linux-5.16.0-site-a.bin';
    const second = 'cumulus-linux-5.16.0-site-b.bin';
    const images = [first, second].map(name => ({name, version: '5.16.0', served: true}));
    // The server names the file that a release would have, whether it is there or not
    for (const wanted of ['', 'cumulus-linux-5.16-mlx-amd64.bin']) {
        h.context.renderOSImages(images, '5.16', wanted);
        assert.match(h.element('activeZtpTarget').innerHTML, /There is no image of it: a switch that comes with another release stops there/);
    }
    h.context.renderOSImages([{name: 'own-build.bin', version: ''}], '5.16.0', 'own-build.bin');
    assert.doesNotMatch(h.element('activeZtpTarget').innerHTML, /no image/);
    h.context.renderOSImages(images, '5.16.0', '');
    assert.doesNotMatch(h.element('activeZtpTarget').innerHTML, /no image/);
    h.context.renderOSImages(images, '5.16.0', first);
    assert.equal(h.element('imageList').innerHTML.match(/Active ZTP<\/span>/g).length, 1);
    await h.context.useImageForZTP(second);
    await h.confirmations.at(-1).callback();
    const request = h.requests.find(entry => entry.action === 'save-ztp-script');
    assert.equal(request.payload.image_name, second);
    h.context.renderOSImages(images, '5.16.0', second);
    const html = h.element('imageList').innerHTML;
    assert.ok(html.indexOf('Active ZTP</span>') > html.indexOf(second));
    assert.equal(html.match(/Active ZTP<\/span>/g).length, 1);
});

test('saving DHCP pools after changing Discover preserves saved and in-progress discovery settings', async () => {
    const h = harness('');
    const pool = {name:'main', subnet:'10.0.0.0', netmask:'255.255.255.0', gateway:'10.0.0.1'};
    const stored = {success:true, settings_revision:'first', pools:[pool], discovery_range:'10.0.0.10', auto_base_config:true, scan_interval:0};
    const calls = [];
    h.context.apiCall = async (action, body) => {
        calls.push({action, body});
        if (action === 'get-dhcp-config') return {...stored};
        if (action === 'save-post-provision') Object.assign(stored, body);
        return {success:true};
    };
    h.context.applyScanInterval = () => {};
    h.context.renderDHCPPoolCards = () => {};
    h.context.applyDhcpConfigError = () => {};
    h.context.dhcpPoolCards = () => [pool];
    h.context.dhcpPoolField = (card, name) => card[name] || '';
    h.context.finishDhcpServiceOperation = async () => {};
    await h.context.loadDiscoverySettings();
    h.element('discoveryRange').value = '10.0.0.22';
    h.element('autoBaseConfig').checked = false;
    await h.context.saveDiscoverySettings();
    // A second, unsaved edit must survive navigating to the DHCP tab, too.
    h.element('discoveryRange').value = '10.0.0.30';
    await h.context.loadDHCPConfig();
    assert.equal(h.element('discoveryRange').value, '10.0.0.30');
    await h.context.saveDHCPConfig();
    const saved = calls.find(entry => entry.action === 'save-dhcp-config').body;
    assert.deepEqual(Object.keys(saved).sort(), ['interface', 'pools']);
    assert.equal(stored.discovery_range, '10.0.0.22');
    assert.equal(stored.auto_base_config, false);
});

test('Use for ZTP keeps a manually saved host and leaves unrelated Quick Settings drafts untouched', async () => {
    const h = harness(savedScript(HASHED_LINE));
    const saved = h.editor().replace('192.0.2.250', '192.0.2.77');
    h.element('ztpEditor').value = saved;
    h.replyWith({success:true, content:saved});
    await h.context.saveZTPScript();
    assert.equal(h.element('ztpImageServer').value, '192.0.2.77');
    h.element('ztpImageServer').value = '192.0.2.10';
    h.element('ztpSSHKey').value = 'ssh-ed25519 AAABBB test';
    h.type('pending');
    const name = 'cumulus-linux-5.16.1-mlx-amd64.bin';
    const updated = h.context.ztpSetting(saved, 'CUMULUS_TARGET_RELEASE').update('5.16.1');
    h.replyWith({success:true, content:updated});
    await h.context.useImageForZTP(name);
    await h.confirmations.at(-1).callback();
    assert.equal(h.requests[1].payload.content, updated);
    assert.equal(h.requests[1].payload.image_name, name);
    assert.equal(h.element('ztpTargetOS').value, '5.16.1');
    assert.equal(h.element('ztpImageServer').value, '192.0.2.10');
    assert.equal(h.element('ztpPassword').value, 'pending');
});

test('Use for ZTP rejects dirty scripts and restores the saved version on failure', async () => {
    const saved = savedScript(HASHED_LINE), h = harness(saved);
    const name = 'cumulus-linux-5.16.1-mlx-amd64.bin';
    h.element('ztpEditor').value += '# draft\n';
    await h.context.useImageForZTP(name);
    assert.equal(h.confirmations.length, 0);
    h.element('ztpEditor').value = saved;
    await h.context.useImageForZTP(name);
    h.replyWith({success:false, error:'Image unreachable'});
    await h.confirmations.at(-1).callback();
    assert.equal(h.editor(), saved);
    assert.equal(h.element('ztpTargetOS').value, '5.16.0');
});
