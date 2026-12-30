import { afterEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'

import { ShareDialog } from '@/components/chat/share-dialog'
import { ApiError } from '@/lib/api/errors'
import { sharesApi } from '@/lib/api/shares'
import type { ShareLink } from '@/lib/types/share'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'

const org = vi.hoisted(() => ({ allowPublic: true }))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org-1' } }),
  useOrganizationInfo: () => ({
    data: { settings: { allow_public_share_links: org.allowPublic } },
  }),
}))

const CHANGED = '공유한 뒤에 바뀐 내용이 있어요.'
const UPDATE = '지금 내용으로 업데이트'

function link(overrides: Partial<ShareLink> = {}): ShareLink {
  return {
    id: 'share-1',
    share_token: 'token-1',
    conversation_id: 'conversation-1',
    created_at: '2026-12-29T06:10:00Z',
    published_at: '2026-12-29T06:10:00Z',
    revoked_at: null,
    has_unpublished_changes: false,
    ...overrides,
  }
}

function open(active: ShareLink | null) {
  const getActive = vi.spyOn(sharesApi, 'getActive').mockResolvedValue(active)
  render(<ShareDialog open onOpenChange={vi.fn()} conversationId="conversation-1" />)
  return getActive
}

afterEach(() => {
  org.allowPublic = true
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

describe('ShareDialog', () => {
  it('names the moment the link shows and offers no update while nothing changed', async () => {
    open(link())

    expect(await screen.findByText(/2026년 12월 29일 오후 3:10까지의 대화를 공개/)).toBeVisible()
    expect(screen.queryByText(CHANGED)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: UPDATE })).not.toBeInTheDocument()
  })

  it('publishes the current conversation under the same link', async () => {
    const update = vi
      .spyOn(sharesApi, 'update')
      .mockResolvedValue(
        link({ published_at: '2026-12-30T00:05:00Z', has_unpublished_changes: false }),
      )
    open(link({ has_unpublished_changes: true }))

    expect(await screen.findByText(CHANGED)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: UPDATE }))

    expect(await screen.findByText(/2026년 12월 30일 오전 9:05까지의 대화를 공개/)).toBeVisible()
    expect(update).toHaveBeenCalledWith('conversation-1')
    expect(screen.queryByText(CHANGED)).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '공유 링크' })).toHaveValue(
      `${window.location.origin}/shared/token-1`,
    )
    expect(toast.success).toHaveBeenCalledWith('공유한 내용을 지금 대화로 업데이트했어요.')
  })

  it.each([
    [
      new ApiError(403, 'PUBLIC_SHARE_LINKS_DISABLED', 'disabled'),
      '이 조직은 공개 공유 링크를 허용하지 않아요. 조직 관리자에게 문의하세요.',
    ],
    [new ApiError(500, 'INTERNAL', 'boom'), '공유한 내용을 업데이트하지 못했어요.'],
  ])('keeps the previous version and explains a failed update', async (error, message) => {
    vi.spyOn(sharesApi, 'update').mockRejectedValue(error)
    open(link({ has_unpublished_changes: true }))

    await userEvent.click(await screen.findByRole('button', { name: UPDATE }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message))
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByText(/2026년 12월 29일 오후 3:10까지의 대화를 공개/)).toBeVisible()
    expect(screen.getByRole('button', { name: UPDATE })).toBeEnabled()
  })

  it('reloads the share state when the link was turned off elsewhere', async () => {
    vi.spyOn(sharesApi, 'update').mockRejectedValue(new ApiError(404, 'SHARE_NOT_FOUND', 'gone'))
    const getActive = open(link({ has_unpublished_changes: true }))
    await screen.findByRole('button', { name: UPDATE })
    getActive.mockResolvedValue(null)

    await userEvent.click(screen.getByRole('button', { name: UPDATE }))

    expect(await screen.findByRole('button', { name: '공유 링크 만들기' })).toBeVisible()
  })

  it('offers no update while the organization blocks public links', async () => {
    org.allowPublic = false
    open(link({ has_unpublished_changes: true }))

    expect(
      await screen.findByText(
        '이 조직은 공개 공유 링크를 허용하지 않아요. 조직 관리자에게 문의하세요.',
      ),
    ).toBeVisible()
    expect(screen.queryByRole('button', { name: UPDATE })).not.toBeInTheDocument()
  })
})
