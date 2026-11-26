"""수가·정책 레이더 - AI 판정 준비

AI(Claude 데스크톱 앱 예약 작업)가 판정할 글을 모아 data/ai_inbox.json을 만든다.
스크립트는 준비만 하고, 판정은 하지 않는다. (지시문: ai_instructions.md)

넘기는 글
- 아직 AI·사람 판정이 없는 '확인 필요' 글
- '감시할 고시'에 해당하는 글
- (설정이 켜져 있으면, 처음 2주) 규칙이 이미 정한 글도 함께 → 규칙과 AI가 다르면 apply_ai가 확인 필요로 돌림

글마다 넣는 것: 글 번호, 제목, 기관, 게시판, 게시일, 링크, 지금 판정, RSS 요약(있으면),
원문 본문 앞부분(그 사이트 robots.txt가 허용할 때만, 글마다 한 번).
그리고 data/feedback.json의 내 과거 판정 중 최근 것·제목이 비슷한 것을 최대 40건 예시로 넣는다.

ai_inbox.json에는 본문 일부가 들어가므로 git에 올리지 않고, apply_ai.py가 끝나면 지운다.
실행 중에는 잠금(radar.lock, 이름 'ai')을 걸고, apply_ai.py가 끝날 때 푼다.

실행: python prepare_ai.py
"""

import html
import json
import os
import re
import sys
import urllib.parse
from datetime import date

import yaml

import collect
import lock

ROOT = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(ROOT, "data", "ai_inbox.json")
OUTBOX = os.path.join(ROOT, "data", "ai_outbox.json")
FEEDBACK = os.path.join(ROOT, "data", "feedback.json")
MAX_EXAMPLES = 40
log = collect.log


def settings():
    with open(collect.KEYWORDS_FILE, encoding="utf-8") as f:
        cfg = (yaml.safe_load(f) or {}).get("AI 판정") or {}
    end = str(cfg.get("함께 보기 끝나는 날") or "")
    compare = bool(cfg.get("규칙 글도 함께 보기")) and (not end or date.today().isoformat() <= end)
    return {
        "compare": compare,
        "compare_end": end,
        "body_chars": int(cfg.get("본문 최대 글자") or 1500),
        "body_per_site": int(cfg.get("하루 원문 읽기 최대(사이트당)") or 40),
        "max_items": int(cfg.get("한 번에 최대 글 수") or 200),
    }


# ---------------------------------------------------------------- 원문 본문 앞부분

