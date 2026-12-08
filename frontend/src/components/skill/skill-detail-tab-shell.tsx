import type { ReactNode } from 'react'

export type SkillDetailTabSlots = {
  readonly body: ReactNode
  readonly bodyClassName?: string
  readonly footer: ReactNode
  readonly overlay?: ReactNode
  readonly sidebar?: ReactNode
  readonly sidebarClassName?: string
}

export type SkillDetailTabRender = (slots: SkillDetailTabSlots) => ReactNode
