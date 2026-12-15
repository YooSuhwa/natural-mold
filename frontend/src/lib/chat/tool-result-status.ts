export function missingWebPage(toolName: string, result: unknown) {
  return (
    toolName === 'web_scraper' &&
    typeof result === 'string' &&
    /^Error: 페이지를 읽지 못했습니다(?: \(HTTP 404\)|\. HTTP 404)(?:\.|$)/.test(result)
  )
}

export function toolResultFailed(toolName: string, result: unknown) {
  if (
    typeof result === 'string' &&
    /^(?:Error: filesystem permission denied|도구 실행에 실패했습니다\.)$/.test(result)
  )
    return true
  if (toolName === 'compose_studio_draft' || toolName === 'read_studio_reference') {
    let value = result
    if (typeof result === 'string' && result.length <= 4096) {
      try {
        value = JSON.parse(result)
      } catch {
        return false
      }
    }
    return !!value && typeof value === 'object' && 'error' in value && !!value.error
  }
  if (typeof result !== 'string') return false
  if (toolName === 'web_scraper') return result.startsWith('Error: ')
  if (toolName === 'inspect_saved_document')
    return /^(파일명과 버전을 확인하세요|편집 용량 한도를 초과|문서 구조나 항목 수)/.test(result)
  if (toolName === 'revise_saved_document')
    return /^(선택한 곳을 구분할 수 없어|버전이 변경되었습니다|원본을 유지했습니다|수정할 수 없습니다)/.test(
      result,
    )
  if (toolName === 'export_saved_pdf') return /^PDF를 저장하지 못했습니다\./.test(result)
  return false
}
