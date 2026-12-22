import * as THREE from "three";
import {
  buildCompanionProp,
  releaseCompanionProp,
} from "./wardrobe-companions";
import { OFFICE_FINISHES } from "../props/finishes";
import { RECIPE_ITEMS } from "../props/items";
import { createRecipeProp } from "../props/recipe-adapter";

const CROWN_REACH = 0.02;
const TOP_SEAT_DEPTH = new Map([
  ["top-ginkgo", 0.003],
  ["top-fern", 0.01],
  ["top-maple", 0.005],
  ["top-bells", 0.019],
  ["top-cherries", 0.015],
  ["top-mandarin", 0.003],
  ["top-acorn", 0.009],
  ["top-peach", 0.012],
  ["top-strawberry", 0.01],
  ["top-windkey", 0.009],
  ["top-paper-crane", 0.027],
  ["top-mushroom", 0.008],
  ["top-feather", 0.012],
]);
const HEADPHONE_SEAT_DEPTH = new Map([
  ["top-bells", 0.01],
  ["top-cherries", 0.01],
  ["top-acorn", 0.001],
  ["top-peach", 0.003],
  ["top-paper-crane", 0.007],
]);
const DRAGON_SEATS = new Map([
  ["top-bells", [0.05, 0.009, 0.02]],
  ["top-fern", [0.05, 0.009, 0.005]],
  ["top-feather", [0, 0.028, 0]],
  ["top-lotus-leaf", [0, 0.024, 0]],
  ["top-maple", [0, 0.024, 0]],
  ["top-sunflower", [0, 0.019, 0]],
  ["top-cherries", [0, 0.016, 0]],
  ["top-clover", [0, 0.014, 0]],
  ["top-ginkgo", [0, 0.014, 0]],
  ["top-acorn", [0, 0.011, 0]],
  ["top-tulip", [0, 0.009, 0]],
  ["top-peach", [0, 0.009, 0]],
  ["top-strawberry", [0, 0.003, 0]],
]);
const geometry = (key, make) => ({ key, make });
function primitive(Type, ...args) {
  return geometry(Type.name + "/" + args.join("/"), () => new Type(...args));
}
const G = {
  sphere: geometry("sphere", () => new THREE.SphereGeometry(1, 20, 14)),
  cyl: geometry("cylinder", () => new THREE.CylinderGeometry(1, 1, 1, 20)),
  box: geometry("box", () => new THREE.BoxGeometry()),
  cone: geometry("cone", () => new THREE.ConeGeometry(1, 1, 16)),
};

