# 수가·정책 레이더

재활의학과의원 총괄실장(개발자 아님)을 위한 도구.
보건복지부·건강보험심사평가원(심평원) 등 공식 사이트에 올라오는 수가·급여기준·정책 관련 새 글을
매일 자동으로 모아, 한 페이지에서 날짜순으로 보고 검색하고 걸러 볼 수 있게 한다.

## 구성과 실행

- `collect.py` 수집 (+ 분류·규칙 판정) → `data/items.json`, `data/status.json`, `data/judgments.json`, `logs/collect-날짜.log`
  - `python collect.py --classify-only`: 사이트 접속 없이 keywords.yaml로 다시 분류·판정만
- `build.py` + `page_template.html` → `docs/index.html` (데이터를 페이지 안에 넣음, 더블클릭으로 열림, noindex)
- `sources.yaml` 소스 목록, `keywords.yaml` 분류·판정 신호·내용 검토·감시할 고시 (사용자가 메모장으로 고침)
- `profile.md` 의원 프로필, `criteria.md` 판단 기준(기준 버전) — 페이지는 판정 세 칸(꼭 볼 것 / 확인 필요 / 필요없음은 접힘)
- `notify.py`: 텔레그램 알림. 마지막 수집의 새 글 중 판정 "꼭 볼 것"(최대 10건), 같은 소스 2회 연속 실패 시 실패 알림.
  토큰·대화방은 .env(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID), 보낸 기록은 data/notify_state.json.
  `--test` 시험 메시지, `--find-chat` 대화방 번호 찾아 .env에 기록
- `run.bat`: 수집 → 페이지 생성 → 알림 → `data/`·`docs/`만 자동 커밋하고 GitHub에 push. 출력은 `logs/run.log`.
  `run.bat --build-only`는 사이트 접속·커밋·push 없이 페이지만
- 공개 저장소 github.com/junnychae/policy-radar, GitHub Pages는 main 브랜치 `docs/` 폴더
  → https://junnychae.github.io/policy-radar/
