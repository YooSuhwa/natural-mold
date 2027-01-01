import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'
import { mockAgent } from '../mocks/fixtures'
import { server } from '../setup'
import { render, screen, userEvent } from '../test-utils'
import { DraftPreview } from '@/app/agents/[agentId]/settings/_components/form-mode/draft-preview'
import { SettingsFormMode } from '@/app/agents/[agentId]/settings/_components/settings-form-mode'
import { buildAgentSettingsDraftFromAgent } from '@/app/agents/[agentId]/settings/_lib/agent-settings-draft'
import type { AgentSettingsDraftActions } from '@/app/agents/[agentId]/settings/_hooks/use-agent-settings-draft'
import { PROMPT_SECTIONS, type PromptEstimate } from '@/lib/api/agents'
import en from '../../messages/en.json'
import ko from '../../messages/ko.json'

vi.mock('@/lib/hooks/use-skills', () => ({ useSkills: () => ({ data: [] }) }))
vi.mock('@/lib/hooks/use-middlewares', () => ({ useMiddlewares: () => ({ data: [] }) }))

const shown: PromptEstimate = {
  version: null,
  estimated_tokens: 120,
  blocks: PROMPT_SECTIONS.map((origin) => ({ origin, text: `text of ${origin}` })),
  tools: [
    { key: 'builtin:write_file', name: 'write_file', origin: 'platform', exposure: 'direct' },
    { key: 'search_pages', name: 'search_pages', origin: 'mcp', exposure: 'direct' },
  ],
  warnings: [],
  excluded: [],
}

function answer(estimate: PromptEstimate) {
  const sent: unknown[] = []
  server.use(
    http.post('*/api/agents/prompt-preview', async ({ request }) => {
      sent.push(await request.json())
      return HttpResponse.json(estimate)
    }),
  )
  return sent
}

it('asks for the preview with every change that is not saved yet', async () => {
  const sent = answer(shown)
  const middleware = { type: 'anthropic_memory', params: { kept: true } }
  const draft = {
    ...buildAgentSettingsDraftFromAgent({ ...mockAgent, middleware_configs: [middleware] }),
    name: '새 이름',
    fallbackIds: ['model-2'],
    temperature: 0.1,
    selectedMcpToolIds: new Set(['page-1', 'page-2']),
    pinnedToolIds: new Set(['tool-1']),
    pinnedMcpToolIds: new Set(['page-2']),
  }
  render(
    <SettingsFormMode agentId="agent-1" draft={draft} actions={{} as AgentSettingsDraftActions} />,
  )
  await userEvent.click(screen.getByRole('button', { name: ko.agent.settings.draftPreview.title }))
  await screen.findByText('text of author')

  expect(sent).toMatchObject([
    {
      agent_id: 'agent-1',
      draft: {
        system_prompt: mockAgent.system_prompt,
        model_id: 'model-1',
        model_fallback_ids: ['model-2'],
        model_params: { temperature: 0.1 },
        tool_ids: ['tool-1'],
        mcp_tool_ids: ['page-1', 'page-2'],
        pinned_tool_ids: ['tool-1'],
        pinned_mcp_tool_ids: ['page-2'],
        middleware_configs: [middleware],
        runtime_policy: null,
      },
    },
  ])
  expect(JSON.stringify(sent)).not.toContain('새 이름')
})

describe.each([
  ['ko', ko],
  ['en', en],
])('the preview of a draft in %s', (locale, messages) => {
  const labels = messages.agent.settings.draftPreview
  const open = async (agentId = 'agent-1') => {
    render(
      <NextIntlClientProvider locale={locale} messages={messages}>
        <DraftPreview agentId={agentId} draft={{ system_prompt: 'draft' }} />
      </NextIntlClientProvider>,
    )
    await userEvent.click(screen.getByRole('button', { name: labels.title }))
  }

  it('titles every part of the instructions in the order they are sent', async () => {
    answer(shown)
    await open()
    await screen.findByText('text of author')

    const titles = PROMPT_SECTIONS.map((origin) => labels.sections[origin])
    expect(new Set(titles).size).toBe(PROMPT_SECTIONS.length)
    for (const origin of PROMPT_SECTIONS) {
      const text = screen.getByText(`text of ${origin}`)
      expect(text.previousElementSibling).toHaveTextContent(labels.sections[origin])
    }
    expect(document.body.textContent).not.toContain('agent.settings')
  })

  it('names the tools that Moldy adds and says when some have to be searched for', async () => {
    answer({ ...shown, warnings: ['tools_searched'] })
    await open()

    expect(await screen.findByText('write_file')).toBeVisible()
    expect(screen.getByText(labels.platform)).toBeVisible()
    expect(screen.getByText('search_pages')).toBeVisible()
    expect(screen.getByText(labels.searched)).toBeVisible()
    expect(screen.queryByText(labels.limited)).not.toBeInTheDocument()
  })

  it.each([{ excluded: [{ reason: 'hidden' }] }, { warnings: ['tools_selected'] }])(
    'says that the list is not complete for %j',
    async (part) => {
      answer({ ...shown, ...part })
      await open()

      expect(await screen.findByText(labels.limited)).toBeVisible()
    },
  )

  it('opens for an agent that is not saved yet', async () => {
    const sent = answer({ ...shown, blocks: [{ origin: 'author', text: '' }], tools: [] })
    await open('')

    expect(await screen.findByText(labels.empty)).toBeVisible()
    expect(screen.queryByText(labels.names)).not.toBeInTheDocument()
    expect(sent).toMatchObject([{ agent_id: null, draft: { system_prompt: 'draft' } }])
  })
})
