import { useMemo } from 'react'
import { fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'

import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { failedInputRetryAction } from '@/lib/chat/commands/failed-input-retry'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import {
  FailedMessageRetryButton,
  FailedMessageRetryProvider,
} from '@/components/chat/failed-message-retry'

import { render, screen, waitFor } from '../../../../tests/test-utils'

vi.mock('sonner', () => ({ toast: { error: vi.fn() } }))

function Harness({ error }: { readonly error: unknown }) {
  const value = useMemo(
    () => ({
      failedRunId: 'run-failed',
      retryAction: failedInputRetryAction(
        [queuedInput({ id: 'input-failed', run_id: 'run-failed', status: 'failed' })],
        'run-failed',
        async () => {
          throw error
        },
      ),
    }),
    [error],
  )
  return (
    <FailedMessageRetryProvider value={value}>
      <FailedMessageRetryButton label="Retry" messageId="moldy-failed-run-failed">
        Retry
      </FailedMessageRetryButton>
    </FailedMessageRetryProvider>
  )
}

describe('FailedMessageRetryButton errors', () => {
  it('shows no toast when the retry is blocked by a connection requirement', async () => {
    const blocked = new ApiError(409, 'credential_binding_required', 'blocked', {
      connection: { requirements: [wireRequirement()] },
    })
    render(<Harness error={blocked} />)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled())
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('keeps the failure toast for the same code without a connection field (1-A18)', async () => {
    render(<Harness error={new ApiError(409, 'credential_binding_required', 'blocked')} />)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('요청을 처리하지 못했어요. 다시 시도해 주세요.'),
    )
  })
})
