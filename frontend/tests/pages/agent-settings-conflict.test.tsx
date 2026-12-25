import { focusManager, QueryClientProvider } from '@tanstack/react-query'
import { act } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { Toaster } from 'sonner'
import AgentSettingsPage from '@/app/agents/[agentId]/settings/page'
import { AgentSettingsGate } from '@/components/agent/agent-settings-gate'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import type { Agent } from '@/lib/types'
import { AVATAR_AGENT_ID, startAvatarServer } from '../mocks/agent-avatar-server'
import { mockModelList } from '../mocks/fixtures'
import { server } from '../setup'
import { createTestQueryClient, render, screen, userEvent, waitFor, within } from '../test-utils'

vi.mock('react', async () => {
  const actual = await vi.importActual('react')
  return {
    ...actual,
    use: (value: unknown) => {
      if (value && typeof value === 'object' && 'agentId' in value) return value
      return (actual as Record<string, unknown>).use(value)
    },
  }
})
vi.mock('@xyflow/react', async (importOriginal) =>
  (await import('../mocks/react-flow')).reactFlowWithOnly('agent', importOriginal),
)
vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: [] }) }))
vi.mock('@/components/agent/assistant-panel', () => ({ AssistantPanel: () => null }))
vi.mock('@/app/agents/[agentId]/settings/_components/right-panel/test-chat-panel', () => ({
  TestChatPanel: () => null,
}))
vi.mock('@/app/agents/[agentId]/settings/_components/right-panel/settings-panel', () => ({
  SettingsPanel: () => null,
}))

const SAVED = '저장되었습니다'
const FAILED = '저장에 실패했습니다'
const CHANGED_FIRST = '다른 사람이 먼저 변경했어요'
const CHANGED_MEANWHILE = '저장된 설정이 그사이 바뀌었어요'
const NEXT_STEP = '최신 설정을 불러왔고, 고치던 내용은 그대로 있어요. 확인한 뒤 다시 저장해 주세요.'

function renderSettings(queries = createTestQueryClient()) {
  render(
    <QueryClientProvider client={queries}>
      <AgentSettingsGate agentId={AVATAR_AGENT_ID}>
        <AgentSettingsPage
          params={{ agentId: AVATAR_AGENT_ID } as unknown as Promise<{ agentId: string }>}
        />
      </AgentSettingsGate>
      <Toaster />
    </QueryClientProvider>,
  )
}

const saveButton = () => within(screen.getByRole('banner')).getByRole('button', { name: '저장' })

async function askedBeforeLeaving(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '돌아가기' }))
  return screen.queryByText('저장하지 않은 변경 사항을 버리고 나갈까요?') !== null
}

async function openSettings(settings: Partial<Agent> = {}, toolIds = ['tool-1']) {
  const fake = startAvatarServer()
  fake.state.settings = settings
  fake.state.toolIds = toolIds
  const user = userEvent.setup()
  const queries = createTestQueryClient()
  renderSettings(queries)
  const description = await screen.findByRole('textbox', { name: '설명' })
  const instructions = screen.getByPlaceholderText('에이전트 지침을 입력하세요')
  await waitFor(() => expect(description).toHaveValue('A test agent'))

  return {
    user,
    description,
    instructions,
    server: fake.state,
    stored: () => fake.agent(),
    somebodyElseSaves(settings: Partial<Agent>) {
      fake.state.settings = { ...fake.state.settings, ...settings }
      fake.bump()
    },
    async write(field: HTMLElement, text: string) {
      await user.clear(field)
      await user.type(field, text)
    },
    async save() {
      await user.click(saveButton())
    },
    async comeBackToTheTab() {
      const reads = fake.state.detailReads
      focusManager.setFocused(false)
      focusManager.setFocused(true)
      await waitFor(() => expect(fake.state.detailReads).toBeGreaterThan(reads))
    },
    readsFinish: () => waitFor(() => expect(queries.isFetching()).toBe(0)),
    loaded: () => queries.getQueryData<Agent>(agentQueryKeys.detail(AVATAR_AGENT_ID)),
    async comeBackToAFailedRead() {
      await this.comeBackToTheTab()
      await waitFor(() =>
        expect(queries.getQueryState(agentQueryKeys.detail(AVATAR_AGENT_ID))?.status).toBe('error'),
      )
    },
    async somebodyElsesChangeLoads(settings: Partial<Agent>) {
      const name = `다른 사람의 이름 ${fake.state.clock}`
      this.somebodyElseSaves({ ...settings, name })
      await this.comeBackToTheTab()
      await waitFor(() => expect(screen.getByDisplayValue(name)).toBeInTheDocument())
    },
    async editInTheVisualTab(label: string, text: string) {
      await user.click(screen.getByRole('tab', { name: '비주얼' }))
      await user.click(await screen.findByRole('button', { name: '에이전트 편집' }))
      const editor = within(await screen.findByRole('dialog', { name: '이름' }))
      await this.write(editor.getByRole('textbox', { name: label }), text)
      return () => user.click(editor.getByRole('button', { name: '완료' }))
    },
  }
}

beforeAll(() => import('@/components/agent/visual-settings/visual-settings-island'), 30_000)
afterEach(() => focusManager.setFocused(undefined))

