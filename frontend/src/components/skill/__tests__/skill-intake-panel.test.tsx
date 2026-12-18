import { expect, test, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { IntakeCard } from '../skill-intake-panel'
import { SkillEvaluationEstimateDialog } from '../skill-evaluation-estimate-dialog'

const mutate = vi.fn()
vi.mock('@/lib/hooks/use-skill-intakes', () => ({ useIntakeAction: () => ({ mutate }) }))
const expires_at = '2090-01-01T00:00:00Z'
test('31점 주의 항목은 확인한 판정에만 동의가 적용된다', async () => {
  const user = userEvent.setup()
  const row = {
    id: 'received',
    state: 'ready',
    progress: null,
    decision: 'confirm',
    allowed_actions: ['confirm_and_commit'],
    report_digest: 'report',
    source: { kind: 'upload' },
    candidates: [],
    expires_at,
    inspection: {
      score: 31,
      complete: true,
      missing_checks: [],
      scripts: 0,
      domains: [],
      total_findings: 0,
      findings: [],
    },
  }
  const ui = (decision_digest: string) => <IntakeCard row={{ ...row, decision_digest }} />
  const { rerender } = render(ui('first'))
  const install = () => screen.getByRole('button', { name: '확인 후 설치' })
  expect(screen.getByText(/위험 점수 31/)).toBeVisible()
  expect(install()).toBeDisabled()
  await user.click(screen.getByRole('checkbox'))
  expect(install()).toBeEnabled()
  rerender(ui('new'))
  expect(install()).toBeDisabled()
  await user.click(screen.getByRole('checkbox'))
  await user.click(install())
  expect(mutate).toHaveBeenCalledWith(
    expect.objectContaining({
      path: '/received/commit',
      body: { decision_digest: 'new', report_digest: 'report', confirmed: true },
    }),
    expect.anything(),
  )
})
test('과금과 외부 전송 모두 동의해야 하며 새 견적에 동의를 넘기지 않는다', async () => {
  const user = userEvent.setup()
  const confirm = vi.fn()
  const ui = (quote_id: string) => (
    <SkillEvaluationEstimateDialog
      key={quote_id}
      quoted
      open
      setName="demo"
      estimate={{
        quote_id,
        expires_at: new Date(Date.now() + 600000).toISOString(),
        maximum_usd: '0.25',
        max_model_calls: 6,
        provider: 'local',
        case_count: 1,
        model_call_count: 4,
        estimated_seconds: 30,
        timeout_seconds: 60,
        call_timeout_seconds: 9,
        estimated_cost_usd: 0.25,
        uses_baseline_comparison: true,
      }}
      isPending={false}
      isEstimating={false}
      baselineComparison
      onBaselineComparisonChange={vi.fn()}
      onOpenChange={vi.fn()}
      onConfirm={confirm}
    />
  )
  const { rerender } = render(ui('one'))
  expect(screen.getByText('모델 호출당 제한 시간')).toBeVisible()
  expect(screen.getByText('9초')).toBeVisible()
  const submit = () => screen.getByRole('button', { name: '평가 실행' })
  expect(submit()).toBeDisabled()
  await user.click(screen.getByRole('checkbox', { name: /평가 비용/ }))
  expect(submit()).toBeDisabled()
  await user.click(screen.getByRole('checkbox', { name: /후보 목록/ }))
  expect(submit()).toBeEnabled()
  rerender(ui('two'))
  expect(submit()).toBeDisabled()
  expect(confirm).not.toHaveBeenCalled()
})

test('검토 요청에 설명과 현재 검사 근거를 함께 보낸다', async () => {
  const user = userEvent.setup()
  const row = {
    id: 'a',
    state: 'ready',
    progress: null,
    decision: 'review',
    allowed_actions: ['review-request'],
    report_digest: 'r',
    decision_digest: 'd',
    source: { kind: 'text', required_connections: ['sample'] },
    candidates: [],
    expires_at,
    inspection: {
      score: 42,
      complete: true,
      missing_checks: [],
      scripts: 1,
      domains: [],
      total_findings: 0,
      findings: [],
      environment: ['DEMO_NAME'],
    },
  }
  render(<IntakeCard row={row} />)
  expect(screen.getByText(/DEMO_NAME/)).toBeInTheDocument()
  await user.type(screen.getByRole('textbox'), '검토용')
  await user.click(screen.getByRole('button', { name: '검토 요청' }))
  expect(mutate).toHaveBeenCalledWith(
    expect.objectContaining({
      path: '/a/review-request',
      body: expect.objectContaining({ note: '검토용', report_digest: 'r', decision_digest: 'd' }),
    }),
    expect.anything(),
  )
})

test('필수 검사 자료가 없으면 복구 방법을 표시하고 설치를 허용하지 않는다', () => {
  render(
    <IntakeCard
      row={{
        id: 'missing',
        state: 'retry_required',
        progress: null,
        allowed_actions: ['retry', 'cancel'],
        source: { kind: 'upload' },
        candidates: [],
        expires_at,
        inspection: {
          score: null,
          complete: false,
          missing_checks: ['scanner_failed', 'osv_expired', 'unresolved_dependency'],
          scripts: 0,
          domains: [],
          total_findings: 0,
          findings: [],
        },
      }}
    />,
  )
  expect(screen.getByText(/SkillSpector 검사 이미지/)).toBeVisible()
  expect(screen.getByText(/PyPI와 npm/)).toBeVisible()
  expect(screen.getByText(/의존성 버전을 정확히/)).toBeVisible()
  expect(screen.getByRole('button', { name: '다시 검사' })).toBeEnabled()
  expect(screen.queryByRole('button', { name: /설치/ })).not.toBeInTheDocument()
})

test('마켓 덮어쓰기 카드는 게시 버전과 설치 대상을 확인하기 전에는 실행할 수 없다', async () => {
  const user = userEvent.setup()
  render(
    <IntakeCard
      row={{
        id: 'update',
        state: 'ready',
        progress: null,
        allowed_actions: ['confirm_and_commit'],
        source: {
          kind: 'marketplace',
          name: 'Memo',
          install_mode: 'overwrite_existing',
          market_version: '2.3.0',
          installed_id: 'old-copy',
        },
        candidates: [],
        decision_digest: 'update-proof',
        report_digest: 'report',
        expires_at,
      }}
    />,
  )
  expect(screen.getByText(/2\.3\.0/)).toBeVisible()
  expect(screen.getByText(/old-copy/)).toBeVisible()
  const overwrite = screen.getByRole('button', { name: '이 버전으로 덮어쓰기' })
  expect(overwrite).toBeDisabled()
  await user.click(screen.getByRole('checkbox', { name: /덮어쓰기/ }))
  expect(overwrite).toBeEnabled()
})
