import {
  CanvasTexture,
  DoubleSide,
  ExtrudeGeometry,
  Group,
  MeshStandardMaterial,
  NearestFilter,
  PlaneGeometry,
  Shape,
  SRGBColorSpace,
} from "three";
import type { ModelKit } from "./model";

function printedPanel(
  width: number,
  height: number,
  draw: (c: CanvasRenderingContext2D) => void,
) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  draw(canvas.getContext("2d")!);
  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

export function pingPong(k: ModelKit, g: Group) {
  const steel = "#41494b",
    graphite = "#303a3e",
    edge = "#e9e4d0";
  // Two leaves of the folding table meet below the net.
  for (const sign of [-1, 1]) {
    const x = sign * 0.837;
    k.box(g, steel, 1.665, 0.105, 1.83, x, 0.96, 0, 0.026);
    k.box(g, "#356b51", 1.665, 0.054, 1.84, x, 1.027, 0, 0.018);
    k.box(g, edge, 0.027, 0.005, 1.77, sign * 1.635, 1.056, 0, 0);
    k.box(g, edge, 1.61, 0.004, 0.013, x, 1.056, 0, 0);
    for (const z of [-0.888, 0.888]) {
      k.box(g, edge, 1.635, 0.005, 0.027, x, 1.056, z, 0);
      k.box(g, "#949e9a", 1.58, 0.017, 0.018, x, 0.956, z * 1.03, 0);
    }
    k.box(g, steel, 0.075, 0.073, 1.4, sign * 1.12, 0.3, 0, 0.014);
    for (const z of [-0.67, 0.67]) {
      k.box(g, steel, 0.108, 0.78, 0.106, sign * 1.13, 0.535, z).rotation.z =
        -sign * 0.075;
      k.box(g, graphite, 0.063, 0.8, 0.056, sign * 0.89, 0.607, z).rotation.z =
        sign * 0.64;
      const swivel = k.cylinder(
        g,
        graphite,
        0.093,
        0.093,
        0.084,
        sign * 1.1,
        0.098,
        z,
      );
      swivel.rotation.x = Math.PI / 2;
      const hub = k.cylinder(
        g,
        "#a9b3ac",
        0.04,
        0.04,
        0.095,
        sign * 1.1,
        0.098,
        z,
      );
      hub.rotation.x = Math.PI / 2;
    }
  }

  const net = k.shape(
    g,
    "ping-pong-net",
    () => new PlaneGeometry(1.83, 0.234),
    edge,
    0,
    1.176,
    0,
  );
  net.rotation.y = Math.PI / 2;
  net.material = k.surface("woven sports net", () => {
    const mesh = printedPanel(384, 48, (c) => {
      c.strokeStyle = "#bfc6b9";
      c.lineWidth = 1.75;
      c.beginPath();
      for (let x = 0; x <= 384; x += 8) {
        c.moveTo(x, 0);
        c.lineTo(x, 48);
      }
      for (let y = 0; y <= 48; y += 8) {
        c.moveTo(0, y);
        c.lineTo(384, y);
      }
      c.stroke();
    });
    return new MeshStandardMaterial({
      map: mesh,
      side: DoubleSide,
      alphaTest: 0.22,
      roughness: 0.95,
    });
  });
  k.box(g, edge, 0.026, 0.035, 1.84, 0, 1.297, 0, 0.008);
  for (const z of [-0.905, 0.905]) {
    k.box(g, graphite, 0.07, 0.39, 0.04, 0, 1.12, z);
    k.box(g, "#707b74", 0.14, 0.07, 0.09, 0, 0.936, z * 0.96);
  }

  const paddle = k.group(g, -1.08, 1.071, 0.39);
  paddle.name = "pingpong-paddle-0";
  paddle.rotation.y = -0.49;
  k.group(paddle, 0, 0.011, 0.242).name = "racket-grip";
  k.group(paddle, 0, 0.044, 0).name = "racket-face";
  k.box(paddle, "#b47b4b", 0.077, 0.031, 0.25, 0, 0.005, 0.185, 0.014);
  k.oval(paddle, "#bd8750", 0.136, 0.022, 0.164, 0, 0.012, 0);
  k.oval(paddle, "#a94637", 0.132, 0.018, 0.159, 0, 0.026, 0);
  k.oval(g, "#f6ecda", 0.047, 0.047, 0.047, -0.85, 1.101, 0.38).name =
    "pingpong-ball";
}

function gameScreen() {
  return printedPanel(128, 96, (c) => {
    const sky = c.createLinearGradient(0, 0, 0, 96);
    sky.addColorStop(0, "#15294e");
    sky.addColorStop(0.68, "#535080");
    sky.addColorStop(1, "#3b416f");
    c.fillStyle = sky;
    c.fillRect(0, 0, 128, 96);
    for (let i = 0; i < 29; i++) {
      c.fillStyle = i % 3 ? "#accadd" : "#ffddad";
      c.fillRect((i * 83 + 11) % 128, (i * 37 + 9) % 56, 1 + (i % 2), 2);
    }
    c.fillStyle = "#ff9c86";
    c.fillRect(74, 37, 20, 12);
    c.fillRect(77, 33, 14, 19);
    // Two pixel-art mountain ranges with a river opening toward the player.
    for (let x = 0; x < 128; x += 4) {
      const ridge =
        Math.round((10 * Math.cos(x / 15) + 6 * Math.sin(x / 7)) / 3) * 3;
      c.fillStyle = "#ad8db1";
      c.fillRect(x, 56 + ridge, 4, 40);
      const valley = Math.abs(x - 64) / 4;
      c.fillStyle = "#47969f";
      c.fillRect(x, 74 - valley + (x % 9), 4, 46);
      c.fillStyle = "#244a62";
      c.fillRect(x, 91 - valley + (x % 5), 4, 30);
    }
    c.fillStyle = "#ffdb92";
    c.fillRect(62, 66, 4, 16);
    c.fillRect(58, 73, 12, 6);
    c.fillStyle = "#d9efd4";
    c.fillRect(54, 76, 6, 4);
    c.fillRect(68, 76, 6, 4);
    c.fillStyle = "rgba(18,13,40,0.16)";
    for (let y = 1; y < 96; y += 3) c.fillRect(0, y, 128, 1);
  });
}

