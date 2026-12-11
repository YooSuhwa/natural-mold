import { describe, expect, it } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { TriggerStopReason, stopReasonOf } from '../trigger-stop-reason'

describe('TriggerStopReason', () => {
  it('explains a run skipped because a tool was briefly unreachable', () => {
    render(<TriggerStopReason reasonCode="connection_unavailable" />)
    expect(screen.getByText(/도구에 잠시 연결할 수 없어 실행하지 못했어요/)).toBeInTheDocument()
  })

  it('reads the reason from the stored error message too', () => {
    expect(stopReasonOf(null, 'connection_unavailable: CREDENTIAL_TEMPORARILY_UNAVAILABLE')).toBe(
      'connection_unavailable',
    )
  })
})
