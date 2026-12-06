import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { access, mkdir, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { enterOffice, expect, loginOfficeContext } from "./office_live_session.mjs";
import { roomForm, roomRow } from "./timeline_browser_session.mjs";
import { installRoomWire } from "./timeline_browser_wire.mjs";

const timing = { timeout: 60_000 };
const canvasSelector = "canvas[data-office-courier-deliveries]";
const roles = ["requester", "manager", "observer"];

async function getAssignment(context, room, assignment) {
  let response;
  await expect.poll(async () => {
    response = await context.request.get(`/api/rooms/${room}/assignments?active=true&include_decisions=true`);
    if (![200, 429, 503].includes(response.status())) {
      throw new Error("Cannot read active work: " + response.status());
    }
    return response.status();
  }, timing).toBe(200);
  const { items } = await response.json();
  return items.find((row) => row.assignment_id === assignment);
}

// Record actual animation starts, including a duplicate that finishes between assertions.
async function watchCourier(page) {
  await page.addInitScript(() => {
    const deliveries = [];
    window.officeRoleDeliveries = deliveries;
    const observer = new MutationObserver((mutations) => {
      for (const { target, oldValue } of mutations) {
        if (!(target instanceof HTMLCanvasElement)) continue;
        const count = Number(target.dataset.officeCourierDeliveries);
        if (count <= Number(oldValue) || count <= 0) continue;
        deliveries.push({ count, assignment: target.dataset.officeCourierAssignment });
      }
    });
    observer.observe(document, {
      subtree: true,
      attributes: true,
      attributeOldValue: true,
      attributeFilter: ["data-office-courier-deliveries"],
    });
  });
}

async function installOfflineCut(page, room) {
  // Chromium can keep an already established SSE socket alive after setOffline(true).
  // Interrupt only this observer's existing fetch. The real gateway handles the reconnect.
  await page.addInitScript((roomId) => {
    const original = window.fetch.bind(window);
    window.fetch = (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input, location.href);
      if (url.pathname !== "/api/rooms/" + roomId + "/ag-ui" || !url.searchParams.has("live_provenance"))
        return original(input, init);
      const connection = new AbortController();
      const signal = init?.signal ?? (input instanceof Request ? input.signal : null);
      window.cutOfficeObservation = () => connection.abort();
      return original(input, {
        ...init,
        signal: signal ? AbortSignal.any([signal, connection.signal]) : connection.signal,
      });
    };
  }, room);
}

async function selectedWork(page, fixture, agent) {
  const staff = page.locator(`[data-office-roster-id="${agent}"]`);
  const panel = page.getByRole("region", {
    name: `${fixture.agent_names[agent]} 업무`,
    exact: true,
  });
  // A new permission check can clear the selected panel while replacing the roster.
  // Use the employee's visible control again after its authorized row returns.
  await expect.poll(async () => {
    if (await panel.isVisible()) return true;
    if (await staff.isVisible()) await staff.click();
    return panel.isVisible();
  }, timing).toBe(true);
  return panel;
}

async function checkLink(viewer, fixture, row) {
  const panel = await selectedWork(viewer.page, fixture, row.assignee.id);
  const link = panel.getByRole("link", { name: row.message_label, exact: true });
  await expect(link).toBeVisible(timing);
  const href = new URL(await link.getAttribute("href"), fixture.app_url);
  assert.equal(href.origin, fixture.app_url);
  assert.equal(href.pathname, "/projects/" + fixture.room_id);
  assert.equal(href.searchParams.get("thread"), row.thread_id);
  assert.equal(href.searchParams.get("msg"), row.message_id);
  assert.equal(href.searchParams.get("panel"), row.detail_allowed ? "assignment:" + row.assignment_id : null);
  return link;
}

async function confirmBaseline(viewer, fixture) {
  await viewer.page.bringToFront();
  await expect(viewer.page.locator(`[data-office-roster-id="${fixture.scripted_recipient_agent_id}"]`))
    .toBeVisible(timing);
  const baseline = await getAssignment(viewer.context, fixture.room_id, fixture.assignment);
  assert.equal(baseline?.status, "waiting");
  assert.equal(baseline.message_label, fixture.label);
  assert.equal(baseline.detail_allowed, viewer.role === "requester");
  await checkLink(viewer, fixture, baseline);
  await expect(viewer.page.locator(canvasSelector)).toHaveAttribute("data-office-courier-deliveries", "0", timing);
}