export function arcade(k: ModelKit, g: Group) {
  const purple = "#54446e",
    dark = "#332f43",
    rose = "#dd6884";
  // One continuous cabinet side follows the coin box, control lip, slanted CRT and canopy.
  const profile = new Shape();
  profile.moveTo(-0.44, 0.1);
  for (const [z, y] of [
    [0.36, 0.1],
    [0.36, 0.67],
    [0.52, 1.07],
    [0.52, 1.22],
    [0.33, 1.3],
    [0.09, 1.94],
    [0.37, 2.02],
    [0.37, 2.28],
    [-0.44, 2.37],
  ])
    profile.lineTo(z, y);
  profile.closePath();
  const cheek = () =>
    new ExtrudeGeometry(profile, {
      depth: 0.055,
      bevelEnabled: true,
      bevelSize: 0.022,
      bevelThickness: 0.018,
      bevelSegments: 3,
      steps: 1,
    });
  const enamel = k.surface(
    "arcade enamel",
    () =>
      new MeshStandardMaterial({
        color: purple,
        metalness: 0.1,
        roughness: 0.48,
      }),
  );
  for (const x of [-0.423, 0.487]) {
    const side = k.shape(g, "arcade-side", cheek, purple, x, 0, 0);
    side.material = enamel;
    side.rotation.y = -Math.PI / 2;
    const badge = k.group(g, x > 0 ? 0.51 : -0.497, 0.76, -0.13);
    const stripe = k.box(badge, rose, 0.012, 0.075, 0.59, 0, 0.02, 0, 0.005);
    stripe.rotation.x = -0.59;
    k.box(
      badge,
      "#ddac79",
      0.013,
      0.039,
      0.42,
      0,
      -0.055,
      -0.075,
      0.005,
    ).rotation.x = -0.59;
  }
  k.box(g, dark, 0.91, 0.135, 0.86, 0, 0.09, -0.025);
  k.box(g, purple, 0.89, 1.04, 0.72, 0, 0.63, -0.04);
  k.box(g, dark, 0.37, 0.41, 0.047, 0.03, 0.63, 0.335);
  k.box(g, "#aa9597", 0.115, 0.14, 0.03, -0.025, 0.685, 0.372);
  k.box(g, dark, 0.061, 0.027, 0.012, -0.025, 0.717, 0.394);
  k.box(g, rose, 0.97, 0.25, 0.84, 0, 2.185, -0.026, 0.042).rotation.x = 0.09;
  k.box(g, "#f39191", 0.85, 0.15, 0.033, 0, 2.14, 0.405);
  for (const x of [-0.205, 0, 0.205]) {
    k.box(g, "#ffe4a4", 0.065, 0.065, 0.018, x, 2.14, 0.43, 0.008).rotation.z =
      Math.PI / 4;
  }
  const bezel = k.group(g, 0, 1.625, 0.205);
  bezel.rotation.x = -0.34;
  k.box(bezel, dark, 0.85, 0.72, 0.11, 0, 0, 0, 0.042);
  const screen = k.shape(
    bezel,
    "arcade-crt",
    () => new PlaneGeometry(0.715, 0.536),
    dark,
    0,
    0,
    0.057,
  );
  screen.name = "arcade-screen";
  screen.material = k.surface("arcade phosphor", () => {
    const picture = gameScreen();
    picture.magFilter = NearestFilter;
    return new MeshStandardMaterial({
      map: picture,
      emissive: "#fff9ec",
      emissiveMap: picture,
      emissiveIntensity: 0.45,
      roughness: 0.32,
    });
  });
  const deck = k.group(g, 0, 1.0, 0.66);
  deck.rotation.x = 0.13;
  k.box(deck, "#70557b", 1.14, 0.12, 0.64, 0, 0, 0, 0.036);
  k.box(deck, rose, 1.12, 0.033, 0.035, 0, -0.012, 0.316, 0.009);
  k.cylinder(deck, dark, 0.097, 0.107, 0.031, -0.40, 0.074, 0.256);
  const stick = k.group(deck, -0.40, 0.084, 0.256);
  stick.name = "arcade-stick";
  k.cylinder(stick, "#b0aca6", 0.025, 0.028, 0.104, 0, 0.054, 0);
  k.oval(stick, rose, 0.076, 0.076, 0.076, 0, 0.108, 0).name =
    "arcade-stick-tip";
  for (const [x, z, color] of [
    [0.29, 0.16, "#e9b965"],
    [0.43, 0.12, "#d76b85"],
  ] as const) {
    k.cylinder(deck, dark, 0.067, 0.067, 0.035, x, 0.073, z);
    k.cylinder(deck, color, 0.054, 0.057, 0.033, x, 0.098, z).name =
      x < 0.35 ? "arcade-button-0" : "arcade-button-1";
  }
}
