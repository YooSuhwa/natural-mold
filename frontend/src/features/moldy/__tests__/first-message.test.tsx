import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import * as chat from '@/lib/ag-ui/use-chat-session'
import { MoldyHome } from '../home'

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))
vi.mock('@/lib/chat/use-document-uploads', () => ({ useDocumentUploads: () => null }))
vi.mock('@/components/chat/moldy-chat', () => ({ MoldyChat: () => null }))
vi.mock('@/lib/ag-ui/use-chat-session', async (importOriginal) => ({
  ...(await importOriginal<typeof chat>()),
  submitDraftMessage: vi.fn(),
}))
afterEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

it.each([
  ['POLICY_BLOCKED', false, '개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.'],
  ['STALE_POLICY', true, '보호 정책이 바뀌어 메시지를 보내지 않았어요. 내용을 확인해 주세요.'],
  ['TIMEOUT', true, '개인정보 보호 검사를 완료하지 못했어요. 잠시 후 다시 시도해 주세요.'],
] as const)('keeps drafts and handles %s', async (code, retryable, message) => {
  const id = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => ({
    status: 'ready',
    models: [],
    main_generation: 0,
    context_revision: 1,
    checkpoint_id: null,
    main_conversation_id: path.endsWith('/home') ? null : id,
    execution_conversation_id: path.endsWith('/home') ? null : id,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
  }))
  const submit = vi.mocked(chat.submitDraftMessage)
  submit.mockRejectedValueOnce(
    new client.ApiError(retryable ? 503 : 422, 'CONVERSATION_GATE_' + code, 'internal', {
      retryable,
    }),
  )
  const user = userEvent.setup()
  render(<MoldyHome />)
  const text = await screen.findByRole('textbox')
  await user.type(text, 'original{Enter}')
  await screen.findByText(message)
  expect(text).toHaveValue('original')
  const send = screen.getByRole('button', { name: '보내기' })
  if (code === 'TIMEOUT') {
    await user.click(screen.getByRole('button', { name: '다시 시도' }))
  } else {
    expect(send).toBeDisabled()
    expect(screen.queryByRole('button', { name: '다시 시도' })).toBeNull()
    await user.click(text)
    await user.keyboard('{Enter}')
    expect(submit).toHaveBeenCalledTimes(1)
    await user.clear(text)
    await user.type(text, 'revised{Enter}')
  }
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(2))
  expect(submit.mock.calls[1][2].text).toBe(code === 'TIMEOUT' ? 'original' : 'revised')
  expect(submit.mock.calls[1][2].id === submit.mock.calls[0][2].id).toBe(code === 'TIMEOUT')
  expect(api.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(
    code === 'TIMEOUT' ? 1 : 2,
  )
})

it('shows document readiness separately and requests setup without sending a message', async () => {
  const id = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async () => ({
    status: 'ready',
    models: [],
    agent_id: crypto.randomUUID(),
    main_generation: 7,
    context_revision: 1,
    checkpoint_id: null,
    main_conversation_id: id,
    execution_conversation_id: id,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
    document_skills: [
      { format: 'docx', state: 'linked' },
      { format: 'pptx', state: 'inspecting' },
      { format: 'xlsx', state: 'review' },
    ],
  }))
  const user = userEvent.setup()
  render(<MoldyHome />)
  await user.click(await screen.findByRole('button', { name: '더보기' }))
  await user.click(await screen.findByRole('menuitem', { name: '문서 스킬' }))
  expect(await screen.findByText('연결됨')).toBeVisible()
  expect(screen.getByText('검사 중')).toBeVisible()
  expect(screen.getByText('검사 결과를 확인해 주세요.')).toBeVisible()
  expect(screen.getByRole('link', { name: '스킬 검사 결과 보기' })).toHaveAttribute(
    'href',
    '/skills',
  )
  expect(api.mock.calls.map(([path]) => path)).toEqual(['/api/moldy/home', '/api/moldy/home'])
  const prepare = screen.getByRole('button', { name: '준비 상태 확인 및 연결' })
  await waitFor(() => expect(prepare).toBeEnabled())
  await user.click(prepare)
  await waitFor(() =>
    expect(api.mock.calls.map(([path]) => path)).toEqual([
      '/api/moldy/home',
      '/api/moldy/home',
      '/api/moldy/sessions',
      '/api/moldy/home',
    ]),
  )
  const call = api.mock.calls.find(([path]) => path === '/api/moldy/sessions')
  expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
    mode: 'main',
    intent: 'prepare_documents',
    expected_generation: 7,
  })
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})

