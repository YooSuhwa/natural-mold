import { describe, expect, it, vi } from 'vitest'


vi.mock('next/navigation', () => ({
  redirect: vi.fn((url: string) => {
    throw new Error(`REDIRECT:${url}`)
  }),
}))

vi.mock('@/app/skills/_components/skills-page-client', () => ({
  SkillsPageClient: () => null,
}))

import SkillsPage from '@/app/skills/page'

const VALID_ID = '11111111-2222-4333-8444-555555555555'

async function run(params: Record<string, string>) {
  return SkillsPage({ searchParams: Promise.resolve(params) })
}

describe('SkillsPage legacy redirect', () => {
  it('정상 detailId는 스튜디오 라우트로 redirect한다 (tab 매핑 포함)', async () => {
    await expect(run({ detailId: VALID_ID, tab: 'history' })).rejects.toThrow(
      `REDIRECT:/skills/${VALID_ID}/versions`,
    )
    await expect(run({ detailId: VALID_ID })).rejects.toThrow(
      `REDIRECT:/skills/${VALID_ID}/source`,
    )
    await expect(run({ detailId: 'skill-history', tab: 'history' })).rejects.toThrow(
      'REDIRECT:/skills/skill-history/versions',
    )
  })

  it('dot-segment/경로 탈출 detailId는 redirect하지 않고 목록으로 수렴한다', async () => {
    await expect(run({ detailId: '..' })).resolves.toBeTruthy()
    await expect(run({ detailId: '.' })).resolves.toBeTruthy()
    await expect(run({ detailId: 'a/b' })).resolves.toBeTruthy()
    await expect(run({ detailId: 'a b' })).resolves.toBeTruthy()
  })
})
