import {
  BuildingIcon,
  ClipboardListIcon,
  ScaleIcon,
  ServerCogIcon,
  ShieldCheckIcon,
  ShieldIcon,
  UserCogIcon,
} from 'lucide-react'

import type { SidebarNavItemConfig } from '@/components/layout/sidebar-nav-section'
import type { TenantAccess } from '@/lib/types/tenant-admin'

type Translate = (key: string) => string

/**
 * Company settings entries (S05–S07, S30). Fail closed: nothing shows until the caller's
 * company authority is known. Plain members only read the company policies and guardrails.
 */
export function companyNavItems(
  access: TenantAccess | undefined,
  t: Translate,
): SidebarNavItemConfig[] {
  if (!access) return []
  const overview: SidebarNavItemConfig = {
    href: '/settings/company',
    label: t('nav.companyOrganizations'),
    icon: BuildingIcon,
    exact: true,
  }
  const policies: SidebarNavItemConfig = {
    href: '/settings/company/policies',
    label: t('nav.companyPolicies'),
    icon: ScaleIcon,
  }
  const guardrails: SidebarNavItemConfig = {
    href: '/settings/company/guardrails',
    label: t('nav.companyGuardrails'),
    icon: ShieldCheckIcon,
  }
  if (access === 'member') return [policies, guardrails]
  const audit: SidebarNavItemConfig = {
    href: '/settings/company/audit',
    label: t('nav.companyAudit'),
    icon: ClipboardListIcon,
  }
  if (access === 'auditor') return [overview, policies, guardrails, audit]
  return [
    overview,
    { href: '/settings/company/members', label: t('nav.companyMembers'), icon: UserCogIcon },
    policies,
    guardrails,
    audit,
    { href: '/settings/company/models', label: t('nav.companyModels'), icon: ServerCogIcon },
    { href: '/settings/company/sso', label: t('nav.companySso'), icon: ShieldIcon },
  ]
}
