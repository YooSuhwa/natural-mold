import { describe, expect, it } from 'vitest'
import { Provider, createStore } from 'jotai'
import {
  AssistantRuntimeProvider,
  AuiConfig,
  MessagePrimitive,
  ThreadPrimitive,
  Tools,
  useExternalStoreRuntime,
  type ThreadMessageLike,
  type Toolkit,
} from '@assistant-ui/react'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { AssistantMessageParts } from '@/components/chat/assistant-message-parts'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { ALL_TOOLKIT, BUILDER_TOOLKIT, WORKFLOW_EDITOR_TOOLKIT } from '@/lib/chat/tool-ui-registry'
import { getChatPreset } from '@/components/chat/chat-presets'

interface SourceMessage {
  readonly writeFailure?: string
  readonly errorFlag?: boolean | string
  readonly id: string
  readonly toolName: string
  readonly args?: Record<string, string | (null | Record<string, string>)[]>
  readonly result?: string
}

function convertMessage(message: SourceMessage): ThreadMessageLike {
  return {
    id: message.id,
    role: 'assistant',
    content: [
      {
        type: 'tool-call',
        toolCallId: `call-${message.id}`,
        toolName: message.toolName,
        args:
          message.args ?? (message.toolName === 'write_todos' ? { todos: [] } : { input: 'value' }),
        ...(message.errorFlag === undefined
          ? {}
          : {
              isError: false,
              providerMetadata: {
                agui: {
                  messageMetadata: {
                    moldy: {
                      isError: message.errorFlag,
                      ...(message.writeFailure && { writeFailure: message.writeFailure }),
                    },
                  },
                },
              },
            }),
        ...(message.args ? {} : { result: message.result ?? 'done' }),
      },
    ],
  }
}

function AssistantMessage() {
  return (
    <MessagePrimitive.Root>
      <AssistantMessageParts />
    </MessagePrimitive.Root>
  )
}

function Harness({
  toolName,
  toolkit,
  result,
  args,
  errorFlag,
  writeFailure,
}: {
  readonly writeFailure?: string
  readonly errorFlag?: SourceMessage['errorFlag']
  readonly toolName: string
  readonly toolkit: Toolkit
  readonly args?: Record<string, string | (null | Record<string, string>)[]>
  readonly result?: string
}) {
  const runtime = useExternalStoreRuntime<SourceMessage>({
    messages: [{ id: 'message-1', toolName, result, args, errorFlag, writeFailure }],
    isRunning: Boolean(args),
    onNew: async () => {},
    convertMessage,
  })
  const config = AuiConfig({ tools: Tools({ toolkit }) })

  return (
    <AssistantRuntimeProvider runtime={runtime} config={config}>
      <ThreadPrimitive.Root>
        <ThreadPrimitive.Viewport>
          <ThreadPrimitive.Messages components={{ AssistantMessage, UserMessage: () => null }} />
        </ThreadPrimitive.Viewport>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  )
}