- 윈도우 작업 스케줄러 작업 `PolicyRadar`: 매일 09:00 run.bat 실행 (꺼져 있었으면 켜진 뒤 실행, 일반 권한)
- AI 판정 (판정은 Claude 데스크톱 앱 예약 작업, 스크립트는 준비·검사만):
  `prepare_ai.py` → `data/ai_inbox.json` → AI가 `ai_instructions.md`대로 `data/ai_outbox.json` 작성 → `apply_ai.py` → `build.py`
  - 설정은 keywords.yaml `AI 판정` (비교모드 켜기/끝나는 날, 본문 글자 수, 사이트당 원문 읽기 한도)
  - 내 과거 판정 예시는 `data/feedback.json` (+ 정한주체 '나')에서 최대 40건
  - `lock.py` 잠금(radar.lock): run.bat('run')과 AI 판정('ai', prepare~apply 동안)이 겹치지 않게. 3시간 지나면 자동 해제
  - collect.py가 RSS 요약을 `data/rss_summaries.json`에 임시 보관(AI 판정 끝나면 지움)
  - Claude 앱 예약 작업 `policy-radar-ai-judging`: 매일 09:30(실제 09:41) prepare → 판정 → apply → `run.bat --after-ai`
    (`--after-ai`: 수집 없이 페이지·알림(AI가 꼭 볼 것으로 올린 새 글만 추가 발송)·커밋·push). 앱이 꺼져 있으면 다음 실행 때 돈다.
  - run.bat은 다른 폴더에서 실행될 수 있으니 항상 전체 경로로 부른다: `cmd /c ""D:\Claude code\policy-radar
un.bat" --after-ai"`
- 내 판정 (토큰·서버 없이 GitHub 이슈를 우편함으로):
  - 페이지: 확인 필요 글에 필요/불필요 버튼, 다른 칸엔 '판정 바꾸기'. 누르면 브라우저(localStorage)에 임시 저장되고 바로 칸 이동.
    '판정 보내기 (n건)' → 제목 `[radar-feedback]` 새 이슈 화면(본문에 ```radar 블록, 한 번에 30건)이 열리고 사용자가 등록.
  - `fetch_feedback.py`(run.bat 수집 직후): gh로 열린 이슈 중 제목이 [radar-feedback]이고 작성자가 gh 로그인 계정인 것만 읽어
    `data/feedback.json`(글 번호, 제목, 판정, 시각, 그때의 AI 판정·추측, 검수 여부, 이슈 번호)과 judgments.json(정한주체 '나')에 합치고 이슈를 닫음. 다른 사람 이슈는 무시.
  - `audit.py`: 주 1회(ISO 주) 필요없음에서 무작위 5건 → `data/audit.json`, 페이지에서 '검수' 표시로 확인 필요 칸에 섞임
  - 페이지 맨 아래 주별 통계: 확인 필요 건수, 내 판정과 AI 추측 일치율, 검수에서 필요로 뒤집힌 건수
  - 페이지를 로컬에서 시험할 때는 `.claude/launch.json`의 radar-page(127.0.0.1:8765, docs 폴더). 미리보기의 file:// 화면은 브라우저 저장소가 막혀 버튼 시험이 안 됨
- 소스 점검 기록: `notes/source-audit.md`

## 규칙

- 사용자에게는 항상 한국어로, 전문용어는 풀어서 설명한다.
- 구조는 단순하게 한다. 파이썬 스크립트, JSON 파일, 정적 HTML 한 장. 서버, 데이터베이스, 유료 서비스는 쓰지 않는다.
- 공식 RSS나 Open API가 있으면 그것을 먼저 쓰고, 없을 때만 목록 페이지를 읽는다.
- 사이트에 부담을 주지 않는다. 소스당 하루 1~2회, 요청 사이 1초 이상 간격. robots.txt가 막은 경로는 수집하지 않는다.
- 저장하는 것은 제목, 날짜, 기관, 분류, 원문 링크, 그리고 **판정과 한 줄 이유**다. 본문 원문과 첨부파일은 복제하지 않는다.
  - 판정은 `data/judgments.json`에 글 번호별로: 판정(꼭 볼 것/확인 필요/필요없음), 이유(한 줄), 정한주체(규칙/AI/나), 기준버전, 정한시각.
    한 줄 이유는 판단 근거를 요약한 문장이며, 본문을 옮겨 적지 않는다.
  - '내용 검토' 대상 고시는 복지부 RSS의 주요내용 요약을 키워드 대조에만 잠깐 쓰고 버린다.
    저장은 판단 결과(review), 걸린 키워드(review_hits), 고시 번호(notice_no)만 한다. 요약 문장은 저장하지 않는다.
  - API가 주는 예고 기간·발령일·시행일 같은 날짜 항목은 저장한다.
  - AI 판정용 임시 파일(`data/ai_inbox.json`, `data/ai_outbox.json`, `data/rss_summaries.json`)에는 RSS 요약과
    원문 앞부분(1,500자, robots.txt가 허용한 사이트만, 글마다 한 번)이 잠깐 들어간다. 이 파일들은 git에 올리지 않고,
    inbox와 요약 보관분은 apply_ai.py가 끝나면 지운다. 복지부 글 상세(/board.es)는 robots.txt 금지라 읽지 않는다.
- 판정 기준은 `criteria.md`(기준 버전 표기), 의원 정보는 `profile.md`, 신호 단어는 `keywords.yaml`의 `판정`에 둔다.
  criteria.md와 keywords.yaml의 신호 단어는 항상 같게 유지하고, 기준을 바꾸면 버전을 올린다.
- **내 판정('나')은 규칙·AI보다 항상 우선한다.** 규칙 판정은 AI나 사람이 정한 판정을 덮어쓰지 않는다. '감시할 고시'는 제목 신호만으로 필요없음이 되지 않는다(내용 검토 '관련 없음'은 예외).
- AI 판정은 사람('나') 판정을 건드리지 않는다. '감시할 고시'를 AI가 필요없음으로 내면 확인 필요로 바꾼다.
  단, 규칙의 내용 검토(RSS 요약 대조)도 '관련 없음'이면 필요없음 허용(요약·AI 둘 다 관련 없음, 2026-11-26 결정).
  비교모드에서 규칙(꼭 볼 것/필요없음)과 AI가 다르면 확인 필요로 돌린다.
- 비밀번호와 API 인증값은 코드에 적지 않고 .env 파일에 두며, .env는 git에 올리지 않는다.
- 소스 하나가 실패해도 나머지 수집은 계속하고, 실패는 logs 폴더에 남긴다.
- 한 단계가 끝나면 실제로 실행해 결과를 보여주고 git 커밋을 남긴다.
