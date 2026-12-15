import { CanvasTexture, Group, Mesh, MeshStandardMaterial, PlaneGeometry, Quaternion, SRGBColorSpace, Vector3 } from "three";
import { dispatchPostWidth, dressPost } from "./courier";
import { honey, oak } from "./furniture";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";

export interface MailboxEmployee {
  id: string;
  name: string;
  tint: string;
}

function plaque(parent: Group, w: number, h: number, x: number, y: number, z: number) {
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 80;
  const context = canvas.getContext("2d")!;
  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  const material = new MeshStandardMaterial({ map: texture, roughness: 0.73 });
  const mesh = new Mesh(new PlaneGeometry(w, h), material);
  mesh.position.set(x, y, z);
  parent.add(mesh);
  return {
    draw(label: string, count: number, tint: string) {
      context.fillStyle = "#fcf0d6";
      context.fillRect(0, 0, 256, 80);
      context.fillStyle = tint;
      context.beginPath();
      context.arc(26, 40, 11, 0, Math.PI * 2);
      context.fill();
      context.fillStyle = "#382b20";
      context.font = "600 43px sans-serif";
      context.textBaseline = "middle";
      context.fillText(label, 47, 41, count ? 158 : 199);
      if (count) {
        context.textAlign = "right";
        context.fillText(String(count), 247, 41, 43);
        context.textAlign = "start";
      }
      texture.needsUpdate = true;
    },
    dispose() {
      mesh.removeFromParent();
      mesh.geometry.dispose();
      material.dispose();
      texture.dispose();
    },
  };
}

export function receptionMail(kit: ModelKit, desk: Group) {
  const rack = kit.group(desk, 0.79, 1.312, -1.02);
  rack.rotation.y = 2.88;
  const tray = kit.group(desk, 1.43, 1.312, -1.43);
  tray.rotation.y = 2.88;
  kit.box(tray, oak, 0.55, 0.034, 0.36, 0, 0.034, 0);
  kit.box(tray, "#815631", 0.55, 0.09, 0.034, 0, 0.065, -0.168);
  for (const x of [-0.263, 0.263])
    kit.box(tray, "#815631", 0.034, 0.087, 0.36, x, 0.063, 0);
  const trayLetter = kit.group(tray, 0, 0.066, 0.016);
  trayLetter.name = "office-shared-post";
  dressPost(kit, trayLetter, "default", 0.34);
  trayLetter.rotation.x = -Math.PI / 2;
  trayLetter.visible = false;
  const tally = kit.group(desk, 2.59, 1.314, -0.75);
  tally.rotation.set(-0.34, 2.55, 0, "YXZ");
  kit.box(tally, "#815631", 0.54, 0.19, 0.085, 0, 0.106, 0);
  const screen = plaque(tally, 0.48, 0.143, 0, 0.107, 0.047);
  const trayLabel = plaque(tray, 0.43, 0.071, 0, 0.052, 0.187);
  const slots = new Map<string, {
    letter: Group;
    letterWidth: number;
    label: ReturnType<typeof plaque>;
    employee: MailboxEmployee;
    count: number;
  }>();
  let intake = "";
  let sharedLabel = "";
  let wait = -1;
  let total = -1;
  let skin: OfficeSkin = "default";

  return {
    setSkin(next: OfficeSkin) {
      skin = next;
      dressPost(kit, trayLetter, skin, 0.34);
      for (const { letter, letterWidth } of slots.values())
        dressPost(kit, letter, skin, letterWidth);
    },
    setPeople(people: readonly MailboxEmployee[]) {
      if (people.length === slots.size && people.every(({ id, name, tint }) => {
        const prior = slots.get(id)?.employee;
        return prior?.name === name && prior.tint === tint;
      })) return;
      for (const { label } of slots.values()) label.dispose();
      slots.clear();
      rack.clear();

      const columns = Math.max(3, Math.ceil(Math.sqrt(people.length * 1.5)));
      const rows = Math.ceil(people.length / columns);
      const w = 1.44 / columns;
      const h = Math.min(0.245, 0.75 / Math.max(1, rows));
      for (const [index, employee] of people.entries()) {
        const inRow = Math.min(columns, people.length - Math.floor(index / columns) * columns);
        const x = (index % columns - (inRow - 1) / 2) * w;
        const y = (rows - 1 - Math.floor(index / columns)) * h;
        const slot = kit.group(rack, x, y, 0);
        kit.box(slot, oak, w, 0.038, 0.32, 0, 0.018, 0);
        kit.box(slot, honey, w, 0.025, 0.33, 0, h, 0);
        kit.box(slot, "#815631", w, h, 0.018, 0, h / 2, -0.151);
        for (const side of [-1, 1])
          kit.box(slot, oak, 0.024, h, 0.32, side * (w - 0.025) / 2, h / 2, 0);
        const label = plaque(slot, w - 0.045, Math.min(0.087, h * 0.45), 0, 0.063, 0.174);
        label.draw(employee.name, 0, employee.tint);
        const letter = kit.group(slot, 0, h * 0.59, 0.147);
        letter.name = "office-mailbox-post";
        const letterWidth = Math.min(w * 0.72, h * 1.08);
        dressPost(kit, letter, skin, letterWidth);
        letter.visible = false;
        slots.set(employee.id, { letter, letterWidth, label, employee, count: 0 });
      }
    },
    setCounts(pending: number, assigned: ReadonlyMap<string, number>, label: string, shared: string) {
      const count = pending + [...assigned.values()].reduce((sum, assignedCount) => sum + assignedCount, 0);
      if (count !== total || intake !== label || pending !== wait || sharedLabel !== shared) {
        total = count;
        wait = pending;
        intake = label;
        sharedLabel = shared;
        trayLabel.draw(shared, pending, "#b28352");
        screen.draw(label + " " + count, 0, count ? "#aa573a" : "#518573");
        trayLetter.visible = pending > 0;
      }
      for (const [id, slot] of slots) {
        const count = assigned.get(id) ?? 0;
        if (count === slot.count) continue;
        slot.count = count;
        slot.letter.visible = count > 0;
        slot.label.draw(slot.employee.name, count, slot.employee.tint);
      }
    },
    pickupPoint(id: string) {
      const slot = slots.get(id);
      if (!slot) return;
      return {
        position: slot.letter.getWorldPosition(new Vector3()),
        orientation: slot.letter.getWorldQuaternion(new Quaternion()),
        scale: slot.letterWidth / dispatchPostWidth,
      };
    },
    dispose() {
      for (const { label } of slots.values()) label.dispose();
      screen.dispose();
      trayLabel.dispose();
    },
  };
}
