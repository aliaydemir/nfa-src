/* Topology 3D: where each device stands in space. Pure functions, no DOM, no
 * WebGL and no network, so the page (v3.html) and the tests run the same code.
 *
 * The model and the structure (fabrics, pods, layers) are Topology v2's
 * (v2-layout.js); only the placing is new. A fabric is a dome of rings: one
 * ring per layer, the lowest layer number on top, every pod in its own sector
 * of the rings, and endpoints in a rack under the switch they are cabled to.
 * Nothing is left out: every device and every link of the model is placed.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(require('./v2-layout.js'));
    else root.TopologyV3Layout = factory(root.TopologyV2Layout);
})(typeof self !== 'undefined' ? self : this, function (L) {
    'use strict';

    const TAU = Math.PI * 2;
    const GEO = {
        // A switch: along its ring, upward, and toward the outside.
        len: 1, hgt: 0.22, dep: 0.5,
        // Room for one switch on a ring, and between two rows of one layer.
        pitch: 1.3, rowPitch: 1.5, step: 0.5,
        // A ring wider than `soft` is wrapped into rows, at most `rows` of them.
        soft: 16, rows: 4,
        // The top ring's radius as a share of the bottom one, and how high a
        // dome is for its radius.
        top: 0.36, rise: 0.55, minR: 2.4, tierH: 1.5, maxH: 26,
        // The share of a ring left empty between pods, and how far the few
        // switches of a short row may stand apart (in pitches).
        gap: 0.12, spread: 2.4,
        // An endpoint, and the rack it hangs in.
        host: { hgt: 0.1, dep: 0.3, gapX: 0.04, drop: 0.55, dy: 0.2 },
        blockGap: 3, blockAngle: 0.35,
    };

    const push = (map, key, item) => { if (map.has(key)) map.get(key).push(item); else map.set(key, [item]); };

    // A point of the curve a link is drawn as: from p0 to p1, pulled toward c.
    const bezier = (p0, c, p1, u) => {
        const v = 1 - u, a = v * v, b = 2 * v * u, d = u * u;
        return [a * p0[0] + b * c[0] + d * p1[0], a * p0[1] + b * c[1] + d * p1[1], a * p0[2] + b * c[2] + d * p1[2]];
    };

    // The switches of one fabric, around its own middle.
    const placeBlock = (block, isEnd) => {
        const switches = block.nodes.filter((name) => !isEnd(name));
        const levels = Array.from(new Set(switches.map((name) => block.tiers.get(name)))).sort((x, y) => x - y);
        const K = levels.length, levelOf = new Map(levels.map((value, k) => [value, k]));
        const shape = (k) => (K > 1 ? GEO.top + (1 - GEO.top) * k / (K - 1) : 1);
        const at = (name) => levelOf.get(block.tiers.get(name));

        // Sectors: the pods, then the switches that share the pods' layers
        // without being in one. Layers above every pod go all the way round.
        const pods = block.pods.map((pod) => ({ label: pod.label, rows: levels.map(() => []) }));
        const shared = { label: '', rows: levels.map(() => []) }, crown = levels.map(() => []);
        let firstPod = K;
        switches.forEach((name) => { if (block.podOf.has(name)) firstPod = Math.min(firstPod, at(name)); });
        switches.forEach((name) => {
            if (block.podOf.has(name)) pods[block.podOf.get(name)].rows[at(name)].push(name);
            else if (at(name) < firstPod) crown[at(name)].push(name);
            else shared.rows[at(name)].push(name);
        });
        const sectors = pods.filter((pod) => pod.rows.some((list) => list.length));
        if (shared.rows.some((list) => list.length)) sectors.push(shared);
        const gap = sectors.length > 1 ? GEO.gap : 0;

        // The bottom ring's radius: every layer has to fit on its own ring.
        // The layer that asks for the most is wrapped into one more row until
        // the dome is no wider than `soft`.
        const rows = levels.map(() => 1);
        const radius = () => {
            let r = 0, bind = -1;
            crown.forEach((list, k) => {
                const need = GEO.pitch * Math.ceil(list.length / rows[k]) / (TAU * shape(k));
                if (need > r) { r = need; bind = k; }
            });
            const asked = levels.map(() => 0);
            let sum = 0;
            sectors.forEach((sector) => {
                let width = 0, by = 0;
                sector.rows.forEach((list, k) => {
                    const need = Math.ceil(list.length / rows[k]) / shape(k);
                    if (need > width) { width = need; by = k; }
                });
                sector.width = width;
                sum += width;
                asked[by] += width;
            });
            const need = GEO.pitch * sum / (TAU * (1 - gap));
            if (need > r) { r = need; bind = asked.indexOf(Math.max(...asked)); }
            return { r, bind, sum };
        };
        let fit = radius();
        for (let guard = 0; guard < 24 && fit.r > GEO.soft && fit.bind >= 0 && rows[fit.bind] < GEO.rows; guard++) {
            rows[fit.bind]++;
            fit = radius();
        }
        const R = Math.max(fit.r, K > 1 ? GEO.minR : switches.length > 1 ? 0.6 : 0);
        const H = K > 1 ? Math.min(GEO.maxH, Math.max(R * GEO.rise, GEO.tierH * (K - 1))) : 0;
        const yOf = (k) => (K > 1 ? H * (1 - k / (K - 1)) : 0);

        const placed = [];
        let outer = 0;
        // One layer of one sector, or of the whole ring when `full`.
        const row = (list, k, from, span, full, pod) => {
            const n = list.length;
            if (!n) return;
            const lines = Math.min(rows[k], n), per = Math.ceil(n / lines);
            list.slice().sort(L.natural).forEach((name, i) => {
                const line = Math.floor(i / per), col = i % per, inLine = Math.min(per, n - line * per);
                // A layer of one switch that belongs to no pod stands in the middle.
                const rad = full && n === 1 ? 0 : R * shape(k) + line * GEO.rowPitch;
                const stride = full ? span / inLine : Math.min(span / inLine, GEO.spread * GEO.pitch / Math.max(rad, 1e-6));
                const a = full ? from + (col + (k % 2 ? 0.5 : 0)) * stride : from + span / 2 + (col - (inLine - 1) / 2) * stride;
                placed.push({
                    name, endpoint: false, x: rad * Math.cos(a), y: yOf(k) - line * GEO.step, z: rad * Math.sin(a), a,
                    len: GEO.len, hgt: GEO.hgt, dep: GEO.dep, pod, tier: k, tiers: K, line,
                });
                outer = Math.max(outer, rad);
            });
        };
        crown.forEach((list, k) => row(list, k, 0, TAU, true, -1));
        const usable = TAU * (1 - gap), between = sectors.length > 1 ? TAU * gap / sectors.length : 0;
        const marks = [];
        let from = 0;
        sectors.forEach((sector) => {
            const span = fit.sum > 0 ? usable * sector.width / fit.sum : usable;
            const pod = pods.indexOf(sector);
            sector.rows.forEach((list, k) => row(list, k, from, span, false, pod));
            const first = sector.rows.findIndex((list) => list.length), mid = from + span / 2, rad = R * shape(first);
            if (sector.label) marks.push({ label: sector.label, pod, x: rad * Math.cos(mid), y: yOf(first) + 1, z: rad * Math.sin(mid), from, to: from + span });
            from += span + between;
        });
        const rings = levels.map((value, k) => ({ r: R * shape(k), lines: rows[k] }));
        return { placed, marks, rings, r: outer + GEO.len, top: H, levels: K };
    };

    // Every device and link of `model` (TopologyV2Layout.buildModel) in space.
    // opt.showEndpoints === false leaves servers, hosts and firewalls out.
    const layout = (model, opt) => {
        const st = L.structure(model, opt), isEnd = (name) => model.nodes.get(name).endpoint;
        const blocks = st.blocks.map((block) => Object.assign(placeBlock(block, isEnd), { label: block.label, cx: 0, cz: 0 }));

        // The largest fabric in the middle, the others side by side on a
        // circle around it, as near as the widest of them allows.
        const order = blocks.map((block, i) => i).sort((x, y) => blocks[y].placed.length - blocks[x].placed.length || x - y);
        const rest = order.slice(1);
        if (rest.length) {
            const main = blocks[order[0]];
            let away = Math.max(...rest.map((i) => main.r + GEO.blockGap + blocks[i].r));
            const share = (i) => 2 * Math.asin(Math.min(1, (2 * blocks[i].r + GEO.blockGap) / (2 * away)));
            while (rest.reduce((sum, i) => sum + share(i), 0) > TAU) away *= 1.15;
            let a = GEO.blockAngle;
            rest.forEach((i) => {
                blocks[i].cx = away * Math.cos(a + share(i) / 2);
                blocks[i].cz = away * Math.sin(a + share(i) / 2);
                a += share(i);
            });
        }

        const nodes = [], at = new Map(), blockOf = new Map();
        st.blocks.forEach((block, bi) => block.nodes.forEach((name) => blockOf.set(name, bi)));
        blocks.forEach((block, bi) => {
            block.placed.forEach((node) => {
                node.x += block.cx; node.z += block.cz; node.block = bi;
                at.set(node.name, nodes.length);
                nodes.push(node);
            });
            block.marks.forEach((mark) => { mark.x += block.cx; mark.z += block.cz; });
        });

        // Endpoints: in a rack under the first switch each is cabled to, a
        // switch of its own fabric before any other. One with no switch in
        // the drawing stands on the floor of its fabric.
        const kids = new Map(), loose = new Map();
        st.names.forEach((name) => {
            if (!isEnd(name)) return;
            const near = st.adj.get(name).map((item) => item.other).filter((other) => !isEnd(other) && at.has(other)).sort(L.natural);
            const parent = near.find((other) => blockOf.get(other) === blockOf.get(name)) || near[0];
            if (parent) push(kids, parent, name); else push(loose, blockOf.get(name), name);
        });
        const H = GEO.host;
        kids.forEach((list, parent) => {
            const p = nodes[at.get(parent)], cols = list.length > 32 ? 3 : list.length > 1 ? 2 : 1;
            const len = (p.len - H.gapX * (cols - 1)) / cols * 0.96, tx = -Math.sin(p.a), tz = Math.cos(p.a);
            list.sort(L.natural).forEach((name, i) => {
                const off = (i % cols - (cols - 1) / 2) * (len + H.gapX), line = Math.floor(i / cols);
                at.set(name, nodes.length);
                nodes.push({
                    name, endpoint: true, parent, x: p.x + tx * off, y: p.y - H.drop - line * H.dy, z: p.z + tz * off, a: p.a,
                    len, hgt: H.hgt, dep: H.dep, block: p.block, pod: p.pod, tier: p.tier + 1, tiers: p.tiers, line,
                });
            });
        });
        loose.forEach((list, bi) => {
            const block = blocks[bi], per = Math.max(1, Math.ceil(Math.sqrt(list.length)));
            list.sort(L.natural).forEach((name, i) => {
                at.set(name, nodes.length);
                nodes.push({
                    name, endpoint: true, parent: '', x: block.cx + (i % per - (per - 1) / 2) * 0.6, y: -H.drop,
                    z: block.cz + (Math.floor(i / per) - (per - 1) / 2) * 0.5, a: Math.PI / 2,
                    len: 0.46, hgt: H.hgt, dep: H.dep, block: bi, pod: -1, tier: block.levels, tiers: block.levels, line: 0,
                });
            });
        });

        // Links. Between two layers of a fabric a link bows outward, like a rib
        // of the dome; inside one layer and between fabrics it arcs upward; to
        // the endpoint hanging under its own switch it is straight.
        const edges = [];
        model.edges.forEach((edge) => {
            if (!at.has(edge.a) || !at.has(edge.b)) return;
            const ia = at.get(edge.a), ib = at.get(edge.b), A = nodes[ia], B = nodes[ib];
            const face = (n, o) => (n.y > o.y + 1e-6 ? -n.hgt / 2 : n.y < o.y - 1e-6 ? n.hgt / 2 : 0);
            const p0 = [A.x, A.y + face(A, B), A.z], p1 = [B.x, B.y + face(B, A), B.z];
            const mx = (p0[0] + p1[0]) / 2, my = (p0[1] + p1[1]) / 2, mz = (p0[2] + p1[2]) / 2;
            const d = Math.hypot(p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]);
            const access = A.endpoint || B.endpoint;
            let c;
            if (access && (A.parent === B.name || B.parent === A.name)) c = [mx, my, mz];
            else if (A.block !== B.block) c = [mx, my + 0.3 * d, mz];
            else {
                const block = blocks[A.block];
                let ox = mx - block.cx, oz = mz - block.cz;
                const far = Math.hypot(ox, oz);
                if (far > 1e-3) { ox /= far; oz /= far; } else { ox = 0; oz = 0; }
                const across = !access && A.tier !== B.tier, bulge = across ? 0.25 + 0.1 * d : 0.15 + 0.05 * d;
                c = [mx + ox * bulge, my + bulge * (across ? 0.35 : 1.2), mz + oz * bulge];
            }
            edges.push({ key: edge.key, a: ia, b: ib, state: edge.state, cables: edge.cables.length, access, p0, c, p1 });
        });

        const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
        nodes.forEach((n) => {
            const half = Math.max(n.len, n.dep) / 2;
            min[0] = Math.min(min[0], n.x - half); max[0] = Math.max(max[0], n.x + half);
            min[1] = Math.min(min[1], n.y - n.hgt / 2); max[1] = Math.max(max[1], n.y + n.hgt / 2);
            min[2] = Math.min(min[2], n.z - half); max[2] = Math.max(max[2], n.z + half);
        });
        if (!nodes.length) { min.fill(-1); max.fill(1); }
        const floor = min[1] - 0.4;
        return {
            nodes, at, edges,
            blocks: blocks.map((block) => ({ label: block.label, cx: block.cx, cz: block.cz, r: block.r, top: block.top, rings: block.rings, pods: block.marks })),
            box: { min, max }, floor, inferred: st.inferred,
        };
    };

    // The links of each device, by name: [{ other, edge }], the devices a
    // layer up first, then its own layer, then below; by name inside each.
    const adjacency = (model, tierOf) => {
        const out = new Map();
        model.nodes.forEach((node, name) => out.set(name, []));
        model.edges.forEach((edge) => {
            out.get(edge.a).push({ other: edge.b, edge });
            out.get(edge.b).push({ other: edge.a, edge });
        });
        const tier = (name) => (tierOf && tierOf.has(name) ? tierOf.get(name) : 0);
        out.forEach((list) => list.sort((x, y) => tier(x.other) - tier(y.other) || L.natural(x.other, y.other)));
        return out;
    };

    // A made-up fabric in the shape topology.js has, for a page nobody is
    // signed in to. 'big' is 572 switches in 16 pods under 12 super spines.
    const example = (kind) => {
        const nodes = [], links = [], pad = (n) => String(n).padStart(2, '0');
        const add = (name, layer, icon) => { nodes.push({ name, icon, layerSortPreference: layer }); return name; };
        const link = (a, ai, b, bi, state) => links.push({
            srcDevice: a, srcIfName: ai, tgtDevice: b, tgtIfName: bi, is_missing: state || 'no',
            srcPortStatus: state === 'yes' ? 'down' : 'up', tgtPortStatus: state === 'yes' ? 'down' : 'up',
        });
        if (kind === 'big') {
            const supers = [];
            for (let i = 0; i < 12; i++) supers.push(add('ss-' + pad(i + 1), 1, 'switch'));
            for (let p = 0; p < 16; p++) {
                const pod = 'p' + pad(p + 1), spines = [];
                for (let s = 0; s < 4; s++) {
                    const spine = add(pod + '-spine-' + pad(s + 1), 2, 'switch');
                    spines.push(spine);
                    for (let u = 0; u < 3; u++) link(supers[s * 3 + u], 'swp' + (p * 2 + 1), spine, 'swp' + (61 + u), p === 9 && s === 2 && u === 1 ? 'no_lldp' : 'no');
                }
                for (let l = 0; l < 31; l++) {
                    const leaf = add(pod + '-leaf-' + pad(l + 1), 3, 'switch');
                    spines.forEach((spine, s) => link(spine, 'swp' + (l + 1), leaf, 'swp' + (49 + s),
                        p === 3 && l === 17 && s === 1 ? 'yes' : p === 11 && l === 4 && s === 3 ? 'fail' : 'no'));
                    for (let h = 0; h < 16; h++) link(leaf, 'swp' + (h + 1), add(pod + '-srv-' + pad(l + 1) + '-' + pad(h + 1), 4, 'server'), 'eth1');
                }
            }
        } else {
            const spines = [];
            for (let i = 0; i < 8; i++) spines.push(add('spine-' + pad(i + 1), 1, 'switch'));
            for (let l = 0; l < 32; l++) {
                const leaf = add('leaf-' + pad(l + 1), 2, 'switch');
                spines.forEach((spine, s) => link(spine, 'swp' + (l + 1), leaf, 'swp' + (49 + s),
                    l === 13 && s === 2 ? 'fail' : l === 5 && s === 3 ? 'yes' : l === 22 && s === 6 ? 'no_lldp' : 'no'));
                for (let h = 0; h < 12; h++) link(leaf, 'swp' + (h + 1), add('server-' + pad(l + 1) + '-' + pad(h + 1), 3, 'server'), 'eth1');
            }
        }
        return { nodes, links, example: true };
    };

    return { GEO, bezier, layout, adjacency, example };
});
