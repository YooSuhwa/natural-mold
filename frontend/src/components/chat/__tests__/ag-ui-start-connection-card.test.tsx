import { act, cleanup } from '@testing-library/react'
import type { RunAgentInput } from '@ag-ui/core'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import {
  answer,
  installChatApi,
  question,
  threadId,
} from '../../../../tests/ag-ui/ordinary-chat-api'
import { QUEUE_RECEIPT_MEDIA_TYPE } from '@/lib/ag-ui/moldy-agent-receipt'
import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'

const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }))
vi.mock('sonner', () => ({ toast }))
vi.mock('@/components/readiness/credential-binding-dialog', () => ({
  CredentialBindingDialog: ({
    mode,
    createNotice,
    target,
    onConnected,
  }: {
    mode?: string
    createNotice?: React.ReactNode
    target: { resourceId: string }
    onConnected?: () => void
  }) => (
    <div role="dialog" aria-label={`${mode}:${target.resourceId}`}>
      {createNotice}
      <button type="button" onClick={() => onConnected?.()}>
        save-key
      </button>
    </div>
  ),
}))

const agentId = 'synthetic-agent'
const oauthItem = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })
const ownerItem = wireRequirement(
  { reason: 'owner_repair', fixable_by: 'owner' },
  { kind: 'notify_owner', owner_notified: true },
  { id: 'srv-2', name: 'Jira' },
)

function refusal(requirements: readonly object[]) {
  return Response.json(
    {
      error: {
        code: 'credential_binding_required',
        message: 'Connect first',
        details: { connection: { requirements } },
      },
    },
    { status: 409 },
  )
}

type Ready = Record<string, boolean>

function serve(
  answers: readonly (((command: RunAgentInput) => Response | Promise<Response>) | null)[],
  {
    snapshot,
    runInputs,
  }: {
    snapshot?: (body: Record<string, unknown>) => Record<string, unknown>
    runInputs?: () => unknown
  } = {},
) {
  const posts: RunAgentInput[] = []
  const ready: Ready = {}
  const readinessReads = vi.fn()
  const base = globalThis.fetch
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    const method = init?.method ?? 'GET'
    if (method === 'GET' && url.pathname === `/api/agents/${agentId}/readiness`) {
      readinessReads()
      return Response.json({
        overall: Object.values(ready).every(Boolean) ? 'ready' : 'blocked',
        items: Object.entries(ready).map(([id, done]) => ({
          kind: id.startsWith('tool-') ? 'tool' : 'mcp_server',
          id,
          name: id,
          required: true,
          result: done ? 'ready' : 'needs_auth',
        })),
      })
    }
    if (method === 'POST' && url.pathname === '/api/oauth2-credential/auth/cred-1')
      return Response.json({ authorization_url: 'https://auth.example/start', state: 's' })
    if (method === 'GET' && url.pathname.endsWith('/run-inputs') && runInputs)
      return Response.json(runInputs())
    if (method === 'POST' && url.pathname.endsWith('/ag-ui/runs')) {
      const command: RunAgentInput = JSON.parse(String(init?.body))
      posts.push(command)
      const replaced = await answers[posts.length - 1]?.(command)
      if (replaced) return replaced
    }
    const response = await base(input, init)
    if (!snapshot || method !== 'GET' || !url.pathname.endsWith('/ag-ui/snapshot')) return response
    return Response.json(snapshot(await response.json()))
  })
  return { posts, ready, readinessReads }
}

function openChat() {
  return render(
    <AgUiRuntimeSection
      agentId={agentId}
      conversationId={threadId}
      serverMessages={[]}
      serverLatestRun={null}
      onRuntimeStatusChange={vi.fn()}
      onStreamEnd={vi.fn()}
      threadProps={{ conversationId: threadId, emptyContent: '대화를 시작하세요' }}
    />,
  )
}

function completeOAuth() {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId: 'cred-1' },
        origin: window.location.origin,
      }),
    )
  })
}

function sentText(command: RunAgentInput) {
  const content = command.messages.at(-1)?.content
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content.map((part: { type: string; text?: string }) => part.text ?? '').join('')
}

