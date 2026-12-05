import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type { RoomTimelineState } from "@moldy/room-client/room-store";

/** The complete read supplies active membership. A partial timeline can retire or update those rows. */
export function reconcileWork(
  active: readonly ActiveAssignment[],
  timeline: Pick<RoomTimelineState, "assignments" | "messages">,
): ActiveAssignment[] {
  const byId = new Map(timeline.assignments.map((row) => [row.id, row]));
  const messages = new Map(timeline.messages.map((row) => [row.id, row]));
  const latestAttempt = new Map<string, number>();
  for (const row of active)
    latestAttempt.set(
      row.task_id,
      Math.max(row.attempt_no, latestAttempt.get(row.task_id) ?? 0),
    );
  for (const row of timeline.assignments)
    latestAttempt.set(
      row.taskId,
      Math.max(row.attemptNo, latestAttempt.get(row.taskId) ?? 0),
    );

  const result: ActiveAssignment[] = [];
  for (const row of active) {
    if (row.attempt_no !== latestAttempt.get(row.task_id)) continue;
    const event = byId.get(row.assignment_id);
    let item = row;
    if (event && event.version > row.version) {
      if (
        event.status !== "queued" &&
        event.status !== "running" &&
        event.status !== "waiting"
      )
        continue;
      item = {
        ...row,
        status: event.status,
        version: event.version,
        wait_reason: event.waitReason ?? undefined,
        detail_allowed: event.detailAllowed,
        assignee: event.assignee,
      };
    }
    const message = messages.get(row.message_id);
    if (message && message.state !== "posted" && message.state !== "edited") {
      item = {
        ...item,
        detail_allowed: false,
        wait_reason: undefined,
        thread_id: undefined,
        message_label: undefined,
      };
    }
    result.push(item);
  }
  return result;
}
