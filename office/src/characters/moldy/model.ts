import * as T from "three";
import type { OfficeSkin } from "../../scene/office-skin";
import { ModelKit } from "../../scene/model";
import { bodyGeometry, mouthHeight, paintFace, radiusAt } from "./surface";
import { createJellyHand, createJellySkin, REST_PALM, SHOULDER_Y } from "./jelly-hand";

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
    hand.update(new T.Vector3(side * REST_PALM.x, REST_PALM.y, REST_PALM.z));
    return hand;
  });
  const wardrobe = createWardrobe(kit, body);
  wardrobe.apply(initial);
  let head = initial.head;
  let season: OfficeSkin = "default";
  let witchHat: T.Group | undefined;
  let santaHat: T.Group | undefined;
  function updateHolidayHat() {
    const halloween = season === "halloween" && head === "none";
    if (halloween && !witchHat) {
      witchHat = kit.group(body, -0.226, 0.92, 0.018);
      witchHat.name = "office-witch-hat";
      witchHat.userData.officeDecoration = true;
      witchHat.rotation.z = 0.39;
      kit.cylinder(witchHat, "#452953", 0.231, 0.238, 0.035, 0, 0, 0);
      kit.cylinder(witchHat, "#533367", 0.017, 0.155, 0.32, -0.032, 0.16, 0).rotation.z = 0.2;
      kit.cylinder(witchHat, "#df7929", 0.129, 0.151, 0.058, -0.01, 0.055, 0);
      kit.box(witchHat, "#ffd17a", 0.065, 0.053, 0.016, 0, 0.056, 0.141, 0.008);
    }
    if (witchHat) witchHat.visible = halloween;
    const visible = season === "christmas" && head === "none";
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
  const band = hands[1].cuff;
  band.name = "room-team-lead-armband";
  band.visible = false;
  kit.cylinder(band, "#275c43", 0.105, 0.105, 0.12, 0, 0, 0);
  for (const y of [-0.044, 0.044])
    kit.cylinder(band, "#d2ad59", 0.109, 0.109, 0.021, 0, y, 0);
  let blink = false;
  const gaze = new T.Vector3();
  let gazeX = 0, gazeY = 0;
  let lastUpdate = 0;
  let lastPitch = 0, lastRoll = 0, compression = 0;
  const palmCenter = new T.Vector3();
  function shadeHands() {
    for (const [i, hand] of hands.entries()) {
      hand.palmWorld(palmCenter);
      skin.userData[i ? "rightPad" : "leftPad"].copy(body.worldToLocal(palmCenter));
    }
  }
  shadeHands();
  let unwindSip = false;
  let lastFaceUpdate = 0;
  let armProportion = 1;
  function refitHands() {
    for (const arm of hands) arm.repose(root.scale.x);
    wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
    shadeHands();
  }
  function redraw(elapsed: number) {
    paintFace(canvas, tint, blink, expression, elapsed, gazeX, gazeY);
    texture.needsUpdate = true;
    lastFaceUpdate = elapsed;
  }
  return {
    root,
    setHolidayHat(skin: OfficeSkin) {
      season = skin;
      updateHolidayHat();
    },
    setTeamLead(active: boolean) {
      band.visible = active;
      root.userData.officeTeamLead = active;
    },
    setAppearance(appearance: Appearance) {
      wardrobe.apply(appearance);
      head = appearance.head;
      updateHolidayHat();
      if (appearance.tint !== tint) {
        tint = appearance.tint;
        palm.color.set(tint);
        redraw(lastUpdate);
      }
    },
    lookAtPoint(point: T.Vector3 | null) {
      if (point) body.worldToLocal(gaze.copy(point));
      // Quantize the face texture changes so a moving ball needn't upload a
      // full canvas on every frame.
      const x = point ? Math.round(T.MathUtils.clamp(gaze.x, -1, 1) * 3) / 3 : 0;
      const y = point ? Math.round(T.MathUtils.clamp(gaze.y - 0.6, -1, 1) * 3) / 3 : 0;
      if (x === gazeX && y === gazeY) return;
      if (point && lastUpdate >= lastFaceUpdate && lastUpdate - lastFaceUpdate < 0.12) return;
      gazeX = x;
      gazeY = y;
      redraw(lastUpdate);
    },
    swaySprout(angle: number) {
      wardrobe.sway(angle);
      if (witchHat) witchHat.rotation.z = 0.39 + angle * 0.32;
      if (santaHat) santaHat.rotation.z = 0.41 + angle * 0.35;
    },
    setExpression(next: Expression) {
      if (next !== expression) {
        expression = next;
        redraw(lastUpdate);
      }
    },
    compress(amount: number) {
      compression = T.MathUtils.clamp(amount, 0, 0.09);
    },
    setLeisurePose(pitch: number, roll: number, bob: number, yaw: number, lean = 0) {
      const turn = posture.rotation;
      const changed = turn.x !== pitch || turn.y !== yaw || turn.z !== roll;
      posture.rotation.set(pitch, yaw, roll, "YXZ");
      posture.position.y = bob;
      posture.position.x = Math.sin(yaw) * lean;
      posture.position.z = Math.cos(yaw) * lean;
      poseOrigin.copy(posture.position);
      // The arm mesh owns its matrix. Invalidate even on a uniform body:
      // a grip may be queried before the renderer updates descendants.
      for (const arm of hands) arm.mesh.matrixWorldNeedsUpdate = true;
      if (changed && root.scale.y !== root.scale.x) refitHands();
    },
    bodyPoint(out: T.Vector3) {
      return body.localToWorld(out);
    },
    handPoint(side: "left" | "right", out: T.Vector3) {
      return hands[side === "left" ? 0 : 1].tipWorld(out);
    },
    // Measure the rendered pad against the underside of an upright prop.
    // Fade out samples beyond its edges so contact stays continuous on a turn.
    palmHeight(side: "left" | "right", base: T.Vector3, width: number, depth: number) {
      const arm = hands[side === "left" ? 0 : 1].mesh;
      const points = arm.geometry.getAttribute("position");
      arm.updateWorldMatrix(true, false);
      let height = -Infinity;
      for (let i = points.count >> 1; i < points.count; i++) {
        wanted.fromBufferAttribute(points, i).applyMatrix4(arm.matrixWorld).sub(base);
        const edge = Math.max(0, Math.abs(wanted.x) - width / 2, Math.abs(wanted.z) - depth / 2);
        height = Math.max(height, wanted.y - edge * 4);
      }
      return height;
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
      contact?: "contact" | "typing",
      cradle?: readonly [number, number],
    ) {
      posture.position.copy(poseOrigin);
      const targets = [button, cup];
      if (contact === "contact") {
        for (let pass = 0; pass < 12; pass++) {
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
          : new T.Vector3((i ? 1 : -1) * REST_PALM.x, REST_PALM.y, REST_PALM.z);
        arm.update(tip, root.scale.x, contact === "typing", cradle?.[i] ?? 0);
        if (i === 1) {
          wardrobe.moveHand(body.worldToLocal(arm.tipWorld(wanted)));
        }
      }
      shadeHands();
    },
    update(elapsed: number) {
      const lag: T.Vector2 = skin.userData.gelLag;
      const step = elapsed - lastUpdate;
      if (step > 0 && step < 0.1) {
        lag.multiplyScalar(Math.exp(-step * 7));
        lag.x += (posture.rotation.z - lastRoll) * 0.45;
        lag.y -= (posture.rotation.x - lastPitch) * 0.45;
        lag.clampLength(0, 0.14);
      } else lag.set(0, 0);
      lastRoll = posture.rotation.z;
      lastPitch = posture.rotation.x;
      if (unwindSip) {
        const dt =
          elapsed > lastUpdate ? Math.min(0.05, elapsed - lastUpdate) : 1 / 60;
        body.rotation.y = Math.max(0, body.rotation.y - 5 * dt);
        unwindSip = body.rotation.y > 0;
        if (root.scale.y !== root.scale.x) refitHands();
      }
      lastUpdate = elapsed;
      body.scale.y = 1 - compression + Math.sin(elapsed * 2.1) * 0.014;
      // Cancel breathing scale about the shoulder, not the floor.
      for (const arm of hands) {
        arm.mount.scale.y = 1 / body.scale.y;
        arm.mount.position.y = SHOULDER_Y * (1 - arm.mount.scale.y);
        arm.mesh.matrixWorldNeedsUpdate = true;
      }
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
