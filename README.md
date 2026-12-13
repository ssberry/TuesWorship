# TuesWorship — 화요모임팀 찬양DB

- `index.html` : 설문 (이름 + PIN 4자리, 누를 때마다 자동 저장, 이어하기)
- `results.html` : 공개 결과 (점수 분포, 5단계, 개인 응답 비공개)
- `supabase/migrations/` : DB 스키마·함수. 푸시하면 Actions가 자동 적용 (Secrets: SUPABASE_DB_URL, ADMIN_PASSWORD)
- `tools/worship_setlist_collector.py` : 유튜브 채널 송리스트 수집 (API 키는 커밋 금지)
- `conti.html` : 콘티 악보 편집기 (악보 이미지에 송폼·구간·세션 표기, 리드시트 조옮김, JPG/PDF 저장). 코드만 있고 악보·가사·API 키는 저장소에 넣지 않는다. 분석 키는 쓰는 사람 브라우저에만 저장된다
