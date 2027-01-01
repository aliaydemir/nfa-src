/**
 * Cytoscape.js Network Topology Viewer
 * Converts topology data to Cytoscape.js format
 */

// Register dagre layout
cytoscape.use(cytoscapeDagre);

// Global cytoscape instance
let cy = null;
let currentLayout = 'dagre-tb'; // Default to Vertical layout

// The last valid topology.js, and the model all topology pages read from it
// (v2-layout.js): what a device is and which state a cable has is decided there.
let topologyData = null;
let topologyModel = null;

// By the state the model gives a cable
const LINK_COLORS = {
    ok: '#aaaaaa',         // Light gray for normal links
    missing: '#FF0000',    // Red for missing (LLDP down)
    nolldp: '#4FC3F7',
    unexpected: '#FFED29'  // Yellow for unexpected
};

// A switch the last LLDP scan could not read
const UNREACHABLE_COLOR = '#ff5c5c';

// Node colors by icon type
const NODE_COLORS = {
    switch: '#5b9bd5',
    router: '#70ad47', 
    firewall: '#FF9800',
    server: '#7030a0',
    host: '#00BCD4',
    unknown: '#666666'
};

const ICON_CHARS = {
    switch: '\ue618',
    router: '\ue61c',
    firewall: '\ue647',
    server: '\ue61b',
    host: '\ue624',
    unknown: '\ue612'
};


/**
 * An element with its content. Network/LLDP/asset-sourced strings (device
 * names, interface names, model/version/serial) only ever go in as text.
 */
function el(tag, className, ...content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    content.forEach(item => {
        if (item !== null && item !== undefined) element.append(item);
    });
    return element;
}

function iconData(icon) {
    return {
        icon: icon,
        iconChar: ICON_CHARS[icon] || ICON_CHARS.switch,
        iconBgChar: ICON_CHARS[icon + 'bg'] || '',
        color: NODE_COLORS[icon] || NODE_COLORS.switch
    };
}

function nodeId(name) {
    return 'n:' + name;
}

/**
 * One cable by its two ends, whichever of them is named first
 */
function cableKey(a, aPort, b, bPort) {
    const end = (device, port) => device + '\u0000' + String(port ?? '').trim();
    return [end(a, aPort), end(b, bPort)].sort().join('\u0001');
}

/**
 * The row each device is drawn in: its layer or, where no rule of the
 * configuration says anything yet (first install), what its cables say.
 */
function deviceLevels(model) {
    const layers = new Map(Array.from(model.nodes.values(), node => [node.name, node.layer]));
    if (!model.inferLayers && new Set(layers.values()).size > 1) return layers;
    const found = TopologyV2Layout.structure(model);
    return found.inferred ? new Map(Array.from(found.tiers, ([name, tier]) => [name, tier + 1])) : layers;
}

/**
 * The elements a scan is drawn with. Their ids are made of names and ports:
 * the numbers in topology.js can mean another device after the next scan.
 * `problems` are the rows of the problem list, so that Problems Only shows
 * exactly what is counted there.
 */
function convertToCytoscapeFormat(data, model, problems) {
    const elements = [];
    const sources = new Map(data.nodes.map(node => [node.name, node]));
    const levels = deviceLevels(model);
    
    // Convert nodes
    model.nodes.forEach(node => {
        const source = sources.get(node.name);
        elements.push({
            data: {
                id: nodeId(node.name),
                label: node.name,
                level: levels.get(node.name),
                staggerRow: source.staggerRow,
                ...iconData(node.icon),
                unreachable: node.unreachable,
                // Store original data
                primaryIP: node.ip || 'N/A',
                model: node.model || 'N/A',
                serial_number: node.serial || 'N/A',
                version: node.version || 'N/A',
                // Only what NFA manages has a device page
                dcimDeviceLink: source.managed === false ? '' : node.href
            }
        });
    });
    
    // Convert edges: one line per cable
    const listed = new Set();
    problems.forEach(row => {
        if (row.b) listed.add(row.state + cableKey(row.a.device, row.a.port, row.b.device, row.b.port));
    });
    const copies = new Map();
    const addCable = (state, srcDevice, src, tgtDevice, tgt) => {
        const key = cableKey(srcDevice, src.port, tgtDevice, tgt.port);
        const copy = (copies.get(key) || 0) + 1;
        copies.set(key, copy);
        elements.push({
            data: {
                id: 'e:' + key + (copy > 1 ? '#' + copy : ''),
                source: nodeId(srcDevice),
                target: nodeId(tgtDevice),
                srcIfName: src.port,
                tgtIfName: tgt.port,
                srcDevice: srcDevice,
                tgtDevice: tgtDevice,
                srcPortStatus: src.status,
                tgtPortStatus: tgt.status,
                srcPortShut: src.shut,
                tgtPortShut: tgt.shut,
                srcPortSpeed: src.speed || 'N/A',
                tgtPortSpeed: tgt.speed || 'N/A',
                color: LINK_COLORS[state],
                lineStyle: state === 'nolldp' ? 'dashed' : 'solid',
                state: state,
                rank: TopologyV2Layout.STATE_RANK[state],
                problem: listed.has(state + key)
            }
        });
    };
    model.edges.forEach(edge => edge.cables.forEach(cable => {
        const [src, tgt] = Object.keys(cable.ends);
        addCable(cable.state, src, cable.ends[src], tgt, cable.ends[tgt]);
    }));
    
    // A cable from a device to itself: the model keeps its ports, the file
    // has what is known of them.
    const loopPorts = new Map();
    data.links.forEach(link => {
        if (link.srcDevice !== link.tgtDevice) return;
        loopPorts.set(link.srcDevice + '\u0000' + link.srcIfName, { status: link.srcPortStatus, speed: link.srcPortSpeed });
        loopPorts.set(link.tgtDevice + '\u0000' + link.tgtIfName, { status: link.tgtPortStatus, speed: link.tgtPortSpeed });
    });
    model.nodes.forEach(node => node.selfLinks.forEach(loop => {
        const [src, tgt] = loop.ports.map(port => ({ port: port, ...loopPorts.get(node.name + '\u0000' + port) }));
        addCable(loop.state, node.name, src, node.name, tgt);
    }));
    
    return elements;
}

// Room left around the drawing when it is fitted into the window
const LAYOUT_PADDING = 25;

// What one device takes: its name below the icon where its level has room for
// that or, where many devices share the window, a smaller icon with the name
// beside it. Racks (stagger rule) keep the size of the icon.
const DEVICE_FORMS = {
    below: { icon: 24, font: 10, width: name => Math.max(46, name + 8), height: 60 },
    beside: { icon: 16, font: 12, width: name => name + 30, height: 20 },
    rackL: { icon: 24, font: 8 },
    rackR: { icon: 24, font: 8 }
};

// What is left between two levels at the least, with the names below the
// icons or beside them
const LEVEL_GAP = {
    TB: { below: 15, beside: 28 },
    LR: { below: 90, beside: 90 }
};

// Names of this many pixels on the screen can be read; larger ones gain little
const READABLE = 8.5;

// A level that fits into one line of a drawing this much wider than the window
// is not broken without need: its names can still be read then
const ONE_LINE = 1.3;

const NODE_VGAP = 26;          // vertical pitch between devices in a rack column
const MIN_RACK_PITCH = 340;    // horizontal gap between rack columns (spread + label room)
const SUBCOL_GAP = 50;         // horizontal gap between a rack's two sub-columns

let textRuler = null;

/**
 * How wide a name is, in the font size of the drawing
 */
function textWidth(text, size) {
    if (textRuler === null) {
        const canvas = document.createElement('canvas');
        textRuler = (canvas.getContext && canvas.getContext('2d')) || false;
        if (textRuler) textRuler.font = '10px Arial, sans-serif';
    }
    return (textRuler ? textRuler.measureText(text).width : text.length * 5.6) * size / 10;
}

/**
 * Lines of the same length for `count` places: as few as `fit` places to a
 * line allow, each a multiple of `unit`, so that pairs and racks stay together.
 */
function evenLines(count, fit, unit) {
    const step = unit <= fit ? unit : 1;
    const most = fit - fit % step;
    const lines = Math.ceil(count / most);
    const per = Math.min(most, Math.ceil(Math.ceil(count / lines) / step) * step);
    return { lines: Math.ceil(count / per), per: per };
}

/**
 * What of one level is laid out together.
 *
 * The generator's `type: stagger` rule tags devices with a sub-row
 * (staggerRow) by the parity of a number in their name. Where that number is
 * the rack's, several devices in a row share it: those are drawn as RACK
 * COLUMNS, split wherever the parity flips (rack N and N+1 always differ in
 * parity, so this delineates racks without parsing names). Where it counts
 * the devices themselves, the parity flips at every one of them: that is no
 * rack, but a row in two shifted lines, the even numbers in the lower one.
 */
function levelGroups(devices, vertical) {
    const group = (kind, items) => {
        const width = items.reduce((most, device) => Math.max(most, device.width), 0);
        // gpu-01-01 .. gpu-36-08: a line holds whole racks of 8
        const stems = new Map();
        items.forEach(device => {
            const stem = device.label.replace(/\d+\D*$/, '');
            stems.set(stem, (stems.get(stem) || 0) + 1);
        });
        const sizes = new Set(stems.values());
        const unit = stems.size > 1 && sizes.size === 1 && !sizes.has(1) ? sizes.values().next().value : 2;
        return { kind, items, width, unit };
    };
    const isTagged = device => vertical && (device.staggerRow === 0 || device.staggerRow === 1);
    const plain = devices.filter(device => !isTagged(device));
    const tagged = devices.filter(isTagged);
    const groups = plain.length ? [group('row', plain)] : [];
    if (!tagged.length) return groups;
    
    // Split into racks: a new rack begins wherever the sub-row parity flips.
    const racks = [];
    tagged.forEach((device, index) => {
        if (!index || device.staggerRow !== tagged[index - 1].staggerRow) racks.push([]);
        racks[racks.length - 1].push(device);
    });
    const sizes = racks.map(rack => rack.length).sort((a, b) => a - b);
    const median = sizes[Math.floor(sizes.length / 2)];
    if (median < 2) return groups.concat(group('shifted', tagged));
    // Each rack renders as TWO sub-columns, so the visible height is ~half;
    // odd and even racks are offset by half of that (brick).
    const drop = Math.ceil(median / 2) * NODE_VGAP * 0.5;
    return groups.concat({
        ...group('racks', tagged),
        items: racks,
        drop: drop,
        height: Math.ceil(sizes[sizes.length - 1] / 2) * NODE_VGAP + drop + 14
    });
}

/**
 * How much of its level a group needs to stay in one line
 */
function lineLength(group, form, vertical) {
    if (group.kind === 'racks') return group.items.length * MIN_RACK_PITCH;
    const width = DEVICE_FORMS[form].width(group.width * DEVICE_FORMS[form].font / 10);
    const along = vertical ? width : DEVICE_FORMS[form].height;
    // Two shifted lines share the width of one: a name has twice the room.
    return group.items.length * along / (group.kind === 'shifted' && form === 'below' ? 2 : 1);
}

/**
 * The lines a group is laid out in when `span` is all it has along its level
 */
function breakGroup(group, form, span, room, vertical) {
    const count = group.items.length;
    const length = lineLength(group, form, vertical);
    const whole = length <= span;
    if (group.kind === 'racks') {
        if (whole) return { whole, form, lines: 1, per: count, pitch: Math.max(room / count, MIN_RACK_PITCH), line: group.height };
        // Too many racks for that: as close as their names allow, in bands.
        const least = SUBCOL_GAP + 2 * (group.width * DEVICE_FORMS.rackL.font / 10 + 26) + 20;
        const broken = evenLines(count, Math.max(1, Math.floor(span / least)), 1);
        return { whole, form, ...broken, pitch: span / broken.per, line: group.height };
    }
    const line = vertical ? DEVICE_FORMS[form].height : DEVICE_FORMS[form].width(group.width * DEVICE_FORMS[form].font / 10);
    if (group.kind === 'shifted' && form === 'below') {
        const broken = evenLines(count, Math.max(2, Math.floor(span / length * count)), 2);
        return { whole, form, lines: broken.lines * 2, per: broken.per / 2, pitch: span / broken.per * 2, line, pairs: true };
    }
    if (whole) return { whole, form, lines: 1, per: count, pitch: span / count, line };
    // Lines with the names below are shifted by half a place against each other.
    const shift = form === 'below' ? 0.5 : 0;
    const broken = evenLines(count, Math.max(1, Math.floor(span / length * count - shift)), group.unit);
    return { whole, form, ...broken, pitch: span / (broken.per + shift), line, shift };
}

/**
 * Where the devices of each level go: { id: { x, y, form } }.
 *
 * A level that fits is one line, spread over the width of the window. One that
 * does not is broken into several lines, at the width and in the form that let
 * the whole drawing appear largest in the window: a single line of 300 servers
 * is a bar nobody can read at any zoom.
 */
function arrangeLevels(levels, direction, containerWidth, containerHeight) {
    const vertical = direction === 'TB';
    const room = {
        along: Math.max(1, (vertical ? containerWidth : containerHeight) - LAYOUT_PADDING * 2),
        across: Math.max(1, (vertical ? containerHeight : containerWidth) - LAYOUT_PADDING * 2)
    };
    if (!levels.length) return {};
    const groups = levels.map(devices => levelGroups(devices, vertical));
    groups.flat().forEach(group => {
        group.least = Math.min(lineLength(group, 'below', vertical), lineLength(group, 'beside', vertical));
    });
    const height = broken => broken.lines * broken.line;
    const gaps = Math.max(1, levels.length - 1);
    
    // Names below the icons first, then beside them where a level is broken,
    // then beside them everywhere: what makes the names readable wins.
    let best = null;
    [['below', 'below', 1.1], ['below', 'beside', 1.05], ['beside', 'beside', 1]].forEach(([usual, wrapped, worth]) => {
        const gap = LEVEL_GAP[direction][usual];
        for (let step = 1; step < 20; step *= 1.04) {
            const span = room.along * step;
            const broken = groups.map(level => level.map(group => {
                const first = breakGroup(group, usual, span, room.along, vertical);
                return first.whole || group.kind === 'racks' ? first : breakGroup(group, wrapped, span, room.along, vertical);
            }));
            const parts = broken.flat();
            const content = parts.reduce((sum, part) => sum + height(part), 0);
            const zoom = Math.min(room.along / span, room.across / (content + gap * (levels.length - 1)));
            const needless = groups.flat().some((group, index) => !parts[index].whole && group.least <= room.along * ONE_LINE);
            const score = Math.min(zoom * DEVICE_FORMS[usual].font, READABLE) * worth * (needless ? 0.87 : 1) + zoom / 100;
            if (!best || score > best.score + 1e-9) best = { span, broken, content, gap, zoom, score };
        }
    });
    
    // What the window has left goes between the devices and between the levels.
    const span = Math.max(best.span, room.along / best.zoom);
    const gap = Math.max(best.gap, (room.across / best.zoom - best.content) / gaps);
    
    const places = {};
    const put = (device, along, across, form) => {
        places[device.id] = vertical
            ? { x: LAYOUT_PADDING + along, y: LAYOUT_PADDING + across, form }
            : { x: LAYOUT_PADDING + across, y: LAYOUT_PADDING + along, form };
    };
    let across = 0;
    groups.forEach((level, index) => {
        level.forEach((group, part) => {
            const broken = best.broken[index][part];
            const widen = group.kind === 'racks' && broken.whole ? 1 : span / best.span;
            const pitch = broken.pitch * widen;
            if (group.kind === 'racks') {
                const start = (span - broken.per * pitch) / 2;
                group.items.forEach((rack, at) => {
                    const colX = start + (at % broken.per + 0.5) * pitch;
                    const top = across + Math.floor(at / broken.per) * broken.line + (rack[0].staggerRow === 1 ? group.drop : 0);
                    // Split each rack into two sub-columns (first half left, second half right)
                    // so the leaf->rack links fan into two streams instead of one overlapping bar.
                    const half = Math.ceil(rack.length / 2);
                    rack.forEach((device, k) => {
                        const isLeft = k < half;
                        put(device, colX + (isLeft ? -SUBCOL_GAP / 2 : SUBCOL_GAP / 2),
                            top + (isLeft ? k : k - half) * NODE_VGAP, isLeft ? 'rackL' : 'rackR');
                    });
                });
            } else if (broken.pairs) {
                const first = group.items[0].staggerRow;
                group.items.forEach((device, at) => {
                    const place = at % (broken.per * 2);
                    const line = Math.floor(at / (broken.per * 2)) * 2 + (place + first) % 2;
                    put(device, (place + 0.5) * pitch / 2, across + line * broken.line, broken.form);
                });
            } else {
                // A name beside its icon is part of what is centred in the place
                const left = vertical && broken.form === 'beside' ? (group.width * DEVICE_FORMS.beside.font / 10 + 8) / 2 : 0;
                group.items.forEach((device, at) => {
                    const line = Math.floor(at / broken.per);
                    const shifted = line % 2 ? broken.shift || 0 : 0;
                    put(device, (at % broken.per + 0.5 + shifted) * pitch - left, across + line * broken.line, broken.form);
                });
            }
            across += height(broken);
        });
        across += gap;
    });
    return places;
}

