'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Play, Loader2 } from 'lucide-react'

import { ConnectionRequiredCard } from '@/components/chat/connection/connection-required-card'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import {
  connectionRequirementsOf,
  parseConnectionDetails,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'
import { useRunTool } from '@/lib/hooks/use-tools'

interface ToolRunPanelProps {
  toolId: string
}

export function ToolRunPanel({ toolId }: ToolRunPanelProps) {
  const t = useTranslations('tool.runPanel')
  const [argsText, setArgsText] = useState('{}')
  const [result, setResult] = useState<string | null>(null)
  const [connection, setConnection] = useState<readonly ConnectionRequirement[]>([])
  const run = useRunTool()

  async function handleRun() {
    let parsed: Record<string, unknown> = {}
    try {
      const raw = argsText.trim()
      parsed = raw ? JSON.parse(raw) : {}
    } catch {
      toast.error(t('invalidJson'))
      return
    }
    setConnection([])
    try {
      const out = await run.mutateAsync({ id: toolId, runtime_args: parsed })
      setResult(JSON.stringify(out, null, 2))
      const needs = parseConnectionDetails(out)
      setConnection(needs)
      if (out.success) {
        toast.success(t('ranIn', { duration: out.duration_ms }))
      } else if (needs.length === 0) {
        toast.error(out.error ?? t('failed'))
      }
    } catch (e) {
      const needs = connectionRequirementsOf(e)
      setConnection(needs)
      if (needs.length === 0) toast.error(e instanceof Error ? e.message : t('failed'))
    }
  }

  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <label htmlFor="tool-args" className="text-xs font-medium">
          {t('runtimeArgs')}
        </label>
        <Textarea
          id="tool-args"
          value={argsText}
          rows={5}
          className="font-mono text-xs"
          onChange={(e) => setArgsText(e.target.value)}
        />
      </div>
      <Button size="sm" onClick={handleRun} disabled={run.isPending}>
        {run.isPending ? <Loader2 className="size-4 animate-spin" /> : <Play className="size-4" />}
        {t('run')}
      </Button>
      {connection.length > 0 && (
        <ConnectionRequiredCard requirements={connection} surface="noContinue" agentId={null} />
      )}
      {result && (
        <pre className="max-h-64 overflow-auto rounded border bg-muted/40 p-2 font-mono text-xs">
          {result}
        </pre>
      )}
    </div>
  )
}
