import { useSyncExternalStore, type ReactNode } from 'react'
import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  connectionRequirement,
  wireRequirement,
} from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { ApiError } from '@/lib/api/client'
import type { ConnectionSurface } from '@/lib/chat/connection-requirement'
import { connectionWaitListSchema } from '@/lib/chat/connection-wait'
import {
  createConnectionWaitStore,
  type ConnectionWaitStore,
} from '@/lib/chat/connection-wait-store'
import type { CredentialRequirement, SkillCredentialBinding } from '@/lib/types/marketplace'

import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { ConnectionRequiredCard } from '../connection-required-card'
import { ConnectionWaitCard } from '../connection-wait-card'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const skillKeys = vi.hoisted(() => ({
  listRequirements: vi.fn(),
  listBindings: vi.fn(),
  runKeys: vi.fn(),
}))
const credentials = vi.hoisted(() => ({ list: vi.fn() }))
const panel = vi.hoisted(() => ({
  shown: [] as {
    skillId: string
    allowCreate?: boolean
    createNotice?: unknown
    usableOnly?: boolean
    showIntro?: boolean
  }[],
  finish: (() => {}) as (saved: boolean) => void,
  report: (() => {}) as (saved: Promise<boolean>) => void,
}))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/marketplace', () => ({ skillCredentialApi: skillKeys }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/skill/skill-credential-bindings-panel', () => ({
  SkillCredentialBindingsPanel: ({
    skillId,
    allowCreate,
    createNotice,
    usableOnly,
    showIntro,
    onBindingSave,
  }: {
    readonly skillId: string
    readonly allowCreate?: boolean
    readonly createNotice?: ReactNode
    readonly usableOnly?: boolean
    readonly showIntro?: boolean
    readonly onBindingSave?: (saved: Promise<boolean>) => void
  }) => {
    panel.shown.push({ skillId, allowCreate, createNotice, usableOnly, showIntro })
    panel.report = (saved) => onBindingSave?.(saved)
    return (
      <>
        <button type="button" onClick={() => onBindingSave?.(Promise.resolve(true))}>
          save binding
        </button>
        <button
          type="button"
          onClick={() =>
            onBindingSave?.(
              new Promise<boolean>((resolve) => {
                panel.finish = resolve
              }),
            )
          }
        >
          start saving
        </button>
      </>
    )
  },
}))

const skillKey = connectionRequirement(
  { phase: 'launch', tool_names: [] },
  { kind: 'api_key', definition_key: null },
  { type: 'skill', id: 'skill-1', name: 'CRM 보고서' },
)

function requirement(overrides: Partial<CredentialRequirement> = {}): CredentialRequirement {
  return {
    key: 'crm_login',
    definition_key: 'http_bearer',
    required: true,
    label: 'CRM',
    fields: ['token'],
    injection: 'env',
    scope: 'user',
    ...overrides,
  }
}

