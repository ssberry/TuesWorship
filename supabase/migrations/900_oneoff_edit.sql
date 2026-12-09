-- 일회성 수정: 실행 후 바로 삭제되는 파일
insert into ws_responses(respondent_id, song_id, level)
select r.id, s.id, 2 from ws_respondents r, ws_songs s where r.name = '정건' and s.title = '야훼'
on conflict (respondent_id, song_id) do update set level = 2, updated_at = now();
do $$ declare n int; begin
  select count(*) into n from ws_responses a join ws_respondents r on r.id=a.respondent_id join ws_songs s on s.id=a.song_id
   where r.name='정건' and s.title='야훼' and a.level=2;
  raise notice 'oneoff result: % row(s) set to 잘 안다', n;
  if n = 0 then raise exception '응답자 또는 곡을 찾지 못함'; end if;
end $$;
