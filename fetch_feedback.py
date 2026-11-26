"""수가·정책 레이더 - 내 판정 받기 (GitHub 이슈 우편함)

페이지에서 '판정 보내기'를 누르면 GitHub 새 이슈 화면이 열리고, 등록하면 이슈가 하나 생긴다.
이 스크립트는 그 이슈를 읽어 data/feedback.json과 data/judgments.json에 합치고 이슈를 닫는다.

- 이 저장소의 '열린' 이슈 가운데, 제목이 [radar-feedback]으로 시작하고
  작성자가 이 컴퓨터의 gh 로그인 계정(나)인 것만 읽는다. 다른 사람이 쓴 이슈는 무시한다(닫지도 않음).
- 이슈 본문의 ```radar 블록만 읽는다:  글번호|판정(need/not)|시각|AI추측
- 내 판정은 규칙·AI보다 항상 우선한다 (judgments.json 정한주체 '나').
- gh가 없거나 로그인이 안 돼 있으면 아무것도 바꾸지 않고 로그만 남긴다.

실행: python fetch_feedback.py
"""

import json
import os
import re
import shutil
import subprocess
import sys

import yaml

import collect

ROOT = os.path.dirname(os.path.abspath(__file__))
FEEDBACK = os.path.join(ROOT, "data", "feedback.json")
AUDIT = os.path.join(ROOT, "data", "audit.json")
PREFIX = "[radar-feedback]"
VERDICT = {"need": "꼭 볼 것", "not": "필요없음"}
GUESS = {"need": "필요", "not": "불필요", "check-need": "확인(필요 쪽)", "check-not": "확인(불필요 쪽)",
         "check": "확인(추측 없음)", "none": ""}
LINE = re.compile(r"^([a-zA-Z_]+:[\w:./-]+)\|(need|not)\|(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})\|([a-z-]*)$")
log = collect.log


def gh_path():
    for p in (shutil.which("gh"), r"C:\Program Files\GitHub CLI\gh.exe"):
        if p and os.path.exists(p):
            return p
    return None


