import { describe, expect, it } from 'vitest'

import { render, screen } from '../../../../../tests/test-utils'
import { ScheduleStopCondition } from '../stop-condition'

describe('ScheduleStopCondition', () => {
  it('shows the condition the owner wrote', () => {
    render(
      <ScheduleStopCondition trigger={{ stop_condition: '부산 창고 재고가 100개 이상이 되면' }} />,
    )

    expect(screen.getByText('멈출 조건: 부산 창고 재고가 100개 이상이 되면')).toBeInTheDocument()
    expect(screen.queryByText(/일시정지했어요/)).toBeNull()
  })

  it('says why the schedule paused', () => {
    render(
      <ScheduleStopCondition
        trigger={{
          stop_condition: '부산 창고 재고가 100개 이상이 되면',
          stop_reason: '부산 창고 재고가 132개로 확인됐습니다.',
        }}
      />,
    )

    expect(
      screen.getByText('멈출 조건이 충족돼 일시정지했어요. 부산 창고 재고가 132개로 확인됐습니다.'),
    ).toBeInTheDocument()
  })

  it('stays out of the way of a schedule without one', () => {
    const { container } = render(<ScheduleStopCondition trigger={{ stop_condition: null }} />)
    expect(container).toBeEmptyDOMElement()
  })
})