it('keeps the selected identity through keyboard delete, undo and redo without binding pasted labels', async () => {
  const id = crypto.randomUUID()
  const candidates = [crypto.randomUUID(), crypto.randomUUID()].map((id) => ({
    id,
    label: '리서처',
    kind: 'agent',
    allowed_intents: ['view'],
    revision: '7',
  }))
  vi.spyOn(client, 'apiFetch').mockImplementation(async (path) =>
    path.endsWith('/search')
      ? { items: candidates, next_cursor: null }
      : {
          status: 'ready',
          models: [],
          main_generation: 0,
          context_revision: 1,
          checkpoint_id: null,
          main_conversation_id: path.endsWith('/home') ? null : id,
          execution_conversation_id: path.endsWith('/home') ? null : id,
          capabilities: {
            main_context_v1: true,
            composer_refs_v1: true,
            protected_text_actions: [],
          },
        },
  )
  const user = userEvent.setup()
  render(<MoldyHome />)
  const input = await screen.findByRole('textbox')
  await user.type(input, '계획 @리')
  await screen.findByText(candidates[1].id.slice(0, 6), { exact: false })
  const frames = new Map<number, FrameRequestCallback>()
  let serial = 0
  const request = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
    frames.set(++serial, callback)
    return serial
  })
  const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => {
    frames.delete(id)
  })
  await user.keyboard('{ArrowDown}{Enter}')
  expect(input).toHaveValue('계획 @리서처 ')
  await user.keyboard('{End}{ArrowLeft}')
  for (const run of [...frames.values()]) run(performance.now())
  request.mockRestore()
  cancel.mockRestore()
  await user.keyboard('{Backspace}')
  expect(input).toHaveValue('계획  ')
  await user.keyboard('{Control>}z{/Control}')
  expect(input).toHaveValue('계획 @리서처 ')
  await user.keyboard('{Control>}{Shift>}z{/Shift}{/Control}')
  expect(input).toHaveValue('계획  ')
  await user.keyboard('{Control>}z{/Control}{End}')
  await user.paste('@리서처 확인')
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2]).toMatchObject({
    text: '계획 @리서처 @리서처 확인',
    composerRefs: {
      version: 1,
      bindings: [{ id: candidates[1].id, kind: 'agent', revision: '7', key: 'r0' }],
      segments: [{ text: '계획 ' }, { display: '@리서처', ref: 'r0' }, { text: ' @리서처 확인' }],
    },
  })
})

function setupFirstCommand() {
  const id = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) =>
    path.endsWith('/search')
      ? {
          items: [
            {
              id: 'not-selected',
              kind: 'agent',
              label: '리서처',
              allowed_intents: ['view'],
              revision: '3',
            },
          ],
          next_cursor: null,
        }
      : {
          status: 'ready',
          models: [],
          main_generation: 0,
          context_revision: 1,
          checkpoint_id: null,
          main_conversation_id: path.endsWith('/home') ? null : id,
          execution_conversation_id: path.endsWith('/home') ? null : id,
          capabilities: {
            main_context_v1: true,
            composer_refs_v1: true,
            protected_text_actions: [],
          },
        },
  )
  const user = userEvent.setup()
  render(<MoldyHome />)
  return { api, user }
}

