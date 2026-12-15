import { describe, expect, it } from "vitest";
import type {
  OfficeBoardExchange,
  OfficeRoomCollaboration,
} from "../room-collaboration";
import {
  canJoinWork,
  RoomAnimationCues,
  sceneRequestIds,
  type SceneAssignment,
} from "./room-activity-eligibility";

const board: OfficeBoardExchange = {
  id: "peer",
  requestId: "same-request",
  assignmentId: "asker-task",
  taskId: "plan-task",
  attemptNo: 1,
  version: 3,
  status: "running",
  messageId: "request-message",
  detailAssignmentId: "respondent-task",
  state: "asked",
  canOpen: true,
};
const own: SceneAssignment = {
  id: "respondent-task",
  messageId: "peer-message",
  status: "running",
};
const unrelated: SceneAssignment = {
  id: "other-task",
  messageId: "other-request",
  status: "running",
};
const snapshot: OfficeRoomCollaboration = {
  board: [board],
  handoffs: [],
  publications: [],
  approvals: { items: [], total: 0, complete: true },
  cues: [
    {
      kind: "asked",
      key: "question/1",
      id: "peer",
      senderId: "asker",
      recipientId: "respondent",
    },
  ],
};

describe("room action priority", () => {
  it("keeps the current handoff when a verified reply request starts on the same job", () => {
    const child = { ...own, requestId: sceneRequestIds(snapshot).get(own.id) };
    const parent = { ...board, detailAssignmentId: undefined, assignmentId: "handoff" };
    expect(canJoinWork("running", [child], parent)).toBe(true);
    expect(canJoinWork("running", [child, unrelated], parent)).toBe(false);
    const restricted = { ...snapshot, board: [{ ...board, canOpen: false }] };
    expect(sceneRequestIds(restricted).has(own.id)).toBe(false);
    expect(sceneRequestIds(undefined).size).toBe(0);
  });

  it("keeps an employee at unrelated work and permits either confirmed participant", () => {
    expect(canJoinWork("idle", [], board)).toBe(true);
    expect(canJoinWork("running", [own], board)).toBe(true);
    expect(
      canJoinWork("running", [{ ...own, id: board.assignmentId }], board),
    ).toBe(true);
    expect(
      canJoinWork(
        "running",
        [{ ...unrelated, requestId: board.requestId }],
        board,
      ),
    ).toBe(true);
    expect(
      canJoinWork(
        "running",
        [{ ...unrelated, messageId: board.messageId }],
        board,
      ),
    ).toBe(true);
    expect(canJoinWork("running", undefined, board)).toBe(false);
    expect(canJoinWork("running", [unrelated, own], board)).toBe(false);
    expect(canJoinWork("unknown", [own], board)).toBe(false);
    expect(canJoinWork(null, [own], board)).toBe(false);
  });
  it("gives the viewer's decision priority over another pending request", () => {
    const pending = [
      { ...own, status: "waiting" as const },
      { ...unrelated, status: "waiting" as const, canDecide: true },
    ];
    expect(canJoinWork("waiting", pending, board)).toBe(false);
    expect(
      canJoinWork(
        "waiting",
        [
          { ...pending[0], canDecide: true },
          { ...pending[1], canDecide: false },
        ],
        board,
      ),
    ).toBe(true);
  });
  it("consumes snapshot cues before repeated render, including after a reconnect", () => {
    const history = new RoomAnimationCues();
    expect(history.consume(snapshot, true)).toEqual([]);
    expect(history.consume(snapshot, true)).toEqual([]);
    const reply: OfficeRoomCollaboration = {
      ...snapshot,
      cues: [
        {
          ...snapshot.cues[0],
          kind: "replied",
          key: "reply/2",
          id: "peer",
          senderId: "asker",
          recipientId: "respondent",
        },
      ],
    };
    expect(history.consume(reply, true)).toEqual(reply.cues);
    expect(history.consume({ ...reply, cues: [] }, true)).toEqual([]);
    expect(history.consume(reply, true)).toEqual([]);
    expect(history.consume(undefined, false)).toEqual([]);
    expect(history.consume(reply, true)).toEqual([]);
    expect(history.consume(reply, true)).toEqual([]);
    expect(history.consume({ ...snapshot, board: [] }, true)).toEqual([]);
    expect(history.consume(undefined, false)).toEqual([]);
    const recovered: OfficeRoomCollaboration = {
      ...reply,
      cues: reply.cues.map((cue) =>
        cue.kind === "replied" ? { ...cue, afterSnapshot: true } : cue,
      ),
    };
    expect(history.consume(recovered, true)).toEqual(recovered.cues);
    expect(history.consume(recovered, true)).toEqual([]);
  });
});
