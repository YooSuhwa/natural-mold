import { ApiError } from "@moldy/room-client/api-client";
import { anySignal } from "@moldy/room-client/org-scope-signal";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomChange,
  RoomTimelineAssignment,
  RoomTimelineState,
} from "@moldy/room-client/room-store";
import { OfficeApprovalQueue } from "./approval-queue";
import { OfficeHistoricalCollaboration } from "./historical-collaboration";
import { OfficeCollaborationTracker } from "./collaboration-cues";
import {
  resolveCollaborationTarget,
  type CollaborationTarget,
} from "./collaboration-target";
import {
  findRoomObject,
  projectRoomCollaboration,
  type OfficeRoomCollaboration,
  type OfficeRoomObject,
} from "./room-collaboration";
import type { OfficeRoomState } from "./room-reader";
import { officeWaitReason } from "./room-work";

type ResultRef = { resultId: string; version: number };

export class LiveRoomCollaboration {
  private readonly approvals: OfficeApprovalQueue;
  private readonly tracker = new OfficeCollaborationTracker();
  private readonly history: OfficeHistoricalCollaboration;
  private readonly deniedEnvelopes = new Map<string, number>();
  private readonly liveCompletions = new Map<string, RoomTimelineAssignment>();
  private historySources = new WeakSet<RoomTimelineAssignment>();
  private readCount = 0;
  private authority = new AbortController();
  private active: readonly ActiveAssignment[] = [];
  private members: ReadonlySet<string> = new Set();
  private latest?: RoomTimelineState;
  private waiting?: string;

  constructor(
    private readonly roomId: string,
    private readonly current: () => OfficeRoomState,
    private readonly update: (projection: OfficeRoomCollaboration) => void,
    private readonly recheck: () => Promise<void>,
    private readonly denied: () => void,
  ) {
    this.approvals = new OfficeApprovalQueue(roomId);
    this.history = new OfficeHistoricalCollaboration(roomId);
  }

  record(previous: RoomTimelineState, changes: readonly RoomChange[]) {
    this.tracker.record(previous, changes);
  }

  readStart() {
    this.readCount++;
    return this.tracker.readStart();
  }

  async refreshHistory(
    snapshot: () => RoomTimelineState,
    active: readonly ActiveAssignment[],
    signal: AbortSignal,
  ) {
    // A running row may already have finished in the journal. Ask the
    // history endpoint for the new revision before replacing a live scene.
    // Bound the extra read even if other jobs keep finishing.
    const completed = (row: RoomTimelineAssignment) =>
      row.status === "completed" && (row.peerExchanges?.length || row.handoff || row.planStep);
    const read = async (timeline: RoomTimelineState) => {
      const versions = new Map(timeline.assignments.filter(completed).map(row => [row.id, row.version]));
      const live = active.filter(row => row.version >= (versions.get(row.assignment_id) ?? 0));
      this.historySources = new WeakSet(timeline.assignments);
      await this.history.refresh(timeline, live, signal);
      signal.throwIfAborted();
      return live;
    };
    const live = await read(snapshot());
    const latest = snapshot();
    if (latest.assignments.some(row => completed(row) && !this.historySources.has(row)))
      return read(latest);
    return live;
  }

  reset(preserveLiveReplies = false) {
    this.authority.abort();
    this.authority = new AbortController();
    this.approvals.reset();
    this.history.reset();
    this.deniedEnvelopes.clear();
    this.liveCompletions.clear();
    this.historySources = new WeakSet();
    this.tracker.reset(preserveLiveReplies);
    this.active = [];
    this.members = new Set();
    this.latest = undefined;
    this.waiting = undefined;
  }

  private project(timeline: RoomTimelineState): OfficeRoomCollaboration {
    this.latest = timeline;
    const projected = projectRoomCollaboration(
      this.history.project(timeline, this.active, new Set(this.liveCompletions.values())),
      this.active,
      this.members,
      this.approvals.getSnapshot(this.active, this.members),
      [],
    );
    projected.handoffs = projected.handoffs.filter(
      (row) => !this.deniedEnvelopes.has(row.id),
    );
    // The active roster can drop a finished task before its final journal
    // entry arrives. This identity is only for a gesture already in progress.
    // It must never be a room object, a cue or a grant to open the document.
    const liveIds = new Set(this.active.map(row => row.assignment_id));
    for (const row of timeline.assignments) {
      if (!row.handoff || !row.detailAllowed || liveIds.has(row.id) ||
          this.deniedEnvelopes.has(row.id) ||
          (row.status !== "running" && row.status !== "queued" && row.status !== "waiting") ||
          row.assignee.kind !== "agent" || !row.assignee.id || !this.members.has(row.assignee.id)) continue;
      if (timeline.assignments.some(next => next.taskId === row.taskId && next.attemptNo > row.attemptNo) ||
          this.active.some(next => next.task_id === row.taskId && next.attempt_no > row.attemptNo) ||
          !timeline.messages.some(message => message.id === row.messageId &&
            (message.state === "posted" || message.state === "edited") && message.body)) continue;
      (projected.awaitingHandoffs ??= []).push({
        assignmentId: row.id, taskId: row.taskId, requestId: row.requestId,
        version: row.version, attemptNo: row.attemptNo, toId: row.assignee.id,
        resultId: row.handoff.resultId, resultVersion: row.handoff.version,
        purpose: row.handoff.purpose, materials: row.handoff.materials ?? [],
      });
    }
    return projected;
  }

