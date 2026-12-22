import { Group, Matrix4, Mesh, Vector3 } from "three";
import { afterEach, expect, it, vi } from "vitest";
import { appearanceOptions } from "@moldy/room-client/appearance";
import { createEmployee } from "../characters/moldy";
import { ARM_ROWS, ARM_SIDES } from "../characters/moldy";
import { bodyDimensions } from "../characters/moldy";
import { deskFixture } from "./fixtures";
import { ModelKit } from "./model";
import { deskReaction, foldedReport, type Reaction } from "./desk-reactions";
import { saveManner, type Manner } from "../manner";
import { applyRoomWorkPose, clearRoomWorkPose } from "./room-work-pose";

afterEach(() => vi.unstubAllGlobals());

it("keeps typing hands above the desktop on all four seated bodies and releases the hands on departure", () => {
  const brush = new Proxy(
    {},
    {
      get: (_, name) =>
        name === "createLinearGradient" || name === "createRadialGradient"
          ? () => ({ addColorStop() {} })
          : () => {},
    },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ getContext: () => brush }),
  });
  const kit = new ModelKit(),
    room = new Group();
  const station = new Group();
  room.add(station);
  station.position.set(-3.7, 0.08, 1.65);
  const desk = deskFixture(station);
  const actor = createEmployee(kit, room, "worker");
  actor.root.position.copy(desk.point("seat"));
  const arms: Mesh[] = [];
  actor.root.traverse((part) => {
    if (part instanceof Mesh && part.userData.character === "worker")
      arms.push(part);
  });
  expect(arms).toHaveLength(2);
  const p = new Vector3(),
    transform = new Matrix4();
  const toDesk = new Matrix4().copy(station.matrixWorld).invert();
  for (const shape of appearanceOptions.shape) {
    const { widthScale, heightScale } = bodyDimensions(shape);
    actor.root.scale.set(widthScale, heightScale, widthScale);
    let front = -Infinity;
    let minimum = Infinity,
      key = Infinity;
    for (let frame = 0; frame < 16; frame++) {
      const seconds = frame / 12;
      actor.update(seconds);
      applyRoomWorkPose(actor, "running", seconds, desk, frame > 0 && frame < 15 ? frame / 15 : null);
      actor.root.updateWorldMatrix(true, true);
      const body = actor.root.getObjectByProperty("type", "Mesh") as Mesh;
      transform.multiplyMatrices(toDesk, body.matrixWorld);
      const vertices = body.geometry.getAttribute("position");
      for (let i = 0; i < vertices.count; i++) {
        p.fromBufferAttribute(vertices, i).applyMatrix4(transform);
        if (p.y >= 1 && p.y <= 1.2) front = Math.max(front, p.z);
      }
      for (const arm of arms) {
        transform.multiplyMatrices(toDesk, arm.matrixWorld);
        const points = arm.geometry.getAttribute("position");
        for (let i = 0; i < points.count; i++) {
          p.fromBufferAttribute(points, i).applyMatrix4(transform);
          if (Math.abs(p.x + 0.08) < 0.28 && Math.abs(p.z + 0.41) < 0.105)
            key = Math.min(key, p.y);
          if (Math.abs(p.x) < 1.25 && Math.abs(p.z) < 0.59)
            minimum = Math.min(minimum, p.y);
        }
      }
    }
    expect(Number.isFinite(front), shape).toBe(true);
    expect(front, shape).toBeLessThan(-0.59);
    expect(minimum, shape).toBeGreaterThan(1.2);
    expect(key, shape).toBeGreaterThanOrEqual(1.266);
    expect(key, shape).toBeLessThan(1.28);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(false);
    applyRoomWorkPose(actor, "queued", 2, desk);
    actor.update(2);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(true);
    const rest = actor.handPoint("left", new Vector3()).clone();
    for (const arm of arms) {
      const vertices = arm.geometry.getAttribute("position");
      const point = (i: number) => arm.parent!.worldToLocal(
        arm.localToWorld(new Vector3().fromBufferAttribute(vertices, i)),
      );
      const tip = point(vertices.count - 1);
      expect(Math.abs(tip.x), shape).toBeLessThan(0.5);
      expect(tip.z, shape).toBeGreaterThan(0.43);
      const middle = 1 + (ARM_ROWS / 2 - 1) * ARM_SIDES;
      const elbow = point(middle).lerp(point(middle + ARM_SIDES / 2), 0.5);
      expect(elbow.y, shape).toBeLessThan(point(0).y);
    }
    applyRoomWorkPose(actor, "waiting", 2, desk);
    expect(
      actor.handPoint("left", new Vector3()).distanceTo(rest),
    ).toBeGreaterThan(0.15);
    actor.setLeisurePose(0.4, 0.12, 0, 0.35);
    for (const arm of arms) {
      const vertices = arm.geometry.getAttribute("position");
      const base = arm.localToWorld(new Vector3().fromBufferAttribute(vertices, 0));
      const tip = arm.localToWorld(new Vector3().fromBufferAttribute(vertices, vertices.count - 1));
      const shoulder = arm.parent!.worldToLocal(base.clone());
      expect(shoulder.y, shape).toBeLessThan(0.46);
      expect(base.distanceTo(tip) / widthScale, shape).toBeLessThan(0.70);
      expect(tip.distanceTo(actor.handPoint(arm === arms[0] ? "left" : "right", p))).toBeLessThan(1e-6);
    }
    clearRoomWorkPose(actor);
    expect(actor.root.getObjectByName("wardrobe-hand")!.visible).toBe(true);
  }
  actor.dispose();
  kit.dispose();
});

