import * as navigation from 'next/navigation'
import type { ComponentProps } from 'react'
import { cleanup } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import {
  installChatApi,
  docxInterruptId,
  docxIssuerId,
  threadId,
  question,
  answer,
  nativeId,
  nativeQuestion,
  confirmName,
} from '../../../../tests/ag-ui/ordinary-chat-api'
import { csrfStore } from '@/lib/auth/csrf'
import {
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { MoldyAgUiAgent } from '@/lib/ag-ui/moldy-agent'
import { ToolApprovalAgent } from '../conversation-context'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'

function chatView(
  approvalAgent: string | null = 'synthetic-agent',
  threadProps?: Partial<ComponentProps<typeof AgUiRuntimeSection>['threadProps']>,
) {
  return (
    <ToolApprovalAgent value={approvalAgent}>
      <AgUiRuntimeSection
        agentId="synthetic-agent"
        conversationId={threadId}
        serverMessages={[]}
        serverLatestRun={null}
        onRuntimeStatusChange={vi.fn()}
        onStreamEnd={vi.fn()}
        threadProps={{
          conversationId: threadId,
          emptyContent: '대화를 시작하세요',
          ...threadProps,
        }}
      />
    </ToolApprovalAgent>
  )
}

function openChat(...args: Parameters<typeof chatView>) {
  return render(chatView(...args))
}

async function expectIssuerDecision(label: '거절됨' | '승인됨' | '수정 승인됨', replay = false) {
  const badge = await screen.findByText(label, { selector: '[data-moldy-message-role] *' })
  await waitFor(() => {
    const notices = screen.queryAllByText(label, { selector: '[role="status"]' })
    expect(notices).toHaveLength(replay ? 0 : 1)
    expect(screen.getAllByText(label)).toHaveLength(replay ? 1 : 2)
  })
  if (label === '거절됨') {
    expect(await screen.findByText('실행 안 함')).toBeVisible()
    expect(document.querySelector('[data-moldy-skill-execution]')).toBeNull()
  }
  expect(badge).toBeVisible()
  expect(badge.closest('[data-moldy-message-role="assistant"]')).toHaveAttribute(
    'data-moldy-wire-message-id',
    docxIssuerId,
  )
  expect(screen.queryByRole('button', { name: '거절' })).not.toBeInTheDocument()
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it.each([
  { initial: false, accepted: false },
  { initial: true, accepted: true },
  { initial: false, accepted: true },
])(
  'waits for server-approved user text with initial policy $initial and admission policy $accepted',
  async ({ initial, accepted }) => {
    csrfStore.set('synthetic-csrf')
    installChatApi({ textOnly: true })
    const fetchFixture = globalThis.fetch
    const version = 'c'.repeat(64)
    let published = initial
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = await fetchFixture(input, init)
      const path = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
        .pathname
      if (path.endsWith('/ag-ui/snapshot') && published)
        return Response.json({ ...(await response.json()), outputPolicyVersion: version })
      if (path.endsWith('/ag-ui/runs') && accepted)
        response.headers.set('X-Moldy-Output-Policy-Version', version)
      return response
    })
    const release = Promise.withResolvers<void>()
    const originalRun = MoldyAgUiAgent.prototype.runAgent
    const run = vi.spyOn(MoldyAgUiAgent.prototype, 'runAgent').mockImplementation(async function (
      this: MoldyAgUiAgent,
      ...args
    ) {
      await release.promise
      return originalRun.apply(this, args)
    })
    const user = userEvent.setup()
    const raw = 'synthetic-optimistic@example.test'
    openChat()
    await user.type(await screen.findByRole('textbox'), raw)
    await waitFor(() => expect(screen.getByRole('button', { name: '전송' })).toBeEnabled())
    published = accepted
    await user.keyboard('{Enter}')
    try {
      await waitFor(() => expect(run).toHaveBeenCalledOnce())
      expect(document.querySelector('[data-moldy-message-role="user"]')).toBeNull()
      expect(document.body).not.toHaveTextContent(raw)
      await user.keyboard('{ArrowUp}')
      expect(screen.getByRole('textbox')).not.toHaveValue(raw)
    } finally {
      release.resolve()
    }
    await waitFor(() => expect(screen.getByText(question)).toBeVisible())
    expect(document.body).not.toHaveTextContent(raw)
  },
)

it.each([
  {
    status: 422,
    code: 'CONVERSATION_GATE_POLICY_BLOCKED',
    notice: '개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.',
  },
  {
    status: 503,
    code: 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE',
    notice: '개인정보 보호 검사를 완료하지 못했어요. 잠시 후 다시 시도해 주세요.',
  },
])(
  'keeps an inline privacy notice for a rejected send ($status) until acceptance',
  async ({ status, code, notice }) => {
    csrfStore.set('synthetic-csrf')
    installChatApi({ textOnly: true })
    const fetchFixture = globalThis.fetch
    let reject = true
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      if (reject && url.pathname.endsWith('/ag-ui/runs') && init?.method === 'POST') {
        return Response.json(
          {
            error: {
              code,
              message: 'synthetic-private-marker',
            },
          },
          { status },
        )
      }
      return fetchFixture(input, init)
    })
    const user = userEvent.setup()
    openChat()
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())
    await user.type(composer, question + '{Enter}')
    expect(await screen.findByText(notice)).toHaveAttribute('role', 'status')
    expect(document.body).not.toHaveTextContent('synthetic-private-marker')
    reject = false
    await user.clear(composer)
    await user.type(composer, '안녕')
    expect(screen.getByText(notice)).toBeVisible()
    await user.keyboard('{Enter}')
    expect(await screen.findByText(answer)).toBeVisible()
    expect(screen.queryByText(notice)).toBeNull()
  },
)

