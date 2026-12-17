const { writeFile } = require('node:fs/promises')
const path = require('node:path')

const filename = 'weekly-report.docx'

module.exports = async function ({
  page,
  context,
  api,
  step,
  expect,
  scriptedModelId,
  locale,
  messages,
  example,
  apiUrl,
  outDir,
}) {
  const inbox = messages.approvals
  const approval = messages.chat.approval
  const command = `node scripts/create_docx.cjs --input examples/${example.reportInput} --output weekly-report.docx`
  await page.setViewportSize({ width: 1600, height: 1024 })
  const main = page.getByRole('main')
  const items = await api.get(
    '/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200',
  )
  const documentSkill = items.find((item) => item.slug === 'docx-document')
  if (!documentSkill) throw new Error('Missing the document skill fixture.')
  const installation = await api.post(`/api/marketplace/items/${documentSkill.id}/install`, {
    install_mode: 'overwrite_existing',
  })
  expect(installation.installed_skill_id).toBeTruthy()
  const agent = await api.post('/api/agents', {
    name: example.reportAgent,
    system_prompt: 'Prepare documents for review.',
    model_id: await scriptedModelId(),
    skill_ids: [installation.installed_skill_id],
  })

  async function requestReport(title) {
    const conversation = await api.post(`/api/agents/${agent.id}/conversations`, { title })
    const chatPath = `/agents/${agent.id}/conversations/${conversation.id}`
    await page.goto(chatPath)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeEnabled({ timeout: 30_000 })
    await composer.fill(example.reportPrompt)
    await composer.press('Enter')
    await expect(
      main.getByText(messages.chat.approval.approvalRequired, { exact: true }),
    ).toBeVisible({ timeout: 45_000 })
    expect(await artifacts(conversation.id)).toEqual([])
    return { id: conversation.id, chatPath }
  }

  const artifacts = (id) => api.get(`/api/conversations/${id}/artifacts`)
  const cardFor = (chatPath) =>
    main.getByRole('listitem').filter({
      has: page.locator(`a[href="${chatPath}"]`),
    })
  async function openInbox(record, status) {
    await page.goto(status === 'pending' ? '/approvals' : '/approvals?tab=done')
    const card = cardFor(record.chatPath)
    await expect(card).toContainText(messages.tool.catalog.builtins.document.name, {
      timeout: 30_000,
    })
    await expect(card).not.toContainText(command)
    await expect(card).not.toContainText(example.reportInput)
    await expect(card).not.toContainText('e2e-docx.json')
    return card
  }

  const approved = await requestReport(example.reportTitle)
  await step('chat-approval-pending')
  const pending = await openInbox(approved, 'pending')
  const approve = pending.getByRole('button', { name: inbox.decision.approve, exact: true })
  const submit = pending.getByRole('button', { name: inbox.submit, exact: true })
  await expect(approve).toHaveAttribute('aria-pressed', 'false')
  await expect(submit).toBeDisabled()
  await step('approval-inbox-pending')
  await approve.click()
  await expect(approve).toHaveAttribute('aria-pressed', 'true')
  await expect(submit).toBeEnabled()
  expect(await artifacts(approved.id)).toEqual([])
  const [decision] = await Promise.all([
    page.waitForResponse(
      (response) =>
        /\/api\/approvals\/[^/]+\/decision$/.test(new URL(response.url()).pathname) &&
        response.request().method() === 'POST',
    ),
    submit.click(),
  ])
  expect(decision.ok()).toBe(true)
  expect((await decision.json()).status).toBe('approved')
  await expect
    .poll(async () => (await artifacts(approved.id)).map((artifact) => artifact.display_name), {
      timeout: 90_000,
    })
    .toEqual([filename])
  const [document] = await artifacts(approved.id)
  expect(document.mime_type).toBe(
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  )
  const response = await context.request.get(new URL(document.download_url, apiUrl).href)
  expect(response.ok()).toBe(true)
  const bytes = await response.body()
  expect(bytes.subarray(0, 4).toString('hex')).toBe('504b0304')
  await writeFile(path.join(outDir, filename), bytes)
  await page.goto(approved.chatPath)
  await expect(main.getByText(example.reportReady, { exact: true })).toBeVisible()
  await expect(main.getByRole('link', { name: filename, exact: true })).toBeVisible()
  const preview = page
    .getByRole('complementary')
    .getByRole('heading', { name: filename, exact: true })
  const open = main.getByRole('button', {
    name: locale === 'en' ? `Open ${filename} file` : `${filename} 파일 열기`,
    exact: true,
  })
  await expect(preview.or(open).first()).toBeVisible({ timeout: 30_000 })
  if (!(await preview.isVisible())) await open.click()
  await expect(
    page.getByRole('complementary').getByText(example.reportTitle, { exact: true }).first(),
  ).toBeVisible({ timeout: 30_000 })
  const panel = page.getByRole('complementary').filter({
    has: page.getByRole('heading', { name: filename, exact: true }),
  })
  const resize = panel.getByRole('separator')
  await resize.press('End')
  await expect.poll(async () => (await panel.boundingBox())?.width ?? 0).toBeGreaterThan(680)
  await main.getByText(example.reportReady, { exact: true }).click()
  await step('weekly-report-generated')

  const rejected = await requestReport(example.reviewTitle)
  await main.getByRole('button', { name: approval.reject, exact: true }).click()
  await expect(main.getByPlaceholder(approval.rejectReasonPlaceholder)).toBeVisible()
  await step('chat-approval-reject')
  await main.getByRole('button', { name: approval.rejectConfirm, exact: true }).click()
  await expect(main.getByText(approval.rejected, { exact: true }).last()).toBeVisible({
    timeout: 30_000,
  })
  await expect
    .poll(
      async () =>
        (await api.get(`/api/conversations/${rejected.id}/runs/active`))?.status ?? 'idle',
      {
        timeout: 30_000,
      },
    )
    .toBe('idle')
  expect(await artifacts(rejected.id)).toEqual([])
  await step('chat-approval-rejected')
  const handled = await openInbox(rejected, 'done')
  await expect(handled.getByText(inbox.status.rejected, { exact: true })).toBeVisible()
  await expect(
    cardFor(approved.chatPath).getByText(inbox.status.approved, { exact: true }),
  ).toBeVisible()
  await step('approval-inbox-handled')
  return { locale, approved: filename, docxBytes: bytes.length, rejectedArtifacts: [] }
}
