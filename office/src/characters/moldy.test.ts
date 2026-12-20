import { Group } from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultAppearance } from "@moldy/room-client/appearance";
import { ModelKit } from "../scene/model";
import { createEmployee } from "./moldy";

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