it.each([
  ['llm_credential_required', /API 키/],
  ['SERVICE_UNAVAILABLE', /서버가 메시지를 받았는지 확인할 수 없어요/],
  ['CONVERSATION_KEYS_UNAVAILABLE', /연결 키를 확인하지 못해 메시지를 보내지 않았어요/],
])(
  'keeps an unaccepted message local on %s and retries that command only',
  async (code, reason) => {
    csrfStore.set('synthetic-csrf')
    installChatApi({ textOnly: true })
    const fetchFixture = globalThis.fetch
    const commands: string[] = []
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      if (url.pathname.endsWith('/ag-ui/runs') && init?.method === 'POST') {
        commands.push(String(init.body))
        if (commands.length === 1)
          return Response.json(
            { error: { code, message: 'synthetic-private-marker' } },
            { status: code === 'llm_credential_required' ? 422 : 503 },
          )
      }
      return fetchFixture(input, init)
    })
    const user = userEvent.setup()
    openChat()
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())
    await user.type(composer, question + '{Enter}')
    const retry = await screen.findByRole('button', { name: '이 메시지 다시 보내기' })
    const problem = retry.closest('section')
    expect(problem).toHaveTextContent(question)
    expect(problem).toHaveTextContent(reason)
    expect(document.body).not.toHaveTextContent('synthetic-private-marker')
    const key = screen.queryByRole('link', { name: 'API 키 등록' })
    if (code === 'llm_credential_required') {
      if (!problem) throw Error('Missing failed message')
      const reconnect = within(problem).getByRole('button', { name: '다시 연결' })
      await user.click(reconnect)
      expect(await screen.findByRole('dialog')).toHaveTextContent('대화 모델 연결')
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(commands).toHaveLength(1)
      expect(key).toHaveAttribute('href', '/settings/credentials')
      expect(key).toHaveAttribute('target', '_blank')
    } else expect(key).toBeNull()
    await user.type(composer, '다음 질문')
    expect(commands).toHaveLength(1)
    await user.dblClick(retry)
    expect(await screen.findByText(answer)).toBeVisible()
    expect(commands).toEqual([commands[0], commands[0]])
    expect(screen.getAllByText(question)).toHaveLength(1)
    expect(composer).toHaveValue('다음 질문')
    expect(screen.queryByRole('button', { name: '이 메시지 다시 보내기' })).toBeNull()
  },
)

it('withholds a new chat during a privacy check outage and reopens it when history is authorized', async () => {
  const api = installChatApi()
  const fetchFixture = globalThis.fetch
  let available = false
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    if (!available && url.pathname.endsWith('/ag-ui/snapshot')) {
      return Response.json(
        { error: { code: 'CONVERSATION_GATE_TIMEOUT', message: 'synthetic-private-marker' } },
        { status: 503 },
      )
    }
    return fetchFixture(input, init)
  })
  openChat()
  expect(await screen.findByText(/대화를 안전하게 표시할 수 있는지/)).toBeVisible()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByText('이 대화를 열 수 없어요.')).toBeNull()
  expect(document.body).not.toHaveTextContent('synthetic-private-marker')
  available = true
  await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled())
  expect(screen.queryByText(/대화를 안전하게 표시할 수 있는지/)).toBeNull()
  expect(api.commands).toHaveLength(0)
})

it('shows the stale notice for an empty transcript only when its failed run is selected', async () => {
  installChatApi()
  const fetchFixture = globalThis.fetch
  const failedRun = '2ec90d68-a572-4fc9-afb6-e683652a0f17'
  let selectedRun = failedRun
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await fetchFixture(input, init)
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    if (!url.pathname.endsWith('/ag-ui/snapshot')) return response
    return Response.json({
      ...(await response.json()),
      runId: failedRun,
      runStatus: 'stale',
      errorCode: 'worker_lost',
      failedPhysicalRunId: failedRun,
      latestPhysicalRunId: failedRun,
      selectedPhysicalRunId: selectedRun,
    })
  })
  const first = openChat()
  expect(await screen.findByText(/응답이 끊어져 일부가 누락/)).toBeVisible()
  expect(screen.queryByText('대화를 시작하세요')).not.toBeInTheDocument()
  first.unmount()

  selectedRun = '80dc9daa-96b0-4d45-9810-13163c2cf715'
  openChat()
  await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled())
  expect(screen.queryByText(/응답이 끊어져 일부가 누락/)).not.toBeInTheDocument()
  expect(screen.getByText('대화를 시작하세요')).toBeVisible()
})

