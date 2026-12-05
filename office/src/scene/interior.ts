import * as T from "three";
import type { ModelKit } from "./model";

function drawnTexture(
  width: number,
  height: number,
  draw: (c: CanvasRenderingContext2D) => void,
) {
  const surface = document.createElement("canvas");
  surface.width = width;
  surface.height = height;
  draw(surface.getContext("2d")!);
  const texture = new T.CanvasTexture(surface);
  texture.colorSpace = T.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

/** One shared grain map keeps cabinet fronts, end rails and worktops in the same timber family. */
export function timberGrain() {
  return drawnTexture(256, 128, (c) => {
    c.fillStyle = "#fff8e9";
    c.fillRect(0, 0, 256, 128);
    for (let row = 0; row < 120; row++) {
      c.strokeStyle = row % 5 ? "rgba(87,40,15,.07)" : "rgba(87,40,15,.16)";
      c.lineWidth = row % 3 === 0 ? 1.3 : 0.65;
      c.beginPath();
      for (let x = 0; x <= 256; x += 2) {
        const y =
          row * 1.1 +
          Math.sin(x * 0.025 + row * 0.09) * 1.7 +
          Math.sin(row * 0.2) * Math.exp(-((x - 84) ** 2) / 1300) * 4;
        if (x) c.lineTo(x, y);
        else c.moveTo(x, y);
      }
      c.stroke();
    }
  });
}

/** A botanical plate and an actual calendar grid for the two wall frames. */
function wallPrint(calendar: boolean) {
  return drawnTexture(192, 240, (c) => {
    c.fillStyle = "#efe3c7";
    c.fillRect(0, 0, 192, 240);
    if (calendar) {
      c.fillStyle = "#ad6747";
      c.fillRect(0, 0, 192, 57);
      c.fillStyle = "#ead7b5";
      c.fillRect(19, 21, 81, 6);
      for (let i = 0; i < 35; i++) {
        c.fillStyle = i % 7 === 0 ? "#bd705a" : "#a8a08b";
        c.fillRect(16 + (i % 7) * 24, 78 + Math.floor(i / 7) * 28, 14, 13);
      }
    } else {
      c.strokeStyle = "#587054";
      c.lineWidth = 3;
      c.beginPath();
      c.moveTo(75, 202);
      c.quadraticCurveTo(100, 133, 124, 45);
      c.stroke();
      for (let i = 0; i < 8; i++) {
        const side = i % 2 ? 1 : -1;
        c.fillStyle = ["#507355", "#84915d", "#62917c"][i % 3];
        c.beginPath();
        c.ellipse(
          83 + i * 5 + side * 15,
          167 - i * 16,
          23,
          8,
          side === 1 ? -0.58 : 0.62,
          0,
          Math.PI * 2,
        );
        c.fill();
      }
      c.fillStyle = "#a79c80";
      c.fillRect(47, 213, 96, 3);
    }
  });
}

/** Flat woven surfaces and contact shadows never change the walkable floor. */
export function interiorSurfaces() {
  const weave = drawnTexture(512, 256, (c) => {
    c.clearRect(0, 0, 512, 256);
    c.beginPath();
    c.roundRect(1, 1, 510, 254, 15);
    c.fillStyle = "#d4d0b9";
    c.fill();
    c.clip();
    for (let i = 0; i < 514; i += 2) {
      c.fillStyle = i % 6 ? "rgba(62,59,45,.09)" : "rgba(255,250,216,.16)";
      c.fillRect(i, 0, 1, 256);
      c.fillRect(0, i, 512, 1);
    }
    for (const inset of [5, 10]) {
      c.beginPath();
      c.roundRect(inset, inset, 512 - inset * 2, 256 - inset * 2, 12);
      c.strokeStyle =
        inset === 5 ? "rgba(58,46,32,.48)" : "rgba(255,247,209,.55)";
      c.lineWidth = inset === 5 ? 3 : 1.6;
      c.stroke();
    }
  });
  const contact = drawnTexture(128, 128, (c) => {
    const g = c.createRadialGradient(64, 64, 0, 64, 64, 63);
    g.addColorStop(0, "rgba(49,25,16,.53)");
    g.addColorStop(0.48, "rgba(62,35,21,.35)");
    g.addColorStop(0.82, "rgba(67,37,21,.09)");
    g.addColorStop(1, "rgba(67,37,21,0)");
    c.fillStyle = g;
    c.fillRect(0, 0, 128, 128);
  });
  // Diffuse daylight projected through the four panes onto the varnished floor.
  const daylight = drawnTexture(384, 256, (c) => {
    c.filter = "blur(8px)";
    c.fillStyle = "rgba(255,226,163,.65)";
    c.transform(1, 0.04, -0.2, 1, 58, 0);
    for (const x of [22, 175])
      for (const y of [22, 119]) c.fillRect(x, y, 143, 86);
  });
  const light = new T.MeshBasicMaterial({
    map: daylight,
    transparent: true,
    opacity: 0.3,
    blending: T.AdditiveBlending,
    depthWrite: false,
  });
  const plane = new T.PlaneGeometry(1, 1);
  const shadow = new T.MeshBasicMaterial({
    map: contact,
    transparent: true,
    depthWrite: false,
  });
  const prints = [wallPrint(false), wallPrint(true)];
  const paints: T.Material[] = [shadow, light];
  const sunPools: T.Mesh[] = [];
  function place(
    group: T.Group,
    material: T.Material,
    x: number,
    y: number,
    z: number,
    width: number,
    depth: number,
  ) {
    const mesh = new T.Mesh(plane, material);
    mesh.rotation.x = -Math.PI / 2;
    mesh.scale.set(width, depth, 1);
    mesh.position.set(x, y, z);
    group.add(mesh);
    return mesh;
  }
  return {
    framedPrint(
      k: ModelKit,
      wall: T.Group,
      x: number,
      y: number,
      calendar: boolean,
    ) {
      const frame = k.group(wall, x, y, 0.19);
      k.box(frame, "#815631", 1.14, 1.41, 0.105, 0, 0, 0);
      const ink = new T.MeshStandardMaterial({
        map: prints[calendar ? 1 : 0],
        roughness: 0.93,
      });
      paints.push(ink);
      const print = new T.Mesh(plane, ink);
      print.scale.set(1, 1.25, 1);
      print.position.z = 0.064;
      frame.add(print);
    },
    windowLight(
      group: T.Group,
      x: number,
      z: number,
      w: number,
      d: number,
      angle: number,
    ) {
      const mesh = place(group, light, x, 0.084, z, w, d);
      mesh.rotateZ(angle);
      sunPools.push(mesh);
    },
    night(night: boolean) {
      sunPools.forEach((m) => {
        m.visible = !night;
      });
    },
    rug(
      group: T.Group,
      color: string,
      x: number,
      z: number,
      w: number,
      d: number,
      y = 0.076,
    ) {
      const mat = new T.MeshStandardMaterial({
        map: weave,
        color,
        roughness: 1,
        alphaTest: 0.3,
      });
      paints.push(mat);
      place(group, mat, x, y, z, w, d).receiveShadow = true;
    },
    contact(
      group: T.Group,
      x: number,
      z: number,
      w: number,
      d: number,
      y = 0.09,
    ) {
      place(group, shadow, x, y, z, w, d).renderOrder = 1;
    },
    dispose() {
      prints.forEach((t) => t.dispose());
      paints.forEach((p) => p.dispose());
      weave.dispose();
      contact.dispose();
      daylight.dispose();
      plane.dispose();
    },
  };
}

export function wallClock(kit: ModelKit, wall: T.Group) {
  const center = kit.group(wall, 1.65, 2.73, 0.16);
  const ring = kit.cylinder(center, "#684229", 0.39, 0.39, 0.08, 0, 0, 0);
  ring.rotation.x = Math.PI / 2;
  const dial = kit.cylinder(
    center,
    "#f8e8c8",
    0.337,
    0.337,
    0.021,
    0,
    0,
    0.052,
  );
  dial.rotation.x = Math.PI / 2;
  for (let i = 0; i < 12; i++) {
    const a = (i * Math.PI) / 6;
    kit.box(
      center,
      "#704c34",
      0.018,
      0.048,
      0.012,
      0.27 * Math.sin(a),
      0.27 * Math.cos(a),
      0.071,
    ).rotation.z = -a;
  }
  kit.box(
    center,
    "#61432d",
    0.024,
    0.23,
    0.017,
    -0.045,
    0.092,
    0.082,
  ).rotation.z = 0.46;
  kit.box(
    center,
    "#61432d",
    0.024,
    0.16,
    0.017,
    0.065,
    0.036,
    0.087,
  ).rotation.z = -1.02;
}

/** Distant hills, broadleaf trees and sky reflections visible through the daylight panes. */
export function windowLandscape() {
  return drawnTexture(640, 300, (c) => {
    const sky = c.createLinearGradient(0, 0, 0, 300);
    sky.addColorStop(0, "#80bed5");
    sky.addColorStop(0.68, "#d2e9d1");
    sky.addColorStop(1, "#ecd6a5");
    c.fillStyle = sky;
    c.fillRect(0, 0, 640, 300);
    for (const [colour, level, offset] of [
      ["#99c7ab", 185, 0],
      ["#81af95", 209, 1],
    ] as const) {
      c.fillStyle = colour;
      c.beginPath();
      c.moveTo(0, 300);
      for (let x = 0; x <= 640; x += 4)
        c.lineTo(
          x,
          level + 15 * Math.sin(x / 88 + offset) + 7 * Math.cos(x / 39),
        );
      c.lineTo(640, 300);
      c.fill();
    }
    for (const [x, y, r] of [
      [38, 200, 41],
      [96, 229, 37],
      [157, 252, 24],
      [517, 204, 28],
      [574, 185, 48],
      [631, 220, 38],
    ]) {
      c.fillStyle = "#856d4c";
      c.fillRect(x - 3, y, 6, 110);
      for (let i = 0; i < 15; i++) {
        const a = i * 2.4;
        c.fillStyle = ["#80ac6a", "#90b870", "#a5c77e", "#aac885"][i % 4];
        c.beginPath();
        c.ellipse(
          x + Math.sin(a) * r * 0.65,
          y + Math.cos(a) * r * 0.43,
          r * 0.52,
          r * 0.42,
          0,
          0,
          2 * Math.PI,
        );
        c.fill();
      }
    }
    c.fillStyle = "rgba(255,254,231,.14)";
    c.beginPath();
    c.moveTo(170, 0);
    c.lineTo(230, 0);
    c.lineTo(76, 300);
    c.lineTo(16, 300);
    c.fill();
  });
}
export function studioBackdrop() {
  return drawnTexture(768, 512, (c) => {
    const gradient = c.createRadialGradient(340, 160, 30, 340, 160, 530);
    gradient.addColorStop(0, "#81654d");
    gradient.addColorStop(0.62, "#594437");
    gradient.addColorStop(1, "#382b25");
    c.fillStyle = gradient;
    c.fillRect(0, 0, 768, 512);
  });
}
