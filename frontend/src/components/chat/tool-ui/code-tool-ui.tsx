'use client'
import codeStyle from '@/components/chat/code-block.module.css'

import { useState } from 'react'
import { toolCallFailed } from '@/lib/chat/tool-result-status'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import {
  CopyIcon,
  CheckIcon,
  FileIcon,
  FileEditIcon,
  FilePlusIcon,
  type LucideIcon,
} from 'lucide-react'
import { useToolStatusType } from './tool-status'
import { CollapsiblePill, pillStatusFromAssistantUi, type PillStatus } from './collapsible-pill'

interface ReadFileArgs {
  file_path?: string
  path?: string
}

interface WriteFileArgs {
  file_path?: string
  path?: string
  content?: string
}

interface EditFileArgs {
  file_path?: string
  path?: string
  old_string?: string
  new_string?: string
}

function extractFilename(path?: string): string {
  if (!path) return 'file'
  const segments = path.split('/')
  return segments[segments.length - 1] ?? 'file'
}

function guessLanguage(filename: string): string {
  const ext = filename.split('.').pop()?.toLowerCase()
  const map: Record<string, string> = {
    ts: 'typescript',
    tsx: 'typescript',
    js: 'javascript',
    jsx: 'javascript',
    py: 'python',
    rs: 'rust',
    go: 'go',
    java: 'java',
    json: 'json',
    yaml: 'yaml',
    yml: 'yaml',
    md: 'markdown',
    css: 'css',
    html: 'html',
    sql: 'sql',
    sh: 'bash',
    toml: 'toml',
  }
  return ext ? (map[ext] ?? ext) : 'text'
}

export function shouldFileToolDefaultExpand({
  operation,
  status,
  hasPreview,
  filePath,
}: {
  operation: 'read' | 'write' | 'edit'
  status: PillStatus
  hasPreview: boolean
  filePath?: string
}): boolean {
  if (filePath?.split('/').includes('.moldy-work')) return status === 'error' && hasPreview
  if (operation === 'read') return status === 'error' && hasPreview
  return status !== 'loading' && hasPreview
}

const FILESYSTEM_PERMISSION_DENIED_RESULT = 'Error: filesystem permission denied'

export function isFilesystemPermissionDenied(result: unknown): boolean {
  return result === FILESYSTEM_PERMISSION_DENIED_RESULT
}

export function isWriteFileUnavailable(result: unknown): boolean {
  if (typeof result !== 'string') return false
  const normalized = result.toLowerCase()
  return (
    normalized.includes('write_file is not a valid tool') ||
    normalized.includes('unknown tool: write_file') ||
    normalized.includes('write_file is unavailable')
  )
}

function CodeBlock({
  code,
  filename,
  maxLines = 20,
}: {
  code: string
  filename: string
  maxLines?: number
}) {
  const t = useTranslations('chat.markdown')
  const [copied, setCopied] = useState(false)
  const lines = code.split('\n')
  const truncated = lines.length > maxLines
  const visibleLines = truncated ? lines.slice(0, maxLines) : lines
  const lang = guessLanguage(filename)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className={`${codeStyle.panel} text-xs`}>
      <div className={`${codeStyle.header} flex items-center justify-between px-3 py-1.5`}>
        <span className={`${codeStyle.muted} font-mono`}>{filename}</span>
        <div className="flex items-center gap-2">
          <span className={`${codeStyle.muted} text-xs`}>{lang}</span>
          <button
            type="button"
            onClick={handleCopy}
            className={codeStyle.copy}
            aria-label={copied ? t('copied') : t('copy')}
            title={copied ? t('copied') : t('copy')}
          >
            {copied ? (
              <CheckIcon className="size-3 text-status-success" />
            ) : (
              <CopyIcon className="size-3" />
            )}
          </button>
        </div>
      </div>
      <div className="overflow-x-auto p-3">
        <pre className={`${codeStyle.text} font-mono leading-relaxed`}>
          {visibleLines.map((line, i) => (
            <div key={i} className="flex">
              <span
                className={`${codeStyle.lineNumber} mr-4 inline-block w-8 select-none text-right`}
              >
                {i + 1}
              </span>
              <span className="flex-1">{line || ' '}</span>
            </div>
          ))}
          {truncated && (
            <div className={`${codeStyle.muted} mt-1 text-center`}>
              … {t('moreLines', { count: lines.length - maxLines })}
            </div>
          )}
        </pre>
      </div>
    </div>
  )
}

function DiffBlock({
  oldStr,
  newStr,
  filename,
}: {
  oldStr: string
  newStr: string
  filename: string
}) {
  return (
    <div className={`${codeStyle.panel} text-xs`}>
      <div className={`${codeStyle.header} px-3 py-1.5`}>
        <span className={`${codeStyle.muted} font-mono`}>{filename}</span>
      </div>
      <div className="overflow-x-auto p-3 font-mono leading-relaxed">
        {oldStr.split('\n').map((line, i) => (
          <div key={`old-${i}`} className="bg-status-danger/15 text-status-danger">
            <span className="mr-2 select-none opacity-60">-</span>
            {line || ' '}
          </div>
        ))}
        {newStr.split('\n').map((line, i) => (
          <div key={`new-${i}`} className="bg-status-success/15 text-status-success">
            <span className="mr-2 select-none opacity-60">+</span>
            {line || ' '}
          </div>
        ))}
      </div>
    </div>
  )
}

