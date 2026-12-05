import { beforeEach, describe, expect, it, vi } from "vitest";
import { readOfficeHistoricalAssignments } from "@moldy/room-client/office-history";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomTimelineAssignment,
  RoomTimelineItem,
  RoomTimelineState,
} from "@moldy/room-client/room-store";
import { OfficeHistoricalCollaboration } from "./historical-collaboration";

vi.mock("@moldy/room-client/office-history", () => ({
  readOfficeHistoricalAssignments: vi.fn(),
}));

const read = vi.mocked(readOfficeHistoricalAssignments);
const id = () => crypto.randomUUID();
const roomId = id();
const sender = {
  v: 1,
  kind: "agent",
  id: id(),
  displayName: "보리",
  isSelf: false,
} as const;
const recipient = { ...sender, id: id(), displayName: "민트" };
const exchange = {
  id: id(),
  recipient,
  detailAssignmentId: id(),
  replied: false,
};
const resultId = id();
const original: RoomTimelineAssignment = {
  id: id(),
  taskId: id(),
  attemptNo: 1,
  requestId: id(),
  messageId: id(),
  version: 4,
  status: "completed",
  waitReason: null,
  assignee: sender,
  detailAllowed: true,
  canRetry: false,
  canCancel: false,
  canPublish: false,
  canFollowup: false,
  peerExchanges: [{ ...exchange, question: "Old private question" }],
  handoff: { resultId, version: 1, purpose: "review" },
  planStep: { purpose: "aggregate", output: "final", state: "completed" },
};

const publicItems: RoomTimelineItem[] = [
  {
    id: resultId,
    messageId: resultId,
    kind: "result",
    version: 3,
    resultVersion: 2,
    status: "published",
    assignmentId: original.id,
    body: "Published summary",
  },
  {
    id: id(),
    kind: "file",
    fileVersionId: id(),
    version: 1,
    status: "published",
    assignmentId: original.id,
    body: null,
    name: "summary.pdf",
  },
];

const canonical: RoomTimelineAssignment = {
  ...original,
  peerExchanges: [{ ...exchange, replied: true }],
  handoff: { resultId, version: 2, purpose: "review" },
};

const live: ActiveAssignment = {
  assignment_id: id(),
  task_id: id(),
  message_id: id(),
  attempt_no: 1,
  version: 1,
  status: "running",
  assignee: recipient,
  detail_allowed: true,
};
const timeline: RoomTimelineState = {
  messages: [],
  assignments: [original],
  items: publicItems,
  progress: [],
  participants: [],
  cursor: null,
  nextCursor: null,
  status: "ready",
  resetGeneration: 1,
};

function expectNoHistory(row: RoomTimelineAssignment) {
  expect(row.peerExchanges ?? []).toEqual([]);
  expect(row.planStep).toBeUndefined();
  expect(row.handoff).toBeUndefined();
}

function pendingRead() {
  let release!: (rows: RoomTimelineAssignment[]) => void;
  read.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  return (rows: RoomTimelineAssignment[]) => release(rows);
}

