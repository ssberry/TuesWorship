"""
찬양 예배 채널 송리스트 수집기 v2 (YouTube Data API v3)

영상 유형을 자동 구분:
  예배   : 풀 예배 영상 (타임스탬프/송리스트가 2곡 이상, 또는 25분 이상)
  단곡   : 곡 하나만 잘라 올린 영상 (제목에서 곡명 추출)
  앨범   : 앨범/음원/MV/가사 영상 (Topic 채널, ℗, Official Audio 등)
  쇼츠   : 70초 이하 -> 버림
  기타   : 설교, 광고, 인터뷰 등 -> 곡 없음

'예배 횟수' 집계 규칙 (중복 방지):
  - 예배 영상의 곡          -> 집계 O
  - 단곡 영상               -> 같은 채널에서 7일 안에 같은 곡이 든 예배 영상이 있으면 집계 X (같은 예배를 자른 것)
                               없으면 집계 O (풀 영상을 안 올리는 채널 대응)
  - 앨범                    -> 집계 X (예배에서 부른 게 아님). 곡 목록에는 들어가고 '앨범' 표시

사용법:
  1) CHANNELS 에 채널 핸들 + 제목 키워드 입력
  2) python worship_setlist_collector.py <API_KEY>   (또는 환경변수 YT_API_KEY)

결과 (다시 실행하면 새 영상만 추가):
  setlist_videos.csv : 영상 1개 = 1행 (유형, 곡수, 설명란 원문)
  setlist_songs.csv  : 곡 1개 = 1행 (날짜/채널/유형/순서/곡명/정규화곡명/집계포함/링크)
"""
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import unicodedata
import urllib.request
from datetime import date, timedelta

# ───────── 설정 ─────────
# 채널 목록은 channels.csv (실행 폴더 = data/) 에서 읽음. 컬럼:
#   name, handle(@핸들 또는 UC채널ID), query(핸들 모를 때 검색어), title_keyword(정규식, 빈칸=전체), group
# query 로 찾은 채널 ID는 channel_ids.csv 에 저장해 다음부터 재사용 (검색은 1회 100유닛이라 캐시).
CHANNELS_CSV = "channels.csv"
CHANNEL_IDS_CSV = "channel_ids.csv"
MAX_NEW_VIDEOS_PER_CHANNEL = 3000   # 한 번 실행에 채널당 최대 처리 영상 수 (할당량 보호)
SAME_WORSHIP_DAYS = 7      # 단곡이 이 기간 안의 예배 영상과 겹치면 같은 예배로 봄
FULL_MIN_SEC = 25 * 60     # 타임스탬프 없어도 이 길이 이상이면 예배 영상
SINGLE_MAX_SEC = 15 * 60   # 단곡 최대 길이
SHORTS_MAX_SEC = 70

NOT_SONG = re.compile(
    r"^(intro|outro|opening|ending|인트로|아웃트로|오프닝|엔딩|기도|대표기도|중보기도|통성기도|합심기도|말씀|설교|광고|"
    r"축도|헌금|봉헌|환영|인사|start|시작|예배\s*시작|예배를\s*시작|예배\s*끝|예배\s*인도|인도|폐회|개회|적용|"
    r"블레싱|블레싱\s*타임|결단|선포|성경\s*봉독|봉독|교독|사도신경|주기도문|광고|공지|나눔|소그룹|"
    r"시편\s*\d+\s*편$|prayer|message|sermon|announcement|benediction|welcome|streaming|live\s*stream)",
    re.I,
)
JUNK_LINE = re.compile(r"(ccli|라이선스|라이센스|저작권|copyright|http|www\.|@|#|구독|좋아요|알림\s*설정|후원|계좌|"
                       r"instagram|facebook|youtube|문의|contact|e-?mail|☎|tel\b|소식|질문|\bMW\d{4}|\bQ&A|안내|모집|신청|bgm|\d+\s*/\s*\d+$|(목사|전도사|간사|찬양팀|찬양단|찬양대|성가대|중창단|교회|선교회)$|실황|콘서트|preview|째\s*날|"
                       r"^(vocal|composed|arranged|lyrics|written|produced|mixed|mastered|recorded|directed|worship\s*leader)\b|"
                       r"^(?=.{18,}).*(니다|세요|해요|어요|에요|습니다|하자|봅시다)[.!~]*$|[.!?]{2,}|직캠|송\s*스토리|story|파송식|간증|메세지|"
                       r"\bpart\s*\d|연속\s*재생|확인해|spanish|스페인어|영어\s*버전|behind|"
                       r"recap|\bsession\b|설명회|teaser|아웃리치|묵상|오픈\s*예배|부흥회|세미나|강의|\bvol\.?\s*\d|\.co\.kr|\.com\b|"
                       r"^(후렴|코러스|찬송가|입례|verse|chorus|bridge|eng|kor|welove.*)$|^[가-힣]{2,4}\s*(사|곡|작사|작곡|사곡)$|"
                       r"식사|세션|쉬는\s*시간|등록|접수|interview|conference|번역|컨퍼런스|광고|기도\s*부탁|소개$|티셔츠|클래스|인터뷰|^●|"
                       r"\d+\s*월(\s*\d+\s*일)?|\d{4}\s*[.\-/]\s*\d|발매|목사님|선교사|설교|선교\s*보고|notice|배우기|감사\s*예배|\bin\s+\S*교회|"
                       r"대학교|판매|\bsubs?\b|^악보$|작사|작곡|\?|방송|예배\s*전$|이야기|sample|credit|\bclip\b|^prelude$|^with$|함께\s*합니다|스터디|^Q\d|목사|게스트|만\s*뷰|선공개|출간|^마무리$|^입례송?$|^연습|"
                       r"초대합니다|^(드럼|피아노|베이스|기타|건반)$|^blessing(\s*(time|song))?$|^(?=.{12,}).*[.!]$|"
                       r"^live\s*worship$|^(뉴젠|마커스\s*워십|어노인팅|예람|팀룩|브리지\s*임팩트|위러브|제이어스|아가파오|아이자야))", re.I)