describe('saving agent settings that somebody else changed first', () => {
  it('explains the refusal, loads their change and keeps the edit for the next save', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.user.click(await screen.findByRole('button', { name: /^제거 Web Search/ }))
    page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })

    await page.save()

    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(screen.getByText(NEXT_STEP)).toBeInTheDocument()
    expect(page.instructions).toHaveValue('다른 사람의 지침')
    expect(page.description).toHaveValue('내 설명')
    expect(page.stored().description).toBe('A test agent')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      description: '내 설명',
      system_prompt: '다른 사람의 지침',
      tools: [],
    })
  })

  it('names a setting both people changed before replacing it', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.write(page.instructions, '내 지침')
    page.somebodyElseSaves({ system_prompt: '다른 사람의 지침', name: '다른 사람의 이름' })
    await page.save()
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(page.instructions).toHaveValue('내 지침')

    await page.save()

    const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
    expect(dialog).toHaveTextContent('지침')
    expect(dialog).not.toHaveTextContent('설명')
    expect(dialog).not.toHaveTextContent('이름')
    expect(
      within(dialog).getByRole('link', { name: '저장된 설정을 새 탭에서 보기' }),
    ).toHaveAttribute('href', `/agents/${AVATAR_AGENT_ID}/settings`)
    await page.user.click(within(dialog).getByRole('button', { name: '취소' }))
    expect(page.stored().system_prompt).toBe('다른 사람의 지침')
    expect(page.instructions).toHaveValue('내 지침')

    await page.save()
    await page.user.click(await screen.findByRole('button', { name: '내 입력으로 저장' }))

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      name: '다른 사람의 이름',
      description: '내 설명',
      system_prompt: '내 지침',
    })
  })

  it('asks before replacing a change that coming back to the tab already loaded', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseSaves({ description: '다른 사람의 설명', system_prompt: '다른 사람의 지침' })
    await page.comeBackToTheTab()
    await waitFor(() => expect(page.instructions).toHaveValue('다른 사람의 지침'))

    await page.save()

    const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
    expect(dialog).toHaveTextContent('설명')
    expect(page.stored().description).toBe('다른 사람의 설명')
  })

  it.each(['coming back to the tab', 'a refused save'])(
    'asks before undoing a change that somebody else also made, seen by %s',
    async (seenBy) => {
      const page = await openSettings()
      await page.write(page.description, '같은 설명')
      await page.write(page.instructions, '내 지침')
      if (seenBy === 'a refused save') {
        page.somebodyElseSaves({ description: '같은 설명', name: '다른 사람의 이름' })
        await page.save()
        expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
      } else {
        await page.somebodyElsesChangeLoads({ description: '같은 설명' })
      }
      await page.write(page.description, 'A test agent')

      await page.save()

      const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
      expect(dialog).toHaveTextContent('겹친 항목: 설명 내 입력으로')
      expect(page.stored().description).toBe('같은 설명')
    },
  )

  it('does not ask about an edit that starts from what they saved', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.somebodyElsesChangeLoads({ description: '다른 사람의 설명' })
    await page.write(page.description, '다른 사람의 설명')
    await page.somebodyElsesChangeLoads({
      description: '다시 고친 설명',
      system_prompt: '다른 사람의 지침',
    })
    expect(page.description).toHaveValue('다시 고친 설명')
    await page.user.type(page.description, '에 덧붙임')
    await page.user.type(page.instructions, '에 덧붙임')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      description: '다시 고친 설명에 덧붙임',
      system_prompt: '다른 사람의 지침에 덧붙임',
    })
  })

  it('asks before a setting typed in the visual tab replaces theirs', async () => {
    const page = await openSettings()
    const finish = await page.editInTheVisualTab('시스템 프롬프트', '내 지침')
    await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })
    await finish()

    await page.save()

    const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
    expect(dialog).toHaveTextContent('겹친 항목: 지침')
    expect(page.stored().system_prompt).toBe('다른 사람의 지침')
  })

  it('leaves a setting alone that was open in the visual tab but not edited', async () => {
    const page = await openSettings()
    await (
      await page.editInTheVisualTab('설명', '첫 설명')
    )()
    const finish = await page.editInTheVisualTab('설명', '내 설명')
    await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })
    await finish()

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      description: '내 설명',
      system_prompt: '다른 사람의 지침',
    })
  })

  it('keeps both versions of a starter question that two people changed', async () => {
    const page = await openSettings({ opener_questions: ['원래 질문', '남는 질문'] })
    await page.user.click(screen.getByRole('tab', { name: '시작 질문' }))
    await page.user.click(screen.getAllByRole('button', { name: '편집' })[0])
    await page.write(screen.getByDisplayValue('원래 질문'), '내 질문')
    await page.somebodyElsesChangeLoads({ opener_questions: ['다른 사람의 질문', '남는 질문'] })
    await page.user.type(screen.getByDisplayValue('내 질문'), '{Enter}')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().opener_questions).toEqual(['다른 사람의 질문', '남는 질문', '내 질문'])
  })

  it('edits a starter question where it is after they removed the one above', async () => {
    const page = await openSettings({ opener_questions: ['원래 질문', '남는 질문', '끝 질문'] })
    await page.user.click(screen.getByRole('tab', { name: '시작 질문' }))
    await page.user.click(screen.getAllByRole('button', { name: '편집' })[1])
    await page.write(screen.getByDisplayValue('남는 질문'), '내 질문')
    await page.somebodyElsesChangeLoads({ opener_questions: ['남는 질문', '끝 질문'] })
    await page.user.type(screen.getByDisplayValue('내 질문'), '{Enter}')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().opener_questions).toEqual(['내 질문', '끝 질문'])
  })

  it('does not bring back a starter question that was open but not edited', async () => {
    const page = await openSettings({ opener_questions: ['원래 질문', '남는 질문'] })
    await page.write(page.description, '내 설명')
    await page.user.click(screen.getByRole('tab', { name: '시작 질문' }))
    await page.user.click(screen.getAllByRole('button', { name: '편집' })[0])
    await page.somebodyElsesChangeLoads({ opener_questions: ['남는 질문'] })
    await page.user.type(screen.getByDisplayValue('원래 질문'), '{Enter}')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().opener_questions).toEqual(['남는 질문'])
  })

  it.each([2, 12])(
    'does not repeat one of %i starter questions that both people fixed the same way',
    async (count) => {
      const others = Array.from({ length: count - 1 }, (_, index) => `질문 ${index}`)
      const page = await openSettings({ opener_questions: ['무엇을 도와드릴가요?', ...others] })
      await page.write(page.description, '내 설명')
      await page.user.click(screen.getByRole('tab', { name: '시작 질문' }))
      await page.user.click(screen.getAllByRole('button', { name: '편집' })[0])
      await page.write(screen.getByDisplayValue('무엇을 도와드릴가요?'), '무엇을 도와드릴까요?')
      await page.somebodyElsesChangeLoads({ opener_questions: ['무엇을 도와드릴까요?', ...others] })
      await page.user.type(screen.getByDisplayValue('무엇을 도와드릴까요?'), '{Enter}')
      expect(screen.queryByDisplayValue('무엇을 도와드릴까요?')).not.toBeInTheDocument()

      await page.save()

      expect(await screen.findByText(SAVED)).toBeInTheDocument()
      expect(page.stored().opener_questions).toEqual(['무엇을 도와드릴까요?', ...others])
    },
  )

  it('does not add an edited starter question to a full list', async () => {
    const full = Array.from({ length: 12 }, (_, index) => `질문 ${index}`)
    const page = await openSettings({ opener_questions: full })
    await page.user.click(screen.getByRole('tab', { name: '시작 질문' }))
    await page.user.click(screen.getAllByRole('button', { name: '편집' })[0])
    const editor = await screen.findByDisplayValue('질문 0')
    await page.write(editor, '내 질문')
    await page.somebodyElsesChangeLoads({
      opener_questions: ['다른 사람의 질문', ...full.slice(1)],
    })
    await page.user.type(screen.getByDisplayValue('내 질문'), '{Enter}')
    expect(screen.getByDisplayValue('내 질문')).toBeInTheDocument()

    await page.user.click(screen.getAllByRole('button', { name: '삭제' })[1])
    await page.user.type(screen.getByDisplayValue('내 질문'), '{Enter}')
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().opener_questions).toEqual([
      '다른 사람의 질문',
      ...full.slice(2),
      '내 질문',
    ])
  })

  it('still asks after a slider passed the value they saved', async () => {
    const page = await openSettings()
    await page.user.click(screen.getByRole('button', { name: '모델 설정' }))
    const [temperature] = await screen.findAllByRole('slider')
    act(() => temperature.focus())
    await page.user.keyboard('{ArrowRight}')
    await page.somebodyElsesChangeLoads({ model_params: { temperature: 0.9 } })
    await page.user.keyboard('{ArrowRight}{ArrowRight}{Escape}')

    await page.save()

    const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
    expect(dialog).toHaveTextContent('겹친 항목: 모델 설정')
    expect(page.stored().model_params?.temperature).toBe(0.9)
  })

  it('does not open the question by itself after it went away', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.somebodyElsesChangeLoads({ description: '다른 사람의 설명' })
    await page.save()
    expect(await screen.findByRole('alertdialog')).toBeInTheDocument()
    await page.somebodyElsesChangeLoads({ description: '내 설명' })
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    await page.write(page.instructions, '내 지침')

    await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('keeps a change that arrives while the confirmation is open', async () => {
    const page = await openSettings()
    await page.write(page.instructions, '내 지침')
    page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })
    await page.save()
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    await page.save()
    const confirm = await screen.findByRole('button', { name: '내 입력으로 저장' })
    page.somebodyElseSaves({ description: '다른 사람의 설명' })
    await page.comeBackToTheTab()
    await waitFor(() => expect(page.description).toHaveValue('다른 사람의 설명'))

    await page.user.click(confirm)

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      description: '다른 사람의 설명',
      system_prompt: '내 지침',
    })
  })

  it('names a setting that starts to overlap while the confirmation is open', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.write(page.instructions, '내 지침')
    await page.somebodyElsesChangeLoads({ description: '다른 사람의 설명' })
    await page.save()
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('겹친 항목: 설명 내 입력으로')

    await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })

    expect(dialog).toHaveTextContent('겹친 항목: 설명, 지침 내 입력으로')
  })

  it('does not ask again when a confirmed save fails', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseSaves({ description: '다른 사람의 설명' })
    await page.save()
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    await page.save()
    page.server.saveError = 500
    await page.user.click(await screen.findByRole('button', { name: '내 입력으로 저장' }))
    expect(await screen.findByText(FAILED)).toBeInTheDocument()

    page.server.saveError = null
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('내 설명')
  })

  it('notices a setting switched back to what I saved earlier', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    page.somebodyElseSaves({ description: '다른 사람의 설명' })
    await page.comeBackToTheTab()
    await waitFor(() => expect(page.description).toHaveValue('다른 사람의 설명'))
    await page.write(page.instructions, '내 지침')
    page.somebodyElseSaves({ description: '내 설명' })

    await page.save()

    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(page.description).toHaveValue('내 설명')
    expect(page.stored().description).toBe('내 설명')
  })

  it('looks again when another change lands while the save is retried', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseSaves({ is_favorite: true })
    server.use(
      http.get(
        `*/api/agents/${AVATAR_AGENT_ID}`,
        () => {
          const read = page.stored()
          page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })
          return HttpResponse.json(read)
        },
        { once: true },
      ),
    )

    await page.save()

    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(page.instructions).toHaveValue('다른 사람의 지침')
    expect(page.stored().description).toBe('A test agent')
  })

  it('keeps an input put back to its old value when an older read arrives late', async () => {
    const page = await openSettings()
    const before = (page.instructions as HTMLTextAreaElement).value
    await page.write(page.description, '내 설명')
    const late = Promise.withResolvers<void>()
    const started = Promise.withResolvers<void>()
    server.use(
      http.get(
        `*/api/agents/${AVATAR_AGENT_ID}`,
        async () => {
          const old = page.stored()
          started.resolve()
          await late.promise
          return HttpResponse.json(old)
        },
        { once: true },
      ),
    )
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    await started.promise
    page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })
    await page.save()
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(page.instructions).toHaveValue('다른 사람의 지침')
    await page.write(page.instructions, before)

    late.resolve()
    await page.readsFinish()
    await page.comeBackToTheTab()
    await page.readsFinish()

    expect(page.instructions).toHaveValue(before)
    expect(page.description).toHaveValue('내 설명')
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({ description: '내 설명', system_prompt: before })
  })
})

