'use client'

import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useFormatter, useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { apiFetch } from '@/lib/api/client'

const endpoint = '/api/system/account-mail'
const queryKey = ['system', 'account-mail'] as const
type MailSetting = {
  active_from: string | null
  candidate_from: string | null
  test_recipient: string | null
  tested_at: string | null
  status: 'unset' | 'saved' | 'sending' | 'accepted' | 'failed' | 'confirmed' | 'disabled'
}
type MailAction =
  | { action: 'save'; sender: string; apiKey: string }
  | { action: 'activate'; receipt: string }
  | { action: 'test' | 'disable' }

function changeSetting(action: MailAction) {
  switch (action.action) {
    case 'save':
      return apiFetch<MailSetting>(endpoint + '/candidate', {
        method: 'PUT',
        body: JSON.stringify({ sender: action.sender, api_key: action.apiKey }),
      })
    case 'activate':
      return apiFetch<MailSetting>(endpoint + '/activate', {
        method: 'POST',
        body: JSON.stringify({ receipt: action.receipt }),
      })
    case 'disable':
      return apiFetch<MailSetting>(endpoint, { method: 'DELETE' })
    case 'test':
      return apiFetch<MailSetting>(endpoint + '/test', { method: 'POST' })
  }
}

export function AccountMailPanel() {
  const t = useTranslations('systemCredentials.accountMail')
  const { ask, dialog } = useConfirmDialog()
  const format = useFormatter()
  const queryClient = useQueryClient()
  const { data, isError } = useQuery({
    queryKey,
    queryFn: () => apiFetch<MailSetting>(endpoint),
  })
  const [sender, setSender] = useState('')
  const [key, setKey] = useState('')
  const [receipt, setReceipt] = useState('')
  const [error, setError] = useState('')
  const { mutate, isPending } = useMutation({
    mutationFn: changeSetting,
    gcTime: 0,
    onMutate: () => setError(''),
    onSuccess: (setting) => queryClient.setQueryData(queryKey, setting),
    onError: (failure) => {
      setError(failure instanceof Error ? failure.message : t('error'))
      void queryClient.invalidateQueries({ queryKey })
    },
  })

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    mutate({ action: 'save', sender, apiKey: key })
    setKey('')
    setReceipt('')
  }

  function confirmReceipt(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    mutate({ action: 'activate', receipt })
    setReceipt('')
  }

  return (
    <section aria-labelledby="account-mail-title" className="moldy-card grid gap-4 p-4">
      <div>
        <h2 id="account-mail-title" className="font-semibold">
          {t('title')}
        </h2>
        <p className="text-sm text-muted-foreground">{t('description')}</p>
      </div>
      {error || isError ? (
        <p role="alert" className="text-sm text-destructive">
          {error || t('error')}
        </p>
      ) : null}
      {data ? (
        <>
          <div role="status" className="space-y-1 text-sm">
            <p>{data.active_from ? t('active', { from: data.active_from }) : t('inactive')}</p>
            {data.candidate_from ? <p>{t('candidate', { from: data.candidate_from })}</p> : null}
            <p>{t(`status.${data.status}`)}</p>
            {data.tested_at ? (
              <p>
                {t('testedAt', {
                  at: format.dateTime(new Date(data.tested_at), {
                    dateStyle: 'medium',
                    timeStyle: 'medium',
                  }),
                })}
              </p>
            ) : null}
          </div>
          <form onSubmit={save} className="grid gap-2 max-w-md">
            <label htmlFor="account-mail-sender" className="text-sm">
              {t('sender')}
            </label>
            <Input
              id="account-mail-sender"
              value={sender}
              onChange={(event) => setSender(event.target.value)}
              required
              maxLength={320}
            />
            <label htmlFor="account-mail-key" className="text-sm">
              {t('key')}
            </label>
            <Input
              id="account-mail-key"
              type="password"
              autoComplete="off"
              value={key}
              onChange={(event) => setKey(event.target.value)}
              required
              maxLength={256}
            />
            <Button
              type="submit"
              variant="outline"
              className="justify-self-start"
              disabled={isPending}
            >
              {t('save')}
            </Button>
          </form>
          {data.candidate_from ? (
            <div className="grid gap-2">
              <p className="text-sm text-muted-foreground">
                {data.test_recipient
                  ? t('testRecipient', { email: data.test_recipient })
                  : t('noRecipient')}
              </p>
              <Button
                variant="outline"
                className="justify-self-start"
                disabled={isPending || !data.test_recipient}
                onClick={() => mutate({ action: 'test' })}
              >
                {t('test')}
              </Button>
              {data.status === 'accepted' ? (
                <form onSubmit={confirmReceipt} className="grid gap-2 max-w-md">
                  <label htmlFor="account-mail-receipt" className="text-sm">
                    {t('receipt')}
                  </label>
                  <Input
                    id="account-mail-receipt"
                    value={receipt}
                    onChange={(event) => setReceipt(event.target.value)}
                    required
                    autoComplete="off"
                  />
                  <Button type="submit" className="justify-self-start" disabled={isPending}>
                    {t('activate')}
                  </Button>
                </form>
              ) : null}
            </div>
          ) : null}
          {data.active_from || data.candidate_from ? (
            <Button
              variant="ghost"
              className="justify-self-start"
              disabled={isPending}
              onClick={async () => {
                if (await ask(t('confirmDisable'), t('disable'))) mutate({ action: 'disable' })
              }}
            >
              {t('disable')}
            </Button>
          ) : null}
        </>
      ) : null}
      {dialog}
    </section>
  )
}
