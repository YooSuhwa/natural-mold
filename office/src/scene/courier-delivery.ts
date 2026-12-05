import { Euler, Group, MathUtils, Quaternion, Vector3 } from "three";
import type { pigeon } from "./courier";

interface Notice {
  key: string;
  target: Vector3;
}
type Phase = "idle" | "pickup" | "pointing" | "returning";

const take = 0.65;
const point = 1.3;
const lower = 1.95;
const put = 2.6;
const end = 3.2;
const ease = MathUtils.smoothstep;

/** The authorized reader supplies cues. This controller only moves the physical letter. */
export function courierDelivery(bird: ReturnType<typeof pigeon>, mail: Group) {
  const perch = bird.rig.parent!;
  const rest = bird.rig.position.clone();
  const restRotation = bird.rig.quaternion.clone();
  const counter = mail.parent!;
  const paperAt = mail.position.clone();
  const paperRotation = mail.quaternion.clone();
  const corner = new Vector3(-0.17, 0.135, 0.019);
  const deskCorner = new Vector3();
  const pickupAt = new Vector3();
  const pickupRotation = new Quaternion();
  const aimRotation = new Quaternion();
  const flatInBeak = new Quaternion();
  const uprightInBeak = new Quaternion().setFromEuler(
    new Euler(0.1, 0.56, -0.18),
  );
  const scratch = new Vector3();
  const angles = new Euler(0, 0, 0, "YXZ");
  let pending: Notice[] = [];
  let active: string | null = null;
  let seconds = 0;
  let started = 0;
  let phase: Phase = "idle";

  function putBack() {
    if (mail.parent !== counter) counter.add(mail);
    mail.position.copy(paperAt);
    mail.quaternion.copy(paperRotation);
  }
  function restPose() {
    putBack();
    bird.rig.position.copy(rest);
    bird.rig.quaternion.copy(restRotation);
    bird.spread(0);
    phase = "idle";
    active = null;
    seconds = 0;
  }
  function begin(notice: Notice) {
    started++;
    active = notice.key;
    phase = "pickup";
    bird.sampleLetter.visible = false;
    bird.tick(0);
    deskCorner.copy(corner);
    perch.worldToLocal(mail.localToWorld(deskCorner));
    const yaw = Math.atan2(deskCorner.x - rest.x, deskCorner.z - rest.z);
    pickupRotation.setFromEuler(angles.set(1.28, yaw, 0));
    bird.rig.quaternion.copy(pickupRotation);
    const billAt = perch.worldToLocal(bird.beak.getWorldPosition(scratch));
    pickupAt.copy(rest).add(deskCorner).sub(billAt);
    bird.rig.quaternion.copy(restRotation);
    const desk = perch.worldToLocal(scratch.copy(notice.target));
    // The extended right wing points along the bird's local +X axis.
    const facing = Math.atan2(desk.x - rest.x, desk.z - rest.z) - Math.PI / 2;
    aimRotation.setFromEuler(angles.set(-0.09, facing, -0.065));
  }
  function dip(progress: number) {
    bird.rig.position.lerpVectors(rest, pickupAt, progress);
    bird.rig.position.y += Math.sin(Math.PI * progress) * 0.09;
    bird.rig.quaternion.slerpQuaternions(
      restRotation,
      pickupRotation,
      progress,
    );
  }
  function collect() {
    dip(1);
    bird.beak.attach(mail);
    flatInBeak.copy(mail.quaternion);
  }
  function present(progress: number) {
    bird.rig.position.lerpVectors(pickupAt, rest, progress);
    bird.rig.position.y += Math.sin(Math.PI * progress) * 0.18;
    bird.rig.quaternion.slerpQuaternions(pickupRotation, aimRotation, progress);
    bird.spread(progress);
    mail.quaternion.slerpQuaternions(flatInBeak, uprightInBeak, progress);
    mail.position.copy(corner).applyQuaternion(mail.quaternion).negate();
  }
  return {
    dispatch(key: string, target: Vector3) {
      if (key === active || pending.some((item) => item.key === key)) return;
      const notice = { key, target: target.clone() };
      if (active) pending.push(notice);
      else begin(notice);
    },
    retainDeliveries(authorized: ReadonlySet<string>) {
      // The demo outfit includes a sample letter. In live rooms only the
      // envelope on the counter participates in assignment delivery.
      bird.sampleLetter.visible = false;
      pending = pending.filter((item) => authorized.has(item.key));
      if (active && !authorized.has(active)) restPose();
    },
    tick(elapsed: number, dt = 0) {
      if (!active && pending.length && dt > 0) begin(pending.shift()!);
      if (!active) return bird.tick(elapsed);
      if (dt <= 0) return;
      const previous = seconds;
      seconds += dt;
      if (seconds < take) {
        dip(ease(seconds, 0, take));
        return;
      }
      if (previous < take) collect();
      if (seconds < put) {
        phase = seconds < lower ? "pointing" : "returning";
        const progress =
          ease(seconds, take, point) * (1 - ease(seconds, lower, put));
        present(progress);
        return;
      }
      phase = "returning";
      if (previous < put) {
        present(0);
        putBack();
      }
      if (seconds < end) dip(1 - ease(seconds, put, end));
      else restPose();
    },
    courierState() {
      return {
        active,
        pending: pending.map((item) => item.key),
        phase,
        started,
        mailAtBeak: mail.parent === bird.beak,
      };
    },
  };
}
