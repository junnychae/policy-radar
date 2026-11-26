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
    # 내용 검토 결과: 심평원 공지처럼 이어받은 글은 원래 복지부 고시의 결과를 보여 준다
    by_id = {it["id"]: it for it in items}
    for it in items:
        origin = by_id.get(it.get("review_from")) if not it.get("review") else it
        if origin and origin.get("review"):
            it["rv"] = origin["review"]
            it["rvHits"] = origin.get("review_hits", [])
            it["rvFrom"] = it is not origin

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
    print(f"index.html을 만들었어요: 글 {len(items)}건, 새 글 {new_count}건, 마지막 수집 {last_run}")
    print(f"열기: {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
