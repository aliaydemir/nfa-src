// Everybody can change the own password, an admin that of any user.
//
// An operator had no way to: the menu item, the dialog and the API were for
// admins only.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const place = /<div class="su-panel" data-step-key="users">.*?\n {16}<\/div>\n/s.exec(read('setup.html'))[0];

// markup: what the page shows instead of the dialogs of the shell
function signedIn(role, answer = { success: true }, markup = '') {
    const fields = {}, sent = [], later = [], keys = [], page = { question: null, heard: [], told: [] };
    const context = vm.createContext({
        URLSearchParams, setTimeout: run => later.push(run), console,
        localStorage: { setItem: key => page.told.push(key) },
        window: { location: { pathname: '/' }, addEventListener: (type, run) => { if (type === 'storage') page.heard.push(run); } },
        document: { getElementById: id => fields[id] || null, addEventListener: (type, run) => { if (type === 'keydown') keys.push(run); }, querySelector: () => page.question, createElement: () => ({ style: {} }) },
        fetch: async (address, options) => { sent.push([address, options?.body]); return { json: async () => answer }; },
    });
    context.window.top = context.window.parent = context.window;
    vm.runInContext(read('css/auth.js') + '\nglobalThis.auth = NFAAuth;', context);
    const auth = context.auth;
    Object.assign(auth, { user: role === 'admin' ? 'admin' : 'noc', role });
    const dialog = auth.createPasswordModal(), menu = auth.createUserMenu();
    for (const [, id] of (markup || dialog + menu + auth.createUserManagementModal()).matchAll(/id="([\w-]+)"/g)) {
        fields[id] = { value: '', textContent: '', style: { display: /modal$/.test(id) ? 'none' : '' }, focus() { page.focus = id; }, classList: { shown: false, toggle() { this.shown = !this.shown; }, remove() { this.shown = false; } } };
    }
    return { auth, fields, sent, dialog, menu, page, window: context.window, later: () => later.splice(0).forEach(run => run()), press: key => keys.forEach(run => run({ key })) };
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
    assert.deepEqual(sent, [['/auth-api?action=change-password', 'target_user=noc&new_password=longenough'], ['/auth-api?action=list-users', undefined]]);
});

test('the list of accounts is that of now, and the chosen one stays', async () => {
    const { auth, fields, sent, page } = signedIn('admin', { success: true, users: [{ username: 'admin', role: 'admin' }, { username: 'ali', role: 'operator' }] });
    const select = fields['pw-target-user'];
    // As a browser does: a new list begins with its first entry
    Object.defineProperty(select, 'innerHTML', { set(html) { this.html = html; this.value = 'admin'; } });
    auth.showPasswordModal();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([sent[0][0], page.focus], ['/auth-api?action=list-users', 'pw-target-user']);
    assert.match(select.html, /<option value="ali">ali \(operator\)</);
    select.value = 'ali';
    await auth.loadUserList();
    assert.equal(select.value, 'ali');
});

test('the dialog does not close under the next password, and forgets what was typed', async () => {
    const { auth, fields, later } = signedIn('admin');
    fields['password-modal'].style.display = 'flex';
    for (const next of ['next pass', '']) {
        fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'longenough';
        await auth.handlePasswordChange();
        fields['pw-new-password'].value = next;
        later();
        assert.equal(fields['password-modal'].style.display, next ? 'flex' : 'none');
    }
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'half-typed';
    auth.hidePasswordModal();
    assert.deepEqual([fields['pw-new-password'].value, fields['pw-confirm-password'].value], ['', '']);
});

test('the keyboard reaches the menu, and Escape leaves it', () => {
    const { auth, fields, menu, dialog, page, press } = signedIn('admin');
    assert.match(menu, /<button type="button" class="user-menu-trigger"/);
    assert.match(dialog, /id="pw-confirm-password"[^>]*event\.key === 'Enter'/);
    auth.toggleMenu();
    press('a');
    assert.equal(fields['user-dropdown'].classList.shown, true);
    auth.toggleMenu();
    auth.showPasswordModal();
    page.question = {};                 // "Delete user?" is open on top: Escape is an answer to it
    press('Escape');
    assert.equal(fields['password-modal'].style.display, 'flex');
    page.question = null;
    press('Escape');
    assert.deepEqual([fields['password-modal'].style.display, fields['user-dropdown'].classList.shown], ['none', false]);
});

