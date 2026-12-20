import { act, fireEvent } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../../tests/test-utils'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { ApiError } from '@/lib/api/client'
import {
  AVATAR_EQUIP_STEP_MS,
  AVATAR_SAVE_LIMIT_MS,
  AvatarProposalToolUI,
} from '../avatar-proposal-ui'

const harness = vi.hoisted(() => ({
  webgl: true,
  capture: vi.fn(),
  upload: vi.fn(),
  shown: [] as unknown[],
}))

vi.mock('@/lib/agents/avatar-capture', () => ({
  supportsWebGL: () => harness.webgl,
  captureAvatar: harness.capture,
}))
vi.mock('@/lib/hooks/use-builder-avatar', () => ({
  useBuilderAvatarUpload: (sessionId: string) => ({
    mutateAsync: (request: unknown) => harness.upload(sessionId, request),
  }),
}))
vi.mock('@/components/agent/agent-appearance-preview', () => ({
  AgentAppearancePreview: ({ appearance, label }: { appearance: unknown; label: string }) => {
    harness.shown.push(appearance)
    return <div role="img" aria-label={label} />
  },
}))

const SESSION = '11111111-2222-4333-8444-555555555555'
const CARD = '9b0c1d2e-3f40-4a51-8b62-7c83d94ea5b6'
const LOOK = {
  tint: '#5b8def',
  shape: 'normal',
  top: 'none',
  head: 'beret',
  face: 'glasses',
  neck: 'none',
  hand: 'none',
}

function png() {
  return new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })
}

function card(
  hitl: HiTLContextValue,
  {
    revision = 2,
    appearance = LOOK as Record<string, string> | null,
    result,
    complete = false,
  }: {
    revision?: number
    appearance?: Record<string, string> | null
    result?: string | Record<string, unknown>
    complete?: boolean
  } = {},
) {
  const args = {
    phase: 6,
    session_id: SESSION,
    card_id: CARD,
    proposal_revision: revision,
    appearance,
    reason: '분석 일을 하니 안경을 골랐습니다.',
    hitl_interrupt_id: 'avatar-review',
    hitl_action_index: 0,
  }
  return (
    <HiTLContext.Provider value={hitl}>
      <AvatarProposalToolUI
        type="tool-call"
        toolName="avatar_proposal"
        toolCallId="avatar-card"
        argsText={JSON.stringify(args)}
        args={args}
        result={result}
        status={complete ? { type: 'complete' } : { type: 'requires-action', reason: 'interrupt' }}
        addResult={vi.fn()}
        respondToApproval={vi.fn()}
        resume={vi.fn()}
      />
    </HiTLContext.Provider>
  )
}

function live() {
  return {
    canRespond: true,
    approvalGeneration: 'checkpoint-1',
    canRespondTo: (id?: string | null, index?: number) => id === 'avatar-review' && index === 0,
    onResumeDecisions: vi.fn(),
    registerDecision: vi.fn().mockResolvedValue(undefined),
  }
}

function sent(hitl: ReturnType<typeof live>) {
  return hitl.registerDecision.mock.calls.map(([index, decision, , id]) => ({
    index,
    id,
    payload: JSON.parse((decision as { message: string }).message) as Record<string, unknown>,
  }))
}

