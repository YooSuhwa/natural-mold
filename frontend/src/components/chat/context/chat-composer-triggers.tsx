'use client'

import type { PickerOptions } from './choice-sheet'
import { useInlineChoices, type Suggestions } from './inline-choices'
import { ComposerPrimitive, useAui, useAuiState } from '@assistant-ui/react'
import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { ChatCommandPopover } from '@/components/chat/commands/chat-command-popover'
import { useComposerPopoverHost } from '@/components/chat/composer-column'
import triggerStyles from '@/components/chat/context/chat-composer-triggers.module.css'
import { ResourceContextPopover } from '@/components/chat/context/resource-context-popover'
import type { ChatCommandDefinition } from '@/lib/chat/commands/chat-command-types'
import type {
  ResourceContextCandidate,
  ResourceContextKind,
  ResourceContextReference,
} from '@/lib/chat/context/resource-context'

type Inline = {
  addHost?: HTMLElement | null
  selections?: { attachments: ReactNode; references: ReactNode }
  picker?: PickerOptions
  scope: string
  input: React.RefObject<HTMLTextAreaElement | null>
}
export function ChatComposerTriggers(
  props: React.ComponentProps<typeof Triggers> & { inline?: Inline },
) {
  if (props.inline) return <MainTriggers {...props} inline={props.inline} />
  return <Triggers {...props} />
}

function MainTriggers({
  inline,
  ...props
}: React.ComponentProps<typeof Triggers> & { inline: Inline }) {
  const aui = useAui()
  const text = useAuiState((s) => s.composer.text)
  const choices = useInlineChoices({
    ...inline,
    text,
    shared: true,
    picker: {
      ...inline.picker,
      candidates: props.resourceCandidates,
      addReference: props.onResourceSelect,
    },
    suppressTriggers: props.suppressTriggers,
    resources: props.selectedResourceCount,
    write: (value) => aui.composer.setText(value),
    onRefs: (refs) => {
      const custom = { ...aui.composer.getState().runConfig.custom }
      if (!refs && !custom.moldy_refs) return
      if (refs) custom.moldy_refs = refs
      else delete custom.moldy_refs
      aui.composer.setRunConfig({ custom })
    },
  })
  return (
    <Triggers
      {...props}
      selectedResourceCount={choices.count}
      suggestions={choices.count < 8 ? choices.suggestions : undefined}
    >
      {choices.add && inline.addHost && createPortal(choices.add, inline.addHost)}
      {inline.selections ? (
        <div data-main-selections>
          {inline.selections.attachments}
          {choices.panel}
          {inline.selections.references}
        </div>
      ) : (
        choices.panel
      )}
      {props.children}
    </Triggers>
  )
}

function Triggers({
  suppressTriggers,
  suggestions,
  children,
  commands,
  commandAriaLabel,
  resourceCandidates,
  selectedResourceCount,
  resourceCategoryLabels,
  resourceAriaLabel,
  resourceLimitReason,
  onResourceSelect,
}: {
  readonly suppressTriggers?: boolean
  readonly suggestions?: Suggestions
  readonly children: ReactNode
  readonly commands: readonly ChatCommandDefinition[]
  readonly commandAriaLabel: string
  readonly resourceCandidates: readonly ResourceContextCandidate[]
  readonly selectedResourceCount: number
  readonly resourceCategoryLabels: Readonly<Record<ResourceContextKind, string>>
  readonly resourceAriaLabel: string
  readonly resourceLimitReason: string
  readonly onResourceSelect: (reference: ResourceContextReference) => void
}) {
  const host = useComposerPopoverHost()
  const anchor = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const from = anchor.current
    const to = layer.current
    if (!host || !from || !to) return
    let frame = 0
    const place = () => {
      cancelAnimationFrame(frame)
      if (!to.firstElementChild) return
      const target = from.getBoundingClientRect()
      const origin = host.getBoundingClientRect()
      to.style.top = `${target.top - origin.top}px`
      to.style.left = `${target.left - origin.left}px`
      to.style.width = `${target.width}px`
      frame = requestAnimationFrame(place)
    }
    const opened = new MutationObserver(place)
    opened.observe(to, { childList: true })
    place()
    return () => {
      opened.disconnect()
      cancelAnimationFrame(frame)
    }
  }, [host])
  const popovers = suppressTriggers ? null : (
    <>
      <ChatCommandPopover
        suggestions={suggestions}
        commands={commands}
        ariaLabel={commandAriaLabel}
      />
      <ResourceContextPopover
        suggestions={suggestions}
        candidates={resourceCandidates}
        selectedCount={selectedResourceCount}
        categoryLabels={resourceCategoryLabels}
        ariaLabel={resourceAriaLabel}
        limitReason={resourceLimitReason}
        onSelect={onResourceSelect}
      />
    </>
  )
  return (
    <ComposerPrimitive.Unstable_TriggerPopoverRoot>
      {host
        ? createPortal(
            <div ref={layer} className={triggerStyles.popoverLayer}>
              {popovers}
            </div>,
            host,
          )
        : popovers}
      <div ref={anchor}>{children}</div>
    </ComposerPrimitive.Unstable_TriggerPopoverRoot>
  )
}
