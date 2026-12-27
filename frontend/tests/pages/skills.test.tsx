import { cleanup } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import en from '../../messages/en.json'
import ko from '../../messages/ko.json'
import { OriginBadge } from '@/components/marketplace/badges/origin-badge'
import { render, screen, userEvent, waitFor, within } from '../test-utils'
import { SkillsPageClient } from '@/app/skills/_components/skills-page-client'
import type { Skill } from '@/lib/types/skill'
import { makeOrganization } from '../unit/hooks/organization-fixtures'

const mockUseSkills = vi.fn()
const mockCreateDialog = vi.fn()
const mockDeleteSkill = vi.fn()

afterEach(cleanup)
afterAll(() => {
  vi.resetModules()
})

vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ isSuccess: true, data: { id: 'user-1' } }),
}))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ isSuccess: true, activeOrganization: makeOrganization() }),
}))

vi.mock('@/lib/hooks/use-skills', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/hooks/use-skills')>()
  return {
    ...actual,
    useSkills: (...args: unknown[]) => mockUseSkills(...args),
    useDeleteSkill: () => ({ mutateAsync: mockDeleteSkill, isPending: false }),
  }
})

vi.mock('@/components/skill/skill-create-dialog', () => ({
  SkillCreateDialog: (props: { readonly open: boolean; readonly initialTab?: string }) => {
    mockCreateDialog(props)
    return props.open ? <div data-testid="skill-create-dialog">{props.initialTab}</div> : null
  },
}))

vi.mock('@/lib/hooks/use-agents', () => ({
  useAgents: () => ({
    data: [
      {
        id: 'agent-1',
        name: '회의 비서',
        skills: [{ id: 'skill-1', name: 'Korea Weather' }],
      },
    ],
  }),
}))

vi.mock('@/lib/api/resource-permissions', () => ({
  RESOURCE_PERMISSION_BATCH: 100,
  resourcePermissionsApi: {
    list: vi.fn(async (_type: string, ids: string[]) => ({
      items: ids.map((id) => ({
        id,
        my_permissions: ['can_use', 'can_view', 'can_edit', 'can_share', 'can_delete'],
      })),
    })),
  },
}))
vi.mock('@/components/marketplace/publish-wizard', () => ({
  PublishWizard: () => null,
}))

const mockToastSuccess = vi.fn()
const mockToastError = vi.fn()
vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
  },
}))

const skill: Skill = {
  id: 'skill-1',
  name: 'Korea Weather',
  slug: 'korea-weather',
  description: '한국 날씨를 조회합니다.',
  kind: 'package',
  version: '0.1.0',
  storage_path: null,
  content_hash: null,
  size_bytes: 1200,
  used_by_count: 2,
  package_metadata: null,
  health: {
    state: 'ready',
    label: '검증됨',
    reason: 'Latest evaluation passed for the current skill.',
    severity: 'success',
  },
  latest_evaluation_summary: {
    status: 'completed',
    latest_run_id: 'run-1',
    evaluation_set_id: 'set-1',
    pass_rate: 0.92,
    skill_content_hash: 'hash-1',
    created_at: '2026-06-01T00:00:00Z',
    completed_at: '2026-06-01T00:01:00Z',
  },
  last_modified_at: '2026-05-01T00:00:00Z',
  created_at: '2026-05-01T00:00:00Z',
  updated_at: '2026-05-02T00:00:00Z',
  origin_summary: null,
  publication_summary: null,
  installation: null,
}

function buildSkill(overrides: Partial<Skill>): Skill {
  return {
    ...skill,
    ...overrides,
  }
}

function publishedSummary(id: string): NonNullable<Skill['publication_summary']> {
  return {
    state: 'published_private',
    item_id: id,
    visibility: 'private',
    status: 'published',
    is_listed: false,
    latest_version_id: `${id}-version`,
    version_number: 1,
    shared_user_count: 0,
  }
}

