// The lists of ports, VRFs and interfaces on the page of a switch come from the
// tables of NVUE. Cumulus Linux 5.0 to 5.3 writes "+ " in front of each entry, as
// its manual shows: the only VRF to choose was "+", and there was no port at all.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/device.html', import.meta.url), 'utf8');
function between(start, end) {
    const from = page.indexOf(start), to = page.indexOf(end, from);
    assert.ok(from >= 0 && to > from, `device.html no longer contains ${start} .. ${end}`);
    return page.slice(from, to);
}
const source = between('        // The lines of a table of NVUE.', '        function runBondCommand(type)')
    + between('        async function loadCaptureInterfaces(', '        async function startCapture()')
    + between('        function naturalSort(a, b)', '        function getDeviceNameFromLocation()');

async function lists(tables) {
    const options = {};
    const list = id => ({ id, appendChild(option) { options[id].push(option.value); } });
    const context = vm.createContext({ console,
        document: { getElementById: list, createElement: () => ({}) },
        getDeviceRequestContext: () => ({ device: 'leaf-01', generation: 1 }), isCurrentDeviceRequest: () => true,
        replaceSelectOptions(element, values) { options[element.id ?? element] = values.map(value => value.value ?? value); },
        askSwitch: async request => ({ json: async () => ({ success: true, output: tables[JSON.parse(request.body).command] }) }),
    });
    vm.runInContext(source, context);
    context.populatePortList(tables['nv show interface --view=brief']);
    await context.loadVRFList({ loadBgp: false });
    await context.loadCaptureInterfaces();
    return JSON.parse(JSON.stringify({ ports: options.portList, vrfs: options.vrfSelect, capture: options.captureInterfaceList }));
}

const want = { ports: ['swp1', 'swp2s0'], vrfs: ['all', 'RED', 'default', 'mgmt'], capture: ['any', 'vlan10', 'swp1', 'swp2s0', 'bond1', 'eth0', 'lo'] };

test('tables of 5.0 to 5.3', async () => {
    assert.deepEqual(await lists({
        'nv show vrf': 'Name       Summary\n---------  -------\n+ RED\n+ default\n+ mgmt\n',
        'nv show interface --view=brief': [
            'Interface  MTU    Speed  State  Remote Host      Remote Port  Type      Summary',
            '---------  -----  -----  -----  ---------------  -----------  --------  ----------------------------',
            '+ bond1    9216   100G   up                                   bond',
            '+ eth0     1500   1G     up     oob-switch       swp6         eth       IP Address:    192.0.2.6/24',
            '  eth0                                                                  IP Address: 2001:db8::6/64',
            '+ lo       65536         up                                   loopback  IP Address:    127.0.0.1/8',
            '+ swp1     9216   100G   up     server01         eth1         swp',
            '+ swp2s0   9216   25G    up     server02         eth1         swp',
            '+ vlan10   9216          up                                   svi       IP Address: 198.51.100.1/24', ''].join('\n'),
    }), want);
});

test('tables since 5.4', async () => {
    assert.deepEqual(await lists({
        'nv show vrf': 'Name     Table  IpAddress  \n-------  -----  -----------\nRED      1002   127.0.0.1/8\ndefault  254    127.0.0.1/8\nmgmt     1001   127.0.0.1/8\n',
        'nv show interface --view=brief': [
            'Interface  State  Speed  MTU    Type      Remote Host  Remote Port  Summary                    ',
            '---------  -----  -----  -----  --------  -----------  -----------  ---------------------------',
            'bond1      up     100G   9216   bond                                                           ',
            'eth0       up     1G     1500   eth       oob-switch   swp6         IP Address:    192.0.2.6/24',
            '                                                                    IP Address: 2001:db8::6/64',
            'lo         up            65536  loopback                            IP Address:     127.0.0.1/8',
            'swp1       up     100G   9216   swp       server01     eth1                                    ',
            'swp2s0     up     25G    9216   swp       server02     eth1                                    ',
            'vlan10     up            9216   svi                                 IP Address: 198.51.100.1/24', ''].join('\n'),
    }), want);
});
