import { describe, expect, it } from "vitest";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomTimelineAssignment,
  RoomTimelineItem,
  RoomTimelineState,
} from "@moldy/room-client/room-store";
import {
  findRoomObject,
  projectRoomCollaboration,
  type OfficeCollaborationCue,
} from "./room-collaboration";

const id = () => crypto.randomUUID();
const agent = (name: string) =>
  ({
    v: 1,
    kind: "agent",
    id: id(),
    displayName: name,
    isSelf: false,
  }) as const;
const sender = agent("Sender"),
  recipient = agent("Recipient"),
  members = new Set<string>([sender.id, recipient.id]);
const root = id(),
  resultId = id(),
  fileId = id();
const exchange = {
  id: id(),
  recipient,
  replied: false,
  question: "private transcript",
  detailAssignmentId: id(),
};
const assignment: RoomTimelineAssignment = {
  id: id(),
  requestId: id(),
  taskId: id(),
  messageId: root,
  attemptNo: 1,
  version: 4,
  status: "running",
  waitReason: null,
  assignee: sender,
  peerExchanges: [exchange],
  detailAllowed: true,
  canRetry: false,
  canCancel: false,
  canPublish: false,
  canFollowup: false,
};
const active: ActiveAssignment = {
  assignment_id: assignment.id,
  task_id: assignment.taskId,
  message_id: root,
  attempt_no: 1,
  version: 4,
  status: "running",
  assignee: sender,
  detail_allowed: true,
  collaboration: {
    requestId: assignment.requestId,
    peerExchanges: [
      {
        id: exchange.id,
        recipient,
        replied: false,
        detailAssignmentId: exchange.detailAssignmentId,
      },
    ],
  },
};
const approvals = { items: [], total: 0, complete: true };
const timeline: RoomTimelineState = {
  messages: [],
  assignments: [assignment],
  items: [],
  progress: [],
  participants: [],
  cursor: null,
  nextCursor: null,
  status: "ready",
  resetGeneration: 0,
};
const item: RoomTimelineItem = {
  id: resultId,
  kind: "result",
  status: "published",
  version: 2,
  resultVersion: 5,
  assignmentId: assignment.id,
  messageId: resultId,
  body: "result text",
};
const cue: OfficeCollaborationCue = {
  kind: "asked",
  id: exchange.id,
  key: "once",
  senderId: sender.id,
  recipientId: recipient.id,
};

