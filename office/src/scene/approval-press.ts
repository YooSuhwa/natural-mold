import { MathUtils, MeshStandardMaterial, PlaneGeometry, type Group } from "three";
import { drawnTexture } from "./interior";
import type { ModelKit } from "./model";

const brass = "#b89453", enamel = "#28554f", gold = "#ebc579";
const pivot = -0.29, die = 0.2, paperHeight = 1.304;
const travel = 0.258;
const contact = 0.63;

function imprint() {
  return drawnTexture(384, 384, c => {
    c.translate(192, 192);
    c.fillStyle = c.strokeStyle = "#b32928";
    c.lineCap = c.lineJoin = "round";
    for (const [r, width] of [[174, 12], [151, 4]]) {
      c.lineWidth = width;
      c.beginPath();
      c.arc(0, 0, r, 0, 2 * Math.PI);
      c.stroke();
    }
    for (let i = 0; i < 36; i++) {
      const angle = Math.PI * i / 18;
      c.beginPath();
      c.arc(162 * Math.cos(angle), 162 * Math.sin(angle), i % 3 ? 1.8 : 3.5, 0, 2 * Math.PI);
      c.fill();
    }
    // The two leaves and rounded silhouette are readable even at desk scale.
    for (const side of [-1, 1]) {
      c.beginPath();
      c.ellipse(31 * side, -96, 37, 18, -side * 0.52, 0, 2 * Math.PI);
      c.fill();
      c.beginPath();
      c.ellipse(35 * side, 9, 9, 13, 0, 0, 2 * Math.PI);
      c.fill();
    }
    c.lineWidth = 12;
    c.beginPath();
    c.moveTo(0, -81);
    c.lineTo(0, -64);
    c.moveTo(-86, 66);
    c.bezierCurveTo(-86, -110, 86, -110, 86, 66);
    c.quadraticCurveTo(0, 98, -86, 66);
    c.stroke();
    c.lineWidth = 9;
    c.beginPath();
    c.moveTo(-15, 30);
    c.quadraticCurveTo(0, 53, 15, 30);
    c.stroke();
    c.globalCompositeOperation = "destination-out";
    c.globalAlpha = 0.53;
    for (let i = 0; i < 2700; i++)
      c.fillRect(176 * Math.sin(i * 51.19), 178 * Math.cos(i * 0.953), 1 + i % 3, 1 + i % 2);
  });
}

function stationery(k: ModelKit, desk: Group) {
  const page = k.group(desk, 0.76, paperHeight, 0);
  page.name = "approval-sheet";
  k.box(page, "#d9bb86", 0.94, 0.026, 0.79, 0, -0.021, 0, 0.025);
  k.box(page, "#fff8e7", 0.9, 0.008, 0.75, 0, -0.004, 0, 0.006);
  k.box(page, "#477366", 0.19, 0.002, 0.043, -0.28, 0.001, -0.268, 0);
  k.box(page, "#d6bf98", 0.75, 0.002, 0.008, 0, 0.001, -0.204, 0);
  for (const [i, width] of [0.68, 0.56, 0.71, 0.32, 0.25].entries()) {
    const x = i < 3 ? -0.36 + width / 2 : 0.36 - width / 2;
    k.box(page, "#a49d84", width, 0.002, 0.013, x, 0.001, i < 3 ? -0.15 + i * 0.051 : 0.134 + (i - 3) * 0.056, 0);
  }
  k.box(page, brass, 0.127, 0.025, 0.055, 0.29, 0.005, -0.368, 0.009);
  const ink = k.shape(page, "approved-wax-print", () => new PlaneGeometry(0.33, 0.33),
    "#b32928", -0.223, 0.0015, 0.158);
  ink.name = "approval-sprout-imprint";
  ink.rotation.set(-Math.PI / 2, 0, -0.13);
  ink.material = k.surface("approval-ink", () => new MeshStandardMaterial({
    map: imprint(), transparent: true, depthWrite: false, roughness: 1,
  }));
  ink.castShadow = false;
  ink.visible = false;
  return { page, ink };
}

