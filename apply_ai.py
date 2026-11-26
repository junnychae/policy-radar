"""수가·정책 레이더 - AI 판정 검사·반영

AI가 쓴 data/ai_outbox.json을 검사해 data/judgments.json에 합친다.

검사·반영 규칙
- 형식이 틀린 항목, inbox에 없던 글 번호는 버리고 로그(logs/apply_ai-날짜.log)에 남긴다.
- 내가 정한 판정(정한주체 '나')이 있는 글은 건드리지 않는다.
- '감시할 고시' 글이 '필요없음'으로 오면 '확인 필요'로 바꾼다.
  단, 규칙의 내용 검토(복지부 RSS 요약 대조)도 '관련 없음'이었으면 필요없음을 허용한다 (실장님 결정 2026-11-26).
- 비교모드(처음 2주)에서 규칙이 꼭 볼 것/필요없음으로 정했던 글을 AI가 다르게 보면 '확인 필요'로 돌린다.
- 끝나면 ai_inbox.json을 지우고, 잠금(radar.lock, 'ai')을 푼다. 반영한 글의 RSS 요약 임시 보관분도 지운다.

ai_outbox.json 형식:
  {"판정": [{"id": "글 번호", "판정": "꼭 볼 것|확인 필요|필요없음", "이유": "한 줄", "확신": "높음|보통|낮음"}, ...]}

실행: python apply_ai.py
"""

import logging
import os
import sys

import collect
import lock

ROOT = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(ROOT, "data", "ai_inbox.json")
OUTBOX = os.path.join(ROOT, "data", "ai_outbox.json")
VERDICTS = ("꼭 볼 것", "확인 필요", "필요없음")
CONFIDENCE = ("높음", "보통", "낮음")
MAX_REASON = 80  # 한 줄 이유는 40자 안팎으로 요청하지만, 80자까지는 받아 준다

log = logging.getLogger("apply_ai")