it.each(['/stop', '/help', '/stop extra'])(
  'keeps %s local before a first message',
  async (value) => {
    const { api, user } = setupFirstCommand()
    const box = await screen.findByRole('textbox')
    await user.type(box, value)
    await user.click(screen.getByRole('button', { name: '보내기' }))
    expect(api.mock.calls.map(([path]) => path)).not.toContain('/api/moldy/sessions')
    expect(chat.submitDraftMessage).not.toHaveBeenCalled()
    if (value === '/help') expect(screen.getByText('/stop')).toBeVisible()
    else expect(box).toHaveValue(value)
  },
)
it('offers a deliberate plain text send for an unknown first command', async () => {
  const { api, user } = setupFirstCommand()
  const box = await screen.findByRole('textbox')
  await user.type(box, '/zzz 내용{Enter}')
  expect(api.mock.calls.map(([path]) => path)).not.toContain('/api/moldy/sessions')
  expect(box).toHaveValue('/zzz 내용')
  await user.click(await screen.findByRole('button', { name: '일반 글로 보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2]).toMatchObject({ text: '/zzz 내용' })
})
it.each(['/stop', '@리서처', '+리서처', '/리서처'])(
  'sends pasted text %s without looking up or selecting a candidate',
  async (value) => {
    const { api, user } = setupFirstCommand()
    const box = await screen.findByRole('textbox')
    await user.click(box)
    await user.paste(value)
    await user.keyboard('{Enter}')
    await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
    expect(api.mock.calls.map(([path]) => path)).not.toContain('/api/moldy/candidates/search')
    const draft = vi.mocked(chat.submitDraftMessage).mock.calls[0][2]
    expect(draft.text).toBe(value)
    expect(draft.composerRefs).toBeUndefined()
  },
)

function pickerRows(kind = 'agent', label = '조사 담당', ids = [crypto.randomUUID()]) {
  return {
    items: ids.map((id, index) => ({
      id,
      kind,
      label,
      availability: 'available',
      subtitle: '자료실 ' + (index + 1),
      allowed_intents: ['view'],
      revision: 'v2',
    })),
    next_cursor: null,
  }
}
it('searches in a separate field and restores the original selection without creating a session', async () => {
  const { api, user } = setupFirstCommand()
  const input = await screen.findByRole<HTMLInputElement>('textbox')
  await user.type(input, '어제 보고서 초안')
  input.setSelectionRange(3, 6)
  await user.click(screen.getByRole('button', { name: '대상 선택' }))
  const search = await screen.findByRole('combobox', { name: '대상 검색' })
  await waitFor(() => expect(search).toHaveFocus())
  await user.type(search, '안건')
  await waitFor(() =>
    expect(
      api.mock.calls.some(
        ([path, init]) =>
          path.endsWith('/search') && JSON.parse(String(init?.body)).query === '안건',
      ),
    ).toBe(true),
  )
  await user.keyboard('{Escape}')
  await waitFor(() => expect(input).toHaveFocus())
  expect(input).toHaveValue('어제 보고서 초안')
  expect([input.selectionStart, input.selectionEnd]).toEqual([3, 6])
  expect(api.mock.calls.map(([path]) => path)).not.toContain('/api/moldy/sessions')
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})
it('discards a late result and inserts only the selected namesake on Enter', async () => {
  const { api, user } = setupFirstCommand()
  const input = await screen.findByRole<HTMLInputElement>('textbox')
  await user.type(input, '앞 뒤')
  input.setSelectionRange(2, 2)
  const ids = [crypto.randomUUID(), crypto.randomUUID()]
  const initial = api.getMockImplementation()
  if (!initial) throw new Error('Missing home fixture')
  let respond: () => void = () => {}
  api.mockImplementation(async (path, init) => {
    if (!path.endsWith('/search')) return initial(path, init)
    const q = JSON.parse(String(init?.body)).query
    if (q === '조')
      return new Promise((resolve) => {
        respond = () => resolve(pickerRows('agent', '이전 검색'))
      })
    return q === '조사' ? pickerRows('agent', '조사 담당', ids) : { items: [], next_cursor: null }
  })
  await user.click(screen.getByRole('button', { name: '대상 선택' }))
  const search = await screen.findByRole('combobox', { name: '대상 검색' })
  await user.type(search, '조')
  await waitFor(() =>
    expect(
      api.mock.calls.some(
        ([p, opt]) => p.endsWith('/search') && JSON.parse(String(opt?.body)).query === '조',
      ),
    ).toBe(true),
  )
  await user.type(search, '사')
  expect(await screen.findAllByRole('option', { name: /조사 담당/ })).toHaveLength(2)
  respond()
  await user.keyboard('{ArrowDown}')
  expect(screen.queryByText('이전 검색')).toBeNull()
  expect(screen.getByRole('option', { selected: true })).toHaveTextContent('자료실 2')
  await user.keyboard('{Enter}')
  await waitFor(() => expect(input).toHaveFocus())
  expect(input).toHaveValue('앞 @조사 담당 뒤')
  expect(input.selectionStart).toBe('앞 @조사 담당 '.length)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2].composerRefs).toEqual({
    version: 1,
    bindings: [{ key: 'r0', kind: 'agent', id: ids[1], revision: 'v2' }],
    segments: [{ text: '앞 ' }, { ref: 'r0', display: '@조사 담당' }, { text: ' 뒤' }],
  })
})
it('keeps prior conversations as references and platform actions as versioned choices', async () => {
  const { api, user } = setupFirstCommand()
  const input = await screen.findByRole('textbox')
  const id = crypto.randomUUID()
  const initial = api.getMockImplementation()
  if (!initial) throw new Error('Missing home fixture')
  api.mockImplementation(async (path, init) =>
    path.endsWith('/search') ? pickerRows('conversation', '지난 기록', [id]) : initial(path, init),
  )
  await user.type(input, '기록을 확인해 줘 ')
  const open = screen.getByRole('button', { name: '대상 선택' })
  await user.click(open)
  await user.click(await screen.findByRole('option', { name: /지난 기록/ }))
  await waitFor(() => expect(input).toHaveFocus())
  expect(input).toHaveValue('기록을 확인해 줘 ')
  await user.click(open)
  await user.click(await screen.findByRole('option', { name: /에이전트 만들기/ }))
  await waitFor(() => expect(input).toHaveFocus())
  expect(input).toHaveValue('기록을 확인해 줘 /에이전트 만들기 ')
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2]).toMatchObject({
    resourceContext: { resources: [{ kind: 'conversation', id, label: '지난 기록' }] },
    composerRefs: { bindings: [{ kind: 'feature', id: 'agent.draft', revision: '1' }] },
  })
})

