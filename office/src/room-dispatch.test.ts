import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { RoomTimelineStore } from "@moldy/room-client/room-store";
import { roomAssignment, roomMessage } from "@moldy/room-client/room-types";
import { describe, expect, it } from "vitest";
import { OfficeDispatchTracker } from "./room-dispatch";

const store = new RoomTimelineStore(crypto.randomUUID());
const agentId = crypto.randomUUID();
const roster = new Set([agentId]);
const post = roomMessage.parse({
  id: crypto.randomUUID(),
  threadId: crypto.randomUUID(),
  state: "posted",
  version: 1,
  createdAt: new Date().toISOString(),
  workRequest: true,
  author: { kind: "anonymous", v: 1, isSelf: false },
  mentions: [],
  canEdit: false,
  canHide: false,
  canDelete: false,
});
const row: ActiveAssignment = {
  assignment_id: crypto.randomUUID(),
  task_id: crypto.randomUUID(),
  message_id: post.id,
  attempt_no: 1,
  version: 2,
  status: "running",
  assignee: {
    kind: "agent",
    id: agentId,
    v: 1,
    displayName: "A",
    isSelf: false,
  },
  detail_allowed: false,
};
const change = { kind: "message", data: post } as const;
const working = roomAssignment.parse({
  id: row.assignment_id,
  requestId: crypto.randomUUID(),
  messageId: post.id,
  taskId: row.task_id,
  attemptNo: 1,
  version: 2,
  status: "running",
  assignee: row.assignee,
  detailAllowed: false,
  canCancel: false,
  canPublish: false,
  canRetry: false,
});

describe("office courier deliveries", () => {
  it("matches a live post to each authorized first attempt once, across separate reads", () => {
    const tracker = new OfficeDispatchTracker();
    expect(tracker.take([row], roster)).toEqual([]);
    tracker.record(store.getSnapshot(), [change]);
    expect(tracker.take([], roster)).toEqual([]);
    expect(tracker.take([row], roster)).toEqual([
      { assignmentId: row.assignment_id, agentId, receivedAt: post.createdAt, messageId: post.id },
    ]);
    tracker.record({ ...store.getSnapshot(), messages: [post] }, [change]);
    expect(
      tracker.take(
        [row, { ...row, assignment_id: crypto.randomUUID(), attempt_no: 2 }],
        roster,
      ),
    ).toEqual([]);
    const second = { ...row, assignment_id: crypto.randomUUID() };
    expect(tracker.take([row, second], roster)).toEqual([
      { assignmentId: second.assignment_id, agentId, receivedAt: post.createdAt, messageId: post.id },
    ]);
  });

  it("excludes snapshot posts, withdrawn or edited posts, and posts from a closed connection", () => {
    const tracker = new OfficeDispatchTracker();
    const previous = { ...store.getSnapshot(), messages: [post] };
    tracker.record(previous, [change]);
    expect(tracker.take([row], roster)).toEqual([]);
    for (const state of ["edited", "hidden", "deleted"] as const) {
      tracker.record(store.getSnapshot(), [change]);
      const edited = { ...post, version: 2, state };
      tracker.record(previous, [{ kind: "message", data: edited }]);
      tracker.record({ ...previous, messages: [edited] }, [change]);
      expect(tracker.take([row], roster)).toEqual([]);
    }
    tracker.record(store.getSnapshot(), [change]);
    tracker.reset();
    expect(tracker.take([row], roster)).toEqual([]);
  });

  it("uses admitted live posts for bell cues and restores undelivered requests without replay", () => {
    const plain = { ...post, workRequest: undefined };
    const tracker = new OfficeDispatchTracker();
    tracker.record(store.getSnapshot(), [{ kind: "message", data: plain }]);
    expect(tracker.takeReceipts(new Set([post.id]))).toEqual([]);
    expect(tracker.take([row], roster)).toEqual([]);
    tracker.record(store.getSnapshot(), [change, change]);
    expect(tracker.takeReceipts(new Set([post.id]))).toEqual([post.id]);
    expect(tracker.takeReceipts(new Set([post.id]))).toEqual([]);
    tracker.reset();
    tracker.rememberPending([{ message_id: post.id, received_at: post.createdAt }]);
    expect(tracker.takeReceipts(new Set([post.id]))).toEqual([]);
    expect(tracker.take([row], roster)).toHaveLength(1);
    expect(tracker.take([row], roster)).toEqual([]);
  });

  it("does not deliver assignments to unknown or departed agents", () => {
    const tracker = new OfficeDispatchTracker();
    tracker.record(store.getSnapshot(), [change]);
    const redacted: ActiveAssignment = {
      ...row,
      assignment_id: crypto.randomUUID(),
      assignee: post.author,
    };
    expect(tracker.take([redacted], roster)).toEqual([]);
    expect(tracker.take([row], new Set())).toEqual([]);
    expect(tracker.take([row], roster)).toEqual([]);
  });
});

describe("live assignment endings", () => {
  it.each(["completed", "failed", "canceled", "rejected"] as const)(
    "shows %s once when a visible active assignment changes to that status",
    (status) => {
      const tracker = new OfficeDispatchTracker();
      const data = { ...working, status, version: 3 };
      const transition = { kind: "assignment", data } as const;
      tracker.record({ ...store.getSnapshot(), assignments: [working] }, [
        transition,
      ]);
      tracker.take([], roster);
      expect(tracker.takeEndings(roster)).toEqual([
        { assignmentId: row.assignment_id, agentId, status },
      ]);
      tracker.record({ ...store.getSnapshot(), assignments: [data] }, [
        transition,
      ]);
      expect(tracker.takeEndings(roster)).toEqual([]);
    },
  );

  it("uses complete known active work outside the timeline and ignores unseen history", () => {
    const tracker = new OfficeDispatchTracker();
    const data = { ...working, status: "completed", version: 3 } as const;
    const transition = { kind: "assignment", data } as const;
    tracker.record(store.getSnapshot(), [transition]);
    expect(tracker.takeEndings(roster)).toEqual([]);
    tracker.take([row], roster);
    tracker.record(store.getSnapshot(), [transition]);
    tracker.take([], roster);
    expect(tracker.takeEndings(roster)).toMatchObject([
      { status: "completed" },
    ]);
    tracker.take([row], roster);
    tracker.record(store.getSnapshot(), [transition]);
    tracker.reset();
    expect(tracker.takeEndings(roster)).toEqual([]);
  });

  it("suppresses an obsolete attempt and a recipient no longer in the roster", () => {
    const tracker = new OfficeDispatchTracker();
    const previous = { ...store.getSnapshot(), assignments: [working] };
    const terminal = { ...working, status: "failed", version: 3 } as const;
    const next = { ...working, id: crypto.randomUUID(), attemptNo: 2 };
    const finish = { kind: "assignment", data: terminal } as const;
    const retry = { kind: "assignment", data: next } as const;
    for (const changes of [
      [finish, retry],
      [retry, finish],
    ]) {
      tracker.record(previous, changes);
      expect(tracker.takeEndings(roster)).toEqual([]);
    }
    tracker.record(previous, [finish]);
    tracker.record(previous, [retry]);
    expect(tracker.takeEndings(roster)).toEqual([]);
    tracker.record(previous, [finish]);
    tracker.take([{ ...row, assignment_id: next.id, attempt_no: 2 }], roster);
    expect(tracker.takeEndings(roster)).toEqual([]);
    tracker.reset();
    tracker.record(previous, [finish]);
    expect(tracker.takeEndings(new Set())).toEqual([]);
    expect(tracker.takeEndings(roster)).toEqual([]);
  });
});
