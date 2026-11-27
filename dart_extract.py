"""DART 정기보고서(분기·반기·사업보고서) 재무 데이터 추출기.

예시
    python dart_extract.py --company 삼성증권 미래에셋증권 --year 2026 --report 3Q
    python dart_extract.py --company 한국투자증권 --year 2024 2025 --report 사업
    python dart_extract.py --find 한국투자

API 키는 환경 변수 DART_API_KEY 에서 읽는다.
"""

import argparse
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

BASE = "https://opendart.fss.or.kr/api"
CACHE_DIR = Path(__file__).parent / ".cache"
OUTPUT_DIR = Path(__file__).parent / "output"

REPORT_CODES = {
    "1Q": ("11013", "1분기보고서"),
    "반기": ("11012", "반기보고서"),
    "3Q": ("11014", "3분기보고서"),
    "사업": ("11011", "사업보고서"),
}
REPORT_ALIASES = {
    "1q": "1Q", "1분기": "1Q", "q1": "1Q",
    "2q": "반기", "반기": "반기", "h1": "반기", "q2": "반기",
    "3q": "3Q", "3분기": "3Q", "q3": "3Q",
    "4q": "사업", "사업": "사업", "사업보고서": "사업", "연간": "사업", "fy": "사업",
}

# 요약 시트 항목: (표시명, 재무제표 구분 후보, XBRL account_id 후보, 계정명 후보)
METRICS = [
    ("영업수익(매출액)", ("IS", "CIS"), ("ifrs-full_Revenue",), ("영업수익", "매출액", "수익(매출액)")),
    ("영업이익", ("IS", "CIS"), ("dart_OperatingIncomeLoss",), ("영업이익", "영업이익(손실)")),
    ("법인세차감전순이익", ("IS", "CIS"), ("ifrs-full_ProfitLossBeforeTax",),
     ("법인세비용차감전순이익", "법인세비용차감전순이익(손실)", "법인세차감전순이익")),
    ("당기순이익", ("IS", "CIS"), ("ifrs-full_ProfitLoss",), ("당기순이익", "당기순이익(손실)", "분기순이익", "반기순이익")),
    ("지배주주순이익", ("IS", "CIS"), ("ifrs-full_ProfitLossAttributableToOwnersOfParent",),
     ("지배기업의 소유주에게 귀속되는 당기순이익", "지배기업 소유주지분")),
    ("자산총계", ("BS",), ("ifrs-full_Assets",), ("자산총계",)),
    ("부채총계", ("BS",), ("ifrs-full_Liabilities",), ("부채총계",)),
    ("자본총계", ("BS",), ("ifrs-full_Equity",), ("자본총계",)),
    ("지배주주지분", ("BS",), ("ifrs-full_EquityAttributableToOwnersOfParent",), ("지배기업 소유주지분",)),
]


# ---------------------------------------------------------------- 기본 유틸

def get_api_key():
    key = os.environ.get("DART_API_KEY")
    if key:
        return key.strip()
    # 다른 이름으로 넣었을 때를 대비해 DART가 들어간 변수를 찾는다
    for name, value in os.environ.items():
        if "DART" in name.upper() and value.strip():
            return value.strip()
    sys.exit("API 키를 찾지 못했습니다. 클라우드 환경 변수에 DART_API_KEY=키값 으로 넣어 주세요.")


def http_get(url, params, binary=False, retries=3):
    query = urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(f"{url}?{query}", timeout=60) as resp:
                data = resp.read()
            return data if binary else json.loads(data.decode("utf-8"))
        except Exception as err:  # 네트워크 일시 오류 재시도
            last_err = err
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"DART 요청 실패: {url} ({last_err})")


def to_number(text):
    if text is None:
        return None
    s = str(text).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return None


def normalize_report(value):
    key = REPORT_ALIASES.get(str(value).strip().lower())
    if not key:
        sys.exit(f"보고서 구분을 알 수 없습니다: {value} (1Q, 반기, 3Q, 사업 중 선택)")
    return key


# ---------------------------------------------------------------- 회사 코드

def load_corp_codes(api_key, refresh=False):
    """DART 고유번호 목록(상장·비상장 전체). 하루 단위로 캐시한다."""
    CACHE_DIR.mkdir(exist_ok=True)
    cache = CACHE_DIR / "corp_codes.json"
    if cache.exists() and not refresh:
        age_hours = (time.time() - cache.stat().st_mtime) / 3600
        if age_hours < 24:
            return json.loads(cache.read_text(encoding="utf-8"))

    raw = http_get(f"{BASE}/corpCode.xml", {"crtfc_key": api_key}, binary=True)
    if not raw.startswith(b"PK"):
        sys.exit(f"회사 코드 목록을 받지 못했습니다. 응답: {raw[:300].decode('utf-8', 'ignore')}")
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        xml_bytes = zf.read(zf.namelist()[0])
    root = ET.fromstring(xml_bytes)
    corps = [
        {
            "corp_code": el.findtext("corp_code", "").strip(),
            "corp_name": el.findtext("corp_name", "").strip(),
            "stock_code": el.findtext("stock_code", "").strip(),
        }
        for el in root.iter("list")
    ]
    cache.write_text(json.dumps(corps, ensure_ascii=False), encoding="utf-8")
    return corps


