import { Vector3 } from "three";
import type { createEmployee } from "../characters/moldy/model";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";

type Employee = ReturnType<typeof createEmployee>;
export type ApprovalPose = "raised" | "walking" | "queued";

export function approvalPose(kit: ModelKit, room: ReturnType<typeof createRoom>) {
  const clipboard = kit.group(room.root);
  clipboard.name = "approval-clipboard";
  clipboard.visible = false;
  kit.box(clipboard, "#88593c", 0.63, 0.53, 0.078, 0, 0, 0, 0.026);
  kit.box(clipboard, "#fff0d1", 0.52, 0.43, 0.018, 0, -0.012, 0.046, 0.015);
  kit.box(clipboard, "#c29a54", 0.24, 0.1, 0.031, 0, 0.208, 0.06, 0.017);
  for (const y of [0.085, -0.019, -0.116]) {
    kit.box(clipboard, "#62786d", 0.27, 0.017, 0.011, -0.043, y, 0.059, 0);
  }
  const left = new Vector3();
  const right = new Vector3();
  const normal = new Vector3();
  const up = new Vector3();
  const point = new Vector3();
  const scale = new Vector3();
  let last: ApprovalPose | undefined;
  let frame = -1;

  return {
    apply(actor: Employee, state: ApprovalPose | undefined, now: number, reduced: boolean) {
      if (!state) {
        if (last) {
          actor.reach(null, null);
          actor.setHandOccupied(false);
          actor.setExpression("neutral");
          clipboard.visible = false;
          last = undefined;
        }
        return;
      }
      const carrying = state !== "raised";
      if (last !== state) {
        actor.setExpression("think");
        actor.setHandOccupied(carrying);
        clipboard.visible = carrying;
      }
      const nextFrame = Math.floor(now / 70);
      if (frame !== nextFrame || last !== state) {
        if (carrying) {
          actor.bodyPoint(left.set(-0.32, 0.57, 0.56));
          actor.bodyPoint(right.set(0.32, 0.57, 0.56));
          actor.reach(left, right);
        } else {
          const lift = reduced ? 0 : Math.sin(now * 0.005) * 0.045;
          actor.bodyPoint(right.set(0.64, 0.98 + lift, 0.25));
          actor.reach(null, right);
        }
        frame = nextFrame;
      }
      if (carrying) {
        actor.bodyPoint(point.set(0, 0.63, 0.55));
        actor.bodyPoint(normal.set(0, 0.76, 1));
        actor.bodyPoint(up.set(0, 1, 0.58));
        clipboard.up.copy(up.sub(point)).normalize();
        clipboard.position.copy(room.root.worldToLocal(point));
        clipboard.lookAt(normal);
        clipboard.scale.copy(actor.root.getWorldScale(scale));
      }
      last = state;
    },
  };
}
