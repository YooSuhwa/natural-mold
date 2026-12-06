import type { Weather } from "./window-rain";
import type { Daypart } from "./daypart";
import type { OfficeSkin } from "./office-skin";

const palettes = {
  morning: {
    zenith: "#95c8d0",
    horizon: "#ffdb9e",
    haze: "#ffe6bb",
    cloud: "#fff1cf",
    ridge: "#aac0ac",
    hill: "#809e87",
    meadow: "#99aa72",
    leaves: "#66855b",
    shade: "#436a52",
    tips: "#a5b975",
    roof: "#b57859",
    roofShade: "#956b59",
    plaster: "#ead5af",
    glass: "#8faba4",
    sun: "#fff5cf",
    glow: "rgba(255,224,150,0.64)",
    x: 202,
    y: 102,
  },
  noon: {
    zenith: "#78b7d9",
    horizon: "#ddeddf",
    haze: "#d9ead5",
    cloud: "#fff9e9",
    ridge: "#a8c7bc",
    hill: "#86ab9b",
    meadow: "#99b779",
    leaves: "#719b62",
    shade: "#497b61",
    tips: "#b0c980",
    roof: "#b8775a",
    roofShade: "#936856",
    plaster: "#eddcc1",
    glass: "#809fa0",
    sun: "#fff9df",
    glow: "rgba(255,249,216,0.48)",
    x: 736,
    y: 24,
  },
  evening: {
    zenith: "#958eb7",
    horizon: "#ffc685",
    haze: "#e8b699",
    cloud: "#f7c5ad",
    ridge: "#ac9ba7",
    hill: "#8f898b",
    meadow: "#9a9166",
    leaves: "#797e58",
    shade: "#525e53",
    tips: "#baa66f",
    roof: "#a87465",
    roofShade: "#836462",
    plaster: "#d9b592",
    glass: "#edc88f",
    sun: "#ffdd98",
    glow: "rgba(255,179,97,0.7)",
    x: 1357,
    y: 120,
  },
  night: {
    zenith: "#2b3b64",
    horizon: "#8292a6",
    haze: "#778798",
    cloud: "#77859b",
    ridge: "#65768c",
    hill: "#50677a",
    meadow: "#4e6568",
    leaves: "#405b5d",
    shade: "#304951",
    tips: "#627d72",
    roof: "#625b6b",
    roofShade: "#514f61",
    plaster: "#8f8890",
    glass: "#f7d293",
    sun: "#f1e5c5",
    glow: "rgba(220,231,255,0.16)",
    x: 1262,
    y: 49,
  },
} satisfies Record<Daypart, object>;

