import { Vector3 } from "three";
import type { createEmployee } from "../characters/moldy/model";
import { workKeyboard, type deskFixture } from "./fixtures";

type Employee = ReturnType<typeof createEmployee>;
type Desk = ReturnType<typeof deskFixture>;
type Work = "unknown" | "idle" | "queued" | "running" | "waiting";

const lastPose = new WeakMap<Employee, { state: Work; frame: number }>();
const left = new Vector3(),
  right = new Vector3();

/** Apply only while this employee occupies their own desk. Walking and leisure own their hands otherwise. */
export function applyRoomWorkPose(
  actor: Employee,
  state: Work,
  elapsed: number,
  desk: Desk,
) {
  if (state === "unknown" || state === "idle") {
    clearRoomWorkPose(actor);
    return;
  }

  // Keep jelly-hand mesh updates below the render rate. A fixed elapsed time also
  // preserves the pose in reduced-motion mode.
  const frame = Math.floor(elapsed * 12);
  const previous = lastPose.get(actor);
  if (previous?.state === state && previous.frame === frame) return;
  if (previous?.state !== state) {
    actor.setExpression(
      state === "running" ? "focus" : state === "waiting" ? "think" : "neutral",
    );
    actor.setHandOccupied(state === "running");
  }
  if (previous) {
    previous.state = state;
    previous.frame = frame;
  } else lastPose.set(actor, { state, frame });

  const seconds = frame / 12;
  if (state === "running") {
    const tap = Math.sin(seconds * 8);
    // The keycaps in workstation() face the chair on the left of the desktop.
    // The lower edge of the rounded hand, rather than the pole, taps a key.
    actor.setLeisurePose(0.13, -0.012, 0, -0.09, 0.19);
    const { x: width, y: height } = actor.root.scale;
    const keyHeight = 1.37 + 0.155 * (width - 1.32) + 0.045 * (height - 1.32)
      + 0.25 * Math.max(0, width - 1.32)
      + 0.43 * Math.max(0, 1.18 - width);
    desk.group.localToWorld(
      left.set(workKeyboard.x - 0.16, keyHeight + 0.06 * Math.max(0, tap), workKeyboard.z),
    );
    desk.group.localToWorld(
      right.set(workKeyboard.x + 0.16, keyHeight + 0.06 * Math.max(0, -tap), workKeyboard.z - 0.024),
    );
    actor.reach(left, right);
  } else if (state === "queued") {
    // Watch the incoming paperwork with both hands resting beside the chair.
    actor.setLeisurePose(
      0.11,
      0.018,
      0,
      0.13 + 0.055 * Math.sin(seconds * 1.4),
    );
    actor.reach(null, null);
  } else {
    // Pause and glance up from the desk while waiting for someone's response.
    actor.setLeisurePose(-0.07, -0.042, 0, -0.2);
    actor.bodyPoint(left.set(-0.39, 0.46, 0.37));
    actor.reach(left, null);
  }
}

export function clearRoomWorkPose(actor: Employee) {
  if (!lastPose.delete(actor)) return;
  actor.setLeisurePose(0, 0, 0, 0);
  actor.reach(null, null);
  actor.setHandOccupied(false);
  actor.setExpression("neutral");
}
