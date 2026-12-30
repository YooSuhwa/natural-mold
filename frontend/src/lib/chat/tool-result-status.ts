import type { ToolCallMessagePartProps } from '@assistant-ui/react'

export type WriteFailure = 'disconnected' | 'timeout' | 'unconfirmed' | 'not_started'

export function writeFailure(metadata: unknown): WriteFailure | undefined {
  if (!metadata || typeof metadata !== 'object' || !('moldy' in metadata)) return
  const detail = metadata.moldy
  if (!detail || typeof detail !== 'object' || !('isError' in detail) || detail.isError !== true)
    return
  if (!('writeFailure' in detail)) return
  const outcome = detail.writeFailure
  if (
    outcome === 'disconnected' ||
    outcome === 'timeout' ||
    outcome === 'unconfirmed' ||
    outcome === 'not_started'
  )
    return outcome
}

export function toolCallFailed({
  isError,
  providerMetadata,
  toolName,
  result,
}: Pick<
  ToolCallMessagePartProps<unknown, unknown>,
  'isError' | 'providerMetadata' | 'toolName' | 'result'
>) {
  if (isError || toolResultFailed(toolName, result)) return true
  const metadata = providerMetadata?.agui?.messageMetadata
  if (!metadata || typeof metadata !== 'object' || !('moldy' in metadata)) return false
  const moldy = metadata.moldy
  return !!moldy && typeof moldy === 'object' && 'isError' in moldy && moldy.isError === true
}

export function studioReviewFailure(result: unknown) {
  if (typeof result !== 'string') return null
  const line = result.trimStart()
  const clipped =
    /^Error: (?:출력 )?(\d{1,3})쪽 (?:하단이 잘립니다|본문이 잘립니다|인쇄 영역을 넘습니다)/.exec(
      line,
    )
  if (clipped) return { kind: 'clipped' as const, page: Number(clipped[1]) }
  const overlap =
    /^Error: (\d{1,3})쪽 (?:그림 겹침|표 안의 (?:글|문단)이 겹칩니다|표와 문장이 겹칩니다)/.exec(
      line,
    )
  if (overlap) return { kind: 'overlapping' as const, page: Number(overlap[1]) }
  if (/^Error: 격리 실행 오류 \(출력은 참고 자료\)/.test(line))
    return { kind: 'buildError' as const }
  return null
}

export function webPageReadFailure(toolName: string, result: unknown) {
  if (toolName !== 'web_scraper' || typeof result !== 'string') return null
  const match =
    /^Error: 페이지를 읽지 못했습니다(?: \(HTTP ([45]\d{2})\)|\. HTTP ([45]\d{2}))?(?:\.|$)/.exec(
      result,
    )
  if (!match) return null
  return { code: match[1] ?? match[2] ?? null }
}

export function mcpToolFailure(result: unknown) {
  if (typeof result !== 'string' || !result.startsWith('[MCP Tool Error] ')) return null
  const reason =
    /^\[MCP Tool Error\] [^\s:]+: (?:(no answer (?:within [\d.]+ seconds|from the server))|the connection to the server (failed|was lost before it answered)(?: because (its address is on a private network|its address was not found|it redirects to another address|the MCP gateway refused it))?)(?:\. |$)/.exec(
      result,
    )
  if (!reason) return 'other' as const
  if (reason[1]) return 'timeout' as const
  if (reason[2] !== 'failed') return 'disconnected' as const
  return reason[3] === 'its address is on a private network'
    ? ('blocked' as const)
    : ('unreachable' as const)
}

export const privateDraftTool = 'moldy_save_private_draft'
const mainTools = new Set([
  'moldy_propose_work',
  'moldy_platform_read',
  'moldy_visualize',
  privateDraftTool,
])

export function privateDraftSaved(result: unknown) {
  let value = result
  if (typeof value === 'string') {
    if (value.length > 4096) return false
    try {
      value = JSON.parse(value)
    } catch {
      return false
    }
  }
  return (
    !!value &&
    typeof value === 'object' &&
    'saved' in value &&
    value.saved === true &&
    'draft_id' in value &&
    typeof value.draft_id === 'string' &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value.draft_id)
  )
}

export function isMainConversationTool(toolName: string): boolean {
  return mainTools.has(toolName)
}

export function mainToolNotStarted(toolName: string, result: unknown): boolean {
  if (!isMainConversationTool(toolName)) return false
  let value = result
  if (typeof result === 'string') {
    if (result.length > 4096) return false
    try {
      value = JSON.parse(result)
    } catch {
      return false
    }
  }
  return (
    !!value &&
    typeof value === 'object' &&
    'error' in value &&
    value.error === 'invalid_main_arguments' &&
    'started' in value &&
    value.started === false
  )
}

export function toolResultFailed(toolName: string, result: unknown) {
  if (toolName === privateDraftTool && result != null) return !privateDraftSaved(result)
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
  if (mcpToolFailure(result)) return true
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
