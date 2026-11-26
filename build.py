"""수가·정책 레이더 - 페이지 만들기

data/items.json(모은 글)과 data/status.json(마지막 수집 결과)을 읽어
docs/index.html 한 장을 만든다. 데이터를 페이지 안에 직접 넣으므로
인터넷이나 서버 없이 더블클릭만으로 열린다.

실행: python build.py
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
ITEMS_FILE = os.path.join(ROOT, "data", "items.json")
STATUS_FILE = os.path.join(ROOT, "data", "status.json")
JUDGMENTS_FILE = os.path.join(ROOT, "data", "judgments.json")
SOURCES_FILE = os.path.join(ROOT, "sources.yaml")
KEYWORDS_FILE = os.path.join(ROOT, "keywords.yaml")
OUT_DIR = os.path.join(ROOT, "docs")  # GitHub Pages가 공개하는 폴더
OUT_FILE = os.path.join(OUT_DIR, "index.html")
KST = timezone(timedelta(hours=9))


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main():
    sys.stdout.reconfigure(errors="replace")
    items = load_json(ITEMS_FILE, [])
    status = load_json(STATUS_FILE, {})
    sources = [s for s in load_yaml(SOURCES_FILE).get("소스", []) if s.get("사용", True)]
    try:
        category_order = list((load_yaml(KEYWORDS_FILE).get("분류") or {}).keys())
    except Exception:
        category_order = []

    # 소스 목록에서 지운 소스(예: 시험용)의 수집 결과는 화면에 보이지 않게 한다
    source_ids = {s["id"] for s in sources}
    status_rows = [r for r in status.get("소스", []) if r["id"] in source_ids]

    # '새 글': 마지막 수집에서 처음 발견됐고, 그 소스를 처음 수집한 날 모은 기존 글이 아닌 것
    last_run = status.get("마지막수집")
    first_batch = {}
    for it in items:
        src = it["id"].split(":", 1)[0]
        first_batch[src] = min(first_batch.get(src, it["first_seen"]), it["first_seen"])
    # 판정(꼭 볼 것 / 확인 필요 / 필요없음)과 한 줄 이유, 누가 정했는지
    judgments = load_json(JUDGMENTS_FILE, {})
    versions = set()
    for it in items:
        j = judgments.get(it["id"]) or {}
        it["verdict"] = j.get("판정", "확인 필요")
        it["reason"] = j.get("이유", "아직 판정하지 않음")
        it["by"] = j.get("정한주체", "")
        it["ver"] = j.get("기준버전", "")
        versions.add(it["ver"])

    for it in items:
        src = it["id"].split(":", 1)[0]
        it["new"] =bool(last_run) and it["first_seen"] == last_run and it["first_seen"] != first_batch[src]
        it["source"] = src

    used = {c for it in items for c in it["categories"]}
    categories = [c for c in category_order if c in used] + sorted(used - set(category_order) - {"기타"})
    if "기타" in used:
        categories.append("기타")

    payload = {
        "items": items,
        "sources": [{"id": s["id"], "agency": s["기관"], "board": s["게시판"]} for s in sources],
        "categories": categories,
        "status": {"lastRun": last_run, "rows": status_rows},
        "builtAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "criteriaVersion": ", ".join(sorted(v for v in versions if v)),
    }
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    with open(os.path.join(ROOT, "page_template.html"), encoding="utf-8") as f:
        page = f.read().replace("__DATA__", data)
    os.makedirs(OUT_DIR, exist_ok=True)
    # GitHub Pages가 파일을 가공하지 않고 그대로 내보내게 하는 빈 표시 파일
    open(os.path.join(OUT_DIR, ".nojekyll"), "w").close()
    tmp = OUT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(page)
    os.replace(tmp, OUT_FILE)

    new_count = sum(it["new"] for it in items)
    counts = {v: sum(it["verdict"] == v for it in items) for v in ("꼭 볼 것", "확인 필요", "필요없음")}
    print(f"index.html을 만들었어요: 글 {len(items)}건 (" + ", ".join(f"{k} {n}" for k, n in counts.items()) + f"), 새 글 {new_count}건, 마지막 수집 {last_run}")
    print(f"열기: {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
