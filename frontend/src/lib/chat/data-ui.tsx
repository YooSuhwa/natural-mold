'use client'

import { useMemo } from 'react'
import { makeAssistantDataUI, type DataMessagePartProps } from '@assistant-ui/react'
import { ReasoningDataUI } from '@/components/chat/tool-ui/reasoning-ui'
import { MOLDY_UI_DATA_PART_NAME, resolveDataUI } from './data-ui-registry'

interface MoldyUIData {
  readonly type?: unknown
  readonly props?: unknown
}

export function DataUIDispatcher({ data }: DataMessagePartProps<MoldyUIData>) {
  const type = typeof data?.type === 'string' ? data.type : null
  const rawProps = data?.props
  const resolved = useMemo(() => (type ? resolveDataUI(type, rawProps) : null), [type, rawProps])
  if (!resolved) return null
  const { Component, props } = resolved
  return <Component {...props} />
}

export const MoldyDataUI = makeAssistantDataUI<MoldyUIData>({
  name: MOLDY_UI_DATA_PART_NAME,
  render: DataUIDispatcher,
})

export const ALL_DATA_UI = [ReasoningDataUI, MoldyDataUI] as const
