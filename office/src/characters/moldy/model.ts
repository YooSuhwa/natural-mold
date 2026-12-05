import * as T from "three";
import { ModelKit } from "../../scene/model";
import { bodyGeometry, mouthHeight, paintFace, radiusAt } from "./surface";
import { createJellyHand, createJellySkin } from "./jelly-hand";

const palette = [
  "#68c9a6",
  "#74b8ca",
  "#a9bd76",
  "#dba877",
  "#b098ce",
  "#efa8ad",
];

export function defaultLook(id: string) {
  let hash = 2166136261;
  for (const letter of id)
    hash = Math.imul(hash ^ letter.charCodeAt(0), 16777619);
  const index = hash >>> 0;
  return {
    tint: palette[index % palette.length],
    bow: (index >>> 8) % 3 === 0,
  };
}

export function createEmployee(kit: ModelKit, parent: T.Group, id: string) {
  const look = defaultLook(id);
  const root = kit.group(parent);
  root.userData.employeeId = id;
  const body = kit.group(root);
  const canvas = document.createElement("canvas");
  paintFace(canvas, look.tint);
  const texture = new T.CanvasTexture(canvas);
  texture.colorSpace = T.SRGBColorSpace;
  const skin = createJellySkin({ map: texture });
  const geometry = bodyGeometry();
  const mesh = new T.Mesh(geometry, skin);
  mesh.castShadow = mesh.receiveShadow = true;
  body.add(mesh);
  const palm = createJellySkin({ color: look.tint });
  const hands = [-1, 1].map((side) => {
    const hand = createJellyHand(palm, side, id);
    hand.update(new T.Vector3(side * 0.56, 0.24, 0.19));
    body.add(hand.mesh);
    return hand;
  });
  kit.cylinder(body, "#73943b", 0.024, 0.026, 0.22, 0, 1.07, 0);
  for (const side of [-1, 1]) {
    kit.oval(
      body,
      side < 0 ? "#6b9c37" : "#92b748",
      0.15,
      0.065,
      0.07,
      side * 0.11,
      1.18,
      0.006,
    ).rotation.z = side * 0.42;
    if (look.bow)
      kit.oval(
        body,
        "#936449",
        0.09,
        0.055,
        0.035,
        side * 0.065,
        0.29,
        0.48,
      ).rotation.z = side * 0.24;
  }
  let blink = false;
  let lastUpdate = 0;
  let unwindSip = false;
  return {
    root,
    turnForSip(radians: number | null) {
      unwindSip = radians === null && body.rotation.y > 0;
      if (radians !== null) body.rotation.y = radians;
    },
    mouthPoint(out: T.Vector3) {
      return body.localToWorld(out.set(0, mouthHeight, radiusAt(mouthHeight)));
    },
    reach(button: T.Vector3 | null, cup: T.Vector3 | null) {
      for (const [i, target] of [button, cup].entries()) {
        const tip = target
          ? body.worldToLocal(target.clone())
          : new T.Vector3((i ? 1 : -1) * 0.56, 0.24, 0.19);
        hands[i].update(tip, target ? 0.55 : 0);
      }
    },
    update(elapsed: number) {
      if (unwindSip) {
        const dt =
          elapsed > lastUpdate ? Math.min(0.05, elapsed - lastUpdate) : 1 / 60;
        body.rotation.y = Math.max(0, body.rotation.y - 5 * dt);
        unwindSip = body.rotation.y > 0;
      }
      lastUpdate = elapsed;
      body.scale.y = 1 + Math.sin(elapsed * 2.1) * 0.014;
      const closed = elapsed % 4.1 < 0.12;
      if (closed !== blink) {
        blink = closed;
        paintFace(canvas, look.tint, closed);
        texture.needsUpdate = true;
      }
    },
    dispose() {
      for (const hand of hands) hand.mesh.geometry.dispose();
      skin.dispose();
      palm.dispose();
      texture.dispose();
      geometry.dispose();
      root.removeFromParent();
    },
  };
}
