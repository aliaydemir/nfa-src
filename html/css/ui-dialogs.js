/*
 * NFA shared dark-themed dialogs — replaces native browser alert()/confirm()/prompt().
 *
 * Self-contained: injects its own CSS and exposes global helpers under unique nfa*
 * names so it never collides with any page-specific showToast / showConfirmModal.
 *
 *   nfaToast(message, type[, timeoutMs])      — non-blocking notification (success|error|info|warning)
 *   nfaConfirm(title, htmlMessage, onConfirm[, opts])  — dark confirm modal (Cancel / action)
 *   nfaPrompt(title, label, defaultVal, onSubmit[, opts]) — dark single-line text-input modal
 *   nfaInfo(title, htmlMessage[, opts])       — dark info modal (single OK button)
 *
 * It also overrides window.alert so any remaining native alert() call is rendered in
 * our dark theme instead of the OS popup: single-line -> toast, multi-line -> info modal,
 * and an error too long to read in the four seconds of a toast -> info modal as well.
 * Type is inferred from the message (validation/error keywords checked before success ones).
 * confirm()/prompt() are NOT overridden (they return values synchronously) — those call
 * sites are converted to nfaConfirm/nfaPrompt explicitly.
 */
(function () {
    if (window.__nfaDialogsLoaded) return;
    window.__nfaDialogsLoaded = true;

    var CSS = [
        '.nfa-toast-wrap{position:fixed;bottom:20px;right:20px;z-index:2147483000;display:flex;flex-direction:column;gap:10px;align-items:flex-end;pointer-events:none;}',
        '.nfa-toast{pointer-events:auto;padding:12px 18px;border-radius:6px;font-size:13px;font-family:inherit;line-height:1.45;max-width:420px;box-shadow:0 6px 24px rgba(0,0,0,.4);opacity:0;transform:translateX(120%);transition:opacity .25s ease,transform .25s ease;white-space:pre-line;}',
        '.nfa-toast.show{opacity:1;transform:translateX(0);}',
        '.nfa-toast-success{background:#1b5e20;color:#c8e6c9;border:1px solid #2e7d32;}',
        '.nfa-toast-error{background:#4a1515;color:#ffcdd2;border:1px solid #c62828;}',
        '.nfa-toast-info{background:#0d3b66;color:#bbdefb;border:1px solid #1565c0;}',
        '.nfa-toast-warning{background:#5a4300;color:#ffe0a3;border:1px solid #b58100;}',
        '.nfa-modal{display:none;position:fixed;inset:0;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,.7);z-index:2147483001;justify-content:center;align-items:center;font-family:inherit;}',
        '.nfa-modal.visible{display:flex;}',
        '.nfa-modal-box{background:#2d2d2d;border-radius:8px;width:440px;max-width:92%;box-shadow:0 10px 40px rgba(0,0,0,.5);overflow:hidden;}',
        '.nfa-modal-head{padding:14px 20px;display:flex;justify-content:space-between;align-items:center;}',
        '.nfa-modal-head.danger{background:linear-gradient(135deg,#c53030 0%,#9b2c2c 100%);}',
        '.nfa-modal-head.info{background:linear-gradient(135deg,#1565c0 0%,#0d3b66 100%);}',
        '.nfa-modal-head h3{margin:0;color:#fff;font-size:16px;font-weight:600;}',
        '.nfa-modal-x{background:none;border:none;color:#fff;font-size:24px;line-height:1;cursor:pointer;opacity:.8;padding:0;}',
        '.nfa-modal-x:hover{opacity:1;}',
        '.nfa-modal-body{padding:22px 20px;}',
        '.nfa-modal-body p{color:#ccc;line-height:1.6;margin:0;text-align:center;white-space:pre-line;word-break:break-word;}',
        '.nfa-modal-body label{display:block;color:#aaa;font-size:12px;margin-bottom:6px;}',
        '.nfa-modal-in{width:100%;box-sizing:border-box;background:#1a1a1a;border:1px solid #3c3c3c;border-radius:4px;color:#fff;padding:10px 12px;font-size:14px;font-family:inherit;}',
        '.nfa-modal-in:focus{outline:none;border-color:#76b900;}',
        '.nfa-modal-in:-webkit-autofill,.nfa-modal-in:-webkit-autofill:hover,.nfa-modal-in:-webkit-autofill:focus{-webkit-box-shadow:0 0 0 1000px #1a1a1a inset !important;-webkit-text-fill-color:#fff !important;caret-color:#fff !important;}',
        '.nfa-modal-foot{padding:14px 20px;display:flex;justify-content:flex-end;gap:10px;background:#252526;border-top:1px solid #3c3c3c;}',
        '.nfa-btn{border:none;padding:9px 20px;border-radius:4px;cursor:pointer;font-size:13px;font-family:inherit;}',
        '.nfa-btn-cancel{background:#3c3c3c;color:#d4d4d4;}',
        '.nfa-btn-cancel:hover{background:#4a4a4a;}',
        '.nfa-btn-danger{background:#c53030;color:#fff;}',
        '.nfa-btn-danger:hover{background:#e53e3e;}',
        '.nfa-btn-primary{background:#76b900;color:#0a0a0a;font-weight:600;}',
        '.nfa-btn-primary:hover{background:#8fd400;}'
    ].join('');

    function injectCSS() {
        if (document.getElementById('nfa-dialogs-css')) return;
        var s = document.createElement('style');
        s.id = 'nfa-dialogs-css';
        s.textContent = CSS;
        (document.head || document.documentElement).appendChild(s);
    }

    // ------------------------------------------------------------ toast
    function toastWrap() {
        var w = document.getElementById('nfa-toast-wrap');
        if (!w) {
            w = document.createElement('div');
            w.id = 'nfa-toast-wrap';
            w.className = 'nfa-toast-wrap';
            document.body.appendChild(w);
        }
        return w;
    }
    window.nfaToast = function (message, type, timeout) {
        injectCSS();
        type = type || 'info';
        timeout = timeout || 4000;
        var el = document.createElement('div');
        el.className = 'nfa-toast nfa-toast-' + type;
        el.textContent = (message == null) ? '' : String(message);
        toastWrap().appendChild(el);
        requestAnimationFrame(function () { el.classList.add('show'); });
        setTimeout(function () {
            el.classList.remove('show');
            setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
        }, timeout);
    };

    // ------------------------------------------------------------ modal (shared singleton)
    var _modal, _head, _title, _body, _foot, _onEsc, _pendingCancel;
    function ensureModal() {
        injectCSS();
        if (_modal) return;
        _modal = document.createElement('div');
        _modal.className = 'nfa-modal';
        _modal.innerHTML =
            '<div class="nfa-modal-box">' +
              '<div class="nfa-modal-head"><h3></h3><button class="nfa-modal-x" type="button">&times;</button></div>' +
              '<div class="nfa-modal-body"></div>' +
              '<div class="nfa-modal-foot"></div>' +
            '</div>';
        document.body.appendChild(_modal);
        _head = _modal.querySelector('.nfa-modal-head');
        _title = _modal.querySelector('.nfa-modal-head h3');
        _body = _modal.querySelector('.nfa-modal-body');
        _foot = _modal.querySelector('.nfa-modal-foot');
        _modal.querySelector('.nfa-modal-x').addEventListener('click', closeModal);
        _modal.addEventListener('click', function (e) { if (e.target === _modal) closeModal(); });
    }
    function closeModal() {
        if (_modal) _modal.classList.remove('visible');
        if (_onEsc) { document.removeEventListener('keydown', _onEsc); _onEsc = null; }
        // If a dialog registered a cancel handler (e.g. prompt), fire it once on dismiss.
        var c = _pendingCancel; _pendingCancel = null;
        if (typeof c === 'function') c();
    }
    function openModal(kind) {
        _head.className = 'nfa-modal-head ' + (kind || 'info');
        _modal.classList.add('visible');
        _onEsc = function (e) { if (e.key === 'Escape') closeModal(); };
        document.addEventListener('keydown', _onEsc);
    }
    function mkBtn(text, cls, fn) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'nfa-btn ' + cls;
        b.textContent = text;
        b.addEventListener('click', fn);
        return b;
    }

    window.nfaConfirm = function (title, message, onConfirm, opts) {
        opts = opts || {};
        ensureModal();
        _title.textContent = title || 'Confirm';
        _body.innerHTML = '<p>' + (message == null ? '' : message) + '</p>';
        var t = (title || '').toLowerCase(), action = opts.confirmText;
        if (!action) {
            action = t.indexOf('delete') >= 0 ? 'Delete'
                   : t.indexOf('remove') >= 0 ? 'Remove'
                   : t.indexOf('stop') >= 0 ? 'Stop'
                   : t.indexOf('discard') >= 0 ? 'Discard'
                   : t.indexOf('generate') >= 0 ? 'Generate'
                   : 'Confirm';
        }
        var danger = (opts.danger !== false);
        _foot.innerHTML = '';
        _foot.appendChild(mkBtn(opts.cancelText || 'Cancel', 'nfa-btn-cancel', closeModal));
        var ok = mkBtn(action, danger ? 'nfa-btn-danger' : 'nfa-btn-primary', function () {
            closeModal();
            if (typeof onConfirm === 'function') onConfirm();
        });
        _foot.appendChild(ok);
        openModal(danger ? 'danger' : 'info');
        setTimeout(function () { ok.focus(); }, 30);
    };

    window.nfaInfo = function (title, message, opts) {
        opts = opts || {};
        ensureModal();
        _title.textContent = title || 'Notice';
        _body.innerHTML = '<p>' + (message == null ? '' : message) + '</p>';
        _foot.innerHTML = '';
        var ok = mkBtn(opts.okText || 'OK', 'nfa-btn-primary', closeModal);
        _foot.appendChild(ok);
        openModal('info');
        setTimeout(function () { ok.focus(); }, 30);
    };

    window.nfaPrompt = function (title, label, defaultValue, onSubmit, opts) {
        opts = opts || {};
        ensureModal();
        _title.textContent = title || 'Input';
        _body.innerHTML = '';
        if (label) { var l = document.createElement('label'); l.textContent = label; _body.appendChild(l); }
        var input = document.createElement('input');
        input.type = 'text';
        input.className = 'nfa-modal-in';
        input.value = (defaultValue == null) ? '' : defaultValue;
        input.setAttribute('autocomplete', 'off');
        _body.appendChild(input);
        var done = false;
        function submit() {
            if (done) return; done = true;
            var v = input.value.trim();
            _pendingCancel = null;
            closeModal();
            if (v && typeof onSubmit === 'function') onSubmit(v);
            else if (!v && typeof opts.onCancel === 'function') opts.onCancel();
        }
        // Dismiss via X / backdrop / Esc / Cancel button -> treat as cancel.
        _pendingCancel = function () { if (!done) { done = true; if (typeof opts.onCancel === 'function') opts.onCancel(); } };
        _foot.innerHTML = '';
        _foot.appendChild(mkBtn(opts.cancelText || 'Cancel', 'nfa-btn-cancel', closeModal));
        _foot.appendChild(mkBtn(opts.okText || 'OK', 'nfa-btn-primary', submit));
        openModal('info');
        input.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') { e.preventDefault(); submit(); }
        });
        setTimeout(function () { input.focus(); input.select(); }, 30);
    };

    // ------------------------------------------------------------ native alert() -> dark UI
    var _errRe = /(error|fail|nothing was (saved|changed)|invalid|required|must |cannot|unable|maximum|minimum|no data|not found|denied|forbidden|please select|please enter|at least|only|already exists)/;
    var _okRe = /(success|created|updated|deleted|removed|applied|saved|added|assigned|enabled|disabled|complete|done)/;
    function inferType(m) {
        var s = m.toLowerCase();
        if (_errRe.test(s)) return 'error';
        if (_okRe.test(s)) return 'success';
        return 'info';
    }
    window.alert = function (message) {
        var m = (message == null) ? '' : String(message);
        var type = inferType(m);
        if (m.indexOf('\n') >= 0 || (type === 'error' && m.length > 90)) {
            var title = (type === 'error') ? 'Error' : (type === 'success' ? 'Done' : 'Notice');
            nfaInfo(title, m.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br>'));
        } else {
            nfaToast(m, type);
        }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', injectCSS);
    } else {
        injectCSS();
    }
})();
