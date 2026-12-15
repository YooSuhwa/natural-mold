import { fireEvent } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from '@/lib/api/client'
import enMessages from '../../../../../../../messages/en.json'
import { render, screen, userEvent, waitFor } from '../../../../../../../tests/test-utils'
import { SectionInstructions } from './section-instructions'

vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch: vi.fn(),
}))

const fetchMock = vi.mocked(apiFetch)
const agentId = 'a9bc83a5-2684-4bf9-b900-4724c8b10001'
const previewPath = `/api/agents/${agentId}/tool-manifest-preview`
const notice = '이제 도구 목록은 실행할 때 자동으로 붙어요. 지침에 적어 둔 도구 목록은 지워도 돼요.'
const withTools =
  '# 봇\n\n## Role\n요약한다.\n\n## Tool Guidelines\n### web_search\n- Purpose: 검색'
const procedureOnly = '# 봇\n\n## Role\n요약한다.\n\n## Workflow\n1. 근거를 찾는다.'
const block = [
  '## 사용할 수 있는 도구',
  '아래 목록은 이번 실행 구성에서 몰디가 자동으로 만든 정보입니다. 업무 순서와 판단은 위의 지침을 따르세요.',
  '- confluence_search: Confluence (연결 필요)',
  '- web_search: 웹에서 키워드를 검색하여 최신 뉴스와 정보를 찾습니다.',
].join('\n')

function mount(
  systemPrompt: string,
  toolManifest?: { agentId: string; savedSystemPrompt: string },
  disabled = false,
) {
  render(
    <fieldset disabled={disabled}>
      <SectionInstructions
        systemPrompt={systemPrompt}
        onSystemPromptChange={() => {}}
        toolManifest={toolManifest}
      />
    </fieldset>,
  )
  return userEvent.setup()
}

function previewCalls() {
  return fetchMock.mock.calls.filter(([url]) => url === previewPath)
}