it('warns before repeating an unconfirmed external action and keeps other runs independent', async () => {
  installChatApi()
  const fetchFixture = globalThis.fetch
  const failedRun = '2ec90d68-a572-4fc9-afb6-e683652a0f17'
  const earlier = '80dc9daa-96b0-4d45-9810-13163c2cf715'
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await fetchFixture(input, init)
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    if (!url.pathname.endsWith('/ag-ui/snapshot')) return response
    const messages = [
      { id: 'first', role: 'user', content: '첫 질문' },
      { id: 'answer', role: 'assistant', content: '이전 답변' },
      { id: 'last', role: 'user', content: '검색해 줘' },
      { id: 'pending', role: 'assistant', content: '결과 미확정' },
    ]
    return Response.json({
      ...(await response.json()),
      runId: failedRun,
      runStatus: 'failed',
      errorCode: 'recovery_effect_unconfirmed',
      failedPhysicalRunId: failedRun,
      latestPhysicalRunId: failedRun,
      selectedPhysicalRunId: failedRun,
      checkpointId: 'checkpoint',
      activeTipMessageId: 'pending',
      messages,
      messageLinks: messages.map(({ id }, i) => ({
        messageId: id,
        uiMessageId: id,
        parentMessageId: messages[i - 1]?.id ?? null,
        physicalRunId: i < 2 ? earlier : failedRun,
        checkpointId: 'checkpoint',
        parentCheckpointId: 'before-' + id,
      })),
    })
  })
  openChat()
  expect(await screen.findByText('결과 미확정')).toBeVisible()
  expect(screen.queryByText(/요청을 처리하지 못했어요. 다시 시도해 주세요/)).not.toBeInTheDocument()
  expect(
    screen.getByText(/같은 요청을 다시 보내기 전에 해당 서비스에서 처리 결과를 확인/),
  ).toBeVisible()
  expect(screen.queryByRole('button', { name: '다시 시도' })).toBeNull()
  const [regenerate] = screen.getAllByRole('button', { name: '재생성' })
  expect(screen.getAllByRole('button', { name: '재생성' })).toHaveLength(1)
  expect(regenerate.closest('[data-moldy-message-role]')).toHaveTextContent('이전 답변')
})

async function editReportName(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '수정' }))
  const name = screen.getByRole('textbox', { name: '파일 이름' })
  const submit = screen.getByRole('button', { name: '수정 후 승인' })
  expect(name).toHaveValue('report.md')
  expect(submit).toBeDisabled()
  await user.clear(name)
  await user.type(name, 'updated.md')
  await user.click(submit)
}

function expectEditedResume(api: ReturnType<typeof installChatApi>) {
  expect(api.commands[1].resume?.[0]).toEqual({
    interruptId: docxInterruptId,
    status: 'resolved',
    payload: {
      decisions: [
        {
          type: 'edit',
          edited_action: {
            name: 'write_file',
            args: { file_path: '/runtime/updated.md', content: '합성 보고서 내용' },
          },
        },
      ],
    },
  })
}

it('says in the card why an edit was refused and takes the corrected one', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi({ editableFile: true })
  const fetchFixture = globalThis.fetch
  let refusals = 0
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    if (typeof init?.body !== 'string' || !init.body.includes('"resume"') || refusals)
      return fetchFixture(input, init)
    refusals += 1
    return Response.json({ error: { code: 'CONVERSATION_GATE_PRIVATE_EDIT' } }, { status: 422 })
  })
  const user = userEvent.setup()
  openChat()
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  await editReportName(user)

  expect(await screen.findByRole('alert')).toHaveTextContent(
    '고친 내용에 개인정보가 있어 승인하지 않았습니다. 개인정보를 빼고 다시 고쳐 주세요.',
  )
  expect(api.commands).toHaveLength(1)
  const name = screen.getByRole('textbox', { name: '파일 이름' })
  await waitFor(() => expect(name).toBeEnabled())
  expect(name).toHaveValue('updated.md')

  await user.type(name, '{Backspace>3/}.txt')
  await user.click(screen.getByRole('button', { name: '수정 후 승인' }))
  expect(await screen.findByText(answer)).toBeVisible()
  expect(screen.queryByText(/고친 내용에 개인정보가 있어/)).not.toBeInTheDocument()
  await expectIssuerDecision('수정 승인됨')
})

it('announces the edited file approval and restores only the saved decision on re-entry', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi({ editableFile: true })
  const user = userEvent.setup()
  const live = openChat()
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  await editReportName(user)
  expect(await screen.findByText(answer)).toBeVisible()
  expectEditedResume(api)
  await expectIssuerDecision('수정 승인됨')
  expect(screen.queryByText('승인됨')).not.toBeInTheDocument()
  live.unmount()
  openChat()
  await expectIssuerDecision('수정 승인됨', true)
  expect(screen.queryByText('승인됨')).not.toBeInTheDocument()
  expect(api.commands.map((command) => command.resume?.[0]?.interruptId)).toEqual([
    undefined,
    docxInterruptId,
  ])
})

