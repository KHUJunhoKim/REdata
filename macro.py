"""
매크로 지표 수집 → data/macro.json
- 국내: 한국은행 ECOS API (무료 키 필요, 환경변수 ECOS_KEY)
    기준금리, 국고채 3년·10년, 회사채 3년(AA-), CD 91일, 원/달러 환율
- 미국: FRED 공개 CSV (키 필요 없음)
    연방기금금리 상단, 미국채 2년·10년
- 계산: 한·미 10년 금리차
지표 하나가 실패해도 나머지는 저장합니다.
"""
import csv
import datetime as dt
import io
import json
import os
import urllib.request

# GitHub Secrets에 키를 붙여넣을 때 끝에 줄바꿈·공백이 섞여 들어가는 경우가 많아 자동으로 제거
for _k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "KAKAO_REST_KEY", "ECOS_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"):
    if os.environ.get(_k) is not None:
        os.environ[_k] = os.environ[_k].strip()

KST = dt.timezone(dt.timedelta(hours=9))
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
UA = {"User-Agent": "Mozilla/5.0 (REdata macro)"}
DAYS = 60          # 최근 몇 일치로 추세(스파크라인)를 그릴지

# (키, 이름, 묶음, 통계표코드, 주기, 항목코드, 단위)
ECOS = [
    ("kr_base", "한은 기준금리",   "국내 금리", "722Y001", "D", "0101000",   "%"),
    ("kr_3y",   "국고채 3년",      "국내 금리", "817Y002", "D", "010200000", "%"),
    ("kr_10y",  "국고채 10년",     "국내 금리", "817Y002", "D", "010210000", "%"),
    ("kr_corp", "회사채 3년(AA-)", "국내 금리", "817Y002", "D", "010300000", "%"),
    ("kr_cd",   "CD 91일",         "국내 금리", "817Y002", "D", "010502000", "%"),
    ("usdkrw",  "원/달러 환율",    "환율",      "731Y001", "D", "0000001",   "원"),
]
FRED = [
    ("us_ff",  "美 기준금리(상단)", "미국 금리", "DFEDTARU", "%"),
    ("us_2y",  "美 국채 2년",       "미국 금리", "DGS2",     "%"),
    ("us_10y", "美 국채 10년",      "미국 금리", "DGS10",    "%"),
]


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return r.read().decode("utf-8")


def ecos(stat, cycle, item, start, end):
    key = os.getenv("ECOS_KEY")
    if not key:
        raise RuntimeError("ECOS_KEY 없음")
    url = f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/{stat}/{cycle}/{start}/{end}/{item}"
    data = json.loads(get(url))
    rows = data.get("StatisticSearch", {}).get("row", [])
    if not rows:
        raise RuntimeError(data.get("RESULT", {}).get("MESSAGE", "데이터 없음"))
    out = []
    for r in rows:
        t = r["TIME"]
        d = f"{t[:4]}-{t[4:6]}-{t[6:8]}" if len(t) == 8 else f"{t[:4]}-{t[4:6]}-01"
        try:
            out.append((d, float(r["DATA_VALUE"])))
        except (TypeError, ValueError):
            pass
    return out


def fred(series, start):
    text = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}")
    rows = list(csv.reader(io.StringIO(text)))[1:]
    out = []
    for r in rows:
        try:
            out.append((r[0], float(r[1])))
        except (ValueError, IndexError):        # 휴일은 '.' 로 비어 있음
            pass
    return out


def summarize(key, label, group, unit, series):
    series = sorted(series)[-DAYS:]
    if not series:
        return None
    d, v = series[-1]
    prev = series[-2][1] if len(series) > 1 else v
    if unit == "%":
        chg, chg_unit = round(v - prev, 3), "%p"
    else:
        chg, chg_unit = (round((v - prev) / prev * 100, 2) if prev else 0), "%"
    return {"key": key, "label": label, "group": group, "value": v, "unit": unit, "chg": chg,
            "chg_unit": chg_unit, "date": d, "spark": [x[1] for x in series]}


def main():
    today = dt.datetime.now(KST)
    start = today - dt.timedelta(days=DAYS * 2)
    items, series = [], {}

    for key, label, group, stat, cycle, item, unit in ECOS:
        try:
            s = ecos(stat, cycle, item, start.strftime("%Y%m%d"), today.strftime("%Y%m%d"))
        except Exception as e:
            try:                                  # 일별이 안 되는 통계표는 월별로 재시도
                s = ecos(stat, "M", item, start.strftime("%Y%m"), today.strftime("%Y%m"))
            except Exception:
                print(f"  ! {label} 실패: {e}")
                continue
        series[key] = s
        it = summarize(key, label, group, unit, s)
        if it:
            items.append(it)

    for key, label, group, sid, unit in FRED:
        try:
            s = fred(sid, start.strftime("%Y-%m-%d"))
        except Exception as e:
            print(f"  ! {label} 실패: {e}")
            continue
        series[key] = s
        it = summarize(key, label, group, unit, s)
        if it:
            items.append(it)

    # 한·미 10년 금리차 (같은 날짜끼리)
    if "kr_10y" in series and "us_10y" in series:
        us = dict(series["us_10y"])
        diff = [(d, round(v - us[d], 3)) for d, v in series["kr_10y"] if d in us]
        it = summarize("spread", "한·미 10년 금리차", "미국 금리", "%", diff)
        if it:
            items.append(it)

    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "macro.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": today.strftime("%Y-%m-%d %H:%M"), "items": items}, f, ensure_ascii=False, indent=1)
    print(f"매크로 지표 {len(items)}개 저장")


if __name__ == "__main__":
    main()
