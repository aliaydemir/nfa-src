/* Wiring Results. Keep port observations separate from physical links.
 * Topology enriches the axes. Only the LLDP report supplies wiring evidence.
 */
(function (root, build) {
    'use strict';
    if (typeof module === 'object' && module.exports) module.exports = build(() => require('./css/analysis-scope.js'));
    else root.NFACablingMatrix = build(() => root.NFAAnalysisScope);
})(typeof self !== 'undefined' ? self : this, function (scope) {
    'use strict';

    const collator = new Intl.Collator('en', {numeric: true, sensitivity: 'base'});
    const compare = (a, b) => collator.compare(a, b) || a.localeCompare(b);
    const clean = v => /^(?:none|n\/a|tbd|unknown|[-?]+)$/i.test(String(v ?? '').trim()) ? '' : String(v ?? '').trim();
    const key = value => String(value ?? '').trim().toLowerCase().replace(/\.$/, '');
    const tuple = (...fields) => JSON.stringify(fields);
    const portKey = (n,p) => tuple(key(n), clean(p));
    const add = (m,k,v) => { if (!m.has(k)) m.set(k, []); m.get(k).push(v); };
    const distinct = values => [...new Set(values.filter(Boolean))];
    const single = values => { const v = distinct(values); return v.length === 1 ? v[0] : ''; };
    // Match device_locations.resolve_locations while displaying the first
    // spelling from the source file. Rack identifiers are not DNS names.
    const rackKey = rack => clean(rack).toLowerCase();
    function rackNames(values) {
        const names = new Map();
        for (const name of values) {
            const id = rackKey(name);
            if (id && !names.has(id)) names.set(id, name);
        }
        return [...names.values()];
    }
    const wiring = {
        device:['Wrong device','D'], port:['Wrong port','P'], down:['Link down','×'],
        unreachable:['Unreachable','?'], silent:['No LLDP','–'], unknown:['Unresolved','!'], ok:['Verified','•']
    };
    const quality = {
        critical:['Critical','!'], warning:['Warning','▲'], unknown:['Unrated','?'], ok:['Healthy','•']
    };
    const mismatch = s => s === 'device' || s === 'port';
    const worst = (levels, states) => Object.keys(levels).find(s => states.includes(s)) || 'unknown';

    function classify(c, unavailable) {
        if (!clean(c.localPort) || c.ambiguity) return 'unknown';
        if (c.portStatus === 'DOWN') return 'down';
        if (c.lldpStatus === 'No-Info') return unavailable ? 'unreachable' : 'silent';
        if (!clean(c.expectedDevice) || !clean(c.expectedPort) || !clean(c.actualDevice)) return 'unknown';
        // The validator resolves device aliases and port spelling for a Pass.
        if (c.lldpStatus === 'Pass') return clean(c.actualPort) ? 'ok' : 'unknown';
        if (c.lldpStatus !== 'Fail') return 'unknown';
        if (key(c.actualDevice) !== key(c.expectedDevice)) return 'device';
        return clean(c.actualPort) && c.actualPort !== c.expectedPort ? 'port' : 'unknown';
    }

    function topology(data, scanId, layout, v3) {
        const result = new Map();
        if (!data || !Array.isArray(data.nodes)) return result;
        // Never borrow a reachability verdict from a different collection.
        const same = /^[a-f0-9]{32}$/.test(scanId) && data.lldpScanId === scanId;
        const model = layout.buildModel({nodes:data.nodes,layerSource:data.layerSource});
        const {planeOf,railOf} = v3.facets(model);
        const managed = new Set(data.nodes.filter(n => n?.managed === true).map(n => n.name));
        for (const [name,n] of model.nodes) {
            result.set(key(name), {block:n.block, role:n.icon, endpoint:n.endpoint, ours:managed.has(name) && !n.endpoint, plane:planeOf.get(name),
                rail:railOf.get(name), unreachable:same && n.unreachable});
        }
        return result;
    }

    // Classify planned ends only. A mispatch must stay in its expected cell.
    function endpoint(name, nodes) {
        const n = nodes.get(key(name)) || {};
        const short = key(name).split('.')[0];
        const has = re => re.test(short);
        const storage = has(/(?:^|[-_])(?:storage|vast|stor)\d*(?:[-_]|$)/);
        // A switch that NFA reads is none of these: gpu-leaf-01, storage-leaf-01 and sw-srv-r01 are for them. A server can stand in its list as well
        const ours = n.ours && has(/(?:^|[-_])(?:sw|switch|leaf|spine|tor|rail|agg|access)\d*(?:[-_]|$)/);
        let role = 'Device';
        if (!ours && has(/(?:^|[-_])(?:gpu|dgx|hgx)\d*(?:[-_]|$)/)) role = 'GPU';
        else if (!ours && storage) role = 'Storage';
        else if (has(/(?:^|[-_])(?:border|brdr|gateway)\d*(?:[-_]|$)/)) role = 'Border';
        else if (n.role === 'firewall' || has(/(?:^|[-_])(?:fw|firewall)\d*(?:[-_]|$)/)) role = 'Firewall';
        else if (has(/(?:^|[-_])(?:sspine|super[-_]?spine|core)\d*(?:[-_]|$)/)) role = 'Super spine';
        else if (has(/(?:^|[-_])spine\d*(?:[-_]|$)/)) role = 'Spine';
        else if (has(/(?:^|[-_])(?:leaf|rail)\d*(?:[-_]|$)/) || n.rail) role = 'Leaf';
        else if (has(/(?:^|[-_])tor\d*(?:[-_]|$)/)) role = 'ToR';
        else if (n.endpoint || !ours && has(/(?:^|[-_])(?:cpu|srv|server|host)\d*(?:[-_]|$)/)) role = 'Host';
        // su1-r4 is the leaf of rail 4; in r01-srv05 and compute-r03-n07 it is the rack
        else if (has(/(?:^|[-_])r\d*(?:[-_]|$)/)) role = 'Leaf';
        const label = n.block || short;
        const plane = n.plane || (!n.block && scope().classifyHost(short).plane) || '';
        const rail = n.rail || (plane && role === 'Leaf' && short.match(/(?:^|[-_])(?:leaf|rail|r)[-_]?0*(\d+)$/)?.[1]) || '';
        let fabric = '';
        if (/^(?:oobm?|mgmt|management)(?:[-_ ]|$)/i.test(label)) fabric = 'OOB';
        else if (scope().classifyHost(label).fabric === 'NS') fabric = 'NS';
        else if (plane || /^(?:ew|east[-_ ]?west|compute|back[-_ ]?end|be|bk)(?:[-_ ]|$)/i.test(label)) fabric = 'EW';
        else if (n.block) fabric = n.block;
        return {name,role,plane,rail,fabric,storage};
    }

    const rank = ['GPU','Storage','Host','Firewall','ToR','Device','Leaf','Spine','Super spine','Border'];
    const order = (a,b) => rank.indexOf(a.role) - rank.indexOf(b.role) || compare(a.name,b.name);
    function describe(c, nodes, design) {
        const ends = [endpoint(c.localDevice, nodes), endpoint(clean(c.expectedDevice) || 'Unplanned', nodes)].sort(order);
        const [a,b] = ends;
        const plane = single([a.plane,b.plane]);
        const rail = single([a.rail,b.rail]);
        const roles = ends.map(x=>x.role);
        const kind = design?.connection_type;
        const storage = a.storage || b.storage || ['storage','vast'].includes(kind);
        let fabric = single([a.fabric,b.fabric]);
        if (a.fabric && b.fabric && a.fabric !== b.fabric) fabric = 'Interconnect';
        if (!fabric) {
            if (kind === 'oob' || kind === 'mgmt') fabric = 'OOB';
            else if (storage) fabric = 'Storage';
            else if (roles.includes('Border') || roles.includes('Firewall')) fabric = 'Edge';
            else fabric = 'Other';
        }
        const compute = fabric === 'EW' && !!plane && !!rail && ['GPU','Host','Device'].includes(a.role);
        const type = storage ? 'Storage' : roles.includes('Border') || roles.includes('Firewall') ? 'Edge'
            : roles.includes('GPU') ? 'GPU' : roles.includes('Host') ? 'Host' : 'Switch';
        const title = a.role === b.role ? (a.role === 'Device' ? 'Device pairs' : a.role + ' pairs') : roles.join(' ↔ ');
        return {fabric,plane,rail,compute,type,title, row:a.name, col:b.name};
    }

    function physical(observations) {
        if (observations.some(o=>o.designConflict)) return {conflict:true};
        const mapped = observations.filter(o=>o.design);
        const result = {};
        for (const field of ['compute_tray_id','shuffle_box_id','cassette_id','shuffle_port','bundle_id']) {
            const ids = distinct(mapped.map(o=>clean(o.design[field])));
            if (ids.length > 1) return {conflict:true};
            result[field] = ids[0] || '';
        }
        return result;
    }

    function buildLinks(connections, {nodes = new Map(), designFor, qualityFor, rackFor} = {}) {
        const links = new Map();
        connections.forEach((c,i) => {
            const local = portKey(c.localDevice,c.localPort);
            const expected = portKey(c.expectedDevice,c.expectedPort);
            const full = clean(c.localPort) && clean(c.expectedDevice) && clean(c.expectedPort);
            const pair = full ? tuple(...[local,expected].sort()) : tuple(local,expected,i);
            const state = classify(c,nodes.get(key(c.localDevice))?.unreachable);
            const design = designFor?.(c);
            const o = {c,state,local,expected, quality:qualityFor?.(c.localDevice,c.localPort),
                designConflict:!!design?.conflict,
                design:design && !design.unresolved && !design.local_port_guess && !design.peer_port_guess ? design : null};
            // Collapse only inverse observations. Never coalesce duplicate local
            // rows or parallel cables between the same two switches.
            const prev = links.get(pair);
            if (prev && prev.obs.length === 1 && prev.obs[0].local === expected && local !== expected) {
                prev.obs.push(o);
            } else {
                const id = prev ? tuple(pair,i) : pair;
                links.set(id,{id,obs:[o]});
            }
        });
        for (const link of links.values()) {
            const {obs} = link;
            link.state = worst(wiring,obs.map(o=>o.state));
            link.qState = worst(quality,obs.map(o=>o.quality?.state || 'unknown'));
            obs.sort((a,b)=>Object.keys(wiring).indexOf(a.state)-Object.keys(wiring).indexOf(b.state));
            const main = obs[0];
            const d = obs.find(o=>o.design)?.design;
            Object.assign(link, describe(main.c,nodes,d), physical(obs));
            const rack = n => {
                const resolved = rackFor?.(n);
                if (resolved === false) {
                    link.locationsUnavailable = true;
                    return '';
                }
                if (resolved === null) {
                    (link.locationConflicts ??= []).push(n);
                    return '';
                }
                return clean(resolved) || single(rackNames(obs.map(o=>key(o.c.localDevice) === key(n) ? clean(o.design?.local_rack) : clean(o.design?.peer_rack))));
            };
            link.rack = rack(link.row);
            // Tray IDs are only comparable within the row endpoint's rack.
            if (link.locationConflicts || link.locationsUnavailable) link.compute_tray_id = '';
            link.peerRack = rack(link.col);
            link.swap = false;
        }
        // Hosts often do not run a collector. Detect reciprocal swaps from
        // the two local observations alone, also across different switches.
        const expectedEnds = new Map();
        for (const link of links.values()) for (const o of link.obs) {
            if (mismatch(o.state)) add(expectedEnds,o.expected, {o,link});
        }
        for (const link of links.values()) for (const o of link.obs) {
            if (!mismatch(o.state)) continue;
            const candidates = expectedEnds.get(portKey(o.c.actualDevice,o.c.actualPort));
            if (candidates?.length !== 1 || expectedEnds.get(o.expected).length !== 1) continue;
            const other = candidates[0];
            if (other.link !== link && portKey(other.o.c.actualDevice,other.o.c.actualPort) === o.expected) {
                link.swap = true;
                link.other = other.o.c;
            }
        }
        return [...links.values()];
    }

    function groups(links) {
        const map = new Map();
        for (const l of links) {
            const tray = l.compute_tray_id;
            const box = l.shuffle_box_id;
            // Tray labels repeat across racks. An unknown rack only permits
            // comparisons between the ports of the very same device.
            const trayKey = tray && (l.rack ? tuple('rack', rackKey(l.rack), tray) : tuple('device', key(l.row), tray));
            const keys = [
                ['Shuffle box',box], ['Cassette',box && l.cassette_id ? tuple(box,l.cassette_id) : ''],
                ['Compute tray',trayKey], ['Bundle',l.bundle_id], ['Device',l.row], ['Peer',l.col],
                ['Plane',l.plane], ['Rail',l.rail && tuple(l.plane,l.rail)]
            ];
            l.groups = [];
            for (const [kind,value] of keys) {
                if (!value) continue;
                const id = tuple(l.fabric,kind,value);
                if (!map.has(id)) {
                    const label = kind === 'Compute tray' ? [l.rack || l.row,tray].join(' / ')
                        : kind === 'Cassette' ? box+' / '+l.cassette_id : kind === 'Rail' ? l.plane+' / '+l.rail : value;
                    map.set(id,{id, kind,label, links:[], wrong:0, paths:new Set()});
                }
                const group = map.get(id);
                group.links.push(l);
                if (mismatch(l.state)) {
                    group.wrong++;
                    if (kind === 'Compute tray' && box) group.paths.add(box);
                    if ((kind === 'Shuffle box' || kind === 'Cassette') && tray && l.rack) group.paths.add(trayKey);
                }
                l.groups.push(group);
            }
        }
        return [...map.values()];
    }

    // Prefer a common path across independent trays (or the reverse).
    // A large fabric alone will naturally contain more bad cables.
    function priority(a,b) {
        return Number(b.paths.size>1)-Number(a.paths.size>1) ||
            b.wrong/b.links.length-a.wrong/a.links.length || b.wrong-a.wrong;
    }

    function hint(group) {
        const wrong = group.links.filter(l=>mismatch(l.state));
        const count = f => distinct(wrong.map(f)).length;
        if (!wrong.length) return group.links.every(l=>l.state==='ok')
            ? 'All visible links in this group match LLDP.'
            : 'No confirmed miswire here. Resolve missing or ambiguous observations first.';
        const intro = wrong.length+' of '+group.links.length+' visible links have a different device or port. ';
        if ((group.kind==='Shuffle box' || group.kind==='Cassette') && count(l=>l.rack && l.compute_tray_id && tuple(rackKey(l.rack),l.compute_tray_id))>1)
            return intro+'Several trays share this path. Check patch positions and labels before suspecting the hardware.';
        if ((group.kind==='Compute tray' || group.kind==='Device') && count(l=>l.shuffle_box_id)>1)
            return intro+'The mismatches span several boxes. Check the NIC order and labels on this tray.';
        if (group.kind==='Rail' && count(l=>l.row)>1) return intro+'Check the leaf ports and labels on this rail.';
        if (group.kind==='Plane' && count(l=>l.rail)>1) return intro+'Check the cable plan across rails on this plane.';
        return intro+'Compare both ends with the cable plan.';
    }

    function sections(links) {
        const map = new Map();
        for (const l of links) {
            const part = l.compute ? '' : l.plane;
            const id = tuple(l.fabric,l.title,part,l.compute);
            if (!map.has(id)) map.set(id, {id, label:[l.fabric,part,l.title].filter(Boolean).join('  ·  '),
                compute:l.compute, rows:new Map(), columns:new Map(), links:[]});
            const section = map.get(id);
            if (!section.rows.has(l.row)) section.rows.set(l.row,new Map());
            add(section.rows.get(l.row),l.col,l);
            section.columns.set(l.col,l);
            section.links.push(l);
        }
        const sorted = [...map.values()];
        for (const s of sorted) {
            s.rowNames = [...s.rows.keys()].sort(compare);
            s.colNames = [...s.columns.keys()].sort((a,b)=>{
                const x = s.columns.get(a), y = s.columns.get(b);
                return s.compute && (compare(x.plane,y.plane) || compare(x.rail,y.rail)) || compare(a,b);
            });
        }
        return sorted.sort((a,b)=>Number(b.compute)-Number(a.compute) || b.links.length-a.links.length || compare(a.label,b.label));
    }

    // The headings of a compute grid: R1, and in a fabric of several units, where each has a
    // leaf for rail 1, with the part of the name that tells them apart: R1 su2.
    function railHeadings(section, show = name => name) {
        const rails = new Map(), headings = new Map();
        for (const name of section.colNames) {
            const {plane,rail} = section.columns.get(name);
            add(rails,tuple(plane,rail),name);
        }
        for (const names of rails.values()) {
            const parts = names.map(name=>show(name).split(/[-_.]/));
            names.forEach((name,i)=>headings.set(name,['R'+section.columns.get(name).rail,
                ...parts[i].filter((part,k)=>parts.some(other=>other[k] !== part))].join(' ')));
        }
        return headings;
    }


    // Build all DOM labels with textContent. Device names, aliases, LLDP
    // neighbors and the active design can all contain arbitrary text.
    function el(parent,tag,cls,text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text != null) node.textContent = text;
        parent.append(node);
        return node;
    }
    function button(parent,cls,text,action,pressed) {
        const b = el(parent,'button',cls,text);
        b.type = 'button';
        if (pressed != null) b.setAttribute('aria-pressed',String(pressed));
        b.addEventListener('click',action);
        return b;
    }
    function fields(parent,pairs) {
        const list = el(parent,'dl');
        for (const [label,value] of pairs) if (value) {
            el(list,'dt','',label);
            el(list,'dd','',value);
        }
    }
    function init(api) {
        const byId = id => document.getElementById(id);
        const panel = byId('cm-panel');
        const filters = {fabric:'', type:'', plane:'', rail:'', rack:'', state:''};
        const showDevice = api.device, showPort = api.port;
        const pair = (d,p) => clean(d) ? showDevice(d) + (clean(p) ? ' / ' + showPort(p) : '') : '—';
        let layer = 'wiring', report, nodes = new Map(), metrics, loading = false, expanded = false;
        let links = [], visible = [], selected, outlined, frames = [], page = new Map();
        let graphVersion = 0, qualityVersion = 0, timer, graphNote = '';
        const grade = link => layer === 'quality' ? link.qState : link.state;
        const palette = () => layer === 'quality' ? quality : wiring;
        const issues = l => layer === 'wiring' ? l.state !== 'ok' : ['critical','warning'].includes(l.qState);
        const matches = (l,field,value) => !value || (field === 'state' ?
            value === 'issues' ? issues(l) : grade(l) === value :
            field === 'rack' ? rackKey(l.rack) === rackKey(value) || rackKey(l.peerRack) === rackKey(value) : l[field] === value);
        const reset = () => { for (const k in filters) filters[k]=''; page.clear(); };
        const change = (field,value) => {
            if (field === 'fabric') reset();
            if (field === 'plane') filters.rail = '';
            filters[field] = value;
            outlined = null;
            page.clear();
            draw();
        };

        async function fetchTopology(scan) {
            const request = ++graphVersion;
            const ctrl = new AbortController();
            const timeout = setTimeout(()=>ctrl.abort(),15000);
            try {
                const res = await fetch('/topology/topology.js',{cache:'no-store',signal:ctrl.signal});
                if (!res.ok) throw new Error();
                const text = await res.text();
                const data = JSON.parse(text.slice(text.indexOf('{'),text.lastIndexOf('}')+1));
                if (request !== graphVersion) return;
                nodes = topology(data,scan,window.TopologyV2Layout,window.TopologyV3Layout);
                graphNote = scan && data.lldpScanId === scan ? '' : 'No matching topology scan. Reachability is unconfirmed.';
            } catch (_) {
                if (request === graphVersion) graphNote = 'Topology unavailable. Using device names and LLDP only.';
            } finally {
                clearTimeout(timeout);
                if (request === graphVersion) schedule();
            }
        }

        async function fetchQuality() {
            const version = ++qualityVersion;
            loading = true;
            metrics = null;
            schedule();
            let result;
            try { result = await window.NFACablingQuality.load(); }
            catch (_) { result = {note:'Port measurements unavailable.'}; }
            if (version !== qualityVersion) return;
            metrics = result;
            loading = false;
            schedule();
        }

        function refresh() {
            const next = api.report();
            if (next !== report) {
                report = next;
                graphNote = '';
                nodes = new Map();
                fetchTopology(api.scan());
                if (layer === 'quality') fetchQuality();
            }
            const rows = api.rows();
            links = buildLinks(rows,{nodes,designFor:api.design,rackFor:api.rack,qualityFor:metrics?.lookup});
            if (api.focus) {
                const [name,port] = api.focus;
                selected = links.find(l=>l.obs.some(o=>o.c.localDevice===name && o.c.localPort===port))?.id;
                api.focus = null;
            }
            draw();
        }
        function schedule() {
            clearTimeout(timer);
            timer = setTimeout(refresh,35);
        }
        function selectFilter(bar,field,label,values) {
            const options = (field === 'rack' ? rackNames(values) : distinct(values)).sort(compare);
            if (field === 'rack' && filters.rack) {
                filters.rack = options.find(name => rackKey(name) === rackKey(filters.rack)) || filters.rack;
            }
            if (!options.length && !filters[field]) return;
            const s = el(bar,'select','cm-select');
            s.setAttribute('aria-label',label);
            s.dataset.field = field;
            s.add(new Option('All '+label.toLowerCase(),''));
            for (const value of options) s.add(new Option(label==='Rails' ? 'Rail '+value : value,value));
            if (filters[field] && !options.includes(filters[field])) s.add(new Option(filters[field]+' (0)',filters[field]));
            s.value = filters[field];
            s.addEventListener('change',()=>change(field,s.value));
        }

        function controls(parent) {
            const top = el(parent,'div','cm-line');
            const heading = el(top,'div');
            el(heading,'h2','',layer === 'wiring' ? 'LLDP verification' : 'Port measurements');
            el(heading,'p','cm-sub',visible.length+' / '+links.length+' links · '+visible.reduce((n,x)=>n+x.obs.length,0)+' port records');
            const modes = el(top,'div','cm-switch');
            for (const [id,label] of [['wiring','Cabling health'],['quality','Link quality']]) {
                button(modes,'',label,()=>{
                    if (layer === id) return;
                    layer = id;
                    filters.state = '';
                    outlined = null;
                    page.clear();
                    if (id==='quality') fetchQuality();
                    else { qualityVersion++; metrics = null; loading = false; }
                    refresh();
                },layer===id);
            }
            const bar = el(parent,'div','cm-filters');
            const fabricBar = el(bar,'div','cm-fabrics');
            const counts = new Map();
            for (const l of links) counts.set(l.fabric,(counts.get(l.fabric)||0)+1);
            const fabrics = [...counts.keys()].sort((a,b)=>counts.get(b)-counts.get(a) || compare(a,b));
            if (filters.fabric && !counts.has(filters.fabric)) fabrics.push(filters.fabric);
            for (const id of ['',...fabrics]) {
                const b = button(fabricBar,'',id || 'All',()=>change('fabric',id),filters.fabric===id);
                el(b,'span','',id ? counts.get(id)||0 : links.length);
            }
            const filtered = links.filter(l=>matches(l,'fabric',filters.fabric));
            selectFilter(bar,'type','Roles',filtered.map(l=>l.type));
            selectFilter(bar,'plane','Planes',filtered.map(l=>l.plane));
            selectFilter(bar,'rail','Rails',filtered.filter(l=>matches(l,'plane',filters.plane)).map(l=>l.rail));
            selectFilter(bar,'rack','Racks',filtered.flatMap(l=>[l.rack,l.peerRack]));
            if (Object.values(filters).some(Boolean)) button(bar,'cm-reset','Reset matrix',()=>change('fabric',''));
            const legend = el(parent,'div','cm-legend');
            const subset = links.filter(l=>Object.keys(filters).every(f=>f==='state'||matches(l,f,filters[f])));
            for (const [state,[label,symbol]] of Object.entries(palette())) {
                const b = button(legend,'','',()=>change('state',filters.state===state?'':state),filters.state===state);
                el(b,'i','cm-'+state,symbol);
                el(b,'span','',label);
                el(b,'strong','',subset.filter(l=>grade(l)===state).length);
            }
            button(legend,'cm-issues','Issues only',()=>change('state',filters.state==='issues'?'':'issues'),filters.state==='issues');
            if (layer==='quality') {
                const line = el(parent,'div','cm-info');
                el(line,'span','',loading?'Loading port measurements…':[metrics?.time,metrics?.note].filter(Boolean).join(' · '));
                if (!loading) button(line,'cm-reset','Refresh quality',fetchQuality);
            } else if (graphNote && visible.some(l=>l.state==='silent')) el(parent,'p','cm-note',graphNote);
        }

        function details(side,link) {
            side.replaceChildren();
            const title = el(side,'div','cm-line');
            el(title,'span','cm-eyebrow','Selected link');
            const state = grade(link);
            el(title,'strong','cm-badge cm-'+state,palette()[state][0]);
            side.classList.toggle('cm-expanded',expanded);
            const expand = button(title,'cm-expand',expanded?'Close details':'Details',()=>{
                expanded = !expanded;
                details(side,link);
            });
            expand.setAttribute('aria-expanded',String(expanded));
            el(side,'h3','',showDevice(link.row));
            el(side,'div','cm-sub',[link.plane || link.fabric,link.rail && 'Rail '+link.rail,showDevice(link.col)].filter(Boolean).join(' · '));
            const focus = link.groups.find(g=>g.id===outlined);
            if (layer==='wiring' && focus) el(side,'p','cm-insight',focus.kind+' '+focus.label+' · '+hint(focus));
            button(side,'cm-open',api.cable ? 'View in Cable ↗' : 'View in Results ↗',()=>api.open(link.obs[0].c));
            if (api.map) button(side,'cm-open','Show on Map ↗',()=>api.map(link.row,link.col));
            for (const {c,state:s,quality:q} of link.obs) {
                const block = el(side,'div','cm-observation');
                const head = el(block,'div','cm-line');
                el(head,'strong','',pair(c.localDevice,c.localPort));
                el(head,'span','cm-sub',wiring[s][0]);
                fields(block,[['Expected',pair(c.expectedDevice,c.expectedPort)],
                    ['Observed',c.ambiguity || pair(c.actualDevice,c.actualPort)],
                    ['Port state',c.portStatus + (api.shut?.(c) ? ', shut by the switch: ' + api.shut(c) : '')]]);
                if (layer==='quality' && q) fields(block,[['BER',q.ber],['Link flap',q.flap],...q.details]);
            }
            const path = [['Rack',link.rack],['Peer rack',link.peerRack],['Compute tray',link.compute_tray_id],
                ['Shuffle box',link.shuffle_box_id],['Cassette',link.cassette_id],['Shuffle port',link.shuffle_port],['Bundle',link.bundle_id]];
            if (path.some(x=>x[1])) fields(side,path);
            if (link.conflict) el(side,'p','cm-note','Conflicting port assignments or path labels. Check the active design.');
            if (link.locationConflicts) el(side,'p','cm-note','Conflicting rack or unit for ' +
                link.locationConflicts.map(showDevice).join(', ') + '. Check the active locations and cabling plan.');
            if (link.other) el(side,'p','cm-insight','Possible swap with '+pair(link.other.localDevice,link.other.localPort)+'. Compare both port labels.');
            if (layer==='quality') {
                el(side,'p','cm-note','Quality reflects monitored local ports. A missing measurement or an incomplete sample cannot confirm a healthy link.');
                return;
            }
            el(side,'h4','','LLDP mismatches');
            el(side,'p','cm-sub','Select a group to highlight its visible links.');
            for (const group of link.groups) {
                const chosen = outlined === group.id;
                const b = button(side,'cm-group','',()=>{outlined = chosen ? null : group.id; mark();},chosen);
                const line = el(b,'span','cm-line');
                const label = ['Device','Peer'].includes(group.kind) ? showDevice(group.label) : group.label;
                el(line,'span','',group.kind+'  '+label);
                el(line,'strong','',group.wrong+' / '+group.links.length);
                const meter = el(b,'span','cm-meter');
                const counts = new Map();
                for (const l of group.links) counts.set(l.state,(counts.get(l.state)||0)+1);
                for (const [s,n] of counts) el(meter,'i','cm-'+s).style.flexGrow = n;
            }
            if (!link.compute_tray_id && !link.shuffle_box_id)
                el(side,'p','cm-sub','Tray and shuffle box groups require physical IDs in the active P2P design.');
        }

        function choose(link) {
            selected = link.id;
            if (!link.groups.some(g=>g.id===outlined)) outlined = null;
            if (!outlined && mismatch(link.state)) {
                const ranked = link.groups.filter(g=>g.wrong>1).sort(priority);
                outlined = ranked[0]?.id;
            }
        }

        function mark() {
            const link = visible.find(l=>l.id===selected);
            if (!link) return;
            const focus = layer==='wiring' && link.groups.find(g=>g.id===outlined);
            const lit = new Set(focus?.links || []);
            for (const [cell,x] of frames) {
                const current = x===link;
                cell.setAttribute('aria-pressed',String(current));
                cell.classList.toggle('cm-lit',lit.has(x));
                cell.classList.toggle('cm-related',!focus && (x.row===link.row || x.col===link.col));
                cell.tabIndex = current ? 0 : -1;
            }
            for (const grid of panel.querySelectorAll('.cm-grid')) {
                if (!grid.querySelector('.cm-cell[tabindex="0"]')) grid.querySelector('.cm-cell')?.setAttribute('tabindex','0');
            }
            details(byId('cm-side'),link);
        }

        // Keep the number of DOM nodes bounded even for a sparse fabric.
        // Pages select actual names rather than creating a dense global NxN.
        function grid(parent,s,paging) {
            const canvas = el(parent,'section','cm-card cm-plot');
            const head = el(canvas,'div','cm-line');
            el(head,'h3','',s.label);
            const problemCount = s.links.filter(issues).length;
            el(head,'span',problemCount?'cm-warning-text':'cm-sub',s.links.length+' links'+(problemCount?' · '+problemCount+' issues':''));
            const view = page.get(s.id) || {row:0,col:0};
            page.set(s.id,view);
            const pick = !paging && s.links.find(l=>l.id===selected);
            function axis(names,k,size) {
                const start = pick ? names.indexOf(pick[k]) : view[k];
                view[k] = Math.floor(Math.max(0,start)/size)*size;
                if (view[k]>=names.length) view[k] = 0;
                if (names.length>size) {
                    const nav = el(head,'div','cm-pager');
                    const seek = d=>{
                        view[k] += d*size;
                        // Navigate each axis independently, including sparse intersections.
                        const l = s.links.find(x => s.rowNames.slice(view.row,view.row+32).includes(x.row)
                            && s.colNames.slice(view.col,view.col+16).includes(x.col));
                        if (l) choose(l);
                        draw(s.id);
                    };
                    button(nav,'','‹',()=>seek(-1)).disabled = view[k]===0;
                    el(nav,'span','',(k==='row'?'Rows ':'Columns ')+(view[k]+1)+'–'+Math.min(view[k]+size,names.length)+' of '+names.length);
                    button(nav,'','›',()=>seek(1)).disabled = view[k]+size>=names.length;
                }
                return names.slice(view[k],view[k]+size);
            }
            const rows = axis(s.rowNames,'row',32), cols = axis(s.colNames,'col',16);
            const scroll = el(canvas,'div','cm-scroll');
            const grid = el(scroll,'div','cm-grid'+(s.compute?' cm-compute':''));
            grid.setAttribute('role','group');
            grid.setAttribute('aria-label',s.label);
            grid.style.setProperty('--cols',cols.length);
            const first = s.compute ? 3 : 2;
            const place = (e,r,c) => {e.style.gridRow = r; e.style.gridColumn = c; return e;};
            if (s.compute) {
                let i = 0;
                while (i<cols.length) {
                    const plane = s.columns.get(cols[i]).plane;
                    let j=i+1;
                    while (j<cols.length && s.columns.get(cols[j]).plane===plane) j++;
                    place(el(grid,'span','cm-plane',plane),1,(i+2)+' / span '+(j-i));
                    i=j;
                }
            }
            const colLabels = cols.map(c=>showDevice(c));
            const prefix = colLabels[0]?.match(/^(.+?)[-_]\d+$/)?.[1];
            const short = prefix && colLabels.every(x=>x.startsWith(prefix+'-') || x.startsWith(prefix+'_'));
            const headings = s.compute && railHeadings(s,showDevice);
            place(el(grid,'span','cm-axis cm-y',s.compute?'':' '+(short?prefix:'')),first-1,1);
            cols.forEach((c,j)=>{
                const label = s.compute ? headings.get(c) : short ? colLabels[j].slice(prefix.length+1) : colLabels[j];
                const node = place(el(grid,'span','cm-axis',label),first-1,j+2);
                node.title = showDevice(c);
            });
            const cells = [];
            rows.forEach((r,i)=>{
                const row = place(el(grid,'span','cm-axis cm-y',showDevice(r)),i+first,1);
                row.title = showDevice(r);
                cells[i]=[];
                cols.forEach((c,j)=>{
                    const set = s.rows.get(r).get(c);
                    if (!set) return;
                    const box = place(el(grid,'div','cm-slot'),i+first,j+2);
                    cells[i][j]=[];
                    set.forEach((l,k)=>{
                        const state = grade(l), [label,symbol] = palette()[state];
                        const cell = button(box,'cm-cell cm-'+state,symbol,()=>{choose(l);mark();});
                        const port = l.obs[0].c;
                        cell.title = pair(port.localDevice,port.localPort)+' → '+pair(port.expectedDevice,port.expectedPort)+' · '+label;
                        cell.setAttribute('aria-label',cell.title);
                        cells[i][j].push(cell);
                        frames.push([cell,l]);
                        cell.onkeydown = e=>{
                            const step = {ArrowUp:[-1,0],ArrowDown:[1,0],ArrowLeft:[0,-1],ArrowRight:[0,1]}[e.key];
                            if (!step) return;
                            e.preventDefault();
                            const [dy,dx]=step;
                            const adjacent = dx && cells[i][j][k+dx];
                            if (adjacent) { adjacent.click(); adjacent.focus(); return; }
                            for (let y=i+dy,x=j+dx;y>=0&&y<rows.length&&x>=0&&x<cols.length;y+=dy,x+=dx) {
                                const list = cells[y][x];
                                if (list) {
                                    const next = list[dx<0?list.length-1:0];
                                    next.click(); next.focus(); break;
                                }
                            }
                        };
                    });
                });
            });
        }


        function draw(pagedSection) {
            frames = [];
            visible = links.filter(l=>Object.keys(filters).every(f=>matches(l,f,filters[f])));
            panel.replaceChildren();
            controls(panel);
            api.onDraw(visible.length);
            if (!visible.length) {
                el(panel,'p','cm-note',links.length ? 'No links match the matrix filters.' : 'No links in this selection. Check the device search, Results filter and analysis scope.');
                return;
            }
            const clusters = groups(visible).filter(g=>g.wrong>1).sort(priority);
            if (layer === 'wiring' && clusters.length) {
                const bar = el(panel,'div','cm-clusters');
                el(bar,'strong','','Grouped miswires');
                for (const g of clusters.slice(0,4)) {
                    const label = ['Device','Peer'].includes(g.kind) ? showDevice(g.label) : g.label;
                    button(bar,'',g.kind+' '+label+' · '+g.wrong+' / '+g.links.length,()=>{
                        outlined = g.id;
                        choose(g.links.find(l=>mismatch(l.state)));
                        draw();
                        panel.querySelector('.cm-cell[aria-pressed="true"]')?.scrollIntoView({block:'nearest',inline:'nearest'});
                    },outlined===g.id);
                }
            }
            const list = sections(visible);
            // Show the first affected group above the fold on initial load.
            list.sort((a,b)=>Number(b.links.some(issues))-Number(a.links.some(issues)));
            const target = visible.find(l=>l.id===selected)
                || (layer === 'wiring' && (clusters[0]?.links.find(l=>mismatch(l.state))
                    || visible.find(l=>mismatch(l.state))))
                || list[0].links.find(issues) || list[0].links[0];
            choose(target);
            const body = el(panel,'div','cm-content');
            const plots = el(body,'div','cm-plots');
            const index = list.findIndex(s=>s.links.includes(target));
            const offset = Math.floor(index/8)*8;
            if (list.length>8) {
                const pager = el(plots,'div','cm-pager');
                const go = i=>{choose(list[i].links[0]);draw();};
                button(pager,'','‹',()=>go(offset-8)).disabled = !offset;
                el(pager,'span','','Groups '+(offset+1)+'–'+Math.min(offset+8,list.length)+' of '+list.length);
                button(pager,'','›',()=>go(offset+8)).disabled = offset+8>=list.length;
            }
            for (const s of list.slice(offset,offset+8)) grid(plots,s,s.id===pagedSection);
            const side = el(body,'aside','cm-card cm-detail');
            side.id = 'cm-side';
            side.setAttribute('aria-label','Link details');
            side.setAttribute('aria-live','polite');
            if (frames.some(([,link]) => link.id === selected)) {
                mark();
            } else {
                selected = outlined = null;
                expanded = false;
                el(side,'p','cm-note','No link in this page. Change rows or columns to inspect a connection.');
                for (const grid of panel.querySelectorAll('.cm-grid')) {
                    grid.querySelector('.cm-cell')?.setAttribute('tabindex','0');
                }
            }
            el(panel,'p','cm-sub cm-foot','One mark per cable. Blank positions have no visible record. Select a mark or use the arrow keys to inspect each end.');
        }

        return {refresh, exportRows:()=>visible.flatMap(l=>l.obs.map(o=>o.c))};
    }
    return {init, buildLinks, sections, railHeadings, groups, hint, topology, classify};
});
