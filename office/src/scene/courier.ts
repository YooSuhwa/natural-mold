import * as T from "three";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";
import { illustratedPostcard } from "./seasonal-postcard";
import { halloweenCourier, santaCourier } from "./courier-costumes";

function downyBody() {
  const profile = new T.CatmullRomCurve3([
    new T.Vector3(0.002, 0.1, -0.04),
    new T.Vector3(0.3, 0.14, -0.04),
    new T.Vector3(0.48, 0.3, -0.045),
    new T.Vector3(0.56, 0.53, -0.035),
    new T.Vector3(0.55, 0.76, 0.012),
    new T.Vector3(0.515, 0.95, 0.054),
    new T.Vector3(0.45, 1.1, 0.07),
    new T.Vector3(0.3, 1.22, 0.065),
    new T.Vector3(0.002, 1.29, 0.06),
  ]).getPoints(42);
  const body = new T.LatheGeometry(
    profile.map((p) => new T.Vector2(p.x, p.y)),
    56,
  );
  const pos = body.getAttribute("position");
  const feathers = new T.Color("#acbdcc");
  const bib = new T.Color("#f7e9d3");
  const mix = new T.Color();
  const colors = [];
  for (let i = 0; i < pos.count; i++) {
    const p = profile[i % profile.length];
    const x = pos.getX(i),
      z = pos.getZ(i);
    pos.setZ(i, z * 0.9 + p.z);
    const bibHeight = 0.73 - x * x * 0.9 + z * 0.12;
    const front = T.MathUtils.smoothstep(z, -0.09, 0.23);
    const amount =
      front *
      (1 - T.MathUtils.smoothstep(p.y, bibHeight - 0.09, bibHeight + 0.09));
    mix.copy(feathers).lerp(bib, amount);
    colors.push(mix.r, mix.g, mix.b);
  }
  body.setAttribute("color", new T.Float32BufferAttribute(colors, 3));
  body.computeVertexNormals();
  return body;
}

const envelopeInk = "#aa8255";

function sealedEnvelope(k: ModelKit, g: T.Group, width: number) {
  const height = width * 0.63;
  k.box(g, "#f5dfae", width, height, 0.034, 0, 0, 0, 0.015);
  for (const sign of [-1, 1]) {
    const dx = width * 0.46,
      dy = height * 0.54;
    const seam = k.box(
      g,
      envelopeInk,
      Math.hypot(dx, dy),
      0.01,
      0.009,
      (sign * dx) / 2,
      height * 0.15,
      0.021,
      0,
    );
    seam.rotation.z = sign * Math.atan2(dy, dx);
  }
  k.oval(
    g,
    "#b06b46",
    width * 0.078,
    width * 0.07,
    0.017,
    0,
    -height * 0.12,
    0.029,
  );
}

export const dispatchPostWidth = 0.54;

export function dressPost(k: ModelKit, parent: T.Group, skin: OfficeSkin, width = dispatchPostWidth) {
  const name = "office-post-" + skin;
  let art = parent.children.find((item) => item.name === name);
  if (!art) {
    const piece = k.group(parent);
    if (skin === "default") sealedEnvelope(k, piece, width);
    else illustratedPostcard(k, piece, width, skin);
    art = piece;
    art.name = name;
    art.userData.officePostSkin = skin;
  }
  for (const item of parent.children) item.visible = item === art;
}

function postalCap(k: ModelKit, head: T.Group) {
  const cap = k.group(head, 0.01, 1.18, 0.017);
  cap.rotation.set(-0.06, 0.06, -0.11);
  const blue = "#476a75";
  k.oval(cap, blue, 0.415, 0.081, 0.355, 0, 0.015, 0.035);
  k.oval(cap, "#263f4b", 0.342, 0.035, 0.245, 0, -0.013, 0.275);
  k.oval(cap, "#537a83", 0.425, 0.155, 0.365, 0, 0.102, -0.016);
  k.oval(cap, "#77908e", 0.044, 0.023, 0.044, 0, 0.253, -0.016);
  const badge = k.group(cap, 0, 0.104, 0.336);
  badge.rotation.x = -0.25;
  k.box(badge, "#f4cd79", 0.132, 0.093, 0.024, 0, 0, 0, 0.012);
  for (const side of [-1, 1])
    k.box(
      badge,
      "#9c7248",
      0.069,
      0.013,
      0.014,
      side * 0.028,
      0.007,
      0.016,
    ).rotation.z = side * 0.5;
  return cap;
}

