import type { Appearance } from "@moldy/room-client/appearance";
import { wornHabit, type GearSlot } from "../characters/moldy";
import type { Manner } from "../manner";

const slots = ["head", "face", "hand"] as const;

export class GearHabits {
  private pending = new Map<string, Manner>();
  private next = new Map<string, number>();

  clear(id: string) {
    this.pending.delete(id);
    this.next.delete(id);
  }

  due(eligible: (id: string) => boolean) {
    for (const id of this.pending.keys()) if (eligible(id)) return id;
  }

  sync(id: string, style: Manner) {
    const pending = this.pending.get(id);
    if (style === "off" || (pending && style !== pending)) this.clear(id);
  }

  choose(id: string, look: Appearance, style: Manner, personality: boolean): GearSlot | null {
    this.sync(id, style);
    if (style === "off" || !wornHabit(look)) {
      this.clear(id);
      return null;
    }
    if (personality && !this.pending.has(id)) {
      this.pending.set(id, style);
      return null;
    }
    this.pending.delete(id);
    const start = this.next.get(id) ?? 0;
    for (let n = 0; n < slots.length; n++) {
      const index = (start + n) % slots.length;
      const slot = slots[index];
      if (wornHabit(look, slot)) {
        this.next.set(id, (index + 1) % slots.length);
        return slot;
      }
    }
    return null;
  }
}
