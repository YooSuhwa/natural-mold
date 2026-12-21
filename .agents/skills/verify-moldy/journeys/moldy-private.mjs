import { mainComposer } from "../scripts/moldy-composer.mjs";

export default async function privateChat({
  page,
  context,
  messages,
  example,
  step,
  expect,
  api,
  scriptedModelId,
}) {
  const controls = mainComposer({ page, messages, api, expect });
  const home = await api.get("/api/moldy/home");
  expect(home.models[0]?.id).toBe(await scriptedModelId());
  const t = messages.moldyHome.temporary;
  const marker = example.meetingPrompt.replace(/\.$/, "!");
  const posts = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (
      req.method() === "POST" &&
      (path.endsWith("/runs") || path.endsWith("/resume"))
    )
      posts.push(path);
  });
  await page.goto("/");
  const more = page
    .locator("[data-main-header]")
    .getByRole("button", { name: messages.moldyHome.nav.more, exact: true });
  await expect(more).toBeVisible({ timeout: 90000 });
  await controls.change("read_only");
  await more.focus();
  await more.press("Enter");
  const button = page.getByRole("menuitem", { name: t.title, exact: true });
  await expect(button).toBeVisible();
  await button.focus();
  await button.press("Enter");
  const dialog = page.getByRole("dialog", { name: t.title });
  const input = dialog.getByPlaceholder(t.message);
  await controls.checkPanel(dialog);
  await dialog.getByRole("button", { name: t.start, exact: true }).click();
  await input.fill(marker);
  await input.press("Enter");
  const log = dialog.getByRole("log");
  await expect(log.locator("p")).toHaveCount(2, { timeout: 45000 });
  await expect(log).toContainText(marker);
  await expect(log).toContainText(example.agenda);
  expect(posts).toHaveLength(1);
  expect(posts[0]).toMatch(/^\/api\/moldy\/private\/sessions\/[^/]+\/runs$/);
  const hasMarker = () =>
    page.evaluate(
      (value) =>
        [
          JSON.stringify(localStorage),
          JSON.stringify(sessionStorage),
          location.href,
        ].some((item) => item.includes(value)),
      marker,
    );
  expect(await hasMarker()).toBe(false);
  await step("private-response");
  const duplicated = context.waitForEvent("page");
  await page.evaluate(() => {
    window.open("/", "_blank");
  });
  const copy = await duplicated;
  const blank = copy.getByRole("dialog", { name: t.title });
  await expect(
    blank.getByRole("button", { name: t.start, exact: true }),
  ).toBeVisible();
  await expect(copy.locator("body")).not.toContainText(marker);
  await copy.close();
  await page.reload();
  await expect(log).toContainText(marker, { timeout: 20000 });
  await expect(log.locator("p")).toHaveCount(2);
  expect(await hasMarker()).toBe(false);
  expect(posts).toHaveLength(2);
  expect(posts[1]).toMatch(/\/resume$/);
  await page.setViewportSize({ width: 320, height: 850 });
  await expect(input).toBeVisible();
  expect(
    await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
  ).toBe(true);
  await step("private-restored");
  const closed = page.waitForResponse(
    (response) =>
      response.url().includes("/api/moldy/private/") &&
      response.request().method() === "DELETE",
  );
  await dialog.getByRole("button", { name: t.end, exact: true }).click();
  expect((await closed).status()).toBe(200);
  await expect(dialog).toHaveCount(0);
  await expect(more).toBeFocused();
  await page.reload();
  await expect(more).toBeVisible();
  await more.click();
  await expect(button).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("body")).not.toContainText(marker);
  await expect(page.getByRole("dialog", { name: t.title })).toHaveCount(0);
  expect((await api.get("/api/moldy/home")).main_conversation_id).toBe(
    home.main_conversation_id,
  );
  await controls.check("read_only");
  expect((await api.get("/api/moldy/home")).access.effective).toBe("read_only");
  await step("private-ended");
  await controls.change("standard");
  return { privatePosts: posts.length, mainUnchanged: true };
}
