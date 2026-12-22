import { Group, Mesh, Vector3 } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultAppearance } from "@moldy/room-client/appearance";
import { ModelKit } from "../scene/model";
import { ARM_LENGTH, ARM_ROWS, ARM_SIDES, armSpan, bodyDimensions, createEmployee } from "./moldy";

beforeEach(() => {
  const gradient = { addColorStop() {} };
  const paint = new Proxy(
    { createLinearGradient: () => gradient, createRadialGradient: () => gradient },
    { get: (context, key) => Reflect.get(context, key) ?? (() => undefined) },
  );
  vi.stubGlobal("document", {
    createElement() {
      const canvas = { width: 0, height: 0, getContext: () => paint };
      Object.assign(paint, { canvas });
      return canvas;
    },
  });
});

afterEach(() => vi.unstubAllGlobals());

function employee(id = "a") {
  const kit = new ModelKit();
  const parent = new Group();
  const actor = createEmployee(kit, parent, id, { ...defaultAppearance(id), head: "none" });
  return { kit, parent, actor };
}

describe("office employee decorations", () => {
  it("turns each seasonal hat with the sprout and hides it under a chosen hat", () => {
    const { kit, actor } = employee();
    for (const [skin, name, rest, gain] of [
      ["christmas", "office-santa-hat", 0.41, 0.35],
      ["halloween", "office-witch-hat", 0.39, 0.32],
    ] as const) {
      actor.setHolidayHat(skin);
      const hat = actor.root.getObjectByName(name)!;
      expect(hat.visible).toBe(true);
      expect(hat.parent).toBe(actor.attach("head-decoration"));
      actor.swaySprout(0.2);
      expect(hat.rotation.z).toBeCloseTo(rest + 0.2 * gain, 12);
      actor.swaySprout(0);
      expect(hat.rotation.z).toBeCloseTo(rest, 12);
      actor.setAppearance({ ...defaultAppearance("a"), head: "crown" });
      expect(hat.visible).toBe(false);
      actor.setAppearance({ ...defaultAppearance("a"), head: "none" });
      expect(hat.visible).toBe(true);
    }
    actor.setHolidayHat("default");
    expect(actor.root.getObjectByName("office-santa-hat")!.visible).toBe(false);
    expect(actor.root.getObjectByName("office-witch-hat")!.visible).toBe(false);
    actor.dispose();
    kit.dispose();
  });

  it("marks seasonal hats as office decoration for selection and focus", () => {
    const { kit, actor } = employee();
    actor.setHolidayHat("christmas");
    actor.setHolidayHat("halloween");
    for (const name of ["office-santa-hat", "office-witch-hat"])
      expect(actor.root.getObjectByName(name)!.userData.officeDecoration).toBe(true);
    actor.dispose();
    kit.dispose();
  });

  it("shows the team lead band on the right wrist and records the role on the root", () => {
    const { kit, actor } = employee();
    const band = actor.root.getObjectByName("room-team-lead-armband")!;
    expect(band.parent).toBe(actor.attach("right-wrist"));
    expect(band.visible).toBe(false);
    expect(band.children).toHaveLength(3);
    actor.setTeamLead(true);
    expect(band.visible).toBe(true);
    expect(actor.root.userData.officeTeamLead).toBe(true);
    expect(actor.attach("right-wrist").visible).toBe(true);
    actor.setTeamLead(false);
    expect(band.visible).toBe(false);
    expect(actor.root.userData.officeTeamLead).toBe(false);
    actor.dispose();
    kit.dispose();
  });
});

describe("office employee arms", () => {
  it.each(["normal", "tall", "mini", "chubby"] as const)(
    "fits both arms of a %s employee to the hands while they rest, tuck, wave, touch and type",
    (shape) => {
      const kit = new ModelKit();
      const parent = new Group();
      const actor = createEmployee(kit, parent, "arms", { ...defaultAppearance("arms"), shape });
      const { widthScale, heightScale } = bodyDimensions(shape);
      actor.root.scale.set(widthScale, heightScale, widthScale);
      const arms: Mesh[] = [];
      actor.root.traverse((node) => {
        if (node instanceof Mesh && node.userData.character === "arms") arms.push(node);
      });
      expect(arms).toHaveLength(2);
      const length = (arm: Mesh) => {
        const points = arm.geometry.getAttribute("position");
        const at = (i: number) => new Vector3().fromBufferAttribute(points, i);
        let total = 0, prior = at(0);
        for (let row = 1; row < ARM_ROWS; row++) {
          const index = 1 + (row - 1) * ARM_SIDES;
          const center = at(index).lerp(at(index + ARM_SIDES / 2), 0.5);
          total += center.distanceTo(prior);
          prior = center;
        }
        return total + at(points.count - 1).distanceTo(prior);
      };
      const point = (x: number, y: number, z: number) => actor.bodyPoint(new Vector3(x, y, z));
      const poses: (() => void)[] = [
        () => actor.reach(null, null),
        () => actor.reach(point(-0.22, 0.24, 0.555), point(0.22, 0.24, 0.555)),
        () => actor.reach(point(-0.43, 0.24, 0.265), point(0.43, 0.24, 0.265)),
        () => actor.reach(point(-0.62, 0.7, 0.32), null),
        () => actor.reach(point(-0.12, 0.62, 0.5), point(0.12, 0.62, 0.5)),
        () => actor.reach(point(-0.3, 0.5, 1.2), point(0.6, 0.68, 0.21), "contact"),
        () => actor.reach(point(-0.2, 0.3, 0.62), point(0.2, 0.3, 0.62), "typing"),
        () => actor.reach(null, point(0.3, 0.45, 0.5), "contact"),
        () => actor.reach(null, null),
      ];
      const reach = (arm: Mesh) =>
        new Vector3().fromBufferAttribute(arm.geometry.getAttribute("position"), arm.geometry.getAttribute("position").count - 1).length();
      try {
        const spans: number[] = [];
        for (const [step, pose] of poses.entries()) {
          pose();
          actor.update(step * 0.5);
          parent.updateMatrixWorld(true);
          for (const arm of arms) {
            expect(Math.abs(length(arm) - armSpan(reach(arm)))).toBeLessThan(0.002);
            spans.push(length(arm));
          }
        }
        expect(spans[0]).toBeLessThan(ARM_LENGTH - 0.15);
        expect(Math.max(...spans)).toBeLessThanOrEqual(ARM_LENGTH + 0.002);
        expect(spans.at(-1)).toBeCloseTo(spans[0], 3);
      } finally {
        actor.dispose();
        kit.dispose();
      }
    },
  );
});
