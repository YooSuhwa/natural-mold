import { SkillTabPageClient } from '../_components/skill-tab-page-client'

export default async function SkillSourcePage({
  params,
  searchParams,
}: {
  params: Promise<{ skillId: string }>
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const { skillId } = await params
  const query = await searchParams
  const revision = typeof query.revision === 'string' ? query.revision : null
  return <SkillTabPageClient skillId={skillId} tab="source" revisionId={revision} />
}
