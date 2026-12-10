# ADR-038 모델 카탈로그의 출처와 선택 기준

**상태** 구현됨

이 문서는 모델 목록과 연결 검사, 기존 에이전트의 모델 참조에 적용하는 기준을 기록한다.

## 가격·기능 정보의 출처

같은 모델의 공급자별 행에서 공통 기본값을 만들 때는 공급자 이름순으로 먼저 나온 값을 쓰고, 비어 있는 필드만 다음 공급자의 값으로 채운다. 같은 입력이면 수집 순서가 달라도 기본값이 같도록 한 결정이다. [공급자별 행의 병합](../../backend/app/services/model_catalog/merge.py)

여러 가격표와 별칭을 이미 조정한 ai-model-list를 외부 자료의 첫 기준으로 삼고, 비어 있는 필드만 다음 출처에서 채운다. 조건부 가격이 여러 개이면 단일 가격란에는 조건 없는 기본 요금을 우선한다. 새 공급자는 알려진 별칭이 없어도 소문자 식별자로 남긴다. 공급자별 행에 기여한 출처를 기록하고, 화면의 출처 표시는 가격과 기능 정보가 어디서 왔는지를 나타낸다.

운영자가 지정한 별칭이 자동으로 수집한 별칭보다 우선한다. 등록한 모델의 DB 설정을 보존하고, 랭킹처럼 등록 행에 없는 정보만 카탈로그에서 보완한다. 따라서 같은 카탈로그 설명을 쓰는 모델도 실제 호출 주소는 등록한 설정에 따라 다를 수 있다. [출처 병합](../../backend/app/services/model_catalog/merge.py) · [가격과 공급자 정규화](../../backend/app/services/model_catalog/normalize.py) · [별칭](../../backend/app/services/model_catalog/rules.py) · [화면 표시](../../frontend/src/components/model/model-source-badge.tsx)

## 새 선택지와 기존 모델 참조

기본 모델은 에이전트가 대화에 쓸 수 있어야 한다. 임베딩 모델을 기본값으로 지정할 수 없고, 기존 기본 모델을 숨기는 이관에서는 기본 표시도 해제한다. 숨김 모델까지 보는 운영자 목록은 일반 선택기와 조회 캐시를 분리한다. 이미 연결한 모델은 숨김 상태에서도 ID로 조회할 수 있다. 오래된 데이터에서 연결 대상 모델이 사라졌다면 모델 값만 비워 에이전트를 열고 재설정할 수 있게 한다.

이름으로 실행 모델을 찾는 범위는 플랫폼의 채팅 모델이다. 회사 전용 모델과 임베딩 모델은 이름이 같아도 선택하지 않는다. 같은 이름이나 기본 표시가 여러 개면 기본 여부와 생성 순서로 결과를 정한다. 빌더에서 DB 기본값을 고를 때도 생성 순서를 적용한다. 에이전트에 전용 키가 없으면 모델의 기본 자격증명을 후보로 쓸 수 있고, 연결된 키가 삭제돼도 모델과 에이전트 설정은 남겨 다시 연결할 수 있게 한다. [기본 모델 해석](../../backend/app/services/model_service.py) · [숨김 모델](../../backend/app/models/model.py) · [캐시 분리](../../frontend/src/lib/hooks/use-models.ts) · [기존 에이전트 응답](../../backend/app/routers/agents.py) · [등록 모델의 키](../../backend/app/models/model.py) · [빌더 기본값](../../backend/app/services/builder_session_service.py)

## 모델 발견과 연결 검사

모델 발견은 사용자가 요청한 시점에 공급자에게 직접 조회한다. 공식 OpenAI 주소에는 채팅 모델 필터를 적용하고, Google은 발견 응답의 지원 메서드를 따른다. 호환 주소와 OpenRouter 등에는 범용 필터를 강제하지 않아 실제 사용 가능한 모델이 목록에서 사라지지 않게 한다.

발견이나 수동 등록에 사용한 자격증명을 모델의 기본 연결로 저장해 다음 검사에서 같은 계정을 먼저 제안한다. 실제 검사는 자격증명에 등록된 주소를 우선하고, 그 값이 없는 기존 설정은 모델 행의 주소를 사용한다. 저장 전 검사와 등록 후 검사는 같은 응답 형식으로 요청 내역을 보여 준다. 예시 요청은 키를 자리표시자로 대체하고, 화면도 민감한 헤더를 다시 가려 진단 결과로 인증 정보가 노출되지 않게 한다. [모델 발견](../../frontend/src/lib/hooks/use-models.ts) · [공급자별 검증](../../backend/tests/test_model_filtering.py) · [발견한 모델 등록](../../frontend/src/components/model/model-discover-panel.tsx) · [연결 검사](../../backend/app/services/model_test.py) · [표시 전 마스킹](../../frontend/src/components/model/model-connection-test.tsx)
