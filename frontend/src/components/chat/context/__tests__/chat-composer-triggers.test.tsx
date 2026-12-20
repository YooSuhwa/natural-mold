import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  AssistantRuntimeProvider,
  unstable_useComposerInput,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from '@assistant-ui/react'
import { describe, expect, it, vi } from 'vitest'

import { render as renderMain } from '../../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { ChatComposerTriggers } from '../chat-composer-triggers'
import type { ChatCommandDefinition } from '@/lib/chat/commands/chat-command-types'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { useChatComposerTriggerInput } from '@/lib/chat/context/use-chat-composer-trigger-input'

const categoryLabels = {
  artifact: 'Artifact',
  conversation: 'Conversation',
  file: 'File',
  skill: 'Skill',
} as const

const EMPTY_MESSAGES: ThreadMessageLike[] = []

function TriggerAwareInput() {
  const composer = unstable_useComposerInput()
  const trigger = useChatComposerTriggerInput()
  return (
    <textarea
      aria-label="Message"
      value={composer.value}
      {...trigger.ariaProps}
      onChange={(event) => {
        composer.setText(event.currentTarget.value)
        if (!('isComposing' in event.nativeEvent && event.nativeEvent.isComposing)) {
          trigger.setCursorPosition(event.currentTarget.selectionStart)
        }
      }}
      onCompositionEnd={(event) => {
        composer.setText(event.currentTarget.value)
        trigger.setCursorPosition(event.currentTarget.selectionStart)
      }}
      onKeyDown={(event) => {
        trigger.handleKeyDown(event)
      }}
    />
  )
}

function Harness({
  commands,
  onResourceSelect = () => {},
  selectedCount = 0,
  scope,
}: {
  readonly scope?: string
  readonly commands: readonly ChatCommandDefinition[]
  readonly selectedCount?: number
  readonly onResourceSelect?: (reference: ResourceContextReference) => void
}) {
  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    messages: EMPTY_MESSAGES,
    isRunning: false,
    onNew: async () => {},
    convertMessage: (message) => message,
  })
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ChatComposerTriggers
        inline={scope ? { scope, input: { current: null } } : undefined}
        commands={commands}
        commandAriaLabel="Commands"
        resourceCandidates={[
          {
            kind: 'file',
            id: '8f65c7bb-7092-43f4-a215-8e603101d114',
            label: '회의록',
          },
        ]}
        selectedResourceCount={selectedCount}
        resourceCategoryLabels={categoryLabels}
        resourceAriaLabel="Resources"
        resourceLimitReason="Limit reached"
        onResourceSelect={onResourceSelect}
      >
        <TriggerAwareInput />
      </ChatComposerTriggers>
    </AssistantRuntimeProvider>
  )
}

const enabledCommand = (execute: () => void): ChatCommandDefinition => ({
  id: 'search',
  label: '/search',
  description: 'Search transcript',
  acceptsArgument: true,
  availability: { kind: 'enabled' },
  execute,
})

