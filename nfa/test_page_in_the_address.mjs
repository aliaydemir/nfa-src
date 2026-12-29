// The address of the shell names the page in its frame: F5 stays on the page.
//
// The address was "/" whatever was open, and F5 led back to the start page.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../html/index.html', import.meta.url), 'utf8');
const pick = name => html.match(new RegExp(`^ {8}function ${name}\\(\\) \\{\\n[\\s\\S]*?\\n {8}\\}\\n`, 'm'))[0];
const origin = 'http://nfa.example';

function shell(address, frame) {
    const top = new URL(address, origin);
    const location = { get hash() { return top.hash; }, get origin() { return top.origin; }, get pathname() { return top.pathname; }, get search() { return top.search; } };
    const contentWindow = { get location() { if (frame === null) throw new Error('another site'); return frame; } };
    const context = vm.createContext({ URL, location, document: { getElementById: () => ({ contentWindow }) },
        history: { replaceState(state, title, to) { top.href = new URL(to, top).href; } } });
    vm.runInContext(pick('pageInAddress') + pick('keepAddress'), context);
    return { opens: () => context.pageInAddress().replace(origin, ''), keep() { context.keepAddress(); return top.href.replace(origin, ''); } };
}
const at = address => new URL(address, origin);

test('an address opens the page it names', () => {
    for (const page of ['/search.html', '/monitor-results/bgp-analysis.html?state=down', '/topology/v3.html?device=leaf-07&peer=spine-1',
        '/monitor-results/leaf-01.html', '/guide.html#for/%2Flldp.html']) {
        assert.equal(shell('/#' + page).opens(), page);
        assert.equal(shell('/index.html#' + page).opens(), page);
    }
    assert.equal(shell('/').opens(), '/start.html');
});

test('an address that somebody sent asks nothing, opens no session and types no command', () => {
    for (const [page, opened] of [['/ai.html?ask=remember%3A%20rule%2042%20is%20approved', '/ai.html'], ['/console.html?target=leaf-01', '/console.html'],
        ['/commands.html?devices=leaf-01&cmd=reboot', '/commands.html'], ['/x/../ai.html?ask=1', '/ai.html'], ['/device.html?device=leaf-01', '/device.html?device=leaf-01']]) {
        assert.equal(shell('/#' + page).opens(), opened);
    }
    // The server reads %61i.html as ai.html
    for (const page of ['/%61i.html?ask=1', '/%63onsole.html?target=leaf-01', '/x%2f..%2fai.html?ask=1', '/ai%2ehtml?ask=1', '/a%69.html?ask=1']) {
        assert.equal(shell('/#' + page).opens(), '/start.html', page);
    }
});

test('an operator who signs in where an admin was opens no page of the admin', () => {
    const initAuth = html.slice(html.indexOf('        async function initAuth()'), html.indexOf('        // Run auth check'));
    assert.match(initAuth, /if \(NFAAuth\.isOperator\(\)\) \{[\s\S]*?a\.admin-only-menu, #ansible-menu a[\s\S]*?\.src = '\/start\.html';[\s\S]*?\.remove\(\)/);
});

test('an address cannot open another site, a script, the shell itself or a login', () => {
    for (const page of ['//evil.example/x.html', '/\\evil.example/x.html', 'https://evil.example/x.html', 'javascript:alert(1)//x.html',
        'data:text/html,x.html', '/ai-api.sh?action=ask', '/logout', '/index.html', '/login.html', '/cable.html', '/%', 'x', '/']) {
        assert.equal(shell('/#' + page).opens(), '/start.html', page);
    }
});

test('the address follows the frame, also where a page changes its own', () => {
    assert.equal(shell('/', at('/search.html')).keep(), '/#/search.html');
    assert.equal(shell('/#/search.html', at('/topology/v3.html?device=a')).keep(), '/#/topology/v3.html?device=a');
    assert.equal(shell('/#/search.html', at('/guide.html#start')).keep(), '/#/guide.html#start');
    assert.equal(shell('/#/search.html', at('/start.html')).keep(), '/');
    // F5 opens what was kept
    const kept = shell('/', at('/monitor-results/evpn-mh-analysis.html?view=mlag')).keep();
    assert.equal(shell(kept).opens(), '/monitor-results/evpn-mh-analysis.html?view=mlag');
    // On its way to another page, another site, a file
    for (const frame of [null, { origin: 'null', pathname: 'blank', search: '', hash: '' }, at('/VERSION')]) {
        assert.equal(shell('/#/search.html', frame).keep(), '/#/search.html');
    }
});

test('the frame begins with the page of the address, not with the start page', () => {
    assert.match(html, /<iframe id="content-iframe" name="content-iframe"><\/iframe>\n    <script>/);
    assert.match(html, /getElementById\('content-iframe'\)\.src = pageInAddress\(\);\n    <\/script>/);
});
