import { it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent } from '@testing-library/react'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import * as uploads from '@/lib/api/uploads'
import * as chat from '@/lib/ag-ui/use-chat-session'
import { useMainBinding } from '@/lib/ag-ui/main-conversation'
import { MoldyHome } from '../home'
import { actions, type Mode } from '../main-access'

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me', name: '미나' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org', name: '독서 모임' } }),
}))
vi.mock('@/lib/chat/use-document-uploads', () => ({
  useDocumentUploads: () => ({ accept: 'text/plain' }),
}))
vi.mock('@/components/chat/moldy-chat', () => ({
  MoldyChat: ({ conversationId }: { conversationId: string }) => {
    const current = useMainBinding(conversationId)
    return (
      <div>
        <textarea aria-label="editor" />
        <button disabled={current?.blockSubmission}>submit</button>
        <output data-testid="revision">{current?.accessRevision}</output>
        {current?.composerControls}
      </div>
    )
  },
}))
vi.mock('@/lib/ag-ui/use-chat-session', async (importOriginal) => ({
  ...(await importOriginal<typeof chat>()),
  submitDraftMessage: vi.fn(),
}))
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})
const id = crypto.randomUUID()
const models = [
  { id: crypto.randomUUID(), display_name: 'Reader' },
  { id: crypto.randomUUID(), display_name: 'Editor' },
]
const home = '/api/moldy/home'
const sessions = '/api/moldy/sessions'
const targets = Array.from({ length: 9 }, (_, index) => ({
  kind: index === 0 ? 'agent' : index === 1 ? 'skill' : 'conversation',
  id: crypto.randomUUID(),
  revision: '10',
  label: '목록 ' + index,
  availability: 'available',
  allowed_intents: ['view'],
}))
const put = '/api/moldy/access'
const preview = put + '/preview'

