import { beforeEach, describe, expect, it, vi } from 'vitest'

import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  connectionReadinessVerdict,
  type ConnectionReadinessVerdict,
  type ConnectionRequirement,
  type ConnectionSurface,
} from '@/lib/chat/connection-requirement'
import type { AgentReadiness } from '@/lib/types/readiness'

import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'

import { ConnectionActions } from '../connection-actions'

const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
  get: vi.fn(),
  update: vi.fn(),
}))
const bindings = vi.hoisted(() => ({ bind: vi.fn(), list: vi.fn(), unbind: vi.fn() }))
const tools = vi.hoisted(() => ({ get: vi.fn() }))
const readinessCheck = vi.hoisted(() => ({
  check:
    vi.fn<
      (
        requirements: readonly ConnectionRequirement[],
        options: { readonly surface: ConnectionSurface; readonly completed?: ReadonlySet<number> },
      ) => Promise<ConnectionReadinessVerdict>
    >(),
}))
vi.mock('@/lib/api/tools', () => ({ toolsApi: tools }))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: {} }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('@/lib/api/credential-bindings', () => ({ credentialBindingsApi: bindings }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../use-connection-readiness', () => ({
  useConnectionReadinessCheck: () => ({
    check: readinessCheck.check,
    definitionKey: async () => null,
  }),
}))

const item = (id: string, name: string) =>
  connectionRequirement({}, { kind: 'binding' }, { id, name })
const confluence = item('srv-1', 'Confluence')
const jira = item('srv-2', 'Jira')
const notion = item('srv-3', 'Notion')

function readinessOf(ready: readonly string[], missing: readonly string[] = []): AgentReadiness {
  return {
    overall: missing.length ? 'needs_connection' : 'ready',
    items: [
      ...ready.map((id) => ({
        kind: 'mcp_server' as const,
        id,
        name: 'x',
        required: true,
        result: 'ready' as const,
      })),
      ...missing.map((id) => ({
        kind: 'mcp_server' as const,
        id,
        name: 'x',
        required: true,
        result: 'connect_by_me' as const,
      })),
    ],
  }
}

