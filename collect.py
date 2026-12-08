"""
REdata 매일 수집 스크립트 (AI 판단 버전)

1. 구글 뉴스 RSS(+네이버 키가 있으면 네이버)에서 상업용 부동산 기사 후보를 넓게 모음
2. AI(무료 Gemini, 또는 Claude)가 기사마다 판단:
     업계에서 주목할 만한가 / 매매·개발 / 핵심 자산명 / 금액 / 매수·매도 / 진행 단계 / 위치 검색어
   → 한 번 판단한 기사는 data/llm_cache.json 에 저장해서 다시 묻지 않음 (비용 절약)
3. 같은 자산·같은 딜 기사끼리 묶고, 카카오 로컬 API로 위치를 찾되
   검색 결과가 자산명·지역과 맞을 때만 지도에 찍음
4. data/deals.json, news.json, meta.json 저장

환경변수 (GitHub Secrets):
  GEMINI_API_KEY     — 무료 (aistudio.google.com 에서 발급). 없으면 규칙 기반(rules.py)으로 대신 판단
  ANTHROPIC_API_KEY  — 선택(유료). 있으면 Gemini 대신 Claude로 판단
  KAKAO_REST_KEY     — 위치 찾기
  NAVER_CLIENT_ID / NAVER_CLIENT_SECRET — 선택
"""
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import rules as R

# GitHub Secrets에 키를 붙여넣을 때 끝에 줄바꿈·공백이 섞여 들어가는 경우가 많아 자동으로 제거
for _k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "KAKAO_REST_KEY", "ECOS_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"):
    if os.environ.get(_k) is not None:
        os.environ[_k] = os.environ[_k].strip()

# ============================================================
# 설정
# ============================================================
# 무료: 구글 Gemini API 무료 등급 (GEMINI_API_KEY). 한도에 걸리면 두 번째 모델로 재시도
# 빠른 Lite 모델을 먼저 쓰고(제목 판단엔 충분), 실패할 때만 더 큰 모델로
GEMINI_MODELS = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-3.8-flash"]
# 유료(선택): Claude API 키(ANTHROPIC_API_KEY)가 있으면 이걸 우선 사용
CLAUDE_MODEL = "claude-haiku-5-5"
BATCH = 10                         # 한 번에 판단할 기사 수
MAX_NEW_PER_DAY = 200              # 하루 최대 새로 판단할 기사 수 (비용 상한)
KEEP_DAYS = 120
NEWS_MAX = 80

# 검색어: 넓게 모으고 판단은 AI에게 맡김
R.QUERIES = list(dict.fromkeys(R.QUERIES + [
    "호텔 인수 자산운용", "리츠 편입 오피스", "자산운용 빌딩 매입", "부동산 펀드 매각", "오피스 매각 우협",
    "물류센터 인수 운용사", "데이터센터 개발 착공", "복합개발 인허가", "프라임 오피스 매각", "딜클로징 부동산",
]))

# 주거·주식 기사만 미리 거름 (토큰 절약). 나머지 판단은 AI가 함
RESID = ["아파트", "분양", "재건축", "재개발", "전세", "청약", "오피스텔", "주가", "증시", "목표가", "부고", "[인사]", "[포토]"]
ACTIONS = [w for _, _, ws in R.STATUS_RULES for w in ws] + ["매물", "입찰", "엑시트", "편입", "개발"]