const time = (seconds: number) => new Date(Date.now() + seconds * 1000).toISOString()
function view(mode: Mode = 'standard', initial = false, reason?: string) {
  const restriction = initial ? 'first' : mode === 'read_only' ? 'standard_required' : reason
  return {
    status: 'ready',
    models: initial ? models : models.slice(0, 1),
    agent_id: initial ? null : id,
    main_generation: 0,
    context_revision: 1,
    checkpoint_id: null,
    main_conversation_id: initial ? null : id,
    execution_conversation_id: initial ? null : id,
    capabilities: { access_v1: true, main_context_v1: true, protected_text_actions: [] },
    access: {
      preferred: mode === 'read_only' ? 'read_only' : 'standard',
      effective: mode,
      revision: (mode === 'full' ? 'f' : mode === 'read_only' ? 'c' : 'a').repeat(64),
      ...(mode === 'full' && { expires_at: time(1800) }),
      options: {
        standard: { enabled: true },
        read_only: { enabled: true },
        full: { enabled: !restriction, reason: restriction },
      },
      eligible_actions: restriction ? [] : actions,
    },
  }
}
function arrange(
  initial = view(),
  fail?: 'stale' | 'offline' | 'expired',
  pendingWrite?: Promise<void>,
) {
  let current = initial
  const previewId = crypto.randomUUID()
  const calls = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, request) => {
    if (path === '/api/moldy/candidates/search') return { items: targets, next_cursor: null }
    if (path === home) return current
    if (path === sessions) {
      const command = JSON.parse(String(request?.body))
      current = view(command.initial_access ?? 'standard')
      return {
        ...current,
        capabilities: initial.capabilities,
        access_revision: current.access.revision,
      }
    }
    if (path === preview)
      return {
        preview_id: previewId,
        revision: current.access.revision,
        action_ids: actions,
        preview_expires_at: time(fail === 'expired' ? -1 : 300),
        expires_at: time(1800),
      }
    if (path === put) {
      if (pendingWrite) await pendingWrite
      if (fail === 'stale') {
        current = view('read_only')
        throw new client.ApiError(409, 'ACCESS_CHANGED', 'Changed')
      }
      if (fail === 'offline') throw new TypeError('offline')
      const command = JSON.parse(String(request?.body))
      current = view(command.mode)
      return { request_id: command.request_id, access: current.access }
    }
    return {}
  })
  render(<MoldyHome />)
  return {
    user: userEvent.setup(),
    previewId,
    writes: (to: string) =>
      calls.mock.calls
        .filter(([path]) => path === to)
        .map(([, request]) => JSON.parse(String(request?.body))),
    replace: (next: typeof current) => {
      current = next
      fireEvent.focus(window)
    },
  }
}
const menu = (name: RegExp = /메인 대화 액세스/) => screen.findByRole('button', { name })
async function pick(user: ReturnType<typeof userEvent.setup>, label: RegExp) {
  await user.click(await menu())
  await user.click(await screen.findByRole('menuitem', { name: label }))
}
it('sets a local preference without creating a main until the committed first send, including Korean composition', async () => {
  const { user, writes } = arrange(view('standard', true))
  const input = await screen.findByRole('textbox')
  expect(
    screen.getByText(/다음 답변에 사용할 모델은 Reader/, { selector: '.order-last' }),
  ).toBeInTheDocument()
  await user.type(input, '독서 모임')
  fireEvent.compositionStart(input)
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 229, isComposing: true })
  fireEvent.compositionEnd(input)
  expect(writes(sessions)).toHaveLength(0)
  await pick(user, /읽기 전용/)
  expect(writes(put)).toHaveLength(0)
  expect(screen.getByRole('button', { name: '파일 첨부' })).toBeDisabled()
  const trigger = await menu(/액세스 · 읽기 전용/)
  expect(trigger).toHaveAttribute('aria-expanded', 'false')
  trigger.focus()
  await user.keyboard('{ArrowDown}')
  expect(trigger).toHaveAttribute('aria-expanded', 'true')
  expect(await screen.findByRole('menuitem', { name: /^전체 액세스/ })).toHaveAttribute(
    'aria-disabled',
    'true',
  )
  await user.keyboard('{Escape}')
  await waitFor(() => expect(trigger).toHaveAttribute('aria-expanded', 'false'))
  await waitFor(() => expect(trigger).toHaveFocus())
  await user.click(input)
  await user.keyboard('{Enter}')
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(writes(sessions)).toEqual([
    expect.objectContaining({ model_id: models[0].id, initial_access: 'read_only' }),
  ])
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2]).toMatchObject({
    text: '독서 모임',
    accessRevision: 'c'.repeat(64),
  })
  expect(await screen.findByTestId('revision')).toHaveTextContent('c'.repeat(64))
  expect(screen.getAllByRole('button', { name: /메인 대화 액세스/ })).toHaveLength(1)
})

it('requires a separate explicit return from read-only, allows cancel and never replays a prompt', async () => {
  const { user, writes } = arrange(view('read_only'))
  await pick(user, /^기본 액세스/)
  await user.click(await screen.findByRole('button', { name: '취소' }))
  expect(writes(put)).toHaveLength(0)
  await pick(user, /^기본 액세스/)
  await user.click(await screen.findByRole('button', { name: '기본으로 전환' }))
  await menu(/액세스 · 기본 액세스/)
  expect(writes(put)).toEqual([
    expect.objectContaining({ mode: 'standard', expected_revision: 'c'.repeat(64) }),
  ])
  expect(writes(preview)).toHaveLength(0)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})

it('keeps the access trigger focused but inert until the confirmed change finishes', async () => {
  let finish!: () => void
  const pending = new Promise<void>((resolve) => {
    finish = resolve
  })
  const { user, writes } = arrange(view('read_only'), undefined, pending)
  await pick(user, /^기본 액세스/)
  await user.click(await screen.findByRole('button', { name: '기본으로 전환' }))
  const trigger = await menu(/액세스 · 읽기 전용/)
  try {
    await waitFor(() => expect(trigger).toHaveFocus())
    expect(trigger).toHaveAttribute('aria-disabled', 'true')
    await user.keyboard('{Enter} ')
    await user.click(trigger)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(writes(put)).toHaveLength(1)
  } finally {
    await act(async () => finish())
  }
  const current = await menu(/액세스 · 기본 액세스/)
  await waitFor(() => expect(current).toHaveFocus())
  expect(trigger).not.toHaveAttribute('aria-disabled', 'true')
  await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(trigger).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(await screen.findByRole('menu')).toBeInTheDocument()
  expect(writes(put)).toHaveLength(1)
})