async function followBaselineLink(viewer, fixture) {
  await viewer.page.bringToFront();
  const baseline = await getAssignment(viewer.context, fixture.room_id, fixture.assignment);
  const link = await checkLink(viewer, fixture, baseline);
  await link.click();
  const detail = viewer.page.getByRole("dialog", { name: "배정 상세", exact: true });
  if (baseline.detail_allowed) {
    await expect(detail.getByRole("textbox", { name: "답변", exact: true })).toBeVisible(timing);
  } else {
    const thread = viewer.page.getByRole("complementary", { name: "스레드", exact: true });
    const message = thread.getByLabel("스레드 답글", { exact: true }).locator("[data-room-message-body]")
      .filter({ hasText: baseline.message_label });
    await expect(message).toBeVisible(timing);
    await expect(message).toHaveText(baseline.message_label, timing);
    await expect(detail).toHaveCount(0);
  }
}

async function clickRoomCommand(page, wire, room, operation, button) {
  const [response] = await Promise.all([
    page.waitForResponse((event) => {
      const request = event.request();
      return request.method() === "POST" &&
        new URL(event.url()).pathname === `/api/rooms/${room}/commands` &&
        request.postDataJSON()?.forwardedProps?.moldy?.operation === operation;
    }, timing),
    button.click(),
  ]);
  assert.equal(response.status(), 200);
  const commandId = response.request().postDataJSON().forwardedProps.moldy.clientRequestId;
  await expect.poll(() => wire.completedReceipt()?.clientRequestId, timing).toBe(commandId);
  const receipt = wire.completedReceipt();
  assert.equal(receipt?.operation, operation);
  assert.equal(receipt.status, "accepted");
  assert.equal(receipt.clientRequestId, commandId);
  return receipt;
}

async function sendFromRoom(page, wire, fixture, text, recipient) {
  const welcome = page.getByRole("dialog", { name: "Moldy에 오신 것을 환영합니다", exact: true });
  let welcomeDismissals = 0;
  await page.addLocatorHandler(welcome, async () => {
    await welcome.getByRole("button", { name: "나중에", exact: true }).click();
    welcomeDismissals++;
  });
  await page.bringToFront();
  await page.goto("/projects/" + fixture.room_id, { waitUntil: "domcontentloaded" });
  const form = roomForm(page);
  await expect(form).toBeVisible(timing);
  await form.getByRole("textbox", { name: "룸에 보낼 메시지" }).fill(text);
  await form.getByRole("button", { name: "참여자 멘션" }).click();
  await page.locator(`[role="option"][data-moldy-participant-id="${recipient}"]`).click();
  await expect(form.locator(`[data-moldy-recipient-id="${recipient}"]`)).toBeVisible(timing);
  const receipt = await clickRoomCommand(
    page, wire, fixture.room_id, "room_post", form.getByRole("button", { name: "보내기", exact: true }),
  );
  assert.equal(receipt.assignmentIds.length, 1);
  return { ...receipt, welcomeDismissals };
}

async function checkRepresentative(viewers, fixture) {
  const manager = viewers.find((viewer) => viewer.role === "manager");
  const writer = await manager.context.newPage();
  const wire = await installRoomWire(writer, [fixture.app_url]);
  const employee = fixture.scripted_recipient_agent_id;
  let release;
  try {
    if (fixture.representative_barrier) {
      assert.ok(fixture.representative_started, "Missing worker observation path");
      await rm(fixture.representative_started, { force: true });
      await writeFile(fixture.representative_barrier, "", { flag: "wx", mode: 0o600 });
      release = () => Promise.all([fixture.representative_barrier, fixture.representative_started]
        .map((file) => rm(file, { force: true })));
    }
    const post = await sendFromRoom(writer, wire, fixture,
      "E2E_VISUAL_SLOW_STREAM 업무 처리 상태 " + randomUUID().slice(0, 8), employee);
    const [runningId] = post.assignmentIds;
    if (fixture.representative_started) {
      await expect.poll(() => access(fixture.representative_started).then(() => true, () => false), timing).toBe(true);
    }
    const byRole = {};
    await Promise.all(viewers.map(async (viewer) => {
      const expected = viewer.role === "requester" ? "waiting" : "running";
      const marker = viewer.page.locator(`[data-office-agent-id="${employee}"]`);
      const roster = viewer.page.locator(`[data-office-roster-id="${employee}"] [data-office-work]`);
      await expect.poll(async () => {
        const response = await viewer.context.request.get(`/api/rooms/${fixture.room_id}/assignments?active=true&include_decisions=true`);
        if ([429, 503].includes(response.status())) return [response.status()];
        assert.equal(response.status(), 200);
        const { items } = await response.json();
        const waiting = items.find((row) => row.assignment_id === fixture.assignment);
        const running = items.find((row) => row.assignment_id === runningId);
        return [
          waiting?.assignee.id, waiting?.status, waiting?.can_decide === true,
          running?.assignee.id, running?.status,
          await marker.getAttribute("data-office-work-pose"), await roster.getAttribute("data-office-work"),
        ];
      }, { ...timing, intervals: [150, 250, 400] })
        .toEqual([employee, "waiting", viewer.role === "requester", employee, "running", expected, expected]);
      byRole[viewer.role] = expected;
    }));
    return {
      waitingId: fixture.assignment,
      runningId,
      welcomeDismissals: post.welcomeDismissals,
      byRole,
    };
  } finally {
    try {
      if (release) await release();
    } finally {
      await wire.close();
      await writer.close();
    }
  }
}

