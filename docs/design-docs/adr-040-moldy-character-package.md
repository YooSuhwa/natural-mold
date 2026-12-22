# ADR-040 몰디 캐릭터 단일 패키지

**상태** 승인됨

몰디 캐릭터는 로그인 마스코트, Office 방과 꾸미기 편집기, 에이전트 아바타에서 서로 다른 렌더러와 소품 목록으로 그려져 왔다. 로그인은 레이마칭 스튜디오 렌더러를 iframe으로 띄우고, Office는 three.js 메시 캐릭터와 초상화 레이마칭 렌더러를 함께 두며, 에이전트 아바타는 이미지 생성 모델이 만든다. 같은 외형이 화면마다 다르게 보이고 소품 정의도 일곱 곳에 나뉘어 있다. 이 기록은 캐릭터 코드와 외형 정의를 `@moldy/moldy-character` 패키지 하나로 모으는 기준을 정한다. 커밋별 작업과 완료 조건은 [개발 기획](../exec-plans/active/2026-12-19-moldy-character-package.html)에 있다.

## 단일 패키지와 three.js 단일 출력

캐릭터를 그리는 3D 렌더러는 Office 메시 캐릭터를 옮긴 패키지의 three.js 구현 하나로 한다. 로그인 스튜디오 렌더러와 Office 초상화 렌더러는 패키지 이전이 끝나면 삭제한다. 패키지는 외형 정의, 캐릭터 메시, 표정, 동작, 무대 구성과 캡처를 맡고 서버 요청, 인증, 화면 상태는 맡지 않는다. 외형 목록과 검증은 그래픽을 불러오지 않는 진입점 `@moldy/moldy-character/appearance`로 나눈다. room-client는 이 진입점을 재수출만 하고 패키지는 room-client, Office, 프런트 코드를 import하지 않는다. Office는 장면과 렌더러를 소유하고 캐릭터는 자신이 만든 형상, 재질, 텍스처만 해제한다. 계절 모자와 팀장 띠 같은 Office 전용 장식은 Office 진입 모듈이 패키지의 부착 지점에 붙인다. [캐릭터 메시](../../packages/moldy-character/src/character/model.ts) · [외형 정의](../../packages/moldy-character/src/appearance.ts)

소품은 `catalog/items.json` 한 곳에서 정의하고 TypeScript 선택지 목록, 백엔드 저장 검사 목록, Office 문구 검사를 이 파일에서 생성한다. 기존 소품 id, 저장된 색과 ID 기본 외형 계산은 바꾸지 않는다. 목록에서 빠진 id가 저장값에 남아 있으면 프런트는 ID 기본값으로 표시하고 서버는 저장값을 그대로 보존한다.

## 확정한 제품 결정

2026-12-19에 다음 일곱 가지를 확정했다.

| 번호 | 항목 | 결정 |
|---|---|---|
| 1 | 몸 재질 | Office 메시 캐릭터의 불투명 재질과 가장자리 빛을 유지하고 화면별로 조명만 조정한다. |
| 2 | 빌더 6단계 | 단계를 유지하고 이미지 생성 대신 3D 외형 선택으로 바꾼다. 이미지 생성 호출 코드는 전환 뒤 삭제하고 기존 생성 이미지는 유지한다. |
| 3 | 아바타 저장 | 브라우저에서 512px로 직접 렌더한 불투명 PNG를 업로드하고 서버가 재인코딩한다. 캡처는 손 소품을 들어 보이는 자세로 한다. |
| 4 | 로그인 렌더링 위치 | iframe을 없애고 로그인 페이지 안에서 렌더링한다. 전달 값은 자세, 시선, 반응으로 제한하고 입력 원문은 넘기지 않는다. |
| 5 | WebGL 불가 시 대체 | 패키지로 캡처한 자세 이미지 13장(기본, 시선 9방향, 타이핑, 눈 가림, 빼꼼)을 쓴다. |
| 6 | 검수 미달 소품 | 보완한 뒤 다시 검수하고 두 번째에도 미달이면 제외하고 기록한다. |
| 7 | 두 렌더러에 모두 있는 소품 | Office 소품을 유지하고 스튜디오 소품은 이식하지 않는다. |

