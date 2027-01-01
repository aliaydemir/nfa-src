/* A view keeps the full layout's coordinates but has its own graph. Paths, counts,
 * neighbours and the problem tour all use that same graph. */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(require('./v3-layout.js'));
    else root.TopologyV3Tools = factory(root.TopologyV3Layout);
})(typeof self !== 'undefined' ? self : this, function (V) {
    'use strict';

    const inScope = (n, lay, facets, scope) => !n.endpoint && (!scope ||
        (scope === 'planes' ? facets.planeOf.has(n.name) : 'block:' + lay.blocks[n.block].label === scope));
    const rails = (lay, facets, scope) => {
        const present = new Set(lay.nodes.filter((n) => inScope(n, lay, facets, scope)).map((n) => facets.railOf.get(n.name)));
        return facets.rails.filter((r) => present.has(r));
    };

    // A server says nothing itself: with its switch not read, nobody looked at the cable (v2-scene.js, wiring)
    const unread = (model, nodes, edge) => edge.state === 'missing'
        && [edge.a, edge.b].every((i) => nodes[i].endpoint || model.nodes.get(nodes[i].name).unreachable);

    function view(lay, facets, scope, rail, lldp) {
        const active = new Set(), keep = new Set(), planes = new Set();
        lay.nodes.forEach((n, i) => {
            if (!rail && (!scope || (n.fabric && scope === 'block:' + n.fabric))) keep.add(i);
            if (!inScope(n, lay, facets, scope) || (rail && facets.railOf.get(n.name) !== rail)) return;
            keep.add(i);
            active.add(n.block);
            if (facets.planeOf.has(n.name)) planes.add(facets.planeOf.get(n.name));
        });
        if (rail) {
            // Follow the selected leaves upwards, including missing expected
            // cables. Never descend from a shared core into another rail.
            const upstream = lay.nodes.map(() => []);
            const transit = lay.nodes.map(() => []);
            const add = (i, j) => {
                const from = lay.nodes[i], to = lay.nodes[j];
                if (from.block !== to.block || from.endpoint || to.endpoint || facets.railOf.has(to.name)) return;
                // In a flat inferred layout a leaf and its spine can share a tier.
                if (from.tier > to.tier || facets.railOf.has(from.name)) upstream[i].push(j);
            };
            for (const { a, b, state } of lay.edges) {
                add(a, b); add(b, a);
                const x = lay.nodes[a], y = lay.nodes[b];
                if (state === 'unexpected' || x.block !== y.block || x.endpoint || y.endpoint ||
                    (facets.railOf.has(x.name) && !keep.has(a)) ||
                    (facets.railOf.has(y.name) && !keep.has(b))) continue;
                transit[a].push(b);
                transit[b].push(a);
            }
            // A shorter, unrelated rail can flatten a core and spine into
            // the same drawing tier. Also keep the paths where searches
            // from distinct selected leaves meet. No other rail's leaves
            // or dangling access branches participate in these searches.
            if (keep.size > 1) {
                const queue = [...keep], owner = new Map(queue.map(i => [i, i]));
                const parent = new Map();
                const retain = i => {
                    while (!keep.has(i)) { keep.add(i); i = parent.get(i); }
                };
                for (const i of queue) for (const j of transit[i]) {
                    if (!owner.has(j)) {
                        owner.set(j, owner.get(i));
                        parent.set(j, i);
                        queue.push(j);
                    } else if (owner.get(i) !== owner.get(j)) {
                        retain(i);
                        retain(j);
                    }
                }
            }
            // Set iteration also visits newly added upstream switches once.
            for (const i of keep) for (const j of upstream[i]) keep.add(j);
        }
        // Add directly attached endpoints alongside explicit members. A shared server
        // must never bring back another fabric or another rail.
        if (scope || rail) lay.edges.forEach(({ a, b }) => {
            const x = lay.nodes[a], y = lay.nodes[b];
            if (x.endpoint && !y.endpoint && keep.has(b)) keep.add(a);
            if (y.endpoint && !x.endpoint && keep.has(a)) keep.add(b);
        });
        // A cable that should not be there, or is missing, between two fabrics
        // is a problem of both: neither view may say that all is well. The
        // same goes for a cable of the chosen rail's leaves that ends outside
        // it (but not for one that a shared spine has to another rail). The
        // far end is a guest: drawn where it stands, so the cable has two
        // ends, but not counted, not fitted into the window and no way on.
        const guests = new Set(), across = new Set();
        if ((scope || rail) && lldp) lay.edges.forEach((e) => {
            if (!e.problem || e.access || keep.has(e.a) === keep.has(e.b)) return;
            const [own, other] = keep.has(e.a) ? [e.a, e.b] : [e.b, e.a];
            if (rail && facets.railOf.get(lay.nodes[own].name) !== rail) return;
            across.add(e);
            guests.add(other);
        });
        const nodes = [], at = new Map(), ids = new Map(), edges = [];
        const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
        lay.nodes.forEach((n, i) => {
            if (!keep.has(i) && !guests.has(i)) return;
            ids.set(i, nodes.length);
            at.set(n.name, nodes.length);
            nodes.push(guests.has(i) ? { ...n, guest: true } : n);
            if (guests.has(i)) return;
            [n.x, n.y, n.z].forEach((value, k) => {
                const half = (k === 1 ? n.hgt : Math.max(n.len, n.dep)) / 2;
                min[k] = Math.min(min[k], value - half);
                max[k] = Math.max(max[k], value + half);
            });
        });
        lay.edges.forEach((e) => {
            const inside = keep.has(e.a) && keep.has(e.b);
            if (!inside && !across.has(e)) return;
            edges.push({ ...e, a: ids.get(e.a), b: ids.get(e.b), problem: lldp && e.problem, connected: inside && e.connected });
        });
        const counts = new Map();
        nodes.forEach((n) => {
            if (!n.shared) return;
            const key = JSON.stringify(n.planes);
            counts.set(key, (counts.get(key) || 0) + 1);
        });
        const marks = lay.marks.map((mark) => ({ ...mark, count: counts.get(JSON.stringify(mark.planes)) || 0 }))
            .filter((mark) => mark.count && mark.planes.some((plane) => planes.has(plane)));
        const pods = new Set(nodes.filter((n) => !n.endpoint && n.pod >= 0).map((n) => n.block + ':' + n.pod));
        const blocks = lay.blocks.map((block, i) => ({
            ...block, pods: block.pods.filter((p) => pods.has(i + ':' + p.pod)),
        }));
        return { ...lay, nodes, at, edges, blocks, marks, active, lldp, box: nodes.length ? { min, max } : lay.box };
    }

    // How many problems of the whole map a view leaves out, counted the way the
    // tour counts them. The model has them all, also what the fabric, the rail
    // or the Endpoints switch hides. A device with several bad cables is one
    // problem, and it is left out as soon as one of its cables is.
    function elsewhere(model, lay, lldp, reach) {
        const nodes = Array.from(model.nodes.values(), ({ name, endpoint }) => ({ name, endpoint, y: 0 }));
        const at = new Map(nodes.map((n, i) => [n.name, i]));
        const edges = Array.from(model.edges.values(), ({ key, a, b, state }) => ({ key, a: at.get(a), b: at.get(b), state,
            problem: lldp && V.isProblem(state, nodes[at.get(a)].endpoint || nodes[at.get(b)].endpoint) }));
        const shown = new Set(lay.edges.filter((e) => e.problem).map((e) => e.key));
        const here = new Set(lay.nodes.filter((n) => !n.guest).map((n) => n.name));
        return V.stops(model, { nodes, edges, lldp }, reach).filter((stop) => stop.edges.some((e) => !shown.has(edges[e].key)) ||
            ((stop.unreachable || stop.selfCount) && !here.has(nodes[stop.i].name))).length;
    }

    const usableCable = (c, verified) => !c.unusable && (verified ? c.state === 'ok' : c.state !== 'missing');

    // Only exclude edges in a virtual copy. A switch may fail management
    // polling and still forward traffic, so reachability never prunes a path.
    function trace(model, lay, i, j, { verified, transit, omit } = {}) {
        const node = omit && omit.node, key = omit && omit.edge;
        // V.paths handles host/server relay rules. This toggle affects firewalls only.
        const allowed = (v) => transit !== false || v === i || v === j || model.nodes.get(lay.nodes[v].name).icon !== 'firewall';
        const edges = lay.edges.map((e) => {
            const connected = e.connected && allowed(e.a) && allowed(e.b) &&
                (!verified || model.edges.get(e.key).cables.some((c) => usableCable(c, verified)));
            return { ...e, connected };
        });
        const before = V.paths(model, { nodes: lay.nodes, edges }, i, j);
        if (!omit) return { before, result: before };
        edges.forEach((e) => {
            if (e.key === key || lay.nodes[e.a].name === node || lay.nodes[e.b].name === node) e.connected = false;
        });
        return { before, result: V.paths(model, { nodes: lay.nodes, edges }, i, j) };
    }

    // Orient every hop from source to destination, also for links stored in reverse.
    function directedHops(lay, result) {
        const depth = new Map();
        result.byHop.forEach((group, step) => group.forEach((id) => depth.set(id, step)));
        const rows = Array.from({ length: result.hops }, () => []);
        result.edges.forEach((id) => {
            const e = lay.edges[id];
            const [a, b] = depth.get(e.a) < depth.get(e.b) ? [e.a, e.b] : [e.b, e.a];
            rows[depth.get(a)].push({ id, from: a, to: b });
        });
        return rows;
    }

    function hops(lay, result) {
        return directedHops(lay, result).map((row) => row.map(({ id, from, to }) =>
            ({ id, from: lay.nodes[from].name, to: lay.nodes[to].name })));
    }

    // Keep only the directed shortest-path graph. A shared segment is drawn
    // once in All Paths, even if it carries thousands of possible routes.
    function flowPlan(lay, facets, result) {
        if (!result) return null;
        const rows = directedHops(lay, result), order = new Map(), outgoing = new Map(), planes = new Map();
        result.byHop.forEach((group) => group.forEach((id, rank) => order.set(id, rank)));
        const plane = (i) => facets.planeOf.get(lay.nodes[i].name);
        for (const row of rows) {
            // byHop is naturally sorted, independent of cable input order.
            row.sort((a, b) => order.get(a.from) - order.get(b.from) || order.get(a.to) - order.get(b.to));
            for (const step of row) {
                const a = plane(step.from), b = plane(step.to);
                step.plane = a && b && a !== b ? null : a || b || null;
                if (!outgoing.has(step.from)) outgoing.set(step.from, []);
                outgoing.get(step.from).push(step);
            }
        }
        for (const step of rows[0]) {
            if (!planes.has(step.plane)) planes.set(step.plane, []);
            planes.get(step.plane).push(step);
        }
        // Count routes from each device to the destination, working backwards.
        // Only ranks reachable by an integer animation cycle are needed.
        const counts = new Map([[result.byHop[result.hops][0], 1]]);
        for (let k = rows.length - 1; k >= 0; k--) {
            for (const { from, to } of rows[k]) {
                counts.set(from, Math.min(Number.MAX_SAFE_INTEGER, (counts.get(from) || 0) + counts.get(to)));
            }
        }
        return { rows, outgoing, counts, planes, hops: result.hops };
    }

    // Select a whole route by rank so a packet leaving a branch always
    // continues from the device it actually reached on the previous hop.
    function flowSteps(plan, mode, cycle = 0) {
        if (!plan) return [];
        if (mode === 'all') return plan.rows;
        const { rows, outgoing, counts, planes } = plan;
        const groups = mode === 'sequential' ? [rows[0]] : planes.values();
        const active = rows.map(() => []), seen = new Set();
        for (let choices of groups) {
            let rank = cycle % choices.reduce((n, step) => n + counts.get(step.to), 0);
            for (const row of active) {
                for (const step of choices) {
                    const count = counts.get(step.to);
                    if (rank < count) {
                        if (!seen.has(step.id)) row.push(step);
                        seen.add(step.id);
                        choices = outgoing.get(step.to);
                        break;
                    }
                    rank -= count;
                }
            }
        }
        return active;
    }

    function routingURL({ src, dst, srcVrf, dstVrf }) {
        const ip = (s) => typeof s === 'string' && s.split('.').length === 4 && s.split('.').every((v) => /^(?:0|[1-9]\d{0,2})$/.test(v) && Number(v) < 256);
        if (!ip(src) || !ip(dst) || [srcVrf, dstVrf].some((v) => v !== undefined && (typeof v !== 'string' || !/^[a-zA-Z0-9._-]{0,64}$/.test(v)))) return '';
        const query = new URLSearchParams({ src, dst });
        if (srcVrf) query.set('srcVrf', srcVrf);
        if (dstVrf) query.set('dstVrf', dstVrf);
        return '/tracepath.html#' + query.toString();
    }

    return { rails, unread, view, elsewhere, usableCable, trace, hops, flowPlan, flowSteps, routingURL };
});