test('Enter pressed twice changes the password once, and no old message waits in the dialog', async () => {
    const { auth, fields, sent, dialog, later } = signedIn('operator');
    assert.match(dialog, /event\.key === 'Enter' && !event\.repeat/);
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'longenough';
    await Promise.all([auth.handlePasswordChange(), auth.handlePasswordChange()]);
    await auth.handlePasswordChange();
    assert.equal(sent.length, 1);
    assert.deepEqual([fields['pw-error'].style.display, fields['pw-success'].style.display], ['none', 'block']);
    later();
    await auth.handlePasswordChange();
    assert.equal(fields['pw-error'].textContent, 'Password must be at least 6 characters');
    auth.hidePasswordModal();
    assert.deepEqual([fields['pw-error'].style.display, fields['pw-success'].style.display], ['none', 'none']);
});

test('a double click creates an account once', async () => {
    const { auth, fields, sent, later } = signedIn('admin', { success: true, message: 'created', users: [] });
    assert.match(auth.createUserManagementModal(), /id="um-new-password"[^>]*event\.key === 'Enter' && !event\.repeat/);
    fields['um-new-username'].value = 'ali';
    fields['um-new-password'].value = 'secret-1';
    await Promise.all([auth.createUser(), auth.createUser()]);
    await auth.createUser();
    assert.deepEqual(sent.map(([address]) => address), ['/auth-api?action=create-user', '/auth-api?action=list-users']);
    assert.equal(fields['um-error'].style.display, 'none');
    later();
    await auth.createUser();
    assert.equal(fields['um-error'].textContent, 'Username is required');
});

test('the shell gives every account the dialog, and only an admin the list of users', () => {
    const shell = read('index.html');
    const at = shell.indexOf('NFAAuth.createPasswordModal()'), admins = shell.indexOf('if (NFAAuth.isAdmin()) {', at);
    assert.ok(at > 0 && admins > at && shell.indexOf('NFAAuth.createUserManagementModal()') > admins);
});

test('Setup -> Users does what both dialogs do, with the same functions', async () => {
    const answer = { success: true, message: 'done', users: [{ username: 'admin', role: 'admin' }, { username: 'ali', role: 'operator' }] };
    const { auth, fields, sent, page } = signedIn('admin', answer, place);
    await auth.loadUserList();
    assert.match(fields['um-user-list'].innerHTML, /Protected[\s\S]*NFAAuth\.deleteUser\('ali'\)/);
    assert.match(fields['pw-target-user'].innerHTML, /<option value="ali">ali \(operator\)</);
    fields['um-new-username'].value = 'noc';
    fields['um-new-password'].value = 'secret-1';
    await auth.createUser();
    fields['um-error'].style.display = 'block';         // of a user that exists already
    auth.deleteUser('ali');
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([fields['um-error'].style.display, fields['um-success'].textContent], ['none', 'done']);
    fields['pw-target-user'].value = 'noc';
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'secret-2';
    await auth.handlePasswordChange();
    const list = ['/auth-api?action=list-users', undefined];
    assert.deepEqual(sent, [list, ['/auth-api?action=create-user', 'username=noc&password=secret-1'], list, ['/auth-api?action=delete-user', 'username=ali'], list,
        ['/auth-api?action=change-password', 'target_user=noc&new_password=secret-2'], list]);
    // The other frames and tabs are told of each of the three, and show it
    assert.deepEqual([page.told, page.heard.length], [Array(3).fill('nfa_accounts_changed'), 1]);
    page.heard[0]({ key: 'nfa.theme' });
    assert.equal(sent.length, 7);
    page.heard[0]({ key: 'nfa_accounts_changed' });
    assert.equal(sent.length, 8);
    for (const id of ['um-new-password', 'pw-new-password', 'pw-confirm-password']) assert.match(place, new RegExp(`type="password" id="${id}" autocomplete="new-password"`));
});

