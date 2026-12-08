# TuesWorship — 찬양 곡 인지도 조사

- `index.html` : 설문 (이름 + PIN 4자리, 누를 때마다 자동 저장, 이어하기)
- `results.html` : 공개 결과 (점수 분포, 5단계, 개인 응답 비공개)
- `supabase/schema.sql` : DB 스키마 (RLS 잠금 + RPC 함수)
- `tools/worship_setlist_collector.py` : 유튜브 채널 송리스트 수집 (API 키는 커밋 금지)
