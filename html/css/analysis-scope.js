/* Shared by the outer shell, report frames and Provision. This tab's selection
 * affects reporting only. The tracking API remains the switch inventory. */
(function () {
    'use strict';

    if (typeof window !== 'undefined' && window.NFAAnalysisScope) return;

    const KEY = 'nfa_analysis_scope';
    const LEGACY = 'nfa_tracking_view';
    const stateLabels = {commissioning: 'Commissioning', handed_over: 'Handed Over'};
    const order = ['EW', 'NS', 'OOB', 'Border'];
    const natural = new Intl.Collator('en', {numeric: true, sensitivity: 'base'}).compare;
    const text = value => typeof value === 'string' ? value.trim() : '';

    // A saved plane may have disappeared from inventory. Keep it selected
    // until the user changes it, even if that means zero matching switches.
    function normalize(scope) {
        // A part of the switch name: a pod or a row is often to be seen in it only.
        const name = text(scope?.name).slice(0, 100);
        return {
            fabric: text(scope?.fabric) || 'all',
            plane: text(scope?.plane) || 'all',
            state: ['commissioning', 'handed_over'].includes(scope?.state) ? scope.state : 'all',
            ...(name && {name})
        };
    }

    function read() {
        let state, saved;
        try {
            state = sessionStorage.getItem(LEGACY);
            saved = JSON.parse(sessionStorage.getItem(KEY));
        } catch (_) { /* Older tabs may have only the handover state. */ }
        return normalize({...saved, state: saved?.state ?? state});
    }

    function save(scope) {
        const value = normalize(scope);
        const previous = sessionStorage.getItem(KEY);
        sessionStorage.setItem(KEY, JSON.stringify(value));
        try {
            sessionStorage.setItem(LEGACY, value.state);
        } catch (error) {
            if (previous === null) sessionStorage.removeItem(KEY);
            else sessionStorage.setItem(KEY, previous);
            throw error;
        }
        return value;
    }

    function active(scope) {
        const {fabric, plane, state, name} = normalize(scope);
        return fabric !== 'all' || plane !== 'all' || state !== 'all' || !!name;
    }

    // The display names that the tables show for switches, read once for a part of a name
    let labels = new Map(), reading;
    function loadLabels() {
        reading ??= Promise.resolve().then(() => fetch('/display-aliases.json', {cache: 'no-store'}))
            .then(response => (response.ok ? response.json() : {}))
            .then(names => { labels = new Map(Object.entries(names?.devices || {}).map(([host, name]) => [hostKey(host), text(name).toLowerCase()])); })
            .catch(() => {});       // they are only shown
        return reading;
    }

    function matches(device, scope) {
        const {fabric, plane, state, name} = normalize(scope), key = hostKey(device.hostname);
        return (fabric === 'all' || device.fabric === fabric)
            && (plane === 'all' || device.plane === plane)
            && (state === 'all' || device.state === state)
            && (!name || [key, labels.get(key) || ''].some(known => known.includes(name.toLowerCase())));
    }

    function fabrics(devices) {
        const rank = name => name === 'Unclassified' ? order.length + 1
            : order.includes(name) ? order.indexOf(name) : order.length;
        return [...new Set(devices.map(d => d.fabric).filter(f => f && f !== 'all'))]
            .sort((a, b) => rank(a) - rank(b) || natural(a, b));
    }

    function planes(devices, fabric = 'all') {
        return [...new Set(devices.filter(d => fabric === 'all' || d.fabric === fabric)
            .map(d => d.plane).filter(p => p && p !== 'all'))].sort(natural);
    }

    function fabricLabel(fabric) {
        return fabric === 'EW' ? 'Compute (EW)' : fabric === 'all' ? 'All' : fabric;
    }

    function label(scope) {
        const {fabric, plane, state, name} = normalize(scope);
        const group = plane !== 'all' ? plane : fabric !== 'all' ? fabric : '';
        return [group, name && `“${name}”`, stateLabels[state]].filter(Boolean).join(' · ') || 'All Switches';
    }

    // Inventory roles and topology_config groups use several spellings.
    // Only an explicit plane identifies one. A leaf, pod or rail number cannot.
    const compute = /^(?:ew|east[-_ ]?west|compute|back[-_ ]?end|be|bk)(?:[-_ ]+|$)/i;
    function classify(value) {
        const numberedEW = value.match(/^ew(\d+)(?:[-_ ]|$)/i);
        if (numberedEW) return {fabric: 'EW', plane: 'EW-P' + numberedEW[1]};
        const prefix = value.match(compute);
        if (prefix) {
            const id = value.slice(prefix[0].length).match(/^(?:p|plane)[-_ ]*(\d+)(?:[-_ ]|$)/i);
            return {fabric: 'EW', plane: id ? 'EW-P' + id[1] : ''};
        }
        if (/^(?:ns|north[-_ ]?south|front[-_ ]?end|fe|converged)(?:[-_ ]|$)/i.test(value)) return {fabric: 'NS'};
        if (/^(?:oobm?|mgmt|management)(?:[-_ ]|$)/i.test(value)) return {fabric: 'OOB'};
        if (/^(?:border|brdr)(?:[-_ ]|$)/i.test(value)) return {fabric: 'Border'};
        return {};
    }

    function classifyHost(value) {
        const name = text(value).split('.')[0];
        const explicit = classify(name);
        if (explicit.fabric) return explicit;
        // Match site-prefixed plane names, never infer a plane from a bare pod.
        const match = name.match(/[-_]((?:ew|compute|east[-_]?west|back[-_]?end|be|bk)[-_](?:p|plane)[-_]?\d+|ew\d+)(?:[-_]|$)/i);
        return match ? classify(match[1]) : {};
    }

    function topologyGroup(group) {
        const [block, pod = ''] = group.split('/').map(text);
        // A standalone P1 can be a pod. It is a plane in EW/P1, where
        // the fabric is explicit. Never promote rail labels to fabrics.
        if (/^(?:p|pod|r|rail)[-_. ]*\d+$/i.test(block)) return {};
        const numeric = block.match(/^(?:ew|east[-_ ]?west|compute|back[-_ ]?end|be|bk)[-_ ]+(\d+)$/i);
        if (numeric) return {fabric: 'EW', plane: 'EW-P' + numeric[1]};
        const known = classify(block);
        if (known.plane || (known.fabric && known.fabric !== 'EW')) return known;
        // Generated groups include "be/be-p1". User-defined groups also
        // support "EW/P1", "Compute/Plane B" and "EW-P1/Rail 7".
        const part = known.fabric ? pod.replace(compute, '') : block;
        if (known.fabric === 'EW' && /^\d+$/.test(pod)) return {fabric: 'EW', plane: 'EW-P' + pod};
        const id = part.match(/^(?:p[-_ ]*(\d+)|plane[-_ ]*([a-z\d]+))$/i);
        if (id) return {fabric: 'EW', plane: 'EW-P' + (id[1] || id[2]).toUpperCase()};
        // An explicit EW pod takes precedence over a plane in the name.
        // Rail labels leave the plane unspecified, as in the v3 layout.
        if (known.fabric === 'EW' && pod && !/^(?:rail|r)[-_. ]*\d+$/i.test(pod)) {
            return {fabric: 'EW', plane: ''};
        }
        return {fabric: known.fabric || (block !== 'all' ? block : '')};
    }

    const hostKey = name => text(name).toLowerCase().replace(/\.$/, '');
    async function topologyGroups(signal) {
        const groups = new Map();
        try {
            const response = await fetch('/topology/topology.js', {cache: 'no-store', signal});
            if (!response.ok) throw new Error('Topology unavailable');
            // generate_topology.py wraps a JSON object in a single assignment.
            const source = await response.text();
            const data = JSON.parse(source.replace(/^\s*var\s+topologyData\s*=\s*/, '').replace(/;\s*$/, ''));
            if (!Array.isArray(data?.nodes)) throw new Error("Invalid topology");
            for (const node of data.nodes) {
                if (node?.managed !== false && text(node?.group)) {
                    groups.set(hostKey(node.name), topologyGroup(node.group));
                }
            }
        } catch (error) {
            if (signal?.aborted || error.name === 'AbortError') throw error;
            return null;
        }
        return groups;
    }

    // Hostname clues keep the choices visible when topology is offline, but
    // preview and reports must agree on which counts can actually be verified.
    const unverified = new WeakMap();
    function canVerify(devices, scope) {
        const filter = normalize(scope);
        return !devices.some(d => unverified.has(d) &&
            (filter.state === 'all' || d.state === filter.state) &&
            ((unverified.get(d) === 'fabric' && filter.fabric !== 'all') ||
             (filter.plane !== 'all' && ['all', 'EW'].includes(filter.fabric))));
    }

    async function enrich(devices, signal, scope) {
        const rows = devices.map(device => ({
            ...device, fabric: '', plane: '', ...classify(text(device.role))
        }));
        const unresolved = rows.filter(d => !d.fabric || (d.fabric === 'EW' && !d.plane));
        if (!unresolved.length) return rows;
        const groups = await topologyGroups(signal);
        if (!groups) {
            for (const d of unresolved) unverified.set(d, d.fabric ? 'plane' : 'fabric');
            if (!canVerify(rows, scope)) {
                throw new Error('Analysis Scope could not be verified. Topology unavailable. Refresh to retry.');
            }
        }
        for (const device of unresolved) {
            const key = hostKey(device.hostname);
            const group = groups?.get(key);
            const name = classifyHost(key);
            device.fabric ||= group?.fabric || name.fabric || 'Unclassified';
            if (device.fabric === 'EW') device.plane = group?.plane ?? name.plane ?? '';
        }
        return rows;
    }

    async function load(signal, scope) {
        if (normalize(scope).name) await loadLabels();
        const response = await fetch('/tracking-api.sh?action=status', {
            cache: 'no-store', headers: {Accept: 'application/json'}, signal
        });
        const data = await response.json();
        if (!response.ok || data?.success !== true || !Array.isArray(data.devices)
                || data.devices.some(d => !text(d?.hostname))) {
            throw new Error(data?.error || 'Analysis Scope could not be verified. Refresh to retry.');
        }
        return enrich(data.devices, signal, scope);
    }

    async function selection(signal) {
        const scope = read();
        if (!active(scope)) return {scope, names: null};
        const devices = await load(signal, scope);
        const names = new Set(devices.filter(d => matches(d, scope)).map(d => hostKey(d.hostname)));
        return {scope, names};
    }

    const api = {
        classifyHost, topologyGroup, hostKey, canVerify,
        read, save, normalize, active, matches, fabrics, planes, fabricLabel, label, load, loadLabels, enrich, selection
    };
    if (typeof module === 'object' && module.exports) module.exports = api;
    if (typeof window !== 'undefined') window.NFAAnalysisScope = api;
}());
