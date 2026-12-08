# PropArchive — 상업용 부동산 딜·칼럼 아카이브

매일 오전 7시에 뉴스를 모으고, **AI(무료 Gemini)가 제목을 읽어** 업계에서 주목할 만한 매매·개발만 골라 지도와 피드에 띄웁니다.
지도 아래에는 국내외 금리·환율 지표가 붙습니다. 서버 없이 GitHub만으로 무료로 돌아갑니다.

```
index.html                  화면
collect.py                  수집 → AI 판단 → 묶기 → 위치 찾기
rules.py                    AI 키가 없을 때 쓰는 예전 규칙 기반 판단 (collect.py가 불러 씀)
macro.py                    금리·환율 지표 수집
data/                       자동 생성되는 결과 (manual.json만 직접 수정)
.github/workflows/daily.yml 매일 자동 실행 설정
```

## 필요한 키 (모두 무료)

| GitHub Secret 이름 | 어디서 | 용도 |
|---|---|---|
| `KAKAO_REST_KEY` | developers.kakao.com → 앱 → REST API 키 (카카오맵 사용 ON) | 위치 찾기 |
| `GEMINI_API_KEY` | aistudio.google.com → Get API key | 기사 판단 (무료 등급) |
| `ECOS_KEY` | ecos.bok.or.kr → Open API → 인증키 신청 | 국내 금리·환율 |

등록 위치: 저장소 **Settings → Secrets and variables → Actions → New repository secret**

- Gemini 무료 등급은 하루·분당 요청 수 한도가 있습니다. 이 프로젝트는 기사 20건씩 묶어서 묻고, 한 번 판단한 기사는 `data/llm_cache.json`에 저장해 다시 묻지 않아서 하루 몇 번만 호출합니다.
- 무료 등급에서는 보낸 내용(공개 뉴스 제목)이 구글 서비스 개선에 쓰일 수 있습니다.
- `ANTHROPIC_API_KEY`(유료)를 등록하면 Gemini 대신 Claude로 판단합니다. 선택사항입니다.
- AI 키가 하나도 없으면 규칙 기반으로 대신 고르며, 화면 하단에 그렇게 표시됩니다.

## 실행

**Actions → daily-collect → Run workflow** → 2~3분 뒤 페이지 새로고침 (Ctrl+F5).
이후 매일 오전 7시 자동 실행.

## AI가 판단하는 것

기사마다: 업계 주목도(예/아니오와 이유) · 매매/개발 · 진행 단계 · **핵심 자산 고유명** · 자산 유형 · 거래금액(억) · 매수자 · 매도자 · 카카오 검색어 · 지역

- 해외·주거·개인 소액 거래·시황 기사는 제외
- 곁가지로 언급된 다른 자산은 무시 (예: "메종글래드 제주 인수…케이스퀘어 이어" → 메종글래드 제주)
- 제목에 고유명이 없으면("강남 빌딩") 지어내지 않고 비워 둠 → 지도엔 안 찍히고 피드에만 표시
- 기간·누적 합계("4분기 1조 투자")는 거래금액으로 보지 않음

판단 기준을 바꾸고 싶으면 `collect.py`의 `SYSTEM` 안내문을 고치면 됩니다.

## 위치 정확도

카카오 검색 결과 중 **장소명이 자산명과 비슷하고 지역(시·구)도 맞는 곳만** 지도에 찍습니다. 확신이 없으면 찍지 않습니다.
그래도 틀린 게 있으면 `data/manual.json`으로 고칩니다:

- `exclude`: 빼고 싶은 자산명 — `["엉뚱한타워"]`
- `fix`: 좌표 직접 지정 — `{"디타워": {"lat": 37.5703, "lng": 126.9787, "addr": "서울 종로구"}}`
- `add`: 직접 추가 — `[{"name": "OO빌딩", "type": "deal", "status": "딜클로징", "lat": 37.5, "lng": 127.0, "date": "2026-12-07"}]`

## 배경지도

기본은 키 없는 Esri 회색 지도. CARTO를 쓰려면 carto.com/basemaps/apikey 무료 키를 `index.html`의 `CARTO_KEY`에 넣습니다.
