import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type {
  RoomChange,
  RoomTimelineAssignment,
  RoomTimelineState,
} from "@moldy/room-client/room-store";
import type {
  OfficeBoardExchange,
  OfficeCollaborationCue,
  OfficeRoomCollaboration,
} from "./room-collaboration";

type Stage = OfficeBoardExchange["state"];
type Assignment = RoomTimelineAssignment;
interface Baseline {
  taskId: string;
  attempt: number;
  version: number;
  status: Assignment["status"];
  peers: Map<string, Stage>;
  hasHandoff: boolean;
}

type Source = Pick<
  Assignment,
  "taskId" | "messageId" | "attemptNo" | "version"
> & {
  assignmentId: string;
  committedAt: number;
  resumeUntil?: number;
};
type Pending = Source &
  (
    | {
        kind: "asked" | "replied";
        exchangeId: string;
        senderId: string;
        recipientId: string;
      }
    | { kind: "handoff"; resultId: string; resultVersion: number; toId: string }
  );

function active(status: Assignment["status"]) {
  return status === "queued" || status === "running" || status === "waiting";
}

function peerCanAnimate(
  stage: "asked" | "replied",
  status: Assignment["status"],
) {
  return active(status) || (stage === "replied" && status === "completed");
}

function peerStage(
  peer: NonNullable<Assignment["peerExchanges"]>[number],
): Stage {
  return peer.late ? "late" : peer.replied ? "replied" : "asked";
}

function peerKey(
  assignmentId: string,
  exchangeId: string,
  stage: "asked" | "replied",
) {
  return `${assignmentId}/${exchangeId}/${stage}`;
}

function handoffKey(assignmentId: string, resultId: string, version: number) {
  return `${assignmentId}/handoff/${resultId}/${version}`;
}

function fromRow(row: Assignment): Baseline {
  return {
    taskId: row.taskId,
    attempt: row.attemptNo,
    version: row.version,
    status: row.status,
    peers: new Map(
      row.peerExchanges?.map((peer) => [peer.id, peerStage(peer)]),
    ),
    hasHandoff: !!row.handoff,
  };
}

function remainsVisible(cue: Pending, row: Assignment) {
  const actor = row.assignee;
  if (actor.kind !== "agent" || !actor.id) return false;
  if (cue.kind === "handoff")
    return (
      active(row.status) &&
      actor.id === cue.toId &&
      row.detailAllowed &&
      row.handoff?.resultId === cue.resultId &&
      row.handoff.version === cue.resultVersion
    );
  const peer = row.peerExchanges?.find((item) => item.id === cue.exchangeId);
  return (
    peerCanAnimate(cue.kind, row.status) &&
    !!peer &&
    actor.id === cue.senderId &&
    peerStage(peer) === cue.kind &&
    peer.recipient.kind === "agent" &&
    peer.recipient.id === cue.recipientId
  );
}

/** Only journal groups after the admitted live marker can enqueue a gesture. A fresh read
 * confirms its participants and exact object before it reaches the scene. */
export class OfficeCollaborationTracker {
  private readonly committed = new Map<string, Baseline>();
  private readonly firstRead = new Map<string, Baseline>();
  private readonly seen = new Set<string>();
  private readonly pending = new Map<string, Pending>();
  private readonly awaitingReplies = new Map<string, Pending & { kind: "asked" }>();
  private readonly posts = new Set<string>();
  private readonly newAttempts = new Set<string>();
  private revision = 0;
  private scopeStart = 0;

  readStart(): number {
    return this.revision;
  }

  private discard(key: string) {
    this.pending.delete(key);
    this.seen.add(key);
  }

