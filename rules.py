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
    ("deal", "딜클로징",        ["딜클로징", "클로징", "거래 종결", "거래종결", "잔금", "매입 완료", "인수 완료", "매각 완료", "매입 마무리", "인수 마무리", "마무리"]),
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
           "美", "日", "中", "英", "獨", "佛", "뉴욕", "런던", "도쿄", "홍콩", "호주", "글로벌",
           "연예인", "배우", "가수", "방송인", "건물주", "시세차익", "낙찰받", "경매", "꼬마빌딩", "농협", "로컬푸드",
           "복합문화센터", "행정복지센터", "도서관", "체육관", "학교", "병원", "모텔", "원룸", "상가주택",
           "오피스텔", "미국", "일본", "중국", "베트남", "유럽", "해외", "[포토]", "[인사]", "부고"]

# 자산명으로 인정할 끝말
NAME_SUFFIX = ("물류센터", "데이터센터", "타워", "빌딩", "센터", "호텔", "스퀘어", "플라자", "사옥", "몰", "리조트", "파크", "부지", "캠퍼스", "IDC")
# 끝말만 단독으로 나왔을 때 앞 단어를 붙여 이름을 만듦 (예: "롯데덕평 물류센터")
GENERIC = {"물류센터", "데이터센터", "호텔", "사옥", "빌딩", "오피스", "부지", "센터", "타워", "리조트"}
# 이름 앞 단어로 쓰면 안 되는 일반어
NOT_NAME = {"활용", "개인회사", "소유", "회사", "통해", "보유", "매입한", "인수한", "매각한", "AI", "하이퍼스케일", "도심형", "복합", "친환경", "스마트", "물류", "오피스", "상온", "저온", "콜드체인",
            "자체", "임대형", "코로케이션", "엣지", "대표", "랜드마크", "고급", "특급", "비즈니스", "부티크",
            "서울", "국내", "수도권", "대형", "신규", "연내", "올해", "내년", "프라임", "도심", "주요", "핵심", "인근",
            "신축", "노후", "첫", "새", "해당", "이", "그", "등", "및", "A급", "대규모", "초대형"}

# ---- 업계 주목도 점수 (MIN_SCORE 이상만 화면에 표시) ----
MIN_SCORE = 3
PLAYERS = ["자산운용", "운용", "리츠", "REITs", "자산신탁", "부동산신탁", "코람코", "이지스", "마스턴", "캡스톤", "페블스톤",
           "젠스타", "삼성SRA", "미래에셋", "KB", "신한", "하나", "NH", "한화", "IGIS", "디앤디", "SK", "GS", "DL",
           "롯데", "현대", "이랜드", "블랙스톤", "KKR", "브룩필드", "ARA", "ESR", "GIC", "캐피탈랜드", "아센다스",
           "PEF", "사모", "펀드", "공제회", "연기금", "국민연금", "생명", "손보", "캐피탈", "증권", "디벨로퍼", "시행사"]
DEAL_TERMS = ["우선협상대상자", "우협", "딜클로징", "클로징", "매각주관", "본입찰", "예비입찰", "입찰", "셀다운",
              "인수금융", "브릿지론", "PF", "엑시트", "원매자", "실사", "3.3㎡당", "평당", "연면적", "매각 본격화",
              "매각 착수", "매물", "인허가", "착공", "준공", "사업계획 승인", "건축심의", "조건부 인가",
              "조건부 의결", "건축허가", "심의 통과", "지구단위계획"]
SPECIALIST = ["더벨", "딜사이트", "인베스트조선", "마켓인사이트", "레이더M", "마켓워치", "마켓in", "비즈워치",
              "팍스넷", "땅집고", "리얼티", "블룸버그", "단독"]


def amount_eok(title):
    """제목의 거래 금액을 억 단위로 (2천622억 → 2622, 1.15조 → 11500).
    '4분기 물류센터에 1조', '올해 누적 3조'처럼 기간·누적 합계로 보이는 금액은 제외하고 가장 큰 값."""
    t = title.replace(",", "")
    pat = re.compile(r"(\d+(?:\.\d+)?)\s*조(?:\s*(\d+)천)?(?:\s*(\d+))?\s*억?|(?<![\d.])(\d+)천(\d*)\s*억|(?<![\d.천조])(\d+(?:\.\d+)?)\s*억")
    best = 0
    for m in pat.finditer(t):
        before = t[max(0, m.start() - 12):m.start()]
        if re.search(r"분기|올해|연간|누적|총|상반기|하반기|연내|목표", before):
            continue
        if m.group(1):
            v = float(m.group(1)) * 10000 + int(m.group(2) or 0) * 1000 + int(m.group(3) or 0)
        elif m.group(4):
            v = int(m.group(4)) * 1000 + int(m.group(5) or 0)
        else:
            v = float(m.group(6))
        best = max(best, v)
    return int(best)


