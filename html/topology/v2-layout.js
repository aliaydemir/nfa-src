/* Topology v2: model and layout. Pure functions, no DOM and no network, so the
 * page (v2.html) and the tests run the same code.
 *
 * Nothing here depends on how devices are named. Structure comes from, in
 * this order: an explicit "group" in topology_config.yaml, the layer numbers
 * and the links themselves. Names are only a last resort and a label source.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.TopologyV2Layout = factory();
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    const STATES = ['ok', 'missing', 'nolldp', 'unexpected'];
    const STATE_RANK = { ok: 0, nolldp: 1, unexpected: 2, missing: 3 };
    const ICONS = ['switch', 'router', 'firewall', 'server', 'host', 'unknown'];
    const ENDPOINTS = new Set(['firewall', 'server', 'host', 'unknown']);
    const GEO = {
        nodeH: 26, charW: 6.7, padW: 34, minW: 74, maxW: 168, gapX: 10, lineGap: 14, wrap: 16,
        tierGap: 88, tierGapMax: 190, blockPad: 16, blockTop: 34, blockBottom: 16,
        podPad: 10, podGap: 24, blockGapX: 44, blockGapY: 40, margin: 20,
        // Wide: devices on one line of a row, and how far its rows may stand apart.
        wideWrap: 32, wideGapMax: 240,
        // Fit: how far apart, as shown in the window, the rows and the fabrics
        // that stand below each other are opened where the drawing is lower
        // than the window.
        fitGapMax: 240, fitBlockGapMax: 96,
    };

    const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
    const natural = (a, b) => collator.compare(a, b) || (a < b ? -1 : a > b ? 1 : 0);
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    const round = (v) => Math.round(v * 10) / 10;
    const push = (map, key, item) => { if (map.has(key)) map.get(key).push(item); else map.set(key, [item]); };
    const linkState = (value) =>
        value === 'yes' ? 'missing' : value === 'fail' ? 'unexpected' : value === 'no_lldp' ? 'nolldp' : 'ok';

    // "ew-p1-spine-01" -> "ew-p1": the name without its number and its role.
    const family = (name) => {
        const parts = String(name).split(/[-_]/);
        while (parts.length > 1 && /^\d+$/.test(parts[parts.length - 1])) parts.pop();
        if (parts.length > 1) parts.pop();
        else return '';
        return parts.join('-');
    };
    // What a set of names starts with: whole words first, then plain characters.
    const sharedPrefix = (names) => {
        if (names.length < 2) return '';
        const words = names.map((name) => String(name).split(/[-_]/));
        const lead = [];
        for (let i = 0; i < words[0].length - 1; i++) {
            const word = words[0][i].toLowerCase();
            if (!words.every((list) => i < list.length - 1 && list[i].toLowerCase() === word)) break;
            lead.push(words[0][i]);
        }
        if (lead.length) return lead.join('-');
        let chars = String(names[0]);
        names.forEach((name) => {
            let i = 0;
            while (i < chars.length && i < name.length && chars[i].toLowerCase() === name[i].toLowerCase()) i++;
            chars = chars.slice(0, i);
        });
        chars = chars.replace(/[-_]+$/, '');
        // "leaf0" of leaf01..leaf09 says nothing; a prefix has to leave something behind.
        return chars.length >= 2 && !/^\D+0*$/.test(chars) && names.every((name) => name.length > chars.length) ? chars : '';
    };

    // ---------- model ----------
    const buildModel = (data) => {
        const nodes = new Map(), edges = new Map();
        (Array.isArray(data && data.nodes) ? data.nodes : []).forEach((n) => {
            if (!n || typeof n.name !== 'string' || !n.name || nodes.has(n.name)) return;
            let icon = ICONS.includes(n.icon) ? n.icon : 'unknown';
            const layer = Number(n.layerSortPreference);
            // A device NFA manages is a switch unless a rule of the
            // configuration says otherwise; the default icon says nothing.
            // Older snapshots replaced an unreachable switch's icon with "unknown".
            const managedSwitch = n.managed === true &&
                (n.matched === false || (icon === 'unknown' && n.unreachable === true));
            const endpoint = !managedSwitch && ENDPOINTS.has(icon);
            if (!endpoint && ENDPOINTS.has(icon)) icon = 'switch';
            const group = typeof n.group === 'string' ? n.group.split('/').map((part) => part.trim()) : [];
            nodes.set(n.name, {
                name: n.name, icon, layer: Number.isFinite(layer) ? layer : 99,
                endpoint, unreachable: n.unreachable === true,
                relay: icon !== 'server' && icon !== 'host', selfLinks: [], selfState: 'ok',
                block: group[0] || '', pod: group[0] && group[1] ? group[1] : '',
                ip: n.primaryIP, model: n.model, serial: n.serial_number, version: n.version,
                href: typeof n.dcimDeviceLink === 'string' && n.dcimDeviceLink.startsWith('/') ? n.dcimDeviceLink : '',
            });
        });
        const seenSelf = new Map();
        (Array.isArray(data && data.links) ? data.links : []).forEach((l) => {
            if (!l || !nodes.has(l.srcDevice) || !nodes.has(l.tgtDevice)) return;
            const down = [l.srcPortStatus, l.tgtPortStatus].some((s) => String(s).trim().toUpperCase() === 'DOWN');
            const state = down && l.is_missing !== 'fail' ? 'missing' : linkState(l.is_missing);
            // Count a local cable once in either direction, including
            // verified and silent pairs. Never put a loop in the path graph.
            if (l.srcDevice === l.tgtDevice) {
                if ((state === 'ok' || state === 'nolldp') &&
                        (!l.srcIfName || !l.tgtIfName || l.srcIfName === l.tgtIfName)) return;
                const node = nodes.get(l.srcDevice);
                const ports = [String(l.srcIfName || '?'), String(l.tgtIfName || '?')].sort(natural);
                const key = JSON.stringify([l.srcDevice, ...ports]);
                const prior = seenSelf.get(key);
                if (!prior) {
                    const cable = { ports, state };
                    node.selfLinks.push(cable);
                    seenSelf.set(key, cable);
                } else if (STATE_RANK[state] > STATE_RANK[prior.state]) prior.state = state;
                if (STATE_RANK[state] > STATE_RANK[node.selfState]) node.selfState = state;
                return;
            }
            const a = natural(l.srcDevice, l.tgtDevice) <= 0 ? l.srcDevice : l.tgtDevice;
            const b = a === l.srcDevice ? l.tgtDevice : l.srcDevice;
            const key = a + '\u0000' + b;
            let edge = edges.get(key);
            if (!edge) { edge = { key, a, b, cables: [], state: 'ok' }; edges.set(key, edge); }
            edge.cables.push({
                state, unusable: down || l.conflict === true,
                ends: {
                    [l.srcDevice]: { port: l.srcIfName, status: l.srcPortStatus, speed: l.srcPortSpeed, shut: l.srcPortShut, sees: l.srcPortSees },
                    [l.tgtDevice]: { port: l.tgtIfName, status: l.tgtPortStatus, speed: l.tgtPortSpeed, shut: l.tgtPortShut, sees: l.tgtPortSees },
                },
            });
            if (STATE_RANK[state] > STATE_RANK[edge.state]) edge.state = state;
        });
        // Worst state drives both drawings. A single usable cable still
        // connects a pair for path tracing, even when a sibling is missing.
        const isPlanned = (edge) => edge.cables.some((c) => c.state !== 'unexpected');
        const isSwitch = (name) => !nodes.get(name).endpoint;
        const planned = new Set(), toSwitch = new Set();
        edges.forEach((edge) => {
            edge.connected = edge.cables.some((c) => !c.unusable && c.state !== 'missing');
            if (!isPlanned(edge)) return;
            [[edge.a, edge.b], [edge.b, edge.a]].forEach(([from, to]) => {
                planned.add(from);
                if (isSwitch(to)) toSwitch.add(from);
            });
        });
        // An unexpected cable between two devices the plan already places is
        // a finding, not a part of the fabric: it is drawn, but it moves no
        // row and joins no two fabrics. Where the plan says nothing about one
        // of its ends (no plan yet, a sample plan, a new switch, a plan
        // without uplinks) it is all there is to go by, and it counts.
        edges.forEach((edge) => {
            const known = isSwitch(edge.a) && isSwitch(edge.b) ? toSwitch : planned;
            edge.stray = !isPlanned(edge) && known.has(edge.a) && known.has(edge.b);
        });
        // Without a configuration file the layer numbers are name guesses.
        return { nodes, edges, inferLayers: !!data && data.layerSource === 'builtin' };
    };

    // ---------- structure ----------
    const components = (names, linked) => {
        const parent = new Map(names.map((name) => [name, name]));
        const find = (name) => {
            let at = name;
            while (parent.get(at) !== at) at = parent.get(at);
            let walk = name;
            while (parent.get(walk) !== at) { const next = parent.get(walk); parent.set(walk, at); walk = next; }
            return at;
        };
        linked.forEach((pair) => {
            const a = find(pair[0]), b = find(pair[1]);
            if (a !== b) parent.set(natural(a, b) <= 0 ? b : a, natural(a, b) <= 0 ? a : b);
        });
        const groups = new Map();
        names.forEach((name) => push(groups, find(name), name));
        return Array.from(groups.values());
    };

    // Rows from the cabling, used when the layer numbers say nothing: endpoints
    // at the bottom, the switches that serve them above, and every other
    // switch as many hops higher as it is away from those. A fabric with no
    // endpoint in sight starts from its known rail leaves, or otherwise
    // its least connected switches.
    const inferTiers = (names, adj, nodes) => {
        const isEnd = (name) => nodes.get(name).endpoint;
        const mixed = names.some(isEnd) && !names.every(isEnd);
        const dist = new Map();
        const spread = (queue, allowed) => {
            for (let i = 0; i < queue.length; i++) {
                adj.get(queue[i]).forEach((item) => {
                    if (dist.has(item.other) || !allowed(item.other)) return;
                    dist.set(item.other, dist.get(queue[i]) + 1);
                    queue.push(item.other);
                });
            }
        };
        let rest = names;
        if (mixed) {
            names.forEach((name) => { if (isEnd(name)) dist.set(name, 0); });
            // One firewall on a border does not make it an access switch.
            // A GPU inventory may cover only one rail. A known rail leaf
            // remains an access switch even without a visible endpoint.
            const railLeaves = names.filter((name) => !isEnd(name) && nodes.get(name).railLeaf);
            const access = railLeaves.length ? railLeaves : names.filter((name) => {
                if (isEnd(name)) return false;
                const ends = adj.get(name).filter((item) => isEnd(item.other)).length;
                return ends >= 2 || (ends >= 1 && ends >= 0.3 * adj.get(name).length);
            });
            access.forEach((name) => dist.set(name, 1));
            spread(access.slice(), (name) => !isEnd(name));
            rest = names.filter((name) => !dist.has(name));
        }
        const left = new Set(rest), pairs = [];
        rest.forEach((name) => adj.get(name).forEach((item) => {
            if (left.has(item.other) && natural(name, item.other) < 0) pairs.push([name, item.other]);
        }));
        components(rest, pairs).forEach((group) => {
            const inside = new Set(group);
            const degree = (name) => adj.get(name).filter((item) => inside.has(item.other)).length;
            const least = Math.min(...group.map(degree));
            // A shared core can have as few links as an access switch in a
            // dense plane. Use the rail membership supplied by v3 if known.
            const leaves = group.filter((name) => nodes.get(name).railLeaf);
            const start = leaves.length ? leaves : group.filter((name) => degree(name) <= least);
            start.forEach((name) => dist.set(name, mixed ? 1 : 0));
            spread(start.slice(), (name) => inside.has(name));
        });
        const top = Math.max(0, ...dist.values());
        return new Map(names.map((name) => [name, top - dist.get(name)]));
    };

    // Layer numbers that sit far apart, compared with the usual step between
    // layers, belong to different fabrics (1-3, 11-17, 21-25). Evenly spaced
    // numbers (10, 20, 30) are one fabric.
    const layerClusters = (tiers) => {
        const values = Array.from(new Set(tiers.values())).sort((x, y) => x - y);
        const gaps = values.slice(1).map((value, i) => value - values[i]);
        const sorted = gaps.slice().sort((x, y) => x - y);
        const usual = sorted.length ? sorted[Math.floor((sorted.length - 1) / 2)] : 0;
        const cluster = new Map();
        let at = 0;
        values.forEach((value, i) => {
            if (i && gaps[i - 1] >= 4 && gaps[i - 1] > 2 * usual) at++;
            cluster.set(value, at);
        });
        return cluster;
    };

    // Which devices are drawn together: fabrics (blocks) and, inside a fabric,
    // pods. Returns [{ label, nodes: [name], pods: [{ label, nodes: [name] }] }].
    const structure = (model, opt) => {
        const nodes = model.nodes;
        const showEndpoints = !opt || opt.showEndpoints !== false;
        const names = Array.from(nodes.keys()).filter((name) => showEndpoints || !nodes.get(name).endpoint).sort(natural);
        const flat = new Set(names.map((name) => nodes.get(name).layer)).size <= 1 && names.length > 1;
        const inferred = flat || !!model.inferLayers;
        const adj = new Map(names.map((name) => [name, []]));
        // `near` is what the rows and the fabrics are read from: every link
        // but the stray ones (buildModel). A stray cable must not shorten
        // another rail's distance to the core, nor join two fabrics. Missing
        // planned cables still say where the switches belong.
        const near = new Map(names.map((name) => [name, []]));
        model.edges.forEach((edge) => {
            if (!adj.has(edge.a) || !adj.has(edge.b)) return;
            [[edge.a, edge.b], [edge.b, edge.a]].forEach(([from, to]) => {
                const item = { other: to, n: edge.cables.length };
                if (edge.stray) item.stray = true;
                else near.get(from).push(item);
                adj.get(from).push(item);
            });
        });
        const tiers = inferred ? inferTiers(names, near, nodes) : new Map(names.map((name) => [name, nodes.get(name).layer]));
        const cluster = layerClusters(tiers);
        const clusterOf = (name) => cluster.get(tiers.get(name));
        const isSwitch = (name) => !nodes.get(name).endpoint;

        // Fabrics: an explicit group wins; otherwise devices of one layer
        // cluster that are linked to each other, endpoints included, so two
        // pods that only share their servers are still one fabric.
        const blockOf = new Map(), blocks = new Map();
        const assign = (name, key) => {
            blockOf.set(name, key);
            if (!blocks.has(key)) blocks.set(key, { key, explicit: '', nodes: [] });
            blocks.get(key).nodes.push(name);
        };
        names.forEach((name) => {
            if (!nodes.get(name).block) return;
            assign(name, 'g:' + nodes.get(name).block);
            blocks.get('g:' + nodes.get(name).block).explicit = nodes.get(name).block;
        });
        const free = names.filter((name) => !blockOf.has(name));
        const pairs = [];
        free.forEach((name) => near.get(name).forEach((item) => {
            if (!blockOf.has(item.other) && natural(name, item.other) < 0 && clusterOf(name) === clusterOf(item.other)) {
                pairs.push([name, item.other]);
            }
        }));
        const orphans = [];
        components(free, pairs).forEach((group) => {
            const switches = group.filter(isSwitch);
            if (!switches.length) { orphans.push(...group); return; }
            // Switches with no switch neighbour in their cluster share one block.
            const key = switches.length === 1 ? 'c:' + clusterOf(switches[0]) + ':single' : 'c:' + group[0];
            group.forEach((name) => assign(name, key));
        });
        // An endpoint whose switches sit in another cluster goes where most of
        // its cables go; one with no cable at all is kept with its cluster.
        orphans.forEach((name) => {
            const votes = new Map();
            (near.get(name).length ? near : adj).get(name).forEach((item) => {
                const key = blockOf.get(item.other);
                if (key && isSwitch(item.other)) votes.set(key, (votes.get(key) || 0) + item.n);
            });
            const best = Array.from(votes.entries()).sort((x, y) => y[1] - x[1] || natural(x[0], y[0]))[0];
            assign(name, best ? best[0] : 'c:' + clusterOf(name) + ':single');
        });

        const result = [];
        blocks.forEach((block) => {
            const members = block.nodes.slice().sort(natural), inside = new Set(members);
            const switches = members.filter(isSwitch);
            const switchPairs = [];
            switches.forEach((name) => near.get(name).forEach((item) => {
                if (inside.has(item.other) && isSwitch(item.other) && natural(name, item.other) < 0) {
                    switchPairs.push([name, item.other]);
                }
            }));
            const podOf = new Map();
            let pods = [];
            const take = (groups) => {
                pods = groups.map((group) => ({ label: '', nodes: group.slice() }));
                pods.forEach((pod, i) => pod.nodes.forEach((name) => podOf.set(name, i)));
            };
            const explicit = new Map();
            members.forEach((name) => { if (nodes.get(name).pod) push(explicit, nodes.get(name).pod, name); });
            if (explicit.size) {
                take(Array.from(explicit.keys()).sort(natural).map((key) => explicit.get(key)));
                pods.forEach((pod, i) => { pod.label = Array.from(explicit.keys()).sort(natural)[i]; });
            } else {
                const spans = (group) => new Set(group.map((name) => tiers.get(name))).size;
                // 1. Switch groups that have no switch link between them.
                let found = components(switches, switchPairs).filter((group) => group.length >= 2);
                if (found.length < 2) {
                    // 2. Pods under shared upper layers: take the top layers
                    //    away until what is left falls apart into pods.
                    found = [];
                    const levels = Array.from(new Set(switches.map((name) => tiers.get(name)))).sort((x, y) => x - y);
                    for (let cut = 0; cut < levels.length - 2 && found.length < 2; cut++) {
                        const rest = switches.filter((name) => tiers.get(name) > levels[cut]);
                        const keep = new Set(rest);
                        const groups = components(rest, switchPairs.filter((pair) => keep.has(pair[0]) && keep.has(pair[1])))
                            .filter((group) => group.length >= 2 && spans(group) >= 2);
                        const covered = groups.reduce((sum, group) => sum + group.length, 0);
                        if (groups.length >= 2 && covered >= 0.6 * rest.length) found = groups;
                    }
                }
                if (found.length < 2) {
                    // 3. Last resort: name families that span two or more layers.
                    const byFamily = new Map();
                    members.forEach((name) => { if (family(name)) push(byFamily, family(name), name); });
                    found = Array.from(byFamily.keys()).sort(natural).map((key) => byFamily.get(key))
                        .filter((group) => spans(group) >= 2);
                }
                if (found.length >= 2) take(found.sort((x, y) => natural(x[0], y[0])));
            }
            // An endpoint belongs to a pod when every switch it reaches in this fabric does.
            members.forEach((name) => {
                if (podOf.has(name) || isSwitch(name) || !pods.length) return;
                const reached = new Set();
                near.get(name).forEach((item) => {
                    if (inside.has(item.other) && isSwitch(item.other)) reached.add(podOf.has(item.other) ? podOf.get(item.other) : -1);
                });
                if (reached.size === 1 && !reached.has(-1)) {
                    const at = Array.from(reached)[0];
                    podOf.set(name, at);
                    pods[at].nodes.push(name);
                }
            });
            pods.forEach((pod) => {
                pod.nodes.sort(natural);
                if (!pod.label) pod.label = sharedPrefix(pod.nodes.filter(isSwitch));
            });
            // A label has to tell the pods apart; otherwise they are numbered.
            const seen = new Map();
            pods.forEach((pod) => seen.set(pod.label.toLowerCase(), (seen.get(pod.label.toLowerCase()) || 0) + 1));
            if (!explicit.size) {
                let number = 0;
                pods.forEach((pod) => {
                    if (!pod.label || seen.get(pod.label.toLowerCase()) > 1) pod.label = 'pod ' + (++number);
                });
            }
            let label = block.explicit;
            if (!label) {
                label = sharedPrefix(switches.length ? switches : members);
                // Without one shared prefix, the commonest first word names a
                // fabric only when it is not made of pods.
                if (!label && switches.length && !pods.length) {
                    const first = new Map();
                    switches.forEach((name) => {
                        const word = name.split(/[-_]/)[0];
                        if (word !== name) first.set(word, (first.get(word) || 0) + 1);
                    });
                    const best = Array.from(first.entries()).sort((x, y) => y[1] - x[1] || natural(x[0], y[0]))[0];
                    if (best && best[1] >= 0.6 * switches.length) label = best[0];
                }
                // Naming the fabric after one of its pods would mislabel the others.
                if (pods.some((pod) => pod.label.toLowerCase() === label.toLowerCase())) label = '';
            }
            result.push({
                label, nodes: members, pods, podOf, tiers,
                order: Math.min(...members.map((name) => tiers.get(name))),
            });
        });
        result.sort((x, y) => x.order - y.order || natural(x.nodes[0], y.nodes[0]));
        return { blocks: result, adj, tiers, names, inferred };
    };

    // ---------- geometry ----------
    // Devices on one line of a wrapped row. An even number, so that two
    // switches numbered as a pair (17 and 18) are not split over two lines.
    const perLine = (count, lines) => {
        const per = Math.ceil(count / lines);
        return lines > 1 && per % 2 ? per + 1 : per;
    };
    // One fabric. From top to bottom: the shared layers above the pods, the
    // pods (side by side, wrapped into rows when there are many), then the
    // shared layers at or below them. Without pods it is one row per layer.
    // `open` (1 or more) opens its rows for a window that is taller than the
    // drawing, see layout(); `podRows` is the wrapping an earlier call chose.
    const layoutBlock = (block, model, adj, geo, view, open, podRows) => {
        const G = geo, tiers = block.tiers, podOf = block.podOf, nodes = model.nodes;
        const longest = block.nodes.reduce((max, name) => Math.max(max, name.length), 0);
        const nodeW = clamp(Math.round(longest * G.charW + G.padW), G.minW, G.maxW);
        const dims = (count) => {
            if (!count) return { lines: 0, per: 0, w: 0 };
            const lines = Math.ceil(count / G.wrap), per = perLine(count, lines);
            return { lines, per, w: per * nodeW + (per - 1) * G.gapX };
        };
        const height = (lines) => (lines ? lines * G.nodeH + (lines - 1) * G.lineGap : 0);
        const pods = block.pods.map((pod) => ({ label: pod.label, rows: new Map(), w: 0 }));
        const shared = new Map();
        block.nodes.forEach((name) => {
            if (podOf.has(name)) push(pods[podOf.get(name)].rows, tiers.get(name), name);
            else push(shared, tiers.get(name), name);
        });
        pods.forEach((pod) => {
            pod.w = Math.max(...Array.from(pod.rows.values()).map((list) => dims(list.length).w)) + 2 * G.podPad;
        });
        const podLevels = Array.from(new Set(pods.flatMap((pod) => Array.from(pod.rows.keys())))).sort((x, y) => x - y);
        const sharedLevels = Array.from(shared.keys()).sort((x, y) => x - y);
        const above = pods.length ? sharedLevels.filter((tier) => tier < podLevels[0]) : sharedLevels;
        const below = pods.length ? sharedLevels.filter((tier) => tier >= podLevels[0]) : [];

        // Links between two sets of devices: a dense mesh gets more height.
        const inside = new Set(block.nodes);
        const density = (upper, lower) => {
            const up = new Set(upper), low = new Set(lower);
            let links = 0;
            up.forEach((name) => adj.get(name).forEach((item) => { if (low.has(item.other) && inside.has(item.other)) links++; }));
            return links;
        };
        const gapFor = (links) => clamp(G.tierGap + Math.max(0, links - 24) * 0.42, G.tierGap, G.tierGapMax);
        const opened = (gap, by) => (by > 1 ? Math.max(gap, Math.min(gap * by, G.fitGapMax)) : gap);

        // A plan for a number of pod rows: its bands and its size.
        const plan = (podRows, by) => {
            const bands = [];
            above.forEach((tier) => bands.push({ shared: shared.get(tier) }));
            const per = Math.ceil(pods.length / Math.max(1, podRows));
            for (let at = 0; at < pods.length; at += per) bands.push({ pods: pods.slice(at, at + per) });
            below.forEach((tier) => bands.push({ shared: shared.get(tier) }));
            let w = block.label.length * 9 + 10, h = 0;
            bands.forEach((band, i) => {
                if (band.shared) {
                    band.w = dims(band.shared.length).w;
                    band.h = height(dims(band.shared.length).lines);
                    band.first = band.last = band.shared;
                } else {
                    band.levels = podLevels.filter((tier) => band.pods.some((pod) => pod.rows.has(tier)));
                    band.w = band.pods.reduce((sum, pod) => sum + pod.w, 0) + (band.pods.length - 1) * G.podGap;
                    band.rowH = band.levels.map((tier) => height(
                        Math.max(...band.pods.map((pod) => dims((pod.rows.get(tier) || []).length).lines))));
                    band.gaps = band.levels.slice(1).map((tier, k) => opened(gapFor(Math.max(...band.pods.map(
                        (pod) => density(pod.rows.get(band.levels[k]) || [], pod.rows.get(tier) || [])))), by));
                    band.h = band.rowH.reduce((sum, v) => sum + v, 0) + band.gaps.reduce((sum, v) => sum + v, 0) + 24 + 10;
                    band.first = band.pods.flatMap((pod) => pod.rows.get(band.levels[0]) || []);
                    band.last = band.pods.flatMap((pod) => pod.rows.get(band.levels[band.levels.length - 1]) || []);
                }
                band.gapAfter = i < bands.length - 1 ? 0 : 0;
                w = Math.max(w, band.w);
                h += band.h;
            });
            bands.forEach((band, i) => {
                if (i === bands.length - 1) return;
                band.gapAfter = opened(gapFor(density(band.last, bands[i + 1].first)), by);
                h += band.gapAfter;
            });
            return { bands, w, h };
        };
        // The wrapping is chosen for the rows as they are before they are opened.
        let best = plan(podRows || 1, 1), chosen = podRows || 1;
        if (!podRows && pods.length >= 4) {
            const fit = (p) => Math.min(view.w / (p.w + 2 * G.blockPad), view.h / (p.h + G.blockTop + G.blockBottom));
            for (let rows = 2; rows <= Math.min(pods.length, 8); rows++) {
                const next = plan(rows, 1);
                if (fit(next) > fit(best) + 1e-9) { best = next; chosen = rows; }
            }
        }
        if (open > 1) best = plan(chosen, open);

        const pos = new Map(), slots = [], frames = [];
        const place = (list, x0, width, top) => {
            const d = dims(list.length);
            list.forEach((name, i) => {
                const line = Math.floor(i / d.per), col = i % d.per;
                const inLine = Math.min(d.per, list.length - line * d.per);
                const lineW = inLine * nodeW + (inLine - 1) * G.gapX;
                pos.set(name, {
                    x: x0 + (width - lineW) / 2 + col * (nodeW + G.gapX) + nodeW / 2,
                    y: top + line * (G.nodeH + G.lineGap) + G.nodeH / 2, w: nodeW, h: G.nodeH,
                });
            });
            slots.push({ list });
        };
        const innerW = best.w;
        let y = G.blockTop;
        best.bands.forEach((band) => {
            if (band.shared) {
                place(band.shared, G.blockPad, innerW, y);
            } else {
                let px = G.blockPad + (innerW - band.w) / 2;
                const top = y + 24;
                band.pods.forEach((pod) => {
                    let rowTop = top, first = null, last = top;
                    band.levels.forEach((tier, k) => {
                        if (pod.rows.has(tier)) {
                            place(pod.rows.get(tier), px + G.podPad, pod.w - 2 * G.podPad, rowTop);
                            if (first === null) first = rowTop;
                            last = rowTop + height(dims(pod.rows.get(tier).length).lines);
                        }
                        rowTop += band.rowH[k] + (band.gaps[k] || 0);
                    });
                    frames.push({ label: pod.label, x: px, y: first - 24, w: pod.w, h: last - first + 24 + 10 });
                    px += pod.w + G.podGap;
                });
            }
            y += band.h + band.gapAfter;
        });
        settle(slots, pos, adj, nodes);
        return { w: innerW + 2 * G.blockPad, h: y + G.blockBottom, pos, label: block.label, pods: frames,
                 podRows: chosen };
    };

    // Endpoints sit under (or over) the switches they are cabled to; the
    // switches keep their name order, which is what people look for.
    const settle = (slots, pos, adj, nodes) => {
        slots.forEach((slot) => {
            const movable = slot.list.filter((name) => nodes.get(name).endpoint);
            if (movable.length < 2) return;
            const own = new Set(slot.list), pull = new Map();
            movable.forEach((name) => {
                let sum = 0, weight = 0;
                adj.get(name).forEach((item) => {
                    const p = pos.get(item.other);
                    if (!p || own.has(item.other)) return;
                    sum += p.x * item.n;
                    weight += item.n;
                });
                pull.set(name, weight ? sum / weight : Infinity);
            });
            const ordered = movable.slice().sort((a, b) => pull.get(a) - pull.get(b) || natural(a, b));
            let at = 0;
            const next = slot.list.map((name) => (nodes.get(name).endpoint ? ordered[at++] : name));
            const places = slot.list.map((name) => pos.get(name));
            next.forEach((name, i) => pos.set(name, places[i]));
        });
    };

    // The drawing for a window of any width. The fabrics stand side by side
    // on one set of rows: counted from the bottom, a row holds the same kind
    // of device in every fabric (the servers, the switches that serve them,
    // the switches above those, ...), so the hierarchy reads across the whole
    // drawing and a fabric with more layers rises above the others. The rows
    // are spread over the height of the window, as far apart as it allows.
    const layoutWide = (built, model, G, viewH) => {
        const nodes = model.nodes, adj = built.adj;
        const height = (lines) => (lines ? lines * G.nodeH + (lines - 1) * G.lineGap : 0);
        const dims = (count, nodeW) => {
            if (!count) return { lines: 0, per: 0, w: 0 };
            const lines = Math.ceil(count / G.wideWrap), per = perLine(count, lines);
            return { lines, per, w: per * nodeW + (per - 1) * G.gapX };
        };
        // Each fabric: its rows from top to bottom, as the fitted drawing
        // has them (shared layers above the pods, the pods, shared layers
        // at or below them), and how wide it has to be.
        const plans = built.blocks.map((block) => {
            const tiers = block.tiers, podOf = block.podOf;
            const longest = block.nodes.reduce((max, name) => Math.max(max, name.length), 0);
            const nodeW = clamp(Math.round(longest * G.charW + G.padW), G.minW, G.maxW);
            const pods = block.pods.map((pod) => ({ label: pod.label, rows: new Map(), w: 0 }));
            const shared = new Map();
            block.nodes.forEach((name) => {
                if (podOf.has(name)) push(pods[podOf.get(name)].rows, tiers.get(name), name);
                else push(shared, tiers.get(name), name);
            });
            pods.forEach((pod) => {
                pod.w = Math.max(...Array.from(pod.rows.values()).map((list) => dims(list.length, nodeW).w)) + 2 * G.podPad;
            });
            const podLevels = Array.from(new Set(pods.flatMap((pod) => Array.from(pod.rows.keys())))).sort((x, y) => x - y);
            const sharedLevels = Array.from(shared.keys()).sort((x, y) => x - y);
            const rows = [];
            sharedLevels.filter((tier) => !pods.length || tier < podLevels[0])
                .forEach((tier) => rows.push({ shared: shared.get(tier) }));
            podLevels.forEach((tier) => rows.push({ pods: pods.map((pod) => pod.rows.get(tier) || []) }));
            sharedLevels.filter((tier) => pods.length && tier >= podLevels[0])
                .forEach((tier) => rows.push({ shared: shared.get(tier) }));
            // The bottom row is row 0 where it holds the endpoints; a fabric
            // without any starts one row up, beside the switches of the others.
            const last = rows[rows.length - 1], lowest = last.shared || last.pods.flat();
            const base = lowest.filter((name) => nodes.get(name).endpoint).length * 2 >= lowest.length ? 0 : 1;
            rows.forEach((row, i) => {
                row.rank = rows.length - 1 - i + base;
                row.lines = row.shared ? dims(row.shared.length, nodeW).lines
                    : Math.max(...row.pods.map((list) => dims(list.length, nodeW).lines));
            });
            const podsW = pods.reduce((sum, pod) => sum + pod.w, 0) + Math.max(0, pods.length - 1) * G.podGap;
            const inner = Math.max(block.label.length * 9 + 10, podsW,
                ...rows.filter((row) => row.shared).map((row) => dims(row.shared.length, nodeW).w));
            return { block, nodeW, pods, podsW, rows, inner, w: inner + 2 * G.blockPad };
        });

        // The rows of the drawing, the top one first, and where each begins.
        const lines = new Map();
        plans.forEach((plan) => plan.rows.forEach((row) => lines.set(row.rank, Math.max(lines.get(row.rank) || 0, row.lines))));
        const ranks = Array.from(lines.keys()).sort((x, y) => y - x);
        const anyPods = plans.some((plan) => plan.pods.length);
        const chrome = 2 * G.margin + G.blockTop + G.blockBottom + (anyPods ? 34 : 0);
        const used = ranks.reduce((sum, rank) => sum + height(lines.get(rank)), 0);
        const gap = ranks.length > 1
            ? clamp((viewH - chrome - used) / (ranks.length - 1), G.tierGap, G.wideGapMax) : 0;
        const top = new Map();
        let y = G.margin + G.blockTop + (anyPods ? 24 : 0);
        ranks.forEach((rank) => { top.set(rank, y); y += height(lines.get(rank)) + gap; });

        const out = { pos: new Map(), frames: [], size: { w: 0, h: 0 }, blocks: built.blocks, adj,
                      inferred: built.inferred };
        const slots = [];
        const place = (list, x0, width, rowTop, nodeW) => {
            const d = dims(list.length, nodeW);
            list.forEach((name, i) => {
                const line = Math.floor(i / d.per), col = i % d.per;
                const inLine = Math.min(d.per, list.length - line * d.per);
                const lineW = inLine * nodeW + (inLine - 1) * G.gapX;
                out.pos.set(name, {
                    x: x0 + (width - lineW) / 2 + col * (nodeW + G.gapX) + nodeW / 2,
                    y: rowTop + line * (G.nodeH + G.lineGap) + G.nodeH / 2, w: nodeW, h: G.nodeH,
                });
            });
            if (list.length) slots.push({ list });
            return rowTop + height(d.lines);
        };
        let x = G.margin, bottom = 0, tallest = 0;
        plans.forEach((plan) => {
            // What is shown first: the fabric with the most rows, in the middle of the window.
            if (plan.rows.length > tallest) { tallest = plan.rows.length; out.focus = x + plan.w / 2; }
            const left = x + G.blockPad;
            let px = left + (plan.inner - plan.podsW) / 2;
            const podAt = plan.pods.map((pod) => { const at = px; px += pod.w + G.podGap; return at; });
            const spans = plan.pods.map(() => ({ top: Infinity, bottom: -Infinity }));
            let first = Infinity, low = -Infinity;
            plan.rows.forEach((row, i) => {
                const rowTop = top.get(row.rank);
                if (row.shared) {
                    low = Math.max(low, place(row.shared, left, plan.inner, rowTop, plan.nodeW));
                    first = Math.min(first, rowTop);
                    return;
                }
                row.pods.forEach((list, at) => {
                    if (!list.length) return;
                    const end = place(list, podAt[at] + G.podPad, plan.pods[at].w - 2 * G.podPad, rowTop, plan.nodeW);
                    spans[at].top = Math.min(spans[at].top, rowTop);
                    spans[at].bottom = Math.max(spans[at].bottom, end);
                    // The frame of a pod stands 24 above its first row and 10 below its last.
                    first = Math.min(first, rowTop - 24);
                    low = Math.max(low, end + 10);
                });
            });
            const frame = { kind: 'block', label: plan.block.label, x, y: first - G.blockTop, w: plan.w,
                            h: low + G.blockBottom - (first - G.blockTop) };
            out.frames.push(frame);
            plan.pods.forEach((pod, at) => out.frames.push({
                kind: 'pod', label: pod.label, x: podAt[at], y: spans[at].top - 24, w: pod.w,
                h: spans[at].bottom - spans[at].top + 24 + 10 }));
            bottom = Math.max(bottom, frame.y + frame.h);
            x += plan.w + G.blockGapX;
        });
        settle(slots, out.pos, adj, nodes);
        if (plans.length) out.size = { w: x - G.blockGapX + G.margin, h: bottom + G.margin };
        return out;
    };

    // How far a fitted drawing is enlarged or reduced for its window.
    const FIT_ZOOM = { min: 0.05, max: 1.6 };

    // Places every shown device. The fabrics keep their order and wrap into
    // rows; the wrapping that lets the drawing be shown largest wins. With
    // opt.wide the width of the window does not count (layoutWide).
    const layout = (model, opt) => {
        const G = Object.assign({}, GEO, opt && opt.geo);
        const viewW = Math.max(320, (opt && opt.viewW) || 1400), viewH = Math.max(240, (opt && opt.viewH) || 800);
        const built = structure(model, opt);
        if (opt && opt.wide) return layoutWide(built, model, G, viewH);
        const view = { w: viewW, h: viewH };
        const list = built.blocks.map((block) => layoutBlock(block, model, built.adj, G, view));
        const out = { pos: new Map(), frames: [], size: { w: 0, h: 0 }, blocks: built.blocks, adj: built.adj,
                      inferred: built.inferred };
        if (!list.length) return out;
        // The fabrics in rows: bit i of `mask` starts a new row after fabric i.
        const arrange = (blocks, mask, open, gapYMax) => {
            const gapY = open > 1 ? Math.max(G.blockGapY, Math.min(G.blockGapY * open, gapYMax)) : G.blockGapY;
            const rows = [[]];
            blocks.forEach((block, i) => {
                rows[rows.length - 1].push(block);
                if (i < blocks.length - 1 && (mask & (1 << i))) rows.push([]);
            });
            const sizes = rows.map((row) => ({
                w: row.reduce((sum, b) => sum + b.w, 0) + (row.length - 1) * G.blockGapX,
                h: Math.max(...row.map((b) => b.h)),
            }));
            const w = Math.max(...sizes.map((s) => s.w)) + 2 * G.margin;
            const h = sizes.reduce((sum, s) => sum + s.h, 0) + (rows.length - 1) * gapY + 2 * G.margin;
            return { rows, sizes, w, h, gapY, mask };
        };
        let best = null;
        const tries = list.length > 12 ? 1 : 1 << (list.length - 1);
        for (let mask = 0; mask < tries; mask++) {
            const next = arrange(list, mask, 1);
            next.scale = Math.min(viewW / next.w, viewH / next.h);
            if (!best || next.scale > best.scale + 1e-9) best = next;
        }
        // A drawing that is lower than the window, at the size its width lets
        // it be shown in, opens its rows until it is as tall: the links get
        // the room, and no band of the window stays empty above and below it.
        // Its width, and so its size, stay. fitGapMax is a distance in the
        // window, so a drawing that is shown small opens its rows further.
        const shown = clamp(best.scale, FIT_ZOOM.min, FIT_ZOOM.max);
        const room = viewH / shown;
        if (best.h < room - 0.5) {
            const O = Object.assign({}, G, { fitGapMax: G.fitGapMax / shown });
            const gapYMax = G.fitBlockGapMax / shown;
            const at = (open) => arrange(built.blocks.map((block, i) =>
                layoutBlock(block, model, built.adj, O, view, open, list[i].podRows)), best.mask, open, gapYMax);
            let low = 1, high = Math.max(O.fitGapMax / G.tierGap, gapYMax / G.blockGapY, 1);
            let kept = at(high);
            if (kept.h > room) {
                kept = best;
                for (let i = 0; i < 12; i++) {
                    const mid = (low + high) / 2, next = at(mid);
                    if (next.h <= room) { low = mid; kept = next; } else high = mid;
                }
            }
            best = kept;
        }
        out.size = { w: best.w, h: best.h };
        let y = G.margin;
        best.rows.forEach((row, r) => {
            let x = (best.w - best.sizes[r].w) / 2;
            row.forEach((block) => {
                out.frames.push({ kind: 'block', label: block.label, x, y, w: block.w, h: block.h });
                block.pods.forEach((pod) => out.frames.push({
                    kind: 'pod', label: pod.label, x: x + pod.x, y: y + pod.y, w: pod.w, h: pod.h }));
                block.pos.forEach((p, name) => out.pos.set(name, { x: x + p.x, y: y + p.y, w: p.w, h: p.h }));
                x += block.w + G.blockGapX;
            });
            y += best.sizes[r].h + best.gapY;
        });
        return out;
    };

    // The curve between two placed devices and the device it starts from.
    const edgePath = (pos, aName, bName) => {
        const A = pos.get(aName), B = pos.get(bName);
        if (Math.abs(A.y - B.y) < 2) {
            // Same row: an arc over the row; neighbours get a short bridge.
            const L = A.x <= B.x ? A : B, R = L === A ? B : A;
            const near = (R.x - R.w / 2) - (L.x + L.w / 2) <= 44;
            const x1 = near ? L.x + L.w / 2 - Math.min(14, L.w / 4) : L.x;
            const x2 = near ? R.x - R.w / 2 + Math.min(14, R.w / 4) : R.x;
            const lift = near ? 14 : Math.min(54, 16 + (R.x - L.x) * 0.05), y = A.y - A.h / 2;
            return {
                d: 'M' + round(x1) + ',' + round(y) + ' Q' + round((x1 + x2) / 2) + ',' + round(y - 2 * lift)
                    + ' ' + round(x2) + ',' + round(y),
                start: L === A ? aName : bName,
            };
        }
        const top = A.y < B.y ? A : B, bot = top === A ? B : A;
        const lean = (from, to) => from.x + clamp((to.x - from.x) / 520, -1, 1) * (from.w / 2 - 9);
        const x1 = lean(bot, top), y1 = bot.y - bot.h / 2, x2 = lean(top, bot), y2 = top.y + top.h / 2;
        const k = Math.min(60, Math.abs(y1 - y2) * 0.3);
        return {
            d: 'M' + round(x1) + ',' + round(y1) + ' C' + round(x1) + ',' + round(y1 - k) + ' '
                + round(x2) + ',' + round(y2 + k) + ' ' + round(x2) + ',' + round(y2),
            start: bot === A ? aName : bName,
        };
    };

    // How much a w x h drawing is enlarged for a PNG: twice, for sharp text,
    // but never past what a browser canvas can hold.
    const exportScale = (w, h) => {
        if (!(w > 0) || !(h > 0)) return 1;
        return Math.max(0.25, Math.min(2, 12000 / Math.max(w, h), Math.sqrt(60e6 / (w * h))));
    };
    // How a drawing of this size is first shown in a window: { x, y, k }.
    // Fitted, all of it is in the window. Wide, it has the size it reads
    // best at: the size it is drawn in, or a little smaller where that
    // brings its whole height into the window. What does not fit is to the
    // left and right, and is reached by dragging.
    const WIDE_ZOOM = { min: 0.8, max: 1 };
    const viewFor = (size, box, wide, focus) => {
        if (!(size.w > 0) || !(size.h > 0) || !(box.w > 0) || !(box.h > 0)) return { x: 0, y: 0, k: 1 };
        const k = wide ? clamp(box.h / size.h, WIDE_ZOOM.min, WIDE_ZOOM.max)
            : clamp(Math.min(box.w / size.w, box.h / size.h), FIT_ZOOM.min, FIT_ZOOM.max);
        const room = box.w - size.w * k;
        return {
            // Centred where it fits. A wide drawing that does not is shown
            // with `focus` (an x of the drawing) in the middle of the window,
            // as far as its edges allow; without one, from its left edge.
            x: wide && room < 0 ? clamp(box.w / 2 - (focus > 0 ? focus : 0) * k, room, 0) : room / 2,
            y: Math.max(0, (box.h - size.h * k) / 2),
            k,
        };
    };

    // "nfa-topology-2026-11-30_09-50.svg", on the clock of whoever saves it.
    const exportName = (date, extension) => {
        const pad = (number) => String(number).padStart(2, '0');
        return 'nfa-topology-' + date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate())
            + '_' + pad(date.getHours()) + '-' + pad(date.getMinutes()) + '.' + extension;
    };

    return { GEO, STATES, STATE_RANK, ICONS, ENDPOINTS, natural, clamp, round, family, sharedPrefix,
             buildModel, structure, layout, edgePath, viewFor, exportScale, exportName };
});
