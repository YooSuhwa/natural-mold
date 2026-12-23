import { useState } from 'react'
import { act, fireEvent } from '@testing-library/react'
import type { Appearance } from '@moldy/moldy-character/appearance'
import { itemsFor } from '@moldy/moldy-character/catalog'
import { DressUpDialog } from '@/components/agent/dress-up/dress-up-dialog'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import { shownLook, stages } from '../../mocks/moldy-dress-up'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const gl = vi.hoisted(() => ({ available: true }))

vi.mock('@moldy/moldy-character/dress-up', () => import('../../mocks/moldy-dress-up'))
vi.mock('@/lib/agents/avatar-capture', () => ({ supportsWebGL: () => gl.available }))

const AGENT = '0b6f1d2e-4c1a-4a52-9f0e-3d2c1b0a9f8e'
const LOOK: Appearance = {
  tint: '#7cbcf0',
  shape: 'normal',
  top: 'none',
  head: 'beret',
  face: 'cateye',
  neck: 'none',
  hand: 'none',
}
const BASIC: Appearance = { ...LOOK, tint: '#5fd6b4', head: 'none', face: 'none' }
const WORDS = {
  title: '몰디 꾸미기',
  save: '저장',
  note: '사진 안내',
  closeTitle: '저장하지 않고 닫을까요?',
  closeDescription: '지금까지 고른 모습은 사라져요.',
}

type Save = (look: Appearance, cheer: () => Promise<void>) => Promise<string | null>

function Harness({
  start = 'shape',
  saveUnchanged,
  onSave = async () => null,
}: {
  start?: DressUpPart
  saveUnchanged?: boolean
  onSave?: Save
}) {
  const [at, setAt] = useState<DressUpPart | null>(null)
  return (
    <>
      <button type="button" onClick={() => setAt(start)}>
        열기
      </button>
      <DressUpDialog
        at={at}
        onClose={() => setAt(null)}
        agentId={AGENT}
        look={LOOK}
        basic={BASIC}
        words={WORDS}
        saveUnchanged={saveUnchanged}
        onSave={onSave}
      />
    </>
  )
}

async function open(props: Parameters<typeof Harness>[0] = {}) {
  const user = userEvent.setup()
  render(<Harness {...props} />)
  await user.click(screen.getByRole('button', { name: '열기' }))
  const dialog = await screen.findByRole('dialog', { name: '몰디 꾸미기' })
  if (gl.available) await waitFor(() => expect(shownLook()).toEqual(LOOK))
  const box = within(dialog)
  return {
    user,
    dialog,
    box,
    tools: within(box.getByRole('group', { name: '모습 바꾸기' })),
    pick: (name: string) => user.click(box.getByRole('radio', { name })),
  }
}

const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

beforeEach(() => {
  gl.available = true
  stages.length = 0
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('choosing a look', () => {
  it('opens on the asked part and shows every pick on the stage', async () => {
    const { box, pick } = await open({ start: 'head' })
    const tab = box.getByRole('tab', { name: '모자, 베레모' })
    await waitFor(() => expect(tab).toHaveFocus())
    expect(tab).toHaveAttribute('aria-selected', 'true')
    expect(stages.at(-1)?.agentId).toBe(AGENT)
    expect(stages.at(-1)?.aim).toHaveBeenLastCalledWith('head')
    await pick('왕관')
    expect(stages.at(-1)?.show).toHaveBeenLastCalledWith({ ...LOOK, head: 'crown' }, 'wear')
    expect(box.getByRole('radio', { name: '왕관' })).toBeChecked()
    expect(box.getByRole('radio', { name: '베레모' })).not.toBeChecked()
    expect(box.getByRole('tab', { name: '모자, 왕관' })).toBeInTheDocument()
  })

  it('moves the camera with the tab and lists every item of that part', async () => {
    const { user, box } = await open()
    await user.click(box.getByRole('tab', { name: '손, 없음' }))
    expect(stages.at(-1)?.aim).toHaveBeenLastCalledWith('hand')
    const list = within(await box.findByRole('radiogroup', { name: '손 소품' }))
    const names = list.getAllByRole('radio').map((cell) => cell.getAttribute('aria-label'))
    expect(names.toSorted()).toEqual(['없음', ...itemsFor('hand').map((i) => i.ko)].toSorted())
    for (const group of ['기본', '일할 때', '일상'])
      expect(list.getByText(group)).toBeInTheDocument()
  })

  it('picks with the arrow keys along rows and columns', async () => {
    const { user, box } = await open({ start: 'head' })
    const cells = box.getAllByRole('radio')
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const at = cells.indexOf(this)
      return new DOMRect((at % 4) * 80, Math.floor(at / 4) * 90, 76, 86)
    })
    const steps: [string, number][] = [
      ['{Home}', 0],
      ['{ArrowRight}', 1],
      ['{ArrowDown}', 5],
      ['{ArrowDown}', 9],
      ['{ArrowUp}', 5],
      ['{ArrowLeft}', 4],
      ['{End}', cells.length - 1],
      ['{ArrowDown}', cells.length - 1],
      ['{ArrowRight}', cells.length - 1],
    ]
    act(() => box.getByRole('radio', { name: '베레모' }).focus())
    for (const [key, at] of steps) {
      await user.keyboard(key)
      await waitFor(() => expect(cells[at]).toHaveFocus())
      expect(cells[at]).toBeChecked()
      expect(cells.filter((cell) => cell.tabIndex === 0)).toEqual([cells[at]])
    }
  })

  it('takes off a clashing item, says which one, and puts it back', async () => {
    const { user, box, pick } = await open({ start: 'head' })
    await pick('털모자')
    expect(shownLook()).toEqual({ ...LOOK, head: 'beanie', face: 'none' })
    const notice = box.getByText('고양이눈 안경 소품은 함께 쓸 수 없어서 벗었어요.')
    await user.click(box.getAllByRole('button', { name: '되돌리기' })[0])
    expect(shownLook()).toEqual(LOOK)
    expect(notice).not.toBeInTheDocument()
  })

  it('changes everything at once with random and back to the basic look', async () => {
    const { user, tools } = await open()
    await user.click(tools.getByRole('button', { name: '무작위' }))
    expect(shownLook()?.tint).not.toBe(LOOK.tint)
    expect(stages.at(-1)?.show).toHaveBeenLastCalledWith(shownLook(), 'swirl')
    await user.click(tools.getByRole('button', { name: '기본 모습' }))
    expect(shownLook()).toEqual(BASIC)
    expect(tools.getByRole('button', { name: '기본 모습' })).toBeDisabled()
  })
})

