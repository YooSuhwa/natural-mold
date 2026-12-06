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

/** Only the employee's current highest-priority work can take them away from their desk. */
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

/** A first or resumed snapshot establishes a baseline even if React submits that same snapshot twice. */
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
