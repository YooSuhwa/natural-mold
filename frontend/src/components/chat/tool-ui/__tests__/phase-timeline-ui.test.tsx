import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '../../../../../tests/test-utils'
import { BuilderTimeline, PhaseTimelineToolUI } from '../phase-timeline-ui'

const state = vi.hoisted(() => ({ thread: { messages: [] as unknown[] } }))
vi.mock('@assistant-ui/react', () => ({
  useAuiState: (selector: (s: unknown) => unknown) => selector(state),
}))

function turn(active: number) {
  return {
    role: 'assistant',
    content: [
      {
        type: 'tool-call',
        toolName: 'phase_timeline',
        toolCallId: 'replayed',
        args: {
          todos: Array.from({ length: 8 }, (_, i) => ({
            id: i + 1,
            name: 'historical',
            status: i + 1 < active ? 'completed' : i + 1 === active ? 'in_progress' : 'pending',
          })),
        },
      },
    ],
  }
}
describe('builder progress', () => {
  it('shows one current list across eight steps, replay, revision and completion', () => {
    state.thread.messages = []
    const view = render(<BuilderTimeline phase={1} />)
    for (const phase of [1, 2, 3, 4, 5, 6, 7, 8, 4, 8, 9]) {
      state.thread.messages.push(turn(phase), turn(phase))
      view.rerender(<BuilderTimeline phase={1} />)
      const list = screen.getByRole('list', { hidden: true })
      expect(within(list).getAllByRole('listitem', { hidden: true })).toHaveLength(8)
      expect(list.querySelectorAll('[aria-current=step]')).toHaveLength(phase === 9 ? 0 : 1)
      if (phase < 9) expect(list.children[phase - 1]).toHaveAttribute('aria-current', 'step')
    }
    expect(document.body).not.toHaveTextContent('historical')
    expect(document.body).toHaveTextContent('8/8')
    expect(PhaseTimelineToolUI({} as never)).toBeNull()
  })
  it('ignores malformed partial snapshots and uses the resumed phase until history arrives', () => {
    state.thread.messages = [
      { role: 'assistant', content: [{ ...turn(2).content[0], args: { todos: [{}] } }] },
    ]
    render(<BuilderTimeline phase={6} />)
    expect(screen.getByRole('list', { hidden: true }).children[5]).toHaveAttribute(
      'aria-current',
      'step',
    )
  })
})
