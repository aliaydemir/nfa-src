/* ---------- scenes ---------- */
const MARK = s => `<svg viewBox="0 0 64 64" width="${s}" height="${s}" aria-hidden="true" style="flex:none"><g fill="none" stroke="#9bd72d" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"><path d="M11 48V16l20 16 21-16v32"/><path d="M11 48l20-16 21 16" opacity=".62"/></g><g fill="#d9f6aa"><circle cx="11" cy="16" r="4"/><circle cx="52" cy="16" r="4"/><circle cx="31" cy="32" r="4"/><circle cx="11" cy="48" r="4"/><circle cx="52" cy="48" r="4"/></g></svg>`;
const SCENES = [];

/* 0 · cold open: a wall of ports, one of them wrong */
SCENES.push(() => {
  const sc = new Scene('cold', 11, 9, 'Cold open', null, { fin: .9, fout: .4, push: 1 });
  const cv = H(sc.el, 'canvas', 'wall'); cv.width = 1920; cv.height = 1080; const ctx = cv.getContext('2d');
  sc.fn((p, t) => {
    const q = E.io(clamp(t / 11));
    WALL.draw(ctx, t, { z: lerp(1, 2.3, q), cx: lerp(WALL.fx, 1400, q), cy: lerp(WALL.fy, 540, q), power: t, amber: t >= 4.1 ? 1 : 0, glow: clamp((t - 4.1) / .8), ring: clamp((t - 4.5) / .8), ripple: -1, dim: 1 });
  });
  H(sc.el, 'div', 'scrim'); H(sc.el, 'div', 'lbx t'); H(sc.el, 'div', 'lbx b');
  sc.fade(H(sc.el, 'div', 'tag', 'left:144px;top:150px;color:var(--amber)', '02:47'), .9, .6);
  const st = sc.stack(140, 290, 1040, 'gap:30px');
  sc.h1(st, 'Thousands of ports.', 1.3, null, 104);
  sc.h1(st, 'One cable is in\nthe wrong one.', 4.2, null, 104);
  sc.p(st, 'Nobody has noticed yet.', 7.3, null, 46);
  sc.cue(.3, 'hum', { dur: 10, v: .018 });
  for (let i = 0; i < 26; i++) sc.cue(.45 + i * .095 + hash(i) * .05, 'tick', { f: 2400 + hash(i + 3) * 3000, v: .012 + hash(i + 9) * .014 });
  sc.cue(1.2, 'whoosh', { dur: 1, v: .05 }); sc.cue(4.1, 'whoosh', { dur: 1, v: .05 });
  sc.cue(4.1, 'thud', { v: .15 }); sc.cue(4.1, 'bell', { n: 75, v: .05, dec: 2.4 });
  for (let i = 1; i < 5; i++) sc.cue(4.1 + i * 1.257, 'tick', { f: 622, v: .035 - i * .005, dec: .3 });
  sc.cue(7.3, 'bell', { n: 81, v: .03, dec: 2 });
  return sc;
});

/* 1 · title */
SCENES.push(() => {
  const sc = new Scene('title', 7.5, 5.8, 'NFA', null, { fin: .25, push: 1 });
  const bloom = H(sc.el, 'div', 'glow', 'background:radial-gradient(ellipse 46% 38% at 50% 37%,rgba(155,215,45,.2),rgba(155,215,45,0) 70%)');
  sc.tw(bloom, { o: [0, 1] }, 1.5, 1.0, E.out); sc.tw(bloom, { o: .45 }, 2.6, 2.2, E.io);
  const svg = sc.svg();
  logo(sc, svg, 960, 395, 4.6, .5);
  const sw = H(sc.el, 'div', 'abs', 'left:-520px;top:0;width:440px;height:1080px');
  H(sw, 'div', '', 'width:100%;height:100%;transform:skewX(-18deg);background:linear-gradient(90deg,transparent,rgba(217,246,170,.12),transparent)');
  sc.tw(sw, { x: [0, 2900] }, 1.9, 1.5, E.io);
  const name = H(sc.el, 'div', 'abs mono ctr', 'left:0;top:612px;width:1920px;font-weight:600;font-size:34px;color:var(--lime-2);white-space:nowrap', 'NETWORK FABRIC ASSISTANT');
  sc.fade(name, 2.2, .7);
  sc.fn(p => { const ls = lerp(1.1, .46, p).toFixed(3) + 'em'; if (name._l !== ls) { name._l = ls; name.style.letterSpacing = ls; name.style.textIndent = ls; } }, 2.2, 1.2, E.out5);
  sc.p(sc.el, 'It watches, checks and explains\nNVIDIA Cumulus Linux fabrics.', 3.7, null, 46,
    'left:0;top:706px;width:1920px;text-align:center;color:var(--text);white-space:pre-line');
  sc.fade(H(sc.el, 'div', 'tag ctr', 'left:0;top:940px;width:1920px', 'AN INDEPENDENT PROJECT'), 4.5, .8);
  const bt = H(sc.el, 'div', 'lbx t'), bb = H(sc.el, 'div', 'lbx b');
  sc.tw([bt, bb], { h: [96, 0] }, .15, 1.1, E.io);
  sc.cue(.1, 'whoosh', { dur: 1.1, up: 0, v: .04 }); sc.cue(.45, 'shimmer', { dur: 2.4, v: .035 });
  [62, 69, 74, 76, 81].forEach((n, i) => sc.cue(.65 + i * .16, 'pluck', { n, v: .05, bus: 'fx' }));
  sc.cue(1.9, 'whoosh', { dur: 1.5, v: .06, f0: 300, f1: 5200 });
  return sc;
});