def find_candidates(corps, keyword):
    kw = keyword.strip()
    if kw.isdigit() and len(kw) == 6:
        return [c for c in corps if c["stock_code"] == kw]
    if kw.isdigit() and len(kw) == 8:
        return [c for c in corps if c["corp_code"] == kw]
    exact = [c for c in corps if c["corp_name"] == kw]
    if exact:
        return exact
    return [c for c in corps if kw in c["corp_name"]]


def resolve_company(corps, keyword):
    cands = find_candidates(corps, keyword)
    if not cands:
        sys.exit(f"'{keyword}'에 해당하는 회사가 없습니다. --find 로 이름을 먼저 확인해 주세요.")
    if len(cands) == 1:
        return cands[0]
    exact = [c for c in cands if c["corp_name"] == keyword.strip()]
    pool = exact or cands
    listed = [c for c in pool if c["stock_code"]]
    if len(pool) == 1:
        return pool[0]
    if exact and len(listed) == 1:
        return listed[0]
    names = "\n".join(f"  {c['corp_name']} (고유번호 {c['corp_code']}, 종목코드 {c['stock_code'] or '비상장'})"
                      for c in pool[:20])
    sys.exit(f"'{keyword}' 후보가 여러 개입니다. 정확한 회사명이나 8자리 고유번호로 다시 지정해 주세요.\n{names}")


# ---------------------------------------------------------------- 재무제표 조회

def fetch_statements(api_key, corp_code, year, report_key, fs_pref):
    """전체 재무제표 조회. 연결이 없으면 별도로 자동 전환한다."""
    reprt_code = REPORT_CODES[report_key][0]
    order = [fs_pref] + [f for f in ("CFS", "OFS") if f != fs_pref]
    last_msg = ""
    for fs_div in order:
        data = http_get(f"{BASE}/fnlttSinglAcntAll.json", {
            "crtfc_key": api_key, "corp_code": corp_code, "bsns_year": str(year),
            "reprt_code": reprt_code, "fs_div": fs_div,
        })
        time.sleep(0.3)
        status = data.get("status")
        if status == "000" and data.get("list"):
            return fs_div, data["list"]
        if status in ("010", "011", "012", "020", "021", "101", "901"):
            sys.exit(f"DART API 오류 {status}: {data.get('message')}")
        last_msg = f"{status} {data.get('message', '')}".strip()
    return None, last_msg


def pick_row(rows, sj_divs, ids, names):
    for sj in sj_divs:
        part = [r for r in rows if r.get("sj_div") == sj]
        for r in part:
            if r.get("account_id") in ids:
                return r
        for r in part:
            nm = (r.get("account_nm") or "").replace(" ", "")
            if any(nm == n.replace(" ", "") for n in names):
                return r
    return None


def summarize(rows, report_key):
    """주요 계정 요약. 손익은 3개월(분기)과 누적을, 재무상태는 기말 잔액을 쓴다."""
    out = {}
    for label, sj_divs, ids, names in METRICS:
        row = pick_row(rows, sj_divs, ids, names)
        if row is None:
            out[label] = {"당기": None, "당기누적": None, "전년동기": None, "전년누적": None}
            continue
        is_pl = row.get("sj_div") in ("IS", "CIS")
        if is_pl and report_key != "사업":
            out[label] = {
                "당기": to_number(row.get("thstrm_amount")),
                "당기누적": to_number(row.get("thstrm_add_amount")),
                "전년동기": to_number(row.get("frmtrm_q_amount")),
                "전년누적": to_number(row.get("frmtrm_add_amount")),
            }
        else:
            out[label] = {
                "당기": to_number(row.get("thstrm_amount")),
                "당기누적": to_number(row.get("thstrm_amount")) if is_pl else None,
                "전년동기": to_number(row.get("frmtrm_amount")),
                "전년누적": to_number(row.get("frmtrm_amount")) if is_pl else None,
            }
    return out


# ---------------------------------------------------------------- 엑셀 저장