describe.each(['form', 'visual'] as const)('the model settings in the %s tab', (tab) => {
  const plain = { ...mockModelList[0], id: 'model-plain', display_name: 'Plain' }
  const onlyTopP = {
    ...plain,
    id: 'model-top-p',
    display_name: 'Only Top P',
    supports_temperature: false,
    supports_top_p: true,
  }
  const neither = {
    ...onlyTopP,
    id: 'model-neither',
    display_name: 'Neither',
    supports_top_p: false,
  }

  beforeEach(() =>
    server.use(http.get('*/api/models', () => HttpResponse.json([plain, onlyTopP, neither]))),
  )

  async function openModelSettings(page: Awaited<ReturnType<typeof openSettings>>) {
    if (tab === 'form') {
      await page.user.click(screen.getByRole('button', { name: '모델 설정' }))
      const dialog = within(await screen.findByRole('dialog'))
      return {
        dialog,
        async pick(name: string) {
          await page.user.click(dialog.getAllByRole('combobox')[0])
          await page.user.click(await screen.findByRole('option', { name: new RegExp(name) }))
        },
      }
    }
    await page.user.click(screen.getByRole('tab', { name: '비주얼' }))
    await page.user.click(await screen.findByRole('button', { name: '에이전트 편집' }))
    const dialog = within(await screen.findByRole('dialog', { name: '이름' }))
    return {
      dialog,
      pick: async (name: string) =>
        page.user.click(await dialog.findByRole('button', { name: new RegExp(name) })),
    }
  }

  it('offers what the picked model takes and keeps the saved values', async () => {
    const page = await openSettings({
      model: plain,
      model_params: { temperature: 0.3, top_p: 0.6, max_tokens: 2048 },
    })
    const { dialog, pick } = await openModelSettings(page)
    const offered = () =>
      ['Temperature', 'Top P'].filter((label) => dialog.queryByText(label) !== null)
    expect(offered()).toEqual(['Temperature', 'Top P'])

    await pick('Only Top P')
    await waitFor(() => expect(offered()).toEqual(['Top P']))
    await pick('Neither')
    await waitFor(() => expect(offered()).toEqual([]))
    await pick('Plain')
    await waitFor(() => expect(offered()).toEqual(['Temperature', 'Top P']))
    expect(dialog.getByText('0.3')).toBeInTheDocument()
    expect(dialog.getByText('0.6')).toBeInTheDocument()

    await pick('Neither')
    await page.user.click(dialog.getByRole('button', { name: '완료' }))
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      model_id: neither.id,
      model_params: { temperature: 0.3, top_p: 0.6, max_tokens: 2048 },
    })
  })

  it('keeps offering what only a fallback model takes and says so', async () => {
    const page = await openSettings({
      model: plain,
      model_params: { temperature: 0.3, top_p: 0.6, max_tokens: 2048 },
    })
    const { dialog, pick } = await openModelSettings(page)
    const note = /Fallback 모델이 답할 때만 적용돼요/
    expect(dialog.getByText('Temperature')).toBeInTheDocument()
    expect(dialog.queryByText(note)).toBeNull()

    await page.somebodyElsesChangeLoads({ model_fallback_ids: [onlyTopP.id] })
    await pick('Neither')

    await waitFor(() => expect(dialog.queryByText('Temperature')).toBeNull())
    expect(dialog.getByText('Top P')).toBeInTheDocument()
    expect(dialog.getByText('0.6')).toBeInTheDocument()
    expect(dialog.getByText(note)).toBeInTheDocument()
  })
})

