import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AIMessage, HumanMessage } from '@langchain/core/messages'
import { createStore, Provider } from 'jotai'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useMoldyLangGraphStream } from '../use-moldy-langgraph-stream'
import { dispatchMoldyBranchSwitched } from '../branch-switch-events'
import {
  stickyConvertedMessagesByConversation,
  stickyMessagesByConversation,
} from '../stream-message-foundation'
import type {
  AppendMessage,
  AttachmentAdapter,
  CompleteAttachment,
  PendingAttachment,
} from '@assistant-ui/react'
import { conversationRunKeys } from '@/lib/hooks/use-conversation-runs'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import { conversationRuntimeStatusAtom } from '@/lib/stores/chat-navigator-store'
import type { ConversationRun } from '@/lib/types'

type JotaiStore = ReturnType<typeof createStore>

interface MockInterrupt {
  id: string
  value: unknown
}

interface MockThreadInterrupt {
  interruptId: string
  namespace: string[]
  payload: unknown
}

interface MockThread {
  interrupts: MockThreadInterrupt[]
  subscribe: ReturnType<typeof vi.fn>
  values: AsyncIterable<unknown>
}

interface MockStream {
  messages: unknown[]
  values: { messages: unknown[] }
  interrupts: MockInterrupt[]
  isLoading: boolean
  submit: ReturnType<typeof vi.fn>
  respond: ReturnType<typeof vi.fn>
  respondAll: ReturnType<typeof vi.fn>
  stop: ReturnType<typeof vi.fn>
  disconnect: ReturnType<typeof vi.fn>
  getThread: ReturnType<typeof vi.fn>
}

interface MockUseStreamOptions {
  transport: unknown
  threadId: string
  onCreated?: (run: { runId: string }) => void
  onCompleted?: () => void
}

interface MockTransport {
  kind: 'transport'
  conversationId: string
  onState?: (state: unknown) => void
  setStateHydrationListener: ReturnType<typeof vi.fn>
  setRunStartAcceptedListener: ReturnType<typeof vi.fn>
  readState: ReturnType<typeof vi.fn>
  submitQueuedInput: ReturnType<typeof vi.fn>
  retryFailedInput: ReturnType<typeof vi.fn>
}

const mocks = vi.hoisted(() => {
  const STREAM_CONTROLLER = Symbol('STREAM_CONTROLLER')
  const metadataStore = {
    subscribe: vi.fn(() => () => {}),
    getSnapshot: vi.fn(() => new Map()),
  }
  const stream = {
    messages: [],
    values: { messages: [] },
    interrupts: [],
    isLoading: false,
    submit: vi.fn(),
    respond: vi.fn(),
    respondAll: vi.fn(),
    stop: vi.fn(),
    disconnect: vi.fn(),
    getThread: vi.fn(),
    [STREAM_CONTROLLER]: { messageMetadataStore: metadataStore },
  } as MockStream & {
    [STREAM_CONTROLLER]: { messageMetadataStore: typeof metadataStore }
  }
  const lifecycleSubscription = { unsubscribe: vi.fn() }
  const thread: MockThread = {
    interrupts: [] as MockThreadInterrupt[],
    subscribe: vi.fn(async () => lifecycleSubscription),
    values: { async *[Symbol.asyncIterator]() {} },
  }
  stream.getThread.mockReturnValue(thread)
  return {
    STREAM_CONTROLLER,
    lifecycleSubscription,
    metadataStore,
    stream,
    thread,
    createMoldyAgentTransport: vi.fn((conversationId: string) => {
      const setStateHydrationListener = vi.fn()
      const transport = {
        kind: 'transport' as const,
        conversationId,
        onState: undefined as ((state: unknown) => void) | undefined,
        setStateHydrationListener,
        setRunStartAcceptedListener: vi.fn(),
        readState: vi.fn(async () => null),
        submitQueuedInput: vi.fn(),
        retryFailedInput: vi.fn(),
      } satisfies MockTransport
      setStateHydrationListener.mockImplementation((listener?: (state: unknown) => void) => {
        transport.onState = listener
      })
      return transport
    }),
    useStream: vi.fn((options: MockUseStreamOptions) => {
      void options
      return stream
    }),
    useChannel: vi.fn(() => []),
    useChannelEffect: vi.fn(),
    useExternalMessageConverter: vi.fn((options: { messages: readonly unknown[] }) => {
      void options
      return [{ id: 'converted' }] as { id: string; role?: string; content?: unknown }[]
    }),
    useExternalStoreRuntime: vi.fn((options: unknown) => ({ kind: 'runtime', options })),
    convertLangChainBaseMessage: vi.fn(),
    apiFetch: vi.fn(),
  }
})

vi.mock('../moldy-agent-transport', () => ({
  createMoldyAgentTransport: mocks.createMoldyAgentTransport,
}))

vi.mock('@langchain/react', () => ({
  STREAM_CONTROLLER: mocks.STREAM_CONTROLLER,
  useChannel: mocks.useChannel,
  useChannelEffect: mocks.useChannelEffect,
  useStream: mocks.useStream,
}))

vi.mock('@assistant-ui/react', () => ({
  useExternalMessageConverter: mocks.useExternalMessageConverter,
  useExternalStoreRuntime: mocks.useExternalStoreRuntime,
}))

vi.mock('@assistant-ui/react-langchain', () => ({
  convertLangChainBaseMessage: mocks.convertLangChainBaseMessage,
}))

vi.mock('@/lib/api/client', () => ({
  apiFetch: mocks.apiFetch,
}))

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
}))

