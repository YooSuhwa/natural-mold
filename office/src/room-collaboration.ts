import { reconcileWork } from "./room-work";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomTimelineState,
  RoomTimelineAuthor,
  RoomTimelineAssignment,
} from "@moldy/room-client/room-store";

export type OfficeRoomObject = {
  kind: "board" | "handoff" | "published" | "approval";
  id: string;
};
export type OfficeCollaborationCue =
  | {
      kind: "asked" | "replied";
      key: string;
      id: string;
      senderId: string;
      recipientId: string;
      afterSnapshot?: true;
    }
  | { kind: "handoff"; key: string; id: string; fromId: string; toId: string };

type AssignmentOrigin = {
  requestId: string;
  assignmentId: string;
  taskId: string;
  attemptNo: number;
  version: number;
  status: RoomTimelineAssignment["status"];
};
export interface OfficeBoardExchange extends AssignmentOrigin {
  id: string;
  messageId: string;
  detailAssignmentId?: string;
  senderId?: string;
  recipientId?: string;
  state: "asked" | "replied" | "late" | "canceled";
  canOpen: boolean;
}
export interface OfficeHandoff extends AssignmentOrigin {
  id: string;
  fromId?: string;
  toId?: string;
  resultId: string;
  resultVersion: number;
  materials: { resultId: string; version: number }[];
  purpose: NonNullable<RoomTimelineAssignment["handoff"]>["purpose"];
  canOpen: boolean;
}
export interface OfficePublication {
  id: string;
  itemId: string;
  requestId?: string;
  kind: "result" | "file";
  version: number;
  resultVersion?: number;
  resultAuthorName?: string;
  resultOutput?: OfficePlanStep["output"];
  fileVersionId?: string;
  name?: string;
  byteSize?: number;
  createdAt?: string;
  canOpen: boolean;
}
export interface OfficeApproval {
  id: string;
  assignmentId: string;
  agentId?: string;
  threadId: string;
  messageId: string;
  label?: string;
  canOpen: boolean;
}
export type OfficePlanStep = NonNullable<RoomTimelineAssignment["planStep"]> & {
  id: string;
  requestId: string;
  assignmentId: string;
  agentId?: string;
};
export interface OfficeRoomCollaboration {
  steps?: OfficePlanStep[];
  board: OfficeBoardExchange[];
  handoffs: OfficeHandoff[];
  awaitingHandoffs?: Omit<OfficeHandoff, "id" | "status" | "canOpen" | "fromId">[];
  publications: OfficePublication[];
  approvals: { items: OfficeApproval[]; total: number; complete: boolean };
  cues: OfficeCollaborationCue[];
}

type ObjectsByKind = {
  board: OfficeBoardExchange;
  handoff: OfficeHandoff;
  published: OfficePublication;
  approval: OfficeApproval;
};
export function findRoomObject<K extends keyof ObjectsByKind>(
  current: OfficeRoomCollaboration,
  selection: { kind: K; id: string },
): ObjectsByKind[K] | undefined {
  const rows: { [P in keyof ObjectsByKind]: readonly ObjectsByKind[P][] } = {
    board: current.board,
    handoff: current.handoffs,
    published: current.publications,
    approval: current.approvals.items,
  };
  return rows[selection.kind]?.find((row) => row.id === selection.id);
}

type AssignmentSource = {
  origin: AssignmentOrigin;
  messageId: string;
  assignee: RoomTimelineAuthor;
  detailAllowed: boolean;
  peerExchanges?: NonNullable<
    ActiveAssignment["collaboration"]
  >["peerExchanges"];
  handoff?: RoomTimelineAssignment["handoff"];
  planStep?: RoomTimelineAssignment["planStep"];
};

function latest<T>(
  rows: readonly T[],
  id: (row: T) => string,
  version: (row: T) => number,
) {
  const map = new Map<string, T>();
  for (const row of rows) {
    const old = map.get(id(row));
    if (!old || version(row) >= version(old)) map.set(id(row), row);
  }
  return map;
}