DEV_GATE = ["서울시", "도시건축공동위원회", "지구단위계획", "사업계획 승인", "건축심의"]


def score(title, press=""):
    s, amt = 0, amount_eok(title)
    gate = (any(p in title for p in PLAYERS) or amt >= 1000 or any(w in title or w in press for w in SPECIALIST)
            or any(w in title for w in DEV_GATE))
    if not gate:                                  # 개인 건물주·지자체 소규모 사업 등은 제외
        return 0
    s += 3 if amt >= 1000 else 2 if amt >= 300 else 1 if amt >= 100 else 0
    s += 2 if any(p in title for p in PLAYERS) else 0
    s += 2 if any(w in title for w in DEAL_TERMS) else 0
    s += 2 if any(w in title or w in press for w in SPECIALIST) else 0
    s += 1 if extract_name(title) else 0          # 구체적인 자산명이 있으면 +1
    return s


ASSET_TYPES = [("데이터센터", ["데이터센터", "IDC"]), ("물류", ["물류"]), ("호텔", ["호텔", "리조트"]),
               ("리테일", ["몰", "백화점", "아울렛", "마트", "쇼핑", "리테일"]),
               ("오피스", ["오피스", "빌딩", "타워", "사옥", "스퀘어", "플라자", "센터"])]


def asset_type(title):
    for name, words in ASSET_TYPES:
        if any(w in title for w in words):
            return name
    return "기타"


def who(title):
    """'코람코, 덕평물류센터…'처럼 맨 앞 쉼표 앞의 주체"""
    t = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", title)
    m = re.match(r"([^,，…\.]{2,15}),", t)
    return m.group(1).strip(" '\"‘’“”") if m else ""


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
             "url": i.get("originallink") or i["link"], "date": to_date(i["pubDate"]), "src": "naver", "press": ""}
            for i in data.get("items", [])]


