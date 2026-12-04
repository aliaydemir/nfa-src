/* 5 · analyze: every device against every analysis */
SCENES.push(() => {
  const sc = new Scene('analyze', 17, 14.8, 'Analyze', 'ANALYZE');
  const svg = sc.svg();
  const COLS = ['BGP', 'EVPN-MH', 'MLAG', 'DUPLICATE', 'FLAP', 'OPTICAL', 'BER', 'PFC/ECN', 'HARDWARE', 'LOGS', 'ROUTES', 'CONFIG-DRIFT', 'FABRIC-CHECK', 'PREDICTIVE'];
  const ROWS = ['spine-01', 'spine-02', 'leaf-01', 'leaf-02', 'leaf-03', 'leaf-04'];
  const X0 = 470, CW = 98, Y0 = 392, RH = 70, B0 = 400, B1 = X0 + 13 * CW + 70, TS = 1.2, TDUR = 8.4;
  const tcol = j => TS + (X0 + j * CW - B0) / (B1 - B0) * TDUR;
  const band = S(svg, 'rect', { x: X0 + 13 * CW - 44, y: 222, width: 88, height: Y0 + 5 * RH + 40 - 222, rx: 16, fill: 'var(--lime)', 'fill-opacity': .1, stroke: 'var(--lime)', 'stroke-opacity': .5, 'stroke-width': 2 });
  sc.fade(band, 12.9, .6);
  ROWS.forEach((r, i) => {
    const y = Y0 + i * RH;
    const ln = S(svg, 'line', { x1: 150, y1: y + RH / 2, x2: 1810, y2: y + RH / 2, stroke: 'var(--line)', 'stroke-width': 2 }); if (i < 5) sc.fade(ln, .5, .6); else ln.remove();
    const lb = S(svg, 'text', { x: 160, y: y + 9, style: 'font-size:27px;font-weight:600' }, r); sc.rise(lb, .5 + i * .07, 20, .5);
  });
  const bad = { '1:0': ['coral', '1 session not established'], '2:4': ['amber', 'swp14 · 4 flaps in 1h'], '5:5': ['amber', 'swp50 · low link margin'] };
  COLS.forEach((cn, j) => {
    const x = X0 + j * CW, tj = tcol(j);
    const hd = S(svg, 'text', { transform: `translate(${x + 8},${Y0 - 52}) rotate(-38)`, style: 'font-size:21px;font-weight:600;letter-spacing:.1em' }, cn);
    sc.tw(hd, { o: [0, .3] }, .6 + j * .04, .4, E.lin); sc.tw(hd, { o: [.3, 1] }, tj, .25, E.lin);
    if (j === 13) sc.cls(hd, 'em', 12.9);
    ROWS.forEach((r, i) => {
      const y = Y0 + i * RH, key = i + ':' + j, na = i < 2 && (j === 1 || j === 2);
      const c = na ? S(svg, 'rect', { class: 'c', x: x - 9, y: y - 2, width: 18, height: 4, rx: 2, fill: 'var(--line-2)' })
        : S(svg, 'circle', { class: 'c', cx: x, cy: y, r: bad[key] ? 14 : 11, fill: bad[key] ? `var(--${bad[key][0]})` : 'var(--lime)', 'fill-opacity': bad[key] ? 1 : .85 });
      sc.pop(c, tj + i * .035, .45);
    });
  });
  const beam = S(svg, 'g');
  const gid = 'bg' + Math.random().toString(36).slice(2, 7);
  const lg = S(S(svg, 'defs'), 'linearGradient', { id: gid, x1: 0, x2: 1, y1: 0, y2: 0 });
  S(lg, 'stop', { offset: 0, 'stop-color': '#9bd72d', 'stop-opacity': 0 }); S(lg, 'stop', { offset: 1, 'stop-color': '#9bd72d', 'stop-opacity': .22 });
  S(beam, 'rect', { x: -130, y: 250, width: 130, height: Y0 + 5 * RH + 46 - 250, fill: `url(#${gid})` });
  S(beam, 'rect', { x: -2, y: 250, width: 4, height: Y0 + 5 * RH + 46 - 250, fill: 'var(--lime-2)' });
  sc.tw(beam, { x: [B0, B1] }, TS, TDUR, E.lin); sc.fade(beam, TS - .3, .3); sc.out(beam, TS + TDUR - .1, .5);
  Object.entries(bad).forEach(([key, [col, lab]], n) => {
    const [i, j] = key.split(':').map(Number), x = X0 + j * CW, y = Y0 + i * RH, t0 = 10.2 + n * .65;
    const w = 372, outer = S(svg, 'g', { transform: `translate(${x + 20},${y + 16})` }), g = S(outer, 'g');
    S(g, 'path', { d: 'M-11 -8L2 3', stroke: `var(--${col})`, 'stroke-width': 2.5 });
    S(g, 'rect', { x: 0, y: 0, width: w, height: 38, rx: 10, fill: 'var(--ink-2)', stroke: `var(--${col})`, 'stroke-width': 2 });
    S(g, 'text', { x: 18, y: 26, style: `font-size:20px;font-weight:600;fill:var(--${col})` }, lab);
    sc.tw(g, { o: [0, 1] }, t0, .3, E.lin); sc.tw(g, { x: [-10, 0], y: [-10, 0] }, t0, .5, E.out);
  });
  sc.h1(sc.stack(120, 868, 1500), 'Then it checks everything else.', .5, 12.5, 72);
  sc.h1(sc.stack(120, 868, 1640), '*Predictive flags failure risk 24 to 72 hours early.', 12.9, null, 60);
  sc.cue(TS, 'scan', { dur: TDUR, v: .03 });
  COLS.forEach((c, j) => sc.cue(tcol(j), 'tick', { f: 1100 + j * 70, v: .03 }));
  sc.cue(10.2, 'chime', { notes: [77, 74], v: .055 }); sc.cue(10.85, 'chime', { notes: [79, 76], v: .045 }); sc.cue(11.5, 'chime', { notes: [79, 76], v: .045 });
  sc.cue(12.9, 'shimmer', { dur: 1.8, v: .03 }); sc.cue(12.9, 'bell', { n: 86, v: .04 });
  return sc;
});