def page_text(fragment):
    fragment = re.sub(r"(?is)<(script|style).*?</\1>", " ", fragment)
    fragment = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>", "\n", fragment)
    text = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    text = re.sub(r"[ \t 　]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def body_lawmaking(page):
    """국민참여입법센터 입법·행정예고 공개 페이지: 공고문·개정이유·주요내용 부분."""
    start = page.find('class="detailContent"')
    if start < 0:
        return ""
    end = page.find("detailContent 끝", start + 10)
    return page_text(page[start:end if end > 0 else start + 20000].split(">", 1)[-1])


def body_hira(page):
    """심평원 게시글: 제목·부서·첨부 목록 다음의 본문."""
    start = page.find('class="viewCont"')
    if start < 0:
        return ""
    end = page.find('class="btn_view"', start)
    text = page_text(page[start:end if end > 0 else start + 30000].split(">", 1)[-1])
    marker = "첨부파일명이 한글로 되어있는 경우 다운로드시 확인해 주세요."
    return text.split(marker, 1)[-1].strip() if marker in text else text


BODY_READERS = {
    "opinion.lawmaking.go.kr": body_lawmaking,
    "www.hira.or.kr": body_hira,
}


def read_body(fetcher, url, limit):
    """robots.txt가 허용할 때만 원문을 한 번 읽어 앞부분을 돌려준다. (본문, 출처 설명)"""
    host = urllib.parse.urlsplit(url).netloc
    reader = BODY_READERS.get(host)
    if reader is None:
        # 복지부 글 상세(/board.es)는 robots.txt가 막고 있음 → 확인만 하고 읽지 않음
        try:
            allowed = fetcher._robots_for(url).can_fetch(fetcher.user_agent, url)
        except collect.SourceError:
            allowed = False
        return "", ("robots.txt가 막아 원문을 읽지 않음" if not allowed else "본문 읽는 방법이 없는 사이트")
    try:
        page = fetcher.get(url).decode("utf-8", "replace")
    except collect.SourceError as e:
        return "", f"원문을 읽지 못함 ({e})"
    text = reader(page)
    return (text[:limit], "원문 페이지 앞부분") if text else ("", "원문에서 본문을 찾지 못함")


# ---------------------------------------------------------------- 내 과거 판정 예시

def bigrams(text):
    t = collect.normalize(text)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def pick_examples(inbox_titles, judgments, items):
    """data/feedback.json + 내가 정한 판정 중, 최근 것 절반 + 제목이 비슷한 것 절반 (최대 40건)."""
    pool = []
    for fb in collect.load_json(FEEDBACK, []):
        if fb.get("판정") and fb.get("제목"):
            pool.append(fb)
    for k, j in judgments.items():
        if j.get("정한주체") == "나" and k in items and not any(p.get("id") == k for p in pool):
            pool.append({"id": k, "제목": items[k]["title"], "판정": j["판정"],
                         "이유": j.get("이유", ""), "정한시각": j.get("정한시각", "")})
    if not pool:
        return []
    recent = sorted(pool, key=lambda p: p.get("시각") or p.get("정한시각", ""), reverse=True)[:MAX_EXAMPLES // 2]
    grams = [bigrams(t) for t in inbox_titles]

    def similarity(p):
        g = bigrams(p["제목"])
        return max((len(g & h) / (len(g | h) or 1) for h in grams), default=0)

    rest = sorted((p for p in pool if p not in recent), key=similarity, reverse=True)
    return (recent + rest)[:MAX_EXAMPLES]


# ---------------------------------------------------------------- 준비

def main():
    sys.stdout.reconfigure(errors="replace")
    collect.setup_logging(collect.now_kst().strftime("%Y-%m-%d"))
    if not lock.acquire("ai", 540):  # 9시 수집이 돌고 있으면 최대 9분 기다림
        print(f"[AI 준비] 다른 작업이 실행 중이라 시작하지 않음: {lock.describe()}")
        return 4
    try:
        return prepare()
    except Exception:
        lock.release("ai")
        raise


def prepare():
    opts = settings()
    rules = collect.load_rules()
    items = {it["id"]: it for it in collect.load_json(collect.ITEMS_FILE, [])}
    judgments = collect.load_json(collect.JUDGMENTS_FILE, {})
    summaries = collect.load_json(collect.SUMMARY_CACHE_FILE, {})
    old_inbox = {g["id"]: g for g in collect.load_json(INBOX, {}).get("글", [])}  # 지난번에 읽은 본문 재사용

    picked = []
    for it in items.values():
        j = judgments.get(it["id"]) or {}
        if j.get("정한주체") in ("AI", "나"):
            continue
        watch = any(k in collect.normalize(it["title"]) for k in rules["감시"])
        verdict = j.get("판정", "확인 필요")
        if verdict == "확인 필요" or watch:
            priority = 0 if verdict == "확인 필요" else 1
        elif opts["compare"] and j.get("정한주체") == "규칙":
            priority = 2
        else:
            continue
        picked.append((priority, it, j, watch))
    # 확인 필요 → 감시할 고시 → (비교용) 규칙이 정한 글, 같은 순위에서는 최신 글 먼저
    picked.sort(key=lambda x: (x[0], [-ord(c) for c in x[1]["published"]]))
    picked = picked[:opts["max_items"]]

    s = yaml.safe_load(open(collect.SOURCES_FILE, encoding="utf-8")).get("공통", {})
    fetcher = collect.Fetcher(s.get("접속자이름", "policy-radar"), float(s.get("요청간격_초", 1.5)),
                              float(s.get("대기시간_초", 20)))
    reads = {}
    entries = []
    for priority, it, j, watch in picked:
        body, body_src = "", ""
        prev = old_inbox.get(it["id"])
        if prev and prev.get("본문출처"):
            body, body_src = prev.get("본문앞부분", ""), prev["본문출처"]
        else:
            host = urllib.parse.urlsplit(it["url"]).netloc
            if host in BODY_READERS and reads.get(host, 0) >= opts["body_per_site"]:
                body_src = "오늘 원문 읽기 한도를 넘어 읽지 않음"
            else:
                if host in BODY_READERS:
                    reads[host] = reads.get(host, 0) + 1
                body, body_src = read_body(fetcher, it["url"], opts["body_chars"])
        entries.append({
            "id": it["id"],
            "제목": it["title"],
            "기관": it["agency"],
            "게시판": it["board"],
            "게시일": it["published"],
            "링크": it["url"],
            "예고기간": f"{it['period_start']} ~ {it['period_end']}" if it.get("period_end") else "",
            "감시할고시": watch,
            "지금판정": {"판정": j.get("판정", "확인 필요"), "이유": j.get("이유", ""), "정한주체": j.get("정한주체", "")},
            "RSS요약": summaries.get(it["id"], ""),
            "본문앞부분": body,
            "본문출처": body_src,
        })

    inbox = {
        "안내": "ai_instructions.md를 따라 판정하고, 결과는 data/ai_outbox.json에만 쓰세요.",
        "만든시각": collect.now_kst().strftime("%Y-%m-%d %H:%M"),
        "기준버전": collect.criteria_version(),
        "비교모드": opts["compare"],
        "비교모드끝": opts["compare_end"],
        "내 과거 판정 예시": pick_examples([e["제목"] for e in entries], judgments, items),
        "글": entries,
    }
    collect.save_json_atomic(INBOX, inbox)
    if os.path.exists(OUTBOX):
        os.remove(OUTBOX)  # 지난 결과가 섞이지 않게

    by_pri = [sum(1 for p in picked if p[0] == k) for k in (0, 1, 2)]
    with_body = sum(1 for e in entries if e["본문앞부분"])
    with_sum = sum(1 for e in entries if e["RSS요약"])
    msg = (f"AI에게 넘길 글 {len(entries)}건 (확인 필요 {by_pri[0]}, 감시할 고시 {by_pri[1]}, "
           f"비교용 규칙 판정 {by_pri[2]}) / RSS 요약 {with_sum}건, 원문 앞부분 {with_body}건 "
           f"(원문 읽은 횟수: {', '.join(f'{h} {n}' for h, n in reads.items()) or '없음'})")
    log.info("[AI 준비] %s", msg)
    print(f"[AI 준비] {msg}")
    print(f"[AI 준비] → data/ai_inbox.json, 예시 {len(inbox['내 과거 판정 예시'])}건, "
          f"비교모드 {'켜짐 (~' + opts['compare_end'] + ')' if opts['compare'] else '꺼짐'}")
    if not entries:
        os.remove(INBOX)
        lock.release("ai")
        print("[AI 준비] 넘길 글이 없어 inbox를 만들지 않음, 잠금 풀림")
    return 0


if __name__ == "__main__":
    sys.exit(main())
