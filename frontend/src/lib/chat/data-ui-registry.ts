import type { ComponentType } from 'react'
import { z } from 'zod'
import { DemoNoteCard } from '@/components/chat/data-ui/demo-note-card'
import { DataTableCard } from '@/components/chat/data-ui/data-table-card'
import { ChartCard } from '@/components/chat/data-ui/chart-card'
import { StatsCard } from '@/components/chat/data-ui/stats-card'
import { TerminalCard } from '@/components/chat/data-ui/terminal-card'

export const MOLDY_UI_DATA_PART_NAME = 'moldy_ui'

interface DataUIEntry<P> {
  readonly props: z.ZodType<P>
  readonly Component: ComponentType<P>
}

function defineDataUI<P>(props: z.ZodType<P>, Component: ComponentType<P>): DataUIEntry<P> {
  return { props, Component }
}

const demoNoteProps = z.object({ text: z.string() })

const dataTableProps = z.object({
  columns: z.array(z.object({ key: z.string(), header: z.string() })),
  rows: z.array(z.record(z.string(), z.unknown())),
  title: z.string().optional(),
  searchable: z.boolean().optional(),
})

const chartProps = z.object({
  chartType: z.enum(['line', 'bar']),
  series: z.array(z.object({ label: z.string(), value: z.number() })),
  title: z.string().optional(),
  xLabel: z.string().optional(),
  yLabel: z.string().optional(),
})

const statsProps = z.object({
  items: z.array(
    z.object({
      label: z.string(),
      value: z.union([z.string(), z.number()]),
      delta: z.number().optional(),
      unit: z.string().optional(),
    }),
  ),
})

const terminalProps = z.object({
  lines: z.union([z.array(z.string()), z.string()]),
  exitCode: z.number().optional(),
  command: z.string().optional(),
})

export const DATA_UI_REGISTRY = {
  demo_note: defineDataUI(demoNoteProps, DemoNoteCard),
  data_table: defineDataUI(dataTableProps, DataTableCard),
  chart: defineDataUI(chartProps, ChartCard),
  stats: defineDataUI(statsProps, StatsCard),
  terminal: defineDataUI(terminalProps, TerminalCard),
}

export interface ResolvedDataUI {
  readonly Component: ComponentType<Record<string, unknown>>
  readonly props: Record<string, unknown>
}

export function resolveDataUI(type: string, rawProps: unknown): ResolvedDataUI | null {
  if (!Object.hasOwn(DATA_UI_REGISTRY, type)) return null
  const entry = (DATA_UI_REGISTRY as Record<string, DataUIEntry<unknown>>)[type]
  if (!entry) return null
  const parsed = entry.props.safeParse(rawProps)
  if (!parsed.success) return null
  return {
    Component: entry.Component as ComponentType<Record<string, unknown>>,
    props: parsed.data as Record<string, unknown>,
  }
}
