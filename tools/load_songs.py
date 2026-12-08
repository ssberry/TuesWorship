"""
data/setlist_songs.csv -> Supabase ws_songs 적재 (GitHub Actions에서 실행)

- 같은 곡 판정: 수집기가 만든 '정규화' 키 기준
- 표시 곡명: 그 곡이 처음 등장한 영상의 표기 (실행할 때마다 바뀌지 않도록 고정)
- 부른 횟수: 집계포함 = Y 인 행 수
- 듣기 링크 우선순위: 단곡 영상(최신) > 예배 영상 타임스탬프(최신) > 앨범
- data/aliases.csv (선택): 정규화키,합칠정규화키  -> 표기가 다른 같은 곡을 수동으로 합침
- 삭제는 하지 않음 (곡을 지우면 그 곡의 응답도 같이 지워지므로). 추가·갱신만.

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


def upsert(url, key, payload):
    headers = {"apikey": key, "Content-Type": "application/json",
               "Prefer": "resolution=merge-duplicates,return=minimal"}
    if key.startswith("eyJ"):      # 구형 service_role JWT
        headers["Authorization"] = "Bearer " + key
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
    top = ", ".join(f"{s['title']}({s['play_count']})" for s in songs[:10])
    print(f"적재 완료: {len(songs)}곡 / 상위 10: {top}")


if __name__ == "__main__":
    main()
