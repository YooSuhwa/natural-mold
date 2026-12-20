export default async function ({
  page,
  api,
  step,
  expect,
  scriptedModelId,
  messages,
  example,
}) {
  const model_id = await scriptedModelId();
  const label = example.agent;
  const target = await api.post("/api/agents", {
    name: label,
    system_prompt: "Reply briefly.",
    model_id,
  });
  const t = messages.moldyHome;
  const home = await api.get("/api/moldy/home");
  expect(home.capabilities.composer_refs_v1).toBe(true);
  const commands = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/ag-ui/runs"))
      commands.push(r.postDataJSON());
  });
  const completed = page
    .locator('[data-moldy-message-role="assistant"]')
    .filter({ hasText: example.agenda });
  await page.goto("/");
  await page.setViewportSize({ width: 320, height: 760 });
  const initial = page.getByPlaceholder(t.hint);
  expect(home.main_conversation_id).toBeNull();
  {
    await expect(initial).toBeVisible({ timeout: 90000 });
    await page.getByRole("combobox", { name: t.model }).click();
    await page
      .getByRole("option", {
        name: home.models.find((i) => i.id === model_id).display_name,
        exact: true,
      })
      .click();
    await initial.fill("@" + label.slice(0, 2));
    const item = page.getByRole("button", {
      name: new RegExp(target.id.slice(0, 6)),
    });
    await expect(item).toBeVisible({ timeout: 15000 });
    await step("match");
    await item.click();
    await expect(initial).toHaveValue("@" + label + " ");
    await initial.press("End");
    await initial.press("ArrowLeft");
    await initial.press("Backspace");
    await expect(initial).toHaveValue(" ");
    await initial.press("Control+z");
    await expect(initial).toHaveValue("@" + label + " ");
    await initial.press("End");
    await page.keyboard.insertText(example.meetingPrompt);
    await step("first-selection");
    await initial.press("Enter");
    await expect(completed).toHaveCount(1, { timeout: 60000 });
    expect(commands[0].forwardedProps.moldy.composerRefs.bindings[0].id).toBe(
      target.id,
    );
    await step("first-answer");
    await page.reload();
  }
  const composer = page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last();
  await expect(composer).toBeVisible({ timeout: 60000 });
  await page.setViewportSize({ width: 1024, height: 800 });
  const before = await completed.count();
  await composer.fill(example.meetingPrompt + " ");
  await page.getByRole("button", { name: t.add.label, exact: true }).click();
  const targetItem = page.getByRole("option", {
    name: new RegExp(target.id.slice(0, 6)),
  });
  await expect(targetItem).toBeVisible();
  await targetItem.click();
  await expect(composer).toHaveValue(new RegExp("@" + label));
  await step("restored-picker");
  await composer.press("Enter");
  await expect(completed).toHaveCount(before + 1, { timeout: 60000 });
  expect(commands.at(-1).forwardedProps.moldy.composerRefs.bindings[0].id).toBe(
    target.id,
  );
  await step("second-answer");
  await composer.fill("@" + label.slice(0, 2));
  const choice = page.getByRole("option", {
    name: new RegExp(target.id.slice(0, 6)),
  });
  await expect(choice).toBeVisible({
    timeout: 10000,
  });
  await step("mention");
  await choice.click();
  await expect(composer).toHaveValue("@" + label + " ");
  await step("mention-picked");
  return { received: commands.length };
}
