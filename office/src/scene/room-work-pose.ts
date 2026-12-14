import { REST_PALM } from "../characters/moldy/jelly-hand";
import { Vector3 } from "three";
import type { createEmployee } from "../characters/moldy/model";
import { mannerFor } from "../manner";
import { workKeyboard, type deskFixture } from "./fixtures";

type Employee = ReturnType<typeof createEmployee>;
type Desk = ReturnType<typeof deskFixture>;
type Work = "unknown" | "idle" | "queued" | "running" | "waiting";

const lastPose = new WeakMap<Employee, { state: Work; frame: number }>();
const left = new Vector3(),
  right = new Vector3();

export function applyRoomWorkPose(
  actor: Employee,
  state: Work,
  elapsed: number,
  desk: Desk,
  arrival: number | null = null,
) {
  if (state === "unknown" || (state === "idle" && arrival === null)) {
    clearRoomWorkPose(actor);
    return;
  }

  const frame = Math.floor(elapsed * 12);
  const previous = lastPose.get(actor);
  if (previous?.state === state && previous.frame === frame) return;
  if (previous?.state !== state) {
    actor.setExpression(
      state === "running" ? "focus" : state === "waiting" ? "think" : "neutral",
    );
    actor.setHandOccupied(state === "running");
    if (state !== "running") actor.lookAtPoint(null);
  }
  if (previous) {
    previous.state = state;
    previous.frame = frame;
  } else lastPose.set(actor, { state, frame });

  const seconds = frame / 12;
  const glance = arrival === null ? 0 : Math.sin(arrival * Math.PI);
  const nod = Math.sin(Math.PI * Math.max(0, Math.min(1, ((arrival ?? 0) - 0.25) * 2)));
  actor.swaySprout(0.22 * Math.sin(2 * Math.PI * (arrival ?? 0)) * glance);
  if (state === "idle") {
    const style = mannerFor(actor.root.userData.employeeId);
    const friendly = style === "social" || style === "bouncy";
    const greeting = Math.sin(Math.PI * Math.min(1, (arrival ?? 0) * 1.9)) ** 2;
    const delayed = style === "sleepy" ? nod : glance;
    actor.setExpression(style === "sleepy" && greeting > 0.5 ? "surprised" :
      friendly && nod > 0.45 ? "happy" : style === "thoughtful" && glance > 0.4 ? "think" : "neutral");
    actor.setLeisurePose(0.11 * nod, (style === "thoughtful" ? -0.13 : -0.04) * delayed,
      style === "bouncy" ? 0.085 * greeting : -0.018 * nod, 0.24 * delayed);
    // Acknowledge the carrier with the free hand before looking at the seal.
    if (friendly) {
      left.set(-REST_PALM.x, REST_PALM.y, REST_PALM.z);
      actor.bodyPoint(left.lerp(right.set(-0.585, 0.78, 0.315), greeting));
      actor.reach(left, null);
    } else actor.reach(null, null);
  } else if (state === "running") {
    const tap = Math.sin(seconds * 8);
    const width = actor.root.scale.x;
    // The desk edge is 0.88 units from the seat. Reserve clearance for
    // the forward tilt and let the palms cover the last part of the reach.
    const lean = Math.min(0.2, 0.82 / width - 0.52);
    actor.setLeisurePose(actor.root.scale.y < 1.2 ? 0.018 : 0.085, -0.012, 0, -0.07, lean);
    // The lowest point of the curved pad sits below the center of its tip.
    const keyHeight = (actor.root.scale.y < 1.2 ? 1.348 : 1.344) + 0.02 * (width - 1.32) + 0.32 * Math.max(0, 1.19 - actor.root.scale.y);
    desk.group.localToWorld(
      left.set(workKeyboard.x - 0.16, keyHeight + 0.06 * Math.max(0, tap), workKeyboard.z),
    );
    desk.group.localToWorld(
      right.set(workKeyboard.x + 0.16, keyHeight + 0.06 * Math.max(0, -tap), workKeyboard.z - 0.024),
    );
    actor.reach(left, right, "typing");
  } else if (state === "queued") {
    actor.setLeisurePose(
      0.11,
      0.018,
      0,
      0.13 + 0.055 * Math.sin(seconds * 1.4),
    );
    actor.reach(null, null);
  } else {
    actor.setLeisurePose(-0.07, -0.042, 0, -0.2);
    actor.bodyPoint(left.set(-0.22, 0.38, 0.55));
    actor.reach(left, null);
  }
  // Keep both hands at the keyboard while glancing from the display to the letter.
  if (state === "running") {
    const gaze = desk.group.localToWorld(left.set(-0.52, 1.72, 0.24));
    if (arrival !== null) gaze.lerp(desk.point("delivery"), glance);
    actor.lookAtPoint(gaze);
  } else {
    if (arrival !== null) {
      const envelope = desk.point("delivery");
      envelope.y += 1.48 * Math.max(0, 1 - arrival * 2.1);
      actor.lookAtPoint(envelope);
    } else actor.lookAtPoint(null);
  }
}

export function clearRoomWorkPose(actor: Employee) {
  if (!lastPose.delete(actor)) return;
  actor.setLeisurePose(0, 0, 0, 0);
  actor.reach(null, null);
  actor.swaySprout(0);
  actor.setHandOccupied(false);
  actor.lookAtPoint(null);
  actor.setExpression("neutral");
}