/**
 * The devices the hierarchical layouts have a place for: those the EndPoint
 * switch hides take no room. One hidden by hand keeps its place.
 */
function laidOutNodes() {
    return cy.nodes().filter(node => showEndpoints || !isEndpointNode(node));
}

/**
 * Calculate hierarchical positions based on level
 */
function calculateHierarchicalPositions(direction) {
    const levels = new Map();
    
    // Group nodes by level
    laidOutNodes().forEach(node => {
        const level = node.data('level') ?? 5;
        const label = node.data('label');
        if (!levels.has(level)) levels.set(level, []);
        levels.get(level).push({ id: node.id(), label, staggerRow: node.data('staggerRow'), width: textWidth(label, 10) });
    });
    
    // Levels in order, and in each of them the names in natural order
    const sorted = Array.from(levels.keys()).sort((a, b) => a - b).map(level =>
        levels.get(level).sort((a, b) => TopologyV2Layout.natural(a.label, b.label)));
    return arrangeLevels(sorted, direction, cy.width(), cy.height());
}

/**
 * Options of the Force layout
 */
function getForceOptions() {
    // Large fabrics can freeze the tab with the full iteration budget.
    // Above this generic node-count threshold, cut iterations and
    // dampen repulsion so the force layout still converges quickly.
    const LARGE_FABRIC_NODE_THRESHOLD = 300;
    const nodeCount = cy ? cy.nodes().length : 0;
    const isLargeFabric = nodeCount > LARGE_FABRIC_NODE_THRESHOLD;
    if (isLargeFabric) {
        showNotification(`Large fabric (${nodeCount} nodes): using a faster Force layout.`);
    }
    return {
        name: 'cose',
        idealEdgeLength: 100,
        nodeOverlap: 20,
        refresh: 20,
        fit: true,
        padding: 5,
        randomize: false,
        componentSpacing: 100,
        nodeRepulsion: isLargeFabric ? 100000 : 400000,
        edgeElasticity: 100,
        nestingFactor: 5,
        gravity: 80,
        numIter: isLargeFabric ? 150 : 1000,
        initialTemp: 200,
        coolingFactor: 0.95,
        minTemp: 1.0,
        animate: 'end',
        animationDuration: 500
    };
}

// True once the view was dragged or zoomed, or taken to a device: from then
// on it is the user's and nothing but a button moves it.
let viewMoved = false;

/**
 * Set layout
 */
function setLayout(layoutType, { keepMoved = false, fit = true, animate = true } = {}) {
    if (!cy) return;
    
    currentLayout = layoutType;
    saveViewToggles();
    
    const btnMap = {
        'dagre-lr': 'btn-hlr',
        'dagre-tb': 'btn-hud',
        'cose': 'btn-force'
    };
    
    // Only the layout buttons are mutually exclusive. Toolbar toggles such as
    // Select and Full own their active state and must survive a layout change.
    Object.values(btnMap).forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.remove('active');
    });
    
    const activeBtn = document.getElementById(btnMap[layoutType]);
    if (activeBtn) activeBtn.classList.add('active');
    
    if (layoutType === 'cose') {
        cy.batch(() => cy.nodes().forEach(node => {
            node.data('form', 'below');
            node.removeScratch('_moved');
        }));
        createIconOverlays();
        viewMoved = false;
        cy.layout(getForceOptions()).run();
        return;
    }
    
    // For hierarchical layouts, calculate positions first
    const places = calculateHierarchicalPositions(layoutType === 'dagre-lr' ? 'LR' : 'TB');
    cy.batch(() => cy.nodes().forEach(node => {
        if (!keepMoved) node.removeScratch('_moved');
        const place = places[node.id()];
        if (!place) return;
        if (node.data('form') !== place.form) node.data('form', place.form);
        if (!node.scratch('_moved')) node.position({ x: place.x, y: place.y });
    }));
    createIconOverlays();
    if (fit) fitView(animate);
}

/**
 * Lay out again because the devices on the map or the window changed. What
 * was moved by hand stays there, and so does the view, once it was moved: the
 * device that is looked at keeps its place, however the rows turn out. `came`
 * are the devices that had no place until now.
 */
function layoutAgain(animate, came) {
    if (currentLayout === 'cose') {
        // Worked out again it would be another picture: what came is beside
        // its neighbors already and only needs its icon.
        createIconOverlays();
        if (!viewMoved) fitView(animate);
        return;
    }
    const held = viewMoved ? deviceLookedAt(came) : null;
    const before = held && { ...held.position() };
    setLayout(currentLayout, { keepMoved: true, fit: !viewMoved, animate });
    if (!held) return;
    cy.panBy({
        x: (before.x - held.position('x')) * cy.zoom(),
        y: (before.y - held.position('y')) * cy.zoom()
    });
}

/**
 * The device nearest to the middle of the view, one that is selected or
 * isolated before all others
 */
function deviceLookedAt(except) {
    const { x1, y1, w, h } = cy.extent();
    let nearest = null, least = Infinity;
    cy.nodes().forEach(node => {
        if (!isShown(node) || except && except.contains(node)) return;
        const x = Math.abs(node.position('x') - x1 - w / 2), y = Math.abs(node.position('y') - y1 - h / 2);
        const picked = x < w / 2 && y < h / 2 && (node.selected() || node.id() === isolatedDevice);
        const distance = Math.hypot(x, y) - (picked ? w + h : 0);
        if (distance < least) [nearest, least] = [node, distance];
    });
    return nearest;
}

/**
 * Zoom and pan that show a part of the drawing in what the list at the lower
 * edge leaves free of the window
 */
function viewOf(box, padding, maxZoom) {
    const width = cy.width();
    const height = cy.height() - (topologyLists ? topologyLists.covered : 0);
    const zoom = Math.max(cy.minZoom(), Math.min(maxZoom,
        (width - padding * 2) / Math.max(box.w, 1), (height - padding * 2) / Math.max(box.h, 1)));
    return {
        zoom: zoom,
        pan: { x: width / 2 - zoom * (box.x1 + box.x2) / 2, y: height / 2 - zoom * (box.y1 + box.y2) / 2 }
    };
}

function moveView(view, animate) {
    cy.stop();
    if (animate) cy.animate(view, { duration: 300 });
    else cy.viewport(view);
}

/**
 * Show the whole drawing
 */
function fitView(animate = true) {
    if (!cy || cy.nodes().length === 0) return;
    viewMoved = false;
    moveView(viewOf(cy.elements().boundingBox(), LAYOUT_PADDING, cy.maxZoom()), animate);
}

// The size the drawing was last fitted into
let stageSize = '';

/**
 * The window, the sidebar or Full changed the room there is. The library
 * reports more than that (it also watches the attributes of its container).
 */
function onStageResize() {
    const size = cy.width() + 'x' + cy.height();
    if (size === stageSize) return;
    stageSize = size;
    if (viewMoved) scheduleIconOverlayUpdate();
    else if (cy.nodes().some(node => node.scratch('_moved'))) fitView(false);
    else layoutAgain(false);
}

/**
 * A device that came with a new scan, beside what it is cabled to. In the
 * hierarchical layouts it moves on to its row from there.
 */
function placeBesideNeighbours(nodes) {
    if (!nodes.length) return;
    const others = cy.nodes().not(nodes);
    const edge = others.length ? others.boundingBox() : { x1: 0, y2: 0 };
    nodes.forEach((node, index) => {
        const near = node.neighborhood().nodes().not(nodes);
        const middle = axis => near.reduce((sum, other) => sum + other.position(axis), 0) / near.length;
        const angle = index * 2.4;   // the golden angle: no two on the same spot
        node.position(near.length
            ? { x: middle('x') + 70 * Math.cos(angle), y: middle('y') + 70 * Math.sin(angle) }
            : { x: edge.x1 + 60 * (index + 1), y: edge.y2 + 60 });
    });
}

/**
 * Select mode: pick several devices and drag them somewhere else as one group.
 *
 * Cytoscape already moves every selected node when one of them is dragged, so
 * this mode only has to make selection reachable: node taps stop opening the
 * device page, and dragging empty canvas rubber-bands a selection instead of
 * panning.  Positions are deliberately not persisted - any layout button
 * recomputes them from scratch.
 */
let selectMode = false;
let selectionBoxOrigin = null;

function toggleSelectMode(enabled) {
    if (!cy) return;
    selectMode = typeof enabled === 'boolean' ? enabled : !selectMode;
    
    // Empty-canvas drags become the rubber band, so panning has to stand down.
    cy.userPanningEnabled(!selectMode);
    cy.selectionType(selectMode ? 'additive' : 'single');
    // Both directions start from a clean slate: ordinary clicking also selects
    // nodes, and inheriting those stray picks would move devices unexpectedly.
    hideSelectionBox();
    cy.elements().unselect();
    
    const container = document.getElementById('cy');
    if (container) container.classList.toggle('select-mode', selectMode);
    updateSelectionCount();
    
    showNotification(selectMode
        ? 'Select mode on: drag empty space to select devices, then drag any selected device to move the group'
        : 'Select mode off');
}

/**
 * Cytoscape only opens its built-in box selection for shift/ctrl/meta drags, so
 * select mode draws its own rubber band. Coordinates are rendered (screen)
 * pixels relative to the #cy container, which is what the overlay div uses too.
 */
const SELECTION_BOX_MIN_DRAG = 4; // below this the gesture was a tap, not a band

function beginSelectionBox(event) {
    if (!selectMode || event.target !== cy) return;
    selectionBoxOrigin = { ...event.renderedPosition };
    const box = ensureSelectionBox();
    box.style.display = 'block';
    updateSelectionBox(event.renderedPosition);
}

function ensureSelectionBox() {
    let box = document.getElementById('selection-box');
    if (!box) {
        box = document.createElement('div');
        box.id = 'selection-box';
        const container = document.getElementById('cy');
        if (container) container.appendChild(box);
    }
    return box;
}

function updateSelectionBox(current) {
    if (!selectionBoxOrigin) return;
    const box = ensureSelectionBox();
    box.style.left = Math.min(selectionBoxOrigin.x, current.x) + 'px';
    box.style.top = Math.min(selectionBoxOrigin.y, current.y) + 'px';
    box.style.width = Math.abs(current.x - selectionBoxOrigin.x) + 'px';
    box.style.height = Math.abs(current.y - selectionBoxOrigin.y) + 'px';
}

function finishSelectionBox(event) {
    if (!selectionBoxOrigin) return;
    const origin = selectionBoxOrigin;
    const end = event.renderedPosition;
    hideSelectionBox();
    
    if (Math.abs(end.x - origin.x) < SELECTION_BOX_MIN_DRAG &&
        Math.abs(end.y - origin.y) < SELECTION_BOX_MIN_DRAG) {
        return;
    }
    
    const left = Math.min(origin.x, end.x);
    const right = Math.max(origin.x, end.x);
    const top = Math.min(origin.y, end.y);
    const bottom = Math.max(origin.y, end.y);
    
    // Hidden devices (filters, isolation) must stay out of the selection.
    cy.nodes(':visible').forEach(node => {
        const point = node.renderedPosition();
        if (point.x >= left && point.x <= right && point.y >= top && point.y <= bottom) {
            node.select();
        }
    });
    updateSelectionCount();
}

function hideSelectionBox() {
    selectionBoxOrigin = null;
    const box = document.getElementById('selection-box');
    if (box) box.style.display = 'none';
}

/**
 * Keep the button showing how many devices would move together.
 */
function updateSelectionCount() {
    const btn = document.getElementById('btn-select');
    if (!btn) return;
    const count = cy ? cy.nodes(':selected').length : 0;
    btn.textContent = count > 0 ? `⬚ Select (${count})` : '⬚ Select';
    btn.classList.toggle('active', selectMode);
}

/**
 * Show tooltip using mouse position
 */
function showTooltip(event, content) {
    const tooltip = document.getElementById('tooltip');
    if (!tooltip) return;
    
    // Get mouse position from original event
    const e = event.originalEvent;
    if (!e) return;
    
    tooltip.replaceChildren(...content);
    tooltip.style.display = 'block';
    // Beside the pointer, on the side that has room for it
    const box = tooltip.getBoundingClientRect();
    const beside = (at, size, room) => Math.max(4, at + 15 + size > room ? at - 15 - size : at + 15);
    tooltip.style.left = beside(e.clientX, box.width, window.innerWidth) + 'px';
    tooltip.style.top = beside(e.clientY, box.height, window.innerHeight) + 'px';
}

/**
 * Hide tooltip
 */
function hideTooltip() {
    const tooltip = document.getElementById('tooltip');
    if (tooltip) tooltip.style.display = 'none';
}

function tooltipLine(label, value, color) {
    const text = el('span', '', value);
    if (color) text.style.color = color;
    return el('p', '', el('span', 'label', label), ' ', text);
}

function nodeTooltip(data) {
    const content = [el('h4', '', data.label)];
    if (data.unreachable) content.push(el('p', 'unreachable', 'Unreachable: not read in the last LLDP scan'));
    content.push(
        tooltipLine('IP:', data.primaryIP),
        tooltipLine('Model:', data.model),
        tooltipLine('S/N:', data.serial_number),
        tooltipLine('Version:', data.version)
    );
    const place = placeText(data.label);
    if (place) content.push(tooltipLine('Rack:', place));
    return content;
}

/**
 * The speed of a cable: one of its ends may not have been read
 */
function linkSpeed(data) {
    const speeds = [data.srcPortSpeed, data.tgtPortSpeed].map(TopologyMapTools.known).filter(Boolean);
    return speeds.length && speeds[0] !== speeds[speeds.length - 1] ? speeds.join(' / ') : speeds[0] || 'N/A';
}