describe('undo and redo', () => {
  it('works from the toolbar and the keyboard', async () => {
    const { user, box, tools, pick } = await open({ start: 'head' })
    expect(tools.getByRole('button', { name: '되돌리기' })).toBeDisabled()
    await pick('왕관')
    await pick('안전모')
    await user.click(tools.getByRole('button', { name: '되돌리기' }))
    expect(shownLook()?.head).toBe('crown')
    act(() => box.getByRole('radio', { name: '왕관' }).focus())
    await user.keyboard('{Control>}z{/Control}')
    expect(shownLook()).toEqual(LOOK)
    await user.keyboard('{Meta>}{Shift>}z{/Shift}{/Meta}')
    expect(shownLook()?.head).toBe('crown')
    await user.click(tools.getByRole('button', { name: '다시 하기' }))
    expect(shownLook()?.head).toBe('hardhat')
    expect(tools.getByRole('button', { name: '다시 하기' })).toBeDisabled()
  })

  it('takes back a whole slider drag at once and leaves typing in the code field alone', async () => {
    const { user, box, tools } = await open()
    await user.click(box.getByRole('button', { name: '색 직접 만들기' }))
    const hue = box.getByRole('slider', { name: '색조' })
    for (const value of ['100', '110', '120']) fireEvent.change(hue, { target: { value } })
    fireEvent.pointerUp(hue)
    const dragged = shownLook()?.tint
    for (const value of ['200', '210']) fireEvent.change(hue, { target: { value } })
    fireEvent.keyUp(hue)
    await user.click(tools.getByRole('button', { name: '되돌리기' }))
    expect(shownLook()?.tint).toBe(dragged)
    act(() => box.getByRole('textbox', { name: '색상 코드' }).focus())
    await user.keyboard('{Control>}z{/Control}')
    expect(shownLook()?.tint).toBe(dragged)
    await user.click(tools.getByRole('button', { name: '되돌리기' }))
    expect(shownLook()?.tint).toBe(LOOK.tint)
    expect(tools.getByRole('button', { name: '되돌리기' })).toBeDisabled()
  })
})

describe('mixing a color', () => {
  it('applies a full color code and explains an incomplete one', async () => {
    const { user, box } = await open()
    await user.click(box.getByRole('button', { name: '색 직접 만들기' }))
    const code = box.getByRole('textbox', { name: '색상 코드' })
    expect(code).toHaveValue(LOOK.tint)
    await user.clear(code)
    await user.type(code, '#3366')
    expect(code).toHaveAccessibleDescription('# 뒤에 영문과 숫자 여섯 자리를 입력해 주세요.')
    expect(shownLook()?.tint).toBe(LOOK.tint)
    await user.type(code, '99')
    expect(code).not.toHaveAccessibleDescription()
    expect(shownLook()?.tint).toBe('#336699')
    expect(box.getByText('#336699')).toBeInTheDocument()
    await user.clear(code)
    await user.tab()
    expect(code).toHaveValue('#336699')
  })
})

