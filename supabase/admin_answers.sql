-- 관리자 전용: 응답자 한 명의 답변별 곡 목록
-- admin.sql 을 먼저 실행한 뒤, 이 파일을 Supabase SQL Editor 에서 그대로 한 번 실행 (비밀번호는 바꾸지 않음)
create or replace function ws_admin_answers(p_pw text, p_name text)
returns table(title text, level smallint, youtube_url text, updated_at timestamptz)
language plpgsql security definer set search_path = public, extensions as $$
declare h text;
begin
  select pw_hash into h from ws_admin where id = 1;
  if h is null or h <> crypt(p_pw, h) then
    perform pg_sleep(1);
    raise exception 'BAD_PW';
  end if;
  return query
    select s.title, a.level, s.youtube_url, a.updated_at
    from ws_responses a
    join ws_respondents r on r.id = a.respondent_id
    join ws_songs s on s.id = a.song_id
    where r.name = p_name
    order by a.level desc, s.sort_order;
end $$;

revoke all on function ws_admin_answers(text, text) from public;
grant execute on function ws_admin_answers(text, text) to anon, authenticated;
