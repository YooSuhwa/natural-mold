'use client'
import buildStyle from '@/components/chat/builder.module.css'

import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode, TextareaHTMLAttributes } from 'react'

import { cn } from '@/lib/utils'

type BuilderButtonTone = 'primary' | 'secondary' | 'ghost'

function BuilderHeaderIcon({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.headerIcon, className)}>{children}</span>
}

function BuilderRowIcon({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.rowIcon, className)}>{children}</span>
}

function BuilderTitle({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.title, className)}>{children}</span>
}

function BuilderMessageText({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn(buildStyle.message, className)}>{children}</div>
}

function BuilderMessageBubble({
  children,
  className,
}: {
  children: ReactNode
  className?: string
}) {
  return <div className={cn(buildStyle.messageBubble, className)}>{children}</div>
}

function BuilderAssistantName({
  children,
  className,
}: {
  children: ReactNode
  className?: string
}) {
  return <span className={cn(buildStyle.name, className)}>{children}</span>
}

function BuilderAssistantSubtitle({
  children,
  className,
}: {
  children: ReactNode
  className?: string
}) {
  return <span className={cn(buildStyle.subtitle, className)}>{children}</span>
}

function BuilderMuted({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.muted, className)}>{children}</span>
}

function BuilderPhaseLabel({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.phaseLabel, className)}>{children}</span>
}

function BuilderBody({
  children,
  loose = false,
  className,
}: {
  children: ReactNode
  loose?: boolean
  className?: string
}) {
  return (
    <div className={cn(loose ? buildStyle.bodyLoose : buildStyle.body, className)}>{children}</div>
  )
}

function BuilderSummary({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn(buildStyle.summary, className)}>{children}</div>
}

function BuilderRow({ children, className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={cn(buildStyle.row, className)} {...props}>
      {children}
    </div>
  )
}

function BuilderPill({
  children,
  tone = 'default',
  className,
}: {
  children: ReactNode
  tone?: 'default' | 'primary'
  className?: string
}) {
  return (
    <span
      className={cn(buildStyle.pill, className)}
      data-tone={tone === 'primary' ? 'primary' : undefined}
    >
      {children}
    </span>
  )
}

function BuilderTag({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn(buildStyle.tag, className)}>{children}</span>
}

function BuilderPath({ children, className }: { children: ReactNode; className?: string }) {
  return <code className={cn(`${buildStyle.path} font-mono`, className)}>{children}</code>
}

function BuilderActionRow({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn(buildStyle.actionRow, className)}>{children}</div>
}

function BuilderFeedbackWrap({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn(buildStyle.feedbackWrap, className)}>{children}</div>
}

function BuilderTextarea({ className, ...props }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cn(buildStyle.textarea, className)} {...props} />
}

function BuilderEditComposer({ children, className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={cn(buildStyle.editComposer, className)} {...props}>
      {children}
    </div>
  )
}

function BuilderIconButton({
  className,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" className={cn(buildStyle.iconButton, className)} {...props}>
      {children}
    </button>
  )
}

function BuilderButton({
  tone = 'secondary',
  className,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { tone?: BuilderButtonTone }) {
  return (
    <button
      type="button"
      className={cn(
        buildStyle.button,
        tone === 'primary' && buildStyle.buttonPrimary,
        tone === 'secondary' && buildStyle.buttonSecondary,
        tone === 'ghost' && buildStyle.buttonGhost,
        className,
      )}
      {...props}
    >
      {children}
    </button>
  )
}

export {
  BuilderActionRow,
  BuilderAssistantName,
  BuilderAssistantSubtitle,
  BuilderBody,
  BuilderButton,
  BuilderEditComposer,
  BuilderFeedbackWrap,
  BuilderHeaderIcon,
  BuilderIconButton,
  BuilderMessageBubble,
  BuilderMessageText,
  BuilderMuted,
  BuilderPath,
  BuilderPhaseLabel,
  BuilderPill,
  BuilderRow,
  BuilderRowIcon,
  BuilderSummary,
  BuilderTag,
  BuilderTextarea,
  BuilderTitle,
}
