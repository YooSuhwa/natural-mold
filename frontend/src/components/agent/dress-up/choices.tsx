'use client'
import dressUp from './dress-up.module.css'

import type { KeyboardEvent, ReactNode } from 'react'
import { CheckIcon } from 'lucide-react'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import { cssVariables } from './css-variables'
import { PartPicture } from './picture'

const SAME_ROW_PX = 4

function neighborInRow(cells: HTMLElement[], from: HTMLElement, below: boolean) {
  const spot = (cell: HTMLElement) => cell.getBoundingClientRect()
  const { top, left } = spot(from)
  const rows = cells.filter((cell) =>
    below ? spot(cell).top > top + SAME_ROW_PX : spot(cell).top < top - SAME_ROW_PX,
  )
  const nearest = below ? rows[0] : rows.at(-1)
  if (!nearest) return undefined
  const line = spot(nearest).top
  const distance = (cell: HTMLElement) => Math.abs(spot(cell).left - left)
  return rows
    .filter((cell) => Math.abs(spot(cell).top - line) < SAME_ROW_PX)
    .sort((a, b) => distance(a) - distance(b))[0]
}

function moveChoice(event: KeyboardEvent<HTMLElement>) {
  const cells = [...event.currentTarget.querySelectorAll<HTMLElement>('[role=radio]')]
  const from = cells.find((cell) => cell === event.target)
  if (!from) return
  const at = cells.indexOf(from)
  const steps: Record<string, () => HTMLElement | undefined> = {
    ArrowRight: () => cells[at + 1],
    ArrowLeft: () => cells[at - 1],
    ArrowDown: () => neighborInRow(cells, from, true),
    ArrowUp: () => neighborInRow(cells, from, false),
    Home: () => cells[0],
    End: () => cells.at(-1),
  }
  const step = steps[event.key]
  if (!step) return
  event.preventDefault()
  const next = step()
  next?.focus()
  next?.click()
}

interface ChoicesProps {
  label: string
  className?: string
  children: ReactNode
}

export function Choices({ label, className, children }: ChoicesProps) {
  return (
    <div
      role="radiogroup"
      tabIndex={-1}
      aria-label={label}
      className={className}
      onKeyDown={moveChoice}
    >
      {children}
    </div>
  )
}

interface ChoiceProps {
  part: DressUpPart | 'tint'
  id: string
  tint: string
  label: string
  selected: boolean
  reachable?: boolean
  onPick: () => void
}

export function Choice({
  part,
  id,
  tint,
  label,
  selected,
  reachable = selected,
  onPick,
}: ChoiceProps) {
  const swatch = part === 'tint'
  return (
    <button
      ref={swatch ? cssVariables({ '--dress-up-swatch': id }) : undefined}
      type="button"
      role="radio"
      aria-checked={selected}
      aria-label={label}
      title={swatch ? label : undefined}
      tabIndex={reachable ? 0 : -1}
      className={swatch ? dressUp.swatch : dressUp.choice}
      onClick={onPick}
    >
      <PartPicture part={part} id={id} tint={tint} />
      {selected ? (
        <span className={dressUp.check} aria-hidden>
          <CheckIcon strokeWidth={3.5} />
        </span>
      ) : null}
      {swatch ? null : <span className={dressUp.choiceName}>{label}</span>}
    </button>
  )
}