def setup_log():
    os.makedirs(collect.LOG_DIR, exist_ok=True)
    h = logging.FileHandler(os.path.join(collect.LOG_DIR, f"apply_ai-{collect.now_kst():%Y-%m-%d}.log"),
                            encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def check(entry, inbox_ids):
    """형식 검사. 문제가 있으면 이유 문자열, 없으면 None."""
    if not isinstance(entry, dict):
        return "항목이 객체 형식이 아님"
    if entry.get("id") not in inbox_ids:
        return f"inbox에 없던 글 번호: {entry.get('id')!r}"
    if entry.get("판정") not in VERDICTS:
        return f"판정 값이 틀림: {entry.get('판정')!r}"
    reason = entry.get("이유")
    if not isinstance(reason, str) or not reason.strip():
        return "이유가 비어 있음"
    if len(reason.strip()) > MAX_REASON:
        return f"이유가 너무 김 ({len(reason.strip())}자)"
    if entry.get("확신") not in CONFIDENCE:
        return f"확신 값이 틀림: {entry.get('확신')!r}"
    return None


def summary_says_unrelated(item, items):
    """규칙의 '내용 검토'(복지부 RSS 요약 대조)가 이 글을 '관련 없음'으로 봤는지.
    심평원 공지처럼 같은 고시 번호의 복지부 고시 결과를 이어받은 경우도 포함."""
    if not item:
        return False
    if item.get("review"):
        return item["review"] == "관련 없음"
    origin = items.get(item.get("review_from") or "")
    return bool(origin) and origin.get("review") == "관련 없음"


def main():
    sys.stdout.reconfigure(errors="replace")
    setup_log()
    info = lock.read()
    if info and info.get("owner") != "ai" and not lock._stale(info):
        print(f"[AI 반영] 다른 작업이 실행 중이라 반영하지 않음: {lock.describe()}")
        return 4
    if not os.path.exists(INBOX):
        print("[AI 반영] data/ai_inbox.json이 없음 — prepare_ai.py를 먼저 실행해야 함")
        return 1
    inbox = collect.load_json(INBOX, {})
    sent = {g["id"]: g for g in inbox.get("글", [])}
    try:
        outbox = collect.load_json(OUTBOX, None)
    except ValueError as e:
        log.error("ai_outbox.json을 읽을 수 없음 (JSON 형식 오류): %s", e)
        print(f"[AI 반영] ai_outbox.json 형식 오류라 반영하지 않음: {e}")
        return 1
    if not isinstance(outbox, dict) or not isinstance(outbox.get("판정"), list):
        log.error("ai_outbox.json이 없거나 '판정' 목록이 없음")
        print("[AI 반영] ai_outbox.json이 없거나 '판정' 목록이 없어 반영하지 않음 (inbox는 그대로 둠)")
        return 1

    rules = collect.load_rules()
    judgments = collect.load_json(collect.JUDGMENTS_FILE, {})
    now = collect.now_kst().strftime("%Y-%m-%d %H:%M")
    version = inbox.get("기준버전") or collect.criteria_version()
    compare = bool(inbox.get("비교모드"))
    items = {it["id"]: it for it in collect.load_json(collect.ITEMS_FILE, [])}
    stats = {"반영": 0, "버림": 0, "내 판정이라 건너뜀": 0, "감시할 고시라 확인 필요로": 0,
             "감시할 고시지만 요약·AI 모두 관련 없음": 0, "규칙과 달라 확인 필요로": 0, "중복": 0}
    seen = set()
    applied = []

    for entry in outbox["판정"]:
        problem = check(entry, sent)
        if problem:
            stats["버림"] += 1
            log.warning("버림: %s | %s", problem, str(entry)[:200])
            continue
        gid = entry["id"]
        if gid in seen:
            stats["중복"] += 1
            log.warning("버림: 같은 글 번호가 두 번 옴 %s", gid)
            continue
        seen.add(gid)
        old = judgments.get(gid) or {}
        if old.get("정한주체") == "나":
            stats["내 판정이라 건너뜀"] += 1
            continue

        ai_verdict, reason = entry["판정"], entry["이유"].strip()
        verdict = ai_verdict
        if verdict == "필요없음" and sent[gid].get("감시할고시"):
            if summary_says_unrelated(items.get(gid), items):
                # 실장님 결정(2026-11-26): 고시 요약 대조(규칙)와 AI가 모두 관련 없다고 보면 필요없음 허용
                reason = f"요약·AI 모두 관련 없음 · AI: {reason}"
                stats["감시할 고시지만 요약·AI 모두 관련 없음"] += 1
            else:
                verdict = "확인 필요"
                reason = f"감시할 고시라 확인으로 올림 · AI: {reason}"
                stats["감시할 고시라 확인 필요로"] += 1
        rule_verdict = old.get("판정") if old.get("정한주체") == "규칙" else None
        if compare and rule_verdict in ("꼭 볼 것", "필요없음") and ai_verdict != rule_verdict and verdict != "확인 필요":
            reason = f"규칙({rule_verdict})·AI({ai_verdict})가 달라 확인 · AI: {entry['이유'].strip()}"
            verdict = "확인 필요"
            stats["규칙과 달라 확인 필요로"] += 1
        elif compare and rule_verdict in ("꼭 볼 것", "필요없음") and ai_verdict != rule_verdict:
            stats["규칙과 달라 확인 필요로"] += 1

        judgments[gid] = {
            "판정": verdict,
            "이유": reason,
            "정한주체": "AI",
            "기준버전": version,
            "정한시각": now,
            "확신": entry["확신"],
            "AI판정": ai_verdict,
            **({"규칙판정": old["판정"], "규칙이유": old.get("이유", "")} if old.get("정한주체") == "규칙" else {}),
        }
        applied.append(gid)
        stats["반영"] += 1

    missing = [g for g in sent if g not in seen]
    for g in missing:
        log.warning("AI 결과에 없는 글 (다음 차례에 다시 넘김): %s", g)

    collect.save_json_atomic(collect.JUDGMENTS_FILE, dict(sorted(judgments.items())))
    # 반영한 글의 RSS 요약 임시 보관분 지우기
    cache = collect.load_json(collect.SUMMARY_CACHE_FILE, {})
    collect.save_json_atomic(collect.SUMMARY_CACHE_FILE, {k: v for k, v in cache.items() if k not in applied})
    os.remove(INBOX)
    lock.release("ai")

    summary = ", ".join(f"{k} {v}" for k, v in stats.items() if v) + (f", 결과 없음 {len(missing)}" if missing else "")
    log.info("반영 끝: %s", summary)
    print(f"[AI 반영] {summary}")
    print("[AI 반영] ai_inbox.json 지움, 잠금 풀림. 페이지에 반영하려면 build.py (또는 다음 run.bat)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
