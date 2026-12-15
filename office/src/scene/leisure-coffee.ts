import { REST_PALM } from "../characters/moldy/jelly-hand";
import { mannerFor } from "../manner";
import * as T from "three";
import type { createRoom } from "./room";
import type { ModelKit } from "./model";
import {
  actorPoint,
  fitHeldProp,
  handError,
  type Contact,
  type LeisureActor,
  type LeisureMotion,
} from "./leisure-art";

export function coffeeArt(
  room: ReturnType<typeof createRoom>,
  kit: ModelKit,
  root: T.Group,
) {
  const station = room.coffee;
  const docked = station.group.getObjectByName("coffee-cup")!;
  const home = docked.position.clone();
  const stream = kit.cylinder(root, "#73412a", 0.018, 0.014, 1, 0, 0, 0);
  stream.name = "coffee-stream";
  stream.visible = false;
  const vapor = kit.group(docked);
  vapor.name = "coffee-steam";
  vapor.visible = false;
  const mist = kit.surface("coffee-steam", () => new T.MeshStandardMaterial({
    color: "#fff5df", transparent: true, opacity: 0.21, depthWrite: false,
  }));
  for (let i = 0; i < 3; i++) {
    const puff = kit.oval(vapor, "#fff5df", 0.014, 0.046, 0.014, 0, 0, 0);
    puff.material = mist;
    puff.castShadow = false;
  }
  const cups = new Map<number, T.Object3D>();
  const desks = room.workstations.map(
    (station) => station.group.getObjectByName("desk-mug")!,
  );
  const awayFromDesk = new Map<number, boolean>();
  const landing = new Map<number, number>();
  const restHeight = desks.map((mug) => mug.position.y);
  function settle(dt: number, reduced: boolean) {
    for (const [index, elapsed] of landing) {
      const t = reduced ? 1 : Math.min(1, elapsed + dt / 0.28);
      desks[index].position.y = restHeight[index] + 0.085 * (1 - t * t);
      if (t === 1) landing.delete(index);
      else landing.set(index, t);
    }
  }
  function updateDesks(runs: readonly LeisureMotion[]) {
    const owners = new Set(
      runs.filter((run) => run.key === "coffee").map((run) => run.actors[0]),
    );
    for (const [index, wasVisible] of awayFromDesk) {
      if (owners.has(index)) continue;
      desks[index].visible = wasVisible;
      if (wasVisible) landing.set(index, 0);
      awayFromDesk.delete(index);
    }
    for (const index of owners) {
      if (awayFromDesk.has(index)) continue;
      awayFromDesk.set(index, desks[index].visible);
      desks[index].visible = false;
    }
  }
  const handleTurn = new T.Quaternion().setFromAxisAngle(new T.Vector3(0, 1, 0), Math.PI / 2);
  const tiltAxis = new T.Vector3(1, 0, 0);

  function drink(run: LeisureMotion, actor: LeisureActor, friend?: LeisureActor) {
    const brewing = run.step === "brewing";
    const p = run.progress;
    let cup = cups.get(run.id);
    if (!cup) {
      cup = cups.size ? docked.clone(true) : docked;
      root.add(cup);
      cups.set(run.id, cup);
    }
    cup.visible = true;
    cup.position.copy(station.point("cup"));
    cup.quaternion.copy(station.group.getWorldQuaternion(new T.Quaternion()));
    const liquid = cup.getObjectByName("coffee-liquid")!;
    liquid.visible = !brewing || p > 0.1;
    const lift = brewing ? T.MathUtils.smoothstep(p, 0.71, 1) : 1;
    const sip =
      !brewing && run.phase === "using" ? Math.sin(Math.PI * p) ** 2 : 0;
    actor.setHandOccupied?.(true);
    const blow = !brewing && run.phase === "using" && p < 0.17;
    const style = mannerFor(actor.root.userData.employeeId ?? "");
    const wake = style === "sleepy" && !brewing && run.phase === "using" && p > 0.54 && p < 0.72;
    actor.setExpression?.(brewing ? "focus" : blow ? "sleep" : wake ? "surprised" : "happy");
    const forward = brewing ? (1 - lift) * 0.13 : 0;
    const rise = brewing ? (1 - lift) * Math.max(0, 1.37 - actor.root.scale.y) * 0.68 : 0;
    actor.setLeisurePose?.(sip * -0.075 + forward * 0.25, 0, rise, 0, forward);
    const facing = actor.root.getWorldQuaternion(new T.Quaternion());
    const carryBasis = facing
      .clone()
      .multiply(new T.Quaternion().setFromAxisAngle(tiltAxis, -0.47 * sip));
    carryBasis.multiply(handleTurn);
    cup.quaternion.slerp(carryBasis, lift);
    const carried = actorPoint(actor, 0.56, 0.48, 0.40);
    const mouth =
      actor.mouthPoint?.(new T.Vector3()) ?? actorPoint(actor, 0, 0.65, 0.45);
    const rimOffset = cup
      .getObjectByName("coffee-rim")!
      .position.clone()
      .applyQuaternion(carryBasis);
    carried.lerp(mouth.sub(rimOffset), sip);
    carried.addScaledVector(new T.Vector3(0, 0, 1).applyQuaternion(facing), 0.72 * sip * (1 - sip));
    cup.position.lerp(carried, lift);
    const handle = cup.getObjectByName("coffee-grip")!;
    if (!brewing || p >= 0.71) fitHeldProp(actor, [{ side: "right", node: handle }], cup);
    actor.lookAtPoint?.(cup.getWorldPosition(new T.Vector3()));
    const steam = cup.getObjectByName("coffee-steam")!;
    steam.visible = brewing ? p > 0.68 : sip < 0.42;
    if (steam.visible) steam.children.forEach((puff, i) => {
      const t = (run.seconds * 1.65 + i / 3) % 1;
      puff.position.set(0.026 * Math.sin(t * 6 + i) + (blow ? 0.13 * t : 0),
        0.14 + t * 0.25, 0.02 * (i - 1));
      const size = Math.sin(t * Math.PI);
      puff.scale.set(0.018, 0.046, 0.018).multiplyScalar(size);
    });
    liquid.position.y =
      0.103 -
      (brewing ? 1 - T.MathUtils.smoothstep(p, 0, 0.7) : 0.35 * sip) * 0.045;

    const flowing = brewing && p >= 0.08 && p < 0.7;
    if (brewing) {
      stream.visible = flowing;
      if (flowing) {
        const spout = station.point("spout");
        const surface = liquid.getWorldPosition(new T.Vector3());
        stream.position.lerpVectors(spout, surface, 0.5);
        stream.scale.y = spout.distanceTo(surface);
      }
    }
    const grip = handle.getWorldPosition(new T.Vector3());
    const pressing = brewing && p >= 0.08 && p < 0.24;
    const button = station.group
      .getObjectByName("coffee-switch")!
      .getWorldPosition(new T.Vector3());
    const push = T.MathUtils.smoothstep(p, 0, 0.08) * (1 - T.MathUtils.smoothstep(p, 0.24, 0.39));
    let left = brewing && push > 0
      ? button.clone().lerp(actorPoint(actor, -REST_PALM.x, REST_PALM.y, REST_PALM.z), 1 - push)
      : null;
    if (friend && !brewing && run.phase === "using" && p > 0.71 && style !== "off") {
      const phase = (p - 0.71) / 0.29;
      const lift = Math.sin(phase * Math.PI);
      const sway = Math.sin(phase * Math.PI * (style === "social" ? 5 : 3));
      left = actorPoint(actor, -0.58 + 0.1 * lift * sway, 0.24 + 0.57 * lift, 0.19 + 0.11 * lift);
      actor.lookAtPoint?.(actorPoint(friend, 0, 0.56, 0));
      actor.swaySprout?.(0.17 * sway * lift);
    }
    const pickup = brewing ? T.MathUtils.smoothstep(p, 0.51, 0.7) : 1;
    const right = pickup === 1 ? grip : pickup > 0
      ? actorPoint(actor, REST_PALM.x, REST_PALM.y, REST_PALM.z).lerp(grip, pickup)
      : null;
    actor.reach?.(left, right, brewing ? "contact" : undefined);
    const contacts: Contact[] = [];
    if (pickup === 1)
      contacts.push({
        actor: run.actors[0],
        side: "right",
        error: handError(actor, "right", grip),
      });
    if (pressing)
      contacts.push({
        actor: run.actors[0],
        side: "left",
        error: handError(actor, "left", button),
      });
    return {
      props: flowing ? ["coffee-cup", stream.name] : ["coffee-cup"],
      contacts,
    };
  }

  function reset(id: number) {
    const cup = cups.get(id);
    if (!cup) return;
    cups.delete(id);
    if (cup === docked) {
      station.group.add(docked);
      vapor.visible = false;
      docked.position.copy(home);
      docked.quaternion.identity();
      docked.getObjectByName("coffee-liquid")!.visible = true;
      docked.getObjectByName("coffee-liquid")!.position.y = 0.103;
    } else cup.removeFromParent();
    docked.visible = cups.size === 0 || [...cups.values()].includes(docked);
    stream.visible = false;
  }
  return { draw: drink, reset, updateDesks, settle };
}
