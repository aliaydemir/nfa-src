/* 9 · provision: a new switch, from power-on to hostname */
SCENES.push(() => {
  const sc = new Scene('provision', 14, 12, 'Provision', 'PROVISION');
  const svg = sc.svg(), GX = [440, 800, 1160, 1520], GT = [2.4, 4.5, 6.7, 8.8], TY = 750, SY = 548;
  const st = sc.stack(120, 130, 1500, 'gap:8px');
  sc.h1(st, 'A new switch powers on.', .4, null, 72);
  sc.h1(st, '*Zero *manual *intervention.', 10.3, null, 72);
  const base = S(svg, 'line', { x1: 150, y1: TY, x2: 1770, y2: TY, stroke: 'var(--line-2)', 'stroke-width': 3, 'stroke-linecap': 'round' }); sc.draw(base, .6, 1.2);
  const prog = S(svg, 'line', { x1: 150, y1: TY, x2: 1770, y2: TY, stroke: 'var(--lime)', 'stroke-width': 3, 'stroke-linecap': 'round' });
  prog.setAttribute('pathLength', '1'); prog.style.strokeDasharray = '1 1';
  const names = ['DHCP', 'ZTP', 'DISCOVER', 'BASE CONFIG'];
  const subs = ['IP address assigned', 'OS check · password ·\nsudo · SSH key', 'identity verified\nagainst Inventory', 'base config · ZTP off ·\nhostname set'];
  GX.forEach((x, i) => {
    const o = S(svg, 'g', { transform: `translate(${x},${TY})` });
    const d0 = S(o, 'circle', { r: 20, fill: 'var(--ink)', stroke: 'var(--line-2)', 'stroke-width': 3 }); sc.fade(d0, .9 + i * .12, .4);
    const d1 = S(o, 'circle', { class: 'c', r: 20, fill: 'var(--lime)' }); sc.pop(d1, GT[i], .5);
    const nb = S(o, 'text', { y: 7, 'text-anchor': 'middle', style: 'font-size:20px;font-weight:700;fill:var(--mute)' }, String(i + 1)); sc.fade(nb, .9 + i * .12, .4);
    sc.fn((p, t) => { const s = t >= GT[i] ? '#0a0d09' : ''; if (nb._f !== s) { nb._f = s; nb.style.fill = s || 'var(--mute)'; } });
    const con = S(o, 'line', { x1: 0, y1: -24, x2: 0, y2: SY + 44 - TY, stroke: 'var(--lime)', 'stroke-width': 2, 'stroke-dasharray': '4 6' }); sc.fade(con, GT[i] - .1, .3); sc.out(con, GT[i] + 1.3, .4);
    const nm = H(sc.el, 'div', 'abs mono ctr', `left:${x - 170}px;top:${TY + 44}px;width:340px;font-size:25px;font-weight:700;letter-spacing:.18em;color:var(--paper)`, names[i]);
    sc.tw(nm, { o: [0, .35] }, .9 + i * .12, .4, E.lin); sc.tw(nm, { o: [.35, 1] }, GT[i], .3, E.lin);
    const sb = H(sc.el, 'div', 'abs mono ctr', `left:${x - 180}px;top:${TY + 88}px;width:360px;font-size:20px;line-height:1.45;color:var(--mute);white-space:pre-line`, subs[i]);
    sc.rise(sb, GT[i] + .25, 16, .5);
  });
  sc.fn((p, t) => {
    let x = 150; const stops = [[1.6, 150], [GT[0], GX[0]], [3.7, GX[0]], [GT[1], GX[1]], [5.9, GX[1]], [GT[2], GX[2]], [8.0, GX[2]], [GT[3], GX[3]]];
    for (let i = 1; i < stops.length; i++) if (t >= stops[i - 1][0]) x = lerp(stops[i - 1][1], stops[i][1], E.io(clamp((t - stops[i - 1][0]) / (stops[i][0] - stops[i - 1][0]))));
    const s = (1 - (x - 150) / 1620).toFixed(4); if (prog._d !== s) { prog._d = s; prog.style.strokeDashoffset = s; }
    const tr = `translate(${x.toFixed(1)}px,${SY}px)`; if (sw._t !== tr) { sw._t = tr; sw.style.transform = tr; }
  });
  const sw = S(svg, 'g'), nd = S(sw, 'g', { class: 'nd' });
  S(nd, 'rect', { class: 'body', x: -130, y: -40, width: 260, height: 80, rx: 13 });
  for (let i = 0; i < 12; i++) S(nd, 'rect', { class: 'pt', x: -106 + i * 16.4, y: -25, width: 11, height: 8, rx: 2 });
  const led = S(nd, 'circle', { cx: 108, cy: 20, r: 6, fill: 'var(--amber)' });
  sc.fn((p, t) => { const on = t >= 9.3; led.style.fill = on ? 'var(--lime)' : 'var(--amber)'; led.style.opacity = on ? '1' : (.45 + .55 * (.5 + .5 * Math.sin(t * 5))).toFixed(2); });
  const hn = S(nd, 'text', { x: -106, y: 26, style: 'font-size:24px;font-weight:600;text-anchor:start' });
  sc.fn((p, t) => { const s = t < 9.3 ? 'cumulus' : 'leaf-07'.slice(0, Math.round(clamp((t - 9.3) * 12, 0, 7))); if (hn._s !== s) { hn._s = s; hn.textContent = s; } });
  sc.tw(sw, { o: [0, 1] }, .7, .5, E.lin); sc.cls(nd, 'ok', 9.3);
  const badge = (label, x, t0, col) => {
    const o = S(sw, 'g', { transform: `translate(${x},-66)` }), g = S(o, 'g', { class: 'c' }), w = 26 + label.length * 11.4;
    S(g, 'rect', { x: -w / 2, y: -17, width: w, height: 34, rx: 17, fill: 'var(--ink-2)', stroke: `var(--${col})`, 'stroke-width': 2 });
    S(g, 'text', { y: 6.5, 'text-anchor': 'middle', style: `font-size:18px;font-weight:600;fill:var(--${col})` }, label); sc.pop(g, t0, .45); return g;
  };
  const b1 = badge('192.0.2.21', 0, GT[0] + .5, 'lime-2'); sc.tw(b1, { x: [0, -88] }, GT[1] + .45, .5, E.io);
  const b2 = badge('SSH key ✓', 92, GT[1] + .5, 'lime-2');
  sc.out(b1, GT[2] + .3, .3); sc.out(b2, GT[2] + .3, .3);
  badge('Provisioned', 0, GT[2] + .6, 'lime');
  sc.cue(.7, 'hum', { dur: 1.2, v: .022 }); sc.cue(.75, 'tick', { f: 1200, v: .04 });
  [1.6, 3.7, 5.9, 8.0].forEach(t => sc.cue(t, 'whoosh', { dur: .8, v: .04 }));
  GT.forEach((t, i) => { sc.cue(t, 'bell', { n: [74, 77, 81, 86][i], v: .06 }); sc.cue(t, 'pop', { f: 420, v: .04 }); });
  for (let i = 0; i < 7; i++) sc.cue(9.3 + i / 12, 'click', { v: .06 });
  sc.cue(10.3, 'chime', { notes: [74, 81, 86], v: .05 });
  return sc;
});

