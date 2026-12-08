import { Suspense } from 'react'

import { SkillBuilderIndexClient } from './_components/skill-builder-index-client'

export default function SkillBuilderIndexPage() {
  return (
    <Suspense fallback={null}>
      <SkillBuilderIndexClient />
    </Suspense>
  )
}