  readonly record = (
    previous: RoomTimelineState,
    changes: readonly RoomChange[],
  ): void => {
    const committedAt = ++this.revision;
    const assignments = new Map<string, Assignment>();
    for (const change of changes) {
      if (change.kind === "message") {
        const post = change.data;
        if (post.state !== "posted") {
          this.posts.delete(post.id);
          if (post.state === "hidden" || post.state === "deleted")
            for (const [key, cue] of this.pending)
              if (cue.messageId === post.id) this.discard(key);
        } else if (
          post.version === 1 &&
          !previous.messages.some((old) => old.id === post.id)
        )
          this.posts.add(post.id);
      } else if (change.kind === "assignment") {
        const row = change.data;
        if (row.version > (assignments.get(row.id)?.version ?? 0))
          assignments.set(row.id, row);
      }
    }
    if (!assignments.size) return;
    const attempts = new Map<string, number>();
    const include = (task: string, attempt: number) =>
      attempts.set(task, Math.max(attempt, attempts.get(task) ?? 0));
    for (const row of previous.assignments) include(row.taskId, row.attemptNo);
    for (const row of this.committed.values()) include(row.taskId, row.attempt);
    for (const row of this.firstRead.values()) include(row.taskId, row.attempt);
    for (const row of assignments.values()) include(row.taskId, row.attemptNo);

    for (const row of assignments.values()) {
      const old = previous.assignments.find((item) => item.id === row.id);
      let before = this.committed.get(row.id);
      if (old && (!before || old.version > before.version))
        before = fromRow(old);
      // A complete GET can run ahead of its matching journal frame. The first
      // queued frame of the next attempt is still a live creation in that case.
      const earlier = (taskId: string, attemptNo: number) =>
        taskId === row.taskId && attemptNo === row.attemptNo - 1;
      const newAttempt =
        !before &&
        row.version <= 2 &&
        ((row.attemptNo === 1 && this.posts.has(row.messageId)) ||
          (row.status === "queued" &&
            row.attemptNo > 1 &&
            (previous.assignments.some((item) =>
              earlier(item.taskId, item.attemptNo),
            ) ||
              [...this.committed.values(), ...this.firstRead.values()].some(
                (item) => earlier(item.taskId, item.attempt),
              ))));
      if (!before && !newAttempt) before = this.firstRead.get(row.id);
      if (before && row.version < before.version) continue;

      const source = {
        assignmentId: row.id,
        committedAt,
        messageId: row.messageId,
        taskId: row.taskId,
        attemptNo: row.attemptNo,
        version: row.version,
      };
      const current = fromRow(row);
      const sender =
        row.assignee.kind === "agent" ? row.assignee.id : undefined;
      for (const [key, cue] of this.pending) {
        if (cue.taskId !== row.taskId) continue;
        const superseded = cue.attemptNo < (attempts.get(row.taskId) ?? 0);
        if (
          superseded ||
          (cue.assignmentId === row.id && !remainsVisible(cue, row))
        ) {
          this.discard(key);
        }
      }

      if (before && row.version === before.version) continue;
      this.committed.set(row.id, current);
      if (
        !sender ||
        (!active(row.status) && row.status !== "completed") ||
        row.attemptNo !== attempts.get(row.taskId)
      )
        continue;
      if ((!before || !active(before.status)) && !newAttempt) continue;
      if (newAttempt) this.newAttempts.add(row.id);
      for (const peer of row.peerExchanges ?? []) {
        if (
          peer.late ||
          peer.recipient.kind !== "agent" ||
          !peer.recipient.id ||
          peer.recipient.id === sender
        )
          continue;
        const was = before?.peers.get(peer.id);
        const kind = peer.replied ? "replied" : "asked";
        if (!peerCanAnimate(kind, row.status)) continue;
        if (peer.replied ? was !== "asked" : was !== undefined) continue;
        const key = peerKey(row.id, peer.id, kind);
        if (!this.seen.has(key))
          this.pending.set(key, {
            ...source,
            kind,
            exchangeId: peer.id,
            senderId: sender,
            recipientId: peer.recipient.id,
          });
      }
      if (
        active(row.status) &&
        this.newAttempts.has(row.id) &&
        row.detailAllowed &&
        row.handoff &&
        !before?.hasHandoff
      ) {
        const { resultId, version } = row.handoff;
        const key = handoffKey(row.id, resultId, version);
        if (!this.seen.has(key))
          this.pending.set(key, {
            ...source,
            kind: "handoff",
            resultId,
            resultVersion: version,
            toId: sender,
          });
      }
    }
  };

