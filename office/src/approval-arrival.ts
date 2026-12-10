import type { OfficeApproval } from "./room-collaboration";

export type ApprovalReading = { assignmentId: string; waitId?: string };

const waitMs = 10_000;

interface WaitClock {
  remaining: number;
  since: number | null;
}

export class ApprovalArrival {
  private readonly clocks = new Map<string, WaitClock>();
  private rows: readonly OfficeApproval[] = [];
  private total = 0;
  private queued: OfficeApproval[] = [];
  private notices = new Map<string, OfficeApproval>();
  private changed = false;
  private nextDue = Infinity;

  sync(
    page: { items: readonly OfficeApproval[]; total: number } | undefined,
    reading: ApprovalReading | undefined,
    now: number,
  ) {
    if (page) {
      const current = new Set(page.items.map(({ id }) => id));
      for (const id of this.clocks.keys()) if (!current.has(id)) this.clocks.delete(id);
    }
    this.rows = page?.items ?? [];
    this.total = page?.total ?? 0;
    for (const row of this.rows) {
      const clock = this.clocks.get(row.id) ?? { remaining: waitMs, since: now };
      const pause = reading?.assignmentId === row.assignmentId &&
        (!reading.waitId || row.id === reading.waitId);
      if (pause && clock.since !== null) {
        clock.remaining = Math.max(0, clock.remaining - (now - clock.since));
        clock.since = null;
      } else if (!pause && clock.since === null) clock.since = now;
      this.clocks.set(row.id, clock);
    }
    this.changed = true;
  }

  clear() {
    this.clocks.clear();
    this.sync(undefined, undefined, 0);
  }

  tick(now: number): boolean {
    if (!this.changed && now < this.nextDue) return false;
    const queued: OfficeApproval[] = [];
    const notices = new Map<string, OfficeApproval>();
    this.nextDue = Infinity;
    for (const row of this.rows) {
      const clock = this.clocks.get(row.id)!;
      const due = clock.remaining === 0 ? now : (clock.since ?? Infinity) + clock.remaining;
      if (due <= now) queued.push(row);
      else {
        this.nextDue = Math.min(this.nextDue, due);
        if (row.agentId && !notices.has(row.agentId)) notices.set(row.agentId, row);
      }
    }
    const changed = this.changed || queued.length !== this.queued.length;
    this.changed = false;
    if (changed) {
      this.queued = queued;
      this.notices = notices;
    }
    return changed;
  }

  get queue() {
    return {
      items: this.queued,
      total: this.queued.length + (this.queued.length === this.rows.length
        ? Math.max(0, this.total - this.rows.length) : 0),
    };
  }

  notice(agentId: string) {
    return this.notices.get(agentId);
  }
}