describe('saving', () => {
  it('hands over the look on screen, cheers, and closes back to the opener', async () => {
    const onSave = vi.fn<Save>(async (_, cheer) => {
      await cheer()
      return null
    })
    const { user, box, pick } = await open({ start: 'head', onSave })
    expect(box.getByRole('button', { name: '저장' })).toBeDisabled()
    await pick('왕관')
    await user.click(box.getByRole('button', { name: '저장' }))
    expect(onSave).toHaveBeenCalledWith({ ...LOOK, head: 'crown' }, expect.any(Function))
    expect(stages.at(-1)?.cheer).toHaveBeenCalledTimes(1)
    await closed()
    await waitFor(() => expect(screen.getByRole('button', { name: '열기' })).toHaveFocus())
    expect(stages.at(-1)?.dispose).toHaveBeenCalled()
  })

  it('does not wait for the cheer when motion is reduced', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation(
      (query) => ({ matches: query.includes('reduce'), media: query }) as MediaQueryList,
    )
    const { user, box } = await open({
      saveUnchanged: true,
      onSave: async (_, cheer) => {
        await cheer()
        return null
      },
    })
    await user.click(box.getByRole('button', { name: '저장' }))
    await closed()
    expect(stages.at(-1)?.cheer).not.toHaveBeenCalled()
  })

  it('keeps the look and moves back to save when it fails', async () => {
    const { user, box, pick } = await open({
      start: 'head',
      onSave: async () => '저장하지 못했어요.',
    })
    await pick('왕관')
    await user.click(box.getByRole('button', { name: '저장' }))
    expect(await box.findByRole('alert')).toHaveTextContent('저장하지 못했어요.')
    const save = box.getByRole('button', { name: '저장' })
    expect(save).toBeEnabled()
    expect(save).toHaveAccessibleDescription('저장하지 못했어요.')
    expect(box.getByRole('radio', { name: '왕관' })).toBeChecked()
    await pick('안전모')
    expect(box.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('cannot be changed or closed until the save is over', async () => {
    let finish: (failure: string | null) => void = () => {}
    const onSave = () => new Promise<string | null>((resolve) => (finish = resolve))
    const { user, box, tools, pick } = await open({ start: 'head', onSave })
    await pick('왕관')
    await user.click(box.getByRole('button', { name: '저장' }))
    expect(box.getByRole('button', { name: '저장하는 중' })).toHaveAttribute('aria-busy', 'true')
    expect(box.getByRole('radio', { name: '안전모' })).toBeDisabled()
    for (const tool of tools.getAllByRole('button')) expect(tool).toBeDisabled()
    await user.keyboard('{Escape}')
    await user.click(box.getByRole('button', { name: '닫기' }))
    expect(screen.queryByText(WORDS.closeTitle)).not.toBeInTheDocument()
    expect(box.getByRole('button', { name: '저장하는 중' })).toBeInTheDocument()
    await act(async () => finish(null))
    await closed()
  })
})

describe('closing', () => {
  it('closes at once when nothing has changed', async () => {
    const { user } = await open()
    await user.keyboard('{Escape}')
    await closed()
  })

  it('asks before throwing the changes away and starts over next time', async () => {
    const { user, box, pick } = await open({ start: 'head' })
    await pick('왕관')
    await user.click(box.getByRole('button', { name: '취소' }))
    await user.click(await screen.findByRole('button', { name: '계속 꾸미기' }))
    await waitFor(() => expect(screen.queryByText(WORDS.closeTitle)).not.toBeInTheDocument())
    expect(box.getByRole('radio', { name: '왕관' })).toBeChecked()

    await user.keyboard('{Escape}')
    const ask = await screen.findByRole('alertdialog', { name: WORDS.closeTitle })
    await user.click(within(ask).getByRole('button', { name: '닫기' }))
    await closed()
    await user.click(screen.getByRole('button', { name: '열기' }))
    expect(await screen.findByRole('radio', { name: '베레모' })).toBeChecked()
  })
})

describe('without a 3D stage', () => {
  it('can still choose and save by name', async () => {
    gl.available = false
    const onSave = vi.fn<Save>(async (_, cheer) => {
      await cheer()
      return null
    })
    const { user, box, pick } = await open({ start: 'head', onSave })
    expect(box.getByRole('status')).toHaveTextContent('고른 모습은 그대로 저장돼요.')
    expect(stages).toHaveLength(0)
    await pick('왕관')
    await user.click(box.getByRole('button', { name: '저장' }))
    expect(onSave.mock.lastCall?.[0]).toEqual({ ...LOOK, head: 'crown' })
    await closed()
  })

  it('says so when a lost stage does not come back, and stays when it does', async () => {
    const { box } = await open()
    vi.useFakeTimers()
    const lose = (lost: boolean) => stages.at(-1)?.options.onContextLoss?.(lost)
    act(() => {
      lose(true)
      vi.advanceTimersByTime(2_000)
      lose(false)
      vi.advanceTimersByTime(5_000)
    })
    expect(box.queryByText(/3D 미리보기를 볼 수 없어요/)).not.toBeInTheDocument()
    act(() => {
      lose(true)
      vi.advanceTimersByTime(3_000)
    })
    expect(box.getByRole('status')).toHaveTextContent('3D 미리보기를 볼 수 없어요')
  })
})
