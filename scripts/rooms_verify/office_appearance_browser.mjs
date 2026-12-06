import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
import { verifyRevocation } from "./office_appearance_authority.mjs";
import { verifyOfflineDraft } from "./office_appearance_offline.mjs";

const { chromium, expect: baseExpect } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const expect = baseExpect.configure({ timeout: 20_000 });

const slots = {
  shape: "체형",
  top: "머리 위",
  head: "모자",
  face: "얼굴 소품",
  neck: "목 소품",
  hand: "손 소품",
};
const looks = [
  {
    tint: "#376f88",
    shape: "mini",
    top: "flower",
    head: "mailcap",
    face: "glasses",
    neck: "bowtie",
    hand: "book",
  },
  {
    tint: "#e48c68",
    shape: "chubby",
    top: "antenna",
    head: "beret",
    face: "monocle",
    neck: "scarf",
    hand: "pencil",
  },
];
const shapes = ["normal", "tall", "chubby", "mini"];
const expressions = [
  "neutral",
  "focus",
  "think",
  "happy",
  "surprised",
  "nervous",
  "sad",
  "error",
  "sleep",
  "loading",
  "wink",
];
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });

function appearanceUrl(room, agent) {
  return "/api/rooms/" + room + "/agents/" + agent + "/appearance";
}

async function loginContext(browser, fixture, role, options = {}) {
  const context = await browser.newContext({
    baseURL: fixture.app_url,
    locale: "ko-KR",
    viewport: { width: 1280, height: 850 },
    reducedMotion: "reduce",
    ...options,
  });
  try {
    const account = fixture.accounts[role];
    const response = await context.request.post("/api/auth/login", {
      data: { email: account.email, password: account.password },
    });
    assert.equal(response.status(), 200, "Fixture login failed for " + role);
    const { user, csrf_token } = await response.json();
    assert.equal(user.id, account.id);
    const org = await context.request.post("/api/me/active-org", {
      headers: { "X-CSRF-Token": csrf_token },
      data: { org_id: fixture.org_id },
    });
    assert.equal(org.status(), 200, "Could not select fixture organization");
    return context;
  } catch (error) {
    await context.close();
    throw error;
  }
}

async function record(context, room, agent) {
  const response = await context.request.get(appearanceUrl(room, agent));
  assert.equal(response.status(), 200);
  const body = await response.json();
  assert.equal(body.agent_id, agent);
  return body;
}

async function chooseEmployee(page, fixture, agent) {
  const name = fixture.agent_names[agent];
  await button(page, name).click();
  await button(page, "몰디 꾸미기").click();
  const dialog = page.getByRole("dialog", {
    name: name + " 꾸미기",
    exact: true,
  });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("몸 색", { exact: true })).toBeEnabled();
  return dialog;
}

async function openEditor(page, fixture, agent, room = fixture.room_id) {
  await page.goto("/office/studio?studioRoom=" + room, {
    waitUntil: "domcontentloaded",
  });
  return chooseEmployee(page, fixture, agent);
}

async function setLook(dialog, look) {
  await dialog.getByLabel("몸 색", { exact: true }).fill(look.tint);
  for (const [key, name] of Object.entries(slots)) {
    await dialog.getByLabel(name, { exact: true }).selectOption(look[key]);
  }
}

async function readLook(dialog) {
  const result = {
    tint: await dialog.getByLabel("몸 색", { exact: true }).inputValue(),
  };
  for (const [key, name] of Object.entries(slots)) {
    result[key] = await dialog.getByLabel(name, { exact: true }).inputValue();
  }
  return result;
}

async function save(dialog, room, agent, expectedStatus = 200) {
  const page = dialog.page();
  const path = appearanceUrl(room, agent);
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) =>
        new URL(r.url()).pathname === path && r.request().method() === "PUT",
    ),
    button(dialog, "저장").click(),
  ]);
  assert.equal(
    response.status(),
    expectedStatus,
    "Unexpected appearance save status",
  );
  if (expectedStatus === 200) await expect(dialog).toHaveCount(0);
  return response;
}

