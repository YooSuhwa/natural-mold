import * as T from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MoldyKit } from "../kit";
import { createLoginMotion, FAILURE_HOLD } from "../motion/login";

vi.mock("./surface", async (load) => {
  const real = await load<typeof import("./surface")>();
  return { ...real, paintFace: vi.fn(real.paintFace) };
});

const { paintFace } = await import("./surface");
const { createEmployee } = await import("./model");

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ width: 0, height: 0, getContext: () => paint }),
  });
  vi.mocked(paintFace).mockClear();
});
afterEach(() => vi.unstubAllGlobals());

function face() {
  const last = vi.mocked(paintFace).mock.calls.at(-1)!;
  return { blink: last[2], expression: last[3] };
}

type Employee = ReturnType<typeof createEmployee>;

function handsApart(a: Employee, b: Employee) {
  return (["left", "right"] as const).reduce(
    (sum, side) => sum + a.handPoint(side, new T.Vector3()).distanceTo(b.handPoint(side, new T.Vector3())),
    0,
  );
}

function character(reduced = false) {
  const kit = new MoldyKit();
  let time = 0;
  const scene = new T.Group();
  const moldy = createEmployee(kit, scene, "login-face", undefined, {
    clock: () => time,
    reducedMotion: () => reduced,
  });
  const run = (to: number, each?: () => void) => {
    for (; time < to - 1e-9; ) {
      time = Math.min(to, time + 1 / 60);
      moldy.update(time);
      scene.updateMatrixWorld(true);
      each?.();
    }
  };
  const dispose = () => {
    moldy.dispose();
    kit.dispose();
  };
  return { moldy, run, dispose, now: () => time };
}

describe("login face and reactions", () => {
  it("closes the lids while the eyes are covered and opens them when uncovered", () => {
    const { moldy, run, dispose } = character();
    run(0.5);
    expect(face().blink).toBe(false);
    moldy.setEyesCovered(true);
    run(1.5);
    expect(face().blink).toBe(true);
    moldy.setEyesCovered(false);
    run(2.5);
    expect(face().blink).toBe(false);
    dispose();
  });

  it("shows surprise on a first failure, settles to neutral and stays neutral on a quick retry", () => {
    const { moldy, run, dispose } = character();
    run(0.5);
    moldy.react("failure");
    expect(face().expression).toBe("surprised");
    run(0.5 + FAILURE_HOLD - 0.05);
    expect(face().expression).toBe("surprised");
    run(0.5 + FAILURE_HOLD + 0.05);
    expect(face().expression).toBe("neutral");
    run(2);
    const calls = vi.mocked(paintFace).mock.calls.length;
    moldy.react("failure");
    run(3);
    expect(vi.mocked(paintFace).mock.calls.slice(calls).map((call) => call[3])).not.toContain("surprised");
    run(8);
    moldy.react("failure");
    expect(face().expression).toBe("surprised");
    moldy.react("success");
    expect(face().expression).toBe("happy");
    run(12);
    expect(face().expression).toBe("happy");
    dispose();
  });

  it("hops and raises both hands on success, then comes to rest", () => {
    const { moldy, run, dispose, now } = character();
    run(0.5);
    const point = () => moldy.bodyPoint(new T.Vector3()).y;
    const ground = point();
    const left = new T.Vector3();
    const right = new T.Vector3();
    const still = character();
    const body = moldy.root.children[0].children[0];
    const resting = body.scale.y;
    moldy.react("success");
    let lift = 0;
    let raised = 0;
    let stretch = 0;
    let busyWhileCheering = true;
    run(2.2, () => {
      const time = now();
      if (time > 0.6 && time < 1.75) busyWhileCheering &&= moldy.busy(time);
      stretch = Math.max(stretch, body.scale.y - resting);
      lift = Math.max(lift, point() - ground);
      moldy.handPoint("left", left);
      moldy.handPoint("right", right);
      raised = Math.max(raised, Math.min(left.y, right.y) - ground);
    });
    expect(lift).toBeGreaterThan(0.05);
    expect(raised).toBeGreaterThan(0.7);
    expect(stretch).toBeGreaterThan(0.05);
    expect(busyWhileCheering).toBe(true);
    run(4);
    expect(point() - ground).toBeLessThan(1e-3);
    expect(moldy.busy(4)).toBe(false);
    still.run(4);
    expect(handsApart(moldy, still.moldy)).toBeLessThan(1e-6);
    dispose();
    still.dispose();
  });

  it("does not hop or cheer when motion is reduced", () => {
    const { moldy, run, dispose, now } = character(true);
    run(0.5);
    const ground = moldy.bodyPoint(new T.Vector3()).y;
    const still = character(true);
    still.run(0.5);
    expect(face().expression).toBe("neutral");
    moldy.react("success");
    expect(face().expression).toBe("happy");
    run(2, () => {
      expect(moldy.bodyPoint(new T.Vector3()).y - ground).toBeLessThan(1e-9);
      still.run(now());
      expect(handsApart(moldy, still.moldy)).toBeLessThan(1e-6);
    });
    dispose();
    still.dispose();
  });

  it("drops the typing bounce of the arms when typing is cancelled", () => {
    const typed = character();
    const kept = character();
    for (const { moldy, run } of [typed, kept]) {
      run(0.5);
      moldy.typingImpulse();
      run(0.6);
    }
    typed.moldy.cancelTyping();
    typed.run(0.62);
    kept.run(0.62);
    expect(handsApart(typed.moldy, kept.moldy)).toBeGreaterThan(1e-3);
    typed.dispose();
    kept.dispose();
  });
});