function binding(requirementKey: string, credentialId: string): SkillCredentialBinding {
  return {
    id: `binding-${requirementKey}`,
    requirement_key: requirementKey,
    credential_id: credentialId,
    scope: 'skill',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

function credential(id: string, status = 'active', definitionKey = 'http_bearer') {
  return { id, name: id, definition_key: definitionKey, status, is_system: false }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

beforeEach(() => {
  vi.clearAllMocks()
  panel.shown = []
  panel.finish = () => {}
  panel.report = () => {}
  readiness.get.mockResolvedValue({
    overall: 'ready',
    items: [{ kind: 'skill', id: 'skill-1', name: 'CRM 보고서', required: true, result: 'ready' }],
  })
  skillKeys.listRequirements.mockResolvedValue([requirement()])
  skillKeys.listBindings.mockResolvedValue([binding('crm_login', 'c-1')])
  skillKeys.runKeys.mockRejectedValue(new ApiError(404, 'SKILL_NOT_FOUND', 'not linked', null))
  credentials.list.mockResolvedValue([credential('c-1')])
})

function renderCard(onAllDone = vi.fn(), surface: ConnectionSurface = 'failed') {
  render(
    <ConnectionRequiredCard
      requirements={[skillKey]}
      surface={surface}
      agentId="agent-1"
      onAllDone={surface === 'failed' ? onAllDone : undefined}
      onRecheck={surface === 'failed' ? vi.fn() : undefined}
      onCancel={vi.fn()}
    />,
  )
  return onAllDone
}

function skillWaitStore() {
  const skillWire = wireRequirement(
    { phase: 'launch', tool_names: [] },
    { kind: 'api_key', definition_key: null },
    { type: 'skill', id: 'skill-1', name: 'CRM 보고서' },
  )
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        wait_id: 'wait-skill',
        target_kind: 'retry',
        status: 'waiting',
        continuation: null,
        last_outcome: null,
        continuation_run_id: null,
        requirements: [skillWire],
        expires_at: '2026-12-15T09:00:00Z',
        input_text: null,
      }),
    ),
  )
  const store = createConnectionWaitStore('conversation-1', () => ({
    onEnded: vi.fn(),
    onGone: vi.fn(),
    restoreText: () => ({ kind: 'restored', hadAttachments: false }),
  }))
  store.sync(
    connectionWaitListSchema.parse([
      {
        waitId: 'wait-skill',
        targetKind: 'retry',
        status: 'waiting',
        continuation: null,
        lastOutcome: null,
        sourceRunId: 'run-failed',
        inputId: 'input-failed',
        continuationRunId: null,
        requirements: [skillWire],
      },
    ]),
  )
  return store
}

async function saveAndClose() {
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '키 등록하기' }))
  const dialog = await screen.findByRole('dialog')
  await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
  await user.keyboard('{Escape}')
  return dialog
}