function answer(readiness: AgentReadiness | null) {
  return (
    requirements: readonly ConnectionRequirement[],
    options: { readonly surface: ConnectionSurface; readonly completed?: ReadonlySet<number> },
  ) =>
    Promise.resolve(
      connectionReadinessVerdict(requirements, readiness, {
        ...options,
        read: readiness ? 'ok' : 'failed',
      }),
    )
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

async function connect(row: HTMLElement, name: string) {
  await userEvent.click(within(row).getByRole('button', { name: `${name} 연결하기` }))
  await userEvent.click(await screen.findByRole('button', { name: '내 계정 연결' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  credentials.list.mockResolvedValue([
    {
      id: 'c-9',
      name: '내 계정',
      definition_key: 'mcp_oauth2',
      status: 'active',
      is_system: false,
    },
  ])
  credentials.listTypes.mockResolvedValue([])
  bindings.bind.mockResolvedValue({ id: 'b-1' })
  tools.get.mockResolvedValue({ id: 'tool-1', credential_mode: 'per_user', credential_id: null })
  readinessCheck.check.mockImplementation(answer(readinessOf([])))
})

describe('done marks follow the requirement, not its row', () => {
  it('keeps the remaining items open when the list is replaced without a new refusal', async () => {
    const onOpenCountChange = vi.fn()
    const { rerender } = render(
      <ConnectionActions
        requirements={[confluence, jira, notion]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
      />,
    )
    readinessCheck.check.mockImplementation(answer(readinessOf(['srv-1'])))
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(screen.getAllByRole('listitem')[0]).toHaveTextContent('Confluence 연결을 마쳤어요'),
    )
    expect(onOpenCountChange).toHaveBeenLastCalledWith(2)

    rerender(
      <ConnectionActions
        requirements={[jira, notion]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
      />,
    )

    const [jiraRow, notionRow] = screen.getAllByRole('listitem')
    expect(jiraRow).toHaveTextContent('Jira 연결이 필요해요')
    expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
    expect(within(notionRow).getByRole('button', { name: 'Notion 연결하기' })).toBeEnabled()
    expect(screen.queryByText(/연결을 마쳤어요/)).toBeNull()
    await waitFor(() => expect(onOpenCountChange).toHaveBeenLastCalledWith(2))
  })
})

describe('a pending verdict reopens a finished item', () => {
  it('reopens the item when 다시 확인 finds it still not connected', async () => {
    const onOpenCountChange = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, jira]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
      />,
    )
    readinessCheck.check.mockImplementation(answer(null))
    await connect(screen.getAllByRole('listitem')[1], 'Jira')
    expect(
      await screen.findByText(
        '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeVisible()
    expect(screen.getAllByRole('listitem')[1]).toHaveTextContent('Jira 연결을 마쳤어요')

    readinessCheck.check.mockImplementation(answer(readinessOf([], ['srv-1', 'srv-2'])))
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(2))

    const jiraRow = screen.getAllByRole('listitem')[1]
    await waitFor(() => expect(jiraRow).toHaveTextContent('Jira 연결이 필요해요'))
    expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
    expect(onOpenCountChange).toHaveBeenLastCalledWith(2)
  })

  it('reopens the item an older completion check found pending after a newer check took over', async () => {
    const onOpenCountChange = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, jira]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
      />,
    )
    const first = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => first.promise)
    await connect(screen.getAllByRole('listitem')[1], 'Jira')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(1))
    const [firstRequirements, firstOptions] = readinessCheck.check.mock.calls[0]

    const second = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => second.promise)
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(2))
    const [secondRequirements, secondOptions] = readinessCheck.check.mock.calls[1]

    first.resolve(
      connectionReadinessVerdict(firstRequirements, readinessOf([], ['srv-2']), {
        ...firstOptions,
        read: 'ok',
      }),
    )
    second.resolve(
      connectionReadinessVerdict(secondRequirements, null, { ...secondOptions, read: 'failed' }),
    )

    const jiraRow = screen.getAllByRole('listitem')[1]
    await waitFor(() => expect(jiraRow).toHaveTextContent('Jira 연결이 필요해요'))
    expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()
    expect(screen.getAllByRole('listitem')[0]).toHaveTextContent('Confluence 연결을 마쳤어요')
    await waitFor(() => expect(onOpenCountChange).toHaveBeenLastCalledWith(1))
  })

  it('keeps an item a newer check confirmed when an older check reports it pending late', async () => {
    const onOpenCountChange = vi.fn()
    const onAllDone = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, jira]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
        onAllDone={onAllDone}
      />,
    )
    const first = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => first.promise)
    await connect(screen.getAllByRole('listitem')[1], 'Jira')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(1))
    const [firstRequirements, firstOptions] = readinessCheck.check.mock.calls[0]

    const second = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => second.promise)
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(2))
    const [secondRequirements, secondOptions] = readinessCheck.check.mock.calls[1]

    second.resolve(
      connectionReadinessVerdict(secondRequirements, readinessOf(['srv-1', 'srv-2']), {
        ...secondOptions,
        read: 'ok',
      }),
    )
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    first.resolve(
      connectionReadinessVerdict(firstRequirements, readinessOf(['srv-1'], ['srv-2']), {
        ...firstOptions,
        read: 'ok',
      }),
    )
    await first.promise
    await new Promise((done) => setTimeout(done, 0))

    const [confluenceRow, jiraRow] = screen.getAllByRole('listitem')
    expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요')
    expect(jiraRow).toHaveTextContent('Jira 연결을 마쳤어요')
    expect(within(jiraRow).queryByRole('button', { name: 'Jira 연결하기' })).toBeNull()
    expect(onOpenCountChange).toHaveBeenLastCalledWith(0)
  })

  it('marks every item done when the newest check finds them all connected after an older one reopened an item', async () => {
    const onOpenCountChange = vi.fn()
    const onAllDone = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, jira]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
        onAllDone={onAllDone}
      />,
    )
    const first = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => first.promise)
    await connect(screen.getAllByRole('listitem')[1], 'Jira')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(1))
    const [firstRequirements, firstOptions] = readinessCheck.check.mock.calls[0]

    const second = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => second.promise)
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(2))
    const [secondRequirements, secondOptions] = readinessCheck.check.mock.calls[1]

    first.resolve(
      connectionReadinessVerdict(firstRequirements, readinessOf(['srv-1'], ['srv-2']), {
        ...firstOptions,
        read: 'ok',
      }),
    )
    await waitFor(() =>
      expect(screen.getAllByRole('listitem')[1]).toHaveTextContent('Jira 연결이 필요해요'),
    )
    second.resolve(
      connectionReadinessVerdict(secondRequirements, readinessOf(['srv-1', 'srv-2']), {
        ...secondOptions,
        read: 'ok',
      }),
    )
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))

    const [confluenceRow, jiraRow] = screen.getAllByRole('listitem')
    expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요')
    await waitFor(() => expect(jiraRow).toHaveTextContent('Jira 연결을 마쳤어요'))
    expect(within(jiraRow).queryByRole('button', { name: 'Jira 연결하기' })).toBeNull()
    expect(onOpenCountChange).toHaveBeenLastCalledWith(0)
  })

  it('leaves a row the user never connected open when the check finds the card ready', async () => {
    const optional = connectionRequirement(
      { required: false },
      { kind: 'binding' },
      { id: 'srv-3', name: 'Notion' },
    )
    const onOpenCountChange = vi.fn()
    const onAllDone = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, optional]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
        onAllDone={onAllDone}
      />,
    )
    readinessCheck.check.mockImplementation(answer(readinessOf(['srv-1'])))
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))

    const [confluenceRow, notionRow] = screen.getAllByRole('listitem')
    expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요')
    expect(notionRow).not.toHaveTextContent('Notion 연결을 마쳤어요')
    expect(within(notionRow).getByRole('button', { name: 'Notion 연결하기' })).toBeEnabled()
    expect(onOpenCountChange).toHaveBeenLastCalledWith(1)
  })

  it('keeps an item finished after an older check began when that check reports it pending', async () => {
    const onOpenCountChange = vi.fn()
    render(
      <ConnectionActions
        requirements={[confluence, jira]}
        surface="start"
        agentId="agent-1"
        onOpenCountChange={onOpenCountChange}
      />,
    )
    const first = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => first.promise)
    await connect(screen.getAllByRole('listitem')[1], 'Jira')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(1))
    const [firstRequirements, firstOptions] = readinessCheck.check.mock.calls[0]

    const second = deferred<ConnectionReadinessVerdict>()
    readinessCheck.check.mockImplementationOnce(() => second.promise)
    await connect(screen.getAllByRole('listitem')[0], 'Confluence')
    await waitFor(() => expect(readinessCheck.check).toHaveBeenCalledTimes(2))
    const [secondRequirements, secondOptions] = readinessCheck.check.mock.calls[1]

    first.resolve(
      connectionReadinessVerdict(firstRequirements, readinessOf(['srv-2'], ['srv-1']), {
        ...firstOptions,
        read: 'ok',
      }),
    )
    second.resolve(
      connectionReadinessVerdict(secondRequirements, null, { ...secondOptions, read: 'failed' }),
    )

    await screen.findByText('지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.')
    const [confluenceRow, jiraRow] = screen.getAllByRole('listitem')
    expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요')
    expect(jiraRow).toHaveTextContent('Jira 연결을 마쳤어요')
    expect(onOpenCountChange).toHaveBeenLastCalledWith(0)
  })
})
