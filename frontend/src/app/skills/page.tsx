import { redirect } from 'next/navigation'

import { SkillsPageClient } from './_components/skills-page-client'
import { legacyDetailTabToStudioTab } from './_lib/skill-studio-tabs'

export default async function SkillsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const params = await searchParams
  const detailId = typeof params.detailId === 'string' ? params.detailId : null
  if (detailId && SAFE_DETAIL_ID.test(detailId)) {
    const tab = typeof params.tab === 'string' ? params.tab : null
    redirect(`/skills/${encodeURIComponent(detailId)}/${legacyDetailTabToStudioTab(tab)}`)
  }
  return <SkillsPageClient />
}

const SAFE_DETAIL_ID = /^(?!\.{1,2}$)[A-Za-z0-9._-]+$/
