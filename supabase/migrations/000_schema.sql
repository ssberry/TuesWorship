-- 찬양 곡 인지도 조사 : Supabase 스키마
-- 응답자는 로그인 없이 이름 + PIN 4자리로 식별, 답을 고를 때마다 즉시 저장 (이어하기 가능)
-- 테이블은 RLS로 잠그고, 쓰기는 아래 함수(RPC)로만 가능

create extension if not exists pgcrypto with schema extensions;

create table if not exists ws_songs (
  id          serial primary key,
  title       text not null unique,
  youtube_url text,            -- 해당 곡 시작 지점 링크 (?t=초)
  play_count  int  not null default 0,
  sort_order  int  not null default 0
);

create table if not exists ws_respondents (
  id         uuid primary key default gen_random_uuid(),
  name       text not null unique,
  pin_hash   text not null,
  part       text,
  token      uuid not null unique default gen_random_uuid(),
  created_at timestamptz not null default now()
);

create table if not exists ws_responses (
  respondent_id uuid     not null references ws_respondents(id) on delete cascade,
  song_id       int      not null references ws_songs(id) on delete cascade,
  level         smallint not null check (level in (0, 1, 2)),  -- 2 잘안다 / 1 알긴안다 / 0 모른다
  updated_at    timestamptz not null default now(),
  primary key (respondent_id, song_id)
);

alter table ws_songs       enable row level security;
alter table ws_respondents enable row level security;
alter table ws_responses   enable row level security;

-- 곡 목록만 공개 읽기
drop policy if exists ws_songs_read on ws_songs;
create policy ws_songs_read on ws_songs for select to anon, authenticated using (true);

-- 시작/이어하기: 처음 이름이면 생성, 있으면 PIN 확인 후 토큰 반환
create or replace function ws_login(p_name text, p_pin text, p_part text default null)
returns uuid language plpgsql security definer set search_path = public, extensions as $$
declare r ws_respondents;
begin
  p_name := btrim(p_name);
  if p_name is null or length(p_name) < 1 or length(p_name) > 20 then raise exception 'BAD_NAME'; end if;
  if p_pin !~ '^\d{4}$' then raise exception 'BAD_PIN'; end if;

  select * into r from ws_respondents where name = p_name;
  if not found then
    insert into ws_respondents(name, pin_hash, part)
    values (p_name, crypt(p_pin, gen_salt('bf')), nullif(p_part, ''))
    returning * into r;
    return r.token;
  end if;

  if r.pin_hash <> crypt(p_pin, r.pin_hash) then raise exception 'PIN_MISMATCH'; end if;
  if nullif(p_part, '') is not null then update ws_respondents set part = p_part where id = r.id; end if;
  return r.token;
end $$;

create or replace function ws_me(p_token uuid)
returns table(name text, part text) language sql security definer set search_path = public as $$
  select name, part from ws_respondents where token = p_token;
$$;

create or replace function ws_my_answers(p_token uuid)
returns table(song_id int, level smallint) language sql security definer set search_path = public as $$
  select a.song_id, a.level from ws_responses a
  join ws_respondents r on r.id = a.respondent_id where r.token = p_token;
$$;

-- 답 저장 (p_level null 이면 답 취소)
create or replace function ws_save(p_token uuid, p_song int, p_level smallint)
returns void language plpgsql security definer set search_path = public as $$
declare rid uuid;
begin
  select id into rid from ws_respondents where token = p_token;
  if rid is null then raise exception 'BAD_TOKEN'; end if;
  if p_level is null then
    delete from ws_responses where respondent_id = rid and song_id = p_song;
  else
    insert into ws_responses(respondent_id, song_id, level) values (rid, p_song, p_level)
    on conflict (respondent_id, song_id) do update set level = excluded.level, updated_at = now();
  end if;
end $$;

grant execute on function ws_login(text, text, text), ws_me(uuid), ws_my_answers(uuid), ws_save(uuid, int, smallint)
  to anon, authenticated;

-- 결과 집계 (관리자 전용: 대시보드 SQL 편집기 또는 Claude가 조회)
create or replace view ws_summary with (security_invoker = true) as
select s.title as 곡명, s.play_count as 부른횟수,
       count(*) filter (where a.level = 2) as 잘안다,
       count(*) filter (where a.level = 1) as 알긴안다,
       count(*) filter (where a.level = 0) as 모른다,
       count(a.level) as 응답수,
       round(100.0 * sum(a.level) / nullif(2 * count(a.level), 0)) as 인지도,
       string_agg(r.name, ', ') filter (where a.level = 0) as 모르는사람,
       s.youtube_url as 링크
from ws_songs s
left join ws_responses a on a.song_id = s.id
left join ws_respondents r on r.id = a.respondent_id
group by s.id
order by 인지도 desc nulls last, s.play_count desc;

revoke all on ws_summary from anon, authenticated;

-- ───────── 공개 결과 (누구나 조회, 이름은 노출하지 않음) ─────────
-- 인지도 점수 = (잘안다×2 + 알긴안다×1) / (응답수×2) × 100
-- 5단계: 1 바로 가능(80+) / 2 맞춰보면 가능(60~79) / 3 연습 필요(40~59) / 4 소수만 앎(20~39) / 5 새 곡(0~19)
create or replace function ws_public_results()
returns table(title text, play_count int, youtube_url text,
              n2 int, n1 int, n0 int, responses int, score int, tier int)
language sql security definer set search_path = public as $$
  with agg as (
    select s.title, s.play_count, s.youtube_url,
           count(*) filter (where a.level = 2)::int as n2,
           count(*) filter (where a.level = 1)::int as n1,
           count(*) filter (where a.level = 0)::int as n0,
           count(a.level)::int as responses,
           round(100.0 * sum(a.level) / nullif(2 * count(a.level), 0))::int as score
    from ws_songs s left join ws_responses a on a.song_id = s.id
    group by s.id
  )
  select *, case when responses = 0 then null
                 when score >= 80 then 1 when score >= 60 then 2
                 when score >= 40 then 3 when score >= 20 then 4 else 5 end
  from agg order by score desc nulls last, play_count desc;
$$;

create or replace function ws_respondent_count()
returns int language sql security definer set search_path = public as $$
  select count(distinct respondent_id)::int from ws_responses;
$$;

grant execute on function ws_public_results(), ws_respondent_count() to anon, authenticated;
