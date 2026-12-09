"""
data/setlist_songs.csv -> Supabase ws_songs 동기화 (GitHub Actions에서 실행)

- 같은 곡 판정: 수집기의 '정규화' 키 + data/aliases.csv (정규화키,합칠정규화키)
- 표시 곡명: data/titles.csv 에 지정한 제목, 없으면 그 곡에서 가장 많이 쓰인 표기
- 부른 횟수: 집계포함 = Y 인 행 수
- 듣기 링크 우선순위: 페이지 안에서 재생되는 영상 먼저, 그 안에서 단곡(최신) > 예배 타임스탬프(최신) > 앨범 > 연주
- 단계: 6회 이상 → 4~5회 → 2~3회 → 1회 → 음원·연주만 → 교회 채널만(channels.csv enabled=2). sort_order 10만 자리가 단계
- 찬송가(data/hymns.csv 와 제목이 같은 곡, 예외는 hymn_overrides.csv)는 sort_order 900000 이상으로 두어 화면에서 숨긴다
- 기존 곡은 '곡 키'로 찾아 같은 id 를 유지한다. 표기가 바뀌거나 중복을 합쳐도 이미 받은 응답이 끊기지 않는다.
  · 중복이 합쳐지면 응답도 남는 쪽으로 옮긴다 (한 사람이 양쪽에 답했으면 더 높은 쪽을 남김)
  · 목록에서 빠진 곡은 응답이 하나도 없을 때만 삭제

환경변수: SUPABASE_URL, SUPABASE_SECRET_KEY
"""
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from worship_setlist_collector import norm  # noqa: E402

SONGS = "data/setlist_songs.csv"
ALIASES = "data/aliases.csv"
TITLES = "data/titles.csv"
CHANNELS = "data/channels.csv"
LINK_RANK = {"단곡": 0, "예배": 1, "앨범": 2, "연주": 3}


def load_aliases():
    if not os.path.exists(ALIASES):
        return {}
    with open(ALIASES, encoding="utf-8-sig") as f:
        a = {r[0].strip(): r[1].strip() for r in csv.reader(f) if len(r) >= 2 and r[0] and not r[0].startswith("#")}

    def root(k, depth=0):
        return root(a[k], depth + 1) if k in a and a[k] != k and depth < 10 else k
    return {k: root(k) for k in a}


def load_titles():
    """data/titles.csv: 곡 키,표시 제목 (사람이 정한 표준 제목)"""
    if not os.path.exists(TITLES):
        return {}
    with open(TITLES, encoding="utf-8-sig") as f:
        return {r[0].strip(): r[1].strip() for r in csv.reader(f) if len(r) >= 2 and r[0] and not r[0].startswith("#")}


HIDDEN_BASE = 900000      # sort_order 가 이 값 이상이면 설문·결과에 보이지 않음 (찬송가)
HYMNS = "data/hymns.csv"
HYMN_OVERRIDES = "data/hymn_overrides.csv"


def _near(a, b):
    """글자 하나 차이 (오타·조사)"""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    s, l = (a, b) if len(a) < len(b) else (b, a)
    return any(l[:i] + l[i + 1:] == s for i in range(len(l)))


def hymn_checker(alias):
    """곡 키가 찬송가인지 판정하는 함수를 돌려준다. 찬송가 목록과 제목이 같거나(7자 이상은 앞부분·한 글자 차이 포함) 예외 파일에 Y."""
    res = lambda k: alias.get(k, k)
    hk = set()
    if os.path.exists(HYMNS):
        with open(HYMNS, encoding="utf-8-sig") as f:
            for r in csv.reader(f):
                if len(r) >= 2 and not r[0].startswith("#"):
                    hk |= {norm(r[1]), res(norm(r[1]))}
    force = {}
    if os.path.exists(HYMN_OVERRIDES):
        with open(HYMN_OVERRIDES, encoding="utf-8-sig") as f:
            for r in csv.reader(f):
                if len(r) >= 2 and not r[0].startswith("#"):
                    force[norm(r[0])] = force[res(norm(r[0]))] = r[1].strip().upper() == "Y"
    long_hk = [h for h in hk if len(h) >= 7]

    def is_hymn(k):
        if k in force:
            return force[k]
        if k in hk:
            return True
        return len(k) >= 7 and any(k.startswith(h) or h.startswith(k) or _near(k, h) for h in long_hk)
    return is_hymn


