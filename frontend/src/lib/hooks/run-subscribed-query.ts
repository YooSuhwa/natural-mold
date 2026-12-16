export async function runSubscribedQuery<T>(
  signal: AbortSignal,
  request: () => Promise<T>,
): Promise<T> {
  await Promise.resolve()
  signal.throwIfAborted()
  return request()
}
