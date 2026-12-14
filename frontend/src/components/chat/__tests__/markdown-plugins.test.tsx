import Markdown from 'react-markdown'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import '@testing-library/jest-dom/vitest'

import { CHAT_FINAL_REMARK_PLUGINS } from '../markdown-final-plugins'
import { CHAT_STREAMING_REMARK_PLUGINS } from '../markdown-streaming-plugins'

const TABLE_MARKDOWN = `| 시간대 | 장소 | 활동 |
|--------|------|------|
| 09:00 ~ 10:30 | 불국사 | 아침 일찍 도착해서 시원하게 유적 탐방 |
`

describe('chat markdown plugins', () => {
  it('parses GFM tables in streaming chat markdown', () => {
    render(<Markdown remarkPlugins={CHAT_STREAMING_REMARK_PLUGINS}>{TABLE_MARKDOWN}</Markdown>)

    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: '시간대' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '불국사' })).toBeInTheDocument()
  })
})

describe.each([
  { mode: 'chat', plugins: CHAT_STREAMING_REMARK_PLUGINS },
  { mode: 'document', plugins: CHAT_FINAL_REMARK_PLUGINS },
])('$mode Korean emphasis', ({ plugins }) => {
  it('keeps Korean particles outside bold source names and code', () => {
    const { container } = render(
      <Markdown remarkPlugins={plugins}>
        {'자료 **‘전기차 현황’**에 따르면 **`등록_2026`**입니다. `**원문**`'}
      </Markdown>,
    )
    expect(container).toHaveTextContent('자료 ‘전기차 현황’에 따르면 등록_2026입니다. **원문**')
    expect(screen.getByText('‘전기차 현황’').tagName).toBe('STRONG')
    expect(screen.getByText('등록_2026').closest('strong')).not.toBeNull()
  })
})
