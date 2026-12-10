import { toast } from 'sonner'

export function showSessionExpiredToast(messages: { title: string; description: string }) {
  toast.error(messages.title, {
    description: messages.description,
    duration: 6000,
  })
}
