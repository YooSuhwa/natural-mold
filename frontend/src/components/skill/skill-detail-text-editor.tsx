'use client'

import { useState } from 'react'
import { Loader2, Save } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useSkillContent, useUpdateSkillContent } from '@/lib/hooks/use-skills'

import type { SkillDetailTabRender } from './skill-detail-tab-shell'

export function TextSkillEditor({
  children,
  skillId,
}: {
  readonly children: SkillDetailTabRender
  readonly skillId: string
}) {
  const t = useTranslations('skill.detailDialog')
  const { data: textContent } = useSkillContent(skillId, true)
  const update = useUpdateSkillContent()
  const [editor, setEditor] = useState('')
  const [seeded, setSeeded] = useState<string | undefined>(undefined)

  if (textContent?.content !== undefined && textContent.content !== seeded) {
    const previousSeed = seeded
    setSeeded(textContent.content)
    if (previousSeed === undefined || editor === previousSeed) {
      setEditor(textContent.content)
    }
  }

  async function handleSave() {
    try {
      await update.mutateAsync({ id: skillId, data: { content: editor } })
      toast.success(t('saved'))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('saveFailed'))
    }
  }

  return children({
    body: (
      <>
        <Textarea
          aria-label={t('sourceLabel')}
          value={editor}
          rows={20}
          className="h-full min-h-[400px] font-mono text-xs"
          onChange={(event) => setEditor(event.target.value)}
        />
      </>
    ),
    footer: (
      <>
        <Button onClick={handleSave} disabled={update.isPending}>
          {update.isPending ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Save className="size-4" />
          )}
          {t('save')}
        </Button>
      </>
    ),
  })
}
