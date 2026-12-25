import { act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { SkillTabPageClient } from '@/app/skills/[skillId]/_components/skill-tab-page-client'
import { ApiError } from '@/lib/api/errors'
import { skillsApi } from '@/lib/api/skills'
import { render, screen, waitFor } from '../test-utils'

const inspection = vi.hoisted(() => ({ mode: 'off' }))

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/components/skill/skill-intake-panel', () => ({ InstalledInspection: () => null }))
vi.mock('@/lib/authz/use-resource-access', () => ({
  useResourceAccess: () => ({ can: () => true, error: null }),
}))
vi.mock('@/lib/hooks/use-skill-intakes', () => ({
  useIntakeOptions: () => ({ data: { mode: inspection.mode } }),
  useInspection: () => ({}),
}))

const HELD = new ApiError(409, 'skill_held', 'x')

function open(kind: 'text' | 'package') {
  vi.spyOn(skillsApi, 'get').mockResolvedValue({
    id: 'skill-1',
    name: '회의록 정리',
    kind,
    is_owner: true,
    content_hash: 'hash-1',
  } as never)
  return render(<SkillTabPageClient skillId="skill-1" tab="source" />)
}

describe('a skill its owner cannot open for now', () => {
  beforeEach(() => {
    inspection.mode = 'off'
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it.each(['text', 'package'] as const)(
    'says why and what to do instead of an empty editor (%s)',
    async (kind) => {
      vi.spyOn(skillsApi, 'getContent').mockRejectedValue(HELD)
      vi.spyOn(skillsApi, 'listFiles').mockRejectedValue(HELD)
      open(kind)
      const notice = await screen.findByRole('status', {}, { timeout: 30_000 })
      expect(notice).toHaveTextContent('지금은 이 버전의 내용을 열 수 없어요')
      expect(notice).toHaveTextContent('이전 버전으로 되돌리면')
      expect(screen.getByRole('link', { name: '버전 기록 열기' })).toHaveAttribute(
        'href',
        '/skills/skill-1/versions',
      )
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: '저장' })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: '파일 추가' })).not.toBeInTheDocument()
    },
  )

  it.each(['text', 'package'] as const)(
    'opens by itself once the inspection passes (%s)',
    async (kind) => {
      vi.useFakeTimers()
      inspection.mode = 'enforce'
      const content = vi.spyOn(skillsApi, 'getContent').mockRejectedValue(HELD)
      const files = vi.spyOn(skillsApi, 'listFiles').mockRejectedValue(HELD)
      vi.spyOn(skillsApi, 'getFileText').mockResolvedValue('# 통과한 본문')
      open(kind)
      await act(() => vi.advanceTimersByTimeAsync(3_000))
      expect(screen.getByRole('status')).toHaveTextContent('검사 상태를 확인해 주세요')
      content.mockResolvedValue({ content: '# 통과한 본문' } as never)
      files.mockResolvedValue([{ path: 'SKILL.md', is_dir: false, size: 1 }] as never)
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(screen.getByRole('textbox')).toHaveValue('# 통과한 본문')
    },
  )

  it.each(['text', 'package'] as const)(
    'offers to read the content again after another failure (%s)',
    async (kind) => {
      const failure = new ApiError(500, 'internal_error', 'x')
      const content = vi.spyOn(skillsApi, 'getContent').mockRejectedValue(failure)
      const files = vi.spyOn(skillsApi, 'listFiles').mockRejectedValue(failure)
      vi.spyOn(skillsApi, 'getFileText').mockResolvedValue('# 본문')
      open(kind)
      const retry = await screen.findByRole('button', { name: '다시 시도' }, { timeout: 30_000 })
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
      content.mockResolvedValue({ content: '# 본문' } as never)
      files.mockResolvedValue([{ path: 'SKILL.md', is_dir: false, size: 1 }] as never)
      await userEvent.click(retry)
      await waitFor(() => expect(screen.getByRole('textbox')).toHaveValue('# 본문'))
    },
  )

  it('keeps what the owner just wrote while its new version is inspected', async () => {
    inspection.mode = 'enforce'
    const user = userEvent.setup()
    const content = vi
      .spyOn(skillsApi, 'getContent')
      .mockResolvedValue({ content: '# 처음' } as never)
    vi.spyOn(skillsApi, 'putContent').mockImplementation(async () => {
      content.mockRejectedValue(HELD)
      return {} as never
    })
    open('text')
    const editor = await screen.findByRole('textbox')
    await waitFor(() => expect(editor).toHaveValue('# 처음'))
    await user.type(editor, ' 고침')
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() => expect(content.mock.calls.length).toBeGreaterThan(2), { timeout: 30_000 })
    expect(screen.getByRole('textbox')).toHaveValue('# 처음 고침')
  })
})
