export default async function ({
  page,
  api,
  scriptedModelId,
  step,
  expect,
  messages,
  example,
  locale,
}) {
  expect(scriptedModelId).toBeDefined();
  const t = messages.dashboard.analytics;
  const model_id = await scriptedModelId();
  const agents = [];
  for (let n = 1; n <= 14; n++)
    agents.push(
      await api.post("/api/agents", {
        name: "moldy-eg-1a-" + String(n).padStart(2, "0"),
        model_id,
        system_prompt: "Summarize documents.",
      }),
    );
  const agent = agents[0];
  const base = "/api/analytics/v1";
  const url = base + "/agents/" + agent.id + "/performance";
  const ready = (key) => page.locator('[data-analytics-ready="' + key + '"]');

  await page.goto("/settings/dashboard");
  await expect(ready("overview")).toBeVisible({ timeout: 60000 });
  await step("overview");
  const conversation = await api.post(
    "/api/agents/" + agent.id + "/conversations",
    { title: example.meetingTitle },
  );
  await page.goto("/agents/" + agent.id + "/conversations/" + conversation.id);
  const composer = page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last();
  await expect(composer).toBeEnabled({ timeout: 60000 });
  await composer.fill(example.meetingPrompt);
  await composer.press("Enter");
  await expect(
    page
      .locator('[data-moldy-message-role="assistant"]')
      .filter({ hasText: example.agenda }),
  ).toHaveCount(1, { timeout: 60000 });
  await step("scripted-chat");
  await expect
    .poll(async () => (await api.get(url)).outcomes.completed, {
      timeout: 30000,
    })
    .toBe(1);
  const before = await api.get(url);
  expect(before.started).toBe(1);
  expect(before.latency_ms.sample_count).toBe(1);
  await page
    .getByRole("button", { name: messages.agent.context.trigger, exact: true })
    .click();
  await page
    .getByRole("menuitem", { name: t.performance, exact: true })
    .click();
  await expect(ready("performance")).toContainText(agent.name, {
    timeout: 60000,
  });
  await step("performance");
  await page.getByRole("button", { name: t.switch, exact: true }).click();
  await expect(ready("performance")).toContainText(t.selfOnly);
  await page.getByRole("button", { name: t.runs, exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText(t.completed);
  await step("self-detail");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: t.runs, exact: true }),
  ).toBeFocused();
  await page.reload();
  await expect(ready("performance")).toContainText(t.selfOnly);
  const chart = ready("performance");
  const completed = chart.getByRole("button", {
    name: t.completed,
    exact: true,
  });
  const failed = chart.getByRole("button", { name: t.failed, exact: true });
  await failed.click();
  await expect(completed).toBeDisabled();
  await expect(failed).toHaveAttribute("aria-pressed", "false");
  await failed.click();
  await expect(completed).toBeEnabled();
  const from = chart.getByLabel(t.from, { exact: true });
  await from.fill(before.daily[14].day);
  await chart.getByRole("combobox", { name: t.trend }).click();
  await page.getByRole("option", { name: t.p95, exact: true }).click();
  await expect(chart.locator("canvas")).toBeVisible();
  await chart.locator("summary").filter({ hasText: t.table }).click();
  await expect(chart.locator("tbody tr")).toHaveCount(16);
  await chart.getByRole("button", { name: t.restore }).click();
  await expect(chart.locator("tbody tr")).toHaveCount(30);
  await step("trend");
  const after = await api.get(url);
  expect(after.started).toEqual(before.started);
  expect(after.settled).toEqual(before.settled);
  for (const [index, target] of agents.entries()) {
    await page.goto("/agents/" + target.id + "/performance?period=7d");
    await expect(ready("performance")).toContainText(target.name);
    await page.reload();
    await expect(ready("performance")).toContainText(target.name);
    if (index > 0) await expect(ready("performance")).toContainText(t.empty);
    if (index === 1) await step("empty");
  }
  await page.goto(
    "/settings/dashboard?period=7d&tab=agents&sort=name&order=asc",
  );
  const link = page.getByRole("link", { name: agents[12].name, exact: true });
  await link.scrollIntoViewIfNeeded();
  const top = await link.evaluate(
    (element) => element.getBoundingClientRect().top,
  );
  await link.click();
  await expect(ready("performance")).toContainText(agents[12].name);
  expect(page.url()).toContain("period=7d");
  await page.goBack();
  await expect(link).toBeFocused();
  await expect
    .poll(async () =>
      Math.abs(
        (await link.evaluate(
          (element) => element.getBoundingClientRect().top,
        )) - top,
      ),
    )
    .toBeLessThanOrEqual(1);
  expect(page.url()).toContain("sort=name");
  for (const tab of ["people", "cost", "overview", "agents"]) {
    await page.getByRole("tab", { name: t[tab], exact: true }).click();
    await expect(ready(tab)).toBeVisible();
    await step("admin-" + tab);
  }
  return {
    locale,
    agents: agents.length,
    started: after.started,
    settled: after.settled.status,
  };
}
