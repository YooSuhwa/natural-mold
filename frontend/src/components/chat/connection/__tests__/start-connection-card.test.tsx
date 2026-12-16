import { act, renderHook } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { connectionRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  announceConnectionCommandAccepted,
  announceConnectionRequired,
  claimConnectionRetry,
  type ConnectionCommand,
} from '@/lib/chat/connection-required-signal'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'

import messages from '../../../../../messages/ko.json'
import { useStartConnectionCard } from '../start-connection-card'

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const conversationId = 'conversation-1'

type FakeMessage = { readonly id: string; readonly metadata: { readonly custom: object } }

function fakeRuntime({
  text = '',
  attachments = 0,
  running = false,
  repository = [],
}: {
  text?: string
  attachments?: number
  running?: boolean
  repository?: readonly { readonly message: FakeMessage; readonly parentId: string | null }[]
} = {}) {
  const listeners = new Set<() => void>()
  const state = {
    running,
    composer: {
      text,
      attachments: Array.from({ length: attachments }, (_, i) => ({ id: `a${i}` })),
      quote: undefined as { readonly text: string; readonly messageId: string } | undefined,
      runConfig: { custom: {} as Record<string, unknown> },
    },
    messages: [
      { id: 'local-user', metadata: { custom: {} } },
      { id: 'local-answer', metadata: { custom: { agui: { messageId: 'wire-answer' } } } },
      ...repository.map(({ message }) => message),
    ],
  }
  const composer = {
    getState: () => state.composer,
    setText: vi.fn((next: string) => {
      state.composer = { ...state.composer, text: next }
    }),
    send: vi.fn(),
  }
  const thread = {
    composer,
    getState: () => ({ isRunning: state.running, messages: state.messages }),
    subscribe: (listener: () => void) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    export: () => ({
      headId: state.messages.at(-1)?.id ?? null,
      messages: [
        { message: state.messages[0], parentId: null },
        { message: state.messages[1], parentId: 'local-user' },
        ...repository,
      ],
    }),
    append: vi.fn(),
    startRun: vi.fn(),
  }
  return {
    runtime: { thread } as never,
    thread,
    composer,
    settle() {
      state.running = false
      for (const listener of listeners) listener()
    },
    type(next: string) {
      state.composer = { ...state.composer, text: next }
    },
    attach(id: string) {
      state.composer = { ...state.composer, attachments: [...state.composer.attachments, { id }] }
    },
    detach(id: string) {
      state.composer = {
        ...state.composer,
        attachments: state.composer.attachments.filter((item) => item.id !== id),
      }
    },
    quote(next: { readonly text: string; readonly messageId: string } | undefined) {
      state.composer = { ...state.composer, quote: next }
    },
    refer(references: readonly object[]) {
      state.composer = {
        ...state.composer,
        runConfig: { custom: references.length ? { resource_context: references } : {} },
      }
    },
  }
}

function wrapper({ children }: { children: ReactNode }) {
  return (
    <NextIntlClientProvider locale="ko" messages={messages}>
      {children}
    </NextIntlClientProvider>
  )
}

function mount(fake: ReturnType<typeof fakeRuntime>, retryInput = vi.fn(async () => {})) {
  const hook = renderHook(
    () => useStartConnectionCard({ conversationId, runtime: fake.runtime, retryInput }),
    { wrapper },
  )
  return { hook, retryInput }
}

function shownCard(hook: ReturnType<typeof mount>['hook']) {
  const card = hook.result.current.card
  if (!card) throw new Error('No connection card is shown')
  return card
}

function announce(command: ConnectionCommand, requirements = [connectionRequirement()]) {
  act(() =>
    announceConnectionRequired({
      conversationId,
      requirements,
      command,
      status: 409,
      code: 'credential_binding_required',
    }),
  )
}

const owner = connectionRequirement(
  { reason: 'owner_repair', fixable_by: 'owner' },
  { kind: 'notify_owner' },
  { id: null, name: 'Slack' },
)

const send = (
  text: string,
  attachmentIds: string[] = [],
  activate = true,
  resourceContext: ResourceContextReference[] = [],
): ConnectionCommand => ({
  kind: 'send',
  activate,
  text,
  attachmentIds,
  resourceContext,
})

const quoted = (comment?: string): ResourceContextReference => ({
  kind: 'conversation',
  id: '00000000-0000-4000-8000-000000000001',
  message_id: 'message-1',
  quote: '지난주 회의 결과',
  ...(comment ? { comment } : {}),
})

