/* Topology 3D's optional traffic overlay. No work until the signed-in page
 * requests it. Measurements are independent of LLDP and reachability status. */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.TopologyV3Traffic = factory();
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    // Same counters and five-minute window as telemetry.html, received bytes
    // under both of their names (Cumulus 5.15 and 5.16 have the second only). Give each
    // direction a distinct label so PromQL's "or" retains both after rate()
    // drops the metric name. Return only the busier direction in bits/s.
    // A rate over five minutes can survive a stopped scrape. Filter on the
    // underlying counter's timestamp, before aggregation gives it a new one.
    // NFA scrapes the OTel collector every 30 s.
    const maxAge = 120;
    const direction = (metric, label) => `label_replace(
        rate(${metric}[5m]) and (time() - timestamp(${metric}) <= ${maxAge}),
        "direction", "${label}", "interface", ".+")`;
    const query = `max by (net_host_name, interface) (
        ${direction('cumulus_nvswitch_interface_if_in_octets', 'rx')}
        or
        ${direction('cumulus_nvswitch_interface_ether_stats_octets', 'rx')}
        or
        ${direction('cumulus_nvswitch_interface_if_out_octets', 'tx')}
    ) * 8`;
    const key = (node, port) => node.toLowerCase() + '\u0000' + port;
    const units = { m: 1e6, g: 1e9, t: 1e12 };

    // An edge can represent many cables. Use the highest measured percentage
    // on any member, without summing a frame counted at both ends.
    const measurements = (model, rows, serverTime) => {
        const rates = new Map(), result = new Map();
        for (const row of rows) {
            const { net_host_name: node, interface: port } = row?.metric || {};
            if (!Array.isArray(row?.value)) continue;
            const [stamp, value] = row.value;
            if (!Number.isFinite(stamp) || stamp <= 0) continue;
            if (Number.isFinite(serverTime) && Math.abs(serverTime - stamp) > maxAge) continue;
            if (typeof node !== 'string' || !node || typeof port !== 'string' || !port) continue;
            if (typeof value !== 'number' && !(typeof value === 'string' && value.trim())) continue;
            const bps = Number(value);
            if (!Number.isFinite(bps) || bps < 0) continue;
            const id = key(node, port);
            rates.set(id, Math.max(rates.get(id) || 0, bps));
        }
        // Older captures can assign the very same measured port to two
        // different peers. A counter alone cannot identify the right peer.
        const owners = new Map();
        const measuredCable = (c) => !c.unusable && c.state !== 'missing' && c.state !== 'nolldp';
        for (const edge of model.edges.values()) {
            for (const cable of edge.cables) {
                if (!measuredCable(cable)) continue;
                for (const node of [edge.a, edge.b]) {
                    const id = key(node, cable.ends[node]?.port);
                    if (!rates.has(id)) continue;
                    if (owners.has(id) && owners.get(id) !== edge.key) rates.delete(id);
                    else owners.set(id, edge.key);
                }
            }
        }
        for (const edge of model.edges.values()) {
            for (const cable of edge.cables) {
                // A missing expected cable may share a port with the actual,
                // unexpected cable. Don't attribute traffic to an unverified peer.
                if (!measuredCable(cable)) continue;
                for (const node of [edge.a, edge.b]) {
                    const end = cable.ends[node];
                    if (!end?.port || String(end.status).trim().toUpperCase() === 'DOWN') continue;
                    const bps = rates.get(key(node, end.port));
                    if (bps === undefined) continue;
                    const speed = /^(\d+(?:\.\d+)?)\s*([mgt])bps$/i.exec(String(end.speed).trim());
                    if (!speed) continue;
                    const speedBps = Number(speed[1]) * units[speed[2].toLowerCase()];
                    if (!Number.isFinite(speedBps) || !speedBps) continue;
                    const pct = 100 * bps / speedBps;
                    if (Number.isFinite(pct) && pct > (result.get(edge.key)?.pct ?? -1)) {
                        result.set(edge.key, { pct, bps, speedBps, node, port: end.port });
                    }
                }
            }
        }
        return result;
    };

    // No measurements, and why: an expired session or a stopped Prometheus
    // must not read as "nothing was measured here".
    const unread = (failed) => Object.assign(new Map(), { failed });

    // The local read-only Prometheus proxy accepts queries as JSON POSTs.
    // Absent data is distinct from a measured zero. Never poll on our own.
    // The result's `failed` says why the question got no answer, if it got none.
    async function load(model, signal) {
        if (!model?.edges?.size || signal?.aborted) return new Map();
        try {
            const response = await fetch('/fabric-api.sh?action=prometheus-query', {
                method: 'POST', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
                cache: 'no-store', signal, headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ query }),
            });
            if (response.status === 401) return unread('signed out');
            if (!response.ok) return unread('HTTP ' + response.status);
            const payload = await response.json();
            const rows = payload?.data?.result;
            if (signal?.aborted) return new Map();
            if (payload?.success !== true || !Array.isArray(rows)) return unread(String(payload?.error || 'unexpected answer').slice(0, 120));
            // Compare the query evaluation time with the proxy clock, not a
            // laptop's local clock. The query checks sample age independently.
            const serverTime = Date.parse(response.headers?.get('Date')) / 1000;
            return measurements(model, rows, serverTime);
        } catch {
            // The caller cancelled it, or knows better than "no answer" how long it waited.
            return signal?.aborted ? new Map() : unread('no answer');
        }
    }

    return { load, measurements };
});