describe('SectionInstructions tool information (4-3, 4-4)', () => {
  beforeEach(() => {
    fetchMock.mockReset()
  })

  it('shows neither the notice nor the preview while runs attach no block', () => {
    mount(withTools)

    expect(screen.queryByText(notice)).not.toBeInTheDocument()
    expect(screen.queryByTestId('tool-manifest-preview')).not.toBeInTheDocument()
    expect(screen.getByRole('textbox')).toHaveValue(withTools)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('tells the owner of saved instructions with a tool section that the list is now added', () => {
    mount(withTools, { agentId, savedSystemPrompt: withTools })

    expect(screen.getByTestId('tool-manifest-notice')).toHaveTextContent(notice)
    expect(screen.getByRole('textbox')).toHaveValue(withTools)
  })

  it('follows the saved instructions, not the unsaved draft', () => {
    mount(procedureOnly, { agentId, savedSystemPrompt: withTools })
    expect(screen.getByText(notice)).toBeInTheDocument()
  })

  it('keeps quiet when the saved instructions have no tool section', () => {
    mount(withTools, { agentId, savedSystemPrompt: procedureOnly })

    expect(screen.queryByText(notice)).not.toBeInTheDocument()
    expect(screen.getByTestId('tool-manifest-preview')).toBeInTheDocument()
  })

  it('loads the read-only preview only when it is opened and shows the block as text', async () => {
    fetchMock.mockResolvedValue({ prompt: block })
    const user = mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })

    const box = screen.getByTestId('tool-manifest-preview')
    expect(box).not.toHaveAttribute('open')
    expect(previewCalls()).toHaveLength(0)

    await user.click(screen.getByText('실행할 때 붙는 도구 정보'))

    const shown = await screen.findByTestId('tool-manifest-preview-prompt')
    expect(shown.textContent).toBe(block)
    expect(shown.tagName).toBe('PRE')
    expect(box).toHaveAttribute('open')
    expect(previewCalls()).toHaveLength(1)
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
  })

  it('opens for a viewer who cannot edit the settings', async () => {
    fetchMock.mockResolvedValue({ prompt: block })
    mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly }, true)

    expect(screen.getByRole('textbox')).toBeDisabled()
    fireEvent.click(screen.getByText('실행할 때 붙는 도구 정보'))

    expect((await screen.findByTestId('tool-manifest-preview-prompt')).textContent).toBe(block)
  })

  it('says when the run would attach nothing, and when the preview cannot be loaded', async () => {
    fetchMock.mockResolvedValueOnce({ prompt: '' })
    const user = mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })

    await user.click(screen.getByText('실행할 때 붙는 도구 정보'))
    expect(await screen.findByText('지금 구성에서는 붙는 도구 정보가 없어요.')).toBeInTheDocument()
    expect(screen.queryByTestId('tool-manifest-preview-prompt')).not.toBeInTheDocument()
  })

  it('shows a short failure line when the preview request fails', async () => {
    fetchMock.mockRejectedValue(new Error('permission_required'))
    const user = mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })

    await user.click(screen.getByText('실행할 때 붙는 도구 정보'))

    await waitFor(() =>
      expect(screen.getByText('도구 정보를 불러오지 못했어요.')).toBeInTheDocument(),
    )
  })

  it('opens from a full-size header on the muted panel the other settings boxes use', () => {
    mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })

    const box = screen.getByTestId('tool-manifest-preview')
    const toggle = screen.getByText('실행할 때 붙는 도구 정보')
    expect(toggle.tagName).toBe('SUMMARY')
    expect(toggle).toHaveClass('px-3', 'py-2', 'pointer-coarse:py-3.5')
    expect(toggle).not.toHaveClass('flex')
    expect(box).toHaveClass('moldy-muted-panel')
    for (const own of ['border', 'bg-muted/30', 'rounded-md', 'px-2.5', 'py-2']) {
      expect(box).not.toHaveClass(own)
    }
  })

  it('offers a retry after a failed preview and shows the block it then loads', async () => {
    fetchMock.mockRejectedValueOnce(new Error('temporarily_unavailable'))
    fetchMock.mockResolvedValueOnce({ prompt: block })
    const user = mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })

    await user.click(screen.getByText('실행할 때 붙는 도구 정보'))
    expect(await screen.findByRole('alert')).toHaveTextContent('도구 정보를 불러오지 못했어요.')
    await user.click(screen.getByRole('button', { name: '다시 시도' }))

    expect((await screen.findByTestId('tool-manifest-preview-prompt')).textContent).toBe(block)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(previewCalls()).toHaveLength(2)
  })

  it('sends no second request while a retry is still loading', async () => {
    let answer: (value: { prompt: string }) => void = () => {}
    fetchMock.mockResolvedValueOnce({ prompt: block })
    fetchMock.mockRejectedValueOnce(new Error('temporarily_unavailable'))
    fetchMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve
        }),
    )
    const user = mount(procedureOnly, { agentId, savedSystemPrompt: procedureOnly })
    const toggle = screen.getByText('실행할 때 붙는 도구 정보')

    await user.click(toggle)
    await screen.findByTestId('tool-manifest-preview-prompt')
    await user.click(toggle)
    await user.click(toggle)
    const retry = await screen.findByRole('button', { name: '다시 시도' })
    expect(previewCalls()).toHaveLength(2)

    await user.click(retry)
    await waitFor(() => expect(retry).toBeDisabled())
    await user.click(retry)
    expect(previewCalls()).toHaveLength(3)

    answer({ prompt: block })
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(screen.getByTestId('tool-manifest-preview-prompt').textContent).toBe(block)
    expect(previewCalls()).toHaveLength(3)
  })

  it('keeps Korean words whole in the notice and in every preview line', async () => {
    let fail: (reason: Error) => void = () => {}
    fetchMock.mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          fail = reject
        }),
    )
    fetchMock.mockResolvedValueOnce({ prompt: '' })
    const user = mount(withTools, { agentId, savedSystemPrompt: withTools })

    expect(screen.getByTestId('tool-manifest-notice')).toHaveClass('break-keep', 'text-pretty')
    await user.click(screen.getByText('실행할 때 붙는 도구 정보'))
    expect(screen.getByText(/지침 뒤에 자동으로 붙는 내용이에요/)).toHaveClass(
      'break-keep',
      'text-pretty',
    )
    expect(screen.getByText('도구 정보를 불러오는 중이에요.')).toHaveClass(
      'break-keep',
      'text-pretty',
    )
    fail(new Error('temporarily_unavailable'))
    expect(await screen.findByText('도구 정보를 불러오지 못했어요.')).toHaveClass(
      'break-keep',
      'text-pretty',
    )
    await user.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(await screen.findByText('지금 구성에서는 붙는 도구 정보가 없어요.')).toHaveClass(
      'break-keep',
      'text-pretty',
    )
  })

  it('says the box shows what a new conversation started now would get', () => {
    const { unmount } = render(
      <SectionInstructions
        systemPrompt={procedureOnly}
        onSystemPromptChange={() => {}}
        toolManifest={{ agentId, savedSystemPrompt: procedureOnly }}
      />,
    )
    expect(
      screen.getByText(
        '지침 뒤에 자동으로 붙는 내용이에요. 지금 내 계정으로 새 대화를 시작하면 붙을 내용을 보여 줘요.',
      ),
    ).toBeInTheDocument()
    unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <SectionInstructions
          systemPrompt={procedureOnly}
          onSystemPromptChange={() => {}}
          toolManifest={{ agentId, savedSystemPrompt: procedureOnly }}
        />
      </NextIntlClientProvider>,
    )
    expect(
      screen.getByText(
        'Added automatically after the instructions. Shows what would be added if you started a new conversation now.',
      ),
    ).toBeInTheDocument()
  })
})
