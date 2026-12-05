import { ApiError, apiFetch } from "@moldy/room-client/api-client";
import { observeRoom } from "@moldy/room-client/room-client";
import { readRoomStaff } from "@moldy/room-client/room-active";
import { RoomTimelineStore } from "@moldy/room-client/room-store";

import { reconcileWork } from "./room-work";

type Staff = Awaited<ReturnType<typeof readRoomStaff>>;
type ReadStatus = "loading" | "ready" | "retrying" | "denied" | "error";
export interface OfficeRoomState {
  status: ReadStatus;
  staff?: Staff;
}

type Identity = { user: string; org: string };

async function readIdentity(signal: AbortSignal): Promise<Identity | null> {
  const options = { signal, cache: "no-store" } as const;
  const [user, orgs] = await Promise.all([
    apiFetch<{ id: string }>("/api/auth/me", options),
    apiFetch<{ id: string; is_active: boolean; tenant_status: string }[]>(
      "/api/me/organizations",
      options,
    ),
  ]);
  const org = orgs.find(
    (row) => row.is_active && row.tenant_status === "active",
  );
  return org && user.id ? { user: user.id, org: org.id } : null;
}

/** One mounted office owns its observation and all supplementary reads. */
export class OfficeRoomReader {
  private state: OfficeRoomState = { status: "loading" };
  private readonly listeners = new Set<() => void>();

  constructor(readonly roomId: string) {}

  getSnapshot = () => this.state;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private publish(status: ReadStatus, staff?: Staff) {
    this.state = { status, staff };
    for (const listener of this.listeners) listener();
  }

  open() {
    const session = new AbortController();
    let subscription: AbortController | undefined;
    let request: AbortController | undefined;
    let identity: Identity | null = null;
    let retryDenied = true;
    const timeline = new RoomTimelineStore(this.roomId);
    let last = timeline.getSnapshot();

    const deny = () => {
      request?.abort();
      this.publish("denied");
    };
    const checkIdentity = async (signal: AbortSignal) => {
      const next = await readIdentity(signal);
      signal.throwIfAborted();
      if (!next) return false;
      if (
        identity &&
        (identity.user !== next.user || identity.org !== next.org)
      ) {
        session.abort();
        subscription?.abort();
        request?.abort();
        this.publish("loading");
        window.location.replace("/office/");
        return false;
      }
      identity = next;
      return true;
    };
    const refresh = async () => {
      if (session.signal.aborted || !timeline.getSnapshot().cursor) return;
      request?.abort();
      const read = new AbortController();
      request = read;
      try {
        if (!(await checkIdentity(read.signal))) return deny();
        const staff = await readRoomStaff(this.roomId, read.signal);
        read.signal.throwIfAborted();
        const current = timeline.getSnapshot();
        this.publish(current.status === "ready" ? "ready" : "retrying", {
          ...staff,
          assignments: reconcileWork(staff.assignments, current),
        });
      } catch (error) {
        if (read.signal.aborted) return;
        if (
          error instanceof ApiError &&
          [401, 403, 404].includes(error.status)
        ) {
          subscription?.abort();
          deny();
          if (retryDenied) {
            retryDenied = false;
            timeline.clear("connecting");
            void observe();
          }
          return;
        }
        this.publish(
          "retrying",
          error instanceof ApiError && error.status === 429
            ? this.state.staff
            : undefined,
        );
      }
    };
    const observe = async () => {
      subscription?.abort();
      const connection = new AbortController();
      subscription = connection;
      try {
        if (!(await checkIdentity(connection.signal))) return deny();
        await observeRoom(timeline, connection.signal);
        if (
          !connection.signal.aborted &&
          timeline.getSnapshot().status === "denied" &&
          retryDenied
        ) {
          retryDenied = false;
          timeline.clear("connecting");
          void observe();
        }
      } catch (error) {
        if (connection.signal.aborted) return;
        if (error instanceof ApiError && error.status === 401) {
          deny();
          window.location.replace(
            "/login?" +
              new URLSearchParams({
                callbackUrl: location.pathname + location.search,
              }),
          );
        } else this.publish("error");
      }
    };
    const unsubscribe = timeline.subscribe(() => {
      const next = timeline.getSnapshot();
      const previous = last;
      last = next;
      if (!next.cursor) {
        request?.abort();
        this.publish(
          next.status === "denied"
            ? "denied"
            : next.status === "retrying"
              ? "retrying"
              : "loading",
        );
      } else if (next.status === "retrying") {
        this.publish("retrying", this.state.staff);
      } else if (
        previous.cursor !== next.cursor ||
        previous.status !== next.status
      ) {
        // A revision can remove a label or retire an attempt. Hide the prior projection
        // before fetching the recipient's new roster, thread links and versions.
        if (
          previous.messages !== next.messages ||
          previous.assignments !== next.assignments
        )
          this.publish("loading");
        void refresh();
      }
    });
    const onVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    const clock = window.setInterval(onVisible, 15_000);
    window.addEventListener("focus", onVisible);
    document.addEventListener("visibilitychange", onVisible);
    void observe();
    return () => {
      session.abort();
      unsubscribe();
      subscription?.abort();
      request?.abort();
      window.clearInterval(clock);
      window.removeEventListener("focus", onVisible);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }
}