export function createWardrobe(kit, body) {
  const mount = new THREE.Group();
  function finish(color, { side, glass } = {}) {
    if (!side && !glass) return color;
    return kit.surface(
      "wardrobe:" + [color, side, glass ? "glass" : ""].join("/"),
      () =>
        new THREE.MeshStandardMaterial({
          color,
          ...(glass ? OFFICE_FINISHES.glass : OFFICE_FINISHES.plain),
          ...(side && { side }),
        }),
    );
  }
  function mesh(recipe, finish) {
    const material = typeof finish === "string" ? null : finish;
    const node = kit.shape(
      mount,
      "wardrobe:" + recipe.key,
      recipe.make,
      material ? "#ffffff" : finish,
      0,
      0,
      0,
    );
    if (material) node.material = material;
    return node;
  }
  function part(recipe, color, scale, position, rotation, options) {
    const node = mesh(
      recipe,
      typeof color === "string" ? finish(color, options) : color,
    );
    node.scale.set(...scale);
    node.position.set(...position);
    if (rotation) node.rotation.set(...rotation);
    return node;
  }
  function heartGeo() {
    const sh = new THREE.Shape();
    sh.moveTo(0, -0.06);
    sh.bezierCurveTo(-0.1, 0.0, -0.08, 0.075, -0.035, 0.07);
    sh.bezierCurveTo(-0.01, 0.068, 0, 0.045, 0, 0.035);
    sh.bezierCurveTo(0, 0.045, 0.01, 0.068, 0.035, 0.07);
    sh.bezierCurveTo(0.08, 0.075, 0.1, 0.0, 0, -0.06);
    return geometry(
      "heart-frames",
      () => new THREE.ExtrudeGeometry(sh, { depth: 0.02, bevelEnabled: false }),
    );
  }

  function buildHead(id) {
    const g = new THREE.Group();
    let top = 1.0;
    switch (id) {
      case "mailcap":
        g.add(part(G.cyl, "#2f4377", [0.31, 0.15, 0.31], [0, 0.93, 0]));
        g.add(part(G.cyl, "#34497f", [0.36, 0.05, 0.36], [0, 1.02, 0]));
        g.add(
          part(
            G.cyl,
            "#1d2a4f",
            [0.24, 0.025, 0.16],
            [0, 0.88, 0.27],
            [0.18, 0, 0],
          ),
        );
        g.add(part(G.box, "#f2c14e", [0.08, 0.06, 0.02], [0, 0.95, 0.31]));
        top = 1.05;
        break;
      case "headphones": {
        const band = mesh(
          primitive(THREE.TorusGeometry, 0.47, 0.035, 8, 28, Math.PI),
          finish("#3a3a46"),
        );
        band.position.y = 0.56;
        g.add(band);
        for (const s of [-1, 1]) {
          g.add(
            part(
              G.cyl,
              "#e04a4a",
              [0.13, 0.1, 0.13],
              [s * 0.48, 0.58, 0],
              [0, 0, Math.PI / 2],
            ),
          );
          g.add(
            part(
              G.cyl,
              "#3a3a46",
              [0.09, 0.03, 0.09],
              [s * 0.54, 0.58, 0],
              [0, 0, Math.PI / 2],
            ),
          );
        }
        band.geometry.computeBoundingBox();
        top = crown(band);
        break;
      }
      case "hardhat": {
        const dome = mesh(
          primitive(
            THREE.SphereGeometry,
            0.39,
            20,
            10,
            0,
            Math.PI * 2,
            0,
            Math.PI / 2,
          ),
          finish("#f5c518"),
        );
        dome.position.y = 0.84;
        g.add(dome);
        g.add(part(G.cyl, "#f0b800", [0.47, 0.03, 0.47], [0, 0.84, 0.03]));
        g.add(part(G.sphere, "#ffe066", [0.06, 0.06, 0.06], [0, 1.22, 0]));
        top = 1.25;
        break;
      }
      case "beret":
        g.add(
          part(
            G.sphere,
            "#d6455d",
            [0.4, 0.11, 0.4],
            [0.04, 0.98, -0.02],
            [0, 0, -0.2],
          ),
        );
        g.add(part(G.cyl, "#b8364d", [0.025, 0.06, 0.025], [0.02, 1.1, -0.02]));
        top = 1.12;
        break;
      case "crown": {
        const ring = mesh(
          primitive(THREE.CylinderGeometry, 0.22, 0.24, 0.13, 16, 1, true),
          finish("#f4c430", { side: THREE.DoubleSide }),
        );
        ring.position.y = 1.02;
        g.add(ring);
        for (let i = 0; i < 5; i++) {
          const a = (i / 5) * Math.PI * 2;
          g.add(
            part(
              G.cone,
              "#f4c430",
              [0.05, 0.12, 0.05],
              [Math.sin(a) * 0.22, 1.14, Math.cos(a) * 0.22],
            ),
          );
          g.add(
            part(
              G.sphere,
              i % 2 ? "#e63946" : "#4d96ff",
              [0.025, 0.025, 0.025],
              [Math.sin(a) * 0.235, 1.02, Math.cos(a) * 0.235],
              null,
            ),
          );
        }
        top = 1.12;
        break;
      }
      case "ribbon":
        for (const s of [-1, 1])
          g.add(
            part(
              G.cone,
              "#ff7eb6",
              [0.08, 0.14, 0.05],
              [0.2 + s * 0.08, 0.97, 0.12],
              [0, 0, (s * Math.PI) / 2],
            ),
          );
        g.add(
          part(G.sphere, "#ff5fa2", [0.045, 0.045, 0.045], [0.2, 0.97, 0.12]),
        );
        top = 1.0;
        break;
      case "beanie": {
        const cap = mesh(
          primitive(
            THREE.SphereGeometry,
            0.43,
            20,
            12,
            0,
            Math.PI * 2,
            0,
            Math.PI / 2,
          ),
          finish("#6b8cff"),
        );
        cap.position.y = 0.68;
        cap.scale.y = 0.85;
        g.add(cap);
        const rim = mesh(
          primitive(THREE.TorusGeometry, 0.43, 0.05, 8, 28),
          finish("#5574e8"),
        );
        rim.rotation.x = Math.PI / 2;
        rim.position.y = 0.7;
        g.add(rim);
        g.add(part(G.sphere, "#ffffff", [0.08, 0.08, 0.08], [0, 1.08, 0]));
        top = 1.14;
        break;
      }
      case "party": {
        const striped = kit.surface("wardrobe-party-stripes", () => {
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 64;
          const c = canvas.getContext("2d");
          for (let i = 0; i < 8; i++) {
            c.fillStyle = i % 2 ? "#ffd93d" : "#ff6b9a";
            c.fillRect(0, i * 8, 64, 8);
          }
          const map = new THREE.CanvasTexture(canvas);
          map.colorSpace = THREE.SRGBColorSpace;
          return new THREE.MeshStandardMaterial({ map, ...OFFICE_FINISHES.plain });
        });
        const cone = mesh(
          primitive(THREE.ConeGeometry, 0.15, 0.36, 18),
          striped,
        );
        cone.position.set(0.05, 1.13, 0);
        cone.rotation.z = -0.15;
        g.add(cone);
        g.add(part(G.sphere, "#4d96ff", [0.05, 0.05, 0.05], [0.08, 1.32, 0]));
        top = 1.36;
        break;
      }
      case "chef":
        g.add(part(G.cyl, "#ffffff", [0.27, 0.2, 0.27], [0, 0.98, 0]));
        for (let i = 0; i < 4; i++) {
          const a = (i * Math.PI) / 2 + 0.4;
          g.add(
            part(
              G.sphere,
              "#ffffff",
              [0.17, 0.14, 0.17],
              [Math.sin(a) * 0.13, 1.13, Math.cos(a) * 0.13],
            ),
          );
        }
        g.add(part(G.sphere, "#ffffff", [0.17, 0.15, 0.17], [0, 1.18, 0]));
        top = 1.3;
        break;
    }
    return { g, top };
  }
  function buildFace(id) {
    const g = new THREE.Group();
    const z = 0.46,
      y = 0.6;
    switch (id) {
      case "glasses": {
        const mat = finish("#b8652b");
        for (const s of [-1, 1]) {
          const ring = mesh(
            primitive(THREE.TorusGeometry, 0.09, 0.016, 8, 24),
            mat,
          );
          ring.position.set(s * 0.17, y, z + 0.01);
          ring.rotation.y = s * 0.3;
          g.add(ring);
          g.add(
            part(
              G.box,
              mat,
              [0.015, 0.015, 0.28],
              [s * 0.27, y + 0.01, z - 0.15],
              [0, s * 0.35, 0],
            ),
          );
        }
        g.add(
          part(
            G.cyl,
            mat,
            [0.012, 0.08, 0.012],
            [0, y + 0.01, z + 0.025],
            [0, 0, Math.PI / 2],
          ),
        );
        break;
      }
      case "sunglasses": {
        const mat = finish("#202028");
        for (const s of [-1, 1]) {
          const lens = mesh(
            primitive(THREE.CapsuleGeometry, 0.045, 0.06, 4, 10),
            mat,
          );
          lens.rotation.z = Math.PI / 2;
          lens.scale.z = 0.35;
          lens.position.set(s * 0.15, y, z + 0.015);
          lens.rotation.y = s * 0.28;
          g.add(lens);
          g.add(
            part(
              G.box,
              mat,
              [0.015, 0.015, 0.28],
              [s * 0.27, y + 0.01, z - 0.15],
              [0, s * 0.35, 0],
            ),
          );
        }
        g.add(part(G.box, mat, [0.1, 0.015, 0.015], [0, y + 0.02, z + 0.03]));
        g.add(
          part(
            G.box,
            "#ffffff",
            [0.03, 0.012, 0.005],
            [-0.18, y + 0.02, z + 0.045],
            [0, -0.28, 0.5],
          ),
        );
        break;
      }
      case "monocle": {
        const ring = mesh(
          primitive(THREE.TorusGeometry, 0.075, 0.013, 8, 24),
          finish("#d9a520"),
        );
        ring.position.set(0.155, y, z + 0.015);
        ring.rotation.y = 0.28;
        g.add(ring);
        const chain = mesh(
          primitive(THREE.TorusGeometry, 0.12, 0.006, 4, 20, Math.PI * 0.6),
          finish("#d9a520"),
        );
        chain.position.set(0.2, y - 0.12, z);
        chain.rotation.set(0, 0.3, -Math.PI * 0.6);
        g.add(chain);
        break;
      }
      case "heart": {
        const geo = heartGeo();
        for (const s of [-1, 1]) {
          const h = mesh(geo, finish("#ff4f8b"));
          h.position.set(s * 0.155, y, z + 0.0);
          h.rotation.y = s * 0.28;
          g.add(h);
        }
        g.add(
          part(G.box, "#ff4f8b", [0.08, 0.015, 0.015], [0, y + 0.03, z + 0.03]),
        );
        break;
      }
    }
    return g;
  }
  function buildNeck(id) {
    const g = new THREE.Group();
    switch (id) {
      case "bowtie":
        for (const s of [-1, 1])
          g.add(
            part(
              G.cone,
              "#d93a3a",
              [0.065, 0.12, 0.035],
              [s * 0.07, 0.33, 0.51],
              [0, 0, (s * Math.PI) / 2],
            ),
          );
        g.add(part(G.sphere, "#b52a2a", [0.035, 0.035, 0.03], [0, 0.33, 0.52]));
        break;
      case "scarf": {
        const t = mesh(
          primitive(THREE.TorusGeometry, 0.47, 0.065, 10, 36),
          finish("#e3584a"),
        );
        t.rotation.x = Math.PI / 2;
        t.position.y = 0.33;
        t.scale.set(1.02, 1.02, 1);
        g.add(t);
        g.add(
          part(
            G.box,
            "#e3584a",
            [0.11, 0.24, 0.05],
            [0.24, 0.21, 0.47],
            [0.15, -0.4, 0.15],
          ),
        );
        g.add(
          part(
            G.box,
            "#f5f0e6",
            [0.11, 0.03, 0.055],
            [0.25, 0.12, 0.49],
            [0.15, -0.4, 0.15],
          ),
        );
        break;
      }
      case "tie":
        g.add(part(G.box, "#2f5aa8", [0.05, 0.05, 0.03], [0, 0.35, 0.51]));
        g.add(
          part(
            G.box,
            "#2f5aa8",
            [0.075, 0.2, 0.02],
            [0, 0.22, 0.515],
            [-0.08, 0, 0],
          ),
        );
        break;
      case "bell":
        g.add(
          part(
            primitive(THREE.TorusGeometry, 0.48, 0.022, 6, 36),
            "#e85d75",
            [1, 1, 1],
            [0, 0.34, 0],
            [Math.PI / 2, 0, 0],
          ),
        );
        g.add(part(G.sphere, "#f4c430", [0.06, 0.06, 0.06], [0, 0.28, 0.52]));
        break;
    }
    return g;
  }
  function buildHandProp(id) {
    const companionProp = buildCompanionProp(kit, id);
    if (companionProp) return companionProp;
    const g = new THREE.Group();
    switch (id) {
      case "book":
        g.add(part(G.box, "#3c6fd1", [0.2, 0.24, 0.05], [0, 0, 0]));
        g.add(part(G.box, "#fffaf0", [0.18, 0.22, 0.052], [0.012, 0, 0], null));
        break;
      case "mug":
        g.add(part(G.cyl, "#ffffff", [0.07, 0.13, 0.07], [0, 0, 0]));
        g.add(
          part(G.cyl, "#6b3b1f", [0.062, 0.01, 0.062], [0, 0.062, 0], null),
        );
        {
          const h = mesh(
            primitive(THREE.TorusGeometry, 0.04, 0.012, 6, 12),
            finish("#ffffff"),
          );
          h.position.x = 0.075;
          g.add(h);
        }
        break;
      case "wrench":
        g.add(part(G.box, "#9aa5b1", [0.04, 0.26, 0.03], [0, 0, 0]));
        g.add(
          part(
            G.cyl,
            "#9aa5b1",
            [0.06, 0.03, 0.06],
            [0, 0.14, 0],
            [Math.PI / 2, 0, 0],
          ),
        );
        break;
      case "magnifier": {
        const r = mesh(
          primitive(THREE.TorusGeometry, 0.07, 0.016, 8, 20),
          finish("#7a4a24"),
        );
        r.position.y = 0.12;
        g.add(r);
        g.add(
          part(
            G.cyl,
            "#cfefff",
            [0.065, 0.005, 0.065],
            [0, 0.12, 0],
            [Math.PI / 2, 0, 0],
            { outline: false, glass: true },
          ),
        );
        g.add(part(G.cyl, "#7a4a24", [0.02, 0.14, 0.02], [0, 0, 0]));
        break;
      }
      case "pencil":
        g.add(part(G.cyl, "#f2c14e", [0.022, 0.24, 0.022], [0, 0, 0]));
        g.add(
          part(
            G.cone,
            "#f4d9b0",
            [0.022, 0.05, 0.022],
            [0, -0.145, 0],
            [Math.PI, 0, 0],
          ),
        );
        g.add(part(G.cyl, "#ff8fa3", [0.023, 0.03, 0.023], [0, 0.13, 0]));
        break;
    }
    return g;
  }

  function buildTop(id) {
    const g = new THREE.Group();
    if (id === "sprout") {
      kit.cylinder(g, "#73943b", 0.024, 0.026, 0.22, 0, 0.1, 0);
      for (const side of [-1, 1]) {
        kit.oval(
          g,
          side < 0 ? "#6b9c37" : "#92b748",
          0.15,
          0.065,
          0.07,
          side * 0.11,
          0.21,
          0.006,
        ).rotation.z = side * 0.42;
      }
    } else if (id === "flower") {
      g.add(part(G.cyl, "#3f8f37", [0.02, 0.18, 0.02], [0, 0.08, 0]));
      for (let i = 0; i < 5; i++) {
        const a = (i / 5) * Math.PI * 2;
        g.add(
          part(
            G.sphere,
            "#ff9ec7",
            [0.06, 0.035, 0.06],
            [Math.cos(a) * 0.07, 0.2, Math.sin(a) * 0.07],
          ),
        );
      }
      g.add(part(G.sphere, "#ffd93d", [0.045, 0.04, 0.045], [0, 0.215, 0]));
    } else if (id === "antenna") {
      g.add(part(G.cyl, "#5b5b6b", [0.012, 0.2, 0.012], [0, 0.09, 0]));
      g.add(part(G.sphere, "#ff6b6b", [0.05, 0.05, 0.05], [0, 0.21, 0]));
    }
    return g;
  }

  const slots = Object.fromEntries(
    ["head", "top", "face", "neck", "hand"].map((name) => {
      const slot = kit.group(body);
      slot.name = "wardrobe-" + name;
      return [name, slot];
    }),
  );
  slots.hand.position.set(0.56, 0.24, 0.19);
  function replace(slot, item, object, prop = null) {
    if (slot === slots.hand && slot.children[0])
      releaseCompanionProp(slot.children[0]);
    slot.userData.prop?.release();
    slot.clear();
    if (object && item !== "none") slot.add(object);
    slot.userData.item = item;
    if (slot === slots.face) slot.userData.restY = object.position.y;
    slot.userData.prop = prop;
  }
  function recipeProp(name, item) {
    const recipe = RECIPE_ITEMS[name + "/" + item];
    return recipe ? createRecipeProp(kit, name, item, recipe) : null;
  }
  function crown(object) {
    return object.geometry.boundingBox.max.y * object.scale.y + object.position.y;
  }
  function recipeCrown(object) {
    const position = object.geometry.getAttribute("position");
    const reach = CROWN_REACH / object.scale.x;
    const [x0, z0] = [-object.position.x / object.scale.x, -object.position.z / object.scale.z];
    const probes = [[x0, z0]];
    for (let k = 0; k < 8; k++) {
      const a = (k * Math.PI) / 4;
      probes.push([x0 + reach * Math.cos(a), z0 + reach * Math.sin(a)]);
    }
    let top = -Infinity;
    for (let i = 0; i + 2 < position.count; i += 3) {
      const [ax, ay, az] = [position.getX(i), position.getY(i), position.getZ(i)];
      const [bx, by, bz] = [position.getX(i + 1), position.getY(i + 1), position.getZ(i + 1)];
      const [cx, cy, cz] = [position.getX(i + 2), position.getY(i + 2), position.getZ(i + 2)];
      const det = (bz - cz) * (ax - cx) + (cx - bx) * (az - cz);
      if (det === 0) continue;
      for (const [x, z] of probes) {
        const u = ((bz - cz) * (x - cx) + (cx - bx) * (z - cz)) / det;
        const v = ((cz - az) * (x - cx) + (ax - cx) * (z - cz)) / det;
        if (u >= 0 && v >= 0 && u + v <= 1)
          top = Math.max(top, u * ay + v * by + (1 - u - v) * cy);
      }
    }
    return Number.isFinite(top)
      ? top * object.scale.y + object.position.y
      : crown(object);
  }
  let headTop = 1;
  return {
    apply(app) {
      if (slots.head.userData.item !== app.head) {
        const prop = recipeProp("head", app.head);
        const head = prop
          ? { g: prop.object, top: recipeCrown(prop.object) }
          : buildHead(app.head);
        headTop = head.top;
        replace(slots.head, app.head, head.g, prop);
      }
      if (slots.top.userData.item !== app.top) {
        const prop = recipeProp("top", app.top);
        replace(slots.top, app.top, prop ? prop.object : buildTop(app.top), prop);
      }
      const seat =
        ["none", "ribbon", "silk-alice"].includes(app.head) ||
        (app.head === "headphones" && !slots.top.userData.prop)
          ? 0.97
          : headTop - 0.02;
      const offset = app.head === "dragon-bonnet" && DRAGON_SEATS.get(app.top);
      if (offset) slots.top.position.set(offset[0], seat - offset[1], offset[2]);
      else if (app.head === "headphones")
        slots.top.position.set(0, seat - (HEADPHONE_SEAT_DEPTH.get(app.top) ?? 0), 0);
      else {
        const fitted = (slots.head.userData.prop && app.head !== "dragon-bonnet" && app.head !== "silk-alice") ||
          app.head === "mailcap" || app.head === "beret";
        slots.top.position.set(0, seat - (fitted ? TOP_SEAT_DEPTH.get(app.top) ?? 0 : 0), 0);
      }
      for (const name of ["face", "neck"]) {
        if (slots[name].userData.item === app[name]) continue;
        const prop = recipeProp(name, app[name]);
        const object = prop
          ? prop.object
          : name === "face"
            ? buildFace(app.face)
            : buildNeck(app.neck);
        replace(slots[name], app[name], object, prop);
      }
      if (slots.hand.userData.item !== app.hand) {
        const prop = recipeProp("hand", app.hand);
        const object = prop
          ? new THREE.Group().add(prop.object)
          : buildHandProp(app.hand);
        object.rotation.x = -0.3;
        if (app.hand === "pea-pod-cushion")
          object.position.set(-0.095, 0.035, 0.036);
        if (app.hand === "leaf-coaster") {
          object.rotation.set(Math.PI * 0.48, -0.12, -0.75);
          object.position.set(-0.035, 0.028, 0.035);
        }
        replace(slots.hand, app.hand, object, prop);
      }
    },
    adjust(kind, value) {
      if (kind === "crown") {
        const crown = slots.head.children[0];
        crown.rotation.z = value;
        crown.position.set(Math.sin(value), 1 - Math.cos(value), 0);
      } else if (kind === "glasses") {
        slots.face.children[0].position.y = slots.face.userData.restY + value;
      } else if (kind === "mug") {
        const mug = slots.hand.children[0];
        mug.rotation.x = -0.3 - 0.38 * value;
        mug.position.set(value ? -0.107 * value : 0, 0.042 * value, 0);
      }
    },
    sway(angle) {
      slots.top.rotation.z = angle;
    },
    setHandOccupied(occupied) {
      slots.hand.visible = !occupied;
    },
    moveHand(point) {
      slots.hand.position.copy(point);
    },
    dispose() {
      if (slots.hand.children[0]) releaseCompanionProp(slots.hand.children[0]);
      for (const slot of Object.values(slots)) slot.userData.prop?.release();
    },
  };
}
