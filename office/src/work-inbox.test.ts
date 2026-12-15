import { describe, expect, it } from "vitest";
import type { RoomRosterEntry, RoomTimelineAssignment, RoomTimelineItem, RoomTimelineMessage } from "@moldy/room-client/room-types";
import { followupMode, employeeWorkInView, changedWorkNotice, entryForTarget, handoffSources, locateWorkFilter, requestRecipients, restoreWorkFilter, workEntries } from "./work-inbox";

const id = () => crypto.randomUUID();
const message: RoomTimelineMessage = {
  id: id(), threadId: id(), replyToId: null, version: 1, state: "posted", body: "Create a draft",
  createdAt: new Date().toISOString(), author: { v: 1, kind: "user", id: id(), displayName: "Requester", isSelf: true },
  workRequest: true, mentions: [], canEdit: false, canDelete: false, canHide: false,
};
const writerId = id();
const row: RoomTimelineAssignment = {
  messageId: message.id, id: id(), taskId: id(), requestId: id(), version: 2, attemptNo: 1,
  status: "completed", waitReason: null, detailAllowed: true,
  assignee: { v: 1, kind: "agent", id: writerId, displayName: "Writer", isSelf: false },
  canRetry: false, canCancel: false, canPublish: true, canFollowup: false,
};
const result: RoomTimelineItem = {
  id: id(), version: 1, assignmentId: row.id, kind: "result", status: "preview", body: "New draft", canPublish: true,
};
function entries(assignments: RoomTimelineAssignment[], items: RoomTimelineItem[], messages = [message]) {
  return workEntries({ messages, assignments, items, nextCursor: null, progress: [] }, new Set([message.id]));
}
describe("Office requests and results", () => {
  const agent = (name: string): RoomRosterEntry => ({
    id: id(), kind: "agent", v: 1, displayName: name, isSelf: false, canRequest: true, canMention: true,
  });
  const writer = agent("Writer");
  const other = agent("Writer");
  const lead = agent("Lead");
  const team = [writer, other, lead];
  const final: RoomTimelineAssignment = {
    ...row, assignee: lead, planStep: { purpose: "aggregate", output: "final", state: "completed" },
  };
  const shared = entries([final], [], [{ ...message, mentions: team }])[0];

  it("recovers a matched filter from the same visible message without keeping its text", () => {
    const original = entries([row], [result], [{ ...message, body: "정원 🌱 초록 주말 교실 참가비" }]);
    const mark = locateWorkFilter(original, "초록 주말 교실");
    expect(mark).toBeDefined();
    expect(JSON.stringify(mark)).not.toContain("초록");
    expect(restoreWorkFilter(original, mark)).toBe("초록 주말 교실");
    expect(restoreWorkFilter([], mark)).toBe("");
    expect(restoreWorkFilter(entries([row], [], [{ ...original[0].message, threadId: id() }]), mark)).toBe("");
    expect(restoreWorkFilter(entries([row], [], [{ ...message, version: 2, body: "다른 문장으로 변경했습니다" }]), mark)).toBe("");
    expect(restoreWorkFilter(entries([], [], [{ ...message, id: id(), body: original[0].message.body }]), mark)).toBe("");
    expect(locateWorkFilter(original, "New draft")).toBeUndefined();
    expect(locateWorkFilter(original, "   ")).toBeUndefined();
  });

  it("uses the current, matching assignee for a name filter even after a revision", () => {
    const mark = locateWorkFilter(entries([row], []), "writer");
    expect(mark).toBeDefined();
    expect(JSON.stringify(mark)).not.toContain("riter");
    expect(restoreWorkFilter(entries([{ ...row, version: row.version + 2, canFollowup: false }], []), mark)).toBe("writer");
    expect(restoreWorkFilter(entries([], []), mark)).toBe("");
    expect(restoreWorkFilter(entries([{ ...row, assignee: other }], []), mark)).toBe("");
    expect(restoreWorkFilter(entries([{ ...row, id: id() }], []), mark)).toBe("");
    const renamed = { ...row, assignee: { ...row.assignee, displayName: "Editor" } };
    expect(restoreWorkFilter(entries([renamed], []), mark)).toBe("");
  });

  it("preserves all caps in filters on a Korean and English roster", () => {
    const active = entries([{ ...row, assignee: { ...row.assignee, displayName: "토리 (Tori)" } }], []);
    expect(restoreWorkFilter(active, locateWorkFilter(active, "TORI"))).toBe("TORI");
    expect(restoreWorkFilter(active, locateWorkFilter(active, "DRAFT"))).toBe("DRAFT");
  });

  it("restores the same contributors and designated aggregator, using current roster names", () => {
    const renamed = { ...writer, displayName: "Editor" };
    expect(requestRecipients(shared, [lead, other, renamed])).toEqual({ agents: [renamed, other, lead], lead: lead.id });
    expect(requestRecipients({ ...shared, rows: [] }, team)).toEqual({ agents: team, lead: undefined });
  });
  it("never restores a partial team or substitutes a different person with the same name", () => {
    expect(requestRecipients(shared, [lead, other])).toBeUndefined();
    expect(requestRecipients(shared, [writer, other, { ...lead, canRequest: false }])).toBeUndefined();
  });
  it("keeps an untargeted post automatic and ignores recipients of later handoffs", () => {
    expect(requestRecipients(entries([final], [])[0], team)).toEqual({ agents: [], lead: undefined });
    const direct = entries([final], [], [{ ...message, mentions: [writer] }])[0];
    expect(requestRecipients(direct, team)).toEqual({ agents: [writer], lead: undefined });
  });

  it("offers a new attempt only on the exact requester's latest authorized assignment", () => {
    const ready = { ...row, canFollowup: true };
    const target = (original: RoomTimelineAssignment, other?: RoomTimelineAssignment) =>
      followupMode(entries(other ? [original, other] : [original], [result])[0], original);
    expect(target(ready)).toBe("revise");
    expect(target({ ...ready, status: "running" })).toBe("supplement");
    expect(target({ ...ready, status: "waiting" })).toBe("supplement");
    expect(target(row)).toBeUndefined();
    expect(target({ ...ready, detailAllowed: false })).toBeUndefined();
    const next = { ...ready, id: id(), attemptNo: 2 };
    expect(target(ready, next)).toBeUndefined();
    expect(target(ready, { ...next, taskId: id() })).toBe("revise");
    const foreign = { ...message, author: { ...message.author, isSelf: false } };
    expect(followupMode(entries([ready], [], [foreign])[0], ready)).toBeUndefined();
  });

  it("keeps the previous result separate while an amended task is running", () => {
    const next = { ...row, id: id(), attemptNo: 2 };
    expect(entries([row, { ...next, status: "queued" }], [result])[0].stage).toBe("working");
    expect(entries([row, next], [result])[0].stage).toBe("collecting");
    const revised = { ...result, id: id(), assignmentId: next.id, body: "Revised" };
    const entry = entries([row, next], [result, revised])[0];
    expect(entry.stage).toBe("ready");
    expect(entry.results.map(item => item.body)).toEqual(["New draft", "Revised"]);
  });

  it("reopens exactly the work being viewed as it moves from the active roster to history", () => {
    const next = { ...row, id: id(), taskId: id(), status: "running" as const };
    const selected = { id: row.id, attempt: row.attemptNo };
    for (const status of ["running", "completed"] as const) {
      const list = entries([next, { ...row, status }], status === "completed" ? [result] : []);
      expect(employeeWorkInView(list, writerId, selected)).toEqual({
        ...selected, label: message.body, status,
      });
    }
  });

  it("keeps no cached label when the request, recipient, attempt or detail permission changes", () => {
    const selected = { id: row.id, attempt: row.attemptNo };
    const pick = (list: ReturnType<typeof entries>) => employeeWorkInView(list, writerId, selected);
    expect(pick([])).toBeUndefined();
    expect(pick(entries([row], [result], [{ ...message, state: "hidden" }]))).toBeUndefined();
    for (const change of [
      { attemptNo: 2 },
      { assignee: { ...row.assignee, id: id() } },
      { detailAllowed: false },
      { id: id() },
    ]) expect(pick(entries([{ ...row, ...change }], [result]))).toBeUndefined();
    expect(pick(entries([row], [result], [{ ...message, state: "edited", body: "Revised" }]))?.label).toBe("Revised");
  });

  it("offers only earlier published results of this task for the return handoff", () => {
    const current = { ...row, id: id(), attemptNo: 2, canHandoff: true };
    const other = { ...row, taskId: id(), id: id() };
    const foreign = { ...row, requestId: id(), id: id() };
    const later = { ...row, id: id(), attemptNo: 3 };
    const original = { ...result, status: "published", resultVersion: 4 };
    const items = [
      original, original, { ...result, id: id() }, { ...original, id: id(), body: null },
      { ...original, id: id(), status: "hidden" },
      ...[current, other, foreign, later].map(a => ({ ...original, assignmentId: a.id, id: id() })),
    ];
    const [work] = entries([row, current, other, foreign, later], items);
    const options = handoffSources(work, current);
    expect(options).toEqual([{
      ref: { resultId: original.id, version: 4 }, attempt: 1, name: "Writer", body: original.body,
    }]);
    expect(handoffSources({ ...work, results: [] }, current)).toEqual([]);
    expect(handoffSources(work, { ...current, messageId: id() })).toEqual([]);
    expect(handoffSources(work, row)).toEqual([]);
  });
  it("waits for automatic routing without hiding existing or other people's choices", () => {
    const old = { ...message, id: id() };
    const other = { ...message, id: id(), author: { ...message.author, isSelf: false } };
    const different = { ...message, id: id(), body: "Another task" };
    const messages = [old, other, different, message];
    const activity = { messages, assignments: [], items: [], nextCursor: null, progress: [] };
    const pending = new Set(messages.map(m => m.id));
    const sending = { text: "Create a draft", previous: new Set([old.id]) };
    expect(workEntries(activity, pending, sending).map(e => e.stage))
      .toEqual(["routing", "unassigned", "unassigned", "unassigned"]);
    expect(workEntries(activity, pending)[0].stage).toBe("unassigned");
    expect(workEntries({ ...activity, assignments: [{ ...row, status: "running" }] }, pending, sending)[0].stage)
      .toBe("working");
  });
  it("alerts the requester when routing finishes with a manual choice after resync", () => {
    const pending = entries([], []);
    expect(changedWorkNotice(pending, new Map([[message.id, "routing"]]))).toBe(message.id);
    expect(changedWorkNotice(pending, new Map([[message.id, "unassigned"]]))).toBeUndefined();
    expect(changedWorkNotice(pending, new Map())).toBeUndefined();
    const other = { ...message, author: { ...message.author, isSelf: false } };
    expect(changedWorkNotice(entries([], [], [other]), new Map([[message.id, "routing"]]))).toBeUndefined();
  });
  it("notifies the requester again when a handoff begins and the new result arrives", () => {
    const work = entries([{ ...row, status: "running" }], []);
    expect(changedWorkNotice(work, new Map([[message.id, "ready"]]))).toBe(message.id);
    expect(changedWorkNotice(work, new Map([[message.id, "working"]]))).toBeUndefined();
    const ready = entries([row], [result]);
    expect(changedWorkNotice(ready, new Map())).toBeUndefined();
    expect(changedWorkNotice(ready, new Map([[message.id, "working"]]))).toBe(message.id);
    const other = { ...message, author: { ...message.author, isSelf: false } };
    expect(changedWorkNotice(entries([row], [result], [other]), new Map([[message.id, "working"]]))).toBeUndefined();
  });
  it("treats an outstanding peer reply as work, never a question for the user", () => {
    const parent = { ...row, status: "waiting" as const, waitReason: "peer_reply" };
    expect(entries([parent], [])[0].stage).toBe("working");
    expect(entries([{...parent, waitReason: "question"}], [])[0].stage).toBe("waiting");
  });
  it("links the original request to the pending choice and its later assignment", () => {
    expect(entries([], [])[0].stage).toBe("unassigned");
    expect(entries([{ ...row, status: "running" }], [])[0].stage).toBe("working");
    const ready = entries([row], [result]);
    expect(entryForTarget(ready, { assignmentId: row.id })?.results).toEqual([result]);
    expect(ready[0].stage).toBe("ready");
  });
  it("hides withdrawn posts, unrelated replies, revoked previews and ordinary chat", () => {
    expect(entries([row], [result], [{...message, state:"hidden", body:null}])).toEqual([]);
    expect(entries([], [], [{...message, id:id(), workRequest:undefined}])).toEqual([]);
    expect(entries([{ ...row, detailAllowed: false }], [result])[0].results).toEqual([]);
    expect(entries([row], [{ ...result, assignmentId:id() }])[0].results).toEqual([]);
  });
  it("does not announce a stale result for a new attempt or a missing final", () => {
    const next = { ...row, id:id(), attemptNo:2 };
    expect(entries([row, next], [result])[0].stage).toBe("collecting");
    expect(entries([row, {...next, status:"running"}], [result])[0].stage).toBe("working");
    expect(entries([row, {...next, status:"failed"}], [result])[0].stage).toBe("stopped");
  });
  it("waits for every opinion before announcing completion, even if the first finishes early", () => {
    const plan = { output: "opinion", purpose: "opinion", state: "running" } as const;
    const first = { ...row, planStep: plan };
    const second = { ...row, id: id(), taskId: id(), planStep: plan };
    const both = [result, { ...result, id: id(), assignmentId: second.id }];
    expect(entries([first], [result])[0].stage).toBe("collecting");
    expect(entries([first, { ...second, status: "running" }], [result])[0].stage).toBe("working");
    const finished = [first, second].map(record => ({
      ...record, planStep: { ...plan, state: "completed" as const },
    }));
    expect(entries(finished, [result])[0].stage).toBe("collecting");
    expect(entries(finished, both)[0].stage).toBe("ready");
  });
  it("distinguishes private contributions, publication and a verified aggregate", () => {
    const contribution = { ...row, planStep:{ output:"contribution", purpose:"draft", state:"running" } } as const;
    const last = { ...row, id:id(), attemptNo:2, planStep:{output:"final", purpose:"aggregate", state:"running"} } as const;
    expect(entries([contribution], [result])[0].stage).toBe("review");
    const shared = { ...result, status:"published", canPublish:false };
    expect(entries([contribution], [shared])[0].stage).toBe("collecting");
    expect(entries([contribution,last], [shared])[0].stage).toBe("collecting");
    expect(entries([contribution,last], [shared,{...result,id:id(),assignmentId:last.id}])[0].stage).toBe("ready");
  });
});