describe('when two people change the model and its reasoning strength', () => {
  const sonnet = mockModelList[1]
  const opus = {
    ...mockModelList[0],
    id: 'model-opus',
    provider: 'openai_compatible',
    model_name: 'claude-opus-5-5',
    display_name: 'Opus',
  }
  const strongOpus = {
    model: opus,
    model_params: { temperature: 0.7, reasoning_effort: 'high' },
  } satisfies Partial<Agent>

  beforeEach(() =>
    server.use(http.get('*/api/models', () => HttpResponse.json([...mockModelList, opus]))),
  )

  async function confirmMine(page: Awaited<ReturnType<typeof openSettings>>) {
    const dialog = await screen.findByRole('alertdialog', { name: '같은 항목이 먼저 변경됐어요' })
    expect(dialog).toHaveTextContent('겹친 항목: 모델 설정')
    await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
  }

  it('does not put theirs on a model picked in the visual tab', async () => {
    const page = await openSettings()
    await page.user.click(screen.getByRole('tab', { name: '비주얼' }))
    await page.user.click(await screen.findByRole('button', { name: '에이전트 편집' }))
    const editor = within(await screen.findByRole('dialog', { name: '이름' }))
    await page.user.click(await editor.findByRole('button', { name: /Claude Sonnet 4/ }))
    await page.somebodyElsesChangeLoads(strongOpus)
    await page.user.click(editor.getByRole('button', { name: '완료' }))

    await page.save()

    await confirmMine(page)
    expect(page.stored()).toMatchObject({ model_id: sonnet.id })
    expect(page.stored().model_params).not.toHaveProperty('reasoning_effort')
  })

  it('does not put theirs on a model picked in the form', async () => {
    const page = await openSettings()
    await page.user.click(screen.getByRole('button', { name: '모델 설정' }))
    const [model] = within(await screen.findByRole('dialog')).getAllByRole('combobox')
    await page.user.click(model)
    await page.user.click(await screen.findByRole('option', { name: /Claude Sonnet 4/ }))
    await page.user.keyboard('{Escape}')
    await page.somebodyElsesChangeLoads(strongOpus)

    await page.save()

    await confirmMine(page)
    expect(page.stored()).toMatchObject({ model_id: sonnet.id })
    expect(page.stored().model_params).not.toHaveProperty('reasoning_effort')
  })

  it('asks before putting mine on the model they picked', async () => {
    const page = await openSettings({ model: opus })
    await page.user.click(screen.getByRole('button', { name: '모델 설정' }))
    await page.user.click(await screen.findByRole('switch'))
    await page.user.keyboard('{Escape}')
    await page.somebodyElsesChangeLoads({ model: sonnet })

    await page.save()

    await confirmMine(page)
    expect(page.stored()).toMatchObject({
      model_id: opus.id,
      model_params: { reasoning_effort: 'high' },
    })
  })
})

