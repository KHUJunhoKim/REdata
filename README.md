# CoreData — 매일 자동 수집되는 부동산 거래·개발 지도

매일 오전 7시에 네이버 뉴스와 구글 뉴스에서 오피스·물류센터·호텔·데이터센터 매매/개발 기사를 모읍니다.
모은 기사를 매매거래·개발로 분류하고 위치를 찾아 지도에 표시합니다. 서버 없이 GitHub만으로 무료로 돌아갑니다.

```
index.html                  지도 + MarketBeat 화면
collect.py                  수집 · 분류 · 위치 변환 스크립트
data/deals.json             지도에 찍히는 딜 (자동 생성)
data/news.json              MarketBeat 기사 목록 (자동 생성)
data/meta.json              마지막 업데이트 시각 (자동 생성)
data/geocache.json          위치 검색 결과 저장 (API 호출 절약)
data/manual.json            직접 수정용: 제외 / 좌표 수정 / 수동 추가
.github/workflows/daily.yml 매일 자동 실행 설정
```

---

## 1. API 키 발급 (무료)

**네이버 검색 API**
1. developers.naver.com → Application → 애플리케이션 등록
2. 사용 API: **검색** 선택, 환경: WEB(URL은 `http://localhost` 아무거나)
3. 발급된 **Client ID**, **Client Secret** 메모

**카카오 로컬 API (위치 찾기)**
1. developers.kakao.com → 내 애플리케이션 → 애플리케이션 추가
2. 앱 키 메뉴에서 **REST API 키** 메모
3. 앱 설정에서 **카카오맵** 사용 설정을 ON (안 켜면 위치 검색이 거부됨)

> 구글 뉴스는 RSS라서 키가 필요 없습니다. 네이버 키가 없으면 구글 뉴스만 수집합니다.
> 카카오 키가 없으면 위치를 못 찾아서 지도에 점이 안 찍히고, 기사 목록만 채워집니다.

## 2. GitHub에 올리기

1. github.com에서 새 저장소(Public) 생성
2. 이 폴더의 파일을 전부 업로드합니다.
   - `.github/workflows/daily.yml`은 숨김 폴더라 드래그로 올릴 때 빠질 수 있습니다.
   - 빠졌으면 저장소에서 **Add file → Create new file**을 누르고, 파일 이름에 `.github/workflows/daily.yml`을 입력한 뒤 내용을 붙여넣습니다.
3. **Settings → Secrets and variables → Actions → New repository secret**에서 3개를 등록합니다.
   - `NAVER_CLIENT_ID`
   - `NAVER_CLIENT_SECRET`
   - `KAKAO_REST_KEY`
4. **Settings → Pages**에서 Source를 `Deploy from a branch`, `main` / `(root)`로 설정합니다.
   - 몇 분 뒤 `https://아이디.github.io/저장소이름/` 주소가 생깁니다.

## 3. 첫 실행

**Actions** 탭에서 `daily-collect`를 고르고 **Run workflow**를 누릅니다. 1~2분 뒤 `data/` 폴더가 채워지고, 페이지를 새로고침하면 지도에 점이 찍힙니다.
그다음부터는 매일 오전 7시에 자동으로 실행됩니다.

> 저장소 설정에서 Actions가 막혀 있으면 Settings → Actions → General → Workflow permissions를 **Read and write**로 바꿉니다.

## 4. 내 PC에서 미리 보기

`index.html`을 더블클릭하면 보안 정책 때문에 `data/` 파일을 못 읽어서 예시 데이터만 나옵니다. 실제 데이터로 보려면 폴더에서 아래 명령을 실행한 뒤 `http://localhost:8000`을 엽니다.

```bash
python -m http.server 8000
```

수집도 직접 돌려볼 수 있습니다.

```bash
# Windows PowerShell
$env:NAVER_CLIENT_ID="..."; $env:NAVER_CLIENT_SECRET="..."; $env:KAKAO_REST_KEY="..."
python collect.py
```

## 5. 품질 관리 (중요)

자동 분류는 규칙 기반이라 틀리는 기사가 섞입니다. 일주일에 한두 번 `data/manual.json`만 고쳐 주면 됩니다.

- `exclude`: 잘못 잡힌 자산명을 넣으면 지도에서 빠짐 — `["엉뚱한타워"]`
- `fix`: 위치가 틀린 자산의 좌표를 직접 지정 — `{"디타워": {"lat": 37.5703, "lng": 126.9787, "addr": "서울 종로구"}}`
- `add`: 기사로 안 잡힌 딜을 직접 추가 — `[{"name": "OO빌딩", "type": "deal", "status": "딜클로징", "lat": 37.5, "lng": 127.0, "date": "2026-12-07", "precise": true}]`

수집 범위는 `collect.py` 맨 위의 설정에서 바꿉니다. 검색 키워드(`ASSET_WORDS`, `ACTION_WORDS`), 단계 판단 규칙(`STATUS_RULES`), 제외 단어(`EXCLUDE`), 지역명(`AREAS`)을 고치면 됩니다.

## 6. 동작 방식

1. 키워드 조합(자산 6종 × 행위 7종 = 42개)으로 네이버와 구글 뉴스를 검색합니다.
2. 제목에 제외 단어(아파트, 무산, 주가, 해외 등)가 있으면 버리고, 상업용 부동산 단어가 있는 기사만 남깁니다.
3. 제목의 단어로 유형과 단계를 정합니다: 딜클로징 > 우선협상자 선정 > 매각 추진 > 매입·매각 / 준공 > 착공 > 인허가 > 개발 추진.
4. 제목에서 `○○타워`, `○○물류센터` 같은 자산명을 뽑아 "지역명 + 자산명"으로 카카오에서 검색합니다.
   - 자산명으로 못 찾으면 지역명 위치에 반투명 점("위치 대략")으로 표시합니다.
5. 같은 자산의 기사는 하나의 딜로 합칩니다. 단계는 가장 최근 기사 기준이고, 관련 기사 링크는 최대 5개까지 카드에 붙습니다.
6. 120일이 지난 딜은 지도에서 자동으로 빠집니다.

## 7. 배경지도

기본은 키가 필요 없는 Esri 회색 지도입니다. CARTO 지도를 쓰려면 carto.com/basemaps/apikey에서 무료 키를 받아 `index.html`의 `const CARTO_KEY = "";`에 붙여넣습니다.
