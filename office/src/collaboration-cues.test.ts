import { describe, expect, it } from "vitest";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import {
  RoomTimelineStore,
  type RoomTimelineAssignment,
  type RoomChange,
} from "@moldy/room-client/room-store";
import { roomAssignment, roomMessage } from "@moldy/room-client/room-types";
import { OfficeCollaborationTracker } from "./collaboration-cues";
import type {
  OfficeBoardExchange,
  OfficeHandoff,
  OfficeRoomCollaboration,
} from "./room-collaboration";

const sender = {
  kind: "agent",
  v: 1,
  id: crypto.randomUUID(),
  displayName: "연구원",
  isSelf: false,
} as const;
const recipient = { ...sender, id: crypto.randomUUID(), displayName: "편집자" };
const empty = new RoomTimelineStore(crypto.randomUUID()).getSnapshot();
const work = roomAssignment.parse({
  id: crypto.randomUUID(),
  taskId: crypto.randomUUID(),
  messageId: crypto.randomUUID(),
  requestId: crypto.randomUUID(),
  version: 4,
  attemptNo: 1,
  status: "running",
  assignee: sender,
  detailAllowed: true,
  canCancel: true,
  canPublish: false,
  canRetry: false,
});
const exchange = { id: crypto.randomUUID(), recipient, replied: false };
const asked = { ...work, version: 6, peerExchanges: [exchange] };
const replied = {
  ...asked,
  version: 8,
  peerExchanges: [{ ...exchange, replied: true }],
};
const source = { ...work, status: "completed" } as const;
const handoff = {
  resultId: crypto.randomUUID(),
  version: 3,
  purpose: "review",
} as const;
const receiving = {
  ...work,
  id: crypto.randomUUID(),
  assignee: recipient,
  attemptNo: 2,
  version: 1,
  status: "queued",
  handoff,
} as const;

function origin(row: RoomTimelineAssignment) {
  return {
    assignmentId: row.id,
    requestId: row.requestId,
    taskId: row.taskId,
    attemptNo: row.attemptNo,
    version: row.version,
    status: row.status,
  };
}
function board(
  row: RoomTimelineAssignment,
  fields: Partial<OfficeBoardExchange> = {},
): OfficeBoardExchange {
  const peer = row.peerExchanges![0];
  return {
    ...origin(row),
    messageId: row.messageId,
    id: peer.id,
    senderId: row.assignee.id,
    recipientId: peer.recipient.id,
    state: peer.replied ? "replied" : "asked",
    canOpen: true,
    ...fields,
  };
}
const envelope: OfficeHandoff = {
  ...origin(receiving),
  id: receiving.id,
  resultId: handoff.resultId,
  resultVersion: handoff.version,
  purpose: handoff.purpose,
  materials: [],
  fromId: sender.id,
  toId: recipient.id,
  canOpen: true,
};
function view(
  board: OfficeBoardExchange[] = [],
  handoffs: OfficeHandoff[] = [],
): OfficeRoomCollaboration {
  return {
    board,
    handoffs,
    publications: [],
    approvals: { items: [], total: 0, complete: true },
    cues: [],
  };
}
function commit(
  tracker: OfficeCollaborationTracker,
  previous: RoomTimelineAssignment[],
  ...rows: RoomTimelineAssignment[]
) {
  const changes: RoomChange[] = rows.map((data) => ({
    kind: "assignment",
    data,
  }));
  tracker.record({ ...empty, assignments: previous }, changes);
}

function activeRow(row: RoomTimelineAssignment): ActiveAssignment {
  if (
    row.status !== "queued" &&
    row.status !== "running" &&
    row.status !== "waiting"
  )
    throw new Error("Expected an active fixture assignment");
  return {
    assignment_id: row.id,
    task_id: row.taskId,
    message_id: row.messageId,
    attempt_no: row.attemptNo,
    version: row.version,
    status: row.status,
    assignee: row.assignee,
    detail_allowed: row.detailAllowed,
    collaboration: {
      requestId: row.requestId,
      peerExchanges: row.peerExchanges,
      handoff: row.handoff,
    },
  };
}

