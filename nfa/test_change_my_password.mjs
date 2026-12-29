// Everybody can change the own password, an admin that of any user.
//
// An operator had no way to: the menu item, the dialog and the API were for
// admins only.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');

function signedIn(role, answer = { success: true }) {
    const fields = {}, sent = [];
    const context = vm.createContext({
        URLSearchParams, setTimeout() {}, console,
        window: { location: { pathname: '/' }, addEventListener() {} },
        document: { getElementById: id => fields[id] || null, addEventListener() {} },
        fetch: async (address, options) => { sent.push([address, options.body]); return { json: async () => answer }; },
    });
    context.window.top = context.window.parent = context.window;
    vm.runInContext(read('css/auth.js') + '\nglobalThis.auth = NFAAuth;', context);
    const auth = context.auth;
    Object.assign(auth, { user: role === 'admin' ? 'admin' : 'noc', role });
    const dialog = auth.createPasswordModal();
    for (const [, id] of dialog.matchAll(/id="([\w-]+)"/g)) fields[id] = { value: '', textContent: '', style: {} };
    return { auth, fields, sent, dialog, menu: auth.createUserMenu() };
}

test('an operator changes the own password with the current one', async () => {
    const { auth, fields, sent, dialog, menu } = signedIn('operator');
    assert.match(menu, />Change my password</);
    assert.doesNotMatch(menu, /User Management|Change Passwords/);
    assert.ok(fields['pw-current-password'] && !fields['pw-target-user']);
    assert.match(dialog, /<h3>Change my password<\/h3>/);
    fields['pw-current-password'].value = 'old one&more';
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'new=pass word';
    await auth.handlePasswordChange();
    assert.deepEqual(sent, [['/auth-api?action=change-own-password', 'current_password=old+one%26more&new_password=new%3Dpass+word']]);
    assert.equal(fields['pw-success'].textContent, 'Password changed successfully');
    assert.equal(fields['pw-current-password'].value, '');
});

test('a wrong password is said, and the dialog stays', async () => {
    const { auth, fields } = signedIn('operator', { success: false, error: 'The current password is wrong' });
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'longenough';
    await auth.handlePasswordChange();
    assert.equal(fields['pw-error'].textContent, 'The current password is wrong');
    assert.equal(fields['pw-new-password'].value, 'longenough');
});

test('an admin still changes that of any user', async () => {
    const { auth, fields, sent, menu } = signedIn('admin');
    assert.match(menu, />Change Passwords</);
    assert.ok(fields['pw-target-user'] && !fields['pw-current-password']);
    fields['pw-target-user'].value = 'noc';
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'longenough';
    await auth.handlePasswordChange();
    assert.deepEqual(sent, [['/auth-api?action=change-password', 'target_user=noc&new_password=longenough']]);
});

test('the shell gives every account the dialog, and only an admin the list of users', () => {
    const shell = read('index.html');
    const at = shell.indexOf('NFAAuth.createPasswordModal()'), admins = shell.indexOf('if (NFAAuth.isAdmin()) {', at);
    assert.ok(at > 0 && admins > at && shell.indexOf('NFAAuth.createUserManagementModal()') > admins);
});