export function approvalPress(k: ModelKit, desk: Group) {
  const press = k.group(desk, 0, paperHeight, 0.158);
  press.name = "approval-press";
  k.box(desk, "#31594e", 2.04, 0.032, 1.095, 0.28, 1.216, 0, 0.029);
  for (const s of [-1, 1]) {
    k.box(desk, "#bbad74", 1.94, 0.002, 0.008, 0.28, 1.233, s * 0.502, 0);
    k.box(desk, "#bbad74", 0.008, 0.002, 1.012, 0.28 + s * 0.97, 1.233, 0, 0);
  }
  k.box(desk, "#69432e", 1.88, 0.038, 0.854, 0.32, 1.251, 0, 0.025);
  k.box(press, enamel, 0.44, 0.084, 0.49, pivot, 0.008, 0, 0.037);
  k.box(press, enamel, 0.196, 0.68, 0.216, pivot, 0.346, 0);
  k.box(press, brass, 0.238, 0.06, 0.26, pivot, 0.078, 0, 0.019);
  k.box(press, enamel, 0.61, 0.143, 0.195, -0.054, 0.489, 0);
  k.cylinder(press, enamel, 0.122, 0.122, 0.163, die, 0.49, 0);
  for (const y of [0.405, 0.573])
    k.cylinder(press, brass, 0.124, 0.124, 0.027, die, y, 0);

  const arm = k.group(press, pivot, 0.683, 0);
  arm.name = "approval-lever";
  k.box(arm, brass, 0.97, 0.083, 0.087, 0.463, 0, 0);
  k.cylinder(arm, brass, 0.125, 0.125, 0.277, 0, 0, 0).rotation.x = Math.PI / 2;
  for (const s of [-1, 1]) {
    k.cylinder(arm, enamel, 0.086, 0.086, 0.03, 0, 0, s * 0.143).rotation.x = Math.PI / 2;
    k.cylinder(arm, gold, 0.034, 0.034, 0.04, 0, 0, s * 0.155).rotation.x = Math.PI / 2;
  }
  k.cylinder(arm, "#974333", 0.089, 0.076, 0.37, 0.968, 0, 0).rotation.z = Math.PI / 2;
  k.oval(arm, "#ae503a", 0.09, 0.092, 0.092, 1.144, 0, 0);
  k.cylinder(arm, gold, 0.091, 0.091, 0.047, 0.789, 0, 0).rotation.z = Math.PI / 2;

  const ram = k.group(press, die, travel, 0);
  ram.name = "approval-die";
  k.cylinder(ram, "#862f29", 0.166, 0.166, 0.032, 0, 0.016, 0);
  k.cylinder(ram, brass, 0.19, 0.19, 0.042, 0, 0.053, 0);
  k.cylinder(ram, enamel, 0.114, 0.187, 0.073, 0, 0.11, 0);
  k.cylinder(ram, gold, 0.063, 0.063, 0.54, 0, 0.412, 0);
  k.cylinder(ram, brass, 0.056, 0.056, 0.148, 0, 0.683, 0).rotation.x = Math.PI / 2;
  const { page, ink } = stationery(k, desk);
  const slide = (t: number, a: number, b: number) => MathUtils.smoothstep(t, a, b);
  let resting = false;
  function stamp(seconds: number, reduced: boolean) {
    const active = seconds >= 0 && seconds < 4.2;
    if (!active && resting) return false;
    resting = !active;
    const t = !active || reduced ? 0 : seconds;
    const feed = slide(t, 0.03, 0.36) - slide(t, 1.12, 1.61);
    page.position.x = MathUtils.lerp(0.76, die + 0.223, feed);
    const stroke = slide(t, 0.39, contact) - slide(t, 0.8, 1.07);
    const rebound = 0.018 * Math.sin(Math.PI * slide(t, 1.07, 1.24));
    ram.position.y = travel * (1 - stroke) + rebound;
    arm.rotation.z = Math.atan2(ram.position.y, die - pivot);
    ink.visible = active && (reduced || seconds >= contact);
    ink.material.opacity = !active || reduced ? 1 : 1 - slide(seconds, 3.83, 4.2);
    return ink.visible;
  }
  stamp(Infinity, false);
  return stamp;
}