describe("live office collaboration", () => {
  it("retains a committed but unshown reply only for a server-requested re-read", () => {
    const complete = { ...replied, version: replied.version + 1, status: "completed" } as const;
    const confirmed = view([board(complete)]);
    for (const reset of ["snapshot", "ordinary", "withdrawn"] as const) {
      const tracker = new OfficeCollaborationTracker();
      commit(tracker, [work], asked);
      expect(tracker.take(view([board(asked)]))).toHaveLength(1);
      commit(tracker, [asked], replied);
      tracker.reset(reset !== "ordinary");
      const next = reset === "withdrawn" ? view() : confirmed;
      const recovered = tracker.take(next);
      if (reset === "snapshot") {
        expect(recovered).toMatchObject([
          { kind: "replied", id: exchange.id, afterSnapshot: true },
        ]);
      } else {
        expect(recovered).toEqual([]);
      }
      expect(tracker.take(confirmed)).toEqual([]);
    }
  });

  it("animates an observed reply when the parent has already finished before the next read", () => {
    const tracker = new OfficeCollaborationTracker();
    const complete = { ...replied, version: replied.version + 1, status: "completed" } as const;
    commit(tracker, [work], asked);
    expect(tracker.take(view([board(asked)]))).toMatchObject([{ kind: "asked" }]);
    commit(tracker, [asked], complete);
    const completedBoard = view([board(complete)]);
    expect(tracker.take(completedBoard)).toMatchObject([
      { kind: "replied", id: exchange.id },
    ]);
    expect(tracker.take(completedBoard)).toEqual([]);
    tracker.reset();
    expect(tracker.take(completedBoard)).toEqual([]);
  });

  it("raises one question and one reply for the same board card", () => {
    const tracker = new OfficeCollaborationTracker();
    const askedBoard = view([board(asked)]);
    const repliedBoard = view([board(replied)]);
    commit(tracker, [work], asked);
    const question = tracker.take(askedBoard);
    expect(question).toMatchObject([
      {
        kind: "asked",
        id: exchange.id,
        senderId: sender.id,
        recipientId: recipient.id,
      },
    ]);
    expect(tracker.take(askedBoard)).toEqual([]);
    commit(tracker, [asked], asked);
    expect(tracker.take(askedBoard)).toEqual([]);
    commit(tracker, [asked], replied);
    const answer = tracker.take(repliedBoard);
    expect(answer).toMatchObject([
      {
        kind: "replied",
        id: exchange.id,
        senderId: sender.id,
        recipientId: recipient.id,
      },
    ]);
    expect(answer[0].key).not.toBe(question[0].key);
    commit(tracker, [replied], replied, asked);
    expect(tracker.take(repliedBoard)).toEqual([]);
  });

  it("keeps snapshots, reconnects and a first sight of a finished conversation silent", () => {
    const tracker = new OfficeCollaborationTracker();
    expect(tracker.take(view([board(asked)]))).toEqual([]);
    commit(tracker, [asked], replied);
    tracker.reset();
    expect(tracker.take(view([board(replied)]))).toEqual([]);
    expect(tracker.take(view([], [envelope]))).toEqual([]);
    tracker.reset();
    commit(tracker, [work], replied);
    expect(tracker.take(view([board(replied)]))).toEqual([]);
  });

  it("accepts the first attempt of a request posted live and excludes unseen historical requests", () => {
    const tracker = new OfficeCollaborationTracker();
    const initial = { ...asked, version: 1 };
    const current = view([board(initial)]);
    commit(tracker, [], initial);
    expect(tracker.take(current)).toEqual([]);
    tracker.reset();
    const post = roomMessage.parse({
      id: work.messageId,
      threadId: work.messageId,
      version: 1,
      state: "posted",
      createdAt: new Date().toISOString(),
      author: sender,
      mentions: [],
      canEdit: false,
      canHide: false,
      canDelete: false,
    });
    tracker.record(empty, [{ kind: "message", data: post }]);
    tracker.record({ ...empty, messages: [post] }, [
      { kind: "assignment", data: initial },
    ]);
    expect(tracker.take(current)).toMatchObject([
      { kind: "asked", id: exchange.id },
    ]);
  });

  it("requires a newer visible assignment version", () => {
    const tracker = new OfficeCollaborationTracker();
    for (const version of [work.version, work.version - 1]) {
      const stale = { ...asked, version };
      commit(tracker, [work], stale);
      expect(tracker.take(view([board(stale)]))).toEqual([]);
    }
  });

  it("accepts the previous complete active read for work outside the timeline window", () => {
    const tracker = new OfficeCollaborationTracker();
    const active: ActiveAssignment = {
      assignment_id: work.id,
      task_id: work.taskId,
      message_id: work.messageId,
      attempt_no: 1,
      version: work.version,
      status: "running",
      assignee: sender,
      detail_allowed: true,
      collaboration: { requestId: work.requestId, peerExchanges: [] },
    };
    tracker.take(view(), [active]);
    commit(tracker, [], asked);
    expect(tracker.take(view([board(asked)]))).toMatchObject([
      { kind: "asked", id: exchange.id },
    ]);
  });

  it("tracks overlapping requests independently even when they share participants", () => {
    const tracker = new OfficeCollaborationTracker();
    const other = {
      ...work,
      id: crypto.randomUUID(),
      requestId: crypto.randomUUID(),
      messageId: crypto.randomUUID(),
      taskId: crypto.randomUUID(),
    };
    const otherAsked = {
      ...other,
      version: 6,
      peerExchanges: [{ ...exchange, id: crypto.randomUUID() }],
    };
    commit(tracker, [work, other], asked, otherAsked);
    const signals = tracker.take(view([board(otherAsked), board(asked)]));
    expect(signals.map((cue) => cue.id).sort()).toEqual(
      [exchange.id, otherAsked.peerExchanges[0].id].sort(),
    );
    expect(new Set(signals.map((cue) => cue.key)).size).toBe(2);
  });

  it("drops late replies and cancels pending gestures when the work stops or the recipient disappears", () => {
    const tracker = new OfficeCollaborationTracker();
    for (const status of ["canceled", "rejected"] as const) {
      tracker.reset();
      commit(tracker, [work], asked);
      const stopped = { ...asked, status, version: 7 };
      commit(tracker, [asked], stopped);
      expect(
        tracker.take(view([board(stopped, { state: "canceled" })])),
      ).toEqual([]);
      const late = {
        ...stopped,
        version: 8,
        peerExchanges: [{ ...exchange, replied: false, late: true }],
      };
      commit(tracker, [stopped], late);
      expect(tracker.take(view([board(late, { state: "late" })]))).toEqual([]);
    }
    tracker.reset();
    commit(tracker, [work], asked);
    expect(
      tracker.take(view([board(asked, { recipientId: undefined })])),
    ).toEqual([]);
    expect(tracker.take(view([board(asked)]))).toEqual([]);
  });

  it("drops a pending question after a newer attempt supersedes its assignment", () => {
    const tracker = new OfficeCollaborationTracker();
    const retry = {
      ...work,
      id: crypto.randomUUID(),
      attemptNo: 2,
      version: 1,
    };
    commit(tracker, [work], asked);
    commit(tracker, [asked], retry);
    expect(tracker.take(view([board(asked)]))).toEqual([]);
  });

  it("recognizes a handoff when the first committed event already points to a running worker", () => {
    const tracker = new OfficeCollaborationTracker();
    const running = { ...receiving, version: 4, status: "running" } as const;
    const current = view([], [{ ...envelope, ...origin(running) }]);
    commit(tracker, [source], running);
    expect(tracker.take(current, [activeRow(running)])).toMatchObject([
      { kind: "handoff", id: receiving.id, fromId: sender.id, toId: recipient.id },
    ]);
    commit(tracker, [source, running], { ...running, version: 5 });
    expect(tracker.take(current)).toEqual([]);
    tracker.reset();
    commit(tracker, [source, running], running);
    expect(tracker.take(current)).toEqual([]);
    tracker.reset();
    commit(tracker, [], running);
    expect(tracker.take(current)).toEqual([]);
  });

  it("delivers the verified result version once to the new assignment's recipient", () => {
    const tracker = new OfficeCollaborationTracker();
    commit(tracker, [source], receiving);
    const current = view([], [envelope]);
    expect(tracker.take(current)).toMatchObject([
      {
        kind: "handoff",
        id: receiving.id,
        fromId: sender.id,
        toId: recipient.id,
      },
    ]);
    commit(tracker, [source, receiving], { ...receiving, version: 2 });
    expect(tracker.take(current)).toEqual([]);
  });

  it("discards unverified versions, withdrawn envelopes and unresolved handoff participants", () => {
    for (const invalid of [
      [],
      [{ ...envelope, fromId: undefined }],
      [{ ...envelope, toId: undefined }],
      [{ ...envelope, resultId: crypto.randomUUID() }],
      [{ ...envelope, resultVersion: 4 }],
      [{ ...envelope, toId: sender.id }],
    ]) {
      const tracker = new OfficeCollaborationTracker();
      commit(tracker, [source], receiving);
      expect(tracker.take(view([], invalid))).toEqual([]);
      expect(tracker.take(view([], [envelope]))).toEqual([]);
    }
  });
});

