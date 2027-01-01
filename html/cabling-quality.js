/* Optional port quality layer for the Wiring matrix. Join only to a scoped
 * row's measured local port. A planned peer is not evidence for that port.
 * Severity comes from the analyzers, including their site-specific thresholds.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.NFACablingQuality = factory();
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    // On the clock of the viewer, like the time of the LLDP report above it.
    const clock = new Intl.DateTimeFormat('en-GB', {
        day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    });
    function portKey(device, port) {
        if (typeof device !== 'string' || typeof port !== 'string') return null;
        device = device.trim().toLowerCase().replace(/\.$/, '');
        port = port.trim();
        if (!device || !port || device.includes('\0') || port.includes('\0')) return null;
        return device + '\0' + port;
    }

    function unavailable(note) {
        return { note, time: '', lookup: () => ({
            state: 'unknown', ber: 'Unavailable', flap: 'Unavailable', details: []
        }) };
    }

    function index(domain, doc, manifest, now) {
        const label = domain === 'ber' ? 'BER' : 'Flap';
        const rows = new Map();
        const missing = reason => ({ rows, note: label + ' ' + reason });
        if (manifest.skipped?.includes(domain)) return missing('skipped');
        if (!doc || doc.domain !== domain || doc.schema_version !== 1 ||
            !Array.isArray(doc.rows) || doc.rows.length !== doc.row_count ||
            !['complete', 'current', 'partial'].includes(doc.collection_status)) return missing('unavailable');
        // Scoped analyses can update an export after a full run. An older
        // file, however, cannot be a measurement from this pipeline.
        if (!Number.isFinite(doc.generated_at) || doc.generated_at < manifest.pipeline_started_at ||
            doc.generated_at > now + 120) return missing('outside this collection');
        for (const row of doc.rows) {
            const key = portKey(row?.device, row?.interface);
            if (key) rows.set(key, rows.has(key) ? null : row);
        }
        const partial = doc.collection_status === 'partial';
        // The flap analyzer retains the previous counter on a failed read.
        const caveat = domain === 'flap' ? 'Flap coverage is partial and may include earlier readings'
                                         : 'BER coverage is partial';
        return {
            rows, partial, note: partial ? caveat : '',
            time: label + ' ' + clock.format(doc.generated_at * 1000)
        };
    }

    function grade(domain, row) {
        if (row === undefined) return 'No sample';
        if (!row) return 'Ambiguous';
        const status = String(row.status).toLowerCase();
        if (status === 'warning') return 'Warning';
        if (status === 'critical') return 'Critical';
        if (domain === 'flap') return status === 'ok' ? 'OK' : 'Unknown';
        if (row.sample_status === 'idle') return 'Idle';
        if (row.sample_status === 'insufficient_traffic') return 'Insufficient traffic';
        if (row.sample_status === 'baseline') return 'Baseline';
        if (row.sample_status === 'counter_reset') return 'Counter reset';
        if (row.sample_status !== 'analyzed') return 'Incomplete';
        return status === 'excellent' || status === 'good' ? 'OK' : 'Unknown';
    }

    function measurements(ber, flap) {
        const details = [];
        const rate = n => Number.isFinite(n) && n >= 0 ? n.toExponential(2) : '—';
        const count = n => Number.isSafeInteger(n) && n >= 0 ? String(n) : '—';
        // Idle PHY values may belong to the last time the port carried traffic.
        if (ber && ber.sample_status !== 'idle') {
            details.push(['Pre-FEC BER', rate(ber.raw_ber)], ['Post-FEC BER', rate(ber.effective_ber)],
                ['Symbol error Δ', count(ber.symbol_error_delta)]);
            if (typeof ber.severity_reasons === 'string' && ber.severity_reasons)
                details.push(['BER evidence', ber.severity_reasons]);
        }
        if (flap) details.push(['Flaps · 1h / 24h', count(flap.flaps_1h) + ' / ' + count(flap.flaps_24h)]);
        return details;
    }

    function build(manifest, ber, flap, now) {
        const completed = Date.parse(manifest?.completed_at) / 1000;
        if (manifest?.status !== 'current' || manifest.pipeline_complete !== true ||
            !Number.isFinite(completed) || !Number.isFinite(manifest.pipeline_started_at) ||
            manifest.pipeline_started_at <= 0 || manifest.pipeline_started_at > completed ||
            !Number.isFinite(manifest.max_age_seconds) || manifest.max_age_seconds < 0 ||
            !Array.isArray(manifest.skipped)) return unavailable('No completed monitor run');
        if (completed > now + 120 || now - completed > manifest.max_age_seconds)
            return unavailable('Monitor data is stale');
        const b = index('ber', ber, manifest, now);
        const f = index('flap', flap, manifest, now);
        const stamps = [b.time, f.time].filter(Boolean);
        return {
            note: [b.note, f.note].filter(Boolean).join(' · '),
            time: stamps.join(' · '),
            lookup(device, port) {
                const key = portKey(device, port);
                const br = b.rows.get(key), fr = f.rows.get(key);
                const ber = grade('ber', br), flap = grade('flap', fr);
                // Keep confirmed faults even with incomplete coverage. A
                // missing measurement must never imply healthy. BER has no row
                // of a switch that this run has not read; when the flaps alone
                // are incomplete nobody knows which of their rows are old.
                let state = 'unknown';
                if (ber === 'Critical' || flap === 'Critical') state = 'critical';
                else if (ber === 'Warning' || flap === 'Warning') state = 'warning';
                else if (ber === 'OK' && flap === 'OK' && (b.partial || !f.partial)) state = 'ok';
                return { state, ber, flap, details: measurements(br, fr) };
            }
        };
    }

    async function load() {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 15000);
        const get = path => fetch(path, { cache: 'no-store', signal: controller.signal });
        async function report(domain) {
            try {
                const response = await get('/' + domain + '/export_json');
                if (response.ok) return await response.json();
            } catch (_) { /* Each report can be absent independently. */ }
            return null;
        }
        try {
            const [ber, flap] = await Promise.all([report('ber'), report('flap')]);
            const [current, marker] = await Promise.all([
                get('/monitor-results/.nfa-current.json'), get('/monitor-results/.nfa-stale')
            ]);
            if (marker.ok) return unavailable('Monitor data is stale or being collected');
            if (current.ok && marker.status === 404) {
                const serverTime = Date.parse(current.headers.get('Date'));
                const now = Number.isFinite(serverTime) ? serverTime : Date.now();
                return build(await current.json(), ber, flap, now / 1000);
            }
        } catch (_) { /* A missing session or report leaves the wiring layer usable. */ }
        finally { clearTimeout(timer); }
        return unavailable('Cannot verify monitor freshness');
    }

    return { load };
});
