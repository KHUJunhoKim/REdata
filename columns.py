"""
칼럼 수집 → data/columns.json

소스마다 글 목록을 자동으로 찾음 (사이트 형식을 몰라도 되게):
  1) 사이트맵(sitemap.xml, robots.txt에 적힌 사이트맵) → 지금까지 올라온 글 전체
  2) RSS/Atom 피드 → 새 글
  3) 둘 다 없으면 첫 화면에서 글 링크 추출
새 글은 페이지를 열어 제목·날짜·본문 앞부분을 읽고, AI(무료 Gemini)가 한 줄 요약을 씀.
본문은 저장하지 않고 제목·한 줄 요약·원문 링크만 보여줌.

소스 추가: 아래 SOURCES에 한 줄 추가
"""
import datetime as dt
import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import collect as C        # 키 정리, AI 호출 함수 재사용
import rules as R

SOURCES = [
    # (이름, 사이트 주소)
    ("이지스 언폴드", "https://blog.igisam.com/"),
]

MAX_NEW_PER_RUN = 120     # 한 번에 새로 읽을 글 수 (글이 아주 많으면 며칠에 걸쳐 전체가 채워짐)
AI_BATCH = 5

SUMMARY_SYSTEM = """너는 부동산 투자업계 칼럼을 정리하는 에디터다.
각 글의 제목과 본문 앞부분을 보고 JSON 배열만 출력한다. 설명 없이.
[{"i": 번호, "summary": "핵심을 담은 한 줄 요약 (40~70자, 존댓말 아닌 '~다/~함' 체)", "tags": ["주제 1~3개"]}]
tags는 다음 중에서만: 오피스, 물류, 호텔, 데이터센터, 리테일, 주거, 리츠, 금리·거시, 자본시장, 개발, 도시·공간, 해외, 기타.
본문에 없는 내용을 지어내지 않는다."""

UA = {"User-Agent": "Mozilla/5.0 (compatible; REdata column bot; +https://github.com)"}


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, "ignore")


def strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def same_site(url, base):
    return urllib.parse.urlparse(url).netloc.replace("www.", "") == urllib.parse.urlparse(base).netloc.replace("www.", "")


NOT_POST = re.compile(r"/(tag|tags|category|categories|author|page|search|about|privacy|login|wp-|feed|rss)(/|$|\?)|\.(jpg|png|gif|pdf|xml|css|js)$", re.I)


def looks_like_post(url, base):
    p = urllib.parse.urlparse(url)
    if not same_site(url, base) or NOT_POST.search(p.path) or p.path.strip("/") == "":
        return False
    return bool(re.search(r"\d|/(post|posts|entry|article|archives|blog|contents?|story)/", p.path)) or p.path.count("/") >= 2


# ---------------- 글 목록 찾기 ----------------
def from_sitemap(base):
    cands = [urllib.parse.urljoin(base, "/sitemap.xml"), urllib.parse.urljoin(base, "/sitemap_index.xml")]
    try:
        for line in fetch(urllib.parse.urljoin(base, "/robots.txt")).splitlines():
            if line.lower().startswith("sitemap:"):
                cands.insert(0, line.split(":", 1)[1].strip())
    except Exception:
        pass
    out, seen = {}, set()

    def walk(url, depth=0):
        if url in seen or depth > 2:
            return
        seen.add(url)
        try:
            root = strip_ns(ET.fromstring(fetch(url).encode("utf-8")))
        except Exception:
            return
        for sm in root.findall("sitemap"):
            loc = (sm.findtext("loc") or "").strip()
            if loc and not re.search(r"(tag|category|author|page)", loc):
                walk(loc, depth + 1)
        for u in root.findall("url"):
            loc = (u.findtext("loc") or "").strip()
            if loc and looks_like_post(loc, base):
                out[loc] = {"url": loc, "date": (u.findtext("lastmod") or "")[:10]}

    for c in cands:
        walk(c)
    return list(out.values())


def from_feed(base):
    cands = []
    try:
        page = fetch(base)
        for m in re.finditer(r'<link[^>]+type="application/(?:rss|atom)\+xml"[^>]*>', page, re.I):
            h = re.search(r'href="([^"]+)"', m.group(0))
            if h:
                cands.append(urllib.parse.urljoin(base, html.unescape(h.group(1))))
    except Exception:
        pass
    cands += [urllib.parse.urljoin(base, p) for p in ("/feed", "/rss", "/rss.xml", "/atom.xml", "/feed.xml")]
    for c in dict.fromkeys(cands):
        try:
            root = strip_ns(ET.fromstring(fetch(c).encode("utf-8")))
        except Exception:
            continue
        items = []
        for it in list(root.iter("item")) + list(root.iter("entry")):
            link = it.findtext("link") or ""
            if not link:
                l = it.find("link")
                link = l.get("href", "") if l is not None else ""
            title = R.clean(it.findtext("title") or "")
            date = it.findtext("pubDate") or it.findtext("published") or it.findtext("updated") or ""
            desc = R.clean(it.findtext("description") or it.findtext("summary") or it.findtext("encoded") or "")
            if link:
                items.append({"url": link.strip(), "title": title, "date": norm_date(date), "text": desc[:2500]})
        if items:
            return items
    return []


