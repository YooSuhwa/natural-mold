import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { setTimeout as delay } from "node:timers/promises";

import {
  enterRoom,
  expect,
  expectStaffCleared,
  waitForOffice,
  withUser,
} from "./office_live_probe.mjs";

// The isolated issuer shares the test gateway's cookie host, database and signing keys.
// Only its access-token lifetime differs. This exercises the product's ordinary refresh.
async function accessExpiry(context, fixture, baseURL) {
  const cookie = (await context.cookies(baseURL)).find(
    (candidate) => candidate.name === "moldy_at",
  );
  assert.ok(cookie?.httpOnly, "Expected a signed-in access cookie");
  const now = Date.now();
  const expiresAt = Math.ceil(cookie.expires * 1000);
  assert.ok(
    expiresAt > now && expiresAt - now <= 61_000,
    "The office acceptance requires a one-minute access cookie",
  );
  const before = await context.request.get("/api/rooms/" + fixture.room_id);
  assert.equal(before.status(), 200);
  return expiresAt;
}

// Log out the exact test session from an independent cookie jar. The open browser
// retains its access and refresh cookies while the latter's server row is revoked.
async function revokeRefresh(browser, context, baseURL) {
  const twin = await browser.newContext({
    baseURL,
    storageState: await context.storageState(),
  });
  try {
    const csrf = (await twin.cookies(baseURL)).find((c) => c.name === "moldy_csrf");
    assert.ok(csrf, "The session must carry a CSRF cookie");
    const logout = await twin.request.post("/api/auth/logout", {
      headers: { "X-CSRF-Token": csrf.value },
    });
    assert.equal(logout.status(), 200);
  } finally {
    await twin.close();
  }
  assert.ok((await context.cookies(baseURL)).some((cookie) => cookie.name === "moldy_rt"));
}

// Heartbeats do not carry private events and do not reauthorize an idle subscriber.
// A normal human note makes the backend check the old stream's lease before delivery.
async function publishToExpiredStream(browser, fixture, baseURL) {
  return withUser(browser, fixture, "manager", async ({ api }) => {
    const id = randomUUID();
    const response = await api("POST", "/api/rooms/" + fixture.room_id + "/commands", {
      protocolVersion: "1.0", threadId: fixture.room_id, runId: "mctl1:room_post:" + id,
      messages: [], state: {}, tools: [], context: [],
      forwardedProps: { moldy: {
        operation: "room_post", clientRequestId: id, text: "세션 갱신 확인 " + id.slice(0, 8),
        audience: "humans", recipientIds: [],
      } },
    });
    assert.equal(response.status(), 200);
    const receipt = (await response.text()).split("\n").filter((line) => line.startsWith("data:"))
      .map((line) => JSON.parse(line.slice(5))).find((event) => event.name === "moldy.command_receipt")?.value;
    assert.equal(receipt?.status, "accepted");
    assert.equal(receipt?.clientRequestId, id);
  }, { baseURL });
}

async function sessionJourney(browser, fixture, options, revoked) {
  const role = revoked ? "manager" : "requester";
  const baseURL = options.baseURL ?? fixture.app_url;
  const officePath = "/office/rooms/" + fixture.room_id;
  return withUser(browser, fixture, role, async ({ context, page }) => {
    const expiresAt = await accessExpiry(context, fixture, baseURL);
    await enterRoom(page, fixture);
    await waitForOffice(page, fixture);
    const callback = new URL(page.url());
    assert.equal(callback.pathname, officePath);
    if (revoked) await revokeRefresh(browser, context, baseURL);

    const responses = [];
    const onResponse = (response) => {
      const path = new URL(response.url()).pathname;
      if (path.startsWith("/api/")) {
        responses.push({ path, status: response.status(), time: Date.now() });
      }
    };
    page.on("response", onResponse);
    try {
      // Waiting for actual cookie expiry preserves the server's clock and SSE lease.
      await delay(Math.max(0, expiresAt - Date.now()) + 1_000);
      await publishToExpiredStream(browser, fixture, baseURL);

      const refreshRows = () => responses.filter((row) => row.path === "/api/auth/refresh");
      const expectedRefresh = revoked ? 401 : 200;
      await expect.poll(
        () => refreshRows().filter((row) => row.status === expectedRefresh).length,
        { timeout: 60_000 },
      ).toBeGreaterThan(0);
      const firstRefresh = refreshRows().find((row) => row.status === expectedRefresh);
      assert.ok(
        responses.some((row) => row.path !== "/api/auth/refresh" && row.status === 401 && row.time <= firstRefresh.time),
        "A protected browser read must see expiry before the refresh completes",
      );
      if (!revoked) {
        assert.equal(refreshRows().length, 1, "Concurrent expiry checks must share one refresh");
        assert.equal(new URL(page.url()).pathname, officePath);
        const snapshotPath = "/api/rooms/" + fixture.room_id + "/snapshot";
        await expect.poll(
          () => responses.some((row) => row.path === snapshotPath && row.status === 200 && row.time >= firstRefresh.time),
          { timeout: 45_000 },
        ).toBe(true);
        await waitForOffice(page, fixture);
        assert.equal((await context.request.get("/api/rooms/" + fixture.room_id)).status(), 200);
        return { expiredProtectedRead: 401, refresh: 200, refreshRequests: 1, automaticSnapshot: 200 };
      }

      await page.waitForURL((url) => url.pathname === "/login", { timeout: 40_000 });
      const login = new URL(page.url());
      assert.equal(login.searchParams.get("callbackUrl"), callback.pathname + callback.search);
      await expectStaffCleared(page, fixture);
      await page.locator("#login-email").fill(fixture.accounts[role].email);
      await page.locator("#login-password").fill(fixture.accounts[role].password);
      await page.getByRole("button", { name: "로그인", exact: true }).click();
      await page.waitForURL(
        (url) => url.pathname === callback.pathname && url.search === callback.search,
        { timeout: 60_000 },
      );
      await waitForOffice(page, fixture);
      return { expiredProtectedRead: 401, revokedRefresh: 401, loginReturnedToRoom: true };
    } catch (error) {
      const access = (await context.cookies(baseURL)).find((cookie) => cookie.name === "moldy_at");
      const routes = new Map(responses.map((row) => [
        row.status + " " + row.path.replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/gi, "{id}"),
        Math.round((row.time - expiresAt) / 1000),
      ]));
      const message = JSON.stringify({
        role,
        page: new URL(page.url()).pathname,
        secondsPastExpiry: Math.floor((Date.now() - expiresAt) / 1000),
        remainingAccessSeconds: access ? Math.floor(access.expires - Date.now() / 1000) : null,
        lastResponseSecondsFromExpiry: Object.fromEntries(routes),
      });
      throw new Error("Office session check failed " + message, { cause: error });
    } finally {
      page.off("response", onResponse);
    }
  }, { baseURL, loginOrigin: options.shortTtlOrigin });
}

export async function verifySessions(browser, fixture, options = {}) {
  assert.ok(options.shortTtlOrigin, "A dedicated short-access issuer is required");
  const cases = await Promise.allSettled([
    sessionJourney(browser, fixture, options, false),
    sessionJourney(browser, fixture, options, true),
  ]);
  const failed = cases.filter((result) => result.status === "rejected");
  if (failed.length) throw new AggregateError(failed.map((result) => result.reason), "Office session checks failed");
  return { renewed: cases[0].value, signedOut: cases[1].value };
}
