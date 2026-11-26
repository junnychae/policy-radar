"""수가·정책 레이더 - 텔레그램 알림

매일 수집이 끝난 뒤 실행한다.
- 마지막 수집에서 새로 들어온 글 가운데 판정이 '꼭 볼 것'인 글이 있을 때만 보낸다 (최대 10건).
- 새 글이 없으면 보내지 않는다.
- 같은 소스가 이틀(두 번) 연속 수집에 실패하면 실패 알림을 보낸다.
- 같은 글은 두 번 보내지 않는다 (보낸 글 번호를 data/notify_state.json에 기록).
  9시 수집 직후 한 번, AI 판정 뒤(run.bat --after-ai) 한 번 더 실행되며, 두 번째에는 AI가 꼭 볼 것으로 올린 글만 보낸다.

인증값은 .env에 둔다:  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

실행: python notify.py              수집 결과를 보고 필요할 때만 보냄
      python notify.py --test       시험 메시지 한 통 보내기
      python notify.py --find-chat  봇에게 말을 건 대화방 번호를 찾아 .env에 적기
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
ITEMS_FILE = os.path.join(ROOT, "data", "items.json")
STATUS_FILE = os.path.join(ROOT, "data", "status.json")
STATE_FILE = os.path.join(ROOT, "data", "notify_state.json")
JUDGMENTS_FILE = os.path.join(ROOT, "data", "judgments.json")
MUST = "꼭 볼 것"
ENV_FILE = os.path.join(ROOT, ".env")
PAGE_URL = "https://junnychae.github.io/policy-radar/"
MAX_ITEMS = 10
FAIL_DAYS = 2
SHORT = {"보건복지부": "복지부", "건강보험심사평가원": "심평원", "국토교통부": "국토부",
         "고용노동부": "노동부", "금융위원회": "금융위"}


class NotifyError(Exception):
    pass


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def load_env():
    env = {}
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def telegram(method, token, params):
    """텔레그램 봇 API 호출. 토큰은 오류 메시지에도 남기지 않는다."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except Exception:
            desc = ""
        if e.code == 401:
            raise NotifyError("봇 토큰이 맞지 않음 (.env의 TELEGRAM_BOT_TOKEN 확인)") from None
        if e.code == 400 and "chat not found" in desc:
            raise NotifyError("대화방을 찾을 수 없음 (.env의 TELEGRAM_CHAT_ID 확인, 봇에게 먼저 말을 걸었는지 확인)") from None
        raise NotifyError(f"텔레그램이 오류 코드 {e.code}로 응답 ({desc})") from None
    except urllib.error.URLError as e:
        raise NotifyError(f"텔레그램에 접속하지 못함 ({e.reason})") from None
    if not res.get("ok"):
        raise NotifyError(f"텔레그램 오류: {res.get('description')}")
    return res["result"]


def need(env, name):
    if not env.get(name):
        raise NotifyError(f".env 파일에 {name} 값이 없음")
    return env[name]


def send(env, text):
    telegram("sendMessage", need(env, "TELEGRAM_BOT_TOKEN"),
             {"chat_id": need(env, "TELEGRAM_CHAT_ID"), "text": text,
              "disable_web_page_preview": "true"})


def new_items(items, status):
    """build.py와 같은 기준: 마지막 수집에서 처음 발견됐고, 그 소스의 첫 수집 묶음이 아닌 글."""
    last_run = status.get("마지막수집")
    first_batch = {}
    for it in items:
        src = it["id"].split(":", 1)[0]
        first_batch[src] = min(first_batch.get(src, it["first_seen"]), it["first_seen"])
    return [it for it in items
            if last_run and it["first_seen"] == last_run
            and it["first_seen"] != first_batch[it["id"].split(":", 1)[0]]]


def news_message(day, picked, label=""):
    lines = [f"📡 수가·정책 레이더 · {day}{label}", f"꼭 볼 것 새 글 {len(picked)}건", ""]
    for i, it in enumerate(picked[:MAX_ITEMS], 1):
        lines.append(f"{i}. [{SHORT.get(it['agency'], it['agency'])} {it['board']}] {it['title']}")
        lines.append(it["url"])
        lines.append("")
    if len(picked) > MAX_ITEMS:
        lines.append(f"…외 {len(picked) - MAX_ITEMS}건은 페이지에서 확인")
    lines.append(f"전체 보기: {PAGE_URL}")
    return "\n".join(lines)