it("keeps the paper above the desk and both arm anchors fixed across desk reactions and habits", () => {
  const paint = new Proxy({}, { get: (_, key) => key === "createLinearGradient" || key === "createRadialGradient"
    ? () => ({ addColorStop() {} }) : () => {} });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => paint }) });
  const k = new ModelKit(), room = new Group(), desk = new Group();
  room.add(desk);
  const report = foldedReport(k, desk);
  const worker = createEmployee(k, room, "habits");
  const arms: Mesh[] = [];
  worker.root.traverse(node => {
    if (node instanceof Mesh && node.userData.character === "habits") arms.push(node);
  });
  const reactions: Reaction[] = ["habit", "approved", "answered", "completed", "rejected",
    "failed", "canceled", "welcome", "startled", "wake"];
  try {
    expect(arms.length).toBe(2);
    expect(report.file.visible).toBe(false);
    for (const p of [0, 0.24, 0.45, 0.75, 1]) {
      report.open(p, true);
      report.file.traverse(child => {
        if (!(child instanceof Mesh)) return;
        const v = child.geometry.getAttribute("position");
        let floor = Infinity;
        for (let n = 0; n < v.count; n++)
          floor = Math.min(floor, child.localToWorld(new Vector3().fromBufferAttribute(v, n)).y);
        expect(floor).toBeGreaterThan(1.26);
      });
    }
    for (const style of ["tidy", "bouncy", "thoughtful", "sleepy", "social", "off"] as const) {
      saveManner("habits", style);
      for (const shape of appearanceOptions.shape) {
        const { widthScale: w, heightScale: h } = bodyDimensions(shape);
        worker.root.scale.set(w, h, w);
        for (const cue of reactions) for (const phase of [0, 0.25, 0.5, 0.75, 1]) {
          worker.update(phase);
          deskReaction(worker, "habits", cue, phase, new Vector3(3, 1, -1));
          for (const arm of arms) {
            const joint = arm.parent!.parent!.worldToLocal(arm.getWorldPosition(new Vector3()));
            expect(joint.distanceTo(new Vector3(arm === arms[0] ? -0.34 : 0.34, 0.44, 0.276))).toBeLessThan(1e-6);
            const scale = arm.getWorldScale(new Vector3());
            expect(scale.distanceTo(new Vector3(w, w, w))).toBeLessThan(1e-5);
          }
        }
      }
    }
  } finally {
    worker.dispose();
    k.dispose();
  }
});

function steadyWorker(manner: Manner) {
  const brush = new Proxy({}, {
    get: (_, name) => name === "createLinearGradient" || name === "createRadialGradient"
      ? () => ({ addColorStop() {} }) : () => {},
  });
  vi.stubGlobal("document", { createElement: () => ({ getContext: () => brush }) });
  const kit = new ModelKit(), room = new Group(), station = new Group();
  room.add(station);
  station.position.set(-3.7, 0.08, 1.65);
  const desk = deskFixture(station);
  const actor = createEmployee(kit, room, "steady");
  actor.root.position.copy(desk.point("seat"));
  saveManner("steady", manner);
  const arms: Mesh[] = [];
  actor.root.traverse((part) => {
    if (part instanceof Mesh && part.userData.character === "steady") arms.push(part);
  });
  const palms = () => arms.map((arm) => {
    const position = arm.geometry.getAttribute("position");
    return new Vector3().fromBufferAttribute(position, position.count - 1)
      .applyMatrix4(arm.matrix).applyMatrix4(arm.parent!.matrix);
  });
  return { actor, desk, palms, dispose() { actor.dispose(); kit.dispose(); } };
}

it("carries the hands between work states and into the finishing reaction without a jump", () => {
  const { actor, desk, palms, dispose } = steadyWorker("bouncy");
  try {
    for (const shape of appearanceOptions.shape) {
      const { widthScale, heightScale } = bodyDimensions(shape);
      actor.root.scale.set(widthScale, heightScale, widthScale);
      actor.reach(null, null);
      let seconds = 0;
      actor.update(seconds);
      let prior = palms();
      const step = (pose: () => void, label: string) => {
        seconds += 1 / 60;
        actor.update(seconds);
        pose();
        const now = palms();
        now.forEach((palm, i) => expect(palm.distanceTo(prior[i]), `${shape} ${label}`).toBeLessThan(0.1));
        prior = now;
      };
      for (const state of ["queued", "running", "waiting", "running"] as const)
        for (let frame = 0; frame < 45; frame++)
          step(() => applyRoomWorkPose(actor, state, seconds, desk), state);
      for (let frame = 0; frame < 120; frame++)
        step(() => {
          clearRoomWorkPose(actor);
          deskReaction(actor, "steady", "completed", frame / 119);
        }, "completed");
    }
  } finally {
    dispose();
  }
});

it("raises the greeting hand all the way when a letter arrives", () => {
  const { actor, desk, palms, dispose } = steadyWorker("social");
  try {
    let highest = 0;
    actor.update(0);
    for (let frame = 1; frame <= 77; frame++) {
      actor.update(frame / 60);
      applyRoomWorkPose(actor, "idle", frame / 60, desk, frame / 60 / 1.28);
      highest = Math.max(highest, palms()[0].y);
    }
    expect(highest).toBeGreaterThan(0.77);
    expect(palms()[0].y).toBeLessThan(0.2);
  } finally {
    dispose();
  }
});