function satchel(k: ModelKit, body: T.Group) {
  const path = new T.CatmullRomCurve3([
    new T.Vector3(0.48, 0.89, 0.029),
    new T.Vector3(0.45, 0.84, 0.285),
    new T.Vector3(0.35, 0.76, 0.396),
    new T.Vector3(0.24, 0.655, 0.445),
    new T.Vector3(0.035, 0.52, 0.48),
    new T.Vector3(-0.19, 0.41, 0.425),
    new T.Vector3(-0.365, 0.34, 0.304),
  ]);
  k.shape(
    body,
    "courier-leather-strap",
    () => new T.TubeGeometry(path, 20, 0.033, 8, false),
    "#976032",
    0,
    0,
    0,
  );
  const bag = k.group(body, -0.409, 0.36, 0.27);
  bag.rotation.set(0.05, -0.56, -0.17);
  k.box(bag, "#ac683a", 0.372, 0.281, 0.143, 0, 0, 0, 0.068);
  k.box(bag, "#d19855", 0.356, 0.153, 0.072, 0, 0.072, 0.057, 0.033);
  k.box(bag, "#eec374", 0.06, 0.061, 0.035, 0, 0.006, 0.1, 0.012);
}

export function pigeon(k: ModelKit, g: T.Group) {
  for (const side of [-1, 1]) {
    const foot = k.oval(
      g,
      "#eaa574",
      0.094,
      0.06,
      0.11,
      side * 0.135,
      0.098,
      0.103,
    );
    foot.rotation.x = -0.25;
  }
  const body = k.group(g, 0, 0.055, 0);
  const down = k.shape(body, "courier-down", downyBody, "#c6ced2", 0, 0, 0);
  down.material = k.surface(
    "courier-down",
    () =>
      new T.MeshStandardMaterial({
        vertexColors: true,
        roughness: 0.82,
      }),
  );
  const wings: T.Group[] = [];
  for (const side of [-1, 1]) {
    const tail = k.oval(
      body,
      "#98acbd",
      0.106,
      0.081,
      0.248,
      side * 0.081,
      0.255,
      -0.45,
    );
    tail.rotation.set(-0.2, side * 0.19, 0);
    const wing = k.group(body, side * 0.475, 0.594, 0.011);
    wings.push(wing);
    if (side === 1) wing.name = "dispatch-wing";
    wing.rotation.set(-0.28, side * 0.25, side * 0.16);
    for (const offset of [-0.049, 0.045]) {
      const feather = k.oval(
        wing,
        "#91aabb",
        0.084,
        0.087,
        0.186,
        side * 0.035,
        -0.11 + offset,
        -0.135 + offset,
      );
      feather.rotation.x = -0.2;
    }
    k.oval(wing, "#a0b6c4", 0.157, 0.221, 0.27, 0, 0, 0);
    for (const offset of [-0.071, 0.023])
      k.oval(
        wing,
        "#b5c7d0",
        0.019,
        0.045,
        0.081,
        side * 0.139,
        offset,
        -0.051,
      ).rotation.x = 0.42;
  }

  const eyes: T.Group[] = [];
  for (const side of [-1, 1]) {
    const eye = k.group(body, side * 0.199, 0.934, 0.493);
    eye.rotation.y = side * 0.36;
    eyes.push(eye);
    const pupil = k.oval(eye, "#333139", 0.064, 0.079, 0.027, 0, 0, 0);
    pupil.material = k.surface(
      "courier-eye",
      () =>
        new T.MeshStandardMaterial({
          color: "#332e36",
          roughness: 0.23,
        }),
    );
    k.oval(eye, "#fffbf3", 0.018, 0.021, 0.009, -0.016, 0.025, 0.025);
    k.oval(eye, "#e2e0db", 0.008, 0.009, 0.006, 0.018, -0.025, 0.022);
    const cheek = k.group(body, side * 0.297, 0.815, 0.437);
    cheek.rotation.y = side * 0.56;
    k.oval(cheek, "#e6ac9c", 0.074, 0.038, 0.016, 0, 0, 0);
  }
  const chin = k.oval(body, "#c37c52", 0.076, 0.039, 0.083, 0, 0.812, 0.531);
  k.oval(body, "#f1b971", 0.093, 0.049, 0.103, 0, 0.851, 0.537);
  const cap = postalCap(k, body);
  const capTilt = cap.rotation.z;
  const drop = k.oval(body, "#92deed", 0.041, 0.073, 0.037, 0.485, 1.04, 0.25);
  drop.name = "courier-fluster";
  drop.rotation.z = 0.34;
  drop.visible = false;
  cap.name = "office-courier-outfit-default";
  const outfits = new Map<OfficeSkin, T.Group>([["default", cap]]);
  satchel(k, body);
  const mail = k.group(body, 0.385, 0.548, 0.372);
  mail.rotation.set(-0.16, 0.4, 0.17);
  dressPost(k, mail, "default", 0.325);
  const tip = k.oval(body, "#a5baca", 0.094, 0.076, 0.081, 0.49, 0.512, 0.36);
  tip.rotation.z = 0.45;

  const beak = k.group(body, 0, 0.835, 0.63);
  beak.name = "courier-beak";
  function emote(surprise = 0, wink = 0, chirp = 0, tilt = 0) {
    const blink = eyes[0].scale.y;
    eyes[0].scale.y = blink * (1 + 0.34 * surprise);
    eyes[1].scale.y = blink * (1 + 0.34 * surprise) * (1 - 0.87 * wink);
    chin.position.y = 0.812 - 0.042 * chirp;
    chin.rotation.x = 0.37 * chirp;
    drop.visible = surprise > 0.065;
    drop.position.y = 1.02 + surprise * 0.12;
    drop.scale.set(0.041, 0.073, 0.037).multiplyScalar(surprise);
    for (const outfit of outfits.values()) {
      outfit.rotation.z = (outfit === cap ? capTilt : 0) + tilt;
    }
  }
  const tick = (elapsed: number) => {
    body.scale.y = 1 + Math.sin(elapsed * 2.15) * 0.012;
    const phase = elapsed % 4.3;
    const openness = T.MathUtils.smoothstep(
      Math.abs(phase - 2.05),
      0.022,
      0.105,
    );
    for (const eye of eyes) eye.scale.y = 0.13 + 0.87 * openness;
    emote();
  };
  return {
    rig: g,
    beak,
    tick,
    emote,
    sampleLetter: mail,
    setSkin(skin: OfficeSkin) {
      if (skin !== "default" && !outfits.has(skin)) {
        const outfit = k.group(body);
        outfit.name = "office-courier-outfit-" + skin;
        if (skin === "christmas") santaCourier(k, outfit);
        else halloweenCourier(k, outfit);
        outfits.set(skin, outfit);
      }
      for (const [season, outfit] of outfits) outfit.visible = season === skin;
      dressPost(k, mail, skin, 0.325);
    },
    spread(amount: number, inFlight = false) {
      for (const [index, wing] of wings.entries()) {
        const side = index === 0 ? -1 : 1;
        const extension = !inFlight && index === 0 ? amount * 0.38 : amount;
        wing.rotation.y = side * (0.25 - 1.72 * extension);
        wing.rotation.z = side * (0.16 + (inFlight ? 1.08 : 0.45) * extension);
        wing.position.x = side * (0.475 + 0.075 * extension);
        wing.scale.z = 1 + 0.64 * extension;
      }
      tip.visible = amount < 0.01;
    },
  };
}
