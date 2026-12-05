import { ApiError, apiFetch } from "@moldy/room-client/api-client";
import {
  readAppearance,
  type AppearanceRecord,
} from "@moldy/room-client/appearance";
import type { RoomRosterEntry } from "@moldy/room-client/room-types";

export interface StudioAgent {
  id: string;
  name: string;
}

interface LinkedEmployee extends StudioAgent {
  record: AppearanceRecord;
}

export interface StudioStaffState {
  status: "loading" | "ready" | "stale" | "denied" | "error";
  roster: StudioAgent[];
  slots: (LinkedEmployee | null)[];
}

function empty(status: StudioStaffState["status"]): StudioStaffState {
  return { status, roster: [], slots: [] };
}

async function readIdentity(signal: AbortSignal) {
  const options = { signal, cache: "no-store" } as const;
  const [user, orgs] = await Promise.all([
    apiFetch<{ id: string }>("/api/auth/me", options),
    apiFetch<{ id: string; is_active: boolean; tenant_status: string }[]>(
      "/api/me/organizations",
      options,
    ),
  ]);
  const org = orgs.find((o) => o.is_active && o.tenant_status === "active");
  return org ? user.id + ":" + org.id : null;
}

/** Preserve occupied slots when a roster is reordered, or a member leaves. */
export function assignSlots(
  roster: StudioAgent[],
  previous: (string | null)[],
  count: number,
) {
  const byId = new Map(roster.map((agent) => [agent.id, agent]));
  const result = Array.from({ length: count }, (_, index) => {
    const id = previous[index];
    return id ? (byId.get(id) ?? null) : null;
  });
  const seated = new Set(result.map((agent) => agent?.id));
  const others = roster
    .filter((agent) => !seated.has(agent.id))
    .sort((a, b) => a.id.localeCompare(b.id));
  return result.map((agent) => agent ?? others.shift() ?? null);
}

export class StudioStaff {
  private state = empty("loading");
  private listeners = new Set<() => void>();
  private request?: AbortController;
  private identity: string | null = null;
  private preferred: (string | null)[] = [];
  private active = false;
  constructor(
    readonly roomId: string | null,
    private readonly count: number,
  ) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  getSnapshot = () => this.state;
  private publish(next: StudioStaffState) {
    this.state = next;
    this.listeners.forEach((listener) => listener());
  }
  deny = () => {
    this.request?.abort();
    this.preferred = [];
    this.publish(empty("denied"));
  };
  resync = () => {
    if (this.state.status === "ready")
      this.publish({ ...this.state, status: "stale" });
    return this.refresh();
  };
  refresh = async () => {
    if (!this.active || !this.roomId) return;
    this.request?.abort();
    const request = new AbortController();
    this.request = request;
    const { signal } = request;
    const options = { signal, cache: "no-store" } as const;
    const path = "/api/rooms/" + encodeURIComponent(this.roomId);
    try {
      const identity = await readIdentity(signal);
      signal.throwIfAborted();
      if (!identity || (this.identity && this.identity !== identity))
        return this.deny();
      this.identity = identity;
      const [authors, members] = await Promise.all([
        apiFetch<{ participants: RoomRosterEntry[] }>(
          path + "/authors",
          options,
        ),
        apiFetch<{ agents: { agent_id: string }[] }>(
          path + "/participants",
          options,
        ),
      ]);
      signal.throwIfAborted();
      const ids = new Set(members.agents.map((a) => a.agent_id));
      const roster = authors.participants
        .filter((a) => a.kind === "agent" && ids.has(a.id))
        .map((a) => ({ id: a.id, name: a.displayName }));
      const assigned = assignSlots(roster, this.preferred, this.count);
      if (
        this.state.slots.some(
          (slot) => slot && !roster.some((a) => a.id === slot.id),
        )
      ) {
        this.publish(empty("loading"));
      }
      const roomId = this.roomId;
      const slots = await Promise.all(
        assigned.map(async (agent) => {
          if (!agent) return null;
          const record = await readAppearance(roomId, agent.id, signal);
          if (record.agent_id !== agent.id)
            throw new Error("Appearance identity mismatch");
          return { ...agent, record };
        }),
      );
      signal.throwIfAborted();
      if (identity !== (await readIdentity(signal))) {
        signal.throwIfAborted();
        return this.deny();
      }
      signal.throwIfAborted();
      this.preferred = assigned.map((a) => a?.id ?? null);
      this.publish({ status: "ready", roster, slots });
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status))
        this.deny();
      else if (
        (this.state.status === "ready" || this.state.status === "stale") &&
        (error instanceof TypeError ||
          (error instanceof ApiError &&
            (error.status === 408 ||
              error.status === 429 ||
              error.status >= 500)))
      ) {
        // A temporary outage must not unmount an open editor and discard its local draft.
        this.publish({ ...this.state, status: "stale" });
      } else this.publish(empty("error"));
    }
  };
  replaceSlot(index: number, id: string) {
    if (!this.state.roster.some((agent) => agent.id === id)) return;
    const other = this.preferred.indexOf(id);
    if (other === index) return;
    if (other !== -1) this.preferred[other] = this.preferred[index] ?? null;
    this.preferred[index] = id;
    this.publish(empty("loading"));
    void this.refresh();
  }
  saved = (updated: AppearanceRecord) => {
    if (!this.active || !["ready", "stale"].includes(this.state.status)) return;
    this.request?.abort();
    const slots = this.state.slots.map((agent) =>
      agent?.id === updated.agent_id &&
      agent.record.can_edit &&
      agent.record.version <= updated.version
        ? { ...agent, record: updated }
        : agent,
    );
    this.publish({ ...this.state, slots });
    void this.refresh();
  };
  open = () => {
    this.active = true;
    if (!this.roomId)
      return () => {
        this.active = false;
      };
    void this.refresh();
    const onFocus = () => {
      if (document.visibilityState === "visible") void this.refresh();
    };
    const timer = window.setInterval(onFocus, 15_000);
    window.addEventListener("offline", this.resync);
    window.addEventListener("focus", onFocus);
    window.addEventListener("online", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      this.active = false;
      this.request?.abort();
      this.preferred = [];
      this.identity = null;
      this.state = empty("loading");
      window.clearInterval(timer);
      window.removeEventListener("offline", this.resync);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("online", onFocus);
      document.removeEventListener("visibilitychange", onFocus);
    };
  };
}