const newReceiver = { ...receiving, handoff: undefined };
const handoffBefore = {
  ...newReceiver,
  version: 4,
  status: "running",
} as const;
const handoffAfter = { ...handoffBefore, version: 6, handoff };
const questionBeforeReply = { ...asked, version: 4 };
const answer = { ...replied, version: 6 };
const races = [
  {
    kind: "asked",
    before: work,
    after: asked,
    oldView: view(),
    newView: view([board(asked)]),
    id: exchange.id,
  },
  {
    kind: "replied",
    before: questionBeforeReply,
    after: answer,
    oldView: view([board(questionBeforeReply)]),
    newView: view([board(answer)]),
    id: exchange.id,
  },
  {
    kind: "handoff",
    before: handoffBefore,
    after: handoffAfter,
    oldView: view(),
    newView: view([], [{ ...envelope, ...origin(handoffAfter) }]),
    id: receiving.id,
  },
] as const;

describe.each(races)("ordered GET and journal for $kind", (scenario) => {
  function start(tracker = new OfficeCollaborationTracker()) {
    if (scenario.kind === "handoff") {
      commit(tracker, [source], newReceiver);
      commit(tracker, [newReceiver], scenario.before);
    } else commit(tracker, [], scenario.before);
    expect(
      tracker.take(scenario.oldView, [activeRow(scenario.before)]),
    ).toEqual([]);
    return tracker;
  }

  it("waits for the matching live frame when a complete read gets there first", () => {
    const tracker = start();
    expect(tracker.take(scenario.newView, [activeRow(scenario.after)])).toEqual(
      [],
    );
    commit(tracker, [scenario.before], scenario.after);
    expect(
      tracker.take(scenario.newView, [activeRow(scenario.after)]),
    ).toMatchObject([{ kind: scenario.kind, id: scenario.id }]);
    commit(tracker, [scenario.after], scenario.after);
    expect(tracker.take(scenario.newView, [activeRow(scenario.after)])).toEqual(
      [],
    );
  });

  it("preserves the pending live cue while a preceding read returns an older version", () => {
    const tracker = start();
    commit(tracker, [scenario.before], scenario.after);
    expect(
      tracker.take(scenario.oldView, [activeRow(scenario.before)]),
    ).toEqual([]);
    expect(
      tracker.take(scenario.newView, [activeRow(scenario.after)]),
    ).toMatchObject([{ kind: scenario.kind, id: scenario.id }]);
    expect(tracker.take(scenario.newView, [activeRow(scenario.after)])).toEqual(
      [],
    );
  });

  it("drops a live cue when the source is redacted at the same assignment version", () => {
    const tracker = start();
    commit(tracker, [scenario.before], scenario.after);
    const redacted = {
      ...scenario.after,
      peerExchanges: [],
      handoff: undefined,
      detailAllowed: false,
    };
    commit(tracker, [scenario.after], redacted);
    expect(tracker.take(scenario.newView, [activeRow(scenario.after)])).toEqual(
      [],
    );
  });

  it("keeps a live cue when a read started earlier returns an empty projection", () => {
    const tracker = start();
    const earlier = tracker.readStart();
    commit(tracker, [scenario.before], scenario.after);
    expect(tracker.take(view(), [], earlier)).toEqual([]);
    const current = [activeRow(scenario.after)];
    expect(
      tracker.take(scenario.newView, current, tracker.readStart()),
    ).toMatchObject([{ kind: scenario.kind, id: scenario.id }]);
    expect(
      tracker.take(scenario.newView, current, tracker.readStart()),
    ).toEqual([]);
  });

  it.each(["current", "unmarked"])(
    "retires the cue when a %s authoritative read confirms absence",
    (read) => {
      const tracker = start();
      commit(tracker, [scenario.before], scenario.after);
      const token = read === "current" ? tracker.readStart() : undefined;
      expect(tracker.take(view(), [], token)).toEqual([]);
      expect(
        tracker.take(
          scenario.newView,
          [activeRow(scenario.after)],
          tracker.readStart(),
        ),
      ).toEqual([]);
    },
  );

  it("excludes a read from the previous room or organization even when its IDs still match", () => {
    const tracker = start();
    const previousRoom = tracker.readStart();
    commit(tracker, [scenario.before], scenario.after);
    tracker.reset();
    const current = [activeRow(scenario.after)];
    expect(tracker.take(scenario.newView, current, previousRoom)).toEqual([]);
    expect(
      tracker.take(scenario.newView, current, tracker.readStart()),
    ).toEqual([]);

    tracker.reset();
    start(tracker);
    commit(tracker, [scenario.before], scenario.after);
    expect(tracker.take(scenario.newView, current, previousRoom)).toEqual([]);
    expect(
      tracker.take(scenario.newView, current, tracker.readStart()),
    ).toMatchObject([{ kind: scenario.kind, id: scenario.id }]);
  });
});

it("remembers the off-window active baseline when GET leads the journal", () => {
  const tracker = new OfficeCollaborationTracker();
  expect(tracker.take(view(), [activeRow(work)])).toEqual([]);
  expect(tracker.take(view([board(asked)]), [activeRow(asked)])).toEqual([]);
  commit(tracker, [], asked);
  expect(tracker.take(view([board(asked)]), [activeRow(asked)])).toMatchObject([
    { kind: "asked", id: exchange.id },
  ]);
  expect(tracker.take(view([board(asked)]), [activeRow(asked)])).toEqual([]);
});

it("stays silent on reconnect when the pending transition returned only as replay", () => {
  const tracker = new OfficeCollaborationTracker();
  tracker.take(view(), [activeRow(work)]);
  commit(tracker, [work], asked);
  tracker.reset();
  expect(tracker.take(view([board(asked)]), [activeRow(asked)])).toEqual([]);
  commit(tracker, [asked], { ...asked, version: 7 });
  expect(tracker.take(view([board({ ...asked, version: 7 })]))).toEqual([]);
});