const card = (name: string) => screen.findByRole('region', { name })

beforeEach(() => {
  csrfStore.set('synthetic-csrf')
  toast.error.mockReset()
  vi.spyOn(window, 'open').mockReturnValue({
    location: { href: 'about:blank' },
    close: vi.fn(),
    focus: vi.fn(),
    closed: false,
  } as unknown as Window)
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it('shows only the start card for a temporary connection problem and sends again once on retry (1-A5)', async () => {
  installChatApi({ textOnly: true })
  const transientItem = wireRequirement({ reason: 'transient' }, { kind: 'none' })
  const api = serve([
    () =>
      Response.json(
        {
          error: {
            code: 'CREDENTIAL_TEMPORARILY_UNAVAILABLE',
            message: 'Confluence에 잠시 연결할 수 없어요.',
            details: { connection: { requirements: [transientItem] } },
          },
        },
        { status: 503 },
      ),
  ])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  const shown = await card('Confluence에 잠시 연결할 수 없어요')
  expect(composer).toHaveValue(question)
  expect(screen.queryByRole('region', { name: '전송하지 못한 메시지' })).not.toBeInTheDocument()
  expect(screen.queryByText('이 메시지 다시 보내기')).not.toBeInTheDocument()

  await user.click(within(shown).getByRole('button', { name: '다시 시도' }))
  expect(await screen.findByText(answer)).toBeVisible()
  expect(api.posts.map(sentText)).toEqual([question, question])
  expect(screen.queryByRole('region', { name: '전송하지 못한 메시지' })).not.toBeInTheDocument()
})

it('keeps the question in the composer and sends it again once, only after the connection is confirmed (1-A2, 1-A3)', async () => {
  installChatApi({ textOnly: true })
  const api = serve([() => refusal([oauthItem])])
  api.ready['srv-1'] = false
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  const shown = await card('Confluence 연결이 필요해요')
  expect(composer).toHaveValue(question)
  expect(within(shown).getByText('보낸 내용은 입력창에 다시 넣어 두었어요.')).toBeVisible()
  expect(screen.queryByText('대화를 시작하세요')).toBeNull()
  expect(toast.error).not.toHaveBeenCalled()

  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  expect(
    await within(shown).findByText(
      '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
    ),
  ).toBeVisible()
  expect(api.posts).toHaveLength(1)

  api.ready['srv-1'] = true
  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(sentText(api.posts[1])).toBe(question)
  expect(api.posts[1].runId).not.toBe(api.posts[0].runId)
  expect(await screen.findByText(answer)).toBeVisible()
  await waitFor(() => expect(screen.queryByRole('region', { name: /Confluence/ })).toBeNull())
  expect(composer).toHaveValue('')

  completeOAuth()
  await act(async () => {})
  expect(api.posts).toHaveLength(2)
})

it('does not send by itself when the composer text changed after the restore (1-A3)', async () => {
  installChatApi({ textOnly: true })
  const api = serve([() => refusal([oauthItem])])
  api.ready['srv-1'] = true
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const shown = await card('Confluence 연결이 필요해요')
  await user.type(composer, ' 표로')

  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  expect(
    await within(shown).findByText('연결됐어요. 고친 내용을 확인하고 보내기를 눌러 주세요.'),
  ).toBeVisible()
  expect(api.posts).toHaveLength(1)
  expect(composer).toHaveValue(question + ' 표로')

  await user.click(composer)
  await user.keyboard('{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(sentText(api.posts[1])).toBe(question + ' 표로')
  await waitFor(() => expect(screen.queryByRole('region', { name: /Confluence/ })).toBeNull())
})

it('keeps a new draft and offers the sent text when the composer was not empty (1-A30)', async () => {
  installChatApi({ textOnly: true })
  const held = Promise.withResolvers<Response>()
  const api = serve([() => held.promise])
  api.ready['srv-1'] = true
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(1))
  await user.type(composer, '새로 쓰던 글')
  await act(async () => held.resolve(refusal([oauthItem])))

  const shown = await card('Confluence 연결이 필요해요')
  expect(composer).toHaveValue('새로 쓰던 글')
  expect(
    within(shown).getByText(
      '입력창에 쓰던 글이 있어서 보낸 글은 넣지 않았어요. 아래에서 복사할 수 있어요.',
    ),
  ).toBeVisible()
  expect(within(shown).getByText(question)).toBeVisible()
  expect(within(shown).getByRole('button', { name: '보낸 글 복사' })).toBeVisible()

  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  expect(
    await within(shown).findByText('연결됐어요. 보낼 내용을 확인한 뒤 직접 보내 주세요.'),
  ).toBeVisible()
  expect(api.posts).toHaveLength(1)
  expect(composer).toHaveValue('새로 쓰던 글')
})

it('keeps the start card in a bounded area that scrolls, with the composer outside it (composer-hint-cards-unbounded)', async () => {
  installChatApi({ textOnly: true })
  serve([() => refusal([oauthItem])])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  const shown = await card('Confluence 연결이 필요해요')
  const area = shown.closest('.max-h-72')
  expect(area).toHaveClass('overflow-y-auto')
  expect(area).not.toHaveClass('min-h-0')
  expect(area?.contains(composer)).toBe(false)
  expect(area?.parentElement).toHaveClass('flex', 'min-h-0', 'flex-col')
  expect(area?.parentElement?.contains(composer)).toBe(true)
})

it('closes the card on cancel and leaves the composer as it is', async () => {
  installChatApi({ textOnly: true })
  const api = serve([() => refusal([oauthItem])])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const shown = await card('Confluence 연결이 필요해요')
  await user.click(within(shown).getByRole('button', { name: '작업 취소' }))
  expect(screen.queryByRole('region', { name: /Confluence/ })).toBeNull()
  expect(composer).toHaveValue(question)
  expect(api.posts).toHaveLength(1)
})

it('shows no card and restores nothing without details.connection (1-A18)', async () => {
  installChatApi({ textOnly: true })
  const api = serve([
    () =>
      Response.json(
        { error: { code: 'credential_binding_required', message: 'Connect first', details: {} } },
        { status: 409 },
      ),
  ])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(1))
  await act(async () => {})
  expect(screen.queryByRole('region', { name: /Confluence/ })).toBeNull()
  expect(composer).toHaveValue('')
})

it('waits for both items before sending again (1-A19)', async () => {
  installChatApi({ textOnly: true })
  const api = serve([() => refusal([oauthItem, ownerItem])])
  api.ready['srv-1'] = false
  api.ready['srv-2'] = false
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const shown = await card('연결이 필요한 도구가 2개 있어요')

  api.ready['srv-1'] = true
  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  await waitFor(() => expect(api.readinessReads).toHaveBeenCalled())
  await act(async () => {})
  expect(api.posts).toHaveLength(1)

  api.ready['srv-2'] = true
  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(sentText(api.posts[1])).toBe(question)
})

it('re-sends once without a readiness match when an item has no resource id (decision 2)', async () => {
  installChatApi({ textOnly: true })
  const hidden = wireRequirement(
    { reason: 'owner_repair', fixable_by: 'owner' },
    { kind: 'notify_owner', owner_has_credential: true },
    { id: null, name: 'Slack' },
  )
  const api = serve([() => refusal([hidden]), () => refusal([hidden])])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const first = await card('Slack 계정 소유자가 다시 연결해야 해요')
  await user.click(within(first).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(api.posts[1].runId).not.toBe(api.posts[0].runId)

  const again = await card('Slack 계정 소유자가 다시 연결해야 해요')
  expect(await within(again).findByText('아직 소유자가 다시 연결하지 않았어요.')).toBeVisible()
  expect(composer).toHaveValue(question)
})

it('leaves the composer alone and regenerates again with the same options (1-A14)', async () => {
  const chat = installChatApi({ textOnly: true })
  const api = serve([null, () => refusal([ownerItem])], {
    snapshot: (body) => {
      const links = body.messageLinks as { messageId: string; parentCheckpointId: string | null }[]
      const reply = links.find((link) => link.messageId === 'assistant-done')
      if (reply && chat.commands.length >= 1) reply.parentCheckpointId = 'checkpoint-before-answer'
      return body
    },
  })
  api.ready['srv-2'] = true
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  expect(await screen.findByText(answer)).toBeVisible()
  const reload = () => screen.getByRole('button', { name: '재생성' })
  await waitFor(() => expect(reload()).toBeEnabled())
  await user.click(reload())

  const shown = await card('Jira 계정 소유자가 다시 연결해야 해요')
  expect(composer).toHaveValue('')
  expect(within(shown).queryByText('보낸 내용은 입력창에 다시 넣어 두었어요.')).toBeNull()
  const moldy = api.posts[1].forwardedProps.moldy
  expect(moldy).toMatchObject({ operation: 'regenerate', checkpointId: 'checkpoint-before-answer' })

  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(3))
  expect(api.posts[2].forwardedProps.moldy).toEqual(moldy)
  expect(api.posts[2].runId).not.toBe(api.posts[1].runId)
  expect(api.posts[2].messages).toEqual([])
  expect(composer).toHaveValue('')
})

it('re-runs a blocked edit with the same text and options (1-A14)', async () => {
  const chat = installChatApi({ textOnly: true })
  const revised = '새로 쓴 질문'
  const turn = (id: string, content: string) => ({
    messages: [
      { id, role: 'user', content },
      { id: id + '-answer', role: 'assistant', content: answer },
    ],
    messageLinks: [
      {
        messageId: id,
        uiMessageId: id + '-stored',
        parentMessageId: null,
        checkpointId: id + '-head',
        parentCheckpointId: id + '-parent',
        siblingCheckpointIds: [],
      },
      {
        messageId: id + '-answer',
        uiMessageId: id + '-answer-stored',
        parentMessageId: id,
        checkpointId: id + '-head',
        parentCheckpointId: null,
        siblingCheckpointIds: [],
      },
    ],
  })
  const api = serve([null, () => refusal([ownerItem])], {
    snapshot: (body) => {
      if (!chat.commands.length) return body
      const id = chat.commands.length === 2 ? 'edited-input' : 'canonical-input'
      return {
        ...body,
        ...turn(id, id === 'edited-input' ? revised : question),
        checkpointId: id + '-head',
        activeTipMessageId: id + '-answer',
      }
    },
  })
  api.ready['srv-2'] = true
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  expect(await screen.findByText(answer)).toBeVisible()
  const editButton = () => {
    const row = screen.getByText(question).closest<HTMLElement>('[data-moldy-message-role="user"]')
    if (!row) throw new Error('Missing user message')
    return within(row).getByRole('button', { name: '편집' })
  }
  await waitFor(() => expect(editButton()).toBeEnabled())
  await user.click(editButton())
  const editor = screen.getByDisplayValue(question)
  await user.clear(editor)
  await user.type(editor, revised)
  await user.click(screen.getByRole('button', { name: '저장' }))

  const shown = await card('Jira 계정 소유자가 다시 연결해야 해요')
  expect(composer).toHaveValue('')
  const moldy = api.posts[1].forwardedProps.moldy
  expect(moldy).toMatchObject({ operation: 'edit', checkpointId: 'canonical-input-parent' })

  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(3))
  expect(api.posts[2].forwardedProps.moldy).toEqual(moldy)
  expect(api.posts[2].runId).not.toBe(api.posts[1].runId)
  expect(sentText(api.posts[2])).toBe(revised)
  expect(await screen.findByText(revised)).toBeVisible()
})

