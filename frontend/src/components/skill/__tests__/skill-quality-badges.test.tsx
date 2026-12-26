import { NextIntlClientProvider } from 'next-intl'
import { render, screen, within } from '../../../../tests/test-utils'
import { describe, expect, it } from 'vitest'

import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'
import type { Skill } from '@/lib/types/skill'
import { SkillEvaluationSummaryBadge } from '../skill-evaluation-summary-badge'
import { SkillHealthBadge } from '../skill-health-badge'
import { SkillQualityInline } from '../skill-quality-inline'
import { SkillSummaryStrip } from '../skill-summary-strip'

const exampleSkill: Skill = {
  id: 'skill',
  name: 'Skill',
  slug: 'skill',
  description: null,
  kind: 'text',
  version: null,
  storage_path: null,
  content_hash: null,
  size_bytes: 0,
  used_by_count: 0,
  package_metadata: null,
  execution_profile: null,
  last_modified_at: '',
  created_at: '',
  updated_at: '',
}

describe.each(['ko', 'en'] as const)('%s answer-only summary in the studio header', (locale) => {
  it.each([
    ['needs_evaluation', 'missing'],
    ['evaluation_running', 'queued'],
    ['evaluation_running', 'running'],
    ['evaluation_running', 'grading'],
    ['evaluation_failed', 'failed'],
    ['needs_rerun', 'stale'],
    ['needs_credentials', 'grading'],
  ] as const)(
    'identifies the answer status %s / %s without a conflicting health badge',
    (state, status) => {
      const messages = locale === 'ko' ? ko : en
      const t = messages.skill
      render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <SkillSummaryStrip
            skill={{
              ...exampleSkill,
              health: { state, label: 'server label', reason: 'summary', severity: 'warning' },
              latest_evaluation_summary: { status, pass_rate: null },
            }}
          />
        </NextIntlClientProvider>,
      )
      const group = screen.getByRole('group', { name: t.detailDialog.evaluation.agent.answer })
      expect(group).toHaveTextContent(t.detailDialog.evaluation.agent.answer)
      expect(within(group).getByText(t.evaluationSummary.status[status])).toBeVisible()
      if (state === 'needs_credentials')
        expect(screen.getByText(t.health[state])).toBeInTheDocument()
      else if (t.health[state] !== t.evaluationSummary.status[status]) {
        expect(screen.queryByText(t.health[state])).not.toBeInTheDocument()
      } else {
        expect(screen.getByText(t.health[state])).toBeInTheDocument()
      }
    },
  )
})

describe('skill quality badges', () => {
  it.each([SkillSummaryStrip, SkillQualityInline])(
    'does not present cancellation as failure with %s',
    (Component) => {
      render(
        <Component
          skill={{
            ...exampleSkill,
            health: {
              state: 'evaluation_failed',
              label: '평가 실패',
              reason: 'cancelled',
              severity: 'warning',
            },
            latest_evaluation_summary: {
              status: 'cancelled',
              latest_run_id: 'run-1',
              evaluation_set_id: 'set-1',
              pass_rate: null,
              skill_content_hash: null,
              created_at: null,
              completed_at: null,
            },
          }}
        />,
      )
      expect(screen.getByText('평가 취소')).toBeInTheDocument()
      expect(screen.queryByText('평가 실패')).not.toBeInTheDocument()
    },
  )

  it('renders health labels from the backend summary', () => {
    render(
      <SkillHealthBadge
        health={{
          state: 'needs_credentials',
          label: '자격증명 필요',
          reason: 'Missing required credential bindings.',
          severity: 'warning',
        }}
      />,
    )

    expect(screen.getByText('자격증명 필요')).toBeInTheDocument()
  })

  it('renders pass rates as compact evaluation summaries', () => {
    render(
      <SkillEvaluationSummaryBadge
        summary={{
          status: 'completed',
          latest_run_id: 'run-1',
          evaluation_set_id: 'set-1',
          pass_rate: 0.92,
          skill_content_hash: 'hash-1',
          created_at: '2026-06-01T00:00:00Z',
          completed_at: '2026-06-01T00:01:00Z',
        }}
      />,
    )

    expect(screen.getByText('평가 92%')).toBeInTheDocument()
  })

  it('renders missing evaluation states without a pass rate', () => {
    render(
      <SkillEvaluationSummaryBadge
        summary={{
          status: 'missing',
          latest_run_id: null,
          evaluation_set_id: null,
          pass_rate: null,
          skill_content_hash: null,
          created_at: null,
          completed_at: null,
        }}
      />,
    )

    expect(screen.getByText('평가 없음')).toBeInTheDocument()
  })

  it('prioritizes cancelled state over stale pass-rate data', () => {
    render(
      <SkillEvaluationSummaryBadge
        summary={{
          status: 'cancelled',
          latest_run_id: 'run-1',
          evaluation_set_id: 'set-1',
          pass_rate: 1,
          skill_content_hash: 'hash-1',
          created_at: '2026-06-01T00:00:00Z',
          completed_at: '2026-06-01T00:01:00Z',
        }}
      />,
    )

    expect(screen.getByText('평가 취소')).toBeInTheDocument()
    expect(screen.queryByText('평가 100%')).not.toBeInTheDocument()
  })
})
