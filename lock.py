"""수가·정책 레이더 - 겹쳐 돌지 않게 하는 잠금

매일 수집(run.bat)과 AI 판정(prepare_ai → AI → apply_ai)이 동시에 돌면
같은 파일(data/judgments.json 등)을 함께 고칠 수 있어, 한쪽만 돌도록 잠금 파일 하나를 쓴다.

- 잠금 파일: radar.lock (git에 올리지 않음). 안에 누가, 언제 잠갔는지 적힌다.
- 3시간이 지난 잠금은 비정상 종료로 보고 자동으로 푼다.

명령줄:  python lock.py acquire <이름> [기다릴 초]   잠그기 (성공 0, 실패 1)
         python lock.py release <이름>               풀기
         python lock.py status                       현재 상태
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
LOCK_FILE = os.path.join(ROOT, "radar.lock")
STALE_SECONDS = 3 * 3600
KST = timezone(timedelta(hours=9))


def read():
    try:
        with open(LOCK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _stale(info):
    return info is None or time.time() - float(info.get("epoch", 0)) > STALE_SECONDS


def acquire(owner, wait_seconds=0):
    """잠금을 얻으면 True. 다른 쪽이 잠갔으면 wait_seconds 동안 30초마다 다시 시도한다."""
    deadline = time.time() + wait_seconds
    while True:
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"owner": owner, "pid": os.getpid(), "epoch": time.time(),
                           "time": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")}, f, ensure_ascii=False)
            return True
        except FileExistsError:
            info = read()
            if info and info.get("owner") == owner:
                return True  # 이미 내가 잠근 상태 (예: prepare_ai 후 apply_ai 전)
            if _stale(info):
                try:
                    os.remove(LOCK_FILE)
                except OSError:
                    pass
                continue
            if time.time() >= deadline:
                return False
            time.sleep(min(30, max(1, deadline - time.time())))


def release(owner):
    info = read()
    if info and info.get("owner") not in (owner, None):
        return False  # 남의 잠금은 풀지 않는다
    try:
        os.remove(LOCK_FILE)
    except OSError:
        pass
    return True


def describe():
    info = read()
    if not info:
        return "잠금 없음"
    state = " (3시간 넘음 → 다음에 자동으로 풀림)" if _stale(info) else ""
    return f"{info.get('owner')}이(가) {info.get('time')}에 잠금{state}"


def main():
    sys.stdout.reconfigure(errors="replace")
    args = sys.argv[1:]
    if not args or args[0] == "status":
        print(describe())
        return 0
    if args[0] == "acquire" and len(args) >= 2:
        wait = int(args[2]) if len(args) >= 3 else 0
        if acquire(args[1], wait):
            print(f"[잠금] {args[1]} 잠금 얻음")
            return 0
        print(f"[잠금] 다른 작업이 실행 중이라 시작하지 않음: {describe()}")
        return 1
    if args[0] == "release" and len(args) >= 2:
        ok = release(args[1])
        print(f"[잠금] {args[1]} 잠금 " + ("풀림" if ok else f"풀지 않음 (다른 작업의 잠금: {describe()})"))
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
