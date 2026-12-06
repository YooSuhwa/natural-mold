import { readOfficeHistoricalAssignments } from "@moldy/room-client/office-history";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomTimelineAssignment,
  RoomTimelineState,
} from "@moldy/room-client/room-store";

function terminal(row: RoomTimelineAssignment) {
  return !["running", "waiting", "queued"].includes(row.status);
}

function candidates(
  timeline: RoomTimelineState,
  activeIds: ReadonlySet<string>,
) {
  const latest = new Map<string, RoomTimelineAssignment>();
  if (timeline.status !== "ready") return latest;
  for (const row of timeline.assignments) {
    if (row.version >= (latest.get(row.id)?.version ?? 0))
      latest.set(row.id, row);
  }
  const hidden = new Set(
    timeline.messages
      .filter((m) => m.state === "deleted" || m.state === "hidden" || !m.body)
      .map((m) => m.id),
  );
  for (const [id, row] of latest) {
    const hasMetadata =
      row.peerExchanges?.length ||
      (row.detailAllowed && (row.planStep || row.handoff));
    if (
      !terminal(row) ||
      activeIds.has(id) ||
      hidden.has(row.messageId) ||
      !hasMetadata
    )
      latest.delete(id);
  }
  return latest;
}

function sameAttempt(
  source: RoomTimelineAssignment,
  current: RoomTimelineAssignment,
) {
  return (
    source.id === current.id &&
    source.requestId === current.requestId &&
    source.taskId === current.taskId &&
    source.attemptNo === current.attemptNo &&
    source.messageId === current.messageId &&
    source.status === current.status &&
    source.version <= current.version &&
    (!source.assignee.id ||
      !current.assignee.id ||
      (source.assignee.kind === current.assignee.kind &&
        source.assignee.id === current.assignee.id))
  );
}

function withoutCollaboration(
  row: RoomTimelineAssignment,
): RoomTimelineAssignment {
  if (
    !row.peerExchanges?.length &&
    !row.handoff &&
    !row.planStep &&
    !row.detailAllowed
  )
    return row;
  return {
    ...row,
    detailAllowed: false,
    peerExchanges: undefined,
    handoff: undefined,
    planStep: undefined,
  };
}

/** A timeline retains old grants. Only a current room-scoped read can republish historical collaboration. */
export class OfficeHistoricalCollaboration {
  private request?: AbortController;
  private confirmed?: {
    generation: number;
    signal: AbortSignal;
    rows: Map<RoomTimelineAssignment, RoomTimelineAssignment>;
  };

  constructor(private readonly roomId: string) {}

  reset() {
    this.request?.abort();
    this.request = undefined;
    this.confirmed = undefined;
  }

  async refresh(
    timeline: RoomTimelineState,
    active: readonly ActiveAssignment[],
    signal: AbortSignal,
  ): Promise<void> {
    this.reset();
    signal.throwIfAborted();
    const sources = candidates(
      timeline,
      new Set(active.map((row) => row.assignment_id)),
    );
    if (!sources.size) return;
    const request = new AbortController();
    this.request = request;
    const combined = AbortSignal.any([request.signal, signal]);
    try {
      const current = await readOfficeHistoricalAssignments(
        this.roomId,
        [...sources.keys()],
        combined,
      );
      combined.throwIfAborted();
      const rows = new Map<RoomTimelineAssignment, RoomTimelineAssignment>();
      for (const row of current) {
        const source = sources.get(row.id);
        if (source && sameAttempt(source, row)) rows.set(source, row);
      }
      this.confirmed = {
        generation: timeline.resetGeneration,
        signal: combined,
        rows,
      };
    } catch (error) {
      if (this.request === request) throw error;
    } finally {
      if (this.request === request) this.request = undefined;
    }
  }

  project(
    timeline: RoomTimelineState,
    active: readonly ActiveAssignment[],
    liveCompletions?: ReadonlySet<RoomTimelineAssignment>,
  ): RoomTimelineState {
    const activeIds = new Set(active.map((row) => row.assignment_id));
    const sources = candidates(timeline, activeIds);
    const confirmation = this.confirmed;
    const rows =
      confirmation?.generation === timeline.resetGeneration &&
      !confirmation.signal.aborted
        ? confirmation.rows
        : undefined;
    const assignments = timeline.assignments.map((row) => {
      if (!terminal(row) && activeIds.has(row.id)) return row;
      // A completion received for an already-authorized active peer exchange
      // can arrive before the historical read. Keep its current scoped summary
      // during that transition so the scene can finish the reply.
      if (liveCompletions?.has(row) && activeIds.has(row.id))
        return { ...withoutCollaboration(row), peerExchanges: row.peerExchanges };
      // The store replaces the assignment object on a new event. Even an equal-version
      // replacement after a fresh snapshot must not inherit another projection's grant.
      if (sources.get(row.id) === row) {
        const current = rows?.get(row);
        if (current) return current;
      }
      return withoutCollaboration(row);
    });
    return { ...timeline, assignments };
  }
}
