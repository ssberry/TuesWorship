"""
data/setlist_songs.csv -> Supabase ws_songs 적재 (GitHub Actions에서 실행)

- 같은 곡 판정: 수집기가 만든 '정규화' 키 기준
- 표시 곡명: 그 곡이 처음 등장한 영상의 표기 (실행할 때마다 바뀌지 않도록 고정)
- 부른 횟수: 집계포함 = Y 인 행 수
- 듣기 링크 우선순위: 단곡 영상(최신) > 예배 영상 타임스탬프(최신) > 앨범
- data/aliases.csv (선택): 정규화키,합칠정규화키  -> 표기가 다른 같은 곡을 수동으로 합침
- 동기화: 이번 목록에 없는 곡은 '응답이 하나도 없을 때만' 삭제 (응답이 달린 곡은 절대 지우지 않음)

환경변수: SUPABASE_URL, SUPABASE_SECRET_KEY
"""
import csv
import json
import os
import sys
import urllib.error
import urllib.request

SONGS = "data/setlist_songs.csv"
ALIASES = "data/aliases.csv"
LINK_RANK = {"단곡": 0, "예배": 1, "앨범": 2}


def load_aliases():
    if not os.path.exists(ALIASES):
        return {}
    with open(ALIASES, encoding="utf-8-sig") as f:
        return {r[0].strip(): r[1].strip() for r in csv.reader(f) if len(r) >= 2 and r[0] and not r[0].startswith("#")}


def build():
    alias = load_aliases()
    with open(SONGS, encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("정규화")]
    songs = {}
    for r in rows:
        k = alias.get(r["정규화"], r["정규화"])
        s = songs.setdefault(k, {"first": (r["날짜"], r["곡명"]), "count": 0, "link": None})
        if (r["날짜"], r["곡명"]) < s["first"]:
            s["first"] = (r["날짜"], r["곡명"])
        if r["집계포함"].startswith("Y"):
            s["count"] += 1
        cand = (LINK_RANK.get(r["유형"], 9), "-" + r["날짜"], r["URL"])  # 낮은 순위, 최신 날짜 우선
        if s["link"] is None or cand < s["link"]:
            s["link"] = cand
    ordered = sorted(songs.values(), key=lambda s: (-s["count"], s["first"][1]))
    out, seen = [], set()
    for i, s in enumerate(ordered, 1):
        title = s["first"][1].strip()
        if title in seen:          # 서로 다른 키인데 표기가 같을 때 충돌 방지
            continue
        seen.add(title)
        out.append({"title": title, "play_count": s["count"],
                    "youtube_url": s["link"][2] if s["link"] else None, "sort_order": i})
    return out


def _headers(key, extra=None):
    h = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):      # 구형 service_role JWT
        h["Authorization"] = "Bearer " + key
    h.update(extra or {})
    return h


def rest(url, key, method, path, body=None, extra=None):
    req = urllib.request.Request(url.rstrip("/") + "/rest/v1/" + path, method=method, headers=_headers(key, extra),
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            txt = r.read().decode()
            return json.loads(txt) if txt else None
    except urllib.error.HTTPError as e:
        sys.exit(f"[DB 오류 {e.code} {method} {path[:40]}] {e.read().decode('utf-8', 'ignore')[:400]}")


def fetch_all(url, key, path):
    out, start = [], 0
    while True:
        page = rest(url, key, "GET", path, extra={"Range-Unit": "items", "Range": f"{start}-{start + 999}"})
        out += page or []
        if not page or len(page) < 1000:
            return out
        start += 1000


def prune(url, key, keep_titles):
    existing = fetch_all(url, key, "ws_songs?select=id,title")
    answered = {r["song_id"] for r in fetch_all(url, key, "ws_responses?select=song_id")}
    drop = [r["id"] for r in existing if r["title"] not in keep_titles and r["id"] not in answered]
    for i in range(0, len(drop), 200):
        ids = ",".join(map(str, drop[i:i + 200]))
        rest(url, key, "DELETE", f"ws_songs?id=in.({ids})", extra={"Prefer": "return=minimal"})
    kept_old = sum(1 for r in existing if r["title"] not in keep_titles and r["id"] in answered)
    return len(drop), kept_old


def upsert(url, key, payload):
    headers = _headers(key, {"Prefer": "resolution=merge-duplicates,return=minimal"})
    for i in range(0, len(payload), 500):
        req = urllib.request.Request(url.rstrip("/") + "/rest/v1/ws_songs?on_conflict=title",
                                     data=json.dumps(payload[i:i + 500]).encode(), headers=headers, method="POST")
        try:
            urllib.request.urlopen(req, timeout=60).read()
        except urllib.error.HTTPError as e:
            sys.exit(f"[적재 실패 {e.code}] {e.read().decode('utf-8', 'ignore')[:500]}")


def main():
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SECRET_KEY")
    if not (url and key):
        print("::warning::SUPABASE_URL / SUPABASE_SECRET_KEY 가 없어 적재를 건너뜁니다.")
        return
    if not os.path.exists(SONGS):
        print("수집된 곡 파일이 없어 적재를 건너뜁니다.")
        return
    songs = build()
    upsert(url, key, songs)
    dropped, kept = prune(url, key, {x["title"] for x in songs})
    print(f"::notice title=곡 정리::목록에서 빠진 곡 {dropped}개 삭제, 응답이 있어 남긴 곡 {kept}개")
    top = ", ".join(f"{s['title']}({s['play_count']})" for s in songs[:10])
    print(f"::notice title=곡 적재::{len(songs)}곡 / 상위 10: {top}")


if __name__ == "__main__":
    main()
