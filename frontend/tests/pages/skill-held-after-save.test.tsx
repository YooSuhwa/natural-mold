import { act } from '@testing-library/react'
import { SkillTabPageClient } from '@/app/skills/[skillId]/_components/skill-tab-page-client'
import { ApiError } from '@/lib/api/errors'
import { skillsApi } from '@/lib/api/skills'
import { render, screen } from '../test-utils'

const inspection = vi.hoisted(() => ({ current: undefined as { mode: string } | undefined }))

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/components/skill/skill-intake-panel', () => ({ InstalledInspection: () => null }))
vi.mock('@/lib/authz/use-resource-access', () => ({
  useResourceAccess: () => ({ can: () => true, error: null }),
}))
vi.mock('@/lib/hooks/use-skill-intakes', () => ({
  useIntakeOptions: () => ({ data: inspection.current }),
  useInspection: () => ({}),
}))
vi.mock('@/components/skill/skill-history-tab', () => ({ SkillHistoryTab: () => null }))

describe('a shared skill whose new version is not open yet', () => {
  afterEach(() => {
    vi.useRealTimers()
    inspection.current = undefined
    vi.restoreAllMocks()
  })

  it('says what it waits for and opens by itself', async () => {
    vi.useFakeTimers()
    vi.spyOn(skillsApi, 'get')
      .mockRejectedValueOnce(new ApiError(409, 'skill_held', 'x'))
      .mockResolvedValue({ id: 'skill-1', name: '회의록 정리' } as never)
    render(<SkillTabPageClient skillId="skill-1" tab="versions" />)
    await act(() => vi.advanceTimersByTimeAsync(100))
    expect(screen.getByRole('status')).toHaveTextContent('스킬 검사가 끝나지 않았어요')
    expect(screen.getByRole('status')).toHaveTextContent('소유자가 확인해야')
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    expect(screen.getByRole('heading', { name: '회의록 정리' })).toBeInTheDocument()
  })

  it('does not promise to open by itself once the company turned the check off', async () => {
    inspection.current = { mode: 'off' }
    vi.spyOn(skillsApi, 'get').mockRejectedValue(new ApiError(409, 'skill_held', 'x'))
    render(<SkillTabPageClient skillId="skill-1" tab="versions" />)
    const notice = await screen.findByRole('status')
    expect(notice).toHaveTextContent('이전 버전으로 되돌려 달라고')
    expect(notice).not.toHaveTextContent('스킬 검사가 끝나지 않았어요')
  })
})