describe('ChatComposerTriggers official trigger integration', () => {
  it('filters commands and uses Arrow/Enter to execute the highlighted real action', async () => {
    const execute = vi.fn()
    render(<Harness commands={[enabledCommand(execute)]} />)
    const input = screen.getByRole('textbox', { name: 'Message' })

    fireEvent.change(input, { target: { value: '/sea', selectionStart: 4, selectionEnd: 4 } })
    await waitFor(() => expect(screen.getByRole('listbox', { name: 'Commands' })).toBeVisible())
    expect(screen.getByRole('option', { name: /search/i })).toBeVisible()

    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })

    expect(execute).toHaveBeenCalledOnce()
  })

  it('closes with Escape and does not execute Enter while Korean IME is composing', async () => {
    const execute = vi.fn()
    render(<Harness commands={[enabledCommand(execute)]} />)
    const input = screen.getByRole('textbox', { name: 'Message' })

    fireEvent.compositionStart(input)
    fireEvent.change(input, { target: { value: '/search 한', selectionStart: 9, selectionEnd: 9 } })
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true })
    expect(execute).not.toHaveBeenCalled()
    fireEvent.compositionEnd(input)

    fireEvent.change(input, { target: { value: '/sea', selectionStart: 4, selectionEnd: 4 } })
    await waitFor(() => expect(screen.getByRole('listbox', { name: 'Commands' })).toBeVisible())
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.queryByRole('listbox', { name: 'Commands' })).not.toBeInTheDocument()
  })

  it('does not swallow Enter when a slash query has no matching command', async () => {
    const execute = vi.fn()
    render(<Harness commands={[enabledCommand(execute)]} />)
    const input = screen.getByRole('textbox', { name: 'Message' })

    fireEvent.change(input, {
      target: { value: 'read /skill-drafts/example', selectionStart: 26, selectionEnd: 26 },
    })

    await waitFor(() => expect(screen.getByRole('listbox', { name: 'Commands' })).toBeVisible())
    expect(screen.queryByRole('option')).not.toBeInTheDocument()
    expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(true)
    expect(execute).not.toHaveBeenCalled()
  })

  it('shows the limit only while a resource menu is open, including a filtered menu', async () => {
    const onSelect = vi.fn()
    render(<Harness commands={[]} selectedCount={8} onResourceSelect={onSelect} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    expect(screen.queryByText('Limit reached')).not.toBeInTheDocument()
    for (const value of ['@', '@회']) {
      fireEvent.change(input, { target: { value, selectionStart: value.length } })
      const menu = await screen.findByRole('listbox', { name: 'Resources' })
      expect(menu).toContainElement(screen.getByText('Limit reached'))
      expect(screen.getAllByRole('option').every((node) => node.matches(':disabled'))).toBe(true)
      fireEvent.keyDown(input, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByText('Limit reached')).not.toBeInTheDocument())
    }
    expect(onSelect).not.toHaveBeenCalled()
  })

  it('keeps typing focus when choosing a category and a resource with the mouse', async () => {
    const onSelect = vi.fn()
    render(<Harness commands={[]} onResourceSelect={onSelect} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    input.focus()
    fireEvent.change(input, { target: { value: '@', selectionStart: 1 } })
    for (const name of ['File', '회의록']) {
      const row = await screen.findByRole('option', { name })
      if (fireEvent.mouseDown(row)) row.focus()
      fireEvent.mouseUp(row)
      fireEvent.click(row)
      expect(input).toHaveFocus()
    }
    expect(onSelect).toHaveBeenCalledTimes(1)
    expect(input).toHaveValue(' ')
  })

  it('selects a typed resource without leaving a prompt-only mention token', async () => {
    const onResourceSelect = vi.fn()
    render(<Harness commands={[]} onResourceSelect={onResourceSelect} />)
    const input = screen.getByRole('textbox', { name: 'Message' })

    fireEvent.change(input, { target: { value: '@회', selectionStart: 2, selectionEnd: 2 } })
    await waitFor(() => expect(screen.getByRole('listbox', { name: 'Resources' })).toBeVisible())
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })

    expect(onResourceSelect).toHaveBeenCalledWith({
      kind: 'file',
      id: '8f65c7bb-7092-43f4-a215-8e603101d114',
      label: '회의록',
    })
    expect(input).toHaveValue(' ')
  })
})

it('selects a linked skill as resource data from an existing main without agent configuration', async () => {
  const scope = crypto.randomUUID()
  const skill = {
    id: crypto.randomUUID(),
    kind: 'skill',
    label: 'docx-document',
    revision: '7',
    allowed_intents: ['view'],
  }
  const search = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValue({ items: [skill], next_cursor: null })
  try {
    const onResourceSelect = vi.fn()
    renderMain(<Harness scope={scope} commands={[]} onResourceSelect={onResourceSelect} />)
    const input = screen.getByRole('textbox', { name: 'Message' })
    fireEvent.change(input, { target: { value: '@docx', selectionStart: 5, selectionEnd: 5 } })
    expect(await screen.findByRole('option', { name: /docx-document/ })).toBeVisible()
    expect(JSON.parse(String(search.mock.calls[0][1]?.body))).toMatchObject({
      conversation_id: scope,
      trigger: '@',
      kinds: ['agent', 'skill'],
      intent_hint: 'view',
    })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onResourceSelect).toHaveBeenCalledExactlyOnceWith({
      kind: 'skill',
      id: skill.id,
      label: skill.label,
    })
    expect(input).toHaveValue(' ')
  } finally {
    search.mockRestore()
  }
})
