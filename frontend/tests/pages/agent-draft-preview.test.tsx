import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'
import { server } from '../setup'
import { render, screen, userEvent } from '../test-utils'
import { DraftPreview } from '@/app/agents/[agentId]/settings/_components/form-mode/draft-preview'
import { PROMPT_SECTIONS, type PromptEstimate } from '@/lib/api/agents'
import en from '../../messages/en.json'
import ko from '../../messages/ko.json'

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

  it('opens for an agent that is not saved yet', async () => {
    const sent = answer({ ...shown, blocks: [{ origin: 'author', text: '' }], tools: [] })
    await open('')

    expect(await screen.findByText(labels.empty)).toBeVisible()
    expect(screen.queryByText(labels.names)).not.toBeInTheDocument()
    expect(sent).toMatchObject([{ agent_id: null, draft: { system_prompt: 'draft' } }])
  })
})