async function withdrawSource(page, wire, fixture, message) {
  const row = roomRow(page, message);
  await row.locator('[data-room-action="delete"]').click();
  const receipt = await clickRoomCommand(page, wire, fixture.room_id, "room_delete",
    row.locator('[data-room-action="confirm-delete"]'));
  const choice = page.locator('[data-room-delete-work]');
  await choice.locator('[data-room-action="keep-deleted-work"]').click();
  await expect(row).toHaveAttribute("data-moldy-message-state", "deleted", timing);
  return receipt;
}

async function waitForLive(page) {
  return page.waitForResponse((response) => {
    const url = new URL(response.url());
    return response.status() === 200 && url.pathname.endsWith("/ag-ui") &&
      url.searchParams.get("live_provenance") === "true";
  }, timing);
}

export async function runOfficeLiveRoles(browser, fixture, output, { representativeOnly = false } = {}) {
  assert.equal(new Set([...roles, "outsider"].map((role) => fixture.accounts[role]?.id).filter(Boolean)).size, 4,
    "Need a distinct authorized observer plus an outsider");
  const viewers = [];
  let phase = "normal-entry";
  const reached = {};
  await mkdir(output, { recursive: true });
  const record = async (name, value) => {
    reached[name] = value;
    await writeFile(path.join(output, "office-live-roles-progress.json"), JSON.stringify(reached, null, 2));
  };
  try {
    for (const role of roles) {
      const context = await loginOfficeContext(browser, fixture, role,
        role === "manager" ? { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } : {});
      const page = await context.newPage();
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message.slice(0, 180)));
      page.on("crash", () => errors.push("renderer crashed"));
      viewers.push({ role, context, page, errors });
      page.setDefaultTimeout(timing.timeout);
      await watchCourier(page);
      if (role === "observer") await installOfflineCut(page, fixture.room_id);
    }
    await Promise.all(viewers.map((viewer) =>
      Promise.all([waitForLive(viewer.page), enterOffice(viewer.page, fixture.room_id)])));
    if (representativeOnly) {
      phase = "recipient-specific-representative";
      for (const { page } of viewers) {
        const employee = page.locator(`[data-office-roster-id="${fixture.scripted_recipient_agent_id}"]`);
        await expect(employee.locator("[data-office-work]")).toHaveAttribute("data-office-work", "waiting", timing);
      }
      const result = await checkRepresentative(viewers, fixture);
      await writeFile(path.join(output, "office-live-representative.json"), JSON.stringify(result, null, 2));
      return result;
    }
    phase = "recipient-specific-baseline";
    for (const viewer of viewers) await confirmBaseline(viewer, fixture);
    await record("baseline", { assignment: fixture.assignment, roles, deliveries: 0 });
    const [requester, manager, observer] = viewers;
    const writer = await requester.context.newPage();
    const wire = await installRoomWire(writer, [fixture.app_url]);
    const unique = "현장 검수 " + randomUUID().slice(0, 8);
    phase = "observer-disconnect";
    const offline = observer.page.waitForEvent("requestfailed", {
      predicate: (req) => new URL(req.url()).pathname.endsWith("/ag-ui"), ...timing,
    });
    await observer.context.setOffline(true);
    await observer.page.evaluate(() => window.cutOfficeObservation());
    await offline;
    phase = "live-assignment";
    const post = await sendFromRoom(writer, wire, fixture, unique + " " + fixture.scripted_marker,
      fixture.free_recipient_agent_id);
    const [assignment] = post.assignmentIds;
    await expect(roomRow(writer, post.messageId)).toBeVisible(timing);
    await record("posted", {
      message: post.messageId,
      assignment,
      receipt: post.receiptId,
      welcomeDismissals: post.welcomeDismissals,
    });

    for (const viewer of [requester, manager]) {
      await expect.poll(() => viewer.page.evaluate(() => window.officeRoleDeliveries), timing)
        .toEqual([{ count: 1, assignment }]);
    }
    await record("newDeliveries", { requester: assignment, manager: assignment });
    phase = "observer-reconnect";
    const reconnected = waitForLive(observer.page);
    await observer.context.setOffline(false);
    await reconnected;
    for (const viewer of viewers) {
      let work;
      await expect.poll(async () => {
        work = await getAssignment(viewer.context, fixture.room_id, assignment);
        return work?.status;
      }, timing).toBe("waiting");
      assert.equal(work.message_id, post.messageId);
      assert.ok(work.message_label.includes(unique));
      await checkLink(viewer, fixture, work);
      await expect(viewer.page.locator(canvasSelector)).toHaveAttribute("data-office-courier-deliveries",
        viewer === observer ? "0" : "1", timing);
      await viewer.page.screenshot({ path: path.join(output, `role-${viewer.role}-active.png`) });
    }
    await record("observerReplay", { assignment, deliveries: 0 });

    phase = "withdraw-source-but-keep-work";
    const deleted = await withdrawSource(writer, wire, fixture, post.messageId);
    await wire.close();
    await writer.close();
    for (const viewer of viewers) {
      await expect.poll(async () => {
        const work = await getAssignment(viewer.context, fixture.room_id, assignment);
        return work && [work.status, work.message_label ?? null, work.thread_id ?? null, work.wait_reason ?? null, work.detail_allowed];
      }, timing).toEqual(["waiting", null, null, null, false]);
      const panel = await selectedWork(viewer.page, fixture, fixture.free_recipient_agent_id);
      const row = panel.locator(`[data-office-assignment-id="${assignment}"]`);
      await expect(row.locator('[data-status="waiting"]')).toBeVisible(timing);
      await expect(row.locator("a")).toHaveCount(0);
      await expect(viewer.page.getByText(unique, { exact: false })).toHaveCount(0);
      await expect(panel.locator(`a[href*="${post.messageId}"], a[href*="${assignment}"]`)).toHaveCount(0);
      await expect(viewer.page.locator(canvasSelector)).toHaveAttribute("data-office-courier-deliveries",
        viewer === observer ? "0" : "1", timing);
    }
    await record("sourceWithdrawn", { assignment, deleteReceipt: deleted.receiptId, roles });

    phase = "reload-without-delivery";
    await requester.page.reload({ waitUntil: "domcontentloaded" });
    const afterReload = await selectedWork(requester.page, fixture, fixture.free_recipient_agent_id);
    await expect(afterReload.locator(`[data-office-assignment-id="${assignment}"] [data-status="waiting"]`)).toBeVisible(timing);
    await expect(requester.page.locator(canvasSelector)).toHaveAttribute("data-office-courier-deliveries", "0", timing);
    phase = "recipient-specific-representative";
    const representative = await checkRepresentative(viewers, fixture);
    await record("representative", representative);
    phase = "open-original-work";
    for (const viewer of viewers) await followBaselineLink(viewer, fixture);
    const result = {
      roomId: fixture.room_id,
      baseline: fixture.assignment,
      requesterPrivateDetail: true,
      managerAndObserverPublicThread: true,
      newAssignment: assignment,
      postReceipt: post.receiptId,
      withdrawnMessage: post.messageId,
      deleteReceipt: deleted.receiptId,
      deliveryCounts: { requester: 1, manager: 1, observerAfterReconnect: 0, requesterAfterReload: 0 },
      activeWithoutSource: true,
      representative,
    };
    await writeFile(path.join(output, "office-live-roles.json"), JSON.stringify(result, null, 2));
    return result;
  } catch (error) {
    const states = await Promise.all(viewers.map(async ({ role, page, errors }) => ({
      role, path: new URL(page.url()).pathname,
      scene: await page.locator(canvasSelector).evaluateAll((items) => items.map((canvas) => ({
        deliveries: canvas.dataset.officeCourierDeliveries, phase: canvas.dataset.officeCourierPhase,
      }))).catch(() => []),
      rosterCount: await page.locator("[data-office-roster-id]").count().catch(() => 0),
      rosterIds: await page.locator("[data-office-roster-id]").evaluateAll(
        (rows) => rows.map((row) => row.dataset.officeRosterId),
      ).catch(() => []),
      status: await page.getByRole("status").allTextContents().catch(() => []),
      panels: await page.locator("[data-office-panel-title]").allTextContents().catch(() => []),
      errors,
    })));
    const reason = error instanceof Error
      ? error.message.split("\n").slice(0, 8).join(" ").slice(0, 900)
      : "Unknown failure";
    await writeFile(path.join(output, "office-live-roles-failure.json"), JSON.stringify({ phase, reason, states }, null, 2));
    throw new Error("Office live roles failed at " + phase, { cause: error });
  } finally {
    await Promise.all(viewers.map(({ context }) => context.close()));
  }
}
