// Beside a port that its own switch holds down stands why: on the maps, in
// Cable Check and on the page of the switch.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const T = require('../html/topology/map-tools.js');
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');

test('the list of wiring problems says it for the end that is shut', () => {
    const node = name => ({ name, icon: 'switch', layerSortPreference: 1, managed: true, matched: true });
    const link = { srcDevice: 'leaf-01', srcIfName: 'swp3', srcPortStatus: 'DOWN', srcPortShut: 'link flap protection',
        tgtDevice: 'spine-01', tgtIfName: 'swp9', tgtPortStatus: 'DOWN', is_missing: 'yes' };
    const model = L.buildModel({ nodes: [node('leaf-01'), node('spine-01')], links: [link] });
    const [row] = T.problems(model);
    assert.equal(row.note, 'leaf-01 swp3 is down, shut by the switch: link flap protection; spine-01 swp9 is down');
    assert.equal(T.shutText('BPDU guard'), 'shut by the switch: BPDU guard');
    assert.equal(T.shutText(undefined), '');
    assert.equal(T.downText(''), ' is down');
});

test('a missing cable says what its port is cabled to, also when that device is not on the map', () => {
    const node = name => ({ name, icon: 'switch', layerSortPreference: 1, managed: true, matched: true });
    const missing = { srcDevice: 'border-02', srcIfName: 'swp10', srcPortStatus: 'UP', srcPortSees: 'core-rtr-9 xe-0/0/1',
        tgtDevice: 'fw-01', tgtIfName: 'port1', tgtPortStatus: 'N/A', is_missing: 'yes' };
    const nodes = ['border-02', 'fw-01', 'core-rtr-9'].map(node), note = links => T.problems(L.buildModel({ nodes, links })).find(row => row.state === 'missing').note;
    assert.equal(note([missing]), 'border-02 swp10 is cabled to core-rtr-9 xe-0/0/1');
    // The full map has the device, and a cable to it: once is enough
    assert.equal(note([missing, { ...missing, srcPortSees: undefined, tgtDevice: 'core-rtr-9', tgtIfName: 'xe-0/0/1', is_missing: 'fail' }]), 'border-02 swp10 is cabled to core-rtr-9 xe-0/0/1');
});

test('each map prints it at the end of a cable', () => {
    assert.match(read('html/topology/v2.html'), /T\.shutText\(end\.shut\)/);
    assert.match(read('html/topology/v3.html'), /M\.shutText\(end\?\.shut\)/);
    const first = read('html/topology/cyto-app.js');
    assert.match(first, /TopologyMapTools\.downText\(shut\)/);
    assert.match(first, /isSource \? edgeData\.srcPortShut : edgeData\.tgtPortShut/);
});

