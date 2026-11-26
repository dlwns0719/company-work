---
description: 정해 둔 출처에서 새 기사·영상을 모아 독자 프로필·우선순위 기준으로 점수·등급을 매긴 일일 보고서를 쓴다(daily). 출처·독자·우선순위는 브랜치의 records/research/ 에서 채운다.
---

프로젝트 하네싱 체인에 따라 작업한다.

## 실행 순서

1. `GUIDE.md` 를 Read 로 읽는다 (라우팅 테이블).
2. `guides/GUIDE_CORE.md` 를 Read 로 읽는다 (공통 규칙).
3. `guides/research.md` 를 Read 로 읽는다 (skill).
4. `records/research/sources.json`·`profile.md`·`priorities.md` 가 없으면 진행하지 않고 guides/research.md §처음 설정 을 안내한다.
5. daily Step 을 **순서대로** 실행한다: 1 수집(기사 원문 + 영상 정리본) → 1.5 주간 Top 5(월요일) → 2 맥락 로드(프로필·우선순위) → 3 C·E·F 평가 → 4 등급(규칙대로) → 5 보고서·원장·본 기사 기록.
   - `--auto` 면 guides/research.md §자동 모드를 따른다 (묻지 않음, 쓰기 경로 제한).
6. 보고 전 `guides/GUIDE_CORE.md` §5 Self-Check 를 출력한다.

## 인자

`daily [YYYY-MM-DD] [--auto]`. 모드가 없으면 daily, 날짜가 없으면 오늘.

사용자가 전달한 인자:

```text
$ARGUMENTS
```
