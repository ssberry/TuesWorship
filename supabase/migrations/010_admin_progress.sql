-- 관리자 전용: 응답자별 진도 조회
-- 비밀번호는 GitHub Secrets 의 ADMIN_PASSWORD 로 워크플로가 넣는다 (저장소에 비밀번호를 두지 않음)
create table if not exists ws_admin (id int primary key default 1 check (id = 1), pw_hash text not null);
alter table ws_admin enable row level security;          -- 정책 없음 = 공개 키로는 읽기·쓰기 불가

create or replace function ws_admin_progress(p_pw text)
returns table(name text, answered int, stage1_done int, stage1_total int, last_at timestamptz)
language plpgsql security definer set search_path = public, extensions as $$
declare h text;
begin
  select pw_hash into h from ws_admin where id = 1;
  if h is null or h <> crypt(p_pw, h) then
    perform pg_sleep(1);                                  -- 비밀번호 대입 공격을 느리게
    raise exception 'BAD_PW';
  end if;
  return query
    select r.name,
           count(a.song_id)::int,
           count(a.song_id) filter (where s.sort_order < 100000)::int,
           (select count(*)::int from ws_songs where sort_order < 100000),
           max(a.updated_at)
    from ws_respondents r
    left join ws_responses a on a.respondent_id = r.id
    left join ws_songs s on s.id = a.song_id
    group by r.id, r.name
    order by 2 desc, r.name;
end $$;

revoke all on function ws_admin_progress(text) from public;
grant execute on function ws_admin_progress(text) to anon, authenticated;