it('scopes the preview, starts unchecked even after cancel, confirms once and can revoke directly', async () => {
  const { user, writes, previewId } = arrange()
  const input = await screen.findByRole('textbox')
  await user.type(input, '남을 문장')
  for (const cancel of [true, false]) {
    await pick(user, /전체 액세스/)
    const allow = await screen.findByRole('button', { name: '선택한 작업 허용' })
    const checkbox = screen.getByRole('checkbox')
    expect(allow).toBeDisabled()
    expect(checkbox).not.toBeChecked()
    expect(screen.getByText(/독서 모임 · 미나/)).toBeVisible()
    expect(writes(put)).toHaveLength(0)
    await user.click(checkbox)
    expect(allow).toBeEnabled()
    if (cancel) await user.click(screen.getByRole('button', { name: '취소' }))
    else await user.click(allow)
  }
  await menu(/액세스 · 전체 액세스/)
  expect(writes(preview)).toHaveLength(2)
  expect(writes(preview)[0]).toEqual({
    expected_revision: 'a'.repeat(64),
    main: {
      main_generation: 0,
      context_revision: 1,
      checkpoint_id: null,
      main_conversation_id: id,
    },
    conversation_id: id,
    action_ids: actions,
  })
  expect(writes(put)).toEqual([
    expect.objectContaining({ mode: 'full', preview_id: previewId, action_ids: actions }),
  ])
  expect(screen.getByTestId('revision')).toHaveTextContent('f'.repeat(64))
  expect(input).toHaveValue('남을 문장')
  await pick(user, /읽기 전용/)
  await menu(/액세스 · 읽기 전용/)
  expect(writes(put)[1]).toMatchObject({ mode: 'read_only', expected_revision: 'f'.repeat(64) })
  expect(writes(put)[1]).not.toHaveProperty('preview_id')
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})

it.each(['stale', 'offline'] as const)(
  'preserves text on %s with no automatic second update',
  async (reason) => {
    const { user, writes } = arrange(view(), reason)
    const input = await screen.findByRole('textbox')
    await user.type(input, '초안')
    await pick(user, /전체 액세스/)
    await user.click(await screen.findByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: '선택한 작업 허용' }))
    await screen.findByText(
      reason === 'stale' ? /다른 창에서 설정이 바뀌었어요/ : /설정을 확인할 수 없어요/,
    )
    await menu(reason === 'stale' ? /액세스 · 읽기 전용/ : /액세스 · 기본 액세스/)
    expect(input).toHaveValue('초안')
    expect(writes(put)).toHaveLength(1)
  },
)

it('does not open a stale preview and keeps a restricted policy explanatory', async () => {
  const { user, writes, replace } = arrange(view(), 'expired')
  await pick(user, /전체 액세스/)
  await screen.findByText(/허용 시간이 끝났어요/)
  expect(screen.queryByRole('checkbox')).toBeNull()
  replace(view('standard', false, 'policy'))
  await waitFor(() =>
    expect(screen.getByText(/현재 승인 정책/, { selector: '.sr-only' })).toBeInTheDocument(),
  )
  await user.click(await menu())
  expect(await screen.findByRole('menuitem', { name: /현재 승인 정책/ })).toHaveAttribute(
    'aria-disabled',
    'true',
  )
  expect(writes(put)).toHaveLength(0)
})