describe('assistant-ui toolkit registration', () => {
  it.each([
    ['disconnected', '응답 전에 연결이 끊김'],
    ['timeout', '응답 시간 초과'],
    ['unconfirmed', '실행 실패'],
  ] as const)('shows the check-first notice without opening the result for %s', (reason, label) => {
    const notice = '요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요.'
    render(
      <Harness
        toolName="submit_application"
        toolkit={ALL_TOOLKIT}
        errorFlag
        writeFailure={reason}
        result={notice}
      />,
    )
    expect(screen.getByText(label)).toBeVisible()
    expect(screen.getByText(notice)).toBeVisible()
    expect(screen.queryByText('완료')).not.toBeInTheDocument()
  })

  it.each([
    'moldy_save_private_draft',
    'moldy_propose_work',
    'task',
    'ask_user',
    'tavily_search',
    'workflow_report',
    'propose_memory',
    'save_user_memory',
    'search_memory',
    'write_file',
  ])('shows that a refused %s did not run, in place of its own card', async (toolName) => {
    render(
      <Harness
        toolName={toolName}
        toolkit={ALL_TOOLKIT}
        errorFlag
        writeFailure="not_started"
        result="이번 답변에서는 쓸 수 없는 도구라 실행하지 않았습니다."
      />,
    )
    await userEvent.click(screen.getByText('실행 안 함'))
    expect(screen.getByText('이번 답변에서는 쓸 수 없는 도구라 실행하지 않았어요.')).toBeVisible()
    for (const claim of ['완료', '실행 실패', '결과 미확인'])
      expect(screen.queryByText(claim)).not.toBeInTheDocument()
  })

  it.each([
    [true, undefined],
    [true, 'private-detail'],
    [false, 'timeout'],
    ['true', 'timeout'],
  ] as const)('keeps untrusted tool text out of the status for %s / %s', (flag, reason) => {
    const notice = '요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요.'
    render(
      <Harness
        toolName="submit_application"
        toolkit={ALL_TOOLKIT}
        errorFlag={flag}
        writeFailure={reason}
        result={notice}
      />,
    )
    expect(screen.queryByText(notice)).not.toBeInTheDocument()
  })

  it.each([
    [true, '', '실행 실패'],
    [false, '', '완료'],
    ['true', '', '완료'],
    [undefined, '도구 실행에 실패했습니다.', '실행 실패'],
  ] as const)(
    'shows only the public status for skill result %s / %s',
    async (flag, result, text) => {
      render(
        <Harness
          toolName="execute_in_skill"
          toolkit={ALL_TOOLKIT}
          errorFlag={flag}
          result={result}
        />,
      )
      expect(await screen.findByText(text)).toBeVisible()
      expect(screen.queryByText(text === '완료' ? '실행 실패' : '완료')).toBeNull()
      expect(screen.queryByText('도구 실행에 실패했습니다.')).toBeNull()
    },
  )

  it.each(['read_file', 'write_file', 'edit_file', 'web_search', 'unknown_backend_tool'])(
    'keeps an empty protected error distinct from success for %s',
    async (toolName) => {
      const view = render(<Harness toolName={toolName} toolkit={ALL_TOOLKIT} result="" errorFlag />)
      await waitFor(() =>
        expect(view.container.querySelector('.text-status-danger')).not.toBeNull(),
      )
      expect(view.container.querySelector('.text-status-success')).toBeNull()
    },
  )

  it('renders a registered Moldy tool through the real Tools resource', async () => {
    render(<Harness toolName="write_todos" toolkit={ALL_TOOLKIT} />)

    await waitFor(() => expect(screen.getByText('Plan')).toBeInTheDocument())
    expect(screen.queryByText('write_todos')).not.toBeInTheDocument()
  })

  it('renders the responding research provider and every original source from a saved tool result', async () => {
    const results = Array.from({ length: 6 }, (_, i) => ({
      title: i === 0 ? '' : `Article ${i + 1}`,
      url: `https://publisher.example/papers/${i + 1}?lang=ko#summary`,
      provider: 'searxng',
      published_date: '2026-11-24T00:00:00+00:00',
    }))
    render(
      <Harness
        toolName="research_search"
        toolkit={ALL_TOOLKIT}
        result={JSON.stringify({ query: 'AI', provider: 'searxng', results })}
      />,
    )
    expect(await screen.findByText('SearXNG · 6건')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: results[0].url })).toHaveAttribute(
      'href',
      results[0].url,
    )
    expect(screen.getByRole('link', { name: 'Article 6' })).toHaveAttribute('href', results[5].url)
    expect(screen.getAllByText(/발행일.*2026/)).toHaveLength(6)
  })

  it('restores a failed research call even when its old tool message has no error flag', async () => {
    const error = 'Research search is temporarily unavailable. Retry later.'
    render(<Harness toolName="research_search" toolkit={ALL_TOOLKIT} result={error} />)
    expect(
      await screen.findByText('지금은 검색할 수 없습니다. 잠시 후 다시 시도해 주세요.'),
    ).toBeVisible()
    expect(screen.queryByText(error)).not.toBeInTheDocument()
    expect(screen.queryByText('1건')).not.toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('keeps the responding provider for a successful search with no sources', async () => {
    const result = JSON.stringify({ provider: 'tavily', results: [] })
    render(<Harness toolName="research_search" toolkit={ALL_TOOLKIT} result={result} />)
    expect(await screen.findByText('Tavily · 0건')).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('renders an unknown tool through the Moldy grouped-parts fallback', async () => {
    const store = createStore()
    const view = render(
      <Provider store={store}>
        <Harness toolName="unknown_backend_tool" toolkit={ALL_TOOLKIT} />
      </Provider>,
    )

    await waitFor(() => expect(screen.getByText('도구 실행')).toBeInTheDocument())
    expect(screen.queryByText('unknown_backend_tool')).toBeNull()
    view.getByRole('button', { name: '패널에서 열기' }).click()
    expect(store.get(chatRightRailAtom)).toMatchObject({
      mode: 'tool-result',
      toolResult: {
        toolCallId: 'call-message-1',
        toolName: 'unknown_backend_tool',
      },
    })
  })

  it('keeps approval renderers in main chat and AssistantPanel policy', () => {
    expect(ALL_TOOLKIT.ask_user?.render).toBeTypeOf('function')
    expect(ALL_TOOLKIT.request_approval?.render).toBeTypeOf('function')
  })

  it('uses the conversation approval and authentication cards in settings test chat', () => {
    expect(getChatPreset('settingsTest').toolkit).toBe(ALL_TOOLKIT)
    expect(ALL_TOOLKIT.moldy_auth_required?.render).toBeTypeOf('function')
  })

  it('keeps builder controls and approvals in the builder policy', () => {
    expect(BUILDER_TOOLKIT.ask_user?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.phase_timeline?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.recommendation_approval?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.prompt_approval?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.image_choice?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.image_approval?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.avatar_proposal?.render).toBeTypeOf('function')
    expect(BUILDER_TOOLKIT.draft_approval?.render).toBeTypeOf('function')
  })
})

const registeredTools = { ...ALL_TOOLKIT, ...BUILDER_TOOLKIT, ...WORKFLOW_EDITOR_TOOLKIT }
it.each(Object.keys(registeredTools))(
  'renders %s while its arguments are still streaming',
  (toolName) => {
    for (const fragment of ['[', [null, {}]]) {
      const args = { todos: fragment, items: fragment, questions: fragment, options: fragment }
      const view = render(<Harness toolName={toolName} toolkit={registeredTools} args={args} />)
      view.unmount()
    }
  },
)
