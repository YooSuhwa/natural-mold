// Browser regression for routing decisions. All API responses are controlled fixtures.
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium, expect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [origin, output] = process.argv.slice(2);
if (!origin || !output)
  throw Error(
    "Usage: node scripts/rooms_verify/office_routes.mjs <office-url> <output>",
  );
const base = new URL(origin).origin;
const now = "2026-12-06T00:00:00Z";
const uuid = (index) =>
  "00000000-0000-4000-8000-" + String(index).padStart(12, "0");
const user = uuid(8001);
const org = uuid(8002);
const room = (index, name, archived = false) => ({
  id: uuid(index),
  name,
  purpose: null,
  response_mode: "mention_only",
  owner_user_id: user,
  created_at: now,
  updated_at: now,
  last_activity_at: now,
  archived_at: archived ? now : null,
  permissions: ["can_view"],
  textCommandsAvailable: false,
});
const active = room(1, "디자인 회의");
const archive = room(2, "보관 회의", true);
const browser = await chromium.launch(
  process.env.HEADED ? { channel: "chrome", headless: false } : {},
);
const results = [];

async function run(name, initial, check) {
  const context = await browser.newContext({ baseURL: base, locale: "ko-KR" });
  const page = await context.newPage();
  const state = {
    rooms: [],
    roomsOn: true,
    officeOn: true,
    operatorStop: false,
    signedIn: true,
    org,
    ...initial,
  };
  const reads = [];
  const errors = [];
  const scripts = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (request.resourceType() === "script")
      scripts.push(new URL(request.url()).pathname);
  });
  await page.addInitScript(() => {
    window.officeWebglAttempts = 0;
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (type, ...args) {
      if (type === "webgl" || type === "webgl2") window.officeWebglAttempts++;
      return getContext.call(this, type, ...args);
    };
    // Playwright route.fulfill closes a response immediately. An admitted room stream must
    // remain open while its independent authorized roster is being fetched.
    const fetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : input,
        location.href,
      );
      const room = /^\/api\/rooms\/([^/]+)\/ag-ui$/.exec(url.pathname)?.[1];
      if (!room) return fetch(input, init);
      const admitted = {
        type: "RUN_STARTED",
        threadId: room,
        runId: "mroom1:subscribe:" + crypto.randomUUID(),
      };
      return Promise.resolve(
        new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(
                new TextEncoder().encode(
                  "data: " + JSON.stringify(admitted) + "\n\n",
                ),
              );
              init?.signal?.addEventListener(
                "abort",
                () => controller.close(),
                { once: true },
              );
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
      );
    };
  });
  await page.route("**/api/**", (route) => {
    const { pathname, searchParams, search } = new URL(route.request().url());
    reads.push(pathname + search);
    const send = (data, status = 200) => route.fulfill({ status, json: data });
    if (pathname === "/api/auth/me")
      return state.signedIn ? send({ id: user }) : send({}, 401);
    if (pathname === "/api/auth/refresh") return send({}, 401);
    if (pathname === "/api/me/organizations")
      return send([
        { id: state.org, tenant_status: "active", is_active: true },
      ]);
    if (pathname === "/api/me/settings" && state.scopeUnavailable)
      return send({}, 503);
    if (pathname === "/api/me/settings")
      return send({
        settings: [
          {
            key: "projects.rooms",
            value: state.roomsOn,
            reason: state.operatorStop ? "operator_stop" : null,
          },
          { key: "projects.rooms.office", value: state.officeOn, reason: null },
        ],
      });
    if (pathname === "/api/rooms") {
      if (state.failList) return send({}, 500);
      const query = searchParams.get("search") ?? "";
      const offset = Number(searchParams.get("offset") ?? 0);
      const limit = Number(searchParams.get("limit") ?? 50);
      const matched = state.rooms.filter(
        (r) =>
          (searchParams.get("include_archived") === "true" || !r.archived_at) &&
          r.name.includes(query),
      );
      return send({
        items: matched.slice(offset, offset + limit),
        has_more: offset + limit < matched.length,
        pinned: null,
      });
    }
    const [, roomId, suffix] =
      /^\/api\/rooms\/([^/]+)(?:\/(.+))?$/.exec(pathname) ?? [];
    const detail = state.rooms.find((r) => r.id === roomId);
    if (detail) {
      if (!suffix && state.detailUnavailable) return send({}, 503);
      if (!suffix) return send(detail);
      if (suffix === "office-roster")
        return send({
          room_name: detail.name,
          read_only: !!detail.archived_at,
          permissions: detail.permissions,
          participants: [],
          agents: [],
          appearances: [],
        });
      if (suffix === "assignments") return send({ items: [] });
      if (suffix === "snapshot")
        return send({
          version: 1,
          roomId,
          assignmentId: null,
          messages: [],
          assignments: [],
          items: [],
          participants: [],
          cursor: "office-routing-fixture",
        });
    }
    return send({}, 404);
  });
  await page.route("**/login?*", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<title>Login return target</title>",
    }),
  );
  async function noScene() {
    assert.equal(await page.evaluate(() => window.officeWebglAttempts), 0);
    assert.deepEqual(
      scripts.filter((url) =>
        /\/three(?:[._-]|\/)|\/studio(?:\.|-)|\/scene\/view\.ts|\/assets\/view-/.test(
          url,
        ),
      ),
      [],
    );
  }
  try {
    await check({ page, state, reads, noScene });
    assert.deepEqual(errors, []);
    results.push({ name, passed: true });
    console.log("PASS", name);
  } catch (error) {
    results.push({ name, passed: false, error: error.message });
    console.error(
      "FAIL",
      name,
      new URL(page.url()).pathname,
      (
        await page
          .locator("body")
          .innerText()
          .catch(() => "")
      ).slice(0, 250),
      reads.slice(-10),
    );
    console.error(error.message);
  } finally {
    await context.close();
  }
}

