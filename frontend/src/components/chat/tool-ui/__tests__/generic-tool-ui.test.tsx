import { describe, expect, it } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { GenericToolFallback } from '../generic-tool-ui'

describe('chat tool results', () => {
  it.each([
    ['grep', 'Error: filesystem permission denied'],
    ['web_scraper', 'Error: internal tool error'],
    ['inspect_saved_document', '파일명과 버전을 확인하세요. 새 파일을 만들지 마세요.'],
    [
      'revise_saved_document',
      '선택한 곳을 구분할 수 없어 저장하지 않았어요. 문구나 위치를 확인해 주세요.',
    ],
    ['compose_studio_draft', JSON.stringify({ error: '확인하세요' })],
    ['read_studio_reference', { error: '경로를 확인하세요' }],
    ['export_saved_pdf', 'PDF를 저장하지 못했습니다. 최신 버전과 PDF 변환 지원 여부를 확인하세요.'],
  ] as const)('reports failed %s even after a completed tool transport', (toolName, result) => {
    render(
      <GenericToolFallback
        toolName={toolName}
        args={{}}
        result={result}
        status={{ type: 'complete' }}
      />,
    )
    expect(screen.queryByText('완료')).not.toBeInTheDocument()
    expect(screen.getByText('실행 실패')).toBeInTheDocument()
  })
  it('keeps a matching phrase in quoted document content distinct from a failed lookup', () => {
    render(
      <GenericToolFallback
        toolName="inspect_saved_document"
        args={{}}
        result={{ fields: [{ value: '도구 실행에 실패했습니다.' }] }}
        status={{ type: 'complete' }}
      />,
    )
    expect(screen.getByText('완료')).toBeInTheDocument()
  })
  it('labels the tool and does not show a cancelled result as completed', () => {
    render(<GenericToolFallback toolName="grep" args={{}} status={{ type: 'incomplete' }} />)
    expect(screen.getByText('파일에서 찾기')).toBeInTheDocument()
    expect(screen.getByText('취소됨')).toBeInTheDocument()
  })
})

it.each([
  [
    'Error: 페이지를 읽지 못했습니다 (HTTP 404). 이 주소는 근거에서 빼고 제목이나 기관명으로 다시 검색해 확인한 다른 원문을 사용하세요.',
    '페이지를 찾을 수 없음 (404)',
  ],
  ['Error: 페이지를 읽지 못했습니다. HTTP 502', '원문을 읽지 못함 (502)'],
  [
    'Error: 페이지를 읽지 못했습니다 (HTTP 403). 이 주소는 근거에서 빼세요.',
    '원문을 읽지 못함 (403)',
  ],
  ['Error: 페이지를 읽지 못했습니다. 이 주소는 근거에서 빼세요.', '원문을 읽지 못함'],
])('identifies the affected source without claiming the tool succeeded (%s)', (result, label) => {
  render(
    <GenericToolFallback
      toolName="web_scraper"
      args={{}}
      result={result}
      status={{ type: 'complete' }}
    />,
  )
  expect(screen.getByText(label)).toBeInTheDocument()
  expect(screen.queryByText('완료')).not.toBeInTheDocument()
  expect(screen.queryByText('실행 실패')).not.toBeInTheDocument()
})
