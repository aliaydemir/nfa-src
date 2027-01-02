import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/provision.html', import.meta.url), 'utf8');
const addresses = fs.readFileSync(new URL('../html/css/ip-address.js', import.meta.url), 'utf8');
const csvFile = fs.readFileSync(new URL('../html/css/csv-file.js', import.meta.url), 'utf8');
const start = page.indexOf('// ===================== GLOBAL STATE');
const script = page.slice(start, page.indexOf('</script>', start));
const utils = {};
vm.runInNewContext(addresses, utils);
const IP = utils.NFAIP;

function harness(bindings = []) {
    const elements = new Map();
    const events = [], requests = [], confirmations = [], blobs = [];
    function element(id) {
        if (!elements.has(id)) elements.set(id, {
            value: '', checked: false, disabled: false, style: {}, textContent: '', innerHTML: '', dataset: {},
            classList: { add() {}, remove() {} }, focus() {}, click() {}, appendChild() {},
        });
        return elements.get(id);
    }
    const context = vm.createContext({
        document: { getElementById: element, addEventListener() {}, querySelectorAll() { return []; }, querySelector: element, createElement: element },
        window: { addEventListener() {} }, console, setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
        nfaCSV: (text) => new Blob([text]), URL: { createObjectURL(blob) { blobs.push(blob); return 'blob:test'; }, revokeObjectURL() {} },
    });
    vm.runInContext(addresses, context);
    vm.runInContext(script, context);
    context.showToast = (message, kind) => events.push({ message, kind });
    context.showConfirmModal = (title, message, callback) => confirmations.push({ title, message, callback });
    context.apiCall = async (action, payload) => { requests.push({ action, payload }); return { success: true, dhcp_changed: false }; };
    context.loadKnownRoles = () => {};
    vm.runInContext(`allBindings = ${JSON.stringify(bindings)}; inventoryLoaded = true;`, context);
    return {
        context, element, events, requests, confirmations, blobs,
        run: code => vm.runInContext(code, context),
        state: () => JSON.parse(vm.runInContext('JSON.stringify(allBindings)', context)),
        setDiscovered: devices => vm.runInContext(`allDiscovered = ${JSON.stringify(devices)};`, context),
        edit(values) { for (const [key, value] of Object.entries(values)) element('modal' + key).value = value; context.saveBinding(); },
        import(text) { element('bulkImportText').value = text; context.applyBulkImport(); },
    };
}

test('canonical IPv6 supports compression, dotted embedded IPv4 and first longest zero run', () => {
    assert.equal(IP.parse('2001:0DB8:0000:0000:0000:0000:0000:0010').canonical, '2001:db8::10');
    assert.equal(IP.parse('0:0:0:0:0:ffff:c000:201').canonical, '::ffff:192.0.2.1');
    assert.equal(IP.parse('::ffff:192.0.2.1').canonical, '::ffff:192.0.2.1');
    assert.equal(IP.parse('2001:0:0:1:0:0:1:1').canonical, '2001::1:0:0:1:1');
    assert.equal(IP.parse('2001:db8:1:2:3:4:5:0').canonical, '2001:db8:1:2:3:4:5:0');
    assert.equal(IP.parse('192.0.2.200').canonical, '192.0.2.200');
});

test('invalid literals are rejected instead of mistaken for hostnames', () => {
    for (const value of ['2001:::1', '2001::db8::1', '12345::1', '1:2:3:4:5:6:7', '1:2:3:4:5:6:7:8::', '::ffff:192.0.2.999', '[2001:db8::1]', '192.0.2.999', '192.0.02.1', 'leaf-1', '::1%']) {
        assert.equal(IP.parse(value), null, value);
    }
});

test('link-local requires a scope and scope spelling participates in device identity', () => {
    assert.equal(IP.parse('fe80::1'), null);
    assert.equal(IP.parse('febf::1'), null);
    assert.equal(IP.parse('fe80:0:0:0:0:0:0:1%en-1').canonical, 'fe80::1%en-1');
    assert.equal(IP.parse('fe80::1%2').canonical, 'fe80::1%2');
    assert.notEqual(IP.key('fe80::1%eth0'), IP.key('fe80::1%eth1'));
    assert.notEqual(IP.key('fe80::1%Eth0'), IP.key('fe80::1%eth0'));
    for (const value of ['fe80::1%-x', 'fe80::1%eth0%eth1', 'fe80::1%eth 0', '192.0.2.1%eth0']) assert.equal(IP.parse(value), null);
});

test('numeric address ordering works across IPv4, IPv6 and equivalent spellings', () => {
    const values = ['2001:db8::10', '192.0.2.200', '2001:db8::2', '192.0.2.9', '::1'];
    assert.deepEqual(values.sort(IP.compare), ['192.0.2.9', '192.0.2.200', '::1', '2001:db8::2', '2001:db8::10']);
    assert.equal(IP.compare('2001:0db8:0:0:0:0:0:1', '2001:db8::1'), 0);
});

test('discovery accepts bounded mixed families and scopes while rejecting huge networks before expansion', () => {
    for (const value of ['192.0.2.10-192.0.2.20,2001:db8::1-2001:db8::10', '2001:db8::/120', 'fe80::%en-1/126', 'fe80::1%en-1-fe80::a%en-1', '192.0.2.0/31,2001:db8::/127', 'fe80::1%en-1']) {
        assert.equal(IP.discoveryError(value), '', value);
    }
    for (const value of ['2001:db8::/64', '192.0.0.0/16', '2001:db8::1-2001:db8::ffff']) assert.match(IP.discoveryError(value), /1,500/);
    for (const value of ['fe80::1', 'fe80::1%eth0-fe80::2%eth1', '192.0.2.1-2001:db8::1', '2001:db8::5-2001:db8::1', '2001:db8::/129', '192.0.2.1-20']) assert.ok(IP.discoveryError(value), value);
    assert.equal(IP.discoveryError('2001:db8::/126', 3), '');
    assert.ok(IP.discoveryError('2001:db8::/126', 2));
    for (const value of ['::', '0.0.0.0', 'ff02::1%eth0', '224.0.0.1', 'ff02::%eth0/120', '223.255.255.255-224.0.0.1']) assert.match(IP.discoveryError(value), /unicast/);
});

test('private-range warning applies only to IPv4, including when IPv6 embeds dotted octets', () => {
    const h = harness();
    assert.equal(h.context.checkPrivateRange('::ffff:192.0.2.1'), '');
    assert.equal(h.context.checkPrivateRange('2001:db8::/120'), '');
    assert.equal(h.context.checkPrivateRange('192.168.0.0/24'), '');
    assert.match(h.context.checkPrivateRange('92.168.0.1-92.168.0.3'), /not a private IP/);
});

test('Inventory form rejects reserved hostnames and DNS aliases of existing devices', () => {
    for (const name of ['LEAF.lab.', 'created.', 'Device-Name', 'summary', 'SUMMARY.', 'leaf..lab']) {
        const h = harness([{hostname: 'leaf.lab', ip: '2001:db8::1'}]);
        h.edit({Hostname: name, IP: '2001:db8::2'});
        assert.equal(h.state().length, 1);
        assert.equal(h.events.at(-1).kind, 'error');
    }
});

test('bulk CSV and compact IPv6 lines normalize addresses without enabling DHCP', () => {
    const h = harness();
    const parsed = h.context.parseBulkText('Hostname,MAC,IP,Serial,Role\nv6,aa:bb:cc:dd:ee:01,2001:0DB8:0:0:0:0:0:1,,leaf\nv4,aa:bb:cc:dd:ee:02,192.0.2.2,,leaf\nlink fe80::1%eth0');
    assert.equal(parsed.errors.length, 0);
    assert.equal(parsed.entries[0].ip, '2001:db8::1');
    assert.equal(parsed.entries[0].dhcp, false);
    assert.equal(parsed.entries[1].dhcp, true);
    assert.equal(parsed.entries[2].ip, 'fe80::1%eth0');
    assert.equal(parsed.entries[2].dhcp, false);
});

test('bulk lines separated with semicolons, as Excel writes a CSV with a decimal comma', () => {
    const h = harness();
    const parsed = h.context.parseBulkText([
        'Hostname;MAC;IP;Serial;Role;DHCP;Disabled',
        'leaf-1;AA:BB:CC:DD:EE:01;192.0.2.1;"a;""b""";leaf;false;',
        'leaf-2;;192.0.2.2;a,b;;;',
        'leaf-3\taa:bb:cc:dd:ee:03\t192.0.2.3\ta,b;c\tleaf'].join('\n'));
    assert.deepEqual([...parsed.errors], []);
    assert.deepEqual([...parsed.entries].map(row => [row.hostname, row.mac, row.ip, row.serial, row.role, row.dhcp].join('|')), [
        'leaf-1|aa:bb:cc:dd:ee:01|192.0.2.1|a;"b"|leaf|false',
        'leaf-2|-|192.0.2.2|a,b||false',
        'leaf-3|aa:bb:cc:dd:ee:03|192.0.2.3|a,b;c|leaf|true']);
});

test('bulk lines are read by the sign behind the hostname, not by one further on', () => {
    const h = harness(), mac = 'aa:bb:cc:dd:ee:01', want = `leaf-1|${mac}|192.0.2.1`;
    for (const [line, serial] of [
        [`\tleaf-1,${mac},192.0.2.1,SN1,leaf`, 'SN1'],
        [`leaf-1\t, ${mac}\t, 192.0.2.1\t, SN1\t, leaf`, 'SN1'],
        [`leaf-1 ${mac} 192.0.2.1 SN;1 leaf`, 'SN;1'],
        [`leaf-1  ${mac}  192.0.2.1  SN1  leaf`, 'SN1'],
        [`"leaf-1";${mac};192.0.2.1;SN1;leaf`, 'SN1'],
    ]) {
        const parsed = h.context.parseBulkText(line);
        assert.deepEqual([...parsed.errors], [], line);
        assert.deepEqual([...parsed.entries].map(row => [row.hostname, row.mac, row.ip, row.serial, row.role].join('|')), [`${want}|${serial}|leaf`], line);
    }
});

test('CSV preserves DHCP selection, including static IPv4 with a MAC and legacy imports', async () => {
    const row = {hostname: 'leaf', mac: 'aa:bb:cc:dd:ee:01', ip: '192.0.2.1', serial: 'a,"b"', role: 'leaf', dhcp: false};
    const h = harness([row]);
    h.context.downloadBindingsCSV();
    const csv = await h.blobs[0].text();
    assert.match(csv, /Role,DHCP,Disabled\n/);
    for (const target of [h, harness()]) {
        target.import(csv);
        assert.equal(target.state()[0].dhcp, false);
        assert.equal(target.state()[0].serial, row.serial);
        target.import('leaf,aa:bb:cc:dd:ee:01,192.0.2.1,,leaf');
        assert.equal(target.state()[0].dhcp, false);
        target.import('leaf,aa:bb:cc:dd:ee:01,192.0.2.1,,leaf,true');
        assert.equal(target.state()[0].dhcp, true);
        target.import('leaf,aa:bb:cc:dd:ee:01,192.0.2.1,,leaf,typo');
        assert.match(target.element('bulkImportPreview').innerHTML, /DHCP/);
        target.import('leaf,aa:bb:cc:dd:ee:01,2001:db8::1,,leaf,true');
        assert.equal(target.state()[0].dhcp, false);
    }
});

test('an unknown field of an import leaves the device as it is', () => {
    // The CSV of Discover has "-" for every switch that was down during the scan: they lost MAC,
    // serial and reservation, and were not monitored any more.
    const row = {hostname: 'leaf', mac: 'aa:bb:cc:dd:ee:01', ip: '192.0.2.1', serial: 'SN1', role: 'leaf', dhcp: true};
    for (const [text, changed] of [['leaf - 192.0.2.1 - -', {}], ['leaf,,192.0.2.9,,', {ip: '192.0.2.9'}], ['leaf\t-\t-\tn/a\tspine', {role: 'spine'}],
        ['leaf - - - - false', {dhcp: false}], ['leaf', {}], ['leaf - - SN2\nleaf aa:bb:cc:dd:ee:02 - -', {serial: 'SN2', mac: 'aa:bb:cc:dd:ee:02'}]]) {
        const h = harness([{...row}]);
        h.import(text);
        const {hostname, mac, ip, serial, role, dhcp} = h.state()[0];
        assert.deepEqual({hostname, mac, ip, serial, role, dhcp}, {...row, ...changed}, text);
    }
    const h = harness();
    h.import('leaf - 192.0.2.1 - leaf');
    assert.deepEqual([h.state()[0].mac, h.state()[0].dhcp], ['-', false]);
});

test('the file of Download CSV sets every field, the empty ones too', () => {
    const rows = [{hostname: 'leaf1', mac: 'aa:bb:cc:dd:ee:01', ip: '192.0.2.1', serial: 'SN1', role: 'leaf', dhcp: true},
        {hostname: 'leaf2', mac: '-', ip: '192.0.2.2', serial: '', role: '', dhcp: true}];
    const h = harness(rows.map(row => ({...row})));
    let csv;
    h.context.nfaCSV = text => (csv = text, text);
    h.context.URL.createObjectURL = () => '';
    h.context.downloadBindingsCSV();
    const state = () => h.state().map(row => [row.hostname, row.mac, row.ip, row.serial, row.role, row.dhcp].join('|'));
    const before = state();
    // An older file brings the state back that it was made from
    h.import('leaf2 aa:bb:cc:dd:ee:09 - SN9 spine');
    assert.notDeepEqual(state(), before);
    h.import(csv);
    assert.deepEqual(state(), before);
    // MAC and serial moved from one switch to the other, in the editor or with the semicolons of Excel
    for (const text of [csv, csv.replaceAll(',', ';')]) {
        h.import(text.replace(/aa:bb:cc:dd:ee:01(.)192.0.2.1.SN1/, '-$1192.0.2.1$1').replace(/-(.)192.0.2.2./, 'aa:bb:cc:dd:ee:01$1192.0.2.2$1SN1'));
        assert.deepEqual(state(), ['leaf1|-|192.0.2.1||leaf|true', 'leaf2|aa:bb:cc:dd:ee:01|192.0.2.2|SN1||true']);
        h.import(csv);
        assert.deepEqual(state(), before);
    }
    // A short line in such a file says nothing about the columns that it does not have
    h.import(csv.split('\n')[0] + '\nleaf1,aa:bb:cc:dd:ee:05\n');
    assert.deepEqual(state()[0], 'leaf1|aa:bb:cc:dd:ee:05|192.0.2.1|SN1|leaf|true');
});