vi.mock('sonner', () => ({
  toast: {
    info: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

function createQueryWrapper(
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  store: JotaiStore = createStore(),
) {
  return function QueryWrapper({ children }: { children: ReactNode }) {
    return (
      <Provider store={store}>
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      </Provider>
    )
  }
}

function mockRunResponses(...responses: readonly unknown[]): void {
  const pending = [...responses]
  mocks.apiFetch.mockImplementation(async (path: string) =>
    path.endsWith('/run-inputs') ? { queue_paused: false, items: [] } : pending.shift(),
  )
}

describe('useMoldyLangGraphStream', () => {
  beforeEach(() => {
    stickyMessagesByConversation.clear()
    stickyConvertedMessagesByConversation.clear()
    mocks.stream.messages = []
    mocks.stream.values = { messages: [] }
    mocks.stream.interrupts = []
    mocks.stream.isLoading = false
    mocks.stream.submit.mockReset()
    mocks.stream.respond.mockClear()
    mocks.stream.respondAll.mockClear()
    mocks.stream.stop.mockClear()
    mocks.stream.disconnect.mockClear()
    mocks.stream.getThread.mockClear()
    mocks.stream.getThread.mockReturnValue(mocks.thread)
    mocks.thread.interrupts = []
    mocks.thread.values = { async *[Symbol.asyncIterator]() {} }
    mocks.thread.subscribe.mockClear()
    mocks.thread.subscribe.mockResolvedValue(mocks.lifecycleSubscription)
    mocks.lifecycleSubscription.unsubscribe.mockClear()
    mocks.metadataStore.getSnapshot.mockReturnValue(new Map())
    mocks.createMoldyAgentTransport.mockClear()
    mocks.useStream.mockImplementation(() => mocks.stream)
    mocks.useChannelEffect.mockClear()
    mocks.useExternalMessageConverter.mockClear()
    mocks.useExternalStoreRuntime.mockClear()
    mocks.apiFetch.mockReset()
    mocks.apiFetch.mockResolvedValue({ metadata: {}, values: { messages: [] } })
  })

  it('creates one LangChain stream and bridges it into assistant-ui', () => {
    const feedbackAdapter = { submit: vi.fn() }
    const attachmentAdapter: AttachmentAdapter = {
      accept: 'image/*',
      add: vi.fn(
        async (state: { file: File }): Promise<PendingAttachment> => ({
          id: 'pending-attachment',
          type: 'file',
          name: state.file.name,
          contentType: state.file.type,
          file: state.file,
          status: { type: 'requires-action', reason: 'composer-send' },
        }),
      ),
      send: vi.fn(
        async (attachment): Promise<CompleteAttachment> => ({
          ...attachment,
          status: { type: 'complete' },
        }),
      ),
      remove: vi.fn(async () => {}),
    }

    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-1',
          conversationId: 'conversation-1',
          feedbackAdapter,
          attachmentAdapter,
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.createMoldyAgentTransport).toHaveBeenCalledWith('conversation-1', 'agent-1', {
      onReconnectStateChange: expect.any(Function),
    })
    expect(mocks.useStream).toHaveBeenCalledWith(
      expect.objectContaining({
        transport: expect.objectContaining({
          kind: 'transport',
          conversationId: 'conversation-1',
        }),
        threadId: 'conversation-1',
      }),
    )
    expect(mocks.useExternalStoreRuntime).toHaveBeenCalledWith(
      expect.objectContaining({
        messages: [{ id: 'converted' }],
        isRunning: false,
        adapters: {
          feedback: feedbackAdapter,
          attachments: attachmentAdapter,
        },
      }),
    )
    expect(result.current.stream).toBe(mocks.stream)
    expect(result.current.activities).toEqual([])
    expect(result.current.approvalRunId).toBeNull()
    expect(result.current.deepAgentsState).toEqual({ todos: [], files: [] })
    expect(result.current.assistantRuntime).toEqual(expect.objectContaining({ kind: 'runtime' }))
    expect(Object.keys(result.current).toSorted()).toEqual([
      'activities',
      'approvalRunId',
      'assistantRuntime',
      'canRespondTo',
      'deepAgentsState',
      'messageQueue',
      'onResumeDecisions',
      'registerDecision',
      'retryFailedInput',
      'runtimeIsRunning',
      'sendMessage',
      'stream',
      'threadRunNotice',
    ])
    expect(result.current).toEqual(
      expect.objectContaining({
        stream: mocks.stream,
        assistantRuntime: expect.objectContaining({ kind: 'runtime' }),
        activities: [],
        deepAgentsState: { todos: [], files: [] },
        sendMessage: expect.any(Function),
        onResumeDecisions: expect.any(Function),
        registerDecision: expect.any(Function),
        threadRunNotice: null,
      }),
    )
  })

  it('defers transport state hydration emitted during initial render until after mount', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    mocks.useStream.mockImplementationOnce((options: MockUseStreamOptions) => {
      const transport = options.transport as MockTransport
      setTimeout(() => {
        transport.onState?.({
          metadata: {
            latest_run: { id: 'run-render-hydration', status: 'stale' },
          },
        })
      }, 0)
      return mocks.stream
    })

    try {
      renderHook(
        () =>
          useMoldyLangGraphStream({
            agentId: 'agent-hydrate-render',
            conversationId: 'conversation-hydrate-render',
          }),
        { wrapper: createQueryWrapper() },
      )

      await waitFor(() => {
        const options = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
          messages: readonly { id?: string; content?: unknown }[]
        }
        expect(options.messages).toEqual([
          expect.objectContaining({
            id: 'moldy-stale-run-render-hydration',
            content: 'stale',
          }),
        ])
      })

      expect(
        consoleError.mock.calls.some((call) =>
          call.some(
            (item) =>
              typeof item === 'string' &&
              item.includes(
                "Can't perform a React state update on a component that hasn't mounted yet",
              ),
          ),
        ),
      ).toBe(false)
    } finally {
      consoleError.mockRestore()
    }
  })

  it('restores a canceled notice from the durable latest run after remount', () => {
    const runId = '11111111-1111-4111-8111-111111111111'

    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-canceled',
          conversationId: 'conversation-canceled',
          serverLatestRun: {
            id: runId,
            status: 'canceled',
            error_message: null,
          } as ConversationRun,
        }),
      { wrapper: createQueryWrapper() },
    )

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly { id?: string; content?: unknown }[] }
      | undefined
    expect(converterOptions?.messages).toEqual([
      expect.objectContaining({ id: `moldy-canceled-${runId}`, content: 'canceled' }),
    ])
    expect(result.current.threadRunNotice).toEqual({ id: runId, status: 'canceled' })
  })

  it('promotes the matching durable terminal over an in-memory canceling notice', async () => {
    const runId = '22222222-2222-4222-8222-222222222222'
    const { result, rerender } = renderHook(
      ({ latestRun }: { latestRun: ConversationRun | null }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-canceling',
          conversationId: 'conversation-canceling',
          serverLatestRun: latestRun,
        }),
      {
        initialProps: { latestRun: null as ConversationRun | null },
        wrapper: createQueryWrapper(),
      },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined

    act(() => {
      transport?.onState?.({
        metadata: { latest_run: { id: runId, status: 'canceling' } },
      })
    })
    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({ id: runId, status: 'canceling' })
    })

    rerender({
      latestRun: {
        id: runId,
        status: 'canceled',
        error_message: null,
      } as ConversationRun,
    })

    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({ id: runId, status: 'canceled' })
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string }[]; isRunning: boolean }
        | undefined
      expect(converterOptions?.isRunning).toBe(false)
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([expect.objectContaining({ id: `moldy-canceled-${runId}` })]),
      )
    })
  })

  it('shows only the terminal run correlated to an unpersisted pending submit', async () => {
    const previousRunId = '33333333-3333-4333-8333-333333333333'
    const acceptedRunId = '44444444-4444-4444-8444-444444444444'
    const { result, rerender } = renderHook(
      ({ latestRun }: { latestRun: ConversationRun | null }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-pending-cancel',
          conversationId: 'conversation-pending-cancel',
          serverLatestRun: latestRun,
        }),
      {
        initialProps: { latestRun: null as ConversationRun | null },
        wrapper: createQueryWrapper(),
      },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }

    await act(async () => {
      await runtimeOptions.onNew({ content: [{ type: 'text', text: '빠르게 취소' }] })
    })
    const streamOptions = mocks.useStream.mock.calls.at(-1)?.[0] as MockUseStreamOptions
    act(() => streamOptions.onCreated?.({ runId: acceptedRunId }))

    rerender({
      latestRun: {
        id: previousRunId,
        status: 'canceled',
        error_message: null,
      } as ConversationRun,
    })
    expect(result.current.threadRunNotice).toBeNull()

    rerender({
      latestRun: {
        id: acceptedRunId,
        status: 'canceled',
        error_message: null,
      } as ConversationRun,
    })

    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({ id: acceptedRunId, status: 'canceled' })
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string }[] }
        | undefined
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({ id: `moldy-canceled-${acceptedRunId}` }),
        ]),
      )
    })
  })

  it('correlates an unpersisted pending submit from the durable run input preview', async () => {
    const runId = '55555555-5555-4555-8555-555555555555'
    const { result, rerender } = renderHook(
      ({ latestRun }: { latestRun: ConversationRun | null }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-preview-cancel',
          conversationId: 'conversation-preview-cancel',
          serverLatestRun: latestRun,
        }),
      {
        initialProps: { latestRun: null as ConversationRun | null },
        wrapper: createQueryWrapper(),
      },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }

    await act(async () => {
      await runtimeOptions.onNew({ content: [{ type: 'text', text: '미영속 취소 입력' }] })
    })
    rerender({
      latestRun: {
        id: runId,
        status: 'canceled',
        input_preview: '미영속 취소 입력',
        error_message: null,
      } as ConversationRun,
    })

    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({ id: runId, status: 'canceled' })
    })
  })

  it('keeps assistant-ui running while a submitted user turn is waiting for the first assistant token', () => {
    mocks.stream.isLoading = true
    mocks.useExternalMessageConverter.mockReturnValue([
      { id: 'pending-user', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
    ])

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-running',
          conversationId: 'conversation-running',
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.useExternalStoreRuntime).toHaveBeenCalledWith(
      expect.objectContaining({
        isRunning: true,
        messages: [
          { id: 'pending-user', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
        ],
      }),
    )
  })

  it('keeps a converted ask_user tool-call card when the same assistant message previously rendered as text only', () => {
    const assistantSourceTextOnly = new AIMessage({
      id: 'assistant-ask-user-cache',
      content: '네, 골라봐요!',
    })
    const assistantSourceWithToolCall = new AIMessage({
      id: 'assistant-ask-user-cache',
      content: '네, 골라봐요!',
      tool_calls: [
        {
          id: 'call_e2e_ask_user_fruit',
          name: 'ask_user',
          args: {
            approval_id: 'call_e2e_ask_user_fruit',
            hitl_interrupt_id: 'intr-ask-user',
            hitl_action_index: 0,
            hitl_total_actions: 1,
            allowed_decisions: ['respond'],
            mode: 'option_list',
            title: '입력이 필요합니다',
            question: '어떤 과일이 좋아요?',
            options: [{ id: 'apple', label: '🍎 사과' }],
          },
        },
      ],
    })
    const textOnlyAssistant = [
      {
        id: 'assistant-ask-user-cache',
        role: 'assistant',
        content: [{ type: 'text', text: '네, 골라봐요!' }],
      },
    ]
    const pendingAskUserAssistant = [
      {
        id: 'assistant-ask-user-cache',
        role: 'assistant',
        status: { type: 'requires-action', reason: 'tool-calls' },
        content: [
          { type: 'text', text: '네, 골라봐요!' },
          {
            type: 'tool-call',
            toolCallId: 'call_e2e_ask_user_fruit',
            toolName: 'ask_user',
            args: {
              approval_id: 'call_e2e_ask_user_fruit',
              hitl_interrupt_id: 'intr-ask-user',
              hitl_action_index: 0,
              hitl_total_actions: 1,
              allowed_decisions: ['respond'],
              mode: 'option_list',
              title: '입력이 필요합니다',
              question: '어떤 과일이 좋아요?',
              options: [{ id: 'apple', label: '🍎 사과' }],
            },
          },
        ],
      },
    ]
    mocks.useExternalMessageConverter
      .mockReturnValueOnce(textOnlyAssistant)
      .mockReturnValue(pendingAskUserAssistant)
    mocks.stream.messages = [assistantSourceTextOnly]

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-ask-user-cache',
          conversationId: 'conversation-ask-user-cache',
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({ messages: textOnlyAssistant }),
    )

    mocks.stream.messages = [assistantSourceWithToolCall]
    rerender()

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: [
          expect.objectContaining({
            id: 'assistant-ask-user-cache',
            status: { type: 'requires-action', reason: 'tool-calls' },
            content: expect.arrayContaining([
              expect.objectContaining({
                type: 'tool-call',
                toolCallId: 'call_e2e_ask_user_fruit',
                toolName: 'ask_user',
              }),
            ]),
          }),
        ],
      }),
    )
  })

  it('renders terminal stale state from LangGraph hydration as a localized assistant notice', async () => {
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-stale',
          conversationId: 'conversation-stale',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as {
      onState?: (state: unknown) => void
    }
    await act(async () => {
      transport.onState?.({
        metadata: {
          latest_run: { id: 'run-stale', status: 'stale' },
        },
      })
    })

    await waitFor(() => {
      const options = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
        messages: readonly { id?: string; content?: unknown }[]
      }
      expect(options.messages).toEqual([
        expect.objectContaining({
          id: 'moldy-stale-run-stale',
          content: 'stale',
        }),
      ])
    })
  })

  it('submits new assistant-ui messages through the same LangChain stream', async () => {
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
      onCancel: () => Promise<void>
    }
    await runtimeOptions.onNew({ content: [{ type: 'text', text: 'hello' }] })
    await runtimeOptions.onCancel()

    expect(mocks.stream.submit).toHaveBeenCalledWith({
      messages: [expect.objectContaining({ content: 'hello' })],
    })
    expect(mocks.stream.stop).toHaveBeenCalled()
  })

  it('starts post-run hydration polling when a run completes normally', async () => {
    mocks.stream.isLoading = false
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hydrate',
          conversationId: 'conversation-hydrate',
        }),
      { wrapper: createQueryWrapper() },
    )
    // Flush the mount microtask that resets wasLoadingRef, then enter a run.
    await act(async () => {})
    mocks.stream.isLoading = true
    rerender()
    await act(async () => {})
    mocks.apiFetch.mockClear()
    // Run completes (no cancel) -> hydration polling should query thread state.
    mocks.stream.isLoading = false
    rerender()
    await waitFor(() => {
      expect(mocks.apiFetch.mock.calls.some(([path]) => String(path).endsWith('/state'))).toBe(true)
    })
  })

  it('keeps the composer runtime idle while post-run hydration is pending (M8-1)', async () => {
    // 런 종료 직후 서버 상태 하이드레이션(최대 10s 폴링)이 도는 동안에도
    // assistant-ui 런타임 isRunning은 false여야 한다 — true면 컴포저 Enter가
    // 하이드레이션 창에서 조용히 드롭된다(전송 버튼은 auto-wait로만 통과).
    mocks.apiFetch.mockImplementation((path: unknown) =>
      String(path).endsWith('/state')
        ? new Promise(() => {}) // 하이드레이션 pending 고정
        : Promise.resolve({ metadata: {}, values: { messages: [] } }),
    )
    mocks.stream.isLoading = false
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hydrate-idle',
          conversationId: 'conversation-hydrate-idle',
        }),
      { wrapper: createQueryWrapper() },
    )
    await act(async () => {})
    mocks.stream.isLoading = true
    rerender()
    await act(async () => {})
    // Run completes -> hydration polling starts and stays pending.
    mocks.stream.isLoading = false
    rerender()
    await waitFor(() => {
      expect(mocks.apiFetch.mock.calls.some(([path]) => String(path).endsWith('/state'))).toBe(true)
    })
    await act(async () => {})

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      isRunning: boolean
    }
    expect(runtimeOptions.isRunning).toBe(false)
  })

  it('onNew cancels in-flight post-run hydration polling (R1)', async () => {
    // 하이드레이션 창에서 새 메시지를 보내면 직전 런의 in-flight 폴은 즉시
    // 종료되어야 한다 — 살아 있으면 늦게 resolve된 stale 서버 스냅샷이
    // replaceMessages로 재주입되어 낙관 사용자 버블과 중복 렌더된다.
    let resolveState: (value: unknown) => void = () => {}
    const stateCalls = () =>
      mocks.apiFetch.mock.calls.filter(([path]) => String(path).endsWith('/state')).length
    mocks.apiFetch.mockImplementation((path: unknown) => {
      if (String(path).endsWith('/state')) {
        return new Promise((resolve) => {
          resolveState = resolve
        })
      }
      return Promise.resolve({ metadata: {}, values: { messages: [] } })
    })
    mocks.stream.isLoading = false
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hydrate-new',
          conversationId: 'conversation-hydrate-new',
        }),
      { wrapper: createQueryWrapper() },
    )
    await act(async () => {})
    mocks.stream.isLoading = true
    // 스트림에 assistant 메시지를 남겨 하이드레이션 준비 판정이 재시도를 타게 한다.
    mocks.stream.messages = [new AIMessage({ id: 'assistant-live-1', content: '응답' })]
    rerender()
    await act(async () => {})
    mocks.stream.isLoading = false
    rerender()
    await waitFor(() => expect(stateCalls()).toBe(1))

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    await act(async () => {
      await runtimeOptions.onNew({ content: [{ type: 'text', text: '다음 질문' }] })
    })
    // 늦게 도착한 폴 응답은 드롭 — 재시도 폴링(150ms 간격)이 없어야 한다.
    await act(async () => {
      resolveState({ metadata: {}, values: { messages: [] } })
    })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 350))
    })
    expect(stateCalls()).toBe(1)
  })

  it('does not start post-run hydration polling when the user cancels the run', async () => {
    mocks.stream.isLoading = false
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )
    await act(async () => {})
    mocks.stream.isLoading = true
    rerender()
    await act(async () => {})

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }
    mocks.apiFetch.mockClear()
    // Cancel: stop the stream, which flips isLoading false on the next render.
    await act(async () => {
      const cancelled = runtimeOptions.onCancel()
      mocks.stream.isLoading = false
      rerender()
      await cancelled
    })
    // Give any (incorrectly scheduled) hydration microtask/poll a chance to run.
    await act(async () => {})
    await act(async () => {})

    expect(mocks.apiFetch.mock.calls.some(([path]) => String(path).endsWith('/state'))).toBe(false)
  })

  it('runs the before-submit callback before submitting new assistant-ui messages', async () => {
    const callOrder: string[] = []
    const onBeforeSubmit = vi.fn(() => {
      callOrder.push('before')
    })
    mocks.stream.submit.mockImplementationOnce(async () => {
      callOrder.push('submit')
    })

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
          onBeforeSubmit,
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    await runtimeOptions.onNew({ content: [{ type: 'text', text: 'hello' }] })

    expect(onBeforeSubmit).toHaveBeenCalledOnce()
    expect(callOrder).toEqual(['before', 'submit'])
  })

  it('does not run the before-submit callback for blank assistant-ui messages', async () => {
    const onBeforeSubmit = vi.fn()

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
          onBeforeSubmit,
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    await act(async () => {
      await runtimeOptions.onNew({ content: [{ type: 'text', text: '   ' }] })
    })

    expect(onBeforeSubmit).not.toHaveBeenCalled()
  })

  it('keeps a submitted user message visible until the stream echoes it', async () => {
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    await act(async () => {
      await runtimeOptions.onNew({ content: [{ type: 'text', text: '사과를 골라줘' }] })
    })

    await waitFor(() => {
      const sawPendingUser = mocks.useExternalMessageConverter.mock.calls.some(([options]) => {
        const messages = (options as { messages?: readonly unknown[] }).messages ?? []
        return messages.some(
          (message) => HumanMessage.isInstance(message) && message.content === '사과를 골라줘',
        )
      })
      expect(sawPendingUser).toBe(true)
    })
  })

  it('keeps the latest same-content pending submit when an earlier attempt fails', async () => {
    let rejectFirst: ((reason: Error) => void) | undefined
    mocks.stream.submit
      .mockImplementationOnce(
        () =>
          new Promise((_resolve, reject) => {
            rejectFirst = reject
          }),
      )
      .mockImplementationOnce(() => new Promise(() => {}))

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-submit-cas',
          conversationId: 'conversation-submit-cas',
        }),
      { wrapper: createQueryWrapper() },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    const message = { content: [{ type: 'text', text: '같은 질문' }] }
    const first = runtimeOptions.onNew(message)
    void runtimeOptions.onNew(message)

    await act(async () => {
      rejectFirst?.(new Error('first submit failed'))
      await expect(first).rejects.toThrow('first submit failed')
    })

    await waitFor(() => {
      const latest = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages?: readonly unknown[] }
        | undefined
      expect(
        latest?.messages?.some(
          (item) => HumanMessage.isInstance(item) && item.content === '같은 질문',
        ),
      ).toBe(true)
    })
  })

  it('clears a failed submit from its original conversation after an A-B-A switch', async () => {
    let rejectSubmit: ((reason: Error) => void) | undefined
    mocks.stream.submit.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectSubmit = reject
        }),
    )
    const { rerender } = renderHook(
      ({ conversationId }: { conversationId: string }) =>
        useMoldyLangGraphStream({ agentId: 'agent-submit-switch', conversationId }),
      {
        initialProps: { conversationId: 'conversation-submit-a' },
        wrapper: createQueryWrapper(),
      },
    )
    const runtimeA = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onNew: (message: { content: { type: string; text: string }[] }) => Promise<void>
    }
    const submit = runtimeA.onNew({ content: [{ type: 'text', text: 'A pending' }] })

    rerender({ conversationId: 'conversation-submit-b' })
    await act(async () => {
      rejectSubmit?.(new Error('A submit failed'))
      await expect(submit).rejects.toThrow('A submit failed')
    })
    rerender({ conversationId: 'conversation-submit-a' })

    await waitFor(() => {
      const latest = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages?: readonly unknown[] }
        | undefined
      expect(
        latest?.messages?.some(
          (item) => HumanMessage.isInstance(item) && item.content === 'A pending',
        ),
      ).toBe(false)
    })
  })

  it('passes ordinary run acceptance to the official LangGraph stream callback', () => {
    const onRunStartAccepted = vi.fn()

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
          onRunStartAccepted,
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.createMoldyAgentTransport).toHaveBeenCalledWith('conversation-2', 'agent-2', {
      onReconnectStateChange: expect.any(Function),
    })
    const streamOptions = mocks.useStream.mock.calls.at(-1)?.[0] as MockUseStreamOptions | undefined
    expect(streamOptions?.onCreated).toEqual(expect.any(Function))
    streamOptions?.onCreated?.({ runId: 'run-2' })
    streamOptions?.onCreated?.({ runId: 'run-2' })
    expect(onRunStartAccepted).toHaveBeenCalledOnce()
  })

  it('projects busy lifecycle for a directly accepted run while the server stream is active', async () => {
    let releaseTerminal!: () => void
    const terminalGate = new Promise<void>((resolve) => {
      releaseTerminal = resolve
    })
    const subscription = {
      unsubscribe: vi.fn(async () => {}),
      async *[Symbol.asyncIterator]() {
        yield {
          type: 'event',
          event_id: 'run-direct:lifecycle:running',
          seq: 1,
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'running' } },
        }
        await terminalGate
        yield {
          type: 'event',
          event_id: 'run-direct:lifecycle:completed',
          seq: 2,
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'completed' } },
        }
      },
    }
    mocks.thread.subscribe.mockResolvedValueOnce(subscription)

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-direct',
          conversationId: 'conversation-direct',
        }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    act(() => listener?.('run-direct'))

    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(true)
    })
    releaseTerminal()
    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(false)
    })
  })

  it('attaches the v3 projection to a directly claimed queue run without duplicate acceptance', async () => {
    const onRunStartAccepted = vi.fn()
    let releaseClaimedTerminal!: () => void
    const claimedTerminalGate = new Promise<void>((resolve) => {
      releaseClaimedTerminal = resolve
    })
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
    mocks.stream.isLoading = true
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-queue-claim',
          conversationId: 'conversation-queue-claim',
          onRunStartAccepted,
        }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    const claimedRunSubscription = {
      unsubscribe: vi.fn(async () => {}),
      async *[Symbol.asyncIterator]() {
        yield {
          type: 'event',
          event_id: 'run-queue-claim:protocol:00000001',
          seq: 1,
          method: 'values',
          params: {
            namespace: [],
            data: {
              messages: [
                { type: 'human', id: 'human-queue-claim', content: 'follow this claimed run' },
                { type: 'ai', id: 'ai-queue-claim', content: 'claimed response' },
              ],
            },
          },
        }
        await claimedTerminalGate
        yield {
          type: 'event',
          event_id: 'run-queue-claim:lifecycle:completed',
          seq: 2,
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'completed' } },
        }
      },
    }
    mocks.thread.subscribe.mockResolvedValueOnce(claimedRunSubscription)
    transport.submitQueuedInput.mockImplementation(async () => {
      const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]
      listener?.('run-queue-claim')
      return {
        inputId: 'input-queue-claim',
        inputStatus: 'claimed',
        revision: 1,
        position: 1,
        runId: 'run-queue-claim',
      }
    })
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      queue: { steer(message: AppendMessage): void }
    }

    await act(async () => {
      runtimeOptions.queue.steer({
        role: 'user',
        content: [{ type: 'text', text: 'follow this claimed run' }],
        attachments: [],
        createdAt: new Date('2026-09-06T00:00:00Z'),
        parentId: null,
        sourceId: null,
        runConfig: {},
        metadata: { custom: {} },
      })
      await transport.submitQueuedInput.mock.results[0]?.value
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
        messages: readonly { id?: string }[]
      }
      expect(converterOptions.messages.map((item) => item.id)).toEqual([
        'human-queue-claim',
        'ai-queue-claim',
      ])
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(true)
    })
    expect(transport.submitQueuedInput).toHaveBeenCalledOnce()
    expect(onRunStartAccepted).toHaveBeenCalledOnce()
    mocks.stream.isLoading = false
    rerender()
    releaseClaimedTerminal()
    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(false)
    })
  })

  it('hydrates final messages when a late claimed follow replays only its terminal lifecycle', async () => {
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-late-claim',
          conversationId: 'conversation-late-claim',
        }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    transport.readState.mockResolvedValue({
      values: {
        messages: [
          { type: 'human', id: 'human-late-claim', content: 'explicit steer message' },
          { type: 'ai', id: 'ai-late-claim', content: 'visible successor response' },
        ],
      },
      next: [],
    })
    mocks.thread.subscribe.mockResolvedValueOnce({
      unsubscribe: vi.fn(async () => {}),
      async *[Symbol.asyncIterator]() {
        yield {
          type: 'event',
          event_id: 'run-late-claim:lifecycle:completed',
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'completed' } },
        }
      },
    })
    const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    act(() => listener?.('run-late-claim'))

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
        messages: readonly { id?: string }[]
      }
      expect(converterOptions.messages.map((item) => item.id)).toEqual([
        'human-late-claim',
        'ai-late-claim',
      ])
    })
    expect(transport.readState).toHaveBeenCalledOnce()
    const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      isRunning: boolean
    }
    expect(currentRuntime.isRunning).toBe(false)
  })

  it.each(['pending', 'rejected'] as const)(
    'clears claimed busy state when the terminal state read is %s',
    async (readOutcome) => {
      mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
      renderHook(
        () =>
          useMoldyLangGraphStream({
            agentId: `agent-terminal-read-${readOutcome}`,
            conversationId: `conversation-terminal-read-${readOutcome}`,
          }),
        { wrapper: createQueryWrapper() },
      )
      const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
      transport.readState.mockImplementation(() =>
        readOutcome === 'pending'
          ? new Promise<never>(() => {})
          : Promise.reject(new Error('terminal state unavailable')),
      )
      mocks.thread.subscribe.mockResolvedValueOnce({
        unsubscribe: vi.fn(async () => {}),
        async *[Symbol.asyncIterator]() {
          yield {
            type: 'event',
            event_id: `run-terminal-read-${readOutcome}:lifecycle:completed`,
            method: 'lifecycle',
            params: { namespace: [], data: { event: 'completed' } },
          }
        },
      })
      const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

      act(() => listener?.(`run-terminal-read-${readOutcome}`))

      await waitFor(() => {
        const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
          isRunning: boolean
        }
        expect(currentRuntime.isRunning).toBe(false)
      })
      expect(transport.readState).toHaveBeenCalledOnce()
    },
  )

  it('does not read final state when a claimed subscription ends without an exact terminal', async () => {
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-claim-eof',
          conversationId: 'conversation-claim-eof',
        }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    mocks.thread.subscribe.mockResolvedValueOnce({
      unsubscribe: vi.fn(async () => {}),
      async *[Symbol.asyncIterator]() {},
    })
    const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    act(() => listener?.('run-claim-eof'))

    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(false)
    })
    expect(transport.readState).not.toHaveBeenCalled()
  })

  it('ignores a predecessor final-state read that resolves after a successor projects values', async () => {
    let resolvePredecessorState!: (state: unknown) => void
    const predecessorState = new Promise<unknown>((resolve) => {
      resolvePredecessorState = resolve
    })
    const successorOpen = new Promise<void>(() => {})
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
    const { unmount } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-claim-race',
          conversationId: 'conversation-claim-race',
        }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    transport.readState.mockReturnValueOnce(predecessorState)
    mocks.thread.subscribe
      .mockResolvedValueOnce({
        unsubscribe: vi.fn(async () => {}),
        async *[Symbol.asyncIterator]() {
          yield {
            type: 'event',
            event_id: 'run-predecessor:lifecycle:completed',
            method: 'lifecycle',
            params: { namespace: [], data: { event: 'completed' } },
          }
        },
      })
      .mockResolvedValueOnce({
        unsubscribe: vi.fn(async () => {}),
        async *[Symbol.asyncIterator]() {
          yield {
            type: 'event',
            event_id: 'run-successor:protocol:00000001',
            method: 'values',
            params: {
              namespace: [],
              data: {
                messages: [
                  { type: 'human', id: 'human-successor', content: 'new prompt' },
                  { type: 'ai', id: 'ai-successor', content: 'new response' },
                ],
              },
            },
          }
          await successorOpen
        },
      })
    const listener = transport.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    act(() => listener?.('run-predecessor'))
    await waitFor(() => expect(transport.readState).toHaveBeenCalledOnce())
    act(() => listener?.('run-successor'))
    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
        messages: readonly { id?: string }[]
      }
      expect(converterOptions.messages.map((item) => item.id)).toEqual([
        'human-successor',
        'ai-successor',
      ])
    })
    resolvePredecessorState({
      values: {
        messages: [
          { type: 'human', id: 'human-predecessor', content: 'old prompt' },
          { type: 'ai', id: 'ai-predecessor', content: 'old response' },
        ],
      },
    })
    await act(async () => {
      await predecessorState
    })

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as {
      messages: readonly { id?: string }[]
    }
    expect(converterOptions.messages.map((item) => item.id)).toEqual([
      'human-successor',
      'ai-successor',
    ])
    unmount()
  })

  it('keeps the LangGraph transport stable when only the run-start callback changes', async () => {
    const firstCallback = vi.fn()
    const secondCallback = vi.fn()

    const { rerender } = renderHook(
      ({ callback }: { callback: () => void }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-2',
          conversationId: 'conversation-2',
          onRunStartAccepted: callback,
        }),
      {
        initialProps: { callback: firstCallback },
        wrapper: createQueryWrapper(),
      },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results[0]?.value as
      | MockTransport
      | undefined
    await act(async () => {
      rerender({ callback: secondCallback })
    })

    expect(mocks.createMoldyAgentTransport).toHaveBeenCalledOnce()
    const listenerCall = transport?.setRunStartAcceptedListener.mock.calls
      .toReversed()
      .find((call): call is [() => void] => typeof call[0] === 'function')
    listenerCall?.[0]()
    expect(firstCallback).not.toHaveBeenCalled()
    expect(secondCallback).toHaveBeenCalledOnce()
    expect(mocks.thread.subscribe).not.toHaveBeenCalled()
    const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      isRunning: boolean
    }
    expect(currentRuntime.isRunning).toBe(false)
  })

  it('keeps the server queue controller stable when the public useStream snapshot identity changes', async () => {
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [] })
    mocks.useStream.mockImplementation(() => ({ ...mocks.stream }))
    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-stream-identity',
          conversationId: 'conversation-stream-identity',
        }),
      { wrapper: createQueryWrapper() },
    )
    await waitFor(() => expect(mocks.apiFetch).toHaveBeenCalledOnce())

    rerender()
    await act(async () => Promise.resolve())

    expect(mocks.apiFetch).toHaveBeenCalledOnce()
  })

  it('ignores an old conversation acceptance after a new conversation run starts', async () => {
    const acceptedA = vi.fn()
    const acceptedB = vi.fn()
    let releaseB!: () => void
    const terminalB = new Promise<void>((resolve) => {
      releaseB = resolve
    })
    const subscriptionB = {
      unsubscribe: vi.fn(async () => {}),
      async *[Symbol.asyncIterator]() {
        yield {
          type: 'event',
          event_id: 'run-b:lifecycle:running',
          seq: 1,
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'running' } },
        }
        await terminalB
        yield {
          type: 'event',
          event_id: 'run-b:lifecycle:completed',
          seq: 2,
          method: 'lifecycle',
          params: { namespace: [], data: { event: 'completed' } },
        }
      },
    }
    mocks.thread.subscribe.mockResolvedValueOnce(subscriptionB)

    const { rerender } = renderHook(
      ({ conversationId, onAccepted }: { conversationId: string; onAccepted: () => void }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-switch-accepted',
          conversationId,
          onRunStartAccepted: onAccepted,
        }),
      {
        initialProps: { conversationId: 'conversation-a', onAccepted: acceptedA },
        wrapper: createQueryWrapper(),
      },
    )
    const transportA = mocks.createMoldyAgentTransport.mock.results[0]?.value as MockTransport
    const listenerA = transportA.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    await act(async () => {
      rerender({ conversationId: 'conversation-b', onAccepted: acceptedB })
    })
    const transportB = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    const listenerB = transportB.setRunStartAcceptedListener.mock.calls.at(-1)?.[0]

    act(() => listenerB?.('run-b'))
    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(true)
    })

    act(() => listenerA?.('run-a-late'))

    expect(acceptedA).not.toHaveBeenCalled()
    expect(acceptedB).toHaveBeenCalledOnce()
    expect(mocks.thread.subscribe).toHaveBeenCalledOnce()
    expect(subscriptionB.unsubscribe).not.toHaveBeenCalled()

    releaseB()
    await waitFor(() => {
      const currentRuntime = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
        isRunning: boolean
      }
      expect(currentRuntime.isRunning).toBe(false)
    })
  })

  it('keeps the completed assistant message when SDK history briefly shrinks to a prefix', () => {
    const userMessage = new HumanMessage('hello')
    const assistantMessage = new AIMessage('complete response')
    mocks.stream.messages = [userMessage, assistantMessage]

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-sticky',
          conversationId: 'conversation-sticky',
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: [userMessage, assistantMessage],
      }),
    )

    mocks.stream.messages = [userMessage]
    rerender()

    expect(mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: [userMessage, assistantMessage],
      }),
    )
  })

  it('keeps cached converted history when assistant-ui conversion briefly shrinks during a new run', () => {
    const firstUser = new HumanMessage({ id: 'user-1', content: '안녕?' })
    const firstAssistant = new AIMessage({ id: 'assistant-1', content: '안녕하세요!' })
    const secondUser = new HumanMessage({ id: 'user-2', content: '반가워' })
    const secondAssistant = new AIMessage({ id: 'assistant-2', content: '반갑습니다!' })
    const readyMessages = [firstUser, firstAssistant, secondUser, secondAssistant]
    const readyConvertedMessages = [
      { id: 'user-1', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
      { id: 'assistant-1', role: 'assistant', content: [{ type: 'text', text: '안녕하세요!' }] },
      { id: 'user-2', role: 'user', content: [{ type: 'text', text: '반가워' }] },
      { id: 'assistant-2', role: 'assistant', content: [{ type: 'text', text: '반갑습니다!' }] },
    ]
    mocks.stream.messages = readyMessages
    mocks.useExternalMessageConverter.mockReturnValue(readyConvertedMessages)

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-converted-sticky',
          conversationId: 'conversation-converted-sticky',
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: readyConvertedMessages,
      }),
    )

    const thirdUser = new HumanMessage({ id: 'user-3', content: '바보야' })
    const optimisticConvertedMessages = [
      ...readyConvertedMessages,
      { id: 'user-3', role: 'user', content: [{ type: 'text', text: '바보야' }] },
    ]
    mocks.stream.isLoading = true
    mocks.stream.messages = [...readyMessages, thirdUser]
    mocks.useExternalMessageConverter.mockReturnValue(optimisticConvertedMessages)
    rerender()

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: optimisticConvertedMessages,
      }),
    )

    mocks.stream.messages = [firstUser, firstAssistant, secondUser]
    mocks.useExternalMessageConverter.mockReturnValue(readyConvertedMessages.slice(0, 3))
    rerender()

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: optimisticConvertedMessages,
      }),
    )
  })

  it('keeps visible user message text when a live stream briefly reports the same user id with empty content', () => {
    const firstUser = new HumanMessage({ id: 'stable-user-1', content: '안녕?' })
    const firstAssistant = new AIMessage({ id: 'stable-assistant-1', content: '안녕하세요!' })
    const secondUser = new HumanMessage({ id: 'stable-user-2', content: '반가워' })
    mocks.stream.messages = [firstUser, firstAssistant, secondUser]
    mocks.useExternalMessageConverter.mockReturnValue([
      { id: 'stable-user-1', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
      {
        id: 'stable-assistant-1',
        role: 'assistant',
        content: [{ type: 'text', text: '안녕하세요!' }],
      },
      { id: 'stable-user-2', role: 'user', content: [{ type: 'text', text: '반가워' }] },
    ])

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-user-text-sticky',
          conversationId: 'conversation-user-text-sticky',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transientBlankSecondUser = new HumanMessage({
      id: 'stable-user-2',
      content: '',
    })
    mocks.stream.isLoading = true
    mocks.stream.messages = [firstUser, firstAssistant, transientBlankSecondUser]
    mocks.useExternalMessageConverter.mockReturnValue([
      { id: 'stable-user-1', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
      {
        id: 'stable-assistant-1',
        role: 'assistant',
        content: [{ type: 'text', text: '안녕하세요!' }],
      },
      { id: 'stable-user-2', role: 'user', content: [{ type: 'text', text: '' }] },
    ])
    rerender()

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly { id?: string; content?: unknown }[] }
      | undefined
    expect(converterOptions?.messages).toEqual([
      expect.objectContaining({ id: 'stable-user-1', content: '안녕?' }),
      expect.objectContaining({ id: 'stable-assistant-1', content: '안녕하세요!' }),
      expect.objectContaining({ id: 'stable-user-2', content: '반가워' }),
    ])
  })

  it('keeps completed middle turns when SDK briefly reports an older prefix plus the newest user turn', () => {
    const firstUser = new HumanMessage({ id: 'middle-user-1', content: '안녕?' })
    const firstAssistant = new AIMessage({ id: 'middle-assistant-1', content: '안녕하세요!' })
    const secondUser = new HumanMessage({ id: 'middle-user-2', content: '반가워' })
    const secondAssistant = new AIMessage({ id: 'middle-assistant-2', content: '반갑습니다!' })
    const thirdUser = new HumanMessage({ id: 'middle-user-3', content: '바보야' })
    const readyMessages = [firstUser, firstAssistant, secondUser, secondAssistant]
    mocks.useExternalMessageConverter.mockImplementation(
      (options: { messages: readonly unknown[] }) =>
        (options.messages as readonly (HumanMessage | AIMessage)[]).map((message) => ({
          id: message.id as string,
          role: message._getType() === 'human' ? 'user' : 'assistant',
          content: [{ type: 'text', text: String(message.content) }],
        })),
    )
    mocks.stream.messages = readyMessages

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-middle-turn-sticky',
          conversationId: 'conversation-middle-turn-sticky',
        }),
      { wrapper: createQueryWrapper() },
    )

    mocks.stream.isLoading = true
    mocks.stream.messages = [...readyMessages, thirdUser]
    rerender()

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: [
          expect.objectContaining({ id: 'middle-user-1' }),
          expect.objectContaining({ id: 'middle-assistant-1' }),
          expect.objectContaining({ id: 'middle-user-2' }),
          expect.objectContaining({ id: 'middle-assistant-2' }),
          expect.objectContaining({ id: 'middle-user-3' }),
        ],
      }),
    )

    mocks.stream.messages = [firstUser, firstAssistant, thirdUser]
    rerender()

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly { id?: string }[] }
      | undefined
    expect(converterOptions?.messages.map((message) => message.id)).toEqual([
      'middle-user-1',
      'middle-assistant-1',
      'middle-user-2',
      'middle-assistant-2',
      'middle-user-3',
    ])
    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: [
          expect.objectContaining({ id: 'middle-user-1' }),
          expect.objectContaining({ id: 'middle-assistant-1' }),
          expect.objectContaining({ id: 'middle-user-2' }),
          expect.objectContaining({ id: 'middle-assistant-2' }),
          expect.objectContaining({ id: 'middle-user-3' }),
        ],
      }),
    )
  })

  it('keeps an optimistic converted user turn when server hydration briefly replaces source with an older prefix', async () => {
    const firstUser = new HumanMessage({ id: 'hydration-user-1', content: '안녕?' })
    const firstAssistant = new AIMessage({ id: 'hydration-assistant-1', content: '안녕하세요!' })
    const secondUser = new HumanMessage({ id: 'hydration-user-2', content: '반가워' })
    const secondAssistant = new AIMessage({ id: 'hydration-assistant-2', content: '반갑습니다!' })
    const thirdUser = new HumanMessage({ id: 'hydration-user-3', content: '바보야' })
    const readyMessages = [firstUser, firstAssistant, secondUser, secondAssistant]
    const readyConvertedMessages = [
      { id: 'hydration-user-1', role: 'user', content: [{ type: 'text', text: '안녕?' }] },
      {
        id: 'hydration-assistant-1',
        role: 'assistant',
        content: [{ type: 'text', text: '안녕하세요!' }],
      },
      { id: 'hydration-user-2', role: 'user', content: [{ type: 'text', text: '반가워' }] },
      {
        id: 'hydration-assistant-2',
        role: 'assistant',
        content: [{ type: 'text', text: '반갑습니다!' }],
      },
    ]
    const optimisticConvertedMessages = [
      ...readyConvertedMessages,
      { id: 'hydration-user-3', role: 'user', content: [{ type: 'text', text: '바보야' }] },
    ]
    mocks.stream.messages = readyMessages
    mocks.useExternalMessageConverter.mockReturnValue(readyConvertedMessages)

    const { rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hydration-sticky',
          conversationId: 'conversation-hydration-sticky',
        }),
      { wrapper: createQueryWrapper() },
    )

    mocks.stream.isLoading = true
    mocks.stream.messages = [...readyMessages, thirdUser]
    mocks.useExternalMessageConverter.mockReturnValue(optimisticConvertedMessages)
    rerender()

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({
        messages: optimisticConvertedMessages,
      }),
    )

    mocks.useExternalMessageConverter.mockReturnValue(readyConvertedMessages.slice(0, 3))
    mocks.apiFetch.mockResolvedValueOnce({
      values: {
        messages: [
          { type: 'human', id: 'hydration-user-1', content: '안녕?' },
          { type: 'ai', id: 'hydration-assistant-1', content: '안녕하세요!' },
          { type: 'human', id: 'hydration-user-2', content: '반가워' },
        ],
      },
    })

    await act(async () => {
      dispatchMoldyBranchSwitched({
        conversationId: 'conversation-hydration-sticky',
        checkpointId: 'ck-stale-prefix',
      })
      await Promise.resolve()
    })

    await waitFor(() => {
      expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
        expect.objectContaining({
          messages: optimisticConvertedMessages,
        }),
      )
    })
  })

  it('routes assistant-ui cancel through the LangGraph stream stop contract', async () => {
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await runtimeOptions.onCancel()

    expect(mocks.stream.stop).toHaveBeenCalled()
    expect(mocks.stream.disconnect).not.toHaveBeenCalled()
  })

  it('cancels the durable server run even when client stream stop never settles', async () => {
    let resolveStop: (() => void) | undefined
    mocks.stream.isLoading = true
    mocks.stream.stop.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveStop = resolve
        }),
    )
    mocks.apiFetch
      .mockResolvedValueOnce({ queue_paused: false, items: [] })
      .mockResolvedValueOnce({ id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' })
      .mockResolvedValueOnce({ id: 'run-cancel', status: 'canceled', agent_id: 'agent-cancel' })

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    const cancel = runtimeOptions.onCancel()
    await waitFor(() =>
      expect(mocks.apiFetch).toHaveBeenCalledWith(
        '/api/conversations/conversation-cancel/runs/run-cancel/cancel',
        { method: 'POST' },
      ),
    )
    await waitFor(() => {
      expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
        expect.objectContaining({ isRunning: false }),
      )
    })
    resolveStop?.()
    await cancel
  })

  it('keeps assistant-ui running while the server reports canceling', async () => {
    mocks.stream.isLoading = false
    mockRunResponses(
      { id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceling', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceling', agent_id: 'agent-cancel' },
    )
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => runtimeOptions.onCancel())

    expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
      expect.objectContaining({ isRunning: true }),
    )
  })

  it('settles assistant-ui with the exact failed terminal after cancellation is accepted', async () => {
    mocks.stream.isLoading = false
    mockRunResponses(
      { id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceling', agent_id: 'agent-cancel' },
      {
        id: 'run-cancel',
        status: 'failed',
        agent_id: 'agent-cancel',
        error_message: 'terminal failure',
      },
    )
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => runtimeOptions.onCancel())

    await waitFor(() => {
      expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
        expect.objectContaining({ isRunning: false }),
      )
    })
    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0]
    expect(converterOptions?.messages).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: 'moldy-failed-run-cancel', content: 'terminal failure' }),
      ]),
    )
  })

  it('settles assistant-ui without a canceled notice when the exact run completed', async () => {
    mocks.stream.isLoading = false
    mockRunResponses(
      { id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceling', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'completed', agent_id: 'agent-cancel' },
    )
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )
    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => runtimeOptions.onCancel())

    await waitFor(() => {
      expect(mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0]).toEqual(
        expect.objectContaining({ isRunning: false }),
      )
    })
    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0]
    expect(converterOptions?.messages).not.toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: expect.stringContaining('moldy-canceled-') }),
      ]),
    )
  })

  it('clears the navigator run overlay and invalidates the canceled run list', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createStore()
    queryClient.setQueryData(conversationKeys.list('agent-cancel'), [])
    store.set(conversationRuntimeStatusAtom, { 'conversation-cancel': 'running' })
    mockRunResponses(
      { id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceled', agent_id: 'agent-cancel' },
    )

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper(queryClient, store) },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => {
      await runtimeOptions.onCancel()
    })

    await waitFor(() => {
      expect(store.get(conversationRuntimeStatusAtom)['conversation-cancel']).toBe('idle')
    })
    expect(queryClient.getQueryState(conversationKeys.list('agent-cancel'))?.isInvalidated).toBe(
      true,
    )
  })

  it('settles the navigator without fabricating canceled when no active run exists', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createStore()
    queryClient.setQueryData(conversationRunKeys.active('conversation-cancel'), null)
    store.set(conversationRuntimeStatusAtom, { 'conversation-cancel': 'running' })
    mockRunResponses(null)

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper(queryClient, store) },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => {
      await runtimeOptions.onCancel()
    })

    await waitFor(() => {
      expect(store.get(conversationRuntimeStatusAtom)['conversation-cancel']).toBe('idle')
    })
    expect(
      queryClient.getQueryState(conversationRunKeys.active('conversation-cancel'))?.isInvalidated,
    ).toBe(true)
  })

  it('keeps the navigator running when the server cancel request fails', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createStore()
    queryClient.setQueryData(conversationKeys.list('agent-cancel'), [])
    store.set(conversationRuntimeStatusAtom, { 'conversation-cancel': 'running' })
    mocks.apiFetch
      .mockResolvedValueOnce({ queue_paused: false, items: [] })
      .mockResolvedValueOnce({ id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' })
      .mockRejectedValueOnce(new Error('cancel request failed'))

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper(queryClient, store) },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await expect(runtimeOptions.onCancel()).rejects.toThrow('cancel request failed')

    expect(store.get(conversationRuntimeStatusAtom)['conversation-cancel']).toBe('running')
    expect(queryClient.getQueryState(conversationKeys.list('agent-cancel'))?.isInvalidated).toBe(
      false,
    )
  })

  it('adds a canceled notice after the server confirms cancellation', async () => {
    mockRunResponses(
      { id: 'run-cancel', status: 'running', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceling', agent_id: 'agent-cancel' },
      { id: 'run-cancel', status: 'canceled', agent_id: 'agent-cancel' },
    )
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper() },
    )

    const runtimeOptions = mocks.useExternalStoreRuntime.mock.calls.at(-1)?.[0] as {
      onCancel: () => Promise<void>
    }

    await act(async () => {
      await runtimeOptions.onCancel()
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly unknown[] }
        | undefined
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'moldy-canceled-run-cancel',
            content: 'canceled',
          }),
        ]),
      )
    })

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({ metadata: {}, values: { messages: [] } })
    })

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly unknown[] }
      | undefined
    expect(converterOptions?.messages).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: 'moldy-canceled-run-cancel', content: 'canceled' }),
      ]),
    )

    const streamOptions = mocks.useStream.mock.calls.at(-1)?.[0] as MockUseStreamOptions
    act(() => streamOptions.onCreated?.({ runId: 'run-cancel' }))
    const afterLateAcceptance = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly unknown[] }
      | undefined
    expect(afterLateAcceptance?.messages).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: 'moldy-canceled-run-cancel', content: 'canceled' }),
      ]),
    )
  })

  it('settles the navigator when hydrated state confirms cancellation', async () => {
    const store = createStore()
    store.set(conversationRuntimeStatusAtom, { 'conversation-cancel': 'running' })
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-cancel',
          conversationId: 'conversation-cancel',
        }),
      { wrapper: createQueryWrapper(undefined, store) },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined

    act(() => {
      transport?.onState?.({
        metadata: { latest_run: { id: 'run-cancel', status: 'canceled' } },
      })
    })

    await waitFor(() => {
      expect(store.get(conversationRuntimeStatusAtom)['conversation-cancel']).toBe('idle')
    })
  })

  it('adds a stale notice from hydrated v3 thread state', async () => {
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-stale',
          conversationId: 'conversation-stale',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({
        metadata: { latest_run: { id: 'run-stale', status: 'stale' } },
      })
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly unknown[]; isRunning: boolean }
        | undefined
      expect(converterOptions?.isRunning).toBe(false)
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'moldy-stale-run-stale',
            content: 'stale',
          }),
        ]),
      )
    })
  })

  it.each([
    'recovery_effect_unconfirmed',
    'recovery_model_attempt_limit',
    'recovery_model_attempt_unproven',
  ] as const)('renders reason-specific guidance for %s and omits diagnostics', async (code) => {
    const { result } = renderHook(
      () => useMoldyLangGraphStream({ agentId: 'agent', conversationId: 'chat' }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    act(() => {
      transport.onState?.({
        metadata: {
          latest_run: {
            id: 'run',
            status: 'failed',
            error_code: code,
            error_message: 'internal diagnostic',
          },
        },
      })
    })
    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({
        id: 'run',
        status: 'failed',
        recoveryError: code,
      })
      const converter = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0]
      expect(converter?.messages).toContainEqual(
        expect.objectContaining({
          id: 'moldy-failed-run',
          content: `recovery.${code}`,
        }),
      )
    })
  })

  it('replaces cached partial output when the latest run reports an unconfirmed external effect', async () => {
    const { result, rerender } = renderHook(
      ({ latestRun }: { latestRun: ConversationRun | null }) =>
        useMoldyLangGraphStream({
          agentId: 'agent',
          conversationId: 'chat',
          serverLatestRun: latestRun,
        }),
      {
        initialProps: { latestRun: null as ConversationRun | null },
        wrapper: createQueryWrapper(),
      },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    act(() =>
      transport.onState?.({
        metadata: {
          latest_run: {
            id: 'run',
            status: 'failed',
            error_code: 'partial_model_stream',
            partial_output: { text: 'draft', tools: [], truncated: false },
          },
        },
      }),
    )
    await waitFor(() => expect(result.current.threadRunNotice?.partialOutput?.text).toBe('draft'))

    rerender({
      latestRun: {
        id: 'run',
        status: 'failed',
        error_code: 'recovery_effect_unconfirmed',
        error_message: 'internal diagnostic',
      } as ConversationRun,
    })

    expect(result.current.threadRunNotice).toEqual({
      id: 'run',
      status: 'failed',
      recoveryError: 'recovery_effect_unconfirmed',
    })
    expect(transport.retryFailedInput).not.toHaveBeenCalled()
    expect(mocks.stream.submit).not.toHaveBeenCalled()
  })

  it('withholds partial output immediately on a branch switch and ignores late reads from its sibling', async () => {
    const conversationId = 'conversation-siblings'
    const partial = { text: 'A only', tools: [], truncated: false }
    const snapshot = (checkpointId: string) => ({
      checkpoint: { thread_id: conversationId, checkpoint_id: checkpointId, checkpoint_ns: '' },
      metadata: {
        latest_run: {
          id: 'same-failed-run',
          status: 'failed',
          error_code: 'partial_model_stream',
          ...(checkpointId === 'ck-a' ? { partial_output: partial } : {}),
        },
      },
      values: { messages: [] },
    })
    const lookups: ((state: unknown) => void)[] = []
    mocks.apiFetch.mockImplementation((path: string) =>
      path.endsWith('/state')
        ? new Promise((resolve) => lookups.push(resolve))
        : Promise.resolve({ queue_paused: false, items: [] }),
    )
    const { result } = renderHook(
      () => useMoldyLangGraphStream({ agentId: 'agent-1', conversationId }),
      { wrapper: createQueryWrapper() },
    )
    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    act(() => transport.onState?.(snapshot('ck-a')))
    expect(result.current.threadRunNotice?.partialOutput).toEqual(partial)

    act(() => dispatchMoldyBranchSwitched({ conversationId, checkpointId: 'ck-b' }))
    expect(result.current.threadRunNotice?.partialOutput).toBeNull()
    act(() => transport.onState?.(snapshot('ck-a')))
    expect(result.current.threadRunNotice?.partialOutput).toBeNull()

    act(() => dispatchMoldyBranchSwitched({ conversationId, checkpointId: 'ck-a' }))
    expect(lookups).toHaveLength(2)
    await act(async () => lookups[1]?.(snapshot('ck-a')))
    expect(result.current.threadRunNotice?.partialOutput).toEqual(partial)
    await act(async () => lookups[0]?.(snapshot('ck-b')))
    expect(result.current.threadRunNotice?.partialOutput).toEqual(partial)
    expect(mocks.stream.submit).not.toHaveBeenCalled()
  })

  it('reopens a failed partial turn from the selected checkpoint without issuing a new run', async () => {
    const conversationId = 'fee5eb94-0861-4d82-b498-ff23cb540c76'
    const partialOutput = {
      text: '비교표 첫 행',
      tools: [{ name: 'send_email', state: 'unknown' }],
      truncated: false,
    }
    const metadata = {
      latest_run: {
        id: 'failed-1',
        status: 'failed',
        error_code: 'partial_model_stream',
        partial_output: partialOutput,
      },
    }
    mocks.apiFetch.mockImplementation(async (path: string) =>
      path.endsWith('/state')
        ? { metadata, values: { messages: [] } }
        : { queue_paused: false, items: [] },
    )
    const options = { agentId: 'agent-1', conversationId }
    const first = renderHook(() => useMoldyLangGraphStream(options), {
      wrapper: createQueryWrapper(),
    })
    await waitFor(() =>
      expect(first.result.current.threadRunNotice?.partialOutput).toEqual(partialOutput),
    )
    first.unmount()
    const reopened = renderHook(() => useMoldyLangGraphStream(options), {
      wrapper: createQueryWrapper(),
    })
    await waitFor(() =>
      expect(reopened.result.current.threadRunNotice?.partialOutput).toEqual(partialOutput),
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
    act(() =>
      transport.onState?.({
        metadata: {
          latest_run: { id: 'failed-1', status: 'failed', error_code: 'partial_model_stream' },
        },
        values: { messages: [] },
      }),
    )
    expect(reopened.result.current.threadRunNotice?.partialOutput).toBeNull()
    expect(mocks.stream.submit).not.toHaveBeenCalled()
    expect(transport.retryFailedInput).not.toHaveBeenCalled()
    expect(transport.submitQueuedInput).not.toHaveBeenCalled()
  })

  it('실패한 v3 런을 error_message가 담긴 어시스턴트 에러 알림으로 표시한다 (G2)', async () => {
    // isLoading=true인 채로 failed notice가 도착해도 isRunning이 false여야 한다
    // (threadRunNotice.status !== 'failed' 가드 회귀 방어). 가드가 없으면 isLoading이
    // true라 isRunning이 true가 되어 아래 isRunning 단언이 실패한다.
    mocks.stream.isLoading = true
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-failed',
          conversationId: 'conversation-failed',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({
        metadata: {
          latest_run: {
            id: 'run-failed',
            status: 'failed',
            error_message: '모델 제공자 요청이 실패했습니다.',
          },
        },
      })
    })

    await waitFor(() => {
      expect(result.current.threadRunNotice).toEqual({
        id: 'run-failed',
        status: 'failed',
        errorMessage: '모델 제공자 요청이 실패했습니다.',
      })
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly unknown[]; isRunning: boolean }
        | undefined
      expect(converterOptions?.isRunning).toBe(false)
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'moldy-failed-run-failed',
            content: '모델 제공자 요청이 실패했습니다.',
            additional_kwargs: expect.objectContaining({
              metadata: expect.objectContaining({ moldy_terminal_notice: 'failed' }),
            }),
          }),
        ]),
      )
    })
  })

  it('merges branch metadata from hydrated v3 state into stream messages', async () => {
    mocks.stream.messages = [new AIMessage({ id: 'assistant-branch', content: 'answer' })]
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-branch',
          conversationId: 'conversation-branch',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({
        values: {
          messages: [
            {
              id: 'assistant-branch',
              additional_kwargs: {
                metadata: {
                  branches: ['assistant-old', 'assistant-branch'],
                  siblingCheckpointIds: ['ck-old', 'ck-new'],
                  activeBranchId: 'assistant-branch',
                  branchIndex: 1,
                  branchTotal: 2,
                },
              },
            },
          ],
        },
      })
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { additional_kwargs?: { metadata?: unknown } }[] }
        | undefined
      expect(converterOptions?.messages[0]?.additional_kwargs?.metadata).toEqual(
        expect.objectContaining({
          branches: ['assistant-old', 'assistant-branch'],
          siblingCheckpointIds: ['ck-old', 'ck-new'],
          branchIndex: 1,
          branchTotal: 2,
        }),
      )
    })
  })

  it('projects pending ask_user interrupts from hydrated thread tasks into the transcript', async () => {
    mocks.stream.messages = [
      new HumanMessage({
        id: 'human-ask-user',
        content: '사과, 배, 포도 중에 하나 선택하는 ask user 해줘',
      }),
      new AIMessage({ id: 'assistant-preface', content: '네, 골라봐요!' }),
    ]
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-ask-user-state',
          conversationId: 'conversation-ask-user-state',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({
        values: {
          messages: [
            {
              type: 'human',
              id: 'human-ask-user',
              content: '사과, 배, 포도 중에 하나 선택하는 ask user 해줘',
            },
            { type: 'ai', id: 'assistant-preface', content: '네, 골라봐요!' },
          ],
        },
        tasks: [
          {
            id: 'run-ask-user',
            name: 'interrupted',
            interrupts: [
              {
                id: 'intr-ask-user',
                ns: [],
                value: {
                  action_requests: [
                    {
                      name: 'ask_user',
                      args: {
                        mode: 'option_list',
                        title: '입력이 필요합니다',
                        question: '어떤 과일이 좋아요?',
                        options: [
                          { id: 'apple', label: '🍎 사과' },
                          { id: 'pear', label: '🍐 배' },
                          { id: 'grape', label: '🍇 포도' },
                        ],
                      },
                    },
                  ],
                  review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
                },
              },
            ],
          },
        ],
      })
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; tool_calls?: readonly { name?: string }[] }[] }
        | undefined
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'moldy-hitl:intr-ask-user',
            tool_calls: [
              expect.objectContaining({
                name: 'ask_user',
              }),
            ],
          }),
        ]),
      )
    })
  })

  it('hydrates pending ask_user interrupts from persisted thread state on mount', async () => {
    const conversationId = '11111111-1111-4111-8111-111111111111'
    mocks.stream.messages = [
      new HumanMessage({
        id: 'human-ask-user-mount',
        content: '사과, 배, 포도 중에 하나 선택하는 ask user 해줘',
      }),
      new AIMessage({ id: 'assistant-preface-mount', content: '네, 골라봐요!' }),
    ]
    const hydration = Promise.withResolvers<void>()
    const snapshot = {
      values: {
        messages: [
          {
            type: 'human',
            id: 'human-ask-user-mount',
            content: '사과, 배, 포도 중에 하나 선택하는 ask user 해줘',
          },
          { type: 'ai', id: 'assistant-preface-mount', content: '네, 골라봐요!' },
        ],
      },
      tasks: [
        {
          id: 'run-ask-user-mount',
          name: 'interrupted',
          interrupts: [
            {
              id: 'intr-ask-user-mount',
              ns: [],
              value: {
                action_requests: [
                  {
                    name: 'ask_user',
                    args: {
                      mode: 'option_list',
                      title: '입력이 필요합니다',
                      question: '어떤 과일이 좋아요?',
                      options: [
                        { id: 'apple', label: '🍎 사과' },
                        { id: 'pear', label: '🍐 배' },
                        { id: 'grape', label: '🍇 포도' },
                      ],
                    },
                  },
                ],
                review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
              },
            },
          ],
        },
      ],
    }
    mocks.apiFetch.mockReturnValueOnce(hydration.promise.then(() => snapshot))

    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-ask-user-state',
          conversationId,
        }),
      { wrapper: createQueryWrapper() },
    )

    expect(result.current.canRespondTo('intr-ask-user-mount', 0)).toBe(false)
    await act(async () => hydration.resolve())
    await waitFor(() => {
      expect(result.current.canRespondTo('intr-ask-user-mount', 0)).toBe(true)
      expect(result.current.canRespondTo('another-interrupt', 0)).toBe(false)
      expect(result.current.canRespondTo('intr-ask-user-mount', 1)).toBe(false)
      expect(mocks.apiFetch).toHaveBeenCalledWith(
        `/api/conversations/${conversationId}/langgraph/threads/${conversationId}/state`,
      )
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; tool_calls?: readonly { name?: string }[] }[] }
        | undefined
      expect(converterOptions?.messages).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: 'moldy-hitl:intr-ask-user-mount',
            tool_calls: [
              expect.objectContaining({
                name: 'ask_user',
              }),
            ],
          }),
        ]),
      )
    })
  })

  it('hydrates a persisted ask_user tool call from interrupted thread state without duplicating it', async () => {
    const conversationId = '22222222-2222-4222-8222-222222222222'
    const askUserArgs = {
      mode: 'option_list',
      title: '입력이 필요합니다',
      question: '어떤 과일이 좋아요?',
      options: [
        { id: 'apple', label: '🍎 사과' },
        { id: 'pear', label: '🍐 배' },
        { id: 'grape', label: '🍇 포도' },
      ],
    }
    mocks.stream.messages = []
    mocks.apiFetch.mockResolvedValueOnce({
      values: {
        messages: [
          {
            type: 'human',
            id: 'human-ask-user-persisted',
            content: '사과, 배, 포도 중에 하나 선택하는 ask user 해줘',
          },
          {
            type: 'ai',
            id: 'assistant-ask-user-persisted',
            content: [
              { type: 'text', text: '네, 골라봐요!', index: 0 },
              {
                type: 'tool_call',
                id: 'call_e2e_ask_user_fruit',
                name: 'ask_user',
                args: askUserArgs,
              },
            ],
            tool_calls: [
              {
                id: 'call_e2e_ask_user_fruit',
                name: 'ask_user',
                args: askUserArgs,
                type: 'tool_call',
              },
            ],
          },
        ],
      },
      tasks: [
        {
          id: 'run-ask-user-persisted',
          name: 'interrupted',
          interrupts: [
            {
              id: 'intr-ask-user-persisted',
              ns: [],
              value: {
                action_requests: [{ name: 'ask_user', args: askUserArgs }],
                review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
              },
            },
          ],
        },
      ],
    })

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-ask-user-state',
          conversationId,
        }),
      { wrapper: createQueryWrapper() },
    )

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | {
            messages: readonly {
              id?: string
              tool_calls?: readonly {
                id?: string
                name?: string
                args?: Record<string, unknown>
              }[]
            }[]
          }
        | undefined
      const messages = converterOptions?.messages ?? []
      const askUserToolCalls = messages.flatMap((message) =>
        (message.tool_calls ?? []).filter((toolCall) => toolCall.name === 'ask_user'),
      )
      const assistantMessage = messages.find(
        (message) => message.id === 'assistant-ask-user-persisted',
      )

      expect(askUserToolCalls).toHaveLength(1)
      expect(assistantMessage).toEqual(
        expect.objectContaining({
          status: { type: 'requires-action', reason: 'tool-calls' },
        }),
      )
      expect(askUserToolCalls[0]).toEqual(
        expect.objectContaining({
          id: 'call_e2e_ask_user_fruit',
          args: expect.objectContaining({
            approval_id: 'call_e2e_ask_user_fruit',
            hitl_interrupt_id: 'intr-ask-user-persisted',
            hitl_action_index: 0,
            hitl_total_actions: 1,
          }),
        }),
      )
      expect(messages.some((message) => message.id === 'moldy-hitl:intr-ask-user-persisted')).toBe(
        false,
      )
    })
  })

  it('hydrates stable server ids onto idless live messages before edit actions', async () => {
    mocks.stream.messages = [new HumanMessage('Original user message')]
    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-idless',
          conversationId: 'conversation-idless',
        }),
      { wrapper: createQueryWrapper() },
    )

    const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as
      | MockTransport
      | undefined
    act(() => {
      transport?.onState?.({
        values: {
          messages: [
            {
              type: 'human',
              id: 'stable-user-id',
              content: 'Original user message',
              additional_kwargs: {
                metadata: {
                  checkpoint_id: 'ck-after-user',
                },
              },
            },
          ],
        },
      })
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; additional_kwargs?: unknown }[] }
        | undefined
      expect(converterOptions?.messages[0]).toEqual(
        expect.objectContaining({
          id: 'stable-user-id',
          additional_kwargs: expect.objectContaining({
            metadata: expect.objectContaining({
              checkpoint_id: 'ck-after-user',
            }),
          }),
        }),
      )
    })
  })

  it('reconciles an uncertain failed-input retry by one stable request id without resubmitting', async () => {
    const retryRequestId = '11111111-1111-4111-8111-111111111111'
    const randomUuid = vi.spyOn(crypto, 'randomUUID').mockReturnValue(retryRequestId)
    const onRunStartAccepted = vi.fn()
    const failedInput = {
      id: 'input-failed',
      conversation_id: 'conversation-retry-uncertain',
      run_id: 'run-failed',
      client_request_id: 'request-failed',
      source: 'user',
      status: 'failed' as const,
      priority: 0,
      position: 1,
      revision: 2,
      input_payload: { messages: [{ role: 'user', content: 'retry me' }] },
      resource_context: [],
      attachment_ids: ['attachment-1'],
      checkpoint_id: 'checkpoint-before-failure',
      claimed_at: '2026-09-06T00:00:00Z',
      created_at: '2026-09-06T00:00:00Z',
      updated_at: '2026-09-06T00:00:00Z',
    }
    const reconciledInput = {
      ...failedInput,
      id: 'input-retry-accepted',
      run_id: 'run-retry-accepted',
      client_request_id: retryRequestId,
      status: 'claimed' as const,
      revision: 1,
    }
    mocks.apiFetch.mockResolvedValue({ queue_paused: false, items: [reconciledInput] })

    try {
      const { result } = renderHook(
        () =>
          useMoldyLangGraphStream({
            agentId: 'agent-retry-uncertain',
            conversationId: 'conversation-retry-uncertain',
            onRunStartAccepted,
          }),
        { wrapper: createQueryWrapper() },
      )
      const transport = mocks.createMoldyAgentTransport.mock.results.at(-1)?.value as MockTransport
      transport.retryFailedInput.mockRejectedValue(new TypeError('response lost'))

      await act(async () => result.current.retryFailedInput(failedInput))

      expect(transport.retryFailedInput).toHaveBeenCalledExactlyOnceWith(
        failedInput,
        retryRequestId,
      )
      expect(mocks.apiFetch).toHaveBeenCalledWith(
        '/api/conversations/conversation-retry-uncertain/run-inputs',
      )
      expect(onRunStartAccepted).toHaveBeenCalledExactlyOnceWith()
    } finally {
      randomUuid.mockRestore()
    }
  })

  it('does not render a lone blank assistant placeholder before the optimistic user message arrives', () => {
    mocks.stream.isLoading = true
    mocks.stream.messages = [new AIMessage({ id: 'stream-placeholder', content: '' })]

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-first-frame',
          conversationId: 'conversation-first-frame',
        }),
      { wrapper: createQueryWrapper() },
    )

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages: readonly unknown[] }
      | undefined
    expect(converterOptions?.messages).toEqual([])
  })

  it('passes running state without mutating assistant message metadata', () => {
    mocks.stream.isLoading = true
    mocks.stream.messages = [
      new HumanMessage({ id: 'first-user', content: 'first prompt' }),
      new AIMessage({ id: 'first-assistant', content: 'first answer' }),
      new HumanMessage({ id: 'second-user', content: 'second prompt' }),
      new AIMessage({ id: 'second-assistant', content: 'partial second answer' }),
    ]

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-streaming-current-turn',
          conversationId: 'conversation-streaming-current-turn',
        }),
      { wrapper: createQueryWrapper() },
    )

    const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | {
          readonly isRunning?: boolean
          readonly messages: readonly {
            readonly id?: string
            readonly additional_kwargs?: unknown
          }[]
        }
      | undefined
    expect(converterOptions?.isRunning).toBe(true)
    expect(converterOptions?.messages[1]?.additional_kwargs).not.toEqual(
      expect.objectContaining({
        metadata: expect.objectContaining({ isStreamingMessage: true }),
      }),
    )
    expect(converterOptions?.messages[3]).toBe(mocks.stream.messages[3])
    expect(converterOptions?.messages[3]?.additional_kwargs).not.toEqual(
      expect.objectContaining({
        metadata: expect.objectContaining({ isStreamingMessage: true }),
      }),
    )
  })

  it('hydrates branch-selected v3 messages after the shared branch picker switches checkpoint', async () => {
    mocks.stream.messages = [new AIMessage({ id: 'assistant-new', content: 'new answer' })]
    const branchState = {
      values: {
        messages: [
          { type: 'human', id: 'human-old', content: 'old question' },
          {
            type: 'ai',
            id: 'assistant-old',
            content: 'old answer',
            additional_kwargs: {
              metadata: {
                branchIndex: 0,
                branchTotal: 2,
                siblingCheckpointIds: ['ck-old', 'ck-new'],
              },
            },
          },
        ],
      },
    }
    mocks.apiFetch.mockImplementation((path: unknown) =>
      String(path).endsWith('/run-inputs') ? { queue_paused: false, items: [] } : branchState,
    )

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-branch-switch',
          conversationId: 'conversation-branch-switch',
        }),
      { wrapper: createQueryWrapper() },
    )

    await act(async () => {
      dispatchMoldyBranchSwitched({
        conversationId: 'conversation-branch-switch',
        checkpointId: 'ck-old',
      })
      await Promise.resolve()
    })

    await waitFor(() => {
      expect(mocks.apiFetch).toHaveBeenCalledWith(
        '/api/conversations/conversation-branch-switch/langgraph/threads/conversation-branch-switch/state',
      )
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; content?: unknown; additional_kwargs?: unknown }[] }
        | undefined
      expect(converterOptions?.messages).toEqual([
        expect.objectContaining({ id: 'human-old', content: 'old question' }),
        expect.objectContaining({
          id: 'assistant-old',
          content: 'old answer',
          additional_kwargs: expect.objectContaining({
            metadata: expect.objectContaining({
              branchIndex: 0,
              branchTotal: 2,
              siblingCheckpointIds: ['ck-old', 'ck-new'],
            }),
          }),
        }),
      ])
    })
  })

  it('does not render branch-selected server messages after the conversation changes', async () => {
    mocks.stream.messages = [new AIMessage({ id: 'assistant-a', content: 'live answer A' })]
    const oldBranchState = {
      values: {
        messages: [{ type: 'ai', id: 'assistant-old-branch', content: 'old branch answer' }],
      },
    }
    mocks.apiFetch.mockImplementation((path: unknown) =>
      String(path).endsWith('/run-inputs') ? { queue_paused: false, items: [] } : oldBranchState,
    )
    const { rerender } = renderHook(
      ({ conversationId }: { conversationId: string }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-branch-reset',
          conversationId,
        }),
      {
        initialProps: { conversationId: 'conversation-a' },
        wrapper: createQueryWrapper(),
      },
    )

    await act(async () => {
      dispatchMoldyBranchSwitched({
        conversationId: 'conversation-a',
        checkpointId: 'ck-old',
      })
      await Promise.resolve()
    })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; content?: unknown }[] }
        | undefined
      expect(converterOptions?.messages).toEqual([
        expect.objectContaining({ id: 'assistant-old-branch', content: 'old branch answer' }),
      ])
    })

    mocks.stream.messages = [new AIMessage({ id: 'assistant-b', content: 'live answer B' })]
    rerender({ conversationId: 'conversation-b' })

    await waitFor(() => {
      const converterOptions = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
        | { messages: readonly { id?: string; content?: unknown }[] }
        | undefined
      expect(converterOptions?.messages).toEqual([
        expect.objectContaining({ id: 'assistant-b', content: 'live answer B' }),
      ])
      expect(JSON.stringify(converterOptions?.messages)).not.toContain('old branch answer')
    })
  })

  it('drops a deferred branch hydration after switching conversations', async () => {
    let resolveBranch: ((state: unknown) => void) | undefined
    mocks.apiFetch.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveBranch = resolve
        }),
    )
    mocks.stream.messages = [new AIMessage({ id: 'assistant-a', content: 'live A' })]
    const { rerender } = renderHook(
      ({ conversationId }: { conversationId: string }) =>
        useMoldyLangGraphStream({ agentId: 'agent-branch-fence', conversationId }),
      {
        initialProps: { conversationId: 'conversation-a' },
        wrapper: createQueryWrapper(),
      },
    )

    act(() => {
      dispatchMoldyBranchSwitched({ conversationId: 'conversation-a', checkpointId: 'ck-a' })
    })
    mocks.stream.messages = [new AIMessage({ id: 'assistant-b', content: 'live B' })]
    rerender({ conversationId: 'conversation-b' })
    await act(async () => {
      resolveBranch?.({
        values: { messages: [{ type: 'ai', id: 'assistant-stale-a', content: 'stale A' }] },
      })
      await Promise.resolve()
    })

    const latest = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages?: readonly unknown[] }
      | undefined
    expect(JSON.stringify(latest?.messages)).toContain('live B')
    expect(JSON.stringify(latest?.messages)).not.toContain('stale A')
  })

  it('drops deferred initial hydration after switching conversations', async () => {
    const conversationA = '33333333-3333-4333-8333-333333333333'
    const conversationB = '44444444-4444-4444-8444-444444444444'
    let resolveInitialA: ((state: unknown) => void) | undefined
    mocks.apiFetch
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveInitialA = resolve
          }),
      )
      .mockImplementationOnce(() => new Promise(() => {}))
    mocks.stream.messages = [new AIMessage({ id: 'assistant-a', content: 'live A' })]
    const { rerender } = renderHook(
      ({ conversationId }: { conversationId: string }) =>
        useMoldyLangGraphStream({ agentId: 'agent-initial-fence', conversationId }),
      { initialProps: { conversationId: conversationA }, wrapper: createQueryWrapper() },
    )
    mocks.stream.messages = [new AIMessage({ id: 'assistant-b', content: 'live B' })]
    rerender({ conversationId: conversationB })

    await act(async () => {
      resolveInitialA?.({
        values: { messages: [{ type: 'ai', id: 'assistant-stale-a', content: 'stale A' }] },
      })
      await Promise.resolve()
    })
    const latest = mocks.useExternalMessageConverter.mock.calls.at(-1)?.[0] as
      | { messages?: readonly unknown[] }
      | undefined
    expect(JSON.stringify(latest?.messages)).toContain('live B')
    expect(JSON.stringify(latest?.messages)).not.toContain('stale A')
  })

  it('selects the visible approval after another tab starts a new run', async () => {
    const current = { id: 'other-tab-run', status: 'interrupted', interrupt_id: 'intr-1' }
    const local = { id: 'local-run', status: 'completed' }
    mocks.apiFetch.mockImplementation(async (path: string) => {
      if (path.endsWith('/run-inputs')) return { queue_paused: false, items: [] }
      return path.endsWith('/other-tab-run') ? current : local
    })
    const { result, rerender } = renderHook(
      ({ latestRun }: { latestRun: ConversationRun | null }) =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
          serverLatestRun: latestRun,
        }),
      {
        initialProps: { latestRun: null as ConversationRun | null },
        wrapper: createQueryWrapper(),
      },
    )
    act(() => mocks.useStream.mock.calls.at(-1)?.[0].onCreated?.({ runId: local.id }))
    mocks.stream.interrupts = [
      {
        id: current.interrupt_id,
        value: {
          action_requests: [{ name: 'send_email', args: {} }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
    ]
    rerender({ latestRun: current as ConversationRun })
    await waitFor(() => {
      expect(mocks.apiFetch).toHaveBeenCalledWith(
        '/api/conversations/conversation-hitl/runs/other-tab-run',
        { signal: undefined },
      )
      expect(result.current.approvalRunId).toBe(current.id)
    })
  })

  it('projects LangGraph HITL interrupts into assistant-ui tool call messages', () => {
    mocks.stream.interrupts = [
      {
        id: 'intr-1',
        value: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
        },
      },
    ]

    renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const calls = mocks.useExternalMessageConverter.mock.calls
    const converterOptions = calls[calls.length - 1]?.[0]

    expect(converterOptions).toBeDefined()
    expect(converterOptions.messages).toHaveLength(1)
    expect(converterOptions.messages[0]).toEqual(
      expect.objectContaining({
        tool_calls: [
          expect.objectContaining({
            id: 'intr-1:0',
            name: 'request_approval',
          }),
        ],
      }),
    )
  })

  it('resumes a targeted LangGraph interrupt with standard decisions', async () => {
    mocks.stream.interrupts = [
      {
        id: 'intr-1',
        value: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    await result.current.onResumeDecisions([{ type: 'approve' }], '승인', 'intr-1')

    expect(mocks.stream.respond).toHaveBeenCalledWith(
      { decisions: [{ type: 'approve' }] },
      { interruptId: 'intr-1' },
    )
    expect(mocks.thread.subscribe).toHaveBeenCalledWith('lifecycle', {
      namespaces: [[]],
      depth: 0,
    })
    expect(mocks.lifecycleSubscription.unsubscribe).toHaveBeenCalled()
  })

  it('does not resume a forged or stale interrupt id', async () => {
    mocks.stream.interrupts = [
      {
        id: 'intr-active',
        value: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl-fence',
          conversationId: 'conversation-hitl-fence',
        }),
      { wrapper: createQueryWrapper() },
    )

    await expect(
      result.current.onResumeDecisions([{ type: 'approve' }], '승인', 'intr-forged'),
    ).rejects.toMatchObject({ name: 'InvalidStateError' })
    await expect(
      result.current.registerDecision(0, { type: 'approve' }, '승인', 'intr-forged'),
    ).rejects.toMatchObject({ name: 'InvalidStateError' })
    await expect(
      result.current.onResumeDecisions([{ type: 'approve' }], '승인', null),
    ).rejects.toMatchObject({ name: 'InvalidStateError' })
    await expect(
      result.current.registerDecision(0, { type: 'approve' }, '승인', null),
    ).rejects.toMatchObject({ name: 'InvalidStateError' })

    expect(mocks.stream.respond).not.toHaveBeenCalled()
    expect(mocks.stream.respondAll).not.toHaveBeenCalled()
  })

  it('projects and resumes nested thread interrupts with their namespace', async () => {
    mocks.thread.interrupts = [
      {
        interruptId: 'intr-subgraph',
        namespace: ['tools:call-1'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'team@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve'] }],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const calls = mocks.useExternalMessageConverter.mock.calls
    const converterOptions = calls[calls.length - 1]?.[0]

    expect(converterOptions.messages).toEqual([
      expect.objectContaining({
        tool_calls: [
          expect.objectContaining({
            id: 'intr-subgraph:0',
            name: 'request_approval',
          }),
        ],
      }),
    ])

    await result.current.onResumeDecisions([{ type: 'approve' }], '승인', 'intr-subgraph')

    expect(mocks.stream.respond).toHaveBeenCalledWith(
      { decisions: [{ type: 'approve' }] },
      { interruptId: 'intr-subgraph', namespace: ['tools:call-1'] },
    )
  })

  it('keeps resolved HITL approval results visible after resume', async () => {
    mocks.stream.interrupts = [
      {
        id: 'intr-1',
        value: {
          action_requests: [{ name: 'execute_in_skill', args: { command: 'make-docx' } }],
          review_configs: [
            { action_name: 'execute_in_skill', allowed_decisions: ['approve', 'reject'] },
          ],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    await act(async () => {
      await result.current.registerDecision(0, { type: 'reject' }, 'rejected', 'intr-1')
    })

    expect(mocks.stream.respond).toHaveBeenCalledWith(
      { decisions: [{ type: 'reject' }] },
      { interruptId: 'intr-1' },
    )

    await waitFor(() => {
      const calls = mocks.useExternalMessageConverter.mock.calls
      const converterOptions = calls[calls.length - 1]?.[0] as
        | { messages: readonly unknown[] }
        | undefined
      expect(converterOptions?.messages).toEqual([
        expect.objectContaining({
          tool_calls: [
            expect.objectContaining({
              id: 'intr-1:0',
              name: 'request_approval',
            }),
          ],
        }),
        expect.objectContaining({
          tool_call_id: 'intr-1:0',
          content: '{"decision":"rejected"}',
        }),
      ])
    })
  })

  it('batches multi-action decisions for the same interrupt before resume', async () => {
    mocks.stream.interrupts = [
      {
        id: 'intr-multi',
        value: {
          action_requests: [
            { name: 'ask_user', args: { question: '계속할까요?' } },
            { name: 'send_email', args: { to: 'team@example.com' } },
          ],
          review_configs: [
            { action_name: 'ask_user', allowed_decisions: ['respond'] },
            { action_name: 'send_email', allowed_decisions: ['approve', 'reject'] },
          ],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const firstDecision = result.current.registerDecision(
      1,
      { type: 'reject', message: '아니요' },
      '거부',
      'intr-multi',
    )
    expect(mocks.stream.respond).not.toHaveBeenCalled()

    const finalDecision = result.current.registerDecision(
      0,
      { type: 'respond', message: '네' },
      '네',
      'intr-multi',
    )
    await Promise.all([firstDecision, finalDecision])

    expect(mocks.stream.respond).toHaveBeenCalledWith(
      {
        decisions: [
          { type: 'respond', message: '네' },
          { type: 'reject', message: '아니요' },
        ],
      },
      { interruptId: 'intr-multi' },
    )
  })

  it('does not merge partial decisions across a same-id interrupt generation change', async () => {
    const payload = {
      action_requests: [
        { name: 'ask_user', args: { question: '계속할까요?' } },
        { name: 'send_email', args: { to: 'team@example.com' } },
      ],
      review_configs: [
        { action_name: 'ask_user', allowed_decisions: ['respond'] },
        { action_name: 'send_email', allowed_decisions: ['approve', 'reject'] },
      ],
    }
    mocks.stream.interrupts = [{ id: 'intr-multi', value: payload }]
    const { result, rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const staleDecision = result.current.registerDecision(
      1,
      { type: 'reject', message: '아니요' },
      '거부',
      'intr-multi',
    )
    const staleRejection = expect(staleDecision).rejects.toMatchObject({ name: 'AbortError' })
    expect(mocks.stream.respond).not.toHaveBeenCalled()

    mocks.stream.interrupts = []
    mocks.thread.interrupts = [
      {
        interruptId: 'intr-multi',
        namespace: ['tools:latest'],
        payload,
      },
    ]
    rerender()
    await staleRejection

    const firstDecision = result.current.registerDecision(
      0,
      { type: 'respond', message: '네' },
      '네',
      'intr-multi',
    )
    expect(mocks.stream.respond).not.toHaveBeenCalled()

    const finalDecision = result.current.registerDecision(
      1,
      { type: 'reject', message: '새 거부' },
      '새 거부',
      'intr-multi',
    )
    await Promise.all([firstDecision, finalDecision])

    expect(mocks.stream.respond).toHaveBeenCalledWith(
      {
        decisions: [
          { type: 'respond', message: '네' },
          { type: 'reject', message: '새 거부' },
        ],
      },
      { interruptId: 'intr-multi', namespace: ['tools:latest'] },
    )
  })

  it('resumes concurrent single-action interrupts with respondAll after every pending interrupt has a decision', async () => {
    mocks.thread.interrupts = [
      {
        interruptId: 'intr-a',
        namespace: ['tools:call-a'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'a@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
        },
      },
      {
        interruptId: 'intr-b',
        namespace: ['tools:call-b'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'b@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
        },
      },
    ]
    const { result } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const firstDecision = result.current.registerDecision(0, { type: 'approve' }, '승인', 'intr-a')

    expect(mocks.stream.respond).not.toHaveBeenCalled()
    expect(mocks.stream.respondAll).not.toHaveBeenCalled()

    const finalDecision = result.current.registerDecision(
      0,
      { type: 'reject', message: '거부' },
      '거부',
      'intr-b',
    )
    await Promise.all([firstDecision, finalDecision])

    expect(mocks.stream.respond).not.toHaveBeenCalled()
    expect(mocks.stream.respondAll).toHaveBeenCalledWith({
      'intr-a': { decisions: [{ type: 'approve' }] },
      'intr-b': { decisions: [{ type: 'reject', message: '거부' }] },
    })
  })

  it('flushes a pending concurrent interrupt decision when the other active interrupt disappears', async () => {
    mocks.thread.interrupts = [
      {
        interruptId: 'intr-a',
        namespace: ['tools:call-a'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'a@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
        },
      },
      {
        interruptId: 'intr-b',
        namespace: ['tools:call-b'],
        payload: {
          action_requests: [{ name: 'send_email', args: { to: 'b@example.com' } }],
          review_configs: [{ action_name: 'send_email', allowed_decisions: ['approve', 'reject'] }],
        },
      },
    ]
    const { result, rerender } = renderHook(
      () =>
        useMoldyLangGraphStream({
          agentId: 'agent-hitl',
          conversationId: 'conversation-hitl',
        }),
      { wrapper: createQueryWrapper() },
    )

    const pendingDecision = result.current.registerDecision(
      0,
      { type: 'approve' },
      '승인',
      'intr-a',
    )
    expect(mocks.stream.respond).not.toHaveBeenCalled()
    expect(mocks.stream.respondAll).not.toHaveBeenCalled()

    mocks.thread.interrupts = [mocks.thread.interrupts[0]]
    rerender()

    await waitFor(() => {
      expect(mocks.stream.respond).toHaveBeenCalledWith(
        { decisions: [{ type: 'approve' }] },
        { interruptId: 'intr-a', namespace: ['tools:call-a'] },
      )
    })
    await pendingDecision
    expect(mocks.stream.respondAll).not.toHaveBeenCalled()
  })
})