async function previews(dialog, agent) {
  const preview = dialog.locator('[data-preview-agent="' + agent + '"]');
  await expect(preview.locator("canvas")).toBeVisible();
  await setLook(dialog, looks[0]);
  const shape = dialog.getByLabel("체형", { exact: true });
  assert.deepEqual(
    await shape
      .locator("option")
      .evaluateAll((opts) => opts.map((o) => o.value)),
    shapes,
  );
  for (const value of shapes) {
    await shape.selectOption(value);
    await expect(preview).toHaveAttribute("data-shape", value);
  }
  const face = dialog.getByLabel("표정 미리보기", { exact: true });
  assert.deepEqual(
    await face
      .locator("option")
      .evaluateAll((opts) => opts.map((o) => o.value)),
    expressions,
  );
  for (const expr of expressions) {
    await face.selectOption(expr);
    await expect(preview).toHaveAttribute("data-expression", expr);
  }
}

async function editTwo(context, fixture, output) {
  const [a, b] = fixture.agent_ids;
  const room = fixture.room_id;
  const page = await context.newPage();
  try {
    await page.goto("/office/studio", { waitUntil: "domcontentloaded" });
    await button(page, "룸 선택").click();
    await page
      .getByRole("combobox", { name: "시연 룸", exact: true })
      .selectOption(room);
    await button(page, "시연 직원 연결").click();
    let editor = await chooseEmployee(page, fixture, a);
    assert.equal(new URL(page.url()).searchParams.get("studioRoom"), room);

    // A repeated run in the same disposable lane must still measure the real ID default.
    let initial = await record(context, room, a);
    if (initial.appearance !== null) {
      await button(editor, "기본 외형으로").click();
      await save(editor, room, a);
      editor = await chooseEmployee(page, fixture, a);
      initial = await record(context, room, a);
    }
    assert.equal(initial.appearance, null);
    const idDefault = await readLook(editor);
    await previews(editor, a);
    await button(editor, "무작위").click();
    assert.notEqual(
      (await readLook(editor)).tint,
      looks[0].tint,
      "Random palette must replace the custom tint",
    );
    await button(editor, "취소").click();
    assert.deepEqual(await record(context, room, a), initial);

    for (const [index, agent] of [a, b].entries()) {
      editor = await chooseEmployee(page, fixture, agent);
      let before = await record(context, room, agent);
      if (before.appearance !== null) {
        await button(editor, "기본 외형으로").click();
        await save(editor, room, agent);
        editor = await chooseEmployee(page, fixture, agent);
        before = await record(context, room, agent);
      }
      await setLook(editor, looks[index]);
      await editor
        .getByLabel("표정 미리보기", { exact: true })
        .selectOption("happy");
      await page.screenshot({
        path: join(output, "editor-" + (index + 1) + ".png"),
      });
      await save(editor, room, agent);
      const persisted = await record(context, room, agent);
      assert.equal(persisted.version, before.version + 1);
      assert.deepEqual(persisted.appearance, looks[index]);
      await page.reload({ waitUntil: "domcontentloaded" });
      editor = await chooseEmployee(page, fixture, agent);
      assert.deepEqual(await readLook(editor), looks[index]);
      await expect(
        editor.getByLabel("표정 미리보기", { exact: true }),
      ).toHaveValue("neutral");
      await button(editor, "취소").click();
    }

    editor = await chooseEmployee(page, fixture, a);
    const saved = await record(context, room, a);
    await button(editor, "기본 외형으로").click();
    assert.deepEqual(await readLook(editor), idDefault);
    await button(editor, "취소").click();
    assert.deepEqual(await record(context, room, a), saved);
    editor = await chooseEmployee(page, fixture, a);
    await button(editor, "기본 외형으로").click();
    await save(editor, room, a);
    const reset = await record(context, room, a);
    assert.equal(reset.appearance, null);
    assert.equal(reset.version, saved.version + 1);
    await page.reload({ waitUntil: "domcontentloaded" });
    editor = await chooseEmployee(page, fixture, a);
    assert.deepEqual(await readLook(editor), idDefault);
    await setLook(editor, looks[0]);
    await save(editor, room, a);
    assert.deepEqual((await record(context, room, b)).appearance, looks[1]);
  } finally {
    await page.close();
  }
}