결정 3은 서버가 이미지 파일을 제공하는 방 참여자 아바타와 결재 화면을 지원해야 하므로 저장 없이 화면마다 렌더링하는 방식을 택하지 않았다. 결정 4는 같은 사이트 iframe이 메인 스레드를 공유해 입력 반응 보호 효과가 없다는 측정에 근거한다.

## Office 품질 기준

Office 메시 캐릭터가 가장 최근까지 다듬어진 구현이므로 이동과 기능 추가는 현재 Office 화면을 기준으로 한다.

- 몸 재질과 젤리 셰이더, 얼굴 텍스처, 소품 재질 값은 바꾸지 않는다. 로그인, 아바타, 편집기의 차이는 무대의 카메라와 조명으로만 처리한다.
- 팔 형상은 패키지 이동과 기능 추가 커밋에서는 바꾸지 않았다. 아바타 사진에서 팔이 힘을 준 것처럼 굽고 몸과 색이 달라 보인다는 검토 의견(2026-12-22)에 따라 팔만 다루는 커밋(`moldy-short-arms`, `moldy-room-arms`, `moldy-arms`)에서 팔 길이를 손 위치에 맞추고, 팔 색을 몸 색에 맞추고, 팔이 몸에서 나오는 자리를 다듬었다. 길이를 손 위치에 맞추는 방식은 방, 편집기, 아바타, 로그인 무대에 모두 쓴다. 둘째 커밋은 방 안 캐릭터만 2026-12-06에 정한 0.70 고정으로 되돌렸다. 여가 활동에서 팔 길이가 한 프레임에 최대 0.31까지 달라졌기 때문이다. 같은 캐릭터의 팔이 화면마다 달라 보인다는 검토 의견(2026-12-22)에 따라 셋째 커밋에서 방도 같은 방식으로 맞추고, 사물을 누르거나 들고 있지 않은 손을 0.4초에 걸쳐 옮기고, 물리 검수(`office_leisure_contacts.mjs`)의 길이와 두께 기준을 손 거리 기준으로 바꿨다. 규칙과 남은 한계는 [ADR-036](adr-036-office-rendering.md)의 팔 항목에 적었다. 기준 캡처도 이 커밋들에서 다시 찍었다.
- 패키지 이동 단계는 SwiftShader로 고정한 기준 캡처 62장과 화소 차이 0, 기존 테스트 전부 통과, 방 장면 검사 스크립트의 결과 동일을 완료 조건으로 한다. 서로 다른 GPU 사이의 화소 수는 동일성 판정에 쓰지 않는다.
- 새 동작과 들어 보이기 자세는 새 메서드를 호출할 때만 동작한다. Office 방에 새 동작을 적용하는 작업은 그 작업만 담은 커밋으로 나눈다.
- 캐릭터 렌더 경로를 바꾸는 커밋(1d, 5f, 6a, 6b)과 팔만 다루는 커밋은 측정 화면 `/office/studio?measure`(직원 6명)로 판정한다. 기준 커밋 0b와 대상 커밋을 같은 기기, 같은 브라우저 판, 같은 창 크기(1280×720, 측정 캔버스 1256×468)에서 번갈아 3회씩 측정한다. fps는 양쪽 3회 중앙값끼리 비교해 기준의 95% 이상이어야 한다. CPU와 GPU 렌더 시간은 각 회 95백분위의 3회 중앙값끼리 비교해 기준 쪽 값의 (1 + 허용 폭)배 이하여야 한다. 허용 폭은 구성(기본 외형, 소품 장착)과 지표(CPU, GPU)마다 5%와 커밋 0b 5회 측정의 회차 간 변동 폭 중 큰 값이다. fps와 프레임 간격은 화면 주사율 상한에 묶이므로 렌더 시간으로 판별한다. 나머지 커밋은 기준 캡처 화소 동일로 대신한다.
- 소품 형상은 사용할 때만 생성한다.
- 로그인 시선 `setGaze({ x, y, source })`의 좌표는 캐릭터 기준 −1~1이고 x는 오른쪽, y는 위쪽이다. 화면 좌표(y가 아래쪽)로 계산한 호출부는 y 부호를 뒤집어 넘긴다. 커서 입력 뒤 3초 동안은 마우스를 무시하고, 마지막 입력 3초 뒤 정면으로 돌아간다. 시선이 목표에 닿으면 프레임 요청을 멈추고 정면 복귀 시점에만 다시 그린다.
- 로그인 화면 입력 지연은 `scripts/rooms_verify/login_input_latency.mjs`로 잰다. 마우스를 2초 동안 화면을 가로질러 움직이는 동안의 50ms 이상 긴 작업 수와, 아이디 칸 20자 입력에서 키 입력부터 다음 프레임 뒤 메시지 도착까지 시간의 95백분위를 몰디 첫 프레임 2초 뒤부터 잰다. 커밋 2c 시점의 iframe 방식 로그인 화면 기준값은 2026-12-20 Apple M3 Ultra, Chrome 159.0.8154.110(headless, Metal), 1280×800에서 3회 측정해 긴 작업 수 0, 0, 0(중앙값 0), 키 입력 95백분위 15.1, 15.6, 17.0ms(중앙값 15.6ms, 회차 간 변동 폭 12.6%)다. 커밋 3a는 같은 기기와 브라우저 판으로 origin/main과 번갈아 3회씩 재서 긴 작업 수 중앙값이 origin/main 3회 최댓값 이하, 키 입력 95백분위 중앙값이 origin/main 중앙값의 (1 + 허용 폭)배 이하인지 판정한다. 허용 폭은 5%와 이 변동 폭 중 큰 값이다.
- 패키지 단위 테스트와 생성 파일 검사는 CI office 작업에서 실행한다. 캐릭터 코드가 바뀌는 커밋은 기준 캡처 비교 결과(차이 화소 수)를 커밋별 점검표에 기록한다.