/* 6 · see: the topology and the device panel */
SCENES.push(() => {
  const sc = new Scene('see', 13, 10.8, 'See', 'SEE');
  const svg = sc.svg(), K = 1.22, OX = 100, OY = 300;
  const st = sc.stack(120, 106, 1240, 'gap:12px');
  sc.h1(st, 'The topology draws itself from the cabling.', .4, null, 62);
  sc.p(st, 'Click a switch for its verdict and the findings behind it.', 7.0, null, 34);
  const f = fabric(svg, { at: [OX, OY, K], servers: true, live: true });
  const frame = S(f.linkL, 'path', { d: 'M34 205H966a14 14 0 0 1 14 14V486a14 14 0 0 1-14 14H34a14 14 0 0 1-14-14V219a14 14 0 0 1 14-14Z', fill: 'rgba(155,215,45,.03)', stroke: 'var(--line-2)', 'stroke-width': 1.6 });
  sc.draw(frame, 2.9, 1.1);
  sc.fade(S(f.linkL, 'text', { x: 36, y: 196, style: 'font-size:14px;font-weight:600;letter-spacing:.18em;fill:var(--mute)' }, 'POD 1'), 3.4, .5);
  const ids = Object.keys(f.links);
  ids.forEach((id, i) => { const l = f.links[id]; l.classList.add('flow'); sc.fade(l, (id.startsWith('srv') ? 1.0 : 1.8) + (i % 8) * .07, .5); });
  sc.fn((p, t) => { const o = (-t * 26).toFixed(1); for (const id of ids) f.links[id].style.strokeDashoffset = o; });
  sc.cls(ids.filter(id => id !== 'wrong').map(id => f.links[id]), 'ok', 3.0); sc.cls(f.links.wrong, 'bad', 3.8);
  for (let k = 0; k < 8; k++) sc.pop(f.nodes['srv-0' + (k + 1)], .6 + k * .06, .5);
  LEAVES.forEach((n, i) => sc.pop(f.nodes[n], 1.3 + i * .12, .55));
  SPINES.forEach((n, i) => sc.pop(f.nodes[n], 2.0 + i * .15, .55));
  [['leaf-01', 'leaf-02'], ['leaf-03', 'leaf-04']].forEach(([a, b], i) => {
    const x1 = FP[a][0] + 75, x2 = FP[b][0] - 75, y = FP[a][1], g = S(f.overL, 'g');
    S(g, 'path', { d: `M${x1} ${y - 9}v18M${x2} ${y - 9}v18M${x1} ${y}H${x2}`, fill: 'none', stroke: 'var(--violet)', 'stroke-width': 2 });
    S(g, 'text', { x: (x1 + x2) / 2, y: y - 9, 'text-anchor': 'middle', style: 'font-size:12.5px;font-weight:700;letter-spacing:.04em;fill:var(--violet)' }, 'EVPN-MH');
    sc.fade(g, 3.3 + i * .2, .5);
  });
  const bo = S(f.nodeL, 'g', { transform: `translate(${FP['leaf-03'][0] + 75},${FP['leaf-03'][1] - 24})` }), bd = S(bo, 'g', { class: 'c' });
  S(bd, 'circle', { r: 13, fill: 'var(--coral)' }); S(bd, 'text', { y: 5.5, 'text-anchor': 'middle', style: 'font-size:15px;font-weight:700;fill:#0a0d09' }, '1');
  sc.pop(bd, 4.0, .5);

  const tx = OX + FP['leaf-03'][0] * K + 34, ty = OY + FP['leaf-03'][1] * K + 14;
  const cur = S(svg, 'g'); S(cur, 'path', { d: 'M0 0L0 30L8 22L14 35L19 33L13 20L24 20Z', fill: 'var(--paper)', stroke: '#0a0d09', 'stroke-width': 2, 'stroke-linejoin': 'round' });
  sc.fade(cur, 4.5, .3); sc.tw(cur, { x: [1500, tx], y: [960, ty] }, 4.6, 1.2, E.io); sc.out(cur, 8.6, .5);
  const ro = S(svg, 'g', { transform: `translate(${tx},${ty})` }), rp = S(ro, 'circle', { class: 'c', r: 46, fill: 'none', stroke: 'var(--lime-2)', 'stroke-width': 3 });
  sc.tw(rp, { s: [.1, 1] }, 5.9, .6, E.out); sc.tw(rp, { o: [0, 1] }, 5.9, .05, E.lin); sc.tw(rp, { o: 0 }, 6.1, .4, E.lin);
  sc.cls(f.nodes['leaf-03'], 'hl', 5.95);

  const pn = H(sc.el, 'div', 'card', 'left:1380px;top:330px;width:440px;height:560px;padding:34px 36px;display:flex;flex-direction:column;gap:22px');
  sc.tw(pn, { o: [0, 1] }, 6.2, .35, E.lin); sc.tw(pn, { x: [70, 0] }, 6.2, .7, E.out5);
  const ph = H(pn, 'div', '', 'display:flex;align-items:center;justify-content:space-between');
  H(ph, 'div', 'mono', 'font-size:36px;font-weight:700;color:var(--paper)', 'leaf-03'); H(ph, 'span', 'pill warn', '', 'warning');
  const rows = [];
  rows.push(H(pn, 'div', 'mono', 'font-size:17px;font-weight:600;letter-spacing:.2em;color:var(--mute);margin-top:6px', 'FINDINGS'));
  const fd = H(pn, 'div', '', 'display:flex;gap:14px;align-items:center;font:600 24px/1.25 var(--mono);color:var(--text)');
  H(fd, 'i', '', 'width:12px;height:12px;border-radius:50%;background:var(--coral);flex:none'); H(fd, 'span', '', 'font-size:22px', 'Wiring · swp52 mismatch'); rows.push(fd);
  rows.push(H(pn, 'div', '', 'height:2px;background:var(--line);margin:4px 0'));
  [['ROLE', 'leaf'], ['RACK / UNIT', 'R03 / U38'], ['AS', '65103'], ['BGP', '2 established · 0 not'], ['BONDS', 'EVPN-MH · leaf-04']].forEach(([k, v]) => {
    const r = H(pn, 'div', '', 'display:flex;justify-content:space-between;align-items:baseline;gap:16px');
    H(r, 'span', 'mono', 'font-size:16px;font-weight:600;letter-spacing:.16em;color:var(--mute);white-space:nowrap', k);
    H(r, 'span', 'mono', 'font-size:22px;font-weight:600;color:var(--paper);text-align:right', v); rows.push(r);
  });
  sc.rise(rows, 6.6, 16, .5, .09);
  for (let k = 0; k < 8; k++) sc.cue(.6 + k * .06, 'pop', { f: 300 + k * 18, v: .028 });
  LEAVES.forEach((n, i) => sc.cue(1.3 + i * .12, 'pop', { f: 430, v: .04 })); SPINES.forEach((n, i) => sc.cue(2.0 + i * .15, 'pop', { f: 540, v: .045 }));
  sc.cue(2.9, 'whoosh', { dur: 1, v: .03 }); sc.cue(4.0, 'chime', { notes: [77, 74], v: .045 });
  sc.cue(5.9, 'click', { v: .12 }); sc.cue(5.9, 'tick', { f: 900, v: .04 }); sc.cue(6.2, 'whoosh', { dur: .6, v: .04 });
  rows.forEach((r, i) => sc.cue(6.6 + i * .09, 'tick', { f: 1700, v: .015 }));
  return sc;
});

