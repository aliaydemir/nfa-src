// NFA Authentication Module
// Include this in all protected pages

// Ensure the shared dark-themed dialogs (nfaToast / nfaConfirm / nfaPrompt) are available
// on every page that loads auth.js. Loaded from the same directory as this script so it works
// from sub-directory pages too. This also routes any native alert() through our dark UI.
(function () {
    if (window.__nfaDialogsLoaded || window.__nfaDialogsRequested) return;
    window.__nfaDialogsRequested = true;
    try {
        var base = 'css/';
        var cur = document.currentScript;
        if (cur && cur.src) base = cur.src.replace(/[^\/]*$/, '');
        var s = document.createElement('script');
        s.src = base + 'ui-dialogs.js';
        (document.head || document.documentElement).appendChild(s);
    } catch (e) {}
})();

// An HTML page where JSON was asked for comes from the web server, not from NFA.
// The pages show this sentence; they showed "Unexpected token '<'".
(function () {
    if (typeof Response === 'undefined') return;
    const json = Response.prototype.json;
    Response.prototype.json = async function () {
        try {
            return await json.call(this);
        } catch (e) {
            if (e.name !== 'SyntaxError' || !/^text\/html/i.test(this.headers.get('Content-Type') || '')) throw e;
            throw new Error({
                401: 'Your session has ended. Sign in again',
                413: 'The file is larger than the web server accepts',
                502: 'NFA does not answer (HTTP 502). Try again in a minute',
                503: 'NFA does not answer (HTTP 503). Try again in a minute',
                504: 'No answer in time (HTTP 504). The work may still go on: reload before you try again'
            }[this.status] || `The web server sent a page of its own (HTTP ${this.status})`);
        }
    };
})();