it.each([
  'recorded',
  'edited',
  'edited with plain receipt',
  'declined',
  'declined with approval receipt',
  'hidden',
  'other interrupt',
  'other action',
  'other message',
  'other run',
  'other tool',
  'rejected',
  'duplicate',
] as const)(
  'announces only a matching live decision on an unconfirmed write (%s)',
  async (evidence) => {
    csrfStore.set('synthetic-csrf')
    const edited = evidence === 'edited' || evidence === 'edited with plain receipt'
    const declined = evidence === 'declined' || evidence === 'declined with approval receipt'
    const api = installChatApi({ editableFile: edited })
    if (evidence === 'hidden') api.withholdDecisionEvidence()
    const fetchFixture = globalThis.fetch
    const code = 'recovery_effect_unconfirmed'
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = await fetchFixture(input, init)
      const resume = api.commands[1]
      if (!resume) return response
      const path = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
        .pathname
      if (path.endsWith('/ag-ui/runs')) {
        const events = [
          { type: 'RUN_STARTED', threadId, runId: resume.runId, protocolVersion: '1.0' },
          { type: 'RUN_ERROR', code, message: 'Outcome unknown' },
        ]
        return new Response(
          events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join(''),
          {
            headers: response.headers,
          },
        )
      }
      if (!path.endsWith('/ag-ui/snapshot')) return response
      const snapshot = await response.json()
      const receipt = snapshot.approvalDecisions[0]
      if (evidence === 'other interrupt') receipt.interruptId = 'another'
      if (evidence === 'other action') receipt.actionIndex = 1
      if (evidence === 'other run') receipt.physicalRunId = 'another'
      if (evidence === 'other tool') receipt.toolCallId = 'another'
      if (evidence === 'rejected') receipt.decision = 'reject'
      if (evidence === 'edited with plain receipt' || evidence === 'declined with approval receipt')
        receipt.decision = 'approve'
      if (evidence === 'duplicate') snapshot.approvalDecisions.push(receipt)
      snapshot.messageLinks[evidence === 'other message' ? 0 : 1].unconfirmedEffect = true
      return Response.json({
        ...snapshot,
        runStatus: 'failed',
        errorCode: code,
        selectedPhysicalRunId: snapshot.latestPhysicalRunId,
        failedPhysicalRunId: snapshot.latestPhysicalRunId,
        activeTipMessageId: docxIssuerId,
        messages: snapshot.messages.slice(0, 2),
        messageLinks: snapshot.messageLinks.slice(0, 2),
      })
    })
    const user = userEvent.setup()
    const live = openChat()
    await user.type(await screen.findByRole('textbox'), question + '{Enter}')
    if (edited) await editReportName(user)
    else if (declined) {
      await user.click(await screen.findByRole('button', { name: '거절' }))
      await user.click(await screen.findByRole('button', { name: '거절 확인' }))
    } else await user.click(await screen.findByRole('button', { name: '승인' }))
    const warning = /같은 요청을 다시 보내기 전에 해당 서비스에서 처리 결과를 확인/
    expect(await screen.findByText(warning)).toBeVisible()
    expect(screen.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(screen.queryByText(answer)).not.toBeInTheDocument()
    if (edited) expectEditedResume(api)
    if (declined)
      expect(api.commands[1].resume?.[0].payload).toMatchObject({ decisions: [{ type: 'reject' }] })
    const visible = !['hidden', 'other run', 'other tool', 'duplicate'].includes(evidence)
    const label =
      evidence === 'edited'
        ? '수정 승인됨'
        : evidence === 'declined' || evidence === 'rejected'
          ? '거절됨'
          : '승인됨'
    const announce = evidence === 'recorded' || evidence === 'edited'
    const decision = /^(승인됨|수정 승인됨|거절됨)$/
    if (visible) await expectIssuerDecision(label, !announce)
    else expect(screen.queryByText(decision)).not.toBeInTheDocument()
    if (!announce) expect(screen.queryByText(decision, { selector: '[role="status"]' })).toBeNull()
    if (announce) {
      expect(screen.queryByText(edited ? '승인됨' : '수정 승인됨')).not.toBeInTheDocument()
      const repeated: string[] = []
      const observer = new MutationObserver((changes) => {
        for (const { target } of changes) {
          if (target instanceof Element && target.matches('[role="status"]') && target.textContent)
            repeated.push(target.textContent)
        }
      })
      observer.observe(live.container, { childList: true, subtree: true })
      try {
        live.rerender(chatView(undefined, { readOnlyConversation: true }))
        live.rerender(chatView())
        await expectIssuerDecision(label, true)
        expect(repeated.some((text) => decision.test(text))).toBe(false)
      } finally {
        observer.disconnect()
      }
    }
    live.unmount()
    openChat()
    expect(await screen.findByText(warning)).toBeVisible()
    if (visible) await expectIssuerDecision(label, true)
    else expect(screen.queryByText(decision)).not.toBeInTheDocument()
    expect(screen.queryByText(decision, { selector: '[role="status"]' })).toBeNull()
    expect(api.commands.map((command) => command.resume?.[0]?.interruptId)).toEqual([
      undefined,
      docxInterruptId,
    ])
  },
)

