import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { ChatConversationContext } from '../../conversation-context'
import { outputFilesFromResult, skillNameFromDirectory } from '../skill-execution-ui'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string, params?: Record<string, unknown>) =>
    params ? `${key}(${Object.values(params).join('/')})` : key,
}))

describe('skillNameFromDirectory', () => {
  it('가상 경로 마지막 세그먼트를 스킬 이름으로 뽑는다', () => {
    expect(skillNameFromDirectory('/runtime/thread-1/agents/a1/skills/openwiki')).toBe('openwiki')
    expect(skillNameFromDirectory('skills/data-report/')).toBe('data-report')
  })

  it('경로가 없거나 skills 디렉토리 자체면 null', () => {
    expect(skillNameFromDirectory(undefined)).toBeNull()
    expect(skillNameFromDirectory('/skills/')).toBeNull()
    expect(skillNameFromDirectory('')).toBeNull()
  })
})

describe('outputFilesFromResult', () => {
  it('OUTPUT_FILES 계약 라인에서 파일명을 추출한다', () => {
    expect(outputFilesFromResult('stdout...\n\nOUTPUT_FILES: report.md, chart.png')).toEqual([
      'report.md',
      'chart.png',
    ])
  })

  it('OUTPUT_FILES가 없으면 빈 배열', () => {
    expect(outputFilesFromResult('그냥 출력')).toEqual([])
    expect(outputFilesFromResult(undefined)).toEqual([])
    expect(outputFilesFromResult({ not: 'a string' })).toEqual([])
  })
})

