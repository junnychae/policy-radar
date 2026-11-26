"""수가·정책 레이더 - 수집기

sources.yaml에 적힌 소스를 하나씩 읽어, 새 글을 data/items.json에 추가한다.
- 저장하는 것: 제목, 게시일, 기관, 게시판, 분류, 원문 링크, 처음 발견한 시각 (+ 판정은 data/judgments.json)
- 소스 하나가 실패해도 나머지는 계속 수집하고, 실패는 logs 폴더에 남긴다.
- 실행할 때마다 robots.txt를 확인하고, 요청 사이에 정해진 간격(기본 1.5초)을 둔다.

실행: python collect.py                  수집 + 분류
      python collect.py --classify-only  사이트 접속 없이 저장된 글만 keywords.yaml로 다시 분류
      python collect.py --only id1,id2   sources.yaml의 해당 소스만 수집 (시험할 때)
인증값이 필요한 API는 .env 파일의 값을 쓴다 (sources.yaml의 '인증' 항목에 이름만 적음).
"""

import html
import json
import logging
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCES_FILE = os.path.join(ROOT, "sources.yaml")
KEYWORDS_FILE = os.path.join(ROOT, "keywords.yaml")
CRITERIA_FILE = os.path.join(ROOT, "criteria.md")
JUDGMENTS_FILE = os.path.join(ROOT, "data", "judgments.json")
SUMMARY_CACHE_FILE = os.path.join(ROOT, "data", "rss_summaries.json")  # git 제외
ITEMS_FILE = os.path.join(ROOT, "data", "items.json")
STATUS_FILE = os.path.join(ROOT, "data", "status.json")
LOG_DIR = os.path.join(ROOT, "logs")

KST = timezone(timedelta(hours=9))
log = logging.getLogger("collect")


class SourceError(Exception):
    """사람이 읽을 수 있는 한국어 설명을 담은 수집 실패."""


# ---------------------------------------------------------------- 공통 도구

def now_kst():
    return datetime.now(KST)


