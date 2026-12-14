-- 콘티 악보 편집기(ssberry/Songlist) 보관함.
-- 곡마다 편집 상태(라벨, 송폼, 스티커, 구간 내용)와 악보 이미지 경로를 남긴다.
-- 읽기·쓰기는 Edge Function conti-analyze가 팀 암호를 확인한 뒤 서비스 키로만 한다. 공개 키(anon)로는 막는다.
create table if not exists public.conti_songs (
  id uuid primary key default gen_random_uuid(),
  title text not null default '',
  song_key text not null default '',
  bpm text not null default '',
  state jsonb not null,
  image_path text,
  image_w int,
  image_h int,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists conti_songs_updated_idx on public.conti_songs (updated_at desc);
alter table public.conti_songs enable row level security;
revoke all on public.conti_songs from anon, authenticated;
grant select, insert, update, delete on public.conti_songs to service_role;

-- 악보 이미지는 비공개 저장소 conti에 둔다.
insert into storage.buckets (id, name, public)
values ('conti', 'conti', false)
on conflict (id) do nothing;