/* 7 · find: search, then tracepath */
SCENES.push(() => {
  const sc = new Scene('find', 14.5, 12.6, 'Find', 'FIND');
  const svg = sc.svg(), K = .98, OX = 880, OY = 372;
  sc.h1(sc.stack(120, 130, 720), 'Search an IP or a MAC across all devices.', .4, 5.7, 60);
  sc.h1(sc.stack(120, 130, 720), 'Trace the path between any two addresses.', 6.0, null, 60);
  const f = fabric(svg, { at: [OX, OY, K], servers: true, live: true }), dots = S(f.g, 'g');
  sc.fade(f.g, .5, .8);
  const field = (y, icon, val, t0, cps) => {
    const b = H(sc.el, 'div', 'card', `left:120px;top:${y}px;width:700px;height:88px;border-radius:44px;display:flex;align-items:center;gap:20px;padding:0 34px;background:var(--ink-2)`);
    b.innerHTML = icon; const v = H(b, 'span', 'mono', 'font-size:36px;font-weight:600;color:var(--paper)', val);
    sc.type(v, t0, cps); const c = H(b, 'span', 'caret', 'height:38px'); sc.caret(c, t0 - .5, t0 + val.length / cps + 1.2); return b;
  };
  const b1 = field(410, '<svg viewBox="0 0 24 24" width="36" height="36" fill="none" stroke="#8a9780" stroke-width="2.4" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg>', '192.0.2.47', 1.1, 14);
  sc.rise(b1, .7, 30, .6);
  const res = [['MAC', '02:aa:bb:cc:dd:47'], ['PORT', 'leaf-02 · swp12'], ['VRF', 'tenant-a']].map(([k, v], i) => {
    const r = H(sc.el, 'div', 'abs', `left:156px;top:${530 + i * 66}px;display:flex;align-items:baseline;gap:26px`);
    H(r, 'span', 'mono', 'width:70px;font-size:19px;font-weight:600;letter-spacing:.18em;color:var(--mute)', k);
    H(r, 'span', 'mono', 'font-size:31px;font-weight:600;color:var(--lime-2)', v); return r;
  });
  sc.rise(res, 2.3, 22, .5, .16); res.forEach(r => sc.out(r, 5.6, .35));
  const src = f.nodes['srv-04'], dst = f.nodes['srv-07'];
  sc.cls(src, 'hl', 2.4); sc.cls(f.links['srv-04:leaf-02'], 'ok', 2.7); sc.cls(f.nodes['leaf-02'], 'hl', 3.0);
  const ping = n => { const o = S(f.overL, 'g', { transform: `translate(${FP[n][0]},${FP[n][1]})` }); return S(o, 'circle', { class: 'c', r: 52, fill: 'none', stroke: 'var(--lime-2)', 'stroke-width': 2.5 }); };
  const pulse = (c, t0) => { sc.tw(c, { s: [.2, 1] }, t0, .9, E.out); sc.tw(c, { o: [0, .9] }, t0, .05, E.lin); sc.tw(c, { o: 0 }, t0 + .3, .6, E.lin); };
  pulse(ping('srv-04'), 2.4); pulse(ping('srv-07'), 7.3);

  const b2 = field(514, '<svg viewBox="0 0 24 24" width="36" height="36" fill="none" stroke="#9bd72d" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h15M13 6l6 6-6 6"/></svg>', '192.0.2.88', 6.5, 14);
  sc.rise(b2, 6.1, 30, .6);
  sc.cls(dst, 'hl', 7.3);
  const path = ['srv-04:leaf-02', 'leaf-02:spine-01', 'leaf-02:spine-02', 'leaf-04:spine-01', 'leaf-04:spine-02', 'srv-07:leaf-04'];
  [7.8, 8.1, 8.1, 8.5, 8.5, 8.9].forEach((t, i) => sc.cls(f.links[path[i]], 'ok', t));
  sc.cls([f.nodes['spine-01'], f.nodes['spine-02']], 'hl', 8.3); sc.cls(f.nodes['leaf-04'], 'hl', 8.7);
  const keep = new Set(['srv-04', 'srv-07', 'leaf-02', 'leaf-04', 'spine-01', 'spine-02']);
  Object.keys(f.nodes).filter(n => !keep.has(n)).forEach(n => sc.tw(f.nodes[n], { o: .28 }, 7.5, .6, E.lin));
  Object.keys(f.links).filter(id => !path.includes(id)).forEach(id => sc.tw(f.links[id], { o: .22 }, 7.5, .6, E.lin));
  SPINES.forEach((sp, j) => {
    const e = f.ends, pts = [e['srv-04:leaf-02'][0], e['srv-04:leaf-02'][1], e['leaf-02:' + sp][0], e['leaf-02:' + sp][1], e['leaf-04:' + sp][1], e['leaf-04:' + sp][0], e['srv-07:leaf-04'][1], e['srv-07:leaf-04'][0]];
    for (let n = 0; n < 2; n++) runner(sc, dots, pts, { t0: 9.1, t1: 14.2, period: 2.6, phase: j * .25 + n * .5, r: 6.5 });
  });
  const chips = ['intra-VRF', 'Leaf → Spine (ECMP) → Leaf', 'ECMP links · 2 up · 0 down'].map((t, i) => {
    const c = H(sc.el, 'span', 'chip abs', `left:120px;top:${650 + i * 68}px`); H(c, 'i'); H(c, 'span', '', '', t); return c;
  });
  sc.rise(chips, 9.5, 22, .5, .2);
  for (let i = 0; i < 10; i++) { sc.cue(1.1 + i / 14, 'click', { v: .06 }); sc.cue(6.5 + i / 14, 'click', { v: .06 }); }
  for (let i = 0; i < 3; i++) { sc.cue(2.3 + i * .16, 'pop', { f: 520 + i * 60, v: .04 }); sc.cue(9.5 + i * .2, 'pop', { f: 520 + i * 60, v: .04 }); }
  sc.cue(2.4, 'sonar', { f: 880, v: .05 }); sc.cue(7.3, 'sonar', { f: 1174.7, v: .05 });
  [69, 74, 77, 81].forEach((n, i) => sc.cue([7.8, 8.1, 8.5, 8.9][i], 'pluck', { n, v: .06, bus: 'fx' }));
  return sc;
});

