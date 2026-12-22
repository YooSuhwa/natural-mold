'use client'

import type { ComponentProps, ReactNode } from 'react'

import { Dialog, DialogContent, DialogTitle, DialogDescription } from '@/components/ui/dialog'
import { DIALOG_SIZE, DIALOG_HEIGHT, type DialogSize, type DialogHeight } from '@/lib/design-tokens'
import { cn } from '@/lib/utils'

interface DialogShellProps {
  handle?: ComponentProps<typeof Dialog>['handle']
  initialFocus?: ComponentProps<typeof DialogContent>['initialFocus']
  finalFocus?: ComponentProps<typeof DialogContent>['finalFocus']
  open: boolean
  onOpenChange: (open: boolean) => void
  size?: DialogSize
  height?: DialogHeight
  className?: string
  children: ReactNode
}

function Root({
  handle,
  initialFocus,
  finalFocus,
  open,
  onOpenChange,
  size = 'md',
  height = 'fixed',
  className,
  children,
}: DialogShellProps) {
  return (
    <Dialog handle={handle} open={open} onOpenChange={onOpenChange}>
      <DialogContent
        initialFocus={initialFocus}
        finalFocus={finalFocus}
        className={cn(
          'moldy-dialog-shell flex min-w-0 max-w-[calc(100%-2rem)] flex-col gap-0 overflow-hidden p-0 sm:max-w-[calc(100%-2rem)]',
          DIALOG_SIZE[size],
          DIALOG_HEIGHT[height],
          className,
        )}
      >
        {children}
      </DialogContent>
    </Dialog>
  )
}

interface HeaderProps {
  icon?: ReactNode
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
  className?: string
  srOnly?: boolean
}

function Header({ icon, title, description, actions, className, srOnly }: HeaderProps) {
  if (srOnly) {
    return (
      <div className="sr-only">
        <DialogTitle>{title}</DialogTitle>
        {description ? <DialogDescription>{description}</DialogDescription> : null}
      </div>
    )
  }
  return (
    <div
      className={cn(' flex items-start gap-4 border-b border-border/60 py-5 pl-6 pr-12', className)}
    >
      {icon ? (
        <div className=" flex size-10 shrink-0 items-center justify-center rounded-lg bg-primary-strong/15 text-primary-strong-text">
          {icon}
        </div>
      ) : null}
      <div className="min-w-0 flex-1">
        <DialogTitle className="text-base font-semibold text-foreground">{title}</DialogTitle>
        {description ? (
          <DialogDescription className="mt-1 break-keep text-pretty text-sm text-muted-foreground">
            {description}
          </DialogDescription>
        ) : null}
      </div>
      {actions ? <div className="ml-auto flex shrink-0 items-center gap-2">{actions}</div> : null}
    </div>
  )
}

interface BodyProps {
  className?: string
  children: ReactNode
}

function Body({ className, children }: BodyProps) {
  return (
    <div
      className={cn(
        'moldy-dialog-body min-h-0 min-w-0 flex-1 space-y-6 overflow-x-hidden overflow-y-auto px-4 py-5 sm:px-6 [&_label]:text-xs [&_label]:font-medium [&_label]:text-muted-foreground',
        className,
      )}
    >
      {children}
    </div>
  )
}

interface FooterProps {
  className?: string
  children: ReactNode
}

function Footer({ className, children }: FooterProps) {
  return (
    <div
      className={cn(
        ' flex shrink-0 items-center justify-end gap-2 border-t border-border/60 bg-muted/30 px-6 py-4',
        className,
      )}
    >
      {children}
    </div>
  )
}

interface SidebarProps {
  className?: string
  children: ReactNode
}

function Sidebar({ className, children }: SidebarProps) {
  return (
    <aside
      className={cn(
        ' w-64 shrink-0 overflow-y-auto border-r border-border/60 bg-muted/30 px-4 py-5',
        className,
      )}
    >
      {children}
    </aside>
  )
}

interface SplitProps {
  className?: string
  children: ReactNode
}

function Split({ className, children }: SplitProps) {
  return <div className={cn('flex flex-1 overflow-hidden', className)}>{children}</div>
}

export const DialogShell = Object.assign(Root, {
  Header,
  Body,
  Footer,
  Sidebar,
  Split,
})