test('a serial that begins like a formula comes back from the file as it was', () => {
    const rows = ['=MT(1)', '@X', '-5a+1', "'quoted", '-12'].map((serial, at) => ({ hostname: `leaf${at}`, mac: '', ip: `192.0.2.${at + 1}`, serial, role: 'leaf', dhcp: false }));
    const file = { navigator: { language: 'en-US' }, Blob: class { constructor(parts) { this.text = parts.join(''); } } };
    vm.runInNewContext(csvFile, { window: file });
    const h = harness(rows);
    let csv;
    h.context.nfaCSV = text => (csv = file.nfaCSV(text).text);
    h.context.URL.createObjectURL = () => '';
    h.context.downloadBindingsCSV();
    assert.match(csv, /,'=MT\(1\),/);
    const target = harness();
    target.import(csv.replace(/^\ufeff/, ''));
    assert.deepEqual(target.state().map(row => row.serial), rows.map(row => row.serial));
});

test('import preserves unrelated fields and disables DHCP on IPv4-to-IPv6 change', () => {
    const h = harness([{ hostname: 'leaf', ip: '192.0.2.1', mac: 'aa:bb:cc:dd:ee:01', dhcp: true, username: 'custom', password: 'example', role: 'leaf', notes: 'keep' }]);
    h.import('leaf 2001:0db8::1');
    assert.deepEqual(h.state()[0], { hostname: 'leaf', ip: '2001:db8::1', mac: 'aa:bb:cc:dd:ee:01', dhcp: false, username: 'custom', password: 'example', role: 'leaf', notes: 'keep', serial: '', commented: false });
});

test('CSV preserves disabled devices, including on an empty target and a partial import', async () => {
    const h = harness([{ hostname: 'leaf', mac: 'aa:bb:cc:dd:ee:01', ip: '192.0.2.1', commented: true }]);
    h.context.downloadBindingsCSV();
    const target = harness();
    target.import(await h.blobs[0].text());
    assert.equal(target.state()[0].commented, true);
    target.import('leaf,192.0.2.2');
    assert.equal(target.state()[0].commented, true);
    target.import('leaf,aa:bb:cc:dd:ee:01,192.0.2.2,,leaf,true,false');
    assert.equal(target.state()[0].commented, false);
});

test('CSV merges equivalent hostnames and retains the original spelling', () => {
    const h = harness([{ hostname: 'Leaf-01', ip: '192.0.2.1', role: 'leaf' }]);
    for (const name of ['LEAF-01', 'leaf-01.']) {
        h.import(name + ',192.0.2.2');
        assert.equal(h.state().length, 1);
        assert.equal(h.state()[0].hostname, 'Leaf-01');
        assert.equal(h.state()[0].ip, '192.0.2.2');
    }
});

test('discovery cannot suggest or quick-fill another device’s serial or Base Config', () => {
    const h = harness([{hostname: 'leaf', ip: '192.0.2.1', mac: 'aa:bb:cc:dd:ee:01', base_config: true}]);
    const device = {ip: '192.0.2.1', serial: 'SN33', discovered_mac: 'aa:bb:cc:dd:ee:33',
                    identity_verified: true, mac_status: 'match'};
    h.setDiscovered([device]);
    h.context.renderBindings();
    assert.doesNotMatch(h.element('bindingsBody').innerHTML, /SN33|>Yes</);
    h.context.fillFromDiscovery('leaf', 'serial', device.serial);
    assert.equal(h.state()[0].serial, undefined);
    h.setDiscovered([{...device, discovered_mac: 'aa:bb:cc:dd:ee:01', serial: 'SN11'}]);
    h.context.fillFromDiscovery('leaf', 'serial', 'SN11');
    assert.equal(h.state()[0].serial, 'SN11');
});

test('importing a MAC keeps an explicitly disabled IPv4 device planned', () => {
    const h = harness([{ hostname: 'leaf', ip: '192.0.2.11', mac: '-', commented: true, dhcp: false }]);
    h.import('leaf aa:bb:cc:dd:ee:01');
    assert.equal(h.state()[0].commented, true);
});

test('importing a MAC alone cannot enable DHCP on an existing IPv6 device', () => {
    const h = harness([{ hostname: 'leaf', ip: '2001:db8::1', mac: '-', dhcp: false }]);
    h.import('leaf aa:bb:cc:dd:ee:01');
    assert.equal(h.state()[0].dhcp, false);
});

test('duplicate equivalent IPv6 imports leave the entire inventory unchanged', () => {
    const before = [{ hostname: 'old', ip: '2001:db8::1', mac: '-' }];
    const h = harness(before);
    h.import('new 2001:0db8:0:0:0:0:0:1');
    assert.deepEqual(h.state(), before);
    assert.match(h.element('bulkImportPreview').textContent, /Duplicate IP/);
});

test('IPv6 modal edits preserve metadata and reject an equivalent address assigned elsewhere', () => {
    const h = harness([{ hostname: 'leaf', ip: '192.0.2.1', mac: '-', role: 'leaf', dhcp: true, username: 'admin', notes: 'keep' }]);
    h.edit({ Hostname: 'leaf', OrigHostname: 'leaf', IP: '2001:0db8::1', MAC: '-', Role: 'leaf' });
    assert.equal(h.state()[0].ip, '2001:db8::1');
    assert.equal(h.state()[0].dhcp, false);
    assert.equal(h.state()[0].username, 'admin');
    assert.equal(h.state()[0].notes, 'keep');
    h.edit({ Hostname: 'other', OrigHostname: '', IP: '2001:0db8:0:0:0:0:0:1', MAC: '-' });
    assert.equal(h.state().length, 1);
    assert.match(h.events.at(-1).message, /Duplicate/);
});

test('editing a disabled binding requires explicit reactivation on both address families', () => {
    for (const ip of ['192.0.2.1', '2001:db8::1']) {
        const h = harness([{hostname: 'a', ip, role: 'leaf', mac: 'aa:bb:cc:dd:ee:01', commented: true}]);
        h.context.editBinding('a');
        h.edit({ Role: 'spine' });
        assert.equal(h.state()[0].commented, true);
        h.context.editBinding('a');
        h.element('modalReactivate').checked = true;
        h.context.saveBinding();
        assert.equal(h.state()[0].commented, false);
    }
});

test('Refresh confirms discard and clears pending deletions only on a successful reload', async () => {
    const saved = [{hostname: 'a', ip: '192.0.2.1', role: 'leaf', mac: '-'}];
    const h = harness(saved);
    h.context.deleteBinding('a');
    await h.confirmations.pop().callback();
    for (const success of [false, true]) {
        h.context.apiCall = async () => ({success, bindings: saved, revision: 'new'});
        await h.context.loadBindings();
        assert.equal(h.state().length, 0);
        await h.confirmations.pop().callback();
        assert.equal(h.run('bindingsModified'), !success);
        assert.equal(h.run('pendingRemovals.length'), success ? 0 : 1);
        assert.equal(h.state().length, success ? 1 : 0);
    }
});

test('Save refreshes planned state before Rebuild without requiring a manual reload', async () => {
    const h = harness();
    h.edit({Hostname: 'leaf', IP: '192.0.2.1', MAC: '-'});
    for (const [mac, status] of [['-', 'planned'], ['aa:bb:cc:dd:ee:01', 'active']]) {
        h.edit({Hostname: 'leaf', OrigHostname: 'leaf', IP: '192.0.2.1', MAC: mac});
        await h.context.saveBindings();
        await h.context.rebuildDevicesYaml();
        await h.confirmations.pop().callback();
        assert.equal(h.requests.at(-1).payload.bindings[0].inv_status, status);
    }
});

test('CSV conflicts identify both original line numbers and leave inventory untouched', () => {
    const first = 'leaf-01,aa:bb:cc:dd:ee:01,192.0.2.1,SN11,leaf,false';
    for (const other of [first.replace('.1,', '.99,'), first.replace('false', 'true')]) {
        for (const rows of [[first, other], [other, first]]) {
            const h = harness();
            h.import('# import\nHostname,MAC,IP,Serial,Role,DHCP\n' + rows.join('\n\n'));
            assert.match(h.element('bulkImportPreview').innerHTML, /Lines 3 and 5.*conflicting/);
            assert.deepEqual(h.state(), []);
            assert.equal(h.run('bindingsModified'), false);
        }
    }
    const h = harness();
    h.import([first, first].join('\n'));
    assert.equal(h.state().length, 1);
    assert.equal(h.state()[0].dhcp, false);
});

test('Rebuild never persists an unsaved deletion, even after the confirmation opens', async () => {
    const h = harness([{hostname: 'leaf', ip: '192.0.2.1', mac: '-', role: 'leaf'}]);
    await h.context.rebuildDevicesYaml();
    const rebuild = h.confirmations.pop();
    h.context.deleteBinding('leaf');
    await h.confirmations.pop().callback();
    await rebuild.callback();
    await h.context.rebuildDevicesYaml();
    assert.equal(h.confirmations.length, 0);
    assert.equal(h.requests.length, 0);
    assert.match(h.events.at(-1).message, /Save or discard/);
});

test('a late Save response preserves a later deletion and its new revision', async () => {
    const h = harness([{hostname: 'a', ip: '192.0.2.1', role: 'leaf', mac: '-'},
        {hostname: 'b', ip: '192.0.2.2', role: 'leaf', mac: '-'}]);
    h.context.inlineRoleSave('a', '192.0.2.1', 'spine');
    let finish;
    const calls = [];
    h.context.apiCall = async (action, data) => {
        calls.push(data);
        if (calls.length === 1) return new Promise(resolve => { finish = resolve; });
        return {success: true, dhcp_changed: false};
    };
    const first = h.context.saveBindings();
    h.context.deleteBinding('b');
    await h.confirmations.pop().callback();
    finish({success: true, dhcp_changed: false, revision: 'new'});
    await first;
    assert.equal(h.run('bindingsModified'), true);
    assert.equal(h.element('btnSaveBindings').style.display, '');
    await h.context.saveBindings();
    assert.equal(calls[0].bindings.length, 2);
    assert.equal(calls[1].revision, 'new');
    assert.deepEqual([...calls[1].remove_devices], ['b']);
    assert.equal(calls[1].bindings.length, 1);
    assert.equal(h.run('bindingsModified'), false);
});

test('renaming and moving a device retains the saved name until Save succeeds', async () => {
    const h = harness([{ hostname: 'leaf', ip: '2001:db8::1', mac: '-', role: 'leaf' }]);
    h.edit({ Hostname: 'next', OrigHostname: 'leaf', IP: '2001:db8::2', MAC: '-', Role: 'leaf' });
    h.edit({ Hostname: 'final', OrigHostname: 'next', IP: '2001:db8::3', MAC: '-', Role: 'leaf' });
    let payload;
    h.context.apiCall = async (action, data) => {
        payload = JSON.parse(JSON.stringify(data));
        return {success: true, dhcp_changed: false};
    };
    await h.context.saveBindings();
    assert.equal(payload.bindings[0].renamed_from, 'leaf');
    assert.equal(h.state()[0].renamed_from, undefined);
});

test('bare link-local modal save leaves inventory untouched; scoped save succeeds', () => {
    const h = harness();
    h.edit({ Hostname: 'link', IP: 'fe80::1' });
    assert.equal(h.state().length, 0);
    assert.match(h.events.at(-1).message, /%interface/);
    h.edit({ Hostname: 'link', IP: 'fe80::1%eth0' });
    assert.equal(h.state()[0].ip, 'fe80::1%eth0');
    assert.equal(h.state()[0].dhcp, false);
});

test('IPv4 modal save and DHCP controls retain IPv4 behavior but never enable IPv6 DHCP', () => {
    const h = harness([{ hostname: 'v6', ip: '2001:db8::1', mac: 'aa:bb:cc:dd:ee:01', dhcp: false }]);
    h.edit({ Hostname: 'v4', IP: '192.0.2.1', MAC: 'aa:bb:cc:dd:ee:02' });
    h.context.toggleAllDhcp(true);
    assert.equal(h.state().find(b => b.hostname === 'v4').dhcp, true);
    assert.equal(h.state().find(b => b.hostname === 'v6').dhcp, false);
    h.context.toggleDhcp('v6', true);
    assert.equal(h.state()[0].dhcp, false);
});

test('a switch with a fixed address and no known MAC can be told apart from one that waits for DHCP', async () => {
    // Save said "turn DHCP off for them", and such a row had no box to do it with.
    const h = harness([{ hostname: 'wired', ip: '192.0.2.9', mac: 'aa:bb:cc:dd:ee:09', dhcp: true, inv_status: 'active' }]);
    h.edit({ Hostname: 'static', IP: '192.0.2.10' });
    const row = name => h.state().find(b => b.hostname === name);
    const box = name => h.element('bindingsBody').innerHTML.split('</tr>').find(line => line.includes(`<strong>${name}</strong>`))
        .match(/<input type="checkbox" (checked)? onchange="toggleDhcp\('([^']+)'[^>]*title="([^"]*)"/);
    h.context.renderBindings();
    assert.deepEqual([...box('static')].slice(1, 3), ['checked', 'static']);
    assert.equal(row('static').inv_status, 'planned');
    assert.match(box('static')[3], /Planned until its MAC is known/);
    assert.equal(box('wired')[3], 'DHCP binding');
    h.context.toggleDhcp('static', false);
    assert.equal(box('static')[1], undefined);
    assert.equal(row('static').inv_status, 'active');
    // The box in the header stays with the rows that have a reservation: it must not take
    // switches with a fixed address out of the monitoring.
    h.context.toggleAllDhcp(true);
    assert.equal(row('static').dhcp, false);
    await h.context.saveBindings();
    assert.equal(h.requests.at(-1).payload.bindings.find(b => b.hostname === 'static').dhcp, false);
    h.context.toggleDhcp('static', true);
    assert.equal(row('static').inv_status, 'planned');
    h.context.toggleDhcp('wired', false);
    assert.equal(row('wired').inv_status, 'active');
});

test('the list of differences says how a row without a MAC becomes active', () => {
    const h = harness();
    h.context.showInventorySaveError({ error: 'x', differences: [{ hostname: 'leaf', inventory: 'not active', devices_yaml: '192.0.2.10' }] });
    assert.match(h.confirmations.at(-1).message, /active once its DHCP box is cleared/);
    h.context.showInventorySaveError({ error: 'x', differences: [{ hostname: 'leaf', inventory: '192.0.2.11', devices_yaml: '192.0.2.10' }] });
    assert.doesNotMatch(h.confirmations.at(-1).message, /DHCP box/);
});

test('the case of a serial number makes no other switch', () => {
    const h = harness([{ hostname: 'leaf1', ip: '192.0.2.1', mac: '-', serial: 'mt1234x1', dhcp: false },
                       { hostname: 'leaf2', ip: '192.0.2.2', mac: '-', serial: '', dhcp: false }]);
    const found = { ip: '192.0.2.1', hostname: 'leaf1', serial: 'MT1234X1', discovered_mac: 'aa:bb:cc:dd:ee:01',
        device_type: 'provisioned', identity_verified: true, mac_status: 'unknown' };
    h.setDiscovered([found, { ...found, ip: '192.0.2.2', hostname: 'cumulus', serial: 'MT1234X2', discovered_mac: 'aa:bb:cc:dd:ee:02' }]);
    assert.equal(h.context.sameDiscoveredDevice(h.state()[0], found, true), true);
    assert.equal(h.context.sameDiscoveredDevice({ ...h.state()[0], serial: 'mt1234x9' }, found, true), false);
    h.context.fillFromDiscovery('leaf1', 'mac', 'aa:bb:cc:dd:ee:01');
    assert.equal(h.state()[0].mac, 'aa:bb:cc:dd:ee:01');
    // A number that a row holds in lower case is not offered to another row.
    h.context.renderBindings();
    assert.match(h.element('bindingsBody').innerHTML.split('</tr>')[1], /<select [^>]*onmousedown="offerSerials\('leaf2',this\)" onfocus="offerSerials\('leaf2',this\)"/);
    const list = { options: ['none'], insertAdjacentHTML(_where, html) { this.options.push(...html.split('</option>').filter(Boolean)); } };
    for (let opened = 0; opened < 2; opened++) h.context.offerSerials('leaf2', list);
    assert.deepEqual(list.options, ['none', '<option value="MT1234X2" data-mac="aa:bb:cc:dd:ee:02">MT1234X2 (cumulus)']);
    h.element('modalMAC').value = '';
    h.element('modalSerial').value = 'mt1234x2';
    h.context.onModalSerialSelect();
    assert.equal(h.element('modalMAC').value, 'aa:bb:cc:dd:ee:02');
    h.element('modalMAC').value = 'aa:bb:cc:dd:ee:07';
    h.element('modalSerial').value = '-';
    h.context.onModalSerialSelect();
    assert.equal(h.element('modalMAC').value, 'aa:bb:cc:dd:ee:07');
    // Discover finds it at another address: Export adds no second one
    const plan = h.context.planDiscoveryExport([{ hostname: 'leaf1', ip: '192.0.2.1', mac: '-', serial: 'mt1234x1' }],
        [{ ...found, ip: '192.0.2.200', hostname: 'cumulus' }], []);
    assert.deepEqual([plan.error, plan.candidateBindings.length], [undefined, 1]);
});

test('a switch configuration can be deleted in the list', async () => {
    const h = harness();
    h.run(`generatedConfigs = [{ filename: 'leaf1.yaml', hostname: 'leaf1', size: 10, mtime: 0 }]; serialMappings = [];`);
    h.context.renderGeneratedConfigsBadges();
    assert.match(h.element('generatedConfigsList').innerHTML, /onclick="deleteGeneratedConfig\('leaf1\.yaml'\)"[^>]*>Del</);
    h.context.deleteGeneratedConfig('leaf1.yaml');
    assert.equal(h.requests.length, 0);
    assert.match(h.confirmations.at(-1).message, /leaf1\.yaml/);
    h.context.apiCall = async (action, payload) => {
        h.requests.push({ action, payload });
        return action === 'delete-generated-config' ? { success: true, message: 'Deleted leaf1.yaml' } : { success: true, configs: [] };
    };
    await h.confirmations.at(-1).callback();
    assert.deepEqual(JSON.parse(JSON.stringify(h.requests)), [{ action: 'delete-generated-config', payload: { filename: 'leaf1.yaml' } },
        { action: 'list-generated-configs' }]);
    assert.match(h.element('generatedConfigsList').innerHTML, /No configs found/);
    assert.equal(h.events.at(-1).message, 'Deleted leaf1.yaml');
    h.context.apiCall = async action => (action === 'delete-generated-config' ? { success: false, error: 'An upgrade runs' } : { success: true, configs: [] });
    await h.confirmations.at(-1).callback();
    assert.equal(h.events.at(-1).message, 'Delete failed: An upgrade runs');
});

test('save sends IPv6 management data without prompting for an unchanged DHCP service', async () => {
    const h = harness();
    h.edit({ Hostname: 'leaf', IP: '2001:db8::1', MAC: 'aa:bb:cc:dd:ee:01' });
    await h.context.saveBindings();
    assert.equal(h.requests[0].action, 'save-bindings');
    assert.equal(h.requests[0].payload.bindings[0].dhcp, false);
    assert.equal(h.requests[0].payload.bindings[0].ip, '2001:db8::1');
    assert.equal(h.requests[0].payload.restart_dhcp, false);
    assert.equal(h.confirmations.length, 0);
});

test('discovery export retains the saved management address for a dual-stack identity and adds IPv6 with DHCP off', async () => {
    const h = harness([{ hostname: 'dual', ip: '192.0.2.1', mac: 'aa:bb:cc:dd:ee:01', dhcp: true, username: 'custom' }]);
    h.setDiscovered([
        { hostname: 'dual', ip: '2001:db8::1', discovered_mac: 'aa:bb:cc:dd:ee:01', device_type: 'provisioned' },
        { hostname: 'new', ip: '2001:0db8::2', discovered_mac: 'aa:bb:cc:dd:ee:02', device_type: 'provisioned' },
    ]);
    await h.context.exportDiscoveredToDevicesYaml();
    await h.confirmations[0].callback();
    assert.equal(h.state().length, 2);
    assert.equal(h.state()[0].ip, '192.0.2.1');
    assert.equal(h.state()[0].username, 'custom');
    assert.equal(h.state()[1].ip, '2001:db8::2');
    assert.equal(h.state()[1].dhcp, false);
    assert.equal(h.requests[0].payload.restart_dhcp, false);
});

test('Discover sorts without changing the dual-stack export plan or DHCP decision', async () => {
    const dev = {hostname:'leaf-01', device_type:'provisioned', serial:'LAB1234', discovered_mac:'02:00:00:00:00:01'};
    const v4 = '192.0.2.11', v6 = '2001:db8::1';
    for (const saved of [v4, v6, null]) {
        for (const descending of [false, true]) {
            const h = harness();
            const monitored = saved ? [{hostname:'LEAF-01', ip:saved}] : [];
            h.run(`monitoredSnapshot.devices = ${JSON.stringify(monitored)}`);
            const devices = [v6, v4].map(ip => ({...dev, ip}));
            h.setDiscovered(devices);
            h.element('discoveredFilter').value = 'all';
            h.element('sort-ip').closest = () => ({classList:{add(){}}});
            h.context.renderDiscovered();
            if (descending) h.context.sortDiscovered('ip');
            h.context.downloadDiscoveredCSV();
            assert.deepEqual(JSON.parse(h.run('JSON.stringify(allDiscovered)')), devices);
            await h.context.exportDiscoveredToDevicesYaml();
            const modal = h.confirmations[0];
            assert.match(modal.message, /Export 1 provisioned device/);
            assert.match(modal.message, /<strong>1<\/strong> will be added/);
            assert.ok(modal.message.includes('leaf-01 → ' + (saved || v4)));
            await modal.callback();
            const rows = h.requests[0].payload.bindings;
            assert.equal(rows.length, 1);
            assert.equal(rows[0].ip, saved || v4);
            assert.equal(rows[0].dhcp, saved !== v6);
        }
    }
});

test('Discover cannot silently switch to a different address when the monitored one is absent', async () => {
    const h = harness();
    h.run("monitoredSnapshot.devices = [{hostname:'leaf',ip:'192.0.2.11'}]");
    h.setDiscovered([{hostname:'leaf', ip:'2001:db8::1', device_type:'provisioned'}]);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.equal(h.confirmations.length, 0);
    assert.match(h.events.at(-1).message, /monitored at 192\.0\.2\.11/);
});

test('Discover uses the conflict-checked merge, explicit Rebuild previews moves and removals', async () => {
    const h = harness([{hostname:'leaf-01', ip:'192.168.100.11', dhcp:false}]);
    h.run("monitoredSnapshot.devices = [{hostname:'leaf-01',ip:'192.168.100.31'},{hostname:'spine-01',ip:'192.168.100.21'}]");
    h.setDiscovered([{hostname:'leaf-02', ip:'2001:db8::12', device_type:'provisioned'}]);
    await h.context.exportDiscoveredToDevicesYaml();
    const exportPlan = h.confirmations.pop();
    assert.match(exportPlan.message, /leaf-02.*2001:db8::12/);
    await exportPlan.callback();
    const payload = h.requests.at(-1).payload;
    assert.equal(payload.sync_devices, true);
    assert.ok(!payload.rebuild_devices);
    assert.equal(payload.remove_devices.length, 0);
    await h.context.rebuildDevicesYaml();
    const plan = h.confirmations.pop();
    assert.match(plan.message, /leaf-01.*192\.168\.100\.31.*192\.168\.100\.11/);
    assert.match(plan.message, /spine-01.*192\.168\.100\.21.*removed/);
    h.run("inventoryRevision = 'changed'");
    await plan.callback();
    assert.equal(h.requests.length, 1);
});

test('a bulk DHCP change affects eligible rows in the current filter only', () => {
    const h = harness(['leaf1', 'leaf2'].map((hostname,i) => ({
        hostname, ip: '192.0.2.' + (i + 1), mac: 'aa:bb:cc:dd:ee:0' + i, dhcp:true,
    })));
    h.element('bindingSearch').value = 'leaf1';
    h.context.toggleAllDhcp(false);
    assert.deepEqual(h.state().map(b => b.dhcp), [false, true]);
    h.element('bindingSearch').value = '';
    h.context.renderBindings();
    assert.equal(h.element('dhcpSelectAll').indeterminate, true);
    h.element('bindingSearch').value = 'no-matches';
    h.context.renderBindings();
    assert.equal(h.element('dhcpSelectAll').disabled, true);
    h.context.toggleAllDhcp(false);
    assert.deepEqual(h.state().map(b => b.dhcp), [false, true]);
});

test('the automatic discovery range remains a hint when only the interval changes', async () => {
    for (const configured of ['', '192.168.100.10-192.168.100.249']) {
        const h = harness();
        let payload;
        h.context.apiCall = async (action, data) => {
            if (action === 'save-post-provision') payload = data;
            return {success:true, settings_revision:'r1', discovery_range:'192.168.100.10-192.168.100.249',
                    configured_discovery_range:configured};
        };
        await h.context.loadDiscoverySettings();
        if (!configured) assert.match(h.element('discoveryRange').placeholder, /192.168.100.10/);
        h.element('scanInterval').value = '900';
        await h.context.saveDiscoverySettings();
        assert.equal(payload.scan_interval, 900);
        assert.equal(payload.discovery_range, configured);
    }
});

test('Inventory derives Base Config from current, matching hardware for both scan and cache', async () => {
    const row = {hostname:'leaf', ip:'192.0.2.1', mac:'aa:bb:cc:dd:ee:11', base_config:true};
    const h = harness([row]);
    h.context.loadGeneratedConfigs = () => {};
    const entry = {hostname:row.hostname, ip:row.ip, discovered_mac:row.mac,
                   identity_verified:true, device_type:'provisioned', mac_status:'match', serial:'SN11'};
    const badge = () => h.element('bindingsBody').innerHTML.includes('>Yes<');
    for (const placeholder of ['N/A', 'NA', 'Not Specified', '-']) {
        assert.equal(h.context.sameDiscoveredDevice({...row, serial:placeholder}, entry, true), true);
    }
    assert.equal(h.context.sameDiscoveredDevice({...row, serial:'sn11'}, entry), true);
    assert.equal(h.context.sameDiscoveredDevice({...row, serial:'SN12'}, entry), false);
    h.context.applyDiscoveryResult({entries:[{...entry, post_provision:'failed'}]}, false);
    assert.equal(badge(), false);
    h.context.apiCall = async () => ({success:true, entries:[{...entry,post_provision:'deployed'}]});
    await h.context.loadDiscoveryCache();
    assert.equal(badge(), true);
    h.context.apiCall = async () => ({success:true, entries:[]});
    await h.context.loadDiscoveryCache();
    assert.equal(badge(), false);
});

test('empty Discovery results clear export candidates, failed refreshes keep visible data', async () => {
    const h = harness();
    h.setDiscovered([{hostname:'leaf', ip:'192.0.2.1', device_type:'provisioned'}]);
    h.context.apiCall = async () => ({success:false});
    await h.context.loadDiscoveryCache();
    assert.equal(h.run('allDiscovered.length'), 1);
    h.context.apiCall = async () => ({success:true, entries:[]});
    await h.context.loadDiscoveryCache();
    assert.equal(h.run('allDiscovered.length'), 0);
    assert.match(h.element('discoveredBody').innerHTML, /No scan data/);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.equal(h.confirmations.length, 0);
});

test('a failed manual scan invalidates the old export and ignores a delayed cache from the old range', async () => {
    const h = harness();
    const old = [{hostname:'leaf-01',ip:'192.168.100.11',device_type:'provisioned'}];
    h.setDiscovered(old);
    await h.context.exportDiscoveredToDevicesYaml();
    const stale = h.confirmations.pop();
    let finishCache, finishStart;
    h.context.apiCall = action => {
        if (action === 'discovery-cache') return new Promise(resolve => {finishCache = resolve;});
        if (action === 'discovery-start') return new Promise(resolve => {finishStart = resolve;});
        assert.fail('Unexpected request ' + action);
    };
    const pending = h.context.loadDiscoveryCache();
    h.run("discoverySettingsRevision='s';rememberDiscovery(discoveryForm(),'192.168.100.70')");
    const scan = h.context.runSubnetScan();
    await h.context.exportDiscoveredToDevicesYaml();
    assert.equal(h.confirmations.length, 0);
    finishStart({success:false,error:'Discovery settings changed'});
    await scan;
    finishCache({success:true,entries:old});
    await pending;
    await stale.callback();
    await h.context.exportDiscoveredToDevicesYaml();
    assert.match(h.element('discoveredBody').innerHTML, /Scan failed/);
    assert.equal(h.confirmations.length, 0);
    h.context.applyDiscoveryResult({entries:old,discovery_range:'192.168.100.11'},false,true);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.equal(h.confirmations.length, 0);
    h.context.applyDiscoveryResult({entries:[{...old[0],ip:'192.168.100.70'}],discovery_range:'192.168.100.70'},false,true);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.match(h.confirmations.pop().message, /192\.168\.100\.70/);
});

test('a scan that is refused because another one runs keeps the last result and follows the other', async () => {
    const h = harness(), row = {hostname: 'leaf-01', ip: '192.168.100.70', device_type: 'provisioned', has_binding: true};
    h.setDiscovered([row]);
    h.context.loadGeneratedConfigs = () => {};
    h.context.trackDiscoveryJob = (id, own) => h.events.push({followed: id, own});
    h.context.apiCall = async action => ({
        'discovery-start': {success: false, error_code: 'discovery_busy', error: 'A scan with different automatic actions is running.'},
        'discovery-cache': {success: true, entries: [row], discovery_range: '192.168.100.70'},
        'discovery-active': {success: true, job: {id: 'j1', complete: false}}})[action];
    h.run("discoverySettingsRevision='s';rememberDiscovery(discoveryForm(),'192.168.100.70')");
    await h.context.runSubnetScan();
    await new Promise(setImmediate);
    assert.equal(h.element('statAll').textContent, 1);
    assert.deepEqual(h.events.at(-1), {followed: 'j1', own: false});
});

test('a completed scan supersedes pending cache responses and open export confirmations', async () => {
    const h = harness();
    const old = [{hostname:'old', ip:'192.0.2.1', device_type:'provisioned'}];
    h.setDiscovered(old);
    await h.context.exportDiscoveredToDevicesYaml();
    let finish;
    h.context.apiCall = async action => {
        assert.equal(action, 'discovery-cache');
        return new Promise(resolve => { finish = resolve; });
    };
    h.context.loadGeneratedConfigs = () => {};
    const refresh = h.context.loadDiscoveryCache();
    h.context.applyDiscoveryResult({entries:[{hostname:'new',ip:'192.0.2.2',device_type:'provisioned'}]}, false);
    finish({success:true, entries:old});
    await refresh;
    await h.confirmations[0].callback();
    assert.equal(h.run('allDiscovered[0].hostname'), 'new');
    assert.match(h.events.at(-1).message, /Discovery results changed/);
});

test('export rejects different hardware even at the same management address', async () => {
    for (const hostname of ['leaf', 'other']) {
        const h = harness([{ hostname: 'leaf', ip: '192.0.2.1', mac: 'aa:bb:cc:dd:ee:01', serial: 'SN1' }]);
        h.setDiscovered([{ hostname, ip: '192.0.2.1', device_type: 'provisioned',
            discovered_mac: 'aa:bb:cc:dd:ee:02', serial: 'SN2' }]);
        await h.context.exportDiscoveredToDevicesYaml();
        assert.equal(h.requests.length, 0);
        assert.equal(h.confirmations.length, 0);
        assert.match(h.events.at(-1).message, /conflicting MAC or serial identities/);
    }
});

test('a late Discover export preserves a pending deletion and adds only new discoveries', async () => {
    const h = harness([{ hostname: 'leaf', ip: '192.0.2.1', mac: '-', role: 'leaf' }]);
    h.setDiscovered([{ hostname: 'new', ip: '2001:db8::1', device_type: 'provisioned' }]);
    let finish;
    const calls = [];
    h.context.apiCall = async (action, data) => {
        calls.push(data);
        if (calls.length === 1) return new Promise(resolve => { finish = resolve; });
        return {success: true, dhcp_changed: false};
    };
    await h.context.exportDiscoveredToDevicesYaml();
    const exporting = h.confirmations.pop().callback();
    h.context.deleteBinding('leaf');
    await h.confirmations.pop().callback();
    finish({success: true, revision: 'exported'});
    await exporting;
    assert.equal(h.run('bindingsModified'), true);
    assert.deepEqual(h.state().map(d => d.hostname), ['new']);
    await h.context.saveBindings();
    assert.equal(calls[1].revision, 'exported');
    assert.deepEqual([...calls[1].remove_devices], ['leaf']);
    assert.deepEqual(Array.from(calls[1].bindings, row => row.hostname), ['new']);
});

test('discovery export reports conflicting factory hostnames instead of discarding a physical device', async () => {
    const before = [{ hostname: 'cumulus', ip: '192.0.2.1', mac: 'aa:bb:cc:dd:ee:01', serial: 'serial-1', dhcp: true }];
    for (const identity of [
        { discovered_mac: 'aa:bb:cc:dd:ee:02', serial: 'serial-2' },
        { discovered_mac: 'aa:bb:cc:dd:ee:01', serial: 'serial-2' },
        { discovered_mac: 'aa:bb:cc:dd:ee:02', serial: 'serial-1' },
    ]) {
        const h = harness(before);
        h.setDiscovered([{ hostname: 'cumulus', ip: '2001:db8::2', device_type: 'provisioned', ...identity }]);
        await h.context.exportDiscoveredToDevicesYaml();
        assert.equal(h.requests.length, 0);
        assert.equal(h.confirmations.length, 0);
        assert.deepEqual(h.state(), before);
        assert.match(h.events.at(-1).message, /conflicting MAC or serial identities/);
    }
});

test('two newly discovered IPv6 devices sharing a factory hostname cannot silently collapse', async () => {
    const h = harness();
    h.setDiscovered([
        { hostname: 'cumulus', ip: '2001:db8::1', discovered_mac: 'aa:bb:cc:dd:ee:01', device_type: 'provisioned' },
        { hostname: 'cumulus', ip: '2001:db8::2', discovered_mac: 'aa:bb:cc:dd:ee:02', device_type: 'provisioned' },
    ]);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.equal(h.requests.length, 0);
    assert.equal(h.confirmations.length, 0);
    assert.deepEqual(h.state(), []);
    assert.match(h.events.at(-1).message, /Assign distinct hostnames/);
});

test('matching serial or MAC still deduplicates dual-stack identity without replacing the saved hostname', async () => {
    for (const identity of [
        { mac: '-', serial: 'serial-1', discovered_mac: '' },
        { mac: 'aa:bb:cc:dd:ee:01', serial: '', discovered_mac: 'AA:BB:CC:DD:EE:01' },
    ]) {
        const before = [{ hostname: 'saved', ip: '192.0.2.1', mac: identity.mac, serial: identity.serial, username: 'custom' }];
        const h = harness(before);
        h.setDiscovered([{ hostname: 'actual', ip: '2001:db8::1', device_type: 'provisioned', ...identity }]);
        await h.context.exportDiscoveredToDevicesYaml();
        await h.confirmations[0].callback();
        assert.deepEqual(h.state(), before);
    }
});

test('hostname matching remains compatible for IPv4 discovery with unknown MAC and serial', async () => {
    const before = [{ hostname: 'saved', ip: '192.0.2.1', mac: '-', serial: '', username: 'custom' }];
    const h = harness(before);
    h.setDiscovered([{ hostname: 'saved', ip: '192.0.2.2', device_type: 'provisioned' }]);
    await h.context.exportDiscoveredToDevicesYaml();
    await h.confirmations[0].callback();
    assert.deepEqual(h.state(), before);
});

test('IPv6 CSV export includes static entries with no MAC and sorts addresses numerically', async () => {
    const h = harness([
        { hostname: 'ten', ip: '2001:db8::10', mac: '' },
        { hostname: 'two', ip: '2001:db8::2', mac: '-' },
        { hostname: 'v4', ip: '192.0.2.20', mac: 'aa:bb:cc:dd:ee:01' },
    ]);
    h.context.downloadBindingsCSV();
    const csv = await h.blobs[0].text();
    assert.ok(csv.indexOf('v4,') < csv.indexOf('two,'));
    assert.ok(csv.indexOf('two,') < csv.indexOf('ten,'));
    assert.match(csv, /ten,-,2001:db8::10/);
    assert.equal(h.context.parseBulkText(csv).errors.length, 0);
});

test('Inventory discovery lookup matches equivalent IPv6 text and renders no DHCP checkbox', () => {
    const h = harness([{ hostname: 'leaf', ip: '2001:0db8:0:0:0:0:0:1', mac: 'aa:bb:cc:dd:ee:01', dhcp: false }]);
    h.setDiscovered([{ ip: '2001:db8::1', device_type: 'provisioned', has_binding: true }]);
    h.context.renderBindings();
    assert.match(h.element('bindingCount').innerHTML, /Active: 1/);
    assert.doesNotMatch(h.element('bindingsBody').innerHTML, /onchange="toggleDhcp/);
    assert.match(h.element('bindingsBody').innerHTML, /DHCPv6 is not configured/);
});

test('IPv6 discovery leaves deployment manual and explicit generated config still requires identity', async () => {
    const h = harness();
    const device = { hostname: 'leaf', ip: '2001:db8::1', device_type: 'provisioned', identity_verified: true };
    assert.match(h.context.renderPostProvisionBadge(device), /Manual/);
    assert.equal(h.context.generatedConfigDeployState(device, new Set(['leaf'])).enabled, true);
    assert.match(h.context.renderGeneratedConfigAction(device, new Set(['leaf'])), /Re-deploy/);
    assert.equal(h.context.generatedConfigDeployState({ ...device, identity_verified: false }, new Set(['leaf'])).enabled, false);
    assert.equal(h.context.generatedConfigDeployState({ ...device, mac_status: 'mismatch' }, new Set(['leaf'])).enabled, false);
    const call = h.context.apiCall;
    h.context.apiCall = async (action, data) => {
        if (action === 'list-generated-configs') {
            assert.equal(data.hostname, 'leaf');
            return { success: true, filename: 'leaf.yml', config_sha256: 'abc' };
        }
        return call(action, data);
    };
    await h.context.deployGeneratedConfig('leaf', device.ip);
    assert.equal(h.requests.length, 0);
    assert.equal(h.confirmations.length, 1);
    assert.match(h.confirmations[0].message, /leaf\.yml.*abc/);
    await h.confirmations[0].callback();
    assert.equal(h.requests[0].action, 'config-deploy-start');
    assert.equal(h.requests[0].payload.ip, device.ip);
    assert.equal(h.requests[0].payload.config_sha256, 'abc');
    h.context.apiCall = async () => ({success: false, error: 'conflicting names'});
    await h.context.deployGeneratedConfig('leaf', device.ip);
    assert.equal(h.confirmations.length, 1);
});

test('Discovery refreshes a populated config list and ignores late responses', async () => {
    const h = harness();
    h.element('discoveredFilter').value = 'all';
    h.run("generatedConfigs = [{hostname:'other'}]");
    const pending = [];
    h.context.apiCall = async action => {
        if (action === 'list-generated-configs') return new Promise(resolve => pending.push(resolve));
        return {success: false};
    };
    h.context.onTabSwitch('discover');
    const entries = [{hostname:'leaf',ip:'192.0.2.15',mac_status:'match',device_type:'provisioned',identity_verified:true}];
    h.context.applyDiscoveryResult({entries}, true);
    assert.equal(pending.length, 2);
    const button = () => h.element('discoveredBody').innerHTML.includes('>Re-deploy<');
    pending[1]({success: true, configs: [{hostname:'leaf'}]});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(button(), true);
    pending[0]({success: true, configs: [{hostname:'other'}]});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(button(), true);
    h.context.applyDiscoveryResult({entries}, true);
    pending[2]({success: true, configs: []});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(button(), false);
});

test('ZTP badges follow the newest scan even after a partial sync', async () => {
    const h = harness();
    const pending = {};
    h.context.apiCall = action => new Promise(resolve => { pending[action] = resolve; });
    const list = () => h.element('generatedConfigsList').innerHTML;
    h.run("generatedConfigs = [{hostname:'old'}]");
    const ztp = h.context.loadZTPScript();
    const scan = h.context.loadGeneratedConfigs(false);
    pending['load-ztp-tab']({success: true, generated_configs: {success: true, configs: [{hostname:'older'}]}});
    await ztp;
    pending['list-generated-configs']({success: true, configs: [{hostname:'current'}]});
    await scan;
    assert.match(list(), /current/);
    const sync = h.context.syncGeneratedConfigs();
    pending['sync-generated-configs']({success: false, copied: 1, error: 'duplicate'});
    await new Promise(resolve => setImmediate(resolve));
    pending['list-generated-configs']({success: true, configs: [{hostname:'updated'}]});
    await sync;
    assert.match(list(), /updated/);
    assert.match(h.events.at(-1).message, /duplicate/);
});

test('candidate refresh keeps only the same inventory identity', () => {
    const h = harness();
    const before = {ip:'192.0.2.10', hostname:'leaf-v4', expected_mac:'02:00:00:00:00:01', expected_serial:'SN01'};
    for (const change of [{}, {hostname:'spine-new'}, {expected_mac:'02:00:00:00:00:99'}, {expected_serial:'SN02'}]) {
        const selected = new Set([before.ip]);
        h.context.retainDeploySelections(selected, [before], [{...before, ...change}]);
        assert.equal(selected.has(before.ip), !Object.keys(change).length);
    }
});

test('reachable IPv6 devices can be selected for explicit Upgrade and Base Config', () => {
    const h = harness();
    h.run(`upgradeDevices = [{hostname:'v6',ip:'2001:db8::1',reachable:true}]; bcDeviceGroups = {leaf: upgradeDevices};`);
    h.context.renderUpgradeTable();
    assert.doesNotMatch(h.element('upgradeBody').innerHTML, /data-ip="2001:db8::1" disabled/);
    assert.match(h.element('upgradeBody').innerHTML, /candidate/);
    h.context.renderBCDeviceList();
    assert.doesNotMatch(h.element('bcDeviceList').innerHTML, /disabled title="IPv6 management only"/);
    h.context.upgradeSetSel('2001:db8::1', true);
    h.context.bcSetSel('2001:db8::1', true);
    assert.equal(h.run('upgradeSelected.size + bcSelected.size'), 2);
    h.context.document.querySelectorAll = selector => selector === '.upgrade-dev-cb:checked'
        ? [{ dataset: { index: '0' } }] : [];
    assert.equal(h.context.selectedUpgradeDevices()[0].ip, '2001:db8::1');
});

test('unreachable IPv6 and already-current devices retain existing upgrade selection gates', () => {
    const h = harness();
    h.element('upgradeTargetVersion').value = '5.16.1';
    h.run(`upgradeDevices = [
        {hostname:'offline',ip:'2001:db8::1',reachable:false},
        {hostname:'current',ip:'2001:db8::2',reachable:true,current_version:'5.16.1'}
    ];`);
    h.context.renderUpgradeTable();
    assert.match(h.element('upgradeBody').innerHTML, /data-ip="2001:db8::1" disabled/);
    assert.match(h.element('upgradeBody').innerHTML, /data-ip="2001:db8::2" disabled/);
});

test('explicit Base Config sends mixed addresses and updates scoped IPv6 progress', async () => {
    const h = harness();
    const devices = [
        { ip: '192.0.2.1', hostname: 'v4', username: 'cumulus' },
        { ip: 'fe80::1%en-1', hostname: 'v6', username: 'admin' },
    ];
    h.context.document.querySelectorAll = selector => selector === '.bc-dev-cb:checked'
        ? devices.map(dataset => ({ dataset })) : [];
    h.context.apiCall = async (action, payload) => {
        h.requests.push({ action, payload });
        return {
            success: true,
            job: {
                id: 'job-1',
                complete: true,
                status: 'success',
                results: devices.map(device => ({ ...device, success: true, message: 'Applied' })),
            },
        };
    };
    await h.context.deployBaseConfig();
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0].action, 'base-deploy-start');
    assert.deepEqual([...h.requests[0].payload.files],
        ['bash.bashrc', 'motd.sh', 'tmux.conf', 'nanorc', 'cmd', 'nvc', 'nvt', 'exa']);
    assert.equal(h.requests[0].payload.devices[1].ip, 'fe80::1%en-1');
    assert.equal(h.requests[0].payload.disable_ztp, false);
    assert.match(h.element('deployProgress').innerHTML, /id="deploy-address-fe80%3A%3A1%25en-1"/);
    assert.match(h.element('deploy-address-fe80%3A%3A1%25en-1').innerHTML, /Applied/);
    assert.equal(h.element('deployStatusText').textContent, 'Done: 2 OK, 0 failed');
    assert.equal(h.element('btnDeploy').disabled, false);
});

test('the serial of the new hardware brings its MAC along', () => {
    const h = harness([{hostname: 'leaf-01', mac: '02:00:00:00:00:11', ip: '192.0.2.1', serial: 'SN1', role: 'leaf', dhcp: true}]);
    h.setDiscovered([{hostname: 'leaf-01', ip: '192.0.2.1', serial: 'SN2', discovered_mac: '02:00:00:00:00:99', mac_status: 'mismatch'}, {ip: '192.0.2.7', serial: 'SN3'}]);
    h.context.editBinding('leaf-01');
    for (const [serial, mac] of [['SN', '02:00:00:00:00:11'], ['SN3', '02:00:00:00:00:11'], ['SN2', '02:00:00:00:00:99']]) {
        h.element('modalSerial').value = serial;
        h.context.onModalSerialSelect();
        assert.equal(h.element('modalMAC').value, mac, serial);
    }
});

test('Base Config goes to every ticked device, also to one that the search hides now', async () => {
    const h = harness(), search = h.element('bcDeviceSearch');
    const devices = ['leaf-01', 'leaf-02', 'spine-01'].map((hostname, at) => ({ ip: `192.0.2.${at + 1}`, hostname, username: 'cumulus' }));
    h.context.document.querySelectorAll = selector => selector === '.bc-dev-cb:checked'
        ? devices.filter(d => d.hostname.includes(search.value) && h.run(`bcSelected.has('${d.ip}')`)).map(dataset => ({ dataset })) : [];
    for (const [text, ip] of [['leaf-01', '192.0.2.1'], ['spine', '192.0.2.3']]) {
        search.value = text;
        h.context.bcSetSel(ip, true);
        h.context.bcUpdateCounts();
    }
    assert.equal(h.element('bcSelectedCount').textContent, '2 selected');
    h.context.apiCall = async (action, payload) => { h.requests.push({ action, payload }); return { success: false, error: 'refused' }; };
    const row = { lastElementChild: {} }, spinner = { closest: () => row, remove() { this.gone = true; } }, find = h.context.document.querySelectorAll;
    h.context.document.querySelectorAll = selector => selector === '#deployBody .spinner' ? [spinner] : find(selector);
    await h.context.deployBaseConfig();
    assert.deepEqual([...h.requests[0].payload.devices].map(d => d.hostname), ['leaf-01', 'spine-01']);
    assert.deepEqual([row.lastElementChild.textContent, spinner.gone], ['refused', true]);
    search.value = 'leaf';
    h.context.bcSelectAll(false);
    assert.equal(h.element('bcSelectedCount').textContent, '0 selected');
});

test('a found base configuration that arrives during a save is no unsaved change', async () => {
    const h = harness([{hostname: 'leaf', mac: 'aa:bb:cc:dd:ee:01', ip: '192.0.2.1', serial: '', role: 'leaf', dhcp: true}]);
    for (const [during, said] of [["allBindings[0].base_config = true", false], ["allBindings[0].role = 'spine'", true]]) {
        h.events.length = 0;
        h.context.apiCall = async () => { h.run(during); return {success: true, revision: 'r', message: 'ok'}; };
        h.run('bindingsModified = true');
        await h.context.saveBindings();
        assert.equal(h.events.some(event => /still unsaved/.test(event.message)), said, during);
    }
});

test('an edit in the serial mappings counts while it is typed', () => {
    const h = harness();
    h.run("serialMappings = [{serial: 'SN1', hostname: 'leaf'}]");
    h.context.renderSerialMapping();
    assert.equal((h.element('serialMappingBody').innerHTML.match(/ oninput="serialMappings\[0\]/g) || []).length, 2);
});

test('the device list of Base Config is read whenever its tab opens', async () => {
    const h = harness();
    for (const time of [1, 2]) {
        h.context.onTabSwitch('base-config');
        assert.deepEqual(h.requests.map(r => r.action), Array(time).fill('list-devices'));
    }
});

test('a new device list of Base Config keeps the opened groups and the ticks that still mean the same device', async () => {
    const h = harness(), list = h.element('bcDeviceList'), group = open => assert[open ? 'match' : 'doesNotMatch'](list.innerHTML, /id="bcd-leaf" style=""/);
    const device = (hostname, end, expected_mac = '') => ({hostname, ip: `192.0.2.${end}`, username: 'cumulus', expected_mac, expected_serial: ''});
    const before = [device('leaf-01', 1), device('leaf-02', 2, '02:00:00:00:00:02'), device('leaf-03', 3, '02:00:00:00:00:03'), device('leaf-04', 4)];
    let devices = before;
    h.context.apiCall = async () => ({success: true, devices, groups: {leaf: devices}});
    await h.context.loadDeviceList();
    group(false);
    h.element('bcd-leaf').style.display = 'none';
    h.context.bcToggleGroup('leaf');
    for (const {ip} of before) h.context.bcSetSel(ip, true);
    // Nothing changed: neither MAC nor serial is known of two of them, and Base Config takes those
    await h.context.loadDeviceList();
    group(true);
    assert.deepEqual([h.run('bcSelected.size'), h.events.length], [4, 0]);
    // One was replaced, one has left
    devices = [before[0], before[1], device('leaf-03', 3, '02:00:00:00:00:99'), device('leaf-05', 5)];
    await h.context.loadDeviceList();
    assert.equal(h.run('[...bcSelected].join()'), '192.0.2.1,192.0.2.2');
    assert.match(h.events.at(-1).message, /no longer selected: leaf-03, leaf-04$/);
    h.context.bcToggleGroup('leaf');
    await h.context.loadDeviceList();
    group(false);
});

test('no row of a Base Config job turns for ever when its outcome stays unknown', async () => {
    const h = harness(), rows = [];
    h.context.document.querySelectorAll = selector => selector === '#deployBody .spinner'
        ? rows.filter(row => !row.gone).map(row => ({closest: () => row, remove() { row.gone = true; }})) : [];
    h.context.pollDeployJob = async () => ({success: false, unknown: true});
    rows.push({lastElementChild: {}});
    h.context.observeDeployment('base', 'Base Config', {id: '12345678-1'}, true);
    await new Promise(resolve => setImmediate(resolve));
    assert.match(rows[0].lastElementChild.textContent, /^outcome unknown/);
    rows.push({lastElementChild: {}});
    h.context.document.querySelectorAll = (find => selector => selector === '.bc-dev-cb:checked'
        ? [{dataset: {ip: '192.0.2.1', hostname: 'leaf-01'}}] : find(selector))(h.context.document.querySelectorAll);
    h.context.submitDeployment = async () => ({success: true, job: {id: 'x', complete: false}});
    await h.context.deployBaseConfig();
    assert.deepEqual(rows.map(row => row.gone), [true, true]);
    assert.equal(rows[1].lastElementChild.textContent, 'Outcome unknown');
});

test('scoped IPv6 interfaces with punctuation retain independent deployment progress rows', async () => {
    const h = harness();
    const devices = [
        { ip: 'fe80::1%eth0.100', hostname: 'vlan', username: 'cumulus' },
        { ip: 'fe80::1%eth0-100', hostname: 'dash', username: 'cumulus' },
    ];
    const rowIds = devices.map(device => 'deploy-' + h.context.rowIdFromIp(device.ip));
    assert.notEqual(rowIds[0], rowIds[1]);
    assert.equal(h.context.rowIdFromIp('192.0.2.1'), '192-0-2-1');
    assert.equal(h.context.rowIdFromIp('fe80:0:0:0:0:0:0:1%eth0.100'), h.context.rowIdFromIp(devices[0].ip));
    h.context.document.querySelectorAll = selector => selector === '.bc-dev-cb:checked'
        ? devices.map(dataset => ({ dataset })) : [];
    h.context.apiCall = async () => ({
        success: true,
        job: {
            id: 'job-2',
            complete: true,
            status: 'success',
            results: [
                { ...devices[0], success: true, message: 'VLAN applied' },
                { ...devices[1], success: false, error: 'Dash failed' },
            ],
        },
    });
    await h.context.deployBaseConfig();
    for (const rowId of rowIds) assert.ok(h.element('deployProgress').innerHTML.includes(`id="${rowId}"`));
    assert.match(h.element(rowIds[0]).innerHTML, /VLAN applied/);
    assert.doesNotMatch(h.element(rowIds[0]).innerHTML, /Dash failed/);
    assert.match(h.element(rowIds[1]).innerHTML, /Dash failed/);
    assert.equal(h.element('deployStatusText').textContent, 'Done: 1 OK, 1 failed');
});

test('Upgrade image server accepts IPv6 authorities while ZTP retains its existing validator', () => {
    const h = harness();
    for (const [input, expected] of [
        ['192.0.2.10', '192.0.2.10'],
        ['images.example:8080', 'images.example:8080'],
        ['IMAGES.EXAMPLE:8080', 'images.example:8080'],
        ['2001:0DB8:0:0:0:0:0:10', '[2001:db8::10]'],
        ['[2001:db8::10]:8080', '[2001:db8::10]:8080'],
        ['[fd00::10]:65535', '[fd00::10]:65535'],
    ]) assert.equal(h.context.upgradeImageServerRef(input), expected, input);
    for (const value of [
        '', '__IMAGE_SERVER_IP__', '2001:::1', '[2001:db8::1', '2001:db8::g',
        'http://[2001:db8::1]', '[2001:db8::1]/images', 'host/path', 'host;echo',
        'fe80::1', 'fe80::1%eth0', '[fe80::1%eth0]:8080', '[2001:db8::1%eth0]',
        '::', 'ff02::1', '0.0.0.0', '224.0.0.1', '192.0.2.999',
        '::ffff:0.0.0.0', '::ffff:224.0.0.1', '-invalid.example', 'invalid-.example', 'bad..example',
        '[2001:db8::1]:0', '[2001:db8::1]:65536', 'host:99999',
    ]) assert.equal(h.context.upgradeImageServerRef(value), '', value);
    assert.equal(h.context.isUsableImageServer('192.0.2.10'), true);
    assert.equal(h.context.isUsableImageServer('192.0.2.10:8090'), true);
    assert.equal(h.context.isUsableImageServer('192.0.2.10:99999'), false);
    assert.equal(h.context.isUsableImageServer('999.999.999.999'), false);
    assert.equal(h.context.isUsableImageServer('[2001:db8::10]'), false);
});

test('Completed upgrade with a blocked device reports an error without promising a retry', () => {
    const h = harness();
    h.context.renderUpgradeTable = () => {};
    h.context.renderUpgradeJob({id:'job', complete:true, devices:[{ip:'192.0.2.1',status:'blocked'}], worker_error:'rollback failure'});
    assert.match(h.element('upgradeStatusText').textContent, /1 blocked/);
    assert.doesNotMatch(h.element('upgradeStatusText').textContent, /retrying/);
    assert.equal(h.events.at(-1).kind, 'error');
});

test('Expired approvals are visible after reopening Provision without dispatching', async () => {
    const h = harness();
    const calls = [];
    h.context.apiCall = async action => {
        calls.push(action);
        return {expired:[{id:'123456789'}]};
    };
    await h.context.checkExpiredDeployments();
    assert.deepEqual(calls, ['base-deploy-active', 'config-deploy-active']);
    const notice = h.element('expiredDeployments');
    assert.equal(notice.hidden, false);
    assert.match(notice.textContent, /Base Config 12345678, NVUE 12345678/);
});

test('Base Config and NVUE retain the same jobs across five busy responses and page reload', async () => {
    const device = {hostname:'leaf-01', ip:'192.168.100.11', mac:'02:00:00:00:00:11', serial:'LAB10001'};
    for (const reload of [false, true]) {
        const h = harness(), waits = [], starts = [], polls = [];
        h.context.document.querySelectorAll = sel => sel === '.bc-dev-cb:checked' ? [{dataset:device}] : [];
        h.context.setTimeout = (fn, delay) => delay === 10000 ? waits.push(fn) : fn();
        let restored = false;
        h.context.apiCall = async (action, payload) => {
            if (action === 'list-generated-configs') return {success:true,filename:'leaf-01.yaml',config_sha256:'abc'};
            const id = action.split('-')[0] + '-job-id';
            const job = {id, complete:false, devices:[device], results:[]};
            if (action.endsWith('-start')) starts.push(id);
            if (action.endsWith('-status')) {
                assert.equal(payload.job_id, id);
                assert.equal(payload.observe_only, reload);
                polls.push(id);
                if (!restored) return {success:false, error_code:'inventory_busy', error:'Inventory temporarily busy'};
                Object.assign(job, {complete:true, status:'success',results:[{...device, success:true}]});
            }
            return {success:true, job};
        };
        const pending = [];
        if (reload) await h.context.checkExpiredDeployments();
        else {
            pending.push(h.context.deployBaseConfig());
            await h.context.deployGeneratedConfig(device.hostname, device.ip);
            pending.push(h.confirmations.pop().callback());
        }
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(polls.length,10);
        assert.equal(h.element('btnDeploy').disabled,true);
        assert.match(h.element('deployStatusText').textContent,/Outcome unknown/);
        assert.match(h.element('activeDeployments').textContent,/Base Config.*NVUE/);
        await h.context.deployBaseConfig();
        await h.context.deployGeneratedConfig(device.hostname, device.ip);
        assert.equal(h.confirmations.length,0);
        assert.deepEqual(starts, reload ? [] : ['base-job-id','config-job-id']);
        restored = true;
        waits.forEach(fn => fn());
        await Promise.all(pending);
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(polls.length,12);
        assert.equal(h.element('btnDeploy').disabled,false);
        assert.equal(h.element('activeDeployments').hidden,true);
        assert.match(h.element('deployStatusText').textContent, /Done|completed/);
        assert.ok(!h.events.some(event => event.message.includes('Deploy failed')));
    }
});

test('Upgrade candidate refresh and confirmation ignore an unsaved ZTP server', async () => {
    const h = upgradeHarness();
    h.element('ztpImageServer').dataset.saved = '192.168.100.200';
    h.element('ztpImageServer').value = '192.168.100.230';
    h.context.fetch = async () => new Response(JSON.stringify({
        ...await h.candidates('5.14.0').json(), server_ip:'192.168.100.200',
    }) + '\n');
    await h.context.loadUpgradeCandidates();
    assert.equal(h.context.getUpgradePayload([h.row]).server_ip, '192.168.100.200');
    await h.context.runUpgradePrecheck();
    h.context.startUpgradeJob();
    assert.match(h.confirmations.pop().message, /Image server: <code>192\.168\.100\.200/);
    h.element('ztpImageServer').dataset.saved = '192.168.100.230';
    h.context.syncUpgradeServerIPFromZTP();
    assert.equal(h.element('upgradeServerIP').value, '192.168.100.230');
    assert.equal(h.run('upgradeDevices[0].precheck_revision'), undefined);
});

test('Upgrade has the filters of Handover, and a hidden row stays selected and is counted', async () => {
    // 550 rows and no filter: a pod could only be ticked one by one.
    const h = harness();
    const devices = [['ew-p1-leaf-01', 'compute_p1_leaf', true], ['ew-p1-leaf-02', 'compute_p1_leaf', false], ['ew-p2-leaf-01', 'compute_p2_leaf', true], ['ns-leaf-01', 'ns_leaf', true]]
        .map(([hostname, role, reachable], i) => ({ ip: '192.0.2.' + (i + 1), hostname, role, reachable, startup_config: true, current_version: '5.14.0' }));
    h.run(`upgradeDevices = ${JSON.stringify(devices)}`);
    h.element('upgradeImage').value = 'x.bin';
    h.element('upgradeTargetVersion').value = '5.16.1';
    const known = { 'ew-p1-leaf-01': ['EW', 'EW-P1', 'commissioning'], 'ew-p1-leaf-02': ['EW', 'EW-P1', 'commissioning'], 'ew-p2-leaf-01': ['EW', 'EW-P2', 'handed_over'], 'ns-leaf-01': ['NS', '', 'commissioning'] };
    h.context.window.NFAAnalysisScope = { hostKey: name => name.toLowerCase(), load: async () => Object.entries(known).map(([hostname, [fabric, plane, state]]) => ({ hostname, fabric, plane, state })),
        active: s => s.fabric !== 'all' || s.plane !== 'all' || s.state !== 'all', fabricLabel: f => f, fabrics: () => ['EW', 'NS'], planes: () => ['EW-P1', 'EW-P2'],
        matches: (d, s) => ['fabric', 'plane', 'state'].every(key => s[key] === 'all' || d[key] === s[key]) };
    // The table as the page draws it: one row and one box for each device.
    let boxes = [];
    const draw = () => {
        h.context.renderUpgradeTable();
        boxes = [...h.element('upgradeBody').innerHTML.matchAll(/<tr id="[^"]*" (hidden)? onclick[^>]*>\s*<td><input[^>]*data-index="(\d+)" data-ip="([^"]*)" (disabled)? (checked)?/g)]
            .map(([, hidden, index, ip, disabled, checked]) => { const row = { hidden: !!hidden }; return { dataset: { index, ip }, disabled: !!disabled, checked: !!checked, closest: () => row }; });
        h.context.syncUpgradeSelectAll();
    };
    h.context.document.querySelectorAll = selector => selector === '.upgrade-dev-cb' ? boxes : selector === '.upgrade-dev-cb:checked' ? boxes.filter(b => b.checked) : [];
    h.context.Option = class { constructor(text, value) { this.text = text; this.value = value; } };
    for (const id of ['upgradeFabricFilter', 'upgradePlaneFilter']) Object.assign(h.element(id), { replaceChildren() {}, add() {} });
    const shown = () => boxes.filter(b => !b.closest().hidden).map(b => devices[b.dataset.index].hostname);
    const info = () => h.element('upgradeListInfo').textContent;
    draw();
    assert.equal(boxes.length, 4);
    await h.context.loadUpgradeGroups();
    assert.equal(info(), '4 of 4 switches');
    assert.match(h.element('upgradeRoleFilter').innerHTML, /compute_p1_leaf[\s\S]*ns_leaf/);
    h.element('upgradePlaneFilter').value = 'EW-P1';
    h.context.filterUpgradeRows();
    assert.deepEqual(shown(), ['ew-p1-leaf-01', 'ew-p1-leaf-02']);
    h.context.upgradeSelectAll(true, false);
    assert.deepEqual([...h.run('[...upgradeSelected]')], ['192.0.2.1']);
    // Another plane: what was chosen before stays, is counted, and drawn again as chosen.
    h.element('upgradePlaneFilter').value = 'EW-P2';
    h.context.filterUpgradeRows();
    assert.deepEqual([shown(), info()], [['ew-p2-leaf-01'], '1 of 4 switches · 1 selected outside these filters']);
    h.context.upgradeSelectAll(true, false);
    draw();
    assert.deepEqual([shown(), info()], [['ew-p2-leaf-01'], '1 of 4 switches · 1 selected outside these filters']);
    assert.deepEqual([...h.context.selectedUpgradeDevices()].map(d => d.hostname), ['ew-p1-leaf-01', 'ew-p2-leaf-01']);
    // The box in the header takes the shown rows only, None takes all.
    h.context.upgradeSelectAll(false, false);
    assert.deepEqual([...h.run('[...upgradeSelected]')], ['192.0.2.1']);
    h.context.upgradeSelectAll(false);
    assert.equal(h.run('upgradeSelected.size'), 0);
    h.element('upgradePlaneFilter').value = 'all';
    for (const [text, names] of [['NS-', ['ns-leaf-01']], ['192.0.2.2', ['ew-p1-leaf-02']], ['p2_leaf', ['ew-p2-leaf-01']], ['none', []]]) {
        h.element('upgradeSearch').value = text;
        h.context.filterUpgradeRows();
        assert.deepEqual(shown(), names, text);
    }
    h.element('upgradeSearch').value = '';
    h.element('upgradeRoleFilter').value = 'compute_p1_leaf';
    h.element('upgradeStateFilter').value = 'handed_over';
    h.context.filterUpgradeRows();
    assert.deepEqual(shown(), []);
    // Without the groups the search box and the roles still work.
    h.element('upgradeStateFilter').value = 'all';
    h.context.window.NFAAnalysisScope.load = async () => { throw new Error('offline'); };
    await h.context.loadUpgradeGroups();
    assert.equal(h.element('upgradeFabricFilter').disabled, true);
    assert.deepEqual(shown(), ['ew-p1-leaf-01', 'ew-p1-leaf-02']);
});

test('Upgrade None clears even temporarily disabled selections and keeps the header in sync', () => {
    const h = upgradeHarness(), all = h.element('upgradeSelectAllBox');
    h.context.document.querySelectorAll = selector => {
        const row = h.element('upgradeBody').innerHTML;
        const cb = {dataset:{ip:h.row.ip, index:'0'}, checked:row.includes(' checked '), disabled:row.includes(' disabled '), closest:() => ({hidden:false})};
        return selector === '.upgrade-dev-cb' || (selector === '.upgrade-dev-cb:checked' && cb.checked) ? [cb] : [];
    };
    function select(version) {
        h.element('upgradeImage').value = 'cumulus-linux-' + version + '-mlx.bin';
        h.context.onUpgradeImageChange();
        return h.context.selectedUpgradeDevices().length;
    }
    assert.equal(select('5.16.1'), 1);
    assert.equal(all.checked, true);
    assert.equal(select('5.14.0'), 0);
    assert.equal(all.checked, false);
    assert.equal(all.disabled, true);
    h.context.upgradeSelectAll(false);
    assert.equal(select('5.16.1'), 0);
    assert.equal(all.disabled, false);
    assert.equal(all.checked, false);
    const shown = {closest:() => ({hidden:false})};
    const first = {dataset:{ip:h.row.ip}, checked:true, ...shown};
    h.context.document.querySelectorAll = () => [first, {dataset:{ip:'192.0.2.15'}, checked:false, ...shown}];
    h.context.upgradeSetSel(h.row.ip, true);
    assert.equal(all.indeterminate, true);
    h.context.upgradeSelectAll(false);
    assert.equal(all.indeterminate, false);
    assert.equal(first.checked, false);
});

test('Upgrade server override survives refresh without modifying the saved ZTP input', () => {
    const h = harness();
    h.element('ztpImageServer').value = h.element('ztpImageServer').dataset.saved = '192.0.2.10';
    h.context.syncUpgradeServerIPFromZTP();
    assert.equal(h.element('upgradeServerIP').value, '192.0.2.10');
    h.element('upgradeServerIP').value = '2001:db8::10';
    h.context.onUpgradeServerInput();
    h.run(`upgradeDetectedServerIP = '192.0.2.20'`);
    h.context.syncUpgradeServerIPFromZTP();
    assert.equal(h.element('upgradeServerIP').value, '2001:db8::10');
    assert.equal(h.element('ztpImageServer').value, '192.0.2.10');
    assert.match(h.element('upgradeServerInfo').innerHTML, /Upgrade only/);
    assert.equal(h.requests.length, 0);
});

test('recovered upgrade job keeps its IPv6 server through later default refreshes', () => {
    const h = harness();
    h.element('ztpImageServer').value = h.element('ztpImageServer').dataset.saved = '192.0.2.10';
    h.context.attachUpgradeJob({ id: 'existing-job', server_ip: '[2001:db8::10]:8080', complete: true, devices: [] });
    h.context.syncUpgradeServerIPFromZTP();
    assert.equal(h.element('upgradeServerIP').value, '[2001:db8::10]:8080');
    assert.equal(h.element('ztpImageServer').value, '192.0.2.10');
});

test('Upgrade payload accepts IPv6 devices and canonically brackets the separate image server', () => {
    const h = harness();
    h.element('upgradeImage').value = 'cumulus-5.16.1.bin';
    h.element('upgradeTargetVersion').value = '5.16.1';
    h.element('upgradeServerIP').value = '2001:db8::10';
    h.element('upgradeBaseAfter').checked = true;
    h.element('upgradeStopOnFailure').checked = true;
    const devices = [{ hostname: 'v6', ip: 'fe80::1%eth0' }, { hostname: 'v4', ip: '192.0.2.1' }];
    const payload = h.context.getUpgradePayload(devices);
    assert.equal(payload.server_ip, '[2001:db8::10]');
    assert.equal(payload.devices[0].ip, 'fe80::1%eth0');
    assert.equal(payload.devices.length, 2);
    assert.equal(payload.base_config_after, true);
    assert.equal(payload.stop_on_failure, true);
    h.element('upgradeServerIP').value = '[fe80::10%eth0]';
    assert.equal(h.context.getUpgradePayload(devices), null);
    assert.match(h.events.at(-1).message, /Link-local image servers are not supported/);
});

test('Discovery saves only the loaded generation and ignores a late settings response', async () => {
    const h = harness();
    const calls = [];
    let finish;
    h.context.apiCall = async (action, data) => {
        if (action === 'get-dhcp-config') return new Promise(resolve => { finish = resolve; });
        calls.push(data);
        return {success:true, settings_revision:'saved'};
    };
    const late = h.context.loadDiscoverySettings();
    await h.context.saveDiscoverySettings();
    const first = finish;
    const failed = h.context.loadDiscoverySettings();
    finish({success:false});
    await failed;
    await h.context.saveDiscoverySettings();
    assert.equal(calls.length, 0);
    const current = h.context.loadDiscoverySettings();
    finish({success:true, settings_revision:'current', auto_base_config:false, scan_interval:0});
    await current;
    first({success:true, settings_revision:'stale', auto_base_config:true, scan_interval:300});
    await late;
    h.element('discoveryRange').value = '192.168.100.35';
    await h.context.saveDiscoverySettings();
    await h.context.saveDiscoverySettings();
    assert.deepEqual(calls.map(x => x.settings_revision), ['current', 'saved']);
    assert.equal(calls[0].auto_base_config, false);
    assert.equal(calls[0].scan_interval, 0);
});

test('Serial Auto-fill ignores unsaved rows and carries the Inventory revision on Save', async () => {
    const h = harness([{serial:'SN11',hostname:'leaf1'},{serial:'SN22',hostname:'leaf2',commented:true}]);
    h.run("serialRevision='s'; inventoryRevision='i'; bindingsModified=true");
    await h.context.autoFillFromInventory();
    assert.equal(h.run('serialMappings.length'), 0);
    h.run('bindingsModified=false');
    await h.context.autoFillFromInventory();
    assert.equal(h.run('serialMappings.length'), 1);
    h.context.apiCall = async (action, payload) => {
        assert.equal(action, 'save-serial-mapping');
        assert.equal(payload.inventory_revision, 'i');
        h.requests.push(payload);
        return {success:true, mappings:payload.mappings, revision:'updated'};
    };
    await h.context.saveSerialMapping();
    assert.equal(h.requests.length, 1);
});

test('Serial Auto-fill shows both swapped mappings and rejects a different serial for an assigned name', async () => {
    const bindings = [{serial:'LAB10001',hostname:'leaf-01'}, {serial:'LAB10002',hostname:'leaf-02'}];
    const h = harness(bindings);
    h.run("serialRevision='s'; inventoryRevision='i'; serialMappings=[{serial:'LAB10001',hostname:'leaf-02'},{serial:'LAB10002',hostname:'leaf-01'}]");
    await h.context.autoFillFromInventory();
    assert.equal(h.events.at(-1).kind, 'error');
    const message = h.element('serialMappingStatus').textContent;
    assert.match(message, /LAB10001 → leaf-02 .*LAB10001 → leaf-01/);
    assert.match(message, /LAB10002 → leaf-01 .*LAB10002 → leaf-02/);
    h.run("serialMappings=[{serial:'OTHER',hostname:'Leaf-01.'}]");
    await h.context.autoFillFromInventory();
    assert.equal(h.events.at(-1).kind, 'error');
    assert.equal(h.run('serialMappings.length'), 1);
    h.run("serialMappings=[]");
    await h.context.autoFillFromInventory();
    assert.deepEqual(JSON.parse(h.run('JSON.stringify(serialMappings)')), bindings);
});

test('a refused save lists every difference in a dialog that stays open', async () => {
    const h = harness([{hostname:'leaf-01',ip:'192.0.2.1',mac:'aa:bb:cc:dd:ee:01',role:'leaf',dhcp:false}]);
    const differences = Array.from({length:12}, (_, i) => ({hostname:`leaf-<${i}>`, inventory:'role leaf', devices_yaml:'role spine'}));
    h.context.apiCall = async () => ({success:false, error:'12 devices differ', differences});
    h.run('bindingsModified = true');
    await h.context.saveBindings();
    assert.equal(h.events.length, 0);
    const [dialog] = h.confirmations;
    assert.equal(dialog.title, 'Inventory was not saved');
    assert.equal(dialog.callback, null);
    for (let i = 0; i < 12; i++) assert.ok(dialog.message.includes(`leaf-&lt;${i}&gt;: role leaf → role spine`), String(i));
    assert.match(dialog.message, /12<\/strong> devices differ/);
    assert.equal(h.run('bindingsModified'), true);
    assert.equal(h.element('btnSaveBindings').disabled, false);
    // Any other refusal stays a toast.
    h.context.apiCall = async () => ({success:false, error:'Duplicate hostname', differences:[]});
    await h.context.saveBindings();
    assert.equal(h.confirmations.length, 1);
    assert.deepEqual(h.events.at(-1), {message:'Save failed: Duplicate hostname', kind:'error'});
});

test('Export to devices.yaml shows the same list of differences', async () => {
    const h = harness();
    h.setDiscovered([{hostname:'leaf-01',ip:'192.168.100.11',discovered_mac:'02:00:00:00:00:11',device_type:'provisioned'}]);
    h.context.apiCall = async () => ({success:false, error:'x', differences:[{hostname:'leaf-02', inventory:'192.0.2.2', devices_yaml:''}]});
    await h.context.exportDiscoveredToDevicesYaml();
    await h.confirmations.shift().callback();
    assert.equal(h.confirmations[0].title, 'Inventory was not saved');
    assert.match(h.confirmations[0].message, /1<\/strong> device differs .*leaf-02: 192\.0\.2\.2 → missing/);
    assert.equal(h.events.length, 0);
});

test('a dialog without an action offers only the button that closes it', () => {
    const h = harness();
    const source = script.slice(script.indexOf('function showConfirmModal('), script.indexOf('function closeConfirmModal('));
    h.run(source);
    h.context.showConfirmModal('Inventory was not saved', 'text', null, '', 'Close');
    assert.equal(h.element('.btn-confirm-action').style.display, 'none');
    assert.equal(h.element('.confirm-modal-footer .btn-cancel').textContent, 'Close');
    h.context.showConfirmModal('Delete Binding', 'text', () => {});
    assert.equal(h.element('.btn-confirm-action').style.display, '');
    assert.equal(h.element('.btn-confirm-action').textContent, 'Delete');
    assert.equal(h.element('.confirm-modal-footer .btn-cancel').textContent, 'Cancel');
});

test('the mapping table names lines ZTP refuses and says why it could not load', async () => {
    const h = harness();
    const status = h.element('serialMappingStatus');
    const load = async reply => { h.context.apiCall = async () => reply; await h.context.loadSerialMapping(); };
    const mappings = [{serial:'SN1', hostname:'leaf-01'}];
    await load({success:true, revision:'r', mappings, commented_lines:[1, 2, 3, 4, 5, 6, 7]});
    assert.match(status.textContent, /lines 1, 2, 3, 4, 5 and 2 more\. ZTP refuses the whole file\. Click Save/);
    assert.equal(h.element('serialSave').disabled, false);
    assert.equal(h.run('serialMappings.length'), 1);
    await load({success:true, revision:'r', mappings, commented_lines:[]});
    assert.equal(status.textContent, '');
    await load({success:false, error:'Invalid serial mapping on line 3'});
    assert.equal(status.textContent, 'Unable to load mappings. Invalid serial mapping on line 3. Click Reload to retry.');
    assert.equal(h.element('serialSave').disabled, true);
    await load(null);
    assert.equal(status.textContent, 'Unable to load mappings. Click Reload to retry.');
});

test('CSV round-trips disabled, planned rows without addresses', async () => {
    for (const language of ['en-US', 'tr-TR']) {
        const h = harness([{hostname:'leaf3',ip:'',serial:'SN33',mac:'-',role:'spine',dhcp:true,commented:true}]);
        const window = { navigator: { language }, Blob };
        vm.runInNewContext(csvFile, { window });
        h.context.nfaCSV = window.nfaCSV;
        h.context.downloadBindingsCSV();
        const csv = await h.blobs[0].text();
        assert.match(csv, language === 'tr-TR' ? /^Hostname;MAC;/ : /^Hostname,MAC,/);
        const loaded = harness();
        loaded.import(csv);
        const [row] = loaded.state();
        assert.equal(row.ip, '');
        assert.equal(row.serial, 'SN33');
        assert.equal(row.commented, true);
        assert.equal(row.role, 'spine');
    }
});

test('tab navigation preserves the script, serial and DHCP drafts without a save', async () => {
    const h = harness();
    const calls = [];
    for (const fn of ['loadDHCPHosts','updateDhcpLiveBtn','restartDhcpLogTimer','stopDhcpLog',
                      'loadGeneratedConfigs','applyDhcpConfigError']) h.context[fn] = () => {};
    h.context.renderDHCPPoolCards = pools => { h.element('lease').value = pools[0].lease_time; };
    h.context.apiCall = async action => {
        calls.push(action);
        if (action === 'get-dhcp-config') return {success:true, revision:'d', pools:[{lease_time:480}]};
        return {success:true, ztp_script:{success:true, revision:'s', content:'original'},
            serial_mapping:{success:true, revision:'m', mappings:[]}};
    };
    await h.context.loadZTPScript();
    await h.context.loadDHCPConfig();
    h.element('ztpEditor').value = 'custom';
    h.run("serialMappings.push({serial:'SN22',hostname:'leaf2'})");
    h.element('lease').value = 7200;
    h.context.onTabSwitch('ztp-script');
    h.context.onTabSwitch('dhcpd');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.element('ztpEditor').value, 'custom');
    assert.equal(h.run('serialMappings[0].serial'), 'SN22');
    assert.equal(h.element('lease').value, 7200);
    assert.deepEqual(calls, ['load-ztp-tab', 'get-dhcp-config', 'get-dhcp-config']);       // the second one counts the free addresses
});

test('an oversized IPv6 discovery range is rejected without sending a request', async () => {
    const h = harness();
    h.element('discoveryRange').value = '2001:db8::/64';
    await h.context.saveDiscoverySettings();
    assert.equal(h.requests.length, 0);
    assert.match(h.events[0].message, /1,500/);
});

test('ZTP mapping load failure, incomplete edits and stale writes preserve rows', async () => {
    const h = harness();
    const rows = [{ serial: 'S1', hostname: 'leaf' }];
    let reply = { success: false };
    const calls = [];
    h.context.apiCall = async (action, data) => {
        if (action === 'load-ztp-tab') return { success: true, serial_mapping: reply };
        if (action === 'get-serial-mapping') return reply;
        calls.push(data);
        return { success: false, error_code: 'revision_conflict', error: 'reload' };
    };
    await h.context.loadZTPScript();
    await h.context.saveSerialMapping();
    assert.equal(calls.length, 0);
    assert.equal(h.element('serialEditor').disabled, true);
    reply = { success: true, revision: 'v1', mappings: rows };
    await h.context.loadSerialMapping();
    rows[0].hostname = '';
    await h.context.saveSerialMapping();
    assert.equal(calls.length, 0);
    rows[0].hostname = 'leaf-a';
    await h.context.saveSerialMapping();
    assert.equal(calls[0].revision, 'v1');
    assert.equal(h.element('serialSave').disabled, true);
    assert.equal(h.run('serialMappings[0].hostname'), 'leaf-a');
});

test('Scan uses only reviewed discovery settings, including an automatic DHCP range', async () => {
    const h = harness();
    const requests = [];
    h.context.apiCall = async (action, payload) => {
        if (action === 'get-dhcp-config') return {success:true, settings_revision:'A',
            configured_discovery_range:'', discovery_range:'192.0.2.11', auto_base_config:false};
        if (action === 'save-post-provision') return {success:true, settings_revision:'B', discovery_range:'192.0.2.77'};
        requests.push(payload);
        return {success:false, error:'blocked'};
    };
    await h.context.runSubnetScan();
    await h.context.loadDiscoverySettings();
    h.element('autoBaseConfig').checked = true;
    await h.context.runSubnetScan();
    h.element('autoBaseConfig').checked = false;
    h.element('discoveryRange').value = '192.0.2.13';
    await h.context.runSubnetScan();
    assert.equal(requests.length, 0);
    h.element('discoveryRange').value = '';
    await h.context.runSubnetScan();
    assert.equal(requests[0].settings_revision, 'A');
    assert.equal(requests[0].discovery_range, '192.0.2.11');
    await h.context.saveDiscoverySettings();
    await h.context.runSubnetScan();
    assert.equal(requests[1].settings_revision, 'B');
    assert.equal(requests[1].discovery_range, '192.0.2.77');
});

test('changing OS image clears an unknown target and invalidates even a late Precheck', async () => {
    const h = harness();
    const image = h.element('upgradeImage');
    image.value = 'cumulus-linux-5.16.1-mlx.bin';
    h.element('ztpImageServer').value = h.element('ztpImageServer').dataset.saved = '192.0.2.10';
    h.context.onUpgradeImageChange();
    assert.equal(h.element('upgradeTargetVersion').value, '5.16.1');
    const device = {ip:'192.0.2.11', hostname:'leaf', expected_mac:'aa:bb:cc:dd:ee:ff', reachable:true,
        precheck_ok:true, precheck_revision:'old', checks:['OK']};
    h.run('upgradeDevices = [' + JSON.stringify(device) + ']');
    h.context.selectedUpgradeDevices = () => h.run('upgradeDevices');
    h.context.startUpgradeJob();
    assert.match(h.confirmations[0].message, /Target version: <code>5\.16\.1/);
    let finish;
    h.context.apiCall = () => new Promise(resolve => { finish = resolve; });
    const pending = h.context.runUpgradePrecheck();
    image.value = 'maintenance-5.17.0.bin';
    h.context.onUpgradeImageChange();
    finish({success:true, results:[device]});
    await pending;
    assert.equal(h.element('upgradeTargetVersion').value, '');
    assert.equal(h.context.getUpgradePayload([device]), null);
    assert.equal(h.run('upgradeDevices[0].precheck_revision'), undefined);
    assert.equal(h.run('upgradeDevices[0].checks'), undefined);
    assert.equal(h.element('upgradeStatusText').textContent, '');
    h.element('upgradeTargetVersion').value = '5.17.0';
    h.context.startUpgradeJob();
    assert.equal(h.confirmations.length, 1);
    assert.match(h.events.at(-1).message, /Run Precheck/);
});

test('repeating Precheck revokes the previous approval while waiting and after failure', async () => {
    const h = harness();
    h.element('upgradeImage').value = 'cumulus-linux-5.16.1-mlx.bin';
    h.element('ztpImageServer').value = h.element('ztpImageServer').dataset.saved = '192.0.2.10';
    h.context.onUpgradeImageChange();
    const device = {ip:'192.0.2.11', hostname:'leaf', expected_mac:'aa:bb:cc:dd:ee:ff', reachable:true};
    const approved = {...device, precheck_ok:true, precheck_revision:'first', checks:['OK']};
    const other = {...approved, ip:'192.0.2.12', hostname:'leaf2', expected_mac:'aa:bb:cc:dd:ee:00'};
    h.run('upgradeDevices = ' + JSON.stringify([device, other]));
    h.context.upgradeSetSel(device.ip, true);
    h.context.document.querySelectorAll = selector =>
        selector === '.upgrade-dev-cb:checked' ? [{dataset:{index:'0'}}] : [];
    for (const failure of [
        {success:true, results:[{...device, precheck_ok:false, precheck_revision:'', checks:['Image unreachable']}]},
        {success:false, error:'Request timed out'},
    ]) {
        h.context.apiCall = async () => ({success:true, results:[approved]});
        await h.context.runUpgradePrecheck();
        h.context.startUpgradeJob();
        const previous = h.confirmations.pop();
        assert.ok(previous);
        let finish;
        h.context.apiCall = () => new Promise(resolve => { finish = resolve; });
        const pending = h.context.runUpgradePrecheck();
        h.context.startUpgradeJob();
        assert.equal(h.confirmations.length, 0, 'Start during a repeat check used the old approval');
        finish(failure);
        await pending;
        assert.doesNotMatch(h.element('upgradeStatusText').textContent, /^Prechecking/);
        assert.equal(h.run('upgradeDevices[1].precheck_revision'), 'first');
        h.context.apiCall = async () => assert.fail('stale confirmation posted an upgrade');
        await previous.callback();
        h.context.startUpgradeJob();
        assert.equal(h.confirmations.length, 0);
    }
});

test('restored upgrade reflects the running batch and both false options, unlocking on completion', async () => {
    const h = harness();
    h.context.pollUpgradeStatus = () => {};
    const job = {id:'queue', complete:false, batch_size:8, stop_on_failure:false, base_config_after:false,
        image_name:'sample.bin', server_ip:'192.0.2.10', target_version:'5.17.0', devices:[]};
    h.element('upgradeImage').options = [{value:job.image_name}];
    h.element('upgradeBatchSize').value = '1';
    h.element('upgradeStopOnFailure').checked = true;
    h.element('upgradeBaseAfter').checked = true;
    h.context.apiCall = async () => ({success:true, job});
    await h.context.recoverActiveUpgradeJob();
    assert.equal(h.element('upgradeBatchSize').value, '8');
    assert.equal(h.element('upgradeStopOnFailure').checked, false);
    assert.equal(h.element('upgradeBaseAfter').checked, false);
    const controls = ['upgradeBatchSize','upgradeStopOnFailure','upgradeBaseAfter','upgradeImage',
        'upgradeTargetVersion','upgradeServerIP','btnUpgradePrecheck'];
    for (const id of controls) assert.equal(h.element(id).disabled, true, id);
    h.context.renderUpgradeJob({...job, complete:true});
    for (const id of controls) assert.equal(h.element(id).disabled, false, id);
});

test('Refresh unlocks upgrade controls after a missed job completion only on a confirmed empty job list', async () => {
    const h = harness();
    h.context.pollUpgradeStatus = () => {};
    h.context.attachUpgradeJob({id:'previous', complete:false, devices:[]});
    h.context.apiCall = async () => ({success:false, error:'offline'});
    await h.context.recoverActiveUpgradeJob();
    assert.equal(h.element('upgradeStopOnFailure').disabled, true);
    h.context.apiCall = async () => ({success:true, job:null});
    await h.context.recoverActiveUpgradeJob();
    assert.equal(h.element('upgradeStopOnFailure').disabled, false);
    assert.equal(h.element('btnCancelUpgrade').style.display, 'none');
    assert.equal(h.element('btnStartUpgrade').disabled, false);
    assert.equal(h.run('upgradeJobId'), null);
    assert.equal(h.run('_lastUpgradeJob'), null);
});

function upgradeHarness() {
    const h = harness();
    const row = {ip:'192.0.2.11', hostname:'leaf-01', expected_mac:'02:00:00:00:00:01',
        current_version:'5.14.0', reachable:true, startup_config:true};
    h.run(`ztpLoaded = true; upgradeDevices = [${JSON.stringify(row)}]; upgradeSelected.add('192.0.2.11')`);
    h.element('ztpImageServer').value = h.element('ztpImageServer').dataset.saved = '192.0.2.77';
    h.element('upgradeImage').value = 'cumulus-linux-5.15.1-mlx.bin';
    h.context.onUpgradeImageChange();
    h.context.TextDecoder = TextDecoder;
    h.context.document.querySelectorAll = sel => sel === '.upgrade-dev-cb:checked' ? [{dataset:{index:'0'}}] : [];
    h.context.apiCall = async action => {
        if (action === 'upgrade-active') return {success:true, job:null};
        assert.equal(action, 'upgrade-precheck');
        return {success:true, results:[{...row, precheck_ok:true, precheck_revision:'rev-1', checks:['OK']}]};
    };
    h.candidates = version => new Response(JSON.stringify({
        success:true, done:true, devices:[{...row, current_version:version}],
        images:[{name:h.element('upgradeImage').value, version:'5.15.1'}],
    }) + '\n');
    h.row = row;
    return h;
}

test('a partial upgrade scan revokes Precheck and sorting cannot revive stale rows or confirmations', async () => {
    const h = upgradeHarness();
    await h.context.runUpgradePrecheck();
    h.context.startUpgradeJob();
    const previous = h.confirmations.pop();
    assert.ok(previous);
    h.context.fetch = async () => new Response('');
    const scan = h.context.loadUpgradeCandidates();
    assert.equal(h.element('btnStartUpgrade').disabled, true);
    assert.equal(h.run('upgradeDevices[0].precheck_revision'), undefined);
    await previous.callback();
    await scan;
    h.element('usort-hostname').closest = () => ({classList:{add(){}}});
    h.context.sortUpgrade('hostname');
    assert.match(h.element('upgradeBody').innerHTML, /Stream ended/);
    h.context.startUpgradeJob();
    assert.equal(h.confirmations.length, 0);
    assert.equal(h.element('btnUpgradePrecheck').disabled, true);
    h.context.fetch = async () => h.candidates('5.14.0');
    await h.context.loadUpgradeCandidates();
    assert.equal(h.element('btnUpgradePrecheck').disabled, false);
    h.context.startUpgradeJob();
    assert.equal(h.confirmations.length, 0);
    await h.context.runUpgradePrecheck();
    h.context.startUpgradeJob();
    assert.equal(h.confirmations.length, 1);
});

test('only the newest Upgrade scan can publish progress, errors, results and recovered jobs', async () => {
    const h = upgradeHarness();
    const pending = [];
    h.context.fetch = () => new Promise(resolve => pending.push(resolve));
    const oldResult = h.context.loadUpgradeCandidates();
    const oldProgress = h.context.loadUpgradeCandidates();
    const oldError = h.context.loadUpgradeCandidates();
    const latest = h.context.loadUpgradeCandidates();
    pending[3](h.candidates('5.15.1'));
    await latest;
    const current = h.element('upgradeBody').innerHTML;
    pending[2](new Response(''));
    pending[1](new Response('{"device":"stale"}\n'));
    pending[0](h.candidates('5.14.0'));
    await Promise.all([oldResult, oldProgress, oldError]);
    assert.equal(h.element('upgradeBody').innerHTML, current);
    assert.equal(h.run('upgradeDevices[0].current_version'), '5.15.1');

    let finish;
    const waiting = new Promise(resolve => {
        h.context.apiCall = () => new Promise(done => { finish = done; resolve(); });
    });
    h.context.fetch = async () => h.candidates('5.14.0');
    const lateJob = h.context.loadUpgradeCandidates();
    await waiting;
    h.context.apiCall = async () => ({success:true, job:null});
    h.context.fetch = async () => h.candidates('5.15.1');
    await h.context.loadUpgradeCandidates();
    finish({success:true, job:{id:'stale', complete:true, devices:[]}});
    await lateJob;
    assert.equal(h.run('upgradeJobId'), null);
    assert.equal(h.run('upgradeDevices[0].current_version'), '5.15.1');
});

test('changing targets clears old job details while retaining the verified running version', async () => {
    const h = upgradeHarness();
    await h.context.runUpgradePrecheck();
    h.context.attachUpgradeJob({id:'old', complete:true,
        devices:[{...h.row, status:'failed', error:'Verify reboot', message:'Previous target'}]});
    assert.match(h.element('upgradeBody').innerHTML, /Verify reboot/);
    assert.equal(h.run('upgradeDevices[0].precheck_revision'), undefined);
    h.element('upgradeImage').value = 'cumulus-linux-5.16.1-mlx.bin';
    h.context.onUpgradeImageChange();
    assert.equal(h.element('upgradeStatusText').textContent, '');
    await h.context.runUpgradePrecheck();
    assert.equal(h.element('upgradeStatusText').textContent, 'Precheck: 1/1 OK');
    assert.doesNotMatch(h.element('upgradeBody').innerHTML, /failed|Verify reboot|Previous target/);
    assert.match(h.element('upgradeBody').innerHTML, /candidate[\s\S]*OK/);
    h.context.attachUpgradeJob({id:'new', complete:true,
        devices:[{...h.row, status:'done', current_version:'5.16.1'}]});
    h.context.onUpgradeImageChange();
    assert.match(h.element('upgradeBody').innerHTML, /already/);
    assert.equal(h.run('upgradeDevices[0].current_version'), '5.16.1');
});

test('unmatched Upgrade job devices stay visible separately and cannot be selected', () => {
    const h = upgradeHarness();
    const old = {...h.row, expected_mac:'02:00:00:00:00:02', hostname:'old-leaf', status:'failed',
        error:'Verify reboot <after switch replacement>'};
    const job = {id:'old', complete:true, devices:[old]};
    h.context.renderUpgradeJob(job);
    const panel = h.element('unmatchedUpgradeTargets');
    assert.equal(panel.hidden, false);
    assert.match(panel.innerHTML, /old-leaf[\s\S]*192\.0\.2\.11[\s\S]*failed[\s\S]*Verify reboot &lt;after/);
    assert.doesNotMatch(panel.innerHTML, /onclick|checkbox|<after/);
    assert.doesNotMatch(h.element('upgradeBody').innerHTML, /old-leaf|failed|Verify reboot/);
    assert.match(h.element('upgradeBody').innerHTML, /candidate/);
    h.run('upgradeDevices = []');
    h.context.renderUpgradeJob(job);
    assert.match(panel.innerHTML, /Verify reboot/);
    h.context.onUpgradeImageChange();
    assert.equal(panel.hidden, true);
    assert.equal(panel.innerHTML, '');
});

test('a switch without a confirmed upgrade result is listed until it is released', async () => {
    const h = upgradeHarness();
    const until = 1767225600;
    const reserved = ['old-leaf <1>', 'old-leaf-2'].map((hostname, i) => ({
        job_id:'job-1', hostname, ip:`192.0.2.2${i}`, target_version:'5.15.1', error:'Upgrade timeout', until}));
    const requests = [];
    h.context.apiCall = async (action, payload) => {
        requests.push([action, payload]);
        return {success:true, job:null, reserved:action === 'upgrade-active' ? reserved : reserved.slice(1)};
    };
    await h.context.recoverActiveUpgradeJob();
    const panel = h.element('reservedUpgradeTargets');
    assert.equal(panel.hidden, false);
    assert.match(panel.innerHTML, /2 switch\(es\) reserved[\s\S]*old-leaf &lt;1&gt;[\s\S]*192\.0\.2\.20[\s\S]*5\.15\.1[\s\S]*Upgrade timeout/);
    assert.ok(panel.innerHTML.includes(new Date(until * 1000).toLocaleString('sv-SE')));
    assert.doesNotMatch(panel.innerHTML, /<1>/);

    h.context.releaseUpgradeTarget(0);
    assert.equal(requests.length, 1);
    const question = h.confirmations.pop();
    assert.match(question.message, /old-leaf &lt;1&gt;[\s\S]*no installation is running/);
    await question.callback();
    assert.deepEqual(JSON.parse(JSON.stringify(requests[1])), ['upgrade-release', {job_id:'job-1', ip:'192.0.2.20'}]);
    assert.match(panel.innerHTML, /1 switch\(es\) reserved[\s\S]*old-leaf-2/);
    assert.equal(h.events.at(-1).kind, 'success');

    h.context.apiCall = async () => ({success:false, error:'state unreadable'});
    h.context.releaseUpgradeTarget(0);
    await h.confirmations.pop().callback();
    assert.match(h.events.at(-1).message, /state unreadable/);
    assert.equal(panel.hidden, false);
    h.context.renderReservedUpgradeTargets([]);
    assert.equal(panel.hidden, true);
    assert.equal(panel.innerHTML, '');
});

test('starting an upgrade of a reserved switch shows the reservation and keeps Start available', async () => {
    const h = upgradeHarness();
    await h.context.runUpgradePrecheck();
    h.context.startUpgradeJob();
    h.context.apiCall = async action => {
        assert.equal(action, 'upgrade-start');
        return {success:false, error_code:'upgrade_reserved', error:'leaf-01: the last upgrade ended',
            reserved:[{job_id:'job-1', hostname:'leaf-01', ip:'192.0.2.11', target_version:'5.15.1', error:'', until:0}]};
    };
    await h.confirmations.pop().callback();
    assert.match(h.element('reservedUpgradeTargets').innerHTML, /leaf-01/);
    assert.match(h.events.at(-1).message, /the last upgrade ended/);
    assert.equal(h.element('btnStartUpgrade').disabled, false);
});

test('the reservation panel follows the job that has just finished', async () => {
    const h = upgradeHarness();
    h.run("upgradeJobId = 'job-1'");
    h.context.apiCall = async () => ({success:true,
        job:{id:'job-1', complete:true, devices:[{...h.row, status:'failed', error:'Upgrade timeout'}]},
        reserved:[{job_id:'job-1', hostname:'leaf-01', ip:'192.0.2.11', target_version:'5.15.1',
            error:'Upgrade timeout', until:0}]});
    await h.context.pollUpgradeStatus();
    assert.match(h.element('reservedUpgradeTargets').innerHTML, /leaf-01[\s\S]*Checked, release/);
});

test('serial bulk import keeps malformed lines and distinguishes conflicts from duplicate pairs', () => {
    const h = harness();
    const input = h.element('bulkSerialText');
    input.value = 'LAB10001 leaf-01\nLAB10002\nLAB10003 leaf-03';
    h.context.importBulkSerialMapping();
    assert.equal(h.run('serialMappings.length'), 2);
    assert.equal(input.value, 'LAB10002');
    assert.match(h.element('bulkSerialErrors').textContent, /Line 2/);
    assert.equal(h.events.at(-1).kind, 'error');
    assert.notEqual(h.element('bulkSerialArea').style.display, 'none');
    input.value = [
        '# import', 'SERIAL HOSTNAME', 'LAB10002 leaf-02', 'lab10001 LEAF-01.',
        'LAB10001 new', 'LAB10004 LEAF-02.', 'LAB10002 leaf-01', 'NA leaf-04',
        'LAB10005 bad/name', 'LAB10006 leaf-06 extra',
    ].join('\n');
    h.context.importBulkSerialMapping();
    assert.equal(h.run('serialMappings.length'), 3);
    assert.equal(input.value.split('\n').length, 6);
    assert.match(h.events.at(-1).message, /1 duplicate/);
    const errors = h.element('bulkSerialErrors').textContent;
    assert.match(errors, /Line 5 .*serial conflict\nLine 6 .*hostname conflict\nLine 7 .*serial conflict, hostname conflict/);
    assert.match(errors, /Line 8 .*invalid serial\nLine 9 .*invalid hostname\nLine 10 .*expected/);
    input.value = 'LAB10004 leaf-04';
    h.context.importBulkSerialMapping();
    assert.equal(h.run('serialMappings.length'), 4);
    assert.equal(h.element('bulkSerialErrors').textContent, '');
    assert.equal(input.value, '');
    assert.equal(h.requests.length, 0);
});

test('Discover flags ambiguous hardware before export, including identity conflicts across saved names', async () => {
    const h = harness([
        {hostname:'first', ip:'192.0.2.1', mac:'02:00:00:00:00:01'},
        {hostname:'second', ip:'192.0.2.2', serial:'LAB1234'},
    ]);
    h.setDiscovered([{hostname:'third', ip:'2001:db8::2', device_type:'provisioned',
        serial:'LAB1234', discovered_mac:'02:00:00:00:00:01'}]);
    await h.context.exportDiscoveredToDevicesYaml();
    assert.match(h.events.at(-1).message, /Multiple Inventory entries/);
    assert.equal(h.confirmations.length, 0);
    assert.equal(h.requests.length, 0);
});

test('lost deployment start replies only lead to read-only status queries for the same request', async () => {
    const h = harness(), waits = [], ids = new Map();
    const device = {hostname:'leaf-01', ip:'192.168.100.11', mac:'02:00:00:00:00:11', serial:'LAB10001'};
    h.context.document.querySelectorAll = sel => sel === '.bc-dev-cb:checked' ? [{dataset:device}] : [];
    h.context.setTimeout = fn => waits.push(fn);
    let starts = 0, finished = false;
    h.context.apiCall = async (action, payload) => {
        if (action === 'list-generated-configs') return {success:true,filename:'leaf-01.yaml',config_sha256:'abc'};
        const kind = action.split('-')[0];
        if (action.endsWith('-start')) {
            starts++;
            assert.match(payload.request_id, /^[a-f0-9-]{36}$/);
            ids.set(kind, payload.request_id);
            return {success:false,uncertain:true,error:'response lost'};
        }
        assert.equal(action, kind + '-deploy-status');
        assert.equal(payload.job_id, ids.get(kind));
        assert.equal(payload.observe_only, true);
        if (!finished) return {success:false,error_code:'job_not_found'};
        return {success:true,job:{id:payload.job_id, complete:true,results:[{...device,success:true}]}};
    };
    await h.context.deployBaseConfig();
    await h.context.deployGeneratedConfig(device.hostname,device.ip);
    const approval = h.confirmations.pop();
    await approval.callback();
    assert.equal(h.element('btnDeploy').disabled, true);
    assert.match(h.element('activeDeployments').textContent, /unconfirmed/);
    for (const resume of waits.splice(0)) resume();
    await new Promise(resolve => setImmediate(resolve));
    await h.context.deployBaseConfig();
    await approval.callback();
    assert.equal(starts,2);
    assert.equal(waits.length,2);
    finished = true;
    for (const resume of waits.splice(0)) resume();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.element('btnDeploy').disabled, false);
    assert.equal(h.element('activeDeployments').hidden, true);
    assert.match(h.element('deployStatusText').textContent, /completed/);
});

test('a recovered Base Config job renders final device errors after its start reply was lost', async () => {
    const h = harness(), waits = [];
    const device = {ip:'192.168.100.11',hostname:'leaf-01',mac:'02:00:00:00:00:11',serial:'LAB10001'};
    h.context.document.querySelectorAll = sel => sel === '.bc-dev-cb:checked' ? [{dataset:device}] : [];
    h.context.setTimeout = cb => waits.push(cb);
    h.context.apiCall = async (action, payload) => {
        if (action === 'base-deploy-start') return {success:false,uncertain:true};
        assert.equal(action,'base-deploy-status');
        assert.equal(payload.observe_only,true);
        return {success:true,job:{id:payload.job_id,complete:true,
            results:[{...device,success:false,error:'Identity changed'}]}};
    };
    await h.context.deployBaseConfig();
    waits.shift()();
    await new Promise(resolve => setImmediate(resolve));
    assert.match(h.element('deploy-192-168-100-11').innerHTML, /FAIL.*Identity changed/);
    assert.match(h.element('deployStatusText').textContent, /1 failed/);
    assert.equal(h.element('btnDeploy').disabled,false);
});

test('recovery accepts a shared deployment only after the server confirms the submitted ID', async () => {
    const h = harness(), waits = [];
    const device = {ip:'192.168.100.11',hostname:'leaf-01',mac:'02:00:00:00:00:11',serial:'LAB10001'};
    h.context.document.querySelectorAll = sel => sel === '.bc-dev-cb:checked' ? [{dataset:device}] : [];
    h.context.setTimeout = cb => waits.push(cb);
    let requestId, alias;
    h.context.apiCall = async (action, payload) => {
        if (action === 'base-deploy-start') {
            requestId = payload.request_id;
            return {success:false, uncertain:true};
        }
        assert.equal(action,'base-deploy-status');
        assert.equal(payload.job_id,requestId);
        assert.equal(payload.observe_only,true);
        return {success:true,merged_request_id:alias,job:{id:'shared',complete:true,
            results:[{...device,success:false,error:'Identity changed'}]}};
    };
    await h.context.deployBaseConfig();
    for (alias of [undefined,'different',requestId]) {
        waits.shift()();
        await new Promise(resolve => setImmediate(resolve));
        const confirmed = alias === requestId;
        assert.equal(h.element('btnDeploy').disabled,!confirmed);
        assert.equal(h.element('activeDeployments').hidden,confirmed);
        assert.equal(/FAIL.*Identity changed/.test(h.element('deploy-192-168-100-11').innerHTML),confirmed);
    }
    assert.equal(waits.length,0);
});

test('Discover exports a switch outside every pool as a static one and names those without a hostname', async () => {
    const found = [['leaf-01', '10.77.0.11'], ['leaf-02', '192.168.100.12'], ['', '192.168.100.215']].map(([hostname, ip], at) => (
        {hostname, ip, discovered_mac: `02:00:00:00:00:1${at}`, device_type: 'provisioned', actual_hostname: hostname || 'sw-<new>'}));
    const pools = [{subnet: '192.168.100.0', netmask: '255.255.255.0'}];
    // Before the first pool a switch gets its reservation, as with Add Binding. Where nobody can read the pools, the save refuses one.
    for (const [config, dhcp] of [[{success: false}, [true, true]], [{success: true, pools}, [false, true]], [{success: true, pools: []}, [true, true]],
        [{success: true, pools: [], config_error: 'Custom lease time'}, [false, false]]]) {
        const h = harness(), {apiCall} = h.context;
        h.context.apiCall = async () => config;
        await h.context.loadDiscoverySettings();
        h.context.apiCall = apiCall;
        h.setDiscovered(found);
        await h.context.exportDiscoveredToDevicesYaml();
        assert.match(h.confirmations[0].message, /Left out, no hostname is known:.*192\.168\.100\.215 \(calls itself sw-&lt;new&gt;\)/s);
        await h.confirmations.shift().callback();
        assert.deepEqual([...h.requests[0].payload.bindings].map(b => [b.hostname, b.dhcp]), [['leaf-01', dhcp[0]], ['leaf-02', dhcp[1]]]);
    }
    const h = harness();
    h.setDiscovered(found.slice(2));
    await h.context.exportDiscoveredToDevicesYaml();
    assert.match(h.confirmations[0].message, /These devices are not in Inventory.*sw-&lt;new&gt;/s);
    assert.doesNotMatch(h.confirmations[0].message, /Bulk Import/);      // no name that Inventory takes
    assert.deepEqual([h.confirmations[0].callback, h.requests.length, h.events.length], [null, 0, 0]);
    // NFA comes to a running fabric: its switches have names, and Bulk Import takes them as they stand there
    const running = harness();
    running.setDiscovered([{...found[2], actual_hostname: 'leaf41', serial: 'MT2345X00041'}, {...found[2], ip: '192.168.100.216', actual_hostname: 'leaf42', discovered_mac: ''},
        {...found[2], ip: '192.168.100.217', actual_hostname: 'cumulus'}]);
    await running.context.exportDiscoveredToDevicesYaml();
    const [, lines] = running.confirmations[0].message.match(/<pre[^>]*>([^<]*)<\/pre>/);
    assert.equal(lines, 'leaf41  02:00:00:00:00:12  192.168.100.215  MT2345X00041\nleaf42  -  192.168.100.216  -');
    assert.deepEqual([...running.context.parseBulkText(lines).entries].map(row => [row.hostname, row.mac, row.ip, row.serial]),
        [['leaf41', '02:00:00:00:00:12', '192.168.100.215', 'MT2345X00041'], ['leaf42', '-', '192.168.100.216', '']]);
});

test('Bulk Import takes a MAC address in the spelling of a label, a spreadsheet or another maker', () => {
    const h = harness();
    for (const mac of ['48:b0:2d:00:0a:01', '48:B0:2D:00:0A:01', '48-B0-2D-00-0A-01', '48b0.2d00.0a01', '48b0-2d00-0a01', '48B02D000A01', '0x48b02d000a01']) {
        for (const line of [`leaf-01  ${mac}  192.0.2.11  MT1  leaf`, `leaf-01,${mac},192.0.2.11,MT1,leaf`, `leaf-01\t${mac}\t192.0.2.11\tMT1\tleaf`, `leaf-01 ${mac}`]) {
            const {entries, errors} = h.context.parseBulkText(line);
            assert.deepEqual([errors.length, entries[0]?.mac], [0, '48:b0:2d:00:0a:01'], line);
        }
    }
    for (const mac of ['48B02D000A0', '48B02D000A01FF', '48-B0.2D-00-0A-01', '48b0.2d00-0a01', 'MT2345X00001']) {
        assert.equal(h.context.parseBulkText(`leaf-01  ${mac}  192.0.2.11`).errors.length, 1, mac);
    }
    // A place holder stays what it is
    assert.equal(h.context.parseBulkText('leaf-01  xx:xx:xx:xx:xx:xx  192.0.2.11').entries[0].mac, 'xx:xx:xx:xx:xx:xx');
});

test('a DHCP configuration that cannot be read says why', async () => {
    const h = harness();
    h.context.apiCall = async () => ({success: false, error: 'Could not load DHCP configuration. No such file'});
    await h.context.loadDHCPConfig();
    assert.match(h.element('dhcpPoolList').textContent, /No such file/);
});

test('a reload asks before it drops any draft of the page, and only then', () => {
    const drafts = {
        'the script': h => { h.element('ztpEditor').value += '\n# mine'; },
        'a serial number': h => h.run("serialMappings.push({serial: 'SN1', hostname: 'leaf-01'})"),
        'a pool': h => { h.element('dhcpInterface').value = 'eth1'; },
        'Inventory': h => h.run('bindingsModified = true'),
    };
    for (const [name, edit] of Object.entries(drafts)) {
        const h = harness();
        assert.equal(h.context.unsavedDrafts(), false, 'an untouched page');
        h.element('ztpEditor').value = h.element('ztpEditor').ztpSaved = '#!/bin/bash';
        h.element('dhcpInterface').value = 'eth0';
        h.run('ztpLoaded = true; serialMappings = [{serial: "A", hostname: "b"}]; savedSerialDraft = JSON.stringify(serialMappings); savedDhcpDraft = dhcpDraft()');
        assert.equal(h.context.unsavedDrafts(), false, name);
        edit(h);
        assert.equal(h.context.unsavedDrafts(), true, name);
    }
});

test('no restart is offered while the DHCP server is stopped: it would start it', () => {
    for (const [running, offers] of [[true, 1], [null, 1], [false, 0]]) {
        const h = harness();
        h.run(`_dhcpServiceRunning = ${running}`);
        h.context.offerDhcpRestart();
        assert.equal(h.confirmations.length, offers, String(running));
    }
});

test('a new list of upgrade images keeps the chosen one and the version beside it', () => {
    const h = harness(), select = h.element('upgradeImage'), version = h.element('upgradeTargetVersion');
    // As a browser does: a new list begins with its first entry.
    Object.defineProperty(select, 'innerHTML', { set(html) { this.value = (html.match(/value="([^"]*)"/) || [])[1] || ''; } });
    const images = ['5.11.3', '5.16.1'].map(release => ({ name: `cumulus-linux-${release}-mlx-amd64.bin`, version: release }));
    let drawn = 0;
    h.context.renderUpgradeTable = () => drawn++;
    h.run(`upgradeImages = ${JSON.stringify(images)}`);
    h.context.renderUpgradeImages();
    assert.deepEqual([select.value, version.value, drawn], [images[0].name, '5.11.3', 1]);
    select.value = images[1].name;
    version.value = '5.16.1.0007';
    h.context.renderUpgradeImages();
    assert.equal(drawn, 2);
    assert.deepEqual([select.value, version.value], [images[1].name, '5.16.1.0007']);
    // Somebody deleted it: the first of the list is an older release that nobody chose
    h.run('upgradeImages.pop()');
    const drawnList = [];
    Object.defineProperty(select, 'innerHTML', { set(html) { drawnList.push(html); this.value = (html.match(/value="([^"]*)"/) || [])[1] || ''; } });
    for (const again of [1, 2]) {
        h.context.renderUpgradeImages();
        assert.deepEqual([select.value, version.value], ['', ''], again);
        assert.match(drawnList.at(-1), /^<option value="">cumulus-linux-5\.16\.1-mlx-amd64\.bin is no longer on the server</);
    }
    select.value = images[0].name;
    h.context.renderUpgradeImages();
    assert.equal(select.value, images[0].name);
    assert.doesNotMatch(drawnList.at(-1), /no longer/);
});

test('Discover offers a separate DHCP restart only when Export changes reservations', async () => {
    for (const changed of [false, true]) {
        const h = harness(), actions = [];
        h.setDiscovered([{hostname:'leaf-01',ip:'192.168.100.11',discovered_mac:'02:00:00:00:00:11',device_type:'provisioned'}]);
        h.context.apiCall = async (action, payload) => {
            assert.equal(action, 'save-bindings');
            assert.equal(payload.restart_dhcp, false);
            return {success:true,dhcp_changed:changed,replaced:changed ? ['old-leaf'] : []};
        };
        h.context._dhcpServiceAction = action => actions.push(action);
        await h.context.exportDiscoveredToDevicesYaml();
        await h.confirmations.shift().callback();
        assert.deepEqual(actions, []);
        assert.equal(/Replaced in dhcpd\.hosts: old-leaf\./.test(h.events.at(-1).message), changed);
        assert.equal(h.confirmations.length, changed ? 1 : 0);
        if (changed) {
            assert.equal(h.confirmations[0].title, 'Restart DHCP?');
            await h.confirmations[0].callback();
            assert.deepEqual(actions, ['restart']);
        }
    }
});

test('changing DHCP updates automatic scan scope but keeps manual ranges and unsaved options', async () => {
    for (const manual of ['', '192.168.100.77']) {
        const h = harness(), scans = [];
        const pool = {name:'Pool',subnet:'192.168.100.0',netmask:'255.255.254.0',gateway:'192.168.100.1'};
        Object.assign(h.context, {
            dhcpPoolCards:()=>[pool],dhcpPoolField:(card,k)=>card[k] || '',
            beginDhcpServiceOperation:()=>true,finishDhcpServiceOperation:async()=>{},
        });
        const changed = '192.168.100.0/23';
        h.context.apiCall = async (action, payload) => {
            if (action === 'get-dhcp-config') return {success:true,settings_revision:'r1',
                configured_discovery_range:manual,discovery_range:manual || '192.168.100.10-192.168.100.249'};
            if (action === 'save-dhcp-config') return {success:true,automatic_discovery_range:changed};
            assert.equal(action,'discovery-start');
            assert.deepEqual([...payload.approved], []);        // it looks first
            scans.push(payload.discovery_range);
            return {success:false,error:'fixture'};
        };
        await h.context.loadDiscoverySettings();
        h.element('autoBaseConfig').checked = false;
        await h.context.saveDHCPConfig();
        assert.equal(h.element('autoBaseConfig').checked,false);
        assert.equal(h.element('discoveryRange').value,manual);
        if (!manual) assert.equal(h.element('discoveryRange').placeholder,'Automatic: ' + changed);
        await h.context.runSubnetScan();
        assert.deepEqual(scans,[]);
        h.element('autoBaseConfig').checked = true;
        await h.context.runSubnetScan();
        assert.deepEqual(scans,[manual || changed]);
    }
});

test('lost reply stays tracked if status is initially missing and the active list is late', async () => {
    const h = harness(), waits = [];
    let phase = 'unavailable', starts = 0, id;
    h.context.setTimeout = cb => waits.push(cb);
    h.context.apiCall = async (action, payload) => {
        if (action === 'base-deploy-start') {
            starts++;
            id = payload.request_id;
            return {success:false, uncertain:true};
        }
        if (action === 'base-deploy-active') {
            return phase === 'unavailable' ? {success:false} : {success:true, jobs:[{id}]};
        }
        assert.equal(action, 'base-deploy-status');
        assert.equal(payload.observe_only, true);
        return phase === 'done'
            ? {success:true,job:{id,complete:true,results:[]}}
            : {success:false,error_code:'job_not_found'};
    };
    await h.context.submitDeployment('base-deploy-start',{devices:[{ip:'192.168.100.8'}]});
    for (let i = 0; i < 6; ++i) {
        if (i === 5) phase = 'active';
        waits.shift()();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(h.element('btnDeploy').disabled, true);
    }
    phase = 'done';
    waits.shift()();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.element('btnDeploy').disabled, false);
    assert.equal(starts,1);
});