# 곡은 단계별로 차례로 열린다. sort_order 의 10만 자리가 단계 번호 (앞 단계를 모두 답해야 다음 단계가 보임)
STAGE_SIZE = 100000
STAGES = ["찬양팀 6회 이상", "찬양팀 4~5회", "찬양팀 2~3회", "찬양팀 1회", "찬양팀 음원·연주만", "교회 채널만"]
STAGE2_BASE = STAGE_SIZE


def channel_stages():
    """channels.csv 의 enabled: Y = 기본(1단계), 2 = 추가(2단계), 그 외 = 목록에서 제외"""
    if not os.path.exists(CHANNELS):
        return {}
    with open(CHANNELS, encoding="utf-8-sig") as f:
        m = {r["name"].strip(): (r.get("enabled") or "").strip().upper() for r in csv.DictReader(f)}
    return {n: (1 if v == "Y" else 2) for n, v in m.items() if v in ("Y", "2")}


def link_url(link):
    """재생 가능한 영상이 하나도 없는 곡은 주소에 e=0 을 붙여, 페이지가 바로 유튜브로 보내게 한다."""
    if not link:
        return None
    url, blocked = link[3], link[4]
    return url + ("&" if "?" in url else "?") + "e=0" if blocked else url


def build(alias=None):
    alias = load_aliases() if alias is None else alias
    with open(SONGS, encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("정규화")]
    stage_of = channel_stages()
    if stage_of:    # 목록에서 뺀 채널의 행만 제외. 원본은 그대로라 다른 채널에도 있는 곡은 그 채널 기록으로 남는다
        rows = [r for r in rows if r["채널"] in stage_of]
    keys1 = {alias.get(r["정규화"], r["정규화"]) for r in rows if stage_of.get(r["채널"], 1) == 1}
    # 기본 곡은 기본 채널 기록만으로 횟수·표기·링크를 정한다. 추가 채널에만 있는 곡이 추가 곡이 된다.
    rows = [r for r in rows if stage_of.get(r["채널"], 1) == 1 or alias.get(r["정규화"], r["정규화"]) not in keys1]
    songs = {}
    for r in rows:
        k = alias.get(r["정규화"], r["정규화"])
        s = songs.setdefault(k, {"own": Counter(), "all": Counter(), "count": 0, "link": None})
        s["all"][r["곡명"].strip()] += 1
        if r["정규화"] == k:
            s["own"][r["곡명"].strip()] += 1
        if r["집계포함"].startswith("Y"):
            s["count"] += 1
        try:
            age = -date.fromisoformat(r["날짜"]).toordinal()
        except ValueError:
            age = 0
        blocked = r.get("임베드") in ("N", "X")                       # 페이지 안 재생 불가(N) / 삭제·비공개(X)
        cand = (2 if r.get("임베드") == "X" else int(blocked), LINK_RANK.get(r["유형"], 9), age, r["URL"], blocked)
        if s["link"] is None or cand < s["link"]:
            s["link"] = cand
    fixed = load_titles()
    for k, s in songs.items():
        c = s["own"] or s["all"]
        s["title"], s["key"] = fixed.get(k) or sorted(c, key=lambda t: (-c[t], len(t), t))[0], k
    is_hymn = hymn_checker(alias)
    def tier(s):
        if is_hymn(s["key"]):
            return len(STAGES)                       # 숨김
        if s["key"] not in keys1:
            return 5                                 # 교회 채널에만 있는 곡: 맨 마지막
        c = s["count"]
        return 0 if c >= 6 else 1 if c >= 4 else 2 if c >= 2 else 3 if c == 1 else 4
    out, seen, n = [], set(), [0] * (len(STAGES) + 1)
    for s in sorted(songs.values(), key=lambda s: (tier(s), -s["count"], s["title"])):
        if s["title"] in seen:                                         # 키는 다른데 표기가 같을 때 충돌 방지
            continue
        seen.add(s["title"])
        t = tier(s)
        n[t] += 1
        out.append({"key": s["key"], "title": s["title"], "play_count": s["count"],
                    "youtube_url": link_url(s["link"]), "sort_order": (HIDDEN_BASE if t == len(STAGES) else t * STAGE_SIZE) + n[t]})
    return out


