import { describe, expect, it, vi } from 'vitest'

import { MiddlewaresDialog } from '@/components/agent/visual-settings/dialogs/middlewares-dialog'
import type { MiddlewareRegistryItem } from '@/lib/types'

import { render, screen } from '../../test-utils'

vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: undefined }) }))

const item = (type: string, display: string, extra: Partial<MiddlewareRegistryItem> = {}) => ({
  type,
  name: type,
  display_name: display,
  description: `${display} 설명`,
  category: 'safety',
  config_schema: {},
  provider_specific: null,
  ...extra,
})
const CATALOG: MiddlewareRegistryItem[] = [
  item('pii', 'PII 보호', { superseded_by: 'guardrails' }),
  item('tool_retry', '도구 재시도'),
  item('shell_tool', '쉘 명령어 실행', { disabled_reason: 'host_execution' }),
  item('file_search', '파일 검색', { disabled_reason: 'workspace_files' }),
  item('old_thing', '옛 항목', { disabled_reason: 'some_future_reason' }),
]

describe('MiddlewaresDialog and superseded types', () => {
  it('does not offer a superseded type for adding', () => {
    render(
      <MiddlewaresDialog
        open
        onOpenChange={() => {}}
        selectedTypes={new Set()}
        onToggleMiddleware={() => {}}
        allMiddlewares={CATALOG}
      />,
    )

    expect(screen.getByText('도구 재시도')).toBeInTheDocument()
    expect(screen.queryByText('PII 보호')).not.toBeInTheDocument()
  })

  it('still shows one an agent already has, with the guardrail note', () => {
    render(
      <MiddlewaresDialog
        open
        onOpenChange={() => {}}
        selectedTypes={new Set(['pii'])}
        onToggleMiddleware={() => {}}
        allMiddlewares={CATALOG}
      />,
    )

    expect(screen.getByText('PII 보호')).toBeInTheDocument()
    expect(
      screen.getByText('가드레일이 같은 값을 검사하면 이 보조 기능은 작동하지 않아요.'),
    ).toBeVisible()
  })

  it('does not offer a disabled type and labels one an agent already has', () => {
    const { unmount } = render(
      <MiddlewaresDialog
        open
        onOpenChange={() => {}}
        selectedTypes={new Set()}
        onToggleMiddleware={() => {}}
        allMiddlewares={CATALOG}
      />,
    )
    expect(screen.queryByText('쉘 명령어 실행')).not.toBeInTheDocument()
    unmount()

    render(
      <MiddlewaresDialog
        open
        onOpenChange={() => {}}
        selectedTypes={new Set(['shell_tool'])}
        onToggleMiddleware={() => {}}
        allMiddlewares={CATALOG}
      />,
    )
    expect(screen.getByText('쉘 명령어 실행')).toBeInTheDocument()
    expect(screen.getByText(/서버에서 명령을 실행하는 기능이라 막았습니다/)).toBeInTheDocument()
  })

  it('points a file search entry to the workspace tools and falls back for other reasons', () => {
    render(
      <MiddlewaresDialog
        open
        onOpenChange={() => {}}
        selectedTypes={new Set(['file_search', 'old_thing'])}
        onToggleMiddleware={() => {}}
        allMiddlewares={CATALOG}
      />,
    )
    expect(screen.getByText(/작업 공간의 파일 검색\(glob·grep\)/)).toBeInTheDocument()
    expect(screen.getByText(/더 이상 실행되지 않습니다/)).toBeInTheDocument()
  })
})