function sources(
  timeline: RoomTimelineState,
  active: readonly ActiveAssignment[],
) {
  const events = latest(
    timeline.assignments,
    (a) => a.id,
    (a) => a.version,
  );
  const rows = latest(
    active,
    (a) => a.assignment_id,
    (a) => a.version,
  );
  const attempts = new Map<string, number>();
  for (const a of events.values())
    attempts.set(a.taskId, Math.max(attempts.get(a.taskId) ?? 0, a.attemptNo));
  for (const a of rows.values())
    attempts.set(
      a.task_id,
      Math.max(attempts.get(a.task_id) ?? 0, a.attempt_no),
    );
  const result = new Map<string, AssignmentSource>();
  for (const id of new Set([...events.keys(), ...rows.keys()])) {
    const e = events.get(id),
      a = rows.get(id);
    if (
      e &&
      a &&
      (e.taskId !== a.task_id ||
        e.attemptNo !== a.attempt_no ||
        e.messageId !== a.message_id ||
        (a.collaboration && a.collaboration.requestId !== e.requestId) ||
        (e.assignee.id &&
          a.assignee.id &&
          (a.assignee.kind !== e.assignee.kind ||
            a.assignee.id !== e.assignee.id)))
    )
      continue;
    if (a && (!e || a.version >= e.version)) {
      if (attempts.get(a.task_id) !== a.attempt_no || !a.collaboration)
        continue;
      const c = a.collaboration;
      result.set(id, {
        origin: {
          requestId: c.requestId,
          assignmentId: id,
          taskId: a.task_id,
          attemptNo: a.attempt_no,
          version: a.version,
          status: a.status,
        },
        messageId: a.message_id,
        assignee:
          e?.version === a.version && !e.assignee.id ? e.assignee : a.assignee,
        detailAllowed:
          a.detail_allowed && (e?.version !== a.version || e.detailAllowed),
        peerExchanges: c.peerExchanges,
        planStep: c.planStep,
        handoff: c.handoff,
      });
    } else if (e) {
      const inProgress =
        e.status === "running" ||
        e.status === "waiting" ||
        e.status === "queued";
      if (inProgress && (!a || attempts.get(e.taskId) !== e.attemptNo))
        continue;
      result.set(id, {
        origin: {
          requestId: e.requestId,
          assignmentId: id,
          taskId: e.taskId,
          attemptNo: e.attemptNo,
          version: e.version,
          status: e.status,
        },
        messageId: e.messageId,
        assignee: e.assignee,
        detailAllowed: e.detailAllowed,
        peerExchanges: e.peerExchanges,
        planStep: e.planStep,
        handoff: e.handoff,
      });
    }
  }
  return result;
}

