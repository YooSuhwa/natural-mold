import { beforeEach, expect, it, vi } from "vitest";
import { submitRoomCommand } from "@moldy/room-client/room-client";
import { submitWorkAction, submitWorkFollowup } from "./office-work-actions";

vi.mock("@moldy/room-client/room-client", () => ({ submitRoomCommand: vi.fn() }));

const [room, assignmentId, key, receiptId] = Array.from({ length: 4 }, () => crypto.randomUUID());
const accepted = { clientRequestId: key, receiptId, status: "accepted" } as const;
const signal = new AbortController().signal;

beforeEach(() => vi.resetAllMocks());

it("keeps the selected result version, request key and cancellation scope when publishing", async () => {
  const command = { operation: "room_publish", assignmentId, resultId: crypto.randomUUID(), expectedVersion: 3 } as const;
  vi.mocked(submitRoomCommand).mockResolvedValue({ ...accepted, operation: command.operation });
  await submitWorkAction(room, command, key, signal);
  expect(submitRoomCommand).toHaveBeenCalledExactlyOnceWith(room, command, key, signal);
});

it.each(["held", "waiting", "applied"] as const)("returns the confirmed follow-up state %s", async workStatus => {
  vi.mocked(submitRoomCommand).mockResolvedValue({ ...accepted, operation: "room_followup", workStatus });
  const text = "Keep the original references";
  expect(await submitWorkFollowup(room, assignmentId, text, key, signal)).toBe(workStatus);
  expect(submitRoomCommand).toHaveBeenCalledExactlyOnceWith(room, {
    operation: "room_followup", assignmentId, text,
  }, key, signal);
});

it("rejects an acknowledgement without a follow-up state", async () => {
  vi.mocked(submitRoomCommand).mockResolvedValue({ ...accepted, operation: "room_followup" });
  await expect(submitWorkFollowup(room, assignmentId, "Revise", key, signal)).rejects.toThrow("receipt");
});
