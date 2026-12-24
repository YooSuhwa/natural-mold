import { focusManager, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Toaster } from 'sonner'
import AgentSettingsPage from '@/app/agents/[agentId]/settings/page'
import type { Agent } from '@/lib/types'
import { AVATAR_AGENT_ID, startAvatarServer } from '../mocks/agent-avatar-server'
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
const NEXT_STEP = '최신 설정을 불러왔고, 고치던 내용은 그대로 있어요. 확인한 뒤 다시 저장해 주세요.'

async function openSettings(settings: Partial<Agent> = {}) {
  const fake = startAvatarServer()
  fake.state.settings = settings
  const user = userEvent.setup()
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <AgentSettingsPage
        params={{ agentId: AVATAR_AGENT_ID } as unknown as Promise<{ agentId: string }>}
      />
      <Toaster />
    </QueryClientProvider>,
  )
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
      await user.click(within(screen.getByRole('banner')).getByRole('button', { name: '저장' }))
    },
    async comeBackToTheTab() {
      const reads = fake.state.detailReads
      focusManager.setFocused(false)
      focusManager.setFocused(true)
      await waitFor(() => expect(fake.state.detailReads).toBeGreaterThan(reads))
    },
  }
}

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

  it('stops asking once the edit starts over from what the other person saved', async () => {
    const page = await openSettings()
    await page.write(page.description, '내 설명')
    page.somebodyElseSaves({ description: '다른 사람의 설명' })
    await page.save()
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()

    await page.write(page.description, '다른 사람의 설명')
    await page.user.type(page.description, '에 덧붙임')
    await page.save()

    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.stored().description).toBe('다른 사람의 설명에 덧붙임')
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
})

describe('when somebody else attached a tool that this person cannot see', () => {
  async function openSharedSettings() {
    const page = await openSettings({ my_permissions: ['can_run', 'can_edit'] })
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
    expect(await screen.findByText(CHANGED_FIRST)).toBeInTheDocument()
    expect(page.server.toolIds).toEqual(page.attached)

    await page.save()

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('겹친 항목: 도구·스킬 내 입력으로')
    expect(dialog).toHaveTextContent('다른 사람이 연결한 항목은 보이지 않을 수 있어요.')
    expect(page.server.toolIds).toEqual(page.attached)
    await page.user.click(within(dialog).getByRole('button', { name: '내 입력으로 저장' }))
    expect(await screen.findByText(SAVED)).toBeInTheDocument()
    expect(page.server.toolIds).toEqual([])
  })
})

describe('saving agent settings again after the answer to a save was lost', () => {
  type Settings = Awaited<ReturnType<typeof openSettings>>
  async function loseTheAnswer(
    settings?: Partial<Agent>,
    edit?: (page: Settings) => Promise<void>,
  ) {
    const page = await openSettings(settings)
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