function edgeTooltip(data) {
    const color = data.state === 'ok' ? '#76b900' : LINK_COLORS[data.state];
    const heading = el('h4', '', data.state === 'nolldp' ? 'Expected link' : 'Link');
    heading.style.color = color;
    const end = (device, port) => el('p', '', el('strong', '', device), ' : ' + (port || 'N/A'));
    const status = tooltipLine('Status:', data.state === 'nolldp' ? 'No LLDP on an up port' : TopologyMapTools.STATE[data.state], color);
    status.append(' \u00a0 ', el('span', 'label', 'BW:'), ' ' + linkSpeed(data));
    const content = [heading, end(data.srcDevice, data.srcIfName), el('p', '', '↕'), end(data.tgtDevice, data.tgtIfName), status];
    [[data.srcDevice, data.srcIfName, data.srcPortStatus, data.srcPortShut],
        [data.tgtDevice, data.tgtIfName, data.tgtPortStatus, data.tgtPortShut]].forEach(([device, port, state, shut]) => {
        const node = topologyModel.nodes.get(device);
        if (node && node.unreachable) content.push(el('p', 'unreachable', device + ' was not read in the last scan'));
        else if (String(state).toUpperCase() === 'DOWN') content.push(el('p', 'unreachable', device + ' ' + (port || '') + TopologyMapTools.downText(shut)));
    });
    return content;
}

// What stands out while the rest of the map steps back, the first that is
// set: an isolated device, the kind of link chosen in the legend, the device
// under the pointer, a cable somebody asked for (list, link to a view).
// What is selected stands out as well in any of them.
let isolatedDevice = '';
let highlightedLinkType = null;
let hoveredDevice = '';
let spotlight = false;

let focusDrawing = null;
let focusTimer = null;

function isShown(ele) {
    return ele.style('display') !== 'none';
}

/**
 * The devices and cables that stand out, or null when nothing does
 */
function litElements() {
    let lit = null;
    if (isolatedDevice) lit = cy.getElementById(isolatedDevice).closedNeighborhood();
    else if (highlightedLinkType === 'unreachable') lit = cy.nodes().filter(node => node.data('unreachable'));
    else if (highlightedLinkType) {
        lit = cy.edges().filter(edge => edge.data('state') === highlightedLinkType && isShown(edge));
        lit = lit.union(lit.connectedNodes());
    } else if (hoveredDevice) lit = cy.getElementById(hoveredDevice).closedNeighborhood();
    else if (spotlight) lit = cy.collection();
    if (!lit) return null;
    const selected = cy.elements(':selected');
    return lit.union(selected).union(selected.edges().connectedNodes()).filter(isShown);
}

/**
 * How the icon of a device looks on the map
 */
function iconLook(node) {
    return {
        icon: node.data('iconChar'),
        background: node.data('iconBgChar'),
        color: node.data('unreachable') ? UNREACHABLE_COLOR : node.data('color'),
        size: (DEVICE_FORMS[node.data('form')] || DEVICE_FORMS.below).icon
    };
}

/**
 * The course of a cable as it is drawn on the map: straight, or bent where
 * several run between the same two devices
 */
function traceEdge(path, edge) {
    const from = edge.sourceEndpoint(), to = edge.targetEndpoint();
    if (!from || !to || !Number.isFinite(from.x + from.y + to.x + to.y)) return;
    const bends = edge.controlPoints() || [];
    path.moveTo(from.x, from.y);
    bends.forEach((bend, index) => {
        const next = bends[index + 1];
        const end = next ? { x: (bend.x + next.x) / 2, y: (bend.y + next.y) / 2 } : to;
        path.quadraticCurveTo(bend.x, bend.y, end.x, end.y);
    });
    if (!bends.length) path.lineTo(to.x, to.y);
}

/**
 * The two port names of a cable, 20 along the line from its ends as on the map
 */
function portLabels(edge) {
    const from = edge.sourceEndpoint(), to = edge.targetEndpoint();
    if (!from || !to || !Number.isFinite(from.x + from.y + to.x + to.y)) return [];
    const bends = edge.controlPoints() || [];
    return [[from, bends[0] || to, edge.data('srcIfName')], [to, bends[bends.length - 1] || from, edge.data('tgtIfName')]]
        .filter(([, , text]) => text)
        .map(([end, next, text]) => {
            const angle = Math.atan2(next.y - end.y, next.x - end.x);
            const upright = Math.abs(angle) > Math.PI / 2 ? angle + Math.PI : angle;
            return { x: end.x + 20 * Math.cos(angle), y: end.y + 20 * Math.sin(angle), angle: upright, text };
        });
}

/**
 * What stands out, ready to be drawn over the dimmed map
 */
function focusOf(lit) {
    const strokes = new Map();
    lit.edges().forEach(edge => {
        const { color, lineStyle, rank } = edge.data();
        const width = edge.selected() ? 4 : 2;
        const key = color + lineStyle + width;
        if (!strokes.has(key)) strokes.set(key, { path: new Path2D(), color, dashed: lineStyle === 'dashed', width, rank });
        traceEdge(strokes.get(key).path, edge);
    });
    const ports = showPorts ? lit.edges().toArray().flatMap(portLabels) : [];
    const labelBox = { includeNodes: false, includeEdges: false, includeLabels: true, includeOverlays: false };
    const nodes = lit.nodes().map(node => {
        const { x, y } = node.position();
        const name = showHostnames && !node.data('_labelHidden') ? node.boundingBox(labelBox) : null;
        return {
            x, y, look: iconLook(node), selected: node.selected(), found: node.hasClass('found'), radius: node.width() / 2,
            unreachable: node.data('unreachable'),
            name: name && name.w > 0 && { text: node.data('label'), x: (name.x1 + name.x2) / 2, y: (name.y1 + name.y2) / 2, w: name.w, h: name.h },
            font: (DEVICE_FORMS[node.data('form')] || DEVICE_FORMS.below).font
        };
    });
    return { strokes: Array.from(strokes.values()).sort((a, b) => a.rank - b.rank), ports, nodes };
}

/**
 * Draw it: `scale`, `left` and `top` take the coordinates of the map to
 * those of the canvas
 */
function paintFocus(context, focus, scale, left, top) {
    context.setTransform(scale, 0, 0, scale, left, top);
    focus.strokes.forEach(stroke => {
        context.strokeStyle = stroke.color;
        context.lineWidth = Math.max(stroke.width, 1.5 / scale);
        context.setLineDash(stroke.dashed ? [6, 3] : []);
        context.stroke(stroke.path);
    });
    context.setLineDash([]);
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.font = '8px Arial, sans-serif';
    focus.ports.forEach(port => {
        context.save();
        context.translate(port.x, port.y);
        context.rotate(port.angle);
        const width = context.measureText(port.text).width + 4;
        context.fillStyle = 'rgba(33, 33, 33, 0.85)';
        context.fillRect(-width / 2, -6, width, 12);
        context.fillStyle = '#ccc';
        context.fillText(port.text, 0, 0);
        context.restore();
    });
    focus.nodes.forEach(node => {
        context.beginPath();
        context.arc(node.x, node.y, node.radius, 0, Math.PI * 2);
        context.lineWidth = node.selected || node.found ? 4 : 2;
        context.strokeStyle = node.selected && !node.found ? '#fff' : node.unreachable ? UNREACHABLE_COLOR : '#76b900';
        context.stroke();
        context.font = `${node.look.size}px 'next-font'`;
        context.fillStyle = node.look.color;
        context.fillText(node.look.icon, node.x, node.y);
        if (!node.name) return;
        context.fillStyle = 'rgba(33, 33, 33, 0.8)';
        context.fillRect(node.name.x - node.name.w / 2, node.name.y - node.name.h / 2, node.name.w, node.name.h);
        context.font = `${node.font}px Arial, sans-serif`;
        context.fillStyle = node.unreachable ? UNREACHABLE_COLOR : '#ccc';
        context.fillText(node.name.text, node.name.x, node.name.y);
    });
}

/**
 * Draw what stands out on a canvas of its own and dim the map as a whole.
 * Marking every device and cable of the map instead made a large fabric
 * stand still for a third of a second at each device under the pointer.
 */
function drawFocusCanvas() {
    const canvas = document.getElementById('focus-canvas');
    if (!canvas) return;
    canvas.style.display = focusDrawing ? 'block' : 'none';
    if (!focusDrawing) return;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.round(cy.width() * ratio), height = Math.round(cy.height() * ratio);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    const context = canvas.getContext('2d');
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.clearRect(0, 0, width, height);
    const zoom = cy.zoom(), pan = cy.pan();
    paintFocus(context, focusDrawing, zoom * ratio, pan.x * ratio, pan.y * ratio);
}

/**
 * Bring the map in step with what stands out now
 */
function updateFocus() {
    clearTimeout(focusTimer);
    focusTimer = null;
    if (!cy) return;
    let lit = litElements();
    if (lit && !lit.length) {
        // The device is gone, or no link is left in this state
        isolatedDevice = '';
        highlightedLinkType = null;
        lit = null;
    }
    focusDrawing = lit ? focusOf(lit) : null;
    document.getElementById('stage').classList.toggle('focused', !!lit);
    drawFocusCanvas();
    document.querySelectorAll('.legend-item').forEach(item => {
        item.setAttribute('aria-pressed', String(item.dataset.type === highlightedLinkType));
    });
}

/**
 * The device under the pointer, or '' when there is none. The pointer often
 * only passes: the map waits a moment before it changes.
 */
function hoverDevice(id) {
    hoveredDevice = id;
    if (isolatedDevice || highlightedLinkType) return;
    clearTimeout(focusTimer);
    focusTimer = setTimeout(updateFocus, 60);
}

/**
 * Clear isolation and the highlighted kind of link
 */
function clearIsolation() {
    isolatedDevice = '';
    highlightedLinkType = null;
    updateFocus();
}

function deviceNode(name) {
    const found = topologyModel ? TopologyMapTools.findDevice(topologyModel.nodes.keys(), name) : '';
    return found ? cy.getElementById(nodeId(found)) : cy.collection();
}

/**
 * Whatever hides these devices and cables is turned off: who asks for one by
 * its name wants to see it.
 */
function reveal(eles) {
    const nodes = eles.nodes().union(eles.edges().connectedNodes());
    nodes.forEach(node => { if (node.data('_manualHidden')) node.data('_manualHidden', false); });
    if (!showEndpoints && nodes.some(isEndpointNode)) {
        document.getElementById('toggleEndpoints').checked = true;
        showEndpoints = true;
        saveViewToggles();
        layoutAgain(false);
    }
    applyFilters();
    if (showProblemsOnly && !eles.every(isShown)) {
        document.getElementById('toggleProblems').checked = false;
        showProblemsOnly = false;
        applyFilters();
    }
}

// True while the page itself changes the selection
let selecting = false;

/**
 * Select these and bring them into view
 */
function bringUp(eles, maxZoom, animate) {
    selecting = true;
    cy.elements(':selected').not(eles).unselect();
    eles.select();
    selecting = false;
    const ends = eles.nodes().union(eles.edges().connectedNodes());
    viewMoved = true;
    moveView(viewOf(ends.boundingBox({ includeEdges: false }), 50, maxZoom), animate);
}

/**
 * Show a device by its name
 */
function showDevice(name, { animate = true } = {}) {
    const node = deviceNode(name);
    if (!node.length) {
        showStageNote(name + ' is not on this map');
        return false;
    }
    showStageNote('');
    spotlight = false;
    reveal(node);
    bringUp(node, 1.5, animate);
    clearFocusHighlight();
    node.addClass('found');
    focusHighlight = { id: node.id(), timer: setTimeout(clearFocusHighlight, 3000) };
    updateFocus();
    return true;
}

/**
 * Show the cable between two ports or, where no port is given, every cable
 * between two devices. `a` and `b` are { device, port }.
 */
function showLink(a, b, { animate = true } = {}) {
    const from = deviceNode(a.device), to = deviceNode(b.device);
    if (!from.length || !to.length) {
        const missing = from.length ? b.device : a.device;
        if (from.length || to.length) showDevice(from.length ? a.device : b.device, { animate });
        showStageNote(missing + ' is not on this map');
        return false;
    }
    const between = from.connectedEdges().filter(edge => from.same(to)
        ? edge.source().same(edge.target())
        : edge.source().same(to) || edge.target().same(to));
    const wanted = cableKey(from.data('label'), a.port, to.data('label'), b.port);
    const exact = a.port || b.port ? between.filter(edge => {
        const data = edge.data();
        return cableKey(data.srcDevice, data.srcIfName, data.tgtDevice, data.tgtIfName) === wanted;
    }) : between;
    const shown = exact.length ? exact : between;
    clearFocusHighlight();
    if (!shown.length) {
        // A cable that is gone: its two ends are what is left to look at
        spotlight = true;
        reveal(from.union(to));
        bringUp(from.union(to), 1.5, animate);
        showStageNote(a.device + ' and ' + b.device + ' are not cabled to each other on this map');
        updateFocus();
        return false;
    }
    showStageNote('');
    spotlight = true;
    reveal(shown);
    bringUp(shown, 1.5, animate);
    updateFocus();
    return true;
}

// What the search box offers: the devices found and the one the arrow keys are on
let searchHits = [];
let searchAt = -1;

function closeSearchResults() {
    document.getElementById('searchResults').classList.remove('show');
    document.getElementById('searchInput').setAttribute('aria-expanded', 'false');
    searchHits = [];
    searchAt = -1;
}

/**
 * Search for a device by name, address or serial number and show results
 */
function searchDevice(query) {
    const resultsDiv = document.getElementById('searchResults');
    
    if (!query.trim() || !topologyModel) {
        closeSearchResults();
        return;
    }
    
    const found = TopologyMapTools.search(topologyModel.nodes, query, 12);
    searchHits = found.hits;
    searchAt = -1;
    const items = found.hits.map((hit, index) => {
        const item = el('div', 'search-result-item', hit.name, hit.by === 'name' ? null : el('small', '', hit.value));
        item.id = 'search-hit-' + index;
        item.setAttribute('role', 'option');
        item.addEventListener('click', () => pickSearchHit(index));
        return item;
    });
    if (!found.total) items.push(el('div', 'search-result-note', 'No results'));
    if (found.total > found.hits.length) items.push(el('div', 'search-result-note', `${found.total - found.hits.length} more`));
    resultsDiv.replaceChildren(...items);
    resultsDiv.scrollTop = 0;
    resultsDiv.classList.add('show');
    document.getElementById('searchInput').setAttribute('aria-expanded', 'true');
    markSearchHit();
}

function markSearchHit() {
    searchHits.forEach((hit, index) => {
        const item = document.getElementById('search-hit-' + index);
        item.classList.toggle('at', index === searchAt);
        item.setAttribute('aria-selected', String(index === searchAt));
        if (index === searchAt) item.scrollIntoView({ block: 'nearest' });
    });
    const input = document.getElementById('searchInput');
    if (searchAt >= 0) input.setAttribute('aria-activedescendant', 'search-hit-' + searchAt);
    else input.removeAttribute('aria-activedescendant');
}

function pickSearchHit(index) {
    const hit = searchHits[index];
    if (!hit) return;
    closeSearchResults();
    document.getElementById('searchInput').value = hit.name;
    showDevice(hit.name);
}

/**
 * Arrow keys go through the results, Enter takes the marked or the first one
 */
function searchKey(event) {
    if (event.key === 'Enter') {
        event.preventDefault();
        if (!searchHits.length) searchDevice(event.target.value);
        pickSearchHit(Math.max(searchAt, 0));
    } else if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && searchHits.length) {
        event.preventDefault();
        searchAt = (searchAt + (event.key === 'ArrowDown' ? 1 : searchAt < 0 ? 0 : -1) + searchHits.length) % searchHits.length;
        markSearchHit();
    }
}

