import { Suspense } from 'react'
import { Dashboard } from '@/features/analytics/dashboard'

export default async function PerformancePage({
  params,
}: {
  params: Promise<{ agentId: string }>
}) {
  const { agentId } = await params
  return (
    <Suspense>
      <Dashboard agentId={agentId} />
    </Suspense>
  )
}