it('treats a paste over the same visible words as text while keeping the next selected identity', async () => {
  const { api, user } = setupFirstCommand()
  const box = await screen.findByRole<HTMLTextAreaElement>('textbox')
  const ids = [crypto.randomUUID(), crypto.randomUUID()]
  const home = api.getMockImplementation()
  if (!home) throw new Error('Missing home fixture')
  api.mockImplementation((path, init) =>
    path.endsWith('/search')
      ? Promise.resolve(pickerRows('agent', '기록 담당', ids))
      : home(path, init),
  )
  const label = '@기록 담당'
  await user.type(box, '앞 뒤')
  box.setSelectionRange(2, 2)
  for (const i of [0, 1]) {
    await user.click(screen.getByRole('button', { name: '대상 선택' }))
    const namesakes = await screen.findAllByRole('option', { name: /기록 담당/ })
    await user.click(namesakes[i])
    await waitFor(() => expect(box).toHaveFocus())
  }
  expect(box).toHaveValue('앞 ' + label + ' ' + label + ' 뒤')
  box.setSelectionRange(2, 2 + label.length)
  await user.paste(label)
  expect(box).toHaveValue('앞 ' + label + ' ' + label + ' 뒤')
  expect(screen.getAllByRole('button', { name: label + ' 선택 해제' })).toHaveLength(1)
  await user.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
  expect(vi.mocked(chat.submitDraftMessage).mock.calls[0][2].composerRefs).toEqual({
    version: 1,
    bindings: [{ key: 'r0', kind: 'agent', id: ids[1], revision: 'v2' }],
    segments: [{ text: '앞 ' + label + ' ' }, { ref: 'r0', display: label }, { text: ' 뒤' }],
  })
})

it.each([false, true])(
  'keeps the first @skill as data with separate slash choice %s',
  async (both) => {
    const id = crypto.randomUUID()
    const skill = {
      id: crypto.randomUUID(),
      kind: 'skill',
      label: 'docx-document',
      revision: '4',
      allowed_intents: ['view'],
    }
    const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, options) => {
      if (path.endsWith('/search')) {
        const body = JSON.parse(String(options?.body))
        return { items: body.kinds.includes('skill') ? [skill] : [], next_cursor: null }
      }
      return {
        status: 'ready',
        models: [],
        main_generation: 0,
        context_revision: 1,
        checkpoint_id: null,
        main_conversation_id: path.endsWith('/home') ? null : id,
        execution_conversation_id: path.endsWith('/home') ? null : id,
        capabilities: { main_context_v1: true, composer_refs_v1: true, protected_text_actions: [] },
      }
    })
    const user = userEvent.setup()
    render(<MoldyHome />)
    const input = await screen.findByRole('textbox')
    await user.type(input, '설명 @docx')
    await user.click(await screen.findByRole('button', { name: /docx-document/ }))
    expect(input).toHaveValue('설명 ')
    if (both) {
      await user.type(input, '/docx')
      await user.click(
        await screen.findByRole('button', { name: new RegExp(skill.id.slice(0, 6)) }),
      )
    }
    await user.click(screen.getByRole('button', { name: '보내기' }))
    await waitFor(() => expect(chat.submitDraftMessage).toHaveBeenCalledTimes(1))
    const body = vi.mocked(chat.submitDraftMessage).mock.calls[0][2]
    expect(body).toMatchObject({
      resourceContext: { resources: [{ kind: 'skill', id: skill.id, label: skill.label }] },
    })
    if (both)
      expect(body.composerRefs?.bindings).toEqual([
        { key: 'r0', kind: 'skill', id: skill.id, revision: '4' },
      ])
    else expect(body.composerRefs).toBeUndefined()
    const find = api.mock.calls.find(([path]) => path.endsWith('/search'))
    expect(JSON.parse(String(find?.[1]?.body))).toMatchObject({ trigger: '@', intent_hint: 'view' })
  },
)