  confirm(
    timeline: RoomTimelineState,
    active: readonly ActiveAssignment[],
    members: ReadonlySet<string>,
    readStart?: number,
  ) {
    this.liveCompletions.clear();
    this.active = active;
    this.members = members;
    for (const [id, deniedDuringRead] of this.deniedEnvelopes) {
      if (deniedDuringRead < this.readCount) this.deniedEnvelopes.delete(id);
    }
    const waiting = active
      .filter(
        (row) =>
          row.status === "waiting" &&
          (!row.wait_reason || officeWaitReason(row.wait_reason) === "approval"),
      )
      .map((row) => [row.assignment_id, row.version, row.can_decide === true])
      .sort((a, b) => String(a[0]).localeCompare(String(b[0])));
    const stamp = JSON.stringify(waiting);
    if (stamp !== this.waiting) {
      this.waiting = stamp;
      void this.readApprovals(false);
    }
    const projection = this.project(timeline);
    const activeIds = new Set(active.map((row) => row.assignment_id));
    const closing = new Set(
      timeline.assignments
        .filter((row) => {
          if (!row.peerExchanges?.some(peer => !peer.late)) return false;
          // The journal can finish a run while the roster or history read is
          // in flight. Keep the cue pending for that exact revision's check.
          // Only the returned authorized board can actually release it.
          if (row.status === "completed")
            return activeIds.has(row.id) || !this.historySources.has(row);
          return !activeIds.has(row.id) &&
            (row.status === "queued" || row.status === "running" || row.status === "waiting");
        })
        .map((row) => row.id),
    );
    projection.cues = this.tracker.take(projection, active, readStart, closing);
    return projection;
  }

  interim(previous: RoomTimelineState, next: RoomTimelineState) {
    const activeBoards = this.current().collaboration?.board ?? [];
    if (previous.assignments !== next.assignments && activeBoards.length) {
      const previousRows = new Map(previous.assignments.map((row) => [row.id, row]));
      for (const row of next.assignments) {
        const prior = previousRows.get(row.id);
        if (
          row.status === "completed" && prior &&
          (prior.status !== "completed" || this.liveCompletions.has(row.id)) &&
          row.version > prior.version &&
          row.peerExchanges?.some((peer) => peer.replied && !peer.late &&
            activeBoards.some((board) => board.id === peer.id && board.assignmentId === row.id))
        ) this.liveCompletions.set(row.id, row);
      }
    }
    if (previous.items !== next.items) {
      const old = new Map(
        previous.items
          .filter(
            (item) => item.kind === "wait" && item.waitReason === "approval",
          )
          .map((item) => [item.id, item]),
      );
      const waits = next.items.filter(
        (item) => item.kind === "wait" && item.waitReason === "approval",
      );
      if (
        waits.length !== old.size ||
        waits.some((item) => {
          const known = old.get(item.id);
          return (
            !known ||
            known.version !== item.version ||
            known.status !== item.status ||
            known.canDecide !== item.canDecide
          );
        })
      ) {
        this.approvals.reset();
        this.waiting = undefined;
      }
    }
    return this.project(next);
  }

  private async readApprovals(more: boolean) {
    const signal = this.authority.signal;
    try {
      if (more) await this.approvals.loadMore(signal);
      else await this.approvals.reload(signal);
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        this.denied();
        return;
      }
      this.waiting = undefined;
    }
    if (signal.aborted) return;
    const { status, collaboration } = this.current();
    if (status === "ready" && collaboration && this.latest)
      this.update({
        ...collaboration,
        approvals: this.project(this.latest).approvals,
      });
  }

  async loadMore() {
    const state = this.current();
    const page = state.collaboration?.approvals;
    if (
      state.status === "ready" &&
      page?.complete &&
      page.items.length < page.total
    )
      await this.readApprovals(true);
  }

  async open(
    selection: OfficeRoomObject,
    signal: AbortSignal,
    material?: ResultRef,
  ): Promise<CollaborationTarget | null> {
    const lifetime = anySignal([signal, this.authority.signal]);
    const row = () => {
      const state = this.current();
      return state.status === "ready" && state.collaboration
        ? findRoomObject(state.collaboration, selection)
        : undefined;
    };
    const initial = row();
    if (!initial?.canOpen || lifetime.aborted) return null;
    try {
      await this.recheck();
      if (lifetime.aborted) return null;
      const confirmed = row();
      const model = this.current().collaboration;
      if (
        !model ||
        !confirmed?.canOpen ||
        JSON.stringify(confirmed) !== JSON.stringify(initial)
      )
        return null;
      const target = await resolveCollaborationTarget(
        this.roomId,
        selection,
        model,
        lifetime,
        material,
      );
      if (
        lifetime.aborted ||
        JSON.stringify(row()) !== JSON.stringify(confirmed)
      )
        return null;
      if (!target && selection.kind === "handoff" && this.latest) {
        this.deniedEnvelopes.set(selection.id, this.readCount);
        this.update(this.project(this.latest));
      }
      return target;
    } catch {
      return null;
    }
  }
}