SYSTEM = """너는 한국 상업용 부동산 투자업계(오피스·물류·호텔·데이터센터·리테일·복합개발)의 딜 데이터 애널리스트다.
뉴스 제목 목록을 받아 기사마다 아래 JSON 객체를 만든다. 출력은 JSON 배열만, 설명 없이.

{"i": 번호, "notable": true 또는 false, "why": "판단 이유 10자 내외", "type": "deal" 또는 "dev" 또는 null,
 "status": "...", "asset": "..." 또는 null, "asset_type": "...", "query": "..." 또는 null,
 "region": "..." 또는 null, "amount": 숫자 또는 null, "buyer": "..." 또는 null, "seller": "..." 또는 null}

항목 설명:
- notable: 국내 상업용 부동산 업계 실무자(운용사·리츠·증권·자문사)가 주목할 딜/개발인가
- type: deal=매매·인수·매각, dev=개발·인허가·착공·준공
- status: 매각 추진 / 입찰 / 우선협상자 선정 / 딜클로징 / 매입 / 인허가 / 착공 / 준공 / 개발 추진 중 하나
- asset: 핵심 자산의 고유명, asset_type: 오피스 / 물류 / 호텔 / 데이터센터 / 리테일 / 복합 / 기타
- query: 카카오맵에서 이 자산을 찾을 검색어, region: 시·구 수준 위치 (예: 서울 종로구)
- amount: 거래금액(억 원, 숫자만), buyer: 매수자 또는 개발 주체, seller: 매도자
반드시 올바른 JSON만 출력한다. 주석(//)이나 설명 문장을 넣지 않는다.

판단 규칙:
- notable=false: 해외 자산(美·日·中 등), 주거(아파트·오피스텔), 개인·연예인·재벌가 개인 투자라도 기관 거래가 아니면 제외하지 말고 금액 1,000억 이상이면 true, 그 미만 개인 거래는 false. 지자체 소규모 공공시설, 단순 시황·통계·전망 기사, 주식·실적 기사는 false.
- notable=true 예: 운용사·리츠·신탁·PEF·연기금·보험·대기업이 관여한 매매, 우협 선정·딜클로징·매각 착수, 대형 오피스·물류·호텔·데이터센터 개발의 인허가·착공·준공.
- asset은 이 기사의 '주인공' 자산 하나. 비교·선례로 언급된 다른 자산은 쓰지 않는다.
  예) "파라다이스·코람코, 메종글래드 제주 2200억에 인수…케이스퀘어 홍대 이어 두 번째" → asset "메종글래드 제주" (케이스퀘어 아님)
- 제목에 고유명이 없으면 asset=null. "강남 빌딩", "이천 물류센터", "AI 데이터센터"처럼 지역+일반명사는 고유명이 아니다. 추측해서 지어내지 않는다.
  예) "'애플 강남' 빌딩 2550억 매입" → asset "애플 강남 빌딩", query "애플 강남"
- amount는 그 딜의 가격만. "4분기 물류센터에 1조 투자", "올해 누적 3조"처럼 기간·누적 합계는 amount가 아니다. "2천622억" → 2622, "1.2조" → 12000.
- query는 카카오맵 장소 검색에 넣을 말. 건물 정식명이 알려져 있으면 그것(예: "롯데 덕평 물류센터" → "롯데글로벌로지스 덕평물류센터"), 확실하지 않으면 asset 그대로.
"""


def llm(user, max_tokens=6000):
    if os.getenv("ANTHROPIC_API_KEY"):
        return claude(user, max_tokens)
    return gemini(user, max_tokens)


def post_json(url, body, headers, tries=4, timeout=90):
    data = json.dumps(body).encode()
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")[:300]
            if e.code in (429, 500, 502, 503, 529) and attempt < tries - 1:
                time.sleep(20 * (attempt + 1))       # 무료 한도(분당 요청 수)에 걸리면 잠깐 쉬었다 재시도
                continue
            raise RuntimeError(f"API 오류 {e.code}: {msg}")
    raise RuntimeError("API 재시도 초과")


WORKING = {}


def gemini(user, max_tokens):
    key, last = os.getenv("GEMINI_API_KEY"), None
    body = {"system_instruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 16000,
                                 "responseMimeType": "application/json"}}
    for model in sorted(GEMINI_MODELS, key=lambda m: m != WORKING.get("gemini")):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            resp = post_json(url, body, {"x-goog-api-key": key}, tries=2)
            cand = (resp.get("candidates") or [{}])[0]
            parts = cand.get("content", {}).get("parts")
            if not parts:
                raise RuntimeError(f"빈 응답 (finishReason={cand.get('finishReason')}, {str(resp)[:200]})")
            WORKING["gemini"] = model
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except Exception as e:
            last = e
            print(f"  ! {model} 실패 → 다음 모델 시도: {e}")
    raise RuntimeError(f"Gemini 전부 실패: {last}")


