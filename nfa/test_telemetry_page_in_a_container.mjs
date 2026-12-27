// The Telemetry page says how the telemetry stack is started. In a container
// it named ./install.sh --enable-telemetry, which is not there: the stack is a
// project of its own on the Docker host (DOCKER.md, Streaming telemetry).
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const page = read('html/telemetry.html');
const cut = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));

async function open(answer) {
    const step = { innerHTML: page.match(/<li id="telemetry-first-step">(.*?)<\/li>/)[1] };
    let modal = '';
    const context = vm.createContext({
        console, telemetryEnabled: false,
        fetch: async () => ({ json: async () => answer }),
        document: {
            getElementById: id => (id === 'telemetry-first-step' ? step : null),
            createElement: () => ({ set innerHTML(text) { modal = text; } }), body: { appendChild() {} },
        },
    });
    vm.runInContext(cut('let nfaInContainer = false;', 'async function loadDevices()'), context);
    vm.runInContext(cut('function showStackWarningModal(', 'function closeStackWarningModal('), context);
    const enabled = await context.checkTelemetryEnabled();
    vm.runInContext('showStackWarningModal();', context);
    return { enabled, step: step.innerHTML, modal };
}

test('a container sends the reader to the Docker host', async () => {
    const { enabled, step, modal } = await open({ success: true, telemetry_enabled: false, docker: true });
    assert.equal(enabled, false);
    for (const text of [step, modal]) {
        assert.match(text, /on the Docker host/);
        assert.match(text, /href="\/guide\.html#docker\/streaming-telemetry"/);
        assert.doesNotMatch(text, /install\.sh/);
    }
    // The section the link names.
    assert.match(read('DOCKER.md'), /^## Streaming telemetry$/m);
});

test('a native installation goes on naming its installer', async () => {
    for (const answer of [{ success: true, telemetry_enabled: false, docker: false }, { success: true, telemetry_enabled: false }]) {
        const { step, modal } = await open(answer);
        assert.match(step, /\.\/install\.sh --enable-telemetry/);
        assert.match(modal, /\.\/install\.sh --enable-telemetry/);
        assert.doesNotMatch(modal, /Docker host/);
    }
});

// "Enable Telemetry" asked the container to start the stack and ended with
// "Stack Not Installed", however well the one on the Docker host was running.
async function enable(inContainer, answer) {
    const log = [], asked = [], elements = {};
    const element = id => elements[id] ??= { style: {}, textContent: '' };
    const context = vm.createContext({
        nfaInContainer: inContainer, document: { getElementById: element },
        addLogEntry: text => log.push(text), showNotification: () => {},
        fetch: async url => { asked.push(url); return { json: async () => answer }; },
    });
    const step = cut('// Ensure telemetry stack is running', '// Step 1: Check device capability');
    const went = await vm.runInContext(`(async () => { ${step}; return 'on to the switches'; })()`, context);
    return { went, log, asked, title: element('progressTitle').textContent };
}

test('a container goes on to the switches: the dialog has seen that the stack runs', async () => {
    const { went, log, asked } = await enable(true, { success: false, installed: false });
    assert.equal(went, 'on to the switches');
    assert.deepEqual(asked, []);
    assert.equal(log.at(-1), 'Telemetry stack is running');
    // What the comment there rests on: without a running stack the dialog closes.
    assert.match(cut('async function loadEnableConfig()', 'let devicesByGroup'), /if \(!data\.stack_running\) \{\s*return false;/);
});

test('a native installation without the stack still stops there', async () => {
    const { went, log, asked, title } = await enable(false, { success: false, installed: false });
    assert.equal(went, undefined);
    assert.deepEqual(asked, ['/fabric-api.sh?action=start-telemetry-stack']);
    assert.equal(title, 'Stack Not Installed');
    assert.match(log.at(-1), /\.\/install\.sh --enable-telemetry/);
});

test('a stack that could not be removed is not reported as removed', async () => {
    for (const [answer, expected] of [[{ success: true }, ['Collector stack removed', 'success']],
        [{ success: false, error: 'Telemetry stack files not found' }, ['Collector stack not removed', 'error']]]) {
        let shown;
        const context = vm.createContext({
            closeRemoveStackModal() {}, addLogEntry() {}, showNotification: (...said) => { shown = said; },
            document: { getElementById: () => ({ style: {}, classList: { add() {} }, checked: false }) },
            fetch: async () => ({ json: async () => answer }),
        });
        vm.runInContext(cut('async function removeStack()', 'function showNotification('), context);
        await context.removeStack();
        assert.deepEqual(shown, expected);
    }
});

test('the API offers an address that switches can reach', () => {
    const api = read('html/fabric-api.sh');
    const config = api.slice(api.indexOf("<< 'PYTHON_TELEM_CONFIG'\n") + "<< 'PYTHON_TELEM_CONFIG'\n".length, api.indexOf('\nPYTHON_TELEM_CONFIG\n'));
    const [define, answer] = [config.slice(0, config.indexOf('nfa_conf = read_nfa_conf()')), config.slice(config.indexOf('nfa_conf = read_nfa_conf()'))];
    const ask = (docker, conf) => JSON.parse(execFileSync('python3', ['-c', `${define}
read_nfa_conf = lambda: ${JSON.stringify(conf)}
check_stack_running = lambda url: True
get_server_ips = lambda: ['172.17.0.2']
in_own_network = lambda address: address.startswith('172.17.')
is_this_host = lambda name: name in ('localhost', '127.0.0.1', '::1', '172.17.0.2', 'nfa-server.example.com')
get_device_mgmt_ips = lambda conf: ['192.0.2.11']
os.path.exists = lambda path: path == '/.dockerenv' and ${docker ? 'True' : 'False'}
${answer}`], { encoding: 'utf8' }));
    const prometheus = { PROMETHEUS_URL: 'http://192.0.2.5:9090' };
    let got = ask(true, prometheus);
    assert.deepEqual([got.server_ips, got.suggested_ip], [['192.0.2.5'], '192.0.2.5']);
    // Prometheus may be bound to an address of its own: the setting comes first.
    got = ask(true, { ...prometheus, TELEMETRY_COLLECTOR_IP: '198.51.100.7' });
    assert.deepEqual([got.server_ips, got.suggested_ip], [['198.51.100.7', '192.0.2.5'], '198.51.100.7']);
    // What the failed attempt of an earlier version saved: the container, as it was then or still is.
    for (const saved of ['172.17.0.9', '172.17.0.2']) {
        got = ask(true, { ...prometheus, TELEMETRY_COLLECTOR_IP: saved });
        assert.deepEqual([got.server_ips, got.suggested_ip, got.collector_ip], [['192.0.2.5'], '192.0.2.5', saved]);
    }
    // A host name says that this is a bridge too, but not which address the switches need.
    for (const url of ['http://host.docker.internal:9090', 'http://[2001:db8::5]:9090']) {
        got = ask(true, { PROMETHEUS_URL: url, TELEMETRY_COLLECTOR_IP: '198.51.100.7' });
        assert.deepEqual([got.server_ips, got.suggested_ip], [['198.51.100.7'], '198.51.100.7'], url);
        got = ask(true, { PROMETHEUS_URL: url });
        assert.deepEqual([got.server_ips, got.suggested_ip], [[], ''], url);
    }
    // With the network of the host, and natively, only its own addresses count: a server can get a new one.
    for (const [docker, url] of [[true, 'http://127.0.0.1:9090'], [true, 'http://172.17.0.2:9090'], [true, 'http://nfa-server.example.com:9090'],
        [false, 'http://localhost:9090']]) {
        got = ask(docker, { PROMETHEUS_URL: url, TELEMETRY_COLLECTOR_IP: '198.51.100.7' });
        assert.deepEqual([got.server_ips, got.suggested_ip], [['172.17.0.2'], '172.17.0.2'], url);
        assert.equal(ask(docker, { PROMETHEUS_URL: url, TELEMETRY_COLLECTOR_IP: '172.17.0.2' }).suggested_ip, '172.17.0.2');
    }
    for (const url of ['http://127.0.0.1:9090', 'http://localhost:9090', 'http://[::1]:9090', 'http://[broken:9090', 'nonsense']) {
        assert.deepEqual(ask(true, { PROMETHEUS_URL: url }).server_ips, ['172.17.0.2'], url);
    }
    assert.deepEqual(ask(false, prometheus).server_ips, ['172.17.0.2']);
});

test('a server with several addresses recommends the one that leads to the switches', () => {
    // It has the bridges of the Docker that runs the stack, and one of them was recommended.
    const api = read('html/fabric-api.sh');
    const config = api.slice(api.indexOf("<< 'PYTHON_TELEM_CONFIG'\n") + "<< 'PYTHON_TELEM_CONFIG'\n".length, api.indexOf('\nPYTHON_TELEM_CONFIG\n'));
    const ask = (switches, route) => JSON.parse(execFileSync('python3', ['-c', `${config.slice(0, config.indexOf('nfa_conf = read_nfa_conf()'))}
import socket
from types import SimpleNamespace
ADDRESSES = '''1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever
2: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\\       valid_lft forever
3: br-0123456789ab    inet 172.18.0.1/16 scope global br-0123456789ab\\       valid_lft forever
4: eth0    inet 192.0.2.5/24 brd 192.0.2.255 scope global eth0\\       valid_lft forever
5: br-mgmt    inet 198.51.100.7/24 scope global br-mgmt\\       valid_lft forever
'''
def run(argv, **options):
    if argv[-2:] == ['addr', 'show']: return SimpleNamespace(stdout=ADDRESSES)
    assert argv[:4] == ['ip', '-4', 'route', 'get'], argv
    return SimpleNamespace(stdout=${JSON.stringify(route)})
subprocess.run = run
socket.getaddrinfo = lambda *asked: [(2, 1, 6, '', (ip, 0)) for ip in ('127.0.1.1', '172.17.0.1')]
ips = get_server_ips()
print(json.dumps([ips, address_towards_switches(ips, ${JSON.stringify(switches)})]))`], { encoding: 'utf8' }));
    const own = ['192.0.2.5', '198.51.100.7'];
    assert.deepEqual(ask(['203.0.113.11'], '203.0.113.11 via 198.51.100.1 dev br-mgmt src 198.51.100.7 uid 33 \n    cache \n'), [own, '198.51.100.7']);
    assert.deepEqual(ask(['203.0.113.11'], ''), [own, '192.0.2.5']);     // no route
    assert.deepEqual(ask([], ''), [own, '192.0.2.5']);
    assert.doesNotMatch(page, /matches device subnet/);
});

test('what belongs to this host is what can be bound', () => {
    const api = read('html/fabric-api.sh');
    const define = api.slice(api.indexOf('def is_this_host(name):'), api.indexOf('def in_own_network(address):'));
    // The last one is no name at all: a label has 63 characters at most.
    const names = ['127.0.0.1', '192.0.2.5', '2001:db8::5', 'x'.repeat(70) + '.example'];
    const own = JSON.parse(execFileSync('python3', ['-c', `import json, socket\n${define}
print(json.dumps([is_this_host(name) for name in ${JSON.stringify(names)}]))`], { encoding: 'utf8' }));
    assert.deepEqual(own, [true, false, false, false]);
});

test('the API says whether NFA is a container', () => {
    const api = read('html/fabric-api.sh');
    const config = api.slice(api.indexOf('    get-telemetry-config)'), api.indexOf('    get-active-telemetry-devices)'));
    assert.match(config, /'docker': os\.path\.exists\('\/\.dockerenv'\)/);
});

// The collector ended at once and the page showed "Prometheus: Connected" over empty charts.
test('the state names a collector that is not running', async () => {
    const up = (job, value) => ({ metric: { __name__: 'up', job }, value: [1, value] });
    for (const [result, className, text] of [
        [[up('prometheus', '1'), up('otel-collector', '1')], 'connected', 'Prometheus: Connected'],
        [[up('prometheus', '1'), up('otel-collector', '0')], 'disconnected', 'Collector: not running'],
        [[], 'connected', 'Prometheus: Connected'],     // a Prometheus of the user, with other names
    ]) {
        const status = {}, drawn = [];
        const context = vm.createContext({
            document: { getElementById: () => status }, updateDashboard: () => drawn.push(1),
            fetch: async () => ({ status: 200, json: async () => ({ success: true, data: { resultType: 'vector', result } }) }),
        });
        vm.runInContext(cut('async function checkPrometheusConnection()', 'function stopAutoRefresh()'), context);
        await vm.runInContext('checkPrometheusConnection()', context);
        assert.equal(status.className, `connection-status ${className}`);
        assert.ok(status.innerHTML.includes(text), status.innerHTML);
        assert.equal(drawn.length, 1);
    }
});

test('every bar of Top Talkers has its name', () => {
    // Twenty bars in the height of ten labels: Chart.js left out every second one.
    const chart = cut("topTalkersChart = new Chart(", '// Errors Chart');
    assert.match(chart.slice(chart.indexOf('y: {')), /autoSkip: false/);
});
