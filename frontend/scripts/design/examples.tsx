'use client'

// Layout examples. Provide localized labels and authorized actions from the caller.
import type { ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { ResourcePage } from '@/components/shared/resource-layout'
import { SearchFilterBar } from '@/components/shared/search-filter-bar'
import { PageHeader } from '@/components/shared/page-header'
import { PageShell } from '@/components/shared/page-shell'
import { EmptyState } from '@/components/shared/empty-state'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { FormFieldShell } from '@/components/shared/form-field-shell'

type Empty = { title: string; description: string; action?: ReactNode }
type Content =
  | { state: 'pending'; message: string }
  | { state: 'error'; error: unknown; retry: () => void }
  | { state: 'forbidden' | 'first-use' | 'no-results'; copy: Empty }
  | { state: 'ready'; view: ReactNode }

function Body({ content }: { content: Content }) {
  if (content.state === 'pending')
    return (
      <p role="status" aria-busy="true">
        {content.message}
      </p>
    )
  if (content.state === 'error')
    return <ApiErrorState error={content.error} onRetry={content.retry} />
  if (content.state === 'ready') return <>{content.view}</>
  return <EmptyState kind={content.state} {...content.copy} />
}

// list
export function ListExample(p: {
  title: string
  create?: ReactNode
  content: Content
  query: string
  change: (s: string) => void
  searchLabel: string
  filters: ReactNode
  reset: () => void
  resetLabel: string
  hasFilter: boolean
}) {
  if (p.content.state === 'forbidden')
    return (
      <ResourcePage title={p.title}>
        <Body content={p.content} />
      </ResourcePage>
    )
  const first = p.content.state === 'first-use'
  const showFilters = !first && (p.hasFilter || p.content.state === 'ready')
  return (
    <ResourcePage title={p.title} action={first ? undefined : p.create}>
      {showFilters && (
        <SearchFilterBar
          value={p.query}
          onValueChange={p.change}
          searchLabel={p.searchLabel}
          filters={p.filters}
          onReset={p.hasFilter && p.content.state !== 'no-results' ? p.reset : undefined}
          resetLabel={p.resetLabel}
        />
      )}
      <Body content={p.content} />
    </ResourcePage>
  )
}

// settings
export function SettingsExample(p: {
  title: string
  section: string
  label: string
  name: string
  setName: (s: string) => void
  editable: boolean
  pending: boolean
  savedName: string
  error?: string
  save: () => void
  saveLabel: string
  policyLabel: string
  share: boolean
  setShare: (b: boolean) => void
  policyActions: ReactNode
  policyTitle: string
}) {
  const locked = !p.editable || p.pending
  return (
    <>
      <PageHeader title={p.title} />
      <SettingsSectionCard title={p.section}>
        <FormFieldShell id="org-name" label={p.label} error={p.error}>
          <Input
            id="org-name"
            value={p.name}
            disabled={locked}
            maxLength={200}
            aria-invalid={!!p.error}
            aria-describedby={p.error ? 'org-name-error' : undefined}
            onChange={(e) => p.setName(e.currentTarget.value)}
          />
        </FormFieldShell>
        {p.editable && (
          <Button
            variant="outline"
            type="button"
            onClick={p.save}
            disabled={locked || !p.name.trim() || p.name.trim() === p.savedName}
          >
            {p.saveLabel}
          </Button>
        )}
      </SettingsSectionCard>
      <SettingsSectionCard title={p.policyTitle}>
        <FormFieldShell id="policy-share" layout="inline" label={p.policyLabel}>
          <Switch
            id="policy-share"
            disabled={locked}
            checked={p.share}
            onCheckedChange={p.setShare}
          />
        </FormFieldShell>
        {p.editable && p.policyActions}
      </SettingsSectionCard>
    </>
  )
}

// editor
export function EditorExample(p: {
  title: string
  save: ReactNode
  tabs: ReactNode
  toolbar: ReactNode
  selectedPanel: ReactNode
  status: string
}) {
  return (
    <PageShell title={p.title} action={p.save}>
      {p.tabs}
      {p.toolbar}
      {p.selectedPanel}
      <p role="status">{p.status}</p>
    </PageShell>
  )
}

// chat
export function ChatExample(p: {
  title: string
  progress: string
  thread: ReactNode
  composer: ReactNode
  side: ReactNode
}) {
  return (
    <>
      <PageHeader title={p.title} />
      <p role="status" aria-atomic="true">
        {p.progress}
      </p>
      {p.thread}
      {p.composer}
      {p.side}
    </>
  )
}

// wizard
export function WizardExample(p: {
  title: string
  stepLabel: string
  currentStep: ReactNode
  back: ReactNode
  next: ReactNode
}) {
  return (
    <PageShell title={p.title} description={p.stepLabel}>
      {p.currentStep}
      {p.back}
      {p.next}
    </PageShell>
  )
}

// state
export function StateExample(p: { title: string; content: Content }) {
  return (
    <PageShell title={p.title}>
      <Body content={p.content} />
    </PageShell>
  )
}
