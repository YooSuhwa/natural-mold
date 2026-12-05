import * as T from "three";
import type { WaterBreak } from "./water-break";
import type { createRoom } from "./room";

interface Actor {
  root: T.Group;
  reach?(button: T.Vector3 | null, cup: T.Vector3 | null): void;
}

/** One cup and one stream belong to the dispenser, including during an interruption. */
export function waterProps(
  room: ReturnType<typeof createRoom>,
  cast: readonly Actor[],
) {
  const cup = new T.Group();
  const profile = [
    [0, 0],
    [0.095, 0],
    [0.125, 0.22],
    [0.113, 0.22],
    [0.085, 0.02],
    [0, 0.02],
  ];
  const vessel = new T.Mesh(
    new T.LatheGeometry(
      profile.map(([x, y]) => new T.Vector2(x, y)),
      24,
    ),
    new T.MeshStandardMaterial({ color: 0xffe9bd, side: T.DoubleSide }),
  );
  const liquid = new T.Mesh(
    new T.CylinderGeometry(0.103, 0.083, 0.16, 20),
    new T.MeshStandardMaterial({ color: 0x72cbe1 }),
  );
  cup.name = "dispenser-cup";
  cup.add(vessel, liquid);
  cup.visible = false;
  const stream = new T.Mesh(
    new T.CylinderGeometry(0.021, 0.028, 1, 12),
    new T.MeshStandardMaterial({ color: 0x80d9eb }),
  );
  stream.name = "dispenser-stream";
  stream.visible = false;
  room.root.add(cup, stream);
  const nozzle = room.water.point("nozzle"),
    tray = room.water.point("tray"),
    button = room.water.point("button");
  const atTray = new T.Vector3(nozzle.x, tray.y, nozzle.z);
  let last: number | null = null;
  function draw(action: WaterBreak) {
    const index = action.owner;
    if (last !== null && (last !== index || action.phase === "approaching"))
      cast[last].reach?.(null, null);
    cup.visible = index !== null && action.phase !== "approaching";
    stream.visible = cup.visible && action.phase === "filling";
    room.pressWater(stream.visible);
    last = cup.visible ? index : null;
    if (!cup.visible || index === null) return;
    const actor = cast[index];
    cup.position.copy(atTray);
    cup.quaternion.identity();
    if (action.phase === "drinking") {
      const lift = T.MathUtils.smoothstep(action.elapsed, 0, 0.55);
      const mouth = actor.root.localToWorld(new T.Vector3(0.1, 0.46, 0.57));
      cup.position.lerp(mouth, lift);
      cup.rotation.z = -0.44 * lift;
    }
    const fill =
      action.phase === "filling"
        ? Math.min(1, action.elapsed / 2.4)
        : Math.max(0, 1 - action.elapsed / 3.2);
    liquid.scale.y = Math.max(0.015, fill);
    liquid.position.y = 0.02 + 0.08 * liquid.scale.y;
    const top = liquid.position.y + 0.08 * liquid.scale.y + cup.position.y;
    stream.scale.y = nozzle.y - top;
    stream.position.set(nozzle.x, (nozzle.y + top) / 2, nozzle.z);
    const grip = cup.localToWorld(new T.Vector3(-0.09, 0.11, -0.035));
    actor.reach?.(stream.visible ? button : null, grip);
  }
  return {
    draw,
    dispose() {
      room.pressWater(false);
      for (const mesh of [vessel, liquid, stream]) {
        mesh.geometry.dispose();
        mesh.material.dispose();
      }
      cup.removeFromParent();
      stream.removeFromParent();
    },
    status() {
      return {
        cup: cup.visible,
        stream: stream.visible,
        cupCenter: cup.position.toArray(),
        streamCenter: stream.position.toArray(),
      };
    },
  };
}
