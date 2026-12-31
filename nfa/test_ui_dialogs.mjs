import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// css/ui-dialogs.js shows what a page says with alert(): short texts in a toast
// that goes by itself after four seconds, the others in a box with an OK button.

const script = fs.readFileSync(new URL('../html/css/ui-dialogs.js', import.meta.url), 'utf8');

function said(message) {
    const shown = [];
    const context = vm.createContext({ document: { readyState: 'loading', addEventListener() {} } });
    context.window = context;
    vm.runInContext(script, context);
    context.nfaToast = (text, type) => shown.push(['toast', type, text]);
    context.nfaInfo = (title, html) => shown.push(['box', title, html]);
    context.alert(message);
    return shown[0];
}

test('a short text goes by itself', () => {
    assert.deepEqual(said('Please enter a VLAN ID'), ['toast', 'error', 'Please enter a VLAN ID']);
    assert.deepEqual(said('Port profile saved.'), ['toast', 'success', 'Port profile saved.']);
});

test('an error that takes longer to read than a toast is shown stays until it is closed', () => {
    const long = 'Error: The vlan_profiles of <this> project stand in group_vars/all/fabric.yaml, and NFA reads and writes those of ' +
        'group_vars/all/vlan_profiles.yaml only. Move them there first, in Fabric Editor. Nothing was saved';
    assert.deepEqual(said(long), ['box', 'Error', long.replace('<this>', '&lt;this&gt;')]);
});

test('a long text about a success still goes by itself, one with a line break does not', () => {
    const done = 'VLAN created and assigned to 3 device(s)! Leaking configured on 3 device(s). Run Generate, then Deploy, to apply changes.';
    assert.deepEqual(said(done), ['toast', 'success', done]);
    assert.deepEqual(said('Done\nRun Generate'), ['box', 'Done', 'Done<br>Run Generate']);
});
