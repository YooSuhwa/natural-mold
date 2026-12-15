'use client'

import { FileTextIcon, ListChecksIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import {
  DeepAgentsStateFileList,
  type DeepAgentsStateFileActions,
} from '@/components/chat/deepagents-state-file-list'
import { completedTodoCount, TodosBody } from '@/components/chat/deepagents-todos'
import { CollapsiblePill } from '@/components/chat/tool-ui/collapsible-pill'
import { cn } from '@/lib/utils'
import type { DeepAgentsStateSnapshot } from '@/lib/chat/deepagents-state'

interface DeepAgentsStatePanelProps extends DeepAgentsStateFileActions {
  readonly state: DeepAgentsStateSnapshot
  readonly className?: string
  readonly isLoading?: boolean
  readonly isInterrupted?: boolean
  readonly showTodos?: boolean
}

export function DeepAgentsStatePanel({
  state,
  className,
  isLoading = false,
  isInterrupted = false,
  showTodos = true,
  onCopyFile,
  onDownloadFile,
  onOpenPreview,
  onEditFile,
  onSaveFile,
}: DeepAgentsStatePanelProps) {
  const t = useTranslations('chat.deepAgentsState')
  const showTodosSection = showTodos && state.todos.length > 0
  const showFilesSection = state.files.length > 0
  const officeDocuments = state.files.every(
    (file) =>
      /\.(?:xlsx|hwpx|pptx|docx)$/i.test(file.name) ||
      /\.(?:xlsx|hwpx|pptx|docx)$/i.test(file.path ?? ''),
  )
  if (!showTodosSection && !showFilesSection) return null

  return (
    <div className={cn('flex w-full flex-col gap-1.5', className)}>
      {showTodosSection ? (
        <CollapsiblePill
          status="loading"
          kind="thinking"
          title={t('tasks.title')}
          meta={t('tasks.progress', {
            done: completedTodoCount(state.todos),
            total: state.todos.length,
          })}
          leadingIcon={ListChecksIcon}
          defaultExpanded
        >
          <TodosBody todos={state.todos} />
        </CollapsiblePill>
      ) : null}
      {showFilesSection ? (
        <CollapsiblePill
          status="loading"
          kind="tool"
          title={t('files.title')}
          meta={t('files.count', { count: state.files.length })}
          leadingIcon={FileTextIcon}
          defaultExpanded={!showTodosSection}
        >
          <div className="space-y-2">
            <DeepAgentsStateFileList
              files={state.files}
              onCopyFile={onCopyFile}
              onDownloadFile={onDownloadFile}
              onOpenPreview={onOpenPreview}
              onEditFile={onEditFile}
              onSaveFile={onSaveFile}
            />
            {!officeDocuments && (
              <p className="text-xs text-muted-foreground">
                {isLoading || isInterrupted
                  ? t('files.editDisabledRunning')
                  : t('files.editDisabledUnsupported')}
              </p>
            )}
          </div>
        </CollapsiblePill>
      ) : null}
    </div>
  )
}