test('a list that cannot be read says why', async () => {
    const { auth, fields } = signedIn('admin', { success: false, error: 'Not authenticated' }, place);
    await auth.loadUserList();
    assert.equal(fields['um-user-list'].textContent, 'Not authenticated');
});

test('an administrator reads in Setup which accounts still have the password NFA was shipped with', async () => {
    const users = { success: true, users: [{ username: 'admin', role: 'admin' }, { username: 'operator', role: 'operator', shipped_password: true }] };
    const { auth, fields, window } = signedIn('admin', users, place), opened = [];
    const note = fields['shipped-passwords'] = { hidden: true, parts: [], replaceChildren(...parts) { this.parts = parts; }, append(part) { this.parts.push(part); } };
    window.showUsers = name => opened.push(name);
    await auth.loadUserList();
    assert.equal(note.hidden, false);
    assert.match(note.parts[0], /^Still with the password NFA was shipped with: operator\. /);
    note.parts[1].onclick({ preventDefault() {} });
    assert.deepEqual(opened, ['operator']);
    // Another password, or one account less: the line goes with it
    delete users.users[1].shipped_password;
    fields['pw-new-password'].value = fields['pw-confirm-password'].value = 'longenough';
    await auth.handlePasswordChange();
    assert.equal(note.hidden, true);
});

test('Setup has the place for that line, and the start page none', () => {
    assert.match(read('setup.html'), /id="shipped-passwords"[^>]* hidden>/);
    for (const name of ['start.html', 'index.html']) assert.doesNotMatch(read(name), /shipped-passwords|noteShippedPasswords/);
});

test('the link of that line, the row in the list and the address open the place', () => {
    const setup = read('setup.html'), at = setup.indexOf('function showBMCMappings()');
    const fields = {}, rows = ['step-0', 'step-users', 'step-bmc'].map(id => ({ id, on: false, classList: { toggle(name, on) { rows.find(row => row.id === id).on = on; } }, setAttribute() {}, removeAttribute() {}, scrollIntoView() { fields.seen = id; } }));
    const panels = ['run', 'users', 'bmc'].map(key => ({ dataset: { stepKey: key }, classList: { toggle(name, on) { if (on) fields.panel = key; } } }));
    const context = vm.createContext({
        uninstallCommitted: false, uninstallStarting: false, current: 0, STEPS: [1, 2], URL, location: { href: 'http://nfa/setup.html?step=run' },
        history: { replaceState: (state, title, address) => { fields.address = address; } }, NFAAuth: { loadUserList() { fields.loaded = true; } },
        document: { querySelectorAll: what => what === '.su-step' ? rows : panels, getElementById: id => fields[id] ||= { style: {}, focus() { fields.focus = id; } } },
    });
    vm.runInContext(setup.slice(at, setup.indexOf('function showUninstall()')), context);
    context.showUsers('operator');
    assert.deepEqual([fields.panel, fields.seen, fields.loaded, fields.address, fields['pw-target-user'].value, fields.focus], ['users', 'step-users', true, '/setup.html?step=users', 'operator', 'pw-new-password']);
    assert.deepEqual(rows.filter(row => row.on).map(row => row.id), ['step-users']);
    context.showBMCMappings();
    assert.deepEqual([fields.panel, fields['nav-ind'].textContent, fields.address], ['bmc', 'BMC Mappings', '/setup.html?step=bmc']);
    // goStep() marks a step by its place in the list: what has no number stands below the steps
    const list = setup.slice(setup.indexOf('function renderSteps()'), setup.indexOf('function goStep('));
    assert.ok(list.indexOf('STEPS.forEach') < list.indexOf("'users', 'U', 'Users'"));
    assert.match(setup, /if \(sp === 'users'\) startPlace = showUsers;/);
});