describe('skill key requirement (3-6)', () => {
  it('asks for the skill key with the key copy and the key warning', () => {
    renderCard()
    expect(screen.getByText('CRM 보고서 키를 등록해 주세요')).toBeInTheDocument()
    expect(
      screen.getByText(
        '요청을 처리하려면 CRM 보고서에 쓸 키를 등록해 주세요. 등록을 마치면 이어서 진행할게요.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByText('키는 채팅에 붙여 넣지 마세요.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '키 등록하기' })).toBeInTheDocument()
  })

  it('opens the skill credential bindings panel and continues after a saved binding', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('CRM 보고서 키 등록')).toBeInTheDocument()
    expect(
      within(dialog).getByText(
        '이 스킬에 쓸 키를 고르거나 새로 등록해 주세요. 마친 뒤 대화상자를 닫으면 이어서 진행할게요.',
      ),
    ).toBeInTheDocument()
    expect(panel.shown.at(-1)).toEqual({
      skillId: 'skill-1',
      allowCreate: true,
      createNotice: '키는 채팅에 붙여 넣지 마세요.',
      usableOnly: true,
      showIntro: false,
    })
    await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
    expect(onAllDone).not.toHaveBeenCalled()
    await user.keyboard('{Escape}')

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(skillKeys.listBindings).toHaveBeenCalledWith('skill-1')
  })

  it('closes the key dialog from a close button at its bottom and goes on as Escape does', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
    const footerClose = within(dialog)
      .getAllByRole('button', { name: '닫기' })
      .find((button) => button.getAttribute('data-slot') !== 'dialog-close')
    if (!footerClose) throw new Error('the key dialog has no close button at its bottom')
    await user.click(footerClose)

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('says a wait goes on as soon as the key is saved where the server continues it', async () => {
    const store = skillWaitStore()
    function WaitCard({ waits }: { readonly waits: ConnectionWaitStore }) {
      const [wait] = useSyncExternalStore(waits.subscribe, waits.getSnapshot)
      return wait ? (
        <ConnectionWaitCard store={waits} wait={wait} agentId="agent-1" surface="failed" />
      ) : null
    }
    const user = userEvent.setup()
    render(<WaitCard waits={store} />)

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))

    const dialog = await screen.findByRole('dialog')
    expect(
      within(dialog).getByText(
        '이 스킬에 쓸 키를 고르거나 새로 등록해 주세요. 필요한 키를 모두 저장하면 바로 이어서 진행해요.',
      ),
    ).toBeInTheDocument()
    expect(within(dialog).queryByText(/대화상자를 닫으면/)).toBeNull()
  })

  it('shows a saved key as finished on a card that does not continue and drops its button', async () => {
    const done = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[skillKey]}
        surface="noContinue"
        agentId="agent-1"
        onItemDone={done}
      />,
    )

    await saveAndClose()

    await waitFor(() => expect(done).toHaveBeenCalledTimes(1))
    const card = screen.getByRole('region', { name: 'CRM 보고서 연결을 마쳤어요' })
    expect(within(card).getByText('다시 요청해 주세요.')).toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: '키 등록하기' })).toBeNull()
  })

  it('does not continue when the panel is closed without a saved binding', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await screen.findByRole('dialog')
    await user.keyboard('{Escape}')

    expect(
      await screen.findByText('연결 대화상자를 닫았어요. 다시 연결하거나 작업을 취소할 수 있어요.'),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it.each([
    [
      'another required key is still missing',
      () =>
        skillKeys.listRequirements.mockResolvedValue([requirement(), requirement({ key: 'tax' })]),
    ],
    ['the saved binding was cleared again', () => skillKeys.listBindings.mockResolvedValue([])],
    [
      'the bound key cannot be used',
      () => credentials.list.mockResolvedValue([credential('c-1', 'auth_needed')]),
    ],
    [
      'the bound key is of another kind',
      () => credentials.list.mockResolvedValue([credential('c-1', 'active', 'weather_api')]),
    ],
  ])('does not continue when %s after a save', async (_case, arrange) => {
    arrange()
    const onAllDone = renderCard()

    await saveAndClose()

    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })

  it.each([
    ['the requirements', () => skillKeys.listRequirements.mockRejectedValue(new Error('down'))],
    ['the bindings', () => skillKeys.listBindings.mockRejectedValue(new Error('down'))],
    ['the keys', () => credentials.list.mockRejectedValue(new Error('down'))],
  ])('does not continue when %s cannot be read after a save', async (_case, arrange) => {
    arrange()
    const onAllDone = renderCard()

    await saveAndClose()

    expect(
      await screen.findByText(
        '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '다시 확인' })).toBeInTheDocument()
  })

  it('continues when only keys the run never reads are left', async () => {
    skillKeys.listRequirements.mockResolvedValue([
      requirement(),
      requirement({ key: 'region', injection: 'config' }),
      requirement({ key: 'shared', scope: 'manual' }),
      requirement({ key: 'extra', required: false }),
    ])
    const onAllDone = renderCard()

    await saveAndClose()

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it('asks for the key and a new request where the request is not continued', async () => {
    const user = userEvent.setup()
    renderCard(vi.fn(), 'noContinue')
    expect(screen.getByText('CRM 보고서 키를 등록해 주세요')).toBeInTheDocument()
    expect(
      screen.getByText('CRM 보고서에 쓸 키를 등록한 뒤 다시 요청해 주세요.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/계정을 연결/)).toBeNull()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))

    const dialog = await screen.findByRole('dialog')
    expect(
      within(dialog).getByText(
        '이 스킬에 쓸 키를 고르거나 새로 등록해 주세요. 마친 뒤 다시 요청해 주세요.',
      ),
    ).toBeInTheDocument()
    expect(within(dialog).queryByText(/이어서 진행할게요/)).toBeNull()
  })

  function renderNoContinue() {
    const done = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[skillKey]}
        surface="noContinue"
        agentId="agent-1"
        onItemDone={done}
        onCancel={vi.fn()}
      />,
    )
    return done
  }

  it.each([
    ['the keys can be read', () => {}],
    ['the keys cannot be read', () => skillKeys.listBindings.mockRejectedValue(new Error('down'))],
  ])(
    'settles a card that does not continue once a key is saved when %s',
    async (_case, arrange) => {
      arrange()
      const done = renderNoContinue()

      await saveAndClose()

      await waitFor(() => expect(done).toHaveBeenCalledTimes(1))
      expect(screen.queryByText(/다시 확인/)).toBeNull()
      expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull()
      expect(skillKeys.listBindings).toHaveBeenCalledWith('skill-1')
    },
  )

  it('tells a card that does not continue when the saved keys are still not enough', async () => {
    skillKeys.listRequirements.mockResolvedValue([requirement(), requirement({ key: 'tax' })])
    const done = renderNoContinue()

    await saveAndClose()

    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(done).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: '다시 확인' })).toBeNull()
  })

  it('lets a close from before the dialog was opened again decide nothing', async () => {
    let release: (bindings: SkillCredentialBinding[]) => void = () => {}
    skillKeys.listBindings.mockReturnValueOnce(
      new Promise((resolve) => {
        release = resolve
      }),
    )
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await saveAndClose()
    expect(await screen.findByText('연결을 확인하고 있어요.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const reopened = await screen.findByRole('dialog')
    await act(async () => {
      release([binding('crm_login', 'c-1')])
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(onAllDone).not.toHaveBeenCalled()
    expect(reopened).toBeInTheDocument()
    expect(screen.getByText('연결 대화상자에서 연결을 마쳐 주세요.')).toBeInTheDocument()

    await user.keyboard('{Escape}')

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(skillKeys.listBindings).toHaveBeenCalledTimes(2)
  })

  it.each([
    [true, null],
    [false, '연결 대화상자를 닫았어요. 다시 연결하거나 작업을 취소할 수 있어요.'],
  ])('waits for a save still running when the dialog closes (saved: %s)', async (saved, status) => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'start saving' }))
    await user.keyboard('{Escape}')
    expect(await screen.findByText('연결을 확인하고 있어요.')).toBeInTheDocument()
    expect(skillKeys.listBindings).not.toHaveBeenCalled()

    await act(async () => {
      panel.finish(saved)
    })

    if (status === null) {
      await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    } else {
      expect(await screen.findByText(status)).toBeInTheDocument()
      expect(onAllDone).not.toHaveBeenCalled()
      expect(skillKeys.listBindings).not.toHaveBeenCalled()
    }
  })

  it('goes on with a later save while an earlier one never answers', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'start saving' }),
    )
    await user.keyboard('{Escape}')
    expect(await screen.findByText('연결을 확인하고 있어요.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'save binding' }),
    )
    await user.keyboard('{Escape}')

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(skillKeys.listBindings).toHaveBeenCalledTimes(1)
  })

  it('decides again when a save the closed dialog started is reported late', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await screen.findByRole('dialog')
    await user.keyboard('{Escape}')
    expect(
      await screen.findByText('연결 대화상자를 닫았어요. 다시 연결하거나 작업을 취소할 수 있어요.'),
    ).toBeInTheDocument()

    await act(async () => {
      panel.report(Promise.resolve(true))
    })

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
    expect(skillKeys.listBindings).toHaveBeenCalledWith('skill-1')
  })

  it('leaves a wait the server already ended as it is when the dialog closes late', async () => {
    const skillWire = wireRequirement(
      { phase: 'launch', tool_names: [] },
      { kind: 'api_key', definition_key: null },
      { type: 'skill', id: 'skill-1', name: 'CRM 보고서' },
    )
    const tracked = (status: string, continuation: string | null) =>
      connectionWaitListSchema.parse([
        {
          waitId: 'wait-skill',
          targetKind: 'retry',
          status,
          continuation,
          lastOutcome: null,
          sourceRunId: 'run-failed',
          inputId: 'input-failed',
          continuationRunId: null,
          requirements: [skillWire],
        },
      ])
    const calls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const url = new URL(input instanceof Request ? input.url : String(input), 'http://x')
        calls.push(`${(init.method ?? 'GET').toUpperCase()} ${url.pathname}`)
        return Response.json({
          wait_id: 'wait-skill',
          target_kind: 'retry',
          status: 'waiting',
          continuation: null,
          last_outcome: null,
          continuation_run_id: null,
          requirements: [skillWire],
          expires_at: '2026-12-15T09:00:00Z',
          input_text: null,
        })
      }),
    )
    const store = createConnectionWaitStore('conversation-1', () => ({
      onEnded: vi.fn(),
      onGone: vi.fn(),
      restoreText: () => ({ kind: 'restored', hadAttachments: false }),
    }))
    store.sync(tracked('waiting', null))
    function WaitCard({ waits }: { readonly waits: ConnectionWaitStore }) {
      const [wait] = useSyncExternalStore(waits.subscribe, waits.getSnapshot)
      return wait ? (
        <ConnectionWaitCard store={waits} wait={wait} agentId="agent-1" surface="failed" />
      ) : null
    }
    const user = userEvent.setup()
    render(<WaitCard waits={store} />)

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
    act(() => store.sync(tracked('released', 'retry_submitted')))
    expect(await screen.findByText('연결됐어요. 이어서 진행할게요.')).toBeInTheDocument()

    await user.keyboard('{Escape}')
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

    expect(screen.getByText('연결됐어요. 이어서 진행할게요.')).toBeInTheDocument()
    expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull()
    expect(calls.filter((call) => call.startsWith('POST'))).toEqual([])
  })

  function twoKeys(committed: SkillCredentialBinding[]) {
    skillKeys.listRequirements.mockResolvedValue([
      requirement(),
      requirement({ key: 'tax', definition_key: 'tax_api' }),
    ])
    skillKeys.listBindings.mockImplementation(async () => [...committed])
    credentials.list.mockResolvedValue([credential('c-1'), credential('c-2', 'active', 'tax_api')])
  }

  function renderSurface(surface: 'failed' | 'noContinue') {
    return surface === 'failed' ? renderCard() : renderNoContinue()
  }

  const settle = () =>
    act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })

  it.each(['failed', 'noContinue'] as const)(
    'decides again when a key still being saved at the close lands (%s)',
    async (surface) => {
      const committed = [binding('crm_login', 'c-1')]
      twoKeys(committed)
      const done = renderSurface(surface)
      const user = userEvent.setup()

      await user.click(screen.getByRole('button', { name: '키 등록하기' }))
      const dialog = await screen.findByRole('dialog')
      await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
      await user.click(within(dialog).getByRole('button', { name: 'start saving' }))
      await user.keyboard('{Escape}')
      await settle()

      expect(screen.getByText('연결을 확인하고 있어요.')).toBeInTheDocument()
      expect(done).not.toHaveBeenCalled()
      committed.push(binding('tax', 'c-2'))
      await act(async () => {
        panel.finish(true)
      })

      await waitFor(() => expect(done).toHaveBeenCalledTimes(1))
    },
  )

  it('decides again when a key saved at a later opening lands after the close', async () => {
    const committed = [binding('crm_login', 'c-1')]
    twoKeys(committed)
    const onAllDone = renderCard()
    const user = userEvent.setup()

    await saveAndClose()
    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'start saving' }),
    )
    await user.keyboard('{Escape}')
    await settle()

    expect(screen.getByText('연결을 확인하고 있어요.')).toBeInTheDocument()
    committed.push(binding('tax', 'c-2'))
    await act(async () => {
      panel.finish(true)
    })

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it.each(['failed', 'noContinue'] as const)(
    'decides again when a key reported after the close lands (%s)',
    async (surface) => {
      const committed = [binding('crm_login', 'c-1')]
      twoKeys(committed)
      const done = renderSurface(surface)

      await saveAndClose()
      expect(
        await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
      ).toBeInTheDocument()
      let land: (saved: boolean) => void = () => {}
      await act(async () => {
        panel.report(
          new Promise<boolean>((resolve) => {
            land = resolve
          }),
        )
      })
      await settle()

      expect(screen.getByText('연결을 확인하고 있어요.')).toBeInTheDocument()
      committed.push(binding('tax', 'c-2'))
      await act(async () => {
        land(true)
      })

      await waitFor(() => expect(done).toHaveBeenCalledTimes(1))
    },
  )

  it('tells the setup is not saved when the key still being saved at the close fails', async () => {
    twoKeys([binding('crm_login', 'c-1')])
    const onAllDone = renderCard()
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
    await user.click(within(dialog).getByRole('button', { name: 'start saving' }))
    await user.keyboard('{Escape}')
    await settle()
    await act(async () => {
      panel.finish(false)
    })

    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
  })

  it('continues once when an earlier save lands after a later one bound the keys', async () => {
    const user = userEvent.setup()
    const onAllDone = renderCard()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'start saving' }),
    )
    const first = panel.finish
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'save binding' }),
    )
    await user.keyboard('{Escape}')
    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))

    await act(async () => {
      first(true)
    })
    await settle()

    expect(onAllDone).toHaveBeenCalledTimes(1)
    expect(skillKeys.listBindings).toHaveBeenCalledTimes(1)
  })

  it('reads the keys again when a save lands while an earlier check is still waiting', async () => {
    const committed = [binding('crm_login', 'c-1')]
    twoKeys(committed)
    const replies: (() => void)[] = []
    skillKeys.listBindings.mockImplementation(() => {
      const seen = [...committed]
      return new Promise<SkillCredentialBinding[]>((resolve) => {
        replies.push(() => resolve(seen))
      })
    })
    const onAllDone = renderCard()
    const user = userEvent.setup()

    await user.click(screen.getByRole('button', { name: '키 등록하기' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'save binding' }))
    await user.click(within(dialog).getByRole('button', { name: 'start saving' }))
    await user.keyboard('{Escape}')
    await settle()
    committed.push(binding('tax', 'c-2'))
    await act(async () => {
      panel.finish(true)
    })
    await settle()
    for (let round = 0; round < 2; round += 1) {
      await act(async () => {
        for (const reply of replies.splice(0)) reply()
      })
      await settle()
    }

    expect(skillKeys.listBindings).toHaveBeenCalledTimes(2)
    expect(
      screen.queryByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeNull()
    expect(onAllDone).toHaveBeenCalledTimes(1)
  })

  it.each(['failed', 'noContinue'] as const)(
    'continues once when a save is reported after the card already continued (%s)',
    async (surface) => {
      const done = renderSurface(surface)
      await saveAndClose()
      await waitFor(() => expect(done).toHaveBeenCalledTimes(1))
      const reads = readiness.get.mock.calls.length

      await act(async () => {
        panel.report(Promise.resolve(true))
      })
      await settle()

      expect(done).toHaveBeenCalledTimes(1)
      expect(readiness.get.mock.calls.length).toBe(reads)
    },
  )

  it('decides again at a later opening after the card already continued', async () => {
    const done = vi.fn()
    render(
      <ConnectionRequiredCard
        requirements={[skillKey]}
        surface="failed"
        agentId="agent-1"
        onItemDone={done}
        onAllDone={vi.fn()}
        onRecheck={vi.fn()}
        onCancel={vi.fn()}
      />,
    )
    await saveAndClose()
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1))

    await saveAndClose()

    await waitFor(() => expect(done).toHaveBeenCalledTimes(2))
  })
})