beforeEach(() => {
  harness.webgl = true
  harness.shown = []
  harness.capture.mockReset().mockResolvedValue({ image: png(), captureVersion: 1 })
  harness.upload.mockReset().mockResolvedValue({ upload_id: `${CARD}-r2`, capture_version: 1 })
  URL.createObjectURL = vi.fn(() => 'blob:avatar')
  URL.revokeObjectURL = vi.fn()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('avatar proposal card', () => {
  it('uploads the shown look for this card and confirms with its upload id', async () => {
    const hitl = live()
    render(card(hitl))
    expect(await screen.findByRole('img', { name: '만든 아바타' })).toBeVisible()
    expect(screen.queryByText('분석 일을 하니 안경을 골랐습니다.')).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: '확정' }))
    await waitFor(() => expect(hitl.registerDecision).toHaveBeenCalledTimes(1))
    expect(harness.capture).toHaveBeenCalledTimes(1)
    expect(harness.capture).toHaveBeenCalledWith(SESSION, LOOK)
    expect(harness.upload).toHaveBeenCalledWith(SESSION, {
      cardId: CARD,
      proposalRevision: 2,
      appearance: LOOK,
      captureVersion: 1,
      image: expect.any(Blob),
    })
    expect(sent(hitl)).toEqual([
      {
        index: 0,
        id: 'avatar-review',
        payload: {
          choice: 'confirm',
          card_id: CARD,
          proposal_revision: 2,
          appearance: LOOK,
          upload_id: `${CARD}-r2`,
          capture_version: 1,
        },
      },
    ])
  })

  it('saves only the look when the picture is not ready within the limit', async () => {
    vi.useFakeTimers()
    harness.upload.mockReturnValue(new Promise(() => undefined))
    const hitl = live()
    render(card(hitl))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    fireEvent.click(screen.getByRole('button', { name: '확정' }))
    expect(screen.getByRole('status')).toHaveTextContent('아바타를 저장하는 중입니다.')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AVATAR_SAVE_LIMIT_MS - 1)
    })
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(sent(hitl)[0]?.payload).toMatchObject({
      choice: 'confirm',
      appearance: LOOK,
      upload_id: null,
      capture_version: null,
    })
  })

  it('confirms the look without a picture when WebGL is missing', async () => {
    harness.webgl = false
    const hitl = live()
    render(card(hitl))
    expect(screen.getByText(/3D 미리보기를 볼 수 없습니다/)).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: '확정' }))
    await waitFor(() => expect(hitl.registerDecision).toHaveBeenCalledTimes(1))
    expect(harness.capture).not.toHaveBeenCalled()
    expect(harness.upload).not.toHaveBeenCalled()
    expect(sent(hitl)[0]?.payload).toMatchObject({ upload_id: null, capture_version: null })
  })

  it.each([
    ['다시 추천', 'another', true],
    ['넘어가기', 'skip', false],
  ])('sends %s for the current card revision', async (label, choice, inEditor) => {
    const user = userEvent.setup()
    const hitl = live()
    render(card(hitl))
    expect(screen.queryByRole('button', { name: '다시 추천' })).toBeNull()
    if (inEditor) await user.click(screen.getByRole('button', { name: '수정' }))
    await user.click(screen.getByRole('button', { name: label }))
    expect(sent(hitl)).toEqual([
      {
        index: 0,
        id: 'avatar-review',
        payload: { choice, card_id: CARD, proposal_revision: 2 },
      },
    ])
    expect(harness.upload).not.toHaveBeenCalled()
  })

  it('sends a hand-edited look', async () => {
    const user = userEvent.setup()
    const hitl = live()
    render(card(hitl))
    await user.click(screen.getByRole('button', { name: '수정' }))
    const apply = screen.getByRole('button', { name: '이 모습으로 바꾸기' })
    expect(apply).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: '모자' }), 'none')
    await user.click(apply)
    expect(sent(hitl)[0]?.payload).toEqual({
      choice: 'edit',
      card_id: CARD,
      proposal_revision: 2,
      appearance: { ...LOOK, head: 'none' },
    })
  })

  it('previews the unapplied draft and holds the confirmation until it is applied', async () => {
    const user = userEvent.setup()
    const hitl = live()
    render(card(hitl))
    await screen.findByRole('img', { name: '만든 아바타' })
    const toggle = screen.getByRole('button', { name: '수정' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByText('몸 색')).toBeNull()
    await user.click(toggle)
    expect(screen.getByRole('combobox', { name: '모자' })).toBeVisible()
    expect(screen.getByRole('button', { name: '다시 추천' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '무작위' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '수정 닫기' })).toHaveAttribute(
      'aria-expanded',
      'true',
    )
    expect(screen.getByRole('button', { name: '확정' })).toBeEnabled()
    await user.selectOptions(screen.getByRole('combobox', { name: '모자' }), 'none')
    expect(screen.queryByRole('img', { name: '만든 아바타' })).toBeNull()
    expect(harness.shown.at(-1)).toEqual({ ...LOOK, head: 'none' })
    expect(screen.getByRole('button', { name: '확정' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '확정' })).toHaveAccessibleDescription(
      '확정하려면 먼저 ‘이 모습으로 바꾸기’를 눌러 주세요.',
    )
    await user.selectOptions(screen.getByRole('combobox', { name: '모자' }), 'beret')
    expect(screen.getByRole('button', { name: '확정' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '확정' })).not.toHaveAttribute('aria-describedby')
    expect(await screen.findByRole('img', { name: '만든 아바타' })).toBeVisible()
  })

  it('releases a picture that finishes after the card is gone', async () => {
    let finish: (value: { image: Blob; captureVersion: number }) => void = () => {}
    harness.capture.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const { unmount } = render(card(live()))
    await waitFor(() => expect(harness.capture).toHaveBeenCalled())
    unmount()
    await act(async () => finish({ image: png(), captureVersion: 1 }))
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:avatar')
  })

  it.each([
    [409, '카드가 바뀌었습니다'],
    [422, '선택한 외형을 확인하지 못했습니다'],
    [500, '선택을 보내지 못했습니다'],
  ])('keeps the card open and explains a %s rejection', async (status, text) => {
    const hitl = live()
    hitl.registerDecision.mockRejectedValueOnce(new ApiError(status, 'REJECTED', 'rejected'))
    render(card(hitl))
    await userEvent.setup().click(screen.getByRole('button', { name: '넘어가기' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.getByRole('button', { name: '넘어가기' })).toBeEnabled()
  })

  it('stays inert until this exact slot is confirmed', () => {
    const hitl = { ...live(), canRespondTo: () => false }
    render(card(hitl))
    for (const button of screen.getAllByRole('button')) expect(button).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '확정' }))
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    expect(harness.capture).not.toHaveBeenCalled()
  })

  it('equips items one by one on the first proposal', async () => {
    vi.useFakeTimers()
    render(card(live(), { revision: 1 }))
    expect(harness.shown.at(-1)).toMatchObject({ top: 'none', head: 'none', face: 'none' })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AVATAR_EQUIP_STEP_MS * 3)
    })
    expect(harness.shown.at(-1)).toMatchObject({ tint: LOOK.tint, head: 'beret', face: 'none' })
    expect(harness.capture).not.toHaveBeenCalled()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AVATAR_EQUIP_STEP_MS * 3)
    })
    expect(harness.capture).toHaveBeenCalledWith(SESSION, LOOK)
  })

  it('skips the equip animation when motion is reduced', async () => {
    const original = window.matchMedia
    window.matchMedia = ((query: string) => ({
      matches: query.includes('reduce'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as typeof window.matchMedia
    try {
      render(card(live(), { revision: 1 }))
      expect(harness.shown[0]).toEqual(LOOK)
      expect(screen.getByText('분석 일을 하니 안경을 골랐습니다.')).toBeVisible()
      expect(screen.getByText(/베레모/)).toBeVisible()
      await waitFor(() => expect(harness.capture).toHaveBeenCalledTimes(1))
    } finally {
      window.matchMedia = original
    }
  })

  it('falls back to the session default look when the proposal is unreadable', () => {
    harness.webgl = false
    render(card(live(), { appearance: null }))
    expect(screen.getByText(/새싹/)).toBeVisible()
    expect(screen.queryByText('분석 일을 하니 안경을 골랐습니다.')).toBeNull()
  })

  it('shows the closed card result without actions', () => {
    const { rerender } = render(
      card(
        { canRespond: false, onResumeDecisions: vi.fn() },
        {
          complete: true,
          result: JSON.stringify({ choice: 'skip', appearance: { ...LOOK, head: 'none' } }),
        },
      ),
    )
    expect(screen.getByText('기본 모습으로 저장합니다.')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    rerender(
      card(
        { canRespond: false, onResumeDecisions: vi.fn() },
        { complete: true, result: JSON.stringify({ choice: 'cancelled' }) },
      ),
    )
    expect(screen.getByText('아바타를 저장하지 않았습니다.')).toBeVisible()
    rerender(
      card(
        { canRespond: false, onResumeDecisions: vi.fn() },
        { complete: true, result: { choice: 'confirm', appearance: LOOK } },
      ),
    )
    expect(screen.getByText('확정한 아바타입니다.')).toBeVisible()
    expect(screen.getByText(/베레모/)).toBeVisible()
  })
})
