import os
import re
import json
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

OUTPUT_DIR = "data"
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "latest.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12
}
INV_MONTH = {v: k for k, v in MONTH_MAP.items()}

def get_target_months():
    """同時取得即月同下月合約代碼，例如 ('DEC-26', '2026-12') 同 ('JAN-27', '2027-01')"""
    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    targets = []
    for offset in (0, 1):
        y = now.year + ((now.month - 1 + offset) // 12)
        m = ((now.month - 1 + offset) % 12) + 1
        code = f"{INV_MONTH[m]}-{str(y)[-2:]}"
        label = f"{y}-{m:02d}"
        targets.append((code, label))
    return targets

def fetch_latest_report():
    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    for i in range(0, 8):
        dt = now - timedelta(days=i)
        yymmdd = dt.strftime("%y%m%d")
        url = f"https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio{yymmdd}.htm"
        print(f"嘗試連線: {url}")
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200 and "HANG SENG INDEX OPTIONS" in resp.text.upper():
                print(f"✅ 成功取得最新報告: {url}")
                return resp.text, dt.strftime("%Y-%m-%d")
        except Exception as e:
            print(f"略過 {url}: {e}")
    raise RuntimeError("過去 7 天均找不到有效的 HKEX 恒指期權報告。")

def parse_hkex_hsio(html_text, fallback_date):
    soup = BeautifulSoup(html_text, "html.parser")
    text = soup.get_text("\n")

    date_match = re.search(r"Trade Date\s*:\s*([A-Za-z0-9\s,]+)", text)
    trade_date = date_match.group(1).strip() if date_match else fallback_date

    targets = get_target_months()
    code_to_label = {code: label for code, label in targets}
    contracts = {label: {} for _, label in targets}
    print(f"報告日期: {trade_date} | 目標抓取合約: {list(code_to_label.keys())}")

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if "|" not in line:
            continue

        matched_code = None
        for code in code_to_label:
            if line.startswith(code):
                matched_code = code
                break
        if not matched_code:
            continue

        sections = [s.strip() for s in line.split("|")]
        if len(sections) < 3:
            continue

        left_parts = re.split(r"\s+", sections[0].replace(",", ""))
        mid_parts = re.split(r"\s+", sections[1].replace(",", ""))
        right_parts = re.split(r"\s+", sections[2].replace(",", ""))

        if len(left_parts) < 3 or len(mid_parts) < 4 or len(right_parts) < 4:
            continue

        try:
            strike = int(left_parts[1])
            opt_type = left_parts[2].upper()
            if opt_type not in ("C", "P"):
                continue

            settle = int(mid_parts[3]) if mid_parts[3].lstrip("+-").isdigit() else 0
            oi = int(right_parts[-2]) if right_parts[-2].lstrip("+-").isdigit() else 0

            label = code_to_label[matched_code]
            cmap = contracts[label]
            if strike not in cmap:
                cmap[strike] = {"strike": strike, "callSettle": 0, "callOI": 0, "putSettle": 0, "putOI": 0}

            if opt_type == "C":
                cmap[strike]["callSettle"] = settle
                cmap[strike]["callOI"] = oi
            else:
                cmap[strike]["putSettle"] = settle
                cmap[strike]["putOI"] = oi
        except (ValueError, IndexError):
            continue

    final_contracts = {}
    for _, label in targets:
        clist = sorted(contracts[label].values(), key=lambda x: x["strike"])
        if len(clist) >= 5:
            final_contracts[label] = clist
            print(f"✅ {label} 寫入 {len(clist)} 個行權價")

    if not final_contracts:
        raise RuntimeError("解析失敗：找不到任何有效月份數據。")

    default_label = targets[1][1] if targets[1][1] in final_contracts else list(final_contracts.keys())[0]

    payload = {
        "tradeDate": trade_date,
        "contractMonth": default_label,
        "updatedAtHKT": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M HKT"),
        "chain": final_contracts[default_label],
        "contracts": final_contracts
    }

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"✅ 成功更新 {OUTPUT_FILE}，包含月份: {list(final_contracts.keys())}")

if __name__ == "__main__":
    html_text, fallback_date = fetch_latest_report()
    parse_hkex_hsio(html_text, fallback_date)
