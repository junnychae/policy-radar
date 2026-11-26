"""수가·정책 레이더 - 주간 검수 뽑기

일주일에 한 번, '필요없음' 칸에서 무작위 5건을 뽑아 data/audit.json에 적는다.
페이지는 이 글들을 '검수' 표시와 함께 확인 필요 칸에 섞어 보여 준다.
실장님이 필요/불필요를 누르면, 걸러 내기가 잘 되고 있는지(필요없음인데 사실 필요했던 글) 알 수 있다.

- 주는 월요일 시작 (ISO 주). 이번 주에 이미 뽑았으면 아무것도 하지 않는다.
- 실장님이 직접 정한 글('나')은 뽑지 않는다.

실행: python audit.py   (run.bat이 매일 부르지만, 실제로 뽑는 건 주 1회)
"""

import os
import random
import sys

import collect

ROOT = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(ROOT, "data", "audit.json")
PICK = 5


def week_key(dt):
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def main():
    sys.stdout.reconfigure(errors="replace")
    collect.setup_logging(collect.now_kst().strftime("%Y-%m-%d"))
    now = collect.now_kst()
    week = week_key(now)
    audit = collect.load_json(AUDIT, {"주별": {}})
    if week in audit["주별"]:
        print(f"[검수] 이번 주({week}) 검수 글은 이미 뽑음: {len(audit['주별'][week]['글'])}건")
        return 0
    judgments = collect.load_json(collect.JUDGMENTS_FILE, {})
    pool = [k for k, j in judgments.items() if j.get("판정") == "필요없음" and j.get("정한주체") != "나"]
    picked = random.sample(pool, min(PICK, len(pool)))
    audit["주별"][week] = {"뽑은시각": now.strftime("%Y-%m-%d %H:%M"), "글": picked}
    collect.save_json_atomic(AUDIT, audit)
    collect.log.info("[검수] %s 검수 글 %d건 뽑음: %s", week, len(picked), ", ".join(picked))
    print(f"[검수] 이번 주({week}) 필요없음 {len(pool)}건 중 {len(picked)}건을 검수로 뽑음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
