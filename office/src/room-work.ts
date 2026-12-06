import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type { RoomTimelineState } from "@moldy/room-client/room-store";

export function officeWaitReason(reason: string | undefined) {
  return reason === "peer_approval" ? "approval" : reason;
}

export function representativeWork(
  rows: readonly ActiveAssignment[],
  agentId: string,
  workKnown: boolean,
): "unknown" | "running" | "waiting" | "queued" | "idle" {
  if (!workKnown) return "unknown";
  const own = rows.filter(
    (row) => row.assignee.kind === "agent" && row.assignee.id === agentId,
  );
  if (
    own.some(
      (row) =>
        row.status === "waiting" &&
        row.detail_allowed &&
        row.can_decide === true,
    )
  )
    return "waiting";
  for (const status of ["running", "waiting", "queued"] as const)
    if (own.some((row) => row.status === status)) return status;
  return "idle";
}

function newestBy<T extends { version: number }>(
  rows: readonly T[],
  key: (row: T) => string,
) {
  const result = new Map<string, T>();
  for (const row of rows) {
    const id = key(row);
    if (row.version > (result.get(id)?.version ?? -1)) result.set(id, row);
  }
  return result;
}

/** The complete read supplies active membership. A partial timeline can retire or update those rows. */
export function reconcileWork(
  active: readonly ActiveAssignment[],
  timeline: Pick<RoomTimelineState, "assignments" | "messages">,
): ActiveAssignment[] {
  const byId = newestBy(timeline.assignments, (row) => row.id);
  const messages = newestBy(timeline.messages, (row) => row.id);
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
  for (const row of newestBy(active, (item) => item.assignment_id).values()) {
    if (row.attempt_no !== latestAttempt.get(row.task_id)) continue;
    const event = byId.get(row.assignment_id);
    let item = row;
    if (event && event.version >= row.version) {
      if (
        event.taskId !== row.task_id ||
        event.attemptNo !== row.attempt_no ||
        event.messageId !== row.message_id
      )
        continue;
      if (
        event.status !== "queued" &&
        event.status !== "running" &&
        event.status !== "waiting"
      )
        continue;
      if (event.version > row.version) {
        item = {
          ...row,
          status: event.status,
          version: event.version,
          wait_reason: event.waitReason ?? undefined,
          detail_allowed: event.detailAllowed,
          assignee: event.assignee,
          can_decide: undefined,
        };
      } else if (row.detail_allowed && !event.detailAllowed) {
        // Equal-version replay may lose private fields after access is rechecked.
        item = {
          ...row,
          detail_allowed: false,
          wait_reason: undefined,
          can_decide: undefined,
        };
      }
      if (
        event.version === row.version &&
        item.assignee.id &&
        !event.assignee.id
      )
        item = { ...item, assignee: event.assignee };
    }
    const message = messages.get(row.message_id);
    if (
      message &&
      (message.state === "deleted" ||
        message.state === "hidden" ||
        !message.body)
    ) {
      item = {
        ...item,
        detail_allowed: false,
        can_decide: undefined,
        wait_reason: undefined,
        thread_id: undefined,
        message_label: undefined,
      };
    } else if (
      message &&
      (message.threadId !== row.thread_id ||
        Array.from(message.body ?? "")
          .slice(0, 160)
          .join("") !== row.message_label)
    ) {
      // Active rows carry no message version. A disagreement cannot establish which title is current.
      item = { ...item, thread_id: undefined, message_label: undefined };
    } else if (row.detail_allowed && !item.detail_allowed && !message) {
      // The public message has its own visibility contract. Wait for a new projection before using its old link.
      item = { ...item, thread_id: undefined, message_label: undefined };
    }
    const wait = officeWaitReason(item.wait_reason);
    result.push(wait === item.wait_reason ? item : { ...item, wait_reason: wait });
  }
  return result;
}
