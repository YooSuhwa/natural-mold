import { useQuery } from '@tanstack/react-query'
import { useSession } from '@/lib/auth/session'
import { conversationsApi } from '@/lib/api/conversations'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { redactSensitiveText } from '@/lib/chat/sensitive-display'

export function useVerifiedConversationTitle(id: string) {
  const session = useSession()
  const owner = session.isSuccess ? session.data?.id : undefined
  const scope = currentOrgScope()
  const title = useQuery({
    queryKey: conversationQueryKeys.verifiedTitle(id, owner, scope.generation),
    enabled: !!owner,
    retry: false,
    gcTime: 0,
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    queryFn: async () => {
      const row = await conversationsApi.get(id)
      const value = row.title?.trim()
      return row.id === id && value && value !== 'Untitled conversation' && isOrgScopeCurrent(scope)
        ? redactSensitiveText(value)
        : null
    },
  })
  if (
    !owner ||
    !title.isFetchedAfterMount ||
    title.isFetching ||
    !title.isSuccess ||
    !title.data ||
    !isOrgScopeCurrent(scope)
  )
    return null
  return title.data
}
