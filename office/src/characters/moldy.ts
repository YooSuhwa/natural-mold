import type * as T from "three";
import { createEmployee as createMoldy, type MoldyKit } from "@moldy/moldy-character";
import { defaultAppearance, type Appearance } from "@moldy/room-client/appearance";
import type { OfficeSkin } from "../scene/office-skin";

export * from "@moldy/moldy-character";

export function createEmployee(
  kit: MoldyKit,
  parent: T.Group,
  id: string,
  initial = defaultAppearance(id),
) {
  const employee = createMoldy(kit, parent, id, initial);
  const crown = employee.attach("head-decoration");
  let head = initial.head;
  let season: OfficeSkin = "default";
  let witchHat: T.Group | undefined;
  let santaHat: T.Group | undefined;
  function updateHolidayHat() {
    const halloween = season === "halloween" && head === "none";
    if (halloween && !witchHat) {
      witchHat = kit.group(crown, -0.226, 0.92, 0.018);
      witchHat.name = "office-witch-hat";
      witchHat.userData.officeDecoration = true;
      witchHat.rotation.z = 0.39;
      kit.cylinder(witchHat, "#452953", 0.231, 0.238, 0.035, 0, 0, 0);
      kit.cylinder(witchHat, "#533367", 0.017, 0.155, 0.32, -0.032, 0.16, 0).rotation.z = 0.2;
      kit.cylinder(witchHat, "#df7929", 0.129, 0.151, 0.058, -0.01, 0.055, 0);
      kit.box(witchHat, "#ffd17a", 0.065, 0.053, 0.016, 0, 0.056, 0.141, 0.008);
    }
    if (witchHat) witchHat.visible = halloween;
    const visible = season === "christmas" && head === "none";
    if (visible && !santaHat) {
      santaHat = kit.group(crown, -0.226, 0.921, 0);
      santaHat.name = "office-santa-hat";
      santaHat.userData.officeDecoration = true;
      santaHat.rotation.z = 0.41;
      kit.oval(santaHat, "#fff0d2", 0.189, 0.061, 0.182, 0, 0, 0);
      kit.cylinder(santaHat, "#ac3645", 0.041, 0.158, 0.239, 0, 0.133, 0);
      kit.oval(santaHat, "#af3847", 0.076, 0.069, 0.067, -0.035, 0.221, 0.019);
      kit.oval(santaHat, "#fff0d2", 0.064, 0.058, 0.06, -0.086, 0.224, 0.023);
    }
    if (santaHat) santaHat.visible = visible;
  }
  const band = kit.group(employee.attach("right-wrist"));
  band.name = "room-team-lead-armband";
  band.visible = false;
  kit.cylinder(band, "#275c43", 0.105, 0.105, 0.12, 0, 0, 0);
  for (const y of [-0.044, 0.044])
    kit.cylinder(band, "#d2ad59", 0.109, 0.109, 0.021, 0, y, 0);
  const { setAppearance, swaySprout } = employee;
  return Object.assign(employee, {
    setHolidayHat(skin: OfficeSkin) {
      season = skin;
      updateHolidayHat();
    },
    setTeamLead(active: boolean) {
      band.visible = active;
      employee.root.userData.officeTeamLead = active;
    },
    setAppearance(appearance: Appearance) {
      setAppearance(appearance);
      head = appearance.head;
      updateHolidayHat();
    },
    swaySprout(angle: number) {
      swaySprout(angle);
      if (witchHat) witchHat.rotation.z = 0.39 + angle * 0.32;
      if (santaHat) santaHat.rotation.z = 0.41 + angle * 0.35;
    },
  });
}
