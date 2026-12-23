import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ApprovalShortcut, ThreadScope, useApprovalNavigation } from '../approval-navigation'

vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))

function Card() {
  const nav = useApprovalNavigation()
  return (
    <div data-testid="request" ref={nav?.register} tabIndex={-1}>
      <button onClick={() => nav?.announce('rejected')}>send</button>
    </div>
  )
}

function Thread({ id, pending = true }: { id: string; pending?: boolean }) {
  return (
    <section aria-label={id}>
      <ThreadScope conversationId={id}>
        {pending && <Card />}
        <ApprovalShortcut />
      </ThreadScope>
    </section>
  )
}

it('only jumps to the request in the same thread and unregisters it on removal', async () => {
  const view = render(
    <>
      <Thread id="main" />
      <Thread id="side" />
    </>,
  )
  const side = within(screen.getByRole('region', { name: 'side' }))
  const card = side.getByTestId('request')
  Object.defineProperty(card, 'getClientRects', { value: () => [{}] })
  expect(card).not.toHaveFocus()
  fireEvent.click(side.getByRole('button', { name: 'goToRequest' }))
  await waitFor(() => expect(card).toHaveFocus())
  fireEvent.click(side.getByText('send'))
  expect(side.getByRole('status')).toHaveTextContent('rejected')
  expect(
    within(screen.getByRole('region', { name: 'main' })).getByRole('status'),
  ).toBeEmptyDOMElement()
  view.rerender(
    <>
      <Thread id="main" />
      <Thread id="side" pending={false} />
    </>,
  )
  expect(side.queryByText('goToRequest')).toBeNull()
  expect(screen.getAllByText('goToRequest')).toHaveLength(1)
})

it('clears the previous outcome on conversation change without remounting the composer', () => {
  const view = render(<Thread id="old" />)
  const shortcut = screen.getByText('goToRequest')
  fireEvent.click(screen.getByText('send'))
  expect(screen.getByRole('status')).toHaveTextContent('rejected')
  view.rerender(<Thread id="new" />)
  expect(screen.getByRole('status')).toBeEmptyDOMElement()
  expect(screen.getByText('goToRequest')).toBe(shortcut)
})