def google(query):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": f"{query} when:3d", "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
    root = ET.fromstring(get(url))
    out = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        press = it.findtext("source") or ""
        m = re.search(r"\s+-\s+([^-]+)$", title)
        press = press or (m.group(1) if m else "")
        title = re.sub(r"\s+-\s+[^-]+$", "", title)          # 끝의 " - 언론사" 제거
        link = (it.findtext("link") or "").replace("/rss/articles/", "/articles/")
        out.append({"title": title, "sum": "", "url": link, "press": press.strip(),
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


QUOTE = re.compile(r"[‘'\"“]([^’'\"”]{2,14})[’'\"”]")
PLACEWORD = re.compile(r"(대로|로|길|동|구|역|시|군)$")


def main_clause(title):
    """'A…B' 제목에서 딜 동사(인수·매각·착공 등)가 들어 있는 문장만 사용 (곁가지 문장의 자산명 배제)"""
    parts = [p for p in re.split(r"…|\.{2,}", title) if p.strip()]
    for p in parts:
        if any(w in p for _, _, ws in STATUS_RULES for w in ws):
            return p
    return parts[0] if parts else title


def is_place(w):
    return w in AREAS or bool(PLACEWORD.search(w)) or bool(REGION.fullmatch(w))


def suffix_name(c):
    for seg in re.split(r"[,，]", c):            # 이름은 쉼표를 넘지 않음
        n = _suffix_seg(seg)
        if n:
            return n
    return None


def _suffix_seg(seg):
    toks = re.sub(r"[‘’“”'\"\[\]<>()…·:|/]", " ", seg).split()
    for i, tok in enumerate(toks):
        base = tok if tok.endswith(NAME_SUFFIX) else PARTICLE.sub("", tok)
        if not base.endswith(NAME_SUFFIX):
            continue
        suf = next(x for x in NAME_SUFFIX if base.endswith(x))
        if base[:-len(suf)] in NOT_NAME:         # "AI데이터센터" 같은 일반명사
            continue
        if base in GENERIC:                      # "물류센터"만 있으면 앞 단어를 붙임
            if i == 0:
                continue
            prev = re.sub(r"(에서|에|의)$", "", toks[i - 1])
            bad = lambda w: (w in NOT_NAME or w in ACTION or len(w) < 2 or w[0].isdigit()
                             or not re.search(r"[가-힣A-Za-z]", w))
            if bad(prev):
                continue
            if is_place(prev):                   # "강남 빌딩"처럼 지역+일반명사는 이름이 아님
                p2 = toks[i - 2] if i >= 2 else ""
                if p2 and not bad(p2) and not is_place(p2):
                    return f"{p2} {prev} {base}"     # "롯데 덕평 물류센터"는 인정
                continue
            return f"{prev} {base}"
        if len(base) >= 3:
            return base
    return None


def object_phrase(c):
    """'주체, 메종글래드 제주 2200억에 인수' → '메종글래드 제주' (이름에 건물 끝말이 없는 경우)"""
    m = re.search(r",\s*(.+)", c)
    toks = re.sub(r"[‘’“”'\"\[\]<>()·:|/]", " ", m.group(1) if m else c).split()
    out = []
    for tok in toks:
        w = re.sub(r"(에서|은|는|을|를|의|에)$", "", tok)
        if (re.match(r"\d", tok) or w in ACTION or any(a in tok for a in ACTION if len(a) >= 2)
                or any(g in tok for g in GENERIC) or w in ("오피스", "부지")):
            break
        out.append(w)
    out = out[-2:]
    if not out or all(w in NOT_NAME or is_place(w) for w in out):
        return None
    name = " ".join(out)
    return name if len(norm(name)) >= 4 else None


def extract_name(title):
    c = main_clause(title)
    for m in QUOTE.finditer(c):                 # 따옴표 안 이름이 가장 확실 ('D타워 효제', '애플 강남')
        q = m.group(1).strip()
        if not re.search(r"(다|요|며|고|죠|까)$", q) and q not in NOT_NAME and len(norm(q)) >= 3:
            return q
    return suffix_name(c) or object_phrase(c)


def is_quoted(title, name):
    return any(m.group(1).strip() == name for m in QUOTE.finditer(title))


REGION = re.compile(r"(?<![가-힣])([가-힣]{2,4}(?:특별시|광역시|시|군|구|동|읍|면))(?=$|[^가-힣]|에|의|서|은|는|을|를|로)")


def extract_region(title):
    for a in AREAS:
        if a in title:
            return a
    for m in REGION.finditer(title):
        r = m.group(1)
        if not r.endswith(("공시", "증시", "개시", "당시", "동시", "출시", "게시", "표시", "지시", "활동", "이동", "변동",
                           "공동", "연동", "가동", "운동", "자동", "행동", "연구", "요구", "추구", "탐구", "도구")):
            return r
    return None


# ============================================================
# 5) 위치 변환 — 카카오 로컬 API (결과는 geocache.json에 저장해서 재사용)
# ============================================================
def bigram_score(name, place):
    a, b = norm(name), norm(place)
    grams = [a[i:i + 2] for i in range(len(a) - 1)] or [a]
    return sum(g in b for g in grams) / len(grams)


def geocode(query, cache, name=None):
    """카카오 키워드 검색. name을 주면 검색 결과 5개 중 장소명이 name과 비슷한 곳만 인정."""
    ck = f"v2|{query}|{name or ''}"
    if ck in cache:
        return cache[ck]
    key = os.getenv("KAKAO_REST_KEY")
    if not key:
        return None
    url = "https://dapi.kakao.com/v2/local/search/keyword.json?" + urllib.parse.urlencode({"query": query, "size": 5})
    try:
        docs = json.loads(get(url, {"Authorization": f"KakaoAK {key}"})).get("documents", [])
    except Exception as e:
        print(f"  ! 카카오 '{query}' 실패: {e}")
        return None
    res = None
    for d in docs:
        if name and bigram_score(name, d.get("place_name", "")) < 0.6:
            continue
        res = {"lat": round(float(d["y"]), 6), "lng": round(float(d["x"]), 6),
               "addr": d.get("road_address_name") or d.get("address_name", ""), "place": d.get("place_name", "")}
        break
    cache[ck] = res
    time.sleep(0.05)
    return res


ACTION = {w for _, _, ws in STATUS_RULES for w in ws} | {"준공", "전", "후", "앞두고", "추진", "완료", "선정", "본격화"}


def next_word(title, name):
    """자산명 바로 뒤 단어 (예: 'D타워 효제'의 '효제') — 동명 건물 구분용"""
    t = re.sub(r"[‘’“”'\"\[\]<>()…,·:|/]", " ", title)
    i = t.find(name)
    if i < 0:
        return None
    rest = t[i + len(name):].split()
    if not rest:
        return None
    w = PARTICLE.sub("", rest[0])
    if 2 <= len(w) <= 4 and re.fullmatch(r"[가-힣A-Za-z0-9]+", w) and w not in ACTION:
        return w
    return None


def locate(title, name, cache):
    """지역명·뒷단어로 범위를 좁혀 검색. 이름이 짧고 흔한데(예: D타워) 단서가 없거나,
    검색 결과가 이름과 맞지 않으면 지도에 찍지 않음 (틀린 위치보다 빠지는 게 낫다)."""
    region, nxt = extract_region(title), next_word(title, name)
    queries = []
    if region and region not in name:
        queries.append(f"{region} {name}")
    if nxt:
        queries.append(f"{name} {nxt}")
    if len(norm(name)) > 5 or is_quoted(title, name):
        queries.append(name)
    for q in queries:
        loc = geocode(q, cache, name)
        if loc:
            return loc, True
    return None, False


# ============================================================
# 6) 메인
# ============================================================
def km(a, b):
    import math
    dy = (a["lat"] - b["lat"]) * 111
    dx = (a["lng"] - b["lng"]) * 111 * math.cos(math.radians(a["lat"]))
    return (dx * dx + dy * dy) ** .5


def same_name(a, b):
    a, b = norm(a), norm(b)
    return min(len(a), len(b)) >= 4 and (a in b or b in a)


def same_who(a, b):
    a, b = norm(a), norm(b)
    return min(len(a), len(b)) >= 2 and (a in b or b in a)


def jaccard(a, b):
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    return len(ga & gb) / max(1, len(ga | gb))


GENERIC_TOK = set(RELEVANT) | set(ASSET_WORDS) | set(ACTION_WORDS) | {"서울", "시장", "투자", "거래", "이슈분석", "단독",
               "규모", "억원", "조원", "올해", "내년", "연말", "추진", "본격화", "완료", "마무리", "인수", "매입", "매각"}


def tokens(title):
    t = re.sub(r"\[[^\]]*\]", " ", title)                     # [단독] [이슈분석] 같은 말머리 제거
    out = set()
    for w in re.split(r"[^0-9A-Za-z가-힣]+", t):
        w = PARTICLE.sub("", w)
        if len(w) >= 2 and w not in GENERIC_TOK and w not in ACTION:
            out.add(w)
    return out


def days(a, b):
    return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)


def main():
    today = dt.datetime.now(KST)
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    manual = load("manual.json", {"exclude": [], "fix": {}, "add": []})
    excl = {norm(x) for x in manual.get("exclude", [])}
    cache = load("geocache.json", {})

    # --- 기사 보관함: 지난 수집분 + 오늘 수집분 (처음엔 기존 news.json으로 시작) ---
    archive = load("articles.json", None)
    if archive is None:
        archive = [{k: n.get(k, "") for k in ("title", "sum", "url", "date")} for n in load("news.json", [])]
    raw = collect()
    print(f"오늘 수집 기사 {len(raw)}건")
    pool, seen_url, seen_title = [], set(), set()
    for a in archive + raw:
        t = norm(a["title"])
        if a["date"] < cutoff or a["url"] in seen_url or t in seen_title or not classify(a["title"]):
            continue
        seen_url.add(a["url"]); seen_title.add(t)
        pool.append({k: a.get(k, "") for k in ("title", "sum", "url", "date", "press")})
    pool.sort(key=lambda x: x["date"])          # 오래된 것부터 → 최신 상태가 마지막에 반영

    # --- 딜 만들기: 이름이 겹치거나(덕평물류센터 ⊂ 롯데덕평물류센터) 300m 안이면 같은 딜 ---
    pool_all = pool
    pool = [a for a in pool if score(a["title"], a.get("press", "")) >= MIN_SCORE]
    print(f"주목도 {MIN_SCORE}점 이상 {len(pool)}건 / 전체 {len(pool_all)}건")
    deals = {}
    for a in pool:
        typ, status = classify(a["title"])
        a["amt"], a["asset"], a["who"] = amount_eok(a["title"]), asset_type(a["title"]), who(a["title"])
        name = extract_name(a["title"])
        a["typ"], a["name"], a["dealId"] = typ, name, None
        if not name or norm(name) in excl:
            continue
        fix = manual.get("fix", {}).get(name)
        loc, precise = (fix, True) if fix else locate(a["title"], name, cache)
        if not loc:
            continue
        d = next((d for d in deals.values() if d["type"] == typ and
                  (same_name(d["name"], name) or (precise and d["precise"] and km(d, loc) < 0.3))), None)
        if d is None:
            did = hashlib.md5(f"{typ}|{norm(name)}".encode()).hexdigest()[:10]
            d = deals[did] = {"id": did, "name": name, "type": typ, "status": status,
                              "lat": loc["lat"], "lng": loc["lng"], "addr": loc.get("addr", ""),
                              "precise": precise, "date": a["date"], "first": a["date"],
                              "links": [], "auto": True, "v": 2, "asset": a["asset"], "amt": 0, "who": a["who"]}
        elif precise and not d["precise"]:      # 대략 위치였는데 정확한 위치가 나오면 교체
            d.update(lat=loc["lat"], lng=loc["lng"], addr=loc.get("addr", ""), precise=True)
        if a["date"] >= d["date"]:
            d["status"], d["date"] = status, a["date"]
        d["amt"] = max(d.get("amt", 0), a["amt"])
        d["who"] = d.get("who") or a["who"]
        d["links"] = ([{"title": a["title"], "url": a["url"], "date": a["date"]}] + d["links"])[:5]
        a["dealId"] = d["id"]

    for d in manual.get("add", []):
        d = {**d, "auto": False}
        d.setdefault("id", hashlib.md5(f"{d['type']}|{norm(d['name'])}".encode()).hexdigest()[:10])
        deals[d["id"]] = d

    # --- MarketBeat: 같은 딜 / 같은 자산명 / 제목이 비슷한 기사는 하나로 묶고 최신 기사만 보여줌 ---
    groups = []
    for a in sorted(pool, key=lambda x: x["date"], reverse=True):
        t = norm(a["title"])
        g = next((g for g in groups if
                  (a["dealId"] and a["dealId"] == g["dealId"]) or
                  (a["name"] and g["name"] and a["typ"] == g["typ"] and same_name(a["name"], g["name"])) or
                  jaccard(t, g["_t"]) >= 0.45 or
                  (a["typ"] == g["typ"] and days(a["date"], g["date"]) <= 3 and len(tokens(a["title"]) & g["_k"]) >= 2) or
                  (a["typ"] == g["typ"] and days(a["date"], g["date"]) <= 3 and min(a["amt"], g["amt"]) >= 300 and
                   abs(a["amt"] - g["amt"]) / max(a["amt"], g["amt"]) <= 0.05 and tokens(a["title"]) & g["_k"]) or
                  # 같은 회사 소식인데 한쪽이 자산명 없는 요약 기사면 같은 이야기로 봄
                  (a["typ"] == g["typ"] and days(a["date"], g["date"]) <= 3 and a["who"] and g["who"] and
                   (not a["name"] or not g["name"]) and same_who(a["who"], g["who"]))), None)
        if g:
            g["n"] += 1
            g["amt"] = max(g["amt"], a["amt"])
            g["_k"] |= tokens(a["title"])
            if not g["name"] and a["name"]:        # 대표 기사는 자산명이 드러난 기사로
                g.update(title=a["title"], url=a["url"], sum=a["sum"][:140], press=a.get("press", ""))
            g["dealId"] = g["dealId"] or a["dealId"]
            g["name"] = g["name"] or a["name"]
            continue
        groups.append({"tag": "매매" if a["typ"] == "deal" else "개발", "title": a["title"], "sum": a["sum"][:140],
                       "url": a["url"], "date": a["date"], "dealId": a["dealId"], "n": 1,
                       "amt": a["amt"], "asset": a["asset"], "who": a["who"], "press": a.get("press", ""),
                       "name": a["name"], "typ": a["typ"], "_t": t, "_k": tokens(a["title"])})
    news = [{k: v for k, v in g.items() if k not in ("name", "typ", "_t", "_k")} for g in groups[:NEWS_MAX]]

    deal_list = sorted([d for d in deals.values() if d["date"] >= cutoff and norm(d["name"]) not in excl],
                       key=lambda d: d["date"], reverse=True)

    save("articles.json", pool_all)
    save("deals.json", deal_list)
    save("news.json", news)
    save("geocache.json", cache)
    save("meta.json", {"updated": today.strftime("%Y-%m-%d %H:%M"), "deals": len(deal_list), "news": len(news)})
    print(f"보관 기사 {len(pool)}건 → 지도 딜 {len(deal_list)}건, MarketBeat {len(news)}건")


if __name__ == "__main__":
    main()
