import { NextIntlClientProvider } from 'next-intl'
import { describe, expect, it } from 'vitest'
import enMessages from '../../../../../messages/en.json'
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

  it('wraps a long reason under its icon and keeps Korean words whole', () => {
    render(<TriggerStopReason reasonCode="connection_unavailable" />)

    const line = screen.getByText(/도구에 잠시 연결할 수 없어 실행하지 못했어요/)
    expect(line).toHaveClass('items-start', 'break-keep')
    expect(line).not.toHaveClass('items-center')
    expect(line.querySelector('svg')).toHaveClass('mt-0.5', 'shrink-0')
  })

  it('reads as complete sentences in both languages', () => {
    const { unmount } = render(<TriggerStopReason reasonCode="connection_unavailable" />)
    expect(
      screen.getByText(
        '정지 사유: 도구에 잠시 연결할 수 없어 실행하지 못했어요. 잠시 뒤에 다시 실행해 주세요.',
      ),
    ).toBeInTheDocument()
    unmount()

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <TriggerStopReason reasonCode="connection_unavailable" />
      </NextIntlClientProvider>,
    )
    expect(
      screen.getByText(
        "Stopped: a tool was briefly unreachable, so it didn't run. Run it again in a moment.",
      ),
    ).toBeInTheDocument()
  })
})
