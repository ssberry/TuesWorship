# DB 변경 (자동 적용)

이 폴더의 `.sql` 파일은 `main` 에 푸시되면 GitHub Actions(`DB 적용`)가 파일 이름 순서대로 Supabase에 실행한다.
모든 파일은 여러 번 실행해도 결과가 같게(idempotent) 작성한다: `create ... if not exists`, `create or replace function` 등.

필요한 저장소 Secrets
- `SUPABASE_DB_URL`: Supabase → Connect → **Session pooler** 연결 문자열 (비밀번호 포함)
- `ADMIN_PASSWORD` (선택): 관리자 페이지 비밀번호. 바꾸면 다음 실행 때 반영