// The green ring of the device that was just brought into view. It is a class,
// not a style of the node: nothing of it can stay behind.
let focusHighlight = null; // { id, timer }

function clearFocusHighlight() {
    if (!focusHighlight) return;
    clearTimeout(focusHighlight.timer);
    cy.getElementById(focusHighlight.id).removeClass('found');
    focusHighlight = null;
    if (focusDrawing) updateFocus();
}

document.addEventListener('click', function(e) {
    // Close search results when clicking outside
    const searchBox = document.querySelector('.search-box');
    if (searchBox && !searchBox.contains(e.target)) {
        closeSearchResults();
    }
    // Hide context menus only if click is outside them
    const contextMenu = document.getElementById('contextMenu');
    const linkContextMenu = document.getElementById('linkContextMenu');
    if (contextMenu && !contextMenu.contains(e.target)) {
        hideContextMenu();
    }
    if (linkContextMenu && !linkContextMenu.contains(e.target)) {
        hideLinkContextMenu();
    }
});

// Context menu state
let contextMenuTarget = null;
let linkContextMenuTarget = null;

/**
 * Show context menu for a node
 */
function showContextMenu(event, node) {
    const menu = document.getElementById('contextMenu');
    contextMenuTarget = node;
    
    // Set current layer and icon values in dropdowns
    const currentLayer = String(node.data('level') ?? 5);
    const currentIcon = node.data('icon') || 'switch';
    const layerSelect = document.getElementById('node-layer-select');
    // Layers come from topology_config.yaml as arbitrary ints: offered are the
    // rows this map has.
    const layers = new Set(cy.nodes().map(other => String(other.data('level') ?? 5)));
    layerSelect.replaceChildren(...Array.from(layers).sort((a, b) => a - b).map(layer => {
        const option = el('option', '', layer);
        option.value = layer;
        return option;
    }));
    layerSelect.value = currentLayer;
    document.getElementById('node-icon-select').value = currentIcon;
    document.getElementById('contextOpenDevice').style.display = canOpenDevice(node) ? '' : 'none';
    
    // Get mouse position
    const e = event.originalEvent;
    menu.style.left = e.clientX + 'px';
    menu.style.top = e.clientY + 'px';
    menu.style.display = 'block';
    
    // Prevent menu from going off screen
    const rect = menu.getBoundingClientRect();
    if (rect.right > window.innerWidth) {
        menu.style.left = (e.clientX - rect.width) + 'px';
    }
    if (rect.bottom > window.innerHeight) {
        menu.style.top = (e.clientY - rect.height) + 'px';
    }
}

/**
 * A layer or an icon chosen here is a view of the moment, but it outlasts the
 * scans that arrive while the page is open
 */
function markEdited(node, field) {
    node.scratch('_edited', { ...node.scratch('_edited'), [field]: true });
}

/**
 * Change node layer
 */
function changeNodeLayer(newLayer) {
    if (!contextMenuTarget || !cy) return;
    
    contextMenuTarget.data('level', parseInt(newLayer));
    markEdited(contextMenuTarget, 'level');
    hideContextMenu();
    
    // Re-apply layout
    setLayout(currentLayout);
}

/**
 * Change node icon
 */
function changeNodeIcon(newIcon) {
    if (!contextMenuTarget || !cy) return;
    
    contextMenuTarget.data(iconData(newIcon));
    markEdited(contextMenuTarget, 'icon');
    
    hideContextMenu();
    
    // Update overlays
    createIconOverlays();
}

/**
 * Toggle node label visibility
 */
function toggleNodeLabel() {
    if (!contextMenuTarget || !cy) return;
    
    const isHidden = contextMenuTarget.data('_labelHidden') === true;
    
    if (!isHidden) {
        // Hide the label
        contextMenuTarget.style('text-opacity', 0);
        contextMenuTarget.data('_labelHidden', true);
    } else {
        // Show the label
        contextMenuTarget.style('text-opacity', 1);
        contextMenuTarget.data('_labelHidden', false);
    }
    hideContextMenu();
}

/**
 * Hide node and its connected edges
 */
function hideNode() {
    if (!contextMenuTarget || !cy) return;

    contextMenuTarget.data('_manualHidden', true);
    hideContextMenu();
    applyFilters();
}

/**
 * Apply layout with current node
 */
function applyLayoutWithNode() {
    hideContextMenu();
    setLayout(currentLayout);
}

/**
 * Show all hidden nodes and end isolation and highlighting
 */
function showAllHidden() {
    if (!cy) return;

    // Clear manual (context-menu) hides, then recompute from the current
    // toggle state so the endpoint filter is still honored.
    cy.batch(() => cy.nodes().forEach(node => {
        if (node.data('_manualHidden')) node.data('_manualHidden', false);
    }));
    if (spotlight) cy.elements(':selected').unselect();
    applyFilters();
    clearIsolation();
}

/**
 * Hide context menu
 */
function hideContextMenu() {
    document.getElementById('contextMenu').style.display = 'none';
    if (contextMenuTarget) hoverDevice(''); // the pointer was on the menu, not on the device
    contextMenuTarget = null;
}

/**
 * Show context menu for a link (edge)
 */
function showLinkContextMenu(event, edge) {
    const menu = document.getElementById('linkContextMenu');
    linkContextMenuTarget = edge;
    
    // Get mouse position
    const e = event.originalEvent;
    menu.style.left = e.clientX + 'px';
    menu.style.top = e.clientY + 'px';
    menu.style.display = 'block';
    
    // Prevent menu from going off screen
    const rect = menu.getBoundingClientRect();
    if (rect.right > window.innerWidth) {
        menu.style.left = (e.clientX - rect.width) + 'px';
    }
    if (rect.bottom > window.innerHeight) {
        menu.style.top = (e.clientY - rect.height) + 'px';
    }
}

/**
 * Hide link context menu
 */
function hideLinkContextMenu() {
    const menu = document.getElementById('linkContextMenu');
    if (menu) menu.style.display = 'none';
    linkContextMenuTarget = null;
}

/**
 * Copy text to clipboard with fallback for HTTP sites
 */
function copyToClipboard(text) {
    // Try modern API first (works on HTTPS/localhost)
    if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard.writeText(text).then(() => true).catch(() => fallbackCopy(text));
    }
    return Promise.resolve(fallbackCopy(text));
}

/**
 * Fallback copy using execCommand (works on HTTP)
 */
function fallbackCopy(text) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.left = '-9999px';
    textarea.style.top = '-9999px';
    document.body.appendChild(textarea);
    textarea.focus();
    textarea.select();
    try {
        document.execCommand('copy');
        document.body.removeChild(textarea);
        return true;
    } catch (err) {
        document.body.removeChild(textarea);
        return false;
    }
}

/**
 * Copy link info in topology.dot format
 */
function contextCopyLinkInfo() {
    if (!linkContextMenuTarget) return;
    
    const data = linkContextMenuTarget.data();
    // Format: "srcDevice":"srcIfName" -- "tgtDevice":"tgtIfName"
    const dotFormat = `"${data.srcDevice}":"${data.srcIfName}" -- "${data.tgtDevice}":"${data.tgtIfName}"`;
    
    copyToClipboard(dotFormat).then(() => {
        showNotification('Copied: ' + dotFormat);
    });
    hideLinkContextMenu();
}

/**
 * Copy hostname to clipboard
 */
function contextCopyHostname() {
    if (!contextMenuTarget) return;
    const hostname = contextMenuTarget.data('label');
    copyToClipboard(hostname).then(() => {
        showNotification('Copied: ' + hostname);
    });
    hideContextMenu();
}

/**
 * Copy IP to clipboard
 */
function contextCopyIP() {
    if (!contextMenuTarget) return;
    const ip = contextMenuTarget.data('primaryIP') || 'N/A';
    copyToClipboard(ip).then(() => {
        showNotification('Copied: ' + ip);
    });
    hideContextMenu();
}

/**
 * SSH to device - opens in iTerm2 if available, otherwise default terminal
 */
function contextSSH() {
    if (!contextMenuTarget) return;
    const ip = contextMenuTarget.data('primaryIP');
    const hostname = contextMenuTarget.data('label');
    
    if (!ip || ip === 'N/A') {
        showNotification('No IP address available for ' + hostname);
        hideContextMenu();
        return;
    }
    
    // Use ssh:// URL scheme - macOS will open in default terminal app
    // If iTerm2 is set as default handler, it opens there
    // Otherwise opens in Terminal.app
    window.location.href = 'ssh://' + ip;
    
    showNotification('Opening SSH to ' + ip);
    hideContextMenu();
}

/**
 * The device page is for admins, and only what NFA manages has one
 */
function canOpenDevice(node) {
    return !!node.data('dcimDeviceLink') && typeof NFAAuth !== 'undefined' && NFAAuth.isAdmin();
}

/**
 * Open device page
 */
function contextOpenDevice() {
    if (!contextMenuTarget) return;
    if (canOpenDevice(contextMenuTarget)) {
        window.open(contextMenuTarget.data('dcimDeviceLink'), '_blank');
    }
    hideContextMenu();
}

/**
 * Focus on device
 */
function contextFocus() {
    if (!contextMenuTarget) return;
    showDevice(contextMenuTarget.data('label'));
    hideContextMenu();
}

/**
 * Isolate device - show only this device and its neighbors
 */
function contextIsolate() {
    if (!contextMenuTarget) return;
    isolatedDevice = contextMenuTarget.id();
    updateFocus();
    showNotification('Isolated: ' + contextMenuTarget.data('label') + '. Click background to reset.');
    hideContextMenu();
}

// Rack and unit of the devices (v2-details.js), and whether the last attempt
// to read them failed: then these are from before, or there are none at all.
let devicePlaces = null;
let devicePlacesFailed = false;

function devicePlace(name) {
    const { rack, unit } = (devicePlaces && TopologyV2Details.device(devicePlaces, name)) || {};
    return rack || unit ? { rack, unit } : null;
}

function placeText(name) {
    const place = devicePlace(name) || {};
    return [place.rack, place.unit && 'U' + String(place.unit).replace(/^u/i, '')].filter(Boolean).join(' · ');
}

// The device whose ports are shown, '' while the window is closed
let detailsDevice = '';

/**
 * Show device details in modal
 */
function contextDetails() {
    if (!contextMenuTarget) return;
    openDetails(contextMenuTarget.data('label'));
    hideContextMenu();
}

function openDetails(name) {
    detailsDevice = name;
    renderDetails();
    document.getElementById('modalBody').scrollTop = 0;
    document.getElementById('detailsModal').classList.add('show');
}

/**
 * What the map knows of the device. Also called when a new scan arrives
 * while the window is open.
 */
function renderDetails() {
    if (!detailsDevice) return;
    const node = cy.getElementById(nodeId(detailsDevice));
    const body = document.getElementById('modalBody');
    document.getElementById('modalTitle').textContent = detailsDevice || 'Device Details';
    if (!node.length) {
        body.replaceChildren(el('p', 'modal-note', 'The last scan did not find this device any more.'));
        return;
    }
    
    const nodeData = node.data();
    const connectedEdges = node.connectedEdges();
    
    // Build info section
    const info = el('div', 'modal-info');
    const infoLine = (label, value) => info.append(el('span', 'label', label), el('span', 'value', value));
    infoLine('Hostname:', nodeData.label);
    infoLine('IP Address:', nodeData.primaryIP);
    infoLine('Model:', nodeData.model);
    infoLine('Version:', nodeData.version);
    infoLine('Serial:', nodeData.serial_number);
    const place = placeText(nodeData.label);
    const stale = signedOut ? 'you are signed out' : devicePlacesFailed ? 'the inventory could not be read' : '';
    if (stale) infoLine('Rack:', (place ? place + ' (last known, ' : 'Not known (') + stale + ')');
    else infoLine('Rack:', place || (devicePlaces ? 'Not recorded' : 'Loading...'));
    infoLine('Connections:', String(connectedEdges.length));
    const content = [info];
    if (nodeData.unreachable) {
        content.unshift(el('p', 'modal-note unreachable',
            'Unreachable: this device was not read in the last LLDP scan. What is listed here comes from the plan and from its neighbors.'));
    }
    
    // Build connections table
    if (connectedEdges.length > 0) {
        // Build port status and speed lookup from all edges
        const portStatusLookup = {};
        const portSpeedLookup = {};
        connectedEdges.forEach(e => {
            const d = e.data();
            if (d.srcDevice === nodeData.label) {
                if (d.srcPortStatus && d.srcPortStatus !== 'N/A') {
                    portStatusLookup[d.srcIfName] = d.srcPortStatus;
                }
                if (d.srcPortSpeed && d.srcPortSpeed !== 'N/A') {
                    portSpeedLookup[d.srcIfName] = d.srcPortSpeed;
                }
            }
            if (d.tgtDevice === nodeData.label) {
                if (d.tgtPortStatus && d.tgtPortStatus !== 'N/A') {
                    portStatusLookup[d.tgtIfName] = d.tgtPortStatus;
                }
                if (d.tgtPortSpeed && d.tgtPortSpeed !== 'N/A') {
                    portSpeedLookup[d.tgtIfName] = d.tgtPortSpeed;
                }
            }
        });
        
        const rows = connectedEdges.map(edge => {
            const edgeData = edge.data();
            // Use device names for reliable comparison
            const isSource = edgeData.srcDevice === nodeData.label;
            
            // Use srcIfName/tgtIfName from topology data
            const localPort = isSource ? edgeData.srcIfName : edgeData.tgtIfName;
            const remotePort = isSource ? edgeData.tgtIfName : edgeData.srcIfName;
            const remoteDevice = isSource ? edgeData.tgtDevice : edgeData.srcDevice;
            
            // Get port status - first try direct, then lookup
            let portStatus = isSource ? edgeData.srcPortStatus : edgeData.tgtPortStatus;
            if (!portStatus || portStatus === 'N/A') {
                portStatus = portStatusLookup[localPort] || 'N/A';
            }
            let portStateClass = 'status-ok';
            let portStateText = portStatus;
            
            if (portStatus === 'DOWN') {
                portStateClass = 'status-missing';  // Red for DOWN
                const shut = TopologyMapTools.shutText(isSource ? edgeData.srcPortShut : edgeData.tgtPortShut);
                portStateText = '✗ DOWN' + (shut ? ' · ' + shut : '');
            } else if (portStatus === 'UNKNOWN' || portStatus === 'N/A') {
                portStateClass = '';  // No color for unknown/N/A
            } else if (portStatus === 'UP') {
                portStateText = '✓ UP';
            }
            
            // Get port speed - first try direct, then lookup
            let portSpeed = isSource ? edgeData.srcPortSpeed : edgeData.tgtPortSpeed;
            if (!portSpeed || portSpeed === 'N/A') {
                portSpeed = portSpeedLookup[localPort] || 'N/A';
            }
            
            const [statusClass, statusText] = {
                ok: ['status-ok', '✓ OK'],
                missing: ['status-missing', '✗ Missing'],
                nolldp: ['status-no-lldp', 'No LLDP'],
                unexpected: ['status-unexpected', '⚠ Unexpected']
            }[edgeData.state];
            const remote = el('td', '', (edgeData.state === 'nolldp' ? 'Expected: ' : '') + remoteDevice);
            if (topologyModel.nodes.get(remoteDevice).unreachable) remote.append(el('small', 'unreachable', ' unreachable'));
            
            return {
                port: String(localPort || ''),
                row: el('tr', '',
                    el('td', '', localPort || 'N/A'),
                    el('td', portStateClass, portStateText),
                    // A speed nobody reported is not an error
                    el('td', TopologyMapTools.known(portSpeed) ? 'status-ok' : '', portSpeed),
                    remote,
                    el('td', '', remotePort || 'N/A'),
                    el('td', statusClass, statusText))
            };
        });
        // Sort by local port name (natural sort for swp1, swp2, swp10, etc.)
        rows.sort((a, b) => TopologyV2Layout.natural(a.port, b.port));
        
        const head = el('tr', '', ...['Local Port', 'Port State', 'Speed', 'Remote Device', 'Remote Port', 'Link Status']
            .map(title => el('th', '', title)));
        content.push(el('table', 'modal-table', el('thead', '', head), el('tbody', '', ...rows.map(item => item.row))));
    } else {
        content.push(el('p', 'modal-note', 'No connections found.'));
    }
    
    const scrolled = body.scrollTop;
    body.replaceChildren(...content);
    body.scrollTop = scrolled;
}

