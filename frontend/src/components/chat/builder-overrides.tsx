'use client'

import { useMemo, type ReactNode } from 'react'
import Image from 'next/image'
import Markdown from 'react-markdown'
import { useTranslations } from 'next-intl'
import {
  AuiIf,
  MessagePrimitive,
  ComposerPrimitive,
  useAui,
  useAuiState,
  useMessagePartText,
  type EnrichedPartState,
} from '@assistant-ui/react'
import { LayoutGridIcon, PaperclipIcon, SendIcon } from 'lucide-react'
import { useAtomValue } from 'jotai'

import { buildMarkdownComponents } from './markdown-components'
import { CHAT_FINAL_REMARK_PLUGINS } from './markdown-final-plugins'
import { ToolFallbackPanel } from './tool-ui/generic-tool-ui'
import { ToolGroupContainer } from './tool-ui/tool-group-container'
import {
  groupAssistantParts,
  isGroupToolNode,
  groupToolName,
  type GroupedRenderInfo,
} from '@/lib/chat/group-assistant-parts'
import { parsePhaseNarration, type PhaseSegment } from './builder-phase-parser'
import { SystemEventChip } from './system-event-chip'
import { ImeSafeComposerInput } from './ime-safe-composer-input'
import {
  BuilderAssistantName,
  BuilderAssistantSubtitle,
  BuilderIconButton,
  BuilderMessageBubble,
  BuilderMessageText,
} from './tool-ui/builder-primitives'
import {
  MessageEditComposerInput,
  MessageEditComposerRoot,
  useMessageEditComposerControls,
} from './message-edit-composer'
import { chatCancelInFlightAtom } from '@/lib/stores/chat-store'
import { reportClientWarning } from '@/lib/logging/client-logger'

const MASCOT_SRC = '/moldy-mascot.webp'

export function BuilderUserMessage({ metaRow }: { metaRow: React.ReactNode }) {
  return (
    <div className="group relative flex justify-end">
      <div className="flex w-full max-w-[72%] flex-col items-end">
        <BuilderMessageBubble>
          <MessagePrimitive.Content />
        </BuilderMessageBubble>
        {metaRow}
      </div>
    </div>
  )
}

export function BuilderUserEditComposer() {
  const t = useTranslations('chat.message')
  const { canCancel, canSend, cancel } = useMessageEditComposerControls()
  return (
    <div className="flex justify-end">
      <div className="flex w-full max-w-[72%] flex-col items-end">
        <MessageEditComposerRoot className="moldy-builder-edit-composer">
          <MessageEditComposerInput className="moldy-builder-edit-input" autoFocus />
          <div className="flex items-center justify-end gap-1">
            <button
              type="button"
              disabled={!canCancel}
              onClick={cancel}
              className="moldy-builder-button moldy-builder-button-ghost h-7 px-2 disabled:pointer-events-none disabled:opacity-50"
            >
              {t('editCancel')}
            </button>
            <button
              type="submit"
              disabled={!canSend}
              className="moldy-builder-button moldy-builder-button-primary h-7 px-2 disabled:pointer-events-none disabled:opacity-50"
            >
              {t('editSave')}
            </button>
          </div>
        </MessageEditComposerRoot>
      </div>
    </div>
  )
}

const MARKDOWN_COMPONENTS_STREAMING = buildMarkdownComponents({ isStreaming: true })
const MARKDOWN_COMPONENTS_FINAL = buildMarkdownComponents({ isStreaming: false })

function BuilderAssistantTextPart() {
  const tPhase = useTranslations('chat.phaseTimeline')
  const part = useMessagePartText()
  const isRunning = useAuiState(
    (s) => (s.message?.status as { type?: string } | undefined)?.type === 'running',
  )
  const text = part?.text ?? ''
  const segments = useMemo<PhaseSegment[]>(() => parsePhaseNarration(text), [text])
  const components = isRunning ? MARKDOWN_COMPONENTS_STREAMING : MARKDOWN_COMPONENTS_FINAL

  if (segments.length === 0) return null

  return (
    <div className="flex flex-col gap-3">
      {segments.map((seg, idx) => {
        if (seg.kind === 'event') {
          const name =
            tPhase(`names.${seg.phaseId}`) || tPhase('phaseNameFallback', { phaseId: seg.phaseId })
          const status =
            seg.transition === 'completed' ? tPhase('completedLabel') : tPhase('startedLabel')
          const label = tPhase('phaseLabel', { phaseId: seg.phaseId, status })
          return (
            <SystemEventChip
              key={`evt-${idx}`}
              kind={seg.transition}
              label={label}
              sublabel={name}
            />
          )
        }
        return (
          <BuilderMessageText key={`txt-${idx}`}>
            <Markdown components={components} remarkPlugins={CHAT_FINAL_REMARK_PLUGINS}>
              {seg.text}
            </Markdown>
          </BuilderMessageText>
        )
      })}
    </div>
  )
}