it('blocks an unsupported mode on a capable server but never exposes elevation on legacy servers', async () => {
  const invalid = view()
  invalid.access.revision = 'invalid'
  const { replace } = arrange(invalid)
  await screen.findByText(/설정을 확인할 수 없어요/)
  expect(screen.getByRole('button', { name: 'submit' })).toBeDisabled()
  const legacy = view()
  legacy.capabilities.access_v1 = false
  replace(legacy)
  expect(await screen.findByText(/이 서버에서는/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /메인 대화 액세스/ })).toBeNull()
})

it('announces the final five minutes once and blocks at expiration until the refreshed state arrives', async () => {
  const { writes } = arrange(view('full'))
  await menu(/액세스 · 전체 액세스/)
  vi.useFakeTimers()
  const next = view('full')
  next.access.expires_at = time(301)
  const handle = vi.spyOn(client, 'apiFetch')
  handle.mockResolvedValueOnce(next)
  await act(async () => {
    fireEvent.focus(window)
    await vi.advanceTimersByTimeAsync(20)
  })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000)
  })
  expect(screen.getAllByText(/전체 액세스가 5분 안에/)).toHaveLength(1)
  handle.mockImplementationOnce(() => new Promise(() => {}))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300000)
  })
  expect(screen.getByRole('button', { name: 'submit' })).toBeDisabled()
  expect(writes(put)).toHaveLength(0)
})

it('reuses exactly the same session receipt after a dropped response across an intervening refresh', async () => {
  const { user, replace, writes } = arrange(view('standard', true))
  const input = await screen.findByRole('textbox')
  await user.type(input, '정리해 줘')
  vi.spyOn(client, 'apiFetch').mockRejectedValueOnce(new TypeError('lost reply'))
  await user.click(screen.getByRole('button', { name: '보내기' }))
  expect(writes(sessions)).toHaveLength(1)
  replace(view())
  await waitFor(() => expect(screen.queryByRole('combobox', { name: '대화 모델' })).toBeNull())
  expect(input).toHaveValue('정리해 줘')
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(writes(sessions)).toHaveLength(2)
  expect(writes(sessions)[1]).toEqual(writes(sessions)[0])
})

it('preserves the first typed question and blocks send when another tab creates the main and changes access', async () => {
  const { user, replace, writes } = arrange(view('standard', true))
  const input = await screen.findByRole('textbox')
  await user.type(input, '작성하던 첫 질문')
  replace(view('read_only'))
  expect(await screen.findByText(/다른 창에서 첫 대화를/)).toBeVisible()
  expect(input).toHaveValue('작성하던 첫 질문')
  await menu(/액세스 · 읽기 전용/)
  expect(writes(sessions)).toHaveLength(0)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await screen.findByText(/다른 창에서 설정이 바뀌었어요/)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  expect(input).toHaveValue('작성하던 첫 질문')
})

