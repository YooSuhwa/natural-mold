import { describe, expect, it } from "vitest";
import { ApprovalArrival } from "./approval-arrival";
import type { OfficeApproval } from "./room-collaboration";

const row: OfficeApproval = {
  id: "approval",
  assignmentId: "assignment",
  agentId: "employee",
  threadId: "thread",
  messageId: "message",
  canOpen: true,
};
const page = { items: [row], total: 1 };

describe("approval arrival", () => {
  it("raises the notice in place, and queues the wait only after ten seconds", () => {
    const stages = new ApprovalArrival();
    stages.sync(page, undefined, 20);
    stages.tick(10_019);
    expect(stages.notice("employee")).toBe(row);
    expect(stages.queue.items).toEqual([]);
    stages.tick(10_020);
    expect(stages.notice("employee")).toBeUndefined();
    expect(stages.queue.items).toEqual([row]);
  });

  it("pauses when the exact decision is open and forgets a resolved wait", () => {
    const stages = new ApprovalArrival();
    stages.sync(page, undefined, 0);
    stages.sync(page, { assignmentId: row.assignmentId, waitId: row.id }, 3_000);
    stages.tick(18_000);
    expect(stages.notice("employee")).toBe(row);
    stages.sync(page, undefined, 18_000);
    stages.tick(24_999);
    expect(stages.queue.items).toEqual([]);
    stages.tick(25_000);
    expect(stages.queue.items).toEqual([row]);
    stages.sync({ items: [], total: 0 }, undefined, 25_100);
    stages.tick(25_100);
    expect(stages.queue).toEqual({ items: [], total: 0 });
    expect(stages.notice("employee")).toBeUndefined();
  });

  it("never allocates a line slot to a wait resolved during the first notice", () => {
    const stages = new ApprovalArrival();
    stages.sync(page, undefined, 0);
    stages.sync({ items: [], total: 0 }, undefined, 1_000);
    stages.tick(20_000);
    expect(stages.queue.items).toEqual([]);
    expect(stages.notice("employee")).toBeUndefined();
  });
});
