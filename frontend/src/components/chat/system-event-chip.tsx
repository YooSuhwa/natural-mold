'use client'

import { ArrowRightIcon, CheckIcon } from 'lucide-react'

export type SystemEventKind = 'completed' | 'started'

export interface SystemEventChipProps {
  label: string
  sublabel?: string
  kind?: SystemEventKind
}

export function SystemEventChip({ label, sublabel, kind = 'completed' }: SystemEventChipProps) {
  const Icon = kind === 'completed' ? CheckIcon : ArrowRightIcon
  return (
    <div role="status" className="moldy-system-event flex justify-center">
      <div className="moldy-system-event-chip">
        <span className="moldy-system-event-icon">
          <Icon className="size-2.5" strokeWidth={3.5} />
        </span>
        <span>{label}</span>
        {sublabel && <span className="moldy-system-event-subtle">· {sublabel}</span>}
      </div>
    </div>
  )
}
