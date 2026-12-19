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

def get_next_month_code():
    """計算下一個合約月份代碼，例如 2026年12月 -> ('JAN-27', '2027-01')"""
    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    year = now.year + (1 if now.month == 12 else 0)
    month = 1 if now.month == 12 else now.month + 1
    month_abbr = [k for k, v in MONTH_MAP.items() if v == month][0]
    short_year = str(year)[-2:]
    return f"{month_abbr}-{short_year}", f"{year}-{month:02d}"

def fetch_latest_report():
    """由今日起倒數 7 日，自動尋找最新一份港交所恒指期權每日報告 (hsioYYMMDD.htm)"""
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

    target_code, target_label = get_next_month_code()
    print(f"報告日期: {trade_date} | 目標抓取下月合約: {target_code} ({target_label})")

    chain_map = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith(target_code) or "|" not in line:
            continue

        # 港交所真實格式用 '|' 分成 3 段:
        # 段0: JAN-27  23000  C  [夜盤5欄]
        # 段1: [日盤開, 高, 低, 結算價(O.Q.P.), 升跌, IV%, 日盤成交]
        # 段2: [合約高, 合約低, 總成交, 未平倉量(OI), OI增減]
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

            # 段1第4欄(index 3) = 官方結算價 (O.Q.P.)
            settle = int(mid_parts[3]) if mid_parts[3].lstrip("+-").isdigit() else 0
            # 段2倒數第2欄(index -2) = 未平倉合約 (Open Interest)
            oi = int(right_parts[-2]) if right_parts[-2].lstrip("+-").isdigit() else 0

            if strike not in chain_map:
                chain_map[strike] = {
                    "strike": strike,
                    "callSettle": 0, "callOI": 0,
                    "putSettle": 0, "putOI": 0
                }

            if opt_type == "C":
                chain_map[strike]["callSettle"] = settle
                chain_map[strike]["callOI"] = oi
            else:
                chain_map[strike]["putSettle"] = settle
                chain_map[strike]["putOI"] = oi
        except (ValueError, IndexError):
            continue

    chain_list = sorted(chain_map.values(), key=lambda x: x["strike"])

    if len(chain_list) < 5:
        raise RuntimeError(f"解析失敗：只找到 {len(chain_list)} 個有效行權價，保留舊數據不覆蓋。")

    payload = {
        "tradeDate": trade_date,
        "contractMonth": target_label,
        "updatedAtHKT": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M HKT"),
        "chain": chain_list
    }

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"✅ 成功更新 {OUTPUT_FILE}，共寫入 {len(chain_list)} 個行權價！")

if __name__ == "__main__":
    html_text, fallback_date = fetch_latest_report()
    parse_hkex_hsio(html_text, fallback_date)
