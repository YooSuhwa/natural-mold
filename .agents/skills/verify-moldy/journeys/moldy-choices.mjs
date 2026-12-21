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
  const controls = mainComposer({ page, messages, api, expect });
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
    await controls.change("read_only");
    await expect(initial).toHaveValue(
      "@" + label + " " + example.meetingPrompt,
    );
    expect(commands).toHaveLength(0);
    await step("first-selection");
    await initial.press("Enter");
    await expect(completed).toHaveCount(1, { timeout: 60000 });
    expect(commands[0].forwardedProps.moldy.composerRefs.bindings[0].id).toBe(
      target.id,
    );
    const chosen = await api.get("/api/moldy/home");
    expect(chosen.access.effective).toBe("read_only");
    expect(commands[0].forwardedProps.moldy.accessRevision).toBe(
      chosen.access.revision,
    );
    await step("first-answer");
    await page.reload();
  }
  const composer = page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last();
  await expect(composer).toBeVisible({ timeout: 60000 });
  await page.setViewportSize({ width: 1024, height: 800 });
  await controls.check("read_only");
  await controls.change("standard");
  const current = await api.get("/api/moldy/home");
  const before = await completed.count();
  await composer.fill(example.meetingPrompt + " ");
  await page.getByRole("button", { name: t.add.label, exact: true }).click();
  const targetItem = page.getByRole("option", {
    name: new RegExp(target.id.slice(0, 6)),
  });
  await expect(targetItem).toBeVisible();
  const categories = page.getByRole("group", { name: t.picker.categories });
  const filters = categories.getByRole("button");
  await expect(filters.last()).toBeVisible();
  for (const [width, height] of [
    [320, 740],
    [390, 844],
    [320, 415],
    [320, 360],
  ]) {
    await page.setViewportSize({ width, height });
    await expect
      .poll(() =>
        categories.evaluate((group) => {
          const buttons = [...group.querySelectorAll("button")];
          return (
            document.documentElement.scrollWidth <= innerWidth &&
            (innerHeight < 560 || group.scrollWidth <= group.clientWidth) &&
            buttons.every((item) => {
              const rect = item.getBoundingClientRect();
              return rect.width >= 44 && rect.height >= 44;
            })
          );
        }),
      )
      .toBe(true);
  }
  await expect(targetItem).toBeInViewport({ ratio: 0.75 });
  await filters.last().click();
  await expect(filters.last()).toHaveAttribute("aria-pressed", "true");
  await expect(filters.last()).toBeInViewport({ ratio: 0.97 });
  await filters.first().click();
  await expect(filters.first()).toHaveAttribute("aria-pressed", "true");
  await expect(filters.first()).toBeInViewport({ ratio: 0.97 });
  await page.setViewportSize({ width: 1024, height: 800 });
  await expect(targetItem).toBeVisible();
  await targetItem.click();
  await expect(composer).toHaveValue(new RegExp("@" + label));
  await step("restored-picker");
  await composer.press("Enter");
  await expect(completed).toHaveCount(before + 1, { timeout: 60000 });
  expect(commands.at(-1).forwardedProps.moldy.composerRefs.bindings[0].id).toBe(
    target.id,
  );
  expect(commands.at(-1).forwardedProps.moldy.accessRevision).toBe(
    current.access.revision,
  );
  expect(commands).toHaveLength(2);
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
  expect(commands).toHaveLength(2);
  await step("mention-picked");
  await composer.fill("@" + label.slice(0, 2));
  await expect(choice).toBeVisible({ timeout: 10000 });
  await composer.press("Enter");
  await expect(composer).toHaveValue("@" + label + " ");
  await composer.fill(example.meetingPrompt + " ");
  await composer.press("End");
  await page.keyboard.insertText("/");
  const work = page.getByRole("option", { name: new RegExp(t.picker.work) });
  await expect(work).toBeVisible();
  await composer.press("ArrowDown");
  await expect(work).toHaveAttribute("aria-selected", "true");
  await composer.press("Enter");
  await expect(composer).toHaveValue(
    example.meetingPrompt + " /" + t.picker.work + " ",
  );
  expect(commands).toHaveLength(2);
  await step("keyboard-choice");
  return { received: commands.length };
}