const directory = "/office/rooms";
const detailUrl = (r) => directory + "/" + r.id;
const path = (page) => new URL(page.url()).pathname;
const roomLink = (page, r) =>
  page.getByRole("link", { name: r.name, exact: true });
const requestsRoom = (reads, r) =>
  reads.some((url) => url.split("?")[0] === "/api/rooms/" + r.id);

const setTabHidden = (page, hidden) =>
  page.evaluate((hide) => {
    if (hide) {
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        get: () => "hidden",
      });
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: true,
      });
    } else {
      delete document.visibilityState;
      delete document.hidden;
    }
    document.dispatchEvent(new Event("visibilitychange"));
    if (!hide) window.dispatchEvent(new Event("focus"));
  }, hidden);

try {
  for (const canCreate of [true, false]) {
    await run(
      "Empty home with " + (canCreate ? "create" : "invite") + " access",
      { roomsOn: canCreate },
      async ({ page, reads, noScene }) => {
        await page.goto("/office/");
        await expect(
          page.getByRole("heading", { name: "입장할 룸이 없습니다" }),
        ).toBeVisible();
        const create = page.getByRole("link", { name: "룸 만들기" });
        if (canCreate)
          await expect(create).toHaveAttribute("href", "/projects");
        else await expect(create).toHaveCount(0);
        assert.ok(
          reads.some(
            (url) =>
              url.startsWith("/api/rooms?") &&
              new URL(url, base).searchParams.get("limit") === "2",
          ),
        );
        await noScene();
      },
    );
  }
  await run(
    "One active room replaces home without a redirect loop",
    { rooms: [archive, active], roomsOn: false },
    async ({ page, reads }) => {
      await page.route("**/office-history-sentinel", (route) =>
        route.fulfill({ contentType: "text/html", body: "Previous page" }),
      );
      await page.goto("/office-history-sentinel");
      await page.goto("/office/");
      await expect(page).toHaveURL(base + detailUrl(active));
      await expect.poll(() => requestsRoom(reads, active)).toBe(true);
      await page.goBack();
      await expect(page).toHaveURL(base + "/office-history-sentinel");
    },
  );
  await run(
    "Multiple active rooms show names without opening a scene",
    { rooms: [active, room(3, "운영 회의")] },
    async ({ page, reads, noScene }) => {
      await page.goto("/office/");
      await expect(roomLink(page, active)).toBeVisible();
      await expect(roomLink(page, room(3, "운영 회의"))).toBeVisible();
      assert.equal(requestsRoom(reads, active), false);
      await noScene();
    },
  );
  await run(
    "Explicit list keeps its single result",
    { rooms: [archive, active] },
    async ({ page, reads, noScene }) => {
      await page.goto(directory);
      await expect(roomLink(page, active)).toHaveAttribute(
        "href",
        detailUrl(active),
      );
      await expect(roomLink(page, archive)).toHaveCount(0);
      assert.equal(path(page), directory);
      assert.equal(requestsRoom(reads, active), false);
      await noScene();
    },
  );
  const large = Array.from({ length: 22 }, (_, i) =>
    room(10 + i, "프로젝트 " + String(i + 1).padStart(2, "0")),
  );
  await run(
    "Search and pagination use fresh server pages",
    { rooms: large },
    async ({ page, reads, noScene }) => {
      await page.goto(directory);
      await expect(roomLink(page, large[0])).toBeVisible();
      await expect(roomLink(page, large[20])).toHaveCount(0);
      await page.getByRole("button", { name: "다음", exact: true }).click();
      await expect(roomLink(page, large[20])).toBeVisible();
      await expect(roomLink(page, large[0])).toHaveCount(0);
      assert.ok(
        reads.some(
          (url) => new URL(url, base).searchParams.get("offset") === "20",
        ),
      );
      const search = page.getByLabel("룸 이름 검색");
      await search.fill(large[3].name);
      await search.press("Enter");
      await expect(roomLink(page, large[3])).toBeVisible();
      await expect(roomLink(page, large[20])).toHaveCount(0);
      assert.ok(
        reads.some((url) => {
          const params = new URL(url, base).searchParams;
          return (
            params.get("search") === large[3].name &&
            !Number(params.get("offset"))
          );
        }),
      );
      assert.equal(path(page), directory);
      await noScene();
    },
  );
  await run(
    "Archived room can be opened directly",
    { rooms: [archive], roomsOn: false },
    async ({ page, reads }) => {
      await page.goto(detailUrl(archive) + "?view=list");
      await expect(
        page.getByRole("heading", { name: archive.name }),
      ).toBeVisible();
      await expect(page.getByText(/보관된 룸/)).toBeVisible();
      await expect
        .poll(() =>
          reads.includes("/api/rooms/" + archive.id + "/office-roster"),
        )
        .toBe(true);
      assert.equal(path(page), detailUrl(archive));
    },
  );
  for (const id of ["not-a-uuid", uuid(999)]) {
    await run(
      "Unavailable direct room " + id,
      {},
      async ({ page, reads, noScene }) => {
        await page.goto(directory + "/" + id);
        await expect(
          page.getByRole("link", { name: "룸 목록", exact: true }),
        ).toBeVisible();
        assert.equal(
          reads.some((p) => p.startsWith("/api/rooms/" + id + "/")),
          false,
        );
        assert.equal(requestsRoom(reads, { id }), id !== "not-a-uuid");
        await noScene();
      },
    );
  }
  for (const options of [
    { officeOn: false },
    { roomsOn: false, operatorStop: true },
  ]) {
    await run(
      "Gate blocks " +
        (options.operatorStop ? "operator stop" : "disabled office"),
      { rooms: [active], ...options },
      async ({ page, reads, noScene }) => {
        await page.goto(detailUrl(active));
        await expect(page.getByRole("status")).toHaveText(
          "오피스에 입장할 수 없습니다.",
        );
        assert.ok(reads.includes("/api/me/settings"));
        assert.equal(requestsRoom(reads, active), false);
        await noScene();
      },
    );
  }
  await run(
    "Failed room list can be retried",
    { rooms: [active], failList: true },
    async ({ page, state, noScene }) => {
      await page.goto(directory);
      const retry = page.getByRole("button", { name: "다시 시도" });
      await expect(retry).toBeVisible();
      state.failList = false;
      await retry.click();
      await expect(roomLink(page, active)).toBeVisible();
      await noScene();
    },
  );
  await run(
    "An unsent input survives rechecking the same account and organization",
    { rooms: [active] },
    async ({ page }) => {
      await page.goto(directory);
      await expect(roomLink(page, active)).toBeVisible();
      const search = page.getByRole("searchbox");
      await search.fill("입력 중");
      await setTabHidden(page, true);
      await expect(search).toHaveCount(0);
      await setTabHidden(page, false);
      await expect(search).toHaveValue("입력 중");
    },
  );
  await run(
    "A temporary access-check failure conceals content and keeps the draft for retry",
    { rooms: [active] },
    async ({ page, state }) => {
      await page.goto(directory);
      const input = page.getByRole("searchbox");
      await expect(roomLink(page, active)).toBeVisible();
      await input.fill("미완성 검색");
      state.scopeUnavailable = true;
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      const retry = page.getByRole("button", { name: "다시 시도" });
      await expect(retry).toBeVisible();
      await expect(input).toHaveCount(0);
      await expect(roomLink(page, active)).toHaveCount(0);
      state.scopeUnavailable = false;
      await retry.click();
      await expect(input).toHaveValue("미완성 검색");
      await expect(roomLink(page, active)).toBeVisible();
    },
  );
  await run(
    "An open directory drops rooms that are archived or no longer visible",
    { rooms: [active, room(3, "소품 회의")] },
    async ({ page, state, noScene }) => {
      await page.clock.install();
      await page.goto(directory);
      await expect(roomLink(page, active)).toBeVisible();
      const remaining = state.rooms[1];
      state.rooms = [remaining];
      await page.clock.fastForward(15001);
      await expect(roomLink(page, active)).toHaveCount(0);
      await expect(roomLink(page, remaining)).toBeVisible();
      assert.equal(path(page), directory);
      await noScene();
    },
  );
  for (const target of ["scopeUnavailable", "detailUnavailable"]) {
    await run(
      `A temporary ${target} removes previously verified room information`,
      { rooms: [active] },
      async ({ page, state }) => {
        await page.goto(detailUrl(active) + "?view=list");
        const heading = page.getByRole("heading", { name: active.name });
        await expect(heading).toBeVisible();
        state[target] = true;
        await page.evaluate(() => window.dispatchEvent(new Event("focus")));
        const retry = page.getByRole("button", { name: "다시 연결" });
        await expect(retry).toBeVisible();
        await expect(heading).toHaveCount(0);
        state[target] = false;
        await retry.click();
        await expect(heading).toBeVisible();
      },
    );
  }
  await run(
    "Organization changed in another tab",
    { rooms: [active, room(4, "운영 회의")] },
    async ({ page, state, noScene }) => {
      await page.goto(directory);
      await expect(roomLink(page, active)).toBeVisible();
      // Emulate returning to a hidden tab after another authenticated tab switched org.
      await setTabHidden(page, true);
      await expect(roomLink(page, active)).toHaveCount(0);
      state.org = uuid(8003);
      state.rooms = [];
      await setTabHidden(page, false);
      await expect(page).toHaveURL(base + "/office/");
      await expect(
        page.getByRole("heading", { name: "입장할 룸이 없습니다" }),
      ).toBeVisible();
      await expect(roomLink(page, active)).toHaveCount(0);
      await noScene();
    },
  );
  await run(
    "Expired session retains the direct-room return URL",
    { signedIn: false },
    async ({ page, reads }) => {
      const target = detailUrl(active) + "?panel=roster";
      await page.goto(target);
      await page.waitForURL((url) => url.pathname === "/login");
      assert.equal(new URL(page.url()).searchParams.get("callbackUrl"), target);
      assert.ok(reads.includes("/api/auth/refresh"));
      assert.equal(requestsRoom(reads, active), false);
    },
  );
  mkdirSync(output, { recursive: true });
  writeFileSync(
    join(output, "office-routes.json"),
    JSON.stringify(
      { origin: base, api: "controlled fixtures", cases: results },
      null,
      2,
    ),
  );
  if (results.some((result) => !result.passed)) process.exitCode = 1;
} finally {
  await browser.close();
}