/* 2 · connect: one host, SSH to every switch */
SCENES.push(() => {
  const sc = new Scene('connect', 13, 11.2, 'Connect', 'CONNECT');
  const svg = sc.svg(), K = 1.08, OX = 790, OY = 215;
  const arcs = S(svg, 'g'), dots = S(svg, 'g');
  const f = fabric(svg, { at: [OX, OY, K] });
  const st = sc.stack(120, 140, 700);
  sc.h1(st, 'One management host.', .4, null, 76);
  sc.h1(st, "SSH to *every switch.", 5.0, null, 76);
  sc.p(st, 'Key authentication. Setup hands out the key for you.', 8.6, null, 36);

  const host = H(sc.el, 'div', 'card', 'left:120px;top:770px;width:530px;height:200px;padding:30px 32px;display:flex;flex-direction:column;gap:24px');
  const hr = H(host, 'div', '', 'display:flex;gap:22px;align-items:center'); hr.innerHTML = MARK(70);
  const hc = H(hr, 'div', '', 'display:flex;flex-direction:column;gap:10px');
  H(hc, 'div', '', 'font:700 42px/1 var(--display);letter-spacing:-.02em;color:var(--paper)', 'NFA');
  H(hc, 'div', 'mono', 'font-size:20px;font-weight:600;letter-spacing:.16em;color:var(--mute)', 'MANAGEMENT HOST');
  const hx = H(host, 'div', '', 'display:flex;gap:10px');
  H(hx, 'span', 'chip', 'font-size:20px;padding:10px 16px', 'Ubuntu Server 22.04+');
  H(hx, 'span', 'chip', 'font-size:20px;padding:10px 16px', 'or Docker');
  sc.rise(host, .8, 60, .9);

  const names = [...SPINES, ...LEAVES];
  names.forEach((n, i) => {
    const nd = f.nodes[n], t0 = 1.7 + i * .36;
    sc.tw(nd, { o: [0, 1] }, t0, .25, E.lin); sc.tw(nd, { y: [-46, 0] }, t0, .7, E.back);
  });
  LEAVES.forEach((lf, i) => SPINES.forEach((sp, j) => sc.draw(f.links[lf + ':' + sp], 2.75 + i * .36 + j * .12, .5)));

  const S0 = [650, 870];
  names.forEach((n, i) => {
    const sp = i < 2, T = [OX + FP[n][0] * K, OY + FP[n][1] * K], t0 = 5.5 + i * .24;
    const c1 = [S0[0] + (T[0] - S0[0]) * .55, S0[1] + 14], c2 = [T[0] - (sp ? 46 : 74), T[1] + (sp ? 190 : 150)];
    const pa = S(arcs, 'path', { d: `M${S0[0]} ${S0[1]}C${c1[0]} ${c1[1]} ${c2[0]} ${c2[1]} ${T[0]} ${T[1]}`, fill: 'none', stroke: 'var(--lime)', 'stroke-width': 1.8, 'stroke-opacity': .5 });
    sc.draw(pa, t0, .9, E.io);
    runner(sc, dots, cubic(S0, c1, c2, T), { t0: t0 + .1, t1: 12.6, period: 1.7, phase: 0, r: 5 });
    const tb = t0 + .9, w = sp ? 95 : 75;
    sc.cls(f.nodes[n], 'ok', tb);
    const b = S(f.nodes[n].parentNode, 'g', { class: 'c' });
    S(b, 'rect', { x: w - 44, y: -38, width: 58, height: 24, rx: 12, fill: 'var(--lime)' });
    S(b, 'text', { x: w - 15, y: -21, 'text-anchor': 'middle', style: 'font-size:14px;font-weight:700;fill:#0a0d09' }, 'ssh ✓');
    sc.pop(b, tb, .45);
    const ip = S(f.nodes[n].parentNode, 'text', { class: 'sm', y: sp ? -36 : 46, 'text-anchor': 'middle', style: 'font-size:14px;fill:var(--mute)' }, '192.0.2.1' + (i + 1));
    sc.fade(ip, tb + .2, .5);
  });
  sc.cue(.75, 'whoosh', { dur: .8, v: .04 });
  names.forEach((n, i) => { sc.cue(1.72 + i * .36, 'tock', { f: i < 2 ? 150 : 190, v: .11 }); sc.cue(5.5 + i * .24, 'zip', { v: .03 }); sc.cue(6.4 + i * .24, 'pluck', { n: [74, 76, 79, 81, 84, 86][i], v: .05, bus: 'fx' }); });
  return sc;
});