def claude(user, max_tokens):
    resp = post_json("https://api.anthropic.com/v1/messages",
                     {"model": CLAUDE_MODEL, "max_tokens": max_tokens, "system": SYSTEM,
                      "messages": [{"role": "user", "content": user}]},
                     {"x-api-key": os.getenv("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"})
    return "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")


def parse_json_array(text):
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b < 0:
        raise ValueError("JSON 배열 없음")
    raw = text[a:b + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        fixed = re.sub(r"//[^\n\"]*(?=\n)", "", raw)          # // 주석 제거
        fixed = re.sub(r",\s*([}\]])", r"\1", fixed)          # 끝 쉼표 제거
        fixed = re.sub(r"\bTrue\b", "true", re.sub(r"\bFalse\b", "false", re.sub(r"\bNone\b", "null", fixed)))
        return json.loads(fixed)


def akey(a):
    return hashlib.md5(R.norm(a["title"]).encode()).hexdigest()[:16]


def judge(items, cache):
    """캐시에 없는 기사만 AI에게 물어봄"""
    todo = [a for a in items if akey(a) not in cache][:MAX_NEW_PER_DAY]
    print(f"AI 판단 대상 {len(todo)}건 (캐시 {len(items) - len(todo)}건)")
    for s in range(0, len(todo), BATCH):
        chunk = todo[s:s + BATCH]
        lines = "\n".join(f'{i}. [{a["date"]}] {a["title"]}' + (f' ({a["press"]})' if a.get("press") else "")
                          + (f'\n   요약: {a["sum"][:150]}' if a.get("sum") else "")
                          for i, a in enumerate(chunk))
        try:
            out = parse_json_array(llm(f"다음 기사 {len(chunk)}건을 판단하라.\n\n{lines}"))
        except Exception as e:
            print(f"  ! AI 판단 실패({s}~): {e}")
            if s == 0:
                print("  ! 첫 묶음부터 실패 → 키나 모델 문제일 가능성이 큽니다. 위 오류 메시지를 확인하세요.")
            continue
        for o in out:
            try:
                a = chunk[int(o["i"])]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            cache[akey(a)] = {k: o.get(k) for k in ("notable", "why", "type", "status", "asset", "asset_type",
                                                   "query", "region", "amount", "buyer", "seller")}
        time.sleep(5)                            # 무료 등급 분당 한도 여유


def rule_judge(a):
    """API 키가 없을 때: 예전 규칙 기반 판단"""
    c = R.classify(a["title"])
    if not c or R.score(a["title"], a.get("press", "")) < R.MIN_SCORE:
        return {"notable": False}
    name = R.extract_name(a["title"])
    return {"notable": True, "why": "규칙", "type": c[0], "status": c[1], "asset": name,
            "asset_type": R.asset_type(a["title"]), "query": name, "region": R.extract_region(a["title"]),
            "amount": R.amount_eok(a["title"]) or None, "buyer": R.who(a["title"]) or None, "seller": None}


# ============================================================
# 위치: 카카오 검색 결과가 자산명·지역과 맞을 때만 인정
# ============================================================
def locate(j, cache):
    name, query, region = j.get("asset"), j.get("query"), j.get("region") or ""
    if not name:
        return None
    rtoks = [t for t in re.split(r"\s+", region) if len(t) >= 2]
    tries = [q for q in dict.fromkeys([query, name, f"{region} {name}".strip()]) if q]
    for q in tries:
        ck = f"v3|{q}"
        if ck not in cache:
            cache[ck] = kakao(q)
        for d in cache[ck] or []:
            place, addr = d["place"], d["addr"]
            sim = max(R.bigram_score(name, place), R.bigram_score(q, place))
            region_ok = not rtoks or any(t[:2] in addr for t in rtoks)
            district_ok = any(t in addr for t in rtoks if t.endswith(("구", "시", "군")))
            # 이름이 충분히 비슷하거나, 구·시까지 일치하면서 이름이 어느 정도 비슷할 때만 인정
            if (sim >= 0.5 and region_ok) or (sim >= 0.3 and district_ok):
                return d
    return None


def kakao(q):
    key = os.getenv("KAKAO_REST_KEY")
    if not key:
        return None
    url = "https://dapi.kakao.com/v2/local/search/keyword.json?" + urllib.parse.urlencode({"query": q, "size": 5})
    try:
        docs = json.loads(R.get(url, {"Authorization": f"KakaoAK {key}"})).get("documents", [])
    except Exception as e:
        print(f"  ! 카카오 '{q}' 실패: {e}")
        return None
    time.sleep(0.05)
    return [{"lat": round(float(d["y"]), 6), "lng": round(float(d["x"]), 6), "place": d.get("place_name", ""),
             "addr": d.get("road_address_name") or d.get("address_name", "")} for d in docs]


# ============================================================
# 묶기: 같은 자산 / 같은 매수자+비슷한 금액이면 같은 딜
# ============================================================
def same_group(a, g):
    ja, jg = a["j"], g["j"]
    if ja.get("type") != jg.get("type"):
        return False
    ta, tg = ja.get("asset_type"), jg.get("asset_type")
    if ta and tg and ta != tg and "기타" not in (ta, tg) and "복합" not in (ta, tg):
        return False                                # 호텔 딜과 물류 딜은 같은 회사라도 다른 딜
    if ja.get("asset") and jg.get("asset") and R.same_name(ja["asset"], jg["asset"]):
        return True
    near = R.days(a["date"], g["date"]) <= 14
    amt_a, amt_g = ja.get("amount") or 0, jg.get("amount") or 0
    close_amt = min(amt_a, amt_g) >= 300 and abs(amt_a - amt_g) / max(amt_a, amt_g) <= 0.05
    same_party = any(x and y and R.same_who(x, y) for x in (ja.get("buyer"), ja.get("seller"))
                     for y in (jg.get("buyer"), jg.get("seller")))
    one_unnamed = not ja.get("asset") or not jg.get("asset")
    share_word = bool(R.tokens(a["title"]) & R.tokens(g["title"]))
    # 금액이 거의 같고 (같은 매수·매도자이거나, 한쪽이 자산명 없는 기사면서 제목에 공통 단어가 있으면) 같은 딜
    if near and close_amt and (same_party or (one_unnamed and share_word)):
        return True
    # 자산명 없는 요약 기사 + 같은 매수·매도자 + 3일 이내
    if R.days(a["date"], g["date"]) <= 3 and same_party and one_unnamed:
        return True
    return False


def main():
    today = dt.datetime.now(R.KST)
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    manual = R.load("manual.json", {"exclude": [], "fix": {}, "add": []})
    excl = {R.norm(x) for x in manual.get("exclude", [])}
    geo = R.load("geocache.json", {})
    jcache = R.load("llm_cache.json", {})

    # 1) 기사 모으기
    archive = R.load("articles.json", None)
    if archive is None:
        archive = [{k: n.get(k, "") for k in ("title", "sum", "url", "date", "press")} for n in R.load("news.json", [])]
    raw = R.collect()
    print(f"오늘 수집 {len(raw)}건")
    pool, seen_u, seen_t = [], set(), set()
    for a in archive + raw:
        t = R.norm(a["title"])
        if (a["date"] < cutoff or a["url"] in seen_u or t in seen_t
                or any(w in a["title"] for w in RESID) or not any(w in a["title"] for w in ACTIONS)):
            continue
        seen_u.add(a["url"]); seen_t.add(t)
        pool.append({k: a.get(k, "") for k in ("title", "sum", "url", "date", "press")})

    # 2) 판단
    use_ai = bool(os.getenv("GEMINI_API_KEY") or os.getenv("ANTHROPIC_API_KEY"))
    if use_ai:
        judge(pool, jcache)
    fallback = 0
    for a in pool:
        a["j"] = jcache.get(akey(a)) if use_ai else None
        if a["j"] is None:                          # AI 판단 실패·한도 초과분은 규칙으로 대신
            a["j"] = rule_judge(a)
            fallback += use_ai
    if fallback:
        print(f"  ! AI가 판단하지 못한 {fallback}건은 규칙 기반으로 대신 판단")
    good = [a for a in pool if a.get("j") and a["j"].get("notable") and a["j"].get("type") in ("deal", "dev")
            and not (a["j"].get("asset") and R.norm(a["j"]["asset"]) in excl)]
    ai_ok = use_ai and fallback < len(pool)
    print(f"{'AI' if ai_ok else '규칙'} 판단: 주목할 기사 {len(good)}건 / 후보 {len(pool)}건")

    # 3) 묶기 (최신 기사부터)
    groups = []
    for a in sorted(good, key=lambda x: x["date"], reverse=True):
        g = next((g for g in groups if any(same_group(a, m) for m in g["members"])), None)
        if g:
            g["members"].append(a)
        else:
            groups.append({"members": [a]})

    # 4) 딜·피드 만들기
    deals, news = [], []
    for g in groups:
        ms = g["members"]                                   # 최신순
        lead = next((m for m in ms if m["j"].get("asset")), ms[0])
        j = lead["j"]
        pick = lambda k: next((m["j"].get(k) for m in ms if m["j"].get(k)), None)
        info = {"type": j["type"], "status": ms[0]["j"].get("status") or j.get("status") or "",
                "asset": pick("asset"), "asset_type": j.get("asset_type") or pick("asset_type") or "기타",
                "amt": j.get("amount") or pick("amount") or 0,
                "buyer": j.get("buyer") or pick("buyer") or "", "seller": j.get("seller") or pick("seller") or ""}
        did = None
        if info["asset"]:
            fix = manual.get("fix", {}).get(info["asset"])
            src = next(m["j"] for m in ms if m["j"].get("asset") == info["asset"])   # 같은 기사의 검색어·지역 사용
            loc = fix or locate(src, geo)
            if loc:
                did = hashlib.md5(f'{info["type"]}|{R.norm(info["asset"])}'.encode()).hexdigest()[:10]
                deals.append({"id": did, "name": info["asset"], "type": info["type"], "status": info["status"],
                              "asset": info["asset_type"], "amt": info["amt"], "buyer": info["buyer"],
                              "seller": info["seller"], "lat": loc["lat"], "lng": loc["lng"],
                              "addr": loc.get("addr", ""), "place": loc.get("place", ""),
                              "date": ms[0]["date"], "first": ms[-1]["date"], "precise": True,
                              "links": [{"title": m["title"], "url": m["url"], "date": m["date"]} for m in ms[:5]]})
        news.append({"tag": "매매" if info["type"] == "deal" else "개발", "title": lead["title"], "url": lead["url"],
                     "press": lead.get("press", ""), "date": ms[0]["date"], "dealId": did, "n": len(ms),
                     "amt": info["amt"], "asset": info["asset_type"], "buyer": info["buyer"],
                     "seller": info["seller"], "why": j.get("why") or "", "sum": lead.get("sum", "")[:140]})

    for d in manual.get("add", []):
        d = {**d, "auto": False}
        d.setdefault("id", hashlib.md5(f"{d['type']}|{R.norm(d['name'])}".encode()).hexdigest()[:10])
        deals.append(d)

    deals.sort(key=lambda d: d["date"], reverse=True)
    news.sort(key=lambda n: n["date"], reverse=True)
    news = news[:NEWS_MAX]

    for a in pool:
        a.pop("j", None)
    R.save("articles.json", pool)
    R.save("llm_cache.json", jcache)
    R.save("geocache.json", geo)
    R.save("deals.json", deals)
    R.save("news.json", news)
    R.save("meta.json", {"updated": today.strftime("%Y-%m-%d %H:%M"), "deals": len(deals), "news": len(news),
                         "mode": "ai" if ai_ok else "rules", "ai_failed": fallback})
    print(f"→ 지도 딜 {len(deals)}건, 피드 {len(news)}건 저장")


if __name__ == "__main__":
    main()