  take(
    current: OfficeRoomCollaboration,
    activeRows: readonly ActiveAssignment[] = [],
    readStart = this.revision,
    closing?: ReadonlySet<string>,
  ): OfficeCollaborationCue[] {
    const cues: OfficeCollaborationCue[] = [];
    if (readStart < this.scopeStart) return cues;
    for (const [id, ask] of this.awaitingReplies) {
      const row = current.board.find((entry) => entry.id === id);
      if (!row && closing?.has(ask.assignmentId)) continue;
      if (
        !row || row.assignmentId !== ask.assignmentId ||
        row.attemptNo !== ask.attemptNo ||
        row.senderId !== ask.senderId || row.recipientId !== ask.recipientId ||
        row.state === "late" || row.state === "canceled" ||
        (ask.resumeUntil !== undefined && Date.now() > ask.resumeUntil)
      ) {
        this.awaitingReplies.delete(id);
        continue;
      }
      const key = peerKey(ask.assignmentId, id, "replied");
      // The current scoped read can confirm the answer before its journal frame.
      // This only completes a question already shown during this live session.
      if (
        row.state === "replied" &&
        row.version > ask.version &&
        peerCanAnimate("replied", row.status) &&
        !this.pending.has(key) &&
        !this.seen.has(key)
      )
        this.pending.set(key, { ...ask, kind: "replied", version: row.version });
      if (row.state === "replied" && !this.pending.has(key))
        this.awaitingReplies.delete(id);
    }
    const versions = new Map(
      activeRows.map((row) => [row.assignment_id, row.version]),
    );
    for (const row of [...current.board, ...current.handoffs])
      versions.set(
        row.assignmentId,
        Math.max(row.version, versions.get(row.assignmentId) ?? 0),
      );
    for (const [key, cue] of this.pending) {
      if (cue.resumeUntil !== undefined && Date.now() > cue.resumeUntil) {
        this.discard(key);
        continue;
      }
      if (
        activeRows.some(
          (row) => row.task_id === cue.taskId && row.attempt_no > cue.attemptNo,
        )
      ) {
        this.discard(key);
        continue;
      }
      const version = versions.get(cue.assignmentId);
      // A GET started before the live event may still corroborate an older board.
      if (version !== undefined && version < cue.version) continue;
      const confirmed = cues.length;
      if (cue.kind === "handoff") {
        const row = current.handoffs.find(
          (item) =>
            item.assignmentId === cue.assignmentId &&
            item.resultId === cue.resultId &&
            item.resultVersion === cue.resultVersion,
        );
        if (
          row &&
          row.version >= cue.version &&
          row.canOpen &&
          active(row.status) &&
          row.fromId &&
          row.toId === cue.toId &&
          row.fromId !== row.toId
        )
          cues.push({
            kind: cue.kind,
            key,
            id: row.id,
            fromId: row.fromId,
            toId: row.toId,
          });
      } else {
        const row = current.board.find(
          (item) =>
            item.id === cue.exchangeId &&
            item.assignmentId === cue.assignmentId,
        );
        if (
          row &&
          row.version >= cue.version &&
          row.state === cue.kind &&
          peerCanAnimate(cue.kind, row.status) &&
          row.senderId === cue.senderId &&
          row.recipientId === cue.recipientId
        ) {
          cues.push({
            kind: cue.kind,
            key,
            id: row.id,
            senderId: cue.senderId,
            recipientId: cue.recipientId,
            ...(cue.resumeUntil !== undefined && { afterSnapshot: true }),
          });
          if (cue.kind === "asked")
            this.awaitingReplies.set(cue.exchangeId, {
              ...cue,
              kind: "asked",
              version: row.version,
            });
          else this.awaitingReplies.delete(cue.exchangeId);
        }
      }
      // A read begun before this journal commit may return no assignment at all.
      // The active read can also lose completed work before its journal frame
      // makes it eligible for a current historical grant.
      if (
        cues.length > confirmed ||
        (readStart >= cue.committedAt &&
          !(cue.kind === "replied" && closing?.has(cue.assignmentId)))
      )
        this.discard(key);
    }
    const baseline = new Map<string, Baseline>();
    for (const row of activeRows) {
      baseline.set(row.assignment_id, {
        taskId: row.task_id,
        attempt: row.attempt_no,
        version: row.version,
        status: row.status,
        peers: new Map(
          row.collaboration?.peerExchanges?.map((peer) => [
            peer.id,
            peerStage(peer),
          ]),
        ),
        hasHandoff: !!row.collaboration?.handoff,
      });
    }
    for (const row of [...current.board, ...current.handoffs]) {
      const prior = baseline.get(row.assignmentId);
      if (prior && prior.version > row.version) continue;
      const entry = prior ?? {
        taskId: row.taskId,
        attempt: row.attemptNo,
        version: row.version,
        status: row.status,
        peers: new Map<string, Stage>(),
        hasHandoff: false,
      };
      entry.version = row.version;
      entry.status = row.status;
      if ("state" in row) {
        entry.peers.set(row.id, row.state);
      } else {
        entry.hasHandoff = true;
      }
      baseline.set(row.assignmentId, entry);
    }
    for (const [id, source] of baseline)
      if (!this.firstRead.has(id)) this.firstRead.set(id, source);
    return cues;
  }

  reset(preserveLiveReplies = false): void {
    const unshown = preserveLiveReplies
      ? [...this.pending].filter(([, cue]) => cue.kind === "replied")
      : [];
    this.scopeStart = ++this.revision;
    this.committed.clear();
    this.firstRead.clear();
    this.pending.clear();
    this.posts.clear();
    this.newAttempts.clear();
    this.seen.clear();
    for (const [id, ask] of this.awaitingReplies) {
      if (preserveLiveReplies)
        this.awaitingReplies.set(id, { ...ask, resumeUntil: ask.resumeUntil ?? Date.now() + 12_000 });
      else this.awaitingReplies.delete(id);
    }
    // A server-requested re-read can interrupt a live reply before its current
    // placement is confirmed. Only keep an unshown reply from the old cursor.
    for (const [key, cue] of unshown)
      this.pending.set(key, { ...cue, resumeUntil: cue.resumeUntil ?? Date.now() + 12_000 });
  }
}
