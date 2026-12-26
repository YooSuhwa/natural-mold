import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { SkillTabPageClient } from '@/app/skills/[skillId]/_components/skill-tab-page-client'
import {
  base,
  evaluationSet,
  fail,
  intake,
  prepare,
} from '@/components/skill/__tests__/agent-evaluation-fixtures'
import { server } from '../setup'
import { render, screen, userEvent, waitFor } from '../test-utils'

vi.mock('@/components/skill/skill-intake-panel', () => ({ InstalledInspection: () => null }))
vi.mock('@/components/skill/skill-feedback-card', () => ({ SkillFeedbackCard: () => null }))
vi.mock('@/components/skill/skill-usage-summary-card', () => ({
  SkillUsageSummaryCard: () => null,
}))

const permissions = '*/api/resources/skill/permissions'
const allowed = (edit: boolean) =>
  HttpResponse.json({
    items: [{ id: 'skill', my_permissions: edit ? ['can_view', 'can_edit'] : ['can_view'] }],
  })

async function hideDuringEdit() {
  const user = userEvent.setup()
  let hidden = false
  const written: unknown[] = []
  server.use(
    http.get('*/api/skills/skill', () =>
      HttpResponse.json({
        id: 'skill',
        name: 'Report sample',
        slug: 'sales',
        user_id: 'user-1',
        is_owner: true,
        content_hash: 'hash',
      }),
    ),
    http.get(permissions, () => allowed(true)),
    http.get(base, () => HttpResponse.json(hidden ? [] : [evaluationSet])),
    http.put(base + '/set', () => {
      hidden = true
      return HttpResponse.json(
        { error: { code: 'stale_version', message: 'changed', details: { latest: null } } },
        { status: 412 },
      )
    }),
    http.post(base, async ({ request }) => {
      written.push(await request.json())
      return HttpResponse.json({ ...evaluationSet, id: 'created' }, { status: 201 })
    }),
  )
  render(<SkillTabPageClient skillId="skill" tab="evaluation" />)
  await user.click(await screen.findByRole('button', { name: intake.edit }))
  await user.type(screen.getByRole('textbox', { name: intake.name }), '-draft')
  await user.click(screen.getByRole('button', { name: intake.save }))
  const reload = await screen.findByRole('button', { name: intake.reloadSets })
  return { user, reload, written }
}

describe('skill evaluation page edit access', () => {
  beforeEach(prepare)

  it('requires edit access again even if the skill and active list are still visible', async () => {
    const { user, reload, written } = await hideDuringEdit()
    server.use(http.get(permissions, () => allowed(false)))
    await user.click(reload)
    await waitFor(() =>
      expect(screen.queryByDisplayValue('sales-2026-draft')).not.toBeInTheDocument(),
    )
    expect(
      screen.queryByRole('button', { name: intake.caseEditor.createFromDraft }),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: intake.add })).not.toBeInTheDocument()
    expect(written).toEqual([])
  })

  it('retains the draft on a permissions outage, only retries reads and refuses a write after revocation', async () => {
    const { user, reload, written } = await hideDuringEdit()
    server.use(http.get(permissions, () => fail(503)))
    await user.click(reload)
    expect(await screen.findByText(intake.caseEditor.accessFailed)).toBeVisible()
    expect(screen.getByDisplayValue('sales-2026-draft')).toBeVisible()
    expect(
      screen.queryByRole('button', { name: intake.caseEditor.createFromDraft }),
    ).not.toBeInTheDocument()
    server.use(http.get(permissions, () => allowed(true)))
    await user.click(screen.getByRole('button', { name: intake.caseEditor.retry }))
    const create = await screen.findByRole('button', { name: intake.caseEditor.createFromDraft })
    expect(written).toEqual([])
    server.use(http.get(permissions, () => allowed(false)))
    await user.click(create)
    await waitFor(() =>
      expect(screen.queryByDisplayValue('sales-2026-draft')).not.toBeInTheDocument(),
    )
    expect(written).toEqual([])
  })
})