it('keeps two uploads and the draft while enforcing the shared eight target and reference limit', async () => {
  const initial = view('standard', true)
  const { user, writes } = arrange({
    ...initial,
    capabilities: { ...initial.capabilities, ...{ composer_refs_v1: true } },
  })
  const input = await screen.findByRole('textbox')
  await user.type(input, '독서회 정리 ')
  const upload = vi.spyOn(uploads, 'uploadFile').mockImplementation(async (file) => ({
    id: crypto.randomUUID(),
    filename: file.name,
    mime_type: file.type,
    size_bytes: file.size,
    url: '/local',
    created_at: time(0),
  }))
  const files = ['june', 'july'].map(
    (name) => new File([name], name + '.txt', { type: 'text/plain' }),
  )
  const open = () => user.click(screen.getByRole('button', { name: '추가' }))
  const fileInput = screen.getByLabelText('파일 첨부', { selector: 'input' })
  const clicked = vi.spyOn(fileInput, 'click')
  await open()
  await user.click(await screen.findByRole('button', { name: '파일 첨부' }))
  expect(clicked).toHaveBeenCalledOnce()
  await user.upload(fileInput, files)
  for (let index = 0; index < 8; index++) {
    await open()
    await user.click(
      await screen.findByRole('button', {
        name: index === 0 ? '담당자' : index === 1 ? '스킬·도구' : '자료',
      }),
    )
    await user.click(await screen.findByRole('option', { name: new RegExp('목록 ' + index) }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  }
  await open()
  await screen.findByText(/자료와 대상은 합쳐서 8개/)
  expect(await screen.findByRole('option', { name: /목록 8/ })).toBeDisabled()
  await user.keyboard('{Escape}')
  await user.click(screen.getByRole('button', { name: '@목록 0 선택 해제' }))
  await open()
  await user.click(await screen.findByRole('option', { name: /목록 8/ }))
  expect((input as HTMLTextAreaElement).value).toMatch(/^독서회 정리/)
  for (const f of files) expect(screen.getByText(f.name)).toBeVisible()
  expect(upload).not.toHaveBeenCalled()
  expect(writes(sessions)).toHaveLength(0)
  expect(writes('/api/moldy/links')).toHaveLength(0)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledOnce())
  expect(upload).toHaveBeenCalledTimes(2)
  expect(upload).toHaveBeenCalledWith(files[0], undefined, {
    conversationId: id,
    accessRevision: 'a'.repeat(64),
  })
  const payload = vi.mocked(chat.submitDraftMessage).mock.calls[0][2]
  expect(payload.composerRefs?.bindings.map((item) => item.id)).toEqual([targets[1].id])
  expect(payload.resourceContext?.resources.map((item) => item.id)).toEqual(
    targets.slice(2).map((item) => item.id),
  )
  expect(payload.attachmentIds).toHaveLength(2)
}, 15000)

it('fetches private text only on demand and drops the open copy after closing or access denial', async () => {
  const user = userEvent.setup()
  const entry = { id: crypto.randomUUID(), created_at: time(-10) }
  const api = '/api/moldy/drafts'
  const detail = api + '/' + entry.id
  let allowed = true
  const calls = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
    if (path === home) return view('full')
    if (path === api) return { items: [entry], next_cursor: null }
    if (path === detail && allowed) return { ...entry, text: 'Saved locally for this user' }
    throw new client.ApiError(404, 'UNAVAILABLE', 'unavailable')
  })
  render(<MoldyHome />)
  const more = await screen.findByRole('button', { name: '더보기' })
  const open = async () => {
    await user.click(more)
    await user.click(await screen.findByRole('menuitem', { name: '내 초안' }))
    return screen.findByRole('button', { name: /사본 / })
  }
  const button = await open()
  expect(calls.mock.calls.filter(([path]) => path === detail)).toHaveLength(0)
  await user.click(button)
  expect(await screen.findByText('Saved locally for this user')).toBeVisible()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(screen.queryByText('Saved locally for this user')).toBeNull())
  await waitFor(() => expect(more).toHaveFocus())
  allowed = false
  await user.click(await open())
  expect(await screen.findByText(/초안을 불러올 수 없어요/)).toBeVisible()
  expect(screen.queryByText('Saved locally for this user')).toBeNull()
  expect(calls.mock.calls.filter(([path]) => path === detail)).toHaveLength(2)
  expect(calls.mock.calls.every(([, request]) => !request?.body)).toBe(true)
})

it('keeps unread work and private chat visible but blocks mutations in read-only mode', async () => {
  const user = userEvent.setup()
  const calls = vi.spyOn(client, 'apiFetch').mockResolvedValue({
    ...view('read_only'),
    unread_work_count: 1,
    document_skills: [{ format: 'xlsx', state: 'inspecting' }],
    builder_instruction_ref: crypto.randomUUID(),
    instruction_ref: crypto.randomUUID(),
    can_start_self_task: true,
  })
  render(<MoldyHome />)
  const more = await screen.findByRole('button', { name: '더보기' })
  expect(screen.getByRole('button', { name: '맡긴 일 1건' })).toBeVisible()
  expect(more).toHaveAttribute('aria-expanded', 'false')
  await user.click(more)
  expect(await screen.findByRole('menuitem', { name: '시크릿 대화' })).toBeVisible()
  expect(more).toHaveAttribute('aria-expanded', 'true')
  expect(more).toHaveAttribute('aria-controls', screen.getByRole('menu').id)
  expect(screen.getByRole('menuitem', { name: '담당자·연결 관리' })).toHaveAttribute(
    'aria-disabled',
    'true',
  )
  await user.click(screen.getByRole('menuitem', { name: '에이전트 만들기' }))
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent(/읽기 전용에서는/)
  expect(dialog.querySelector('button:disabled')).toBeTruthy()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(more).toHaveFocus())
  expect(more).toHaveAttribute('aria-expanded', 'false')
  await user.click(more)
  await user.click(await screen.findByRole('menuitem', { name: '문서 스킬' }))
  expect(await screen.findByRole('dialog')).toHaveTextContent(/읽기 전용에서는/)
  expect(calls.mock.calls.every(([path]) => path === home)).toBe(true)
})

