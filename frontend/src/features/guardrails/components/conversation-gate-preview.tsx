import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { usePreviewConversationGate } from '@/lib/hooks/use-guardrails'
import type { ConversationGatePreferences } from '@/lib/types/guardrails'
import { useGuardrailErrorMessage } from '../lib/labels'

const PREVIEW_PATHS = ['web_ingress', 'web_output', 'slack_dm', 'slack_channel'] as const

export function ConversationGatePreviewPanel({
  tenantId,
  draft,
}: {
  tenantId: string
  draft: ConversationGatePreferences
}) {
  const t = useTranslations('guardrails.conversationGate')
  const errorMessage = useGuardrailErrorMessage()
  const preview = usePreviewConversationGate(tenantId)
  const current = preview.variables === draft
  const result = current && preview.data
  return (
    <div className="space-y-2">
      <Button variant="outline" disabled={preview.isPending} onClick={() => preview.mutate(draft)}>
        {t('preview.run')}
      </Button>
      {current && preview.isError && (
        <p role="alert" className="text-sm text-status-danger">
          {errorMessage(preview.error)}
        </p>
      )}
      {result && (
        <>
          <p className="text-sm">
            <span className="font-medium">{t('preview.sample')}</span> {result.sample}
          </p>
          <Table>
            <TableCaption>{t('preview.results')}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{t('preview.path')}</TableHead>
                <TableHead scope="col">{t('preview.before')}</TableHead>
                <TableHead scope="col">{t('preview.after')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {PREVIEW_PATHS.map((path) => (
                <TableRow key={path}>
                  <TableHead scope="row" className="whitespace-normal">
                    {t(`surface.${path}`)}
                  </TableHead>
                  {(['before', 'after'] as const).map((side) => {
                    const value = result.paths[path][side]
                    return (
                      <TableCell key={side} className="whitespace-normal align-top">
                        <p>{t(`preview.decision.${value.decision}`)}</p>
                        {value.text !== null && (
                          <p className="break-words text-muted-foreground">{value.text}</p>
                        )}
                      </TableCell>
                    )
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <p className="moldy-ui-caption text-muted-foreground">{t('preview.impact')}</p>
        </>
      )}
    </div>
  )
}
