/* Topology v2: what is lit, what is under the pointer and how the drawing is
 * moved. Pure functions, no DOM and no network, so the page (v2.html) and the
 * tests run the same code.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(require('./v2-layout.js'));
    else root.TopologyV2Scene = factory(root.TopologyV2Layout);
})(typeof self !== 'undefined' ? self : this, function (L) {
    'use strict';

    const clamp = L.clamp, RANK = L.STATE_RANK;
    const LABEL = { ok: 'Normal', missing: 'Missing', nolldp: 'No LLDP', unexpected: 'Unexpected' };
    const WORD = { ok: 'normal', missing: 'missing', nolldp: 'no LLDP', unexpected: 'unexpected' };
    const WORST_FIRST = Object.keys(LABEL).sort((x, y) => RANK[y] - RANK[x]);

    // ---------- names ----------
    // A name that does not fit its box loses its middle: what tells devices
    // apart is mostly the number at the end, sometimes the start.
    const cut = (name, room, head) => {
        if (name.length <= room) return name;
        const front = head > 0 ? head : Math.ceil((room - 1) / 2);
        return name.slice(0, front) + '…' + name.slice(name.length - Math.max(0, room - 1 - front));
    };
    // The labels of all devices, `room(name)` characters each. Where the cut
    // took away the one part two names differ in (leaf01.pod1.dc1.example.net
    // and leaf01.pod2...), another place to cut is looked for.
    const labels = (names, room) => {
        const out = new Map(), alike = new Map();
        names.forEach((name) => {
            const label = cut(name, room(name));
            out.set(name, label);
            if (label === name) return;
            if (alike.has(label)) alike.get(label).push(name); else alike.set(label, [name]);
        });
        alike.forEach((group) => {
            if (group.length < 2) return;
            const size = room(group[0]);
            let best = null, most = 1;
            for (let head = size - 1; head > 0; head--) {
                const tried = group.map((name) => cut(name, size, head)), kinds = new Set(tried).size;
                if (kinds > most) { best = tried; most = kinds; }
            }
            if (best) group.forEach((name, i) => out.set(name, best[i]));
        });
        return out;
    };

    // ---------- the graph that is shown ----------
    // `shown(name)` says whether a device is drawn (EndPoint hides servers).
    const graph = (model, shown) => {
        const adj = new Map();
        model.nodes.forEach((node, name) => { if (!shown || shown(name)) adj.set(name, []); });
        model.edges.forEach((edge) => {
            if (!adj.has(edge.a) || !adj.has(edge.b)) return;
            adj.get(edge.a).push({ edge, other: edge.b });
            adj.get(edge.b).push({ edge, other: edge.a });
        });
        return adj;
    };
    // Silence toward a server, host or firewall is no problem (many never
    // speak LLDP); between two switches it is. The rule of the problem list
    // (map-tools.js) and of Topology v3.
    const isProblem = (nodes, edge, cable) => cable.state !== 'ok'
        && (cable.state !== 'nolldp' || !(nodes.get(edge.a).endpoint || nodes.get(edge.b).endpoint));
    // The state a link is drawn as a problem in, '' for one that is none.
    const problemState = (nodes, edge) => edge.cables.reduce((worst, cable) => (
        isProblem(nodes, edge, cable) && (!worst || RANK[cable.state] > RANK[worst]) ? cable.state : worst), '');
    // What is wrong with the cabling of one device, over the links shown.
    const wiring = (nodes, adj, name) => {
        const node = nodes.get(name), out = { problems: 0, worst: '', unread: 0, unreachable: !!node && node.unreachable };
        // A server says nothing itself: with its switch not read, nobody looked at the cable.
        const looked = (end) => { const at = nodes.get(end); return !!at && !at.endpoint && !at.unreachable; };
        const count = (state) => {
            out.problems += 1;
            if (!out.worst || RANK[state] > RANK[out.worst]) out.worst = state;
        };
        (adj.get(name) || []).forEach(({ edge }) => edge.cables.forEach((cable) => {
            if (cable.state === 'missing' && !looked(edge.a) && !looked(edge.b)) out.unread += 1;
            else if (isProblem(nodes, edge, cable)) count(cable.state);
        }));
        (node ? node.selfLinks : []).forEach((loop) => {
            if (loop.state !== 'ok' && !(loop.state === 'nolldp' && node.endpoint)) count(loop.state);
        });
        out.missing = out.worst === 'missing';
        return out;
    };
    const counts = (nodes, adj) => {
        const out = { ok: 0, missing: 0, nolldp: 0, unexpected: 0 };
        adj.forEach((items, name) => {
            items.forEach(({ edge }) => { if (edge.a === name) edge.cables.forEach((cable) => { out[cable.state] += 1; }); });
            nodes.get(name).selfLinks.forEach((loop) => { out[loop.state] += 1; });
        });
        return out;
    };
    // "1 link · Missing", "4 links · Normal", "2 cables: 1 missing, 1 normal"
    const cableText = (cables) => {
        const found = WORST_FIRST.map((state) => [state, cables.filter((cable) => cable.state === state).length]).filter(([, n]) => n);
        return found.length < 2 ? cables.length + (cables.length === 1 ? ' link' : ' links') + (found.length ? ' · ' + LABEL[found[0][0]] : '')
            : cables.length + ' cables: ' + found.map(([state, n]) => n + ' ' + WORD[state]).join(', ');
    };

    // Whether two scans give the same drawing. The generator writes the links
    // in the order it met them, which differs from run to run, so they are
    // compared pair by pair and not as text.
    const sameEnd = (x, y) => !!x && !!y && ['port', 'status', 'speed', 'shut', 'sees'].every((key) => x[key] === y[key]);
    const sameCable = (x, y, edge) => x.state === y.state && x.unusable === y.unusable
        && sameEnd(x.ends[edge.a], y.ends[edge.a]) && sameEnd(x.ends[edge.b], y.ends[edge.b]);
    const NODE_KEYS = ['icon', 'layer', 'endpoint', 'unreachable', 'block', 'pod', 'ip', 'model', 'serial', 'version', 'href'];
    const sameMap = (one, two) => {
        if (one.nodes.size !== two.nodes.size || one.edges.size !== two.edges.size || one.inferLayers !== two.inferLayers) return false;
        const loops = (node) => node.selfLinks.map((loop) => loop.ports.join('\u0000') + '\u0000' + loop.state).sort().join('\u0001');
        for (const [name, node] of one.nodes) {
            const other = two.nodes.get(name);
            if (!other || NODE_KEYS.some((key) => node[key] !== other[key])) return false;
            if ((node.selfLinks.length || other.selfLinks.length) && loops(node) !== loops(other)) return false;
        }
        for (const [key, edge] of one.edges) {
            const other = two.edges.get(key);
            if (!other || edge.stray !== other.stray || edge.cables.length !== other.cables.length) return false;
            if (edge.cables.length === 1) {
                if (!sameCable(edge.cables[0], other.cables[0], edge)) return false;
                continue;
            }
            const rest = other.cables.slice();
            for (const cable of edge.cables) {
                const at = rest.findIndex((item) => sameCable(cable, item, edge));
                if (at < 0) return false;
                rest.splice(at, 1);
            }
        }
        return true;
    };

    // ---------- path trace ----------
    // All shortest paths between two devices over links that are not missing.
    // A server or host ends a path, it never carries one.
    const tracePaths = (nodes, adj, src, dst) => {
        if (src === dst || !adj.has(src) || !adj.has(dst)) return null;
        const allowed = (name) => name === src || name === dst || nodes.get(name).relay;
        const usable = (edge) => edge.connected && allowed(edge.a) && allowed(edge.b);
        const reach = (from) => {
            const dist = new Map([[from, 0]]), queue = [from];
            for (let i = 0; i < queue.length; i++) {
                adj.get(queue[i]).forEach((item) => {
                    if (!usable(item.edge) || dist.has(item.other)) return;
                    dist.set(item.other, dist.get(queue[i]) + 1);
                    queue.push(item.other);
                });
            }
            return dist;
        };
        const fromSrc = reach(src), toDst = reach(dst);
        if (!fromSrc.has(dst)) return null;
        // `edges` holds the device each link is left from.
        const hops = fromSrc.get(dst), edges = new Map(), on = new Set([src, dst]);
        fromSrc.forEach((far, from) => {
            if (far >= hops || !toDst.has(from) || far + toDst.get(from) !== hops) return;
            adj.get(from).forEach(({ edge, other }) => {
                if (!usable(edge) || !toDst.has(other) || far + 1 + toDst.get(other) !== hops) return;
                edges.set(edge.key, from);
                on.add(from);
                on.add(other);
            });
        });
        const ways = new Map([[src, 1]]);
        Array.from(on).sort((x, y) => fromSrc.get(x) - fromSrc.get(y)).forEach((name) => {
            adj.get(name).forEach((item) => {
                if (edges.get(item.edge.key) === name) ways.set(item.other, (ways.get(item.other) || 0) + (ways.get(name) || 0));
            });
        });
        const sample = [src];
        while (sample[sample.length - 1] !== dst && sample.length <= hops + 1) {
            const at = sample[sample.length - 1], next = adj.get(at).find((item) => edges.get(item.edge.key) === at);
            if (!next) break;
            sample.push(next.other);
        }
        return { hops, count: ways.get(dst) || 0, edges, nodes: on, sample };
    };

    // ---------- what is lit ----------
    // The devices and links the selection (or, without one, the pointer) is
    // about; null when nothing is, and the whole drawing stands as it is.
    // `seen(edge)` leaves out what a filter hides around a device. A link or
    // a path that was asked for by itself is always lit.
    const focus = ({ nodes, edges, adj, sel, hover, seen }) => {
        const near = (name) => {
            const out = { nodes: new Set([name]), edges: new Set() };
            adj.get(name).forEach((item) => {
                if (seen && !seen(item.edge)) return;
                out.nodes.add(item.other);
                out.edges.add(item.edge.key);
            });
            return out;
        };
        const drawn = (key) => { const edge = edges.get(key); return !!edge && adj.has(edge.a) && adj.has(edge.b); };
        const of = (at) => {
            if (at.type === 'node' && adj.has(at.name)) return near(at.name);
            if (at.type === 'edge' && drawn(at.key)) return { nodes: new Set([edges.get(at.key).a, edges.get(at.key).b]), edges: new Set([at.key]) };
            return null;
        };
        if (!sel) return hover ? of(hover) : null;
        if (sel.type === 'path') return sel.trace ? { nodes: new Set(sel.trace.nodes), edges: new Set(sel.trace.edges.keys()) }
            : { nodes: new Set([sel.name, sel.to].filter((name) => adj.has(name))), edges: new Set() };
        if (sel.type === 'search') return { nodes: new Set(sel.names.filter((name) => adj.has(name))), edges: new Set() };
        if (sel.type === 'state') {
            const out = { nodes: new Set(), edges: new Set() };
            adj.forEach((items, name) => {
                if (nodes.get(name).selfLinks.some((loop) => loop.state === sel.state)) out.nodes.add(name);
                items.forEach(({ edge, other }) => {
                    if (edge.a !== name || !edge.cables.some((cable) => cable.state === sel.state)) return;
                    out.edges.add(edge.key);
                    out.nodes.add(name);
                    out.nodes.add(other);
                });
            });
            return out;
        }
        return of(sel);
    };

    // ---------- the still links ----------
    // Twenty thousand links as a few hundred long paths: an element per link
    // costs more than its line. Two links that share a device never share a
    // path, because lines of one path do not add up where they meet, and the
    // bright bundle at a switch is what shows that it has many links.
    // `kind(edge)` is the class of a link, '' for one that is drawn elsewhere.
    const bundles = (edges, kind) => {
        const next = new Map(), out = new Map();
        edges.forEach((edge) => {
            const cls = kind(edge);
            if (!cls) return;
            const turn = Math.max(next.get(edge.a) || 0, next.get(edge.b) || 0), key = cls + ' ' + turn;
            next.set(edge.a, turn + 1);
            next.set(edge.b, turn + 1);
            if (out.has(key)) out.get(key).d.push(edge.d); else out.set(key, { cls, d: [edge.d] });
        });
        return Array.from(out.values()).map(({ cls, d }) => ({ cls, d: d.join('') }));
    };

    // ---------- what is under the pointer ----------
    // The numbers of a path of L.edgePath: a curve between two rows (8) or an
    // arc over one row (6).
    const numbers = (d) => d.match(/-?\d+(?:\.\d+)?/g).map(Number);
    const curve = (a, b, c, d, t) => { const u = 1 - t; return u * u * u * a + 3 * u * u * t * b + 3 * u * t * t * c + t * t * t * d; };
    const along = (n, t) => (n.length === 8 ? [curve(n[0], n[2], n[4], n[6], t), curve(n[1], n[3], n[5], n[7], t)]
        : [(1 - t) * (1 - t) * n[0] + 2 * (1 - t) * t * n[2] + t * t * n[4], (1 - t) * (1 - t) * n[1] + 2 * (1 - t) * t * n[3] + t * t * n[5]]);
    const toLine = (x, y, ax, ay, bx, by) => {
        const dx = bx - ax, dy = by - ay, t = clamp(((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
        return Math.hypot(x - ax - t * dx, y - ay - t * dy);
    };
    // How far a point is from a link. Only the piece of the curve at the
    // height of the point is looked at: between two rows a link never turns.
    const distance = (n, x, y) => {
        let best = Infinity;
        if (n.length === 8) {
            const down = n[7] > n[1];
            let low = 0, high = 1;
            for (let i = 0; i < 14; i++) {
                const mid = (low + high) / 2;
                if ((curve(n[1], n[3], n[5], n[7], mid) < y) === down) low = mid; else high = mid;
            }
            let from = along(n, Math.max(0, low - 0.06));
            for (let i = 1; i <= 6; i++) {
                const to = along(n, clamp(low - 0.06 + i * 0.02, 0, 1));
                best = Math.min(best, toLine(x, y, from[0], from[1], to[0], to[1]));
                from = to;
            }
            return best;
        }
        let from = along(n, 0);
        for (let i = 1; i <= 16; i++) {
            const to = along(n, i / 16);
            best = Math.min(best, toLine(x, y, from[0], from[1], to[0], to[1]));
            from = to;
        }
        return best;
    };
    // Looks up a place of the drawing: a device first, then the nearest link
    // within `reach` that `seen(edge)` does not leave out; of links equally
    // near the one with the worst state.
    const lookup = (pos, edges) => {
        const boxes = Array.from(pos, ([name, p]) => ({ name, x: p.x, y: p.y, w: p.w / 2 + 2, h: p.h / 2 + 2 }));
        const links = Array.from(edges, (edge) => {
            const n = numbers(edge.d), last = n.length - 2, bend = n.length === 6 ? (n[1] + n[3]) / 2 : n[1];
            return { edge, n, left: Math.min(n[0], n[last]), right: Math.max(n[0], n[last]),
                     top: Math.min(n[1], n[last + 1], bend), bottom: Math.max(n[1], n[last + 1]) };
        });
        return (x, y, reach, seen) => {
            const box = boxes.find((item) => Math.abs(x - item.x) <= item.w && Math.abs(y - item.y) <= item.h);
            if (box) return { type: 'node', name: box.name };
            let best = null, least = reach;
            links.forEach((item) => {
                if (x < item.left - reach || x > item.right + reach || y < item.top - reach || y > item.bottom + reach) return;
                if (seen && !seen(item.edge)) return;
                const away = distance(item.n, x, y);
                if (away > least + 0.01 || (best && away > least - 0.01 && RANK[item.edge.state] <= RANK[best.state])) return;
                best = item.edge;
                least = Math.min(least, away);
            });
            return best ? { type: 'edge', key: best.key } : null;
        };
    };

    // ---------- what moves along the links ----------
    // Marks are short pieces of a link that travel along it. They are drawn
    // on a canvas: moving the dashes of a few hundred SVG links alone keeps
    // half a processor core busy. A link is measured once: `turn` says how
    // far along its curve each of PIECES steps of equal length ends.
    const PIECES = 24, FINE = 48;
    const cubic = (n) => (n.length === 8 ? n : [n[0], n[1], (n[0] + 2 * n[2]) / 3, (n[1] + 2 * n[3]) / 3,
        (n[4] + 2 * n[2]) / 3, (n[5] + 2 * n[3]) / 3, n[4], n[5]]);
    const tracks = (edges) => {
        const list = Array.from(edges), row = PIECES + 1;
        const bend = new Float32Array(list.length * 8), turn = new Float32Array(list.length * row);
        const long = new Float32Array(list.length), box = new Float32Array(list.length * 4), sum = new Float64Array(FINE + 1);
        let total = 0;
        list.forEach((edge, i) => {
            const n = cubic(numbers(edge.d));
            let [left, top, right, bottom] = [n[0], n[1], n[0], n[1]], [x, y] = n;
            for (let j = 1; j <= FINE; j++) {
                const [a, b] = along(n, j / FINE);
                sum[j] = sum[j - 1] + Math.hypot(a - x, b - y);
                x = a; y = b;
                left = Math.min(left, x); right = Math.max(right, x); top = Math.min(top, y); bottom = Math.max(bottom, y);
            }
            for (let j = 0, k = 1; j <= PIECES; j++) {
                const wanted = sum[FINE] * j / PIECES;
                while (k < FINE && sum[k] < wanted) k++;
                turn[i * row + j] = (k - 1 + (wanted - sum[k - 1]) / (sum[k] - sum[k - 1] || 1)) / FINE;
            }
            bend.set(n, i * 8);
            box.set([left, top, right, bottom], i * 4);
            long[i] = sum[FINE];
            total += sum[FINE];
        });
        return { count: list.length, bend, turn, long, box, total };
    };
    // How far apart the marks stand: `step` or a multiple of it, at least
    // `least` apart and no more than `limit` marks on all links together.
    const spacing = (track, step, least, limit) => {
        const room = Math.max(1, limit - track.count);
        return step * Math.max(1, Math.ceil(least / step), Math.ceil(track.total / room / step));
    };
    // The marks as [x1, y1, x2, y2, ...] in the window, written to `out`;
    // returns how many. Links outside the window are left out. Either marks
    // `size` long every `gap`, moved on by `offset`, or, without a gap, one
    // point per link that is `part` of the way along, each link from its own
    // place so that they do not travel in step.
    const marks = (track, { gap, size, offset, part }, view, w, h, out) => {
        const row = PIECES + 1, { bend, turn, long, box } = track, most = Math.floor(out.length / 4);
        let found = 0;
        for (let i = 0; i < track.count && found < most; i++) {
            const b = i * 4;
            if (box[b + 2] * view.k + view.x < 0 || box[b] * view.k + view.x > w
                || box[b + 3] * view.k + view.y < 0 || box[b + 1] * view.k + view.y > h) continue;
            const all = long[i], from = i * row, n = i * 8, per = PIECES / (all || 1);
            const put = (s, o) => {
                const at = Math.min(PIECES, Math.max(0, s) * per), j = Math.min(PIECES - 1, Math.floor(at));
                const t = turn[from + j] + (turn[from + j + 1] - turn[from + j]) * (at - j);
                out[o] = curve(bend[n], bend[n + 2], bend[n + 4], bend[n + 6], t) * view.k + view.x;
                out[o + 1] = curve(bend[n + 1], bend[n + 3], bend[n + 5], bend[n + 7], t) * view.k + view.y;
            };
            if (!gap) {
                const s = ((part + i * 0.618034) % 1) * all, o = found * 4;
                put(s, o);
                out[o + 2] = out[o] + 0.01;     // a line without a length has no round end
                out[o + 3] = out[o + 1];
                found += 1;
                continue;
            }
            for (let s = offset % gap - gap; s < all && found < most; s += gap) {
                if (s + size <= 0) continue;
                put(s, found * 4);
                put(Math.min(all, s + size), found * 4 + 2);
                found += 1;
            }
        }
        return found;
    };

    // ---------- moving the drawing ----------
    const ZOOM = { min: 0.05, max: 5 };
    const pan = (view, dx, dy) => ({ x: view.x + dx, y: view.y + dy, k: view.k });
    // What is at (x, y) of the window stays there.
    const zoom = (view, x, y, factor) => {
        const k = clamp(view.k * factor, ZOOM.min, ZOOM.max);
        return { x: x - (x - view.x) * (k / view.k), y: y - (y - view.y) * (k / view.k), k };
    };
    // Around the devices named, in the units of the drawing.
    const around = (pos, names) => {
        const found = names.map((name) => pos.get(name)).filter(Boolean);
        if (!found.length) return null;
        const x = Math.min(...found.map((p) => p.x - p.w / 2)), y = Math.min(...found.map((p) => p.y - p.h / 2));
        return { x, y, w: Math.max(...found.map((p) => p.x + p.w / 2)) - x, h: Math.max(...found.map((p) => p.y + p.h / 2)) - y };
    };
    // `area` is the part of the window no panel covers: { x, y, w, h }.
    // The shortest way there: nothing moves when it can be seen already.
    const reveal = (view, box, area, edge) => {
        const move = (low, size, from, room, shift) => {
            const at = low * view.k + shift, long = size * view.k, gap = Math.min(edge || 0, Math.max(0, (room - long) / 2));
            if (long > room) return from + (room - long) / 2 - at;
            return at < from + gap ? from + gap - at : at + long > from + room - gap ? from + room - gap - long - at : 0;
        };
        return pan(view, move(box.x, box.w, area.x, area.w, view.x), move(box.y, box.h, area.y, area.h, view.y));
    };
    // In the middle of that part and at a size that can be read, or as large
    // as it fits.
    const READ = { least: 0.75, good: 0.9 };
    const frame = (view, box, area, edge) => {
        const fits = Math.min((area.w - 2 * edge) / box.w, (area.h - 2 * edge) / box.h);
        const k = clamp(view.k >= READ.least && view.k <= fits ? view.k : Math.min(READ.good, fits), ZOOM.min, ZOOM.max);
        return { x: area.x + area.w / 2 - (box.x + box.w / 2) * k, y: area.y + area.h / 2 - (box.y + box.h / 2) * k, k };
    };

    // The mouse or one finger moves the drawing wherever it starts, two
    // fingers move and zoom it, and a press that does not move is a click.
    // Every call returns what the page has to do, or null.
    const hand = () => {
        const held = new Map();
        let start = null, moving = false;
        const two = () => {
            const [p, q] = Array.from(held.values());
            return { x: (p.x + q.x) / 2, y: (p.y + q.y) / 2, d: Math.hypot(p.x - q.x, p.y - q.y) };
        };
        return {
            down(id, x, y, slop) {
                if (!held.size) { start = { x, y, slop: slop || 4 }; moving = false; } else moving = true;
                held.set(id, { x, y });
            },
            move(id, x, y) {
                const from = held.get(id);
                if (!from) return null;
                if (held.size > 1) {
                    if (Array.from(held.keys()).indexOf(id) > 1) { held.set(id, { x, y }); return null; }
                    const was = two();
                    held.set(id, { x, y });
                    const now = two();
                    return { type: 'pinch', dx: now.x - was.x, dy: now.y - was.y, x: now.x, y: now.y, factor: was.d > 8 && now.d > 8 ? now.d / was.d : 1 };
                }
                if (!moving && Math.hypot(x - start.x, y - start.y) < start.slop) return null;
                moving = true;
                held.set(id, { x, y });
                return { type: 'pan', dx: x - from.x, dy: y - from.y };
            },
            up(id) {
                if (!held.delete(id) || held.size || moving) return null;
                return { type: 'click', x: start.x, y: start.y };
            },
            // Taken away by the browser or lost outside the window: no click.
            drop(id) { held.delete(id); moving = true; },
            get holds() { return held.size; },
            get moving() { return held.size > 0 && moving; },
        };
    };

    return { LABEL, WORD, cut, labels, graph, isProblem, problemState, wiring, counts, cableText, sameMap, tracePaths, focus,
             bundles, numbers, along, distance, lookup, tracks, spacing, marks, ZOOM, pan, zoom, around, reveal, frame, hand };
});
