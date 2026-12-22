import { act, fireEvent } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { defaultAppearance } from '@moldy/moldy-character/appearance'
import { stages } from '../../../../../tests/mocks/moldy-dress-up'
import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import { ApiError } from '@/lib/api/client'
import { AVATAR_SAVE_LIMIT_MS, AvatarProposalToolUI } from '../avatar-proposal-ui'

const harness = vi.hoisted(() => ({ webgl: true, capture: vi.fn(), upload: vi.fn() }))

vi.mock(
  '@moldy/moldy-character/dress-up',
  () => import('../../../../../tests/mocks/moldy-dress-up'),
)
vi.mock('@/lib/agents/avatar-capture', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/agents/avatar-capture')>()),
  supportsWebGL: () => harness.webgl,
  captureAvatar: harness.capture,
}))
vi.mock('@/lib/hooks/use-builder-avatar', () => ({
  useBuilderAvatarUpload: (sessionId: string) => ({
    mutateAsync: (request: unknown) => harness.upload(sessionId, request),
  }),
}))

const SESSION = '11111111-2222-4333-8444-555555555555'
const CARD = '9b0c1d2e-3f40-4a51-8b62-7c83d94ea5b6'
const NEXT_CARD = 'a71c0d3e-4f50-4b61-9c72-8d94ea5b6c70'
const REASON = '분석 일을 하니 안경을 골랐습니다.'
const LOOK = {
  tint: '#5b8def',
  shape: 'normal',
  top: 'none',
  head: 'beret',
  face: 'glasses',
  neck: 'none',
  hand: 'none',
} as const
const UPLOAD = `${CARD}-0123456789abcdef`

class Watching {
  constructor(private readonly report: IntersectionObserverCallback) {}
  observe() {
    this.report([{ isIntersecting: true } as IntersectionObserverEntry], this as never)
  }
  unobserve() {}
  disconnect() {}
}

interface CardOptions {
  id?: string
  appearance?: Record<string, string> | null
  result?: string | Record<string, unknown>
  complete?: boolean
}