NON_SONG_TAG = re.compile(r"^\s*\[(광고|공지|말씀|설교|기도|중보|대표기도|축도|환영|안내|나눔|간증|영상|특강)[^\]]*\]")
INSTRUMENT = re.compile(r"(e\.?\s?bass|e\.?\s?guitar|a\.?\s?guitar|aux\s*keys|drums?\b|piano\b|keys\b|inst\b|inst\.|\bMR\b|연주|반주|커버|cover|튜토리얼|tutorial|강좌|레슨|lesson)", re.I)
TAG_WORDS = r"(?:헌금|봉헌|축복|결단|파송|특송|입례|찬양|응답|초청|경배|송영|폐회|개회)"
TAG_PREFIX = re.compile(r"^\s*(?:\[" + TAG_WORDS + r"[^\]]{0,6}\]|" + TAG_WORDS + r"[^\s.:：)]{0,6}\s*[.:：)]\s*)", re.I)
SETLIST_HEADER = re.compile(r"(송\s*리스트|셋\s*리스트|콘티|곡\s*목록|찬양\s*목록|트랙\s*리스트|set\s*list|song\s*list|track\s*list|songs)", re.I)
TS_LINE = re.compile(r"^\s*[\[(]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\])]?\s*[-–—~|.:]?\s*(.+?)\s*$")
NUM_LINE = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•·▶︎►*])\s*(.+?)\s*$")
ALBUM_HINT = re.compile(r"(official\s*(audio|video|mv|lyric)|lyric\s*video|가사\s*영상|\bM/?V\b|앨범|album|\bEP\b|"
                        r"싱글|single\s*release|음원|provided to youtube)", re.I)
NON_WORSHIP_HINT = re.compile(r"(설교|\[말씀\]|말씀\s*[|:ㅣ]|간증|인터뷰|interview|\[광고\]|예고|teaser|trailer|비하인드|behind|공지|vlog|브이로그)", re.I)
MEDLEY_HINT = re.compile(r"(메들리|medley|모음|playlist|플레이리스트|연속\s*듣기|전곡|full\s*album|full\s*ver)", re.I)

VIDEOS_CSV = "setlist_videos.csv"
SONGS_CSV = "setlist_songs.csv"
API = "https://www.googleapis.com/youtube/v3/"


# ───────── API ─────────
class QuotaExceeded(Exception):
    pass


def call(endpoint, key, soft=False, **params):
    params["key"] = key
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'ignore')
        try:
            err = json.loads(body)["error"]
            msg = f"{err.get('message')} / reason={','.join(x.get('reason', '') for x in err.get('errors', []))}"
        except Exception:
            msg = body[:300]
        if e.code == 403 and re.search(r"quotaExceeded|dailyLimitExceeded|rateLimitExceeded", msg):
            raise QuotaExceeded(msg)
        if soft and e.code in (403, 404):
            print(f"::warning title=YouTube API {e.code} ({endpoint})::{msg}")
            return None
        print(f"::error title=YouTube API {e.code} ({endpoint})::{msg}")
        sys.exit(1)


def load_channels(key):
    """channels.csv 읽기 + query 채널은 검색으로 ID 확정 (결과 캐시)"""
    if not os.path.exists(CHANNELS_CSV):
        sys.exit(f"{CHANNELS_CSV} 가 없습니다")
    cache = {r["name"]: r for r in read_csv(CHANNEL_IDS_CSV)}
    out, new_cache = [], False
    for r in read_csv(CHANNELS_CSV):
        name = (r.get("name") or "").strip()
        if not name:
            continue
        handle = (r.get("handle") or "").strip()
        if handle and (r.get("query") or "").strip() and name not in cache:
            # 핸들이 추정값일 수 있는 채널: 먼저 핸들로 확인(1유닛), 틀리면 검색(100유닛)
            if uploads_playlist(key, handle):
                cache[name] = {"name": name, "channel_id": handle, "found_title": "(핸들 확인됨)"}
                new_cache = True
            else:
                handle = ""
        elif name in cache and (r.get("query") or "").strip():
            handle = cache[name]["channel_id"]
        if not handle:
            if name in cache:
                handle = cache[name]["channel_id"]
            elif (r.get("query") or "").strip():
                res = call("search", key, part="snippet", type="channel", q=r["query"], maxResults=5).get("items", [])
                res = [x for x in res if not x["snippet"]["title"].endswith("- Topic")]   # 자동 생성 음원 채널 제외
                if not res:
                    print(f"[실패] {name}: 검색 결과 없음 ({r['query']})")
                    continue
                handle = res[0]["snippet"]["channelId"]
                cache[name] = {"name": name, "channel_id": handle, "found_title": res[0]["snippet"]["title"]}
                new_cache = True
                print(f"[검색] {name} -> {res[0]['snippet']['title']} ({handle})")
            else:
                continue
        out.append({"name": name, "handle": handle, "title_keyword": (r.get("title_keyword") or "").strip(),
                    "group": (r.get("group") or "").strip(),
                    "enabled": (r.get("enabled") or "").strip().upper(),
                    "found_title": cache.get(name, {}).get("found_title", "")})
    if new_cache:
        with open(CHANNEL_IDS_CSV, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["name", "channel_id", "found_title"])
            w.writeheader()
            w.writerows(cache.values())
    return out


