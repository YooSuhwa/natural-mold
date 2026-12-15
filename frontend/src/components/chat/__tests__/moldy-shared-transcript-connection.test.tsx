import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Message } from '@/lib/types'
import type { TurnTrace } from '@/lib/types/share'

import { render, screen } from '../../../../tests/test-utils'
import { MoldySharedTranscript } from '../moldy-shared-transcript'

const agent = { name: '리서치 도우미', description: null, image_url: null }
const STOPPED = '연결이 필요해 멈춘 요청이에요.'

function message(id: string, role: Message['role'], content: string): Message {
  return {
    id,
    conversation_id: 'c-1',
    role,
    content,
    tool_calls: null,
    tool_call_id: null,
    created_at: '2026-12-14T00:00:00Z',
  }
}

function trace(linked: string[], events: TurnTrace['events']): TurnTrace {
  return {
    assistant_msg_id: linked[0] ?? 'a-1',
    events,
    last_event_id: null,
    linked_message_ids: linked,
    created_at: '2026-12-14T00:00:00Z',
    completed_at: null,
  }
}

const connectionRequest = {
  id: 'e-1',
  method: 'input.requested',
  data: {
    interrupt_id: 'i-1',
    payload: {
      type: 'auth_required',
      reason: 'expired',
      items: [
        { resource_name: 'Slack', credential_id: 'cred-private', connect: { kind: 'oauth' } },
      ],
    },
  },
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('public shared record of a request stopped for a connection (stage 5)', () => {
  it('shows only the sharedRecord line, with no card, button or connection call', () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    render(
      <MoldySharedTranscript
        connection_stop_notice
        agent={agent}
        messages={[message('u-1', 'user', 'Slack 요약해 줘'), message('a-1', 'assistant', '')]}
        traces={[trace(['a-1'], [connectionRequest])]}
      />,
    )

    expect(screen.getByText(STOPPED)).toBeVisible()
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('cred-private')
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('shows no line once the request went on in a later run, or without a connection stop', () => {
    const { unmount } = render(
      <MoldySharedTranscript
        connection_stop_notice
        agent={agent}
        messages={[
          message('u-1', 'user', 'Slack 요약해 줘'),
          message('a-1', 'assistant', '요약했어요.'),
        ]}
        traces={[trace(['a-1'], [connectionRequest]), trace(['a-1'], [])]}
      />,
    )
    expect(screen.getByText(agent.name)).toBeInTheDocument()
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
    unmount()
    render(
      <MoldySharedTranscript
        connection_stop_notice
        agent={agent}
        messages={[message('u-1', 'user', '안녕'), message('a-1', 'assistant', '')]}
        traces={[trace(['a-1'], [])]}
      />,
    )
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
    expect(screen.queryByText(agent.name)).not.toBeInTheDocument()
  })

  it('ends the record with the line for a latest request stopped before it ran', () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    const answered = [message('u-1', 'user', '안녕'), message('a-1', 'assistant', '안녕하세요.')]
    const { unmount } = render(
      <MoldySharedTranscript
        connection_stop_notice
        connection_stopped
        agent={agent}
        messages={answered}
        traces={[]}
      />,
    )
    const items = screen.getAllByRole('listitem')
    expect(items.at(-1)).toHaveTextContent(STOPPED)
    expect(screen.getAllByText(STOPPED)).toHaveLength(1)
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
    unmount()

    render(
      <MoldySharedTranscript
        connection_stop_notice
        connection_stopped
        agent={agent}
        messages={[message('u-1', 'user', 'Slack 요약해 줘'), message('a-1', 'assistant', '')]}
        traces={[trace(['a-1'], [connectionRequest])]}
      />,
    )
    expect(screen.getAllByText(STOPPED)).toHaveLength(1)
  })

  it('sets the trailing line apart from the last answer as a note for the whole record', () => {
    const answered = [message('u-1', 'user', '안녕'), message('a-1', 'assistant', '안녕하세요.')]
    render(
      <MoldySharedTranscript
        connection_stop_notice
        connection_stopped
        agent={agent}
        messages={answered}
        traces={[]}
      />,
    )

    const note = screen.getAllByRole('listitem').at(-1)
    expect(note).toHaveTextContent(STOPPED)
    expect(note).not.toHaveTextContent(agent.name)
    expect(note).not.toHaveClass('pl-8')
    expect(note).toHaveClass('text-center', 'break-keep')
  })

  it('shows no line for a stop before the run with the card flag off', () => {
    const answered = [message('u-1', 'user', '안녕'), message('a-1', 'assistant', '안녕하세요.')]
    render(
      <MoldySharedTranscript
        connection_stop_notice={false}
        connection_stopped
        agent={agent}
        messages={answered}
        traces={[]}
      />,
    )
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
  })

  it('reads as today with the card flag off', () => {
    const stoppedTurn = [message('u-1', 'user', 'Slack 요약해 줘'), message('a-1', 'assistant', '')]
    const { unmount } = render(
      <MoldySharedTranscript
        agent={agent}
        messages={stoppedTurn}
        traces={[trace(['a-1'], [connectionRequest])]}
      />,
    )
    expect(screen.getByText('Slack 요약해 줘')).toBeInTheDocument()
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
    expect(screen.queryByText(agent.name)).not.toBeInTheDocument()
    unmount()
    render(
      <MoldySharedTranscript
        connection_stop_notice={false}
        agent={agent}
        messages={[
          message('u-1', 'user', 'Slack 요약해 줘'),
          message('a-1', 'assistant', 'Slack 연결이 필요해요.'),
        ]}
        traces={[trace(['a-1'], [connectionRequest])]}
      />,
    )
    expect(screen.getByText(agent.name)).toBeInTheDocument()
    expect(screen.queryByText(STOPPED)).not.toBeInTheDocument()
  })
})
