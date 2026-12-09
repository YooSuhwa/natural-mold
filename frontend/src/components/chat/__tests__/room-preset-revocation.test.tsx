import { act } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { MoldyChat } from '../moldy-chat'
import type { RoomDetail } from '@/lib/types/room'

vi.mock('@/lib/hooks/use-room-files', () => ({
  useRefreshRoomFiles: vi.fn(),
  useRoomFileVersions: () => ({ data: { items: [] } }),
}))

const roomId = 'd60a6822-2d6c-4b12-b7b9-889ea5767777'
const authorId = '51466ec1-ec40-461f-9a81-89503449df51'
const messageId = '0ad047a3-3fcd-40f3-a4d3-ecfc274255a3'
const room: RoomDetail = {
  id: roomId,
  name: 'Room',
  archived_at: null,
  response_mode: 'mention_only',
  owner_user_id: 'viewer',
  purpose: null,
  created_at: '',
  updated_at: '',
  last_activity_at: '',
  permissions: ['can_view'],
}
const author = { v: 1, kind: 'user', id: authorId, displayName: '이전 참여자', isSelf: false }
const message = {
  id: messageId,
  threadId: messageId,
  version: 1,
  state: 'posted',
  createdAt: '2026-12-03T03:04:05Z',
  body: '공개된 글',
  author,
  mentions: [],
  canEdit: false,
  canDelete: false,
  canHide: false,
}
const first = {
  version: 1,
  roomId,
  assignmentId: null,
  messages: [message],
  assignments: [],
  items: [],
  participants: [{ ...author, canRequest: false, canMention: true }],
  cursor: 'before-revoke',
  nextCursor: null,
}

it('purges the former member during a real AG-UI scope reset and replaces the author at the same message version', async () => {
  const stream = new TransformStream<Uint8Array, Uint8Array>()
  const writer = stream.writable.getWriter()
  const replacement = Promise.withResolvers<Response>()
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(first))
    .mockResolvedValueOnce(
      new Response(stream.readable, { headers: { 'Content-Type': 'text/event-stream' } }),
    )
    .mockReturnValueOnce(replacement.promise)
    .mockResolvedValueOnce(
      new Response(new ReadableStream<Uint8Array>(), {
        headers: { 'Content-Type': 'text/event-stream' },
      }),
    )
  vi.stubGlobal('fetch', fetch)
  const page = render(<MoldyChat preset="room" room={room} />)
  try {
    await screen.findByText('공개된 글')
    expect(page.container.querySelector('[data-moldy-author-id]')).toHaveAttribute(
      'data-moldy-author-id',
      authorId,
    )
    const profileButton = page.container.querySelector<HTMLButtonElement>(
      'article button[aria-haspopup="dialog"]',
    )
    if (!profileButton) throw new Error('Expected a member profile action')
    await userEvent.click(profileButton)
    expect(await screen.findByRole('dialog')).toHaveTextContent('이전 참여자')
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const runId = 'mroom1:subscribe:' + crypto.randomUUID()
    const frames = [
      { type: 'RUN_STARTED', protocolVersion: '1.0', threadId: roomId, runId },
      {
        type: 'RUN_ERROR',
        code: 'AG_UI_SNAPSHOT_REQUIRED',
        message: 'A new authorized snapshot is required',
      },
    ]
    await act(() =>
      writer.write(
        new TextEncoder().encode(
          frames.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
        ),
      ),
    )
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    expect(document.body.innerHTML).not.toContain(authorId)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByText('공개된 글')).toBeNull()
    await act(async () => {
      replacement.resolve(
        Response.json({
          ...first,
          cursor: 'after-revoke',
          participants: [],
          messages: [{ ...message, author: { v: 1, kind: 'anonymous', isSelf: false } }],
        }),
      )
    })
    const restored = (await screen.findByText('공개된 글')).closest('article')
    expect(restored).toHaveAttribute('data-moldy-message-version', '1')
    expect(restored).toHaveAttribute('data-moldy-author-kind', 'anonymous')
    expect(restored).not.toHaveAttribute('data-moldy-author-id')
    expect(document.body.innerHTML).not.toContain(authorId)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(fetch.mock.calls.map(([url]) => String(url))).toEqual([
      expect.stringMatching(/\/snapshot$/),
      expect.stringMatching(/\/ag-ui\?after=before-revoke$/),
      expect.stringMatching(/\/snapshot$/),
      expect.stringMatching(/\/ag-ui\?after=after-revoke$/),
    ])
  } finally {
    page.unmount()
    vi.unstubAllGlobals()
  }
})