export function projectRoomCollaboration(
  timeline: RoomTimelineState,
  active: readonly ActiveAssignment[],
  memberIds: ReadonlySet<string>,
  approvals: OfficeRoomCollaboration["approvals"],
  cues: readonly OfficeCollaborationCue[] = [],
): OfficeRoomCollaboration {
  const result: OfficeRoomCollaboration = {
    board: [],
    handoffs: [],
    publications: [],
    steps: [],
    approvals: { items: [], total: 0, complete: false },
    cues: [],
  };
  if (timeline.status !== "ready") return result;
  const messages = latest(
    timeline.messages,
    (m) => m.id,
    (m) => m.version,
  );
  const items = latest(
    timeline.items,
    (item) => item.id,
    (item) => item.version,
  );
  const readable = (messageId: string) => {
    const message = messages.get(messageId);
    return (
      !message ||
      ((message.state === "posted" || message.state === "edited") &&
        Boolean(message.body))
    );
  };
  const member = (author: RoomTimelineAuthor | undefined) =>
    author?.kind === "agent" && author.id && memberIds.has(author.id)
      ? author.id
      : undefined;

  const rows = sources(timeline, active);
  const pins = new Map<string, OfficePublication>();
  for (const item of items.values()) {
    if (item.status !== "published") continue;
    if (
      item.kind === "result" &&
      item.resultVersion &&
      item.messageId === item.id &&
      readable(item.id)
    ) {
      const id = "result:" + item.id + ":" + item.resultVersion;
      const source = item.assignmentId
        ? rows.get(item.assignmentId)
        : undefined;
      const step =
        source?.detailAllowed && readable(source.messageId)
          ? source.planStep
          : undefined;
      const message = messages.get(item.id);
      const publicMessage =
        message &&
        message.version === item.resultVersion &&
        message.assignmentId === item.assignmentId &&
        message.body === item.body
          ? message
          : undefined;
      pins.set(id, {
        id,
        itemId: item.id,
        requestId:
          step?.output === "final" || step?.purpose === "aggregate"
            ? source?.origin.requestId
            : undefined,
        kind: "result",
        resultVersion: item.resultVersion,
        resultAuthorName: publicMessage?.author.displayName,
        createdAt: publicMessage?.createdAt,
        resultOutput: step?.output,
        version: item.version,
        canOpen: true,
      });
    } else if (
      item.kind === "file" &&
      item.fileVersionId &&
      (!item.messageId || readable(item.messageId))
    ) {
      const id = "file:" + item.fileVersionId;
      pins.set(id, {
        id,
        itemId: item.id,
        kind: "file",
        fileVersionId: item.fileVersionId,
        version: item.version,
        name: item.name,
        byteSize: item.byteSize,
        createdAt: item.createdAt,
        canOpen: true,
      });
    }
  }
  result.publications = [...pins.values()];
  const board = new Map<string, OfficeBoardExchange>();
  for (const {
    origin,
    messageId,
    assignee,
    detailAllowed,
    peerExchanges,
    handoff,
    planStep,
  } of rows.values()) {
    if (!readable(messageId)) continue;
    const agentId = member(assignee);
    for (const exchange of peerExchanges ?? []) {
      const state = exchange.late
        ? "late"
        : exchange.replied
          ? "replied"
          : origin.status === "canceled" ||
              origin.status === "rejected" ||
              origin.status === "failed"
            ? "canceled"
            : "asked";
      const detailAssignmentId = exchange.detailAssignmentId;
      board.set(exchange.id, {
        ...origin,
        id: exchange.id,
        messageId,
        senderId: agentId,
        recipientId: member(exchange.recipient),
        detailAssignmentId,
        state,
        canOpen: true,
      });
    }
    if (!detailAllowed) continue;
    if (planStep) {
      const awaiting = planStep.output === "contribution" && [...items.values()].some(item =>
        item.kind === "result" && item.assignmentId === origin.assignmentId &&
        item.status === "preview" && item.canPublish);
      result.steps!.push({
        id: origin.assignmentId,
        assignmentId: origin.assignmentId,
        requestId: origin.requestId,
        agentId,
        ...planStep,
        // The plan can still be running while an individual contributor has finished.
        state: planStep.state === "stopped" || ["failed", "canceled", "rejected"].includes(origin.status)
          ? "stopped" : origin.status === "completed"
            ? awaiting ? "awaiting_publication" : "completed"
            : planStep.state,
      });
    }
    if (handoff) {
      const materials = (handoff.materials ?? []).map(
        ({ resultId, version }) => ({ resultId, version }),
      );
      const canOpen = [handoff, ...materials].every(
        (ref) =>
          readable(ref.resultId) &&
          (!items.has(ref.resultId) ||
            pins.has("result:" + ref.resultId + ":" + ref.version)),
      );
      if (!canOpen) continue;
      const sourceId = items.get(handoff.resultId)?.assignmentId;
      const source = sourceId ? rows.get(sourceId) : undefined;
      result.handoffs.push({
        ...origin,
        id: origin.assignmentId,
        resultId: handoff.resultId,
        resultVersion: handoff.version,
        materials,
        purpose: handoff.purpose,
        fromId:
          source && readable(source.messageId)
            ? member(source.assignee)
            : undefined,
        toId: agentId,
        canOpen,
      });
    }
  }
  result.board = [...board.values()];
  const work = approvals.items.length
    ? new Map(
        reconcileWork(active, timeline).map((row) => [row.assignment_id, row]),
      )
    : new Map<string, ActiveAssignment>();
  result.approvals = {
    total: approvals.total,
    complete: approvals.complete,
    items: approvals.items.map(
      ({ id, assignmentId, threadId, messageId, label, agentId, canOpen }) => {
        const row = work.get(assignmentId);
        const message = messages.get(messageId);
        const labelCurrent =
          !message ||
          (readable(messageId) &&
            message.threadId === threadId &&
            (label === undefined ||
              Array.from(message.body ?? "")
                .slice(0, 160)
                .join("") === label));
        const current =
          row &&
          row.message_id === messageId &&
          row.status === "waiting" &&
          (!row.wait_reason || row.wait_reason === "approval") &&
          row.detail_allowed &&
          labelCurrent;
        const open = Boolean(canOpen && current);
        return {
          id,
          assignmentId,
          threadId,
          messageId,
          canOpen: open,
          label: open ? label : undefined,
          agentId:
            current && agentId && member(row.assignee) === agentId
              ? agentId
              : undefined,
        };
      },
    ),
  };
  const seen = new Set<string>();
  result.cues = cues.filter((cue) => {
    if (seen.has(cue.key)) return false;
    const current =
      cue.kind === "handoff"
        ? result.handoffs.some(
            (h) =>
              h.id === cue.id &&
              h.canOpen &&
              h.fromId === cue.fromId &&
              h.toId === cue.toId,
          )
        : result.board.some(
            (b) =>
              b.id === cue.id &&
              ["queued", "running", "waiting"].includes(b.status) &&
              b.state === cue.kind &&
              b.senderId === cue.senderId &&
              b.recipientId === cue.recipientId,
          );
    if (current) seen.add(cue.key);
    return current;
  });
  return result;
}
