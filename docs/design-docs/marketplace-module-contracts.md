# Marketplace 모듈 계약

게시한 버전의 스냅샷과 설치된 리소스는 수명이 다르다. 버전 선택과 업데이트 정책의 배경은 [ADR-017](adr-017-marketplace-resources.md)에 있다.

| 확인할 계약 | 구현 또는 검증 |
|---|---|
| 게시물, 버전, 설치, 자격증명 연결의 제약 | [SQLAlchemy 모델](../../backend/app/models/marketplace.py) |
| 게시·설치 요청과 응답 필드 | [Pydantic 스키마](../../backend/app/marketplace/schemas.py) |
| 리소스 접근 권한 | [권한 테스트](../../backend/tests/test_marketplace_access.py) |
| 기존 스킬의 출처와 설치 정보 이관 | [마이그레이션 테스트](../../backend/tests/test_marketplace_migration.py) |