it('shows the card instead of a toast for a queued send and keeps the draft (1-A4)', async () => {
  installChatApi({ textOnly: true })
  const waiting = queuedInput({
    id: 'aa1d6b2c-7a54-4f0e-9c44-6d1b0f3c1a01',
    conversation_id: threadId,
    attachment_ids: [],
    input_payload: { messages: [{ role: 'user', content: '앞선 요청' }] },
  })
  let items = [waiting]
  const accepted = '0c3e7a51-2f7b-4b19-8d8e-5ab0d0e1f202'
  const api = serve(
    [
      () => refusal([oauthItem]),
      (command) => {
        items = [
          ...items,
          queuedInput({
            id: accepted,
            conversation_id: threadId,
            client_request_id: command.runId,
            position: 2,
            attachment_ids: [],
            input_payload: { messages: [{ role: 'user', content: sentText(command) }] },
          }),
        ]
        return new Response(JSON.stringify({ inputId: accepted }), {
          headers: {
            'Content-Type': QUEUE_RECEIPT_MEDIA_TYPE,
            'X-Run-Id': command.runId,
            'X-Moldy-Input-Id': accepted,
            'X-Moldy-Input-Status': 'pending',
            'X-Moldy-Input-Position': '2',
            'X-Moldy-Input-Revision': '1',
          },
        })
      },
    ],
    { runInputs: () => ({ queue_paused: false, items }) },
  )
  api.ready['srv-1'] = true
  const user = userEvent.setup()
  openChat()
  expect(await screen.findByText('앞선 요청')).toBeVisible()
  const composer = screen.getByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  const shown = await card('Confluence 연결이 필요해요')
  expect(api.posts[0].forwardedProps.moldy).toMatchObject({ strategy: 'enqueue' })
  expect(composer).toHaveValue(question)
  expect(within(shown).queryByText('보낸 내용은 입력창에 다시 넣어 두었어요.')).toBeNull()
  expect(toast.error).not.toHaveBeenCalled()
  expect(screen.queryByText('대기열 작업을 완료하지 못함')).toBeNull()

  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(api.posts[1].runId).not.toBe(api.posts[0].runId)
  expect(sentText(api.posts[1])).toBe(question)
  expect(api.posts[1].forwardedProps.moldy).toMatchObject({ strategy: 'enqueue' })
  await waitFor(() => expect(composer).toHaveValue(''))
  expect(toast.error).not.toHaveBeenCalled()
})

