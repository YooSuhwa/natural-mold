import { act } from 'react'
import { render, screen } from '../../../../tests/test-utils'
import { it, vi, expect } from 'vitest'
import { WittyLoadingMessage } from '../witty-loading'

it('keeps one line per run and switches only on real response and time signals', () => {
  vi.useFakeTimers()
  try {
    const start = Date.now()
    const view = render(<WittyLoadingMessage runKey="x" startedAt={start} />)
    const before = document.body.textContent
    act(() => vi.advanceTimersByTime(12000))
    expect(document.body.textContent).toBe(before)
    view.rerender(<WittyLoadingMessage runKey="x" responding startedAt={start} />)
    expect(document.body.textContent).toMatch(/답변을 다듬|문장을 조립|한 글자/)
    act(() => vi.advanceTimersByTime(18000))
    expect(document.body).toHaveTextContent('30초')
    expect(screen.getByRole('status')).not.toHaveTextContent('30초')
  } finally {
    vi.useRealTimers()
  }
})

it('times long waits without a server timestamp and identifies only known document steps', () => {
  vi.useFakeTimers()
  try {
    const view = render(<WittyLoadingMessage runKey="proposal" lastTool="read_studio_reference" />)
    act(() => vi.advanceTimersByTime(135000))
    expect(document.body).toHaveTextContent('2분 15초')
    expect(document.body).toHaveTextContent('최근 작업 · 스킬 자료 확인')
    expect(screen.getByRole('status')).not.toHaveTextContent('2분')
    view.rerender(<WittyLoadingMessage runKey="proposal" lastTool="compose_studio_draft" />)
    expect(document.body).toHaveTextContent('최근 작업 · 문서 초안 작성')
    view.rerender(<WittyLoadingMessage runKey="proposal" lastTool="unexpected_private_text" />)
    expect(document.body).not.toHaveTextContent('unexpected_private_text')
    expect(document.body).not.toHaveTextContent('최근 작업')
  } finally {
    vi.useRealTimers()
  }
})

it.each([
  ['inspect_saved_document', '저장본 확인'],
  ['revise_saved_document', '문서 수정'],
  ['export_saved_pdf', 'PDF 변환'],
  ['read_studio_reference', '스킬 자료 확인'],
  ['compose_studio_draft', '문서 초안 작성'],
  ['execute_in_skill', '스킬 실행'],
  ['web_scraper', '원문 조회'],
])('shows the last known step for %s without waiting 30 seconds', (lastTool, label) => {
  const view = render(<WittyLoadingMessage runKey="edit" lastTool={lastTool} />)
  expect(screen.getByRole('status')).toHaveTextContent('최근 작업 · ' + label)
  expect(screen.getByText('최근 작업 · ' + label)).toBeVisible()
  expect(document.body).not.toHaveTextContent('초째')
  view.rerender(<WittyLoadingMessage runKey="edit" lastTool={lastTool} responding />)
  expect(screen.getByRole('status')).toHaveTextContent('답변을 작성하고 있어요.')
  expect(document.body).not.toHaveTextContent('최근 작업')
})

it('does not display private tool names or inherited property names', () => {
  const view = render(<WittyLoadingMessage runKey="edit" lastTool="private action" />)
  expect(document.body).not.toHaveTextContent('private action')
  view.rerender(<WittyLoadingMessage runKey="edit" lastTool="constructor" />)
  expect(document.body).not.toHaveTextContent('constructor')
})

it('uses a neutral message while waiting after a failed action', () => {
  render(<WittyLoadingMessage runKey="failed" afterToolError />)
  expect(document.body.textContent).toBe('응답을 기다리고 있어요.')
})