describe('SkillExecutionToolUI render', () => {
  async function renderCard(props: {
    args: Record<string, unknown>
    result?: unknown
    restored?: string
    statusType?: string
  }) {
    const { SkillExecutionToolUI } = await import('../skill-execution-ui')
    const renderFn = SkillExecutionToolUI as unknown as (props: unknown) => ReactNode
    function CardUnderTest() {
      return (
        <>
          {renderFn({
            toolName: 'execute_in_skill',
            toolCallId: 'call-1',
            args: props.args,
            argsText: JSON.stringify(props.args),
            result: props.result,
            providerMetadata: { moldy: { approvedSkillOutcome: props.restored } },
            status: { type: props.statusType ?? 'complete' },
          })}
        </>
      )
    }
    return render(
      <ChatConversationContext.Provider value="conv-77">
        <CardUnderTest />
      </ChatConversationContext.Provider>,
    )
  }

  it('스킬 이름을 제목으로, 파일 개수를 메타로 보여준다', async () => {
    await renderCard({
      args: {
        skill_directory: '/runtime/t/skills/data-report',
        command: 'python scripts/aggregate.py',
      },
      result: 'ok\n\nOUTPUT_FILES: out.csv',
    })
    expect(screen.getByText('builtins.execute_in_skill.name')).toBeVisible()
    expect(screen.queryByText('data-report')).toBeNull()
    expect(screen.getByText('files(1)')).toBeInTheDocument()
  })

  it('실행 명령을 노출하지 않고 파일 링크를 보여준다', async () => {
    const user = userEvent.setup()
    await renderCard({
      args: {
        skill_directory: '/runtime/t/skills/data-report',
        command: 'python scripts/aggregate.py',
      },
      result: 'ok\n\nOUTPUT_FILES: out.csv, chart.png',
    })
    const link = screen.getByText('out.csv').closest('a')
    expect(link).not.toBeNull()
    expect(link?.getAttribute('href')).toContain('/api/conversations/conv-77/files/out.csv')
    expect(screen.queryByText('python scripts/aggregate.py')).toBeNull()
    await user.click(screen.getByText('builtins.execute_in_skill.name'))
    expect(screen.queryByText('python scripts/aggregate.py')).not.toBeInTheDocument()
  })

  it.each([
    ['Error: 출력 1쪽 하단이 잘립니다. 표지', 'clipped(1)'],
    ['Error: 2쪽 본문이 잘립니다. 표나 문단을 나눠 주세요.', 'clipped(2)'],
    ['Error: 3쪽 표와 문장이 겹칩니다. 저장하지 않았습니다.', 'overlapping(3)'],
    ['Error: 4쪽 표 안의 글이 겹칩니다. 제목과 설명을 다른 열에 넣으세요.', 'overlapping(4)'],
    ['Error: 4쪽 표 안의 문단이 겹칩니다. 제목과 설명을 다른 열에 넣으세요.', 'overlapping(4)'],
    ['Error: 격리 실행 오류 (출력은 참고 자료) Traceback private-data', 'buildError'],
    [
      JSON.stringify({ published: false, review: 'abc', structure: { rendered_pages: 12 } }),
      'reviewedPages(12)',
    ],
    [JSON.stringify({ published: false, review: 'abc', structure: {} }), 'reviewed'],
  ])(
    'distinguishes pending review from saving and only exposes the safe status for %s',
    async (result, text) => {
      await renderCard({
        args: {
          skill_directory: 'hwpx-studio',
          command: 'python scripts/prepare.py --input draft-' + 'k'.repeat(32),
        },
        result,
      })
      expect(screen.getByText(text)).toBeVisible()
      expect(screen.queryByText('completed')).toBeNull()
      expect(screen.queryByText(/private-data/)).toBeNull()
    },
  )

  it('does not present a failed publish as a recoverable layout review', async () => {
    await renderCard({
      args: {
        skill_directory: 'hwpx-studio',
        command: 'python scripts/prepare.py --input draft-' + 'j'.repeat(32) + '-' + 'h'.repeat(64),
      },
      result: 'Error: 출력 1쪽 하단이 잘립니다.',
    })
    expect(screen.getByText('failed')).toBeVisible()
  })

  it('keeps a failed studio review distinct from an approved, completed review', async () => {
    await renderCard({
      args: {
        skill_directory: 'xlsx-studio',
        command: 'python scripts/prepare.py --input draft-' + 'j'.repeat(32),
      },
      result: 'Error: formula diagnostics\nOUTPUT_FILES: should-not-open.xlsx',
    })
    expect(screen.getByText('failed')).toBeVisible()
    expect(screen.queryByText('completed')).toBeNull()
    expect(screen.queryByText('should-not-open.xlsx')).toBeNull()
    expect(screen.queryByText(/formula diagnostics/)).toBeNull()
  })

  it.each(['completed', 'failed'])(
    'shows a confirmed %s outcome without the protected result',
    async (outcome) => {
      await renderCard({ args: {}, restored: outcome })
      expect(screen.getByText(outcome)).toBeVisible()
      expect(screen.queryByText('unconfirmed')).toBeNull()
      expect(screen.queryByRole('link')).toBeNull()
    },
  )

  it('does not let a restored success overwrite a direct error', async () => {
    await renderCard({ args: {}, restored: 'completed', result: 'Error: test' })
    expect(screen.getByText('failed')).toBeVisible()
    expect(screen.queryByText('completed')).toBeNull()
  })

  it('does not claim success when an approval ends without a tool result', async () => {
    await renderCard({ args: {}, statusType: 'complete' })
    expect(screen.getByText('unconfirmed')).toBeVisible()
    expect(screen.queryByText('completed')).toBeNull()
    expect(document.querySelector('.text-status-success')).toBeNull()
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('keeps a received empty result distinct from a missing result', async () => {
    await renderCard({ args: {}, result: '', statusType: 'complete' })
    expect(screen.getByText('completed')).toBeVisible()
    expect(screen.queryByText('unconfirmed')).toBeNull()
  })

  it('does not mark a cancelled skill as completed', async () => {
    await renderCard({ args: {}, statusType: 'incomplete' })
    expect(screen.getByText('cancelled')).toBeVisible()
    expect(screen.queryByText('completed')).toBeNull()
  })

  it('실행 중에는 running 메타를 보여주고 파일을 파싱하지 않는다', async () => {
    await renderCard({
      args: { skill_directory: '/runtime/t/skills/openwiki', command: 'python x.py' },
      statusType: 'running',
    })
    expect(screen.getByText('running')).toBeInTheDocument()
  })
})
