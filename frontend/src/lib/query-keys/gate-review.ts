export const gateReviewKeys = {
  all: (userId: string, conversationId: string) => ['gate-review', userId, conversationId] as const,
  list: (userId: string, conversationId: string, refreshKey: string | null) =>
    [...gateReviewKeys.all(userId, conversationId), refreshKey] as const,
}
