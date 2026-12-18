import { ImageConsent, readCost } from '@/components/approvals/image-consent'
import { standardInterruptToToolCalls } from '@/lib/chat/standard-interrupt'
import { render, screen } from '../../test-utils'

const pair = {
  action_index: 0,
  provider: 'fixture',
  model: 'gpt-image-2',
  items: [
    { summary: '전경', max: '0.04000000', reference_files: ['사진.png'] },
    { summary: '주차 안내', max: '0.04000000' },
  ],
  max_total: '0.08000000',
  currency: 'USD',
  allow_session: false,
  reference_files: ['사진.png'],
  expires_at: '2030-01-01T08:00:00Z',
}

it('keeps the preview outside editable arguments for the original action', () => {
  const [card] = standardInterruptToToolCalls({
    interrupt_id: 'i',
    action_requests: [
      { name: 'execute_in_skill', args: {}, cost_required: true, cost_preview: pair },
    ],
    review_configs: [{ action_name: 'execute_in_skill', allowed_decisions: ['approve', 'reject'] }],
  })
  expect(card.args.tool_args).toEqual({})
  expect(card.args.cost_required).toBe(true)
  render(<ImageConsent cost={readCost(card.args.cost_preview, 0)} />)
  expect(screen.getByText(/0.08달러/)).toBeVisible()
  expect(screen.getByText(/사진.png/)).toBeVisible()
  expect(screen.getByText(/주차 안내/)).toBeVisible()
})
it('fails closed for missing, mismatched or unbounded cost', () => {
  for (const raw of [
    undefined,
    { ...pair, reference_files: ['다른사진.png'] },
    { ...pair, provider: '   ' },
    { ...pair, currency: 'KRW' },
    { ...pair, action_index: 1 },
    { ...pair, max_total: '0.07000000' },
    { ...pair, allow_session: true },
  ])
    expect(readCost(raw, 0)).toBeNull()
  render(<ImageConsent cost={null} />)
  expect(screen.getByRole('alert')).toHaveTextContent('승인할 수 없습니다')
})