describe("interrupted motion", () => {
  function handJump(moldy: Employee, run: (to: number, each?: () => void) => void, to: number) {
    const last = (["left", "right"] as const).map((side) => moldy.handPoint(side, new T.Vector3()));
    let jump = 0;
    run(to, () => {
      for (const [i, side] of (["left", "right"] as const).entries()) {
        const point = moldy.handPoint(side, new T.Vector3());
        jump = Math.max(jump, point.distanceTo(last[i]));
        last[i].copy(point);
      }
    });
    return jump;
  }

  function vertexJump(moldy: Employee, run: (to: number, each?: () => void) => void, to: number) {
    const meshes: T.Mesh[] = [];
    moldy.root.traverse((node) => {
      if ((node as T.Mesh).isMesh) meshes.push(node as T.Mesh);
    });
    const read = () => meshes.map((mesh) => Float32Array.from(mesh.geometry.getAttribute("position").array));
    let last = read();
    let jump = 0;
    run(to, () => {
      const next = read();
      next.forEach((values, m) => {
        for (let i = 0; i < values.length; i += 3)
          jump = Math.max(
            jump,
            Math.hypot(values[i] - last[m][i], values[i + 1] - last[m][i + 1], values[i + 2] - last[m][i + 2]),
          );
      });
      last = next;
    });
    return jump;
  }

  it.each(["typing", "covering"])("keeps the hands continuous when %s interrupts the wave", (kind) => {
    const { moldy, run, dispose } = character();
    run(0.5);
    void moldy.play("wave");
    const waving = handJump(moldy, run, 1.2);
    if (kind === "typing") moldy.typingImpulse();
    else moldy.setEyesCovered(true);
    expect(moldy.busy(1.2)).toBe(true);
    expect(handJump(moldy, run, 2)).toBeLessThan(Math.max(0.15, 1.5 * waving));
    dispose();
  });

  it.each(["success", "wave"])("keeps the hands continuous when %s starts while a wave is being let go", (next) => {
    const { moldy, run, dispose } = character();
    run(0.5);
    void moldy.play("wave");
    const waving = handJump(moldy, run, 1.2);
    moldy.typingImpulse();
    run(1.2 + 1 / 60);
    if (next === "success") moldy.react("success");
    else void moldy.play("wave");
    expect(handJump(moldy, run, 1.6)).toBeLessThan(1.5 * waving);
    dispose();
  });

  it("keeps reporting motion while a wave is let go with reduced motion", () => {
    const { moldy, run, dispose } = character(true);
    run(0.5);
    void moldy.play("wave");
    run(1.2);
    moldy.setEyesCovered(true);
    run(1.2 + 1 / 60);
    expect(moldy.busy(1.2 + 1 / 60)).toBe(true);
    run(1.6);
    expect(moldy.busy(1.6)).toBe(false);
    dispose();
  });

  it("keeps the arm shape continuous when signing in with the eyes covered", () => {
    const signed = character();
    const uncovered = character();
    for (const { moldy, run } of [signed, uncovered]) {
      run(0.5);
      moldy.setEyesCovered(true);
      run(2);
    }
    signed.moldy.react("success");
    uncovered.moldy.setEyesCovered(false);
    const plain = vertexJump(uncovered.moldy, uncovered.run, 3.5);
    expect(vertexJump(signed.moldy, signed.run, 3.5)).toBeLessThan(Math.max(0.2, 4 * plain));
    signed.dispose();
    uncovered.dispose();
  });

  it("reports motion right after a gesture starts", () => {
    const { moldy, run, dispose } = character();
    run(0.5);
    void moldy.play("wave");
    expect(moldy.busy(0.5)).toBe(true);
    dispose();
  });
});

describe("login motion timing", () => {
  it("starts from the input time after resting instead of jumping by the frame cap", () => {
    const slept = createLoginMotion();
    slept.step(0);
    slept.typingImpulse(10);
    const awake = createLoginMotion();
    awake.step(10);
    awake.typingImpulse(10);
    expect(slept.step(10.016).squash).toBeCloseTo(awake.step(10.016).squash, 12);
  });

  it("drops the typing bounce when typing is cancelled", () => {
    const motion = createLoginMotion();
    motion.step(0);
    motion.typingImpulse(1);
    expect(motion.step(1.1).beat).toBeGreaterThan(0);
    motion.cancelTyping();
    expect(motion.step(1.12).beat).toBe(0);
  });
});