function FileToolPill({
  icon,
  operation,
  filePath,
  status,
  children,
}: {
  icon: LucideIcon
  operation: 'read' | 'write' | 'edit'
  filePath?: string
  status: PillStatus
  children?: React.ReactNode
}) {
  const t = useTranslations('chat.toolCall.file')
  const name =
    filePath === 'internal_reference_redacted' || filePath === '<redacted>'
      ? t('storedResult')
      : extractFilename(filePath)
  return (
    <CollapsiblePill
      kind="tool"
      leadingIcon={icon}
      status={status}
      title={t(operation)}
      meta={status === 'unconfirmed' ? t('unconfirmed', { name }) : name}
      defaultExpanded={shouldFileToolDefaultExpand({
        operation,
        status,
        hasPreview: Boolean(children),
        filePath,
      })}
    >
      {children}
    </CollapsiblePill>
  )
}

export function ReadFileToolUI(props: ToolCallMessagePartProps<ReadFileArgs, unknown>) {
  const { args, result, status } = props
  return (
    <ReadFileToolView
      args={args}
      result={result}
      transportStatus={toolCallFailed(props) ? 'error' : status.type}
    />
  )
}

function ReadFileToolView({
  args,
  result,
  transportStatus,
}: {
  args: ReadFileArgs
  result: unknown
  transportStatus: string
}) {
  const t = useTranslations('chat.toolCall.file')
  const statusType = useToolStatusType(transportStatus, result)
  const filePath = args?.file_path ?? args?.path
  const filename = extractFilename(filePath)
  const content = typeof result === 'string' ? result : null
  const permissionDenied = isFilesystemPermissionDenied(result)

  return (
    <FileToolPill
      icon={FileIcon}
      operation="read"
      filePath={filePath}
      status={permissionDenied ? 'error' : pillStatusFromAssistantUi(statusType)}
    >
      {permissionDenied ? (
        <p
          className="moldy-status-surface moldy-status-warn p-2 text-xs"
          data-testid="filesystem-permission-denied"
        >
          {t('permissionDenied')}
        </p>
      ) : (
        content && <CodeBlock code={content} filename={filename} />
      )}
    </FileToolPill>
  )
}

export function WriteFileToolUI(props: ToolCallMessagePartProps<WriteFileArgs, unknown>) {
  const { args, result, status } = props
  return (
    <WriteFileToolView
      args={args}
      result={result}
      transportStatus={toolCallFailed(props) ? 'error' : status.type}
    />
  )
}

function WriteFileToolView({
  args,
  result,
  transportStatus,
}: {
  args: WriteFileArgs
  result: unknown
  transportStatus: string
}) {
  const t = useTranslations('chat.toolCall.file')
  const statusType = useToolStatusType(transportStatus, result)
  const filePath = args?.file_path ?? args?.path
  const filename = extractFilename(filePath)
  const permissionDenied = isFilesystemPermissionDenied(result) || isWriteFileUnavailable(result)

  return (
    <FileToolPill
      icon={FilePlusIcon}
      operation="write"
      filePath={filePath}
      status={permissionDenied ? 'error' : pillStatusFromAssistantUi(statusType)}
    >
      {permissionDenied ? (
        <p
          className="moldy-status-surface moldy-status-warn p-2 text-xs"
          data-testid="filesystem-write-denied"
        >
          {t('permissionDenied')}
        </p>
      ) : args?.content ? (
        <CodeBlock code={args.content} filename={filename} />
      ) : null}
    </FileToolPill>
  )
}

export function EditFileToolUI(props: ToolCallMessagePartProps<EditFileArgs, unknown>) {
  const { args, result, status } = props
  return (
    <EditFileToolView
      args={args}
      result={result}
      transportStatus={toolCallFailed(props) ? 'error' : status.type}
    />
  )
}

function EditFileToolView({
  args,
  result,
  transportStatus,
}: {
  args: EditFileArgs
  result: unknown
  transportStatus: string
}) {
  const t = useTranslations('chat.toolCall.file')
  const statusType = useToolStatusType(transportStatus, result)
  const filePath = args?.file_path ?? args?.path
  const filename = extractFilename(filePath)
  const oldString = args?.old_string
  const newString = args?.new_string
  const permissionDenied = isFilesystemPermissionDenied(result)

  return (
    <FileToolPill
      icon={FileEditIcon}
      operation="edit"
      filePath={filePath}
      status={permissionDenied ? 'error' : pillStatusFromAssistantUi(statusType)}
    >
      {permissionDenied ? (
        <p
          className="moldy-status-surface moldy-status-warn p-2 text-xs"
          data-testid="filesystem-edit-denied"
        >
          {t('permissionDenied')}
        </p>
      ) : typeof oldString === 'string' && typeof newString === 'string' ? (
        <DiffBlock oldStr={oldString} newStr={newString} filename={filename} />
      ) : null}
    </FileToolPill>
  )
}
