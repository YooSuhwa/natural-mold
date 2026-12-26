import { describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'

import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { server } from '../../../../tests/setup'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'
import { SkillEvaluationRunDetail } from '../skill-evaluation-run-detail'

const root = '*/api/skills/skill/evaluations/set/runs/answer'
function run(): SkillEvaluationRun {
  return {
    id: 'answer',
    skill_id: 'skill',
    evaluation_set_id: 'set',
    status: 'completed',
    case_results: [
      {
        case_index: 7,
        with_skill: [{ goal_met: 1 }, null, { goal_met: 0 }],
        without_skill: [{ goal_met: 0 }, { goal_met: 0 }, { goal_met: 1 }],
        grader_feedback: '이전 피드백',
      },
    ],
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:01:00Z',
    completed_at: new Date().toISOString(),
  }
}

function setup() {
  const requests: Request[] = []
  server.use(
    http.get('*/api/me/organizations', () =>
      HttpResponse.json([{ id: 'org', tenant_id: 'company', is_active: true }]),
    ),
    http.get(root + '/case-feedback', () => HttpResponse.json([])),
    http.get(root + '/reasons', ({ request }) => {
      requests.push(request)
      return HttpResponse.json([
        { case_index: 7, repeat_index: 0, arm: 'with_skill', reason: '첫 답변의 근거' },
        {
          case_index: 7,
          repeat_index: 2,
          arm: 'without_skill',
          reason: '세 번째 비교 답변의 근거',
        },
        { case_index: 2, repeat_index: 1, arm: 'with_skill', reason: '다른 사례의 근거' },
      ])
    }),
  )
  return requests
}

describe('평가별 채점 이유', () => {
  it('편집자가 펼칠 때 해당 사례의 반복·스킬 사용 여부를 구분하고 접으면 기록을 지운다', async () => {
    const requests = setup()
    const user = userEvent.setup()
    render(<SkillEvaluationRunDetail skillId="skill" run={run()} canEdit />)
    const expand = screen.getByRole('button', { name: '사례 8 채점 이유 보기' })
    expect(requests).toHaveLength(0)
    expect(screen.queryByText('이전 피드백')).toBeNull()
    await user.click(expand)
    expect(await screen.findByText('첫 답변의 근거')).toBeVisible()
    expect(screen.getByText('스킬 사용 · 1회차')).toBeVisible()
    expect(screen.getByText('스킬 없이 · 3회차')).toBeVisible()
    expect(screen.getByText('세 번째 비교 답변의 근거')).toBeVisible()
    expect(screen.queryByText('다른 사례의 근거')).toBeNull()
    expect(screen.queryByText('이전 피드백')).toBeNull()
    await user.click(expand)
    expect(screen.queryByText('첫 답변의 근거')).toBeNull()
    await user.click(expand)
    await waitFor(() => expect(requests).toHaveLength(2))
  })

  it('편집 권한이 없으면 이전 피드백과 이유를 노출하지 않는다', async () => {
    const requests = setup()
    render(<SkillEvaluationRunDetail skillId="skill" run={run()} canEdit={false} />)
    expect(screen.queryByRole('button', { name: /채점 이유/ })).toBeNull()
    expect(screen.queryByText('이전 피드백')).toBeNull()
    expect(requests).toHaveLength(0)
  })

  it('보관 기한을 넘긴 이유를 다시 불러오지 않는다', async () => {
    const requests = setup()
    render(
      <SkillEvaluationRunDetail
        skillId="skill"
        run={{ ...run(), completed_at: '2020-01-01T00:00:00Z' }}
        canEdit
      />,
    )
    expect(screen.getByText('보관 기간이 지나 채점 이유는 볼 수 없어요.')).toBeVisible()
    expect(screen.queryByText('이전 피드백')).toBeNull()
    expect(requests).toHaveLength(0)
  })
})
