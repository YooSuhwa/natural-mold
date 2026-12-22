import * as THREE from 'three';
const BODY = (() => {
  const raw = [];
  for (let i = 0; i <= 8; i++) raw.push([0.44 * i / 8, 0]);
  for (let i = 1; i <= 8; i++) { const a = -Math.PI / 2 + (i / 8) * (Math.PI / 2); raw.push([0.44 + 0.08 * Math.cos(a), 0.08 + 0.08 * Math.sin(a)]); }
  for (let i = 1; i <= 20; i++) { const t = i / 20, y = 0.08 + 0.44 * t; raw.push([0.47 + 0.05 * (1 - t) ** 2, y]); }
  for (let i = 1; i <= 30; i++) { const a = (i / 30) * (Math.PI / 2); raw.push([Math.max(0.0001, 0.47 * Math.cos(a)), 0.52 + 0.48 * Math.sin(a)]); }
  const cum = [0];
  for (let i = 1; i < raw.length; i++) cum.push(cum[i - 1] + Math.hypot(raw[i][0] - raw[i - 1][0], raw[i][1] - raw[i - 1][1]));
  const L = cum[cum.length - 1], N = 72, pts = [], ys = [], ss = [], rs = [];
  for (let k = 0; k <= N; k++) {
    const s = (k / N) * L;
    let i = 1; while (i < cum.length - 1 && cum[i] < s) i++;
    const f = (s - cum[i - 1]) / (cum[i] - cum[i - 1] || 1);
    const x = raw[i - 1][0] + (raw[i][0] - raw[i - 1][0]) * f;
    const y = raw[i - 1][1] + (raw[i][1] - raw[i - 1][1]) * f;
    pts.push(new THREE.Vector2(x, y)); ys.push(y); ss.push(s); rs.push(x);
  }
  return { pts, ys, ss, rs, L };
})();
function interpAtY(arr, y) {
  const { ys } = BODY;
  for (let i = 1; i < ys.length; i++) {
    if (ys[i] >= y && ys[i] > ys[i - 1]) {
      const f = (y - ys[i - 1]) / (ys[i] - ys[i - 1]);
      return arr[i - 1] + (arr[i] - arr[i - 1]) * f;
    }
  }
  return arr[arr.length - 1];
}
export const radiusAt = (y) => interpAtY(BODY.rs, y);
export const mouthHeight = 0.485;
export const eyeHeight = 0.6;
export const faceDrop = 0.044;
export const cheekWidth = 1.08;
export function bodyGeometry() { return new THREE.LatheGeometry(BODY.pts, 56, -Math.PI, Math.PI * 2); }

const TEX_W = 1024, TEX_H = 512;
function surf(X, Y) {
  const r = radiusAt(Y), s = interpAtY(BODY.ss, Y);
  const cx = (0.5 + X / r / (Math.PI * 2)) * TEX_W;
  const cy = (1 - s / BODY.L) * TEX_H;
  const sx = TEX_W / (Math.PI * 2 * r);
  const sy = (TEX_H / BODY.L) * ((interpAtY(BODY.ss, Y + 0.005) - interpAtY(BODY.ss, Y - 0.005)) / 0.01);
  return { cx, cy, sx, sy };
}

