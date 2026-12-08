# ADR-030 채팅 URL을 바꿀 때 사이드바 선택 유지

상태: 적용됨

새 대화를 첫 메시지로 저장하면 채팅 화면을 다시 마운트하지 않고 URL을 실제 대화 주소로 바꾼다. Next.js의 `usePathname()`에는 잠시 이전 주소가 남아 사이드바가 새 대화를 선택할 수 없다.

사이드바는 경로 교체 이벤트의 주소를 임시로 쓰고, 라우터가 같은 주소를 반환하는 렌더에서 임시값을 지운다. 이렇게 하면 주소 일치를 확인한 뒤 상태를 비우기 위해 effect와 추가 렌더를 기다릴 필요가 없다. [채팅 탐색 회귀 테스트](../../frontend/tests/components/layout/chat-navigator.test.tsx)

이전 주소에서 복사한 탐색 상태가 뒤로 가기에 남지 않도록 새 주소로 승격할 때는 `window.history.replaceState(null, '', path)`를 호출한다. 인스턴스의 메서드를 거쳐야 Next.js도 주소 교체를 관찰한다. [뒤로 가기 회귀 테스트](../../frontend/src/lib/chat/__tests__/chat-route-replacement.test.ts)
