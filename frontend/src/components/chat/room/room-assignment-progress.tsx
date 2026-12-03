import { useTranslations } from 'next-intl'
import type { RoomTimelineProgress } from '@/lib/ag-ui/room-types'

export function RoomAssignmentProgress({ progress }: { progress: RoomTimelineProgress }) {
  const t = useTranslations('roomTimeline.detail')
  return (
    <section
      aria-label={t('inProgress')}
      className="space-y-1"
      data-room-progress-id={progress.id}
      data-room-progress-version={progress.version}
    >
      <h3 className="text-sm font-medium">{t('inProgress')}</h3>
      <p data-room-progress-body="" className="whitespace-pre-wrap text-sm wrap-anywhere">
        {progress.text}
      </p>
    </section>
  )
}