def write_excel(results, raw_rows, conditions, path, unit):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    divisor = {"원": 1, "백만원": 1_000_000, "억원": 100_000_000}[unit]
    num_fmt = "#,##0;-#,##0"
    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(name="맑은 고딕", bold=True, color="FFFFFF", size=10)
    body_font = Font(name="맑은 고딕", size=10)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def style_header(ws, row=1):
        for cell in ws[row]:
            cell.fill, cell.font, cell.alignment, cell.border = head_fill, head_font, center, border

    def scaled(v):
        if v is None:
            return None
        return round(v / divisor, 1) if divisor > 1 else v

    wb = Workbook()

    # 1) 주요실적: 회사×기간 한 줄, 항목은 열
    ws = wb.active
    ws.title = "주요실적"
    labels = [m[0] for m in METRICS]
    pl_labels = labels[:5]
    bs_labels = labels[5:]
    header = ["회사", "사업연도", "보고서", "재무제표"]
    header += [f"{l}\n(당기)" for l in pl_labels] + [f"{l}\n(당기누적)" for l in pl_labels]
    header += [f"{l}\n(기말)" for l in bs_labels]
    ws.append(header)
    style_header(ws)
    for r in results:
        s = r["summary"]
        line = [r["corp_name"], r["year"], REPORT_CODES[r["report"]][1], r["fs_label"]]
        line += [scaled(s[l]["당기"]) for l in pl_labels]
        line += [scaled(s[l]["당기누적"]) for l in pl_labels]
        line += [scaled(s[l]["당기"]) for l in bs_labels]
        ws.append(line)
    for row in ws.iter_rows(min_row=2):
        for i, cell in enumerate(row):
            cell.font, cell.border = body_font, border
            if i < 4:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.number_format = num_fmt
                cell.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[1].height = 42
    for i in range(1, len(header) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 16 if i > 4 else 14
    ws.freeze_panes = "E2"

    # 2) 전년동기비교: 항목을 행으로
    ws2 = wb.create_sheet("전년동기비교")
    ws2.append(["회사", "사업연도", "보고서", "항목", "당기", "전년동기", "증감", "증감률(%)"])
    style_header(ws2)
    for r in results:
        for label in labels:
            v = r["summary"][label]
            cur = v["당기누적"] if label in pl_labels and v["당기누적"] is not None else v["당기"]
            prev = v["전년누적"] if label in pl_labels and v["전년누적"] is not None else v["전년동기"]
            diff = cur - prev if cur is not None and prev is not None else None
            rate = round(diff / abs(prev) * 100, 1) if diff is not None and prev else None
            ws2.append([r["corp_name"], r["year"], REPORT_CODES[r["report"]][1],
                        label + (" (누적)" if label in pl_labels and r["report"] != "사업"
                                 else "" if label in pl_labels else " (전기말 대비)"),
                        scaled(cur), scaled(prev), scaled(diff), rate])
    for row in ws2.iter_rows(min_row=2):
        for i, cell in enumerate(row):
            cell.font, cell.border = body_font, border
            if i < 4:
                cell.alignment = Alignment(horizontal="center" if i < 3 else "left", vertical="center")
            else:
                cell.number_format = "0.0;-0.0" if i == 7 else num_fmt
                cell.alignment = Alignment(horizontal="right", vertical="center")
    for col, w in zip("ABCDEFGH", (14, 10, 14, 26, 16, 16, 16, 12)):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "E2"

    # 3) 재무제표 원본: API 응답 전체 (원 단위 그대로)
    ws3 = wb.create_sheet("재무제표_원본")
    cols = ["corp_name", "bsns_year", "report", "fs_div", "sj_nm", "account_id", "account_nm",
            "account_detail", "thstrm_nm", "thstrm_amount", "thstrm_add_amount",
            "frmtrm_nm", "frmtrm_amount", "frmtrm_q_amount", "frmtrm_add_amount",
            "bfefrmtrm_amount", "currency", "rcept_no"]
    kor = ["회사", "사업연도", "보고서", "재무제표", "구분", "계정ID", "계정명", "세부",
           "당기명", "당기금액", "당기누적", "전기명", "전기금액", "전년동기(3개월)", "전년누적",
           "전전기금액", "통화", "접수번호"]
    ws3.append(kor)
    style_header(ws3)
    amount_cols = {"thstrm_amount", "thstrm_add_amount", "frmtrm_amount", "frmtrm_q_amount",
                   "frmtrm_add_amount", "bfefrmtrm_amount"}
    for r in raw_rows:
        ws3.append([to_number(r.get(c)) if c in amount_cols else r.get(c, "") for c in cols])
    for row in ws3.iter_rows(min_row=2):
        for i, cell in enumerate(row):
            cell.font = body_font
            if cols[i] in amount_cols:
                cell.number_format = "#,##0;-#,##0"
    for i, w in enumerate((14, 8, 12, 8, 14, 34, 30, 20, 14, 18, 18, 14, 18, 18, 18, 18, 6, 16), start=1):
        ws3.column_dimensions[get_column_letter(i)].width = w
    ws3.freeze_panes = "H2"
    ws3.auto_filter.ref = ws3.dimensions

    # 4) 조회조건
    ws4 = wb.create_sheet("조회조건")
    for k, v in conditions:
        ws4.append([k, v])
    for row in ws4.iter_rows():
        row[0].font = Font(name="맑은 고딕", bold=True, size=10)
        row[1].font = body_font
    ws4.column_dimensions["A"].width = 16
    ws4.column_dimensions["B"].width = 80

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


# ---------------------------------------------------------------- 실행

def main():
    p = argparse.ArgumentParser(description="DART 정기보고서 재무 데이터 추출")
    p.add_argument("--company", nargs="+", help="회사명, 6자리 종목코드 또는 8자리 고유번호")
    p.add_argument("--year", nargs="+", type=int, help="사업연도 (예: 2025 2026)")
    p.add_argument("--report", nargs="+", default=["사업"], help="1Q, 반기, 3Q, 사업 (여러 개 가능)")
    p.add_argument("--fs", choices=["CFS", "OFS"], default="CFS", help="CFS 연결(기본), OFS 별도")
    p.add_argument("--unit", choices=["원", "백만원", "억원"], default="억원", help="요약 시트 단위 (기본 억원)")
    p.add_argument("--out", help="저장 파일 경로 (기본 output/ 아래 자동 이름)")
    p.add_argument("--find", help="회사명 검색만 하고 종료")
    p.add_argument("--refresh-codes", action="store_true", help="회사 코드 목록 새로 받기")
    args = p.parse_args()

    api_key = get_api_key()
    corps = load_corp_codes(api_key, refresh=args.refresh_codes)

    if args.find:
        cands = find_candidates(corps, args.find)
        if not cands:
            print("검색 결과가 없습니다.")
        for c in cands[:50]:
            print(f"{c['corp_name']}\t고유번호 {c['corp_code']}\t종목코드 {c['stock_code'] or '비상장'}")
        return

    if not args.company or not args.year:
        p.error("--company 와 --year 는 필수입니다.")

    reports = [normalize_report(r) for r in args.report]
    companies = [resolve_company(corps, k) for k in args.company]

    results, raw_rows, missing = [], [], []
    for corp in companies:
        for year in sorted(args.year):
            for rep in sorted(reports, key=lambda k: list(REPORT_CODES).index(k)):
                tag = f"{corp['corp_name']} {year} {REPORT_CODES[rep][1]}"
                fs_div, payload = fetch_statements(api_key, corp["corp_code"], year, rep, args.fs)
                if fs_div is None:
                    missing.append(f"{tag}: 데이터 없음 ({payload})")
                    print(f"[없음] {tag} ({payload})")
                    continue
                fs_label = "연결" if fs_div == "CFS" else "별도"
                note = "" if fs_div == args.fs else " (요청과 달리 자동 전환)"
                print(f"[완료] {tag} {fs_label}{note} {len(payload)}개 계정")
                results.append({
                    "corp_name": corp["corp_name"], "year": year, "report": rep,
                    "fs_label": fs_label, "summary": summarize(payload, rep),
                })
                for r in payload:
                    raw_rows.append({**r, "corp_name": corp["corp_name"], "bsns_year": year,
                                     "report": REPORT_CODES[rep][1], "fs_div": fs_label})

    if not results:
        sys.exit("받은 데이터가 없어 파일을 만들지 않았습니다.\n" + "\n".join(missing))

    stamp = datetime.now().strftime("%y%m%d_%H%M")
    if args.out:
        out_path = Path(args.out)
    else:
        name = companies[0]["corp_name"] + (f"_외{len(companies) - 1}사" if len(companies) > 1 else "")
        out_path = OUTPUT_DIR / f"{name}_{min(args.year)}-{max(args.year)}_{stamp}.xlsx"

    conditions = [
        ("조회일시", datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("회사", ", ".join(c["corp_name"] for c in companies)),
        ("사업연도", ", ".join(map(str, sorted(args.year)))),
        ("보고서", ", ".join(REPORT_CODES[r][1] for r in reports)),
        ("재무제표", "연결 우선, 없으면 별도" if args.fs == "CFS" else "별도 우선, 없으면 연결"),
        ("요약 단위", args.unit),
        ("출처", "금융감독원 DART Open API (fnlttSinglAcntAll)"),
        ("누락", "\n".join(missing) if missing else "없음"),
    ]
    write_excel(results, raw_rows, conditions, out_path, args.unit)
    print(f"\n저장: {out_path}")


if __name__ == "__main__":
    main()
