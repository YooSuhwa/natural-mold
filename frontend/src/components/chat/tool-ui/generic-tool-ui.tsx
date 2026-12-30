'use client'

import { useMemo } from 'react'
import {
  isMainConversationTool,
  mainToolNotStarted,
  mcpToolFailure,
  privateDraftTool,
  privateDraftSaved,
  toolResultFailed,
  webPageReadFailure,
  type WriteFailure,
} from '@/lib/chat/tool-result-status'
import { describeTool } from '@/lib/display/tool-labels'
import { PanelRightOpenIcon, PlugIcon } from 'lucide-react'
import { useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useToolExpansion } from './tool-expansion'
import { useToolStatusType } from './tool-status'
import { CollapsiblePill, pillStatusFromAssistantUi } from './collapsible-pill'
import { useIsToolGroupChild } from './tool-group-child-context'
import { useMcpToolServer, useToolIcon } from './tool-icon-context'
import { SearchRender } from './search-tool-ui'
import { looksLikeSearchResults } from './search-tool-data'
import { isWorkflowToolName, WorkflowToolCard } from './workflow-tool-ui'
import { ChatImage } from '@/components/chat/chat-image'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { chatRightRailAtom } from '@/lib/stores/chat-right-rail'
import { toolCallChildLabel } from '@/lib/chat/tool-group-meta'

interface ToolFallbackPanelProps {
  failure?: WriteFailure
  toolName: string
  args: Record<string, unknown>
  result?: unknown
  status: 'running' | 'complete' | 'error' | 'incomplete' | 'unconfirmed'
  toolCallId?: string
}

function extractImageUrls(data: unknown): string[] {
  const urls: string[] = []
  if (!data) return urls
  const seen = new WeakSet<object>()

  const walk = (obj: unknown) => {
    if (!obj || typeof obj !== 'object') return
    if (seen.has(obj)) return
    seen.add(obj)
    if (Array.isArray(obj)) {
      obj.forEach(walk)
      return
    }
    for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
      if (
        typeof value === 'string' &&
        (key.toLowerCase().includes('image') || key.toLowerCase().includes('img')) &&
        (value.startsWith('http') || value.startsWith('/api/'))
      ) {
        urls.push(value)
      } else if (typeof value === 'object') {
        walk(value)
      }
    }
  }

  if (typeof data === 'string') {
    try {
      walk(JSON.parse(data))
    } catch {}
  } else if (typeof data === 'object') {
    walk(data)
  }

  if (Array.isArray(data)) {
    for (const item of data) {
      if (
        item &&
        typeof item === 'object' &&
        'text' in item &&
        typeof (item as Record<string, unknown>).text === 'string'
      ) {
        try {
          walk(JSON.parse((item as Record<string, unknown>).text as string))
        } catch {}
      }
    }
  }

  return urls
}

function formatToolValue(value: unknown, serializeFailed: string): string {
  if (typeof value === 'string') return value

  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return serializeFailed
  }
}

function ToolFallbackBody({
  toolName,
  args,
  result,
  hasArgs,
  hasResult,
}: {
  toolName: string
  args: Record<string, unknown>
  result?: unknown
  hasArgs: boolean
  hasResult: boolean
}) {
  const t = useTranslations('chat.toolCall')
  const serializeFailed = t('serializeFailed')
  const argsText = useMemo(
    () => (hasArgs ? formatToolValue(args, serializeFailed) : ''),
    [args, hasArgs, serializeFailed],
  )
  const resultText = useMemo(
    () => (hasResult ? formatToolValue(result, serializeFailed) : ''),
    [hasResult, result, serializeFailed],
  )
  const imageUrls = useMemo(() => (hasResult ? extractImageUrls(result) : []), [hasResult, result])

  return (
    <div className="space-y-2">
      {hasArgs && (
        <div className="rounded-lg border border-border/40 bg-background p-2.5">
          <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('parameters')}
          </div>
          <pre className="whitespace-pre-wrap break-all font-mono text-xs text-foreground/80">
            {argsText}
          </pre>
        </div>
      )}
      {hasResult && (
        <div className="rounded-lg border border-border/40 bg-background p-2.5">
          <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('results')}
          </div>
          <pre className="max-h-60 overflow-auto whitespace-pre-wrap break-all font-mono text-xs text-foreground/80">
            {resultText}
          </pre>
        </div>
      )}
      {imageUrls.length > 0 && (
        <div className="space-y-2">
          {imageUrls.map((url) => (
            <ChatImage key={url} src={url} alt={toolName} />
          ))}
        </div>
      )}
    </div>
  )
}