function BuilderToolFallback(props: {
  toolName: string
  args: Record<string, unknown>
  result?: unknown
  status: { type: string }
}) {
  const resolved =
    props.status.type === 'running'
      ? ('running' as const)
      : props.status.type === 'complete'
        ? ('complete' as const)
        : ('error' as const)
  return (
    <ToolFallbackPanel
      toolName={props.toolName}
      args={props.args}
      result={props.result}
      status={resolved}
    />
  )
}

export function renderBuilderGroupedPart({ part, children }: GroupedRenderInfo): ReactNode {
  if (isGroupToolNode(part)) {
    const running = part.status?.type === 'running'
    if (part.indices.length < 2) {
      return children
    }
    return (
      <ToolGroupContainer
        key={running ? 'running' : 'done'}
        toolName={groupToolName(part)}
        count={part.indices.length}
        running={running}
        indices={part.indices}
      >
        {children}
      </ToolGroupContainer>
    )
  }

  switch (part.type) {
    case 'text':
      return <BuilderAssistantTextPart />
    case 'tool-call': {
      const leaf = part as Extract<EnrichedPartState, { type: 'tool-call' }>
      return (
        leaf.toolUI ?? (
          <BuilderToolFallback
            toolName={leaf.toolName}
            args={leaf.args as Record<string, unknown>}
            result={leaf.result}
            status={leaf.status}
          />
        )
      )
    }
    case 'data':
      return (part as Extract<EnrichedPartState, { type: 'data' }>).dataRendererUI
    case 'indicator':
      return null
    default:
      return null
  }
}

export function BuilderAssistantMessageParts() {
  return (
    <div className="flex flex-col gap-3">
      <MessagePrimitive.GroupedParts groupBy={groupAssistantParts} indicator="never">
        {renderBuilderGroupedPart}
      </MessagePrimitive.GroupedParts>
    </div>
  )
}

export function BuilderAssistantMessage({
  children,
  metaRow,
  agentSubtitle,
}: {
  children: React.ReactNode
  metaRow: React.ReactNode
  agentSubtitle?: string
}) {
  const t = useTranslations('agent.conversational')
  const resolvedAgentSubtitle = agentSubtitle ?? t('builderAgentSubtitle')
  return (
    <div className="group relative flex items-start gap-3">
      <Image
        src={MASCOT_SRC}
        alt={t('builderAgentName')}
        width={38}
        height={38}
        className="shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex items-baseline gap-1.5">
          <BuilderAssistantName>{t('builderAgentName')}</BuilderAssistantName>
          <BuilderAssistantSubtitle>{resolvedAgentSubtitle}</BuilderAssistantSubtitle>
        </div>
        {children}
        {metaRow}
      </div>
    </div>
  )
}

function IconBtn({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <BuilderIconButton aria-label={label} title={label}>
      {children}
    </BuilderIconButton>
  )
}

function BuilderStopButton() {
  const tMsg = useTranslations('chat.message')
  const aui = useAui()
  const isCanceling = useAtomValue(chatCancelInFlightAtom)
  const handleStop = () => {
    if (isCanceling) return
    try {
      aui.thread.cancelRun()
    } catch (err) {
      reportClientWarning('BuilderStopButton', 'cancelRun error:', err)
    }
  }
  return (
    <button
      type="button"
      onClick={handleStop}
      disabled={isCanceling}
      aria-label={tMsg('stop')}
      data-moldy-stop-button="true"
      className="moldy-builder-stop"
    >
      <span aria-hidden className="moldy-builder-stop-mark" />
      {tMsg('stop')}
    </button>
  )
}

function BuilderSendButton() {
  const t = useTranslations('chat.input')
  return (
    <ComposerPrimitive.Send
      className="moldy-builder-send disabled:cursor-not-allowed"
      aria-label={t('sendButton')}
    >
      <SendIcon className="size-3.5" />
    </ComposerPrimitive.Send>
  )
}

export function BuilderComposer({ modelLabel }: { modelLabel?: string }) {
  const t = useTranslations('chat.input')
  return (
    <div className="moldy-builder-composer-shell">
      <div className="moldy-builder-composer-inner mx-auto">
        <ComposerPrimitive.Root className="moldy-builder-composer-root group">
          <ImeSafeComposerInput
            autoFocus
            placeholder={t('placeholder')}
            submitMode="enter"
            className="moldy-builder-composer-input"
            rows={2}
          />
          <div className="moldy-builder-composer-toolbar flex items-center justify-between">
            <div className="flex items-center gap-1">
              <IconBtn label={t('attachComingSoon')}>
                <PaperclipIcon className="size-4" />
              </IconBtn>
              <IconBtn label={t('templateComingSoon')}>
                <LayoutGridIcon className="size-4" />
              </IconBtn>
              <span aria-hidden className="moldy-builder-composer-divider" />
              {modelLabel && <span className="moldy-builder-model-label">{modelLabel}</span>}
            </div>
            <AuiIf condition={(s) => !s.thread.isRunning}>
              <BuilderSendButton />
            </AuiIf>
            <AuiIf condition={(s) => s.thread.isRunning}>
              <BuilderStopButton />
            </AuiIf>
          </div>
        </ComposerPrimitive.Root>
      </div>
    </div>
  )
}
