import type { OfficePendingRequest } from "@moldy/room-client/office-room";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomChange,
  RoomTimelineAssignment,
  RoomTimelineState,
} from "@moldy/room-client/room-store";

export interface OfficeDispatch {
  assignmentId: string;
  agentId: string;
}

export interface OfficeDelivery extends OfficeDispatch {
  receivedAt: string;
  messageId: string;
}

export interface OfficeWorkEnding extends OfficeDispatch {
  status: Exclude<RoomTimelineAssignment["status"], ActiveAssignment["status"]>;
}

function ended(
  status: RoomTimelineAssignment["status"],
): status is OfficeWorkEnding["status"] {
  return (
    status === "completed" ||
    status === "failed" ||
    status === "canceled" ||
    status === "rejected"
  );
}

/** One subscription's live posts and their already observed assignments. */
export class OfficeDispatchTracker {
  private readonly posts = new Map<string, { receivedAt: string; seen: Set<string> }>();
  private readonly received = new Set<string>();
  private readonly active = new Map<
    string,
    { id: string; attempt: number; version: number }
  >();
  private readonly endings = new Map<
    string,
    { attempt: number; event: OfficeWorkEnding }
  >();

  readonly record = (
    previous: RoomTimelineState,
    changes: readonly RoomChange[],
  ): void => {
    const assignments = changes.flatMap((change) =>
      change.kind === "assignment" ? [change.data] : [],
    );
    for (const row of assignments) {
      const pending = this.endings.get(row.taskId);
      if (pending && pending.attempt < row.attemptNo)
        this.endings.delete(row.taskId);
      const known = this.active.get(row.taskId);
      const prior = previous.assignments.find((old) => old.id === row.id);
      const version = Math.max(
        prior?.version ?? 0,
        known?.id === row.id ? known.version : 0,
      );
      if (
        !ended(row.status) ||
        !version ||
        row.version <= version ||
        (prior && ended(prior.status)) ||
        row.assignee.kind !== "agent" ||
        !row.assignee.id ||
        (known && known.attempt > row.attemptNo)
      )
        continue;
      const replaced = (other: RoomTimelineAssignment) =>
        other.taskId === row.taskId && other.attemptNo > row.attemptNo;
      if (!previous.assignments.some(replaced) && !assignments.some(replaced))
        this.endings.set(row.taskId, {
          attempt: row.attemptNo,
          event: {
            assignmentId: row.id,
            agentId: row.assignee.id,
            status: row.status,
          },
        });
    }
    for (const change of changes) {
      if (change.kind !== "message") continue;
      const post = change.data;
      if (post.state !== "posted") {
        this.posts.delete(post.id);
        this.received.delete(post.id);
      } else if (
        post.workRequest === true &&
        post.version === 1 &&
        !this.posts.has(post.id) &&
        !previous.messages.some((existing) => existing.id === post.id)
      ) {
        this.posts.set(post.id, { receivedAt: post.createdAt, seen: new Set() });
        this.received.add(post.id);
      }
    }
  };

  rememberPending(rows: readonly OfficePendingRequest[]) {
    for (const { message_id: id, received_at: receivedAt } of rows)
      if (!this.posts.has(id)) this.posts.set(id, { receivedAt, seen: new Set() });
  }

  takeReceipts(visible: ReadonlySet<string>): string[] {
    const confirmed = [...this.received].filter((id) => visible.has(id));
    this.received.clear();
    return confirmed;
  }

  /** Only the current recipient's complete active work and roster may start a delivery. */
  take(
    assignments: readonly ActiveAssignment[],
    memberIds: ReadonlySet<string>,
    visible: readonly RoomTimelineAssignment[] = [],
  ): OfficeDelivery[] {
    const dispatches: OfficeDelivery[] = [];
    const deliver = (id: string, message: string, attempt: number, assignee: ActiveAssignment["assignee"]) => {
      const observed = this.posts.get(message);
      if (!observed || attempt !== 1 || observed.seen.has(id)) return;
      observed.seen.add(id);
      if (assignee.kind === "agent" && assignee.id && memberIds.has(assignee.id))
        dispatches.push({ assignmentId: id, agentId: assignee.id, receivedAt: observed.receivedAt, messageId: message });
    };
    this.active.clear();
    for (const row of assignments) {
      const pending = this.endings.get(row.task_id);
      if (pending && pending.attempt <= row.attempt_no)
        this.endings.delete(row.task_id);
      this.active.set(row.task_id, {
        id: row.assignment_id,
        version: row.version,
        attempt: row.attempt_no,
      });
      deliver(row.assignment_id, row.message_id, row.attempt_no, row.assignee);
    }
    for (const row of visible) deliver(row.id, row.messageId, row.attemptNo, row.assignee);
    return dispatches.sort((a, b) => Date.parse(a.receivedAt) - Date.parse(b.receivedAt));
  }

  takeEndings(memberIds: ReadonlySet<string>): OfficeWorkEnding[] {
    const result = [...this.endings.values()]
      .map(({ event }) => event)
      .filter(({ agentId }) => memberIds.has(agentId));
    this.endings.clear();
    return result;
  }

  suspend(): void {
    this.active.clear();
    this.endings.clear();
  }

  revalidatePosts(visible: ReadonlySet<string>): void {
    for (const id of this.posts.keys()) {
      if (!visible.has(id)) {
        this.posts.delete(id);
        this.received.delete(id);
      }
    }
  }

  reset(): void {
    this.posts.clear();
    this.received.clear();
    this.suspend();
  }
}