async function concurrentEdits(context, fixture, output) {
  const [agent] = fixture.agent_ids;
  const room = fixture.room_id;
  const otherRoom = fixture.sibling_room_id;
  const first = await context.newPage();
  const second = await context.newPage();
  const baseline = await record(context, room, agent);
  try {
    for (const keepDraft of [false, true]) {
      const editor = await openEditor(first, fixture, agent);
      const stale = await openEditor(second, fixture, agent, otherRoom);
      const original = await record(context, room, agent);
      const winner = { ...looks[0], tint: keepDraft ? "#518f95" : "#71a7bc" };
      const draft = { ...looks[1], tint: keepDraft ? "#c57a93" : "#d5aa6a" };
      await setLook(editor, winner);
      await setLook(stale, draft);
      // Let the second tab submit its draft before its next background refresh.
      // Both writes and the conflict recovery read still hit the actual server.
      const selectedPath = appearanceUrl(otherRoom, agent);
      const matchesAgent = (url) => url.pathname === selectedPath;
      const barrier = Promise.withResolvers();
      const delayRefresh = async (route) => {
        if (route.request().method() === "GET") await barrier.promise;
        else barrier.resolve();
        await route.continue();
      };
      await second.route(matchesAgent, delayRefresh);
      try {
        await save(editor, room, agent);
        await save(stale, otherRoom, agent, 409);
      } finally {
        barrier.resolve();
        await second.unroute(matchesAgent, delayRefresh);
      }
      const accepted = await record(context, otherRoom, agent);
      assert.equal(accepted.version, original.version + 1);
      assert.deepEqual(accepted.appearance, winner);
      await expect(button(stale, "최신 외형 사용")).toBeVisible();
      await expect(button(stale, "내 초안으로 계속")).toBeVisible();
      if (!keepDraft)
        await second.screenshot({ path: join(output, "concurrent-edit.png") });
      await button(
        stale,
        keepDraft ? "내 초안으로 계속" : "최신 외형 사용",
      ).click();
      assert.deepEqual(await readLook(stale), keepDraft ? draft : winner);
      assert.deepEqual(await record(context, room, agent), accepted);
      if (keepDraft) {
        await save(stale, otherRoom, agent);
        const retried = await record(context, room, agent);
        assert.equal(retried.version, accepted.version + 1);
        assert.deepEqual(retried.appearance, draft);
      } else {
        await button(stale, "취소").click();
      }
    }
    return {
      initialVersion: baseline.version,
      finalVersion: (await record(context, room, agent)).version,
    };
  } finally {
    await first.close();
    await second.close();
  }
}

async function lostResponse(context, fixture) {
  const [agent] = fixture.agent_ids;
  const room = fixture.room_id;
  const page = await context.newPage();
  try {
    const editor = await openEditor(page, fixture, agent);
    const before = await record(context, room, agent);
    await setLook(editor, looks[0]);
    let writes = 0;
    let disconnected = false;
    let failedChecks = 0;
    const path = appearanceUrl(room, agent);
    await page.route(
      (url) => url.pathname === path,
      async (route) => {
        if (route.request().method() !== "PUT") {
          if (!disconnected) return route.continue();
          failedChecks++;
          return route.abort("internetdisconnected");
        }
        writes++;
        const committed = await route.fetch();
        assert.equal(
          committed.status(),
          200,
          "Server must commit before losing its reply",
        );
        await committed.dispose();
        disconnected = true;
        await route.abort("failed");
      },
    );
    await button(editor, "저장").click();
    const check = button(editor, "저장 상태 확인");
    await expect(check).toBeVisible();
    assert.ok(
      failedChecks > 0,
      "The editor must first try to verify the commit",
    );
    disconnected = false;
    await check.click();
    const saved = await record(context, room, agent);
    assert.equal(saved.version, before.version + 1);
    assert.deepEqual(saved.appearance, looks[0]);
    await expect(editor).toHaveCount(0);
    assert.equal(
      writes,
      1,
      "Checking a lost reply must not repeat the mutation",
    );
    return { writes, failedChecks, version: saved.version };
  } finally {
    await page.close();
  }
}