describe("historical office collaboration with current room authority", () => {
  let history: OfficeHistoricalCollaboration;
  let signal: AbortSignal;

  beforeEach(() => {
    read.mockReset();
    history = new OfficeHistoricalCollaboration(roomId);
    signal = new AbortController().signal;
  });

  it("sends one scoped batch for the visible terminal candidates only", async () => {
    const other = { ...original, id: id(), taskId: id(), messageId: id() };
    const plain = {
      ...original,
      id: id(),
      handoff: undefined,
      planStep: undefined,
      peerExchanges: [],
    };
    const hidden = { ...original, id: id(), messageId: id() };
    const active = {
      ...original,
      id: live.assignment_id,
      messageId: live.message_id,
      taskId: live.task_id,
      status: live.status,
    };
    const sources: RoomTimelineState = {
      ...timeline,
      assignments: [active, plain, hidden, original, other],
      messages: [
        {
          id: hidden.messageId,
          threadId: id(),
          replyToId: null,
          version: 3,
          state: "hidden",
          createdAt: "2026-12-05T08:00:00Z",
          body: null,
          author: sender,
          mentions: [],
          canEdit: false,
          canDelete: false,
          canHide: false,
        },
      ],
    };
    read.mockResolvedValue([canonical]);
    await history.refresh(
      { ...sources, assignments: [active, plain, hidden] },
      [live],
      signal,
    );
    expect(read).not.toHaveBeenCalled();
    await history.refresh(sources, [live], signal);
    expect(read).toHaveBeenCalledTimes(1);
    const [scope, ids] = read.mock.calls[0];
    expect(scope).toBe(roomId);
    expect([...ids].sort()).toEqual([original.id, other.id].sort());
    const projected = history.project(sources, [live]);
    expect(
      projected.assignments.find((row) => row.id === original.id)?.handoff,
    ).toEqual(canonical.handoff);
    expectNoHistory(projected.assignments.find((row) => row.id === other.id)!);
    expectNoHistory(projected.assignments.find((row) => row.id === hidden.id)!);
    const nowHidden = history.project(
      {
        ...sources,
        messages: [{ ...sources.messages[0], id: original.messageId }],
      },
      [live],
    );
    expectNoHistory(
      nowHidden.assignments.find((row) => row.id === original.id)!,
    );
  });

  it("projects the current server version and drops old transcript and source fields", async () => {
    expectNoHistory(history.project(timeline, []).assignments[0]);
    const updated = { ...canonical, version: 5, planStep: undefined };
    read.mockResolvedValue([updated]);
    await history.refresh(timeline, [], signal);
    const row = history.project(timeline, []).assignments[0];
    expect(row.version).toBe(5);
    expect(row.handoff).toEqual(updated.handoff);
    expect(row.planStep).toBeUndefined();
    expect(row.peerExchanges).toEqual(updated.peerExchanges);
    expect(JSON.stringify(row)).not.toContain("Old private question");
  });

  it("clears old authority during every read, even when the source event is unchanged", async () => {
    read.mockResolvedValue([canonical]);
    await history.refresh(timeline, [], signal);
    expect(history.project(timeline, []).assignments[0].handoff).toEqual(
      canonical.handoff,
    );
    const release = pendingRead();
    const pending = history.refresh(timeline, [], signal);
    const checking = history.project(timeline, []);
    expectNoHistory(checking.assignments[0]);
    expect(checking.items).toEqual(publicItems);
    release([]);
    await pending;
    const revoked = history.project(timeline, []);
    expectNoHistory(revoked.assignments[0]);
    expect(revoked.items).toEqual(publicItems);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("retains a recipient-authorized exchange when the sender's work details are private", async () => {
    const source = {
      ...original,
      detailAllowed: false,
      planStep: undefined,
      handoff: undefined,
    };
    const summary = { id: exchange.id, recipient, replied: true };
    const scoped = { ...source, peerExchanges: [summary] };
    const state = { ...timeline, assignments: [source] };
    read.mockResolvedValue([scoped]);
    await history.refresh(state, [], signal);
    const row = history.project(state, []).assignments[0];
    expect(row.detailAllowed).toBe(false);
    expect(row.peerExchanges).toEqual([summary]);
    expect(row.planStep).toBeUndefined();
    expect(row.handoff).toBeUndefined();
  });

  it.each([
    { id: id() },
    { taskId: id() },
    { attemptNo: 2 },
    { requestId: id() },
    { messageId: id() },
    { version: original.version - 1 },
  ])(
    "rejects a history row whose identity or revision mismatches using %o",
    async (change) => {
      read.mockResolvedValue([{ ...canonical, ...change }]);
      await history.refresh(timeline, [], signal);
      expectNoHistory(history.project(timeline, []).assignments[0]);
    },
  );

  it("honors a newer stream withdrawal both during and after a historical read", async () => {
    const afterWithdrawal = {
      ...timeline,
      assignments: [
        {
          ...original,
          version: 7,
          peerExchanges: undefined,
          handoff: undefined,
          planStep: undefined,
        },
      ],
    };
    const release = pendingRead();
    const pending = history.refresh(timeline, [], signal);
    expectNoHistory(history.project(afterWithdrawal, []).assignments[0]);
    release([canonical]);
    await pending;
    expectNoHistory(history.project(afterWithdrawal, []).assignments[0]);
    const nextGeneration = {
      ...timeline,
      resetGeneration: timeline.resetGeneration + 1,
    };
    expectNoHistory(history.project(nextGeneration, []).assignments[0]);
  });

  it("discards late authority after reset and a replacement read", async () => {
    const release = pendingRead();
    const pending = history.refresh(timeline, [], signal);
    const firstSignal = read.mock.calls[0][2];
    history.reset();
    expect(firstSignal.aborted).toBe(true);
    read.mockResolvedValue([]);
    await history.refresh(timeline, [], signal);
    release([canonical]);
    await pending.catch(() => {});
    expectNoHistory(history.project(timeline, []).assignments[0]);
  });

  it("requires fresh authorization after replacing an assignment in an equal-version snapshot", async () => {
    read.mockResolvedValue([canonical]);
    await history.refresh(timeline, [], signal);
    const replaced = { ...timeline, assignments: [{ ...original }] };
    expectNoHistory(history.project(replaced, []).assignments[0]);
    await history.refresh(replaced, [], signal);
    expect(history.project(replaced, []).assignments[0].handoff).toEqual(
      canonical.handoff,
    );
  });

  it("drops confirmed authority immediately when its caller's scope is aborted", async () => {
    const lifetime = new AbortController();
    read.mockResolvedValue([canonical]);
    await history.refresh(timeline, [], lifetime.signal);
    expect(history.project(timeline, []).assignments[0].peerExchanges).toEqual(
      canonical.peerExchanges,
    );
    lifetime.abort();
    expectNoHistory(history.project(timeline, []).assignments[0]);
    expect(history.project(timeline, []).items).toEqual(publicItems);
  });

  it("drops the previous grant on transport failure without removing public results or files", async () => {
    read
      .mockResolvedValueOnce([canonical])
      .mockRejectedValueOnce(new Error("history unavailable"));
    await history.refresh(timeline, [], signal);
    await expect(history.refresh(timeline, [], signal)).rejects.toThrow(
      "history unavailable",
    );
    const state = history.project(timeline, []);
    expectNoHistory(state.assignments[0]);
    expect(state.items).toEqual(publicItems);
  });
});