/**
 * Close details modal
 */
function closeDetailsModal() {
    detailsDevice = '';
    document.getElementById('detailsModal').classList.remove('show');
}

/**
 * Close modal when clicking overlay
 */
function closeModal(event) {
    if (event.target.id === 'detailsModal') {
        closeDetailsModal();
    }
}

// Prevent default context menu on cy container
document.addEventListener('contextmenu', function(e) {
    const cyContainer = document.getElementById('cy');
    if (cyContainer && cyContainer.contains(e.target)) {
        e.preventDefault();
    }
});

/**
 * Show a brief notification
 */
let notificationHideTimer = null;

function showNotification(message) {
    // Create notification element if doesn't exist
    let notif = document.getElementById('notification');
    if (!notif) {
        notif = document.createElement('div');
        notif.id = 'notification';
        notif.style.cssText = 'position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#76b900;color:#000;padding:10px 20px;border-radius:6px;font-size:13px;font-weight:bold;z-index:99999;opacity:0;transition:opacity 0.3s;';
        document.body.appendChild(notif);
    }
    
    notif.textContent = message;
    // Above the list at the lower edge, not on it
    notif.style.bottom = 20 + (topologyLists ? topologyLists.covered : 0) + 'px';
    notif.style.opacity = '1';
    
    // Cancel any pending hide so a new notification gets its full 2s
    clearTimeout(notificationHideTimer);
    notificationHideTimer = setTimeout(() => {
        notif.style.opacity = '0';
    }, 2000);
}

/**
 * Export the current topology as a PNG using Cytoscape's built-in renderer.
 */
async function exportTopologyPng() {
    if (!cy) return;
    const BG = '#212121';
    // The browser has a limit for the size of a picture: a wide map is drawn smaller
    const bb = cy.elements().boundingBox();
    const SCALE = TopologyV2Layout.exportScale(bb.w, bb.h);
    try {
        // cy.png() renders only the cytoscape canvas; the device glyphs are
        // separate HTML overlays (.node-icon-overlay), so they are missing from
        // the raw export. Composite them back on: cy.png(full) maps model point
        // (x,y) to image pixel ((x - bb.x1)*SCALE, (y - bb.y1)*SCALE) where bb is
        // the same element bounding box cytoscape uses, so we can redraw each
        // node's icon glyph at the correct spot with the same 'next-font'.
        const dataUrl = cy.png({ output: 'base64uri', full: true, bg: BG, scale: SCALE });
        const baseImg = await new Promise((resolve, reject) => {
            const im = new Image();
            im.onload = () => resolve(im);
            im.onerror = reject;
            im.src = dataUrl;
        });
        const canvas = document.createElement('canvas');
        canvas.width = baseImg.width;
        canvas.height = baseImg.height;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = BG;
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        // What stands out on the map stands out in the picture
        ctx.globalAlpha = focusDrawing ? 0.2 : 1;
        ctx.drawImage(baseImg, 0, 0);

        // Make sure the icon webfont is ready before measuring/drawing glyphs.
        try {
            if (document.fonts && document.fonts.load) {
                await document.fonts.load("24px 'next-font'");
                await document.fonts.ready;
            }
        } catch (e) { /* fall through — glyphs may render with fallback */ }

        // Derive the true model->pixel transform from the EXPORTED image size
        // rather than assuming width == bb.w*SCALE. cy.png(full) sizes the image
        // to the element bounding box; rounding/DPR can make the effective scale
        // differ slightly from the requested SCALE, which otherwise shifts and
        // compresses the overlaid glyphs. bb.x1/y1 is the image origin (full mode
        // adds no padding), so scaleX/Y read straight off the rendered pixels.
        const scaleX = baseImg.width / bb.w;
        const scaleY = baseImg.height / bb.h;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        cy.nodes().forEach(node => {
            if (!node.visible()) return;
            const pos = node.position(); // node centre in model coordinates
            const x = (pos.x - bb.x1) * scaleX;
            const y = (pos.y - bb.y1) * scaleY;
            const look = iconLook(node);
            ctx.font = `${look.size * scaleY}px 'next-font'`;
            if (look.background) {
                ctx.fillStyle = '#333'; // matches .icon-bg
                ctx.fillText(look.background, x, y);
            }
            if (look.icon) {
                ctx.fillStyle = look.color || '#ffffff';
                ctx.fillText(look.icon, x, y);
            }
        });
        ctx.globalAlpha = 1;
        if (focusDrawing) paintFocus(ctx, focusDrawing, scaleX, -bb.x1 * scaleX, -bb.y1 * scaleY);

        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'topology.png';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
        showNotification('Exported topology.png');
    } catch (err) {
        console.error('PNG export failed:', err);
        showNotification('PNG export failed');
    }
}

/**
 * Toggle fullscreen mode
 */
function toggleFullscreen() {
    const btn = document.getElementById('btn-fullscreen');
    
    if (!document.fullscreenElement) {
        // Enter fullscreen
        document.documentElement.requestFullscreen().then(() => {
            btn.textContent = '⤡ Exit';
            btn.classList.add('active');
        }).catch(err => {
            console.error('Fullscreen error:', err);
        });
    } else {
        // Exit fullscreen
        document.exitFullscreen().then(() => {
            btn.textContent = '⤢ Full';
            btn.classList.remove('active');
        });
    }
}

// Listen for fullscreen change (e.g., user presses Escape)
document.addEventListener('fullscreenchange', function() {
    const btn = document.getElementById('btn-fullscreen');
    if (!document.fullscreenElement) {
        btn.textContent = '⤢ Full';
        btn.classList.remove('active');
    }
});

// Visibility states
let showPorts = false;  // Ports hidden by default
let showHostnames = true;
let showEndpoints = true;  // Endpoints (icon: host) visible by default
let showProblemsOnly = false;

// Ports, HostName, EndPoint and the layout are kept for the next visit of this browser.
const TOPOLOGY_VIEW_KEY = 'nfa_topology_v1';

function saveViewToggles() {
    try {
        localStorage.setItem(TOPOLOGY_VIEW_KEY, JSON.stringify({
            ports: showPorts, hostnames: showHostnames, endpoints: showEndpoints, layout: currentLayout
        }));
    } catch (e) { /* optional */ }
}

/**
 * Start Ports, HostName, EndPoint and the layout the way this browser left them
 */
function restoreViewToggles() {
    try {
        const saved = JSON.parse(localStorage.getItem(TOPOLOGY_VIEW_KEY) || '{}') || {};
        if (typeof saved.ports === 'boolean') showPorts = saved.ports;
        if (typeof saved.hostnames === 'boolean') showHostnames = saved.hostnames;
        if (typeof saved.endpoints === 'boolean') showEndpoints = saved.endpoints;
        // Not Force: it is another picture each time and takes a large fabric seconds
        if (['dagre-tb', 'dagre-lr'].includes(saved.layout)) currentLayout = saved.layout;
    } catch (e) { /* the defaults stay */ }

    const boxes = { togglePorts: showPorts, toggleHostnames: showHostnames, toggleEndpoints: showEndpoints };
    Object.keys(boxes).forEach(id => {
        const box = document.getElementById(id);
        if (box) box.checked = boxes[id];
    });

    togglePorts(showPorts);
    toggleHostnames(showHostnames);
    toggleEndpoints(showEndpoints);
}

/**
 * Toggle port labels visibility
 */
function togglePorts(show) {
    if (!cy) return;
    showPorts = show;
    saveViewToggles();
    
    // Use batch for better performance
    cy.batch(function() {
        cy.edges().style('text-opacity', show ? 1 : 0);
    });
    if (focusDrawing) updateFocus();
    
    console.log('Ports visibility:', show);
}

/**
 * Toggle hostname labels visibility
 */
function toggleHostnames(show) {
    if (!cy) return;
    showHostnames = show;
    saveViewToggles();
    
    // Use batch for better performance
    cy.batch(function() {
        cy.nodes().style('text-opacity', show ? 1 : 0);
    });
    if (focusDrawing) updateFocus();
    
    console.log('Hostname visibility:', show);
}

/**
 * True for endpoint nodes (icon type 'host', 'server', 'firewall', 'unknown'),
 * i.e. the devices hidden by the EndPoint toggle. A switch NFA manages is none
 * of them, whether it was reached, matched by a rule or not: the shared model
 * (buildModel) has given it the icon of a switch.
 */
function isEndpointNode(node) {
    const iconType = node.data('icon');
    return iconType === 'host' || iconType === 'server' || iconType === 'firewall' || iconType === 'unknown';
}

/**
 * Single source of truth for node/edge DISPLAY. Recomputes visibility from the
 * current filter state (EndPoint toggle, Problems Only toggle, and per-node
 * manual 'Hide Device') each call, so toggles no longer stomp one another.
 */
function applyFilters() {
    if (!cy) return;

    const display = (ele, visible) => {
        const value = visible ? 'element' : 'none';
        if (ele.style('display') !== value) ele.style('display', value);
    };
    const counts = {};
    const count = (state, visible) => {
        counts[state] = counts[state] || { shown: 0, hidden: 0 };
        counts[state][visible ? 'shown' : 'hidden']++;
    };
    const shownNodes = new Set();
    cy.batch(function() {
        // Base node visibility: manual hides + endpoint filter.
        const base = new Set();
        cy.nodes().forEach(node => {
            if (!node.data('_manualHidden') && (showEndpoints || !isEndpointNode(node))) base.add(node.id());
        });

        // Edge visibility: both endpoints visible, plus the Problems Only filter.
        const ends = new Set();
        cy.edges().forEach(edge => {
            const source = edge.data('source'), target = edge.data('target');
            const visible = base.has(source) && base.has(target) && (!showProblemsOnly || edge.data('problem') === true);
            if (visible) {
                ends.add(source);
                ends.add(target);
            }
            display(edge, visible);
            count(edge.data('state'), visible);
        });

        // In Problems Only mode, drop nodes left without any visible edge,
        // but not one that could not be reached.
        cy.nodes().forEach(node => {
            const visible = base.has(node.id()) &&
                (!showProblemsOnly || ends.has(node.id()) || node.data('unreachable') === true);
            if (visible) shownNodes.add(node.id());
            display(node, visible);
            if (node.data('unreachable')) count('unreachable', visible);
        });
    });

    iconOverlays.forEach((overlay, id) => { overlay.style.display = shownNodes.has(id) ? '' : 'none'; });
    updateLegendCounts(counts);
    updateStageMessage(shownNodes.size);
    if (focusDrawing) updateFocus();
}

const LEGEND_LABELS = {
    ok: 'normal links', missing: 'missing links', nolldp: 'expected links with a port up and no LLDP neighbor',
    unexpected: 'unexpected links', unreachable: 'switches that were not read in the last LLDP scan'
};

/**
 * The numbers in the legend are those of the lines on the map, the way the
 * switches are set
 */
function updateLegendCounts(counts) {
    document.querySelectorAll('.legend-item').forEach(item => {
        const { shown = 0, hidden = 0 } = counts[item.dataset.type] || {};
        item.querySelector('.count').textContent = shown ? `[${shown}]` : '';
        item.title = `Highlight ${LEGEND_LABELS[item.dataset.type]}: ${shown} on the map` + (hidden ? `, ${hidden} hidden` : '');
        // Nothing to explain while every switch answers
        if (item.dataset.type === 'unreachable') item.hidden = !(shown + hidden);
    });
}

/**
 * Say why the map is empty instead of showing nothing
 */
function updateStageMessage(shown) {
    const message = document.getElementById('cy-message');
    if (!message) return;
    let text = '';
    // The model, not topologyData: that one follows when the scan is drawn
    if (!topologyModel && topologyError !== 'HTTP 404') text = topologyError ? `The topology could not be loaded (${topologyError}). Trying again every minute.` : '';
    else if (cy.nodes().length === 0) text = 'There is no device on the map yet. It is drawn after the first LLDP scan: Run NFA starts one.';
    else if (shown === 0 && showProblemsOnly && topologyProblems === 0) text = 'No wiring problem in this scan. Turn off Problems Only to see the map.';
    else if (shown === 0 && showProblemsOnly) text = 'The problems of this scan are on devices that are hidden: turn on EndPoint, or press Reset.';
    else if (shown === 0) text = 'Every device is hidden: turn on EndPoint, or press Reset.';
    message.textContent = text;
    message.hidden = !text;
}

/**
 * Toggle endpoint (host) nodes visibility
 * Hides/shows nodes with icon type 'host' or 'server' (from endpoint_hosts in devices.yaml)
 */
function toggleEndpoints(show) {
    if (!cy) return;
    const changed = showEndpoints !== show;
    showEndpoints = show;
    saveViewToggles();
    applyFilters();
    // The rows close up without the endpoints and make room for them again
    if (changed) layoutAgain(true, cy.nodes().filter(isEndpointNode));
    console.log('Endpoint visibility:', show);
}

/**
 * Highlight links of the selected legend type
 * Click on legend item to highlight all links of that type
 */
function highlightLinkType(type) {
    if (!cy) return;
    
    // If same type clicked again, clear highlight
    if (highlightedLinkType === type) {
        clearIsolation();
        return;
    }
    
    isolatedDevice = '';
    highlightedLinkType = type;
    updateFocus();

    // Show notification
    const label = TopologyMapTools.STATE[type] + (type === 'unreachable' ? ' switches' : ' links');
    showNotification(highlightedLinkType
        ? `Highlighting: ${label}. Click again to clear.`
        : `${label}: none on the map`);
}

/**
 * Toggle visibility of normal links
 */
function toggleProblems(show) {
    if (!cy) return;
    showProblemsOnly = show;
    // Recompute from full filter state so turning this OFF restores the
    // EndPoint filter and keeps manually hidden devices hidden.
    applyFilters();
    syncAddress();
    console.log('Problems only:', show);
}

/**
 * Run LLDP check
 */
const TOPOLOGY_LLDP_JOB_KEY = 'nfa.activeLldpJobToken';
const TOPOLOGY_LLDP_LEGACY_JOB_KEY = 'nfa_topology_lldp_job';
let topologyLLDPJobToken = null;
let topologyLLDPPollGeneration = 0;
let topologyLLDPPollTimer = null;
let topologyLLDPStatusNotification = null;
let topologyLLDPNotificationSignature = '';

function setStoredTopologyLLDPJob(token) {
    try {
        if (token) sessionStorage.setItem(TOPOLOGY_LLDP_JOB_KEY, token);
        else sessionStorage.removeItem(TOPOLOGY_LLDP_JOB_KEY);
        sessionStorage.removeItem(TOPOLOGY_LLDP_LEGACY_JOB_KEY);
    } catch (error) {
        // Private-storage restrictions must not break the live poll.
    }
}

