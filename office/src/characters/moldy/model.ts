import * as T from "three";
import { ModelKit } from "../../scene/model";
import { bodyGeometry, mouthHeight, paintFace, radiusAt } from "./surface";
import { createJellyHand, createJellySkin } from "./jelly-hand";

import {
  defaultAppearance,
  type Appearance,
  type Expression,
} from "@moldy/room-client/appearance";
import { createWardrobe } from "./wardrobe";

export function defaultLook(id: string) {
  const look = defaultAppearance(id);
  return { tint: look.tint, bow: look.neck === "bowtie" };
}

export function createEmployee(
  kit: ModelKit,
  parent: T.Group,
  id: string,
  initial = defaultAppearance(id),
) {
  let tint = initial.tint;
  let expression: Expression = "neutral";
  const root = kit.group(parent);
  root.userData.employeeId = id;
  const posture = kit.group(root);
  const body = kit.group(posture);
  const poseOrigin = new T.Vector3();
  const wanted = new T.Vector3(), limited = new T.Vector3(), adjustment = new T.Vector3();
  const canvas = document.createElement("canvas");
  paintFace(canvas, tint);
  const texture = new T.CanvasTexture(canvas);
  texture.colorSpace = T.SRGBColorSpace;
  const skin = createJellySkin({ map: texture });
  const geometry = bodyGeometry();
  const mesh = new T.Mesh(geometry, skin);
  mesh.castShadow = mesh.receiveShadow = true;
  body.add(mesh);
  const palm = createJellySkin({ color: tint });
  const hands = [-1, 1].map((side) => {
    const hand = createJellyHand(palm, side, id);
    body.add(hand.mount);
    hand.update(new T.Vector3(side * 0.60, 0.24, 0.19));
    return hand;
  });
  const wardrobe = createWardrobe(kit, body);
  wardrobe.apply(initial);
  let head = initial.head;
  let dressedForChristmas = false;
  let santaHat: T.Group | undefined;
  function updateSantaHat() {
    const visible = dressedForChristmas && head === "none";
    if (visible && !santaHat) {
      santaHat = kit.group(body, -0.226, 0.921, 0);
      santaHat.name = "office-santa-hat";
      santaHat.userData.officeDecoration = true;
      santaHat.rotation.z = 0.41;
      kit.oval(santaHat, "#fff0d2", 0.189, 0.061, 0.182, 0, 0, 0);
      kit.cylinder(santaHat, "#ac3645", 0.041, 0.158, 0.239, 0, 0.133, 0);
      kit.oval(santaHat, "#af3847", 0.076, 0.069, 0.067, -0.035, 0.221, 0.019);
      kit.oval(santaHat, "#fff0d2", 0.064, 0.058, 0.06, -0.086, 0.224, 0.023);
    }
    if (santaHat) santaHat.visible = visible;
  }
  const band = kit.group(hands[1].mesh, 0, -0.29, 0);
  band.name = "room-team-lead-armband";
  band.visible = false;
  kit.cylinder(band, "#275c43", 0.124, 0.128, 0.12, 0, 0, 0);
  for (const y of [-0.044, 0.044])
    kit.cylinder(band, "#d2ad59", 0.130, 0.130, 0.021, 0, y, 0);
  let blink = false;
  let lastUpdate = 0;
  let unwindSip = false;
  let lastFaceUpdate = 0;
  let armProportion = 1;
  function refitHands() {
    for (const arm of hands) arm.repose(root.scale.x);
    wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
  }
  function redraw(elapsed: number) {
    paintFace(canvas, tint, blink, expression, elapsed);
    texture.needsUpdate = true;
    lastFaceUpdate = elapsed;
  }
  return {
    root,
    setSantaHat(active: boolean) {
      dressedForChristmas = active;
      updateSantaHat();
    },
    setTeamLead(active: boolean) {
      band.visible = active;
      root.userData.officeTeamLead = active;
    },
    setAppearance(appearance: Appearance) {
      wardrobe.apply(appearance);
      head = appearance.head;
      updateSantaHat();
      if (appearance.tint !== tint) {
        tint = appearance.tint;
        palm.color.set(tint);
        redraw(lastUpdate);
      }
    },
    setExpression(next: Expression) {
      if (next !== expression) {
        expression = next;
        redraw(lastUpdate);
      }
    },
    setLeisurePose(pitch: number, roll: number, bob: number, yaw: number, lean = 0) {
      const turn = posture.rotation;
      const changed = turn.x !== pitch || turn.y !== yaw || turn.z !== roll;
      posture.rotation.set(pitch, yaw, roll, "YXZ");
      posture.position.y = bob;
      posture.position.x = Math.sin(yaw) * lean;
      posture.position.z = Math.cos(yaw) * lean;
      poseOrigin.copy(posture.position);
      if (changed && root.scale.y !== root.scale.x) refitHands();
    },
    bodyPoint(out: T.Vector3) {
      return body.localToWorld(out);
    },
    handPoint(side: "left" | "right", out: T.Vector3) {
      return hands[side === "left" ? 0 : 1].tipWorld(out);
    },
    reachableHandPoint(side: "left" | "right", out: T.Vector3) {
      const arm = hands[side === "left" ? 0 : 1];
      arm.mount.worldToLocal(out);
      arm.limit(out, root.scale.x, out, 0.025);
      return arm.mount.localToWorld(out);
    },
    setHandOccupied(occupied: boolean) {
      wardrobe.setHandOccupied(occupied);
    },
    turnForSip(radians: number | null) {
      unwindSip = radians === null && body.rotation.y > 0;
      if (radians !== null && body.rotation.y !== radians) {
        body.rotation.y = radians;
        if (root.scale.y !== root.scale.x) refitHands();
      }
    },
    mouthPoint(out: T.Vector3) {
      return body.localToWorld(out.set(0, mouthHeight, radiusAt(mouthHeight)));
    },
    reach(
      button: T.Vector3 | null,
      cup: T.Vector3 | null,
      contact?: "contact",
    ) {
      posture.position.copy(poseOrigin);
      const targets = [button, cup];
      if (contact) {
        // For a fixed button or a shared document, shift the torso over the feet.
        // Recompute from the authored pose, so a held button cannot accumulate lean.
        for (let pass = 0; pass < 5; pass++) {
          let settled = true;
          for (const [i, target] of targets.entries()) {
            if (!target) continue;
            const arm = hands[i];
            arm.mount.worldToLocal(wanted.copy(target));
            arm.limit(wanted, root.scale.x, limited);
            arm.mount.localToWorld(limited);
            if (limited.distanceToSquared(target) < 1e-12) continue;
            settled = false;
            adjustment.subVectors(root.worldToLocal(wanted.copy(target)), root.worldToLocal(limited));
            posture.position.add(adjustment).sub(poseOrigin).clampLength(0, 0.32).add(poseOrigin);
          }
          if (settled) break;
        }
      }
      for (const [i, target] of targets.entries()) {
        const arm = hands[i];
        const tip = target
          ? arm.mount.worldToLocal(target.clone())
          : new T.Vector3((i ? 1 : -1) * 0.60, 0.24, 0.19);
        arm.update(tip, root.scale.x);
        if (i === 1) {
          wardrobe.moveHand(body.worldToLocal(arm.tipWorld(wanted)));
        }
      }
    },
    update(elapsed: number) {
      if (unwindSip) {
        const dt =
          elapsed > lastUpdate ? Math.min(0.05, elapsed - lastUpdate) : 1 / 60;
        body.rotation.y = Math.max(0, body.rotation.y - 5 * dt);
        unwindSip = body.rotation.y > 0;
        if (root.scale.y !== root.scale.x) refitHands();
      }
      lastUpdate = elapsed;
      body.scale.y = 1 + Math.sin(elapsed * 2.1) * 0.014;
      for (const arm of hands) arm.mount.scale.y = 1 / body.scale.y;
      const proportion = root.scale.y / root.scale.x;
      if (Math.abs(proportion - armProportion) > 0.0001) {
        refitHands();
        armProportion = proportion;
      }
      const closed = elapsed % 4.1 < 0.12;
      if (
        closed !== blink ||
        (expression === "loading" && elapsed - lastFaceUpdate >= 1 / 12)
      ) {
        blink = closed;
        redraw(elapsed);
      }
    },
    dispose() {
      wardrobe.dispose();
      for (const hand of hands) hand.mesh.geometry.dispose();
      skin.dispose();
      palm.dispose();
      texture.dispose();
      geometry.dispose();
      root.removeFromParent();
    },
  };
}
