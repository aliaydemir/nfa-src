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

    function view(lay, facets, scope, rail, lldp) {
        const active = new Set(), keep = new Set(), planes = new Set();
        lay.nodes.forEach((n, i) => {
            if (!scope && !rail) keep.add(i);
            if (!inScope(n, lay, facets, scope) || (rail && facets.railOf.get(n.name) !== rail)) return;
            keep.add(i);
            active.add(n.block);
            if (facets.planeOf.has(n.name)) planes.add(facets.planeOf.get(n.name));
        });
        if (rail) lay.nodes.forEach((n, i) => {
            if (!n.endpoint && active.has(n.block) && !facets.railOf.has(n.name)) keep.add(i);
        });
        // Only direct access links can introduce an endpoint. A shared server
        // must never bring back another fabric or another rail.
        if (scope || rail) lay.edges.forEach(({ a, b }) => {
            const x = lay.nodes[a], y = lay.nodes[b];
            if (x.endpoint && !y.endpoint && keep.has(b)) keep.add(a);
            if (y.endpoint && !x.endpoint && keep.has(a)) keep.add(b);
        });
        const nodes = [], at = new Map(), ids = new Map(), edges = [];
        const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
        lay.nodes.forEach((n, i) => {
            if (!keep.has(i)) return;
            ids.set(i, nodes.length);
            at.set(n.name, nodes.length);
            nodes.push(n);
            [n.x, n.y, n.z].forEach((value, k) => {
                const half = (k === 1 ? n.hgt : Math.max(n.len, n.dep)) / 2;
                min[k] = Math.min(min[k], value - half);
                max[k] = Math.max(max[k], value + half);
            });
        });
        lay.edges.forEach((e) => {
            if (!keep.has(e.a) || !keep.has(e.b)) return;
            edges.push({ ...e, a: ids.get(e.a), b: ids.get(e.b), problem: lldp && e.problem });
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
        return { ...lay, nodes, at, edges, blocks, marks, active, box: nodes.length ? { min, max } : lay.box };
    }

    // Only exclude edges in a virtual copy. A switch may fail management
    // polling and still forward traffic, so reachability never prunes a path.
    function trace(model, lay, i, j, { verified, transit, omit } = {}) {
        const node = omit && omit.node, key = omit && omit.edge;
        const edges = lay.edges.map((e) => {
            const allowed = (v) => (transit !== false || v === i || v === j || !lay.nodes[v].endpoint);
            const connected = e.connected && allowed(e.a) && allowed(e.b) &&
                (!verified || model.edges.get(e.key).cables.some((c) => c.state === 'ok'));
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
    function hops(lay, result) {
        const depth = new Map();
        result.byHop.forEach((group, step) => group.forEach((id) => depth.set(id, step)));
        const rows = Array.from({ length: result.hops }, () => []);
        result.edges.forEach((id) => {
            const e = lay.edges[id];
            const [a, b] = depth.get(e.a) < depth.get(e.b) ? [e.a, e.b] : [e.b, e.a];
            rows[depth.get(a)].push({ id, from: lay.nodes[a].name, to: lay.nodes[b].name });
        });
        return rows;
    }

    function routingURL({ src, dst, srcVrf, dstVrf }) {
        const ip = (s) => typeof s === 'string' && s.split('.').length === 4 && s.split('.').every((v) => /^(?:0|[1-9]\d{0,2})$/.test(v) && Number(v) < 256);
        if (!ip(src) || !ip(dst) || [srcVrf, dstVrf].some((v) => v !== undefined && (typeof v !== 'string' || !/^[a-zA-Z0-9._-]{0,64}$/.test(v)))) return '';
        const query = new URLSearchParams({ src, dst });
        if (srcVrf) query.set('srcVrf', srcVrf);
        if (dstVrf) query.set('dstVrf', dstVrf);
        return '/tracepath.html#' + query.toString();
    }

    return { rails, view, trace, hops, routingURL };
});