it('holds the draft until a model change is confirmed or cancelled', async () => {
  const initial = {
    ...view('standard'),
    model_options: models,
    model_selection: 'selection',
  }
  const { user, writes } = arrange(initial)
  const selector = await screen.findByRole('combobox', { name: '대화 모델' })
  const send = screen.getByRole('button', { name: 'submit' })
  await user.click(selector)
  await user.click(await screen.findByRole('option', { name: 'Editor' }))
  expect(send).toBeDisabled()
  expect(selector).toHaveAccessibleDescription(/Reader.*Editor/)
  expect(screen.getByText(/Reader.*Editor/).closest('[role="status"]')).toHaveTextContent(
    /Reader.*Editor/,
  )
  await user.click(await menu())
  expect(await screen.findByRole('menuitem', { name: /전체 액세스/ })).toHaveAttribute(
    'aria-disabled',
    'true',
  )
  expect(screen.getByRole('menuitem', { name: /읽기 전용/ })).not.toHaveAttribute(
    'aria-disabled',
    'true',
  )
  await user.keyboard('{Escape}')
  await user.click(screen.getByRole('button', { name: '모델 변경 취소' }))
  expect(selector).toHaveTextContent('Reader')
  await waitFor(() => expect(selector).toHaveFocus())
  expect(send).toBeEnabled()
  expect(writes(sessions)).toHaveLength(0)
  expect(writes(preview)).toHaveLength(0)
})

it('drops an unconfirmed model if the server replaces the selection or removes the candidate', async () => {
  const initial = {
    ...view(),
    model_options: models,
    model_selection: 'selection',
  }
  const { user, replace, writes } = arrange(initial)
  const selector = () => screen.getByRole('combobox', { name: '대화 모델' })
  await screen.findByRole('combobox', { name: '대화 모델' })
  const send = screen.getByRole('button', { name: 'submit' })
  for (const updated of [
    { ...initial, model_options: models.slice(0, 1) },
    { ...initial, model_selection: 'new-selection' },
  ]) {
    await user.click(selector())
    await user.click(await screen.findByRole('option', { name: 'Editor' }))
    expect(send).toBeDisabled()
    replace(updated)
    await waitFor(() => expect(selector()).toHaveTextContent('Reader'))
    await waitFor(() => expect(send).toBeEnabled())
    replace(initial)
    await waitFor(() => expect(send).toBeEnabled())
    expect(selector()).toHaveTextContent('Reader')
    expect(screen.queryByRole('button', { name: '모델 변경' })).toBeNull()
    expect(writes(sessions)).toHaveLength(0)
  }
})