def from_homepage(base):
    try:
        page = fetch(base)
    except Exception as e:
        print(f"  ! 첫 화면 접속 실패: {e}")
        return []
    out = {}
    for m in re.finditer(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', page, re.I | re.S):
        url = urllib.parse.urljoin(base, html.unescape(m.group(1)))
        text = R.clean(m.group(2))
        if looks_like_post(url, base) and len(text) >= 8:
            out.setdefault(url, {"url": url, "title": text})
    return list(out.values())


def norm_date(s):
    s = (s or "").strip()
    if not s:
        return ""
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        return R.parsedate_to_datetime(s).astimezone(R.KST).strftime("%Y-%m-%d")
    except Exception:
        m = re.search(r"(\d{4})[.\-/년 ]+(\d{1,2})[.\-/월 ]+(\d{1,2})", s)
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


# ---------------- 글 페이지 읽기 ----------------
def meta(page, *names):
    for n in names:
        m = re.search(rf'<meta[^>]+(?:property|name)="{re.escape(n)}"[^>]+content="([^"]*)"', page, re.I) or \
            re.search(rf'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="{re.escape(n)}"', page, re.I)
        if m and m.group(1).strip():
            return html.unescape(m.group(1).strip())
    return ""


def read_post(item):
    page = fetch(item["url"])
    title = meta(page, "og:title", "twitter:title") or item.get("title") or \
        R.clean((re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, ""])[1])
    title = re.sub(r"\s*[|\-–]\s*[^|\-–]{1,30}$", "", title).strip() or title   # "제목 | 블로그명" 정리
    date = norm_date(meta(page, "article:published_time", "og:published_time", "date", "pubdate")) or item.get("date", "")
    if not date:
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', page)
        date = norm_date(m.group(1)) if m else ""
    desc = meta(page, "og:description", "description")
    body = re.sub(r"(?is)<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", page)
    art = re.search(r"(?is)<article[^>]*>(.*?)</article>", body)
    text = R.clean(art.group(1) if art else body)
    image = meta(page, "og:image")
    return {"url": item["url"], "title": title, "date": date, "desc": desc,
            "text": (item.get("text") or text)[:2500], "image": image}


def summarize(posts):
    if not posts:
        return
    use_ai = C.os.getenv("GEMINI_API_KEY") or C.os.getenv("ANTHROPIC_API_KEY")
    for s in range(0, len(posts), AI_BATCH):
        chunk = posts[s:s + AI_BATCH]
        if use_ai:
            body = "\n\n".join(f"{i}. 제목: {p['title']}\n본문: {p['text'][:2000]}" for i, p in enumerate(chunk))
            try:
                old = C.SYSTEM
                C.SYSTEM = SUMMARY_SYSTEM            # 같은 AI 호출 함수를 요약용 안내문으로 사용
                out = C.parse_json_array(C.llm(f"다음 칼럼 {len(chunk)}편을 정리하라.\n\n{body}", 4000))
                for o in out:
                    try:
                        p = chunk[int(o["i"])]
                        p["summary"] = (o.get("summary") or "").strip()
                        p["tags"] = [t for t in (o.get("tags") or []) if isinstance(t, str)][:3]
                    except (KeyError, ValueError, IndexError, TypeError):
                        pass
            except Exception as e:
                print(f"  ! 요약 실패: {e}")
            finally:
                C.SYSTEM = old
            time.sleep(5)
        for p in chunk:                               # AI 실패 시: 사이트 설명문 첫 문장
            if not p.get("summary"):
                first = re.split(r"(?<=[.!?다])\s", p.get("desc") or p.get("text") or "")[0]
                p["summary"] = first[:90]
                p["tags"] = p.get("tags") or []
                p["auto"] = False


def main():
    store = {c["url"]: c for c in R.load("columns.json", [])}
    new_items = []
    for name, base in SOURCES:
        found = {}
        for how, fn in (("사이트맵", from_sitemap), ("피드", from_feed), ("첫 화면", from_homepage)):
            try:
                got = fn(base)
            except Exception as e:
                print(f"  ! {name} {how} 실패: {e}")
                got = []
            for it in got:
                found.setdefault(it["url"], {}).update({k: v for k, v in it.items() if v})
            print(f"{name}: {how}에서 {len(got)}건")
        todo = [it for u, it in found.items() if u not in store]
        todo.sort(key=lambda x: x.get("date", ""), reverse=True)     # 최신 글부터
        print(f"{name}: 새 글 {len(todo)}건 (이번에 최대 {MAX_NEW_PER_RUN}건 읽음)")
        for it in todo[:MAX_NEW_PER_RUN]:
            try:
                p = read_post(it)
                p["source"] = name
                if p["title"]:
                    new_items.append(p)
            except Exception as e:
                print(f"  ! 글 읽기 실패 {it['url']}: {e}")
            time.sleep(1)                                             # 사이트에 부담 주지 않게

    summarize(new_items)
    today = dt.datetime.now(R.KST).strftime("%Y-%m-%d")
    for p in new_items:
        store[p["url"]] = {"source": p["source"], "title": p["title"], "summary": p["summary"],
                           "tags": p.get("tags", []), "url": p["url"], "date": p["date"] or today,
                           "image": p.get("image", ""), "added": today}
    cols = sorted(store.values(), key=lambda c: c["date"], reverse=True)
    R.save("columns.json", cols)
    print(f"칼럼 {len(cols)}편 저장 (이번에 추가 {len(new_items)}편)")


if __name__ == "__main__":
    main()