def uploads_playlist(key, handle):
    m = re.search(r"(UC[\w-]{22})", handle)
    params = {"id": m.group(1)} if m else {"forHandle": "@" + handle.split("/")[-1].lstrip("@")}
    items = call("channels", key, part="contentDetails", **params).get("items")
    return items[0]["contentDetails"]["relatedPlaylists"]["uploads"] if items else None


def iter_uploads(key, playlist_id):
    token = None
    while True:
        p = {"part": "snippet", "playlistId": playlist_id, "maxResults": 50}
        if token:
            p["pageToken"] = token
        data = call("playlistItems", key, soft=True, **p)
        if data is None:
            return
        for it in data.get("items", []):
            s = it["snippet"]
            yield s["resourceId"]["videoId"], s.get("title", ""), s.get("publishedAt", "")
        token = data.get("nextPageToken")
        if not token:
            break


def fetch_details(key, ids):
    out = {}
    for i in range(0, len(ids), 50):
        data = call("videos", key, part="snippet,contentDetails,status", id=",".join(ids[i:i + 50]))
        for v in data.get("items", []):
            out[v["id"]] = (v["snippet"].get("description", ""), iso_sec(v["contentDetails"].get("duration", "")),
                            "N" if v.get("status", {}).get("embeddable") is False else "Y")
    return out


EMBED_BACKFILL_MAX = 30000      # 한 번 실행에 확인할 최대 영상 수 (50개당 1유닛)


def backfill_embed(key):
    """예전에 수집한 영상에 '다른 사이트에서 재생 가능한지'(임베드) 표시를 채운다. 할당량이 떨어지면 다음 실행에서 이어 한다."""
    videos = read_csv(VIDEOS_CSV)
    todo = [v for v in videos if not v.get("임베드")][:EMBED_BACKFILL_MAX]
    if not todo:
        return
    done = 0
    try:
        for i in range(0, len(todo), 50):
            chunk = todo[i:i + 50]
            data = call("videos", key, part="status", id=",".join(v["영상ID"] for v in chunk))
            st = {x["id"]: x.get("status", {}) for x in data.get("items", [])}
            for v in chunk:
                x = st.get(v["영상ID"])
                v["임베드"] = "X" if x is None else ("N" if x.get("embeddable") is False else "Y")   # X = 삭제·비공개
            done += len(chunk)
    except QuotaExceeded as e:
        print(f"::warning title=YouTube 할당량 소진::재생 가능 여부 확인을 {done}개에서 멈췄습니다. 다음 실행에서 이어 합니다. ({e})")
    write_csv(VIDEOS_CSV, videos, VIDEO_FIELDS)
    left = sum(1 for v in videos if not v.get("임베드"))
    blocked = sum(1 for v in videos if v.get("임베드") in ("N", "X"))
    print(f"::notice title=재생 가능 여부::이번에 {done}개 확인, 남은 {left}개 / 페이지 안 재생 불가 {blocked}개")


def iso_sec(d):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


# ───────── 파싱 ─────────
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⬀-⯿️]")
KEY_TAIL = re.compile(r"\s*(?:[|ㅣ/]\s*)?(?:key\s*[:：]?\s*)?\b[A-G](?:#|b|♭|♯)?m?\s*(?:key)?\s*$", re.I)


def tidy(t):
    """자모가 풀린 한글(NFD)을 합치고, 보이지 않는 문자를 없앤다. 이걸 안 하면 한글 판정과 곡 키가 전부 어긋난다."""
    t = unicodedata.normalize("NFC", t or "")
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zs", "Zl", "Zp") else c for c in t)


CREDIT_PAREN = re.compile(r"\s*[\(\[][^()\[\]]*(작사|작곡|편곡|사\s*[,/·&]|[,/·&]\s*곡|곡\s*[:：]?\s*[가-힣]{2,4}\s*[\)\]]|"
                          r"lead|leaer|인도|목사|간사|feat|vocal|\bWL\b)[^()\[\]]*[\)\]]", re.I)
LEAD_JUNK = re.compile(r"^(?:[\s_\-–—•·*+,./]+|(?:track|tr)\s*\.?\s*\d+\s*[_.\-]*|[O0-9]{1,3}-\d+\.?\s+|(?:O\d|\d{3})\s+(?=[가-힣A-Za-z])|"
                       r"\d{1,2}\s*[.)_]\s*|\d{1,2}\s+(?=[가-힣])|\d{1,2}\s+(?=[A-Za-z]{4})|\d{2}(?=[가-힣]))", re.I)