it('sends the question again once after the key is registered (1-A17)', async () => {
  installChatApi({ textOnly: true })
  const keyItem = wireRequirement(
    {},
    { kind: 'api_key', definition_key: 'tavily_api_key' },
    { type: 'tool', id: 'tool-1', name: 'Tavily' },
  )
  const api = serve([() => refusal([keyItem])])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const shown = await card('Tavily 연결이 필요해요')
  await user.click(within(shown).getByRole('button', { name: '키 등록하기' }))
  const dialog = screen.getByRole('dialog', { name: 'create:tool-1' })
  expect(within(dialog).getByText('키는 채팅에 붙여 넣지 마세요.')).toBeVisible()

  api.ready['tool-1'] = true
  await user.click(within(dialog).getByRole('button', { name: 'save-key' }))
  await user.click(within(dialog).getByRole('button', { name: 'save-key' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(sentText(api.posts[1])).toBe(question)
  await act(async () => {})
  expect(api.posts).toHaveLength(2)
})

const waitingInput = () =>
  queuedInput({
    id: 'aa1d6b2c-7a54-4f0e-9c44-6d1b0f3c1a01',
    conversation_id: threadId,
    attachment_ids: [],
    input_payload: { messages: [{ role: 'user', content: '앞선 요청' }] },
  })

function queueServer() {
  const items = [waitingInput()]
  let seq = 0
  return {
    runInputs: () => ({ queue_paused: false, items }),
    accept(command: RunAgentInput) {
      seq += 1
      const id = `0c3e7a51-2f7b-4b19-8d8e-5ab0d0e1f2${String(seq).padStart(2, '0')}`
      items.push(
        queuedInput({
          id,
          conversation_id: threadId,
          client_request_id: command.runId,
          position: items.length + 1,
          attachment_ids: [],
          input_payload: { messages: [{ role: 'user', content: sentText(command) }] },
        }),
      )
      return new Response(JSON.stringify({ inputId: id }), {
        headers: {
          'Content-Type': QUEUE_RECEIPT_MEDIA_TYPE,
          'X-Run-Id': command.runId,
          'X-Moldy-Input-Id': id,
          'X-Moldy-Input-Status': 'pending',
          'X-Moldy-Input-Position': String(items.length),
          'X-Moldy-Input-Revision': '1',
        },
      })
    },
  }
}

async function openQueueChat() {
  openChat()
  expect(await screen.findByText('앞선 요청')).toBeVisible()
  const composer = screen.getByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  return composer
}

const hiddenOwner = wireRequirement(
  { reason: 'owner_repair', fixable_by: 'owner' },
  { kind: 'notify_owner', owner_has_credential: true },
  { id: null, name: 'Slack' },
)

it('opens a later refused card without the check-failed line after the re-check re-run was accepted (start-recheck-flag-leak)', async () => {
  installChatApi({ textOnly: true })
  const queue = queueServer()
  const api = serve(
    [
      () => refusal([hiddenOwner]),
      (command) => queue.accept(command),
      () => refusal([hiddenOwner]),
    ],
    { runInputs: queue.runInputs },
  )
  const user = userEvent.setup()
  const composer = await openQueueChat()
  await user.type(composer, question + '{Enter}')
  const first = await card('Slack 계정 소유자가 다시 연결해야 해요')
  await user.click(within(first).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))
  await waitFor(() => expect(composer).toHaveValue(''))
  await waitFor(() => expect(screen.queryByRole('region', { name: /Slack/ })).toBeNull())

  await user.type(composer, '다른 질문{Enter}')
  const later = await card('Slack 계정 소유자가 다시 연결해야 해요')
  await waitFor(() => expect(api.posts).toHaveLength(3))
  expect(within(later).queryByText('아직 소유자가 다시 연결하지 않았어요.')).toBeNull()
})

it('lets a blocked login window replace the line of a refused re-check (copy-3)', async () => {
  installChatApi({ textOnly: true })
  const hiddenOauth = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' }, { id: null })
  const api = serve([() => refusal([hiddenOauth]), () => refusal([hiddenOauth])])
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  const first = await card('Confluence 연결이 필요해요')
  await user.click(within(first).getByRole('button', { name: 'Confluence 연결하기' }))
  await within(first).findByText('열린 창에서 연결을 마쳐 주세요.')
  await user.click(within(first).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.posts).toHaveLength(2))

  const again = await card('Confluence 연결이 필요해요')
  expect(
    await within(again).findByText(
      '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
    ),
  ).toBeVisible()
  vi.mocked(window.open).mockReturnValue(null)
  await user.click(within(again).getByRole('button', { name: 'Confluence 연결하기' }))
  expect(
    await within(again).findByText(
      '로그인 창이 차단됐어요. 브라우저에서 팝업을 허용한 뒤 연결 버튼을 다시 눌러 주세요.',
    ),
  ).toBeVisible()
})

it('never sends text typed while the queued send was in flight (start-queue-baseline-includes-typing)', async () => {
  installChatApi({ textOnly: true })
  const queue = queueServer()
  const held = Promise.withResolvers<Response>()
  const api = serve([() => held.promise], { runInputs: queue.runInputs })
  api.ready['srv-1'] = true
  const user = userEvent.setup()
  const composer = await openQueueChat()
  await user.type(composer, question + '{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(1))
  await user.type(composer, ' 추가')
  expect(composer).toHaveValue(question + ' 추가')
  await act(async () => held.resolve(refusal([oauthItem])))

  const shown = await card('Confluence 연결이 필요해요')
  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  expect(
    await within(shown).findByText('연결됐어요. 보낼 내용을 확인한 뒤 직접 보내 주세요.'),
  ).toBeVisible()
  expect(api.posts).toHaveLength(1)
  expect(composer).toHaveValue(question + ' 추가')
})

it('closes the card once the blocked question is queued from the composer (cross-stale-start-card-after-queue-accept)', async () => {
  installChatApi({ textOnly: true })
  const queue = queueServer()
  const api = serve([() => refusal([oauthItem]), (command) => queue.accept(command)], {
    runInputs: queue.runInputs,
  })
  const user = userEvent.setup()
  const composer = await openQueueChat()
  await user.type(composer, question + '{Enter}')
  await card('Confluence 연결이 필요해요')

  api.ready['srv-1'] = true
  await user.click(composer)
  await user.keyboard('{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(2))
  expect(sentText(api.posts[1])).toBe(question)
  await waitFor(() => expect(screen.queryByRole('region', { name: /Confluence/ })).toBeNull())
})
