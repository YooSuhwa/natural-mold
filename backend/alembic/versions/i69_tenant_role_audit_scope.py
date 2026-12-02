"""Attribute proven historical company role changes to their company."""

from alembic import op

revision = "i69_tenant_role_audit_scope"
down_revision = "i68_conversation_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Migration owner must actually see all companies to rule out ambiguous matches.
    op.execute("SET LOCAL row_security = off")
    # Older signup used the enrollment org for the company's role and membership audit too.
    # These operations apply company-wide regardless of which org the actor entered through.
    op.execute("""
        UPDATE audit_events SET org_id = NULL
        WHERE tenant_id IS NOT NULL AND org_id IS NOT NULL AND (
            (action IN ('tenant.role_grant','tenant.role_revoke')
             AND target_type IN ('tenant_role','tenant_role_grant','tenant'))
            OR (action IN ('tenant.member_add','tenant.member_suspend','tenant.member_remove')
                AND target_type = 'tenant_member')
            OR (action = 'tenant.invitation_accept' AND target_type = 'tenant_invitation')
        )
    """)
    op.execute("""
        WITH legacy AS MATERIALIZED (
            SELECT id, actor_user_id AS actor, target_type, target_id, action,
                   created_at AT TIME ZONE 'UTC' AS occurred, metadata::jsonb AS meta
            FROM audit_events
            WHERE tenant_id IS NULL AND org_id IS NULL
              AND jsonb_typeof(metadata::jsonb) = 'object'
              AND actor_type = 'user' AND actor_user_id = owner_user_id
              AND outcome = 'success' AND action IN ('tenant.role_grant', 'tenant.role_revoke')
        ),
        member_pairs AS (
            SELECT e.id, MIN(actor.tenant_id::text)::uuid AS tenant_id
            FROM legacy e
            JOIN tenant_members actor ON actor.user_id = e.actor AND actor.created_at <= e.occurred
            JOIN tenant_members subject ON subject.tenant_id = actor.tenant_id
                AND subject.user_id::text = e.target_id AND subject.created_at <= e.occurred
            WHERE e.target_type = 'tenant_role'
            GROUP BY e.id HAVING COUNT(*) = 1
        ),
        managed AS (
            SELECT e.id, p.tenant_id FROM member_pairs p JOIN legacy e ON e.id = p.id
            WHERE e.meta = jsonb_build_object('tenant_id', p.tenant_id, 'roles', e.meta->'roles')
              AND e.meta->'roles' IN ('["admin"]', '["auditor"]', '["admin", "auditor"]')
              AND NOT EXISTS (
                  SELECT 1 FROM jsonb_array_elements_text(
                      CASE WHEN jsonb_typeof(e.meta->'roles') = 'array'
                           THEN e.meta->'roles' ELSE '[]'::jsonb END
                  ) r(role)
                  WHERE NOT EXISTS (
                      SELECT 1 FROM authz_outbox q
                      WHERE q.tuple_key = 'user:' || e.target_id || ' ' || r.role
                                          || ' tenant:' || p.tenant_id::text
                        AND q.op = CASE e.action WHEN 'tenant.role_grant' THEN 'write'
                                            ELSE 'delete' END
                        AND q.source_table IN ('membership', 'authz_revocations')
                        AND q.created_at BETWEEN e.occurred - INTERVAL '1 minute' AND e.occurred
                  )
              )
        ),
        accepted AS (
            SELECT e.id, MIN(i.tenant_id::text)::uuid AS tenant_id
            FROM legacy e JOIN tenant_invitations i ON i.accepted_by = e.actor
                AND i.status = 'accepted' AND i.role IN ('admin', 'auditor')
                AND i.accepted_at BETWEEN e.occurred - INTERVAL '1 minute' AND e.occurred
            WHERE e.target_type = 'tenant_role_grant' AND e.action = 'tenant.role_grant'
              AND e.target_id = e.actor::text
              AND EXISTS (
                  SELECT 1 FROM audit_events a WHERE a.action = 'tenant.invitation_accept'
                    AND a.outcome = 'success' AND a.target_type = 'tenant_invitation'
                    AND a.target_id = i.id::text AND a.actor_user_id = e.actor
                    AND a.owner_user_id = e.actor AND a.actor_type = 'user'
                    AND (a.tenant_id IS NULL OR a.tenant_id = i.tenant_id)
                    AND a.created_at AT TIME ZONE 'UTC' BETWEEN i.accepted_at AND e.occurred
              )
            GROUP BY e.id HAVING COUNT(*) = 1
        ),
        signup AS (
            SELECT e.id, o.tenant_id FROM legacy e
            JOIN organizations o ON o.id::text = e.meta->>'org_id'
            JOIN tenant_members m ON m.tenant_id = o.tenant_id AND m.user_id = e.actor
                AND m.created_at <= e.occurred
            WHERE e.target_type = 'tenant' AND e.action = 'tenant.role_grant'
              AND e.target_id = o.tenant_id::text AND e.meta->>'tenant_id' = e.target_id
              AND e.meta->>'source' = 'registration' AND e.meta->>'role' = 'admin'
              AND e.meta->>'principal_id' = e.actor::text
              AND jsonb_typeof(e.meta->'bootstrap') = 'boolean'
              AND (NOT (e.meta ? 'personal') OR jsonb_typeof(e.meta->'personal') = 'boolean')
              AND (e.meta->'bootstrap' = 'true'::jsonb OR e.meta->'personal' = 'true'::jsonb)
              AND jsonb_typeof(e.meta->'authz_epoch') = 'number'
              AND (e.meta->>'authz_epoch') ~ '^[0-9]{1,19}$'
              AND (e.meta - ARRAY['tenant_id','org_id','source','role','principal_id',
                                  'bootstrap','personal','authz_epoch']) = '{}'::jsonb
        ),
        proven AS (
            SELECT * FROM managed UNION ALL SELECT * FROM signup UNION ALL
            SELECT a.* FROM accepted a JOIN legacy e ON e.id = a.id
            WHERE e.meta = jsonb_build_object('source', 'invitation', 'tenant_id', a.tenant_id)
        )
        UPDATE audit_events e SET tenant_id = p.tenant_id FROM proven p
        WHERE e.id = p.id AND e.tenant_id IS NULL AND e.org_id IS NULL
    """)


def downgrade() -> None:
    # Attribution remains valid for older readers. Clearing it would hide genuine records.
    pass
