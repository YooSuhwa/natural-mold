'use client'

import { studioReviewFailure, toolCallFailed } from '@/lib/chat/tool-result-status'
import { withProtectedFileVersion } from '@/lib/protected-url'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { z } from 'zod'
import { BookOpenIcon, FileIcon } from 'lucide-react'
import { CollapsiblePill, pillStatusFromAssistantUi } from './collapsible-pill'
import { useIsToolGroupChild } from './tool-group-child-context'
import { useChatConversationId } from '@/components/chat/conversation-context'
import { displayAction, studioPhase } from '@/lib/display/tool-labels'
import { API_BASE } from '@/lib/api/client'

interface SkillExecutionArgs {
  skill_directory?: string
  command?: string
  [key: string]: unknown
}

export function skillNameFromDirectory(directory: unknown): string | null {
  if (typeof directory !== 'string') return null
  const segments = directory.split('/').filter(Boolean)
  const last = segments[segments.length - 1]
  return last && last !== 'skills' ? last : null
}

export function outputFilesFromResult(result: unknown): string[] {
  if (typeof result !== 'string') return []
  const marker = 'OUTPUT_FILES:'
  const index = result.lastIndexOf(marker)
  if (index === -1) return []
  return result
    .slice(index + marker.length)
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean)
}

const checkedDraft = z.object({
  review: z.string().min(1),
  published: z.literal(false),
  structure: z.object({ rendered_pages: z.number().int().min(1).max(500).optional() }),
})

function studioReviewMeta(
  t: ReturnType<typeof useTranslations<'chat.toolCall.skillExecution'>>,
  result: unknown,
  failed: boolean,
) {
  if (failed) {
    const reason = studioReviewFailure(result)
    if (!reason) return t('failed')
    return reason.kind === 'buildError' ? t('buildError') : t(reason.kind, { page: reason.page })
  }
  let parsed = result
  if (typeof result === 'string' && result.length < 65536) {
    try {
      parsed = JSON.parse(result)
    } catch {
      return null
    }
  }
  const checked = checkedDraft.safeParse(parsed)
  if (!checked.success) return null
  const count = checked.data.structure.rendered_pages
  return count ? t('reviewedPages', { count }) : t('reviewed')
}

function SkillExecutionRender({
  args,
  result,
  status,
  isError,
  confirmed,
}: {
  args: SkillExecutionArgs
  result?: unknown
  isError?: boolean
  confirmed?: boolean
  status: { readonly type: string }
}) {
  const t = useTranslations('chat.toolCall.skillExecution')
  const isGroupChild = useIsToolGroupChild()
  const conversationId = useChatConversationId()
  const isRunning = status.type === 'running' || status.type === 'requires-action'
  const failed =
    isError ||
    status.type === 'error' ||
    (!isRunning && typeof result === 'string' && /^Error:/i.test(result.trimStart()))
  const cancelled = status.type === 'incomplete'
  const unconfirmed = !failed && !confirmed && status.type === 'complete' && result == null
  const skillName = skillNameFromDirectory(args?.skill_directory)
  const catalog = useTranslations('tool.catalog')
  const files = isRunning || failed || cancelled ? [] : outputFilesFromResult(result)

  const title = displayAction('execute_in_skill', args, catalog).display_name
  const review =
    !isRunning && !cancelled && studioPhase(skillName, args?.command) === 'studioReview'
      ? studioReviewMeta(t, result, !!failed)
      : null
  const meta =
    review ??
    (failed
      ? t('failed')
      : cancelled
        ? t('cancelled')
        : isRunning
          ? t('running')
          : files.length > 0
            ? t('files', { count: files.length })
            : unconfirmed
              ? t('unconfirmed')
              : t('completed'))

  const hasBody = files.length > 0
  const body = hasBody ? (
    <div className="space-y-2 border-t border-border/60 px-3 py-2">
      {files.length > 0 ? (
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('outputFiles')}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {files.map((name) => (
              <a
                key={name}
                href={
                  conversationId
                    ? withProtectedFileVersion(
                        `${API_BASE}/api/conversations/${conversationId}/files/${encodeURIComponent(name)}`,
                      )
                    : undefined
                }
                target="_blank"
                rel="noopener noreferrer"
                data-moldy-skill-file={name}
                className="inline-flex max-w-56 items-center gap-1 rounded-md border border-border/60 bg-background px-2 py-1 text-xs text-foreground/85 transition-colors hover:bg-accent hover:text-foreground"
              >
                <FileIcon className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                <span className="truncate">{name}</span>
              </a>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  ) : undefined

  return (
    <div data-moldy-skill-execution={skillName ?? 'unknown'}>
      <CollapsiblePill
        kind="tool"
        leadingIcon={BookOpenIcon}
        status={
          failed ? 'error' : unconfirmed ? 'unconfirmed' : pillStatusFromAssistantUi(status.type)
        }
        title={title}
        meta={meta}
        defaultExpanded={!isGroupChild && files.length > 0}
        renderBody={body ? () => body : undefined}
      />
    </div>
  )
}

export function SkillExecutionToolUI(props: ToolCallMessagePartProps<SkillExecutionArgs, unknown>) {
  const outcome = props.providerMetadata?.moldy?.approvedSkillOutcome
  return (
    <SkillExecutionRender
      {...props}
      confirmed={outcome === 'completed'}
      isError={outcome === 'failed' || toolCallFailed(props)}
    />
  )
}
