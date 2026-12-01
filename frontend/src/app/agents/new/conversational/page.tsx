'use client'

import { use } from 'react'
import { AgUiBuilderPage, type BuilderPageParams } from './ag-ui-builder-page'

export default function ConversationalCreationPage({
  searchParams,
}: {
  searchParams: Promise<BuilderPageParams>
}) {
  return <AgUiBuilderPage params={use(searchParams)} />
}