## 아바타 저장과 권한

외형을 기준 데이터로 삼고 이미지는 외형 버전과 캡처 규격 버전을 함께 기록한다. 캡처나 업로드가 실패하면 외형만 저장된 상태로 두고 동기화가 필요하다고 표시한다. 이미지 생성 모델이 만든 이미지와 출처를 알 수 없는 기존 이미지는 사용자가 명시적으로 바꾸기 전까지 덮어쓰지 않는다. 에이전트 단위 외형과 이미지 저장 경로는 에이전트 편집 권한으로만 판정하므로 룸 멤버가 아니거나 오피스 기능이 꺼진 조직에서도 설정 화면에서 외형을 저장할 수 있다. Office 안에서 저장할 때는 지금처럼 룸 권한을 다시 확인한다.

## 꾸미기 화면

빌더의 아바타 카드와 에이전트 설정의 외형 카드는 꾸미기 창 하나를 함께 쓴다. 창에서 고른 외형은 저장하거나 확정할 때 한 번에 전달한다. 빌더에서 확정하면 다시 확인하지 않고 다음 단계로 진행한다. 선택 양식을 화면마다 두고 고친 뒤 다시 확정하던 방식은 같은 결정을 두 번 묻고 고른 결과를 보기 어려워 없앴다. [꾸미기 창](../../frontend/src/components/agent/dress-up/studio.tsx)

- 무대와 소품 그림은 진입점 `@moldy/moldy-character/dress-up`에 둔다. 창이나 카드가 화면에 나타날 때 불러오므로 외형 목록만 쓰는 화면에는 포함되지 않는다. 조명과 렌더러 설정은 편집기, 아바타 무대와 같은 함수를 쓴다. [꾸미기 무대](../../packages/moldy-character/src/stage/dress-up.ts)
- 소품 그림은 파일로 두지 않고 브라우저에서 같은 캐릭터를 렌더링해 만든다. 열려 있는 칸의 그림만 그리고, 한 프레임에서 6ms를 넘기면 나머지는 다음 프레임에 이어 그린다. 30초 동안 쓰지 않으면 그래픽 자원을 해제한다. 소품을 추가하거나 형상을 고쳐도 그림을 따로 갱신하지 않는다. [소품 그림](../../frontend/src/lib/agents/dress-up/pictures.ts)
- 창 아래의 프로필 사진은 저장본과 같은 구도로 그린 192px 미리보기다. 저장할 사진은 확정하거나 저장할 때 부록 C의 규격으로 찍는다.
- 함께 쓸 수 없는 소품을 고르면 먼저 있던 소품을 벗기고 알린다. 되돌리기로 이전 모습을 복구한다.
- WebGL을 쓸 수 없으면 무대와 그림 없이 이름으로 고르고 외형만 저장한다.
- Office의 편집기는 방 안의 권한 확인과 저장 절차가 달라 따로 유지한다.

