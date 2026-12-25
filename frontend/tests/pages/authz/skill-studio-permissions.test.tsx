import type { ReactNode } from 'react'

import { toast } from 'sonner'

import { render, screen, userEvent, waitFor } from '../../test-utils'
import { SkillTabPageClient } from '@/app/skills/[skillId]/_components/skill-tab-page-client'
import { ApiError } from '@/lib/api/errors'
import type { SkillDetailTabRender } from '@/components/skill/skill-detail-tab-shell'

const state = vi.hoisted(() => ({
  setDefault: vi.fn(),
  query: {} as Record<string, unknown>,
  permissions: null as string[] | null,
}))

vi.mock('@/lib/hooks/use-skills', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-skills')>()),
  useSkill: () => state.query,
  useDeleteSkill: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSetSkillApprovalDefault: () => ({ mutateAsync: state.setDefault, isPending: false }),
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
function editor({ children }: { children: SkillDetailTabRender }): ReactNode {
  return children({
    body: <textarea aria-label="본문" />,
    footer: <button type="button">저장</button>,
  })
}
vi.mock('@/components/skill/skill-detail-text-editor', () => ({ TextSkillEditor: editor }))
vi.mock('@/components/skill/skill-detail-package-editor', () => ({ PackageSkillEditor: editor }))
vi.mock('@/components/skill/skill-history-tab', () => ({ SkillHistoryTab: editor }))
vi.mock('@/components/skill/skill-evaluation-tab', () => ({ SkillEvaluationTab: () => null }))
vi.mock('@/components/skill/skill-metadata-tab', () => ({
  SkillMetadataTab: () => <input aria-label="이름" />,
}))
vi.mock('@/components/skill/skill-credential-bindings-panel', () => ({
  SkillCredentialBindingsPanel: () => <p>키 연결</p>,
}))
vi.mock('@/components/marketplace/publish-wizard', () => ({ PublishWizard: () => null }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me' } }) }))
const OWNER_ANSWER = ['can_use', 'can_view', 'can_edit', 'can_share', 'can_delete']
vi.mock('@/lib/api/resource-permissions', () => ({
  RESOURCE_PERMISSION_BATCH: 100,
  resourcePermissionsApi: {
    list: vi.fn(async (_type: string, ids: string[]) => ({
      items: ids.map((id) => ({ id, my_permissions: state.permissions ?? OWNER_ANSWER })),
    })),
  },
}))

const skill = {
  id: 'skill-1',
  name: '주간 리포트',
  slug: 'weekly-report',
  kind: 'text',
  used_by_count: 0,
  publication_summary: null,
  approval_default: { mode: 'always' },
}

function load(permissions: string[] | null, isOwner = permissions === null) {
  state.permissions = permissions
  state.query = {
    data: { ...skill, is_owner: isOwner },
    isLoading: false,
    isError: false,
    error: null,
  }
}

describe('skill studio source tab', () => {
  it('owner (legacy body) edits and saves', async () => {
    load(null)
    render(<SkillTabPageClient skillId="skill-1" tab="source" />)
    await waitFor(() => expect(screen.getByLabelText('본문')).toBeEnabled())
    expect(screen.getByRole('button', { name: '저장' })).toBeInTheDocument()
  })

  it('editor edits and saves', async () => {
    load(['can_use', 'can_view', 'can_edit'])
    render(<SkillTabPageClient skillId="skill-1" tab="source" />)
    await waitFor(() => expect(screen.queryByText(/보기 전용이에요/)).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: '저장' })).toBeInTheDocument()
  })

  it('viewer reads without save', async () => {
    load(['can_use', 'can_view'])
    render(<SkillTabPageClient skillId="skill-1" tab="versions" />)
    await waitFor(() => expect(screen.getByText(/보기 전용이에요/)).toBeInTheDocument())
    expect(screen.getByLabelText('본문')).toBeDisabled()
    expect(screen.queryByRole('button', { name: '저장' })).not.toBeInTheDocument()
  })
})

describe('skill studio settings tab', () => {
  it('owner sees publish and delete', async () => {
    load(null)
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    expect(await screen.findByRole('button', { name: /공개하기/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '스킬 삭제' })).toBeInTheDocument()
    expect(screen.getByLabelText('이름')).toBeEnabled()
    expect(screen.getByText('키 연결')).toBeInTheDocument()
  })

  it('editor edits metadata but cannot publish or delete', async () => {
    load(['can_use', 'can_view', 'can_edit'])
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    await waitFor(() => expect(screen.getByLabelText('이름')).toBeEnabled())
    expect(screen.queryByRole('button', { name: '스킬 삭제' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /공개하기/ })).not.toBeInTheDocument()
  })

  it('editor sets the approval default of the skill', async () => {
    state.setDefault.mockReset().mockResolvedValue(undefined)
    load(['can_use', 'can_view', 'can_edit'])
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    const control = await screen.findByLabelText('이 스킬의 승인 기본값')
    expect(control).toHaveValue('always')
    await userEvent.selectOptions(control, 'none')
    expect(state.setDefault).toHaveBeenCalledWith({ id: 'skill-1', value: null })
  })

  it('says why a change to a skill with keys was refused', async () => {
    state.setDefault.mockReset().mockRejectedValue(new ApiError(403, 'skill_owner_required', 'x'))
    const shown = vi.spyOn(toast, 'error')
    load(['can_use', 'can_view', 'can_edit'])
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    await userEvent.selectOptions(await screen.findByLabelText('이 스킬의 승인 기본값'), 'never')
    await waitFor(() =>
      expect(shown).toHaveBeenCalledWith(expect.stringContaining('소유자에게 부탁')),
    )
  })

  it('manager deletes, but keys and publishing stay with the owner', async () => {
    load(OWNER_ANSWER, false)
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    expect(await screen.findByRole('button', { name: '스킬 삭제' })).toBeInTheDocument()
    expect(screen.getByText('자격증명은 스킬 소유자만 연결할 수 있어요.')).toBeInTheDocument()
    expect(screen.queryByText('키 연결')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /공개하기/ })).not.toBeInTheDocument()
  })

  it('viewer gets a read-only form', async () => {
    load(['can_use', 'can_view'])
    render(<SkillTabPageClient skillId="skill-1" tab="settings" />)
    await waitFor(() => expect(screen.getByLabelText('이름')).toBeDisabled())
    expect(screen.queryByLabelText('이 스킬의 승인 기본값')).not.toBeInTheDocument()
  })
})

describe('skill studio without can_view', () => {
  it.each([['runner 403', new ApiError(403, 'permission_required', 'x'), '권한 요청']])(
    '%s offers an access request',
    (_label, error, button) => {
      state.query = { data: undefined, isLoading: false, isError: true, error }
      render(<SkillTabPageClient skillId="skill-1" tab="source" />)
      expect(screen.getByRole('button', { name: button })).toBeInTheDocument()
    },
  )

  it.each([
    [new ApiError(404, 'SKILL_NOT_FOUND', 'x'), '찾을 수 없어요'],
    [new ApiError(429, 'quota_exceeded', 'x'), '사용 한도를 넘었어요'],
    [new ApiError(503, 'authz_unavailable', 'x'), '권한을 확인하지 못했어요'],
  ])('none: %o uses the shared state', (error, title) => {
    state.query = { data: undefined, isLoading: false, isError: true, error }
    render(<SkillTabPageClient skillId="skill-1" tab="source" />)
    expect(screen.getByText(title)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /목록/ })).toHaveAttribute('href', '/skills')
  })
})