def clean_title(t):
    t = tidy(t)
    t = EMOJI.sub("", t)
    t = CREDIT_PAREN.sub("", t)                                          # (작사/곡 홍길동), [작곡: 홍길동], (Worship Leader. 홍길동)
    for _ in range(4):                                                   # 머리에 붙은 기호·번호를 반복해서 뗀다
        n = LEAD_JUNK.sub("", t, count=1)
        if n == t:
            break
        t = n
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"^[\s+,]+", "", t)                                       # + 곡명 / , 곡명
    t = re.sub(r"^찬양\s*[\"“]", "", t)
    t = TAG_PREFIX.sub("", t)
    t = re.sub(r"^\s*(?:track|tr)\s*\.?\s*\d+\s*[_.\-]*\s*", "", t, flags=re.I)  # Track05_곡명
    t = re.sub(r"^\s*[O0-9]{1,3}-\d+\.?\s+", "", t)                      # 9-3 곡명 / 5-4. 곡명
    t = re.sub(r"^\s*(?:O\d|\d{3})\s+(?=[가-힣A-Za-z])", "", t)           # 001 곡명 / O3 곡명
    t = re.sub(r"^\s*\d{1,2}\s*[.)_]\s*", "", t)                       # 1. / 03_ 번호
    t = re.sub(r"\s*[-|/ㅣ]\s*(인도|Lead|leader|vocal|보컬)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\((?:live|라이브|official[^)]*|mv|lyric[^)]*|feat[^)]*)\)", "", t, flags=re.I)
    t = re.sub(r"^[\s/]*\d{1,2}\s+(?=[가-힣A-Za-z])", "", t)               # 15 빛으로 / / 02 곡명
    t = re.sub(r"\s*\*.*$", "", t)                                       # *수록곡 설명
    t = re.sub(r"\s+_\s+.*$", "", t)                                     # 곡명 _ 외국어 제목
    t = re.sub(r"\s*/?\s*solo\s*[_:]?.*$", "", t, flags=re.I)
    t = re.sub(r"\s*\((?:[^)]*?(?:작사|작곡|편곡|title|후렴|수록|예배캠프|버전|ver\b|aux|bass|guitar|drum|piano|keys|inst)[^)]*)\)?\s*$", "", t, flags=re.I)
    t = re.sub(r"\s+MR$", "", t)
    t = re.sub(r"\s*['’]?\s*(live\s*clip|instrument\s*tutorial|new\s*편곡|새노래\s*배우기.*)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*-\s*(남디의\s*반주영상|어노인팅\s*\d+집.*|[^-]*\d+집\s*수록.*|[^-]*\d+집)\s*$", "", t)
    t = re.sub(r"\s*/\s*(rap|feat|vocal|solo)[_.:\s].*$", "", t, flags=re.I)
    t = re.sub(r"\s*\([^)]*$", "", t)                                   # 닫히지 않은 괄호 꼬리: 곡명 (어노인팅 5집
    t = re.sub(r"\s*[\[(]?\d{1,2}:\d{2}(?::\d{2})?\s*~?\s*[\])]?", " ", t)      # 곡명 (26:50) / 06:55 / (10:56~)
    t = re.sub(r"[,\s]*worship\s*leader[.:]?.*$", "", t, flags=re.I)
    t = re.sub(r"\s*\|?\s*\bby\s+" + CHANNEL_WORDS + r".*$", "", t, flags=re.I)       # 곡명 | By 아이자야 씩스티원
    t = re.sub(r"\s*숨겨진\s*악기와\s*음색", "", t)
    t = re.sub(r"[_\s]*\bfeat\b\.?.*$", "", t, flags=re.I)
    t = re.sub(r"^(?:title[_\s]*\d*|offering\s*song\s*[:_]?|re[_:])\s*", "", t, flags=re.I)   # Title_03 곡명 / OFFERING SONG: 곡명 / RE_곡명
    t = re.sub(r"\s*/\s*(일본|인도네시아|카렌|중국|[가-힣]+어권?)\s*$", "", t)                  # 곡명 _외국어 제목 / 인도네시아
    t = re.sub(r"\s*\[[^\]]{1,8}\]\s*$", "", t)                                              # 곡명 [헌금송]
    t = re.sub(r"\s+with\s+[가-힣]{2,4}\s*$", "", t, flags=re.I)
    t = re.sub(r"\s+l\s+[A-Z][A-Za-z .]+$", "", t)                                           # 곡명 l Matt Crocker
    t = re.sub(r"\s*\((?:reprise|rock\s*version|acoustic[^)]*|psalm[^)]*|[^)]*:\d+[^)]*)\)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s{2,}", " ", t)
    t = KEY_TAIL.sub("", t)
    t = re.split(r"\s+[|ㅣ]\s+|ㅣ", t)[0]                               # 곡명 | 작곡자 -> 곡명
    t = re.sub(r"\s+-\s+[가-힣]{2,4}$", "", t)                           # 곡명 - 홍길동
    t = re.sub(r"\s*-\s*[가-힣 ]*(찬양단|찬양대|성가대|중창단)\s*$", "", t)   # 곡명-쉐키나찬양단
    return t.strip(" -–—|·:：/\"'")


def is_song(t):
    if not t or len(t) < 2 or len(t) > 60:
        return False
    if not re.search(r"[가-힣A-Za-z]", t):
        return False
    if JUNK_LINE.search(t) or NOT_SONG.match(t):
        return False
    if re.match(r"^\[[^\]]*\]$", t) or NON_SONG_TAG.match(t):              # [말씀], [광고] 홍길동
        return False
    if t.count("(") != t.count(")") or t.count("[") != t.count("]") or t[0] in "[)]":   # 잘린 조각: '곡 천관웅)'
        return False
    if re.match(r"^(작?사|작?곡|편곡|노래|글)\s*[:：]?\s*[가-힣]{0,4}$", t):               # 작곡 홍길동
        return False
    return True