describe('the key the agent run uses (C08, 3-A17)', () => {
  const runKey = (source: 'agent' | 'skill' | null, credentialId: string | null) => ({
    ready: credentialId !== null,
    keys: [{ requirement_key: 'crm_login', required: true, source, credential_id: credentialId }],
  })

  it('does not continue when the agent pins another key the run cannot use', async () => {
    skillKeys.runKeys.mockResolvedValue(runKey('agent', null))
    const onAllDone = renderCard()

    await saveAndClose()

    expect(
      await screen.findByText('아직 연결되지 않았어요. 연결 설정을 저장했는지 확인해 주세요.'),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
    expect(skillKeys.runKeys).toHaveBeenCalledWith('agent-1', 'skill-1')
  })

  it.each([
    ['the saved default key', runKey('skill', 'c-1')],
    ['a usable key the agent pins', runKey('agent', 'c-pinned')],
  ])('continues once with %s', async (_case, keys) => {
    skillKeys.runKeys.mockResolvedValue(keys)
    skillKeys.listBindings.mockResolvedValue([])
    const onAllDone = renderCard()

    await saveAndClose()

    await waitFor(() => expect(onAllDone).toHaveBeenCalledTimes(1))
  })

  it('does not continue when the run keys cannot be read', async () => {
    skillKeys.runKeys.mockRejectedValue(new ApiError(500, 'INTERNAL', 'down', null))
    const onAllDone = renderCard()

    await saveAndClose()

    expect(
      await screen.findByText(
        '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
      ),
    ).toBeInTheDocument()
    expect(onAllDone).not.toHaveBeenCalled()
  })
})