/* 8 · tell: the alert, then Ask-AI */
SCENES.push(() => {
  const sc = new Scene('tell', 16.5, 14.6, 'Tell', 'TELL');
  sc.h1(sc.stack(120, 130, 800), 'Slack gets the alert.', .4, 5.0, 66);
  sc.h1(sc.stack(120, 130, 800), 'Ask-AI answers with evidence.', 5.3, 11.2, 66);
  sc.h1(sc.stack(120, 130, 800), 'It suggests.\n*You run.', 11.5, null, 66);

  const ln = H(sc.el, 'div', 'tag', 'left:124px;top:430px;letter-spacing:.14em'); const lt = H(ln, 'span', '', '', '02:50 · collection finished · alerts evaluated');
  sc.type(lt, .9, 34);
  const card = H(sc.el, 'div', 'card', 'left:120px;top:486px;width:760px;height:232px;padding:26px 30px;display:flex;flex-direction:column;gap:20px;border-left:8px solid var(--coral)');
  sc.tw(card, { o: [0, 1] }, 2.3, .25, E.lin); sc.tw(card, { x: [-70, 0] }, 2.3, .7, E.back);
  H(card, 'div', 'mono', 'font-size:19px;font-weight:600;letter-spacing:.14em;color:var(--mute)', '# netops');
  const cr = H(card, 'div', '', 'display:flex;gap:22px;align-items:flex-start'); cr.innerHTML = MARK(62);
  const cb = H(cr, 'div', '', 'display:flex;flex-direction:column;gap:12px');
  const ch = H(cb, 'div', '', 'display:flex;align-items:baseline;gap:14px'); H(ch, 'b', '', 'font:700 28px/1 var(--display);color:var(--paper)', 'NFA'); H(ch, 'span', 'mono', 'font-size:18px;color:var(--mute)', '02:50');
  H(cb, 'div', '', 'font:600 29px/1.2 var(--display);letter-spacing:-.01em;color:var(--paper)', 'LLDP mismatch · leaf-03 swp52');
  H(cb, 'div', 'mono', 'font-size:21px;color:var(--coral)', 'expected spine-02 · active spine-01');
  const pills = ['state changes', 'health summaries · 09:00 and 17:00', 'recoveries'].map((t, i) => {
    const c = H(sc.el, 'span', 'chip abs', `left:120px;top:${752 + i * 66}px;font-size:21px`); H(c, 'i'); H(c, 'span', '', '', t); return c;
  });
  sc.rise(pills, 3.2, 20, .5, .2);

  const ai = H(sc.el, 'div', 'card', 'left:980px;top:250px;width:820px;height:616px;padding:0;overflow:hidden;border-color:rgba(201,166,255,.45)');
  sc.rise(ai, 5.0, 60, .9);
  const ah = H(ai, 'div', '', 'height:72px;display:flex;align-items:center;gap:14px;padding:0 32px;border-bottom:2px solid var(--line)');
  H(ah, 'i', '', 'width:14px;height:14px;border-radius:50%;background:var(--violet)'); H(ah, 'b', '', 'font:700 27px/1 var(--display);color:var(--paper)', 'Ask-AI');
  const body = H(ai, 'div', '', 'padding:30px 32px;display:flex;flex-direction:column;gap:22px');
  const ub = H(body, 'div', '', 'align-self:flex-end;max-width:640px;min-height:66px;padding:17px 24px;border-radius:22px 22px 6px 22px;background:#222b1c;font:500 28px/1.15 var(--display);color:var(--paper)');
  const ut = H(ub, 'span', '', '', 'What is wrong with leaf-03?'); sc.type(ut, 5.8, 24);
  const uc = H(ub, 'span', 'caret', 'height:28px;background:var(--violet)'); sc.caret(uc, 5.4, 7.4);
  const ans = H(body, 'div', '', 'border-left:4px solid var(--violet);padding:4px 0 4px 24px;display:flex;flex-direction:column;gap:14px;font:500 28px/1.3 var(--display);color:var(--text)');
  const a1 = H(ans, 'div', '', '', 'swp52 is cabled to spine-01. The design expects spine-02.');
  const a2 = H(ans, 'div', '', 'color:var(--mute)', 'Intended peer in the active P2P design: spine-02 swp3, rack R02.');
  sc.fade(ans, 7.4, .3); sc.rise(a1, 7.6, 18, .6); sc.rise(a2, 8.5, 18, .6);
  const ev = H(body, 'div', '', 'display:flex;flex-wrap:wrap;gap:10px;margin-top:4px');
  const evs = ['sources · fresh', 'coverage · complete', '3 read-only checks'].map(t => { const c = H(ev, 'span', 'chip v', 'font-size:20px;padding:10px 16px'); H(c, 'i'); H(c, 'span', '', '', t); return c; });
  sc.pop(evs, 9.7, .45, .16);
  const act = H(body, 'div', '', 'display:flex;align-items:center;gap:20px;margin-top:10px');
  const bt = H(act, 'span', '', 'display:inline-flex;align-items:center;height:60px;padding:0 26px;border-radius:14px;border:2px solid var(--lime);color:var(--lime-2);font:700 24px/1 var(--display);white-space:nowrap', 'Run in Commands →');
  const nt = H(act, 'span', 'mono', 'font-size:19px;line-height:1.35;color:var(--mute)', 'prefilled · waits for an admin to click Run');
  sc.pop(bt, 11.7, .5); sc.fade(nt, 12.2, .5);
  for (let i = 0; i < 16; i++) sc.cue(.9 + i * .088, 'click', { v: .025 });
  sc.cue(2.3, 'chime', { notes: [81, 76], v: .08 }); sc.cue(2.3, 'thud', { v: .08 });
  for (let i = 0; i < 3; i++) { sc.cue(3.2 + i * .2, 'pop', { f: 500 + i * 50, v: .035 }); sc.cue(9.7 + i * .16, 'pop', { f: 700 + i * 60, v: .035 }); }
  sc.cue(5.0, 'whoosh', { dur: .8, v: .04 });
  for (let i = 0; i < 27; i++) sc.cue(5.8 + i / 24, 'click', { v: .05 });
  sc.cue(7.6, 'bell', { n: 88, v: .03 }); sc.cue(8.5, 'bell', { n: 86, v: .03 }); sc.cue(11.7, 'chime', { notes: [74, 81], v: .055 });
  return sc;
});