## 소품 이식과 제외 기록

스튜디오 렌더러의 추가 소품 100개 중 Office와 겹치는 8개를 뺀 92개와 새로 만드는 업무 소품 11개, 모두 103개가 이식과 제작 대상이다. 업무용, 머리 위 구분용, 신규, 일반 순서로 한 커밋에 8개 이하씩 등록한다. 항목마다 재질, 크기와 비례, 겹침, 손 위치, 작은 크기 식별, 움직임, 삼각형 수, 이름의 여덟 가지 기준을 검수하고 통과한 항목만 목록에 넣는다.

제외한 소품은 삭제하지 않는다. `props/excluded.json`에 다음을 기록한다.

| 기록 항목 | 내용 |
|---|---|
| 식별 | 패키지 표기(칸/kebab-case)의 칸과 id, 한국어 이름, 분류(업무용, 구분용, 일반), 출처(스튜디오, 신규) |
| 원본 위치 | 스튜디오 항목은 `legacy/recipes/`의 칸 파일 이름과 원본 등록 키, 신규 항목은 `props/excluded/` 안의 파일 경로. 둘 다 origin/main 커밋 해시를 함께 기록 |
| 검수 결과 | 검수 일자, 미달 기준, 1차와 2차 검수 내용, 시도한 보완 |
| 비교 캡처 | 1차와 2차 비교 캡처 이미지 경로, PR 번호와 커밋 번호(예: 5c-2) |
| 재도입 조건 | 다시 도입하려면 해결해야 할 내용 |

스튜디오 출처 항목은 레시피 원본이 `legacy/recipes/`에 남고 신규 항목은 `props/excluded/`로 파일을 옮긴다. 다시 도입할 때는 재도입 조건을 해결한 뒤 검수를 처음부터 진행한다. CI는 네 가지를 검사한다. 스튜디오 항목의 원본 등록 키가 `legacy/recipes/`에 있는지, 신규 항목의 파일이 있는지, 같은 칸/id가 `catalog/items.json`에 동시에 들어 있지 않은지, `props/excluded/`에 기록 없는 파일이 없는지다.

## 제외 범위

스튜디오 렌더러의 성장 단계 진행도(`MoldyNursery`)는 원본이 저장소에 없으므로 이식하지 않는다. 어린 모습은 진행도와 무관한 `uOfficeTraits.w` 경로만 메시 비례와 얼굴 텍스처로 다시 구현한다. 사람 사용자 아바타, 새 표정, Office 방 활동 동작 변경, 빌더 아바타 카드를 뺀 채팅 화면의 실시간 3D 캐릭터, 공유 페이지의 아바타 표시, 배포와 운영 환경 검증은 이 결정의 범위가 아니다.

