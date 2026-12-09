"""Reserved name prefixes used to identify rows created by migrations.

Split from schemas.connection to avoid circular imports between
schemas/connection ↔ services/env_var_resolver ↔ services/credential_service
↔ schemas/credential.
"""

M10_SEED_MARKER = "[m10-auto-seed]"


def check_reserved_marker(value: str | None, field_name: str) -> str | None:
    """API 경계에서 `M10_SEED_MARKER` 프리픽스 사용을 차단.

    connection.display_name 과 credential.name 모두 m10 auto-seed downgrade의
    LIKE 매칭 대상이므로, 사용자가 이 프리픽스를 직접 쓸 수 있으면 rollback 시
    사용자 수동 생성분까지 삭제되는 데이터 손실이 발생한다.

    None은 패스스루 (PATCH 미전송 / Optional 필드 고려).
    """
    if value is None:
        return value
    if value.startswith(M10_SEED_MARKER):
        raise ValueError(
            f"{field_name} cannot start with the reserved marker "
            f"'{M10_SEED_MARKER}' — reserved for m10 auto-seeded rows so "
            "rollback can safely identify them."
        )
    return value
