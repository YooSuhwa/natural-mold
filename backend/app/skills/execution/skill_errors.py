"""Only fixed codes and messages cross the run boundary."""

MESSAGES = {
    "skill_plan_changed": "요청 정보가 달라져 중단했어요. 변경된 내용을 확인해 주세요.",
    "skill_plan_missing": "요청 정보를 찾을 수 없어 중단했어요. 내용을 다시 확인해 주세요.",
    "skill_access_revoked": "현재 권한으로는 이 작업을 실행할 수 없어요.",
    "skill_budget_exceeded": "사용 한도를 넘었어요. 남은 한도를 확인해 주세요.",
    "skill_quote_expired": "예상 비용이 바뀌어 다시 확인이 필요해요.",
    "skill_provider_unknown": "처리 결과를 확인하고 있어요. 같은 요청을 다시 보내지 않았어요.",
    "skill_save_pending": "결제됐지만 저장이 끝나지 않았어요. 사진을 다시 요청하지 마세요.",
    "skill_engine_unavailable": "파일 실행 엔진과 격리 환경이 설치돼 있는지 확인해 주세요.",
    "skill_input_missing": "입력 파일이 아직 없어요. 저장이 끝난 뒤 이 도구를 다시 불러 주세요.",
    "skill_review_changed": "아직 저장하지 않았어요. 수정된 초안을 다시 검토해 주세요.",
    "skill_version_conflict": "다른 변경이 먼저 저장됐어요. 최신 파일을 확인해 주세요.",
    "skill_lookup_failed": "연결 상태를 확인하지 못했어요.",
    "skill_connection_required": "먼저 사진 서비스에 연결해 주세요.",
    "skill_provider_unavailable": "사진 서비스의 연결 상태와 요금 한도를 확인해 주세요.",
    "skill_inspection_missing": "스킬 검사 결과를 확인할 수 없어요.",
    "skill_inspection_held": "스킬 검사가 끝날 때까지 실행할 수 없어요.",
}


def public_code(reason: str) -> str:
    name = {
        "denied": "access_revoked",
        "policy_blocked": "access_revoked",
        "policy_changed": "access_revoked",
        "expired": "quote_expired",
        "unknown_price": "quote_expired",
        "provider_suspended": "provider_unavailable",
        "provider_stopped": "provider_unavailable",
        "isolation_failed": "engine_unavailable",
        "draft_incomplete": "review_changed",
    }.get(reason, reason)
    code = "skill_" + name
    return code if code in MESSAGES else "skill_plan_changed"
