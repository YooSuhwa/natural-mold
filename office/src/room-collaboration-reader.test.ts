import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { observeRoom } from "@moldy/room-client/room-client";
import type {
  RoomChange,
  RoomTimelineStore,
} from "@moldy/room-client/room-store";
import {
  roomAssignment,
  roomItem,
  roomMessage,
  roomPage,
  type RoomTimelineAssignment,
} from "@moldy/room-client/room-types";
import { OfficeRoomReader } from "./room-reader";

vi.mock("./office-identity", () => ({
  readOfficeIdentity: async () => ({ user: "user", org: "org" }),
}));
vi.mock("@moldy/room-client/room-client", async (original) => ({
  ...(await original<typeof import("@moldy/room-client/room-client")>()),
  observeRoom: vi.fn(),
}));

const roomId = crypto.randomUUID();
const taskId = crypto.randomUUID();
const requestId = crypto.randomUUID();
const assignmentId = crypto.randomUUID();
const threadId = crypto.randomUUID();
const messageId = crypto.randomUUID();
const peerId = crypto.randomUUID();
const approvalId = crypto.randomUUID();
const sender = {
  v: 1,
  kind: "agent",
  id: crypto.randomUUID(),
  isSelf: false,
  displayName: "기획",
} as const;
const peer = { ...sender, id: crypto.randomUUID(), displayName: "편집" };
const members = [sender, peer];
const exchange = {
  id: peerId,
  recipient: peer,
  replied: false,
  detailAssignmentId: assignmentId,
};
const resultId = crypto.randomUUID();
const published = roomItem.parse({
  id: resultId,
  kind: "result",
  version: 2,
  resultVersion: 1,
  status: "published",
  body: "공개된 결과",
  assignmentId,
  messageId: resultId,
});
const message = roomMessage.parse({
  id: resultId,
  version: 1,
  state: "posted",
  threadId,
  assignmentId,
  createdAt: "2026-01-01T00:00:00Z",
  author: sender,
  body: "공개된 결과",
  mentions: [],
  canEdit: false,
  canDelete: false,
  canHide: false,
});
const approval = {
  kind: "approval",
  target_id: approvalId,
  assignment_id: assignmentId,
  task_id: taskId,
  request_id: requestId,
  thread_id: threadId,
  message_id: messageId,
  attempt_no: 1,
  assignee: sender,
  detail_allowed: true,
  message_label: "협업 자료",
};
const makeAssignment = (overrides: Partial<RoomTimelineAssignment> = {}) =>
  roomAssignment.parse({
    id: assignmentId,
    taskId,
    requestId,
    messageId,
    attemptNo: 1,
    version: 1,
    status: "running",
    assignee: sender,
    detailAllowed: true,
    canPublish: false,
    canCancel: false,
    canRetry: false,
    ...overrides,
  });
const receiver = makeAssignment({
  id: crypto.randomUUID(),
  taskId: crypto.randomUUID(),
  assignee: peer,
  status: "completed",
  version: 3,
  handoff: { resultId, version: 1, purpose: "review" },
});
const priorPeer = makeAssignment({
  id: crypto.randomUUID(),
  taskId: crypto.randomUUID(),
  status: "completed",
  version: 4,
  peerExchanges: [{ ...exchange, replied: true }],
});
const publicFile = roomItem.parse({
  id: crypto.randomUUID(),
  kind: "file",
  status: "published",
  version: 1,
  fileVersionId: crypto.randomUUID(),
  name: "자료.txt",
  mediaType: "text/plain",
  byteSize: 12,
});

