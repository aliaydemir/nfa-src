/* ---------- the film and its player ---------- */
const film = { scenes: [], t: 0, total: 0, cur: -1, playing: false, started: false, step: false, rm: false, dwell: 0, waiting: false };
const QS = new URLSearchParams(location.search);
const RMQ = window.matchMedia ? matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
const OSRM = RMQ.matches || QS.get('rm') === '1';
film.rm = OSRM;

for (const mk of SCENES) { const sc = mk(); sc.start = film.total; film.total += sc.dur; sc.finalize(); film.scenes.push(sc); }
let CHAPS = 0; for (const sc of film.scenes) if (sc.chap) sc.no = ++CHAPS;
const LAST = film.scenes.length - 1;
AUD.build(film.scenes, film.total);
AUD.wants = () => (film.playing && !film.rm ? film.t : null);

const body = document.body, stage = $('#stage'), hud = $('#hud'), chapEl = $('#chap'), scrub = $('#scrub'), tip = $('#tip'),
  timeEl = $('#time'), poster = $('#poster'), bar = $('#bar'), iPlay = $('#i-play');
body.classList.toggle('rm', OSRM);
const fmt = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
const two = n => String(n).padStart(2, '0');
const fills = film.scenes.map(sc => {
  const s = document.createElement('div'); s.className = 'seg'; s.style.flex = sc.dur + ' 0 0';
  const i = document.createElement('i'); s.appendChild(i); scrub.insertBefore(s, tip); return i;
});
scrub.setAttribute('aria-valuemax', Math.round(film.total));

$('#go-l').textContent = 'Play the film · ' + fmt(film.total);

let dirty = true;
function fit() {
  const k = Math.min(innerWidth / 1920, innerHeight / 1080);
  stage.style.transform = `translate(${(-960 * k).toFixed(2)}px,${(-540 * k).toFixed(2)}px) scale(${k.toFixed(5)})`;
}
function sceneAt(t) { for (let i = 0; i < LAST; i++) if (t < film.scenes[i].start + film.scenes[i].dur) return i; return LAST; }
function chapter() {
  const sc = film.scenes[film.cur]; hud.classList.toggle('on', !!sc.chap);
  if (sc.chap) chapEl.innerHTML = `<b>${two(sc.no)} / ${two(CHAPS)} ·</b> ${sc.chap}`;
}
let uiT = '', uiP = null;
function ui() {
  const ft = film.started ? film.t : 0;
  const s = fmt(ft) + ' / ' + fmt(film.total); if (s !== uiT) { uiT = s; timeEl.textContent = s; scrub.setAttribute('aria-valuenow', Math.round(ft)); scrub.setAttribute('aria-valuetext', fmt(ft) + ' · ' + film.scenes[film.started ? film.cur : 0].name); }
  film.scenes.forEach((sc, i) => { const w = (clamp((ft - sc.start) / sc.dur) * 100).toFixed(1) + '%'; if (fills[i]._w !== w) { fills[i]._w = w; fills[i].style.width = w; } });
  if (uiP !== film.playing) {
    uiP = film.playing; iPlay.setAttribute('d', film.playing ? 'M6.5 5h4v14h-4zM13.5 5h4v14h-4z' : 'M7 4.5v15l13-7.5z');
    const b = $('#b-play'); b.title = film.playing ? 'Pause (Space)' : 'Play (Space)'; b.setAttribute('aria-label', film.playing ? 'Pause' : 'Play');
  }
}
function render() {
  const i = sceneAt(film.t), sc = film.scenes[i];
  if (i !== film.cur) { if (film.cur >= 0) film.scenes[film.cur].el.classList.remove('on'); sc.el.classList.add('on'); film.cur = i; chapter(); }
  sc.render(clamp(film.t - sc.start, 0, sc.dur)); ui();
}

