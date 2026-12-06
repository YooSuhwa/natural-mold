import assert from "node:assert/strict";

export async function verifyOfflineDraft({
  context,
  fixture,
  openEditor,
  expect,
  button,
}) {
  const agent = fixture.agent_ids[2];
  const room = fixture.room_id;
  const path = "/api/rooms/" + room + "/agents/" + agent + "/appearance";
  const page = await context.newPage();
  const failures = new Set();
  let writes = 0;
  page.on("request", (request) => {
    if (request.method() === "PUT" && new URL(request.url()).pathname === path)
      writes++;
  });
  page.on("requestfailed", (request) => {
    if (request.failure()?.errorText.includes("INTERNET_DISCONNECTED")) {
      failures.add(new URL(request.url()).pathname);
    }
  });
  try {
    const editor = await openEditor(page, fixture, agent);
    const before = await context.request.get(path);
    assert.equal(before.status(), 200);
    const initial = await before.json();
    const shape = editor.getByLabel("체형", { exact: true });
    const draft = (await shape.inputValue()) === "mini" ? "tall" : "mini";
    await shape.selectOption(draft);
    await expect(button(editor, "저장")).toBeEnabled();
    await context.setOffline(true);
    // Remain disconnected beyond the studio's 15-second identity and roster refresh.
    const started = Date.now();
    await expect(button(editor, "저장")).toBeDisabled({ timeout: 25_000 });
    await page.waitForTimeout(Math.max(0, 17_500 - (Date.now() - started)));
    const offlineMs = Date.now() - started;
    await expect(editor).toBeVisible();
    await expect(shape).toHaveValue(draft);
    await expect(button(editor, "기본 외형으로")).toBeDisabled();
    assert.ok(
      failures.has("/api/auth/me") && failures.has(path),
      "Both background checks must see the outage",
    );
    await context.setOffline(false);
    await expect(button(editor, "저장")).toBeEnabled();
    await expect(shape).toHaveValue(draft);
    await button(editor, "취소").click();
    await expect(editor).toHaveCount(0);
    const after = await context.request.get(path);
    assert.equal(after.status(), 200);
    assert.deepEqual(await after.json(), initial);
    assert.equal(writes, 0);
    return { offlineMs, verifiedOnReconnect: true, writes };
  } finally {
    await context.setOffline(false);
    await page.close();
  }
}