it.each([
  ['moldy_input_limit_missing', /모델의 입력 한도를 확인할 수 없어요/],
  ['moldy_input_limit_exceeded', /입력 한도가 더 큰 모델/],
  ['model_refused', /모델 제공사의 정책에 따라 이 요청에는 답변하지 않았어요/],
  ['team_wait_skipped', /모델이 하위 에이전트의 결과를 기다리지 않아 실행을 멈췄어요/],
  ['output_truncated', /모델의 출력 한도에 걸려 답변을 끝내지 못했어요/],
  ['call_limit_reached', /에이전트 설정에서 한도를 늘리거나/],
  ['repeated_steps', /같은 작업을 되풀이하고 결과가 바뀌지 않아 실행을 멈췄어요/],
  ['provider_disconnected', /모델 서버와의 연결이 끊겼어요/],
  ['provider_temporarily_unavailable', /일시적인 장애.*잠시 뒤 다시 시도/],
  ['provider_rate_limited', /요청이 너무 많.*잠시 뒤 다시 시도/],
  ['provider_access_denied', /모델을 사용할 권한/],
  ['provider_invalid_request', /요청 형식/],
  ['provider_failed', /모델이 요청을 처리하지 못했어요/],
  ['provider_insufficient_balance', /모델 제공사 계정의 잔액이 부족해요/],
  ['provider_model_retired', /선택한 모델을 더 이상 사용할 수 없어요/],
  ['provider_context_exceeded', /모델이 한 번에 읽을 수 있는 분량을 넘었어요/],
  ['external_service_failed', /외부 서비스가 요청을 처리하지 못했어요/],
  ['external_address_blocked', /허용되지 않은 주소여서 요청을 보내지 않았어요/],
  ['CONVERSATION_GATE_DETECTOR_UNAVAILABLE', /개인정보 보호 검사를 완료하지 못했어요/],
  ['CONVERSATION_GATE_POLICY_BLOCKED', /개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요/],
] as const)('shows the %s notice only on the selected failed run', async (code, notice) => {
  const api = installChatApi()
  const fetchFixture = globalThis.fetch
  const failedRun = '2ec90d68-a572-4fc9-afb6-e683652a0f17'
  const protectedFailure = code.startsWith('CONVERSATION_GATE_')
  const limitFailure = code.startsWith('moldy_input_limit_')
  const temporary = ['provider_temporarily_unavailable', 'provider_rate_limited'].includes(code)
  let selectedRun = failedRun
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await fetchFixture(input, init)
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    if ((protectedFailure || limitFailure || temporary) && url.pathname.endsWith('/run-inputs'))
      return Response.json(
        queueList([
          queuedInput({ conversation_id: threadId, run_id: failedRun, status: 'claimed' }),
        ]),
      )
    if (!url.pathname.endsWith('/ag-ui/snapshot')) return response
    return Response.json({
      ...(await response.json()),
      ...(protectedFailure && { outputPolicyVersion: 'c'.repeat(64) }),
      runId: failedRun,
      runStatus: 'failed',
      errorCode: code,
      failedPhysicalRunId: failedRun,
      latestPhysicalRunId: failedRun,
      selectedPhysicalRunId: selectedRun,
    })
  })

  const first = openChat()
  const failureMessages = await screen.findAllByText(notice)
  expect(failureMessages[0]).toBeVisible()
  if (limitFailure) expect(screen.queryByText(/요청을 처리하지 못했어요/)).not.toBeInTheDocument()
  if (temporary || limitFailure || code === 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE')
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeEnabled()
  if (code === 'CONVERSATION_GATE_POLICY_BLOCKED')
    expect(screen.queryByRole('button', { name: '다시 시도' })).toBeNull()
  expect(screen.queryByText('대화를 시작하세요')).not.toBeInTheDocument()
  first.unmount()

  const reads = api.snapshotReads.mock.calls.length
  selectedRun = '80dc9daa-96b0-4d45-9810-13163c2cf715'
  openChat()
  await waitFor(() => expect(api.snapshotReads.mock.calls.length).toBeGreaterThan(reads))
  await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled())
  expect(screen.queryAllByText(notice)).toHaveLength(0)
})

it('sends once, reopens the pending approval by GET, then resumes the current interrupt from the chat card', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  const first = openChat()
  await waitFor(() => expect(api.snapshotReads).toHaveBeenCalled())
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  expect(await screen.findByRole('button', { name: '승인' })).toBeVisible()
  expect(api.commands).toHaveLength(1)
  expect(api.commands[0].messages).toMatchObject([{ role: 'user', content: question }])
  first.unmount()

  api.rotateApproval()
  const beforeReload = api.snapshotReads.mock.calls.length
  openChat()
  const approve = await screen.findByRole('button', { name: '승인' })
  expect(api.snapshotReads.mock.calls.length).toBeGreaterThan(beforeReload)
  expect(api.writes).toHaveLength(1)
  await user.click(approve)
  await waitFor(() => expect(screen.getByText(answer)).toBeVisible())
  const chatRunPath = '/api/conversations/' + threadId + '/ag-ui/runs'
  await waitFor(() =>
    expect(api.writes).toEqual([
      chatRunPath,
      chatRunPath,
      '/api/conversations/' + threadId + '/followup-suggestion',
    ]),
  )
  expect(api.commands[1]).toMatchObject({
    threadId,
    messages: [],
    resume: [
      {
        interruptId: 'current-approved-identity',
        status: 'resolved',
        payload: { decisions: [{ type: 'approve' }] },
      },
    ],
  })
  expect(api.commands[1].runId).not.toBe(api.commands[0].runId)
})