test('Cable Check says it for a port that is down, whatever the spelling of the switch', () => {
    const source = read('html/wiring-report.js').match(/function shutBySwitch\(connection\) \{\n[\s\S]*?\n\}\n/)[0];
    for (const page of ['html/lldp.html', 'html/matrix.html']) {
        assert.match(read(page), /shutPorts = [^;]*shut_ports \|\| \{\};/);
        assert.match(read(page), /src="\/wiring-report\.js/);
    }
    const context = vm.createContext({ shutPorts: { 'leaf-01.dc1.example': { swp3: 'BPDU guard' } } });
    vm.runInContext(source, context);
    const row = { localDevice: 'Leaf-01.dc1.example.', localPort: 'swp3', portStatus: 'DOWN' };
    assert.equal(context.shutBySwitch(row), 'BPDU guard');
    assert.equal(context.shutBySwitch({ ...row, portStatus: 'UP' }), '');      // up again since that scan
    assert.equal(context.shutBySwitch({ ...row, localPort: 'swp4' }), '');
    assert.equal(context.shutBySwitch({ ...row, localDevice: 'leaf-02' }), '');
});

test('the page of the switch reads it from the kernel', () => {
    const page = read('html/device.html');
    const context = vm.createContext({});
    vm.runInContext(page.match(/ {8}const SHUT_REASONS = \{[\s\S]*?\n {8}\};\n/)[0].replace('const ', 'var ')
        + page.match(/ {8}function shutPortsOf\(output\) \{\n[\s\S]*?\n {8}\}\n/)[0], context);
    const port = (index, name, more = '') => `${index}: ${name}: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 9216 qdisc pfifo_fast state DOWN mode DEFAULT\n`
        + `    link/ether 00:00:5e:00:53:03 brd ff:ff:ff:ff:ff:ff${more}\n`;
    const output = port(3, 'swp1') + port(4, 'swp2', ' protodown on  protodown_reason <bpduguard> \n    alias to server 7')
        + port(5, 'swp3s1', ' protodown on  protodown_reason <linkflap,newreason> ') + port(9, 'vxlan48@NONE', ' protodown on  protodown_reason <clag> ')
        + port(58, 'vrrp4-3-44@swp1', ' protodown on  protodown_reason <frr> ');      // the backup of a VRRP group
    assert.deepEqual([...context.shutPortsOf(output)],
        ['swp2 (BPDU guard)', 'swp3s1 (link flap protection, newreason)', 'vxlan48 (MLAG)']);
    assert.deepEqual([...context.shutPortsOf('')], []);
});

const turns = page => page.match(/ {8}let switchTurn = [^\n]*\n {8}function askSwitch\([^]*?\n {8}\}\n/)[0];

test('the tabs of a switch wait for each other, and for a command of somebody else', async () => {
    // Ports, then BGP half a second later: "Another command is already running on this device"
    let generation = 1, busy = 2, running = 0, hold = null;
    const asked = [];
    const context = vm.createContext({
        setTimeout: done => setImmediate(done), isCurrentDeviceRequest: (_device, one) => one === generation,
        getDeviceRequestContext: () => ({ device: 'leaf-0' + generation, generation }),
        fetch: async (address, options) => {
            asked.push(options.body);
            assert.equal(running, 0, options.body + ' beside another one');
            if (options.body === 'hangs') await new Promise(resolve => { hold = resolve; });
            else { running += 1; await new Promise(resolve => setTimeout(resolve, 5)); running -= 1; }
            if (options.body === 'lost') throw new Error('Failed to fetch');
            return { ok: true, status: 200, json: async () => (busy-- > 0 ? { success: false, error_code: 'device_busy' } : { success: true, output: options.body }) };
        },
    });
    vm.runInContext(turns(read('html/device.html')), context);
    const tries = [];
    const ask = async body => (await (await context.askSwitch({ body }, count => tries.push(body + count))).json()).output;
    assert.deepEqual(await Promise.all([ask('ports'), ask('bgp')]), ['ports', 'bgp']);
    assert.deepEqual(asked, ['ports', 'ports', 'ports', 'bgp']);
    assert.deepEqual(tries, ['ports0', 'ports1', 'ports2', 'bgp0']);       // the 45 seconds of nvt begin with its turn
    // One that fails does not hold up the next
    const [lost, next] = await Promise.allSettled([ask('lost'), ask('logs')]);
    assert.deepEqual([lost.reason.message, next.value], ['Failed to fetch', 'logs']);
    // Another switch does not wait for this one, and nobody asks this one again
    const old = ask('hangs');
    await new Promise(resolve => setImmediate(resolve));
    generation = 2;
    assert.equal(await ask('ports'), 'ports');
    busy = 1;
    hold();
    assert.equal(await old, undefined);
    assert.equal(asked.filter(command => command === 'hangs').length, 1);
});

test('the switch is asked one thing at a time', async () => {
    // The server refuses a second command while one runs: the table or the
    // reasons were missing when both were sent at once.
    const page = read('html/device.html');
    const pick = name => page.match(new RegExp(` {8}(?:async )?function ${name}\\([^]*?\\n {8}\\}\\n`))[0];
    const running = [], asked = [], box = { hidden: true, textContent: '' }, shown = [];
    const answers = { 'nv show interface --view=brief': 'swp2 down', 'ip link show': '4: swp2: <UP> state DOWN\n    link/ether 00 protodown on  protodown_reason <bpduguard> ' };
    const context = vm.createContext({
        console, setTimeout, setElementMessage() {}, setPreformattedOutput: (id, text) => shown.push(text), populatePortList() {}, isCurrentDeviceRequest: () => true,
        getDeviceRequestContext: () => ({ device: 'leaf-01', generation: 1 }),
        document: { getElementById: id => (id === 'portsShut' ? box : { classList: { contains: () => false } }) },
        fetch: async (address, options) => {
            const { command } = JSON.parse(options.body);
            assert.equal(running.length, 0, command + ' while ' + running + ' runs');
            running.push(command); asked.push(command);
            await new Promise(resolve => setTimeout(resolve, 5));
            running.pop();
            return { json: async () => ({ success: true, output: answers[command] }) };
        },
    });
    vm.runInContext(page.match(/ {8}const SHUT_REASONS = \{[\s\S]*?\n {8}\};\n/)[0].replace('const ', 'var ') + turns(page) + pick('shutPortsOf') + pick('loadShutPorts') + pick('loadPortStatus'), context);
    assert.equal(await context.loadPortStatus({ device: 'leaf-01', generation: 1 }), true);
    assert.deepEqual(asked, ['nv show interface --view=brief', 'ip link show']);          // both over when it says "loaded"
    assert.deepEqual([shown, box.hidden, box.textContent], [['swp2 down'], false, 'Shut by the switch itself: swp2 (BPDU guard)']);
});