it('shows a model lock independently of access and discards an unconfirmed choice until the work clears', async () => {
  const initial = {
    ...view('standard', false, 'policy'),
    model_options: models,
    model_selection: 'selection',
  }
  const { user, replace, writes } = arrange(initial)
  const selector = () => screen.getByRole('combobox', { name: '대화 모델' })
  await screen.findByRole('combobox', { name: '대화 모델' })
  await user.click(selector())
  await user.click(await screen.findByRole('option', { name: 'Editor' }))
  expect(selector()).toHaveTextContent('Editor')
  const busy = { ...initial, access: { ...initial.access, model_busy: true } }
  replace(busy)
  await waitFor(() => expect(selector()).toBeDisabled())
  expect(selector()).toHaveTextContent('Reader')
  expect(selector()).toHaveAccessibleDescription(/실행, 승인 또는 입력 대기/)
  const reason = screen.getByText(/실행, 승인 또는 입력 대기/)
  expect(reason.closest('[data-main-settings]')).toBeNull()
  expect(reason).toHaveAttribute('role', 'status')
  expect(await menu()).toBeEnabled()
  expect(screen.getByRole('button', { name: 'submit' })).toBeEnabled()
  expect(writes(sessions)).toHaveLength(0)
  replace(initial)
  await waitFor(() => expect(selector()).toBeEnabled())
  expect(selector()).toHaveTextContent('Reader')
  expect(screen.queryByText(/실행, 승인 또는 입력 대기/)).not.toBeInTheDocument()
  expect(writes(sessions)).toHaveLength(0)
})

it('explains a pending settings check, keeps the draft and requires an explicit retry', async () => {
  const initial = view('standard', true)
  let resolve!: (value: typeof initial) => void
  const slow = new Promise<typeof initial>((done) => {
    resolve = done
  })
  let loading = false
  const calls = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
    if (path === home) return loading ? slow : initial
    return {}
  })
  render(<MoldyHome />)
  const user = userEvent.setup()
  const input = await screen.findByRole('textbox')
  await user.type(input, '설정 확인 중인 원고')
  const send = screen.getByRole('button', { name: '보내기' })
  expect(send).toBeEnabled()
  loading = true
  fireEvent.focus(window)
  await waitFor(() => expect(send).toBeDisabled())
  await user.type(input, '{Enter}')
  await screen.findByText('설정 확인 중', { selector: '[data-main-access-notice] span' })
  expect(input).toHaveValue('설정 확인 중인 원고')
  loading = false
  resolve(initial)
  await waitFor(() => expect(send).toBeEnabled())
  expect(input).toHaveValue('설정 확인 중인 원고')
  expect(calls.mock.calls.filter(([path]) => path === sessions)).toHaveLength(0)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(send)
  await waitFor(() =>
    expect(calls.mock.calls.filter(([path]) => path === sessions)).toHaveLength(1),
  )
})

it('keeps the confirmed deadline visible and lets the five-minute warning replace a save', async () => {
  const { user, replace, writes } = arrange()
  await pick(user, /전체 액세스/)
  await user.click(await screen.findByRole('checkbox'))
  await user.click(screen.getByRole('button', { name: '선택한 작업 허용' }))
  await menu(/액세스 · 전체 액세스/)
  const notice = () => document.querySelector('[data-main-access-notice] span')
  await waitFor(() => expect(notice()).toBeVisible())
  const ending = view('full')
  ending.access.expires_at = time(150)
  replace(ending)
  await waitFor(() => expect(notice()).toHaveTextContent(/전체 액세스가 5분 안에/))
  expect(notice()).toHaveTextContent(/\d+:\d+:\d+/)
  const revoked = view()
  const after = { ...revoked, access: { ...revoked.access, reason: 'expired' } }
  replace(after)
  await menu(/액세스 · 기본 액세스/)
  await waitFor(() => expect(notice()).toHaveTextContent(/허용 시간이 끝났어요/))
  expect(writes(put)).toHaveLength(1)
})

it('distinguishes the preview estimate and the confirmed grant deadline', async () => {
  const { user } = arrange()
  await pick(user, /전체 액세스/)
  const review = await screen.findByRole('dialog')
  expect(review).toHaveTextContent(/예상 종료/)
  await user.click(await screen.findByRole('checkbox'))
  await user.click(screen.getByRole('button', { name: '선택한 작업 허용' }))
  await menu(/액세스 · 전체 액세스/)
  await screen.findByText(/전체 액세스를 .*\d+:\d+:\d+까지 허용했어요/)
})