에이전트 사진 생성 경로는 제거하고 기존 사진 조회와 외형 캡처 업로드는 유지한다. 시스템 모델의 `image` 역할과 기존 설정은 이번 변경에서 삭제하지 않는다. 플랫폼 기본값과 회사별 설정의 이전, DB 제약 조건과 관리 화면 변경은 [후속 이슈 #640](https://github.com/YooSuhwa/natural-mold/issues/640)에서 다룬다.

## 부록 A. 스튜디오 소품 100개 이식 판정

판정이 업무용이면 커밋 5b, 구분용이면 5c, 일반이면 5e에서 이식한다. Office 중복 8개는 이식하지 않고 별칭만 등록한다. 이름은 스튜디오 소품 파일에 정의된 한국어 이름이다.

| 칸 | 스튜디오 등록 키 | 패키지 id | 이름 | 판정 | 용도와 비고 |
|---|---|---|---|---|---|
| 머리 위 | topClover | top-clover | 네잎클로버 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topGinkgo | top-ginkgo | 은행잎 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topFern | top-fern | 고사리 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topLotusLeaf | top-lotus-leaf | 이슬 맺힌 연잎 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topMaple | top-maple | 가을 단풍잎 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topBells | top-bells | 은방울꽃 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topSunflower | top-sunflower | 해바라기 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topTulip | top-tulip | 튤립 봉오리 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topLavender | top-lavender | 라벤더 두 줄기 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topCherries | top-cherries | 쌍둥이 체리 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topMandarin | top-mandarin | 귤 한 알 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topAcorn | top-acorn | 토실한 도토리 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topPeach | top-peach | 복숭아 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topStrawberry | top-strawberry | 딸기 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topWindkey | top-windkey | 태엽 열쇠 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topPaperCrane | top-paper-crane | 종이학 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topPinwheel | top-pinwheel | 색종이 바람개비 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topShell | top-shell | 진주 조개 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topMushroom | top-mushroom | 버섯 정원 | 구분용 | 작은 아바타 식별 |
| 머리 위 | topFeather | top-feather | 깃펜 장식 | 구분용 | 작은 아바타 식별 |
| 모자 | ribbedBeanie | ribbed-beanie | 방울 니트 모자 | Office 중복 | Office 털모자(beanie) 유지 |
| 모자 | postCap | post-cap | 우체부 모자 | Office 중복 | Office 우편모자(mailcap) 유지 |
| 모자 | sailorCup | sailor-cup | 세일러 모자 | 일반 |  |
| 모자 | ribbonBoater | ribbon-boater | 밀짚 리본 모자 | 일반 |  |
| 모자 | velvetTopper | velvet-topper | 벨벳 실크 해트 | 일반 |  |
| 모자 | silkAlice | silk-alice | 실크 리본 머리띠 | 일반 |  |
| 모자 | sleepingTassel | sleeping-tassel | 술 달린 수면 모자 | 일반 |  |
| 모자 | tasselSquare | tassel-square | 학사모 | 업무용 | 교육, 학습 지원 |
| 모자 | field-cap | field-cap | 숲빛 야구 모자 | 일반 |  |
| 모자 | rain-bucket | rain-bucket | 산딸기 비 모자 | 일반 |  |
| 모자 | ranger-hat | ranger-hat | 들길 탐험모 | 일반 |  |
| 모자 | polar-aviator | polar-aviator | 눈길 비행모 | 일반 |  |
| 모자 | swim-cap | swim-cap | 물결 수영모 | 일반 |  |
| 모자 | skate-helmet | skate-helmet | 롤러 스케이트 헬멧 | 일반 |  |
| 모자 | midnight-wizard | midnight-wizard | 한밤의 마법사 모자 | 일반 |  |
| 모자 | paper-skiff | paper-skiff | 접은 종이배 모자 | 일반 |  |
| 모자 | towel-coils | towel-coils | 포근한 양머리 수건 | 일반 |  |
| 모자 | hare-bonnet | hare-bonnet | 산토끼 보닛 | 일반 |  |
| 모자 | party-fanfare | party-fanfare | 폼폼 축제 고깔 | Office 중복 | Office 고깔모자(party) 유지 |
| 모자 | dragon-bonnet | dragon-bonnet | 동화 속 용 보닛 | 일반 |  |
| 얼굴 | aviator | aviator | 비행사 선글라스 | 일반 |  |
| 얼굴 | cateye | cateye | 고양이눈 안경 | 일반 |  |
| 얼굴 | browline | browline | 호박색 브로라인 | 일반 |  |
| 얼굴 | halfmoon | halfmoon | 반달 독서경 | 업무용 | 문서 검토, 교정 |
| 얼굴 | honeycomb | honeycomb | 육각 유리테 | 일반 |  |
| 얼굴 | swimGoggles | swim-goggles | 물안경 | 일반 |  |
| 얼굴 | labshield | labshield | 실험실 보안경 | 업무용 | 연구, 보안 점검 |
| 얼굴 | heartwire | heartwire | 하트 안경 | Office 중복 | Office 하트 안경(heart) 유지 |
| 얼굴 | watchmaker | watchmaker | 시계공 외눈 안경 | Office 중복 | Office 외눈 안경(monocle) 유지 |
| 얼굴 | lapidary | lapidary | 세공사 루페 | 업무용 | 품질 검수 |
| 얼굴 | stageMic | stage-mic | 무대용 헤드 마이크 | 업무용 | 상담, 발표. 손 stage-mic과 칸이 달라 칸/id로 구분(개발 5.2) |
| 얼굴 | peachPetals | peach-petals | 살구꽃 볼 장식 | 일반 |  |
| 얼굴 | orbital | orbital | 궤도별 볼 장식 | 일반 |  |
| 얼굴 | ginghamPatch | gingham-patch | 격자 반창고 | 일반 |  |
| 얼굴 | kittenPaint | kitten-paint | 고양이 분장 | 일반 |  |
| 얼굴 | butterflyClip | butterfly-clip | 나비 옆핀 | 일반 |  |
| 목 | regimental-tie | regimental-tie | 줄무늬 넥타이 | Office 중복 | Office 넥타이(tie) 유지 |
| 목 | gingko-bell | gingko-bell | 은행빛 방울 | Office 중복 | Office 방울(bell) 유지 |
| 목 | berry-kerchief | berry-kerchief | 산딸기 반다나 | 일반 |  |
| 목 | tideline-collar | tideline-collar | 물결 세일러 칼라 | 일반 |  |
| 목 | petal-collar | petal-collar | 크림 꽃잎 칼라 | 일반 |  |
| 목 | river-pearls | river-pearls | 조약돌 진주 목걸이 | 일반 |  |
| 목 | desert-bolo | desert-bolo | 터키석 볼로타이 | 일반 |  |
| 목 | comet-medal | comet-medal | 혜성 완주 메달 | 일반 |  |
| 목 | library-pass | library-pass | 도서관 출입증 | 업무용 | 안내, 인사 업무 |
| 목 | poppy-pin | poppy-pin | 양귀비 꽃 브로치 | 일반 |  |
| 목 | film-camera | film-camera | 필름 카메라 | 업무용 | 콘텐츠 제작 |
| 목 | field-binoculars | field-binoculars | 탐조 쌍안경 | 업무용 | 모니터링, 동향 조사 |
| 목 | postal-satchel | postal-satchel | 우편 배달 가방 | 업무용 | 메일, 배송 관리 |
| 목 | watercolour-apron | watercolour-apron | 물감 앞치마 | 업무용 | 디자인 |
| 목 | moon-locket | moon-locket | 초승달 로켓 | 일반 |  |
| 목 | clinic-stethoscope | clinic-stethoscope | 청진기 | 업무용 | 진단, 건강 상담 |
| 목 | climb-carabiner | climb-carabiner | 등반 카라비너 | 일반 |  |
| 목 | scallop-pendant | scallop-pendant | 가리비 목걸이 | 일반 |  |
| 목 | pocket-watch | pocket-watch | 회중시계 | 업무용 | 일정 관리 |
| 목 | honey-sling | honey-sling | 꿀단지 주머니 | 일반 |  |
| 손 | field-journal | field-journal | 책갈피 수첩 | 업무용 | 기록, 회의록 |
| 손 | fountain-pen | fountain-pen | 잉크 만년필 | 업무용 | 문서 작성 |
| 손 | paint-palette | paint-palette | 나무 팔레트 | 업무용 | 디자인 |
| 손 | paper-fan | paper-fan | 접이식 부채 | 일반 |  |
| 손 | pocket-cassette | pocket-cassette | 포켓 카세트 | 업무용 | 녹음, 회의 요약 |
| 손 | wooden-stamp | wooden-stamp | 나무 도장 | 업무용 | 결재, 승인 |
| 손 | folding-rule | folding-rule | 접는 나무 자 | 업무용 | 측정, 분석 |
| 손 | tape-cutter | tape-cutter | 테이프 커터 | 업무용 | 사무 지원 |
| 손 | watering-can | watering-can | 정원 물뿌리개 | 일반 |  |
| 손 | tulip-bouquet | tulip-bouquet | 튤립 꽃다발 | 일반 |  |
| 손 | trail-map | trail-map | 접이식 산책 지도 | 업무용 | 여행, 계획 수립 |
| 손 | sealed-letter | sealed-letter | 밀랍 봉인 편지 | 업무용 | 메일, 공문 |
| 손 | pocket-compass | pocket-compass | 황동 나침반 | 업무용 | 전략, 방향 설정 |
| 손 | potted-succulent | potted-succulent | 다육이 화분 | 일반 |  |
| 손 | firefly-jar | firefly-jar | 반딧불 유리병 | 일반 |  |
| 손 | camp-lantern | camp-lantern | 오두막 랜턴 | 일반 |  |
| 손 | field-loupe | field-loupe | 황동 돋보기 | Office 중복 | Office 돋보기(magnifier) 유지 |
| 손 | small-ukulele | small-ukulele | 우쿨렐레 | 일반 |  |
| 손 | stage-mic | stage-mic | 무대 마이크 | 업무용 | 발표, 홍보 |
| 손 | brass-bell | brass-bell | 손잡이 종 | 업무용 | 알림 |
| 손 | soft-serve | soft-serve | 딸기 소프트콘 | 일반 |  |
| 손 | wood-tambourine | wood-tambourine | 나무 탬버린 | 일반 |  |
| 손 | sand-timer | sand-timer | 작은 모래시계 | 업무용 | 마감 관리 |
| 손 | picnic-basket | picnic-basket | 소풍 바구니 | 일반 |  |

합계는 업무용 25개, 구분용 20개, Office 중복 8개, 일반 47개다.

## 부록 B. 신규 업무 소품 11개

스튜디오와 Office 어디에도 없는 업무 소품을 커밋 5d에서 새로 만든다. 노트북은 스튜디오 렌더러에 셰이더와 대체 SVG로만 있어 레시피 실행기로 옮길 수 없으므로 그 형상을 참고해 메시로 만든다.

| 소품 | 칸 | 대상 역할 |
|---|---|---|
| 차트판 | 손 | 데이터 분석, 보고서 |
| 계산기 | 손 | 재무, 견적 |
| 동전 주머니 | 목 | 비용 관리, 정산 |
| 지구본 | 손 | 번역, 해외 업무 |
| 자물쇠 | 손 | 보안, 권한 관리 |
| 스마트폰 | 손 | 고객 응대, 연락 |
| 클립보드 | 손 | 업무 정리, 점검표 |
| 탁상 달력 | 손 | 일정, 예약 |
| 확성기 | 손 | 홍보, 공지 |
| 접은 신문 | 손 | 뉴스 요약, 동향 조사 |
| 노트북 | 손 | 개발, 문서 작성 |

## 부록 C. 아바타 캡처 규격

캡처 규격 번호 `CAPTURE_VERSION`은 1이다. 1로 찍은 아바타가 배포된 적이 없으므로 `main`에 병합하기 전까지는 캡처 결과가 바뀌어도 1을 유지하고, 병합한 뒤 결과를 바꾸는 변경부터 번호를 올린다. 팔을 고치기 전의 이 브랜치로 개발용 DB에 저장한 아바타는 외형을 다시 저장해야 새 모양으로 바뀐다. `packages/moldy-character/catalog/generate.mjs`가 같은 값을 `backend/app/schemas/office_appearance_catalog.py`에 출력하고 `check`가 두 값이 다르면 실패한다.

| 항목 | 값 |
|---|---|
| 무대 | `createStage("avatar")`, 상반신 정사영 구도, 고정 조명, 그림자 맵 1024 |
| 구도 | 머리 위 장식 끝 위 여백 6%, 입 위치를 원 중심에, 최소 반 높이 0.8 |
| 자세 | `holdUp`, 손 소품을 몸 앞으로 들어 올림 |
| 크기와 형식 | 512px 직접 렌더, PNG |
| 시각과 표정 | 시각 0.5초 고정, 기본 표정 |
| 시간 제한 | 이미지 한 장마다 10초, 넘으면 `timeout` 실패 |
| 무대 재사용 | 같은 규격의 캡처는 무대 하나를 순서대로 쓰고 30초 동안 쓰지 않으면 해제 |
| 화소 비율 하한 | 0.071, 배경과 다른 화소의 비율이 이보다 작으면 `empty` 실패 |

화소 비율 하한은 시트의 서로 다른 외형 43종과 가장 작은 조합(mini, 머리 위와 소품 칸 없음) 중 최솟값 0.1429(파티 모자)의 50%를 내림한 값이다. 측정은 `node packages/moldy-character/scripts/avatar-sheet.mjs --out <dir>`로 한다.

### 배경 후보와 대비 기준

배경은 아래 후보를 순서대로 보고 몸 색과의 CIE76 색차(ΔE)가 25 이상인 첫 색을 쓴다. 기준을 넘는 후보가 없으면 색차가 가장 큰 후보를 쓴다. 임의 색도 같은 계산으로 고른다.

| 순서 | 후보 | 쓰임 |
|---|---|---|
| 1 | `#f4ede3` 크림 | 기본 |
| 2 | `#e3edf7` 하늘 | 크림과 가까운 색 |
| 3 | `#f6e8ee` 분홍 | 크림·하늘과 가까운 색 |
| 4 | `#3f4b5c` 남회색 | 밝은 색 전체 |

색 프리셋 9종과 ID 기본 색 6종은 모두 크림을 쓴다. 크림과의 색차가 가장 작은 색은 `#9aa3ad`(30.0)와 `#efa8ad`(32.0)다.

| 몸 색 | 크림 | 하늘 | 분홍 | 남회색 |
|---|---|---|---|---|
| `#5fd6b4` | 45.1 | 44.7 | 50.3 | 65.1 |
| `#4cc3c9` | 42.4 | 36.6 | 43.7 | 51.5 |
| `#8fd36a` | 58.8 | 65.7 | 66.8 | 83.4 |
| `#7cbcf0` | 43.4 | 33.0 | 38.5 | 47.6 |
| `#b49ce0` | 49.8 | 42.6 | 42.2 | 47.8 |
| `#ffaf85` | 39.9 | 49.5 | 42.1 | 69.4 |
| `#f6a3c6` | 40.7 | 40.8 | 34.6 | 57.4 |
| `#f0d264` | 52.6 | 63.9 | 59.7 | 87.1 |
| `#9aa3ad` | 30.0 | 26.7 | 28.0 | 35.5 |
| `#68c9a6` | 42.5 | 42.8 | 47.7 | 60.1 |
| `#74b8ca` | 36.0 | 28.8 | 34.9 | 43.1 |
| `#a9bd76` | 39.6 | 47.4 | 46.8 | 64.5 |
| `#dba877` | 36.4 | 45.9 | 40.2 | 61.6 |
| `#b098ce` | 44.8 | 38.5 | 37.8 | 42.3 |
| `#efa8ad` | 32.0 | 36.1 | 28.9 | 55.4 |

### 손 소품이 보이는 정도

512px 캡처에서 소품 없음과 다른 화소 중 원형 자르기 안의 화소를 캐릭터 화소(70,620)로 나눈 값이다. 편집기 구도 값은 팔 형상을 바꾸기 전 256px 편집기에서 잰 값(캐릭터 18,827화소 대비, `fixtures/avatar-hand-editor.json`)이고 통과 기준으로만 쓴다. 아바타 캡처 값은 팔 형상을 바꾼 뒤 다시 쟀다.

| 소품 | 편집기 구도 | 아바타 캡처 |
|---|---|---|
| 책 | 3.21% | 4.44% |
| 잎 코스터 | 1.25% | 1.58% |
| 돋보기 | 1.99% | 2.48% |
| 머그 | 1.50% | 2.30% |
| 완두콩 쿠션 | 4.03% | 7.33% |
| 연필 | 1.16% | 1.38% |
| 렌치 | 1.83% | 2.18% |

### 캡처 시간

같은 기기(Apple M3 Ultra, macOS), Playwright Chromium 148.0.7778.96, SwiftShader에서 참조 스크립트와 패키지 캡처를 번갈아 3회씩 쟀다. 회차마다 6번 캡처하고 두 번째 이후 값을 모아 중앙값을 비교한다.

| 측정 | 명령 | 중앙값 |
|---|---|---|
| 참조 | `RENDER_SIZE=512 node scripts/rooms_verify/capture-time-reference.mjs <repo> <office-url> sw characters/baseline-entry.ts 1 <out>` | 425ms |
| 패키지 캡처 | `node packages/moldy-character/scripts/capture-time.mjs --out <file>` | 431ms(참조의 101%) |
