"""M11: CUSTOM tool credential → connection 이관

Revision ID: m11_custom_connection
Revises: m10_prebuilt_connection
Create Date: 2026-04-18

ADR-008 §4 M4 이행 — 기존 CUSTOM tools의 `tool.credential_id` 경로를
`tool.connection_id → connection.credential_id` 경유로 이관한다.

## upgrade
1. 대상 식별: `tools.type='custom' AND credential_id IS NOT NULL AND connection_id IS NULL`
2. (user_id, credential_id) 단위 dedup 그룹 (1 credential = 1 connection, N tools)
3. 각 그룹:
   - 기존 `[m11-auto-seed]` 마커 connection 존재 → 재사용 (idempotent)
   - 없으면 새 connection INSERT (type='custom', provider_name='custom_api_key',
     display_name=f'[m11-auto-seed] {credential.name}', status='active').
     `is_default`는 user별 CUSTOM scope 첫 connection만 true —
     `uq_connections_one_default_per_scope` partial unique index 위반 방지
     (ADR-008 §1 / §5). 이후 CUSTOM connection은 false.
4. 그룹 내 모든 tool의 connection_id FK 설정

## 보존 (M6까지 legacy fallback)
- `tools.credential_id`: drop 하지 않음 (chat_service legacy 경로 유지)
- `tools.auth_config`: drop 하지 않음

## downgrade
- `[m11-auto-seed]%` 마커 connection만 대상 — 해당 connection을 참조하는
  tool의 connection_id → NULL 역설정 → connection DELETE
- 수동 생성된 CUSTOM connection은 보존

## aiosqlite 테스트 호환 정책 (M9/M10 precedent)
PG-native 쿼리가 섞이더라도 실제 왕복은 PostgreSQL에서만 실행한다.
pytest는 `inspect.getsource`로 헬퍼 본문 계약(대상 식별 SQL, 마커 적용,
is_default race 가드 등)을 정적 검증한다.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision = "m11_custom_connection"
down_revision = "m10_prebuilt_connection"
branch_labels = None
depends_on = None


logger = logging.getLogger("alembic.m11")

M11_SEED_MARKER = "[m11-auto-seed]"


def _migrate_custom_credentials(bind) -> None:
    """CUSTOM tool의 credential_id → connection 이관 본체.

    - (user_id, credential_id) dedup → 1 credential = 1 connection (N:1 공유)
    - idempotent: 재실행 시 마커 기반으로 기존 connection 재사용
    - `uq_connections_one_default_per_scope` 위반 방지: user별 CUSTOM scope에
      이미 default가 있으면 새 connection은 is_default=false로 INSERT
    """
    rows = bind.execute(
        sa.text(
            "SELECT id, user_id, credential_id FROM tools "
            "WHERE type = 'custom' "
            "AND credential_id IS NOT NULL "
            "AND connection_id IS NULL"
        )
    ).fetchall()
    if not rows:
        return

    groups: dict[tuple, list[uuid.UUID]] = {}
    for tool_id, user_id, credential_id in rows:
        groups.setdefault((user_id, credential_id), []).append(tool_id)

    custom_default_taken: set[uuid.UUID] = set()
    pre_existing = bind.execute(
        sa.text(
            "SELECT user_id FROM connections "
            "WHERE type = 'custom' "
            "AND provider_name = 'custom_api_key' "
            "AND is_default = TRUE"
        )
    ).fetchall()
    for (uid,) in pre_existing:
        custom_default_taken.add(uid)

    now = datetime.now(UTC).replace(tzinfo=None)

    for (user_id, credential_id), tool_ids in groups.items():
        existing = bind.execute(
            sa.text(
                "SELECT id FROM connections "
                "WHERE user_id = :uid "
                "AND type = 'custom' "
                "AND credential_id = :cid "
                "AND status = 'active' "
                "ORDER BY is_default DESC, created_at ASC "
                "LIMIT 1"
            ),
            {
                "uid": user_id,
                "cid": credential_id,
            },
        ).first()

        if existing is not None:
            connection_id = existing[0]
            logger.info(
                "m11: reused existing CUSTOM connection %s for user=%s credential=%s (%d tools)",
                connection_id,
                user_id,
                credential_id,
                len(tool_ids),
            )
        else:
            cred_row = bind.execute(
                sa.text("SELECT name FROM credentials WHERE id = :cid"),
                {"cid": credential_id},
            ).first()
            cred_name = (cred_row[0] if cred_row else "credential") or "credential"
            display_name = f"{M11_SEED_MARKER} {cred_name}"[:200]

            is_default = user_id not in custom_default_taken
            if is_default:
                custom_default_taken.add(user_id)

            connection_id = uuid.uuid4()
            bind.execute(
                sa.text(
                    "INSERT INTO connections ("
                    "id, user_id, type, provider_name, display_name, "
                    "credential_id, extra_config, is_default, status, "
                    "created_at, updated_at"
                    ") VALUES ("
                    ":id, :user_id, 'custom', 'custom_api_key', "
                    ":display_name, :credential_id, NULL, :is_default, "
                    "'active', :created_at, :updated_at"
                    ")"
                ),
                {
                    "id": connection_id,
                    "user_id": user_id,
                    "display_name": display_name,
                    "credential_id": credential_id,
                    "is_default": is_default,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            logger.info(
                "m11: inserted CUSTOM connection %s for user=%s credential=%s "
                "(%d tools, is_default=%s)",
                connection_id,
                user_id,
                credential_id,
                len(tool_ids),
                is_default,
            )

        for tool_id in tool_ids:
            bind.execute(
                sa.text(
                    "UPDATE tools SET connection_id = :conn_id "
                    "WHERE id = :tool_id AND connection_id IS NULL"
                ),
                {"conn_id": connection_id, "tool_id": tool_id},
            )
            bind.execute(
                sa.text(
                    "INSERT INTO _m11_tool_backfill_provenance (tool_id) "
                    "VALUES (:tool_id) "
                    "ON CONFLICT (tool_id) DO NOTHING"
                ),
                {"tool_id": tool_id},
            )


def _dedup_preexisting_custom_duplicates(bind) -> None:
    """CREATE UNIQUE INDEX 전에 기존 `connections`의 (user_id, credential_id)
    중복을 정리 (Codex adversarial 2차 [high] #2). m11 이전에는 제약이 없어
    M1 API로 같은 credential에 대해 여러 CUSTOM connection을 만들 수 있었다.

    **Fully reversible** (Codex adversarial 4차 [high] #2):
    삭제되는 duplicate 행을 `_m11_dedup_connection_snapshot`에 full row로 보관,
    repoint되는 tool은 `_m11_dedup_tool_remap`에 (tool_id, original_connection_id)
    로 기록. downgrade에서 두 테이블로부터 정확히 복원된다.

    canonical 선택 순위 (Codex adversarial 4차 [high] #1 — health first):
    1. status = 'active' (disabled default를 canonical로 뽑아 working tool을
       disable connection에 repoint하는 post-migration 장애 회피)
    2. is_default = true (active 끼리는 user 의도된 default 보존)
    3. created_at ASC (동률이면 가장 오래된 것 = 먼저 만든 것)
    4. id ASC (결정적 tie-breaker)

    duplicates는 canonical로 tool.connection_id를 repoint 후 DELETE.
    agent_tools.connection_id(M5)는 현재 존재하지 않으므로 생략.
    """
    groups = bind.execute(
        sa.text(
            "SELECT user_id, credential_id "
            "FROM connections "
            "WHERE type = 'custom' AND credential_id IS NOT NULL "
            "GROUP BY user_id, credential_id "
            "HAVING COUNT(*) > 1"
        )
    ).fetchall()

    for user_id, credential_id in groups:
        rows = bind.execute(
            sa.text(
                "SELECT id FROM connections "
                "WHERE user_id = :uid AND type = 'custom' AND credential_id = :cid "
                "ORDER BY "
                "(CASE WHEN status = 'active' THEN 0 ELSE 1 END), "
                "is_default DESC, "
                "created_at ASC, id ASC"
            ),
            {"uid": user_id, "cid": credential_id},
        ).fetchall()
        canonical_id = rows[0][0]
        for (dup_id,) in rows[1:]:
            bind.execute(
                sa.text(
                    "INSERT INTO _m11_dedup_connection_snapshot ("
                    "connection_id, user_id, type, provider_name, display_name, "
                    "credential_id, extra_config, is_default, status, "
                    "created_at, updated_at"
                    ") SELECT id, user_id, type, provider_name, display_name, "
                    "credential_id, extra_config, is_default, status, "
                    "created_at, updated_at "
                    "FROM connections WHERE id = :id "
                    "ON CONFLICT (connection_id) DO NOTHING"
                ),
                {"id": dup_id},
            )
            bind.execute(
                sa.text(
                    "INSERT INTO _m11_dedup_tool_remap "
                    "(tool_id, original_connection_id) "
                    "SELECT id, connection_id FROM tools "
                    "WHERE connection_id = :dup "
                    "ON CONFLICT (tool_id) DO NOTHING"
                ),
                {"dup": dup_id},
            )
            bind.execute(
                sa.text("UPDATE tools SET connection_id = :canonical WHERE connection_id = :dup"),
                {"canonical": canonical_id, "dup": dup_id},
            )
            bind.execute(
                sa.text("DELETE FROM connections WHERE id = :id"),
                {"id": dup_id},
            )
        logger.info(
            "m11: deduped %d duplicate CUSTOM connections for user=%s credential=%s → canonical=%s",
            len(rows) - 1,
            user_id,
            credential_id,
            canonical_id,
        )


def upgrade() -> None:
    bind = op.get_bind()

    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_tool_backfill_provenance (tool_id UUID PRIMARY KEY)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_dedup_connection_snapshot ("
        "connection_id UUID PRIMARY KEY, "
        "user_id UUID NOT NULL, "
        "type VARCHAR(20) NOT NULL, "
        "provider_name VARCHAR(50), "
        "display_name VARCHAR(200) NOT NULL, "
        "credential_id UUID, "
        "extra_config JSON, "
        "is_default BOOLEAN NOT NULL, "
        "status VARCHAR(20) NOT NULL, "
        "created_at TIMESTAMP NOT NULL, "
        "updated_at TIMESTAMP NOT NULL"
        ")"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_dedup_tool_remap ("
        "tool_id UUID PRIMARY KEY, "
        "original_connection_id UUID NOT NULL"
        ")"
    )

    _migrate_custom_credentials(bind)

    _dedup_preexisting_custom_duplicates(bind)

    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_connections_custom_one_per_credential "
        "ON connections (user_id, credential_id) "
        "WHERE type = 'custom' AND credential_id IS NOT NULL"
    )


def downgrade() -> None:
    bind = op.get_bind()

    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_tool_backfill_provenance (tool_id UUID PRIMARY KEY)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_dedup_connection_snapshot ("
        "connection_id UUID PRIMARY KEY, "
        "user_id UUID NOT NULL, "
        "type VARCHAR(20) NOT NULL, "
        "provider_name VARCHAR(50), "
        "display_name VARCHAR(200) NOT NULL, "
        "credential_id UUID, "
        "extra_config JSON, "
        "is_default BOOLEAN NOT NULL, "
        "status VARCHAR(20) NOT NULL, "
        "created_at TIMESTAMP NOT NULL, "
        "updated_at TIMESTAMP NOT NULL"
        ")"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS _m11_dedup_tool_remap ("
        "tool_id UUID PRIMARY KEY, "
        "original_connection_id UUID NOT NULL"
        ")"
    )

    op.execute("DROP INDEX IF EXISTS uq_connections_custom_one_per_credential")

    bind.execute(
        sa.text(
            "INSERT INTO connections ("
            "id, user_id, type, provider_name, display_name, credential_id, "
            "extra_config, is_default, status, created_at, updated_at"
            ") SELECT connection_id, user_id, type, provider_name, display_name, "
            "credential_id, extra_config, is_default, status, created_at, updated_at "
            "FROM _m11_dedup_connection_snapshot "
            "ON CONFLICT (id) DO NOTHING"
        )
    )

    bind.execute(
        sa.text(
            "UPDATE tools SET connection_id = r.original_connection_id "
            "FROM _m11_dedup_tool_remap r "
            "WHERE tools.id = r.tool_id"
        )
    )

    bind.execute(
        sa.text(
            "UPDATE tools SET connection_id = NULL "
            "WHERE id IN (SELECT tool_id FROM _m11_tool_backfill_provenance)"
        )
    )

    marker_like = f"{M11_SEED_MARKER}%"

    bind.execute(
        sa.text(
            "DELETE FROM connections "
            "WHERE type = 'custom' "
            "AND provider_name = 'custom_api_key' "
            "AND display_name LIKE :m"
        ),
        {"m": marker_like},
    )

    op.execute("DROP TABLE IF EXISTS _m11_dedup_tool_remap")
    op.execute("DROP TABLE IF EXISTS _m11_dedup_connection_snapshot")
    op.execute("DROP TABLE IF EXISTS _m11_tool_backfill_provenance")
