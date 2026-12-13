# 문서 편집기 패키지

이 저장소의 빌드 스크립트는 GenOffice v0.14.625의 Markdown 원문 편집기와 몰디의 메시지 처리 코드만 묶습니다. 사내 시험용 패키지이며 공식 npm 배포본이 아닙니다. 소스 파일과 설치 파일, 브라우저 실행 코드의 SHA-256을 각각 확인합니다. 런타임에서 원격 코드를 내려받지 않습니다.

빌드 호스트에서 GenOffice의 고정 커밋 `347d901290cd7bd946ab7aadb4aeac8df9d862b1`을 체크아웃한 후 해당 저장소의 잠금 파일로 React, CodeMirror, esbuild 의존성을 설치합니다. 원본 저장소를 바꾸지 않고 별도 디렉터리에서 실행합니다.

```sh
ROOT=$PWD
OUT=$(mktemp -d)
(cd "$OUT" && node "$ROOT/scripts/document-engines/pack-text.mjs" "$GENOFFICE_CHECKOUT")
node scripts/document-engines/install-text.mjs "$OUT/moldy-document-text-0.14.625-1.tgz"
```

웹 빌드 호스트에는 검수한 tgz 파일과 설치 명령만 필요합니다. Next 빌드 전에 설치해야 합니다. 설치 결과는 `frontend/public/document-engines/`에 라이선스, 고지문과 함께 생성합니다. 핀은 `frontend/src/lib/api/text-engine.json`에 있습니다. 새 버전은 빌드 이름, 파일 해시, 서버의 허용 버전을 함께 바꾸고 브라우저 회귀 검사를 다시 실행합니다. 설치하지 않은 환경에서는 `DOCUMENT_EDITOR_ENABLED`의 기본값 false를 유지합니다. 활성화하려면 `ARTIFACT_REVISIONS`도 true로 설정합니다. 패키지 검사에 실패하면 작업본을 만들지 않고 기존 미리보기를 유지합니다.

문서 원문은 검증한 코드와 분리해 전용 포트의 연결 시점에 전달합니다. 격리 프레임은 동일 출처 권한과 네트워크 권한이 없습니다. 혼합 개행, 잘못된 UTF-8, NUL, 4 MiB를 넘는 텍스트는 직접 편집을 열지 않습니다.
