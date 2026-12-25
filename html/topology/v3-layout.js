/* Topology 3D: where each device stands in space. Pure functions, no DOM, no
 * WebGL and no network, so the page (v3.html) and the tests run the same code.
 *
 * The model and the structure (fabrics, pods, layers) are Topology v2's
 * (v2-layout.js); only the placing is new. A fabric is a dome of rings: one
 * ring per layer, the lowest layer number on top, every pod in its own sector
 * of the rings, and endpoints in a rack under the switch they are cabled to.
 * Servers connected to several compute planes stand between their domes.
 * Networks that share no layer (a management network numbered above a
 * frontend, two planes numbered apart) are a dome each, even where servers
 * or a border tie them into one fabric.
 * Nothing is left out: every device and every link of the model is placed.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(require('./v2-layout.js'), () => require('../css/analysis-scope.js'));
    else root.TopologyV3Layout = factory(root.TopologyV2Layout, () => root.NFAAnalysisScope);
})(typeof self !== 'undefined' ? self : this, function (L, scope) {
    'use strict';

    const TAU = Math.PI * 2;
    const GEO = {
        // A switch: along its ring, upward, and toward the outside.
        len: 1, hgt: 0.22, dep: 0.5,
        // Room for one switch on a ring, and between two rows of one layer.
        pitch: 1.3, rowPitch: 1.5, step: 0.5,
        // A ring wider than `soft` is wrapped into rows, at most `rows` of them.
        soft: 16, rows: 4,
        // The top ring's radius as a share of the bottom one where every
        // layer fills its ring, and how high a dome is for its radius.
        top: 0.36, rise: 0.55, minR: 2.4, tierH: 1.5, maxH: 26,
        // The share of a ring left empty between pods, and how far the few
        // switches of a short row may stand apart (in pitches).
        gap: 0.12, spread: 2.4,
        // An endpoint, and the rack it hangs in.
        host: { hgt: 0.1, dep: 0.3, gapX: 0.04, drop: 0.55, dy: 0.2 },
        blockGap: 3, blockAngle: 0.35,
    };

    const push = (map, key, item) => { if (map.has(key)) map.get(key).push(item); else map.set(key, [item]); };

    // Silence toward an endpoint (`access`) is no problem: many never speak LLDP.
    const isProblem = (state, access) => state === 'missing' || state === 'unexpected' || (state === 'nolldp' && !access);

    // A point of the curve a link is drawn as: from p0 to p1, pulled toward c.
    const bezier = (p0, c, p1, u) => {
        const v = 1 - u, a = v * v, b = 2 * v * u, d = u * u;
        return [a * p0[0] + b * c[0] + d * p1[0], a * p0[1] + b * c[1] + d * p1[1], a * p0[2] + b * c[2] + d * p1[2]];
    };

    // What a set of names starts with, letter by letter, never ending inside a number.
    const lead = (names) => {
        if (!names.length) return '';
        let chars = String(names[0]);
        names.forEach((name) => {
            let i = 0;
            while (i < chars.length && i < name.length && chars[i].toLowerCase() === name[i].toLowerCase()) i++;
            chars = chars.slice(0, i);
        });
        if (names.some((name) => /\d/.test(name[chars.length] || ''))) chars = chars.replace(/\d+$/, '');
        return chars;
    };
    const trim = (text) => text.replace(/^[-_.]+|[-_.]+$/g, '');

    // Explicit topology_config groups precede naming conventions. An arbitrary
    // "p01" prefix is often a pod behind shared super spines, not a plane.
    const railGroup = /^(?:rail|r)[-_. ]*(\d+)$/i;
    // DNS labels such as r12 or core describe the site, not the switch.
    const shortName = (n) => n.name.split('.', 1)[0];
    const planeOfSwitch = (n) => {
        const { block, pod } = n;
        // Preserve custom plane captions while sharing numeric plane keys
        // with Analysis Scope and Matrix.
        const group = scope().topologyGroup(block + '/' + pod);
        if (group.plane) {
            if (/^plane[-_ ]*[a-z]/i.test(pod)) return block + '/' + pod;
            if (/^plane[-_ ]*[a-z]/i.test(block)) return block;
            return group.plane;
        }
        if (group.fabric && group.fabric !== 'EW') return '';
        if (pod && !railGroup.test(pod)) return '';
        return scope().classifyHost(shortName(n)).plane || '';
    };

    // Use the leaf number within its plane. A rail suffix (e.g. leaf-su001-r2)
    // identifies the same rail in more than one scalable unit.
    const facets = (model) => {
        const planeOf = new Map(), railOf = new Map(), byPlane = new Map();
        model.nodes.forEach((n, name) => {
            if (n.endpoint) return;
            const plane = planeOfSwitch(n);
            if (!plane) return;
            planeOf.set(name, plane);
            push(byPlane, plane, n);
        });
        const planes = Array.from(byPlane.keys()).sort(L.natural);
        planes.forEach((plane) => {
            const members = byPlane.get(plane);
            const depth = members.reduce((max, n) => Math.max(max, n.layer), -Infinity);
            const layered = !model.inferLayers && members.some((n) => n.layer < depth);
            // A rail is a hostname suffix (possibly before a DNS domain).
            // An interior token such as r12 in r12-sw01 may be the rack.
            const railName = /(?:^|[-_])(?:rail|r)[-_]?(\d+)$/i;
            const leaves = members.filter((n) => {
                if (railGroup.test(n.pod)) return true;
                const name = shortName(n);
                if (/(?:^|[-_])(?:s?spine|core)\d*(?:[-_]|$)/i.test(name)) return false;
                // A named rail is meaningful even when ToRs share a tier
                // with their spines or sit at different depths.
                return railName.test(name) || /(?:^|[-_])leaf\d*(?:[-_]|$)/i.test(name)
                    || (layered && n.layer === depth);
            });
            leaves.sort((a, b) => L.natural(a.name, b.name)).forEach((n, i) => {
                const rail = n.pod.match(railGroup) || shortName(n).match(railName)
                    || shortName(n).match(/(?:^|[-_])leaf[-_]?(\d+)$/i);
                railOf.set(n.name, String(rail ? Number(rail[1]) : i + 1));
            });
        });
        return { planes, rails: Array.from(new Set(railOf.values())).sort(L.natural), planeOf, railOf };
    };

    // Split compute planes before structure() connects switches through
    // shared servers. Leave the v2 model and all unrelated pod groups alone.
    const separatePlanes = (model, { planeOf, railOf }) => {
        if (!planeOf.size) return model;
        const nodes = new Map(model.nodes);
        planeOf.forEach((plane, name) => {
            const n = nodes.get(name);
            nodes.set(name, Object.assign({}, n, {
                block: plane, pod: plane === n.block || railGroup.test(n.pod)
                    || scope().topologyGroup(n.block).plane === plane ? n.pod : '',
                railLeaf: railOf.has(name),
            }));
        });
        return Object.assign({}, model, { nodes });
    };

    // The domes one fabric of v2 is drawn as. Pods that have a layer in common
    // are sectors of one dome. Pods that have none are networks of their own:
    // each group gets its own dome and is looked at again by itself, so what
    // was one pod among others can turn out to be made of pods. A switch that
    // is in no pod goes with the group whose layers are nearest its own.
    const domesOf = (model, block, isEnd, depth, onePlane = false) => {
        const switches = block.nodes.filter((name) => !isEnd(name));
        const whole = [{ nodes: switches, tiers: block.tiers, pods: block.pods, podOf: block.podOf, label: block.label }];
        // separatePlanes already puts each compute plane in its own block.
        // Keep its rails together even when their configured tiers differ.
        if (onePlane || block.pods.length < 2 || depth > 8) return whole;
        const spans = [];
        block.pods.forEach((pod, i) => {
            const at = pod.nodes.filter((name) => !isEnd(name)).map((name) => block.tiers.get(name));
            if (at.length) spans.push({ i, lo: Math.min(...at), hi: Math.max(...at) });
        });
        spans.sort((x, y) => x.lo - y.lo || x.hi - y.hi || x.i - y.i);
        const groups = [];
        spans.forEach((span) => {
            const last = groups[groups.length - 1];
            if (last && span.lo <= last.hi) { last.hi = Math.max(last.hi, span.hi); last.pods.push(span.i); }
            else groups.push({ lo: span.lo, hi: span.hi, pods: [span.i], names: [] });
        });
        if (groups.length < 2) return whole;
        const groupOf = new Map();
        groups.forEach((group, g) => group.pods.forEach((i) => groupOf.set(i, g)));
        switches.forEach((name) => {
            if (block.podOf.has(name) && groupOf.has(block.podOf.get(name))) { groups[groupOf.get(block.podOf.get(name))].names.push(name); return; }
            const tier = block.tiers.get(name);
            let best = 0, least = Infinity;
            groups.forEach((group, g) => {
                const away = tier < group.lo ? group.lo - tier : tier > group.hi ? tier - group.hi : 0;
                if (away < least) { least = away; best = g; }
            });
            groups[best].names.push(name);
        });
        const out = [];
        groups.forEach((group) => {
            const keep = new Set(group.names);
            const part = { nodes: new Map(), edges: new Map(), inferLayers: false };
            group.names.forEach((name) => part.nodes.set(name, Object.assign({}, model.nodes.get(name), { layer: block.tiers.get(name) })));
            model.edges.forEach((edge, key) => { if (keep.has(edge.a) && keep.has(edge.b)) part.edges.set(key, edge); });
            L.structure(part).blocks.forEach((found) => {
                // The layers stay the whole fabric's, so a dome's rings are in the order the others have.
                domesOf(model, Object.assign({}, found, { tiers: block.tiers }), isEnd, depth + 1).forEach((dome) => out.push(dome));
            });
        });
        return out;
    };

    // Domes that v2 names alike, or not at all, are told apart by what the
    // names of their own switches start with, without the start they all
    // share ("be", "fe" and "ob" of one site). What is still alike is numbered.
    const nameDomes = (domes) => {
        if (domes.length < 2) return;
        const tally = () => {
            const seen = new Map();
            domes.forEach((dome) => seen.set(dome.label.toLowerCase(), (seen.get(dome.label.toLowerCase()) || 0) + 1));
            return seen;
        };
        let seen = tally();
        const alike = domes.filter((dome) => dome.nodes.length && (!dome.label || seen.get(dome.label.toLowerCase()) > 1));
        if (alike.length) {
            const own = alike.map((dome) => lead(dome.nodes));
            let shared = alike.length > 1 ? lead(own) : '';
            if (alike.length > 1 && own.some((text) => text.length > shared.length)) shared = shared.slice(0, Math.max(shared.lastIndexOf('-'), shared.lastIndexOf('_')) + 1);
            alike.forEach((dome, i) => { const rest = trim(own[i].slice(shared.length)); if (rest) dome.label = rest; });
        }
        seen = tally();
        const next = new Map();
        domes.map((dome, i) => i).sort((x, y) => L.natural(domes[x].nodes[0] || '', domes[y].nodes[0] || '') || x - y).forEach((i) => {
            const dome = domes[i], key = dome.label.toLowerCase();
            if (dome.label && seen.get(key) < 2) return;
            next.set(key, (next.get(key) || 0) + 1);
            dome.label = (dome.label || 'fabric') + ' ' + next.get(key);
        });
    };

    // What a label may leave out: the start that nearly all names of a kind
    // share, up to a hyphen, as long as a letter follows it. "leaf-" of
    // leaf-01..leaf-32 stays: the number alone would say nothing.
    const sharedStart = (names) => {
        if (names.length < 4) return '';
        const seen = new Map();
        names.forEach((name) => {
            for (let i = 0; i < name.length - 1; i++) {
                if ((name[i] === '-' || name[i] === '_') && /[A-Za-z]/.test(name[i + 1])) {
                    const head = name.slice(0, i + 1);
                    seen.set(head, (seen.get(head) || 0) + 1);
                }
            }
        });
        let best = '';
        seen.forEach((count, head) => { if (count >= 0.9 * names.length && head.length > best.length) best = head; });
        return best;
    };
    const brief = (name, start) => (start && name.startsWith(start) && /[A-Za-z]/.test(name[start.length] || '') ? name.slice(start.length) : name);

    // The switches of one dome, around its own middle.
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
        const usable = TAU * (1 - gap), between = sectors.length > 1 ? TAU * gap / sectors.length : 0;
        sectors.forEach((sector) => { sector.span = fit.sum > 0 ? usable * sector.width / fit.sum : usable; });
        // Every ring lies on the dome's slope. A layer that fills its ring
        // stands where the slope has it; a layer of few switches is drawn
        // only as wide as they need, which puts it nearer the top: the
        // spines of a wide, thinly cabled network stand high above its rim
        // instead of scattered across a flat plate.
        // A layer that is not clear of the rows of the one above it to the
        // side stands a full step below them instead.
        const ring = [], high = [], apex = H / (1 - GEO.top);
        const alone = (k) => crown[k].length === 1;             // one switch, in the middle
        levels.forEach((value, k) => {
            let need = GEO.pitch * Math.ceil(crown[k].length / rows[k]) / TAU;
            sectors.forEach((sector) => { need = Math.max(need, GEO.pitch * Math.ceil(sector.rows[k].length / rows[k]) / sector.span); });
            ring.push(Math.min(R * shape(k), Math.max(need * GEO.spread, k ? ring[k - 1] + GEO.pitch : 0)));
            const slope = K > 1 && R > 0 ? apex * (1 - ring[k] / R) : 0;
            if (!k) { high.push(slope); return; }
            const lines = rows[k - 1] - 1, outer = alone(k - 1) ? 0 : ring[k - 1] + lines * GEO.rowPitch;
            const clear = (alone(k) ? 0 : ring[k]) - outer >= GEO.pitch - 1e-9;
            high.push(Math.min(slope, high[k - 1] - lines * GEO.step - (clear ? GEO.step : GEO.tierH)));
        });
        const yOf = (k) => high[k];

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
                const rad = full && n === 1 ? 0 : ring[k] + line * GEO.rowPitch;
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
        const marks = [];
        let from = 0;
        sectors.forEach((sector) => {
            const span = sector.span, pod = pods.indexOf(sector);
            sector.rows.forEach((list, k) => row(list, k, from, span, false, pod));
            const first = sector.rows.findIndex((list) => list.length), mid = from + span / 2, rad = ring[first];
            if (sector.label) marks.push({ label: sector.label, pod, x: rad * Math.cos(mid), y: yOf(first) + 1, z: rad * Math.sin(mid), from, to: from + span });
            from += span + between;
        });
        const rings = levels.map((value, k) => ({ r: ring[k], lines: rows[k] }));
        return { placed, marks, rings, r: outer + GEO.len, top: K > 1 ? yOf(0) : 0, levels: K };
    };

    // Every device and link of `model` (TopologyV2Layout.buildModel) in space.
    // opt.showEndpoints === false leaves servers, hosts and firewalls out.
    const layout = (model, opt) => {
        const groups = facets(model), { planeOf } = groups, grouped = separatePlanes(model, groups);
        // Cables to hosts identify access switches even when those hosts
        // are hidden. Infer the tiers once from the complete graph.
        const st = L.structure(grouped), isEnd = (name) => model.nodes.get(name).endpoint;
        const showEndpoints = !opt || opt.showEndpoints !== false;
        const fabrics = showEndpoints ? st.blocks : st.blocks.filter((b) => b.nodes.some((name) => !isEnd(name)));
        const domes = [], firstDome = [];
        fabrics.forEach((block) => {
            firstDome.push(domes.length);
            const onePlane = block.nodes.some((name) => planeOf.has(name));
            domesOf(grouped, block, isEnd, 0, onePlane).forEach((dome) => domes.push(dome));
        });
        nameDomes(domes);
        const blocks = domes.map((dome) => Object.assign(placeBlock(dome, isEnd), {
            label: dome.label, plane: planeOf.get(dome.nodes[0]), cx: 0, cz: 0,
        }));

        // The largest fabric in the middle, the others side by side on a
        // circle around it, as near as the widest of them allows.
        const order = blocks.map((block, i) => i).sort((x, y) => blocks[y].placed.length - blocks[x].placed.length || x - y);
        const rest = order.slice(1);
        const planes = blocks.filter((b) => b.plane).sort((a, b) => L.natural(a.plane, b.plane));
        if (planes.length === 2) {
            // Independent planes side by side, with the other networks in
            // the background. Keep this arrangement when endpoints hide.
            const [left, right] = planes;
            left.cx = (left.r + right.r + GEO.blockGap) / 2;
            right.cx = -left.cx;
            const others = blocks.filter((b) => !b.plane);
            let x = -others.reduce((sum, b) => sum + b.r + GEO.blockGap / 2, 0);
            others.forEach((b) => {
                b.cx = x + b.r + GEO.blockGap / 2;
                b.cz = Math.max(left.r, right.r) + b.r + GEO.blockGap;
                x += 2 * b.r + GEO.blockGap;
            });
        } else if (rest.length) {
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

        const nodes = [], at = new Map();
        blocks.forEach((block, bi) => {
            block.placed.forEach((node) => {
                node.x += block.cx; node.z += block.cz; node.block = bi;
                at.set(node.name, nodes.length);
                nodes.push(node);
            });
            block.marks.forEach((mark) => { mark.x += block.cx; mark.z += block.cz; });
        });

        // A fabric can split into several domes. An explicit pod belongs
        // to the dome containing its switches, even for a disconnected host.
        // Where no dome is unique, let the view follow actual attachments.
        const membership = new Map(), loosePlacement = new Map();
        fabrics.forEach((block, bi) => {
            if (!showEndpoints) return;
            const first = firstDome[bi], end = firstDome[bi + 1] ?? domes.length;
            const podDome = block.pods.map((pod) => {
                const ids = new Set(pod.nodes.filter((name) => !isEnd(name))
                    .map((name) => nodes[at.get(name)].block));
                if (ids.size === 1) return ids.values().next().value;
            });
            block.nodes.forEach((name) => {
                if (!isEnd(name)) return;
                const id = end === first + 1 ? first : podDome[block.podOf.get(name)];
                if (id !== undefined && model.nodes.get(name).block) membership.set(name, blocks[id].label);
                loosePlacement.set(name, id ?? first);
            });
        });

        // Endpoints: in a rack under the first switch each is cabled to, in
        // the dome most of its cables go to. One with no switch in the
        // drawing stands on the floor of its fabric, under everything else.
        // A stray cable (v2-layout.js) says where a server is plugged in by
        // mistake. It places the server only where nothing else does.
        const kids = new Map(), loose = new Map(), shared = new Map(), marks = [];
        st.names.forEach((name) => {
            if (!showEndpoints || !isEnd(name)) return;
            const near = st.adj.get(name).filter((item) => !isEnd(item.other) && at.has(item.other))
                .sort((x, y) => (x.stray ? 1 : 0) - (y.stray ? 1 : 0) || L.natural(x.other, y.other));
            if (!near.length) { push(loose, loosePlacement.get(name), name); return; }
            const votes = new Map();
            near.filter((item) => !item.stray || near[0].stray).forEach((item) => { const dome = nodes[at.get(item.other)].block; votes.set(dome, (votes.get(dome) || 0) + item.n); });
            const connected = Array.from(votes.keys()).filter((i) => blocks[i].plane).sort((i, j) => L.natural(blocks[i].plane, blocks[j].plane));
            if (connected.length > 1 && /^(?:server|host)$/.test(model.nodes.get(name).icon)) {
                push(shared, connected.join(','), name);
                return;
            }
            const most = Math.max(...votes.values());
            push(kids, near.find((item) => votes.get(nodes[at.get(item.other)].block) === most).other, name);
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
        const lowest = blocks.map(() => 0);
        nodes.forEach((n) => { lowest[n.block] = Math.min(lowest[n.block], n.y); });
        loose.forEach((list, bi) => {
            const block = blocks[bi], per = Math.max(1, Math.ceil(Math.sqrt(list.length)));
            list.sort(L.natural).forEach((name, i) => {
                at.set(name, nodes.length);
                nodes.push({
                    name, endpoint: true, parent: '', x: block.cx + (i % per - (per - 1) / 2) * 0.6, y: lowest[bi] - H.drop,
                    z: block.cz + (Math.floor(i / per) - (per - 1) / 2) * 0.5, a: Math.PI / 2,
                    len: 0.46, hgt: H.hgt, dep: H.dep, block: bi, pod: -1, tier: block.levels, tiers: block.levels, line: 0,
                });
            });
        });

        // A shared server is drawn once. Its block remains a valid index for
        // the inspector, but no single leaf owns it. Center each row on the
        // participating planes, below all existing devices, including racks.
        let y = nodes.reduce((v, n) => Math.min(v, n.y - n.hgt / 2), 0);
        shared.forEach((list, key) => {
            const ids = key.split(',').map(Number), labels = ids.map((i) => blocks[i].plane);
            const x = ids.reduce((sum, i) => sum + blocks[i].cx, 0) / ids.length;
            const z = ids.reduce((sum, i) => sum + blocks[i].cz, 0) / ids.length;
            const cols = Math.min(list.length, Math.ceil(2 * Math.sqrt(list.length)));
            // Use the room under the two domes for a wide, stepped bank.
            // At a switch width per column or less retain the compact rack
            // dimensions so hundreds of GPUs do not dominate the camera fit.
            const span = Math.max(...ids.map((i) => blocks[i].cx + blocks[i].r))
                - Math.min(...ids.map((i) => blocks[i].cx - blocks[i].r));
            const room = Math.max(0, Math.min(1, span / (cols * GEO.len) - 1));
            const size = (compact, wide) => compact + room * (wide - compact);
            const len = size(0.52, GEO.len), hgt = size(H.hgt, 0.2), dep = size(H.dep, 0.42);
            const stride = size(0.64, GEO.rowPitch), dy = size(0.3, 0.75), dz = size(0.46, 0.94);
            const rows = Math.ceil(list.length / cols);
            y -= size(GEO.tierH, 4);
            const label = list.every((name) => /gpu/i.test(name)) ? 'Shared GPUs' : 'Shared servers';
            marks.push({ label, x, y: y + size(0.65, 1.35), z, planes: labels, count: list.length });
            list.sort(L.natural).forEach((name, i) => {
                const line = Math.floor(i / cols), width = Math.min(cols, list.length - line * cols);
                at.set(name, nodes.length);
                // Face the initial camera (-Z). Move lower rows closer by
                // more than one device depth so they are distinct from above.
                nodes.push({
                    name, endpoint: true, shared: true, planes: labels, parent: '',
                    x: x + ((width - 1) / 2 - i % cols) * stride, y: y - line * dy,
                    z: z + ((rows - 1) / 2 - line) * dz, a: -Math.PI / 2,
                    len, hgt, dep, block: ids[0], pod: -1, tier: blocks[ids[0]].levels, tiers: blocks[ids[0]].levels, line,
                });
            });
            y -= (rows - 1) * dy + hgt;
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
            const sharedPlane = (A.shared && A.planes.includes(blocks[B.block].plane)) || (B.shared && B.planes.includes(blocks[A.block].plane));
            let c;
            if (sharedPlane || (access && (A.parent === B.name || B.parent === A.name))) c = [mx, my, mz];
            else if (A.block !== B.block) c = [mx, my + 0.3 * d, mz];
            else {
                const block = blocks[A.block];
                let ox = mx - block.cx, oz = mz - block.cz;
                const far = Math.hypot(ox, oz);
                if (far > 1e-3) { ox /= far; oz /= far; } else { ox = 0; oz = 0; }
                const across = !access && A.tier !== B.tier, bulge = across ? 0.25 + 0.1 * d : 0.15 + 0.05 * d;
                c = [mx + ox * bulge, my + bulge * (across ? 0.35 : 1.2), mz + oz * bulge];
            }
            const problem = isProblem(edge.state, access);
            const connected = edge.connected;
            edges.push({ key: edge.key, a: ia, b: ib, state: edge.state, cables: edge.cables.length, connected, access, far: !sharedPlane && A.block !== B.block, problem, p0, c, p1 });
        });

        // What is written next to a device: its name without the start that
        // nearly every switch, or nearly every endpoint, has.
        const starts = [sharedStart(nodes.filter((n) => !n.endpoint).map((n) => n.name)), sharedStart(nodes.filter((n) => n.endpoint).map((n) => n.name))];
        nodes.forEach((n) => {
            // An endpoint can be drawn below a switch from another fabric.
            // Keep its explicit membership independent of that placement.
            if (membership.has(n.name)) n.fabric = membership.get(n.name);
            n.short = brief(n.name, starts[n.endpoint ? 1 : 0]);
            if (n.short === n.name) n.short = brief(n.name, starts[n.endpoint ? 0 : 1]);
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
            nodes, at, edges, marks,
            blocks: blocks.map((block) => ({ label: block.label, plane: block.plane, cx: block.cx, cz: block.cz, r: block.r, top: block.top, rings: block.rings, pods: block.marks })),
            box: { min, max }, floor, inferred: st.inferred,
        };
    };

    // What is worth flying to, worst first: a link that is missing or
    // unexpected, a link between two switches that says nothing over LLDP,
    // and a device that could not be reached. A device with several such
    // links is one stop, not one per link.
    const stops = (model, lay, reach = true) => {
        const nodes = lay.nodes, edges = lay.edges, rank = L.STATE_RANK;
        // A guest (v3-tools.js) is in a view for the cable that leads to it, not for what else is wrong with it.
        const unreachable = (i) => reach !== false && !nodes[i].guest && model.nodes.get(nodes[i].name).unreachable;
        const local = (i) => lay.lldp === false || nodes[i].guest ? 0 : model.nodes.get(nodes[i].name).selfLinks
            .filter((c) => c.state !== 'ok' && (c.state !== 'nolldp' || !nodes[i].endpoint)).length;
        const bad = [], per = new Map();
        edges.forEach((e, i) => {
            if (e.problem) { bad.push(i); push(per, e.a, i); push(per, e.b, i); }
        });
        const nodeStop = (i, mine) => {
            const selfCount = local(i);
            const state = mine.reduce((s, e) => rank[edges[e].state] > rank[s] ? edges[e].state : s,
                selfCount ? model.nodes.get(nodes[i].name).selfState : mine.length ? 'ok' : 'missing');
            return { type: 'node', i, at: i, edges: mine, state, selfCount, unreachable: unreachable(i) };
        };
        const taken = new Set(), held = new Set(), out = [];
        Array.from(per.keys()).sort((x, y) => per.get(y).length - per.get(x).length || L.natural(nodes[x].name, nodes[y].name)).forEach((i) => {
            const mine = per.get(i).filter((e) => !taken.has(e));
            if (mine.length < 2 && !local(i)) return;
            mine.forEach((e) => taken.add(e));
            held.add(i);
            out.push(nodeStop(i, mine));
        });
        bad.forEach((e) => {
            if (taken.has(e)) return;
            // Its light stands on the end that is lower in its dome: the rim is easier to find than the top.
            const a = nodes[edges[e].a], b = nodes[edges[e].b], low = a.y < b.y - 1e-6 || (Math.abs(a.y - b.y) <= 1e-6 && L.natural(a.name, b.name) <= 0);
            out.push({ type: 'edge', i: e, at: low ? edges[e].a : edges[e].b, edges: [e], state: edges[e].state, unreachable: false });
        });
        nodes.forEach((n, i) => {
            if (!held.has(i) && (unreachable(i) || local(i))) out.push(nodeStop(i, []));
        });
        const weight = (stop) => (stop.unreachable ? 4 : rank[stop.state]);
        return out.sort((x, y) => weight(y) - weight(x) || y.edges.length - x.edges.length || L.natural(nodes[x.at].name, nodes[y.at].name));
    };

    // Every shortest way from one drawn device to another, over links that
    // are not missing: { hops, count, edges, nodes, byHop }, or null when
    // there is none. A server or a host is where a way starts or ends, never
    // a device in between. This is the cabling, not the routing table.
    const paths = (model, lay, src, dst) => {
        const nodes = lay.nodes, edges = lay.edges;
        if (!(src >= 0 && dst >= 0 && src < nodes.length && dst < nodes.length) || src === dst) return null;
        const relay = nodes.map((n) => model.nodes.get(n.name).relay);
        const adj = nodes.map(() => []);
        edges.forEach((e, i) => { if (e.connected) { adj[e.a].push([e.b, i]); adj[e.b].push([e.a, i]); } });
        const reach = (from) => {
            const dist = new Int32Array(nodes.length).fill(-1), queue = [from];
            dist[from] = 0;
            for (let q = 0; q < queue.length; q++) {
                const u = queue[q];
                if (u !== from && !relay[u]) continue;
                adj[u].forEach(([v]) => { if (dist[v] < 0) { dist[v] = dist[u] + 1; queue.push(v); } });
            }
            return dist;
        };
        const fromSrc = reach(src), toDst = reach(dst);
        if (fromSrc[dst] < 0) return null;
        const hops = fromSrc[dst], on = [], leaves = new Map(), through = new Set([src, dst]);
        edges.forEach((e, i) => {
            if (!e.connected) return;
            [[e.a, e.b], [e.b, e.a]].forEach(([u, v]) => {
                if ((u !== src && !relay[u]) || (v !== dst && !relay[v])) return;
                if (fromSrc[u] >= 0 && toDst[v] >= 0 && fromSrc[u] + 1 + toDst[v] === hops) { on.push(i); leaves.set(i, u); through.add(u); through.add(v); }
            });
        });
        const ways = new Map([[src, 1]]), byHop = Array.from({ length: hops + 1 }, () => []);
        Array.from(through).sort((x, y) => fromSrc[x] - fromSrc[y]).forEach((u) => {
            byHop[fromSrc[u]].push(u);
            adj[u].forEach(([v, i]) => { if (leaves.get(i) === u) ways.set(v, (ways.get(v) || 0) + (ways.get(u) || 0)); });
        });
        byHop.forEach((list) => list.sort((x, y) => L.natural(nodes[x].name, nodes[y].name)));
        return { hops, count: ways.get(dst) || 0, edges: on, nodes: through, byHop };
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
    // signed in to. 'big' is 572 switches in 16 pods under 12 super spines;
    // 'networks' is a cluster of four networks that share their servers: two
    // backend planes, a frontend and a management network, numbered one below
    // the other as a configuration written for a flat drawing does.
    const example = (kind) => {
        const nodes = [], links = [], pad = (n) => String(n).padStart(2, '0');
        const add = (name, layer, icon) => { nodes.push({ name, icon, layerSortPreference: layer }); return name; };
        const link = (a, ai, b, bi, state) => links.push({
            srcDevice: a, srcIfName: ai, tgtDevice: b, tgtIfName: bi, is_missing: state || 'no',
            srcPortStatus: state === 'yes' ? 'down' : 'up', tgtPortStatus: state === 'yes' ? 'down' : 'up',
        });
        if (kind === 'networks') {
            const sw = (role, i, layer, icon) => add('dc1-a-sw-' + role + i, layer, icon || 'switch');
            const many = (role, count, layer) => Array.from({ length: count }, (_, i) => sw(role, i + 1, layer));
            const port = (n) => 'swp' + n;
            // Management: borders, cores, spines and leaves, a leaf on two spines.
            const mgb = many('mgb', 4, 10), mgc = many('mgc', 2, 20), mgs = many('mgs', 8, 30), mgl = many('mgl', 160, 40);
            mgb.forEach((b, i) => mgc.forEach((c, j) => link(b, port(j + 1), c, port(i + 1))));
            mgc.forEach((c, i) => mgs.forEach((s, j) => link(c, port(j + 9), s, port(i + 31))));
            mgl.forEach((l, i) => [0, 1].forEach((k) => link(mgs[(i + k * 3) % 8], port(i % 28 + 1), l, port(49 + k), i === 71 && k ? 'no_lldp' : 'no')));
            // Frontend: borders, spines, leaves, and two service leaves a row lower.
            const ftb = many('ftb', 2, 50), fts = many('fts', 8, 60), ftl = many('ftl', 32, 70).concat([sw('ftl', 33, 75), sw('ftl', 34, 75)]);
            ftb.forEach((b, i) => { fts.forEach((s, j) => link(b, port(j + 1), s, port(i + 61))); mgb.forEach((m, j) => link(b, port(j + 21), m, port(i + 21))); });
            ftl.forEach((l, i) => fts.forEach((s, j) => link(s, port(i + 1), l, port(j + 49), i === 9 && j === 5 ? 'fail' : 'no')));
            const fw = [1, 2].map((i) => sw('fw', i, 45, 'firewall'));
            fw.forEach((f, i) => ftb.forEach((b, j) => link(f, 'eth' + (j + 1), b, port(i + 29))));
            // Backend: two planes that share no switch, every leaf on every spine of its plane.
            const planes = [0, 1].map((p) => {
                const start = nodes.length;
                const spines = Array.from({ length: 32 }, (_, i) => sw('bks', p * 32 + i + 1, 80 + p * 20));
                const leaves = Array.from({ length: 120 }, (_, i) => sw('bkl', p * 120 + i + 1, 90 + p * 20));
                nodes.slice(start).forEach((node) => { node.group = 'bk ' + (p + 1); });
                leaves.forEach((l, i) => spines.forEach((s, j) => link(s, port(i % 60 + 1), l, port(j + 33), p === 0 && i === 40 && j === 17 ? 'yes' : 'no')));
                return leaves;
            });
            // Servers: 960 with accelerators on four leaves of each plane, two frontend and two management leaves.
            for (let g = 0; g < 960; g++) {
                const node = add('dc1-a-nd-gpu' + (g + 1), 120, 'server'), dark = g === 517, unit = Math.floor(g / 32);
                planes.forEach((leaves, p) => [0, 1, 2, 3].forEach((k) => link(leaves[unit * 4 + k], port(g % 32 + 1), node, 'be' + (p * 4 + k + 1), dark ? 'yes' : 'no')));
                [0, 1].forEach((k) => link(ftl[Math.floor(g / 60) * 2 + k], port(g % 60 + 1) + 's' + k, node, 'fe' + (k + 1), dark ? 'yes' : 'no'));
                [0, 1].forEach((k) => link(mgl[Math.floor(g / 12) * 2 + k], port(g % 12 + 1), node, k ? 'bmc' : 'mgmt', dark ? 'yes' : k && unit === 3 ? 'no_lldp' : 'no'));
            }
            for (let v = 0; v < 40; v++) {
                const node = add('dc1-a-nd-svc' + (v + 1), 130, 'server');
                [0, 1].forEach((k) => { link(ftl[32 + k], port(v + 1), node, 'eth' + (k + 1)); link(mgl[140 + (v % 10) * 2 + k], port(40 + k), node, k ? 'bmc' : 'mgmt'); });
            }
            [1, 2].forEach((i) => { const far = add('wan' + i + '.example.net', 150, 'unknown'); ftb.forEach((b, j) => link(far, 'et-0/0/' + j, b, port(i + 30))); });
        } else if (kind === 'big') {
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

    return { GEO, bezier, isProblem, facets, layout, adjacency, stops, paths, example };
});
