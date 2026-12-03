// The "Update Available" popup must not hand a Docker operator one command.
//
// It used to show `curl ... | docker load && docker compose up -d`. On a
// container created with `docker run`, the documented way on a Cumulus
// switch, that loads the new image and leaves the old container running.
// showUpdateInfo() is cut out of index.html and run against a stub page: for
// a Docker deployment the popup names Setup → Update NFA, which puts the
// release into the container, and for a release that needs a new image the
// update steps of the Docker guide, to be run on the host; it offers no
// command to copy. For a native installation it has to be what it was.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/index.html', import.meta.url), 'utf8');
const start = page.indexOf('async function showUpdateInfo()');
const source = page.slice(start, page.indexOf('function updGoToUpdate()', start));
const GUIDE = 'https://github.com/aliaydemir/nfa-src/blob/main/DOCKER.md#updating';

async function popup({ docker, admin = true }) {
    assert.ok(start > 0, 'showUpdateInfo() is missing from index.html');
    const created = [];
    const context = vm.createContext({
        fetch: async () => ({ json: async () => ({ docker }) }),
        window: { NFAAuth: { isAdmin: () => admin } },
        NFAAuth: { isAdmin: () => admin },
        localVersion: '4.2.4', remoteVersion: '4.3.0',
        document: {
            createElement() { const element = { style: {} }; created.push(element); return element; },
            body: { appendChild() {} },
        },
    });
    vm.runInContext(source, context);
    await context.showUpdateInfo();
    assert.equal(created.length, 1);
    const html = created[0].innerHTML;
    return { html, command: html.match(/<pre id="upd-cmd"[^>]*>([^<]*)<\/pre>/)[1] };
}

test('Docker deployment: the popup points at the guide, to be followed on the host', async () => {
    const { html, command } = await popup({ docker: true });
    assert.equal(command, GUIDE);
    assert.doesNotMatch(html, /docker load|docker compose|gunzip/);
    assert.match(html, /Update on the <b[^>]*>host<\/b> with the steps under <b[^>]*>Updating<\/b> in DOCKER\.md/);
    assert.match(html, /<code>docker run<\/code>/);
    assert.match(html, /loading the new image alone leaves the old container running/);
    // The release can be put into the container from the Update step.
    assert.match(html, /<b[^>]*>Setup &rarr; Update NFA<\/b> puts the release into this container and restarts it/);
    assert.match(html, /A release that needs a new image is installed on the host instead/);
    assert.match(html, /updGoToUpdate\(\)/);
    assert.match(html, /v4\.2\.4/);
    assert.match(html, /v4\.3\.0/);
});

test('Docker deployment: only an administrator gets the button to the Update step', async () => {
    const { html } = await popup({ docker: true, admin: false });
    assert.doesNotMatch(html, /updGoToUpdate/);
    assert.match(html, /Setup &rarr; Update NFA/);
});

test('native installation: the popup is unchanged', async () => {
    const { html, command } = await popup({ docker: false });
    assert.equal(command, 'cd ~/nfa-src\ngit pull\n./install.sh');
    assert.match(html, /Setup &rarr; Update NFA/);
    assert.match(html, /updGoToUpdate\(\)/);
    assert.doesNotMatch(html, /DOCKER\.md/);
});