function card(
  hitl: HiTLContextValue,
  { id = CARD, appearance = LOOK, result, complete = false }: CardOptions = {},
) {
  const args = {
    phase: 6,
    session_id: SESSION,
    agent_name: '방문객 안내원',
    card_id: id,
    appearance,
    reason: REASON,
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

function live(generation = 'checkpoint-1') {
  return {
    canRespond: true,
    approvalGeneration: generation,
    canRespondTo: (id?: string | null, index?: number) => id === 'avatar-review' && index === 0,
    onResumeDecisions: vi.fn(),
    registerDecision: vi.fn().mockResolvedValue(undefined),
  }
}

type Live = ReturnType<typeof live>
type User = ReturnType<typeof userEvent.setup>

const closed = (hitl: Live) => ({ ...hitl, canRespondTo: () => false })

function sent(hitl: Live) {
  return hitl.registerDecision.mock.calls.map(([index, decision, , id]) => ({
    index,
    id,
    payload: JSON.parse((decision as { message: string }).message) as Record<string, unknown>,
  }))
}

async function dressUp(user: User, opener = '꾸미기') {
  await user.click(screen.getByRole('button', { name: opener }))
  return within(await screen.findByRole('dialog', { name: '방문객 안내원 꾸미기' }))
}

async function confirmCrown(user: User) {
  const dialog = await dressUp(user, '베레모 바꾸기')
  await user.click(dialog.getByRole('radio', { name: '왕관' }))
  await user.click(dialog.getByRole('button', { name: '이 모습으로 확정' }))
  return dialog
}

const dialogClosed = () =>
  waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

beforeAll(() => import('@/components/agent/dress-up/dress-up-dialog'))

beforeEach(() => {
  vi.stubGlobal('IntersectionObserver', Watching)
  stages.length = 0
  harness.webgl = true
  harness.capture.mockReset().mockResolvedValue({
    image: new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }),
    captureVersion: 1,
  })
  harness.upload.mockReset().mockResolvedValue({ upload_id: UPLOAD, capture_version: 1 })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('avatar proposal card', () => {
  it('lets the proposed look arrive on the stage with its items and reason', async () => {
    render(card(live()))
    await waitFor(() => expect(stages).toHaveLength(1))
    expect(stages[0].agentId).toBe(SESSION)
    expect(stages[0].arrive).toHaveBeenCalledWith(LOOK)
    expect(stages[0].greet).not.toHaveBeenCalled()
    expect(screen.getByText(REASON)).toBeVisible()
    const worn = within(screen.getByRole('list', { name: '입고 있는 소품' }))
    expect(worn.getAllByRole('button').map((item) => item.textContent)).toEqual([
      '베레모',
      '동그란 안경',
    ])
    expect(harness.capture).not.toHaveBeenCalled()
  })

  it('uploads the shown look for this card and confirms with its upload id', async () => {
    const hitl = live()
    render(card(hitl))
    await userEvent.setup().click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    await waitFor(() => expect(hitl.registerDecision).toHaveBeenCalledTimes(1))
    expect(harness.capture).toHaveBeenCalledTimes(1)
    expect(harness.capture).toHaveBeenCalledWith(SESSION, LOOK)
    expect(harness.upload).toHaveBeenCalledWith(SESSION, {
      cardId: CARD,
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
          appearance: LOOK,
          upload_id: UPLOAD,
          capture_version: 1,
        },
      },
    ])
    expect(await screen.findByText('이 모습으로 정했어요.')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('confirms the look made in the dressing window without another step', async () => {
    const user = userEvent.setup()
    const hitl = live()
    render(card(hitl))
    const dialog = await dressUp(user, '베레모 바꾸기')
    expect(dialog.getByRole('tab', { name: '모자, 베레모' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await user.click(dialog.getByRole('radio', { name: '왕관' }))
    await user.click(dialog.getByRole('button', { name: '이 모습으로 확정' }))
    await dialogClosed()
    const crowned = { ...LOOK, head: 'crown' }
    expect(harness.capture).toHaveBeenCalledWith(SESSION, crowned)
    expect(sent(hitl).map(({ payload }) => payload)).toEqual([
      {
        choice: 'confirm',
        card_id: CARD,
        appearance: crowned,
        upload_id: UPLOAD,
        capture_version: 1,
      },
    ])
    expect(screen.getByText('이 모습으로 정했어요.')).toBeVisible()
    expect(screen.getByText('왕관')).toBeVisible()
    expect(screen.queryByText('베레모')).not.toBeInTheDocument()
  })

  it('confirms the proposed look from the dressing window as it is', async () => {
    const user = userEvent.setup()
    const hitl = live()
    render(card(hitl))
    const dialog = await dressUp(user)
    await user.click(dialog.getByRole('button', { name: '이 모습으로 확정' }))
    await waitFor(() => expect(sent(hitl)[0]?.payload).toMatchObject({ appearance: LOOK }))
  })

  it('saves only the look when the picture is not ready within the limit', async () => {
    vi.useFakeTimers()
    harness.upload.mockReturnValue(new Promise(() => undefined))
    const hitl = live()
    render(card(hitl))
    fireEvent.click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    expect(screen.getByRole('button', { name: '저장하는 중' })).toBeDisabled()
    await act(() => vi.advanceTimersByTimeAsync(AVATAR_SAVE_LIMIT_MS - 1))
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    await act(() => vi.advanceTimersByTimeAsync(1))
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
    expect(screen.getByText(/3D 미리보기를 볼 수 없어요/)).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    await waitFor(() => expect(hitl.registerDecision).toHaveBeenCalledTimes(1))
    expect(stages).toHaveLength(0)
    expect(harness.capture).not.toHaveBeenCalled()
    expect(harness.upload).not.toHaveBeenCalled()
    expect(sent(hitl)[0]?.payload).toMatchObject({ upload_id: null, capture_version: null })
  })

  it.each([
    ['다시 추천', 'another', '다시 추천을 요청했어요.'],
    ['넘어가기', 'skip', '기본 모습으로 저장해요.'],
  ])('sends %s for this card and says what happens next', async (label, choice, text) => {
    const hitl = live()
    render(card(hitl))
    await userEvent.setup().click(screen.getByRole('button', { name: label }))
    expect(sent(hitl)).toEqual([
      { index: 0, id: 'avatar-review', payload: { choice, card_id: CARD } },
    ])
    expect(harness.upload).not.toHaveBeenCalled()
    expect(await screen.findByText(text)).toBeVisible()
  })

  it('starts over with the look of the next card', async () => {
    const user = userEvent.setup()
    const hitl = live()
    const { rerender } = render(card(hitl))
    await user.click(screen.getByRole('button', { name: '다시 추천' }))
    await screen.findByText('다시 추천을 요청했어요.')
    const next = { ...LOOK, head: 'hardhat' }
    rerender(card(live('checkpoint-2'), { id: NEXT_CARD, appearance: next }))
    await waitFor(() => expect(stages.at(-1)?.arrive).toHaveBeenCalledWith(next))
    expect(screen.getByRole('button', { name: '안전모 바꾸기' })).toBeEnabled()
  })
})

describe('when an answer does not get through', () => {
  it.each([
    [409, '선택을 보내지 못했어요'],
    [422, '고른 모습을 저장할 수 없어요'],
    [500, '선택을 보내지 못했어요'],
  ])('asks again with the look the user made after a %s', async (status, text) => {
    const user = userEvent.setup()
    const hitl = live()
    hitl.registerDecision.mockRejectedValueOnce(new ApiError(status, 'REJECTED', 'rejected'))
    render(card(hitl))
    await confirmCrown(user)
    await dialogClosed()
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.getByRole('button', { name: '왕관 바꾸기' })).toBeEnabled()
    expect(screen.queryByText(REASON)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    await waitFor(() => expect(hitl.registerDecision).toHaveBeenCalledTimes(2))
    expect(sent(hitl)[1].payload).toMatchObject({ appearance: { ...LOOK, head: 'crown' } })
    expect(await screen.findByText('이 모습으로 정했어요.')).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('sends the user to the newer card when this one is over', async () => {
    const hitl = live()
    let reject: (error: Error) => void = () => {}
    hitl.registerDecision.mockReturnValue(new Promise((_, fail) => (reject = fail)))
    const { rerender } = render(card(hitl))
    await userEvent.setup().click(screen.getByRole('button', { name: '넘어가기' }))
    rerender(card(closed(hitl)))
    await act(async () => reject(new ApiError(409, 'CONFLICT', 'The avatar card has changed')))
    expect(await screen.findByRole('alert')).toHaveTextContent('대화에 새로 나온 카드에서')
    expect(screen.getByRole('button', { name: '넘어가기' })).toBeDisabled()
  })

  it('asks again with the same look when the run stops after taking the answer', async () => {
    const user = userEvent.setup()
    const hitl = live()
    const { rerender } = render(card(hitl))
    await confirmCrown(user)
    await dialogClosed()
    rerender(card(closed(hitl)))
    expect(screen.getByText('이 모습으로 정했어요.')).toBeVisible()
    rerender(card(live('checkpoint-2')))
    expect(await screen.findByRole('button', { name: '왕관 바꾸기' })).toBeEnabled()
    expect(stages.at(-1)?.greet).toHaveBeenCalled()
    expect(stages.at(-1)?.arrive).not.toHaveBeenCalled()
  })

  it('keeps the dressing window open while the card cannot take an answer', async () => {
    const user = userEvent.setup()
    const hitl = live()
    const { rerender } = render(card(hitl))
    const dialog = await dressUp(user, '베레모 바꾸기')
    await user.click(dialog.getByRole('radio', { name: '왕관' }))
    rerender(card(closed(hitl)))
    await user.click(dialog.getByRole('button', { name: '이 모습으로 확정' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('선택을 보내지 못했어요')
    expect(harness.capture).not.toHaveBeenCalled()
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    rerender(card(hitl))
    await user.click(dialog.getByRole('button', { name: '이 모습으로 확정' }))
    await waitFor(() =>
      expect(sent(hitl)[0]?.payload).toMatchObject({ appearance: { ...LOOK, head: 'crown' } }),
    )
  })
})

describe('what an avatar card shows', () => {
  it('stays inert until this exact slot is confirmed', async () => {
    const hitl = closed(live())
    render(card(hitl))
    await waitFor(() => expect(stages).toHaveLength(1))
    for (const button of screen.getAllByRole('button')) expect(button).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    expect(hitl.registerDecision).not.toHaveBeenCalled()
    expect(harness.capture).not.toHaveBeenCalled()
  })

  it('uses the basic look without a reason when there is no proposed look', async () => {
    render(card(live(), { appearance: null }))
    await waitFor(() => expect(stages[0]?.arrive).toHaveBeenCalledWith(defaultAppearance(SESSION)))
    expect(screen.queryByText(REASON)).not.toBeInTheDocument()
  })

  it('leaves out an item this page does not know', async () => {
    render(card(live(), { appearance: { ...LOOK, head: 'not-in-this-catalog' } }))
    await waitFor(() => expect(stages[0]?.arrive).toHaveBeenCalledWith({ ...LOOK, head: 'none' }))
    expect(screen.getByRole('button', { name: '동그란 안경 바꾸기' })).toBeVisible()
  })

  it('shows how a finished card ended without any action', () => {
    const over = { canRespond: false, onResumeDecisions: vi.fn() }
    const { rerender } = render(
      card(over, {
        complete: true,
        result: JSON.stringify({ choice: 'skip', appearance: { ...LOOK, head: 'crown' } }),
      }),
    )
    expect(screen.getByText('기본 모습으로 저장해요.')).toBeVisible()
    expect(screen.getByText('왕관')).toBeVisible()
    rerender(card(over, { complete: true, result: JSON.stringify({ choice: 'cancelled' }) }))
    expect(screen.getByText('아바타를 저장하지 않았어요.')).toBeVisible()
    expect(screen.queryByRole('list')).not.toBeInTheDocument()
    rerender(card(over, { complete: true, result: { choice: 'confirm', appearance: LOOK } }))
    expect(screen.getByText('이 모습으로 정했어요.')).toBeVisible()
    expect(screen.getByText('베레모')).toBeVisible()
    rerender(card(over, { complete: true, result: 'not json' }))
    expect(screen.queryByText('이 모습으로 정했어요.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(stages).toHaveLength(0)
  })

  it('takes the ending from the server over the one it was waiting on', async () => {
    const hitl = live()
    const { rerender } = render(card(hitl))
    await userEvent.setup().click(screen.getByRole('button', { name: '이 모습으로 확정' }))
    await screen.findByText('이 모습으로 정했어요.')
    rerender(card(closed(hitl), { complete: true, result: { choice: 'cancelled' } }))
    expect(screen.getByText('아바타를 저장하지 않았어요.')).toBeVisible()
  })
})