def setup_logging(today):
    os.makedirs(LOG_DIR, exist_ok=True)
    handler = logging.FileHandler(
        os.path.join(LOG_DIR, f"collect-{today}.log"), encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                           "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json_atomic(path, obj):
    """임시 파일에 다 쓴 뒤 한 번에 바꿔치기한다. 도중에 꺼져도 기존 파일은 그대로 남는다."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def clean_title(text):
    """기호를 두 번 풀고(&amp;quot; → "), 공백·탭을 정리한다."""
    text = html.unescape(html.unescape(text or ""))
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- 사이트 접속

class Fetcher:
    """robots.txt 확인, 요청 간격, 접속자 이름을 한곳에서 관리한다."""

    def __init__(self, user_agent, interval, timeout):
        self.user_agent = user_agent
        self.interval = interval
        self.timeout = timeout
        self._robots = {}
        self._last = 0.0

    def _request(self, url):
        wait = self.interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise SourceError(f"서버가 오류 코드 {e.code}로 응답함") from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, socket.timeout):
                raise SourceError(f"{self.timeout}초 안에 응답이 없음") from e
            if isinstance(e.reason, socket.gaierror):
                raise SourceError("사이트 주소를 찾을 수 없음 (주소가 틀렸거나 인터넷이 끊김)") from e
            raise SourceError(f"접속 실패 ({e.reason})") from e
        except (socket.timeout, TimeoutError) as e:
            raise SourceError(f"{self.timeout}초 안에 응답이 없음") from e
        finally:
            self._last = time.monotonic()

    def _robots_for(self, url):
        parts = urllib.parse.urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                text = self._request(host + "/robots.txt").decode("utf-8", "replace")
                rp.parse(text.splitlines())
            except SourceError as e:
                if "오류 코드 404" in str(e):
                    rp.parse([])  # robots.txt가 없으면 제한 없음
                else:
                    raise SourceError(f"{e} — robots.txt를 확인하지 못해 수집하지 않음") from e
            self._robots[host] = rp
        return self._robots[host]

    def get(self, url):
        if not self._robots_for(url).can_fetch(self.user_agent, url):
            raise SourceError("robots.txt가 이 주소의 자동 수집을 막고 있어 건너뜀")
        return self._request(url)


# ---------------------------------------------------------------- 읽는 방식별 해석

def parse_rss(body):
    """공식 RSS. 게시 시각(GMT)을 한국 시각으로 바꾼다."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise SourceError("RSS 형식이 아님 (주소나 사이트 구조가 바뀌었을 수 있음)") from e
    posts = []
    for item in root.iter("item"):
        url = (item.findtext("link") or "").strip()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        pub = parsedate_to_datetime(item.findtext("pubDate"))
        posts.append({
            "post_no": (query.get("list_no") or [""])[0],
            "title": clean_title(item.findtext("title")),
            "published": pub.astimezone(KST).strftime("%Y-%m-%d %H:%M"),
            "url": url,
            # 내용 검토에만 잠깐 쓰고 저장하지 않는다
            "summary": clean_title(item.findtext("description")),
        })
    return posts


HIRA_ROW = re.compile(
    r'class="col-tit"\s*>\s*<a\s+href="([^"]+)"[^>]*>(.*?)</a>.*?class="col-date"\s*>\s*([^<]+?)\s*<',
    re.S)


def parse_hira(body):
    """심평원 게시판 목록 웹페이지(1쪽). RSS가 없어 표의 제목·작성일 칸을 읽는다."""
    text = body.decode("utf-8", "replace")
    posts = []
    for href, title, date in HIRA_ROW.findall(text):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(html.unescape(href)).query)
        pgmid = (query.get("pgmid") or [""])[0]
        scn = (query.get("brdScnBltNo") or [""])[0]
        no = (query.get("brdBltNo") or [""])[0]
        if not (pgmid and no and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
            continue
        posts.append({
            "post_no": no,
            "title": clean_title(title),
            "published": date,
            # pageIndex 같은 군더더기를 뺀, 늘 같은 모양의 주소
            "url": ("https://www.hira.or.kr/bbsDummy.do?"
                    + urllib.parse.urlencode({"pgmid": pgmid, "brdScnBltNo": scn, "brdBltNo": no})),
        })
    return posts


# ---------------------------------------------------------------- 공식 API (인증값은 .env)

def load_env():
    """.env 파일의 '이름=값' 줄을 읽는다. 값은 화면이나 기록에 남기지 않는다."""
    env = {}
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def need_key(src, env):
    name = src.get("인증")
    value = env.get(name, "") if name else ""
    if not value:
        raise SourceError(f".env 파일에 {name} 값이 없음")
    return value


def to_date(text):
    """'2026. 1. 5.' / '20260105' → '2026-01-05'. 알아볼 수 없으면 빈 값."""
    nums = re.findall(r"\d+", text or "")
    if len(nums) == 1 and len(nums[0]) == 8:
        nums = [nums[0][:4], nums[0][4:6], nums[0][6:]]
    if len(nums) < 3:
        return ""
    return f"{int(nums[0]):04d}-{int(nums[1]):02d}-{int(nums[2]):02d}"


LAWMAKING = {
    # 목록 API 이름: (일련번호 필드, 제목 필드, 공개 상세 페이지 주소)
    "ogLmPp": ("ogLmPpSeq", "lsNm", "https://opinion.lawmaking.go.kr/gcom/ogLmPp/{}"),
    "ptcpAdmPp": ("ogAdmPpSeq", "admRulNm", "https://opinion.lawmaking.go.kr/gcom/admpp/{}"),
}


def fetch_lawmaking(src, fetcher, env):
    """국민참여입법센터 입법예고·행정예고 목록 API. 진행 중인 예고를 100건씩 끝까지 받아,
    sources.yaml의 '기관필터'에 든 소관 기관 것만 남긴다."""
    oc = need_key(src, env)
    kind = src["주소"].rstrip("/").rsplit("/", 1)[-1].split(".")[0]
    seq_tag, title_tag, link = LAWMAKING[kind]
    wanted = set(src.get("기관필터") or [])
    posts, page, total = [], 1, None
    while True:
        params = dict(src.get("요청값") or {}, OC=oc, pageSize=100, pageIndex=page)
        body = fetcher.get(src["주소"] + "?" + urllib.parse.urlencode(params))
        try:
            root = ET.fromstring(body)
        except ET.ParseError as e:
            raise SourceError("API 응답이 XML 형식이 아님") from e
        if root.findtext("retMsg", "").strip() not in ("200", ""):
            raise SourceError(f"API가 오류를 알림: {root.findtext('retMsg')}")
        total = int(root.findtext("totalCnt") or 0)
        box = root.find("list")
        rows = list(box) if box is not None else []
        for row in rows:
            seq = (row.findtext(seq_tag) or "").strip()
            agency = (row.findtext("asndOfiNm") or "").strip()
            if not seq or (wanted and agency not in wanted):
                continue
            title = re.sub(r"^\[(진행|종료)\]\s*", "", clean_title(row.findtext(title_tag)))
            posts.append({
                "post_no": seq,
                "title": title,
                "published": to_date(row.findtext("pntcDt")),
                "url": link.format(seq),
                "agency": agency,
                "extra": {"period_start": to_date(row.findtext("stYd")),
                          "period_end": to_date(row.findtext("edYd"))},
            })
        if not rows or page * 100 >= total or page >= 10:
            break
        page += 1
    return posts, {"읽은글": total}


def simple(parser):
    return lambda src, fetcher, env: (parser(fetcher.get(src["주소"])), {})


HANDLERS = {
    "rss": simple(parse_rss),
    "hira": simple(parse_hira),
    "lawmaking": fetch_lawmaking,
}


# ---------------------------------------------------------------- 분류·판정

def normalize(text):
    """비교용 글자 정리: 가운뎃점 통일(ㆍ・ → ·), 띄어쓰기 제거."""
    text = text.replace("ㆍ", "·").replace("・", "·")
    return re.sub(r"\s+", "", text)


def words(value, split_commas=True):
    """키워드 목록을 읽는다. [가, 나] 목록도, '가, 나' 쉼표 나열도 받는다."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",") if split_commas else [value]
    return [normalize(str(w)) for w in value if str(w).strip()]


def pairs(value):
    """판정 이유에 원래 단어를 보여 주려고 (원래 단어, 비교용 단어) 짝으로 읽는다."""
    if isinstance(value, str):
        value = value.split(",")
    return [(str(w).strip(), normalize(str(w))) for w in (value or []) if str(w).strip()]


def load_rules():
    with open(KEYWORDS_FILE, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    judge = cfg.get("판정") or {}
    agencies = judge.get("기관 기본 필요없음") or []
    if isinstance(agencies, str):
        agencies = agencies.split(",")
    return {
        "분류": {name: words(kws) for name, kws in (cfg.get("분류") or {}).items()},
        "꼭": pairs(judge.get("꼭 볼 것 신호")),
        "없음": pairs(judge.get("필요없음 신호")),
        "기관없음": {a.strip() for a in agencies if a.strip()},
        # 고시 이름에는 쉼표가 들어갈 수 있어 쉼표로 나누지 않는다
        "감시": words(cfg.get("감시할 고시"), split_commas=False),
        "검토대상": words((cfg.get("내용 검토") or {}).get("대상")),
        "우리분야": [(w.strip(), normalize(w)) for w in
                     str((cfg.get("내용 검토") or {}).get("우리 분야") or "").split(",") if w.strip()],
        "뭉뚱그림": words((cfg.get("내용 검토") or {}).get("뭉뚱그림 표현")),
    }


def review_summary(title, summary, rules):
    """내용 검토 대상 고시라면 RSS 요약을 '우리 분야' 키워드와 대조한다.
    돌려주는 값: None(검토 대상 아님) 또는 {"result": 관련 있음/관련 없음/확인 필요, "hits": [...]}.
    요약 문장 자체는 돌려주지 않는다 (저장하지 않기 위해)."""
    if not any(k in normalize(title) for k in rules["검토대상"]):
        return None
    text = summary or ""
    start = text.find("주요")  # '□ 주요내용', '□ 주요개정사항' 부분부터
    part = text[start:] if start >= 0 else text
    end = part.find("시행일")
    if end > 0:
        part = part[:end]
    norm = normalize(part)
    hits = [orig for orig, k in rules["우리분야"] if k and k in norm]
    if hits:
        return {"result": "관련 있음", "hits": hits}
    vague = bool(re.search(r"\d+건", norm)) or any(k in norm for k in rules["뭉뚱그림"])
    if start < 0 or vague or not norm:
        return {"result": "확인 필요", "hits": []}
    return {"result": "관련 없음", "hits": []}


def load_watch_names():
    """'감시할 고시' 원래 이름 목록 (법제처 검색용)."""
    with open(KEYWORDS_FILE, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    value = cfg.get("감시할 고시") or []
    return [str(v).strip() for v in ([value] if isinstance(value, str) else value) if str(v).strip()]


def classify(title, rules):
    """페이지에서 걸러 보기용 분류 꼬리표."""
    t = normalize(title)
    cats = [name for name, kws in rules["분류"].items() if any(k in t for k in kws)]
    return cats or ["기타"]


VERDICTS = ["꼭 볼 것", "확인 필요", "필요없음"]


def judge(item, rules, review=None, inherited=None):
    """규칙 판정 (criteria.md '판정 순서'). 돌려주는 값: (판정, 한 줄 이유)."""
    t = normalize(item["title"])
    # 1) 내용 검토 결과가 있는 고시
    if review:
        where = f"같은 고시번호({inherited['notice_no']}) 복지부 고시의 요약" if inherited else "고시 요약"
        if review["result"] == "관련 있음":
            return "꼭 볼 것", f"{where}에 우리 분야 단어: {', '.join(review.get('hits') or [])}"
        if review["result"] == "관련 없음":
            return "필요없음", f"{where}에 우리 분야 내용이 없음"
        return "확인 필요", f"{where}이 없거나 뭉뚱그려져 있어 판단 불가"
    # 2) 제목 신호
    must = [o for o, k in rules["꼭"] if k and k in t]
    no = [o for o, k in rules["없음"] if k and k in t]
    watch = any(k in t for k in rules["감시"])
    if must and not no:
        return "꼭 볼 것", f"꼭 볼 것 신호: {', '.join(must)}"
    if no and not must:
        if watch:  # 3) 감시할 고시는 제목 신호만으로 필요없음 금지
            return "확인 필요", f"필요없음 신호({', '.join(no)})가 있지만 감시할 고시라서 확인"
        return "필요없음", f"필요없음 신호: {', '.join(no)}"
    if must and no:
        return "확인 필요", f"신호가 엇갈림: 꼭 볼 것({', '.join(must)}) / 필요없음({', '.join(no)})"
    if item.get("agency") in rules["기관없음"] and not watch:
        return "필요없음", f"{item['agency']} 글이고 꼭 볼 것 신호가 없음"
    return "확인 필요", "제목에 판단할 신호 단어가 없음"


def criteria_version():
    """criteria.md 맨 위 '기준 버전 v1'을 읽는다."""
    try:
        with open(CRITERIA_FILE, encoding="utf-8") as f:
            m = re.search(r"기준 버전\s*(v\d+)", f.read(500))
        return m.group(1) if m else "?"
    except OSError:
        return "?"


def apply_rules(items, decided_at=None):
    """저장된 글 전체를 현재 규칙으로 다시 분류·판정한다.
    판정은 data/judgments.json에 글 번호별로 저장한다. AI나 사람이 정한 판정은 덮어쓰지 않는다.
    규칙 파일에 문제가 있으면 기존 분류·판정을 그대로 둔다. 돌려주는 값: 판정 사전(실패 시 None)."""
    try:
        rules = load_rules()
    except Exception as e:
        log.error("keywords.yaml을 읽지 못해 분류·판정을 건너뜀 (기존 결과 유지): %s", e)
        print(f"⚠️ keywords.yaml을 읽지 못해 분류·판정을 건너뜀 (기존 결과 유지): {e}")
        return None
    decided_at = decided_at or now_kst().strftime("%Y-%m-%d %H:%M")
    version = criteria_version()
    judgments = load_json(JUDGMENTS_FILE, {})
    # 심평원 공지처럼 요약이 없는 글은, 제목의 고시 번호(제2026-236호)가 같은
    # 복지부 고시의 검토 결과를 이어받는다
    by_no = {it["notice_no"]: it for it in items.values() if it.get("notice_no") and it.get("review")}
    for it in items.values():
        it.pop("importance", None)  # 예전 중요도(상·중·하)는 판정으로 대신함
        review, inherited = None, None
        if it.get("review"):
            review = {"result": it["review"], "hits": it.get("review_hits")}
        else:
            src = by_no.get(notice_no(it["title"]))
            if src and any(k in normalize(it["title"]) for k in rules["검토대상"]):
                review = {"result": src["review"], "hits": src.get("review_hits")}
                inherited = src
                it["review_from"] = src["id"]
        it["categories"] = classify(it["title"], rules)
        old = judgments.get(it["id"])
        if old and old.get("정한주체") in ("AI", "나"):
            continue
        verdict, reason = judge(it, rules, review, inherited)
        if not old or (old["판정"], old["이유"], old.get("기준버전")) != (verdict, reason, version):
            judgments[it["id"]] = {"판정": verdict, "이유": reason, "정한주체": "규칙",
                                   "기준버전": version, "정한시각": decided_at}
    # 지워진 글의 판정은 남기지 않는다
    judgments = {k: v for k, v in sorted(judgments.items()) if k in items}
    save_json_atomic(JUDGMENTS_FILE, judgments)
    return judgments


NOTICE_NO = re.compile(r"제\s*(\d{4})\s*-\s*(\d+)\s*호")


def notice_no(text):
    """'제2026 - 238호' / '제2026-238호' → '2026-238'"""
    m = NOTICE_NO.search(text or "")
    return f"{m.group(1)}-{m.group(2)}" if m else ""
_RULES_CACHE = {}


def review_rules():
    """수집 중 내용 검토에 쓸 규칙. keywords.yaml에 문제가 있으면 검토를 건너뛴다(None)."""
    if "rules" not in _RULES_CACHE:
        try:
            _RULES_CACHE["rules"] = load_rules()
        except Exception as e:
            log.error("keywords.yaml을 읽지 못해 내용 검토를 건너뜀: %s", e)
            _RULES_CACHE["rules"] = None
    return _RULES_CACHE["rules"]


def print_classification(items, judgments, show_examples=0):
    cat_count, v_count = {}, {k: 0 for k in VERDICTS}
    for it in items:
        for c in it["categories"]:
            cat_count[c] = cat_count.get(c, 0) + 1
        j = (judgments or {}).get(it["id"])
        if j:
            v_count[j["판정"]] = v_count.get(j["판정"], 0) + 1
    print()
    print("판정별 건수")
    print("  " + "   ".join(f"{k} {v_count[k]}" for k in VERDICTS))
    print("분류별 건수 (한 글에 여러 분류가 붙을 수 있음)")
    print("  " + "   ".join(f"{c} {n}" for c, n in sorted(cat_count.items(), key=lambda x: -x[1])))
    if show_examples:
        for v in VERDICTS:
            rows = [it for it in items if (judgments or {}).get(it["id"], {}).get("판정") == v]
            print(f"\n■ {v} ({len(rows)}건) — 예시 {min(show_examples, len(rows))}건")
            for it in rows[:show_examples]:
                j = judgments[it["id"]]
                print(f"  {it['published'][:10]}  {it['agency']} {it['board']}  {it['title']}")
                print(f"      └ 이유: {j['이유']}  ({j['정한주체']}, 기준 {j['기준버전']})")


# ---------------------------------------------------------------- 수집

def make_id(source_id, post):
    if post["post_no"]:
        return f"{source_id}:{post['post_no']}"
    return f"{source_id}:url:{post['url']}"


def collect_source(src, fetcher, items, run_at, env):
    result = {"id": src["id"], "기관": src["기관"], "게시판": src["게시판"],
              "상태": "성공", "읽은글": 0, "새글": 0, "경고": [], "오류": None}
    handler = HANDLERS.get(src["방식"])
    if handler is None:
        raise SourceError(f"알 수 없는 읽는 방식: {src['방식']}")

    had_before = any(k.startswith(src["id"] + ":") for k in items)
    posts, info = handler(src, fetcher, env)
    result["읽은글"] = info.get("읽은글", len(posts))
    if not result["읽은글"]:
        result["경고"].append("글이 0건으로 읽힘 (사이트 구조가 바뀌었을 수 있음)")
    result.update({k: v for k, v in info.items() if k != "읽은글"})

    rules = review_rules()
    for post in posts:
        item_id = make_id(src["id"], post)
        extra = dict(post.get("extra") or {})
        # 내용 검토: 요약은 여기서만 쓰고 버린다. 판단 결과와 고시 번호만 남긴다
        summary = post.pop("summary", None)
        if summary:
            # AI 판정 준비용 임시 보관 (git에 올리지 않는 파일, AI 판정이 끝나면 지움)
            SUMMARY_CACHE[make_id(src["id"], post)] = summary[:1500]
        if summary is not None and rules:
            rv = review_summary(post["title"], summary, rules)
            if rv:
                extra["review"] = rv["result"]
                extra["review_hits"] = rv["hits"]
                # 요약 맨 앞 '보건복지부 고시 제2026 - 238호'가 이 고시의 번호
                no = notice_no(summary[:60])
                if no:
                    extra["notice_no"] = no
        old = items.get(item_id)
        if old:
            if "review" in extra:
                old["review_hits"] = extra.pop("review_hits")
            if old["title"] != post["title"]:
                log.info("[%s] 제목 수정 반영: %s → %s", src["id"], old["title"], post["title"])
                old["title"] = post["title"]
            for k, v in extra.items():  # 예고 기간 연장 등 바뀐 날짜 반영
                if v and old.get(k) != v:
                    log.info("[%s] %s 변경: %s → %s (%s)", src["id"], k, old.get(k), v, old["title"])
                    old[k] = v
            continue
        items[item_id] = {
            "id": item_id,
            "agency": post.get("agency") or src["기관"],
            "board": src["게시판"],
            "title": post["title"],
            "published": post["published"],
            "url": post["url"],
            "categories": [],
            "first_seen": run_at,
            **{k: v for k, v in extra.items() if v or k == "review_hits"},
        }
        result["새글"] += 1

    if had_before and posts and result["새글"] == len(posts) and src["방식"] == "hira":
        result["경고"].append(f"읽은 {len(posts)}건이 모두 새 글 — 그 사이 놓친 글이 있을 수 있음")
    return result


def sort_key(item):
    no = item["id"].rsplit(":", 1)[-1]
    return (item["published"][:10], item["published"], int(no) if no.isdigit() else 0)


def print_summary(results, total):
    mark = {"성공": "✅", "실패": "❌"}
    short = {"보건복지부": "복지부", "건강보험심사평가원": "심평원", "국민참여입법센터": "입법센터"}
    print()
    print(f"{'결과':<4}{'읽은 글':>6}{'새 글':>6}  소스 / 비고")
    print("-" * 64)
    for r in results:
        note = r["오류"] or " / ".join(r["경고"])
        flag = "⚠️" if r["상태"] == "성공" and r["경고"] else mark[r["상태"]]
        name = f"{short.get(r['기관'], r['기관'])} {r['게시판']}"
        print(f"{flag:<4}{r['읽은글']:>6}{r['새글']:>6}  {name}" + (f"  — {note}" if note else ""))
    print("-" * 64)
    print(f"저장된 글 전체: {total}건  →  data/items.json")


def classify_only():
    """사이트에 접속하지 않고, 저장된 글만 다시 분류한다."""
    items = {it["id"]: it for it in load_json(ITEMS_FILE, [])}
    log.info("===== 다시 분류 (사이트 접속 없음) =====")
    judgments = apply_rules(items)
    if judgments is None:
        return 1
    ordered = sorted(items.values(), key=sort_key, reverse=True)
    save_json_atomic(ITEMS_FILE, ordered)
    log.info("다시 분류 끝: %d건", len(ordered))
    print(f"저장된 글 {len(ordered)}건을 keywords.yaml 규칙으로 다시 분류·판정했어요. → data/judgments.json")
    print_classification(ordered, judgments, show_examples=5)
    return 0


SUMMARY_CACHE = {}


def save_summary_cache(judgments):
    """이번 수집에서 읽은 RSS 요약을 data/rss_summaries.json에 더해 둔다 (git 제외, 로컬 전용).
    AI나 사람이 이미 판정한 글의 요약은 남기지 않는다."""
    cache = load_json(SUMMARY_CACHE_FILE, {})
    cache.update(SUMMARY_CACHE)
    done = {k for k, v in (judgments or {}).items() if v.get("정한주체") in ("AI", "나")}
    cache = {k: v for k, v in cache.items() if k not in done}
    save_json_atomic(SUMMARY_CACHE_FILE, cache)


def main():
    sys.stdout.reconfigure(errors="replace")
    started = now_kst()
    run_at = started.strftime("%Y-%m-%d %H:%M")
    setup_logging(started.strftime("%Y-%m-%d"))
    if "--classify-only" in sys.argv[1:]:
        return classify_only()
    log.info("===== 수집 시작 =====")

    with open(SOURCES_FILE, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    common = cfg.get("공통", {})
    fetcher = Fetcher(common.get("접속자이름", "policy-radar"),
                      float(common.get("요청간격_초", 1.5)),
                      float(common.get("대기시간_초", 20)))

    items = {it["id"]: it for it in load_json(ITEMS_FILE, [])}
    prev_status = load_json(STATUS_FILE, {})
    env = load_env()

    # --only 소스id,소스id : 그 소스만 수집 (나머지 소스의 지난 결과는 그대로 둔다)
    only = None
    if "--only" in sys.argv[1:]:
        i = sys.argv.index("--only")
        only = set(sys.argv[i + 1].split(",")) if i + 1 < len(sys.argv) else set()
    prev_rows = {r["id"]: r for r in prev_status.get("소스", [])}

    results = []
    for src in cfg["소스"]:
        if not src.get("사용", True):
            continue
        if only is not None and src["id"] not in only:
            if src["id"] in prev_rows:
                results.append(prev_rows[src["id"]])
            continue
        try:
            r = collect_source(src, fetcher, items, run_at, env)
            log.info("[%s] 성공: 읽은 글 %d건, 새 글 %d건", src["id"], r["읽은글"], r["새글"])
            for w in r["경고"]:
                log.warning("[%s] %s", src["id"], w)
        except Exception as e:  # 한 소스의 실패가 전체를 멈추지 않게 한다
            reason = str(e) if isinstance(e, SourceError) else f"예상하지 못한 오류 ({type(e).__name__}: {e})"
            # 예상한 실패는 한 줄로, 예상하지 못한 오류만 개발자용 상세 기록을 붙인다
            log.error("[%s] 실패: %s (주소: %s)", src["id"], reason, src["주소"],
                      exc_info=not isinstance(e, SourceError))
            r = {"id": src["id"], "기관": src["기관"], "게시판": src["게시판"],
                 "상태": "실패", "읽은글": 0, "새글": 0, "경고": [], "오류": reason}
        results.append(r)

    judgments = apply_rules(items, run_at)
    ordered = sorted(items.values(), key=sort_key, reverse=True)
    save_json_atomic(ITEMS_FILE, ordered)
    save_summary_cache(judgments)
    save_json_atomic(STATUS_FILE, {
        "마지막수집": run_at,
        "최초수집": prev_status.get("최초수집", run_at),
        "소스": results,
    })
    log.info("===== 수집 끝: 저장된 글 %d건 =====", len(ordered))
    print_summary(results, len(ordered))
    print_classification(ordered, judgments)

    # 모든 소스가 실패했을 때만 '실패'로 끝낸다 (자동 실행 기록에서 알아보기 쉽게)
    return 1 if results and all(r["상태"] == "실패" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
