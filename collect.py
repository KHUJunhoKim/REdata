"""
CoreData 매일 수집 스크립트
- 네이버 뉴스 검색 API + 구글 뉴스 RSS에서 상업용 부동산 매매·개발 기사를 모음
- 키워드 규칙으로 매매거래/개발 분류, 진행 단계(딜클로징, 착공 등) 판단
- 제목에서 자산명(○○타워, ○○물류센터 등)을 뽑아 카카오 로컬 API로 위경도 변환
- 결과를 data/deals.json, data/news.json, data/meta.json 으로 저장

필요한 환경변수 (GitHub Secrets에 등록):
  NAVER_CLIENT_ID, NAVER_CLIENT_SECRET   (없으면 네이버는 건너뜀)
  KAKAO_REST_KEY                         (없으면 위치 변환을 못 해서 지도에 점이 안 찍힘)

외부 패키지 없이 파이썬 표준 라이브러리만 사용합니다.
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

# ============================================================
# 1) 설정 — 여기를 고치면 수집 범위가 바뀝니다
# ============================================================
ASSET_WORDS = ["오피스", "물류센터", "호텔", "데이터센터", "빌딩", "사옥"]
ACTION_WORDS = ["매각", "매입", "우선협상대상자", "딜클로징", "착공", "인허가", "준공"]
QUERIES = [f"{a} {k}" for a in ASSET_WORDS for k in ACTION_WORDS]

# (유형, 표시할 상태, 제목에 들어 있으면 해당하는 단어들) — 위에서부터 먼저 맞는 것 적용
STATUS_RULES = [
    ("deal", "딜클로징",        ["딜클로징", "클로징", "거래 종결", "거래종결", "잔금", "매입 완료", "인수 완료", "매각 완료", "매입 마무리"]),
    ("deal", "우선협상자 선정", ["우선협상대상자", "우협"]),
    ("deal", "매각 추진",       ["매각 추진", "매각 착수", "매각 본격화", "매물로", "매각 나서", "매각 나선", "입찰", "매각주관사"]),
    ("deal", "매입",            ["매입", "인수"]),
    ("deal", "매각",            ["매각"]),
    ("dev",  "준공",            ["준공"]),
    ("dev",  "착공",            ["착공"]),
    ("dev",  "인허가",          ["인허가", "건축허가", "조건부 인가", "조건부 의결", "심의 통과", "사업계획 승인", "건축심의"]),
    ("dev",  "개발 추진",       ["개발 추진", "개발사업", "개발 사업", "복합개발", "개발"]),
]

# 지역명 — 제목에 있으면 위치 검색 정확도를 높이는 데 씀 (자유롭게 추가)
AREAS = ["광화문", "여의도", "강남", "테헤란로", "판교", "성수", "용산", "마곡", "상암", "을지로", "종로", "영등포",
         "잠실", "서초", "삼성동", "역삼", "문정", "구로", "가산", "이천", "용인", "안성", "평택", "김포", "화성",
         "인천", "청라", "송도", "부천", "고양", "하남", "부산", "해운대", "대구", "대전", "광주", "울산", "세종",
         "제주", "강릉", "속초", "경주", "여수", "천안", "청주", "덕평", "곤지암", "오산", "시흥", "안산"]

# 제목에 이 중 하나라도 있어야 상업용 부동산 기사로 봄
RELEVANT = ["오피스", "빌딩", "타워", "물류", "호텔", "데이터센터", "사옥", "센터", "부지", "리조트", "몰", "스퀘어", "플라자"]

# 제목에 있으면 버리는 단어 (주거·주식·해외·무산 기사 등)
EXCLUDE = ["무산", "철회", "결렬", "주가", "증시", "목표가", "아파트", "분양", "재건축", "재개발", "전세", "청약",
           "오피스텔", "미국", "일본", "중국", "베트남", "유럽", "해외", "[포토]", "[인사]", "부고"]

# 자산명으로 인정할 끝말
NAME_SUFFIX = ("물류센터", "데이터센터", "타워", "빌딩", "센터", "호텔", "스퀘어", "플라자", "사옥", "몰", "리조트", "파크", "부지", "캠퍼스", "IDC")
# 끝말만 단독으로 나왔을 때 앞 단어를 붙여 이름을 만듦 (예: "롯데덕평 물류센터")
GENERIC = {"물류센터", "데이터센터", "호텔", "사옥", "빌딩", "오피스", "부지", "센터", "타워", "리조트"}
# 이름 앞 단어로 쓰면 안 되는 일반어
NOT_NAME = {"서울", "국내", "수도권", "대형", "신규", "연내", "올해", "내년", "프라임", "도심", "주요", "핵심", "인근",
            "신축", "노후", "첫", "새", "해당", "이", "그", "등", "및", "A급", "대규모", "초대형"}

KEEP_DAYS = 120   # 지도에 남길 기간
NEWS_MAX = 60     # MarketBeat 목록에 남길 기사 수

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
KST = dt.timezone(dt.timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (CoreData collector)"}


# ============================================================
# 2) 공통 함수
# ============================================================
def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def get(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def to_date(rfc822):
    try:
        return parsedate_to_datetime(rfc822).astimezone(KST).strftime("%Y-%m-%d")
    except Exception:
        return dt.datetime.now(KST).strftime("%Y-%m-%d")


def norm(s):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", s).lower()


# ============================================================
# 3) 수집 — 네이버 뉴스 API, 구글 뉴스 RSS
# ============================================================
def naver(query):
    cid, sec = os.getenv("NAVER_CLIENT_ID"), os.getenv("NAVER_CLIENT_SECRET")
    if not (cid and sec):
        return []
    url = "https://openapi.naver.com/v1/search/news.json?" + urllib.parse.urlencode(
        {"query": query, "display": 50, "sort": "date"})
    data = json.loads(get(url, {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec}))
    return [{"title": clean(i["title"]), "sum": clean(i["description"]),
             "url": i.get("originallink") or i["link"], "date": to_date(i["pubDate"]), "src": "naver"}
            for i in data.get("items", [])]


def google(query):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": f"{query} when:3d", "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
    root = ET.fromstring(get(url))
    out = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        title = re.sub(r"\s+-\s+[^-]+$", "", title)          # 끝의 " - 언론사" 제거
        out.append({"title": title, "sum": "", "url": it.findtext("link"),
                    "date": to_date(it.findtext("pubDate")), "src": "google"})
    return out


def collect():
    items = []
    for q in QUERIES:
        for fn in (naver, google):
            try:
                items += fn(q)
            except Exception as e:
                print(f"  ! {fn.__name__} '{q}' 실패: {e}")
            time.sleep(0.15)
    return items


# ============================================================
# 4) 분류 · 자산명 추출
# ============================================================
def classify(title):
    if any(w in title for w in EXCLUDE):
        return None
    if not any(w in title for w in RELEVANT):
        return None
    for typ, status, words in STATUS_RULES:
        if any(w in title for w in words):
            return typ, status
    return None


PARTICLE = re.compile(r"(으로|에서|까지|부터|은|는|이|가|을|를|의|에|도|로|와|과|만)$")


def extract_name(title):
    t = re.sub(r"[‘’“”'\"\[\]<>()…,·:|/]", " ", title)
    toks = t.split()
    for i, tok in enumerate(toks):
        base = tok
        if not base.endswith(NAME_SUFFIX):
            stripped = PARTICLE.sub("", tok)
            if stripped.endswith(NAME_SUFFIX):
                base = stripped
            else:
                continue
        if base in GENERIC:                      # "물류센터"만 있으면 앞 단어를 붙임
            if i == 0:
                continue
            prev = re.sub(r"(에서|에|의)$", "", toks[i - 1])
            if prev in NOT_NAME or len(prev) < 2 or not re.search(r"[가-힣A-Za-z]", prev):
                continue
            return f"{prev} {base}"
        if len(base) >= 3:
            return base
    return None


REGION = re.compile(r"(?<![가-힣])([가-힣]{1,4}(?:특별시|광역시|시|군|구|동|읍|면))(?=$|[^가-힣]|에|의|서|은|는|을|를|로)")


def extract_region(title):
    for a in AREAS:
        if a in title:
            return a
    for m in REGION.finditer(title):
        r = m.group(1)
        if r not in {"도시", "시", "구", "동"} and not r.endswith(("공시", "증시", "개시", "당시", "동시")):
            return r
    return None


# ============================================================
# 5) 위치 변환 — 카카오 로컬 API (결과는 geocache.json에 저장해서 재사용)
# ============================================================
def geocode(query, cache):
    if query in cache:
        return cache[query]
    key = os.getenv("KAKAO_REST_KEY")
    if not key:
        return None
    url = "https://dapi.kakao.com/v2/local/search/keyword.json?" + urllib.parse.urlencode({"query": query, "size": 1})
    try:
        docs = json.loads(get(url, {"Authorization": f"KakaoAK {key}"})).get("documents", [])
    except Exception as e:
        print(f"  ! 카카오 '{query}' 실패: {e}")
        return None
    res = None
    if docs:
        d = docs[0]
        res = {"lat": round(float(d["y"]), 6), "lng": round(float(d["x"]), 6),
               "addr": d.get("road_address_name") or d.get("address_name", ""), "place": d.get("place_name", "")}
    cache[query] = res
    time.sleep(0.05)
    return res


# ============================================================
# 6) 메인
# ============================================================
def main():
    today = dt.datetime.now(KST)
    raw = collect()
    print(f"수집 기사 {len(raw)}건")

    manual = load("manual.json", {"exclude": [], "fix": {}, "add": []})
    excl = {norm(x) for x in manual.get("exclude", [])}
    cache = load("geocache.json", {})
    deals = {d["id"]: d for d in load("deals.json", [])}
    news = load("news.json", [])
    seen = {norm(n["title"])[:30] for n in news}

    # 오래된 기사부터 처리해야 같은 딜의 최신 상태가 마지막에 덮어씀
    for a in sorted(raw, key=lambda x: x["date"]):
        c = classify(a["title"])
        if not c:
            continue
        typ, status = c
        name = extract_name(a["title"])
        deal_id = None

        if name and norm(name) not in excl:
            fix = manual.get("fix", {}).get(name)
            region = extract_region(a["title"])
            if fix:
                loc = fix
            else:
                loc = geocode(f"{region} {name}", cache) if region and region not in name else None
                loc = loc or geocode(name, cache)
            precise = True
            if not loc and region:
                loc, precise = geocode(region, cache), False
            if loc:
                deal_id = hashlib.md5(f"{typ}|{norm(name)}".encode()).hexdigest()[:10]
                old = deals.get(deal_id, {})
                links = old.get("links", [])
                if a["url"] not in [l["url"] for l in links]:
                    links = ([{"title": a["title"], "url": a["url"], "date": a["date"]}] + links)[:5]
                newer = a["date"] >= old.get("date", "")
                deals[deal_id] = {
                    "id": deal_id, "name": name, "type": typ,
                    "status": status if newer else old.get("status", status),
                    "lat": loc["lat"], "lng": loc["lng"], "addr": loc.get("addr", ""),
                    "precise": precise, "date": max(a["date"], old.get("date", "")),
                    "first": old.get("first", a["date"]), "links": links, "auto": True,
                }

        k = norm(a["title"])[:30]
        if k not in seen:
            seen.add(k)
            news.append({"tag": "매매" if typ == "deal" else "개발", "title": a["title"], "sum": a["sum"][:140],
                         "url": a["url"], "date": a["date"], "dealId": deal_id})

    # 직접 추가한 딜
    for d in manual.get("add", []):
        d = {**d, "auto": False}
        d.setdefault("id", hashlib.md5(f"{d['type']}|{norm(d['name'])}".encode()).hexdigest()[:10])
        deals[d["id"]] = d

    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    deal_list = sorted([d for d in deals.values() if d["date"] >= cutoff and norm(d["name"]) not in excl],
                       key=lambda d: d["date"], reverse=True)
    live_ids = {d["id"] for d in deal_list}
    news = sorted(news, key=lambda n: n["date"], reverse=True)[:NEWS_MAX]
    for n in news:
        if n.get("dealId") not in live_ids:
            n["dealId"] = None

    save("deals.json", deal_list)
    save("news.json", news)
    save("geocache.json", cache)
    save("meta.json", {"updated": today.strftime("%Y-%m-%d %H:%M"), "deals": len(deal_list), "news": len(news)})
    print(f"지도 딜 {len(deal_list)}건, 기사 {len(news)}건 저장")


if __name__ == "__main__":
    main()
