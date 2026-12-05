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
});