it('requires a deliberate model choice after revocation without resending', async () => {
  const id = crypto.randomUUID()
  const replacement = { id: crypto.randomUUID(), display_name: 'Allowed' }
  const view = {
    status: 'setup_required',
    models: [] as (typeof replacement)[],
    model_options: [replacement],
    model_selection: 'a'.repeat(64),
    agent_id: crypto.randomUUID(),
    main_generation: 2,
    context_revision: 3,
    checkpoint_id: null,
    main_conversation_id: id,
    execution_conversation_id: id,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
  }
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
    if (path === '/api/moldy/sessions') return { ...view, conversation_id: id }
    return view
  })
  const user = userEvent.setup()
  render(<MoldyHome />)
  const select = await screen.findByRole('combobox', { name: '대화 모델' })
  expect(screen.queryByText(/리즈닝/)).toBeNull()
  const apply = screen.getByRole('button', { name: '모델 변경' })
  expect(apply).toBeDisabled()
  await user.click(select)
  await user.click(await screen.findByRole('option', { name: 'Allowed' }))
  expect(api.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(0)
  await user.click(apply)
  await waitFor(() =>
    expect(api.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(1),
  )
  const args = api.mock.calls.find(([path]) => path.endsWith('/sessions'))?.[1]
  expect(JSON.parse(String(args?.body))).toMatchObject({
    intent: 'select_model',
    model_id: replacement.id,
    expected_selection: view.model_selection,
    previous: { conversation_id: id, main: { main_generation: 2, context_revision: 3 } },
  })
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})

it('keeps the initial draft through loss of every model and manual recovery', async () => {
  const initial = {
    status: 'ready',
    models: [{ id: crypto.randomUUID(), display_name: 'Old' }],
    main_generation: 0,
    context_revision: null,
    checkpoint_id: null,
    main_conversation_id: null,
    execution_conversation_id: null,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
  }
  let ready = true
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => {
    if (path.endsWith('/sessions')) {
      ready = false
      throw new client.ApiError(409, 'MOLDY_MODEL_REQUIRED', 'internal')
    }
    return ready ? initial : { ...initial, status: 'setup_required', models: [] }
  })
  const user = userEvent.setup()
  render(<MoldyHome />)
  const text = await screen.findByRole('textbox')
  await user.type(text, 'first draft{Enter}')
  await user.click(await screen.findByRole('button', { name: '다시 열기' }))
  await screen.findByText(/사용할 수 있는 대화 모델이 없어요/)
  expect(screen.getByRole('textbox')).toHaveValue('first draft')
  expect(screen.getByRole('button', { name: '보내기' })).toBeDisabled()
  ready = true
  await user.click(screen.getByRole('button', { name: '다시 열기' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '보내기' })).toBeEnabled())
  expect(screen.getByRole('textbox')).toHaveValue('first draft')
  expect(api.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(1)
  expect(chat.submitDraftMessage).not.toHaveBeenCalled()
})

it('keeps a missing-key draft and reuses the session only on deliberate retry', async () => {
  const id = crypto.randomUUID()
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path) => ({
    status: 'ready',
    models: [],
    main_generation: 0,
    context_revision: 1,
    checkpoint_id: null,
    main_conversation_id: path.endsWith('/home') ? null : id,
    execution_conversation_id: path.endsWith('/home') ? null : id,
    capabilities: { main_context_v1: true, protected_text_actions: [] },
  }))
  const submit = vi.mocked(chat.submitDraftMessage)
  submit.mockRejectedValueOnce(new client.ApiError(422, 'llm_credential_required', 'internal'))
  const user = userEvent.setup()
  render(<MoldyHome />)
  const text = await screen.findByRole('textbox')
  await user.type(text, 'draft{Enter}')
  const link = await screen.findByRole('link', { name: 'API 키 등록' })
  expect(link).toHaveAttribute('href', '/settings/credentials')
  expect(link).toHaveAttribute('target', '_blank')
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  expect(screen.getByRole('alert')).toHaveTextContent(/API 키.*새 탭/)
  expect(screen.queryByText('internal')).toBeNull()
  expect(text).toHaveValue('draft')
  expect(submit).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '이 메시지 다시 보내기' }))
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(2))
  expect(submit.mock.calls[1]).toEqual(submit.mock.calls[0])
  expect(api.mock.calls.filter(([path]) => path.endsWith('/sessions'))).toHaveLength(1)
})
