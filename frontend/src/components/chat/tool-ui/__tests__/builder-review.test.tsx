import type { ComponentProps } from 'react'
import { render, screen } from '../../../../../tests/test-utils'
import { it, expect, vi } from 'vitest'
import { DraftApprovalToolUI } from '../draft-config-ui'
import { RecommendationApprovalToolUI } from '../recommendation-approval-ui'

vi.mock('../use-approval-form', () => ({ useApprovalForm: () => ({ isLocked: false }) }))
const status = { type: 'requires-action' }
it('reflects the new draft after revision and preserves historical headings in the input', () => {
  const draft = {
    name: '기록 도우미',
    tools: [] as string[],
    middlewares: ['review'],
    system_prompt: '## Role\n회의록 작성',
    model_name: 'Test Model',
  }
  const card = (values: typeof draft) => (
    <DraftApprovalToolUI
      {...({ status, args: { draft: values, phase: 8 } } as unknown as ComponentProps<
        typeof DraftApprovalToolUI
      >)}
    />
  )
  const view = render(card(draft))
  expect(screen.getAllByText('기록 도우미')).toHaveLength(1)
  expect(screen.getByText('Test Model')).toBeVisible()
  expect(screen.getByText('review')).toBeVisible()
  expect(document.body).toHaveTextContent('도구 (0)')
  expect(document.body).toHaveTextContent('사용할 수 없는 실행 보조 기능은 제외돼요')
  expect(document.body).toHaveTextContent('역할 회의록 작성')
  expect(draft.system_prompt).toContain('## Role')
  view.rerender(
    card({
      ...draft,
      tools: ['custom tool'],
      model_name: 'New Model',
      system_prompt: '수정한 지시',
    }),
  )
  expect(screen.queryByText('Test Model')).toBeNull()
  for (const value of ['New Model', 'custom tool', '수정한 지시'])
    expect(document.body).toHaveTextContent(value)
})
it.each([0, 1, 2])(
  'avoids contradictory instructions for %i recommendations including older sessions',
  (count) => {
    const items = Array.from({ length: count }, (_, i) => ({
      tool_name: '도구' + i,
      reason: '업무 지원',
    }))
    render(
      <RecommendationApprovalToolUI
        {...({
          status,
          args: { items, phase: 3, summary: '수정 의견을 입력해주세요.' },
        } as unknown as ComponentProps<typeof RecommendationApprovalToolUI>)}
      />,
    )
    expect(screen.queryByText('수정 의견을 입력해주세요.')).toBeNull()
    expect(screen.getByRole('button', { name: '승인하고 진행' })).toBeVisible()
    if (!count) expect(document.body).toHaveTextContent('추천 항목 없이')
    else expect(document.body).toHaveTextContent('도구' + (count - 1))
  },
)
