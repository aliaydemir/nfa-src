'use strict';
/* ---------- small helpers ---------- */
const NS = 'http://www.w3.org/2000/svg';
const $ = (s, r = document) => r.querySelector(s);
const clamp = (v, a = 0, b = 1) => v < a ? a : v > b ? b : v;
const lerp = (a, b, p) => a + (b - a) * p;
const hash = n => { const x = Math.sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
const E = {
  lin: p => p,
  out: p => 1 - (1 - p) ** 3,
  out5: p => 1 - (1 - p) ** 5,
  in: p => p * p * p,
  io: p => p < .5 ? 4 * p * p * p : 1 - ((-2 * p + 2) ** 3) / 2,
  back: p => { const c = 1.70158; return 1 + (c + 1) * (p - 1) ** 3 + c * (p - 1) ** 2; }
};

/* ---------- text: a headline is split into words so each can rise on its own ---------- */
function buildWords(e) {
  const text = e.textContent; e.textContent = '';
  text.split('\n').forEach((ln, li) => {
    if (li) e.appendChild(document.createElement('br'));
    ln.split(' ').forEach((w, wi) => {
      if (wi) e.appendChild(document.createTextNode(' '));
      const em = w[0] === '*';
      const o = document.createElement('span'); o.className = 'w';
      const i = document.createElement('span'); i.className = 'wi' + (em ? ' em' : '');
      i.textContent = em ? w.slice(1) : w; o.appendChild(i); e.appendChild(o);
    });
  });
  e._wi = [...e.querySelectorAll('.wi')];
}

/* ---------- element builders ---------- */
function H(parent, tag, cls, css, t) {
  const e = document.createElement(tag || 'div');
  if (cls) e.className = cls;
  if (css) e.style.cssText = css;
  if (t != null) e.textContent = t;
  if (parent) parent.appendChild(e);
  return e;
}
function S(parent, tag, attrs, t) {
  const e = document.createElementNS(NS, tag);
  if (attrs) for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (t != null) e.textContent = t;
  if (parent) parent.appendChild(e);
  return e;
}

/* ---------- deterministic scene timeline: every style is a function of time ---------- */
const DEF = { o: 1, s: 1, sx: 1, sy: 1 };
function applyProps(e, v) {
  const c = e._c || (e._c = {});
  for (const k in v) {
    const val = v[k];
    if (k === 'o') { const s = val.toFixed(3); if (c.o !== s) { c.o = s; e.style.opacity = s; } }
    else if (k === 'dash') { const s = val.toFixed(4); if (c.d !== s) { c.d = s; e.style.strokeDashoffset = s; } }
    else if (k === 'clip') { const s = `inset(0 ${val.toFixed(2)}% 0 0)`; if (c.cl !== s) { c.cl = s; e.style.clipPath = s; } }
    else if (k === 'h') { const s = val.toFixed(1) + 'px'; if (c.h !== s) { c.h = s; e.style.height = s; } }
    else if (k === 'w') { const s = val.toFixed(1) + 'px'; if (c.w !== s) { c.w = s; e.style.width = s; } }
    else if (k[0] === '@') { const s = val.toFixed(2); if (c[k] !== s) { c[k] = s; e.setAttribute(k.slice(1), s); } }
  }
  if ('x' in v || 'y' in v || 's' in v || 'r' in v || 'sx' in v || 'sy' in v) {
    const x = v.x || 0, y = v.y || 0, r = v.r || 0, s = v.s == null ? 1 : v.s;
    const sx = s * (v.sx == null ? 1 : v.sx), sy = s * (v.sy == null ? 1 : v.sy);
    const str = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)` + (r ? ` rotate(${r.toFixed(2)}deg)` : '') +
      (sx !== 1 || sy !== 1 ? ` scale(${sx.toFixed(4)},${sy.toFixed(4)})` : '');
    if (c.t !== str) { c.t = str; e.style.transform = str; }
  }
}

class Scene {
  constructor(id, dur, hold, name, chap, o = {}) {
    this.id = id; this.dur = dur; this.hold = hold; this.name = name; this.chap = chap;
    this.fin = o.fin == null ? .5 : o.fin; this.fout = o.fout == null ? .45 : o.fout; this.push = o.push == null ? 1 : o.push;
    this.el = H($('#scenes'), 'section', 'scene'); this.el.id = 's-' + id;
    this.map = new Map(); this.fns = [];
  }
  svg() { return this.art || (this.art = S(this.el, 'svg', { class: 'art', viewBox: '0 0 1920 1080', 'aria-hidden': 'true' })); }
  tw(els, props, t0 = 0, dur = .6, ease = E.out, stag = 0) {
    (Array.isArray(els) ? els : [els]).forEach((e, i) => {
      let st = this.map.get(e); if (!st) { st = {}; this.map.set(e, st); }
      for (const k in props) {
        const v = props[k], a = Array.isArray(v);
        (st[k] || (st[k] = [])).push({ t0: t0 + i * stag, dur, ease, from: a ? v[0] : null, to: a ? v[1] : v });
      }
    });
    return this;
  }
  fn(f, t0 = 0, dur = 0, ease = E.lin) { this.fns.push({ f, t0, dur, ease }); return this; }
  cue(t, k, p) { (this.cues || (this.cues = [])).push({ t, k, p: p || {} }); return this; }   // a sound at scene time t
  draw(p, t0, dur = .8, ease = E.io) {
    p.setAttribute('pathLength', '1'); p.style.strokeDasharray = '1 1';
    this.tw(p, { dash: [1, 0] }, t0, dur, ease); this.tw(p, { o: [0, 1] }, t0, .02, E.lin); return this;
  }
  pop(e, t0, dur = .5, stag = 0) { this.tw(e, { o: [0, 1] }, t0, .18, E.lin, stag); this.tw(e, { s: [.4, 1] }, t0, dur, E.back, stag); return this; }
  rise(e, t0, dy = 34, dur = .7, stag = 0) { this.tw(e, { o: [0, 1] }, t0, dur * .6, E.lin, stag); this.tw(e, { y: [dy, 0] }, t0, dur, E.out5, stag); return this; }
  fade(e, t0, dur = .5, stag = 0) { this.tw(e, { o: [0, 1] }, t0, dur, E.lin, stag); return this; }
  out(e, t0, dur = .4) { this.tw(e, { o: 0 }, t0, dur, E.lin); return this; }
  cls(els, cl, t0, t1 = 1e9) {
    const arr = Array.isArray(els) ? els : [els];
    return this.fn((p, t) => {
      const on = t >= t0 && t < t1;
      for (const e of arr) { const k = e._k || (e._k = {}); if (k[cl] !== on) { k[cl] = on; e.classList.toggle(cl, on); } }
    });
  }
  words(e, t0, stag = .07, dur = .8) {
    e.classList.add('split'); buildWords(e);
    return this.fn((p, t) => {
      const ws = e._wi;
      for (let i = 0; i < ws.length; i++) {
        const q = E.out5(clamp((t - t0 - i * stag) / dur));
        const s = `translateY(${((1 - q) * 118).toFixed(1)}%)`;
        if (ws[i]._s !== s) { ws[i]._s = s; ws[i].style.transform = s; ws[i].style.visibility = q > 0 ? 'visible' : 'hidden'; }
      }
    });
  }
  type(e, t0, cps = 22) {
    const s = e.textContent; e.textContent = '';
    return this.fn((p, t) => {
      const cur = s.slice(0, Math.round(clamp((t - t0) * cps, 0, s.length)));
      if (e._s !== cur) { e._s = cur; e.textContent = cur; }
    });
  }
  caret(e, t0, t1) {
    return this.fn((p, t) => { const s = (t >= t0 && t < t1 && Math.floor(t * 2) % 2 === 0) ? '1' : '0'; if (e._o !== s) { e._o = s; e.style.opacity = s; } });
  }
  stack(x, y, w, css = '') { return H(this.el, 'div', 'stack', `left:${x}px;top:${y}px;width:${w}px;${css}`); }
  h1(parent, t, t0, tOut, size, css = '') {
    const e = H(parent, 'h2', 'h1' + (parent === this.el ? ' abs' : ''), (size ? `font-size:${size}px;` : '') + css, t);
    this.words(e, t0); if (tOut != null) this.out(e, tOut, .4); return e;
  }
  p(parent, t, t0, tOut, size, css = '') {
    const e = H(parent, 'p', 'p' + (parent === this.el ? ' abs' : ''), (size ? `font-size:${size}px;` : '') + css, t);
    this.rise(e, t0, 26, .7); if (tOut != null) this.out(e, tOut, .4); return e;
  }
  finalize() {
    if (this.fin > 0) this.tw(this.el, { o: [0, 1] }, 0, this.fin, E.lin);
    if (this.fout > 0) this.tw(this.el, { o: [1, 0] }, this.dur - this.fout, this.fout, E.lin);
    if (this.push !== 1) this.tw(this.el, { s: [1, this.push] }, 0, this.dur, E.lin);   // a slow push-in, as a camera would
    for (const st of this.map.values()) for (const k in st) {
      const tr = st[k].sort((a, b) => a.t0 - b.t0);
      let prev = k in DEF ? DEF[k] : 0;
      for (const a of tr) { if (a.from == null) a.from = prev; prev = a.to; }
    }
  }
  render(t) {
    const v = {};
    for (const [e, st] of this.map) {
      for (const k in v) delete v[k];
      for (const k in st) {
        const tr = st[k]; let val = tr[0].from;
        for (let i = 0; i < tr.length; i++) {
          const a = tr[i]; if (t < a.t0) break;
          val = a.from + (a.to - a.from) * a.ease(a.dur > 0 ? clamp((t - a.t0) / a.dur) : 1);
        }
        v[k] = val;
      }
      applyProps(e, v);
    }
    for (const f of this.fns) {
      const p = f.dur > 0 ? clamp((t - f.t0) / f.dur) : (t >= f.t0 ? 1 : 0);
      f.f(f.ease(p), t, p);
    }
  }
}

/* ---------- shared drawing: the fabric ---------- */
const SPINES = ['spine-01', 'spine-02'], LEAVES = ['leaf-01', 'leaf-02', 'leaf-03', 'leaf-04'];
const FP = {
  'spine-01': [340, 70], 'spine-02': [660, 70],
  'leaf-01': [130, 270], 'leaf-02': [377, 270], 'leaf-03': [623, 270], 'leaf-04': [870, 270],
  'srv-01': [70, 450], 'srv-02': [190, 450], 'srv-03': [317, 450], 'srv-04': [437, 450],
  'srv-05': [563, 450], 'srv-06': [683, 450], 'srv-07': [810, 450], 'srv-08': [930, 450]
};
const SLOT = [-72, -36, 0, 36, 72], UPL = [-24, 24];
/* o.live: leaf-03's second uplink sits in spine-01 instead of spine-02 (the wrong cable of the story) */
function fabric(parent, o = {}) {
  const g = S(parent, 'g', o.at ? { transform: `translate(${o.at[0]},${o.at[1]}) scale(${o.at[2] || 1})` } : null);
  const linkL = S(g, 'g'), overL = S(g, 'g'), nodeL = S(g, 'g');
  const links = {}, nodes = {}, ends = {};
  const link = (id, a, b) => {
    ends[id] = [a, b];
    links[id] = S(linkL, 'path', { class: 'lk', d: `M${a[0]} ${a[1]}L${b[0]} ${b[1]}` });
  };
  LEAVES.forEach((lf, i) => SPINES.forEach((sp, j) => {
    const a = [FP[lf][0] + UPL[j], FP[lf][1] - 24];
    if (o.live && lf === 'leaf-03' && j === 1) link('wrong', a, [FP['spine-01'][0] + SLOT[4], FP['spine-01'][1] + 24]);
    else link(lf + ':' + sp, a, [FP[sp][0] + SLOT[i], FP[sp][1] + 24]);
  }));
  if (o.servers) for (let k = 0; k < 8; k++) {
    const sv = 'srv-0' + (k + 1), lf = LEAVES[k >> 1];
    link(sv + ':' + lf, [FP[sv][0], FP[sv][1] - 20], [FP[lf][0] + (k % 2 ? 32 : -32), FP[lf][1] + 24]);
  }
  const node = (name, kind) => {
    const [x, y] = FP[name];
    const outer = S(nodeL, 'g', { transform: `translate(${x},${y})` });
    const n = S(outer, 'g', { class: 'nd c' + (o.bp ? ' bp' : '') });
    if (kind === 'srv') {
      S(n, 'rect', { class: 'body', x: -30, y: -20, width: 60, height: 40, rx: 7 });
      S(n, 'rect', { class: 'pt', x: -18, y: -8, width: 36, height: 4, rx: 2 });
      S(n, 'rect', { class: 'pt', x: -18, y: 3, width: 22, height: 4, rx: 2 });
    } else {
      const w = kind === 'spine' ? 190 : 150, np = kind === 'spine' ? 11 : 8;
      S(n, 'rect', { class: 'body', x: -w / 2, y: -24, width: w, height: 48, rx: 9 });
      for (let i = 0; i < np; i++) S(n, 'rect', { class: 'pt', x: -(np * 14 - 5) / 2 + i * 14, y: -15, width: 9, height: 6, rx: 1.5 });
      S(n, 'text', { y: 15 }, name);
    }
    nodes[name] = n;
  };
  SPINES.forEach(n => node(n, 'spine')); LEAVES.forEach(n => node(n, 'leaf'));
  if (o.servers) for (let k = 0; k < 8; k++) node('srv-0' + (k + 1), 'srv');
  return { g, linkL, overL, nodeL, links, nodes, ends, sw: [...SPINES, ...LEAVES].map(n => nodes[n]) };
}
/* a dot that runs along a polyline, looping between t0 and t1 */
function runner(sc, parent, pts, o) {
  const d = S(parent, 'circle', { r: o.r || 6, fill: o.color || 'var(--lime-2)' });
  const seg = [0]; for (let i = 1; i < pts.length; i++) seg.push(seg[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
  const L = seg[seg.length - 1];
  sc.fn((p, t) => {
    const on = t >= o.t0 && t < o.t1;
    let q = on ? (((t - o.t0) / o.period + (o.phase || 0)) % 1) : 0;
    const fadeEdge = Math.min(1, q * 8, (1 - q) * 8);
    d.style.opacity = on ? (o.once && (t - o.t0) > o.period ? 0 : fadeEdge).toFixed(2) : '0';
    q = (o.ease || E.lin)(q) * L;
    let i = 1; while (i < seg.length - 1 && seg[i] < q) i++;
    const k = (q - seg[i - 1]) / ((seg[i] - seg[i - 1]) || 1);
    d.setAttribute('cx', lerp(pts[i - 1][0], pts[i][0], k).toFixed(1));
    d.setAttribute('cy', lerp(pts[i - 1][1], pts[i][1], k).toFixed(1));
  });
  return d;
}
const cubic = (a, b, c, d, n = 28) => { const r = []; for (let i = 0; i <= n; i++) { const t = i / n, u = 1 - t; r.push([u * u * u * a[0] + 3 * u * u * t * b[0] + 3 * u * t * t * c[0] + t * t * t * d[0], u * u * u * a[1] + 3 * u * u * t * b[1] + 3 * u * t * t * c[1] + t * t * t * d[1]]); } return r; };

/* NFA's own mark and wordmark, as separate strokes so they can draw themselves */
function logo(sc, parent, x, y, k, t0) {
  const g = S(parent, 'g', { transform: `translate(${x - 98 * k},${y - 32 * k}) scale(${k})` });
  const st = { fill: 'none', stroke: '#9bd72d', 'stroke-width': 5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
  const m1 = S(g, 'path', { ...st, d: 'M11 48V16l20 16 21-16v32' });
  const m2w = S(g, 'g', { opacity: .62 }), m2 = S(m2w, 'path', { ...st, d: 'M11 48l20-16 21 16' });
  sc.draw(m1, t0, 1.0); sc.draw(m2, t0 + .5, .7);
  [[11, 48], [11, 16], [31, 32], [52, 16], [52, 48]].forEach((p, i) => {
    const c = S(g, 'circle', { class: 'c', cx: p[0], cy: p[1], r: 4, fill: '#d9f6aa' }); sc.pop(c, t0 + .15 + i * .16, .5);
  });
  const lt = { fill: 'none', stroke: '#f5f7f1', 'stroke-width': 7, 'stroke-linejoin': 'round', 'stroke-linecap': 'butt' };
  [['M77 48V16l25 32V16', .8, .7], ['M120 48V16h22', 1.15, .45], ['M120 31h19', 1.45, .25], ['M152 48l14-32h3l14 32', 1.5, .6], ['M157 37h21', 1.95, .25]]
    .forEach(([d, dt, du]) => sc.draw(S(g, 'path', { ...lt, d }), t0 + dt, du));
  return g;
}

/* ---------- shared drawing: the wall of ports (cold open and close) ---------- */
const WALL = (() => {
  const R = 7, U = 11, RW = 240, RG = 17, UH = 76, UG = 10, X0 = 69, Y0 = 72, AM = { r: 4, u: 5, row: 0, c: 9 };
  const fx = X0 + AM.r * (RW + RG) + 17 + AM.c * 13.6 + 4.5, fy = Y0 + AM.u * (UH + UG) + 20 + 2;
  function draw(ctx, t, o) {
    const z = o.z, ox = o.cx - fx * z, oy = o.cy - fy * z;
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.globalAlpha = 1; ctx.fillStyle = '#060805'; ctx.fillRect(0, 0, 1920, 1080);
    ctx.setTransform(z, 0, 0, z, ox, oy);
    const x0 = -ox / z, x1 = (1920 - ox) / z, y0 = -oy / z, y1 = (1080 - oy) / z;
    for (let r = 0; r < R; r++) for (let u = 0; u < U; u++) {
      const ux = X0 + r * (RW + RG), uy = Y0 + u * (UH + UG);
      if (ux > x1 || ux + RW < x0 || uy > y1 || uy + UH < y0) continue;
      const id = r * U + u, on = clamp((o.power - (.25 + r * .17 + u * .05 + hash(id) * .35)) / .5);
      ctx.globalAlpha = 1; ctx.fillStyle = '#0d110b'; ctx.fillRect(ux, uy, RW, UH);
      ctx.strokeStyle = '#1b2117'; ctx.lineWidth = 1.5; ctx.strokeRect(ux + .75, uy + .75, RW - 1.5, UH - 1.5);
      for (let row = 0; row < 2; row++) for (let c = 0; c < 16; c++) {
        const pid = id * 32 + row * 16 + c, px = ux + 17 + c * 13.6, py = uy + 20 + row * 24;
        ctx.globalAlpha = 1; ctx.fillStyle = '#060805'; ctx.fillRect(px, py + 6.5, 9, 9);
        if (on <= 0 || (r === AM.r && u === AM.u && row === AM.row && c === AM.c)) continue;
        const h1 = hash(pid); let b = h1 > .17 ? .42 + .5 * (.5 + .5 * Math.sin(t * (.9 + 2.3 * hash(pid + .5)) + h1 * 40)) : 0;
        if (o.ripple >= 0) { const d = Math.hypot(px - fx, py - fy); b = Math.min(1, b + Math.exp(-(((d - o.ripple * 620) / 80) ** 2))); }
        if (b > 0) { ctx.globalAlpha = b * on * o.dim; ctx.fillStyle = '#9bd72d'; ctx.fillRect(px, py, 9, 4); }
      }
    }
    // the one port of the story
    const pulse = .55 + .45 * Math.sin(t * 5), a = o.amber;
    const col = a > .5 ? '255,201,77' : '155,215,45';
    ctx.globalAlpha = 1;
    const gr = ctx.createRadialGradient(fx, fy, 0, fx, fy, 46);
    gr.addColorStop(0, `rgba(${col},${(.5 * (a > .5 ? pulse : .8) * o.glow).toFixed(3)})`); gr.addColorStop(1, `rgba(${col},0)`);
    ctx.fillStyle = gr; ctx.fillRect(fx - 46, fy - 46, 92, 92);
    ctx.globalAlpha = a > .5 ? .45 + .55 * pulse : 1; ctx.fillStyle = `rgb(${col})`; ctx.fillRect(fx - 4.5, fy - 2, 9, 4);
    if (o.ring > 0) {
      const q = (t * .55) % 1;
      ctx.globalAlpha = (1 - q) * .7 * o.ring; ctx.strokeStyle = `rgb(${col})`; ctx.lineWidth = 1.6;
      ctx.beginPath(); ctx.arc(fx, fy, 8 + q * 34, 0, 6.2832); ctx.stroke();
    }
    ctx.globalAlpha = 1; ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  return { draw, fx, fy };
})();
