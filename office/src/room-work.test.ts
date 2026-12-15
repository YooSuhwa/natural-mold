import { describe, expect, it } from "vitest";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { roomAssignment, roomMessage } from "@moldy/room-client/room-types";
import { afterDecisions, decisionFor, mayContinueBreak, reconcileWork, representativeWork } from "./room-work";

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
  it("retires a confirmed answer immediately, even when the last waiting snapshot is replayed", () => {
    const question: ActiveAssignment = { ...row, status: "waiting", wait_reason: "question", can_decide: true };
    const other = { ...question, assignment_id: crypto.randomUUID() };
    const item = transition({ version: question.version, detailAllowed: true, waitReason: "question" });
    const rows = [question, other];
    const resolved = new Map([[question.assignment_id, question.version]]);
    expect(decisionFor(rows, item)).toBe(question);
    expect(decisionFor(afterDecisions(rows, resolved), item)).toBeUndefined();
    expect(afterDecisions(rows, resolved)[1]).toBe(other);
    expect(question.can_decide).toBe(true);
    const again = { ...question, version: question.version + 2 };
    const current = afterDecisions([again], resolved);
    expect(decisionFor(current, item)).toBeUndefined();
    expect(decisionFor(current, { ...item, version: again.version })).toBe(again);
  });

  it("does not open questions from history without current permission and matching details", () => {
    const question: ActiveAssignment = { ...row, status: "waiting", version: 5, wait_reason: "question", can_decide: true };
    const item = transition({ detailAllowed: true });
    expect(decisionFor([], item)).toBeUndefined();
    expect(decisionFor([question], transition({}))).toBeUndefined();
    expect(decisionFor([{ ...question, detail_allowed: false }], item)).toBeUndefined();
    expect(decisionFor([{ ...question, can_decide: false }], item)).toBeUndefined();
    expect(decisionFor([{ ...question, status: "running" }], item)).toBeUndefined();
    expect(decisionFor([{ ...question, wait_reason: "peer_reply" }], item)).toBeUndefined();
    expect(decisionFor([question], item)).toBe(question);
  });

  it("renders a native peer approval as an approval while preserving decision authority", () => {
    const pending: ActiveAssignment = { ...row, status: "waiting", wait_reason: "peer_approval", can_decide: true };
    const preview = { assignments: [], messages: [] };
    expect(reconcileWork([pending], preview)[0]).toMatchObject({ wait_reason: "approval", can_decide: true });
    expect(reconcileWork([{ ...pending, can_decide: undefined }], preview)[0].can_decide).toBeUndefined();
  });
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

const employee = {
  v: 1,
  kind: "agent",
  id: crypto.randomUUID(),
  displayName: "몰디",
  isSelf: false,
} as const;
const ownerWait = {
  ...row,
  assignee: employee,
  status: "waiting",
  wait_reason: "approval",
  can_decide: true,
} as const;
const publicMessage = (overrides: Record<string, unknown> = {}) =>
  roomMessage.parse({
    id: row.message_id,
    threadId: row.thread_id,
    state: "posted",
    version: 4,
    createdAt: new Date().toISOString(),
    body: row.message_label,
    author: anonymous,
    mentions: [],
    canEdit: false,
    canDelete: false,
    canHide: false,
    ...overrides,
  });

describe("per-agent representative activity", () => {
  it("protects only an incumbent break during an active-list delay with a live timeline", () => {
    expect(mayContinueBreak(employee.id, true, undefined)).toBe(false);
    expect(mayContinueBreak(employee.id, false, [])).toBe(false);
    const current = (status: string) => transition({ status, assignee: employee });
    for (const status of ["queued", "waiting", "running"]) {
      const assignments = [current("completed"), current(status)];
      expect(mayContinueBreak(employee.id, true, assignments)).toBe(false);
      expect(mayContinueBreak("other", true, assignments)).toBe(true);
    }
    expect(mayContinueBreak(employee.id, true, [current("completed")])).toBe(true);
  });
  const running = { ...row, assignee: employee };
  const queued = { ...running, status: "queued" } as const;
  it("uses affirmative decision authority ahead of concurrent running work", () => {
    expect(representativeWork([running, ownerWait], employee.id, true)).toBe(
      "waiting",
    );
    for (const wait of [
      { ...ownerWait, can_decide: undefined },
      { ...ownerWait, detail_allowed: false },
    ])
      expect(representativeWork([running, wait], employee.id, true)).toBe(
        "running",
      );
  });
  it("keeps work for other agents and unknown membership out of the representative state", () => {
    expect(representativeWork([queued, ownerWait], employee.id, false)).toBe(
      "unknown",
    );
    expect(
      representativeWork([ownerWait, row], crypto.randomUUID(), true),
    ).toBe("idle");
    expect(representativeWork([queued], employee.id, true)).toBe("queued");
    expect(
      representativeWork(
        [queued, { ...ownerWait, can_decide: undefined }],
        employee.id,
        true,
      ),
    ).toBe("waiting");
  });
});

describe("permission changes during a complete read", () => {
  it("drops a revoked destination at equal or higher version, even if the timeline has no message", () => {
    for (const version of [4, 5]) {
      const [work] = reconcileWork([ownerWait], {
        assignments: [transition({ version })],
        messages: [],
      });
      expect(work).toMatchObject({
        detail_allowed: false,
        can_decide: undefined,
        wait_reason: undefined,
        thread_id: undefined,
        message_label: undefined,
      });
    }
  });
  it("does not keep an agent association withdrawn in a same-version projection", () => {
    const [work] = reconcileWork([ownerWait], {
      assignments: [transition({ version: 4, assignee: anonymous })],
      messages: [],
    });
    expect(work.assignee).toEqual(anonymous);
    expect(representativeWork([work], employee.id, true)).toBe("idle");
  });

  it("preserves an independently authorized public message and its thread for public work", () => {
    const publicWork = { ...row, detail_allowed: false };
    for (const [base, messages] of [
      [publicWork, []],
      [ownerWait, [publicMessage()]],
    ] as const) {
      const [work] = reconcileWork([base], {
        assignments: [transition({})],
        messages: [...messages],
      });
      expect(work).toMatchObject({
        detail_allowed: false,
        message_label: row.message_label,
        thread_id: row.thread_id,
      });
    }
  });
  it("does not resurrect a withdrawn or superseded label from out-of-order messages", () => {
    const hidden = publicMessage({ version: 6, state: "hidden", body: null });
    for (const messages of [
      [hidden, publicMessage()],
      [publicMessage({ state: "edited", body: "변경" })],
    ]) {
      const [work] = reconcileWork([ownerWait], { assignments: [], messages });
      expect(work).toMatchObject({
        message_label: undefined,
        thread_id: undefined,
      });
      if (work.detail_allowed === false)
        expect(work.can_decide).toBeUndefined();
    }
  });
  it("uses the highest assignment version and clears stale evidence for a decision", () => {
    const [work] = reconcileWork([ownerWait, { ...ownerWait, version: 2 }], {
      assignments: [
        transition({ version: 6, detailAllowed: true, status: "running" }),
        transition({ version: 5 }),
      ],
      messages: [],
    });
    expect(work).toMatchObject({
      status: "running",
      version: 6,
      can_decide: undefined,
      wait_reason: undefined,
    });
  });
});