function getStoredTopologyLLDPJobs() {
    try {
        return {
            current: sessionStorage.getItem(TOPOLOGY_LLDP_JOB_KEY) || '',
            legacy: sessionStorage.getItem(TOPOLOGY_LLDP_LEGACY_JOB_KEY) || ''
        };
    } catch (error) {
        return { current: '', legacy: '' };
    }
}

function setTopologyLLDPButton(state, enabled) {
    const button = document.getElementById('runLLDPCheck');
    const buttonText = document.getElementById('runLLDPCheckText');
    if (!button || !buttonText) return;

    button.disabled = !enabled;
    const isBusy = state === 'queued' || state === 'running' || state === 'reconnecting';
    button.setAttribute('aria-busy', isBusy ? 'true' : 'false');
    button.style.opacity = enabled ? '1' : '0.7';
    button.style.cursor = enabled ? 'pointer' : 'not-allowed';

    if (state === 'running') {
        buttonText.textContent = 'Running...';
        button.style.background = 'linear-gradient(0deg, #76b900 0%, #5a8c00 100%)';
        button.style.color = '#111';
    } else if (state === 'queued') {
        buttonText.textContent = 'Queued...';
        button.style.background = 'linear-gradient(0deg, #76b900 0%, #5a8c00 100%)';
        button.style.color = '#111';
    } else if (state === 'reconnecting') {
        buttonText.textContent = 'Reconnecting...';
        button.style.background = '#ffb74d';
        button.style.color = '#111';
    } else if (state === 'success') {
        buttonText.textContent = '✓ Complete';
        button.style.background = '#76b900';
        button.style.color = '#111';
    } else if (state === 'failure') {
        buttonText.textContent = '✗ Retry Available';
        button.style.background = '#f44336';
        button.style.color = '#111';
    } else {
        buttonText.textContent = 'Run NFA';
        button.style.removeProperty('background');
        button.style.removeProperty('color');
    }
}

function updateTopologyLLDPNotification(kind, title, message, detail = '') {
    const colors = {
        success: '#76b900',
        running: '#76b900',
        queued: '#4fc3f7',
        warning: '#ffb74d',
        failure: '#ff7373'
    };
    const color = colors[kind] || colors.queued;
    const signature = JSON.stringify([kind, title, message, detail]);

    // Polls often return the same state repeatedly. Avoid making an aria-live
    // region announce identical content every two seconds.
    if (signature === topologyLLDPNotificationSignature) return;
    topologyLLDPNotificationSignature = signature;

    if (!topologyLLDPStatusNotification) {
        topologyLLDPStatusNotification = document.createElement('div');
        topologyLLDPStatusNotification.setAttribute('role', 'status');
        topologyLLDPStatusNotification.setAttribute('aria-live', 'polite');
        topologyLLDPStatusNotification.setAttribute('aria-atomic', 'true');
        topologyLLDPStatusNotification.style.cssText = `
            position: fixed;
            top: ${Math.round(document.getElementById('stage').getBoundingClientRect().top) + 10}px;
            right: 20px;
            background: #2d2d2d;
            color: #d4d4d4;
            padding: 15px 20px;
            border-radius: 8px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.4);
            z-index: 99999;
            font-size: 13px;
            max-width: 350px;
        `;
        document.body.appendChild(topologyLLDPStatusNotification);
    }

    topologyLLDPStatusNotification.style.borderLeft = `4px solid ${color}`;
    topologyLLDPStatusNotification.replaceChildren();
    if (kind === 'failure' || kind === 'success') {
        // Nothing is running any more: the box may go. What it said is not
        // said again until something new happens.
        const close = el('button', 'modal-close', '×');
        close.type = 'button';
        close.title = 'Close';
        close.setAttribute('aria-label', 'Close');
        close.style.cssText = 'float: right; margin: -4px -8px 0 10px; font-size: 20px;';
        close.addEventListener('click', closeTopologyLLDPNotification);
        topologyLLDPStatusNotification.append(close);
    }

    const heading = document.createElement('strong');
    heading.style.color = color;
    heading.textContent = title;
    const body = document.createElement('div');
    body.textContent = message;
    topologyLLDPStatusNotification.append(heading, document.createElement('br'), body);

    if (detail) {
        const small = document.createElement('small');
        small.style.color = '#aaa';
        small.textContent = detail;
        topologyLLDPStatusNotification.append(document.createElement('br'), small);
    }
}

function scheduleTopologyLLDPStatusPoll(token, generation, delayMs) {
    if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) return;
    if (topologyLLDPPollTimer) clearTimeout(topologyLLDPPollTimer);
    topologyLLDPPollTimer = setTimeout(
        () => pollTopologyLLDPJob(token, generation),
        delayMs
    );
}

function closeTopologyLLDPNotification() {
    if (topologyLLDPStatusNotification) topologyLLDPStatusNotification.remove();
    topologyLLDPStatusNotification = null;
}

/**
 * The new map is in place: the button is ready for the next run, and what was
 * said about this one goes away by itself
 */
function finishTopologyLLDPRun(generation) {
    setTimeout(() => {
        if (generation !== topologyLLDPPollGeneration || topologyLLDPJobToken !== null) return;
        setTopologyLLDPButton('idle', true);
        closeTopologyLLDPNotification();
    }, 5000);
}

/**
 * A session that expires mid-run returns a 401/403 or the auth-guard JSON
 * ({success:false}). That is terminal, not transient: stop polling, re-enable
 * the Run button, and tell the user to reload / log in again.
 */
function stopTopologyLLDPPollingForAuth() {
    setStoredTopologyLLDPJob('');
    topologyLLDPJobToken = null;
    topologyLLDPPollGeneration += 1;
    if (topologyLLDPPollTimer) clearTimeout(topologyLLDPPollTimer);
    setTopologyLLDPButton('session-expired', true);
    updateTopologyLLDPNotification('failure', 'Session Expired',
        'Your session ended while the LLDP check was running.',
        'Reload the page or log in again to check LLDP status.');
}

async function pollTopologyLLDPJob(token, generation) {
    if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) return;
    try {
        const response = await fetch(`/trigger-lldp?token=${encodeURIComponent(token)}`, {
            method: 'GET',
            cache: 'no-store',
            headers: { 'Accept': 'application/json', 'Cache-Control': 'no-cache' }
        });
        if (response.status === 401 || response.status === 403) {
            if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) return;
            stopTopologyLLDPPollingForAuth();
            return;
        }
        const data = await response.json();
        if (data && data.success === false) {
            if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) return;
            stopTopologyLLDPPollingForAuth();
            return;
        }
        if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) {
            return; // Ignore every response belonging to an older request.
        }
        if (data.status === 'error' && data.message === 'LLDP job was not found') {
            setStoredTopologyLLDPJob('');
            topologyLLDPJobToken = null;
            topologyLLDPPollGeneration += 1;
            setTopologyLLDPButton('failure', true);
            updateTopologyLLDPNotification('failure', 'LLDP Job Is No Longer Available',
                data.message, 'Start a new NFA run to create a fresh tracked request.');
            return;
        }
        if (!response.ok || data.status === 'error') {
            throw new Error(data.error || data.message || `Status request failed (${response.status})`);
        }
        if (data.token !== token) return;

        const reason = data.reason || 'Waiting for LLDP status';
        if (data.status === 'success') {
            setStoredTopologyLLDPJob('');
            topologyLLDPJobToken = null;
            setTopologyLLDPButton('success', false);
            updateTopologyLLDPNotification('success', '✅ LLDP Check Complete',
                'The matching topology report completed successfully.',
                'Loading the new topology...');
            await loadTopology(true);
            finishTopologyLLDPRun(generation);
            return;
        }

        const nowSeconds = Math.floor(Date.now() / 1000);
        const statusAge = data.updated_at ? nowSeconds - data.updated_at : 0;
        const retryOverdue = data.status === 'failure' && data.retry_scheduled &&
            data.next_retry_at && nowSeconds - data.next_retry_at > 300;
        const queueDelayed = data.status === 'queued' && statusAge > 120;
        const runningDelayed = data.status === 'running' && statusAge > 3600;

        if (queueDelayed) {
            setTopologyLLDPButton('queued', false);
            updateTopologyLLDPNotification('queued', 'LLDP Check Still Queued', reason,
                'The worker may be completing an earlier analysis. This request remains tracked.');
            scheduleTopologyLLDPStatusPoll(token, generation, 15000);
            return;
        }
        if (runningDelayed) {
            // The worker does not publish a heartbeat while a collection is in
            // progress. Age alone therefore cannot prove that a large fabric
            // run is stalled, so keep the active request locked and tracked.
            setTopologyLLDPButton('running', false);
            updateTopologyLLDPNotification('running', 'LLDP Check Still Running', reason,
                'This collection is taking longer than usual. The same request remains tracked.');
            scheduleTopologyLLDPStatusPoll(token, generation, 15000);
            return;
        }
        if (retryOverdue) {
            setTopologyLLDPButton('failure', true);
            updateTopologyLLDPNotification('failure', 'LLDP Automatic Retry Is Delayed', reason,
                'The failed attempt remains visible. You may start a newer request.');
            scheduleTopologyLLDPStatusPoll(token, generation, 15000);
            return;
        }
        if (data.status === 'running') {
            setTopologyLLDPButton('running', false);
            updateTopologyLLDPNotification('running', 'LLDP Check Running', reason,
                `Attempt ${data.attempt || 1}; this page refreshes only after confirmed success.`);
            scheduleTopologyLLDPStatusPoll(token, generation, 2000);
            return;
        }
        if (data.status === 'queued') {
            setTopologyLLDPButton('queued', false);
            updateTopologyLLDPNotification('queued', 'LLDP Check Queued', reason,
                'Waiting for the matching request to start.');
            const queuedDelay = data.next_retry_at
                ? Math.max(2000, Math.min(10000, data.next_retry_at * 1000 - Date.now() + 500))
                : 2000;
            scheduleTopologyLLDPStatusPoll(token, generation, queuedDelay);
            return;
        }
        if (data.status === 'failure') {
            setTopologyLLDPButton('failure', true);
            const retryDetail = data.retry_scheduled
                ? `Automatic retry is scheduled (attempt ${data.attempt || 1}). You may start a newer request.`
                : `Request ended after attempt ${data.attempt || 0}.`;
            updateTopologyLLDPNotification('failure', 'LLDP Check Failed', reason, retryDetail);
            if (data.retry_scheduled) {
                const retryDelay = data.next_retry_at
                    ? Math.max(5000, Math.min(30000,
                        data.next_retry_at * 1000 - Date.now() + 1000))
                    : 10000;
                scheduleTopologyLLDPStatusPoll(token, generation, retryDelay);
            } else {
                setStoredTopologyLLDPJob('');
                topologyLLDPJobToken = null;
            }
            return;
        }
        throw new Error(`Unknown LLDP job state: ${data.status}`);
    } catch (error) {
        if (token !== topologyLLDPJobToken || generation !== topologyLLDPPollGeneration) return;
        console.error('LLDP topology status unavailable:', error);
        setTopologyLLDPButton('reconnecting', false);
        updateTopologyLLDPNotification('warning', 'LLDP Status Unavailable', error.message,
            'The topology was not treated as complete; status will be checked again.');
        scheduleTopologyLLDPStatusPoll(token, generation, 5000);
    }
}

function trackTopologyLLDPJob(token) {
    if (!/^[a-f0-9]{32}$/.test(token || '')) return false;
    topologyLLDPJobToken = token;
    topologyLLDPPollGeneration += 1;
    const generation = topologyLLDPPollGeneration;
    setStoredTopologyLLDPJob(token);
    setTopologyLLDPButton('queued', false);
    updateTopologyLLDPNotification('queued', 'LLDP Check Queued',
        'The request was accepted and is waiting for the LLDP worker.',
        'This page refreshes only after confirmed success.');
    scheduleTopologyLLDPStatusPoll(token, generation, 250);
    return true;
}

async function runLLDPCheck() {
    topologyLLDPPollGeneration += 1;
    topologyLLDPJobToken = null;
    if (topologyLLDPPollTimer) clearTimeout(topologyLLDPPollTimer);
    // A user-initiated retry is a new event even when it eventually produces
    // the same message as the preceding attempt.
    topologyLLDPNotificationSignature = '';
    setTopologyLLDPButton('queued', false);
    try {
        const response = await fetch('/trigger-lldp', {
            method: 'POST',
            cache: 'no-store',
            headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-cache' }
        });
        const data = await response.json();
        if (!response.ok || data.status !== 'started' ||
            !/^[a-f0-9]{32}$/.test(data.token || '') ||
            !trackTopologyLLDPJob(data.token)) {
            throw new Error(data.error || data.message || 'LLDP job could not be queued');
        }
    } catch (error) {
        console.error('Could not start LLDP topology refresh:', error);
        setStoredTopologyLLDPJob('');
        setTopologyLLDPButton('failure', true);
        updateTopologyLLDPNotification('failure', 'Could Not Start LLDP Check', error.message,
            'No topology was treated as newly completed.');
    }
}

async function readTopologyLLDPResumeStatus(token) {
    const response = await fetch(`/trigger-lldp?token=${encodeURIComponent(token)}`, {
        method: 'GET',
        cache: 'no-store',
        headers: { 'Accept': 'application/json', 'Cache-Control': 'no-cache' }
    });
    if (response.status === 401 || response.status === 403) {
        const authError = new Error('Session expired');
        authError.authFailure = true;
        throw authError;
    }
    const data = await response.json();
    if (data && data.success === false) {
        const authError = new Error('Session expired');
        authError.authFailure = true;
        throw authError;
    }
    if (data.status === 'error' && data.message === 'LLDP job was not found') return null;
    if (!response.ok || data.status === 'error' || data.token !== token) {
        throw new Error(data.error || data.message || 'LLDP job status is unavailable');
    }
    return data;
}

function newerTopologyLLDPResumeStatus(left, right) {
    const leftCreated = Number(left.data.created_at) || 0;
    const rightCreated = Number(right.data.created_at) || 0;
    if (leftCreated !== rightCreated) return leftCreated > rightCreated ? left : right;

    const activeRank = data => {
        if (data.status === 'running') return 3;
        if (data.status === 'queued') return 2;
        if (data.status === 'failure' && data.retry_scheduled) return 1;
        return 0;
    };
    const leftActiveRank = activeRank(left.data);
    const rightActiveRank = activeRank(right.data);
    const leftActive = leftActiveRank > 0;
    const rightActive = rightActiveRank > 0;
    if (leftActive && rightActive) return null;
    if (leftActive !== rightActive) return leftActive ? left : right;

    const leftUpdated = Number(left.data.updated_at) || 0;
    const rightUpdated = Number(right.data.updated_at) || 0;
    if (leftUpdated !== rightUpdated) return leftUpdated > rightUpdated ? left : right;

    // The API timestamps have one-second resolution while the daemon orders
    // request files more precisely. Keep both keys until active states diverge
    // rather than guessing and deleting the request the daemon may select.
    return left;
}

