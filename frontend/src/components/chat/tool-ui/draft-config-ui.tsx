'use client'
import buildStyle from '@/components/chat/builder.module.css'

import { useRef, useState } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import {
  BlocksIcon,
  BotIcon,
  CheckIcon,
  FileTextIcon,
  PencilIcon,
  WrenchIcon,
  XIcon,
} from 'lucide-react'
import { resolveImageUrl } from '@/lib/utils'
import {
  BuilderActionRow,
  BuilderBody,
  BuilderButton,
  BuilderFeedbackWrap,
  BuilderHeaderIcon,
  BuilderPill,
  BuilderSummary,
  BuilderTextarea,
  BuilderTitle,
} from './builder-primitives'
import { BuilderPrompt } from './builder-prompt'
import { PhaseCard, PhaseCardFooter, PhaseCardHeader } from './phase-card'
import { useApprovalForm, type BuilderApprovalTarget } from './use-approval-form'

interface DraftConfig {
  name?: string
  name_ko?: string
  description?: string
  system_prompt?: string
  model_name?: string
  tools?: string[]
  middlewares?: string[]
  primary_task_type?: string
  use_cases?: string[]
  image_url?: string | null
}

interface DraftConfigArgs extends BuilderApprovalTarget {
  phase: number
  title?: string
  draft: DraftConfig
  image_url?: string | null
  summary?: string
}

function DraftHeader({ title, variant }: { title: string; variant: 'plain' | 'gradient' }) {
  return (
    <PhaseCardHeader variant={variant}>
      <BuilderHeaderIcon>
        <FileTextIcon className="size-3" />
      </BuilderHeaderIcon>
      <BuilderTitle>{title}</BuilderTitle>
    </PhaseCardHeader>
  )
}

function MintPill({ label, kind }: { label: string; kind: 'tool' | 'middleware' }) {
  return <BuilderPill tone={kind === 'middleware' ? 'primary' : 'default'}>{label}</BuilderPill>
}

function DraftConfigSummary({
  draft,
  image_url,
}: {
  draft: DraftConfig
  image_url?: string | null
}) {
  const t = useTranslations('chat.builderApproval')
  const tools = draft.tools ?? []
  const middlewares = draft.middlewares ?? []
  return (
    <BuilderBody loose className="flex flex-col gap-3">
      <div className="flex items-start gap-3">
        {image_url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={resolveImageUrl(image_url) ?? ''}
            alt=""
            className={`${buildStyle.imageThumb} size-16 shrink-0 rounded-lg object-contain`}
          />
        ) : (
          <div
            className={`flex size-16 shrink-0 items-center justify-center rounded-lg border border-dashed border-[var(--builder-border)] ${buildStyle.colorMutedSoft}`}
          >
            <BotIcon className="size-6" />
          </div>
        )}
        <div className="min-w-0 flex-1">
          <div className={`text-base font-semibold ${buildStyle.colorInk}`}>
            {draft.name_ko?.trim() || draft.name}
          </div>
          {draft.name && draft.name_ko?.trim() && draft.name_ko.trim() !== draft.name.trim() && (
            <div className={`text-xs ${buildStyle.colorMutedSoft}`}>{draft.name}</div>
          )}
          {draft.description && <p className={`${buildStyle.copy} mt-1`}>{draft.description}</p>}
        </div>
      </div>
      {
        <div>
          <div
            className={`mb-1.5 flex items-center gap-1.5 text-xs font-semibold ${buildStyle.colorMuted}`}
          >
            <WrenchIcon className="size-3" />
            {t('draftTools', { count: tools.length })}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {tools.map((tool) => (
              <MintPill key={tool} label={tool} kind="tool" />
            ))}
          </div>
        </div>
      }
      {
        <div>
          <div
            className={`mb-1.5 flex items-center gap-1.5 text-xs font-semibold ${buildStyle.colorMuted}`}
          >
            <BlocksIcon className="size-3" />
            {t('draftMiddlewares', { count: middlewares.length })}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {middlewares.map((mw) => (
              <MintPill key={mw} label={mw} kind="middleware" />
            ))}
          </div>
        </div>
      }
      <dl className="space-y-2 break-words">
        <dt className="font-semibold">{t('draftModel')}</dt>
        <dd>{draft.model_name || t('defaultModel')}</dd>
        <dd className="text-sm text-muted-foreground">{t('draftAvailability')}</dd>
        <dt className="font-semibold">{t('systemPrompt')}</dt>
        <dd>
          {draft.system_prompt ? <BuilderPrompt text={draft.system_prompt} /> : t('emptyPrompt')}
        </dd>
      </dl>
    </BuilderBody>
  )
}