describe('when somebody else attached a tool that this person cannot see', () => {
  async function openSharedSettings() {
    const page = await openSettings({ my_permissions: ['can_run', 'can_view_config', 'can_edit'] })
    const attached = ['tool-1', 'tool-of-somebody-else']
    return {
      ...page,
      attached,
      somebodyElseAttachesTool(settings: Partial<Agent> = {}) {
        page.server.toolIds = attached
        page.somebodyElseSaves(settings)
      },
    }
  }

  it('saves another setting and keeps that tool', async () => {
    const page = await openSharedSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseAttachesTool()

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('내 설명')
    expect(page.server.toolIds).toEqual(page.attached)
  })

  it('asks before replacing the tools', async () => {
    const page = await openSharedSettings()
    await page.write(page.description, '내 설명')
    await page.user.click(await screen.findByRole('button', { name: /^제거 Web Search/ }))
    page.somebodyElseAttachesTool()
    await page.save()
    expect(await screen.findByText(CHANGED_MEANWHILE)).toBeInTheDocument()
    expect(screen.getByText(NEXT_STEP)).toBeInTheDocument()
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
    expect(page.server.toolIds).toEqual(page.attached)

    await page.save()

    const dialog = await screen.findByRole('alertdialog', { name: '연결 변경을 저장할까요?' })
    expect(dialog).toHaveTextContent('바꾼 항목: 도구·스킬 다른 사람이')
    expect(dialog).toHaveTextContent(
      '다른 사람이 연결한 항목은 보이지 않을 수 있고, 저장하면 지워질 수 있어요.',
    )
    expect(page.server.toolIds).toEqual(page.attached)
    await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.server.toolIds).toEqual([])
  })

  it('keeps the question as it was while it closes', async () => {
    const page = await openSharedSettings()
    await page.user.click(await screen.findByRole('button', { name: /^제거 Web Search/ }))
    page.somebodyElseAttachesTool()
    await page.save()
    expect(await screen.findByText(CHANGED_MEANWHILE)).toBeInTheDocument()
    await page.save()
    const dialog = await screen.findByRole('alertdialog', { name: '연결 변경을 저장할까요?' })
    const fading = { finished: new Promise(() => {}) } as unknown as Animation
    dialog.getAnimations = () => [fading]

    await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(dialog).toHaveTextContent('연결 변경을 저장할까요?바꾼 항목: 도구·스킬 다른 사람이')
  })
})