it('shows a live user supplement between two answers and restores the same order', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi({ textOnly: true, withSteer: true })
  const first = openChat()
  await userEvent.setup().type(await screen.findByRole('textbox'), question + '{Enter}')
  const assertBubbles = async () => {
    await waitFor(() => {
      const firstAnswer = screen
        .getByText('첫 답변입니다.')
        .closest<HTMLElement>('[data-moldy-message-role]')
      const supplement = screen
        .getByText('표로 정리해줘')
        .closest<HTMLElement>('[data-moldy-message-role]')
      const lastAnswer = screen.getByText(answer).closest<HTMLElement>('[data-moldy-message-role]')
      if (!firstAnswer || !supplement || !lastAnswer) throw new Error('Missing chat bubble')
      expect(firstAnswer).toHaveAttribute('data-moldy-message-role', 'assistant')
      expect(supplement).toHaveAttribute('data-moldy-message-role', 'user')
      expect(supplement).toHaveTextContent('보충')
      for (const reply of [firstAnswer, lastAnswer]) {
        expect(within(reply).getByRole('button', { name: '도움이 됨' })).toBeInTheDocument()
        expect(within(reply).getByRole('button', { name: '도움이 안 됨' })).toBeInTheDocument()
      }
      expect(within(firstAnswer).queryByRole('button', { name: '재생성' })).not.toBeInTheDocument()
      expect(within(lastAnswer).getByRole('button', { name: '재생성' })).toBeInTheDocument()
      expect(lastAnswer).toHaveAttribute('data-moldy-message-role', 'assistant')
      expect(
        firstAnswer.compareDocumentPosition(supplement) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy()
      expect(
        supplement.compareDocumentPosition(lastAnswer) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy()
    })
  }
  try {
    await assertBubbles()
  } finally {
    api.finishStream()
  }
  await waitFor(() => expect(api.observedCompletedSnapshot).toHaveBeenCalled())
  first.unmount()
  openChat()
  await assertBubbles()
})

it('replays another tab’s running answer without submitting a run or generating a new suggestion', async () => {
  const api = installChatApi({ activeRunId: 'original-active-run' })
  openChat()
  await waitFor(() => {
    expect(api.snapshotReads.mock.calls.length).toBeGreaterThan(1)
    expect(screen.getByText(question)).toBeVisible()
    expect(screen.getByText(answer)).toBeVisible()
  })
  expect(api.streamReads).toEqual(['original-active-run'])
  expect(api.commands).toHaveLength(0)
  expect(api.writes).toEqual([])
})

it('offers a native answer only after its checkpoint commits and applies the first click once', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi({ delayNativeCheckpoint: true })
  const user = userEvent.setup()
  openChat()
  await waitFor(() => expect(api.snapshotReads).toHaveBeenCalled())
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')

  await waitFor(() => expect(api.observedRunningCheckpoint).toHaveBeenCalled())
  const premature = screen.queryByRole('button', { name: confirmName })
  if (premature) expect(premature).toBeDisabled()
  expect(api.writes).toEqual(['/api/conversations/' + threadId + '/ag-ui/runs'])
  expect(api.appliedResponses).toEqual([])

  api.commitInterrupt()
  await waitFor(() => expect(screen.getByRole('button', { name: confirmName })).toBeEnabled())
  await user.click(screen.getByRole('button', { name: confirmName }))

  const expected = {
    decisions: [
      {
        type: 'respond',
        message: JSON.stringify({ mode: 'option_list', selection: [], labels: [] }),
      },
    ],
  }
  await waitFor(() => expect(screen.getByText(answer)).toBeVisible())
  expect(api.commands).toHaveLength(2)
  expect(api.commands[0].messages).toMatchObject([{ role: 'user', content: question }])
  expect(api.commands[1]).toMatchObject({
    threadId,
    messages: [],
    resume: [{ interruptId: nativeId, status: 'resolved', payload: expected }],
  })
  expect(api.appliedResponses).toEqual([expected])
  const runPath = '/api/conversations/' + threadId + '/ag-ui/runs'
  await waitFor(() =>
    expect(api.writes).toEqual([
      runPath,
      runPath,
      '/api/conversations/' + threadId + '/followup-suggestion',
    ]),
  )
})