function DraftConfigCardView({ args }: { args: DraftConfigArgs }) {
  const t = useTranslations('chat.builderApproval')
  const draft = args.draft || {}
  const image = args.image_url ?? draft.image_url ?? null
  return (
    <div className="my-3">
      <PhaseCard
        header={<DraftHeader title={args.title || t('draftPreviewTitle')} variant="plain" />}
      >
        <DraftConfigSummary draft={draft} image_url={image} />
      </PhaseCard>
    </div>
  )
}

export function DraftConfigCardToolUI({
  args,
}: ToolCallMessagePartProps<DraftConfigArgs, unknown>) {
  return <DraftConfigCardView args={args} />
}

function FeedbackTextarea({
  value,
  onChange,
  disabled,
}: {
  value: string
  onChange: (v: string) => void
  disabled: boolean
}) {
  const t = useTranslations('chat.builderApproval')
  const composingRef = useRef(false)
  return (
    <BuilderFeedbackWrap>
      <BuilderTextarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onCompositionStart={() => {
          composingRef.current = true
        }}
        onCompositionEnd={() => {
          composingRef.current = false
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && composingRef.current) e.stopPropagation()
        }}
        aria-label={t('writeFeedback')}
        placeholder={t('placeholderWithExample')}
        rows={2}
        disabled={disabled}
      />
    </BuilderFeedbackWrap>
  )
}

function DraftApprovalActions({
  onApprove,
  onRevision,
  disabled,
  feedbackOpen,
  setFeedbackOpen,
}: {
  onApprove: () => void
  onRevision: () => void
  disabled: boolean
  feedbackOpen: boolean
  setFeedbackOpen: (v: boolean) => void
}) {
  const t = useTranslations('chat.builderApproval')
  return (
    <BuilderActionRow>
      <BuilderButton
        tone="ghost"
        onClick={() => setFeedbackOpen(!feedbackOpen)}
        disabled={disabled}
      >
        <PencilIcon className="size-3" />
        {feedbackOpen ? t('closeFeedback') : t('writeFeedback')}
      </BuilderButton>
      <div className="flex items-center gap-2">
        <BuilderButton tone="secondary" onClick={onRevision} disabled={disabled}>
          <XIcon className="size-3" strokeWidth={2.5} />
          {t('requestRevision')}
        </BuilderButton>
        <BuilderButton tone="primary" onClick={onApprove} disabled={disabled} className="px-4">
          <CheckIcon className="size-3" strokeWidth={3} />
          {t('finalApprove')}
        </BuilderButton>
      </div>
    </BuilderActionRow>
  )
}

function DraftApprovalView({
  args,
  status,
}: {
  args: DraftConfigArgs
  status: 'running' | 'complete' | 'incomplete' | 'requires-action'
}) {
  const t = useTranslations('chat.builderApproval')
  const form = useApprovalForm({
    isComplete: status === 'complete',
    target: args,
    approveDisplay: t('finalApproveLabel'),
  })
  const [feedbackOpen, setFeedbackOpen] = useState(false)
  const draft = args.draft || {}
  const image = args.image_url ?? draft.image_url ?? null

  return (
    <div className="my-3">
      <PhaseCard
        header={<DraftHeader title={args.title || t('finalConfirmTitle')} variant="gradient" />}
        footer={
          form.isLocked ? null : (
            <PhaseCardFooter>
              {feedbackOpen && (
                <FeedbackTextarea
                  value={form.revision}
                  onChange={form.setRevision}
                  disabled={form.isLocked}
                />
              )}
              <DraftApprovalActions
                onApprove={form.handleApprove}
                onRevision={form.handleRevision}
                disabled={form.isLocked}
                feedbackOpen={feedbackOpen}
                setFeedbackOpen={setFeedbackOpen}
              />
            </PhaseCardFooter>
          )
        }
      >
        <DraftConfigSummary draft={draft} image_url={image} />
        {!form.isLocked && <BuilderSummary>{t('finalHint')}</BuilderSummary>}
      </PhaseCard>
    </div>
  )
}

export function DraftApprovalToolUI({
  args,
  status,
}: ToolCallMessagePartProps<DraftConfigArgs, unknown>) {
  return <DraftApprovalView args={args} status={status.type} />
}
