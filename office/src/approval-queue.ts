import {
  readRoomApprovals,
  roomApprovalPageSize,
} from "@moldy/room-client/room-approval-queue";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import type { OfficeRoomCollaboration } from "./room-collaboration";

type ApprovalPage = Awaited<ReturnType<typeof readRoomApprovals>>;
type Row = ApprovalPage["items"][number];

function sameRow(a: Row, b: Row) {
  return (
    a.id === b.id &&
    a.taskId === b.taskId &&
    a.attempt === b.attempt &&
    a.assignmentId === b.assignmentId &&
    a.messageId === b.messageId &&
    a.threadId === b.threadId &&
    a.label === b.label &&
    a.agentId === b.agentId &&
    a.canOpen === b.canOpen
  );
}

export class OfficeApprovalQueue {
  private page?: ApprovalPage;
  private request?: AbortController;
  private append?: Promise<void>;

  constructor(private readonly roomId: string) {}

  getSnapshot(
    active?: readonly ActiveAssignment[],
    members?: ReadonlySet<string>,
  ): OfficeRoomCollaboration["approvals"] {
    const rows = this.page?.items ?? [];
    const assignments =
      active && new Map(active.map((row) => [row.assignment_id, row]));
    const items = rows.map(({ attempt, taskId, ...row }) => {
      const current = assignments?.get(row.assignmentId);
      const matches =
        !assignments ||
        Boolean(
          current &&
          current.task_id === taskId &&
          current.message_id === row.messageId &&
          current.attempt_no === attempt,
        );
      const actorMatches =
        matches &&
        (!current ||
          (current.assignee.kind === "agent" &&
            current.assignee.id === row.agentId));
      return {
        ...row,
        agentId:
          actorMatches && row.agentId && (!members || members.has(row.agentId))
            ? row.agentId
            : undefined,
        canOpen: matches && row.canOpen && (!current || current.detail_allowed),
      };
    });
    return {
      items,
      total: this.page?.total ?? 0,
      complete: Boolean(this.page),
    };
  }

  reset() {
    this.request?.abort();
    this.request = undefined;
    this.append = undefined;
    this.page = undefined;
  }

  reload(signal: AbortSignal) {
    this.reset();
    return this.read(signal);
  }

  loadMore(signal: AbortSignal): Promise<void> {
    const page = this.page;
    if (!page || page.items.length >= page.total) return Promise.resolve();
    if (signal.aborted) return Promise.reject(signal.reason);
    this.append ??= this.read(signal, page);
    return this.append;
  }

  private async read(signal: AbortSignal, previous?: ApprovalPage) {
    const request = new AbortController();
    this.request = request;
    const combined = AbortSignal.any([signal, request.signal]);
    try {
      const first = await readRoomApprovals(this.roomId, 0, combined);
      let next = first;
      if (previous && first.total === previous.total) {
        // Offset pages have no generation token. Reconfirm the displayed prefix before appending.
        for (
          let offset = 0;
          offset <= previous.items.length;
          offset += roomApprovalPageSize
        ) {
          const page =
            offset === 0
              ? first
              : await readRoomApprovals(this.roomId, offset, combined);
          if (
            page.total !== first.total ||
            (offset < previous.items.length &&
              page.items.some(
                (row, i) => !sameRow(row, previous.items[offset + i]),
              )) ||
            (offset > 0 &&
              page.items.some((row) =>
                next.items.some((known) => known.id === row.id),
              ))
          ) {
            next =
              offset === 0
                ? first
                : await readRoomApprovals(this.roomId, 0, combined);
            break;
          }
          if (offset > 0)
            next = {
              total: first.total,
              items: [...next.items, ...page.items],
            };
        }
      }
      combined.throwIfAborted();
      this.page = next;
    } catch (error) {
      if (this.request !== request) return;
      this.page = undefined;
      throw error;
    } finally {
      if (this.request === request) {
        this.request = undefined;
        this.append = undefined;
      }
    }
  }
}
