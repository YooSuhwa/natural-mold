import { mainComposer } from "../scripts/moldy-composer.mjs";

export default async function ({
  page,
  api,
  step,
  expect,
  scriptedModelId,
  messages,
  example,
}) {
  const t = messages.moldyHome;
  const controls = mainComposer({ page, messages, api, expect });
  const modelId = await scriptedModelId();
  const before = await api.get("/api/moldy/home");
  const model = before.models.find((item) => item.id === modelId);
  const commands = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/ag-ui/runs"))
      commands.push(request.postDataJSON());
  });
  await page.goto("/");
  const input = page.getByPlaceholder(t.hint);
  await expect(input).toBeVisible({ timeout: 90000 });
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    await expect(input).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await controls.check("standard");
    await controls.keyboard("standard");
    await step("home-" + width);
  }
  const browse = page.getByRole("button", { name: t.search, exact: true });
  await browse.click();
  const search = page.getByRole("searchbox", { name: t.searchLabel });
  await search.fill("카페 메뉴 견적 없는 항목 918224");
  await expect(page.getByText(t.searchEmpty, { exact: true })).toBeVisible();
  await expect(
    page.getByRole("link", { name: t.usage, exact: true }).last(),
  ).toHaveAttribute("href", "/settings/usage");
  const directory = page.getByRole("dialog").filter({ has: search });
  await controls.checkPanel(directory);
  await page.setViewportSize({ width: 320, height: 850 });
  await controls.checkPanel(directory);
  await step("directory-empty-small");
  await page.setViewportSize({ width: 1440, height: 850 });
  await step("directory-empty");
  await search.press("Escape");
  await expect(browse).toBeFocused();
  expect(commands).toHaveLength(0);
  expect((await api.get("/api/moldy/home")).main_conversation_id).toBeNull();
  if (!model) throw Error("scripted model unavailable");
  await page.getByRole("combobox", { name: t.model }).click();
  await page
    .getByRole("option", { name: model.display_name, exact: true })
    .click();
  await input.fill(example.meetingPrompt);
  await controls.change("read_only");
  await expect(input).toHaveValue(example.meetingPrompt);
  expect((await api.get("/api/moldy/home")).main_conversation_id).toBeNull();
  await step("first-read-only");
  await controls.change("standard");
  await expect(input).toHaveValue(example.meetingPrompt);
  await step("before-send");
  await input.press("Enter");
  const assistant = page
    .locator('[data-moldy-message-role="assistant"]')
    .filter({ hasText: example.agenda });
  await expect(assistant).toHaveCount(1, { timeout: 60000 });
  await step("answer");
  const address = await api.get("/api/moldy/home");
  const id = address.main_conversation_id;
  expect(id).toBeTruthy();
  expect(address.access.effective).toBe("standard");
  expect(commands[0].forwardedProps.moldy.accessRevision).toBe(
    address.access.revision,
  );
  expect(commands).toHaveLength(1);
  expect(commands[0].threadId).toBe(address.execution_conversation_id);
  expect(commands[0].forwardedProps.moldy.main.main_conversation_id).toBe(id);
  await page.reload();
  await expect(assistant).toHaveCount(1, { timeout: 30000 });
  expect(commands).toHaveLength(1);
  await controls.check("standard");
  await controls.keyboard("standard");
  await step("restored");
  const composer = page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last();
  await composer.fill(example.meetingPrompt);
  await composer.press("Enter");
  await expect(assistant).toHaveCount(2, { timeout: 60000 });
  expect(commands).toHaveLength(2);
  expect(commands[1].forwardedProps.moldy.main).toEqual(
    commands[0].forwardedProps.moldy.main,
  );
  expect(commands[1].forwardedProps.moldy.accessRevision).toBe(
    address.access.revision,
  );
  await controls.check("standard");
  await step("followup");
  const kept = "draft: 347";
  await composer.fill(kept);
  await controls.cancelModel(composer, kept);
  expect(commands).toHaveLength(2);
  await browse.click();
  await page.getByRole("button", { name: t.history.open, exact: true }).click();
  const timeline = page.waitForResponse((response) =>
    response.url().endsWith("/api/moldy/history"),
  );
  await page
    .getByRole("button", { name: t.history.timeline, exact: true })
    .click();
  const latest = await timeline;
  expect(latest.status()).toBe(200);
  const recent = await latest.json();
  expect(recent.main_conversation_id).toBe(id);
  expect(recent.execution_conversation_id).toBe(
    address.execution_conversation_id,
  );
  expect(recent.main_generation).toBe(address.main_generation);
  expect(recent.context_revision).toBe(address.context_revision);
  expect(recent.items.filter((row) => row.role === "user")).toHaveLength(2);
  expect(recent.items.filter((row) => row.role === "assistant")).toHaveLength(
    2,
  );
  const order = recent.items.map((row) => row.seq);
  expect(order).toEqual([...new Set(order)].sort((a, b) => b - a));
  await expect(
    page.getByRole("button", { name: t.history.nearby }),
  ).toHaveCount(4);
  await step("timeline");
  const history = page.getByRole("textbox", { name: t.history.label });
  await history.fill(example.meetingPrompt.slice(0, 40));
  const matches = page.waitForResponse((response) =>
    response.url().endsWith("/api/moldy/history"),
  );
  await history.press("Enter");
  const hits = await matches;
  expect(hits.status()).toBe(200);
  const items = (await hits.json()).items;
  expect(items.filter((row) => row.role === "user")).toHaveLength(2);
  expect(new Set(items.map((row) => row.ref)).size).toBe(items.length);
  const context = page.waitForResponse((response) =>
    response.url().endsWith("/api/moldy/history"),
  );
  await page.getByRole("button", { name: t.history.nearby }).last().click();
  const opened = await context;
  expect(opened.status()).toBe(200);
  const nearby = (await opened.json()).items;
  expect(nearby.find((item) => item.ref === items.at(-1).ref)?.text).toBe(
    items.at(-1).text,
  );
  expect(nearby.some((item) => item.role === "assistant")).toBeTruthy();
  await expect(
    page.getByRole("button", { name: t.history.back }),
  ).toBeVisible();
  await step("read-nearby");
  await page.keyboard.press("Escape");
  await expect(browse).toBeFocused();
  await expect(composer).toHaveValue(kept);
  await composer.fill("");
  expect(commands).toHaveLength(2);
  const next = await api.get("/api/moldy/home");
  expect(next.capabilities.protected_text_actions).toContain("queue_edit");
  expect(next.document_skills.map((item) => item.format).sort()).toEqual([
    "docx",
    "pptx",
    "xlsx",
  ]);
  await expect
    .poll(
      async () => (await api.get("/api/moldy/home")).builder_instruction_ref,
    )
    .toBeTruthy();
  const more = page
    .locator("[data-main-header]")
    .getByRole("button", { name: t.nav.more, exact: true });
  const item = (name) => page.getByRole("menuitem", { name, exact: true });
  await more.click();
  await expect(item(t.nav.build)).toBeVisible();
  await item(t.nav.build).click();
  await expect(
    page.getByRole("button", { name: t.buildStart, exact: true }),
  ).toBeEnabled();
  await page.keyboard.press("Escape");
  expect((await api.get("/api/moldy/home")).builder).toBeNull();
  await step("draft-offer");
  const refreshed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/moldy/home" &&
      response.request().method() === "GET",
  );
  await expect(more).toBeFocused();
  await more.click();
  await item(t.documents.title).click();
  const panel = page.getByRole("dialog", { name: t.documents.title });
  expect((await refreshed).ok()).toBe(true);
  const status = await api.get("/api/moldy/home");
  expect(status.main_conversation_id).toBe(id);
  expect(status.document_skills).toHaveLength(3);
  for (const row of status.document_skills) {
    const heading = panel.getByText(row.format.toUpperCase(), { exact: true });
    await expect(heading).toBeVisible();
    await expect(heading.locator("..")).toContainText(t.documents[row.state], {
      timeout: 15000,
    });
  }
  await controls.checkPanel(panel);
  await step("documents");
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  expect(commands).toHaveLength(2);
  const files = page.getByRole("button", {
    name: messages.chat.files.openPanel,
    exact: true,
  });
  const rail = page.locator('[data-slot="chat-right-rail"]');
  for (const width of [320, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    if (width === 320) {
      await page
        .getByRole("button", { name: t.add.extra, exact: true })
        .click();
      await item(messages.chat.files.openPanel).click();
    } else {
      await files.click();
    }
    await expect(rail).toHaveAttribute("aria-hidden", "false");
    await expect(rail).toBeInViewport();
    if (width === 320) {
      await expect(rail.getByRole("dialog")).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
    }
    await rail
      .getByRole("button", {
        name: messages.chat.rightRail.closePanel,
        exact: true,
      })
      .first()
      .click();
    await expect(rail).toHaveAttribute("aria-hidden", "true");
    await step("files-" + width);
  }
  expect(commands).toHaveLength(2);
  await more.click();
  await item(t.work).click();
  await expect(page.getByText(t.emptyWork, { exact: true })).toBeVisible();
  await expect(
    page.getByText(t.workUnavailable, { exact: true }),
  ).toBeVisible();
  await step("work-empty");
  await page.keyboard.press("Escape");
  await expect(more).toBeFocused();
  expect(commands).toHaveLength(2);
  await more.click();
  await expect(item(t.agents)).toHaveAttribute("href", "/agents");
  await item(t.agents).click();
  await expect(page.locator('[data-agents-ready="true"]')).toBeVisible({
    timeout: 30000,
  });
  await step("agents");
  await page.goBack();
  await expect(assistant).toHaveCount(2, { timeout: 30000 });
  expect((await api.get("/api/moldy/home")).main_conversation_id).toBe(id);
  expect(
    (await api.get("/api/agents/summary")).some(
      (agent) => agent.id === address.agent_id,
    ),
  ).toBe(false);
  const stored = JSON.stringify(
    await api.get("/api/conversations/" + id + "/messages"),
  );
  expect(stored).toContain(example.meetingPrompt);
  expect(stored).toContain(example.agenda);
  return { main: id, commands: commands.length };
}