/* 3 · collect: the ten-minute cycle */
SCENES.push(() => {
  const sc = new Scene('collect', 13, 10.6, 'Collect', 'COLLECT');
  const svg = sc.svg(), CX = 1330, CY = 570, R = 310, T0 = 1.4, TD = 7;
  const st = sc.stack(120, 140, 820);
  sc.h1(st, 'Every *10 *minutes,\nit reads the whole\nfabric again.', .4, null, 74);
  sc.p(st, 'Or every 5 to 30. The schedule is yours.', 9.0, null, 34, 'max-width:620px');

  const g = S(svg, 'g', { transform: `translate(${CX},${CY})` });
  const dial = S(g, 'g'); sc.fade(dial, .5, .8);
  S(dial, 'circle', { r: R, fill: 'none', stroke: 'var(--line-2)', 'stroke-width': 3 });
  for (let i = 0; i < 60; i++) {
    const a = i * 6 * Math.PI / 180, r1 = R - (i % 5 ? 12 : 24), r2 = R - 5;
    S(dial, 'line', { x1: r1 * Math.sin(a), y1: -r1 * Math.cos(a), x2: r2 * Math.sin(a), y2: -r2 * Math.cos(a), stroke: i % 5 ? 'var(--line-2)' : 'var(--mute)', 'stroke-width': 2 });
  }
  const arc = S(g, 'path', { d: `M0 ${-R}A${R} ${R} 0 1 1 -0.5 ${-R}`, fill: 'none', stroke: 'var(--lime)', 'stroke-width': 7, 'stroke-linecap': 'round' });
  sc.draw(arc, T0, TD, E.io);
  const hand = S(g, 'g');
  S(hand, 'line', { x1: 0, y1: -170, x2: 0, y2: -R, stroke: 'var(--lime-2)', 'stroke-width': 2.5, 'stroke-opacity': .55 });
  S(hand, 'circle', { cy: -R, r: 24, fill: 'var(--lime)', 'fill-opacity': .22 });
  S(hand, 'circle', { cy: -R, r: 10, fill: 'var(--lime-2)' });
  sc.fade(hand, 1.0, .4); sc.tw(hand, { r: [0, 360] }, T0, TD, E.io); sc.out(hand, 8.7, .6);

  const num = S(g, 'g', { class: 'c' });
  S(num, 'text', { y: 52, 'text-anchor': 'middle', style: 'font:700 250px var(--display);letter-spacing:-.05em;fill:var(--lime-2)' }, '10');
  S(num, 'text', { y: 112, 'text-anchor': 'middle', style: 'font-size:26px;font-weight:600;letter-spacing:.42em;fill:var(--mute)' }, 'MINUTES');
  sc.pop(num, .7, .7); sc.tw(num, { s: [1, 1.07] }, 8.4, .22, E.out); sc.tw(num, { s: [1.07, 1] }, 8.62, .5, E.io);

  const inv = f => f < .5 ? Math.cbrt(f / 4) : 1 - Math.cbrt(2 * (1 - f)) / 2;
  ['ASSETS', 'LLDP', 'MONITOR', 'FABRIC SCAN', 'ALERTS'].forEach((nm, i) => {
    const a = (i * 72) * Math.PI / 180, x = R * Math.sin(a), y = -R * Math.cos(a), ti = T0 + TD * inv(i / 5) + (i ? 0 : .1);
    S(g, 'circle', { cx: x, cy: y, r: 14, fill: 'var(--ink)', stroke: 'var(--line-2)', 'stroke-width': 3 });
    const on = S(g, 'circle', { class: 'c', cx: x, cy: y, r: 14, fill: 'var(--lime)' }); sc.pop(on, ti, .5);
    const lx = (R + 44) * Math.sin(a), ly = -(R + 44) * Math.cos(a);
    const lb = S(g, 'text', { x: lx, y: ly + (i === 0 ? -4 : 8), 'text-anchor': i === 0 ? 'middle' : i < 3 ? 'start' : 'end', style: 'font-size:23px;font-weight:600;letter-spacing:.16em' }, nm);
    sc.tw(lb, { o: [0, .32] }, .9 + i * .08, .5, E.lin); sc.tw(lb, { o: [.32, 1] }, ti, .3, E.lin);
  });

  const kinds = ['LLDP', 'BGP', 'EVPN', 'EVPN-MH', 'OPTICS', 'BER', 'PFC/ECN', 'LINK FLAPS', 'HARDWARE', 'LOGS'];
  kinds.forEach((k, i) => {
    const x = 120 + (i % 2) * 330, y = 600 + (i >> 1) * 76, t0 = 3.9 + i * .33;
    const c = H(sc.el, 'span', 'chip abs', `left:${x}px;top:${y}px;min-width:300px`); H(c, 'i'); H(c, 'span', '', '', k);
    sc.tw(c, { o: [0, 1] }, t0, .3, E.lin); sc.tw(c, { x: [990 - x, 0], y: [CY - 20 - y, 0] }, t0, .95, E.out5); sc.tw(c, { s: [.5, 1] }, t0, .95, E.out);
  });
  sc.cue(1.3, 'whoosh', { dur: .7, v: .04 });
  for (let i = 0; i < 5; i++) sc.cue(T0 + TD * inv(i / 5) + (i ? 0 : .1), 'bell', { n: [74, 77, 81, 84, 86][i], v: .05 });
  for (let t = 1.5; t < 8.3; t += .5) sc.cue(t, 'tick', { f: 3400, v: .014 });
  kinds.forEach((k, i) => sc.cue(3.9 + i * .33, 'pop', { f: 460 + i * 22, v: .045 }));
  sc.cue(8.4, 'chime', { notes: [81, 86], v: .05 });
  return sc;
});

