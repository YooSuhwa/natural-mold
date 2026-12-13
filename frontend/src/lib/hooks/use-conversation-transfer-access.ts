import { useQuery } from '@tanstack/react-query'
import { conversationsApi } from '@/lib/api/conversations'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'

export function useConversationTransferAccess(id: string, agentId: string) {
  const scope = currentOrgScope()
  const current = useQuery({
    queryKey: conversationQueryKeys.transfer(id, scope.generation),
    queryFn: () => conversationsApi.get(id),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    retry: false,
  })
  return current.isSuccess &&
    current.isFetchedAfterMount &&
    !current.isFetching &&
    isOrgScopeCurrent(scope) &&
    current.data?.id === id &&
    current.data.agent_id === agentId
    ? current.data
    : null
}