function hexMix(a, b, t) {
  const ca = new THREE.Color(a), cb = new THREE.Color(b);
  return '#' + ca.lerp(cb, t).getHexString();
}
const BODY_WASH = ['#fff7e9', .14];
const ARM_WASH = .1;
export function armTint(base) {
  return new THREE.Color(hexMix(base, BODY_WASH[0], ARM_WASH));
}
const INK = '#2a1a12';
function drawFace(ctx, expr, { blink, t = 0, gazeX = 0, gazeY = 0, young }) {
  const at = (X, Y, fn) => {
    const p = surf(X, Y);
    ctx.save(); ctx.translate(p.cx, p.cy); ctx.scale(p.sx, -p.sy); fn(); ctx.restore();
  };
  ctx.lineCap = 'round'; ctx.lineJoin = 'round';
  const stroke = (w = 0.022) => { ctx.lineWidth = w; ctx.strokeStyle = INK; ctx.stroke(); };
  const dot = (r = 0.064) => {
    ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); ctx.fillStyle = INK; ctx.fill();
    ctx.beginPath(); ctx.arc(-0.016, 0.018, r * 0.34, 0, Math.PI * 2); ctx.fillStyle = '#fff'; ctx.fill();
  };
  const closed = () => { ctx.beginPath(); ctx.moveTo(-0.048, 0.008); ctx.quadraticCurveTo(0, -0.03, 0.048, 0.008); stroke(0.02); };
  const caret = () => { ctx.beginPath(); ctx.moveTo(-0.05, -0.012); ctx.quadraticCurveTo(0, 0.06, 0.05, -0.012); stroke(0.024); };
  const line = () => { ctx.beginPath(); ctx.moveTo(-0.05, 0); ctx.lineTo(0.05, 0); stroke(0.024); };
  const chevron = () => { ctx.beginPath(); ctx.moveTo(-0.048, 0.02); ctx.quadraticCurveTo(0, -0.035, 0.048, 0.02); stroke(0.022); };
  const cross = () => { ctx.beginPath(); ctx.moveTo(-0.04, -0.04); ctx.lineTo(0.04, 0.04); ctx.moveTo(-0.04, 0.04); ctx.lineTo(0.04, -0.04); stroke(0.024); };
  const ring = (r = 0.048) => { ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); stroke(0.02); ctx.beginPath(); ctx.arc(0, 0, r * 0.35, 0, Math.PI * 2); ctx.fillStyle = INK; ctx.fill(); };
  const spiral = (ph) => { ctx.beginPath(); for (let a = 0; a < Math.PI * 5; a += 0.2) { const r = 0.006 * a; ctx.lineTo(Math.cos(a + ph) * r, Math.sin(a + ph) * r); } stroke(0.014); };
  const smile = (r = 0.06) => { ctx.beginPath(); ctx.arc(0, 0.035, r, Math.PI + 0.55, Math.PI * 2 - 0.55); stroke(0.022); };
  const openSmile = (r = 0.07) => {
    ctx.beginPath(); ctx.moveTo(-r, 0); ctx.arc(0, 0, r, Math.PI, Math.PI * 2); ctx.closePath();
    ctx.fillStyle = INK; ctx.fill();
    ctx.beginPath(); ctx.arc(0, -r * 0.62, r * 0.42, Math.PI * 1.05, Math.PI * 1.95, true); ctx.fillStyle = '#ff7c86'; ctx.fill();
  };
  const frown = () => { ctx.beginPath(); ctx.arc(0, -0.05, 0.05, 0.5, Math.PI - 0.5); stroke(0.022); };
  const wavy = () => { ctx.beginPath(); ctx.moveTo(-0.06, 0); for (let i = 1; i <= 6; i++) ctx.quadraticCurveTo(-0.06 + (i - 0.5) * 0.02, i % 2 ? 0.02 : -0.02, -0.06 + i * 0.02, 0); stroke(0.018); };
  const flat = (w = 0.035) => { ctx.beginPath(); ctx.moveTo(-w, 0); ctx.lineTo(w, 0); stroke(0.02); };
  const oMouth = (r = 0.028) => { ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); stroke(0.02); };

  const drop = young ? faceDrop : 0;
  const EY = eyeHeight - drop, EX = 0.17, MY = mouthHeight - drop;
  const blushA = expr === 'happy' || expr === 'wink' ? .40 : .26;
  for (const s of [-1, 1]) at(s * 0.3, 0.52 - drop, () => {
    if (young) ctx.scale(1.15, 1.24);
    ctx.scale(1,.56);
    const pink=ctx.createRadialGradient(0,0,.003,0,0,.082);
    pink.addColorStop(0,`rgba(244,145,140,${blushA})`); pink.addColorStop(1,'rgba(244,145,140,0)');
    ctx.fillStyle=pink;ctx.fillRect(-.084,-.084,.168,.168);
  });
  const eye = (x, y, fn) => at(x, y, () => {
    if (young) ctx.scale(1.16 / cheekWidth, 1.16);
    fn();
  });
  const eyes = (fn) => { for (const side of [-1,1]) eye(side*EX+gazeX*.035, EY+gazeY*.026, () => fn(side)); };
  const mouth = (fn) => at(0, MY, fn);
  const dotsOrBlink = () => eyes(() => (blink ? closed() : dot()));

  switch (expr) {
    case 'focus':
      eyes(() => { if (blink) closed(); else { ctx.scale(1,.77); dot(.053); } });
      mouth(() => { ctx.beginPath(); ctx.moveTo(-.030,.004); ctx.quadraticCurveTo(.003,-.010,.034,.004); stroke(.018); }); break;
    case 'think':
      eyes(() => { ctx.translate(0.018, 0.022); blink ? closed() : dot(0.058); });
      mouth(() => { ctx.translate(0.03, 0); ctx.rotate(0.25); flat(0.025); });
      break;
    case 'happy': eyes(caret); mouth(() => openSmile()); break;
    case 'surprised': eyes(() => ring()); mouth(() => oMouth()); break;
    case 'nervous':
      eyes(() => (blink ? closed() : dot(0.052))); mouth(wavy);
      at(0.3, 0.74, () => {
        ctx.beginPath(); ctx.moveTo(0, 0.07); ctx.quadraticCurveTo(0.045, 0, 0, -0.03); ctx.quadraticCurveTo(-0.045, 0, 0, 0.07);
        ctx.fillStyle = '#8fd8ff'; ctx.fill(); ctx.lineWidth = 0.01; ctx.strokeStyle = '#3b8fd0'; ctx.stroke();
      });
      break;
    case 'sad': eyes(chevron); mouth(frown); break;
    case 'error': eyes(cross); mouth(wavy); break;
    case 'sleep': eyes(closed); mouth(() => oMouth(0.018)); break;
    case 'loading': eyes((s) => spiral(t * 6 * s)); mouth(() => flat(0.025)); break;
    case 'wink': eye(-EX, EY, caret); eye(EX, EY, () => dot()); mouth(() => openSmile(0.06)); break;
    default: dotsOrBlink(); mouth(() => smile());
  }
}