def split_medley(t):
    parts = [p.strip() for p in re.split(r"\s+\+\s+|\s*\+\s*(?=[가-힣])|(?<=[가-힣])\s/\s(?=[가-힣])|\s+&\s+|(?<=[가-힣)])\s*/\s*(?=[가-힣\d])", t) if p.strip()]
    return parts if len(parts) > 1 else [t]


def songs_from_line(raw, channel_names=()):
    out = []
    for p in split_medley(clean_title(raw)):
        p = clean_title(p)
        if is_song(p) and p not in channel_names:
            out.append(p)
    return out


def parse_setlist(desc, channel_names=()):
    lines = desc.splitlines()
    ts, marks = [], []
    for ln in lines:
        m = TS_LINE.match(ln)
        if m:
            marks.append(to_sec(m.group(1)))            # 곡이 아닌 줄(기도, 말씀)도 '다음 순서 시작'으로 쓴다
            for s in songs_from_line(m.group(2), channel_names):
                ts.append((m.group(1), s))
    if len(ts) >= 2:
        out = []
        for t, s in ts:
            nxt = [x for x in marks if x > to_sec(t)]
            out.append((f"{t}>{min(nxt)}" if nxt else t, s))   # '시작>끝초' : 그 곡만 재생하도록 끝 시각을 함께 둔다
        return out
    for i, ln in enumerate(lines):
        if SETLIST_HEADER.search(ln) and len(ln) < 40:
            songs = []
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    if songs:
                        break
                    continue
                if "http" in nxt or len(nxt) > 80:
                    break
                m = NUM_LINE.match(nxt)
                for s in songs_from_line(m.group(1) if m else nxt, channel_names):
                    songs.append(("", s))
            if len(songs) >= 2:
                return songs
    return []


CHANNEL_WORDS = (r"(제이어스|j-?us\b|마커스\s*워십|markers|피아\s*워십|f\.?i\.?a\b|화요모임|예수전도단|ywam|어노인팅|anointing|"
                 r"아이자야\s*씩스티원|isaiah\s*6\s*ty\s*one|위러브|welove|예람|yeram|팀룩|team\s*luke|뉴젠|뉴제너레이션|newgen|"
                 r"레위지파|리바이츠|levites|브리지\s*임팩트|bridge\s*impact|아가파오|agapao|캠퍼스\s*워십|campus\s*worship|디사이플스|"
                 r"live\s*worship|워십|worship)")


def song_from_title(title, channel_name):
    """단곡 영상 제목에서 곡명만 추출"""
    if "?" in title:
        return ""
    t = EMOJI.sub("", tidy(title))
    t = CREDIT_PAREN.sub("", t)
    t = re.sub(r"\s+(?:I\s+)?작사\s*&?\s*작곡\s+[가-힣]{2,4}", " ", t)                 # 곡명 I 작사&작곡 홍길동
    t = re.sub(r"\s+by\s+" + CHANNEL_WORDS + r".*$", "", t, flags=re.I)           # God is Here by Isaiah 6tyOne
    t = re.sub(r"[\[【<〈].*?[\]】>〉]", " ", t)
    t = re.sub(r"#\S+", " ", t)
    t = re.sub(r"^\s*\d{1,2}\s*[._]\s*", "", t)
    parts = [p.strip() for p in re.split(r"\s[|ㅣ/I]\s|ㅣ|\s[-–—]\s|\s/\s?|\s?/\s", t) if p.strip()]
    junk = re.compile(rf"({CHANNEL_WORDS}|{re.escape(channel_name)}|인도|leader|vocal|보컬|연주|official|\bmv\b|m/v|lyric|가사|"
                      r"audio|\bsub\b|\d{4}|\d+집|세미나|캠프|집회|버전|ver\b|영상|한\s*곡|실황|예배$)", re.I)
    parts = [re.sub(r"\([^)]*\)", "", p).strip() for p in parts]      # (Official) 등 괄호는 판정 전에 제거
    ch_key = norm(channel_name)                                       # 띄어쓰기가 달라도 채널 이름이면 곡명이 아님
    cands = [p for p in parts if p and not junk.search(p) and not (ch_key and ch_key in norm(p))]
    if len(cands) > 1:                                               # 맨 앞이 아닌 '홍길동' 같은 이름 조각은 버린다
        cands = cands[:1] + [p for p in cands[1:] if not re.fullmatch(r"[가-힣]{2,4}", p)]
    han = [p for p in cands if re.search(r"[가-힣]", p) and (" " in p or len(p) >= 5 or p is cands[0])]
    s = (han or cands or [""])[0]
    s = re.sub(r"\([^)]*\)", "", s)
    s = clean_title(s)
    return s if is_song(s) else ""


def norm(s):
    """곡 비교용 키: 괄호 제거, 한글이 있으면 영문 병기 제거, 공백/기호 제거"""
    s = unicodedata.normalize("NFC", s)
    outer = re.sub(r"[\(\[].*?[\)\]]", "", s)
    if not re.search(r"[가-힣]", outer):
        inner = " ".join(re.findall(r"[\(\[]([^\)\]]*[가-힣][^\)\]]*)[\)\]]", s))
        if inner:
            outer = inner                         # THIS IS AMAZING GRACE(놀라우신 은혜) -> 놀라우신 은혜
    s = outer
    if re.search(r"[가-힣]", s):
        s = re.sub(r"(?:\d[\d,.:]*\s*)?[A-Za-z][A-Za-z'’ ,.!?&-]*(?:\d[\d,.:]*)?", "", s)   # 영문 병기와 거기 붙은 숫자
    return re.sub(r"[^0-9a-z가-힣]", "", s.lower())


