import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { announceConnectionRequired } from '@/lib/chat/connection-required-signal'
import type { AgentReadiness } from '@/lib/types/readiness'

import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { StartConnectionCard, useStartConnectionCard } from '../start-connection-card'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
}))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('@/lib/api/credential-bindings', () => ({
  credentialBindingsApi: { bind: vi.fn(), list: vi.fn(), unbind: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const conversationId = 'conversation-1'

function ready(...ids: string[]): AgentReadiness {
  return {
    overall: ids.length === 2 ? 'ready' : 'needs_connection',
    items: ['srv-1', 'srv-2'].map((id) => ({
      kind: 'mcp_server',
      id,
      name: 'x',
      required: true,
      result: ids.includes(id) ? 'ready' : 'connect_by_me',
    })),
  }
}

function fakeRuntime() {
  let composer = { text: '', attachments: [] as { id: string }[], runConfig: { custom: {} } }
  const thread = {
    composer: {
      getState: () => composer,
      setText: vi.fn((text: string) => {
        composer = { ...composer, text }
      }),
      send: vi.fn(),
    },
    getState: () => ({ isRunning: false, messages: [] }),
    subscribe: () => () => {},
  }
  return {
    runtime: { thread } as never,
    send: thread.composer.send,
    attach(id: string) {
      composer = { ...composer, attachments: [...composer.attachments, { id }] }
    },
    detach(id: string) {
      composer = { ...composer, attachments: composer.attachments.filter((item) => item.id !== id) }
    },
  }
}

function Harness({ fake }: { readonly fake: ReturnType<typeof fakeRuntime> }) {
  const { card, resend, clear } = useStartConnectionCard({
    conversationId,
    runtime: fake.runtime,
    retryInput: vi.fn(async () => {}),
  })
  return card ? (
    <StartConnectionCard card={card} agentId="agent-1" onResend={resend} onDismiss={clear} />
  ) : null
}

const items = [
  connectionRequirement(
    { reason: 'expired' },
    { kind: 'oauth', credential_id: 'cred-1' },
    { id: 'srv-1', name: 'Confluence' },
  ),
  connectionRequirement(
    { reason: 'expired' },
    { kind: 'oauth', credential_id: 'cred-2' },
    { id: 'srv-2', name: 'Jira' },
  ),
]

async function connect(name: string, credentialId: string, readyIds: string[]) {
  readiness.get.mockResolvedValue(ready(...readyIds))
  const row = screen.getAllByRole('listitem').find((item) => item.textContent?.includes(name))
  if (!row) throw new Error(`No row for ${name}`)
  await userEvent.click(within(row).getByRole('button', { name: '다시 연결하기' }))
  await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
  const calls = readiness.get.mock.calls.length
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId },
        origin: window.location.origin,
      }),
    )
  })
  await waitFor(() => expect(readiness.get.mock.calls.length).toBeGreaterThan(calls))
  await waitFor(() => expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull())
}

let open: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  open = vi.spyOn(window, 'open').mockReturnValue({
    location: { href: 'about:blank' },
    close: vi.fn(),
    focus: vi.fn(),
    closed: false,
  } as unknown as Window)
  credentials.startOAuth2.mockResolvedValue({
    authorization_url: 'https://auth.example',
    state: 's',
  })
  credentials.list.mockResolvedValue([])
  credentials.listTypes.mockResolvedValue([])
})

afterEach(() => open.mockRestore())

describe('start card with several keys (1-A3, C01)', () => {
  for (const order of [
    [
      ['Jira', 'cred-2'],
      ['Confluence', 'cred-1'],
    ],
    [
      ['Confluence', 'cred-1'],
      ['Jira', 'cred-2'],
    ],
  ] as const) {
    it(`sends once after the last of two connections (${order[0][0]} first), when a file added in between was removed again`, async () => {
      const fake = fakeRuntime()
      render(<Harness fake={fake} />)
      act(() =>
        announceConnectionRequired({
          conversationId,
          requirements: items,
          command: {
            kind: 'send',
            activate: true,
            text: '회의록 요약해 줘',
            attachmentIds: [],
            resourceContext: [],
          },
          status: 409,
          code: 'credential_binding_required',
        }),
      )
      await connect(order[0][0], order[0][1], [order[0][1] === 'cred-1' ? 'srv-1' : 'srv-2'])
      fake.attach('local-new')
      fake.detach('local-new')
      expect(fake.send).not.toHaveBeenCalled()
      await connect(order[1][0], order[1][1], ['srv-1', 'srv-2'])
      await waitFor(() => expect(fake.send).toHaveBeenCalledOnce())
    })

    it(`waits for the user when a file was added before the last connection (${order[0][0]} first)`, async () => {
      const fake = fakeRuntime()
      render(<Harness fake={fake} />)
      act(() =>
        announceConnectionRequired({
          conversationId,
          requirements: items,
          command: {
            kind: 'send',
            activate: true,
            text: '회의록 요약해 줘',
            attachmentIds: [],
            resourceContext: [],
          },
          status: 409,
          code: 'credential_binding_required',
        }),
      )
      await connect(order[0][0], order[0][1], [order[0][1] === 'cred-1' ? 'srv-1' : 'srv-2'])
      fake.attach('local-new')
      await connect(order[1][0], order[1][1], ['srv-1', 'srv-2'])
      await screen.findByText('연결됐어요. 고친 내용을 확인하고 보내기를 눌러 주세요.')
      expect(fake.send).not.toHaveBeenCalled()
    })
  }
})
