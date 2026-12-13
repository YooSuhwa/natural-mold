'use client'
import { useQuery } from '@tanstack/react-query'
import { apiFetchBinary } from '@/lib/api/client'
import { decodeSource, sha256 } from '@/lib/api/document-session'
import { documentKeys } from '@/lib/api/document-keys'
import type { useWorkingDocument } from './use-working-document'

export function useDocumentDiff(doc: ReturnType<typeof useWorkingDocument>['doc'], open: boolean) {
  const proposal = doc?.proposal
  const converting = proposal?.validation?.operation === 'agent_convert'
  const diff = useQuery({
    queryKey: documentKeys.draft(doc?.id, proposal?.proposal_id),
    gcTime: 0,
    retry: false,
    enabled: open && !!doc && !!proposal,
    queryFn: async ({ signal }) => {
      if (!doc || !proposal) throw Error('Missing proposal')
      const before =
        converting && proposal.validation?.target_format !== 'docx'
          ? null
          : await apiFetchBinary(
              '/api/artifacts/' + doc.id + '/content?full_text=true&version_id=' + doc.version_id,
              signal,
            )
      const after = await apiFetchBinary(proposal.preview_url, signal)
      const bytes = await after.arrayBuffer()
      if ((await sha256(bytes)) !== proposal.digest) throw Error('Unverified revision')
      return {
        before: before
          ? decodeSource(await before.arrayBuffer()).text
          : doc.name + ' v' + doc.version_number,
        after:
          converting && !['csv', 'md'].includes(proposal.validation?.target_format ?? '')
            ? proposal.validation?.filename
            : decodeSource(bytes).text,
      }
    },
  })
  return { proposal, converting, diff }
}
