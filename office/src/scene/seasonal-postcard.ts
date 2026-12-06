import * as T from "three";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";

export type PostcardSeason = Exclude<OfficeSkin, "default">;

function postcardInk(season: PostcardSeason) {
  const canvas = document.createElement("canvas");
  canvas.width = 384;
  canvas.height = 242;
  const c = canvas.getContext("2d")!;
  const winter = season === "christmas";
  const paper = winter ? "#faeacb" : "#f5c05a";
  const edge = winter ? "#a0464b" : "#754159";
  c.fillStyle = paper;
  c.fillRect(0, 0, 384, 242);
  c.strokeStyle = edge;
  c.lineWidth = 8;
  c.strokeRect(8, 8, 368, 226);
  c.lineWidth = 2;
  c.strokeRect(19, 19, 346, 204);

  function oval(x: number, y: number, rx: number, ry: number, color: string) {
    c.fillStyle = color;
    c.beginPath();
    c.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
    c.fill();
  }
  if (winter) {
    c.fillStyle = "#755039";
    c.fillRect(115, 150, 18, 32);
    for (const [y, w] of [[129, 59], [100, 45], [72, 32]]) {
      c.fillStyle = y === 100 ? "#3c7557" : "#2f654d";
      c.beginPath();
      c.moveTo(124, y - 37);
      c.lineTo(124 + w, y + 25);
      c.lineTo(124 - w, y + 25);
      c.fill();
    }
    for (const [x, y, color] of [
      [124, 32, "#daa944"], [103, 104, "#bd4750"], [140, 91, "#f4d180"],
      [152, 136, "#b5434d"], [94, 138, "#eaba62"],
    ] as const) oval(x, y, 7, 7, color);
    for (const [x, y] of [[48, 61], [179, 48], [54, 108], [162, 180], [206, 119]])
      oval(x, y, 3, 3, "#a78461");
  } else {
    c.fillStyle = "#556144";
    c.fillRect(122, 56, 15, 30);
    oval(128, 121, 66, 47, "#ac5935");
    for (const [x, radius, color] of [[99, 35, "#d57e38"], [153, 35, "#df8941"], [126, 32, "#ef9f43"]] as const)
      oval(x, 121, radius, 45, color);
    c.fillStyle = "#543245";
    for (const x of [105, 148]) {
      c.beginPath();
      c.moveTo(x, 99);
      c.lineTo(x - 12, 122);
      c.lineTo(x + 12, 122);
      c.fill();
    }
    c.beginPath();
    c.ellipse(127, 135, 27, 15, 0, 0, Math.PI);
    c.fill();
    c.fillStyle = "#efa344";
    c.fillRect(123, 134, 8, 8);
  }
  c.fillStyle = edge;
  c.fillRect(300, 35, 46, 49);
  c.strokeStyle = winter ? "#f4deb1" : "#ffce70";
  c.lineWidth = 3;
  c.strokeRect(307, 42, 32, 35);
  oval(323, 59, 8, 8, paper);
  c.strokeStyle = winter ? "#a78564" : "#8c533d";
  c.lineWidth = 3;
  for (const [y, x] of [[117, 328], [143, 319], [169, 301]]) {
    c.beginPath();
    c.moveTo(225, y);
    c.lineTo(x, y);
    c.stroke();
  }
  const map = new T.CanvasTexture(canvas);
  map.colorSpace = T.SRGBColorSpace;
  return new T.MeshStandardMaterial({ map, roughness: 0.78 });
}

export function illustratedPostcard(k: ModelKit, parent: T.Group, width: number, season: PostcardSeason) {
  const height = width * 0.63;
  k.box(parent, season === "christmas" ? "#faeacb" : "#ebad52", width, height, 0.034, 0, 0, 0, 0.014);
  const printed = k.surface("seasonal-postcard-" + season, () => postcardInk(season));
  for (const side of [-1, 1]) {
    const face = k.shape(parent, "seasonal-postcard-face", () => new T.PlaneGeometry(1, 1),
      "#f6e7c3", 0, 0, side * 0.018);
    face.rotation.y = side > 0 ? 0 : Math.PI;
    face.scale.set(width * 0.965, height * 0.952, 1);
    face.material = printed;
    face.castShadow = false;
  }
}
