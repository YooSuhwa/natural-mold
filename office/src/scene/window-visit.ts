import { MathUtils, PointLight, Vector3, type Group } from "three";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";
import { actorPoint, faceStation, type LeisureActor } from "./leisure-art";

const ease = MathUtils.smoothstep;
const up = new Vector3(0, 1, 0);
export function windowVisit(room: ReturnType<typeof createRoom>, k: ModelKit, root: Group) {
  const ghost = k.group(root);
  ghost.name = "window-boo";
  k.oval(ghost, "#fff2df", 0.275, 0.32, 0.236, 0, 0.04, 0);
  for (const i of [-1, 0, 1])
    k.oval(ghost, "#fff2df", 0.108, 0.134, 0.16, i * 0.156, -0.147, 0);
  for (const s of [-1, 1]) {
    k.oval(ghost, "#4e304d", 0.033, 0.05, 0.03, s * 0.095, 0.07, 0.211);
    k.oval(ghost, "#f9a695", 0.042, 0.02, 0.016, s * 0.15, 0.008, 0.194);
    k.oval(ghost, "#fff2df", 0.087, 0.133, 0.067, s * 0.267, 0.063, 0).rotation.z = -0.75 * s;
  }
  k.oval(ghost, "#5f405c", 0.037, 0.045, 0.02, 0, 0, 0.23);
  const rain = k.group(root);
  rain.name = "window-droplet";
  const bead = k.oval(rain, "#98d9ff", 0.048, 0.08, 0.048, 0, 0, 0);
  const spray = [0, 1, 2, 3, 4].map(() => k.oval(rain, "#bbe6ff", 0.023, 0.028, 0.023, 0, 0, 0));
  const glow = new PointLight(0xc6ddff, 0, 4);
  glow.position.copy(room.westWindow.point("pane"));
  rain.add(glow);
  const parcel = k.group(root);
  parcel.name = "winter-gift";
  k.box(parcel, "#ab3844", 0.404, 0.292, 0.334, 0, 0, 0, 0.03);
  k.box(parcel, "#db5351", 0.423, 0.075, 0.356, 0, 0.132, 0, 0.02);
  k.box(parcel, "#ffcf6b", 0.065, 0.329, 0.365, 0, 0.016, 0, 0.008);
  k.box(parcel, "#ffcf6b", 0.436, 0.329, 0.062, 0, 0.016, 0, 0.008);
  for (const s of [-1, 1])
    k.oval(parcel, "#ffe093", 0.091, 0.043, 0.056, s * 0.069, 0.207, 0).rotation.z = s * 0.5;
  const reset = () => { parcel.visible = ghost.visible = rain.visible = false; };
  reset();

  function exchange(t: number, a: LeisureActor, b: LeisureActor) {
    const show = ease(t, 4.2, 4.8) * (1 - ease(t, 9.65, 10.3));
    const give = ease(t, 5.1, 6.95), take = ease(t, 7.28, 9.18);
    const axis = b.root.position.clone().sub(a.root.position).normalize();
    const center = a.root.position.clone().lerp(b.root.position, 0.5);
    center.x += 0.40;
    center.y += 0.455 + 0.065 * Math.sin((give + take) * Math.PI);
    const span = 0.207 * show;
    const offer = center.clone().addScaledVector(axis, -span);
    const receive = center.clone().addScaledVector(axis, span);
    const left = actorPoint(a, 0.58, 0.24, 0.19)
      .lerp(actorPoint(a, 0.5, 0.36, 0.56), show).lerp(offer, give);
    const right = actorPoint(b, -0.58, 0.24, 0.19)
      .lerp(actorPoint(b, -0.5, 0.36, 0.56), show).lerp(receive, 1 - take);
    const release = ease(t, 7.32, 8.26);
    left.lerp(actorPoint(a, 0.57, 0.26, 0.19), release);
    right.lerp(actorPoint(b, -0.57, 0.26, 0.19), 1 - ease(t, 5.87, 6.92));
    a.reach?.(null, left, "contact");
    b.reach?.(right, null, "contact");
    a.handPoint?.("right", left);
    b.handPoint?.("left", right);
    parcel.position.copy(left.addScaledVector(axis, span))
      .lerp(right.addScaledVector(axis, -span), ease(t, 6.96, 7.28));
    parcel.quaternion.setFromAxisAngle(up, -Math.atan2(axis.z, axis.x));
    parcel.scale.setScalar(show);
    parcel.visible = show > 0;
    for (const actor of [a, b]) actor.lookAtPoint?.(parcel.position);
  }
  function draw(t: number, actor: LeisureActor, friend?: LeisureActor) {
    reset();
    const sky = room.windowScene;
    const pane = room.westWindow.point("pane");
    const snow = sky === "christmas" || sky === "snow", wet = sky === "rain";
    const startle = sky === "halloween" ? ease(t, 3.65, 3.92) * (1 - ease(t, 4.04, 4.74)) : 0;
    if (sky === "halloween" && t > 2.5 && t < 7.8) {
      ghost.visible = true;
      ghost.scale.setScalar(ease(t, 2.5, 3.7) * (1 - ease(t, 6.4, 7.8)));
      ghost.position.copy(pane).add(new Vector3(0.88, -0.16 + 0.13 * Math.sin(t * 4), 0.84 * Math.sin(t * 1.46)));
      ghost.rotation.set(0, 0.48, 0.22 * Math.cos(t * 4), "YXZ");
    }
    const together = snow && friend;
    const turn = together ? ease(t, 2.85, 4.2) * (1 - ease(t, 10.32, 11.5)) : 0;
    const wave = Math.sin(1.55 * t);
    for (const [i, who] of (friend ? [actor, friend] : [actor]).entries()) {
      const other = i ? actor : friend;
      const target = ghost.visible ? ghost.position.clone() :
        pane.clone().add(new Vector3(0, wet ? 0.25 - ease(t % 4, 0.4, 3.1) : wave * 0.32, snow ? wave * 0.46 : 0));
      if (other) target.lerp(actorPoint(other, 0, 0.61, 0), turn);
      const facing = target.clone();
      if (!other && (wet || sky === "halloween")) {
        const glance = ease(t, 0.65, 1.94) * (1 - ease(t, 7.24, 8.65));
        facing.z += (wet ? 1.56 : 1.08) * glance;
      }
      if (turn) facing.x += 1.04 * turn;
      faceStation(who, facing);
      who.lookAtPoint?.(target);
      who.setHandOccupied?.(true);
      who.compress?.(0.085 * startle);
      who.setExpression?.(startle > 0.1 || (i && turn && t > 4.4 && t < 5.4) ? "surprised" :
        snow || ghost.visible || (wet && t > 3.25 && t < 4.75) ? "happy" : "think");
      const shake = wet ? Math.sin(32 * t) * ease(t, 6.56, 6.85) * (1 - ease(t, 6.92, 7.8)) : 0;
      who.swaySprout?.(0.36 * shake + 0.23 * startle + 0.12 * wave * turn);
      who.setLeisurePose?.(-0.11 * (1 - turn) - 0.13 * startle, 0.04 * shake,
        0.06 * turn * Math.max(0, wave), 0.095 * wave * (1 - turn));
      const lift = ease(t, 1.15 + i * 0.42, 2.38 + i * 0.42) * (1 - (together ? ease(t, 3.4, 4.2) : ease(t, 5, 6))) + startle * 0.69;
      const high = wet ? 0.23 : sky === "halloween" ? 0.21 : 0.67;
      who.reach?.(null, actorPoint(who, 0.57 - 0.14 * lift, 0.24 + lift * high, 0.19 + lift * (wet ? 0.35 : 0.275)));
    }
    if (together && t >= 4.2 && t <= 10.3) exchange(t, actor, friend);
    if (wet) {
      rain.visible = true;
      glow.intensity = 3.8 * ease(t, 5.92, 6.21) * (1 - ease(t, 6.23, 6.71));
      const touch = actor.handPoint?.("right", new Vector3()) ?? pane.clone();
      touch.y += 0.09;
      bead.visible = t > 2.5 && t <= 3.23;
      bead.position.copy(touch).lerp(pane, 1 - ease(t, 2.5, 3.23) ** 2);
      if (bead.visible) actor.lookAtPoint?.(bead.position);
      const u = ease(t, 3.23, 3.72);
      spray.forEach((drop, n) => {
        drop.visible = u > 0 && u < 1;
        drop.position.copy(touch).add(new Vector3(Math.cos(n * 1.26) * u * 0.22,
          0.67 * u * (1 - u), Math.sin(n * 1.26) * u * 0.22));
        drop.scale.set(0.023, 0.028, 0.023).multiplyScalar(1 - u * u);
      });
    }
    return [ghost, rain, parcel].filter(item => item.visible).map(item => item.name);
  }
  return { reset, draw };
}
