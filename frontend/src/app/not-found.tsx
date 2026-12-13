import Link from 'next/link'
import { getTranslations } from 'next-intl/server'
import { Button } from '@/components/ui/button'

export default async function NotFound() {
  const t = await getTranslations('common.missingPage')
  return (
    <section className="m-auto flex max-w-lg flex-col items-center gap-4 px-6 py-12 text-center">
      <span className="text-sm text-muted-foreground">404</span>
      <h1 className="text-2xl font-semibold">{t('title')}</h1>
      <p className="text-muted-foreground">{t('description')}</p>
      <Button render={<Link href="/" />}>{t('home')}</Button>
    </section>
  )
}