async function freshTouchDevice(browser, fixture, output) {
  const context = await loginContext(browser, fixture, "manager", {
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
  });
  try {
    const page = await context.newPage();
    await page.goto("/office/studio?studioRoom=" + fixture.sibling_room_id, {
      waitUntil: "domcontentloaded",
    });
    for (const [i, agent] of fixture.agent_ids.slice(0, 2).entries()) {
      await button(page, fixture.agent_names[agent]).tap();
      await button(page, "몰디 꾸미기").tap();
      const dialog = page.getByRole("dialog", {
        name: fixture.agent_names[agent] + " 꾸미기",
        exact: true,
      });
      assert.deepEqual(await readLook(dialog), looks[i]);
      const size = await dialog.boundingBox();
      assert(
        size && size.x >= -1 && size.x + size.width <= 391,
        "Narrow editor overflows horizontally",
      );
      if (!i)
        await page.screenshot({ path: join(output, "editor-touch-390.png") });
      await button(dialog, "취소").tap();
      await expect(dialog).toHaveCount(0);
    }
  } finally {
    await context.close();
  }
}

async function run(fixture) {
  assert.equal(
    new URL(fixture.app_url).hostname,
    "127.0.0.1",
    "Use a disposable loopback Rooms fixture",
  );
  const output = fixture.output;
  mkdirSync(output, { recursive: true });
  // Playwright's default headless shell renders both 3D views in software on macOS.
  const browser = await chromium.launch(
    process.platform === "darwin"
      ? { channel: "chromium", args: ["--use-gl=angle", "--use-angle=metal"] }
      : {},
  );
  try {
    const context = await loginContext(browser, fixture, "manager");
    try {
      fixture.agent_names ??= {};
      for (const agent of fixture.agent_ids) {
        if (fixture.agent_names[agent]) continue;
        const response = await context.request.get("/api/agents/" + agent);
        assert.equal(response.status(), 200);
        fixture.agent_names[agent] = (await response.json()).name;
      }
      await editTwo(context, fixture, output);
      console.log(
        "Two employees, seven slots, previews, cancel, reset and reload passed.",
      );
      const conflicts = await concurrentEdits(context, fixture, output);
      console.log("Both two-tab conflict choices passed.");
      const lostReply = await lostResponse(context, fixture);
      await freshTouchDevice(browser, fixture, output);
      const offlineDraft = await verifyOfflineDraft({
        context,
        fixture,
        openEditor,
        expect,
        button,
      });
      console.log("Lost-reply recovery and separate touch device passed.");
      const rights = await verifyRevocation({
        browser,
        fixture,
        loginContext,
        openEditor,
        output,
      });
      const final = [];
      for (const [i, agent] of fixture.agent_ids.slice(0, 2).entries()) {
        const saved = await record(context, fixture.room_id, agent);
        assert.deepEqual(saved.appearance, looks[i]);
        final.push({
          agent_id: agent,
          version: saved.version,
          appearance: saved.appearance,
        });
      }
      const evidence = {
        staff: final,
        shapes,
        expressions,
        conflicts,
        lostReply,
        offlineDraft,
        rights,
        cancel: true,
        reset: true,
        reload: true,
        crossRoomTouch: true,
      };
      writeFileSync(
        join(output, "office-appearance.json"),
        JSON.stringify(evidence, null, 2) + "\n",
      );
    } finally {
      await context.close();
    }
  } finally {
    await browser.close();
  }
}

if (process.argv.length !== 3)
  throw Error(
    "Usage: node office_appearance_browser.mjs <private fixture JSON>",
  );
await run(JSON.parse(readFileSync(process.argv[2], "utf8")));