def gh(args):
    exe = gh_path()
    if not exe:
        raise RuntimeError("gh(GitHub CLI)를 찾을 수 없음")
    r = subprocess.run([exe] + args, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def repo_name():
    cfg = yaml.safe_load(open(collect.SOURCES_FILE, encoding="utf-8")) or {}
    return (cfg.get("공통") or {}).get("GitHub저장소", "junnychae/policy-radar")


def ai_guess(j):
    """지금 판정(규칙·AI)을 '그때의 AI 판정' 코드로 바꾼다."""
    if not j:
        return "none"
    v, reason = j.get("판정"), j.get("이유", "")
    if v == "꼭 볼 것":
        return "need"
    if v == "필요없음":
        return "not"
    if "[필요 쪽]" in reason:
        return "check-need"
    if "[불필요 쪽]" in reason:
        return "check-not"
    return "check"


def parse(body):
    """```radar 블록의 줄만 읽는다. 돌려주는 값: (올바른 줄 목록, 버린 줄 수)."""
    m = re.search(r"```radar\s*\n(.*?)```", body or "", re.S)
    if not m:
        return [], 0
    good, bad = [], 0
    for raw in m.group(1).splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("id|"):
            continue
        mm = LINE.match(raw)
        if mm:
            good.append(mm.groups())
        else:
            bad += 1
    return good, bad


def main():
    sys.stdout.reconfigure(errors="replace")
    collect.setup_logging(collect.now_kst().strftime("%Y-%m-%d"))
    try:
        me = gh(["api", "user", "--jq", ".login"]).strip()
        repo = repo_name()
        # 검색어 대신 열린 이슈를 받아 제목·작성자를 직접 확인한다
        issues = json.loads(gh(["issue", "list", "--repo", repo, "--state", "open", "--limit", "100",
                                "--json", "number,title,body,author,createdAt"]))
    except Exception as e:
        log.error("[내 판정 받기] GitHub 이슈를 읽지 못함: %s", e)
        print(f"[내 판정 받기] GitHub 이슈를 읽지 못해 건너뜀: {e}")
        return 0  # 수집 전체를 멈추지 않는다

    mine = [i for i in issues if i["title"].startswith(PREFIX) and (i.get("author") or {}).get("login") == me]
    others = [i for i in issues if i not in mine and i["title"].startswith(PREFIX)]
    for i in others:
        log.warning("[내 판정 받기] 다른 사람(%s)의 이슈 #%s 무시", (i.get("author") or {}).get("login"), i["number"])
    if not mine:
        print(f"[내 판정 받기] 받을 판정 없음 (내 이슈 0건{', 다른 사람 이슈 ' + str(len(others)) + '건 무시' if others else ''})")
        return 0

    items = {it["id"]: it for it in collect.load_json(collect.ITEMS_FILE, [])}
    judgments = collect.load_json(collect.JUDGMENTS_FILE, {})
    feedback = collect.load_json(FEEDBACK, [])
    audit_ids = {g for w in collect.load_json(AUDIT, {}).get("주별", {}).values() for g in w.get("글", [])}
    version = collect.criteria_version()
    by_id = {f["id"]: f for f in feedback}
    total, dropped = 0, 0

    for issue in sorted(mine, key=lambda i: i["createdAt"]):
        rows, bad = parse(issue["body"])
        dropped += bad
        applied = 0
        for gid, v, t, sent_guess in rows:
            if gid not in items:
                dropped += 1
                log.warning("[내 판정 받기] #%s 없는 글 번호 버림: %s", issue["number"], gid)
                continue
            old = judgments.get(gid) or {}
            # 그때의 AI 판정: 페이지가 보낸 값 우선, 없으면 지금(내 판정 전) 판정에서 계산
            before = old if old.get("정한주체") != "나" else {"판정": old.get("이전판정"), "이유": old.get("이전이유", "")}
            guess = sent_guess if sent_guess in GUESS and sent_guess != "none" else ai_guess(before)
            when = t.replace("T", " ")
            prev = by_id.get(gid)
            if prev and prev["시각"] > when:
                continue  # 더 최근에 정한 판정이 이미 있음
            entry = {"id": gid, "제목": items[gid]["title"], "판정": VERDICT[v], "시각": when,
                     "AI판정": before.get("판정") or "", "AI추측": GUESS.get(guess, ""),
                     "검수": gid in audit_ids, "이슈": issue["number"]}
            by_id[gid] = entry
            judgments[gid] = {
                "판정": VERDICT[v],
                "이유": f"실장님 판정 ({when})" + (" · 검수" if entry["검수"] else ""),
                "정한주체": "나",
                "기준버전": version,
                "정한시각": when,
                "이전판정": before.get("판정") or "",
                "이전이유": before.get("이유") or "",
                "이전정한주체": old.get("정한주체") if old.get("정한주체") != "나" else old.get("이전정한주체", ""),
            }
            applied += 1
        total += applied
        # 반영한 뒤 이슈를 닫는다 (형식이 틀려 0건이어도 닫고 이유를 남김)
        note = f"레이더에 반영했어요: {applied}건" + (f", 형식이 맞지 않아 버린 줄 {bad}건" if bad else "")
        try:
            gh(["issue", "close", str(issue["number"]), "--repo", repo, "--comment", note])
        except Exception as e:
            log.error("[내 판정 받기] 이슈 #%s 닫기 실패: %s", issue["number"], e)
        log.info("[내 판정 받기] 이슈 #%s: %s", issue["number"], note)

    feedback = sorted(by_id.values(), key=lambda f: f["시각"])
    collect.save_json_atomic(FEEDBACK, feedback)
    collect.save_json_atomic(collect.JUDGMENTS_FILE, dict(sorted(judgments.items())))
    print(f"[내 판정 받기] 이슈 {len(mine)}건에서 판정 {total}건 반영, 버린 줄 {dropped}건 → data/feedback.json (전체 {len(feedback)}건)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
