/* Per-tab filter editor. Only Apply writes to sessionStorage. */
function addTrackingViewControl() {
    'use strict';
    const api = window.NFAAnalysisScope;
    const get = id => document.getElementById(id);
    const trigger = get('tracking-view-button');
    const dialog = get('tracking-view-modal');
    const manage = get('scope-manage');
    if (!api || !trigger.hidden) return;
    const states = {all: 'All statuses', commissioning: 'Commissioning', handed_over: 'Handed Over'};
    let devices = null;
    let draft;
    let pending;
    let editorWarning = false;
    const count = scope => devices && api.canVerify(devices, scope)
        ? devices.filter(d => api.matches(d, scope)).length : null;

    function updateTrigger() {
        const scope = api.read();
        const label = api.label(scope);
        const matches = count(scope);
        const total = matches === null ? '' : matches + '/' + devices.length;
        get('tracking-view-current').textContent = label;
        get('tracking-view-total').textContent = total;
        trigger.classList.toggle('is-filtered', api.active(scope));
        trigger.title = ['Analysis Scope', label, total].filter(Boolean).join(' · ');
        trigger.setAttribute('aria-label', trigger.title);
    }

    function choices(field, values, label, trial) {
        const list = get('scope-' + field);
        list.replaceChildren();
        // Keep a previously selected plane visible even after it disappears
        // from inventory. The empty selection can be explicitly cleared.
        for (const value of new Set(['all', ...values, draft[field]])) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label(value);
            button.setAttribute('aria-pressed', String(draft[field] === value));
            if (devices) {
                const badge = document.createElement('b');
                badge.textContent = count(trial(value)) ?? '—';
                button.append(badge);
            }
            button.addEventListener('click', () => {
                if (field === 'fabric' && value !== draft.fabric) draft.plane = 'all';
                draft[field] = value;
                render();
                list.querySelector('[aria-pressed=true]').focus({preventScroll: true});
            });
            list.append(button);
        }
    }

    function render() {
        const rows = devices || [];
        const planes = api.planes(rows, draft.fabric);
        const {name} = draft;
        choices('fabric', api.fabrics(rows), api.fabricLabel, fabric => ({fabric, name}));
        get('scope-planes').hidden = !(draft.fabric === 'EW' && planes.length) && draft.plane === 'all';
        choices('plane', planes, p => p === 'all' ? 'All planes' : p, plane => ({fabric: draft.fabric, plane, name}));
        choices('state', Object.keys(states), state => states[state], state => ({...draft, state}));
        if (NFAAuth.isAdmin()) {
            manage.href = 'provision.html?tab=handover&' + new URLSearchParams(draft);
            manage.hidden = false;
        } else {
            manage.hidden = true;
            manage.removeAttribute('href');
        }
        const total = count(draft);
        get('scope-count').textContent = total === null ? '' : total + ' / ' + devices.length;
        get('scope-unit').hidden = total === null;
        get('scope-explain').textContent = editorWarning
            ? 'Close the report editor before changing scope or opening Handover.'
            : devices && total === null
            ? 'Topology unavailable. Reopen to retry or change the filters.'
            : devices
            ? (total ? api.label(draft) : 'No matching switches. Change a filter to see results.')
            : (pending ? 'Loading switches…' : 'Switch counts unavailable. Reopen to retry or reset the filters.');
        // Never trap a user in a saved scope if inventory is unavailable.
        get('scope-apply').disabled = total === null && api.active(draft);
    }

    async function refresh() {
        if (pending) return;
        const controller = new AbortController();
        pending = controller;
        const timer = setTimeout(() => controller.abort(), 15000);
        try {
            [devices] = await Promise.all([api.load(controller.signal), api.loadLabels()]);
        } catch (_) {
            devices = null;
        } finally {
            clearTimeout(timer);
            pending = null;
        }
        updateTrigger();
        if (dialog.open) {
            const field = document.activeElement.closest('.scope-choices');
            render();
            field?.querySelector('[aria-pressed=true]')?.focus({preventScroll: true});
        }
    }

    // A cancelled beforeunload would leave a hidden report and a saved
    // scope that disagrees with it. Other editors have no unload prompt.
    function reportEditorOpen() {
        const frame = get('content-iframe');
        const doc = frame.contentDocument;
        if (!doc) return false;
        const editors = ['portAliasModal', 'topologyEditorModal', 'devicesEditorModal', 'sshSetupModal'];
        editorWarning = !!frame.contentWindow.NFABMC?.hasUnsavedChanges?.()
            || !!doc.querySelector?.('.bmc-editor:not([hidden])')
            || editors.some(id => doc.getElementById(id)?.style.display === 'flex');
        if (editorWarning) render();
        return editorWarning;
    }

    trigger.hidden = false;
    trigger.addEventListener('click', () => {
        editorWarning = false;
        draft = api.read();
        get('scope-name').value = draft.name || '';
        refresh();
        render();
        dialog.showModal();
        get('tracking-modal-title').focus();
    });
    dialog.addEventListener('click', event => {
        if (event.target !== dialog) return;
        const rect = dialog.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    });
    get('scope-close').onclick = get('scope-cancel').onclick = () => dialog.close();
    get('scope-reset').onclick = () => {
        draft = api.normalize({});
        get('scope-name').value = '';
        render();
    };
    // What is typed stays as it is typed: only the counts are drawn again.
    get('scope-name').oninput = event => {
        draft = api.normalize({...draft, name: event.target.value});
        render();
    };
    get('scope-name').onkeydown = event => {
        if (event.key !== 'Enter') return;
        // The button that opened the dialog has the focus again when it closes: the same
        // key would press it.
        event.preventDefault();
        get('scope-apply').click();
    };
    get('scope-apply').onclick = () => {
        if (get('scope-apply').disabled || reportEditorOpen()) return;
        try {
            applyTrackingView(draft);
        } catch (_) {
            get('scope-explain').textContent = 'Could not save this scope. Allow session storage in this browser tab and retry.';
            return;
        }
        updateTrigger();
        dialog.close();
        if (get('sidebar').classList.contains('mobile-open')) toggleMobileSidebar();
    };
    manage.addEventListener('click', event => {
        event.preventDefault();
        if (!NFAAuth.isAdmin() || reportEditorOpen()) return;
        dialog.close();
        openScopeHandover({...draft}, manage.href);
    });
    updateTrigger();
    refresh();
    window.addEventListener('nfa-handover-changed', refresh);
}
