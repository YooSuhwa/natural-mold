import { useQuery } from '@tanstack/react-query'
import { triggersApi } from '@/lib/api/triggers'
const previewKey = (zone: string, expression?: string) =>
  ['schedule-preview', zone, expression ?? null] as const

export function useSchedulePreview(zone: string, expression?: string) {
  return useQuery({
    queryKey: previewKey(zone, expression),
    queryFn: () => triggersApi.preview(zone, expression),
    enabled: expression !== '',
    retry: false,
    staleTime: 15000,
    refetchInterval: expression ? 60000 : false,
  })
}