# ───────── 영상 1개 -> (유형, 곡 목록) ─────────
def title_songs(title, channel_name):
    t = song_from_title(title, channel_name)
    if not t:
        return []
    return [p for p in (clean_title(x) for x in split_medley(t)) if is_song(p)]


def extract(title, desc, sec, channel_name):
    """(유형, [(타임스탬프, 곡명)])

    영상 길이로 어느 쪽을 믿을지 정한다.
      15분 이하  : 제목 우선 (곡 하나짜리 영상). 제목에서 못 뽑을 때만 설명란.
                   -> 앨범 트랙 영상 설명란에 앨범 전체 목록이 붙어 있어도 그 영상의 곡만 잡힘
      15분 초과  : 설명란 우선 (예배 영상). 제목은 '화요모임 12/1' 같은 회차명이라 곡명이 아님.
    유형(단곡/앨범/연주)은 추출 방법이 아니라 꼬리표로만 쓴다.
    """
    title, desc = tidy(title), unicodedata.normalize("NFC", desc or "")
    if 0 < sec <= SHORTS_MAX_SEC:
        return "쇼츠", []
    album = bool(ALBUM_HINT.search(title) or "℗" in desc or "provided to youtube" in desc.lower())
    short = 0 < sec <= SINGLE_MAX_SEC
    non_worship = bool(NON_WORSHIP_HINT.search(title))

    if short and not MEDLEY_HINT.search(title):
        if non_worship:
            return "기타", []
        songs = title_songs(title, channel_name)
        if songs:
            kind = "연주" if INSTRUMENT.search(title) else "앨범" if album else "단곡"
            return kind, [("", x) for x in songs]

    setlist = parse_setlist(desc, (channel_name,))
    if len(setlist) >= 2:
        return ("앨범" if album else "예배"), setlist
    if sec >= FULL_MIN_SEC:
        return "예배", []
    if short or non_worship or sec == 0:
        return "기타", []
    songs = title_songs(title, channel_name)            # 15~25분, 송리스트 없음
    return ("단곡", [("", x) for x in songs]) if songs else ("기타", [])


def mark_counted(ch_songs, history):
    """집계포함 판정. history: 같은 채널의 기존 곡 행 포함"""
    worship = [(date.fromisoformat(r["날짜"]), r["정규화"]) for r in history if r["유형"] == "예배"]
    for r in ch_songs:
        if r["유형"] == "예배":
            r["집계포함"] = "Y"
        elif r["유형"] == "단곡":
            d = date.fromisoformat(r["날짜"])
            dup = any(k == r["정규화"] and abs((d - wd).days) <= SAME_WORSHIP_DAYS for wd, k in worship)
            r["집계포함"] = "N(예배영상 중복)" if dup else "Y"
        elif r["유형"] == "연주":
            r["집계포함"] = "N(연주영상)"
        else:
            r["집계포함"] = "N(앨범)"


VIDEO_FIELDS = ["날짜", "채널", "유형", "제목", "길이(분)", "곡수", "영상ID", "URL", "임베드", "설명란"]
SONG_FIELDS = ["날짜", "채널", "유형", "순서", "곡명", "정규화", "집계포함", "타임스탬프", "URL", "임베드", "영상제목"]


def song_row(pub, ch, kind, n, t, s, vid, title, embed=""):
    t, _, end = t.partition(">")
    url = f"https://youtu.be/{vid}"
    if t:
        url += f"?t={to_sec(t)}" + (f"&end={end}" if end else "")
    return {"날짜": pub, "채널": ch, "유형": kind, "순서": n, "곡명": s, "정규화": norm(s), "집계포함": "",
            "타임스탬프": t, "URL": url, "임베드": embed, "영상제목": title}


SOFT_SEP = re.compile(r"\s*,\s+|_|\s*/\s*")


def soft_split(s, known):
    """쉼표·밑줄·슬래시로 이어 붙인 메들리 분리. 곡명 자체에 쉼표가 있는 경우가 있어,
    나눈 조각이 전부 '다른 영상에서 단독으로 2번 이상 나온 곡'일 때만 나눈다."""
    parts = [clean_title(p) for p in SOFT_SEP.split(s) if p.strip()]
    if len(parts) > 1 and all(is_song(p) and known.get(norm(p), 0) >= 2 for p in parts):
        return parts
    return [s]


NAME_CTX = re.compile(r"(?:인도|인도자|설교|vocal|보컬|leader|leading|작사|작곡|편곡)\s*[:：.|ㅣ_\-]\s*([가-힣]{2,4})(?![가-힣])|"
                      r"(?<![가-힣])([가-힣]{2,4})\s*(?:목사|간사|전도사|선교사|형제|자매)(?![가-힣])", re.I)


def person_names(videos):
    """설명란·제목에서 '인도 홍길동', '홍길동 목사' 꼴로 3번 이상 나온 이름. 곡명 자리에 이름만 덩그러니 온 것을 걸러내는 데 쓴다."""
    c = {}
    for v in videos:
        for m in NAME_CTX.finditer(tidy(v["제목"]) + "\n" + unicodedata.normalize("NFC", v["설명란"] or "")):
            n = m.group(1) or m.group(2)
            c[n] = c.get(n, 0) + 1
    common = {"예배", "찬양", "말씀", "기도", "은혜", "사랑", "예수", "주님", "하나님", "성령", "축복", "감사", "소망", "믿음", "시선", "소원",
              "비전", "부흥", "임재", "영광", "십자가", "임마누엘", "할렐루야", "호산나", "마라나타", "전부", "고백", "여정", "위로", "자유"}
    return {n for n, k in c.items() if k >= 3 and n not in common}


