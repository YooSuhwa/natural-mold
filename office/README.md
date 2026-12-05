# 몰디 오피스

1단계 시연 룸은 샘플 직원 여섯 명과 접수대 전서구를 표시한다. 저장소 루트에서 Node 22와 pnpm을 사용한다.

```sh
pnpm install --frozen-lockfile
pnpm --dir office dev
pnpm --dir office test
pnpm --dir office build
```

## 장면 검수

| 경로 | 확인할 내용 |
| --- | --- |
| `/office/` | 메시 직원의 기본 조감, 이름 또는 캐릭터 선택, 드래그 회전, 확대와 이전 시점 복귀 |
| `/office/?render=portrait` | 원본 SDF 캐릭터를 카메라 방향에 맞춰 평면에 표시한 같은 장면 |
| `/office/?render=compare` | 같은 사무실의 여섯 책상에 메시와 판 방식을 번갈아 배치한 장면 |
| `/office/?pose=reception` | ‘접수대’를 누르면 전서구와 방문 직원이 함께 보이는 구도 |
| `/office/?pose=meeting` | ‘회의석’을 누르면 발표자와 질문석이 함께 보이는 구도 |
| `/office/?measure` | 같은 화면 크기로 두 장면을 차례로 열어 GPU, 렌더링 해상도, 프레임 수, 평균 fps, p95 프레임 간격과 도형·텍스처 수를 표시 |

측정은 각 장면을 약 1초간 예열한 후 4.5초간 진행한다. 측정 중 페이지를 가리거나 창 크기를 바꾸면 다시 측정해야 한다. 기기 모델과 측정 결과를 함께 기록한다. 휴대전화에서는 데스크톱에서 빌드한 뒤 같은 네트워크에서 아래 미리보기 서버의 `/office/?measure`를 연다.

```sh
pnpm --dir office preview --host <Mac의-LAN-IP> --port 4373 --strictPort
```

## 원본

메시 몸체와 얼굴 UV는 프로젝트 소유자의 `3d-moldy/src/moldy.js`, 손과 젤리 재질은 `3d-moldy/src/jelly-hand.js`에서 옮겼다. 판 방식은 `mates-peruser/docs/preview/moldy.js`의 WebGL 렌더러를 사용한다. 가구는 `3d-moldy/src/office.js`와 [오피스 기획서](../docs/exec-plans/active/moldy-office-3d.html)를 기준으로 재배치했다. 전서구는 접수대 기준 그림을 보고 이 작업에서 모델링했다.