async function resumeTopologyLLDPJob() {
    const stored = getStoredTopologyLLDPJobs();
    const currentValid = /^[a-f0-9]{32}$/.test(stored.current);
    const legacyValid = /^[a-f0-9]{32}$/.test(stored.legacy);
    if (!currentValid && !legacyValid) return;

    if (!currentValid || !legacyValid || stored.current === stored.legacy) {
        trackTopologyLLDPJob(currentValid ? stored.current : stored.legacy);
        return;
    }

    // Older versions used separate keys on Results and Topology, so both may
    // contain different legitimate jobs. Resolve them before deleting either.
    const generation = ++topologyLLDPPollGeneration;
    setTopologyLLDPButton('reconnecting', false);
    updateTopologyLLDPNotification('warning', 'Resolving Active LLDP Check',
        'Two saved LLDP requests were found after the upgrade.',
        'Checking which request should remain active...');

    const results = await Promise.allSettled([
        readTopologyLLDPResumeStatus(stored.current),
        readTopologyLLDPResumeStatus(stored.legacy)
    ]);
    if (generation !== topologyLLDPPollGeneration || topologyLLDPJobToken !== null) return;

    if (results.some(result => result.status === 'rejected')) {
        // A terminal auth failure must not retry forever.
        if (results.some(result => result.status === 'rejected' &&
            result.reason && result.reason.authFailure)) {
            stopTopologyLLDPPollingForAuth();
            return;
        }
        setTopologyLLDPButton('reconnecting', false);
        updateTopologyLLDPNotification('warning', 'LLDP Status Unavailable',
            'Saved LLDP requests could not be compared safely.',
            'Nothing was discarded; status will be checked again.');
        topologyLLDPPollTimer = setTimeout(resumeTopologyLLDPJob, 5000);
        return;
    }

    const candidates = [];
    if (results[0].value) candidates.push({ token: stored.current, data: results[0].value });
    if (results[1].value) candidates.push({ token: stored.legacy, data: results[1].value });
    if (candidates.length === 0) {
        setStoredTopologyLLDPJob('');
        setTopologyLLDPButton('failure', true);
        updateTopologyLLDPNotification('failure', 'Saved LLDP Jobs Are No Longer Available',
            'Neither saved request exists on the server.',
            'Start a new NFA run to create a fresh tracked request.');
        return;
    }

    const selected = candidates.length === 1
        ? candidates[0]
        : newerTopologyLLDPResumeStatus(candidates[0], candidates[1]);
    if (!selected) {
        setTopologyLLDPButton('reconnecting', false);
        updateTopologyLLDPNotification('warning', 'Resolving Active LLDP Check',
            'Two saved LLDP requests are still indistinguishable.',
            'Nothing was discarded; status will be checked again.');
        topologyLLDPPollTimer = setTimeout(resumeTopologyLLDPJob, 5000);
        return;
    }
    trackTopologyLLDPJob(selected.token);
}

// CodeMirror editor instances
let configEditorCM = null;
let configEditorRevision = null;
let configEditorSaved = '';    // the text as it was loaded or last saved

/**
 * Open config editor modal (topology_config.yaml)
 */
function openConfigEditor() {
    const modal = document.getElementById('configEditorModal');
    const status = document.getElementById('configEditorStatus');
    
    modal.classList.add('show');
    status.textContent = 'Loading topology_config.yaml...';
    
    fetch('/edit-config', {
        method: 'GET'
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            if (typeof data.revision !== 'string') {
                configEditorRevision = null;
                status.textContent = 'Error: server revision is unavailable';
                return;
            }
            configEditorRevision = data.revision;
            // Initialize CodeMirror if not already done
            if (!configEditorCM) {
                configEditorCM = CodeMirror(document.getElementById('configEditorContainer'), {
                    value: data.content,
                    mode: 'yaml',
                    theme: 'material-darker',
                    lineNumbers: true,
                    lineWrapping: true,
                    tabSize: 2,
                    autofocus: true
                });
                configEditorCM.setSize('100%', '100%');
            } else {
                configEditorCM.setValue(data.content);
            }
            configEditorSaved = configEditorCM.getValue();
            status.textContent = data.undecodable || 'Loaded successfully. Edit and save.';
        } else {
            status.textContent = 'Error: ' + (data.error || 'Unknown');
        }
    })
    .catch(error => {
        status.textContent = 'Network error';
    });
}

/**
 * Close config editor modal
 */
function closeConfigEditor(event) {
    if (event && event.target !== event.currentTarget) return;
    closeConfigEditorModal();
}

/**
 * True while the editor holds text that is saved nowhere
 */
function configEditorDirty() {
    return !!configEditorCM && typeof configEditorRevision === 'string' &&
        configEditorCM.getValue() !== configEditorSaved;
}

function closeConfigEditorModal() {
    const close = () => document.getElementById('configEditorModal').classList.remove('show');
    if (!configEditorDirty()) {
        close();
        return;
    }
    window.nfaConfirm('Discard your changes?', 'The text in the editor has not been saved.', () => {
        configEditorCM.setValue(configEditorSaved);
        close();
    }, { confirmText: 'Discard', cancelText: 'Keep editing' });
}

/**
 * Save config only (no NFA run)
 */
function saveConfigOnly() {
    const status = document.getElementById('configEditorStatus');
    const content = configEditorCM ? configEditorCM.getValue() : '';
    if (typeof configEditorRevision !== 'string') {
        status.textContent = 'Error: reload the current config before saving';
        return;
    }
    
    status.textContent = 'Saving...';
    
    fetch('/edit-config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: content, expected_revision: configEditorRevision })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            configEditorRevision = data.revision || configEditorRevision;
            configEditorSaved = content;
            status.textContent = 'Saved successfully!';
        } else {
            status.textContent = 'Error: ' + (data.error || 'Save failed');
        }
    })
    .catch(error => {
        status.textContent = 'Network error saving';
    });
}

/**
 * Save config and run NFA
 */
function saveConfig() {
    const content = configEditorCM ? configEditorCM.getValue() : '';
    const status = document.getElementById('configEditorStatus');
    if (typeof configEditorRevision !== 'string') {
        status.textContent = 'Error: reload the current config before saving';
        return;
    }
    
    status.textContent = 'Saving...';
    
    fetch('/edit-config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: content, expected_revision: configEditorRevision })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            configEditorRevision = data.revision || configEditorRevision;
            configEditorSaved = content;
            status.textContent = 'Saved! Running NFA...';
            closeConfigEditorModal();
            runLLDPCheck();
        } else {
            status.textContent = 'Error: ' + (data.error || 'Save failed');
        }
    })
    .catch(error => {
        status.textContent = 'Network error saving';
    });
}

/**
 * Initialize Cytoscape: an empty map, the first scan fills it
 */
function initCytoscape() {
    cy = cytoscape({
        container: document.getElementById('cy'),
        elements: [],
        style: [
            // Node style - transparent, icon shown via HTML overlay
            {
                selector: 'node',
                style: {
                    // Hostname label
                    'label': 'data(label)',
                    'text-valign': 'bottom',
                    'text-halign': 'center',
                    'font-size': '10px',
                    'font-family': 'Arial, sans-serif',
                    'color': '#ccc',
                    'text-margin-y': 9,
                    'text-background-color': '#212121',
                    'text-background-opacity': 0.8,
                    'text-background-padding': '2px',
                    // Transparent - icon shown via overlay
                    'background-color': 'transparent',
                    'background-opacity': 0,
                    'width': 40,
                    'height': 40,
                    'shape': 'ellipse',
                    'border-width': 0
                }
            },
            // Rack columns (stagger rule): label to the RIGHT so each device
            // reads as its own row in the vertical column without overlap.
            {
                selector: "node[form ^= 'rack']",
                style: {
                    'text-halign': 'right',
                    'text-valign': 'center',
                    'text-margin-x': 6,
                    'text-margin-y': 0,
                    'font-size': '8px'
                }
            },
            // Left sub-column of a rack: label on the LEFT so the two sub-columns' labels
            // don't collide (right sub-column keeps the default right-aligned label above).
            {
                selector: "node[form = 'rackL']",
                style: {
                    'text-halign': 'left',
                    'text-margin-x': -6
                }
            },
            // Many devices in one window: a smaller icon with the name beside it
            {
                selector: "node[form = 'beside']",
                style: {
                    'width': 20,
                    'height': 20,
                    'text-halign': 'right',
                    'text-valign': 'center',
                    'text-margin-x': 3,
                    'text-margin-y': 0,
                    'font-size': '12px',
                    'text-events': 'yes'
                }
            },
            // Unreachable managed switch (no LLDP collection): red name and a
            // dashed ring so a dead switch reads differently from a healthy one.
            {
                selector: 'node[?unreachable]',
                style: {
                    'color': UNREACHABLE_COLOR,
                    'border-width': 2,
                    'border-style': 'dashed',
                    'border-color': UNREACHABLE_COLOR
                }
            },
            // Highlighted node
            {
                selector: 'node:selected',
                style: {
                    'border-width': 4,
                    'border-style': 'solid',
                    'border-color': '#fff'
                }
            },
            // The device that was just asked for
            {
                selector: 'node.found',
                style: {
                    'border-width': 4,
                    'border-style': 'solid',
                    'border-color': '#76b900'
                }
            },
            // Edge style
            {
                selector: 'edge',
                style: {
                    'width': 1,
                    'line-color': 'data(color)',
                    'line-style': 'data(lineStyle)',
                    // A problem is drawn over the normal links, never under them
                    'z-index': 'data(rank)',
                    'curve-style': 'bezier',
                    'opacity': 0.7,
                    'target-arrow-shape': 'none',
                    'source-label': 'data(srcIfName)',
                    'target-label': 'data(tgtIfName)',
                    'source-text-offset': 20,
                    'target-text-offset': 20,
                    'font-size': '8px',
                    'color': '#999',
                    'text-rotation': 'autorotate',
                    'text-background-opacity': 0.85,
                    'text-background-color': '#212121',
                    'text-background-padding': '2px'
                }
            },
            // Highlighted edge
            {
                selector: 'edge:selected',
                style: {
                    'width': 4
                }
            }
        ],
        layout: { name: 'preset' },
        wheelSensitivity: 0.3,
        minZoom: 0.02,
        maxZoom: 3
    });
    
    // Ports, HostName, EndPoint and the layout as they were left (ports hidden by default)
    restoreViewToggles();

    // Node hover - show tooltip and highlight neighbors
    cy.on('mouseover', 'node', function(event) {
        showTooltip(event, nodeTooltip(event.target.data()));
        hoverDevice(event.target.id());
    });
    
    cy.on('mouseout', 'node', function() {
        hideTooltip();
        hoverDevice('');
    });
    
    // Edge hover - show tooltip
    cy.on('mouseover', 'edge', function(event) {
        showTooltip(event, edgeTooltip(event.target.data()));
    });
    
    cy.on('mouseout', 'edge', hideTooltip);
    
    // The library does not say so when the pointer leaves the map over a device
    document.getElementById('cy').addEventListener('mouseleave', function(event) {
        if (event.relatedTarget && event.relatedTarget.closest && event.relatedTarget.closest('.context-menu')) return;
        hideTooltip();
        if (hoveredDevice) hoverDevice('');
    });
    
    // Node click - open device page, or what the map knows of the device where
    // there is no such page or it is not for this user.  In select mode a tap
    // picks the device instead, so grouping devices never scatters browser tabs.
    cy.on('tap', 'node', function(event) {
        if (selectMode) return;
        const node = event.target;
        if (canOpenDevice(node)) window.open(node.data('dcimDeviceLink'), '_blank');
        else openDetails(node.data('label'));
    });
    
    // Node right-click - show context menu
    cy.on('cxttap', 'node', function(event) {
        event.originalEvent.preventDefault();
        hideTooltip(); // Hide tooltip first
        hideLinkContextMenu(); // Hide link menu if open
        showContextMenu(event, event.target);
    });
    
    // Edge right-click - show link context menu
    cy.on('cxttap', 'edge', function(event) {
        event.originalEvent.preventDefault();
        hideTooltip(); // Hide tooltip first
        hideContextMenu(); // Hide node menu if open
        showLinkContextMenu(event, event.target);
    });
    
    // Click on background to reset isolation.  Skipped in select mode, where
    // releasing a selection box also lands here.
    cy.on('tap', function(event) {
        if (selectMode) return;
        if (event.target === cy) {
            // Clicked on background - clear isolation
            clearIsolation();
        }
    });
    
    // Update overlays on viewport change (rAF-coalesced: these events fire in
    // bursts during pan/zoom/layout).
    cy.on('viewport', scheduleIconOverlayUpdate);
    cy.on('position', 'node', function(event) {
        movedNodes.add(event.target);
        scheduleIconOverlayUpdate();
    });
    cy.on('dragfree', 'node', event => event.target.scratch('_moved', true));
    cy.on('dragpan scrollzoom pinchzoom', () => { viewMoved = true; });
    cy.on('resize', onStageResize);
    
    // Rubber-band selection over empty canvas (select mode only).
    cy.on('tapstart', beginSelectionBox);
    cy.on('tapdrag', function(event) {
        if (selectionBoxOrigin) updateSelectionBox(event.renderedPosition);
    });
    cy.on('tapend', function(event) {
        if (selectionBoxOrigin) finishSelectionBox(event);
    });
    cy.on('free tapend', () => setTimeout(showWaitingScan, 0));
    
    // Keep the Select button's counter in step with the current selection.
    cy.on('select unselect', 'node', updateSelectionCount);
    cy.on('select unselect', function() {
        // A click on something else ends what a list or a link had put in the light
        if (!selecting) spotlight = false;
        syncAddress();
        if (focusDrawing) hoverDevice(hoveredDevice);
    });
    
    // A tooltip left hanging over the cursor obscures the devices being dragged.
    cy.on('grab', hideTooltip);
    
    // A canvas keeps the empty square it draws for an icon whose font has not
    // arrived yet: what stands out by then (a link to a view) is drawn again.
    if (document.fonts && document.fonts.load) {
        document.fonts.load("24px 'next-font'").then(drawFocusCanvas, () => { /* the names stay readable */ });
    }
    
    document.addEventListener('keydown', function(event) {
        if (event.key === 'Escape') closeTopmost();
    });
    
    topologyLists = TopologyMapLists.create({
        stage: document.getElementById('stage'),
        model: () => topologyModel,
        data: () => topologyData,
        place: devicePlace,
        pick: row => row.b ? showLink(row.a, row.b) : showDevice(row.a.device),
        changed: showListButtons
    });
    
    loadTopology();
    setInterval(loadTopology, REFRESH_MS);
    setInterval(updateAge, REFRESH_MS / 2);
}

/**
 * Escape closes one thing: the one on top
 */
function closeTopmost() {
    // A question is asked: it hears the key itself
    if (document.querySelector('.nfa-modal.visible')) return;
    const isOpen = id => document.getElementById(id).classList.contains('show');
    if (contextMenuTarget || linkContextMenuTarget) {
        hideContextMenu();
        hideLinkContextMenu();
    } else if (isOpen('configEditorModal')) closeConfigEditorModal();
    else if (isOpen('detailsModal')) closeDetailsModal();
    else if (isOpen('searchResults')) closeSearchResults();
    else if (topologyLists.kind) topologyLists.close();
    else if (selectMode) toggleSelectMode(false);
    else if (spotlight) cy.elements(':selected').unselect();
    else clearIsolation();
}

// The icons, by the id of their device, in one layer over the map
let iconOverlays = new Map();
let iconLayer = null;
let iconOverlayRafId = null;
let movedNodes = new Set();

/**
 * Coalesce bursts of overlay updates into a single rAF-scheduled pass. The
 * trailing frame guarantees a final update once the burst settles.
 */
function scheduleIconOverlayUpdate() {
    if (iconOverlayRafId !== null) return;
    iconOverlayRafId = requestAnimationFrame(() => {
        iconOverlayRafId = null;
        updateIconOverlays();
    });
}

/**
 * Create HTML overlay elements for font icons
 */