def rebuild():
    """API 호출 없이 setlist_videos.csv 의 설명란으로 setlist_songs.csv 를 다시 만듦 (정제 규칙 바꾼 뒤 사용)"""
    videos = read_csv(VIDEOS_CSV)
    by_ch = {}
    parsed = []
    for v in videos:
        sec = int(float(v.get("길이(분)") or 0) * 60)
        parsed.append(extract(v["제목"], v["설명란"], sec, v["채널"]))
    names = person_names(videos)
    parsed = [(kind, [(t, s) for t, s in songs if s.replace(" ", "") not in names]) for kind, songs in parsed]
    known = {}                                     # 구분자 없는 곡명만으로 센 등장 횟수
    for _, songs in parsed:
        for _, s in songs:
            if not SOFT_SEP.search(s):
                known[norm(s)] = known.get(norm(s), 0) + 1
    for v, (kind, songs) in zip(videos, parsed):
        songs = [(t, p) for t, s in songs for p in soft_split(s, known)]
        v["유형"], v["곡수"] = kind, len(songs)
        rows = [song_row(v["날짜"], v["채널"], kind, n, t, s, v["영상ID"], v["제목"], v.get("임베드", ""))
                for n, (t, s) in enumerate(songs, 1)]
        by_ch.setdefault(v["채널"], []).extend(rows)
    out = []
    for ch, rows in by_ch.items():
        mark_counted(rows, rows)
        out += rows
    if videos:
        write_csv(VIDEOS_CSV, videos, VIDEO_FIELDS)
    write_csv(SONGS_CSV, out, SONG_FIELDS)
    print(f"재파싱 완료: 영상 {len(videos)}개 -> 곡 {len(out)}행, 고유 {len({r['정규화'] for r in out})}곡")


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def append_csv(path, rows, fields):
    """기존 파일 뒤에 붙인다. 열 구성이 달라졌으면 전체를 새 열 구성으로 다시 쓴다."""
    old = read_csv(path)
    if old and list(old[0].keys()) != fields:
        return write_csv(path, old + rows, fields)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def to_sec(ts):
    sec = 0
    for p in ts.split(":"):
        sec = sec * 60 + int(p)
    return sec


SCREEN_CSV = "channel_screening.csv"
SCREEN_SAMPLE = 50


def screen(key, channels):
    """채널별 최근 영상 50개만 훑어 수집 가능성 판정 -> channel_screening.csv (채널당 약 2유닛)"""
    rows = []
    only_new = "--screen-new" in sys.argv
    try:
        _screen_rows(key, channels, rows, only_new)
    except QuotaExceeded as e:
        print(f"::warning title=YouTube 할당량 소진::선별을 중단했습니다. 한국 시간 17시에 초기화됩니다. ({e})")
    prev = {r["채널"]: r for r in read_csv(SCREEN_CSV)}
    prev.update({r["채널"]: r for r in rows})
    order = [c["name"] for c in channels]
    rows = [prev[n] for n in order if n in prev]
    fields = ["채널", "찾은채널명", "그룹", "판정", "표본영상", "추출곡수", "예배", "예배송리스트추출률",
              "단곡", "앨범", "기타", "쇼츠", "최근업로드", "곡예시", "현재수집"]
    with open(SCREEN_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"선별 결과 저장: {SCREEN_CSV}")


def _screen_rows(key, channels, rows, only_new):
    for ch in channels:
        if only_new and ch["enabled"] in ("Y", "2", "N"):
            continue
        pl = uploads_playlist(key, ch["handle"])
        if not pl:
            rows.append({"채널": ch["name"], "판정": "채널없음"})
            continue
        kw = re.compile(ch["title_keyword"], re.I) if ch["title_keyword"] else None
        data = call("playlistItems", key, soft=True, part="snippet", playlistId=pl, maxResults=SCREEN_SAMPLE)
        if data is None:
            rows.append({"채널": ch["name"], "찾은채널명": ch["found_title"], "그룹": ch["group"], "판정": "업로드목록없음"})
            print(f"{ch['name']}: 업로드 목록 없음")
            continue
        items = [(i["snippet"]["resourceId"]["videoId"], i["snippet"]["title"], i["snippet"]["publishedAt"][:10])
                 for i in data.get("items", [])]
        latest = items[0][2] if items else ""
        items = [t for t in items if kw is None or kw.search(t[1])]
        det = fetch_details(key, [t[0] for t in items])
        st, n_songs, parsed, samples = {}, 0, 0, []
        for vid, title, pub in items:
            desc, sec, _ = det.get(vid, ("", 0, ""))
            kind, sl = extract(title, desc, sec, ch["name"])
            st[kind] = st.get(kind, 0) + 1
            if kind == "예배":
                parsed += bool(sl)
            got = [x for _, x in sl]
            n_songs += len(got)
            samples += got
        full = st.get("예배", 0)
        rate = parsed / full if full else None
        if n_songs >= 20 and (rate is None or rate >= 0.5):
            verdict = "적합"
        elif n_songs >= 5:
            verdict = "보통"
        else:
            verdict = "부적합"
        rows.append({"채널": ch["name"], "찾은채널명": ch["found_title"], "그룹": ch["group"], "판정": verdict,
                     "표본영상": len(items), "추출곡수": n_songs, "예배": full,
                     "예배송리스트추출률": f"{rate:.0%}" if rate is not None else "-",
                     "단곡": st.get("단곡", 0), "앨범": st.get("앨범", 0), "기타": st.get("기타", 0),
                     "쇼츠": st.get("쇼츠", 0), "최근업로드": latest,
                     "곡예시": " / ".join(dict.fromkeys(samples))[:120], "현재수집": ch["enabled"] or "-"})
        print(f"{ch['name']}: {verdict} (곡 {n_songs}, 예배 {full}, 추출률 {rows[-1]['예배송리스트추출률']})")