def run():
    env = load_env()
    items = load_json(ITEMS_FILE, [])
    status = load_json(STATUS_FILE, {})
    state = load_json(STATE_FILE, {"마지막알림수집": None, "연속실패": {}})
    last_run = status.get("마지막수집")
    if not last_run:
        print("[알림] 수집 기록이 없어 보내지 않음")
        return 0
    first_time = state.get("마지막알림수집") != last_run  # 이 수집 결과를 처음 처리하는지

    # 1) 연속 실패 세기 — 수집 한 번에 한 번만 센다
    streak = state.get("연속실패", {})
    names, failed_now = {}, []
    reasons = {r["id"]: r.get("오류") or "" for r in status.get("소스", [])}
    if first_time:
        for r in status.get("소스", []):
            names[r["id"]] = f"{SHORT.get(r['기관'], r['기관'])} {r['게시판']}"
            streak[r["id"]] = streak.get(r["id"], 0) + 1 if r["상태"] == "실패" else 0
        failed_now = [(sid, n) for sid, n in streak.items() if n == FAIL_DAYS]

    # 2) 새 글 중 판정 '꼭 볼 것', 아직 보내지 않은 것만
    #    (9시 수집 직후 한 번, AI 판정 뒤 한 번 더 실행됨 → AI가 꼭 볼 것으로 올린 글만 추가로 보냄)
    judgments = load_json(JUDGMENTS_FILE, {})
    already = set(state.get("보낸글", []))
    picked = [it for it in new_items(items, status)
              if judgments.get(it["id"], {}).get("판정") == MUST and it["id"] not in already]

    sent = []
    if picked:
        send(env, news_message(last_run[:10], picked, "" if first_time else " (AI 판정 추가분)"))
        sent.append(f"새 글 {len(picked)}건")
    if failed_now:
        lines = [f"⚠️ 수가·정책 레이더 · {last_run[:10]}", f"{FAIL_DAYS}번 연속 수집에 실패한 소스가 있어요.", ""]
        for sid, _ in failed_now:
            lines.append(f"- {names.get(sid, sid)}: {reasons.get(sid, '')}")
        lines += ["", "자세한 내용은 컴퓨터의 logs 폴더를 확인하세요."]
        send(env, "\n".join(lines))
        sent.append(f"실패 알림 {len(failed_now)}곳")

    state["마지막알림수집"] = last_run
    state["연속실패"] = streak
    state["보낸글"] = (state.get("보낸글", []) + [it["id"] for it in picked])[-500:]
    save_json(STATE_FILE, state)
    print("[알림] " + (", ".join(sent) + " 보냄" if sent else "보낼 내용 없음 (꼭 볼 것 새 글·연속 실패 없음)"))
    return 0


def test():
    env = load_env()
    items = load_json(ITEMS_FILE, [])
    judgments = load_json(JUDGMENTS_FILE, {})
    sample = [it for it in items if judgments.get(it["id"], {}).get("판정") == MUST][:2]
    text = news_message("시험", sample).replace("새 글", "예시 글", 1)
    send(env, "🔔 시험 메시지입니다. 이 메시지가 보이면 알림 연결이 잘 된 거예요.\n\n" + text)
    print("[알림] 시험 메시지를 보냈어요. 텔레그램을 확인해 주세요.")
    return 0


def find_chat():
    env = load_env()
    updates = telegram("getUpdates", need(env, "TELEGRAM_BOT_TOKEN"), {})
    chats = {}
    for u in updates:
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if chat.get("id"):
            chats[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    if not chats:
        print("[알림] 대화방을 못 찾았어요. 텔레그램에서 만든 봇을 열고 /start 또는 아무 말이나 한 번 보낸 뒤 다시 실행하세요.")
        return 1
    chat_id = list(chats)[-1]
    if env.get("TELEGRAM_CHAT_ID") == str(chat_id):
        print("[알림] .env에 이미 같은 대화방 번호가 적혀 있어요.")
        return 0
    text = open(ENV_FILE, encoding="utf-8-sig").read() if os.path.exists(ENV_FILE) else ""
    lines = [l for l in text.splitlines() if not l.strip().startswith("TELEGRAM_CHAT_ID=")]
    lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"[알림] 대화방을 찾아 .env에 TELEGRAM_CHAT_ID를 적었어요. (대화 상대 이름: {list(chats.values())[-1]})")
    return 0


def main():
    sys.stdout.reconfigure(errors="replace")
    try:
        if "--test" in sys.argv[1:]:
            return test()
        if "--find-chat" in sys.argv[1:]:
            return find_chat()
        return run()
    except NotifyError as e:
        print(f"[알림] 실패: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