describe('useStartConnectionCard', () => {
  it('restores the sent text into an empty composer, and re-sends it once', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce(send('회의록 요약해 줘'))
    expect(fake.composer.setText).toHaveBeenCalledWith('회의록 요약해 줘')
    const card = hook.result.current.card
    expect(card?.restored).toEqual({ kind: 'restored', hadAttachments: false })

    act(() => {
      if (!card) throw new Error('no card')
      hook.result.current.resend(card, 'auto')
      hook.result.current.resend(card, 'retry')
      hook.result.current.resend(card, 'recheck')
    })
    expect(fake.composer.send).toHaveBeenCalledOnce()
    expect(hook.result.current.card).toBeNull()
  })

  it('never overwrites a draft, and never auto-sends it (1-A30)', () => {
    const fake = fakeRuntime({ text: '새로 쓰던 글' })
    const { hook } = mount(fake)
    announce(send('회의록 요약해 줘', ['file-1']))
    expect(fake.composer.setText).not.toHaveBeenCalled()
    const card = hook.result.current.card
    expect(card?.restored).toEqual({
      kind: 'textNotRestored',
      text: '회의록 요약해 줘',
      hadAttachments: true,
    })
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.composer.send).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('asks the user to send again when the blocked send had attachments', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce(send('이 파일 요약해 줘', ['file-1']))
    const card = hook.result.current.card
    expect(card?.restored).toEqual({ kind: 'restored', hadAttachments: true })
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.composer.send).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('does not send when the restored text was edited (1-A3)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce(send('회의록 요약해 줘'))
    fake.type('회의록 요약해 줘, 표로')
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.composer.send).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedEdited')
  })

  it('does not send when a file or a quote was added to the restored text while waiting (1-A3, C01)', () => {
    for (const change of [
      (fake: ReturnType<typeof fakeRuntime>) => fake.attach('local-new'),
      (fake: ReturnType<typeof fakeRuntime>) => fake.quote({ text: '인용', messageId: 'm-1' }),
      (fake: ReturnType<typeof fakeRuntime>) => fake.refer([quoted()]),
    ]) {
      const fake = fakeRuntime()
      const { hook } = mount(fake)
      announce(send('회의록 요약해 줘'))
      change(fake)
      act(() => hook.result.current.resend(shownCard(hook), 'auto'))
      expect(fake.composer.send).not.toHaveBeenCalled()
      expect(hook.result.current.card?.status).toBe('connectedEdited')
      hook.unmount()
    }
  })

  it('does not send a queued draft whose files were added, removed or replaced while waiting (1-A3, C01)', () => {
    for (const change of [
      (fake: ReturnType<typeof fakeRuntime>) => fake.attach('local-new'),
      (fake: ReturnType<typeof fakeRuntime>) => fake.detach('a0'),
      (fake: ReturnType<typeof fakeRuntime>) => {
        fake.detach('a0')
        fake.attach('local-new')
      },
    ]) {
      const fake = fakeRuntime({ text: '이 파일 요약해 줘', attachments: 1 })
      const sendQueued = vi.fn(async () => {})
      const { hook } = mount(fake)
      hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
      announce(send('이 파일 요약해 줘', ['file-1'], false))
      change(fake)
      act(() => hook.result.current.resend(shownCard(hook), 'auto'))
      expect(sendQueued).not.toHaveBeenCalled()
      expect(hook.result.current.card?.status).toBe('connectedEdited')
      hook.unmount()
    }
  })

  it('does not send a queued draft whose quote was removed or commented while waiting (1-A3, C01)', () => {
    for (const change of [
      (fake: ReturnType<typeof fakeRuntime>) => fake.refer([]),
      (fake: ReturnType<typeof fakeRuntime>) => fake.refer([quoted('표로 정리')]),
    ]) {
      const fake = fakeRuntime({ text: '이 부분 설명해 줘' })
      fake.refer([quoted()])
      const sendQueued = vi.fn(async () => {})
      const { hook } = mount(fake)
      hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
      announce(send('이 부분 설명해 줘', [], false, [quoted()]))
      change(fake)
      act(() => hook.result.current.resend(shownCard(hook), 'auto'))
      expect(sendQueued).not.toHaveBeenCalled()
      expect(hook.result.current.card?.status).toBe('connectedEdited')
      hook.unmount()
    }
  })

  it('sends a restored quote once it is back in the composer (C01)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    const addReferences = vi.fn()
    hook.result.current.composerSlot.current = { addReferences }
    announce(send('이 부분 설명해 줘', [], true, [quoted()]))
    expect(addReferences).toHaveBeenCalledWith([quoted()])
    fake.refer([quoted()])
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.composer.send).toHaveBeenCalledOnce()
  })

  it('never sends a file added while a queued send was in flight (C01)', () => {
    const fake = fakeRuntime({ text: '이 파일 요약해 줘', attachments: 2 })
    const sendQueued = vi.fn(async () => {})
    const { hook } = mount(fake)
    hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
    announce(send('이 파일 요약해 줘', ['file-1'], false))
    expect(shownCard(hook).baseline).toBeNull()
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(sendQueued).not.toHaveBeenCalled()
  })

  it('never sends a quote added while a queued send was in flight (C01, S09)', () => {
    const fake = fakeRuntime({ text: '이 부분 설명해 줘' })
    fake.refer([quoted()])
    const sendQueued = vi.fn(async () => {})
    const { hook } = mount(fake)
    hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
    announce(send('이 부분 설명해 줘', [], false, []))
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(sendQueued).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('never sends a queued draft whose quote was removed while the send was in flight (C01, S09)', () => {
    const fake = fakeRuntime({ text: '이 부분 설명해 줘' })
    const sendQueued = vi.fn(async () => {})
    const { hook } = mount(fake)
    hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
    announce(send('이 부분 설명해 줘', [], false, [quoted()]))
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(sendQueued).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('restores the text but never sends a chip added while the send was in flight (C01, S09)', () => {
    const fake = fakeRuntime()
    fake.refer([quoted()])
    const { hook } = mount(fake)
    hook.result.current.composerSlot.current = { addReferences: vi.fn() }
    announce(send('회의록 요약해 줘'))
    expect(fake.composer.setText).toHaveBeenCalledWith('회의록 요약해 줘')
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.composer.send).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedEdited')
  })

  it('sends once when the text and files went back to how they were (1-A3, C01)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce(send('회의록 요약해 줘'))
    fake.type('회의록 요약해 줘, 표로')
    fake.attach('local-new')
    fake.quote({ text: '인용', messageId: 'm-1' })
    fake.type('회의록 요약해 줘')
    fake.detach('local-new')
    fake.quote(undefined)
    act(() => {
      hook.result.current.resend(shownCard(hook), 'auto')
      hook.result.current.resend(shownCard(hook), 'auto')
    })
    expect(fake.composer.send).toHaveBeenCalledOnce()

    const queued = fakeRuntime({ text: '이 파일 요약해 줘', attachments: 1 })
    const sendQueued = vi.fn(async () => {})
    const second = mount(queued)
    second.hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
    announce(send('이 파일 요약해 줘', ['file-1'], false))
    queued.attach('local-new')
    queued.detach('local-new')
    act(() => second.hook.result.current.resend(shownCard(second.hook), 'auto'))
    expect(sendQueued).toHaveBeenCalledExactlyOnceWith(false)
  })

  it('re-runs an edit under the thread id of its parent, after the current run settles (1-A14)', () => {
    const fake = fakeRuntime({ running: true })
    const { hook } = mount(fake)
    const runConfig = { moldy: { operation: 'edit', checkpointId: 'cp-1', expectedHead: 'cp-2' } }
    announce({
      kind: 'edit',
      moldy: runConfig.moldy,
      runConfig,
      messageId: null,
      parentId: 'wire-answer',
      text: '고친 질문',
      files: [{ id: 'file-1', type: 'image', mimeType: 'image/png' }],
    })
    expect(fake.composer.setText).not.toHaveBeenCalled()
    expect(hook.result.current.card?.restored).toBeNull()
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.thread.append).not.toHaveBeenCalled()

    act(() => fake.settle())
    expect(fake.thread.append).toHaveBeenCalledOnce()
    expect(fake.thread.append).toHaveBeenCalledWith({
      parentId: 'local-answer',
      role: 'user',
      content: [{ type: 'text', text: '고친 질문' }],
      attachments: [
        expect.objectContaining({
          id: 'file-1',
          type: 'image',
          status: { type: 'complete' },
          content: [{ type: 'file', sourceType: 'id', data: 'file-1', mimeType: 'image/png' }],
        }),
      ],
      runConfig: { custom: runConfig },
    })
    act(() => fake.settle())
    expect(fake.thread.append).toHaveBeenCalledOnce()
  })

  it('re-runs a regeneration with the same options (1-A14)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    const runConfig = { moldy: { operation: 'regenerate', checkpointId: 'cp-1' } }
    announce({ kind: 'regenerate', moldy: runConfig.moldy, runConfig, parentId: 'local-user' })
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.thread.startRun).toHaveBeenCalledExactlyOnceWith({
      parentId: 'local-user',
      runConfig: { custom: runConfig },
    })
  })

  it('retries a failed input once and marks the next refusal of a re-check (decision 2)', () => {
    const fake = fakeRuntime()
    const { hook, retryInput } = mount(
      fake,
      vi.fn(() => new Promise<void>(() => {})),
    )
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    const first = shownCard(hook)
    expect(first.refusal).toBeNull()
    act(() => {
      hook.result.current.resend(first, 'recheck')
      hook.result.current.resend(first, 'recheck')
    })
    expect(retryInput).toHaveBeenCalledExactlyOnceWith('input-1')

    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    expect(hook.result.current.card?.id).not.toBe(first.id)
    expect(hook.result.current.card?.refusal).toBe('checkFailedOwner')
    expect(hook.result.current.card?.status).toBeUndefined()
  })

  it('does not mark a later card after the re-check re-run went through (start-recheck-flag-leak)', async () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    act(() => hook.result.current.resend(shownCard(hook), 'recheck'))
    await act(async () => {})

    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    expect(hook.result.current.card?.refusal).toBeNull()
  })

  it('marks only a refusal of the re-checked command itself (cross-recheck-flag-leaks)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(
      fake,
      vi.fn(() => new Promise<void>(() => {})),
    )
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    act(() => hook.result.current.resend(shownCard(hook), 'recheck'))

    announce(send('다른 질문'), [owner])
    expect(hook.result.current.card?.refusal).toBeNull()
  })

  it('shows no check-failed line when only transient items come back (copy-4)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(
      fake,
      vi.fn(() => new Promise<void>(() => {})),
    )
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    act(() => hook.result.current.resend(shownCard(hook), 'recheck'))
    const transient = connectionRequirement(
      { reason: 'transient' },
      { kind: 'none' },
      { id: null, name: 'Slack' },
    )
    announce({ kind: 'retry', retryInputId: 'input-1' }, [transient])
    expect(hook.result.current.card?.refusal).toBeNull()
  })

  it('leaves a retry that the failed-run card started to that card (snapshot-1)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    const release = claimConnectionRetry('input-1')
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    expect(hook.result.current.card).toBeNull()
    release()
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    expect(hook.result.current.card).not.toBeNull()
  })

  it('closes the card when the same command is accepted another way (cross-stale-start-card-after-queue-accept)', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    announce({ kind: 'retry', retryInputId: 'input-1' }, [owner])
    const accept = (command: ConnectionCommand) =>
      act(() => announceConnectionCommandAccepted({ conversationId, command }))
    accept({ kind: 'retry', retryInputId: 'input-2' })
    accept(send('회의록 요약해 줘'))
    expect(hook.result.current.card).not.toBeNull()
    accept({ kind: 'retry', retryInputId: 'input-1' })
    expect(hook.result.current.card).toBeNull()

    announce(send('회의록 요약해 줘'))
    accept(send('회의록 요약해 줘', [], false))
    expect(hook.result.current.card).toBeNull()
  })

  it('never sends text typed while a queued send was in flight (start-queue-baseline-includes-typing)', () => {
    const fake = fakeRuntime({ text: '회의록 요약해 줘 추가' })
    const sendQueued = vi.fn(async () => {})
    const { hook } = mount(fake)
    hook.result.current.composerSlot.current = { addReferences: vi.fn(), sendQueued }
    announce(send('회의록 요약해 줘', [], false))
    expect(shownCard(hook).baseline).toBeNull()
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(sendQueued).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('re-runs an edit under the parent the thread holds, past a tool result record (start-edit-parent-wire-record)', () => {
    const fake = fakeRuntime({
      repository: [
        { message: { id: 'local-edit', metadata: { custom: {} } }, parentId: 'local-answer' },
      ],
    })
    const { hook } = mount(fake)
    const runConfig = { moldy: { operation: 'edit', checkpointId: 'cp-1', expectedHead: 'cp-2' } }
    announce({
      kind: 'edit',
      moldy: runConfig.moldy,
      runConfig,
      messageId: 'local-edit',
      parentId: 'call-1:tool',
      text: '고친 질문',
      files: [],
    })
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.thread.append).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ parentId: 'local-answer' }),
    )
  })

  it('asks to edit again when the parent of a blocked edit cannot be found', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    const runConfig = { moldy: { operation: 'edit', checkpointId: 'cp-1', expectedHead: 'cp-2' } }
    announce({
      kind: 'edit',
      moldy: runConfig.moldy,
      runConfig,
      messageId: 'gone-edit',
      parentId: 'call-1:tool',
      text: '고친 질문',
      files: [],
    })
    act(() => hook.result.current.resend(shownCard(hook), 'auto'))
    expect(fake.thread.append).not.toHaveBeenCalled()
    expect(hook.result.current.card?.status).toBe('connectedSend')
  })

  it('ignores signals of another conversation', () => {
    const fake = fakeRuntime()
    const { hook } = mount(fake)
    act(() =>
      announceConnectionRequired({
        conversationId: 'other',
        requirements: [connectionRequirement()],
        command: send('다른 대화'),
        status: 409,
        code: 'credential_binding_required',
      }),
    )
    expect(hook.result.current.card).toBeNull()
    expect(fake.composer.setText).not.toHaveBeenCalled()
  })
})
