import { ApiError, subscribeAuthRecovery } from "@moldy/room-client/api-client";
import type { AppearanceRecord } from "@moldy/room-client/appearance";
import {
  readOfficeActiveAssignments,
  readOfficeRoster,
  type OfficeRoster,
} from "@moldy/room-client/office-room";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { loadOlderRoomMessages, observeRoom } from "@moldy/room-client/room-client";
import { RoomTimelineStore, type RoomTimelineState } from "@moldy/room-client/room-store";

import { readOfficeIdentity, type OfficeIdentity } from "./office-identity";
import { LiveRoomCollaboration } from "./live-collaboration";
import type {
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "./room-collaboration";
import { OfficeDispatchTracker } from "./room-dispatch";
import { reconcileWork } from "./room-work";

type Staff = OfficeRoster & { assignments: ActiveAssignment[] };
type ReadStatus = "loading" | "ready" | "retrying" | "denied" | "error";
type Delivery = { key: string; agentId: string; receivedAt: string; messageId: string };
type Ending = Pick<Delivery, "key" | "agentId"> & {
  status: "completed" | "failed" | "canceled" | "rejected";
};

export interface OfficeRoomState {
  status: ReadStatus;
  staff?: Staff;
  replacingRoster?: boolean;
  activeReadBusy?: boolean;
  workKnown: boolean;
  deliveries: readonly Delivery[];
  receiptIds?: readonly string[];
  approvedIds?: readonly string[];
  endings: readonly Ending[];
  collaboration?: OfficeRoomCollaboration;
  activity?: Pick<RoomTimelineState, "messages" | "assignments" | "items" | "nextCursor" | "progress">;
}

const empty = (status: ReadStatus): OfficeRoomState => ({
  status,
  workKnown: false,
  deliveries: [],
  endings: [],
});

function isDenied(error: unknown): boolean {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

export class OfficeRoomReader {
  private state = empty("loading");
  private readonly listeners = new Set<() => void>();
  private close?: () => void;
  private reload?: () => Promise<void>;
  private revoke?: () => void;
  private sharedWork?: LiveRoomCollaboration;
  private timeline?: RoomTimelineStore;

  constructor(readonly roomId: string) {}

  getSnapshot = () => this.state;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  refresh = async () => {
    await this.reload?.();
  };
  deny = () => this.revoke?.();

  loadOlder = async (signal: AbortSignal) => {
    const timeline = this.timeline;
    if (!timeline || this.state.status !== "ready") return;
    const first = timeline.getSnapshot().messages[0]?.id;
    await loadOlderRoomMessages(timeline, signal);
    if (signal.aborted || this.timeline !== timeline || this.state.status !== "ready") return;
    const messages = timeline.getSnapshot().messages;
    const stop = first ? messages.findIndex(({ id }) => id === first) : messages.length;
    if (stop > 0) return messages.slice(0, stop).reverse().find((row) =>
      row.body && (row.state === "posted" || row.state === "edited"))?.id;
  };
  loadMoreApprovals = async () => {
    await this.sharedWork?.loadMore();
  };
  openCollaborationTarget = async (
    selection: OfficeRoomObject,
    signal: AbortSignal,
    material?: { resultId: string; version: number },
  ) => (await this.sharedWork?.open(selection, signal, material)) ?? null;

  saved = (record: AppearanceRecord) => {
    const { staff, status } = this.state;
    if (!staff || staff.readOnly || status !== "ready") return;
    const target = staff.employees.find(
      (employee) => employee.agentId === record.agent_id,
    );
    if (!target?.record.can_edit || record.version < target.record.version)
      return;
    this.publish({
      ...this.state,
      staff: {
        ...staff,
        employees: staff.employees.map((employee) =>
          employee === target ? { ...target, record } : employee,
        ),
      },
    });
  };

  private publish(state: OfficeRoomState) {
    this.state = state;
    for (const listener of this.listeners) listener();
  }

  open(): () => void {
    this.close?.();
    const timeline = new RoomTimelineStore(this.roomId);
    this.timeline = timeline;
    const tracker = new OfficeDispatchTracker();
    const collaboration = new LiveRoomCollaboration(
      this.roomId,
      this.getSnapshot,
      (model) => this.publish({ ...this.state, collaboration: model }),
      this.refresh,
      this.deny,
    );
    this.sharedWork = collaboration;
    const approved = new Set<string>();
    const approvalWaits = new Map<string, string>();
    let revalidateDispatchSources = false;
    const resetWork = () => {
      tracker.reset();
      revalidateDispatchSources = false;
      collaboration.reset();
    };
    let suspendedDeliveries: readonly Delivery[] = [];
    const suspendDispatch = () => {
      if (this.state.deliveries.length) suspendedDeliveries = this.state.deliveries;
      tracker.suspend();
      revalidateDispatchSources = true;
    };
    let previous = timeline.getSnapshot();
    let identity: OfficeIdentity | null = null;
    let connection: AbortController | undefined;
    let request: AbortController | undefined;
    let visibleIdentityCheck: AbortController | undefined;
    let batch: ReturnType<typeof setTimeout> | undefined;
    let pendingChanges = false;
    let busyReads = 0;
    let awaitingReadSlot = false;
    let closed = false;
    let recovering = false;
    let pageHidden = false;
    let liveReady = false;
    let retriedDenial = false;
    let usedAuthRecovery = false;

    const cancelRead = () => {
      clearTimeout(batch);
      awaitingReadSlot = false;
      batch = undefined;
      pendingChanges = false;
      request?.abort();
      request = undefined;
    };
    const disconnect = () => {
      busyReads = 0;
      approved.clear();
      approvalWaits.clear();
      suspendedDeliveries = [];
      cancelRead();
      visibleIdentityCheck?.abort();
      visibleIdentityCheck = undefined;
      liveReady = false;
      resetWork();
      const old = connection;
      connection = undefined;
      old?.abort();
    };
    const deny = () => {
      disconnect();
      this.publish(empty("denied"));
    };
    const checkIdentity = async (signal: AbortSignal) => {
      const next = await readOfficeIdentity(signal);
      signal.throwIfAborted();
      if (!next) {
        deny();
        return false;
      }
      if (
        identity &&
        (next.user !== identity.user || next.org !== identity.org)
      ) {
        disconnect();
        closed = true;
        this.publish(empty("loading"));
        window.location.replace("/office/");
        return false;
      }
      identity = next;
      return true;
    };
    const retryDenied = () => {
      deny();
      if (retriedDenial || recovering || closed) return;
      retriedDenial = true;
      void observe();
    };
    const stale = () => {
      suspendDispatch();
      collaboration.reset();
      this.publish({
        ...empty("retrying"),
        staff: this.state.staff,
        workKnown: this.state.workKnown,
        collaboration: this.state.collaboration && {
          ...this.state.collaboration,
          cues: [],
        },
      });
    };

    const refresh = async () => {
      if (
        closed ||
        recovering ||
        !liveReady ||
        awaitingReadSlot ||
        !connection ||
        timeline.getSnapshot().status !== "ready"
      )
        return;
      cancelRead();
      const read = new AbortController();
      request = read;
      const signal = read.signal;
      const readStart = collaboration.readStart();
      try {
        if (!(await checkIdentity(signal))) return;

        const onFailure = (error: unknown): undefined => {
          if (!signal.aborted && isDenied(error)) retryDenied();
          return undefined;
        };
        const [roster, listed] = await Promise.all([
          readOfficeRoster(this.roomId, signal).catch((error: unknown) => {
            if (!signal.aborted && !isDenied(error)) {
              if (error instanceof ApiError && error.status === 429) stale();
              else {
                resetWork();
                this.publish(empty("retrying"));
              }
            }
            return onFailure(error);
          }),
          readOfficeActiveAssignments(this.roomId, signal).catch((error: unknown) => {
            if (error instanceof ApiError && error.status === 429 && error.code === "ROOM_READ_BUSY")
              return "busy" as const;
            return onFailure(error);
          }),
        ]);
        if (signal.aborted || !roster) return;
        const busy = listed === "busy";
        if (!busy) busyReads = 0;
        if (!listed || busy) {
          // ROOM_READ_BUSY advertises a one-second Retry-After. Recheck
          // identity and both reads together, coalescing intervening updates.
          if (busy && busyReads < 3) {
            awaitingReadSlot = true;
            batch = setTimeout(() => {
              batch = undefined;
              awaitingReadSlot = false;
              void refresh();
            }, 1000 * 2 ** busyReads++);
          }
          // The live timeline has its own access checks. A busy active-list
          // read cannot revoke a healthy subscription and a fresh roster.
          // Do not reuse a previous page across a reset, denial or disconnect.
          const latest = timeline.getSnapshot();
          const keepInbox = busy && liveReady && latest.status === "ready" &&
            (this.state.status === "ready" || this.state.activeReadBusy === true);
          if (keepInbox) {
            suspendDispatch();
            collaboration.reset(true);
          } else resetWork();
          this.publish({
            ...empty("retrying"),
            staff: { ...roster, assignments: [] },
            ...(keepInbox && { activeReadBusy: true, activity: latest }),
          });
          return;
        }
        let active = listed;
        try {
          active = await collaboration.refreshHistory(
            () => timeline.getSnapshot(),
            listed,
            signal,
          );
        } catch (error) {
          if (!signal.aborted && isDenied(error)) retryDenied();
        }
        if (signal.aborted) return;

        const latest = timeline.getSnapshot();
        const assignments = reconcileWork(
          active.map(({ collaboration: _collaboration, ...work }) => work),
          latest,
        );
        const members = new Set(
          roster.employees.map((employee) => employee.agentId),
        );
        const currentAssignments = new Map(
          assignments.map((row) => [row.assignment_id, row]),
        );
        const visiblePosts = new Set(latest.messages.filter((row) =>
          (row.state === "posted" || row.state === "edited") && row.body).map(({ id }) => id));
        if (revalidateDispatchSources) {
          tracker.revalidatePosts(new Set(latest.messages.filter((row) =>
            row.state === "posted" && row.body).map(({ id }) => id)));
          revalidateDispatchSources = false;
        }
        const mailboxAssignments = assignments.filter((row) =>
          visiblePosts.has(row.message_id) || row.thread_id !== undefined);
        const mailboxAssignmentIds = new Set(mailboxAssignments.map((row) => row.assignment_id));
        const attempts = new Map<string, number>();
        for (const row of latest.assignments)
          attempts.set(row.taskId, Math.max(attempts.get(row.taskId) ?? 0, row.attemptNo));
        const observable = latest.assignments.filter((row) =>
          row.status !== "canceled" && row.status !== "rejected" &&
          row.assignee.kind === "agent" && row.assignee.id && members.has(row.assignee.id) &&
          visiblePosts.has(row.messageId) && row.attemptNo === attempts.get(row.taskId));
        const confirmed = new Map(observable.map((row) => [row.id, row.assignee.id]));
        const priorDeliveries = new Map(
          [...suspendedDeliveries, ...this.state.deliveries].map((delivery) => [delivery.key, delivery]),
        );
        suspendedDeliveries = [];
        const deliveries = [...priorDeliveries.values()].filter(({ key, agentId }) => {
          const row = currentAssignments.get(key);
          return confirmed.get(key) === agentId || (
            members.has(agentId) && mailboxAssignmentIds.has(key) &&
            row?.assignee.kind === "agent" &&
            row.assignee.id === agentId
          );
        });
        tracker.rememberPending(roster.pendingRequests ?? []);
        for (const { assignmentId: key, agentId, receivedAt, messageId } of tracker.take(
          mailboxAssignments,
          members,
          observable,
        ))
          deliveries.push({ key, agentId, receivedAt, messageId });
        const endings = tracker
          .takeEndings(members)
          .map(({ assignmentId: key, agentId, status }) => ({
            key,
            agentId,
            status,
          }));
        const saved = new Map(
          this.state.staff?.employees.map((employee) => [
            employee.agentId,
            employee.record,
          ]),
        );
        const employees = roster.employees.map((employee) => {
          const local = saved.get(employee.agentId);
          return local && local.version > employee.record.version
            ? {
                ...employee,
                record: { ...local, can_edit: employee.record.can_edit },
              }
            : employee;
        });
        retriedDenial = false;
        usedAuthRecovery = false;
        this.publish({
          status: "ready",
          workKnown: true,
          deliveries,
          receiptIds: [
            ...(this.state.receiptIds ?? []).filter((id) => visiblePosts.has(id)),
            ...tracker.takeReceipts(visiblePosts),
          ],
          approvedIds: approved.size ? [...approved] : undefined,
          activity: latest,
          endings,
          collaboration: collaboration.confirm(
            timeline.getSnapshot(),
            active,
            members,
            readStart,
          ),
          staff: { ...roster, employees, assignments },
        });
      } catch (error) {
        if (signal.aborted) return;
        if (isDenied(error)) retryDenied();
        else if (error instanceof ApiError && error.status === 429) stale();
        else {
          resetWork();
          this.publish(empty("retrying"));
        }
      } finally {
        if (request === read) {
          request = undefined;
          if (pendingChanges) scheduleRefresh();
        }
      }
    };

    const scheduleRefresh = () => {
      pendingChanges = true;
      if (request || batch) return;
      batch = setTimeout(() => {
        batch = undefined;
        void refresh();
      }, 40);
    };

    const observe = async () => {
      if (closed || recovering || pageHidden) return;
      disconnect();
      timeline.clear("connecting");
      const current = new AbortController();
      connection = current;
      try {
        if (!(await checkIdentity(current.signal))) return;
        await observeRoom(timeline, current.signal, undefined, {
          onLiveReady: () => {
            if (current.signal.aborted) return;
            liveReady = true;
            void refresh();
          },
          onLiveCommit: (prev, changes) => {
            tracker.record(prev, changes);
            collaboration.record(prev, changes);
          },
        });
        if (current.signal.aborted) return;
        if (timeline.getSnapshot().status === "denied") retryDenied();
      } catch (error) {
        if (current.signal.aborted) return;
        if (isDenied(error)) retryDenied();
        else {
          disconnect();
          this.publish(empty("error"));
        }
      }
    };

    const unsubscribe = timeline.subscribe(() => {
      const next = timeline.getSnapshot();
      const last = previous;
      previous = next;
      if (closed || !connection || recovering) return;
      if (!next.cursor) {
        approved.clear();
        approvalWaits.clear();
        cancelRead();
        liveReady = false;
        const replacingRoster = next.resetReason === "snapshot-required";
        if (replacingRoster) {
          suspendDispatch();
          collaboration.reset(true);
        } else {
          if (next.status !== "connecting") suspendedDeliveries = [];
          resetWork();
        }
        this.publish({
          ...empty(next.status === "connecting" ? "loading" : next.status),
          replacingRoster,
        });
      } else if (next.status === "retrying") {
        cancelRead();
        liveReady = false;
        stale();
      } else if (next.status === "ready") {
        if (liveReady && next.progress !== last.progress && this.state.staff) {
          this.publish({ ...this.state, activity: next });
        }
        if (next.items !== last.items) {
          for (const item of next.items) {
            if (item.kind !== "wait" || item.waitReason !== "approval" || !item.assignmentId) continue;
            if (item.status === "pending" && item.canDecide === true) {
              approvalWaits.set(item.id, item.assignmentId);
            } else if (approvalWaits.get(item.id) === item.assignmentId) {
              approvalWaits.delete(item.id);
              if (item.status === "approved") approved.add(item.id);
            }
          }
        }
        if (!liveReady) return;
        if (
          next.messages !== last.messages ||
          next.assignments !== last.assignments ||
          next.items !== last.items
        ) {
          const staff = this.state.staff;
          if (staff) {
            const rows = reconcileWork(staff.assignments, next);
            const withdrawn = new Set(next.messages.filter(({ state }) =>
              state === "hidden" || state === "deleted").map(({ id }) => id));
            if (
              this.state.collaboration || this.state.activeReadBusy ||
              next.messages !== last.messages || next.items !== last.items ||
              withdrawn.size > 0 ||
              rows.length !== staff.assignments.length ||
              rows.some((row, index) => row !== staff.assignments[index])
            ) {
              this.publish({
                ...this.state,
                activity: next,
                deliveries: this.state.deliveries.filter(({ messageId }) => !withdrawn.has(messageId)),
                receiptIds: this.state.receiptIds?.filter((id) => !withdrawn.has(id)),
                staff: {
                  ...staff,
                  assignments: rows,
                  pendingRequests: staff.pendingRequests?.filter(({ message_id }) =>
                    !withdrawn.has(message_id)),
                },
                collaboration:
                  this.state.collaboration && collaboration.interim(last, next),
              });
            }
          }
          scheduleRefresh();
        }
      }
    });
    const reload = async () => {
      if (closed || recovering || pageHidden || this.state.status === "denied")
        return;
      if (!connection || timeline.getSnapshot().status === "error")
        await observe();
      else if (timeline.getSnapshot().status === "ready") await refresh();
      else if (this.state.staff && !request) {
        const check = new AbortController();
        request = check;
        try {
          await checkIdentity(check.signal);
        } catch (error) {
          if (!check.signal.aborted && isDenied(error)) retryDenied();
        } finally {
          if (request === check) request = undefined;
        }
      }
    };
    const visible = async () => {
      if (
        document.visibilityState !== "visible" ||
        closed ||
        recovering ||
        pageHidden
      )
        return;
      if (!request && !awaitingReadSlot) return reload();
      if (visibleIdentityCheck) return;
      const check = new AbortController();
      visibleIdentityCheck = check;
      try {
        await checkIdentity(check.signal);
      } catch (error) {
        if (check.signal.aborted) return;
        if (isDenied(error)) retryDenied();
        else {
          cancelRead();
          if (error instanceof ApiError && error.status === 429) stale();
          else {
            resetWork();
            this.publish(empty("retrying"));
          }
        }
      } finally {
        if (visibleIdentityCheck === check) visibleIdentityCheck = undefined;
      }
    };
    const hide = () => {
      pageHidden = true;
      disconnect();
      this.publish(empty("loading"));
    };
    const show = (event: PageTransitionEvent) => {
      if (!event.persisted || closed) return;
      pageHidden = false;
      void observe();
    };
    this.publish(empty("loading"));
    this.reload = reload;
    this.revoke = retryDenied;
    const offAuth = subscribeAuthRecovery((state) => {
      if (closed) return;
      if (state === "refreshing") {
        recovering = true;
        disconnect();
        this.publish(empty("loading"));
      } else if (recovering) {
        recovering = false;
        if (state === "denied") deny();
        else if (usedAuthRecovery) deny();
        else {
          usedAuthRecovery = true;
          retriedDenial = true;
          void observe();
        }
      }
    });
    const timer = window.setInterval(visible, 15_000);
    window.addEventListener("focus", visible);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", show);
    document.addEventListener("visibilitychange", visible);
    void observe();
    const close = () => {
      if (this.close !== close) return;
      closed = true;
      offAuth();
      unsubscribe();
      disconnect();
      window.clearInterval(timer);
      window.removeEventListener("focus", visible);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", show);
      document.removeEventListener("visibilitychange", visible);
      this.close = this.reload = this.revoke = undefined;
      this.sharedWork = undefined;
      this.publish(empty("loading"));
    };
    this.close = close;
    return close;
  }
}