BACKFILL_CSV = "backfill_pending.csv"
STOP_AFTER_DAYS = 30        # 이미 수집한 최신 날짜보다 이만큼 오래된 영상이 나오면 그 채널은 그만 훑음 (할당량 절약)


def collect_channel(key, ch, done, old_songs, latest, pending):
    pl = uploads_playlist(key, ch["handle"])
    if not pl:
        print(f"::warning title=채널 없음::{ch['name']} ({ch['handle']})")
        return None
    kw = re.compile(ch["title_keyword"], re.I) if ch["title_keyword"] else None
    stop_before = ""
    if ch["name"] in latest and ch["name"] not in pending:
        stop_before = (date.fromisoformat(latest[ch["name"]]) - timedelta(days=STOP_AFTER_DAYS)).isoformat()

    targets, capped = [], False
    for vid, title, pub in iter_uploads(key, pl):
        if stop_before and pub[:10] < stop_before:
            break                                   # 여기부터는 예전에 이미 훑은 구간
        if vid in done:
            continue
        if kw is None or kw.search(title):
            targets.append((vid, title, pub[:10]))
        if len(targets) >= MAX_NEW_VIDEOS_PER_CHANNEL:
            capped = True
            break
    (pending.add if capped else pending.discard)(ch["name"])
    targets.reverse()
    details = fetch_details(key, [t[0] for t in targets])

    stats, v_rows, ch_songs = {}, [], []
    for vid, title, pub in targets:
        desc, sec, embed = details.get(vid, ("", 0, ""))
        kind, songs = extract(title, desc, sec, ch["name"])
        stats[kind] = stats.get(kind, 0) + 1
        v_rows.append({"날짜": pub, "채널": ch["name"], "유형": kind, "제목": title, "길이(분)": round(sec / 60, 1),
                       "곡수": len(songs), "영상ID": vid, "URL": f"https://youtu.be/{vid}", "임베드": embed, "설명란": desc})
        for n, (t, s) in enumerate(songs, 1):
            ch_songs.append(song_row(pub, ch["name"], kind, n, t, s, vid, title, embed))
    mark_counted(ch_songs, [r for r in old_songs if r["채널"] == ch["name"]] + ch_songs)
    summary = ", ".join(f"{k} {v}" for k, v in sorted(stats.items(), key=lambda x: -x[1])) or "새 영상 없음"
    print(f"{ch['name']}: {summary}" + (" (상한 도달, 다음 실행에서 이어받음)" if capped else ""))
    return v_rows, ch_songs


def main():
    if "--rebuild" in sys.argv:
        return rebuild()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    key = (args[0] if args else os.environ.get("YT_API_KEY") or "").strip().strip('"\'')
    if not key:
        sys.exit(__doc__)
    done = {r["영상ID"] for r in read_csv(VIDEOS_CSV)}
    old_songs = read_csv(SONGS_CSV)
    v_rows, s_rows = [], []

    try:
        channels = load_channels(key)
    except QuotaExceeded as e:
        print(f"::warning title=YouTube 할당량 소진::채널 확인 단계에서 중단. 한국 시간 17시에 초기화됩니다. ({e})")
        return
    if "--screen" in sys.argv or "--screen-new" in sys.argv:
        return screen(key, channels)

    backfill_embed(key)

    latest = {}                                   # 채널별 이미 수집한 가장 최근 날짜
    for r in read_csv(VIDEOS_CSV):
        if r["날짜"] > latest.get(r["채널"], ""):
            latest[r["채널"]] = r["날짜"]
    pending = {r["name"] for r in read_csv(BACKFILL_CSV)}   # 상한에 걸려 옛 영상을 아직 못 받은 채널

    for ch in channels:
        if ch["enabled"] not in ("Y", "2"):          # Y = 기본 곡, 2 = 기본 곡을 다 한 사람에게만 여는 추가 곡
            continue
        try:
            got = collect_channel(key, ch, done, old_songs, latest, pending)
        except QuotaExceeded as e:
            print(f"::warning title=YouTube 할당량 소진::{ch['name']} 에서 중단. 나머지는 다음 실행에서 이어받습니다. ({e})")
            break
        if got:
            v_rows += got[0]
            s_rows += got[1]

    with open(BACKFILL_CSV, "w", newline="", encoding="utf-8-sig") as f:
        f.write("name\n" + "".join(n + "\n" for n in sorted(pending)))
    if v_rows:
        append_csv(VIDEOS_CSV, v_rows, VIDEO_FIELDS)
    if s_rows:
        append_csv(SONGS_CSV, s_rows, SONG_FIELDS)
    print(f"완료: 영상 {len(v_rows)}행, 곡 {len(s_rows)}행 추가")
    print("※ 유형 판정이 틀린 영상은 setlist_videos.csv 에서 확인 후 알려주면 규칙 보정")


if __name__ == "__main__":
    main()