/* 10 · build: design workbooks in, files out; then the Ansible intent */
SCENES.push(() => {
  const sc = new Scene('build', 14.5, 12.8, 'Build', 'BUILD');
  const svg = sc.svg(), ga = S(svg, 'g'), gb = S(svg, 'g'), TB = 7.0;
  sc.h1(sc.stack(120, 130, 1500), 'Design workbooks in.\nInventory and topology files out.', .4, 6.5, 62);
  sc.h1(sc.stack(120, 130, 1500), 'Fabric Config edits\nthe Ansible intent.', TB, null, 62);
  sc.out(ga, 6.4, .5);
  const ha = [];
  // workbook
  const WX = 150, WY = 370, CWd = 96, CH = 44;
  S(ga, 'rect', { x: WX - 22, y: WY - 70, width: 5 * CWd + 44, height: 8 * CH + 104, rx: 16, fill: 'var(--panel)', stroke: 'var(--line-2)', 'stroke-width': 2 });
  [['P2P', 0], ['IPAM', 1]].forEach(([n, i]) => {
    S(ga, 'rect', { x: WX + i * 120, y: WY - 52, width: 108, height: 34, rx: 8, fill: i ? 'var(--ink-2)' : 'var(--lime)', 'fill-opacity': i ? 1 : .18, stroke: i ? 'var(--line-2)' : 'var(--lime)', 'stroke-width': 1.6 });
    S(ga, 'text', { x: WX + i * 120 + 54, y: WY - 29, 'text-anchor': 'middle', style: `font-size:17px;font-weight:700;letter-spacing:.1em;fill:${i ? 'var(--mute)' : 'var(--lime-2)'}` }, n);
  });
  S(ga, 'text', { x: WX + 5 * CWd, y: WY - 29, 'text-anchor': 'end', style: 'font-size:17px;font-weight:600;fill:var(--mute)' }, '.xlsx');
  for (let r = 0; r < 8; r++) for (let c = 0; c < 5; c++) {
    const cell = S(ga, 'rect', { x: WX + c * CWd + 3, y: WY + r * CH + 3, width: CWd - 6, height: CH - 6, rx: 5, fill: r ? 'var(--line-2)' : 'var(--mute)' });
    sc.tw(cell, { o: [0, r ? .35 : .55] }, .7 + r * .05 + c * .03, .4, E.lin);
    if (r) { sc.tw(cell, { o: 1 }, 1.5 + r * .32, .16, E.lin); sc.tw(cell, { o: .5 }, 1.5 + r * .32 + .3, .5, E.lin); }
  }
  // checks gate
  const GXc = 860;
  const gate = S(ga, 'line', { x1: GXc, y1: 330, x2: GXc, y2: 770, stroke: 'var(--lime)', 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-dasharray': '2 10' }); sc.fade(gate, 1.2, .5);
  sc.fade(S(ga, 'text', { x: GXc, y: 312, 'text-anchor': 'middle', style: 'font-size:20px;font-weight:700;letter-spacing:.24em;fill:var(--lime)' }, 'CHECKS'), 1.2, .5);
  const ck = H(sc.el, 'div', 'abs mono ctr', `left:${GXc - 420}px;top:800px;width:840px;font-size:20px;line-height:1.5;color:var(--mute)`, 'duplicate ports · breakouts · blank endpoints · allocations');
  sc.fade(ck, 1.6, .6); ha.push(ck);
  for (let r = 1; r < 8; r++) {
    const y = WY + r * CH + CH / 2, t0 = 1.6 + r * .32, ty = 400 + ((r - 1) % 3) * 130;
    const bar = S(ga, 'rect', { x: 0, y: -5, width: 86, height: 10, rx: 5, fill: 'var(--lime-2)' });
    sc.tw(bar, { o: [0, 1] }, t0, .12, E.lin); sc.tw(bar, { x: [WX + 5 * CWd + 24, GXc - 43] }, t0, .55, E.io); sc.tw(bar, { y: [y, y] }, 0, 0);
    sc.tw(bar, { x: 1090, y: ty }, t0 + .6, .6, E.io); sc.tw(bar, { o: 0 }, t0 + 1.05, .2, E.lin);
  }
  // files
  [['topology.dot', 'expected cabling'], ['devices.yaml', 'the switches'], ['topology_config.yaml', 'layers and icons']].forEach(([fn, sub], i) => {
    const y = 350 + i * 130, c = H(sc.el, 'div', 'card', `left:1090px;top:${y}px;width:470px;height:104px;display:flex;align-items:center;gap:20px;padding:0 26px`);
    c.innerHTML = '<svg viewBox="0 0 24 24" width="40" height="40" fill="none" stroke="#9bd72d" stroke-width="1.8" stroke-linejoin="round" style="flex:none"><path d="M6 3h8l5 5v13H6z"/><path d="M14 3v5h5"/></svg>';
    const tx = H(c, 'div', '', 'display:flex;flex-direction:column;gap:8px'); H(tx, 'b', 'mono', 'font-size:27px;font-weight:700;color:var(--paper)', fn); H(tx, 'span', 'mono', 'font-size:18px;color:var(--mute)', sub);
    sc.tw(c, { o: [0, 1] }, 3.0 + i * .5, .3, E.lin); sc.tw(c, { x: [-40, 0] }, 3.0 + i * .5, .6, E.back); ha.push(c);
    const s2 = H(sc.el, 'span', 'pill ok abs', `left:1584px;top:${y + 33}px;font-size:19px;white-space:nowrap`, 'preview → confirm');
    sc.pop(s2, 5.0 + i * .22, .45); ha.push(s2);
  });
  ha.forEach(e => sc.out(e, 6.4, .5));
  // part two: intent, then Generate / Diff / Deploy
  const chips = ['VRF', 'VLAN profile', 'port profile', 'BGP profile', 'route leaking'];
  const cw = H(sc.el, 'div', 'abs', 'left:120px;top:384px;width:1680px;display:flex;gap:14px;flex-wrap:wrap');
  sc.pop(chips.map(t => { const c = H(cw, 'span', 'chip', 'font-size:25px;padding:14px 22px'); H(c, 'i'); H(c, 'span', '', '', t); return c; }), TB + .7, .45, .16);
  const PX = [120, 520, 920], PY = 590, PW = 330, PH = 150, PT = [9.2, 10.2, 11.2];
  ['Generate', 'Diff', 'Deploy'].forEach((n, i) => {
    const r0 = S(gb, 'rect', { x: PX[i], y: PY, width: PW, height: PH, rx: 20, fill: 'var(--panel)', stroke: 'var(--line-2)', 'stroke-width': 2.5 }); sc.fade(r0, TB + 1.4 + i * .12, .4);
    const r1 = S(gb, 'path', { d: `M${PX[i] + 20} ${PY}H${PX[i] + PW - 20}a20 20 0 0 1 20 20V${PY + PH - 20}a20 20 0 0 1-20 20H${PX[i] + 20}a20 20 0 0 1-20-20V${PY + 20}a20 20 0 0 1 20-20Z`, fill: 'none', stroke: 'var(--lime)', 'stroke-width': 3.5 }); sc.draw(r1, PT[i], .8);
    const tx = S(gb, 'text', { x: PX[i] + PW / 2, y: PY + PH / 2 + 15, 'text-anchor': 'middle', style: 'font:700 50px var(--display);letter-spacing:-.02em;fill:var(--paper)' }, n); sc.fade(tx, TB + 1.4 + i * .12, .4);
    const ar = S(gb, 'path', { d: `M${PX[i] + PW + 12} ${PY + PH / 2}h${i < 2 ? 46 : 96}m-12 -11l12 11l-12 11`, fill: 'none', stroke: 'var(--lime)', 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }); sc.draw(ar, PT[i] + .7, .3);
  });
  for (let k = 0; k < 6; k++) {
    const x = 1440 + (k % 3) * 150, y = 622 + (k > 2 ? 86 : 0), o = S(gb, 'g', { transform: `translate(${x},${y})` }), n = S(o, 'g', { class: 'nd c' });
    S(n, 'rect', { class: 'body', x: -62, y: -22, width: 124, height: 44, rx: 8 });
    for (let i = 0; i < 6; i++) S(n, 'rect', { class: 'pt', x: -45 + i * 16, y: -5, width: 10, height: 7, rx: 1.5 });
    sc.pop(n, TB + 1.8 + k * .08, .45); sc.cls(n, 'ok', 12.1 + k * .13);
  }
  sc.p(sc.el, 'The switches change only at Deploy.', 11.6, null, 38, 'left:120px;top:836px;width:1500px');
  for (let r = 1; r < 8; r++) sc.cue(1.5 + r * .32, 'tick', { f: 1000 + r * 90, v: .025 });
  for (let i = 0; i < 3; i++) { sc.cue(3.0 + i * .5, 'tock', { f: 230, v: .08 }); sc.cue(5.0 + i * .22, 'pop', { f: 640, v: .05 }); }
  chips.forEach((c, i) => sc.cue(TB + .7 + i * .16, 'pop', { f: 480 + i * 40, v: .04 }));
  PT.forEach((t, i) => sc.cue(t, 'bell', { n: [74, 77, 81][i], v: .055 }));
  for (let k = 0; k < 6; k++) sc.cue(12.1 + k * .13, 'pluck', { n: [74, 76, 79, 81, 84, 86][k], v: .045, bus: 'fx' });
  return sc;
});

/* 11 · run it: native or container, then the guided Setup */
SCENES.push(() => {
  const sc = new Scene('run', 12, 10.4, 'Run it', 'RUN IT');
  const svg = sc.svg();
  sc.h1(sc.stack(120, 124, 1600), 'Native install, or one container.', .4, null, 66);
  const term = (x, title, cmd, note, t0, cps) => {
    const t = H(sc.el, 'div', 'term', `left:${x}px;top:262px;width:820px;height:214px`);
    const tb = H(t, 'div', 'tb'); H(tb, 'i'); H(tb, 'i'); H(tb, 'i'); H(tb, 'span', '', '', title);
    const bd = H(t, 'div', 'bd'); H(bd, 'span', 'pr', '', '$ ');
    const c = H(bd, 'span', '', '', cmd); sc.type(c, t0, cps);
    sc.caret(H(bd, 'span', 'caret'), t0 - .4, t0 + cmd.length / cps + 1);
    sc.fade(H(bd, 'span', 'l2', '', note), t0 + cmd.length / cps + .3, .5);
    return t;
  };
  sc.rise(term(120, 'UBUNTU SERVER 22.04+', './install.sh', '→ http://<server>/', 1.3, 16), .8, 40, .7);
  sc.rise(term(980, 'DOCKER', 'docker run -d --name nfa … nfa:latest', '→ http://<docker-host>:8080', 2.5, 24), 1.1, 40, .7);
  sc.h1(sc.stack(120, 536, 1600), 'A guided *Setup does the rest.', 5.0, null, 56);
  const steps = ['Inventory', 'SSH Keys', 'Topology', 'Topology Config', 'Display Aliases', 'Integrate Ansible', 'Notifications', 'Run NFA', 'Backup & Restore', 'Maintenance', 'Update NFA'];
  const RX = 190, RS = 154, RY = 720, T0 = 5.7, DT = .3;
  sc.draw(S(svg, 'line', { x1: RX, y1: RY, x2: RX + 10 * RS, y2: RY, stroke: 'var(--line-2)', 'stroke-width': 3 }), 5.2, .8);
  const pr = S(svg, 'line', { x1: RX, y1: RY, x2: RX + 10 * RS, y2: RY, stroke: 'var(--lime)', 'stroke-width': 3 }); sc.draw(pr, T0, 10 * DT, E.lin);
  steps.forEach((n, i) => {
    const x = RX + i * RS, o = S(svg, 'g', { transform: `translate(${x},${RY})` });
    sc.fade(S(o, 'circle', { r: 23, fill: 'var(--ink)', stroke: 'var(--line-2)', 'stroke-width': 3 }), 5.3 + i * .04, .4);
    sc.pop(S(o, 'circle', { class: 'c', r: 23, fill: 'var(--lime)' }), T0 + i * DT, .45);
    const nb = S(o, 'text', { y: 7.5, 'text-anchor': 'middle', style: 'font-size:20px;font-weight:700;fill:var(--mute)' }, String(i + 1)); sc.fade(nb, 5.3 + i * .04, .4);
    sc.fn((p, t) => { const s = t >= T0 + i * DT ? '#0a0d09' : 'var(--mute)'; if (nb._f !== s) { nb._f = s; nb.style.fill = s; } });
    const lb = H(sc.el, 'div', 'abs mono ctr', `left:${x - 72}px;top:${RY + 42}px;width:144px;font-size:18px;font-weight:600;line-height:1.3;color:var(--text)`, n);
    sc.tw(lb, { o: [0, .35] }, 5.3 + i * .04, .4, E.lin); sc.tw(lb, { o: [.35, 1] }, T0 + i * DT, .3, E.lin);
  });
  sc.p(sc.el, 'Updates too: online, offline, or from inside the container.', 9.3, null, 36, 'left:120px;top:880px;width:1680px');
  for (let i = 0; i < 12; i++) sc.cue(1.3 + i / 16, 'click', { v: .06 });
  for (let i = 0; i < 37; i++) sc.cue(2.5 + i / 24, 'click', { v: .045 });
  steps.forEach((s, i) => sc.cue(T0 + i * DT, 'pluck', { n: [62, 65, 67, 69, 72, 74, 77, 79, 81, 84, 86][i], v: .055, bus: 'fx' }));
  return sc;
});

/* 12 · close: the port turns green */
SCENES.push(() => {
  const sc = new Scene('close', 11, 9.8, 'Close', null, { fin: .7, fout: 0, push: 1 });
  const cv = H(sc.el, 'canvas', 'wall'); cv.width = 1920; cv.height = 1080; const ctx = cv.getContext('2d');
  sc.fn((p, t) => {
    const q = E.io(clamp(t / 8.5));
    WALL.draw(ctx, t + 40, { z: lerp(2.3, 1, q), cx: lerp(1400, WALL.fx, q), cy: lerp(540, WALL.fy, q), power: 99, amber: t >= 3.1 ? 0 : 1, glow: 1, ring: t >= 3.1 ? 0 : 1, ripple: t >= 3.1 ? t - 3.1 : -1, dim: 1 });
  });
  const scr = H(sc.el, 'div', 'scrim'); sc.out(scr, 4.6, .8);
  const ok = H(sc.el, 'div', 'glow', 'background:radial-gradient(ellipse at 50% 50%,rgba(155,215,45,0) 55%,rgba(155,215,45,.11) 100%)');
  sc.tw(ok, { o: [0, 1] }, 3.1, .3, E.out); sc.tw(ok, { o: 0 }, 3.5, 1.4, E.io);
  const dark = H(sc.el, 'div', 'abs', 'inset:0;background:radial-gradient(ellipse at 50% 46%,rgba(6,8,5,.93) 0%,rgba(6,8,5,.86) 45%,rgba(6,8,5,.62) 100%)'); sc.fade(dark, 4.7, 1.0);
  const cs = sc.stack(140, 300, 1040, 'gap:30px');
  sc.h1(cs, 'One cycle\nto find it.', .8, 4.5, 104);
  sc.p(cs, 'The next one confirms the fix.', 2.9, 4.5, 46);
  const ck2 = H(sc.el, 'div', 'tag', 'left:144px;top:150px;color:var(--lime)', '03:00'); sc.fade(ck2, .9, .6); sc.out(ck2, 4.5);
  logo(sc, sc.svg(), 960, 380, 3.5, 5.3);
  sc.h1(sc.el, 'Know your fabric.', 7.0, null, 92, 'left:0;top:560px;width:1920px;text-align:center');
  sc.fade(H(sc.el, 'div', 'tag ctr', 'left:0;top:760px;width:1920px;color:var(--lime-2);letter-spacing:.42em;font-size:24px', 'NETWORK FABRIC ASSISTANT'), 7.6, .8);
  sc.fade(H(sc.el, 'div', 'tag ctr', 'left:0;top:900px;width:1920px;font-size:19px', 'AN INDEPENDENT PROJECT · FOR NVIDIA CUMULUS LINUX 5.x FABRICS'), 8.2, .8);
  H(sc.el, 'div', 'lbx t'); H(sc.el, 'div', 'lbx b');
  sc.cue(0, 'hum', { dur: 4.2, v: .014 });
  sc.cue(3.1, 'chime', { notes: [77, 81, 86], v: .07 }); sc.cue(3.1, 'whoosh', { dur: 2.4, v: .06, f0: 500, f1: 6000 });
  sc.cue(5.3, 'shimmer', { dur: 2.2, v: .035 });
  return sc;
});