describe('saving agent settings again after the answer to a save was lost', () => {
  type Settings = Awaited<ReturnType<typeof openSettings>>
  async function loseTheAnswer(
    settings?: Partial<Agent>,
    edit?: (page: Settings) => Promise<void>,
    toolIds?: string[],
  ) {
    const page = await openSettings(settings, toolIds)
    await page.write(page.description, '내 설명')
    await edit?.(page)
    page.server.loseSaveResponse = true
    await page.save()
    expect(await screen.findByText(FAILED)).toBeInTheDocument()
    expect(page.stored().description).toBe('내 설명')
    page.server.loseSaveResponse = false
    return page
  }

  it('saves the same edit', async () => {
    const page = await loseTheAnswer()

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
  })

  it('saves a further edit of the same setting without asking', async () => {
    const page = await loseTheAnswer()
    await page.write(page.description, '더 고친 설명')
    await page.comeBackToTheTab()

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('더 고친 설명')
  })

  it('saves a further edit after removing a tool that was marked required', async () => {
    const page = await loseTheAnswer({ required_link_ids: ['tool-1'] }, async ({ user }) =>
      user.click(await screen.findByRole('button', { name: /^제거 Web Search/ })),
    )
    expect(page.stored()).toMatchObject({ tools: [], required_link_ids: [] })
    await page.write(page.description, '더 고친 설명')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
    expect(page.stored().description).toBe('더 고친 설명')
  })

  it('has nothing left to save after changing the model settings again', async () => {
    const page = await openSettings()
    const moveTemperature = async () => {
      await page.user.click(screen.getByRole('button', { name: '모델 설정' }))
      const [temperature] = await screen.findAllByRole('slider')
      act(() => temperature.focus())
      await page.user.keyboard('{ArrowRight}{Escape}')
    }
    await moveTemperature()
    page.server.loseSaveResponse = true
    await page.save()
    expect(await screen.findByText(FAILED)).toBeInTheDocument()
    page.server.loseSaveResponse = false
    await moveTemperature()
    await page.somebodyElsesChangeLoads({})

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().model_params?.temperature).toBe(0.9)
    expect(saveButton()).toBeDisabled()
  })

  it('does not blame somebody else when only the lost save changed the tools', async () => {
    const page = await loseTheAnswer(
      { my_permissions: ['can_run', 'can_view_config', 'can_edit'] },
      async ({ user }) =>
        user.click(await screen.findByRole('button', { name: /^제거 Web Search/ })),
      ['tool-1', 'tool-2'],
    )
    await page.user.click(screen.getByRole('button', { name: /^제거 My Custom API/ }))

    await page.save()

    expect(await screen.findByText(CHANGED_MEANWHILE)).toBeInTheDocument()
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
    await page.save()
    const dialog = await screen.findByRole('alertdialog', { name: '연결 변경을 저장할까요?' })
    await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.server.toolIds).toEqual([])
  })

  it('saves a setting put back to how it was before that save', async () => {
    const page = await loseTheAnswer({}, ({ write, instructions }) =>
      write(instructions, '내 지침'),
    )
    await page.write(page.instructions, 'You are a helpful assistant.')

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored()).toMatchObject({
      description: '내 설명',
      system_prompt: 'You are a helpful assistant.',
    })
    expect(page.instructions).toHaveValue('You are a helpful assistant.')
  })

  it('can save the only edit put back, and asks before leaving', async () => {
    const page = await loseTheAnswer()
    await page.write(page.description, 'A test agent')
    expect(saveButton()).toBeEnabled()
    expect(await askedBeforeLeaving(page.user)).toBe(true)
    await page.user.click(screen.getByRole('button', { name: '취소' }))

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('A test agent')
    await waitFor(() => expect(saveButton()).toBeDisabled())
    expect(await askedBeforeLeaving(page.user)).toBe(false)
  })

  it('keeps a setting put back when the page reads the lost save first', async () => {
    const page = await loseTheAnswer({}, ({ write, instructions }) =>
      write(instructions, '내 지침'),
    )
    await page.write(page.instructions, 'You are a helpful assistant.')
    await page.somebodyElsesChangeLoads({})

    expect(page.instructions).toHaveValue('You are a helpful assistant.')
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().system_prompt).toBe('You are a helpful assistant.')
  })

  it('keeps a setting put back when somebody else changed another one', async () => {
    const page = await loseTheAnswer({}, ({ write, instructions }) =>
      write(instructions, '내 지침'),
    )
    await page.write(page.instructions, 'You are a helpful assistant.')
    page.somebodyElseSaves({ name: '다른 사람의 이름' })

    await page.save()

    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(screen.getByDisplayValue('다른 사람의 이름')).toBeInTheDocument()
    expect(page.instructions).toHaveValue('You are a helpful assistant.')
  })

  it("reports success and leaves somebody else's later change alone", async () => {
    const page = await loseTheAnswer()
    page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })

    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
    await waitFor(() => expect(page.instructions).toHaveValue('다른 사람의 지침'))
    expect(page.stored().system_prompt).toBe('다른 사람의 지침')
  })
})

it('saves at once when only the favorite or the picture changed', async () => {
  const page = await openSettings()
  await page.write(page.description, '내 설명')
  page.somebodyElseSaves({ is_favorite: true, image_url: '/new.png' })

  await page.save()

  expect(await screen.findByText(SAVED)).toBeInTheDocument()
  expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
  expect(page.stored()).toMatchObject({ description: '내 설명', is_favorite: true })
})

it('does not take typing during a save for somebody else changing the setting', async () => {
  const page = await openSettings()
  let answer = () => {}
  page.server.saveAnswer = new Promise((resolve) => (answer = resolve))
  await page.write(page.description, '내 설명')
  await page.save()
  await waitFor(() => expect(page.stored().description).toBe('내 설명'))
  await page.user.type(page.description, ' 이어서')
  const reads = page.server.detailReads
  answer()
  expect(await screen.findByText(SAVED)).toBeInTheDocument()
  await waitFor(() => expect(page.server.detailReads).toBeGreaterThan(reads))

  await page.save()

  await waitFor(() => expect(page.stored().description).toBe('내 설명 이어서'))
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
})

it('keeps a setting put back while its save is running', async () => {
  const page = await openSettings()
  let answer = () => {}
  page.server.saveAnswer = new Promise((resolve) => (answer = resolve))
  await page.write(page.description, '내 설명')
  await page.save()
  await waitFor(() => expect(page.stored().description).toBe('내 설명'))
  await page.write(page.description, 'A test agent')
  answer()
  expect(await screen.findByText(SAVED)).toBeInTheDocument()
  await page.somebodyElsesChangeLoads({})

  expect(page.description).toHaveValue('A test agent')
  await page.save()

  await waitFor(() => expect(page.stored().description).toBe('A test agent'))
})

