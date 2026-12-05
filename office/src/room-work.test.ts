import { describe, expect, it } from "vitest";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { roomAssignment, roomMessage } from "@moldy/room-client/room-types";
import { reconcileWork } from "./room-work";

const anonymous = { kind: "anonymous", v: 1, isSelf: false } as const;
const row: ActiveAssignment = {
  assignment_id: crypto.randomUUID(),
  task_id: crypto.randomUUID(),
  message_id: crypto.randomUUID(),
  attempt_no: 2,
  version: 4,
  status: "running",
  assignee: anonymous,
  detail_allowed: true,
  thread_id: crypto.randomUUID(),
  message_label: "업무",
};
function transition(overrides: Record<string, unknown>) {
  return roomAssignment.parse({
    id: row.assignment_id,
    requestId: crypto.randomUUID(),
    messageId: row.message_id,
    taskId: row.task_id,
    attemptNo: 2,
    version: 5,
    status: "waiting",
    assignee: anonymous,
    detailAllowed: false,
    canCancel: false,
    canPublish: false,
    canRetry: false,
    ...overrides,
  });
}
describe("complete active work and committed room transitions", () => {
  it("keeps work outside the timeline window and ignores an older version", () => {
    expect(reconcileWork([row], { assignments: [], messages: [] })).toEqual([
      row,
    ]);
    expect(
      reconcileWork([row], {
        assignments: [transition({ version: 3 })],
        messages: [],
      }),
    ).toEqual([row]);
  });
  it("applies the newest visible status, terminal transition and replacement attempt", () => {
    expect(
      reconcileWork([row], { assignments: [transition({})], messages: [] })[0],
    ).toMatchObject({
      version: 5,
      status: "waiting",
      detail_allowed: false,
    });
    for (const event of [
      transition({ status: "completed" }),
      transition({ id: crypto.randomUUID(), attemptNo: 3, version: 1 }),
    ])
      expect(
        reconcileWork([row], { assignments: [event], messages: [] }),
      ).toEqual([]);
  });
  it("keeps withdrawn work while removing the protected label and destination", () => {
    const message = roomMessage.parse({
      id: row.message_id,
      threadId: row.thread_id,
      version: 2,
      state: "deleted",
      createdAt: new Date().toISOString(),
      author: anonymous,
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    });
    expect(
      reconcileWork([row], { assignments: [], messages: [message] })[0],
    ).toMatchObject({
      status: "running",
      detail_allowed: false,
      thread_id: undefined,
      message_label: undefined,
    });
  });
});
