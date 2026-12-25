'use client'
import buildStyle from '@/components/chat/builder.module.css'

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
import { SendIcon } from 'lucide-react'
import { useAtomValue } from 'jotai'

import { buildMarkdownComponents } from './markdown-components'
import { CHAT_FINAL_REMARK_PLUGINS } from './markdown-final-plugins'
import { ToolFallbackPanel } from './tool-ui/generic-tool-ui'
import { useToolStatusType } from './tool-ui/tool-status'
import { ToolGroupContainer } from './tool-ui/tool-group-container'
import {
  groupAssistantParts,
  isGroupToolNode,
  groupToolName,
  type GroupedRenderInfo,
} from '@/lib/chat/group-assistant-parts'
import { parsePhaseNarration, type PhaseSegment } from './builder-phase-parser'
import { SystemEventChip } from './system-event-chip'
import { AnswerFirstNotice } from './answer-first-notice'
import { ImeSafeComposerInput } from './ime-safe-composer-input'
import {
  BuilderAssistantName,
  BuilderAssistantSubtitle,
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

const MASCOT_SRC = '/moldy-login/idle.webp'

export function BuilderUserMessage({
  metaRow,
  messageId,
  wireId,
}: {
  metaRow: React.ReactNode
  messageId?: string
  wireId?: string
}) {
  return (
    <div
      className="group relative flex justify-end"
      data-moldy-message-id={messageId}
      data-moldy-wire-message-id={wireId !== messageId ? wireId : undefined}
      data-moldy-message-role="user"
      tabIndex={-1}
    >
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
        <MessageEditComposerRoot className={buildStyle.editComposer}>
          <MessageEditComposerInput className={buildStyle.editInput} autoFocus />
          <div className="flex items-center justify-end gap-1">
            <button
              type="button"
              disabled={!canCancel}
              onClick={cancel}
              className={`${buildStyle.button} ${buildStyle.buttonGhost} h-7 px-2 disabled:pointer-events-none disabled:opacity-50`}
            >
              {t('editCancel')}
            </button>
            <button
              type="submit"
              disabled={!canSend}
              className={`${buildStyle.button} ${buildStyle.buttonPrimary} h-7 px-2 disabled:pointer-events-none disabled:opacity-50`}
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
  const statusType = useToolStatusType(props.status.type, props.result)
  const resolved =
    statusType === 'running'
      ? ('running' as const)
      : statusType === 'complete' || statusType === 'unconfirmed'
        ? statusType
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
      <Image src={MASCOT_SRC} alt="" width={38} height={38} className="shrink-0" />
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex items-baseline gap-1.5">
          <BuilderAssistantName>{t('builderAgentName')}</BuilderAssistantName>
          {resolvedAgentSubtitle && resolvedAgentSubtitle !== t('builderAgentName') && (
            <BuilderAssistantSubtitle>{resolvedAgentSubtitle}</BuilderAssistantSubtitle>
          )}
        </div>
        {children}
        {metaRow}
      </div>
    </div>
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
      className={buildStyle.stop}
    >
      <span aria-hidden className={buildStyle.stopMark} />
      {tMsg('stop')}
    </button>
  )
}

function BuilderSendButton() {
  const t = useTranslations('chat.input')
  return (
    <ComposerPrimitive.Send
      className={`${buildStyle.send} disabled:cursor-not-allowed disabled:opacity-50`}
      aria-label={t('sendButton')}
    >
      <SendIcon className="size-3.5" />
    </ComposerPrimitive.Send>
  )
}

export function BuilderComposer({ modelLabel }: { modelLabel?: string }) {
  const t = useTranslations('chat.input')
  return (
    <div className={buildStyle.composerShell}>
      <div className={`${buildStyle.composerInner} mx-auto`}>
        <ComposerPrimitive.Root className={`${buildStyle.composerRoot} group`}>
          <AnswerFirstNotice />
          <ImeSafeComposerInput
            autoFocus
            placeholder={t('placeholder')}
            submitMode="enter"
            className={buildStyle.composerInput}
            rows={2}
          />
          <div className={`${buildStyle.composerToolbar} flex items-center justify-between`}>
            <div className="flex items-center gap-1">
              {modelLabel && <span className={buildStyle.modelLabel}>{modelLabel}</span>}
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
