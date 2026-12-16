// React can unsubscribe and resubscribe during the same commit (Strict Mode).
// Read TanStack's signal synchronously, then skip dispatch for the discarded subscription.
export async function runSubscribedQuery<T>(
  signal: AbortSignal,
  request: () => Promise<T>,
): Promise<T> {
  await Promise.resolve()
  signal.throwIfAborted()
  return request()
}