function createIconOverlays() {
    if (!iconLayer) {
        iconLayer = el('div', 'icon-layer');
        document.getElementById('cy').appendChild(iconLayer);
    }
    movedNodes.clear();
    iconOverlays = new Map();
    
    // Create overlay for each node
    const overlays = document.createDocumentFragment();
    cy.nodes().forEach(node => {
        const look = iconLook(node);
        const overlay = el('div', 'node-icon-overlay');
        overlay.dataset.nodeId = node.id();
        overlay.style.fontSize = look.size + 'px';
        if (!isShown(node)) overlay.style.display = 'none';
        
        // Background layer (dark color)
        if (look.background) overlay.appendChild(el('span', 'icon-bg', look.background));
        
        // Foreground layer (colored)
        const fgSpan = el('span', 'icon-fg', look.icon);
        fgSpan.style.color = look.color;
        overlay.appendChild(fgSpan);
        
        iconOverlays.set(node.id(), overlay);
        placeIcon(node);
        overlays.appendChild(overlay);
    });
    iconLayer.replaceChildren(overlays);
    
    updateIconOverlays(true);
}

function placeIcon(node) {
    const overlay = iconOverlays.get(node.id());
    if (!overlay) return;
    const { x, y } = node.position();
    overlay.style.left = x + 'px';
    overlay.style.top = y + 'px';
}

/**
 * Update overlay positions: each icon stands at the coordinates of its device
 * in the drawing, and the layer as a whole follows pan and zoom. What stands
 * out is worked out again when devices moved or got another look.
 */
function updateIconOverlays(changed = movedNodes.size > 0) {
    if (!cy || !iconLayer) return;
    
    movedNodes.forEach(placeIcon);
    movedNodes.clear();
    const { x, y } = cy.pan();
    iconLayer.style.transform = `translate(${x}px, ${y}px) scale(${cy.zoom()})`;
    if (!focusDrawing) return;
    if (changed) updateFocus();
    else drawFocusCanvas();
}

// A new scan is looked for this often, as on the other topology pages
const REFRESH_MS = 60000;
let topologyRaw = '';          // topology.js as it was read last
let topologyModified = '';     // and when that file was written
let topologyRequest = null;    // the request that is under way
let topologyError = '';        // why the last one failed, '' when it did not
let topologyProblems = 0;      // how many problems the list has
let waitingScan = null;        // came while a device was being dragged
let clockOffset = 0;           // the server's clock minus this one's, in seconds
let collectionLimit;           // how long a map stays current
let signedOut = false;

/**
 * Read topology.js and bring the map in step with it. `asked` is true when
 * somebody wants the newest now: what is under way may be older than that.
 */
async function loadTopology(asked = false) {
    if (topologyRequest) {
        if (!asked) return;
        topologyRequest.abort();
    }
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), REFRESH_MS);
    topologyRequest = request;
    let outcome = '';
    try {
        const response = await fetch('topology.js?_=' + Date.now(),
            { credentials: 'same-origin', cache: 'no-store', signal: request.signal });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const text = await response.text();
        if (request !== topologyRequest) return;
        clockOffset = TopologyMapTools.serverNow(response) - Date.now() / 1000;
        outcome = text === topologyRaw ? 'The map shows the newest scan' : takeScan(readTopology(text));
        topologyRaw = text;
        topologyModified = response.headers.get('Last-Modified') || '';
        topologyError = '';
    } catch (error) {
        if (request !== topologyRequest) return;
        console.error('Topology could not be loaded:', error);
        topologyError = request.signal.aborted ? 'no answer' : String(error.message || error).slice(0, 80);
    } finally {
        clearTimeout(timeout);
        if (request === topologyRequest) topologyRequest = null;
    }
    updateStatus();
    updateAge();
    if (!topologyData) updateStageMessage(0);
    if (asked) showNotification(!topologyError ? outcome : topologyData || topologyError !== 'HTTP 404' ? 'Refresh failed: ' + topologyError : 'There is no LLDP scan yet');
    checkCollection();
    if (devicePlaces === null || devicePlacesFailed) loadPlaces();
}

/**
 * What a topology.js says, checked before anything on the map is touched
 */
function readTopology(text) {
    const from = text.indexOf('{'), to = text.lastIndexOf('}');
    if (from < 0 || to <= from) throw new Error('not a topology document');
    const data = JSON.parse(text.slice(from, to + 1));
    if (!data || !Array.isArray(data.nodes) || !Array.isArray(data.links)) throw new Error('missing devices or links');
    const names = new Set(data.nodes.map(node => node && node.name));
    if (names.size !== data.nodes.length ||
        data.nodes.some(node => !node || typeof node.name !== 'string' || !node.name.trim()) ||
        data.links.some(link => !link || !names.has(link.srcDevice) || !names.has(link.tgtDevice))) {
        throw new Error('invalid devices or links');
    }
    return data;
}

/**
 * Show a scan. Not while a device is being dragged or a selection box is
 * open: it waits until the mouse button is released.
 */
function takeScan(data) {
    if (cy.nodes(':grabbed').length || selectionBoxOrigin) {
        waitingScan = data;
        return 'New scan: shown when you let go';
    }
    waitingScan = null;
    // Also after a scan without devices: only now there is something to show
    const first = cy.nodes().length === 0;
    // Every scan has its own time and list of changes, also when the cabling is the same
    const graph = ({ timestamp, generatedEpoch, lldpScanId, changes, ...rest }) => JSON.stringify(rest);
    const outcome = !first && graph(data) === graph(topologyData) ? '' : drawScan(data);
    topologyData = data;
    if (first) followLink();
    
    if (contextMenuTarget && contextMenuTarget.removed()) hideContextMenu();
    if (linkContextMenuTarget && linkContextMenuTarget.removed()) hideLinkContextMenu();
    showListButtons(topologyLists.kind);
    topologyLists.refresh();
    renderDetails();
    if (devicePlaces && !devicePlacesFailed) loadPlaces();
    return outcome ? 'New scan: ' + outcome : 'New scan: nothing changed';
}

function showWaitingScan() {
    if (!waitingScan) return;
    takeScan(waitingScan);
    updateStatus();
    updateAge();
}

/**
 * Which device stands in which row. Only when this changes is the map laid
 * out again.
 */
function rowSignature() {
    return laidOutNodes().map(node => [node.id(), node.data('level'), node.data('staggerRow')].join('\u0000')).sort().join('\u0001');
}

/**
 * Bring the map in step with a scan: what is gone is taken off, what is new is
 * added, what changed gets its new look. The rest is not touched, and neither
 * are the view, the selection, the filters and the open windows. Returns what
 * was different, in words.
 */
function drawScan(data) {
    const first = cy.nodes().length === 0;
    const model = TopologyV2Layout.buildModel(data);
    const problems = TopologyMapTools.problems(model);
    const wanted = new Map(convertToCytoscapeFormat(data, model, problems).map(element => [element.data.id, element.data]));
    const rows = first ? '' : rowSignature();
    
    // A cable that is now listed from its other end is drawn anew: the library
    // has no way to turn a line around.
    const lost = cy.elements().filter(ele => {
        const now = wanted.get(ele.id());
        return !now || (ele.isEdge() && ele.data('source') !== now.source);
    });
    const count = { added: 0, removed: 0, cables: 0 };
    const turned = new Map();
    lost.forEach(ele => {
        if (ele.isNode()) count.removed++;
        else if (!wanted.has(ele.id())) count.cables++;
        else turned.set(ele.id(), { selected: ele.selected(), state: ele.data('state') });
    });
    
    selecting = true;
    let looks = false;
    let added = null;
    cy.batch(() => {
        lost.remove();
        cy.elements().forEach(ele => {
            const now = wanted.get(ele.id());
            wanted.delete(ele.id());
            // A layer or an icon chosen in the menu outlasts the scan
            const edited = ele.scratch('_edited') || {};
            const changes = {};
            let any = false;
            Object.keys(now).forEach(key => {
                if (ele.data(key) === now[key]) return;
                if (key === 'level' ? edited.level : edited.icon && key in iconData('switch')) return;
                changes[key] = now[key];
                any = true;
            });
            if (!any) return;
            if (ele.isNode()) looks = looks || 'icon' in changes || 'unreachable' in changes;
            else if ('state' in changes) count.cables++;
            ele.data(changes);
        });
        added = cy.add(Array.from(wanted.values(), data => ({ data: data, selected: (turned.get(data.id) || {}).selected === true })));
        // What the switches of the toolbar say goes for these as well
        if (!showHostnames) added.nodes().style('text-opacity', 0);
        if (!showPorts) added.edges().style('text-opacity', 0);
        added.nodes().forEach(node => node.data('form', 'below'));
    });
    selecting = false;
    count.added = added.nodes().length;
    added.edges().forEach(edge => {
        const before = turned.get(edge.id());
        if (!before || before.state !== edge.data('state')) count.cables++;
    });
    
    topologyModel = model;
    topologyProblems = problems.length;
    if (!first) placeBesideNeighbours(added.nodes());
    applyFilters();
    if (first) {
        stageSize = cy.width() + 'x' + cy.height();
        setLayout(currentLayout, { animate: false });
    } else if (rowSignature() !== rows) {
        layoutAgain(true, added.nodes());
    } else if (looks || count.added || count.removed) {
        createIconOverlays();
    }
    updateFocus();
    updateSelectionCount();
    if (!first) syncAddress();
    
    const said = (number, one, many, what) => number ? [`${number} ${number === 1 ? one : many} ${what}`] : [];
    const outcome = [
        ...said(count.added, 'device', 'devices', 'added'),
        ...said(count.removed, 'device', 'devices', 'removed'),
        ...said(count.cables, 'cable', 'cables', 'changed')
    ].join(', ');
    if (!first && outcome) showNotification('New scan: ' + outcome);
    return outcome;
}

function updateStatus() {
    document.getElementById('status').title = 'Links: every cable once, those to servers and firewalls too';
    document.getElementById('status').textContent = topologyData
        ? `${cy.nodes().length} nodes, ${cy.edges().length} links` : '❌ No topology data';
    const note = document.getElementById('refreshNote');
    note.hidden = !topologyData || !topologyError;
    note.textContent = note.hidden ? '' : `Refresh failed (${topologyError}) · Showing last valid topology`;
}

/**
 * How old the map is. Also looked at while nothing new arrives: a page that
 * stays open turns old by itself.
 */
function updateAge() {
    if (!topologyData) return;
    const age = TopologyMapTools.freshness({
        written: TopologyMapTools.writtenAt(topologyData, topologyModified),
        now: Date.now() / 1000 + clockOffset,
        limit: collectionLimit
    });
    const timestamp = document.getElementById('topologyTimestamp');
    timestamp.textContent = '◷ ' + age.text;
    timestamp.title = age.title;
    timestamp.classList.toggle('old', age.old);
}

/**
 * How long a map stays current, and whether the session still is one. No
 * answer at all says neither: what was known before stays.
 */
async function checkCollection() {
    let answered = false;
    const state = await TopologyMapTools.collection(async url => {
        const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
        answered = response.ok || response.status === 401;
        return response;
    });
    if (!answered) return;
    collectionLimit = state.limit;
    signedOut = state.signedOut;
    document.getElementById('signedOutNote').hidden = !signedOut;
    updateAge();
    renderDetails();
}

/**
 * Rack and unit of the devices, from the inventory. When they cannot be read
 * the last known ones stay, and Port Details says that they are not current.
 */
async function loadPlaces() {
    try {
        const response = await fetch(TopologyV2Details.SOURCES.locations, { credentials: 'same-origin', cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const locations = await response.json();
        if (!locations || locations.success === false || !locations.locations) throw new Error('no locations');
        devicePlaces = TopologyV2Details.index({ locations: locations });
        devicePlacesFailed = false;
    } catch (error) {
        devicePlacesFailed = true;
    }
    topologyLists.refresh();
    renderDetails();
}

/**
 * The two buttons that open a list, with what it holds. `open` is the list
 * that is shown now.
 */
function showListButtons(open) {
    const endpoint = name => !!(topologyModel && (topologyModel.nodes.get(name) || {}).endpoint);
    const changes = TopologyMapTools.changes(topologyData, { endpoint });
    const numbers = {
        problems: topologyData ? topologyProblems.toLocaleString('en-US') : '',
        changes: changes.recorded ? changes.rows.length.toLocaleString('en-US') : ''
    };
    Object.keys(numbers).forEach(kind => {
        const button = document.getElementById('btn-' + kind);
        // The keyboard goes back to where it opened the list
        if (!open && button.getAttribute('aria-pressed') === 'true' && topologyLists &&
            topologyLists.element.contains(document.activeElement)) button.focus();
        button.setAttribute('aria-pressed', String(open === kind));
        button.classList.toggle('active', open === kind);
        button.querySelector('.count').textContent = numbers[kind];
    });
}

/**
 * Show what the address of the page asks for: a device, a link between two,
 * the problems. This page has no traced paths: of those it shows the start.
 */
function followLink() {
    const view = TopologyMapTools.readLink(location.search);
    if (view.problems) {
        document.getElementById('toggleProblems').checked = true;
        toggleProblems(true);
    }
    const found = view.device && (view.peer
        ? showLink({ device: view.device }, { device: view.peer }, { animate: false })
        : showDevice(view.device, { animate: false }));
    addressTimer = 0;
    // From here on the names are written the way the map spells them
    if (found && !view.to) syncAddress();
}

// null until the address the page was opened with has been followed
let addressTimer = null;

/**
 * Keep the address in step with what is looked at, so that it can be sent to
 * someone. Selecting many devices to move them is not looking at them.
 */
function syncAddress() {
    if (addressTimer === null || selectMode) return;
    clearTimeout(addressTimer);
    addressTimer = setTimeout(() => {
        const nodes = cy.nodes(':selected');
        const edges = cy.edges(':selected');
        const view = { problems: showProblemsOnly };
        if (nodes.length === 1 && !edges.length) {
            view.device = nodes[0].data('label');
        } else if (edges.length && !nodes.length) {
            const { srcDevice, tgtDevice } = edges[0].data();
            const pair = [srcDevice, tgtDevice].sort().join('\u0000');
            if (edges.every(edge => [edge.data('srcDevice'), edge.data('tgtDevice')].sort().join('\u0000') === pair)) {
                // The end the address names first stays the first
                const turned = (TopologyMapTools.readLink(location.search).device || '').toLowerCase() === tgtDevice.toLowerCase();
                view.device = turned ? tgtDevice : srcDevice;
                view.peer = turned ? srcDevice : tgtDevice;
            }
        }
        const query = TopologyMapTools.writeLink(view, location.search);
        if (query !== location.search) history.replaceState(history.state, '', location.pathname + query + location.hash);
    }, 0);
}

function copyLink() {
    TopologyMapTools.copyText(location.href).then(done => {
        showNotification(done ? 'Copied: ' + location.href : 'The browser did not allow copying: take the address from its address bar');
    });
}

/**
 * A line at the upper edge of the map, '' takes it away
 */
function showStageNote(text) {
    document.getElementById('stageNoteText').textContent = text;
    document.getElementById('stageNote').hidden = !text;
}

// Leaving the page would lose what is in the editor
window.addEventListener('beforeunload', function(event) {
    if (!configEditorDirty() || !document.getElementById('configEditorModal').classList.contains('show')) return;
    event.preventDefault();
    event.returnValue = '';
});

// Initialize when DOM is ready
document.addEventListener('DOMContentLoaded', initCytoscape);
document.addEventListener('DOMContentLoaded', resumeTopologyLLDPJob);
