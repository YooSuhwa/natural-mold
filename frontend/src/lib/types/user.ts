export interface User {
  id: string
  email: string
  name: string
  display_name?: string | null
  avatar_mode?: 'auto' | 'initials' | 'image'
  avatar_initials?: string | null
  avatar_color?: 'mint' | 'sky' | 'violet' | 'amber' | 'rose' | 'slate'
  avatar_image_url?: string | null
  is_super_user: boolean
  is_active?: boolean
  created_at: string
  last_login_at?: string | null
  email_verified_at?: string | null
  email_verification_available?: boolean
}

export interface AuthResponse {
  user: User
  csrf_token: string
}

export interface RefreshResponse {
  csrf_token: string
}

export interface AuthErrorDetail {
  code: string
  message: string
}

export interface SignupChallenge {
  challenge_id: string
  expires_at: string
  resend_after: string
}