let idleT = 0;
function wake() {
  body.classList.remove('idle'); clearTimeout(idleT);
  if (film.playing) idleT = setTimeout(() => { if (film.playing && !bar.matches(':hover')) body.classList.add('idle'); }, 2600);
}
function begin() { if (!film.started) { film.started = true; poster.classList.add('off'); } }
function seek(t) {
  begin(); film.waiting = false; film.dwell = 0; t = clamp(t, 0, film.total);
  if (film.rm) { const sc = film.scenes[sceneAt(Math.min(t, film.total - .001))]; t = sc.start + sc.hold; }
  film.t = t; dirty = true;
  if (film.playing && !film.rm) AUD.resync(t);
}
function play() {
  if (!film.started) { begin(); film.t = film.rm ? film.scenes[0].start + film.scenes[0].hold : 0; }
  else if (film.t >= film.total - .01 || (film.rm && film.cur === LAST)) seek(0);
  film.playing = true; film.waiting = false; film.dwell = 0; dirty = true; wake();
  if (!film.rm) AUD.start(film.t);   // sound starts on the viewer's click or key press
}
function pause() { film.playing = false; dirty = true; wake(); AUD.stop(); }
function step(dir) {
  const c = film.started ? sceneAt(Math.min(film.t, film.total - .001)) : 1;
  let i = c + dir;
  if (dir < 0 && film.playing && !film.rm && film.t - film.scenes[c].start > 1.5) i = c;
  const sc = film.scenes[clamp(i, 0, LAST)];
  if (film.playing || (film.step && dir > 0 && film.started)) { seek(sc.start + .001); play(); } else seek(sc.start + sc.hold);
}
function toggle() { if (film.playing) pause(); else if (film.waiting) step(1); else play(); }
function restart() { begin(); film.t = 0; if (film.rm) seek(0); play(); }
function setStep(on) { film.step = on; $('#b-step').setAttribute('aria-pressed', on ? 'true' : 'false'); if (!on) film.waiting = false; }
function setMotion(on) {
  film.rm = !on; $('#b-motion').setAttribute('aria-pressed', on ? 'true' : 'false');
  $('#b-motion-l').textContent = on ? 'Motion: on' : 'Motion: off';
  if (film.rm) AUD.stop(); else if (film.playing) AUD.start(film.t);
  if (film.started) seek(film.t);
}
function setSound(v) {
  AUD.setOn(v); const b = $('#b-sound'); b.setAttribute('aria-pressed', v ? 'true' : 'false'); b.title = v ? 'Sound on (M)' : 'Sound off (M)';
  $('#i-snd').setAttribute('d', v ? 'M15.5 8.6a5 5 0 0 1 0 6.8M18 6a8.6 8.6 0 0 1 0 12' : 'M16 9.5l5 5M21 9.5l-5 5');
  if (v && film.playing && !film.rm) AUD.start(film.t);
}
function full() {
  try {
    if (document.fullscreenElement) { const p = document.exitFullscreen && document.exitFullscreen(); if (p && p.catch) p.catch(() => {}); }
    else { const p = document.documentElement.requestFullscreen && document.documentElement.requestFullscreen(); if (p && p.catch) p.catch(() => {}); }
  } catch (e) {}
}

let lastNow = 0;
function tick(now) {
  const dt = Math.min(.1, Math.max(0, (now - lastNow) / 1000)); lastNow = now;
  if (film.playing) {
    if (film.rm) {
      film.dwell += dt;
      if (film.dwell >= Math.max(4, film.scenes[film.cur].dur * .55)) {
        if (film.cur < LAST) { const n = film.scenes[film.cur + 1]; film.dwell = 0; film.t = n.start + n.hold; } else pause();
      }
    } else {
      const sc = film.scenes[Math.max(0, film.cur)], stop = sc.start + sc.dur - sc.fout - .05, prev = film.t;
      film.t += dt;
      if (AUD.running()) { const e = AUD.clock() - film.t; if (Math.abs(e) > .25) AUD.resync(film.t); else film.t += e * .12; }   // the picture follows the audio clock
      if (film.step && film.cur < LAST && prev < stop && film.t >= stop) { film.t = stop; film.playing = false; film.waiting = true; wake(); AUD.stop(); }
      else if (film.t >= film.total) { film.t = film.total; film.playing = false; wake(); AUD.stop(true); }   // the last chord rings out
      else AUD.pump();
    }
    dirty = true;
  }
  if (dirty) { dirty = false; render(); }
  requestAnimationFrame(tick);
}

