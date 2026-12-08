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
import urllib.request
from datetime import date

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
    r"^(intro|outro|opening|ending|인트로|아웃트로|오프닝|엔딩|기도|대표기도|말씀|설교|광고|"
    r"축도|헌금|봉헌|환영|인사|start|시작|예배\s*시작|예배\s*끝|"
    r"prayer|message|sermon|announcement|benediction|welcome)\b",
    re.I,
)
SETLIST_HEADER = re.compile(r"(송\s*리스트|셋\s*리스트|콘티|곡\s*목록|찬양\s*목록|트랙\s*리스트|set\s*list|song\s*list|track\s*list|songs)", re.I)
TS_LINE = re.compile(r"^\s*[\[(]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\])]?\s*[-–—~|.:]?\s*(.+?)\s*$")
NUM_LINE = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•·▶︎►*])\s*(.+?)\s*$")
ALBUM_HINT = re.compile(r"(official\s*(audio|video|mv|lyric)|lyric\s*video|가사\s*영상|\bM/?V\b|앨범|album|\bEP\b|"
                        r"싱글|single\s*release|음원|provided to youtube)", re.I)
NON_WORSHIP_HINT = re.compile(r"(설교|말씀|간증|인터뷰|interview|광고|예고|teaser|trailer|비하인드|behind|공지|vlog|브이로그)", re.I)

VIDEOS_CSV = "setlist_videos.csv"
SONGS_CSV = "setlist_songs.csv"
API = "https://www.googleapis.com/youtube/v3/"


# ───────── API ─────────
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
        if not handle:
            if name in cache:
                handle = cache[name]["channel_id"]
            elif (r.get("query") or "").strip():
                res = call("search", key, part="snippet", type="channel", q=r["query"], maxResults=1).get("items", [])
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
        data = call("videos", key, part="snippet,contentDetails", id=",".join(ids[i:i + 50]))
        for v in data.get("items", []):
            out[v["id"]] = (v["snippet"].get("description", ""), iso_sec(v["contentDetails"].get("duration", "")))
    return out


def iso_sec(d):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


# ───────── 파싱 ─────────
def clean_title(t):
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"\s*[-|/]\s*(인도|Lead|leader|vocal|보컬)\s*.*$", "", t, flags=re.I)
    return t.strip(" -–—|·")


def parse_setlist(desc):
    lines = desc.splitlines()
    ts = []
    for ln in lines:
        m = TS_LINE.match(ln)
        if m:
            title = clean_title(m.group(2))
            if title and not NOT_SONG.match(title):
                ts.append((m.group(1), title))
    if len(ts) >= 2:
        return ts
    for i, ln in enumerate(lines):
        if SETLIST_HEADER.search(ln):
            songs = []
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    if songs:
                        break
                    continue
                m = NUM_LINE.match(nxt)
                title = clean_title(m.group(1) if m else nxt)
                if len(title) > 60 or "http" in nxt:
                    break
                if title and not NOT_SONG.match(title):
                    songs.append(("", title))
            if songs:
                return songs
    return []


def song_from_title(title, channel_name):
    """단곡 영상 제목에서 곡명만 추출. 예) '[화요모임] 주 품에 (Still) | 홍길동 인도 | 예수전도단' -> '주 품에 (Still)'"""
    t = re.sub(r"[\[【<〈].*?[\]】>〉]", " ", title)                 # [화요모임] 같은 머리말
    t = re.sub(r"#\S+", " ", t)                                     # 해시태그
    parts = [p.strip() for p in re.split(r"\s[|ㅣ/]\s|\s[-–—]\s", t) if p.strip()]
    junk = re.compile(rf"(인도|leader|lead|vocal|보컬|live|라이브|official|mv|m/v|lyric|가사|audio|"
                      rf"worship|워십|예배|화요모임|목요예배|{re.escape(channel_name)}|\d{{4}}[.\-/]\d{{1,2}})", re.I)
    cands = [p for p in parts if not junk.search(p)] or parts[:1]
    s = cands[0] if cands else title
    s = re.sub(r"\((live|라이브|official.*?|mv|lyric.*?)\)", "", s, flags=re.I)
    return s.strip(" -–—|·\"'")


def norm(s):
    """곡 비교용 키: 괄호 제거, 한글이 있으면 영문 병기 제거, 공백/기호 제거"""
    s = re.sub(r"[\(\[].*?[\)\]]", "", s)
    if re.search(r"[가-힣]", s):
        s = re.sub(r"[A-Za-z][A-Za-z'’ ,.!?&-]*", "", s)
    return re.sub(r"[^0-9a-z가-힣]", "", s.lower())


def classify(title, desc, sec, setlist):
    if 0 < sec <= SHORTS_MAX_SEC:
        return "쇼츠"
    album = bool(ALBUM_HINT.search(title) or "℗" in desc or "provided to youtube" in desc.lower())
    if album:
        return "앨범"
    if len(setlist) >= 2 or sec >= FULL_MIN_SEC:
        return "예배"
    if NON_WORSHIP_HINT.search(title):
        return "기타"
    if sec <= SINGLE_MAX_SEC:
        return "단곡"
    return "기타"


