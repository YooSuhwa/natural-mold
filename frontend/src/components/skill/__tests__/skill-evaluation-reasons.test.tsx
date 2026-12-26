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

  it('90일이 지난 구 버전도 공개 결과가 빈 객체라면 편집자가 펼칠 때만 마스킹한 의견을 조회한다', async () => {
    setup()
    const requests: Request[] = []
    server.use(
      http.get(root + '/reasons', ({ request }) => {
        requests.push(request)
        return HttpResponse.json([
          { case_index: 0, repeat_index: 0, arm: 'with_skill', reason: '검토 의견 [마스킹]' },
        ])
      }),
    )
    const completed_at = new Date(Date.now() - 90 * 86400000).toISOString()
    const old: SkillEvaluationRun = {
      ...run(),
      kind: 'answer',
      case_results: [{}],
      completed_at,
      reasons_expire_at: null,
    }
    const user = userEvent.setup()
    render(<SkillEvaluationRunDetail skillId="skill" run={old} canEdit />)
    const expand = screen.getByRole('button', { name: '사례 1 채점 이유 보기' })
    expect(requests).toHaveLength(0)
    expect(screen.queryByText(/검토 의견/)).not.toBeInTheDocument()
    await user.click(expand)
    expect(await screen.findByText('검토 의견 [마스킹]')).toBeVisible()
    expect(requests[0].method).toBe('GET')
    expect(requests[0].cache).toBe('no-store')
    await user.click(expand)
    expect(screen.queryByText(/검토 의견/)).not.toBeInTheDocument()
  })

  it.each([false, undefined])(
    '편집 권한이 %s이면 구 버전 의견을 표시하거나 요청하지 않는다',
    async (canEdit) => {
      const requests = setup()
      const old: SkillEvaluationRun = {
        ...run(),
        case_results: [{}, { grader_feedback: '보호된 과거 의견' }],
        completed_at: '2020-01-01T00:00:00Z',
        reasons_expire_at: null,
      }
      render(<SkillEvaluationRunDetail skillId="skill" run={old} canEdit={canEdit} />)
      expect(screen.queryByRole('button', { name: /채점 이유/ })).not.toBeInTheDocument()
      expect(screen.queryByText('보호된 과거 의견')).not.toBeInTheDocument()
      expect(requests).toHaveLength(0)
    },
  )

  it('보관 기한이 없는 답변은 과거 배열이 남아 있어도 서버의 기한을 우선한다', async () => {
    setup()
    const old: SkillEvaluationRun = {
      ...run(),
      completed_at: '2020-01-01T00:00:00Z',
      reasons_expire_at: null,
    }
    const user = userEvent.setup()
    render(<SkillEvaluationRunDetail skillId="skill" run={old} canEdit />)
    await user.click(screen.getByRole('button', { name: '사례 8 채점 이유 보기' }))
    expect(await screen.findByText('첫 답변의 근거')).toBeVisible()
  })

  it('서버가 빈 이유를 돌려주면 과거 일반 응답에 섞인 의견을 다시 표시하지 않는다', async () => {
    setup()
    server.use(http.get(root + '/reasons', () => HttpResponse.json([])))
    const user = userEvent.setup()
    render(<SkillEvaluationRunDetail skillId="skill" run={run()} canEdit />)
    await user.click(screen.getByRole('button', { name: '사례 8 채점 이유 보기' }))
    expect(await screen.findByText(/저장된 채점 이유가 없어요/)).toBeVisible()
    expect(screen.queryByText('이전 피드백')).not.toBeInTheDocument()
  })

  it('30일 경계가 지난 v2는 공개 결과에 배열이 없어도 사유를 요청하지 않는다', async () => {
    const requests = setup()
    const now = Date.now()
    const expired = {
      ...run(),
      case_results: [{}],
      completed_at: new Date(now - 30 * 86400000).toISOString(),
      reasons_expire_at: new Date(now).toISOString(),
    }
    render(<SkillEvaluationRunDetail skillId="skill" run={expired} canEdit />)
    expect(screen.getByText('보관 기간이 지나 채점 이유는 볼 수 없어요.')).toBeVisible()
    expect(screen.queryByRole('button', { name: /채점 이유 보기/ })).not.toBeInTheDocument()
    expect(requests).toHaveLength(0)
  })

  it('양쪽의 반복 3회가 모두 있으면 각 판정과 근거 6개를 원래 번호로 보여 준다', async () => {
    setup()
    const items = ['with_skill', 'without_skill'].flatMap((arm, side) =>
      [0, 1, 2].map((repeat_index) => ({
        case_index: 7,
        arm,
        repeat_index,
        reason: '판정 근거 ' + (side * 3 + repeat_index + 1),
      })),
    )
    server.use(http.get(root + '/reasons', () => HttpResponse.json(items)))
    const user = userEvent.setup()
    const grades = [{ goal_met: 1 }, { goal_met: 0 }, { goal_met: 1 }]
    const current = {
      ...run(),
      case_results: [{ case_index: 7, with_skill: grades, without_skill: grades }],
      reasons_expire_at: new Date(Date.now() + 30 * 86400000).toISOString(),
    }
    render(<SkillEvaluationRunDetail skillId="skill" run={current} canEdit />)
    await user.click(screen.getByRole('button', { name: '사례 8 채점 이유 보기' }))
    await screen.findByText('판정 근거 6')
    for (const item of items) {
      const label = item.arm === 'with_skill' ? '스킬 사용' : '스킬 없이'
      const title = screen.getByText(label + ' · ' + (item.repeat_index + 1) + '회차')
      expect(title.nextElementSibling).toHaveTextContent(item.reason)
    }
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
