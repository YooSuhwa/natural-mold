import { ApiError, subscribeAuthRecovery } from "@moldy/room-client/api-client";
import type { AppearanceRecord } from "@moldy/room-client/appearance";
import {
  readOfficeActiveAssignments,
  readOfficeRoster,
  type OfficeRoster,
} from "@moldy/room-client/office-room";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { observeRoom } from "@moldy/room-client/room-client";
import { RoomTimelineStore } from "@moldy/room-client/room-store";

import { readOfficeIdentity, type OfficeIdentity } from "./office-identity";
import { OfficeDispatchTracker } from "./room-dispatch";
import { reconcileWork } from "./room-work";

type Staff = OfficeRoster & { assignments: ActiveAssignment[] };
type ReadStatus = "loading" | "ready" | "retrying" | "denied" | "error";
type Delivery = { key: string; agentId: string };
type Ending = Delivery & {
  status: "completed" | "failed" | "canceled" | "rejected";
};

export interface OfficeRoomState {
  status: ReadStatus;
  staff?: Staff;
  /** The live server requested a replacement snapshot in this observer's scope. */
  replacingRoster?: boolean;
  workKnown: boolean;
  deliveries: readonly Delivery[];
  endings: readonly Ending[];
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

/** A room has one timeline subscription and two room-wide supplementary reads. */
export class OfficeRoomReader {
  private state = empty("loading");
  private readonly listeners = new Set<() => void>();
  private close?: () => void;
  private reload?: () => Promise<void>;
  private revoke?: () => void;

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
    const tracker = new OfficeDispatchTracker();
    let previous = timeline.getSnapshot();
    let identity: OfficeIdentity | null = null;
    let connection: AbortController | undefined;
    let request: AbortController | undefined;
    let batch: ReturnType<typeof setTimeout> | undefined;
    let pendingChanges = false;
    let closed = false;
    let recovering = false;
    let pageHidden = false;
    let liveReady = false;
    let retriedDenial = false;
    let usedAuthRecovery = false;

    const cancelRead = () => {
      clearTimeout(batch);
      batch = undefined;
      pendingChanges = false;
      request?.abort();
      request = undefined;
    };
    const disconnect = () => {
      cancelRead();
      liveReady = false;
      tracker.reset();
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
      tracker.reset();
      this.publish({
        ...empty("retrying"),
        staff: this.state.staff,
        workKnown: this.state.workKnown,
      });
    };

    const refresh = async () => {
      if (
        closed ||
        recovering ||
        !liveReady ||
        !connection ||
        timeline.getSnapshot().status !== "ready"
      )
        return;
      cancelRead();
      const read = new AbortController();
      request = read;
      const signal = read.signal;
      try {
        if (!(await checkIdentity(signal))) return;

        // Losing either read's authorization scrubs the view without waiting for its peer.
        const onFailure = (error: unknown): undefined => {
          if (!signal.aborted && isDenied(error)) retryDenied();
          return undefined;
        };
        const [roster, active] = await Promise.all([
          readOfficeRoster(this.roomId, signal).catch((error: unknown) => {
            if (!signal.aborted && !isDenied(error)) {
              if (error instanceof ApiError && error.status === 429) stale();
              else {
                tracker.reset();
                this.publish(empty("retrying"));
              }
            }
            return onFailure(error);
          }),
          readOfficeActiveAssignments(this.roomId, signal).catch(onFailure),
        ]);
        if (signal.aborted || !roster) return;
        if (!active) {
          tracker.reset();
          this.publish({
            ...empty("retrying"),
            staff: { ...roster, assignments: [] },
          });
          return;
        }

        const assignments = reconcileWork(active, timeline.getSnapshot());
        const members = new Set(
          roster.employees.map((employee) => employee.agentId),
        );
        const currentAssignments = new Map(
          assignments.map((row) => [row.assignment_id, row]),
        );
        const deliveries = this.state.deliveries.filter(({ key, agentId }) => {
          const row = currentAssignments.get(key);
          return (
            members.has(agentId) &&
            row?.assignee.kind === "agent" &&
            row.assignee.id === agentId
          );
        });
        for (const { assignmentId: key, agentId } of tracker.take(
          assignments,
          members,
        ))
          deliveries.push({ key, agentId });
        const endings = tracker
          .takeEndings(members)
          .map(({ assignmentId: key, agentId, status }) => ({
            key,
            agentId,
            status,
          }));
        // A read started before an editor save may arrive afterwards. Preserve the
        // newer appearance only for members this read still authorizes, using its ACL.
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
          endings,
          staff: { ...roster, employees, assignments },
        });
      } catch (error) {
        if (signal.aborted) return;
        if (isDenied(error)) retryDenied();
        else if (error instanceof ApiError && error.status === 429) stale();
        else {
          tracker.reset();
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
          onLiveCommit: tracker.record,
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
        cancelRead();
        liveReady = false;
        tracker.reset();
        this.publish({
          ...empty(next.status === "connecting" ? "loading" : next.status),
          replacingRoster: next.resetReason === "snapshot-required",
        });
      } else if (next.status === "retrying") {
        cancelRead();
        liveReady = false;
        stale();
      } else if (liveReady && next.status === "ready") {
        if (
          next.messages !== last.messages ||
          next.assignments !== last.assignments
        ) {
          // Redact edited or withdrawn work before the next read. An unrelated chat
          // message leaves other employees' confirmed work and leisure uninterrupted.
          const staff = this.state.staff;
          if (staff) {
            const rows = reconcileWork(staff.assignments, next);
            if (
              rows.length !== staff.assignments.length ||
              rows.some((row, index) => row !== staff.assignments[index])
            ) {
              this.publish({
                ...this.state,
                staff: { ...staff, assignments: rows },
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
    const visible = () => {
      if (document.visibilityState === "visible") void reload();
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
      this.publish(empty("loading"));
    };
    this.close = close;
    return close;
  }
}