export function paintFace(canvas, base, blink = false, expression = 'neutral', elapsed = 0, gazeX = 0, gazeY = 0, young = false) {
  if (canvas.width !== TEX_W) canvas.width = TEX_W;
  if (canvas.height !== TEX_H) canvas.height = TEX_H;
  const ctx = canvas.getContext('2d');
    const g = ctx.createLinearGradient(0, 0, 0, TEX_H);
    g.addColorStop(0,hexMix(base,'#fff6e9',.28));
    g.addColorStop(.46,hexMix(base,...BODY_WASH));
    g.addColorStop(.81,base);
    g.addColorStop(.93,hexMix(base,'#f4f2d6',.12));
    g.addColorStop(1,hexMix(base,'#669080',.16));
    ctx.fillStyle = g; ctx.fillRect(0, 0, TEX_W, TEX_H);
    ctx.fillStyle = 'rgba(255,255,255,0.22)';
    for (const [u, v, r] of [[0.15, 0.62, 9], [0.82, 0.55, 12], [0.7, 0.8, 7], [0.3, 0.85, 10], [0.95, 0.7, 6], [0.05, 0.75, 8]]) {
      ctx.beginPath(); ctx.arc(u * TEX_W, v * TEX_H, r, 0, Math.PI * 2); ctx.fill();
    }
    drawFace(ctx, expression, {blink, t: elapsed, gazeX, gazeY, young});
}