# ───────── 저장 ─────────
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def append_csv(path, rows, fields):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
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
    for ch in channels:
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
            desc, sec = det.get(vid, ("", 0))
            sl = parse_setlist(desc)
            kind = classify(title, desc, sec, sl)
            st[kind] = st.get(kind, 0) + 1
            if kind == "예배":
                parsed += bool(sl)
                got = [s for _, s in sl]
            elif kind == "앨범":
                got = [s for _, s in sl]
            elif kind == "단곡":
                got = [song_from_title(title, ch["name"])]
            else:
                got = []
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
    fields = ["채널", "찾은채널명", "그룹", "판정", "표본영상", "추출곡수", "예배", "예배송리스트추출률",
              "단곡", "앨범", "기타", "쇼츠", "최근업로드", "곡예시", "현재수집"]
    with open(SCREEN_CSV, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"선별 결과 저장: {SCREEN_CSV}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    key = (args[0] if args else os.environ.get("YT_API_KEY") or "").strip().strip('"\'')
    if not key:
        sys.exit(__doc__)
    done = {r["영상ID"] for r in read_csv(VIDEOS_CSV)}
    old_songs = read_csv(SONGS_CSV)
    v_rows, s_rows = [], []

    channels = load_channels(key)
    if "--screen" in sys.argv:
        return screen(key, channels)
    for ch in channels:
        if ch["enabled"] != "Y":
            continue
        pl = uploads_playlist(key, ch["handle"])
        if not pl:
            print(f"[실패] {ch['name']}: 채널을 찾지 못함 ({ch['handle']})")
            continue
        kw = re.compile(ch["title_keyword"], re.I) if ch["title_keyword"] else None

        targets = []
        for vid, title, pub in iter_uploads(key, pl):
            if vid in done:
                continue  # 이미 수집한 영상은 건너뜀 (상한에 걸려 못 받은 옛 영상은 다음 실행에서 이어받음)
            if kw is None or kw.search(title):
                targets.append((vid, title, pub[:10]))
            if len(targets) >= MAX_NEW_VIDEOS_PER_CHANNEL:
                break
        targets.reverse()   # 오래된 것부터 처리 -> 단곡/예배 중복 판정이 자연스럽고, 중단돼도 다음 실행이 이어받음
        details = fetch_details(key, [t[0] for t in targets])

        stats, ch_songs = {}, []
        for vid, title, pub in targets:
            desc, sec = details.get(vid, ("", 0))
            setlist = parse_setlist(desc)
            kind = classify(title, desc, sec, setlist)
            stats[kind] = stats.get(kind, 0) + 1

            if kind in ("예배", "앨범"):
                songs = setlist
            elif kind == "단곡":
                songs = [("", song_from_title(title, ch["name"]))]
            else:
                songs = []

            v_rows.append({"날짜": pub, "채널": ch["name"], "유형": kind, "제목": title, "길이(분)": round(sec / 60, 1),
                           "곡수": len(songs), "영상ID": vid, "URL": f"https://youtu.be/{vid}", "설명란": desc})
            for n, (t, s) in enumerate(songs, 1):
                ch_songs.append({"날짜": pub, "채널": ch["name"], "유형": kind, "순서": n, "곡명": s, "정규화": norm(s),
                                 "집계포함": "", "타임스탬프": t,
                                 "URL": f"https://youtu.be/{vid}" + (f"?t={to_sec(t)}" if t else ""),
                                 "영상제목": title})

        # 집계 포함 여부 판정
        worship = [(date.fromisoformat(r["날짜"]), r["정규화"]) for r in old_songs + ch_songs
                   if r["채널"] == ch["name"] and r["유형"] == "예배"]
        for r in ch_songs:
            if r["유형"] == "예배":
                r["집계포함"] = "Y"
            elif r["유형"] == "단곡":
                d = date.fromisoformat(r["날짜"])
                dup = any(k == r["정규화"] and abs((d - wd).days) <= SAME_WORSHIP_DAYS for wd, k in worship)
                r["집계포함"] = "N(예배영상 중복)" if dup else "Y"
            else:
                r["집계포함"] = "N(앨범)"
        s_rows += ch_songs

        summary = ", ".join(f"{k} {v}" for k, v in sorted(stats.items(), key=lambda x: -x[1])) or "새 영상 없음"
        full = stats.get("예배", 0)
        parsed = sum(1 for r in v_rows if r["채널"] == ch["name"] and r["유형"] == "예배" and r["곡수"])
        rate = f", 예배 영상 송리스트 추출 {parsed}/{full}" if full else ""
        print(f"{ch['name']}: {summary}{rate}")

    if v_rows:
        append_csv(VIDEOS_CSV, v_rows, list(v_rows[0].keys()))
    if s_rows:
        append_csv(SONGS_CSV, s_rows, list(s_rows[0].keys()))
    print(f"완료: 영상 {len(v_rows)}행, 곡 {len(s_rows)}행 추가")
    print("※ 유형 판정이 틀린 영상은 setlist_videos.csv 에서 확인 후 알려주면 규칙 보정")


if __name__ == "__main__":
    main()
