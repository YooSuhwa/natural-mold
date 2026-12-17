import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "c7118_team_messages"
down_revision = "c7118_team_policy"
branch_labels = None
depends_on = None
TABLES = ("team_sessions", "team_tasks", "team_messages", "team_deliveries")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE team_sessions (
            request_id UUID NOT NULL,
            conversation_id UUID NOT NULL,
            branch VARCHAR NOT NULL,
            budget NUMERIC(20, 8),
            automatic INTEGER NOT NULL,
            sequence INTEGER NOT NULL,
            held_replies INTEGER NOT NULL,
            closes_at TIMESTAMP WITH TIME ZONE NOT NULL,
            closed BOOLEAN NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            user_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (tenant_id, org_id, user_id, id),
            UNIQUE (request_id),
            FOREIGN KEY(request_id, conversation_id) REFERENCES execution_requests (request_id,
                conversation_id),
            FOREIGN KEY(conversation_id, org_id, tenant_id) REFERENCES conversations (id,
                org_id, tenant_id) ON DELETE CASCADE,
            CHECK (automatic between 0 and 10 AND held_replies>=0 AND sequence>=0 AND
                sequence+held_replies<=100)
        )
    """)
    op.execute("""
        CREATE TABLE team_tasks (
            participant_id UUID NOT NULL,
            delegation_id UUID NOT NULL,
            conversation_id UUID NOT NULL,
            branch VARCHAR NOT NULL,
            checkpoint VARCHAR NOT NULL,
            number INTEGER NOT NULL,
            label VARCHAR NOT NULL,
            mode VARCHAR NOT NULL,
            runtime_digest VARCHAR NOT NULL,
            team_parent BOOLEAN NOT NULL,
            team_peer BOOLEAN NOT NULL,
            policy VARCHAR NOT NULL,
            state VARCHAR NOT NULL,
            waiting_for UUID,
            interrupt VARCHAR,
            deadline TIMESTAMP WITH TIME ZONE NOT NULL,
            team_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            user_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, team_id) REFERENCES team_sessions
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (team_id, id),
            UNIQUE (team_id, delegation_id),
            UNIQUE (team_id, number),
            FOREIGN KEY(participant_id) REFERENCES execution_participants (participant_id),
            FOREIGN KEY(conversation_id, org_id, tenant_id) REFERENCES conversations (id,
                org_id, tenant_id) ON DELETE CASCADE,
            CHECK (mode IN ('root','delegated','independent','dynamic')),
            CHECK (number>=0 AND ((number=0)=(mode='root')))
        )
    """)
    op.execute("""
        CREATE TABLE team_messages (
            sequence INTEGER NOT NULL,
            sender_id UUID NOT NULL,
            recipient_id UUID NOT NULL,
            source_run_id UUID NOT NULL,
            source_generation INTEGER NOT NULL,
            delivery_key VARCHAR NOT NULL,
            args_digest VARCHAR NOT NULL,
            kind VARCHAR NOT NULL,
            body VARCHAR NOT NULL,
            body_digest VARCHAR NOT NULL,
            outgoing_policy VARCHAR NOT NULL,
            incoming_policy VARCHAR NOT NULL,
            required BOOLEAN NOT NULL,
            question_id UUID,
            version INTEGER NOT NULL,
            decision VARCHAR,
            reason VARCHAR,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            accepted_at TIMESTAMP WITH TIME ZONE,
            consume_before TIMESTAMP WITH TIME ZONE,
            state VARCHAR NOT NULL,
            read_at TIMESTAMP WITH TIME ZONE,
            consuming_run_id UUID,
            consuming_checkpoint VARCHAR,
            sender_checkpoint VARCHAR NOT NULL,
            recipient_checkpoint VARCHAR NOT NULL,
            team_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            user_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, team_id) REFERENCES team_sessions
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            FOREIGN KEY(team_id, sender_id) REFERENCES team_tasks (team_id, id) ON DELETE CASCADE,
            FOREIGN KEY(team_id, recipient_id) REFERENCES team_tasks (team_id, id) ON DELETE
                CASCADE,
            UNIQUE (team_id, id),
            UNIQUE (team_id, sequence),
            UNIQUE (delivery_key),
            UNIQUE (question_id),
            FOREIGN KEY(team_id, question_id) REFERENCES team_messages (team_id, id) ON DELETE
                CASCADE,
            CHECK (sender_id<>recipient_id AND length(body) BETWEEN 1 AND 4000),
            CHECK ((kind IN ('reply','decision','skip'))=(question_id IS NOT NULL)),
            CHECK (kind='question' OR NOT required)
        )
    """)
    op.execute("""
        CREATE TABLE team_deliveries (
            task_id UUID NOT NULL,
            message_id UUID NOT NULL,
            run_id UUID NOT NULL,
            generation INTEGER NOT NULL,
            attempt INTEGER NOT NULL,
            effect_id UUID NOT NULL,
            reservation_id UUID NOT NULL,
            interrupt VARCHAR,
            active BOOLEAN NOT NULL,
            state VARCHAR NOT NULL,
            team_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            user_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, team_id) REFERENCES team_sessions
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            FOREIGN KEY(team_id, task_id) REFERENCES team_tasks (team_id, id) ON DELETE CASCADE,
            FOREIGN KEY(team_id, message_id) REFERENCES team_messages (team_id, id) ON DELETE
                CASCADE,
            FOREIGN KEY(effect_id) REFERENCES execution_effects (effect_id),
            FOREIGN KEY(reservation_id) REFERENCES execution_reservations (reservation_id),
            UNIQUE (message_id, attempt),
            UNIQUE (effect_id),
            UNIQUE (reservation_id),
            CHECK (attempt IN (1,2))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_team_active_task ON team_deliveries (task_id) WHERE active
    """)
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE"))
    for name in TABLES:
        if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("team evidence must be retained")
    for name in reversed(TABLES):
        op.drop_table(name)
