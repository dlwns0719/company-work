---
description: 세션 목록 동기화. 다른 Claude 계정이나 다른 CLI(Copilot, Codex 등)에서 쓴 세션을 지금 Claude 데스크톱 앱 계정의 세션 목록에 맞춘다. 같은 대화는 갱신하고 새 대화는 추가한다. 반영은 확인 후에만.
---

프로젝트 하네싱 체인에 따라 작업한다.

## 실행 순서

1. `GUIDE.md` 를 Read 로 읽는다 (라우팅 테이블).
2. `guides/GUIDE_CORE.md` 를 Read 로 읽는다 (공통 규칙).
3. `guides/session-sync.md` 를 Read 로 읽는다 (skill).
4. session-sync.md 의 Step 을 **순서대로** 실행한다. 각 Step 시작 시 무엇을 하는지 한 줄로 밝힌다.
   - 판정·변환·반영은 `scripts/session-sync/session_sync.py` 로만 한다. 앱 폴더의 파일을 손으로 고치지 않는다
   - `scan`·`verify`·`selftest` 는 바로 돌려도 된다. `apply`·`restore`·`exclude` 와 앱 종료는 사용자 확인 후에만 한다
   - 엔진이 모르는 CLI 는 가이드 §9 절차로 중립 형식을 만들어 붙인다
5. 보고 전 `guides/GUIDE_CORE.md` §5 Self-Check 를 출력한다.

## 인자

`[scan|apply|verify|restore|exclude|add-source] [옵션]` (선택). 없으면 미리보기부터 Step 순서대로 간다.

사용자가 전달한 인자:

```text
$ARGUMENTS
```