describe("room collaboration with authorized live and room-wide reads", () => {
  let reader: OfficeRoomReader;
  let store: RoomTimelineStore;
  let close: () => void;
  let assignment: RoomTimelineAssignment;
  let historyCandidates: RoomTimelineAssignment[];
  let confirmedHistory: RoomTimelineAssignment[];
  let historyRequests: string[][];
  let delayHistory: Promise<void> | undefined;
  let sequence: number;
  let approvalCalls: URL[];
  let waitItems: (typeof approval)[];
  let holdPage: ((offset: number) => Promise<void>) | undefined;
  let rosterStatus: number;
  let detail: ((signal: AbortSignal) => Promise<Response>) | undefined;
  const json = (body: unknown, status = 200) => Response.json(body, { status });
  beforeEach(() => {
    sequence = 1;
    assignment = makeAssignment();
    historyCandidates = [];
    confirmedHistory = [];
    historyRequests = [];
    delayHistory = undefined;
    approvalCalls = [];
    waitItems = [];
    holdPage = undefined;
    detail = undefined;
    rosterStatus = 200;
    const location = {
      pathname: "/office/rooms/" + roomId,
      search: "",
      replace: vi.fn(),
    };
    vi.stubGlobal("location", location);
    vi.stubGlobal(
      "window",
      Object.assign(new EventTarget(), {
        setInterval,
        clearInterval,
        location,
      }),
    );
    vi.stubGlobal(
      "document",
      Object.assign(new EventTarget(), { visibilityState: "visible" }),
    );
    vi.mocked(observeRoom).mockImplementation((timeline, lifetime) => {
      store = timeline;
      return new Promise((resolve) =>
        lifetime.addEventListener("abort", () => resolve(), { once: true }),
      );
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (uri: string, init: RequestInit) => {
        const url = new URL(uri, "http://localhost");
        const path = url.pathname;
        if (path.endsWith("/office-collaboration")) {
          const ids = url.searchParams.get("assignment_ids")?.split(",") ?? [];
          historyRequests.push(ids);
          const assignments = confirmedHistory.filter((row) =>
            ids.includes(row.id),
          );
          if (delayHistory) await delayHistory;
          return json({ assignments });
        }
        if (path.endsWith("/office-roster"))
          return json(
            {
              room_name: "협업",
              read_only: false,
              permissions: ["can_view"],
              participants: members.map((author) => ({
                ...author,
                canMention: true,
                canRequest: true,
              })),
              agents: members.map(({ id }) => ({
                agent_id: id,
                role: "member",
                availability: "available",
              })),
              appearances: members.map(({ id }) => ({
                agent_id: id,
                version: 0,
                can_edit: false,
                appearance: null,
              })),
            },
            rosterStatus,
          );
        if (path.endsWith("/assignments")) {
          const { status, version, detailAllowed, waitReason, peerExchanges } =
            assignment;
          return json({
            items: ["queued", "running", "waiting"].includes(status)
              ? [
                  {
                    assignment_id: assignmentId,
                    task_id: taskId,
                    message_id: messageId,
                    attempt_no: 1,
                    version,
                    status,
                    assignee: sender,
                    detail_allowed: detailAllowed,
                    wait_reason: waitReason ?? undefined,
                    can_decide:
                      waitReason === "approval" ||
                      waitReason === "question" ||
                      undefined,
                    thread_id: threadId,
                    message_label: "협업 자료",
                    collaboration: { requestId, peerExchanges, handoff: assignment.handoff },
                  },
                  ...waitItems
                    .filter((item) => item.assignment_id !== assignmentId)
                    .map((row) => ({
                      assignment_id: row.assignment_id,
                      task_id: row.task_id,
                      message_id: row.message_id,
                      attempt_no: 1,
                      status: "waiting",
                      version: 1,
                      wait_reason: "approval",
                      can_decide: true,
                      assignee: row.assignee,
                      detail_allowed: true,
                      thread_id: row.thread_id,
                      message_label: row.message_label,
                    })),
                ]
              : [],
          });
        }
        if (path.endsWith("/work-items")) {
          approvalCalls.push(url);
          const offset = Number(url.searchParams.get("offset"));
          const page = {
            group: "decisions",
            total: waitItems.length,
            items: waitItems.slice(
              offset,
              offset + Number(url.searchParams.get("limit")),
            ),
          };
          if (holdPage) await holdPage(offset);
          return json(page);
        }
        if (
          detail &&
          (path.includes("/assignments/") || path.endsWith("/history"))
        )
          return detail(init.signal!);
        throw new Error("Unexpected office read " + path);
      }),
    );
    reader = new OfficeRoomReader(roomId);
    close = reader.open();
  });
  afterEach(() => {
    close();
    vi.resetAllMocks();
    vi.unstubAllGlobals();
  });

  async function start(
    withPublication = false,
    sources: (typeof message)[] = [],
  ) {
    await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledOnce());
    store.replace(
      roomPage.parse({
        version: 1,
        roomId,
        cursor: "initial",
        messages: withPublication ? [...sources, message] : sources,
        assignments: [assignment, ...historyCandidates],
        items: withPublication
          ? historyCandidates.length
            ? [published, publicFile]
            : [published]
          : [],
        participants: [],
      }),
    );
    vi.mocked(observeRoom).mock.calls[0][3]!.onLiveReady!();
  }
  async function enter(
    withPublication = false,
    sources: (typeof message)[] = [],
  ) {
    await start(withPublication, sources);
    await vi.waitFor(() =>
      expect(reader.getSnapshot().collaboration).toBeDefined(),
    );
  }
  function commit(changes: RoomChange[]) {
    const previous = store.getSnapshot();
    store.apply(changes, "live-" + ++sequence);
    vi.mocked(observeRoom).mock.calls[0][3]!.onLiveCommit(previous, changes);
  }
  function revise(overrides: Partial<RoomTimelineAssignment>) {
    assignment = makeAssignment({
      ...assignment,
      ...overrides,
      version: assignment.version + 1,
    });
    commit([{ kind: "assignment", data: assignment }]);
  }
  const current = () => reader.getSnapshot().collaboration;

  function setHistory() {
    assignment = makeAssignment({ status: "completed" });
    historyCandidates = [receiver, priorPeer];
    confirmedHistory = [receiver];
  }
  function expectPublications() {
    expect(current()?.publications).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          kind: "result",
          itemId: resultId,
          resultVersion: 1,
          canOpen: true,
        }),
        expect.objectContaining({
          kind: "file",
          fileVersionId: publicFile.fileVersionId,
          canOpen: true,
        }),
      ]),
    );
  }
  it.each(["redacted", "omitted"])(
    "requires a current bulk history grant for a completed handoff and clears its key when %s",
    async (denial) => {
      setHistory();
      let release!: () => void;
      delayHistory = new Promise<void>((resolve) => {
        release = resolve;
      });
      await start(true);
      await vi.waitFor(() => expect(historyRequests).toHaveLength(1));
      expect(historyRequests[0]).toEqual(
        expect.arrayContaining([receiver.id, priorPeer.id]),
      );
      expect(current()?.handoffs ?? []).toEqual([]);
      expect(
        await reader.openCollaborationTarget(
          { kind: "handoff", id: receiver.id },
          new AbortController().signal,
        ),
      ).toBeNull();
      release();
      await vi.waitFor(() =>
        expect(current()?.handoffs).toMatchObject([
          {
            id: receiver.id,
            toId: peer.id,
            resultId,
            resultVersion: 1,
            canOpen: true,
          },
        ]),
      );
      expect(current()?.cues).toEqual([]);
      expectPublications();
      expect(
        vi
          .mocked(fetch)
          .mock.calls.filter(([uri]) =>
            /\/agents\/|\/assignments\/[^/]+\/snapshot/.test(String(uri)),
          ),
      ).toEqual([]);
      delayHistory = undefined;
      confirmedHistory =
        denial === "omitted"
          ? []
          : [{ ...receiver, detailAllowed: false, handoff: undefined }];
      window.dispatchEvent(new Event("focus"));
      await vi.waitFor(() => expect(historyRequests).toHaveLength(2));
      await vi.waitFor(() => expect(current()?.handoffs).toEqual([]));
      expectPublications();
      expect(
        await reader.openCollaborationTarget(
          { kind: "handoff", id: receiver.id },
          new AbortController().signal,
        ),
      ).toBeNull();
      expect(historyRequests).toHaveLength(2);
    },
  );

  it("keeps a noninteractive handoff check only while the live roster leads a readable journal entry", async () => {
    assignment = makeAssignment({ handoff: receiver.handoff });
    const source = { ...message, id: messageId, assignmentId: undefined };
    await enter(true, [source]);
    expect(current()?.handoffs).toHaveLength(1);
    expect(current()?.awaitingHandoffs ?? []).toHaveLength(0);
    const reading = assignment;
    assignment = makeAssignment({ status: "completed" });
    await reader.refresh();
    expect(current()?.handoffs).toHaveLength(0);
    expect(current()?.awaitingHandoffs).toMatchObject([{
      assignmentId, version: reading.version, resultId, toId: sender.id,
    }]);
    expect(await reader.openCollaborationTarget(
      { kind: "handoff", id: assignmentId }, new AbortController().signal,
    )).toBeNull();
    commit([{ kind: "assignment", data: { ...reading, detailAllowed: false, handoff: undefined, version: 2 } }]);
    expect(current()?.awaitingHandoffs ?? []).toHaveLength(0);
  });

  it("immediately evicts only the private handoff after its recipient detail returns 404", async () => {
    setHistory();
    await enter(true);
    await vi.waitFor(() => expect(current()?.handoffs).toHaveLength(1));
    let denyDetail!: (response: Response) => void;
    const delayedDetail = new Promise<Response>((resolve) => {
      denyDetail = resolve;
    });
    const openDetail = vi.fn(() => delayedDetail);
    detail = openDetail;
    const selected = reader.openCollaborationTarget(
      { kind: "handoff", id: receiver.id },
      new AbortController().signal,
    );
    await vi.waitFor(() => expect(openDetail).toHaveBeenCalledOnce());
    const previousReads = historyRequests.length;
    let finishPreviousRead!: () => void;
    delayHistory = new Promise<void>((resolve) => {
      finishPreviousRead = resolve;
    });
    const refreshBeforeDenial = reader.refresh();
    await vi.waitFor(() =>
      expect(historyRequests).toHaveLength(previousReads + 1),
    );
    denyDetail(json({ detail: "Not found" }, 404));
    expect(await selected).toBeNull();
    expect(current()?.handoffs).toEqual([]);
    expectPublications();
    confirmedHistory = [];
    finishPreviousRead();
    await refreshBeforeDenial;
    expect(current()?.handoffs).toEqual([]);
    delayHistory = undefined;
    commit([{ kind: "item", data: { ...publicFile, version: 2 } }]);
    expect(current()?.handoffs ?? []).toEqual([]);
    await reader.refresh();
    expect(current()?.handoffs).toEqual([]);
    expectPublications();
  });

  it("opens a board with historical exchanges and never stages a retrospective conversation", async () => {
    assignment = makeAssignment({ peerExchanges: [exchange] });
    await enter();
    expect(current()?.board).toMatchObject([{ id: peerId, state: "asked" }]);
    expect(current()?.cues).toEqual([]);
    await reader.refresh();
    expect(current()?.cues).toEqual([]);
  });

  it.each([
    [true, true],
    [true, false],
    [false, true],
    [false, false],
  ])(
    "reauthorizes the reply to a witnessed question (allowed: %s, replied before reset: %s)",
    async (allowed, observedReply) => {
      await enter();
      revise({ peerExchanges: [exchange] });
      await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("asked"));
      if (observedReply) revise({ peerExchanges: [{ ...exchange, replied: true }] });
      store.clear("retrying", "snapshot-required");
      expect(current()).toBeUndefined();
      assignment = makeAssignment({
        ...assignment,
        status: "completed",
        version: assignment.version + 1,
        peerExchanges: [{ ...exchange, replied: true }],
      });
      confirmedHistory = allowed ? [assignment] : [];
      await enter();
      expect(current()?.board).toHaveLength(allowed ? 1 : 0);
      expect(current()?.cues).toEqual(
        allowed ? [expect.objectContaining({ kind: "replied", id: peerId, afterSnapshot: true })] : [],
      );
      await reader.refresh();
      expect(current()?.cues).toEqual([]);
    },
  );

  it.each([true, false])(
    "waits for a current grant when a reply's assignment leaves the active list (snapshot required: %s)",
    async (reset) => {
      await enter();
      revise({ peerExchanges: [exchange] });
      await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("asked"));
      const reply = [{ ...exchange, replied: true }];
      revise({ status: "queued", peerExchanges: reply });
      assignment = makeAssignment({
        ...assignment,
        status: "completed",
        version: assignment.version + 1,
      });
      await reader.refresh();
      expect(current()?.board).toEqual([]);
      expect(current()?.cues).toEqual([]);

      confirmedHistory = [assignment];
      if (reset) {
        store.clear("retrying", "snapshot-required");
        await enter();
      } else {
        commit([{ kind: "assignment", data: assignment }]);
        await reader.refresh();
      }
      expect(current()?.cues).toMatchObject([{ kind: "replied", id: peerId }]);
      await reader.refresh();
      expect(current()?.cues).toEqual([]);
    },
  );

  it.each([true, false])(
    "checks the completion that raced a snapshot read before replaying a reply (allowed: %s)",
    async (allowed) => {
      await enter();
      revise({ peerExchanges: [exchange] });
      await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("asked"));
      revise({ status: "queued", peerExchanges: [{ ...exchange, replied: true }] });
      store.clear("retrying", "snapshot-required");
      const other = { ...priorPeer, status: "completed" as const };
      historyCandidates = [other];
      const replies: { kind: string; id: string; afterSnapshot?: boolean }[] = [];
      const observed = new WeakSet<object>();
      const stop = reader.subscribe(() => {
        for (const cue of current()?.cues ?? []) {
          if (observed.has(cue)) continue;
          observed.add(cue);
          replies.push(cue);
        }
      });
      const beforeRead = historyRequests.length;
      let finish!: () => void;
      delayHistory = new Promise<void>(resolve => { finish = resolve; });
      await start();
      await vi.waitFor(() => expect(historyRequests.length).toBeGreaterThan(beforeRead));
      expect(historyRequests.at(-1)).not.toContain(assignmentId);
      revise({ status: "completed" });
      confirmedHistory = allowed ? [assignment] : [];
      delayHistory = undefined;
      finish();
      await vi.waitFor(() => expect(historyRequests.at(-1)).toContain(assignmentId));
      await vi.waitFor(() => expect(current()?.board).toHaveLength(allowed ? 1 : 0));
      confirmedHistory = [assignment];
      await reader.refresh();
      stop();
      expect(replies).toEqual(allowed
        ? [expect.objectContaining({ kind: "replied", id: peerId, afterSnapshot: true })] : []);
      expect(current()?.cues).toEqual([]);
    },
  );

  it.each([true, false])(
    "rechecks a live completion before applying an older active read (still readable: %s)",
    async (allowed) => {
      historyCandidates = [priorPeer];
      await enter();
      revise({ peerExchanges: [exchange] });
      await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("asked"));
      revise({ peerExchanges: [{ ...exchange, replied: true }] });
      await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("replied"));
      const before = historyRequests.length;
      let finish!: () => void;
      delayHistory = new Promise<void>(resolve => { finish = resolve; });
      const reading = reader.refresh();
      await vi.waitFor(() => expect(historyRequests.length).toBeGreaterThan(before));
      revise({ status: "completed" });
      expect(current()?.board[0]?.state).toBe("replied");
      confirmedHistory = allowed ? [assignment] : [];
      delayHistory = undefined;
      finish();
      await reading;
      expect(historyRequests.at(-1)).toContain(assignmentId);
      expect(current()?.board).toHaveLength(allowed ? 1 : 0);
      expect(current()?.cues).toEqual([]);
    },
  );

  it("uses a fresh authorized reply when it arrives before the journal for a witnessed question", async () => {
    await enter();
    revise({ peerExchanges: [exchange] });
    await vi.waitFor(() => expect(current()?.cues[0]?.kind).toBe("asked"));
    assignment = makeAssignment({
      ...assignment,
      status: "queued",
      peerExchanges: [{ ...exchange, replied: true }],
      version: assignment.version + 1,
    });
    await reader.refresh();
    expect(current()?.cues).toMatchObject([{ kind: "replied", id: peerId }]);
    commit([{ kind: "assignment", data: assignment }]);
    await reader.refresh();
    expect(current()?.cues).toEqual([]);
  });

  it("stages a live ask and reply once and clears its actors when the assignment is canceled", async () => {
    await enter();
    revise({ peerExchanges: [exchange] });
    await vi.waitFor(() =>
      expect(current()?.cues).toEqual([
        expect.objectContaining({
          kind: "asked",
          id: peerId,
          senderId: sender.id,
          recipientId: peer.id,
        }),
      ]),
    );
    revise({ peerExchanges: [{ ...exchange, replied: true }] });
    await vi.waitFor(() =>
      expect(current()?.cues).toContainEqual(
        expect.objectContaining({ kind: "replied", id: peerId }),
      ),
    );
    revise({ status: "canceled" });
    await vi.waitFor(() => expect(current()?.cues).toEqual([]));
    revise({ peerExchanges: [{ ...exchange, replied: true, late: true }] });
    await reader.refresh();
    expect(current()?.cues).toEqual([]);
  });

  it("keeps stale cards disabled on 429 and clears all collaboration projections on 503 or denial", async () => {
    assignment = makeAssignment({ peerExchanges: [exchange] });
    await enter();
    const target = { kind: "board", id: peerId } as const;
    store.setStatus("retrying");
    expect(current()?.board).toMatchObject([{ id: peerId }]);
    expect(current()?.cues).toEqual([]);
    expect(
      await reader.openCollaborationTarget(
        target,
        new AbortController().signal,
      ),
    ).toBeNull();
    store.clear("retrying");
    expect(current()).toBeUndefined();
    store.clear("denied");
    expect(current()).toBeUndefined();
  });

  it("reloads the approval-only queue on a real approval transition and leaves it alone for peer revisions", async () => {
    await enter();
    await vi.waitFor(() => expect(current()?.approvals.complete).toBe(true));
    const initialCount = approvalCalls.length;
    revise({ peerExchanges: [exchange] });
    await vi.waitFor(() =>
      expect(current()?.board).toMatchObject([{ id: peerId }]),
    );
    expect(approvalCalls).toHaveLength(initialCount);
    revise({ status: "waiting", waitReason: "question" });
    await vi.waitFor(() =>
      expect(reader.getSnapshot().staff?.assignments[0]?.wait_reason).toBe(
        "question",
      ),
    );
    expect(approvalCalls).toHaveLength(initialCount);
    revise({});
    await vi.waitFor(() =>
      expect(reader.getSnapshot().staff?.assignments[0]?.version).toBe(
        assignment.version,
      ),
    );
    expect(approvalCalls).toHaveLength(initialCount);
    waitItems = [approval];
    revise({ status: "waiting", waitReason: "approval" });
    await vi.waitFor(() =>
      expect(current()?.approvals).toMatchObject({
        total: 1,
        complete: true,
        items: [{ id: approvalId, agentId: sender.id, canOpen: true }],
      }),
    );
    expect(approvalCalls).toHaveLength(initialCount + 1);
    for (const url of approvalCalls) {
      expect(url.searchParams.get("group")).toBe("decisions");
      expect(url.searchParams.get("kind")).toBe("approval");
    }
    waitItems = [];
    revise({ status: "running", waitReason: null });
    await vi.waitFor(() =>
      expect(current()?.approvals).toMatchObject({ total: 0, items: [] }),
    );
  });

  it("clears a pending conversation and all target keys when the authorized roster is denied", async () => {
    await enter();
    revise({ peerExchanges: [exchange] });
    await vi.waitFor(() =>
      expect(current()?.cues).toMatchObject([{ kind: "asked", id: peerId }]),
    );
    rosterStatus = 404;
    await reader.refresh();
    expect(current()).toBeUndefined();
    expect(
      await reader.openCollaborationTarget(
        { kind: "board", id: peerId },
        new AbortController().signal,
      ),
    ).toBeNull();
  });

  it.each([0, 6])(
    "scrubs an approval after its source is hidden while the page at offset %i is in flight",
    async (offset) => {
      assignment = makeAssignment({
        status: "waiting",
        waitReason: "approval",
      });
      const source = roomMessage.parse({
        ...message,
        id: messageId,
        assignmentId: null,
        body: approval.message_label,
      });
      waitItems = [
        ...Array.from({ length: offset }, () => ({
          ...approval,
          assignment_id: crypto.randomUUID(),
          target_id: crypto.randomUUID(),
          message_id: crypto.randomUUID(),
          task_id: crypto.randomUUID(),
          request_id: crypto.randomUUID(),
        })),
        approval,
      ];
      let release!: () => void;
      const paused = new Promise<void>((resolve) => {
        release = resolve;
      });
      const atPage = vi.fn((currentOffset: number) =>
        currentOffset === offset ? paused : Promise.resolve(),
      );
      holdPage = atPage;
      await enter(false, [source]);
      if (offset)
        await vi.waitFor(() =>
          expect(current()?.approvals.items).toHaveLength(offset),
        );
      const append = offset ? reader.loadMoreApprovals() : Promise.resolve();
      await vi.waitFor(() => expect(atPage).toHaveBeenCalledWith(offset));
      const exposures: string[] = [];
      const unsubscribe = reader.subscribe(() => {
        const row = current()?.approvals.items.find(
          (item) => item.id === approvalId,
        );
        if (row && (row.label !== undefined || row.canOpen))
          exposures.push(row.id);
      });
      commit([
        {
          kind: "message",
          data: roomMessage.parse({
            ...source,
            version: 2,
            state: "hidden",
            body: null,
          }),
        },
      ]);
      release();
      await append;
      await vi.waitFor(() =>
        expect(
          current()?.approvals.items.find((item) => item.id === approvalId),
        ).toMatchObject({ label: undefined, canOpen: false }),
      );
      expect(exposures).toEqual([]);
      expect(
        await reader.openCollaborationTarget(
          { kind: "approval", id: approvalId },
          new AbortController().signal,
        ),
      ).toBeNull();
      unsubscribe();
    },
  );

  it("opens only a currently projected result at its pinned version, and drops a late authorized response after a purge", async () => {
    await enter(true);
    const row = current()!.publications[0];
    expect(row).toMatchObject({
      kind: "result",
      canOpen: true,
      resultVersion: 1,
    });
    const target = { kind: "published", id: row.id } as const;
    const caller = new AbortController();
    const response = () =>
      json({
        version: 1,
        roomId,
        cursor: "detail",
        messages: [message],
        assignments: [],
        items: [published],
        participants: [],
      });
    const read = vi.fn(async (_signal: AbortSignal) => response());
    detail = read;
    expect(
      await reader.openCollaborationTarget(
        { ...target, id: crypto.randomUUID() },
        caller.signal,
      ),
    ).toBeNull();
    expect(read).not.toHaveBeenCalled();
    expect(await reader.openCollaborationTarget(target, caller.signal)).toEqual(
      {
        kind: "room",
        href:
          "/projects/" +
          roomId +
          "?" +
          new URLSearchParams({ thread: threadId, msg: resultId }),
      },
    );
    let release!: (response: Response) => void;
    const delayed = new Promise<Response>((resolve) => {
      release = resolve;
    });
    read.mockReturnValueOnce(delayed);
    const pending = reader.openCollaborationTarget(target, caller.signal);
    await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    store.clear("denied");
    release(response());
    await expect(
      pending.catch((error: unknown) => {
        if (!(error instanceof DOMException && error.name === "AbortError"))
          throw error;
        return null;
      }),
    ).resolves.toBeNull();
  });
});