it('keeps an expired native question read-only when reopening its committed checkpoint', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi({ delayNativeCheckpoint: true })
  const origin = openChat()
  await waitFor(() => expect(api.snapshotReads).toHaveBeenCalled())
  await userEvent.setup().type(await screen.findByRole('textbox'), question + '{Enter}')
  await waitFor(() => expect(api.observedRunningCheckpoint).toHaveBeenCalled())
  origin.unmount()
  api.commitInterrupt(true)
  openChat()
  await waitFor(() => expect(api.observedInterruption).toHaveBeenCalled())
  expect(await screen.findByText(nativeQuestion.question)).toBeVisible()
  const expiredControl = screen.queryByRole('button', { name: confirmName })
  if (expiredControl) expect(expiredControl).toBeDisabled()
  await userEvent.setup().type(screen.getByRole('textbox'), '계속해줘')
  expect(
    await screen.findByText('앞선 요청이 끝나야 보낼 수 있어요. 입력한 내용은 그대로 남아 있어요.'),
  ).toBeVisible()
  expect(screen.queryByText(answerFirst)).toBeNull()
  expect(api.appliedResponses).toEqual([])
  expect(api.writes).toEqual(['/api/conversations/' + threadId + '/ag-ui/runs'])
})

const answerFirst = '위 요청에 먼저 답해 주세요. 입력한 내용은 그대로 남아 있어요.'

it.each([
  'conversation',
  'agentBuilder',
  'skillBuilder',
  'settingsAssistant',
  'settingsTest',
] as const)(
  'keeps a message typed while a request waits for an answer in %s',
  async (chatPreset) => {
    csrfStore.set('synthetic-csrf')
    const api = installChatApi()
    const user = userEvent.setup()
    openChat('synthetic-agent', { chatPreset })
    const composer = await screen.findByRole('textbox')
    await user.type(composer, question + '{Enter}')
    await waitFor(() => expect(api.commands).toHaveLength(1))

    await user.type(composer, '이름을 짧게 바꿔줘')
    expect(await screen.findByText(answerFirst)).toHaveAttribute('role', 'status')
    await user.keyboard('{Enter}')
    expect(composer).toHaveValue('이름을 짧게 바꿔줘')
    expect(screen.getByRole('button', { name: '전송' })).toBeDisabled()
    expect(api.commands).toHaveLength(1)
  },
)

it('lets the kept message be sent once the request is answered', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await user.type(composer, question + '{Enter}')
  const approve = await screen.findByRole('button', { name: '승인' })
  await user.type(composer, '이름을 짧게 바꿔줘{Enter}')
  expect(composer).toHaveValue('이름을 짧게 바꿔줘')

  await user.click(approve)
  expect(await screen.findByText(answer)).toBeVisible()
  await waitFor(() => expect(screen.getByRole('button', { name: '전송' })).toBeEnabled())
  expect(screen.queryByText(answerFirst)).toBeNull()
  expect(composer).toHaveValue('이름을 짧게 바꿔줘')
  await user.type(composer, '{Enter}')
  await waitFor(() => expect(api.commands).toHaveLength(3))
  expect(JSON.stringify(api.commands[2].messages)).toContain('이름을 짧게 바꿔줘')
  expect(composer).toHaveValue('')
})

it('explains the lock when another message is already queued', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  const origin = openChat()
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  expect(await screen.findByRole('button', { name: '승인' })).toBeVisible()
  origin.unmount()

  const fetchFixture = globalThis.fetch
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    return url.pathname.endsWith('/run-inputs')
      ? Response.json(queueList([queuedInput({ conversation_id: threadId, attachment_ids: [] })]))
      : fetchFixture(input, init)
  })
  openChat()
  expect(await screen.findByRole('button', { name: '승인' })).toBeVisible()
  const queue = await screen.findByRole('button', { name: '다음 요청으로 대기' })
  const composer = screen.getByRole('textbox')
  await user.type(composer, '이름을 짧게 바꿔줘')
  expect(await screen.findByText(answerFirst)).toBeVisible()
  expect(queue).toBeDisabled()
  await user.keyboard('{Enter}')
  expect(composer).toHaveValue('이름을 짧게 바꿔줘')
  expect(api.commands).toHaveLength(1)
})

it('rejects the captured execute_in_skill request only after confirmation', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const user = userEvent.setup()
  const original = openChat()
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  expect(await screen.findByText(/승인이 필요합니다/)).toBeVisible()
  const reason = '합성 문서를 생성할 필요가 없습니다.'
  await user.click(await screen.findByRole('button', { name: '거절' }))
  await user.type(screen.getByRole('textbox', { name: '거절 사유' }), reason)
  expect(api.commands).toHaveLength(1)
  await user.click(screen.getByRole('button', { name: '거절 확인' }))
  await waitFor(() => expect(api.commands).toHaveLength(2))
  expect(api.commands[1].resume).toEqual([
    {
      interruptId: docxInterruptId,
      status: 'resolved',
      payload: { decisions: [{ type: 'reject', message: reason }] },
    },
  ])
  await waitFor(() => expect(api.observedCompletedSnapshot).toHaveBeenCalled())
  expect(await screen.findByText(answer)).toBeVisible()
  await expectIssuerDecision('거절됨')
  original.unmount()
  const before = api.snapshotReads.mock.calls.length
  const reopened = openChat()
  await waitFor(() => expect(api.snapshotReads.mock.calls.length).toBeGreaterThan(before))
  await expectIssuerDecision('거절됨', true)
  reopened.unmount()

  api.withholdDecisionEvidence()
  openChat()
  expect(await screen.findByText(answer)).toBeVisible()
  expect(screen.queryByText('거절됨')).not.toBeInTheDocument()
  expect(api.commands).toHaveLength(2)
})

