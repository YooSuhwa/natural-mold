import { beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "@moldy/room-client/api-client";
import { readRoomAssignmentSnapshot, readRoomHistory } from "@moldy/room-client/room-client";
import type {
  RoomPage,
  RoomTimelineAssignment,
} from "@moldy/room-client/room-types";
import {
  readWorkPreview,
  resolveApprovalSource,
  resolveBoardSource,
} from "./collaboration-source";
import type { OfficeApproval, OfficeBoardExchange } from "./room-collaboration";

vi.mock("@moldy/room-client/room-client", () => ({
  readRoomAssignmentSnapshot: vi.fn(),
  readRoomHistory: vi.fn(),
}));

const [
  roomId,
  messageId,
  threadId,
  requestId,
  assignmentId,
  taskId,
  peerId,
  childId,
  waitId,
] = Array.from({ length: 9 }, () => crypto.randomUUID());
const author = { v: 1, kind: "system", isSelf: false } as const;
const board: OfficeBoardExchange = {
  id: peerId,
  requestId,
  assignmentId,
  taskId,
  attemptNo: 1,
  version: 1,
  status: "running",
  messageId,
  state: "asked",
  canOpen: true,
};
const approval: OfficeApproval = {
  id: waitId,
  assignmentId,
  messageId,
  threadId,
  canOpen: true,
};
const parent: RoomTimelineAssignment = {
  id: assignmentId,
  taskId,
  requestId,
  messageId,
  attemptNo: 1,
  version: 1,
  status: "running",
  assignee: author,
  peerExchanges: [{ id: peerId, replied: false, recipient: author }],
  detailAllowed: false,
  canCancel: false,
  canPublish: false,
  canRetry: false,
  canFollowup: false,
  waitReason: null,
};
function page(overrides: Partial<RoomPage> = {}): RoomPage {
  return {
    version: 1,
    roomId,
    assignmentId: null,
    assignments: [],
    items: [],
    progress: [],
    participants: [],
    cursor: "scope",
    nextCursor: null,
    messages: [
      {
        id: messageId,
        threadId,
        version: 1,
        state: "posted",
        createdAt: "2026-12-06T00:00:00Z",
        body: "Original work",
        author,
        mentions: [],
        replyToId: null,
        canEdit: false,
        canDelete: false,
        canHide: false,
      },
    ],
    ...overrides,
  };
}
const signal = () => new AbortController().signal;
const expectedThread =
  "/projects/" + roomId + "?thread=" + threadId + "&msg=" + messageId;
beforeEach(() => vi.resetAllMocks());

it("reads only the selected assignment for a work preview", async () => {
  const snapshot = page({ assignmentId, assignments: [parent] });
  vi.mocked(readRoomAssignmentSnapshot).mockResolvedValue(snapshot);
  const lifetime = signal();
  expect(await readWorkPreview(roomId, { assignmentId }, lifetime)).toEqual(snapshot);
  expect(readRoomAssignmentSnapshot).toHaveBeenCalledWith(roomId, assignmentId, lifetime);
  expect(readRoomHistory).not.toHaveBeenCalled();
});

it("does not show a partial thread as a completed work preview", async () => {
  const lifetime = signal();
  vi.mocked(readRoomHistory)
    .mockResolvedValueOnce(page({ nextCursor: "before" }))
    .mockResolvedValueOnce(page({ afterCursor: "after" }))
    .mockResolvedValueOnce(page({ threadId }));
  const preview = () => readWorkPreview(roomId, { threadId }, lifetime);
  expect(await preview()).toBeUndefined();
  expect(await preview()).toBeUndefined();
  expect(await preview()).toEqual(page({ threadId }));
  expect(readRoomHistory).toHaveBeenCalledWith({ roomId, threadId, assignmentId: null }, null, lifetime);
  expect(readRoomAssignmentSnapshot).not.toHaveBeenCalled();
});

it("opens the authorized public exchange in its thread, including work beyond the origin page", async () => {
  vi.mocked(readRoomHistory)
    .mockResolvedValueOnce(page())
    .mockResolvedValueOnce(page({ threadId, afterCursor: "more" }))
    .mockResolvedValueOnce(page({ threadId, assignments: [parent] }));
  expect(await resolveBoardSource(roomId, board, signal())).toBe(
    expectedThread,
  );
  expect(vi.mocked(readRoomHistory).mock.calls[2][1]).toEqual({
    direction: "after",
    value: "more",
  });
  expect(readRoomAssignmentSnapshot).not.toHaveBeenCalled();
});

it.each([
  [{ ...parent, peerExchanges: [] }],
  [{ ...parent, taskId: crypto.randomUUID() }],
  [{ ...parent, attemptNo: 2 }],
])(
  "drops a peer link after the audience or attempt changes",
  async (current) => {
    vi.mocked(readRoomHistory)
      .mockResolvedValueOnce(page())
      .mockResolvedValueOnce(page({ threadId, assignments: [current] }));
    expect(await resolveBoardSource(roomId, board, signal())).toBeNull();
  },
);

it("opens private child detail only while the same child is still explicitly authorized", async () => {
  const selected = { ...board, detailAssignmentId: childId };
  const scoped = {
    ...parent,
    peerExchanges: [
      { ...parent.peerExchanges![0], detailAssignmentId: childId },
    ],
  };
  vi.mocked(readRoomHistory).mockResolvedValue(page({ assignments: [scoped] }));
  vi.mocked(readRoomAssignmentSnapshot)
    .mockResolvedValueOnce(
      page({
        assignmentId: childId,
        assignments: [{ ...parent, id: childId, detailAllowed: true }],
      }),
    )
    .mockRejectedValueOnce(new ApiError(403, "DENIED", "detail revoked"));
  expect(await resolveBoardSource(roomId, selected, signal())).toBe(
    expectedThread + "&panel=assignment%3A" + childId,
  );
  expect(await resolveBoardSource(roomId, selected, signal())).toBeNull();
  vi.mocked(readRoomHistory).mockResolvedValue(page({ assignments: [parent] }));
  expect(await resolveBoardSource(roomId, selected, signal())).toBeNull();
  expect(readRoomAssignmentSnapshot).toHaveBeenCalledTimes(2);
});

it("opens exactly the selected still-actionable approval, including selection from a later queue page", async () => {
  vi.mocked(readRoomHistory).mockResolvedValue(page({ threadId }));
  const detail = page({
    assignmentId,
    assignments: [{ ...parent, detailAllowed: true, status: "waiting" }],
    items: [
      {
        id: waitId,
        kind: "wait",
        assignmentId,
        version: 1,
        body: null,
        status: "pending",
        waitReason: "approval",
        canDecide: true,
        approval: {
          approvalId: waitId,
          tool: "current_datetime",
          decisions: ["approve", "reject"],
        },
      },
    ],
  });
  vi.mocked(readRoomAssignmentSnapshot)
    .mockResolvedValueOnce(detail)
    .mockResolvedValueOnce({ ...detail, items: [] })
    .mockResolvedValueOnce({
      ...detail,
      assignments: [{ ...parent, detailAllowed: false, status: "waiting" }],
    });
  expect(await resolveApprovalSource(roomId, approval, signal())).toBe(
    expectedThread + "&panel=assignment%3A" + assignmentId,
  );
  expect(await resolveApprovalSource(roomId, approval, signal())).toBeNull();
  expect(await resolveApprovalSource(roomId, approval, signal())).toBeNull();
});

it("stops on a hidden source or a superseded selection", async () => {
  const hidden = page();
  hidden.messages[0] = { ...hidden.messages[0], state: "hidden", body: null };
  vi.mocked(readRoomHistory).mockResolvedValue(hidden);
  expect(await resolveApprovalSource(roomId, approval, signal())).toBeNull();
  await expect(
    resolveBoardSource(roomId, board, AbortSignal.abort()),
  ).rejects.toMatchObject({ name: "AbortError" });
  expect(readRoomAssignmentSnapshot).not.toHaveBeenCalled();
});
