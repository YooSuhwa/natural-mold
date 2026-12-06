import { apiFetch } from "@moldy/room-client/api-client";

export interface OfficeIdentity {
  user: string;
  org: string;
}

export async function readOfficeIdentity(
  signal: AbortSignal,
): Promise<OfficeIdentity | null> {
  const options = { signal, cache: "no-store" } as const;
  const [user, orgs] = await Promise.all([
    apiFetch<{ id: string }>("/api/auth/me", options),
    apiFetch<{ id: string; is_active: boolean; tenant_status: string }[]>(
      "/api/me/organizations",
      options,
    ),
  ]);
  const org = orgs.find(
    (row) => row.is_active && row.tenant_status === "active",
  );
  return org && user.id ? { user: user.id, org: org.id } : null;
}