/* 4 · validate: the design against the cabling */
SCENES.push(() => {
  const sc = new Scene('validate', 16, 13.6, 'Validate', 'VALIDATE');
  const svg = sc.svg();
  const wa = S(svg, 'g'), wb = S(svg, 'g');
  const A = fabric(wa, { bp: true }), B = fabric(wb, { live: true });
  sc.tw(wa, { x: [100, 235], y: [330, 292], s: [.82, 1.45] }, 5.0, 1.4, E.io);
  sc.tw(wb, { x: [1000, 235], y: [330, 292], s: [.82, 1.45] }, 5.0, 1.4, E.io);

  sc.h1(sc.el, 'The cabling\nyou designed.', .5, 4.6, 66, 'left:148px;top:112px;width:760px');
  const ta = H(sc.el, 'div', 'tag', 'left:148px;top:272px', 'DESIGN · topology.dot'); sc.fade(ta, .7, .5); sc.out(ta, 4.6);
  sc.h1(sc.el, 'The cabling\nyou have.', 2.3, 4.6, 66, 'left:1048px;top:112px;width:760px');
  const tb = H(sc.el, 'div', 'tag', 'left:1048px;top:272px;color:var(--lime)', 'LIVE · LLDP'); sc.fade(tb, 2.5, .5); sc.out(tb, 4.6);

  A.sw.forEach((n, i) => sc.pop(n, .7 + i * .08, .5));
  Object.values(A.links).forEach((l, i) => { l.classList.add('ghost'); sc.fade(l, 1.1 + i * .06, .4); });
  B.sw.forEach((n, i) => sc.pop(n, 2.5 + i * .08, .5));
  Object.values(B.links).forEach((l, i) => sc.draw(l, 2.9 + i * .07, .5));
  sc.out(A.nodeL, 6.0, .5);

  const okIds = ['leaf-01:spine-01', 'leaf-01:spine-02', 'leaf-02:spine-01', 'leaf-02:spine-02', 'leaf-03:spine-01', 'leaf-04:spine-01', 'leaf-04:spine-02'];
  okIds.forEach((id, i) => {
    const tk = 6.8 + i * .24, [a, b] = B.ends[id], mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2;
    sc.cls(B.links[id], 'ok', tk); sc.out(A.links[id], 6.4, .3);
    const outer = S(B.overL, 'g', { transform: `translate(${mx},${my})` }), tk0 = S(outer, 'g', { class: 'c' });
    S(tk0, 'circle', { r: 11, fill: 'var(--lime)' });
    S(tk0, 'path', { d: 'M-5 0l3.5 3.8L5.5-3.6', fill: 'none', stroke: '#0a0d09', 'stroke-width': 2.6, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
    sc.pop(tk0, tk, .4); sc.out(tk0, tk + 1.3, .4);
  });

  const TM = 8.9, ex = A.links['leaf-03:spine-02'];
  sc.cls(B.links.wrong, 'bad', TM); sc.cls(ex, 'bad', TM);
  const [wa0, wb0] = B.ends.wrong, mx = (wa0[0] + wb0[0]) / 2, my = (wa0[1] + wb0[1]) / 2;
  const ring = S(B.overL, 'circle', { cx: mx, cy: my, fill: 'none', stroke: 'var(--coral)', 'stroke-width': 2.5 });
  sc.fn((p, t) => { const q = t < TM ? 0 : ((t - TM) / 1.5) % 1; ring.setAttribute('r', (8 + q * 34).toFixed(1)); ring.style.opacity = t < TM ? '0' : (1 - q).toFixed(2); });
  [['spine-01', 'active', true], ['spine-02', 'expected', false]].forEach(([n, lab, solid], i) => {
    const outer = S(B.overL, 'g', { transform: `translate(${FP[n][0]},${FP[n][1] - 46})` }), pl = S(outer, 'g', { class: 'c' });
    S(pl, 'rect', { x: -62, y: -15, width: 124, height: 30, rx: 15, fill: solid ? 'var(--coral)' : 'var(--ink)', stroke: 'var(--coral)', 'stroke-width': 2, 'stroke-dasharray': solid ? 'none' : '5 4' });
    S(pl, 'text', { y: 5.5, 'text-anchor': 'middle', style: `font-size:15px;font-weight:700;letter-spacing:.08em;fill:${solid ? '#0a0d09' : 'var(--coral)'}` }, lab);
    sc.pop(pl, TM + .5 + i * .25, .45);
  });
  ['leaf-01', 'leaf-02', 'leaf-04'].forEach(n => sc.tw(B.nodes[n], { o: .3 }, 9.5, .6, E.lin));
  okIds.filter(id => id !== 'leaf-03:spine-01').forEach(id => sc.tw(B.links[id], { o: .22 }, 9.5, .6, E.lin));
  sc.cls(B.nodes['leaf-03'], 'hl', TM);

  const flash = H(sc.el, 'div', 'glow', 'background:radial-gradient(ellipse at 50% 50%,rgba(255,84,104,0) 55%,rgba(255,84,104,.15) 100%)');
  sc.tw(flash, { o: [0, 1] }, TM, .25, E.out); sc.tw(flash, { o: 0 }, TM + .35, 1.3, E.io);
  sc.h1(sc.el, 'There it is.', 9.2, null, 96, 'left:120px;top:112px;width:900px');
  const row = H(sc.el, 'div', 'card', 'left:200px;top:846px;width:1520px;height:136px;display:flex;align-items:center;gap:40px;padding:0 44px;border-color:rgba(255,84,104,.55)');
  sc.rise(row, 10.4, 50, .8);
  [['LOCAL DEVICE', 'leaf-03'], ['LOCAL PORT', 'swp52'], ['EXPECTED NEIGHBOR', 'spine-02 · swp3'], ['ACTIVE NEIGHBOR', 'spine-01 · swp7'], ['STATUS', null]].forEach(([k, v], i) => {
    const c = H(row, 'div', 'kv', i === 2 || i === 3 ? 'flex:1.5' : 'flex:1'); H(c, 'small', '', '', k);
    if (v) H(c, 'b', '', '', v); else H(H(c, 'div'), 'span', 'pill bad', 'font-size:24px', 'Mismatch');
    sc.fade(c, 10.7 + i * .16, .4);
  });
  sc.cue(.7, 'whoosh', { dur: .9, v: .04 }); sc.cue(2.5, 'whoosh', { dur: .9, v: .04 }); sc.cue(5.0, 'riser', { dur: 1.4, v: .05 });
  okIds.forEach((id, i) => sc.cue(6.8 + i * .24, 'pluck', { n: [69, 72, 74, 76, 79, 81, 84][i], v: .05, bus: 'fx' }));
  sc.cue(TM, 'err', { v: .1 }); sc.cue(TM, 'thud', { v: .19 }); sc.cue(TM + .5, 'pop', { f: 380, v: .05 }); sc.cue(TM + .75, 'pop', { f: 340, v: .05 });
  sc.cue(10.4, 'whoosh', { dur: .6, v: .04 }); for (let i = 0; i < 5; i++) sc.cue(10.7 + i * .16, 'tick', { f: 1500, v: .02 });
  return sc;
});
