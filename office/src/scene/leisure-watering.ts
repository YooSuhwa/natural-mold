import { REST_PALM } from "../characters/moldy/jelly-hand";
import * as T from "three";
import {
  actorPoint,
  faceStation,
  fitHeldProp,
  handError,
  type Contact,
  type LeisureActor,
  type LeisureMotion,
} from "./leisure-art";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";

const up = new T.Vector3(0, 1, 0);
const ease = T.MathUtils.smoothstep;

function makeWateringCan(kit: ModelKit, root: T.Group) {
  const can = kit.group(root);
  can.name = "leisure-can";
  const enamel = "#4d897d";
  const copper = "#bd8c57";
  const profile = [
    [0, 0],
    [0.122, 0],
    [0.143, 0.014],
    [0.147, 0.177],
    [0.137, 0.218],
    [0.115, 0.232],
    [0.105, 0.227],
    [0.102, 0.186],
    [0.116, 0.031],
    [0, 0.031],
  ];
  kit.shape(
    can,
    "watering-can-reservoir",
    () =>
      new T.LatheGeometry(
        profile.map(([r, y]) => new T.Vector2(r, y)),
        32,
      ),
    enamel,
    0,
    0,
    0,
  );
  kit.cylinder(can, copper, 0.146, 0.143, 0.013, 0, 0.019, 0);
  const handle = [
    new T.Vector3(0.106, 0.083, -0.083),
    new T.Vector3(0.18, 0.059, -0.135),
    new T.Vector3(0.205, 0.084, -0.14),
    new T.Vector3(0.18, 0.197, -0.113),
    new T.Vector3(0.122, 0.201, -0.071),
  ];
  kit.shape(
    can,
    "watering-can-handle",
    () =>
      new T.TubeGeometry(new T.CatmullRomCurve3(handle), 20, 0.023, 10, false),
    copper,
    0,
    0,
    0,
  );
  const grip = kit.group(can);
  grip.name = "leisure-can-grip";
  grip.position.copy(handle[2]);
  const start = new T.Vector3(0, 0.071, 0.103);
  const end = new T.Vector3(0, 0.392, 0.385);
  const direction = end.clone().sub(start);
  const neck = kit.cylinder(
    can,
    enamel,
    0.026,
    0.052,
    direction.length(),
    0,
    0,
    0,
  );
  neck.position.lerpVectors(start, end, 0.5);
  neck.quaternion.setFromUnitVectors(up, direction.normalize());
  const rose = kit.cylinder(can, copper, 0.061, 0.026, 0.045, 0, 0, 0);
  rose.position.copy(end);
  rose.quaternion.copy(neck.quaternion);
  const spout = kit.group(can);
  spout.name = "leisure-can-spout";
  spout.position.copy(end).addScaledVector(direction, 0.0225);
  const inlet = kit.group(can, 0, 0.231, 0);
  inlet.name = "leisure-can-inlet";
  return { can, grip, spout, inlet };
}

const fillBegin = 0.19;
const fillEnd = 0.8;

export function pouringIntoCan(run: LeisureMotion) {
  return (
    run.key === "plant" &&
    run.phase === "using" &&
    run.step === "filling" &&
    run.progress >= fillBegin &&
    run.progress <= fillEnd
  );
}

