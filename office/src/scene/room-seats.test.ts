import { describe, expect, it } from "vitest";
import { RoomSeats } from "./room-seats";

const members = ["a", "b", "c", "d", "e", "f", "g", "h"];

describe("room employee seats", () => {
  it("seats current work first on entry and keeps the seats across roster reordering", () => {
    const seats = new RoomSeats();
    seats.reconcile(members, new Set(["h", "b", "g"]));
    const first = ["b", "g", "h", "a", "c", "d"];
    expect(seats.slots).toEqual(first);
    seats.reconcile([...members].reverse(), new Set(["b"]));
    expect(seats.slots).toEqual(first);
    expect(seats.departure).toBeNull();
  });

  it("shows the confirmed roster provisionally, then yields one desk after work is known", () => {
    const seats = new RoomSeats();
    seats.reconcile(members, null);
    expect(seats.slots).toEqual(members.slice(0, 6));
    expect(seats.departure).toBeNull();
    seats.reconcile(members, new Set(["h", "b"]));
    const departure = seats.departure!;
    expect(departure).toEqual({ slot: 0, outgoingId: "a", incomingId: "h" });
    expect(seats.slots).toEqual(members.slice(0, 6));
    seats.reconcile(members, new Set(["h", "b"]));
    expect(seats.departure).toBe(departure);
    expect(seats.finishDeparture(departure)).toBe(true);
    expect(seats.slots).toEqual(["h", "b", "c", "d", "e", "f"]);
    expect(seats.finishDeparture(departure)).toBe(false);
  });

  it("keeps all six busy members and queues confirmed handovers in idle order", () => {
    const seats = new RoomSeats();
    seats.reconcile(members, new Set(members));
    expect(seats.departure).toBeNull();
    // C starts resting before A. There is no outside work at either update.
    seats.reconcile(members, new Set(["a", "b", "d", "e", "f"]));
    seats.reconcile(members, new Set(["b", "d", "e", "f"]));
    seats.reconcile(members, new Set(["b", "d", "e", "f", "g", "h"]));
    const first = seats.departure!;
    expect(first).toEqual({ slot: 2, outgoingId: "c", incomingId: "g" });
    seats.finishDeparture(first);
    expect(seats.departure).toEqual({
      slot: 0,
      outgoingId: "a",
      incomingId: "h",
    });
  });

  it("cancels when work changes or becomes unknown and ignores a late arrival", () => {
    const seats = new RoomSeats(2);
    seats.reconcile(["a", "b", "c"], null);
    seats.reconcile(["a", "b", "c"], new Set(["c"]));
    const cancelled = seats.departure!;
    seats.reconcile(["a", "b", "c"], null);
    expect(seats.departure).toBeNull();
    seats.reconcile(["a", "b", "c"], new Set(["c"]));
    expect(seats.finishDeparture(cancelled)).toBe(false);
    seats.reconcile(["a", "b", "c"], new Set(["a", "c"]));
    expect(seats.departure?.outgoingId).toBe("b");
    seats.reconcile(["a", "b", "c"], new Set(["a"]));
    expect(seats.departure).toBeNull();
    expect(seats.slots).toEqual(["a", "b"]);
  });

  it("removes departed members immediately, reuses vacancies, and clears on revocation", () => {
    const seats = new RoomSeats(3);
    seats.reconcile(["a", "a", "b"], null);
    expect(seats.slots).toEqual(["a", "b", null]);
    seats.reconcile(["b", "c", "d", "e"], new Set(["e"]));
    expect(seats.slots).toEqual(["e", "b", "c"]);
    seats.reconcile(["b", "c", "d", "e"], new Set(["d", "e"]));
    const departure = seats.departure!;
    seats.reconcile(["c", "d", "e"], new Set(["d"]));
    expect(seats.slots).toEqual(["e", "d", "c"]);
    expect(seats.finishDeparture(departure)).toBe(false);
    seats.clear();
    expect(seats.departure).toBeNull();
    expect(seats.slots).toEqual([null, null, null]);
  });

  it("keeps the oldest idle member's physical seat across a missing projection", () => {
    const seats = new RoomSeats();
    const roster = Array.from({ length: 8 }, (_, i) => "employee-" + i);
    const active = new Set([roster[7]]);
    const update = () => seats.reconcile(roster, active);
    update();
    const first = [roster[7], ...roster.slice(0, 5)];
    expect(seats.slots).toEqual(first);
    for (const member of [...first, roster[5]]) {
      active.add(member);
      update();
    }
    active.delete(roster[5]);
    update();
    active.delete(roster[3]);
    update();
    seats.suspend();
    seats.suspend();
    expect(seats.slots).toEqual(Array(6).fill(null));
    expect(seats.departure).toBeNull();
    // A confirmed roster can arrive before the active work query recovers.
    seats.reconcile(roster, null);
    expect(seats.slots).toEqual(first);
    update();
    active.delete(roster[1]);
    update();
    active.add(roster[5]);
    update();
    const departure = seats.departure!;
    expect(departure.slot).toBe(4);
    expect(departure.outgoingId).toBe(roster[3]);
    expect(seats.finishDeparture(departure)).toBe(true);
    expect(seats.slots).toEqual([
      roster[7],
      roster[0],
      roster[1],
      roster[2],
      roster[5],
      roster[4],
    ]);
  });

  it("restores only reconfirmed IDs, fills vacant seats, and invalidates an unfinished walk", () => {
    const seats = new RoomSeats(3);
    seats.reconcile(members, new Set(["h"]));
    expect(seats.slots).toEqual(["h", "a", "b"]);
    seats.reconcile(members, new Set(["h", "c"]));
    const previous = seats.departure!;
    seats.suspend();
    expect(seats.finishDeparture(previous)).toBe(false);
    seats.reconcile(["c", "b", "a", "e"], new Set(["e"]));
    expect(seats.slots).toEqual(["e", "a", "b"]);
    expect(seats.departure).toBeNull();
  });

  it.each(["confirmed empty roster", "access denied"] as const)(
    "forgets the suspended seating after %s",
    (reason) => {
      const seats = new RoomSeats(2);
      seats.reconcile(members, new Set(["h"]));
      expect(seats.slots).toEqual(["h", "a"]);
      seats.suspend();
      if (reason === "confirmed empty roster") seats.reconcile([], new Set());
      else seats.clear();
      seats.reconcile(members, new Set(["b"]));
      expect(seats.slots).toEqual(["b", "a"]);
    },
  );
});
