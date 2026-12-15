import { describe, it, expect } from "vitest";
import { roomCommandInput, type RoomCommand } from "@moldy/room-client/room-command";

const id = () => crypto.randomUUID();
const room = id();
const lead = id();
const peer = id();
const task = id();
const request = { operation: "room_assign", taskId: task, expectedAssignmentId: null, agentId: lead } as const;
const post = (command: RoomCommand) => roomCommandInput(room, command, id());

describe("Independent opinions on one Room request", () => {
  it("keeps the original task and identities and does not turn it into a new post", () => {
    const command = { ...request, opinionPeerIds: [peer] };
    expect(post(command).forwardedProps).toMatchObject({ moldy: command });
    expect(post(request).forwardedProps).not.toHaveProperty("moldy.opinionPeerIds");
  });
  it("supports eight contributors including the first agent", () => {
    expect(() => post({ ...request, opinionPeerIds: Array.from({ length: 7 }, id) })).not.toThrow();
  });
  it("refuses repeat agents, conflicting modes, a replacement or an unbounded list", () => {
    for (const invalid of [
      { opinionPeerIds: [] }, { opinionPeerIds: [lead.toUpperCase()] },
      { opinionPeerIds: [peer, peer.toUpperCase()] },
      { opinionPeerIds: Array.from({ length: 8 }, id) },
      { opinionPeerIds: [peer], expectedAssignmentId: id() },
      { opinionPeerIds: [peer], planToken: "d".repeat(64) },
      { opinionPeerIds: [peer], handoff: { purpose: "review" as const, resultId: id(), version: 1 } },
    ]) {
      expect(() => post({ ...request, ...invalid })).toThrow();
    }
  });
});