it('keeps runner grants revocable without fetching configuration from the route', async () => {
  csrfStore.set('synthetic-csrf')
  vi.spyOn(navigation, 'useParams').mockReturnValue({ agentId: 'synthetic-agent' })
  installChatApi()
  const original = globalThis.fetch
  const called: string[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      .pathname
    called.push(path)
    if (path.endsWith('/tool-grants'))
      return Response.json([
        {
          id: 'ca703cb1-3781-4256-af8a-39a4b994bb6c',
          tool_name: 'execute_in_skill',
          created_at: '2026-11-27T03:00:00Z',
        },
      ])
    return original(input, init)
  })
  openChat(null)
  const region = await screen.findByRole('region', { name: '이 대화에서 허용한 도구' })
  expect(within(region).getByRole('button')).toBeEnabled()
  await userEvent.setup().type(await screen.findByRole('textbox'), question + '{Enter}')
  expect(await screen.findByRole('button', { name: '승인' })).toBeVisible()
  expect(
    screen.queryByRole('button', { name: '이 대화 동안 이 도구는 묻지 않기' }),
  ).not.toBeInTheDocument()
  expect(called.filter((path) => path.endsWith('/tool-approval'))).toEqual([])
})

it('grants later calls only on explicit request and approves the current tool call separately', async () => {
  csrfStore.set('synthetic-csrf')
  vi.spyOn(navigation, 'useParams').mockReturnValue({ agentId: 'synthetic-agent' })
  const api = installChatApi()
  const normalFetch = globalThis.fetch
  const tool = 'builtin:execute_in_skill'
  const grants: { id: string; tool_name: string; created_at: string }[] = []
  const requests: unknown[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      .pathname
    if (path === '/api/agents/synthetic-agent/tool-approval' && (init?.method ?? 'GET') === 'GET')
      return Response.json({
        settings: null,
        company_actions: {},
        company_always_ask: [],
        tools: [
          {
            key: tool,
            name: 'execute_in_skill',
            grantable: true,
            locked: false,
            cells: [],
            level: 'code_execution',
          },
        ],
      })
    if (path === '/api/conversations/' + threadId + '/tool-grants') {
      if ((init?.method ?? 'GET') === 'GET') return Response.json(grants)
      if (init?.method === 'POST') {
        const body: unknown = JSON.parse(String(init.body))
        requests.push(body)
        expect(body).toEqual({ tool })
        const grant = {
          id: 'ca703cb1-3781-4256-af8a-39a4b994bb6c',
          tool_name: tool,
          created_at: '2026-11-27T03:00:00Z',
        }
        grants.push(grant)
        return Response.json(grant, { status: 201 })
      }
    }
    return normalFetch(input, init)
  })
  const user = userEvent.setup()
  openChat()
  await user.type(await screen.findByRole('textbox'), question + '{Enter}')
  const grant = await screen.findByRole('button', { name: '이 대화 동안 이 도구는 묻지 않기' })
  expect(api.commands).toHaveLength(1)
  expect(requests).toHaveLength(0)
  await user.click(grant)
  expect(await screen.findByRole('region', { name: '이 대화에서 허용한 도구' })).toHaveTextContent(
    '스킬 실행',
  )
  expect(requests).toEqual([{ tool }])
  expect(api.commands).toHaveLength(1)
  await user.click(screen.getByRole('button', { name: '승인' }))
  await waitFor(() => expect(api.commands).toHaveLength(2))
  expect(api.commands[1].resume).toEqual([
    {
      interruptId: docxInterruptId,
      status: 'resolved',
      payload: { decisions: [{ type: 'approve' }] },
    },
  ])
  await waitFor(() => expect(api.observedCompletedSnapshot).toHaveBeenCalled())
  await expectIssuerDecision('승인됨')
})

it('preserves a draft until the selected history permits an explicit send', async () => {
  csrfStore.set('synthetic-csrf')
  const api = installChatApi()
  const original = globalThis.fetch
  const release = Promise.withResolvers<void>()
  const begun = vi.fn()
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    if ((init?.method ?? 'GET') === 'GET' && url.pathname.endsWith('/ag-ui/snapshot')) {
      begun()
      await release.promise
    }
    return original(input, init)
  })
  try {
    openChat()
    await waitFor(() => expect(begun).toHaveBeenCalled())
    const user = userEvent.setup()
    const textarea = await screen.findByRole('textbox')
    expect(textarea).toBeEnabled()
    await user.type(textarea, question + '{Enter}')
    expect(textarea).toHaveValue(question)
    const send = screen.getByRole('button', { name: '전송' })
    expect(send).toBeDisabled()
    expect(api.commands).toHaveLength(0)
    release.resolve()
    await waitFor(() => expect(send).toBeEnabled())
    expect(textarea).toHaveValue(question)
    expect(api.commands).toHaveLength(0)
    await user.click(textarea)
    await user.keyboard('{Enter}')
    await waitFor(() => expect(api.commands).toHaveLength(1))
    expect(api.commands[0].messages).toMatchObject([{ role: 'user', content: question }])
  } finally {
    release.resolve()
  }
})