export function wateringArt(
  room: ReturnType<typeof createRoom>,
  kit: ModelKit,
  root: T.Group,
) {
  const { can, grip, spout, inlet } = makeWateringCan(kit, root);
  const liquid = kit.cylinder(can, "#799f9e", 0.104, 0.104, 0.004, 0, 0.033, 0);
  liquid.name = "leisure-can-liquid";
  liquid.castShadow = false;
  liquid.material.roughness = 0.24;
  const stream = kit.cylinder(root, "#80c8d2", 0.014, 0.021, 1, 0, 0, 0);
  stream.name = "leisure-can-stream";
  stream.castShadow = false;
  const dock = room.loungePlant.point("dock");
  const soil = room.loungePlant.point("soil");
  const wet = kit.oval(root, "#443228", 0.13, 0.006, 0.1, soil.x, soil.y + 0.004, soil.z);
  wet.castShadow = false;
  const sprig = kit.group(root, soil.x - 0.14, soil.y, soil.z);
  const leaf = kit.oval(sprig, "#97bd57", 0.061, 0.16, 0.034, -0.074, 0.118, -0.04);
  leaf.rotation.z = 0.53;
  leaf.rotation.x = -0.29;
  sprig.visible = false;
  const drops = [-1, 1].map(() => kit.oval(root, "#99d8dd", 0.014, 0.022, 0.014, 0, 0, 0));
  const nozzle = room.water.point("nozzle");
  const tray = room.water.point("tray");
  const switchPoint = room.water.point("button");
  const acrossTray = new T.Quaternion().setFromAxisAngle(up, -Math.PI / 2);
  const dockRotation = new T.Quaternion().setFromAxisAngle(up, -0.72);
  const origin = new T.Vector3(),
    carry = new T.Vector3(),
    target = new T.Vector3();
  const rotation = new T.Quaternion(),
    carryRotation = new T.Quaternion(),
    targetRotation = new T.Quaternion();
  const point = new T.Vector3(),
    offset = new T.Vector3(),
    angles = new T.Euler(0, 0, 0, "YXZ");
  const waterStart = new T.Vector3(),
    waterEnd = new T.Vector3();
  function reset() {
    wet.visible = false;
    drops.forEach((drop) => { drop.visible = false; });
    liquid.visible = false;
    can.position.copy(dock);
    can.quaternion.copy(dockRotation);
    stream.visible = false;
  }
  reset();

  function draw(run: LeisureMotion, actor: LeisureActor) {
    const contacts: Contact[] = [];
    const props: string[] = [];
    actor.setLeisurePose?.(0, 0, 0, 0);
    const operating = run.phase === "using";
    const progress = T.MathUtils.clamp(run.progress, 0, 1);
    if (run.step === "lifting" && !operating) {
      reset();
      return { props, contacts };
    }
    const fillingStep = run.step === "filling";
    let level = 0;
    if (fillingStep && operating) level = ease(progress, fillBegin, fillEnd);
    if (run.step === "watering")
      level = operating ? 1 - ease(progress, 0.25, 0.76) : 1;
    liquid.visible = level > 0;
    liquid.position.y = 0.033 + 0.16 * level;
    if (operating) faceStation(actor, fillingStep ? nozzle : soil);
    actor.root.getWorldQuaternion(carryRotation);
    carry
      .copy(actorPoint(actor, 0.63, 0.34, 0.41))
      .sub(offset.copy(grip.position).applyQuaternion(carryRotation));
    origin.copy(carry);
    rotation.copy(carryRotation);
    let filling = false,
      pouring = false;
    if (operating && run.step === "lifting") {
      const lift = ease(progress, 0.13, 0.94);
      origin.lerpVectors(dock, carry, lift);
      rotation.slerpQuaternions(dockRotation, carryRotation, lift);
    }
    if (operating && run.step === "filling") {
      const align =
        ease(progress, 0, fillBegin) * (1 - ease(progress, fillEnd, 1));
      target.set(nozzle.x, tray.y + 0.006, nozzle.z);
      origin.lerp(target, align);
      targetRotation.copy(carryRotation).multiply(acrossTray);
      rotation.slerp(targetRotation, align);
      filling = pouringIntoCan(run);
    }
    if (operating && run.step === "watering") {
      const tilt = ease(progress, 0, 0.25);
      const dockEase = ease(progress, 0.76, 1);
      const startle = Math.sin(Math.PI * ease(progress, 0.765, 0.885));
      actor.swaySprout?.(0.21 * startle);
      actor.setExpression?.(startle > 0.46 ? "wink" : "happy");
      actor.setLeisurePose?.(0.065 * tilt - 0.08 * startle, -0.045 * tilt, 0.023 * startle, 0.53 * tilt * (1 - dockEase), -0.16 * dockEase);
      if (progress > 0.67) {
        const growth = ease(progress, 0.67, 0.94);
        sprig.scale.setScalar(sprig.visible ? Math.max(sprig.scale.x, growth) : growth);
        sprig.visible = true;
      }
      actor.root.localToWorld(target.set(0.51, 0.38, 0.74));
      target.y = Math.max(target.y, soil.y - 0.085);
      const yaw = Math.atan2(soil.x - target.x, soil.z - target.z);
      const pitch = 0.25;
      offset.subVectors(spout.position, grip.position);
      const spoutYaw = Math.atan2(
        offset.x,
        offset.z * Math.cos(pitch) + offset.y * Math.sin(pitch),
      );
      targetRotation.setFromEuler(angles.set(pitch, yaw - spoutYaw, 0, "YXZ"));
      target.sub(offset.copy(grip.position).applyQuaternion(targetRotation));
      origin.lerp(target, tilt).lerp(dock, dockEase);
      rotation.slerp(targetRotation, tilt).slerp(dockRotation, dockEase);
      pouring = progress >= 0.25 && progress < 0.76;
    }
    can.position.copy(origin);
    can.quaternion.copy(rotation);
    fitHeldProp(actor, [{ side: "right", node: grip }], can);
    props.push(can.name);
    const hand = grip.getWorldPosition(point);
    actor.setHandOccupied?.(true);
    const press = fillingStep && operating
      ? ease(progress, 0, fillBegin) * (1 - ease(progress, fillEnd, 1))
      : 0;
    const left = press ? actorPoint(actor, -REST_PALM.x, REST_PALM.y, REST_PALM.z).lerp(switchPoint, press) : null;
    actor.reach?.(left, hand, press ? "contact" : undefined);
    actor.lookAtPoint?.(fillingStep ? nozzle : soil);
    contacts.push({
      actor: run.actors[0],
      side: "right",
      error: handError(actor, "right", hand),
    });
    if (filling)
      contacts.push({
        actor: run.actors[0],
        side: "left",
        error: handError(actor, "left", switchPoint),
      });
    wet.visible = run.step === "watering" && operating && progress > 0.25;
    wet.scale.set(0.13, 0.006, 0.1).multiplyScalar(ease(progress, 0.25, 0.72));
    drops.forEach((drop, i) => {
      drop.visible = pouring;
      if (!pouring) return;
      const t = (progress * 21 + i * 0.5) % 1;
      drop.position.copy(soil);
      drop.position.x += (i ? -1 : 1) * 0.082 * t;
      drop.position.y += 0.29 * t * (1 - t);
      drop.position.z += 0.05 * t;
    });
    stream.visible = filling || pouring;
    if (stream.visible) {
      if (filling) {
        waterStart.copy(nozzle);
        inlet.getWorldPosition(waterEnd);
      } else {
        spout.getWorldPosition(waterStart);
        waterEnd.copy(soil);
      }
      stream.position.lerpVectors(waterStart, waterEnd, 0.5);
      offset.subVectors(waterEnd, waterStart);
      stream.scale.y = offset.length();
      stream.quaternion.setFromUnitVectors(up, offset.normalize());
      props.push(stream.name);
    }
    return { props, contacts };
  }
  return { draw, reset };
}