export function ToolFallbackPanel({
  failure,
  toolName,
  args: rawArgs,
  result: rawResult,
  status: transportStatus,
  toolCallId,
}: ToolFallbackPanelProps) {
  const t = useTranslations('chat.toolCall')
  const expansion = useToolExpansion('call', toolCallId)
  const draft = toolName === privateDraftTool
  const args = draft ? {} : rawArgs
  const refused = failure === 'not_started'
  const status =
    refused || mainToolNotStarted(toolName, rawResult)
      ? 'notStarted'
      : draft &&
          (transportStatus === 'complete' || transportStatus === 'unconfirmed') &&
          !privateDraftSaved(rawResult)
        ? 'error'
        : transportStatus
  const notice = failure && status === 'error' && !draft ? t('writeUnconfirmed') : undefined
  const result = draft
    ? status === 'complete'
      ? t('draftSaved')
      : status === 'error'
        ? t('draftUnconfirmed')
        : undefined
    : (notice ?? rawResult)
  const explanation = refused
    ? t('unavailableNow')
    : status === 'notStarted'
      ? t(toolName === 'moldy_propose_work' ? 'proposalNotStarted' : 'notStartedDetail')
      : null
  const setRail = useSetAtom(chatRightRailAtom)
  const conversationId = useChatConversationId()
  const leadingIcon = useToolIcon(toolName)
  const mcpServerName = useMcpToolServer(toolName)
  const isGroupChild = useIsToolGroupChild()
  const catalog = useTranslations('tool.catalog')
  const pillTitle =
    (isGroupChild && !draft && status !== 'notStarted' ? toolCallChildLabel(args, result) : null) ??
    describeTool(toolName, catalog).display_name
  const hasArgs = args && Object.keys(args).length > 0
  const hasResult = result !== undefined && result !== null
  const sourceError = webPageReadFailure(toolName, result)
  const mcpError = notice ? failure : mcpToolFailure(result)
  const errorLabel = !sourceError
    ? mcpError === 'timeout'
      ? t('serverTimeout')
      : mcpError === 'unreachable'
        ? t('serverUnreachable')
        : mcpError === 'blocked'
          ? t('serverBlocked')
          : mcpError === 'disconnected'
            ? t('serverDisconnected')
            : t('skillExecution.failed')
    : sourceError.code === '404'
      ? t('pageNotFound')
      : sourceError.code
        ? t('pageReadErrorStatus', { code: sourceError.code })
        : t('pageReadError')
  const outcome = {
    running: t('calling'),
    error: errorLabel,
    incomplete: t('skillExecution.cancelled'),
    unconfirmed: t('skillExecution.unconfirmed'),
    complete: t('completed'),
    notStarted: t('notStarted'),
  }[status]
  const railStatus = status === 'error' ? 'incomplete' : status

  const handleExpandToPanel = (e: React.MouseEvent) => {
    e.stopPropagation()
    if (!toolCallId) return
    setRail({
      mode: 'tool-result',
      toolResult: {
        conversationId,
        toolCallId,
        toolName,
        args,
        result: explanation ?? result,
        status: railStatus,
      },
    })
  }

  const trailing = toolCallId ? (
    <button
      type="button"
      onClick={handleExpandToPanel}
      aria-label={t('expandToPanel')}
      title={t('expandToPanel')}
      className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
    >
      <PanelRightOpenIcon className="size-3.5" aria-hidden />
    </button>
  ) : null

  return (
    <div className="space-y-2">
      <CollapsiblePill
        key={toolCallId}
        {...expansion}
        kind="tool"
        wrapLabel={isMainConversationTool(toolName)}
        leadingIcon={leadingIcon}
        status={status === 'notStarted' ? 'cancelled' : pillStatusFromAssistantUi(status)}
        title={pillTitle}
        meta={
          mcpServerName ? (
            <span className="flex min-w-0 items-center gap-1.5">
              <span
                className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-status-info/15 px-1.5 py-0.5 text-xs font-medium text-status-info"
                data-moldy-mcp-server={mcpServerName}
              >
                <PlugIcon className="size-2.5" aria-hidden />
                <span className="max-w-24 truncate">{mcpServerName}</span>
              </span>
              <span className="truncate">{outcome}</span>
            </span>
          ) : (
            outcome
          )
        }
        trailing={trailing}
        renderBody={
          explanation
            ? () => <p className="break-keep text-sm text-foreground/80">{explanation}</p>
            : hasArgs || hasResult
              ? () => (
                  <ToolFallbackBody
                    toolName={toolName}
                    args={args}
                    result={result}
                    hasArgs={hasArgs}
                    hasResult={hasResult}
                  />
                )
              : undefined
        }
      />
      {notice && <p className="px-3 text-sm text-status-danger">{notice}</p>}
    </div>
  )
}

function resolveStatus(statusType: string, failed: boolean): ToolFallbackPanelProps['status'] {
  if (failed) return 'error'
  if (statusType === 'running' || statusType === 'requires-action') return 'running'
  if (statusType === 'complete' || statusType === 'incomplete' || statusType === 'unconfirmed')
    return statusType
  return 'error'
}

export function GenericToolFallback({
  failure,
  toolName,
  args,
  result,
  isError,
  status,
  toolCallId,
}: Pick<ToolCallMessagePartProps, 'toolName' | 'args' | 'result'> & {
  readonly toolCallId?: string
  readonly isError?: boolean
  readonly failure?: WriteFailure
  readonly status: { readonly type: string }
}) {
  const statusType = useToolStatusType(status.type, result)
  const refused = failure === 'not_started'
  if (!refused && isWorkflowToolName(toolName) && toolCallId) {
    return <WorkflowToolCard toolCallId={toolCallId} result={result} />
  }
  if (
    !refused &&
    (toolName === 'research_search' ||
      toolName === 'tavily_search' ||
      looksLikeSearchResults(result))
  ) {
    return (
      <SearchRender
        toolCallId={toolCallId}
        toolName={toolName}
        isError={isError}
        args={args as Record<string, unknown>}
        result={result}
        status={status}
      />
    )
  }
  return (
    <ToolFallbackPanel
      failure={failure}
      toolName={toolName}
      args={args as Record<string, unknown>}
      result={result}
      status={resolveStatus(statusType, !!isError || toolResultFailed(toolName, result))}
      toolCallId={toolCallId}
    />
  )
}