describe("room collaboration current projection", () => {
  it("includes authorized off-window exchanges, stripping question and reply content", () => {
    const value = projectRoomCollaboration(
      { ...timeline, assignments: [] },
      [active],
      members,
      approvals,
      [cue, cue],
    );
    expect(value.board).toMatchObject([
      {
        id: exchange.id,
        requestId: assignment.requestId,
        senderId: sender.id,
        recipientId: recipient.id,
        state: "asked",
        canOpen: true,
      },
    ]);
    expect(value.cues).toEqual([cue]);
    const stored = projectRoomCollaboration(
      {
        ...timeline,
        assignments: [
          {
            ...assignment,
            status: "completed",
            peerExchanges: [
              { ...exchange, replied: true, reply: "secret reply" },
            ],
          },
        ],
      },
      [],
      members,
      approvals,
      [cue],
    );
    expect(stored.cues).toEqual([]);
    expect(stored.board[0].state).toBe("replied");
    expect(JSON.stringify(stored)).not.toMatch(
      /secret reply|private transcript/,
    );
  });
  it("prefers fresh equal-version metadata, newer committed versions and the current attempt", () => {
    const removed = {
      ...active,
      collaboration: { requestId: assignment.requestId },
    };
    expect(
      projectRoomCollaboration(timeline, [removed], members, approvals).board,
    ).toEqual([]);
    expect(
      projectRoomCollaboration(
        timeline,
        [{ ...removed, collaboration: undefined }],
        members,
        approvals,
      ).board,
    ).toEqual([]);
    const newer = {
      ...assignment,
      version: 5,
      peerExchanges: [{ ...exchange, replied: true }],
    };
    expect(
      projectRoomCollaboration(
        { ...timeline, assignments: [newer] },
        [removed],
        members,
        approvals,
      ).board[0].state,
    ).toBe("replied");
    const retry = { ...removed, assignment_id: id(), attempt_no: 2 };
    expect(
      projectRoomCollaboration(timeline, [active, retry], members, approvals)
        .board,
    ).toEqual([]);
    expect(
      projectRoomCollaboration(timeline, [], members, approvals).board,
    ).toEqual([]);
    expect(
      projectRoomCollaboration(
        timeline,
        [{ ...active, message_id: id() }],
        members,
        approvals,
      ).board,
    ).toEqual([]);
  });
  it("keeps canceled and late exchanges as history without replaying them", () => {
    const history = projectRoomCollaboration(
      {
        ...timeline,
        assignments: [
          {
            ...assignment,
            status: "canceled",
            peerExchanges: [exchange, { ...exchange, id: id(), late: true }],
          },
        ],
      },
      [],
      members,
      approvals,
      [cue],
    );
    expect(history.board.map((b) => b.state)).toEqual(["canceled", "late"]);
    expect(history.cues).toEqual([]);
  });
  it("scopes agent IDs independently of public thread access and clears rows on a tombstone", () => {
    const publicRow = {
      ...active,
      detail_allowed: false,
      collaboration: {
        requestId: assignment.requestId,
        peerExchanges: [{ id: exchange.id, recipient, replied: false }],
      },
    };
    const view = projectRoomCollaboration(
      timeline,
      [publicRow],
      new Set([sender.id]),
      approvals,
      [cue],
    );
    expect(view.board[0]).toMatchObject({
      senderId: sender.id,
      recipientId: undefined,
      detailAssignmentId: undefined,
      canOpen: true,
    });
    expect(view.cues).toEqual([]);
    const hidden = {
      id: root,
      threadId: root,
      replyToId: null,
      version: 2,
      state: "hidden",
      createdAt: "2026-12-05T00:00:00Z",
      body: null,
      author: sender,
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    } as const;
    const withdrawn = projectRoomCollaboration(
      { ...timeline, messages: [{ ...hidden, mentions: [] }] },
      [active],
      members,
      approvals,
      [cue],
    );
    expect(withdrawn.board).toEqual([]);
    expect(withdrawn.cues).toEqual([]);
  });
  it("derives a handoff only from the recipient's handoff and an exact published source version", () => {
    const h = {
      resultId,
      version: 5,
      purpose: "review",
      materials: [{ resultId: id(), version: 2 }],
    } as const;
    const receiving: RoomTimelineAssignment = {
      ...assignment,
      id: id(),
      taskId: id(),
      assignee: recipient,
      status: "completed",
      peerExchanges: [],
      handoff: { ...h, materials: [...h.materials] },
    };
    const rows = [
      { ...assignment, status: "completed" as const, peerExchanges: [] },
      receiving,
    ];
    const t = { ...timeline, items: [item], assignments: rows };
    const value = projectRoomCollaboration(t, [], members, approvals);
    expect(value.handoffs).toMatchObject([
      {
        id: receiving.id,
        resultId,
        resultVersion: 5,
        fromId: sender.id,
        toId: recipient.id,
        canOpen: true,
        materials: h.materials,
      },
    ]);
    expect(
      projectRoomCollaboration({ ...t, items: [] }, [], members, approvals)
        .handoffs[0].fromId,
    ).toBeUndefined();
    expect(
      projectRoomCollaboration(
        { ...t, items: [{ ...item, resultVersion: 6 }] },
        [],
        members,
        approvals,
      ).handoffs,
    ).toEqual([]);
    expect(
      projectRoomCollaboration(
        { ...t, assignments: [{ ...receiving, detailAllowed: false }] },
        [],
        members,
        approvals,
      ).handoffs,
    ).toEqual([]);
  });
  it("groups only actual final/aggregate publications with their request and skips previews", () => {
    const step = {
      purpose: "aggregate",
      output: "final",
      state: "completed",
    } as const;
    const file: RoomTimelineItem = {
      ...item,
      id: fileId,
      kind: "file",
      messageId: undefined,
      fileVersionId: fileId,
      resultVersion: undefined,
      name: "report.pdf",
    };
    const t = {
      ...timeline,
      assignments: [
        {
          ...assignment,
          peerExchanges: [],
          status: "completed",
          planStep: step,
        },
      ] as RoomTimelineAssignment[],
      items: [
        item,
        file,
        { ...item, id: id(), status: "preview" },
        { ...item, id: id(), resultVersion: undefined },
      ],
    };
    const value = projectRoomCollaboration(t, [], members, approvals);
    expect(value.board).toEqual([]);
    expect(value.steps).toMatchObject([{ id: assignment.id, ...step }]);
    expect(value.publications).toMatchObject([
      {
        id: "result:" + resultId + ":5",
        requestId: assignment.requestId,
        resultVersion: 5,
      },
      { id: "file:" + fileId, fileVersionId: fileId },
    ]);
    expect(value.publications[1].requestId).toBeUndefined();
    expect(JSON.stringify(value)).not.toContain("result text");
    expect(
      findRoomObject(value, {
        kind: "published",
        id: "result:" + resultId + ":4",
      }),
    ).toBeUndefined();
    expect(
      findRoomObject(value, {
        kind: "published",
        id: "result:" + resultId + ":5",
      })?.itemId,
    ).toBe(resultId);
    expect(
      findRoomObject(value, { kind: "board", id: "result:" + resultId + ":5" }),
    ).toBeUndefined();
  });
  it("attributes each pinned public result to its own visible message and shares only permitted output roles", () => {
    const first = { ...item, id: id(), resultVersion: 1 };
    first.messageId = first.id;
    const second = { ...first, id: id() };
    second.messageId = second.id;
    const step = {
      purpose: "aggregate",
      output: "final",
      state: "completed",
    } as const;
    const source = {
      ...assignment,
      status: "completed",
      planStep: step,
    } as const;
    const one: RoomTimelineState["messages"][number] = {
      id: first.id,
      threadId: root,
      assignmentId: assignment.id,
      replyToId: null,
      version: 1,
      state: "posted",
      createdAt: "2026-12-05T03:00:00Z",
      body: "result text",
      author: sender,
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    };
    const two = {
      ...one,
      id: second.id,
      author: recipient,
      createdAt: "2026-12-05T03:05:00Z",
    };
    const state: RoomTimelineState = {
      ...timeline,
      items: [first, second],
      assignments: [source],
      messages: [two, one],
    };
    const get = (value: RoomTimelineState) =>
      projectRoomCollaboration(value, [], members, approvals).publications;
    expect(get(state)).toMatchObject([
      {
        resultAuthorName: sender.displayName,
        createdAt: one.createdAt,
        resultOutput: "final",
        resultVersion: 1,
      },
      {
        resultAuthorName: recipient.displayName,
        createdAt: two.createdAt,
        resultOutput: "final",
        resultVersion: 1,
      },
    ]);
    const ordinary = get({
      ...state,
      assignments: [{ ...source, detailAllowed: false }],
    });
    expect(ordinary[0]).toMatchObject({
      resultAuthorName: sender.displayName,
      resultOutput: undefined,
    });
    expect(JSON.stringify(ordinary)).not.toContain(one.body);
    const olderMessage = get({
      ...state,
      messages: [{ ...one, version: 2 }, two],
    })[0];
    expect(olderMessage.resultAuthorName).toBeUndefined();
    expect(olderMessage.createdAt).toBeUndefined();
    const revoked = get({
      ...state,
      messages: [{ ...one, version: 2, state: "hidden", body: null }, two],
    });
    expect(revoked.map((row) => row.itemId)).toEqual([second.id]);
    expect(revoked[0].resultAuthorName).toBe(recipient.displayName);
  });
  it("preserves size and publication time for each exact public file with the same name and version", () => {
    const first: RoomTimelineItem = {
      id: fileId,
      kind: "file",
      fileVersionId: fileId,
      version: 1,
      name: "minutes.pdf",
      status: "published",
      body: null,
      assignmentId: null,
      byteSize: 0,
      createdAt: "2026-12-05T11:22:33Z",
    };
    const secondId = id();
    const second = {
      ...first,
      id: secondId,
      fileVersionId: secondId,
      byteSize: 4216,
      createdAt: "2026-12-05T11:22:34Z",
    };
    const files = projectRoomCollaboration(
      {
        ...timeline,
        items: [
          first,
          second,
          {
            ...first,
            id: id(),
            fileVersionId: id(),
            status: "preview",
            name: "private.pdf",
            byteSize: 999999,
          },
        ],
      },
      [],
      members,
      approvals,
    );
    expect(files.publications).toMatchObject([
      {
        id: "file:" + fileId,
        name: first.name,
        version: 1,
        byteSize: 0,
        createdAt: first.createdAt,
      },
      {
        id: "file:" + secondId,
        name: second.name,
        version: 1,
        byteSize: 4216,
        createdAt: second.createdAt,
      },
    ]);
    expect(JSON.stringify(files)).not.toMatch(/private.pdf|999999/);
  });
  it("scrubs a late approval page on source edits, terminal status, revoked access, or assignee redaction", () => {
    const threadId = id(),
      title = "🍊".repeat(160);
    const queue = {
      items: [
        {
          id: id(),
          assignmentId: assignment.id,
          agentId: sender.id,
          threadId,
          messageId: root,
          label: title,
          canOpen: true,
        },
      ],
      total: 1,
      complete: true,
    };
    const event = {
      ...assignment,
      status: "waiting",
      waitReason: "approval",
    } as const;
    const work = {
      ...active,
      status: "waiting",
      wait_reason: "approval",
      message_label: title,
      thread_id: threadId,
    } as const;
    const m = {
      id: root,
      threadId,
      replyToId: null,
      version: 2,
      state: "edited",
      createdAt: "2026-12-05T00:00:00Z",
      body: title + "tail",
      author: sender,
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    } as const;
    const t = {
      ...timeline,
      assignments: [event],
      messages: [{ ...m, mentions: [] }],
    };
    const project = (t: RoomTimelineState, a: ActiveAssignment[] = [work]) =>
      projectRoomCollaboration(t, a, members, queue).approvals.items[0];
    expect(project(t)).toMatchObject({
      canOpen: true,
      agentId: sender.id,
      label: title,
    });
    for (const changes of [
      { body: "changed" },
      { threadId: id() },
      { state: "hidden" as const, body: null },
    ]) {
      expect(
        project({ ...t, messages: [{ ...t.messages[0], ...changes }] }),
      ).toMatchObject({ canOpen: false, agentId: undefined, label: undefined });
    }
    expect(project(t, [])).toMatchObject({ canOpen: false, label: undefined });
    expect(
      project({
        ...t,
        assignments: [{ ...event, version: 5, status: "completed" }],
      }),
    ).toMatchObject({ canOpen: false, label: undefined });
    expect(
      project({
        ...t,
        assignments: [{ ...event, version: 5, detailAllowed: false }],
      }),
    ).toMatchObject({ canOpen: false, label: undefined });
    expect(
      project({
        ...t,
        assignments: [
          {
            ...event,
            version: 5,
            assignee: { kind: "anonymous", v: 1, isSelf: false },
          },
        ],
      }).agentId,
    ).toBeUndefined();
  });
  it("takes approval totals from the authorized approval queue and clears them on scope loss", () => {
    const queue = {
      items: [
        {
          id: id(),
          assignmentId: assignment.id,
          agentId: recipient.id,
          threadId: root,
          messageId: root,
          label: "private",
          canOpen: false,
        },
      ],
      total: 7,
      complete: false,
    };
    const value = projectRoomCollaboration(
      timeline,
      [],
      new Set([sender.id]),
      queue,
    );
    expect(value.approvals).toMatchObject({
      total: 7,
      complete: false,
      items: [{ agentId: undefined, label: undefined, canOpen: false }],
    });
    const denied = projectRoomCollaboration(
      { ...timeline, status: "denied" },
      [active],
      members,
      queue,
      [cue],
    );
    expect(denied).toMatchObject({
      approvals: { total: 0, items: [] },
      board: [],
      steps: [],
      publications: [],
      handoffs: [],
      cues: [],
    });
  });
});