const NFAAuth = {
    user: null,
    role: null,
    hostname: 'nfa',
    lastCheckTransient: false,
    lastCheckStatus: 0,
    lastCheckReason: '',
    
    // Check if user is authenticated
    async check() {
        let data = null;
        this.lastCheckTransient = false;
        this.lastCheckStatus = 0;
        this.lastCheckReason = '';
        try {
            const response = await fetch('/auth-api?action=check');
            // Recorded before the body is parsed so a non-JSON reply can still
            // name which link of the nginx → fcgiwrap → auth-api.sh chain failed.
            this.lastCheckStatus = response.status;
            data = JSON.parse(await response.text());
        } catch (e) {
            // Network error or server busy (e.g. fcgiwrap busy with a long-running
            // request). Do NOT redirect to login — the session may still be valid.
            // The caller handles the false return by aborting its own action.
            console.error('Auth check failed:', e);
            this.lastCheckTransient = true;
            this.lastCheckReason = this.describeCheckFailure(this.lastCheckStatus);
            return false;
        }

        if (data && data.authenticated) {
            this.user = data.username;
            this.role = data.role;
            this.hostname = (
                typeof data.nfa_hostname === 'string' &&
                /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(data.nfa_hostname)
            ) ? data.nfa_hostname : 'nfa';
            try { localStorage.setItem('nfa_role', data.role || ''); } catch (e) {}
            // A Cable Check session (the login page opens it without a
            // password) has the views of /cable.html and nothing else.
            // Any other page leads there. The server refuses the data of the
            // other pages to that session; this only spares it an empty page.
            if (this.isCable() && !this.inCableCheck()) {
                this.noteMapLink(this.getTopWindow());
                this.getTopWindow().location.href = '/cable.html';
                return false;
            }
            return true;
        } else {
            // Server explicitly returned authenticated:false — redirect to login.
            this.redirectToLogin();
            return false;
        }
    },
    
    // Page-load auth gate with retries. Only transient failures (network
    // error, 5xx/non-JSON reply from a busy fcgiwrap) are retried; a clean
    // authenticated:false verdict redirects to login via check() and is
    // never retried. Returns the final check() result.
    async checkWithRetry(attempts = 3, backoffMs = 1000) {
        for (let attempt = 1; attempt <= attempts; attempt++) {
            const ok = await this.check();
            if (ok || !this.lastCheckTransient) return ok;
            if (attempt < attempts) {
                await new Promise(resolve => setTimeout(resolve, backoffMs * attempt));
            }
        }
        return false;
    },

    // A transient auth check tells the page nothing beyond "not now", so an
    // operator cannot separate a stopped CGI backend from a missing nginx route
    // or an unreachable server. Name the failing link instead, the way the
    // Console pre-open probe reports its own admission failures.
    describeCheckFailure(status) {
        if (!status) return 'Cannot reach the NFA web server';
        if (status === 502 || status === 503) {
            return `The web server cannot reach the CGI backend (HTTP ${status}) — ` +
                'fcgiwrap is stopped, or its socket is unreachable by nginx';
        }
        if (status === 504) {
            return `The CGI backend did not answer in time (HTTP ${status})`;
        }
        if (status === 404) {
            return 'The web server has no route for /auth-api (HTTP 404) — ' +
                'the NFA nginx site is not enabled, or a proxy strips the path';
        }
        if (status === 403) {
            return 'The web server refused /auth-api (HTTP 403) — ' +
                'check the ownership and mode of auth-api.sh in the web root';
        }
        if (status >= 500) {
            return `The auth API failed on the server (HTTP ${status}) — ` +
                'see the nginx error log';
        }
        return `The auth API replied HTTP ${status} without valid JSON`;
    },

    // Sentence for a page to display once checkWithRetry() has given up.
    lastCheckMessage() {
        return `${this.lastCheckReason || 'Cannot reach the NFA web server'}. Reload the page to retry.`;
    },

    // Redirect to login page (break out of iframe to avoid nested app shell)
    redirectToLogin() {
        const topWin = this.getTopWindow();
        if (!topWin.location.pathname.includes('login.html')) {
            this.noteMapLink(topWin);
            topWin.location.href = '/login.html';
        }
    },

    // A map or a page of the shell opened by a link someone sent, or left when
    // the session ended: the login page goes on to it. From everywhere else a
    // login leads to the start page.
    noteMapLink(topWin) {
        try {
            const { pathname, search, hash } = topWin.location;
            if (pathname.startsWith('/topology/') && search) sessionStorage.setItem('nfa.next', pathname + search);
            else if (/^\/(index\.html)?$/.test(pathname) && /^#\//.test(hash)) sessionStorage.setItem('nfa.next', '/' + hash);
            else sessionStorage.removeItem('nfa.next');
        } catch (e) { /* no storage: the start page */ }
    },

    // Get the top window safely, falling back to current window if same-origin access fails
    getTopWindow() {
        try {
            if (window.top && window.top !== window) {
                void window.top.location.pathname;
                return window.top;
            }
        } catch (e) {
        }
        return window;
    },
    
    // Logout
    async logout() {
        let logoutSucceeded = false;
        try {
            const response = await fetch('/auth-api?action=logout', { method: 'POST' });
            if (!response || !response.ok) {
                throw new Error(`Logout request failed${response && response.status ? ` (${response.status})` : ''}`);
            }
            // The current endpoint returns JSON. Also accept a successful no-content or
            // legacy response that does not expose json(), but never ignore success:false.
            if (response.status !== 204 && typeof response.json === 'function') {
                const data = await response.json();
                if (!data || data.success !== true) throw new Error('Logout was not confirmed by the server');
            }
            logoutSucceeded = true;
        } catch (e) {
            console.error('Logout error:', e);
        }
        // Preserve reconnectable Console SIDs when logout did not actually happen. The
        // normal redirect remains unchanged, and a later successful logout will clear them.
        if (logoutSucceeded) this.clearConsoleSessionState();
        try { localStorage.removeItem('nfa_role'); } catch (e) {}
        this.getTopWindow().location.href = '/login.html';
    },

    // Console PTY ids must never survive an authentication boundary. Keep visual
    // preferences (for example font size), but remove all per-tab Console state.
    clearConsoleSessionState() {
        const stores = [];
        try { stores.push(window.sessionStorage); } catch (e) {}
        try {
            const topWin = this.getTopWindow();
            if (topWin !== window && topWin.sessionStorage) stores.push(topWin.sessionStorage);
        } catch (e) {}
        stores.forEach(store => {
            try {
                // Explicit removal also supports small storage mocks without key()/length.
                store.removeItem('nfa_console_tabs');
                const keys = [];
                for (let i = 0; i < store.length; i += 1) {
                    const key = store.key(i);
                    if (key && key.indexOf('nfa_console_') === 0) keys.push(key);
                }
                keys.forEach(key => store.removeItem(key));
            } catch (e) {}
        });
    },
    
    // Check if user is admin
    isAdmin() {
        return this.role === 'admin';
    },
    
    // Check if user is operator
    isOperator() {
        return this.role === 'operator';
    },

    // A Cable Check session: no account, opened from the login page
    isCable() {
        return this.role === 'cable';
    },

    // Is this page shown by the Cable Check page (/cable.html)?
    inCableCheck() {
        try {
            return this.getTopWindow().location.pathname === '/cable.html';
        } catch (e) {
            return false;
        }
    },
    
    // Hide elements for operators
    hideForOperator(selector) {
        if (this.isOperator()) {
            const elements = document.querySelectorAll(selector);
            elements.forEach(el => el.style.display = 'none');
        }
    },
    
    // Show elements only for admin
    showForAdmin(selector) {
        if (!this.isAdmin()) {
            const elements = document.querySelectorAll(selector);
            elements.forEach(el => el.style.display = 'none');
        }
    },
    
    // Create user menu HTML
    createUserMenu() {
        const menuHtml = `
            <div class="user-menu" id="user-menu">
                <button type="button" class="user-menu-trigger" aria-haspopup="true" onclick="NFAAuth.toggleMenu()">
                    <span class="user-icon">&#9679;</span>
                    <span class="user-name">${this.user}</span>
                </button>
                <div class="user-dropdown" id="user-dropdown">
                    ${this.isAdmin() ? '<a href="#" onclick="NFAAuth.showUserManagementModal(); return false;">User Management</a>' : ''}
                    <a href="#" onclick="NFAAuth.showPasswordModal(); return false;">${this.isAdmin() ? 'Change Passwords' : 'Change my password'}</a>
                    <a href="#" onclick="NFAAuth.logout(); return false;">Logout</a>
                </div>
            </div>
        `;
        return menuHtml;
    },
    
    // Toggle dropdown menu
    toggleMenu() {
        const dropdown = document.getElementById('user-dropdown');
        if (dropdown) {
            dropdown.classList.toggle('show');
        }
    },
    
    // Show password change modal; target: the account it is opened for
    showPasswordModal(target) {
        const modal = document.getElementById('password-modal');
        if (modal) {
            modal.style.display = 'flex';
            document.getElementById(this.isAdmin() ? 'pw-target-user' : 'pw-current-password').focus();
        }
        if (this.isAdmin()) this.loadUserList().then(() => {
            if (target) document.getElementById('pw-target-user').value = target;
        });
        document.getElementById('user-dropdown')?.classList.remove('show');
    },

    // A line for administrators: the accounts that NFA came with and whose password nobody has changed
    async noteShippedPasswords(box) {
        if (!box || !this.isAdmin()) return;
        if (!box.dataset.watching) {
            box.dataset.watching = 'yes';
            window.addEventListener('storage', event => { if (event.key === 'nfa_password_changed') this.noteShippedPasswords(box); });
        }
        let names = [];
        try {
            const data = await (await fetch('/auth-api?action=list-users')).json();
            names = (data.users || []).filter(user => user.shipped_password).map(user => user.username);
        } catch (e) { /* no answer: say nothing rather than warn wrongly */ }
        box.hidden = !names.length;
        if (!names.length) return;
        box.replaceChildren(`Still with the password NFA was shipped with: ${names.join(', ')}. Whoever reaches this page can sign in with it. `);
        const shell = this.getTopWindow();      // has the dialog; a page opened in a tab of its own has none
        if (!shell.NFAAuth || !shell.document.getElementById('password-modal')) return;
        const change = document.createElement('a');
        change.href = '#';
        change.style.cssText = 'color:#76b900;white-space:nowrap';
        change.textContent = 'Change it';
        change.onclick = event => {
            event.preventDefault();
            shell.NFAAuth.showPasswordModal(names[0]);
        };
        box.append(change);
    },
    
    // Hide password modal
    hidePasswordModal() {
        const modal = document.getElementById('password-modal');
        if (modal) {
            modal.style.display = 'none';
        }
        for (const id of ['pw-current-password', 'pw-new-password', 'pw-confirm-password']) {
            const field = document.getElementById(id);
            if (field) field.value = '';
        }
        for (const id of ['pw-error', 'pw-success']) {
            const note = document.getElementById(id);
            if (note) note.style.display = 'none';
        }
    },
    
    // Change password: an admin that of any user, everybody else their own
    async changePassword(targetUser, newPassword, currentPassword) {
        const [address, who] = targetUser ? ['/auth-api?action=change-password', { target_user: targetUser }]
            : ['/auth-api?action=change-own-password', { current_password: currentPassword }];
        try {
            const response = await fetch(address, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/x-www-form-urlencoded'
                },
                body: new URLSearchParams({ ...who, new_password: newPassword }).toString()
            });
            
            const data = await response.json();
            // The pages in the other frames and tabs hear of it (noteShippedPasswords)
            if (data.success) try { localStorage.setItem('nfa_password_changed', String(Date.now())); } catch (e) {}
            return data;
        } catch (e) {
            return { success: false, error: 'Connection error' };
        }
    },
    
    // Create password modal HTML
    createPasswordModal() {
        const modalHtml = `
            <div id="password-modal" class="modal" style="display: none;">
                <div class="modal-content">
                    <div class="modal-header">
                        <h3>${this.isAdmin() ? 'Change Password' : 'Change my password'}</h3>
                        <span class="modal-close" onclick="NFAAuth.hidePasswordModal()">&times;</span>
                    </div>
                    <div class="modal-body">
                        ${this.isAdmin() ? `<div class="form-group">
                            <label>Select User</label>
                            <select id="pw-target-user">
                                <option value="admin">admin</option>
                                <option value="operator">operator</option>
                            </select>
                        </div>` : `<div class="form-group">
                            <label>Current Password</label>
                            <input type="password" id="pw-current-password" autocomplete="current-password" placeholder="Enter current password">
                        </div>`}
                        <div class="form-group">
                            <label>New Password</label>
                            <input type="password" id="pw-new-password" placeholder="Enter new password (min 6 chars)">
                        </div>
                        <div class="form-group">
                            <label>Confirm Password</label>
                            <input type="password" id="pw-confirm-password" placeholder="Confirm new password" onkeydown="if (event.key === 'Enter' && !event.repeat) NFAAuth.handlePasswordChange()">
                        </div>
                        <div id="pw-error" class="error-text" style="display: none;"></div>
                        <div id="pw-success" class="success-text" style="display: none;"></div>
                    </div>
                    <div class="modal-footer">
                        <button class="btn-cancel" onclick="NFAAuth.hidePasswordModal()">Cancel</button>
                        <button class="btn-save" onclick="NFAAuth.handlePasswordChange()">Change Password</button>
                    </div>
                </div>
            </div>
        `;
        return modalHtml;
    },
    
    // Handle password change form submission
    async handlePasswordChange() {
        // Enter pressed twice: the second one said that the old password is wrong by now.
        if (this.changingPassword) return;
        const targetUser = this.isAdmin() ? document.getElementById('pw-target-user').value : '';
        const current = document.getElementById('pw-current-password');
        const newPassword = document.getElementById('pw-new-password').value;
        const confirmPassword = document.getElementById('pw-confirm-password').value;
        const errorDiv = document.getElementById('pw-error');
        const successDiv = document.getElementById('pw-success');
        
        errorDiv.style.display = 'none';
        successDiv.style.display = 'none';
        
        if (newPassword.length < 6) {
            errorDiv.textContent = 'Password must be at least 6 characters';
            errorDiv.style.display = 'block';
            return;
        }
        
        if (newPassword !== confirmPassword) {
            errorDiv.textContent = 'Passwords do not match';
            errorDiv.style.display = 'block';
            return;
        }
        
        this.changingPassword = true;
        const result = await this.changePassword(targetUser, newPassword, current ? current.value : '');
        setTimeout(() => { this.changingPassword = false; }, 500);
        
        if (result.success) {
            successDiv.textContent = 'Password changed successfully';
            successDiv.style.display = 'block';
            document.getElementById('pw-new-password').value = '';
            document.getElementById('pw-confirm-password').value = '';
            if (current) current.value = '';
            
            setTimeout(() => {
                // Not while the next password is typed.
                if (!document.getElementById('pw-new-password').value) this.hidePasswordModal();
                successDiv.style.display = 'none';
            }, 2000);
        } else {
            errorDiv.textContent = result.error || 'Failed to change password';
            errorDiv.style.display = 'block';
        }
    },
    
    // Show user management modal
    async showUserManagementModal() {
        const modal = document.getElementById('user-management-modal');
        if (modal) {
            modal.style.display = 'flex';
            document.getElementById('um-new-username').focus();
            await this.loadUserList();
        }
        this.toggleMenu(); // Close dropdown
    },
    
    // Hide user management modal
    hideUserManagementModal() {
        const modal = document.getElementById('user-management-modal');
        if (modal) {
            modal.style.display = 'none';
        }
        // Clear form
        document.getElementById('um-new-username').value = '';
        document.getElementById('um-new-password').value = '';
        document.getElementById('um-error').style.display = 'none';
        document.getElementById('um-success').style.display = 'none';
    },
    
    // Load user list
    async loadUserList() {
        try {
            const response = await fetch('/auth-api?action=list-users');
            const data = await response.json();
            
            if (data.success && data.users) {
                const listDiv = document.getElementById('um-user-list');
                listDiv.innerHTML = data.users.map(user => `
                    <div class="user-list-item">
                        <div class="user-list-info">
                            <span class="user-list-name">${user.username}</span>
                            <span class="user-list-role ${user.role}">${user.role}</span>
                        </div>
                        ${user.username !== 'admin' ? `<button class="btn-delete-user" onclick="NFAAuth.deleteUser('${user.username}')">Delete</button>` : '<span class="protected-badge">Protected</span>'}
                    </div>
                `).join('');
                
                // Update password modal select options
                this.updatePasswordUserSelect(data.users);
            }
        } catch (e) {
            console.error('Failed to load users:', e);
        }
    },
    
    // Update password modal user select
    updatePasswordUserSelect(users) {
        const select = document.getElementById('pw-target-user');
        if (select && users) {
            const chosen = select.value;
            select.innerHTML = users.map(user => 
                `<option value="${user.username}">${user.username} (${user.role})</option>`
            ).join('');
            if (users.some(user => user.username === chosen)) select.value = chosen;
        }
    },
    
    // Create new user
    async createUser() {
        // The second half of a double click: "created" stood beside "already exists".
        if (this.creatingUser) return;
        const username = document.getElementById('um-new-username').value.trim();
        const password = document.getElementById('um-new-password').value;
        const errorDiv = document.getElementById('um-error');
        const successDiv = document.getElementById('um-success');
        
        errorDiv.style.display = 'none';
        successDiv.style.display = 'none';
        
        if (!username) {
            errorDiv.textContent = 'Username is required';
            errorDiv.style.display = 'block';
            return;
        }
        
        if (password.length < 6) {
            errorDiv.textContent = 'Password must be at least 6 characters';
            errorDiv.style.display = 'block';
            return;
        }
        
        this.creatingUser = true;
        try {
            const response = await fetch('/auth-api?action=create-user', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: `username=${encodeURIComponent(username)}&password=${encodeURIComponent(password)}`
            });
            
            const data = await response.json();
            
            if (data.success) {
                successDiv.textContent = data.message;
                successDiv.style.display = 'block';
                document.getElementById('um-new-username').value = '';
                document.getElementById('um-new-password').value = '';
                await this.loadUserList();
                
                setTimeout(() => { successDiv.style.display = 'none'; }, 3000);
            } else {
                errorDiv.textContent = data.error;
                errorDiv.style.display = 'block';
            }
        } catch (e) {
            errorDiv.textContent = 'Connection error';
            errorDiv.style.display = 'block';
        } finally {
            setTimeout(() => { this.creatingUser = false; }, 500);
        }
    },
    
    // Delete user (dark confirm modal, then perform)
    deleteUser(username) {
        const run = () => this._performDeleteUser(username);
        if (window.nfaConfirm) {
            const safe = String(username).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
            nfaConfirm('Delete User', `Delete user <strong>${safe}</strong>? This cannot be undone.`, run);
        } else {
            run();
        }
    },

    async _performDeleteUser(username) {
        const errorDiv = document.getElementById('um-error');
        const successDiv = document.getElementById('um-success');
        
        try {
            const response = await fetch('/auth-api?action=delete-user', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: `username=${encodeURIComponent(username)}`
            });
            
            const data = await response.json();
            
            if (data.success) {
                successDiv.textContent = data.message;
                successDiv.style.display = 'block';
                await this.loadUserList();
                
                setTimeout(() => { successDiv.style.display = 'none'; }, 3000);
            } else {
                errorDiv.textContent = data.error;
                errorDiv.style.display = 'block';
            }
        } catch (e) {
            errorDiv.textContent = 'Connection error';
            errorDiv.style.display = 'block';
        }
    },
    
    // Create user management modal HTML
    createUserManagementModal() {
        const modalHtml = `
            <div id="user-management-modal" class="modal" style="display: none;">
                <div class="modal-content" style="max-width: 500px;">
                    <div class="modal-header">
                        <h3>User Management</h3>
                        <span class="modal-close" onclick="NFAAuth.hideUserManagementModal()">&times;</span>
                    </div>
                    <div class="modal-body">
                        <div class="um-section">
                            <h4>Existing Users</h4>
                            <div id="um-user-list" class="user-list">
                                <div class="loading">Loading...</div>
                            </div>
                        </div>
                        <div class="um-section">
                            <h4>Create New User <span class="role-note">(Operator role)</span></h4>
                            <div class="form-group">
                                <label>Username</label>
                                <input type="text" id="um-new-username" placeholder="Enter username (3-20 chars)">
                            </div>
                            <div class="form-group">
                                <label>Password</label>
                                <input type="password" id="um-new-password" placeholder="Enter password (min 6 chars)" onkeydown="if (event.key === 'Enter' && !event.repeat) NFAAuth.createUser()">
                            </div>
                            <button class="btn-create-user" onclick="NFAAuth.createUser()">Create User</button>
                        </div>
                        <div id="um-error" class="error-text" style="display: none;"></div>
                        <div id="um-success" class="success-text" style="display: none;"></div>
                    </div>
                    <div class="modal-footer">
                        <button class="btn-cancel" onclick="NFAAuth.hideUserManagementModal()">Close</button>
                    </div>
                </div>
            </div>
        `;
        return modalHtml;
    },
    
    // Get CSS styles for auth components
    getStyles() {
        return `
            .user-menu {
                position: relative;
                margin-bottom: 20px;
                padding-bottom: 15px;
                border-bottom: 1px solid #444;
            }
            
            .user-menu-trigger {
                box-sizing: border-box;
                width: 100%;
                font-family: inherit;
                display: flex;
                align-items: center;
                gap: 10px;
                padding: 12px 16px;
                background: linear-gradient(135deg, rgba(118, 185, 0, 0.15) 0%, rgba(100, 160, 0, 0.10) 100%);
                border: 1px solid rgba(118, 185, 0, 0.3);
                border-radius: 8px;
                cursor: pointer;
                color: #76b900;
                font-size: 14px;
                font-weight: 500;
                transition: all 0.3s ease;
            }
            
            .user-menu-trigger:hover {
                background: linear-gradient(135deg, rgba(118, 185, 0, 0.25) 0%, rgba(100, 160, 0, 0.18) 100%);
                border-color: rgba(118, 185, 0, 0.45);
                transform: translateY(-2px);
                box-shadow: 0 4px 8px rgba(0,0,0,0.2);
            }
            
            .user-icon {
                font-size: 10px;
                color: #76b900;
            }
            
            .user-name {
                color: #fff;
            }
            
            .user-role {
                color: #888;
                font-size: 12px;
            }
            
            .user-dropdown {
                position: absolute;
                top: 100%;
                right: 0;
                margin-top: 5px;
                background: #2d2d2d;
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 8px;
                min-width: 160px;
                box-shadow: 0 4px 15px rgba(0, 0, 0, 0.3);
                display: none;
                z-index: 1000;
            }
            
            .user-dropdown.show {
                display: block;
            }
            
            .user-dropdown a {
                display: block;
                padding: 12px 16px;
                color: #ccc;
                text-decoration: none;
                transition: background 0.2s;
            }
            
            .user-dropdown a:hover {
                background: rgba(255, 255, 255, 0.1);
                color: #fff;
            }
            
            .user-dropdown a:first-child {
                border-radius: 8px 8px 0 0;
            }
            
            .user-dropdown a:last-child {
                border-radius: 0 0 8px 8px;
            }
            
            .modal {
                position: fixed;
                top: 0;
                left: 0;
                width: 100%;
                height: 100%;
                background: rgba(0, 0, 0, 0.7);
                display: flex;
                align-items: center;
                justify-content: center;
                z-index: 2000;
            }
            
            .modal-content {
                background: #2d2d2d;
                border-radius: 12px;
                width: 100%;
                max-width: 400px;
                box-shadow: 0 10px 40px rgba(0, 0, 0, 0.5);
            }
            
            .modal-header {
                display: flex;
                justify-content: space-between;
                align-items: center;
                padding: 20px;
                border-bottom: 1px solid rgba(255, 255, 255, 0.1);
            }
            
            .modal-header h3 {
                margin: 0;
                color: #fff;
                font-size: 18px;
            }
            
            .modal-close {
                font-size: 24px;
                color: #888;
                cursor: pointer;
                transition: color 0.2s;
            }
            
            .modal-close:hover {
                color: #fff;
            }
            
            .modal-body {
                padding: 20px;
            }
            
            .modal-body .form-group {
                margin-bottom: 15px;
            }
            
            .modal-body label {
                display: block;
                color: #ccc;
                font-size: 14px;
                margin-bottom: 6px;
            }
            
            .modal-body input,
            .modal-body select {
                width: 100%;
                padding: 10px 12px;
                background: rgba(0, 0, 0, 0.3);
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 6px;
                color: #fff;
                font-size: 14px;
                box-sizing: border-box;
            }
            
            .modal-body input:focus,
            .modal-body select:focus {
                outline: none;
                border-color: #76b900;
            }
            
            .modal-footer {
                padding: 15px 20px;
                border-top: 1px solid rgba(255, 255, 255, 0.1);
                display: flex;
                justify-content: flex-end;
                gap: 10px;
            }
            
            .btn-cancel {
                padding: 10px 20px;
                background: transparent;
                border: 1px solid rgba(255, 255, 255, 0.2);
                color: #ccc;
                border-radius: 6px;
                cursor: pointer;
                transition: all 0.2s;
            }
            
            .btn-cancel:hover {
                background: rgba(255, 255, 255, 0.1);
                color: #fff;
            }
            
            .btn-save {
                padding: 10px 20px;
                background: #76b900;
                border: none;
                color: #fff;
                border-radius: 6px;
                cursor: pointer;
                transition: all 0.2s;
            }
            
            .btn-save:hover {
                background: #8ad400;
            }
            
            .error-text {
                color: #ff6b6b;
                font-size: 13px;
                margin-top: 10px;
            }
            
            .success-text {
                color: #76b900;
                font-size: 13px;
                margin-top: 10px;
            }
            
            /* User Management Modal Styles */
            .um-section {
                margin-bottom: 20px;
                padding-bottom: 15px;
                border-bottom: 1px solid rgba(255, 255, 255, 0.1);
            }
            
            .um-section:last-of-type {
                border-bottom: none;
                margin-bottom: 10px;
            }
            
            .um-section h4 {
                color: #76b900;
                font-size: 14px;
                margin-bottom: 12px;
                font-weight: 600;
            }
            
            .um-section .role-note {
                color: #888;
                font-weight: normal;
                font-size: 12px;
            }
            
            .user-list {
                max-height: 200px;
                overflow-y: auto;
                background: rgba(0, 0, 0, 0.2);
                border-radius: 6px;
                padding: 8px;
            }
            
            .user-list-item {
                display: flex;
                justify-content: space-between;
                align-items: center;
                padding: 10px 12px;
                background: rgba(255, 255, 255, 0.05);
                border-radius: 4px;
                margin-bottom: 6px;
            }
            
            .user-list-item:last-child {
                margin-bottom: 0;
            }
            
            .user-list-info {
                display: flex;
                align-items: center;
                gap: 10px;
            }
            
            .user-list-name {
                color: #fff;
                font-weight: 500;
            }
            
            .user-list-role {
                padding: 2px 8px;
                border-radius: 10px;
                font-size: 11px;
                font-weight: 600;
                text-transform: uppercase;
            }
            
            .user-list-role.admin {
                background: rgba(118, 185, 0, 0.2);
                color: #76b900;
            }
            
            .user-list-role.operator {
                background: rgba(79, 195, 247, 0.2);
                color: #4fc3f7;
            }
            
            .btn-delete-user {
                padding: 5px 12px;
                background: rgba(244, 67, 54, 0.2);
                border: 1px solid rgba(244, 67, 54, 0.5);
                color: #f44336;
                border-radius: 4px;
                cursor: pointer;
                font-size: 12px;
                transition: all 0.2s;
            }
            
            .btn-delete-user:hover {
                background: rgba(244, 67, 54, 0.4);
            }
            
            .protected-badge {
                padding: 5px 12px;
                background: rgba(255, 255, 255, 0.1);
                color: #888;
                border-radius: 4px;
                font-size: 11px;
            }
            
            .btn-create-user {
                width: 100%;
                padding: 10px;
                background: #76b900;
                border: none;
                color: #fff;
                border-radius: 6px;
                cursor: pointer;
                font-size: 14px;
                font-weight: 500;
                transition: all 0.2s;
                margin-top: 10px;
            }
            
            .btn-create-user:hover {
                background: #8ad400;
            }
            
            .loading {
                text-align: center;
                color: #888;
                padding: 20px;
            }
        `;
    }
};

// A top-level const lives in the global lexical scope and never becomes a
// window property, so every `if (window.NFAAuth)` guard in the pages silently
// evaluated to false -- including the admin-only gates on Console, Ask-AI and
// Commands. Publish it explicitly so that idiom means what it reads as.
window.NFAAuth = NFAAuth;

// Escape closes the menu and the dialogs, but not under a question that is open on top
document.addEventListener('keydown', function(e) {
    if (e.key !== 'Escape' || document.querySelector('.nfa-modal.visible')) return;
    document.getElementById('user-dropdown')?.classList.remove('show');
    for (const [id, close] of [['password-modal', 'hidePasswordModal'], ['user-management-modal', 'hideUserManagementModal']]) {
        const modal = document.getElementById(id);
        if (modal && modal.style.display !== 'none') NFAAuth[close]();
    }
});

// Close dropdown when clicking outside
document.addEventListener('click', function(e) {
    if (!e.target.closest('.user-menu')) {
        const dropdown = document.getElementById('user-dropdown');
        if (dropdown) {
            dropdown.classList.remove('show');
        }
    }
});