/* input */
$('#b-play').addEventListener('click', toggle);
$('#b-prev').addEventListener('click', () => step(-1));
$('#b-next').addEventListener('click', () => step(1));
$('#b-restart').addEventListener('click', restart);
$('#b-step').addEventListener('click', () => setStep(!film.step));
$('#b-motion').addEventListener('click', () => setMotion(film.rm));
$('#b-full').addEventListener('click', full);
$('#b-sound').addEventListener('click', () => setSound(!AUD.isOn()));
document.addEventListener('visibilitychange', () => { if (document.hidden && film.playing) pause(); });
$('#viewport').addEventListener('click', toggle);
poster.addEventListener('click', play);
addEventListener('resize', fit);
addEventListener('pointermove', wake, { passive: true });
addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key;
  if ((k === ' ' || k === 'Enter') && e.target && e.target.closest && e.target.closest('button')) return;
  if (k === ' ' || k === 'k' || k === 'K') toggle();
  else if (k === 'ArrowRight' || k === 'PageDown') { if (e.shiftKey) seek(film.t + 5); else step(1); }
  else if (k === 'ArrowLeft' || k === 'PageUp') { if (e.shiftKey) seek(film.t - 5); else step(-1); }
  else if (k === 'r' || k === 'R' || k === 'Home') restart();
  else if (k === 'End') { pause(); seek(film.scenes[LAST].start + film.scenes[LAST].hold); }
  else if (k === 'f' || k === 'F') full();
  else if (k === 'p' || k === 'P') setStep(!film.step);
  else if (k === 'm' || k === 'M') setSound(!AUD.isOn());
  else return;
  e.preventDefault(); wake();
});
let drag = false;
const posT = e => { const r = scrub.getBoundingClientRect(); return clamp((e.clientX - r.left) / r.width) * film.total; };
scrub.addEventListener('pointerdown', e => { drag = true; try { scrub.setPointerCapture(e.pointerId); } catch (x) {} seek(posT(e)); e.preventDefault(); });
scrub.addEventListener('pointermove', e => {
  const t = posT(e), r = scrub.getBoundingClientRect(), sc = film.scenes[sceneAt(Math.min(t, film.total - .001))];
  tip.textContent = fmt(t) + ' · ' + sc.name;
  tip.style.left = clamp(e.clientX - r.left, 60, r.width - 60) + 'px';
  if (drag) seek(t);
});
const endDrag = () => { drag = false; };
scrub.addEventListener('pointerup', endDrag); scrub.addEventListener('pointercancel', endDrag);
scrub.addEventListener('click', e => e.stopPropagation());

/* start: a poster on the title frame */
function boot(d) {
  setMotion(!film.rm); fit();
  film.t = film.scenes[1].start + 3.5;   // poster: the mark and the name, before the tagline
  if (d && d.started && typeof d.t === 'number') seek(d.t);
  if (QS.get('t') != null) seek(parseFloat(QS.get('t')) || 0);
  if (QS.get('play') === '1') play();
  dirty = true; requestAnimationFrame(tick);
}
const HOT = window.claude && window.claude.hot;
try { if (HOT && HOT.snapshot) HOT.snapshot(() => ({ t: film.t, started: film.started })); } catch (e) {}
window.__film = { film, seek, play, pause, step, toggle, restart, setStep, setMotion, setSound, render };
if (HOT && HOT.ready) HOT.ready(boot); else boot((HOT && HOT.data) || {});
</script>
</body>
</html>
