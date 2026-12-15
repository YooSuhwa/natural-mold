import type {
  OfficeBoardExchange,
  OfficeCollaborationCue,
  OfficeHandoff,
  OfficeRoomCollaboration,
} from "../room-collaboration";

export interface SceneAssignment {
  id: string;
  messageId: string;
  requestId?: string;
  status: "queued" | "running" | "waiting";
  canDecide?: boolean;
}

type Origin = OfficeBoardExchange | OfficeHandoff;

// A peer's child assignment can start while its parent is still passing a document.
// Both are work on the same request, so the meeting can follow the handoff.
export function sceneRequestIds(projection: OfficeRoomCollaboration | undefined) {
  const requests = new Map<string, string>();
  if (!projection) return requests;
  for (const row of projection.board) {
    if (!row.canOpen) continue;
    requests.set(row.assignmentId, row.requestId);
    if (row.detailAssignmentId) requests.set(row.detailAssignmentId, row.requestId);
  }
  for (const row of [...projection.handoffs, ...(projection.steps ?? [])])
    requests.set(row.assignmentId, row.requestId);
  return requests;
}

export function canJoinWork(
  work: SceneAssignment["status"] | "unknown" | "idle" | null,
  assignments: readonly SceneAssignment[] | undefined,
  origin: Origin,
): boolean {
  if (work === "idle") return true;
  if (!work || work === "unknown" || !assignments) return false;
  const matchingStatus = assignments.filter((item) => item.status === work);
  const decisions = matchingStatus.filter(
    (item) => item.canDecide && item.status === "waiting",
  );
  const primary = decisions.length ? decisions : matchingStatus;
  return (
    primary.length > 0 &&
    primary.every(
      (item) =>
        item.id === origin.assignmentId ||
        item.requestId === origin.requestId ||
        ("detailAssignmentId" in origin &&
          item.id === origin.detailAssignmentId) ||
        ("messageId" in origin && item.messageId === origin.messageId),
    )
  );
}

export class RoomAnimationCues {
  private ready = false;
  private seen = new Map<string, Pick<OfficeCollaborationCue, "kind" | "id">>();

  consume(
    data: OfficeRoomCollaboration | undefined,
    ready: boolean,
  ): OfficeCollaborationCue[] {
    if (!data || !ready) {
      this.seen.clear();
      this.ready = false;
      return [];
    }
    for (const [key, source] of this.seen) {
      const rows = source.kind === "handoff" ? data.handoffs : data.board;
      if (!rows.some((row) => row.id === source.id)) this.seen.delete(key);
    }
    const fresh: OfficeCollaborationCue[] = [];
    for (const cue of data.cues) {
      if (this.seen.has(cue.key)) continue;
      const rows = cue.kind === "handoff" ? data.handoffs : data.board;
      if (!rows.some((row) => row.id === cue.id)) continue;
      this.seen.set(cue.key, { kind: cue.kind, id: cue.id });
      if (this.ready || (cue.kind === "replied" && cue.afterSnapshot)) fresh.push(cue);
    }
    this.ready = true;
    return fresh;
  }
}
