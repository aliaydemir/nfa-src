/* ---------- sound: an original score and effects, synthesised in the page (no audio files) ---------- */
const AUD = (() => {
  const mtof = m => 440 * 2 ** ((m - 69) / 12);
  const STEP = .125, LOOK = .3;                       // a sixteenth at 120 bpm; how far ahead notes are handed to the audio clock
  const CH = [                                        // four bars, two seconds each: Dm9, Bbmaj7, Fadd9, Cadd9
    { b: 38, pad: [53, 57, 60, 64], arp: [62, 65, 69, 72, 76] },
    { b: 34, pad: [53, 57, 58, 62], arp: [58, 62, 65, 69, 74] },
    { b: 41, pad: [53, 57, 60, 67], arp: [65, 69, 72, 79, 72] },
    { b: 36, pad: [52, 55, 60, 62], arp: [60, 64, 67, 74, 67] }
  ];
  const P8 = [0, 2, 1, 3, 2, 4, 3, 1], P16 = [0, 1, 2, 3, 4, 3, 2, 1, 0, 2, 1, 3, 2, 4, 3, 2];
  const SUS = { pad: 1, drone: 1, bass: 1, hum: 1, scan: 1 };
  let ctx = null, G = null, on = true, events = [], ptr = 0, anchor = null, minWhen = 0;

  function graph(c) {
    const g = { c, live: new Set() };
    const comp = c.createDynamicsCompressor(); comp.threshold.value = -16; comp.knee.value = 12; comp.ratio.value = 3; comp.attack.value = .006; comp.release.value = .22;
    g.master = c.createGain(); g.master.gain.value = 1; g.tr = c.createGain(); g.tr.gain.value = 1;
    g.tr.connect(g.master); g.master.connect(comp); comp.connect(c.destination);
    g.mus = c.createGain(); g.mus.gain.value = .8; g.mus.connect(g.tr);
    g.fx = c.createGain(); g.fx.gain.value = 1.7; g.fx.connect(g.tr);
    const sr = c.sampleRate, len = Math.floor(sr * 2.4), ir = c.createBuffer(2, len, sr);
    for (let ch = 0; ch < 2; ch++) { const d = ir.getChannelData(ch); for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / len) ** 2.8; }
    const conv = c.createConvolver(); conv.buffer = ir; const wet = c.createGain(); wet.gain.value = .32; conv.connect(wet); wet.connect(g.master);
    g.rsend = c.createGain(); g.rsend.connect(conv);
    const dl = c.createDelay(1); dl.delayTime.value = .375; const fb = c.createGain(); fb.gain.value = .3;
    const lp = c.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 2600;
    dl.connect(lp); lp.connect(fb); fb.connect(dl); const dw = c.createGain(); dw.gain.value = .5; lp.connect(dw); dw.connect(g.master);
    g.dsend = c.createGain(); g.dsend.connect(dl);
    const nb = c.createBuffer(1, sr * 2, sr), nd = nb.getChannelData(0); for (let i = 0; i < nd.length; i++) nd[i] = Math.random() * 2 - 1;
    g.noise = nb;
    return g;
  }
  /* building blocks */
  const keep = (g, n, t0, t1, off) => { n.start(t0, off || 0); n.stop(t1); g.live.add(n); n.onended = () => g.live.delete(n); return n; };
  const osc = (g, type, f, t0, t1, dest, det) => { const n = g.c.createOscillator(); n.type = type; n.frequency.setValueAtTime(f, t0); if (det) n.detune.setValueAtTime(det, t0); n.connect(dest); return keep(g, n, t0, t1); };
  const nz = (g, t0, t1, dest) => { const n = g.c.createBufferSource(); n.buffer = g.noise; n.loop = true; n.connect(dest); return keep(g, n, t0, t1, Math.random() * 1.5); };
  const amp = (g, v, dest) => { const a = g.c.createGain(); a.gain.value = v; a.connect(dest); return a; };
  const bus = (g, to, rs, ds) => { const e = g.c.createGain(); e.gain.value = 0; e.connect(to); if (rs) e.connect(amp(g, rs, g.rsend)); if (ds) e.connect(amp(g, ds, g.dsend)); return e; };
  const filt = (g, type, f, q) => { const b = g.c.createBiquadFilter(); b.type = type; b.frequency.value = f; if (q) b.Q.value = q; return b; };
  const ad = (e, t, a, v, d) => { e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime(v, t + a); e.gain.exponentialRampToValueAtTime(.0001, t + a + d); };
  const hold = (e, t, a, v, dur, r) => { e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime(v, t + a); e.gain.setValueAtTime(v, t + Math.max(a, dur)); e.gain.linearRampToValueAtTime(0, t + Math.max(a, dur) + r); };

  /* voices: (graph, start time on the audio clock, parameters) */
  const V = {
    pad(g, t, p) {
      const dur = p.dur, a = p.att || .45, r = p.rel || 1.1, cut = p.cut || 1500, f = filt(g, 'lowpass', cut, .5), e = bus(g, g.mus, .55);
      f.frequency.setValueAtTime(cut * .55, t); f.frequency.linearRampToValueAtTime(cut, t + Math.min(dur, 1.2)); f.frequency.linearRampToValueAtTime(cut * .6, t + dur + r);
      f.connect(e); hold(e, t, a, (p.v || .05) / Math.sqrt(p.notes.length * 2) * 1.6, dur, r);
      for (const n of p.notes) { osc(g, 'sawtooth', mtof(n), t, t + dur + r + .1, f, -8); osc(g, 'sawtooth', mtof(n), t, t + dur + r + .1, f, 8); }
    },
    drone(g, t, p) {
      const f = filt(g, 'lowpass', 230, .7), e = bus(g, g.mus, .4), fq = mtof(p.n || 38);
      f.connect(e); hold(e, t, p.att || 2.5, p.v || .06, p.dur, 1.2);
      osc(g, 'sawtooth', fq, t, t + p.dur + 1.4, amp(g, .5, f), -6); osc(g, 'sawtooth', fq, t, t + p.dur + 1.4, amp(g, .5, f), 6); osc(g, 'sine', fq / 2, t, t + p.dur + 1.4, f);
    },
    bass(g, t, p) {
      const f = mtof(p.n), d = p.dur, v = p.v || .16, lp = filt(g, 'lowpass', 420), e = bus(g, g.mus);
      lp.connect(e);
      if (p.long) hold(e, t, p.att || .03, v, d - .05, .2);
      else { e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime(v, t + .012); e.gain.exponentialRampToValueAtTime(v * .3, t + d); e.gain.linearRampToValueAtTime(0, t + d + .05); }
      osc(g, 'sine', f, t, t + d + .3, lp); osc(g, 'triangle', f * 2, t, t + d + .3, amp(g, .38, lp));
    },
    pluck(g, t, p) {
      const f = mtof(p.n), d = p.dec || .25, lp = filt(g, 'lowpass', 2000, 1.2), e = bus(g, p.bus === 'fx' ? g.fx : g.mus, .22, .42);
      lp.frequency.setValueAtTime(Math.min(9000, f * 6), t); lp.frequency.exponentialRampToValueAtTime(Math.max(300, f * 1.2), t + d);
      lp.connect(e); ad(e, t, .004, p.v || .05, d + .08);
      osc(g, 'triangle', f, t, t + d + .14, lp); osc(g, 'square', f, t, t + d + .14, amp(g, .16, lp), 5);
    },
    bell(g, t, p) {
      const f = mtof(p.n), d = p.dec || 1.3, e = bus(g, p.bus === 'mus' ? g.mus : g.fx, .6, .12);
      e.gain.setValueAtTime(p.v || .05, t);
      for (const [r, v, k] of [[1, .8, 1], [2.76, .26, .45], [5.4, .08, .2]]) { const a = g.c.createGain(); a.connect(e); ad(a, t, .003, v, d * k); osc(g, 'sine', f * r, t, t + d * k + .05, a); }
    },
    kick(g, t, p) {
      const e = bus(g, g.mus), n = g.c.createOscillator(); n.frequency.setValueAtTime(118, t); n.frequency.exponentialRampToValueAtTime(44, t + .11);
      n.connect(e); keep(g, n, t, t + .34); ad(e, t, .004, p.v || .3, .27);
    },
    hat(g, t, p) { const h = filt(g, 'highpass', 7600), e = bus(g, g.mus); h.connect(e); ad(e, t, .001, (p.v || .03) * 2.2, .04); nz(g, t, t + .07, h); },
    /* effects */
    tick(g, t, p) { const e = bus(g, g.fx, .25), d = p.dec || .05; ad(e, t, .002, p.v || .04, d); osc(g, 'sine', p.f || 1800, t, t + d + .04, e); },
    click(g, t, p) { const b = filt(g, 'bandpass', 2600 + Math.random() * 1800, 1.4), e = bus(g, g.fx, .08); b.connect(e); ad(e, t, .001, (p.v || .05) * 3, .018); nz(g, t, t + .04, b); },
    pop(g, t, p) {
      const e = bus(g, g.fx, .18), n = g.c.createOscillator(), f = p.f || 520; n.frequency.setValueAtTime(f, t); n.frequency.exponentialRampToValueAtTime(f * .5, t + .09);
      n.connect(e); keep(g, n, t, t + .16); ad(e, t, .003, p.v || .05, .11);
    },
    tock(g, t, p) {
      const e = bus(g, g.fx, .2), n = g.c.createOscillator(), f = p.f || 170; n.frequency.setValueAtTime(f, t); n.frequency.exponentialRampToValueAtTime(f * .55, t + .12);
      n.connect(e); keep(g, n, t, t + .26); ad(e, t, .003, p.v || .1, .18); V.click(g, t, { v: (p.v || .1) * .25 });
    },
    thud(g, t, p) {
      const e = bus(g, g.fx, .25), n = g.c.createOscillator(); n.frequency.setValueAtTime(92, t); n.frequency.exponentialRampToValueAtTime(38, t + .35);
      n.connect(e); keep(g, n, t, t + .75); ad(e, t, .006, p.v || .25, .6);
    },
    whoosh(g, t, p) {
      const d = p.dur || .7, f0 = p.f0 || 350, f1 = p.f1 || 3200, b = filt(g, 'bandpass', f0, p.q || .8), e = bus(g, g.fx, .35);
      b.frequency.setValueAtTime(p.up === 0 ? f1 : f0, t); b.frequency.exponentialRampToValueAtTime(p.up === 0 ? f0 : f1, t + d);
      b.connect(e); e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime((p.v || .05) * 2.6, t + d * .65); e.gain.linearRampToValueAtTime(0, t + d);
      nz(g, t, t + d + .05, b);
    },
    riser(g, t, p) {
      const d = p.dur || 1.2; V.whoosh(g, t, { dur: d, v: p.v || .05, f0: 300, f1: 6000 });
      const e = bus(g, g.fx, .4), n = g.c.createOscillator(); n.type = 'triangle'; n.frequency.setValueAtTime(196, t); n.frequency.exponentialRampToValueAtTime(784, t + d);
      n.connect(e); keep(g, n, t, t + d + .05); e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime((p.v || .05) * .5, t + d * .9); e.gain.linearRampToValueAtTime(0, t + d);
    },
    zip(g, t, p) {
      const d = p.dur || .55, e = bus(g, g.fx, .45), n = g.c.createOscillator(); n.frequency.setValueAtTime(p.f0 || 330, t); n.frequency.exponentialRampToValueAtTime(p.f1 || 1250, t + d);
      n.connect(e); keep(g, n, t, t + d + .05); e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime(p.v || .03, t + d * .5); e.gain.linearRampToValueAtTime(0, t + d);
    },
    sonar(g, t, p) { const e = bus(g, g.fx, .5, .5); ad(e, t, .004, p.v || .05, .9); osc(g, 'sine', p.f || 880, t, t + 1, e); },
    chime(g, t, p) { p.notes.forEach((n, i) => V.bell(g, t + i * (p.gap || .13), { n, v: p.v, dec: p.dec || 1.2 })); },
    err(g, t, p) {
      const lp = filt(g, 'lowpass', 1000, 1), e = bus(g, g.fx, .4);
      lp.frequency.setValueAtTime(1100, t); lp.frequency.exponentialRampToValueAtTime(260, t + .8);
      lp.connect(e); ad(e, t, .012, (p.v || .12) * .6, .9);
      osc(g, 'sawtooth', mtof(50), t, t + 1, lp); osc(g, 'sawtooth', mtof(51), t, t + 1, lp); osc(g, 'sine', mtof(38), t, t + 1, lp);
    },
    shimmer(g, t, p) {
      const d = p.dur || 1.6, v = p.v || .03, h = filt(g, 'bandpass', 7000, 1.5), e = bus(g, g.fx, .8);
      h.frequency.setValueAtTime(5200, t); h.frequency.linearRampToValueAtTime(9000, t + d);
      h.connect(e); e.gain.setValueAtTime(0, t); e.gain.linearRampToValueAtTime(v * 2.4, t + d * .5); e.gain.linearRampToValueAtTime(0, t + d);
      nz(g, t, t + d + .05, h);
      [86, 93, 98].forEach((n, i) => { const a = bus(g, g.fx, .8); a.gain.setValueAtTime(0, t); a.gain.linearRampToValueAtTime(v * .35, t + d * (.3 + i * .15)); a.gain.linearRampToValueAtTime(0, t + d); osc(g, 'sine', mtof(n), t, t + d + .05, a); });
    },
    hum(g, t, p) {
      const lp = filt(g, 'lowpass', 190), e = bus(g, g.fx, .2); lp.connect(e); hold(e, t, Math.min(.9, p.dur * .4), p.v || .04, p.dur - .8, .8);
      osc(g, 'sawtooth', 55, t, t + p.dur + .1, amp(g, .5, lp)); osc(g, 'sine', 110, t, t + p.dur + .1, amp(g, .6, lp)); osc(g, 'sine', 55, t, t + p.dur + .1, lp);
    },
    scan(g, t, p) {
      const b = filt(g, 'bandpass', 900, 2.2), e = bus(g, g.fx, .3); b.frequency.setValueAtTime(900, t); b.frequency.linearRampToValueAtTime(2600, t + p.dur);
      b.connect(e); hold(e, t, .4, (p.v || .03) * 2.6, p.dur - .4, .4); nz(g, t, t + p.dur + .1, b);
    }
  };

  /* the score, written out once as timed events on the film clock */
  function compose(st, total) {
    const ev = [], add = (t, k, p) => ev.push({ t, k, p: p || {} });
    const S = id => st[id], G0 = S('connect'), END = S('close');
    add(.4, 'drone', { dur: S('title') - 1.2, v: .06 }); add(9, 'bell', { n: 76, v: .02, dec: 2, bus: 'mus' });
    const T = S('title');
    add(T + 1.15, 'pad', { notes: [50, 57, 62, 64, 69], dur: 2.5, att: 1.0, v: .075, cut: 1900 }); add(T + 2, 'bass', { n: 38, dur: 1.8, long: 1, v: .1, att: .4 });
    add(T + 2.05, 'bell', { n: 81, v: .05, dec: 2.2, bus: 'mus' }); add(T + 2, 'thud', { v: .12 });
    add(T + 3.9, 'pad', { notes: [53, 58, 62, 65, 69], dur: 2.3, att: .7, v: .065, cut: 1700 }); add(T + 4, 'bass', { n: 34, dur: 2.2, long: 1, v: .095, att: .3 });
    add(T + 4.05, 'bell', { n: 77, v: .04, dec: 2, bus: 'mus' });
    add(G0 - 1.2, 'riser', { dur: 1.2, v: .05 });
    const V0 = S('validate');
    const sec = [
      [G0, S('collect'), { pad: 1, bass: 'long', pl: 1 }],
      [S('collect'), V0, { pad: 1, bass: 'long', arp: 8, hat: 1 }],
      [V0, V0 + 8.8, { pad: 1, bass: 'pulse', arp: 8, hat: 1 }],
      [V0 + 8.8, V0 + 11, { tense: 1 }],
      [V0 + 11, S('analyze'), { pad: 1, bass: 'long' }],
      [S('analyze'), S('see'), { pad: 1, bass: 'pulse', arp: 16, kick: 1, hat: 1 }],
      [S('see'), S('find'), { pad: 1, bass: 'long', bell: 1 }],
      [S('find'), S('tell'), { pad: 1, bass: 'pulse', arp: 8, hat: 1 }],
      [S('tell'), S('provision'), { pad: 1, bass: 'long', arp: 8, hi: 1 }],
      [S('provision'), S('build'), { pad: 1, bass: 'pulse', arp: 8, kick: 1, hat: 1 }],
      [S('build'), S('run'), { pad: 1, bass: 'pulse', arp: 16, kick: 1, hat: 1 }],
      [S('run'), END, { pad: 1, bass: 'pulse', arp: 16, kick: 1, hat: 1, bell: 1 }]
    ];
    for (const [a, b, L] of sec) {
      if (a > G0) { add(a - .6, 'whoosh', { dur: .6, v: .035, f0: 500, f1: 5000 }); add(a, 'thud', { v: .085 }); }
      if (L.tense) { add(a, 'pad', { notes: [50, 57, 58, 64], dur: b - a - .2, att: .15, v: .055, cut: 800 }); add(a, 'bass', { n: 38, dur: b - a - .2, long: 1, v: .1 }); continue; }
      for (let k = Math.floor((a - G0) / 2); G0 + k * 2 < b; k++) {
        const t0 = Math.max(a, G0 + k * 2), t1 = Math.min(b, G0 + k * 2 + 2), c = CH[k & 3];
        if (t1 - t0 < .2) continue;
        if (L.pad) add(t0, 'pad', { notes: c.pad, dur: t1 - t0, v: L.bass === 'pulse' ? .062 : .054, cut: L.arp === 16 ? 1900 : 1500 });
        if (L.bass === 'long') add(t0, 'bass', { n: c.b, dur: t1 - t0, long: 1, v: .088 });
      }
      for (let s = Math.ceil((a - G0) / STEP - 1e-6); G0 + s * STEP < b - 1e-6; s++) {
        const t = G0 + s * STEP, c = CH[(s >> 4) & 3], beat = (s & 3) === 0;
        if (L.arp === 16) add(t, 'pluck', { n: c.arp[P16[s & 15]], v: beat ? .072 : .05, dec: .16 });
        else if (L.arp === 8 && !(s & 1)) add(t, 'pluck', { n: c.arp[P8[(s >> 1) & 7]] + (L.hi ? 12 : 0), v: (beat ? .078 : .056) * (L.hi ? .6 : 1) });
        if (L.bass === 'pulse' && !(s & 1)) add(t, 'bass', { n: c.b, dur: .2, v: beat ? .21 : .15 });
        if (L.kick && beat) add(t, 'kick', { v: (s & 7) === 0 ? .42 : .34 });
        if (L.hat && (s & 3) === 2) add(t, 'hat', { v: .04 });
        if (L.bell && (s & 15) === 0) add(t, 'bell', { n: [76, 74, 79, 74][(s >> 4) & 3], v: .052, bus: 'mus' });
        if (L.bell && (s & 15) === 8) add(t, 'bell', { n: [72, 69, 72, 67][(s >> 4) & 3], v: .036, bus: 'mus' });
        if (L.pl && (s & 7) === 0) add(t, 'pluck', { n: c.arp[(s & 8) ? 2 : 0], v: (s & 8) ? .052 : .072, dec: .4 });
      }
    }
    add(END - .6, 'whoosh', { dur: .6, v: .035, f0: 5000, f1: 500 });
    add(END, 'pad', { notes: CH[1].pad, dur: 4, v: .055, cut: 1200 }); add(END, 'bass', { n: 34, dur: 4, long: 1, v: .088 });
    add(END + 4, 'pad', { notes: CH[3].pad, dur: 3, v: .055, cut: 1300 }); add(END + 4, 'bass', { n: 36, dur: 3, long: 1, v: .088 });
    const F = END + 7;                                // the last chord turns to D major as the tagline lands
    add(F - .9, 'riser', { dur: .9, v: .04 }); add(F, 'thud', { v: .12 });
    add(F, 'pad', { notes: [50, 54, 57, 62, 64], dur: total - F + .6, att: .25, rel: 2.6, v: .075, cut: 2000 }); add(F, 'bass', { n: 38, dur: total - F + .4, long: 1, v: .11 });
    [74, 78, 81, 86].forEach((n, i) => add(F + .05 + i * .14, 'bell', { n, v: .05, dec: 2.6, bus: 'mus' }));
    return ev;
  }

  function build(scenes, total) {
    const st = {}; for (const sc of scenes) st[sc.id] = sc.start;
    events = compose(st, total);
    for (const sc of scenes) for (const c of sc.cues || []) events.push({ t: sc.start + c.t, k: c.k, p: c.p });
    events.sort((a, b) => a.t - b.t);
  }
  const running = () => !!(on && ctx && ctx.state === 'running' && anchor);
  const clock = () => anchor.film + (ctx.currentTime - anchor.audio);
  function flush() {
    if (!ctx || !G) return; const now = ctx.currentTime;
    G.tr.gain.cancelScheduledValues(now); G.tr.gain.setTargetAtTime(0, now, .015);
    for (const n of G.live) { try { n.stop(now + .07); } catch (e) {} }
    G.live = new Set();
  }
  function resync(t) {                                // line the score up with film time t, from now
    if (!on || !ctx || ctx.state !== 'running') { anchor = null; return; }
    flush(); const now = ctx.currentTime; minWhen = now + .1; anchor = { film: t, audio: minWhen };
    G.tr.gain.setTargetAtTime(1, now + .085, .02);
    let i = 0; while (i < events.length && events[i].t < t) i++; ptr = i;
    for (let j = i - 1; j >= 0 && events[j].t > t - 14; j--) {   // notes still sounding at t pick up where they would be
      const e = events[j], left = e.t + (e.p.dur || 0) - t;
      if (SUS[e.k] && left > .25) V[e.k](G, minWhen, Object.assign({}, e.p, { dur: left, att: .15 }));
    }
  }
  function pump() {
    if (!running()) return; const h = clock() + LOOK;
    while (ptr < events.length && events[ptr].t < h) { const e = events[ptr++]; try { V[e.k](G, Math.max(minWhen, anchor.audio + (e.t - anchor.film)), e.p); } catch (x) {} }
  }
  function start(t) {
    if (!on) return;
    try {
      if (!ctx) {
        const AC = window.AudioContext || window.webkitAudioContext; if (!AC) { on = false; return; }
        ctx = new AC(); G = graph(ctx); ctx.onstatechange = () => { const w = ctx.state === 'running' && AUD.wants ? AUD.wants() : null; if (w != null) resync(w); };
      }
      if (ctx.state !== 'running' && ctx.resume) { const p = ctx.resume(); if (p && p.catch) p.catch(() => {}); }
      resync(t);
    } catch (e) { on = false; }
  }
  function stop(tail) { anchor = null; if (!tail) flush(); }
  function setOn(v) { on = v; if (!v) stop(); return on; }
  /* levels, for checking the mix without ears: renders a stretch of the score off line */
  async function probe(t0, t1, which) {
    const sr = 44100, c = new OfflineAudioContext(2, Math.ceil((t1 - t0 + 2.5) * sr), sr), g = graph(c);
    if (which === 'music') g.fx.gain.value = 0; if (which === 'fx') g.mus.gain.value = 0;
    let n = 0; for (const e of events) if (e.t >= t0 && e.t < t1) { V[e.k](g, e.t - t0 + .02, e.p); n++; }
    const buf = await c.startRendering(), L = buf.getChannelData(0), R = buf.getChannelData(1), out = [];
    let peak = 0, bad = 0;
    for (let w = 0; w * sr < L.length; w++) {
      let s = 0, pk = 0, m = Math.min(L.length, (w + 1) * sr);
      for (let i = w * sr; i < m; i++) { const a = L[i], b = R[i]; if (a !== a || b !== b) bad++; s += a * a + b * b; const x = Math.max(Math.abs(a), Math.abs(b)); if (x > pk) pk = x; }
      out.push(Math.round(10 * Math.log10(s / (2 * (m - w * sr)) + 1e-12))); if (pk > peak) peak = pk;
    }
    return { events: n, peak: +peak.toFixed(3), bad, rmsDbPerSecond: out.join(' ') };
  }
  return { build, start, stop, resync, pump, running, clock, setOn, probe, isOn: () => on, state: () => (ctx ? ctx.state : 'none'), count: () => events.length, dbg: () => ({ ptr, live: G ? G.live.size : 0, state: ctx ? ctx.state : 'none', anchored: !!anchor }), wants: null };
})();
