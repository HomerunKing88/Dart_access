# Dart_access

DART 정기보고서(1분기·반기·3분기·사업보고서)의 재무 데이터를 회사별로 받아 엑셀로 정리한다.

## 사용 예
```
pip install -r requirements.txt
python dart_extract.py --find 한국투자
python dart_extract.py --company 한국투자증권 삼성증권 --year 2025 2026 --report 3Q
python dart_extract.py --company 미래에셋증권 --year 2025 --report 사업 --unit 백만원
```

## 엑셀 구성
| 시트 | 내용 |
|---|---|
| 주요실적 | 회사×기간 한 줄. 영업수익·영업이익·세전이익·순이익(당기·누적), 자산·부채·자본(기말) |
| 전년동기비교 | 항목별 당기·전년동기(재무상태는 전기말)·증감·증감률 |
| 재무제표_원본 | DART 응답 전체 계정(원 단위) |
| 조회조건 | 조회 일시, 대상, 누락 내역 |

연결재무제표가 없으면 별도재무제표로 자동 전환하고 그 사실을 표시한다. API 키는 환경 변수 `DART_API_KEY`에서 읽는다.