// The same ridgelines, village and orchard persist as the sun crosses the windows.
export function paintWindowPanorama(
  c: CanvasRenderingContext2D,
  period: Daypart,
  weather: Weather,
  skin: OfficeSkin,
): void {
  const base = palettes[period];
  const dark = period === "night" || period === "evening";
  const winter = skin === "christmas";
  const autumn = skin === "halloween";
  const p = winter ? {
    ...base,
    zenith: dark ? "#667895" : "#80b9d4",
    horizon: dark ? "#d7b9b9" : "#e1edf4",
    ridge: dark ? "#8793ae" : "#b2cbd4",
    hill: dark ? "#9faabc" : "#cadbe2",
    meadow: dark ? "#b5bfce" : "#ebf0ed",
    haze: dark ? "#e6d0bd" : "#f7faf7",
    roof: dark ? "#c8b9bb" : "#f4eee6",
    roofShade: dark ? "#8e899f" : "#b0bac6",
    shade: dark ? "#40546b" : "#647f8c",
  } : autumn ? {
    ...base,
    zenith: dark ? "#59436e" : "#877ba0",
    horizon: dark ? "#e3a277" : "#f4cf9c",
    ridge: dark ? "#81728e" : "#b497a1",
    meadow: dark ? "#966452" : "#c99c68",
    hill: dark ? "#875d69" : "#b98d69",
    leaves: dark ? "#a9653d" : "#ca8039",
    shade: dark ? "#604955" : "#8e634d",
    tips: dark ? "#dc9a63" : "#f0b65d",
  } : base;
  const wet = weather === "rain" && !winter;
  const width = 1536;
  const height = 256;
  c.save();
  c.scale(c.canvas.width / width, c.canvas.height / height);

  const sky = c.createLinearGradient(0, 0, 0, 187);
  sky.addColorStop(0, p.zenith);
  sky.addColorStop(1, p.horizon);
  c.fillStyle = sky;
  c.fillRect(0, 0, width, height);

  function oval(x: number, y: number, rx: number, ry: number, fill: string) {
    c.fillStyle = fill;
    c.beginPath();
    c.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
    c.fill();
  }
  if (!wet) {
    const halo = c.createRadialGradient(p.x, p.y, 5, p.x, p.y, 124);
    halo.addColorStop(0, p.glow);
    halo.addColorStop(1, "rgba(255,243,210,0)");
    c.fillStyle = halo;
    c.fillRect(p.x - 124, p.y - 124, 248, 248);
    oval(
      p.x,
      p.y,
      period === "night" ? 10 : 14,
      period === "night" ? 10 : 14,
      p.sun,
    );
    if (period === "night") {
      for (let i = 0; i < 51; i++) {
        const x = (i * 337 + 21) % width;
        const y = (i * i * 13 + i * 7 + 11) % 113;
        oval(x, y, i % 4 === 0 ? 1.2 : 0.7, 0.85, "#e8e0c8");
      }
    }
  } else {
    // A low bank of rain clouds hides the celestial disc, retaining the warm dusk horizon.
    const deck = c.createLinearGradient(0, 0, 0, 189);
    deck.addColorStop(0, period === "night" ? "#303b50" : "#6c8394");
    deck.addColorStop(0.61, period === "night" ? "#4b596c" : "#95a7b0");
    deck.addColorStop(1, period === "evening" ? "#e1b8a0" : p.haze);
    c.fillStyle = deck;
    c.fillRect(0, 0, width, 192);
  }
  c.globalAlpha = wet ? 0.26 : period === "night" ? 0.28 : 0.7;
  for (const [x, y, size] of [
    [-10, 51, 0.9],
    [280, 78, 0.73],
    [534, 36, 1.04],
    [888, 65, 0.8],
    [1084, 92, 0.54],
    [1438, 36, 0.85],
  ]) {
    c.save();
    c.translate(x, y);
    c.scale(size * (wet ? 2.4 : 1), size);
    c.fillStyle = wet ? "#485566" : p.cloud;
    c.beginPath();
    c.moveTo(-66, 6);
    c.bezierCurveTo(-62, 1, -49, 1, -43, 1);
    c.bezierCurveTo(-42, -6, -29, -9, -19, -5);
    c.bezierCurveTo(-12, -24, 21, -23, 28, -8);
    c.bezierCurveTo(43, -10, 48, -3, 51, 0);
    c.quadraticCurveTo(68, 0, 77, 6);
    c.bezierCurveTo(40, 10, -19, 11, -66, 6);
    c.fill();
    c.restore();
  }
  c.globalAlpha = 1;
  if (autumn && !wet) {
    c.fillStyle = dark ? "#593b57" : "#7d585a";
    for (const [x, y, size] of [[280, 72, 1], [325, 88, 0.64], [481, 45, 0.92], [1001, 64, 0.81], [1153, 108, 0.74]]) {
      c.save();
      c.translate(x, y);
      c.scale(size, size);
      c.beginPath();
      c.moveTo(-17, 2);
      c.quadraticCurveTo(-11, -12, -3, -2);
      c.lineTo(0, -6);
      c.lineTo(3, -2);
      c.quadraticCurveTo(11, -12, 17, 2);
      c.quadraticCurveTo(8, -1, 0, 7);
      c.quadraticCurveTo(-8, -1, -17, 2);
      c.fill();
      c.restore();
    }
  }
  function hill(fill: string, level: number, wave: number, phase: number) {
    c.fillStyle = fill;
    c.beginPath();
    c.moveTo(0, height);
    for (let x = 0; x <= width; x += 4) {
      const y =
        level +
        Math.sin(x / 146 + phase) * wave +
        Math.cos(x / 62 - phase) * wave * 0.42;
      c.lineTo(x, y);
    }
    c.lineTo(width, height);
    c.fill();
  }
  hill(p.ridge, 157, 22, 1.5);
  hill(p.hill, 177, 16, 0);
  hill(p.meadow, 203, 9, 3);
  c.globalAlpha = 0.42;
  c.strokeStyle = p.haze;
  c.lineWidth = 2.2;
  c.beginPath();
  c.moveTo(0, 215);
  c.bezierCurveTo(340, 229, 467, 193, 724, 204);
  c.bezierCurveTo(913, 213, 1307, 223, width, 195);
  c.stroke();
  c.globalAlpha = 1;

  for (const [x, y, w] of [
    [118, 195, 30],
    [224, 199, 43],
    [264, 194, 26],
    [492, 211, 45],
    [634, 195, 32],
    [695, 198, 46],
    [982, 201, 43],
    [1030, 203, 32],
    [1290, 191, 38],
    [1424, 205, 49],
  ]) {
    const h = w * 0.39;
    c.fillStyle = p.plaster;
    c.fillRect(x, y, w, h);
    c.fillStyle = p.roofShade;
    c.fillRect(x + w * 0.62, y - h, 3, h);
    c.beginPath();
    c.moveTo(x - 3, y);
    c.lineTo(x + w * 0.18, y - h * 0.76);
    c.lineTo(x + w * 0.81, y - h * 0.76);
    c.lineTo(x + w + 3, y);
    c.fill();
    c.fillStyle = p.roof;
    c.beginPath();
    c.moveTo(x - 3, y);
    c.lineTo(x + w * 0.18, y - h * 0.76);
    c.lineTo(x + w * 0.33, y);
    c.fill();
    c.fillStyle = p.glass;
    c.fillRect(x + w * 0.18, y + 3, 3, 4);
    c.fillRect(x + w * 0.64, y + 3, 3, 4);
  }

  const lightSide = period === "evening" || period === "night" ? 1 : -1;
  function tree(x: number, base: number, size: number) {
    c.save();
    c.translate(x, base);
    c.scale(size, size);
    c.strokeStyle = p.shade;
    c.lineWidth = 3.2;
    c.lineCap = "round";
    c.beginPath();
    c.moveTo(-1, 6);
    c.quadraticCurveTo(1, -19, -2, -43);
    c.moveTo(0, -15);
    c.lineTo(11, -37);
    c.stroke();
    if (winter) {
      c.lineWidth = 2.8;
      for (const side of [-1, 1]) {
        c.strokeStyle = p.shade;
        c.beginPath();
        c.moveTo(0, -21);
        c.quadraticCurveTo(side * 13, -31, side * 23, -51);
        c.moveTo(side * 10, -33);
        c.lineTo(side * 7, -50);
        c.moveTo(side * 16, -39);
        c.lineTo(side * 27, -46);
        c.stroke();
        c.strokeStyle = p.meadow;
        c.lineWidth = 2.05;
        c.beginPath();
        c.moveTo(side * 3, -26);
        c.quadraticCurveTo(side * 14, -34, side * 22, -51);
        c.stroke();
      }
      c.restore();
      return;
    }
    const crown = [
      [-12, -39, 15],
      [10, -37, 18],
      [12, -48, 11],
      [1, -55, 17],
      [-12, -50, 13],
      [-18, -43, 8],
    ];
    const foliage = c.createLinearGradient(0, -72, 0, -20);
    foliage.addColorStop(0, p.tips);
    foliage.addColorStop(0.42, p.leaves);
    foliage.addColorStop(1, p.shade);
    c.fillStyle = foliage;
    c.beginPath();
    for (const [dx, dy, r] of crown) {
      c.moveTo(dx + r, dy);
      c.ellipse(dx, dy, r, r * 0.88, 0, 0, Math.PI * 2);
    }
    c.fill();
    c.globalAlpha = 0.68;
    for (let i = 0; i < 21; i++) {
      const angle = i * 2.4 + x * 0.02;
      const dx = 1 + Math.cos(angle) * (i % 6) * 3.8;
      const dy = -53 + Math.sin(angle) * (i % 7) * 2;
      c.fillStyle = i % 4 === 0 ? p.shade : p.tips;
      c.beginPath();
      c.ellipse(dx, dy, 1.6 + (i % 3), 1.4, lightSide * 0.48, 0, Math.PI * 2);
      c.fill();
    }
    c.restore();
  }
  for (const [x, y, s] of [
    [16, 256, 2.18],
    [60, 244, 0.88],
    [170, 229, 0.49],
    [334, 244, 0.95],
    [367, 244, 1.23],
    [416, 238, 0.56],
    [560, 262, 1.88],
    [600, 237, 0.5],
    [781, 245, 1.02],
    [817, 242, 0.65],
    [945, 228, 0.44],
    [1108, 267, 2.04],
    [1154, 245, 0.96],
    [1336, 229, 0.48],
    [1496, 256, 1.56],
    [1532, 241, 0.92],
  ]) {
    tree(x, y, s);
  }

  if (wet) {
    const mist = c.createLinearGradient(0, 90, 0, height);
    mist.addColorStop(0, "rgba(125,143,153,.07)");
    mist.addColorStop(
      0.49,
      period === "night" ? "rgba(85,103,121,.39)" : "rgba(172,190,193,.55)",
    );
    mist.addColorStop(1, "rgba(88,111,117,.3)");
    c.fillStyle = mist;
    c.fillRect(0, 0, width, height);
  }
  c.fillStyle =
    period === "night" ? "rgba(207,221,233,.05)" : "rgba(255,253,228,.09)";
  for (const x of [85, 650, 1212]) {
    c.beginPath();
    c.moveTo(x, 0);
    c.lineTo(x + 34, 0);
    c.lineTo(x - 68, height);
    c.lineTo(x - 103, height);
    c.fill();
  }
  c.restore();
}