# ───────── Supabase REST ─────────
class Db:
    def __init__(self, url, key):
        self.url, self.key = url.rstrip("/"), key

    def _headers(self, extra=None):
        h = {"apikey": self.key, "Content-Type": "application/json"}
        if self.key.startswith("eyJ"):                                # 구형 service_role JWT
            h["Authorization"] = "Bearer " + self.key
        h.update(extra or {})
        return h

    def rest(self, method, path, body=None, extra=None):
        req = urllib.request.Request(self.url + "/rest/v1/" + path, method=method, headers=self._headers(extra),
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = r.read().decode()
                return json.loads(txt) if txt else None
        except urllib.error.HTTPError as e:
            print(f"::error title=DB 오류 {e.code}::{method} {path[:60]} / {e.read().decode('utf-8', 'ignore')[:300]}")
            sys.exit(1)

    def fetch_all(self, path):
        out, start = [], 0
        while True:
            page = self.rest("GET", path, extra={"Range-Unit": "items", "Range": f"{start}-{start + 999}"})
            out += page or []
            if not page or len(page) < 1000:
                return out
            start += 1000

    def songs(self):
        return self.fetch_all("ws_songs?select=id,title,play_count,youtube_url,sort_order&order=id")

    def responses(self):
        return self.fetch_all("ws_responses?select=respondent_id,song_id,level&order=respondent_id,song_id")

    def delete_songs(self, ids):
        for i in range(0, len(ids), 200):
            self.rest("DELETE", "ws_songs?id=in.(%s)" % ",".join(map(str, ids[i:i + 200])), extra={"Prefer": "return=minimal"})

    def upsert_songs(self, rows, conflict):
        for i in range(0, len(rows), 500):
            self.rest("POST", f"ws_songs?on_conflict={conflict}", rows[i:i + 500],
                      {"Prefer": "resolution=merge-duplicates,return=minimal"})

    def upsert_responses(self, rows):
        for i in range(0, len(rows), 500):
            self.rest("POST", "ws_responses?on_conflict=respondent_id,song_id", rows[i:i + 500],
                      {"Prefer": "resolution=merge-duplicates,return=minimal"})

    def delete_responses_of(self, song_ids):
        for i in range(0, len(song_ids), 200):
            self.rest("DELETE", "ws_responses?song_id=in.(%s)" % ",".join(map(str, song_ids[i:i + 200])),
                      extra={"Prefer": "return=minimal"})


def sync(db, songs, alias):
    existing = db.songs()
    resp = db.responses()
    answered = Counter(r["song_id"] for r in resp)
    by_key = defaultdict(list)
    for e in existing:
        k = norm(e["title"])
        by_key[alias.get(k, k)].append(e)

    new_keys = {s["key"] for s in songs}
    winners, losers, moved = {}, [], {}
    for k, rows in by_key.items():
        rows.sort(key=lambda e: (-answered[e["id"]], e["id"]))
        winners[k] = rows[0]
        if k in new_keys and len(rows) > 1:                              # 같은 곡이 여러 행 -> 하나로 합침
            keep = {r["respondent_id"]: r["level"] for r in resp if r["song_id"] == rows[0]["id"]}
            lose_ids = {lo["id"] for lo in rows[1:]}
            losers += sorted(lose_ids)
            for r in resp:
                if r["song_id"] in lose_ids and r["level"] > keep.get(r["respondent_id"], -1):
                    keep[r["respondent_id"]] = r["level"]
                    moved[(r["respondent_id"], rows[0]["id"])] = r["level"]
    if moved:
        db.upsert_responses([{"respondent_id": p, "song_id": s, "level": lv} for (p, s), lv in moved.items()])
    if losers:
        db.delete_responses_of(losers)
        db.delete_songs(losers)

    updates, inserts = [], []
    for s in songs:
        row = {"title": s["title"], "play_count": s["play_count"], "youtube_url": s["youtube_url"], "sort_order": s["sort_order"]}
        w = winners.get(s["key"])
        if w is None:
            inserts.append(row)
        elif any(w[f] != row[f] for f in row):
            updates.append(dict(row, id=w["id"]))

    # 목록에서 빠진 곡: 응답이 없을 때만 삭제 (그 표기가 다른 곡으로 넘어갈 수 있으니 갱신보다 먼저)
    gone = [e["id"] for k, rows in by_key.items() if k not in new_keys for e in rows if not answered[e["id"]]]
    stale = [e for k, rows in by_key.items() if k not in new_keys for e in rows if answered[e["id"]]]
    db.delete_songs(gone)

    # 제목은 중복될 수 없으므로, 제목이 바뀌는 행은 임시 제목을 거쳐 간다 (서로 맞바꾸는 경우 대비)
    cur_title = {e["id"]: e["title"] for e in existing}
    park = [dict(u, title=f"\u200b임시{u['id']}") for u in updates if cur_title.get(u["id"]) != u["title"]]
    if park:
        db.upsert_songs(park, "id")
    db.upsert_songs(updates, "id")
    db.upsert_songs(inserts, "title")
    # 목록에서 빠졌지만 응답이 있어 지우지 않은 곡은 화면에서만 숨긴다 (응답은 보존)
    hide = [{"id": e["id"], "title": e["title"], "play_count": e["play_count"], "youtube_url": e["youtube_url"],
             "sort_order": HIDDEN_BASE + 100000 + e["id"]} for e in stale if e["sort_order"] < HIDDEN_BASE]
    db.upsert_songs(hide, "id")
    return {"갱신": len(updates), "새 곡": len(inserts), "중복 합침": len(losers),
            "옮긴 응답": len(moved), "삭제": len(gone), "응답 있어 숨김": len(stale)}


SONG_CHANNELS = "data/song_channels.json"


def write_song_channels(songs, alias):
    """관리자 페이지의 '찬양팀별 선택 비율'용: 곡 제목 -> 그 곡이 나온 찬양팀 목록 (숨김 곡 제외)"""
    stage_of = channel_stages()
    with open(SONGS, encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r.get("정규화") and r["채널"] in stage_of]
    by_key = defaultdict(set)
    for r in rows:
        by_key[alias.get(r["정규화"], r["정규화"])].add(r["채널"])
    out = {s["title"]: sorted(by_key.get(s["key"], ())) for s in songs if s["sort_order"] < HIDDEN_BASE}
    with open(SONG_CHANNELS, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    print(f"찬양팀 매핑 저장: {len(out)}곡")


def main():
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SECRET_KEY")
    if not (url and key) and "--channels-json" not in sys.argv:
        print("::warning::SUPABASE_URL / SUPABASE_SECRET_KEY 가 없어 적재를 건너뜁니다.")
        return
    if not os.path.exists(SONGS):
        print("수집된 곡 파일이 없어 적재를 건너뜁니다.")
        return
    alias = load_aliases()
    songs = build(alias)
    if "--channels-json" in sys.argv:            # DB 없이 매핑 파일만 만든다 (수집 워크플로에서 커밋 전에 실행)
        return write_song_channels(songs, alias)
    stat = sync(Db(url, key), songs, alias)
    top = ", ".join(f"{s['title']}({s['play_count']})" for s in songs[:5])
    cnt = Counter(min(x["sort_order"] // STAGE_SIZE, len(STAGES)) for x in songs)
    parts = [f"{i + 1}단계({STAGES[i]}) {cnt[i]}곡" for i in range(len(STAGES))] + [f"숨김(찬송가) {cnt[len(STAGES)]}곡"]
    print("::notice title=곡 적재::" + " / ".join(parts) + f" / 상위 5: {top}")
    print("::notice title=곡 정리::" + ", ".join(f"{k} {v}" for k, v in stat.items()))


if __name__ == "__main__":
    main()