describe.each(['You are a helpful assistant.', '내 지침'])(
  'when "%s" was typed over what somebody else saved',
  (mine) => {
    it('keeps it when the answer to an earlier save comes late', async () => {
      const page = await openSettings()
      let answer = () => {}
      page.server.saveAnswer = new Promise((resolve) => (answer = resolve))
      await page.write(page.description, '내 설명')
      await page.save()
      await waitFor(() => expect(page.stored().description).toBe('내 설명'))
      await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })
      await page.write(page.instructions, mine)
      let read = () => {}
      page.server.detailAnswer = new Promise((resolve) => (read = resolve))
      page.somebodyElseSaves({ name: '더 나중 이름' })
      answer()
      expect(await screen.findByText(SAVED)).toBeInTheDocument()
      read()
      await waitFor(() => expect(screen.getByDisplayValue('더 나중 이름')).toBeInTheDocument())

      await page.save()

      await waitFor(() => expect(page.stored().system_prompt).toBe(mine))
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    })

    it('keeps it when a refused save reads older settings late', async () => {
      const page = await openSettings()
      await page.write(page.description, '내 설명')
      page.somebodyElseSaves({ description: '다른 사람의 설명' })
      let read = () => {}
      page.server.detailAnswer = new Promise((resolve) => (read = resolve))
      const reads = page.server.detailReads
      await page.save()
      await waitFor(() => expect(page.server.detailReads).toBeGreaterThan(reads))
      page.server.detailAnswer = Promise.resolve()
      await page.somebodyElsesChangeLoads({ system_prompt: '다른 사람의 지침' })
      await page.write(page.instructions, mine)
      read()
      expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()

      await page.save()

      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toHaveTextContent('겹친 항목: 설명 내 입력으로')
      await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))
      await waitFor(() => expect(page.stored().system_prompt).toBe(mine))
    })
  },
)

describe('saving twice before the page has read the agent again', () => {
  it('saves both changes to the tools of a shared agent', async () => {
    const page = await openSettings(
      { my_permissions: ['can_run', 'can_view_config', 'can_edit'] },
      ['tool-1', 'tool-2'],
    )
    let read = () => {}
    page.server.detailAnswer = new Promise((resolve) => (read = resolve))
    await page.user.click(await screen.findByRole('button', { name: /^제거 Web Search/ }))
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    await page.user.click(screen.getByRole('button', { name: /^제거 My Custom API/ }))

    await page.save()
    read()

    await waitFor(() => expect(page.server.toolIds).toEqual([]))
    expect(screen.queryByText(CHANGED_FIRST)).not.toBeInTheDocument()
  })

  it('does not take the second one for somebody else changing the setting', async () => {
    const page = await openSettings()
    let read = () => {}
    page.server.detailAnswer = new Promise((resolve) => (read = resolve))
    await page.write(page.description, '첫 설명')
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    let answer = () => {}
    page.server.saveAnswer = new Promise((resolve) => (answer = resolve))
    await page.write(page.description, '둘째 설명')
    await page.save()
    read()
    await waitFor(() => expect(page.stored().description).toBe('둘째 설명'))
    await page.user.type(page.description, ' 이어서')
    answer()
    await page.somebodyElsesChangeLoads({})

    await page.save()

    await waitFor(() => expect(page.stored().description).toBe('둘째 설명 이어서'))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })
})

it.each([403, 500])('keeps the general message when a save fails with %i', async (status) => {
  const page = await openSettings()
  await page.write(page.description, '내 설명')
  page.server.saveError = status

  await page.save()

  expect(await screen.findByText(FAILED)).toBeInTheDocument()
  expect(page.description).toHaveValue('내 설명')
})

it('keeps the general message until the latest settings can be read', async () => {
  const page = await openSettings()
  await page.write(page.description, '내 설명')
  page.somebodyElseSaves({ system_prompt: '다른 사람의 지침' })
  page.server.detailUnreadable = true
  await page.save()
  expect(await screen.findByText(FAILED)).toBeInTheDocument()
  expect(page.description).toHaveValue('내 설명')

  page.server.detailUnreadable = false
  await page.save()

  expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
  expect(page.instructions).toHaveValue('다른 사람의 지침')
})

it.each([403, 422])(
  'has nothing left to save when an edit refused with %i is undone',
  async (status) => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.server.saveError = status
    await page.save()
    expect(await screen.findByText(FAILED)).toBeInTheDocument()

    await page.write(page.description, 'A test agent')

    await waitFor(() => expect(saveButton()).toBeDisabled())
  },
)

it('has nothing left to save when an edit is undone after declining to share an account', async () => {
  const page = await openSettings()
  await page.write(page.description, '내 설명')
  page.server.saveError = 409
  page.server.saveErrorCode = 'confirm_required'
  await page.save()
  await waitFor(() => expect(saveButton()).toBeEnabled())

  await page.write(page.description, 'A test agent')

  await waitFor(() => expect(saveButton()).toBeDisabled())
})

describe('when a save is refused and the latest settings cannot be read', () => {
  async function refuseAndUndo(theirs: Partial<Agent>) {
    const page = await openSettings()
    await page.write(page.description, '같은 설명')
    page.somebodyElseSaves(theirs)
    page.server.detailUnreadable = true
    await page.save()
    expect(await screen.findByText(FAILED)).toBeInTheDocument()
    page.server.detailUnreadable = false
    await page.write(page.description, 'A test agent')
    return page
  }

  it('has nothing left to save once the edit is undone', async () => {
    await refuseAndUndo({ is_favorite: true })
    await waitFor(() => expect(saveButton()).toBeDisabled())
  })

  it('asks before replacing the same value that somebody else saved', async () => {
    const page = await refuseAndUndo({ description: '같은 설명' })
    await page.user.type(page.description, ' 더')
    await page.comeBackToTheTab()
    await waitFor(() => expect(page.loaded()?.description).toBe('같은 설명'))

    await page.save()

    expect(await screen.findByRole('alertdialog')).toHaveTextContent('겹친 항목: 설명')
    expect(page.stored().description).toBe('같은 설명')
  })
})

