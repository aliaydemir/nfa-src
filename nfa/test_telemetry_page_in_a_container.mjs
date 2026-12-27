// The Telemetry page says how the telemetry stack is started. In a container
// it named ./install.sh --enable-telemetry, which is not there: the stack is a
// project of its own on the Docker host (DOCKER.md, Streaming telemetry).
import assert from 'node:assert/strict';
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

test('the API says whether NFA is a container', () => {
    const api = read('html/fabric-api.sh');
    const config = api.slice(api.indexOf('    get-telemetry-config)'), api.indexOf('    get-active-telemetry-devices)'));
    assert.match(config, /'docker': os\.path\.exists\('\/\.dockerenv'\)/);
});