describe('SkillsPage', () => {
  beforeEach(() => {
    mockCreateDialog.mockClear()
    mockUseSkills.mockReturnValue({ data: [skill], isLoading: false })
  })

  it('스튜디오 목록을 표(DataTable)로 렌더한다 — Phase 2', () => {
    render(<SkillsPageClient />)

    expect(screen.getByRole('button', { name: '전체 1개' })).toBeInTheDocument()
    expect(screen.getByPlaceholderText('스킬 검색')).toBeInTheDocument()
    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /스킬/ })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /에이전트/ })).toBeInTheDocument()
    expect(screen.getByText('Korea Weather')).toBeInTheDocument()
    expect(screen.getByText(/korea-weather · v0\.1\.0/)).toBeInTheDocument()
    expect(screen.getByText('2개 에이전트')).toBeInTheDocument()
  })

  it.each(['ko', 'en'] as const)(
    'localizes skill origins in %s and preserves a named sharing source',
    async (locale) => {
      const messages = locale === 'ko' ? ko : en
      const origins = messages.marketplace.badges.origin
      const kinds = [
        ['created_by_me', '직접 만든 리소스'],
        ['imported_by_me', '내가 가져온 리소스'],
        ['built_in_k_skill', '기본 제공 (k-skill)'],
        ['shared_with_me', '공유받은 리소스'],
        ['community', '커뮤니티'],
        ['system_seed', '기본 제공'],
      ] as const
      mockUseSkills.mockReturnValue({
        data: [
          ...kinds.map(([kind, label], i) =>
            buildSkill({
              id: 'skill-' + i,
              name: 'Sample-' + i,
              slug: 'sample-' + i,
              origin_summary: { kind, label },
            }),
          ),
          buildSkill({
            id: 'skill-shared',
            name: 'Shared sample',
            origin_summary: {
              kind: 'shared_with_me',
              label: '공유받은 리소스',
              source_name: 'Taylor',
            },
          }),
        ],
        isLoading: false,
      })
      render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <SkillsPageClient />
        </NextIntlClientProvider>,
      )
      const table = await screen.findByRole('table')
      kinds.forEach(([kind], i) => {
        const row = within(table).getByRole('row', { name: new RegExp('Sample-' + i) })
        expect(row).toHaveTextContent(origins[kind])
      })
      expect(table).toHaveTextContent(locale === 'ko' ? 'Taylor님이 공유' : 'Shared by Taylor')
      expect(table).not.toHaveTextContent('직접 만든 리소스')
    },
  )

  it.each(['ko', 'en'] as const)(
    'keeps cancelled evaluations out of the failure filter and preserves other badges in %s',
    async (locale) => {
      const user = userEvent.setup()
      const messages = locale === 'ko' ? ko : en
      const t = messages.skill
      const failure = {
        state: 'evaluation_failed',
        label: 'server label',
        severity: 'warning',
        reason: 'latest result',
      } as const
      const disabled = { state: 'disabled', is_listed: false, shared_user_count: 0 } as const
      const cancelled = (id: string, overrides: Partial<Skill>) =>
        buildSkill({
          id,
          name: id,
          health: failure,
          latest_evaluation_summary: { status: 'cancelled' },
          ...overrides,
        })
      mockUseSkills.mockReturnValue({
        data: [
          cancelled('SampleDraft', {}),
          cancelled('SamplePublished', { publication_summary: publishedSummary('item-1') }),
          cancelled('SampleDisabled', { publication_summary: disabled }),
          cancelled('SampleCredential', {
            health: { ...failure, state: 'needs_credentials' },
            publication_summary: publishedSummary('item-2'),
          }),
          buildSkill({
            id: 'SampleFailure',
            name: 'SampleFailure',
            publication_summary: publishedSummary('item-3'),
            health: failure,
            latest_evaluation_summary: { status: 'failed' },
          }),
          buildSkill({
            id: 'SampleReady',
            name: 'SampleReady',
            publication_summary: disabled,
          }),
        ],
        isLoading: false,
      })
      render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <SkillsPageClient />
        </NextIntlClientProvider>,
      )
      const table = await screen.findByRole('table')
      const row = (id: string) => within(table).getByRole('row', { name: new RegExp(id) })
      for (const id of ['SampleDraft', 'SamplePublished', 'SampleDisabled', 'SampleCredential']) {
        expect(row(id)).toHaveTextContent(t.evaluationSummary.status.cancelled)
        expect(row(id)).not.toHaveTextContent(t.stateFilter.evaluation_failed)
      }
      expect(row('SampleDraft')).toHaveTextContent(t.stateFilter.local_draft)
      expect(row('SamplePublished')).toHaveTextContent(t.stateFilter.published)
      expect(row('SampleCredential')).toHaveTextContent(t.stateFilter.needs_credentials)
      expect(row('SampleCredential')).not.toHaveTextContent(t.stateFilter.published)
      expect(row('SampleReady')).toHaveTextContent(t.health.ready)
      expect(row('SampleFailure')).toHaveTextContent(t.evaluationSummary.status.failed)
      expect(row('SampleFailure')).not.toHaveTextContent(t.stateFilter.published)
      const failed = t.stateFilter.evaluation_failed + ' ' + t.count.replace('{count}', '1')
      await user.click(screen.getByRole('button', { name: failed }))
      const filtered = await screen.findByRole('table')
      expect(within(filtered).getByRole('row', { name: /SampleFailure/ })).toBeVisible()
      expect(filtered).not.toHaveTextContent(t.evaluationSummary.status.cancelled)
    },
  )

  it('preserves a supplied marketplace badge caption outside the skills list', () => {
    render(<OriginBadge summary={{ kind: 'created_by_me', label: 'Existing caption' }} />)
    expect(screen.getByText('Existing caption')).toBeInTheDocument()
  })

  it('표 행에 상태·평가 요약 배지를 보여준다', () => {
    render(<SkillsPageClient />)

    expect(screen.getByRole('row', { name: /Korea Weather/ })).toHaveTextContent(
      /공개됨|로컬\/초안/,
    )
    expect(screen.getByText('평가 92%')).toBeInTheDocument()
  })

  it("'선택 해제'가 controlled 선택(rowSelection+selected)을 함께 리셋한다", async () => {
    const user = userEvent.setup()
    render(<SkillsPageClient />)

    await user.click(screen.getByRole('checkbox', { name: 'Korea Weather 선택' }))
    expect(screen.getByTestId('skill-bulk-bar')).toHaveTextContent('1개 선택됨')

    await user.click(screen.getByRole('button', { name: '선택 해제' }))

    expect(screen.queryByTestId('skill-bulk-bar')).not.toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Korea Weather 선택' })).not.toBeChecked()
  })

  it('행 선택 시 벌크 바가 뜨고 일괄 삭제 확인에 이름을 열거한다', async () => {
    const user = userEvent.setup()
    mockDeleteSkill.mockResolvedValue(undefined)
    render(<SkillsPageClient />)

    expect(screen.queryByTestId('skill-bulk-bar')).not.toBeInTheDocument()
    await user.click(screen.getByRole('checkbox', { name: '모든 행 선택' }))

    expect(screen.getByTestId('skill-bulk-bar')).toHaveTextContent('1개 선택됨')

    await waitFor(() =>
      expect(
        within(screen.getByTestId('skill-bulk-bar')).getByRole('button', { name: '삭제' }),
      ).toBeEnabled(),
    )
    await user.click(
      within(screen.getByTestId('skill-bulk-bar')).getByRole('button', { name: '삭제' }),
    )

    const dialog = screen.getByRole('alertdialog')
    expect(dialog).toHaveTextContent('Korea Weather')
    expect(dialog).toHaveTextContent('연결된 에이전트 2개')
    expect(dialog).toHaveTextContent('영향받는 에이전트: 회의 비서')

    await user.click(within(dialog).getByRole('button', { name: '삭제' }))

    expect(mockDeleteSkill).toHaveBeenCalledWith('skill-1')
  })

  it('벌크 삭제의 404는 멱등 성공 — 실패 토스트를 오발하지 않는다 (R5 규칙 ④)', async () => {
    const { ApiError } = await import('@/lib/api/errors')
    const user = userEvent.setup()
    mockToastSuccess.mockClear()
    mockToastError.mockClear()
    mockDeleteSkill.mockRejectedValue(new ApiError(404, 'SKILL_NOT_FOUND', 'not found'))
    render(<SkillsPageClient />)

    await user.click(screen.getByRole('checkbox', { name: '모든 행 선택' }))
    await waitFor(() =>
      expect(
        within(screen.getByTestId('skill-bulk-bar')).getByRole('button', { name: '삭제' }),
      ).toBeEnabled(),
    )
    await user.click(
      within(screen.getByTestId('skill-bulk-bar')).getByRole('button', { name: '삭제' }),
    )
    await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '삭제' }))

    expect(mockToastError).not.toHaveBeenCalled()
    expect(mockToastSuccess).toHaveBeenCalled()
  })

  it('shows one creation path on first use and never reports failure as empty', async () => {
    mockUseSkills.mockReturnValue({ data: [], isLoading: false })
    const view = render(<SkillsPageClient />)
    expect(await screen.findByRole('button', { name: '대화로 첫 스킬 만들기' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '대화로 만들기' })).toBeNull()
    mockUseSkills.mockReturnValue({ isError: true, error: new Error(), refetch: vi.fn() })
    view.rerender(<SkillsPageClient />)
    expect(screen.queryByText('아직 스킬이 없어요')).toBeNull()
  })
  it('keeps zero-result filters and restores the full set on reset', async () => {
    const user = userEvent.setup()
    render(<SkillsPageClient />)
    await user.click(screen.getByRole('button', { name: '텍스트 0개' }))
    expect(screen.getByText('조건에 맞는 스킬이 없어요')).toBeVisible()
    expect(screen.getByRole('button', { name: '패키지 1개' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: '조건 초기화' }))
    expect(screen.getByText('Korea Weather')).toBeVisible()
  })
  it('filters skills from the shared tab row', async () => {
    const user = userEvent.setup()
    render(<SkillsPageClient />)

    await user.click(screen.getByRole('button', { name: /패키지 1개/ }))

    expect(mockUseSkills).toHaveBeenLastCalledWith()
    expect(screen.getByRole('button', { name: '패키지 1개' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })

  it('filters skills from compact state chips', async () => {
    const user = userEvent.setup()
    mockUseSkills.mockReturnValue({
      data: [
        buildSkill({
          id: 'skill-needs-credentials',
          name: 'Credential Setup',
          health: {
            state: 'needs_credentials',
            label: '자격증명 필요',
            reason: '필수 자격증명이 없습니다.',
            severity: 'warning',
          },
          publication_summary: publishedSummary('item-credentials'),
        }),
        buildSkill({
          id: 'skill-needs-rerun',
          name: 'Rerun Needed',
          health: {
            state: 'needs_rerun',
            label: '재평가 필요',
            reason: '콘텐츠가 바뀌었습니다.',
            severity: 'warning',
          },
          publication_summary: publishedSummary('item-rerun'),
        }),
        buildSkill({
          id: 'skill-failed',
          name: 'Failed Eval',
          health: {
            state: 'evaluation_failed',
            label: '평가 실패',
            reason: '마지막 평가가 실패했습니다.',
            severity: 'error',
          },
          publication_summary: publishedSummary('item-failed'),
        }),
        buildSkill({
          id: 'skill-local',
          name: 'Local Draft',
          publication_summary: {
            state: 'not_published',
            is_listed: false,
            shared_user_count: 0,
          },
        }),
      ],
      isLoading: false,
    })

    render(<SkillsPageClient />)

    expect(screen.getByRole('button', { name: '자격증명 필요 1개' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '재평가 필요 1개' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '평가 실패 1개' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '공개됨 3개' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '로컬/초안 1개' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '자격증명 필요 1개' }))

    expect(screen.getByText('Credential Setup')).toBeInTheDocument()
    expect(screen.queryByText('Rerun Needed')).not.toBeInTheDocument()
    expect(screen.queryByText('Failed Eval')).not.toBeInTheDocument()
    expect(screen.queryByText('Local Draft')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '로컬/초안 1개' }))

    expect(screen.getByText('Local Draft')).toBeInTheDocument()
    expect(screen.queryByText('Credential Setup')).not.toBeInTheDocument()
  })

  it('opens the create dialog on the conversational tab from the primary CTA', async () => {
    const user = userEvent.setup()
    render(<SkillsPageClient />)

    await user.click(screen.getByRole('button', { name: '대화로 만들기' }))

    expect(screen.getByTestId('skill-create-dialog')).toHaveTextContent('chat')
    expect(mockCreateDialog).toHaveBeenLastCalledWith(
      expect.objectContaining({ open: true, initialTab: 'chat' }),
    )
  })
})