describe('marking a tool required before it is saved', () => {
  async function requireTheTool() {
    const page = await openSettings()
    const box = (await screen.findByText('도구·스킬')).closest('div.rounded-lg') as HTMLElement
    await page.user.click(within(box).getByRole('button', { name: '추가' }))
    const dialog = within(await screen.findByRole('dialog'))
    await page.user.click(await dialog.findByRole('checkbox', { name: 'Web Search 필수' }))
    const close = async () => {
      await page.user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    }
    return { page, dialog, close }
  }

  it('saves the mark', async () => {
    const { page, close } = await requireTheTool()
    await close()
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().required_link_ids).toEqual(['tool-1'])
    await waitFor(() => expect(saveButton()).toBeDisabled())
  })

  it('has nothing left to save once the tool is removed and saved', async () => {
    const { page, dialog, close } = await requireTheTool()
    await page.user.click(
      dialog.getByRole('button', {
        name: /Web Search.*(제거|해제|삭제)|(제거|해제|삭제).*Web Search/,
      }),
    )
    await close()
    await page.save()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().tools).toEqual([])
    await waitFor(() => expect(saveButton()).toBeDisabled())
    expect(await askedBeforeLeaving(page.user)).toBe(false)
  })

  it('leaves a mark that somebody else set on another tool alone', async () => {
    const page = await openSettings({ required_link_ids: ['tool-1'] }, ['tool-1', 'tool-2'])
    await page.user.click(await screen.findByRole('button', { name: /^제거 Web Search/ }))
    await page.somebodyElsesChangeLoads({ required_link_ids: ['tool-1', 'tool-2'] })
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.server.toolIds).toEqual(['tool-2'])
    expect(page.stored().required_link_ids).toEqual(['tool-2'])
  })
})

describe('when newer settings load while a refused save is sent again', () => {
  it('does not take the setting I just saved for somebody else changing it', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseSaves({ description: '다른 사람의 설명', name: '다른 이름' })
    let read = () => {}
    page.server.detailAnswer = new Promise((resolve) => (read = resolve))
    const held = page.server.detailReads
    let first = true
    server.use(
      http.get(`http://localhost:8001/api/agents/${AVATAR_AGENT_ID}`, async () => {
        page.server.detailReads += 1
        if (first) {
          first = false
          await page.server.detailAnswer
        }
        return HttpResponse.json(page.stored())
      }),
    )
    await page.save()
    await waitFor(() => expect(page.server.detailReads).toBe(held + 1))
    await page.comeBackToTheTab()
    await waitFor(() => expect(screen.getByDisplayValue('다른 이름')).toBeInTheDocument())
    page.somebodyElseSaves({ description: 'A test agent', name: 'Test Agent' })
    await page.write(page.description, '내 설명 둘')
    read()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('내 설명')
    expect(await screen.findByDisplayValue('Test Agent')).toBeInTheDocument()

    await page.save()

    await waitFor(() => expect(page.stored().description).toBe('내 설명 둘'))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('keeps a setting put back to what a lost save had sent', async () => {
    const page = await openSettings()
    await page.write(page.description, '첫째 설명')
    page.server.loseSaveResponse = true
    await page.save()
    expect(await screen.findByText(FAILED)).toBeInTheDocument()
    page.server.loseSaveResponse = false
    await page.write(page.description, '둘째 설명')
    let read = () => {}
    page.server.detailAnswer = new Promise((resolve) => (read = resolve))
    const reads = page.server.detailReads
    await page.save()
    await waitFor(() => expect(page.server.detailReads).toBe(reads + 1))
    page.server.detailAnswer = Promise.resolve()
    await page.comeBackToTheTab()
    await waitFor(() => expect(page.loaded()?.description).toBe('첫째 설명'))
    await page.write(page.description, '첫째 설명')
    read()
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('둘째 설명')
    await waitFor(() => expect(saveButton()).toBeEnabled())
    expect(page.description).toHaveValue('첫째 설명')

    await page.save()

    await waitFor(() => expect(page.stored().description).toBe('첫째 설명'))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })
})

describe('when the settings cannot be read again', () => {
  it.each(['network', 408, 429, 500, 503])(
    'keeps the page and the edit after %s',
    async (failure) => {
      const page = await openSettings()
      await page.write(page.description, '내 설명')
      if (typeof failure === 'number') page.server.detailError = { status: failure, code: 'failed' }
      else page.server.detailUnreadable = true

      await page.comeBackToAFailedRead()

      expect(page.description).toBeInTheDocument()
      expect(page.description).toHaveValue('내 설명')
      await page.save()
      await waitFor(() => expect(page.stored().description).toBe('내 설명'))
    },
  )

  it.each([
    [403, 'permission_required', '권한이 필요해요'],
    [404, 'AGENT_NOT_FOUND', '찾을 수 없어요'],
  ])('replaces the page after %i', async (status, code, notice) => {
    const page = await openSettings()
    page.server.detailError = { status, code }

    await page.comeBackToAFailedRead()

    expect(await screen.findByText(notice)).toBeInTheDocument()
    expect(page.description).not.toBeInTheDocument()
  })

  it('explains a first read that fails', async () => {
    startAvatarServer().state.detailError = { status: 500, code: 'failed' }
    renderSettings()
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: '설명' })).not.toBeInTheDocument()
  })
})
