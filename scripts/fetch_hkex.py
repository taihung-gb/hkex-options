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
    """從今天起倒數 7 天，自動尋找最新一份港交所恒指期權每日報告 (hsioYYMMDD.htm)"""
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
    alt_code = target_code.replace("-", " ")
    print(f"報告日期: {trade_date} | 目標抓取下月合約: {target_code} ({target_label})")

    chain_map = {}
    in_target_section = False
    current_type = None  # 'C' or 'P'

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # 偵測是否進入目標月份區塊 (例如 "JAN-27" 或 "JAN 27")
        if target_code in line or alt_code in line:
            # 情況 A：單行格式，如 "C JAN-27 23000 468 164 21 ..."
            m_inline = re.match(
                r"^([CP])\s+" + re.escape(target_code) + r"\s+(\d{4,5})\s+(.*)$",
                line.replace(",", "")
            )
            if m_inline:
                opt_type = m_inline.group(1)
                strike = int(m_inline.group(2))
                rest = re.split(r"\s+", m_inline.group(3).strip())
                nums = [int(x) for x in rest if re.match(r"^-?\d+$", x)]
                if len(nums) >= 6:
                    # 欄位順序通常為: VOLUME, O.Q.P.(結算價), IV%, HIGH, LOW, OPEN INTEREST, CHANGE
                    settle = abs(nums[1])
                    oi = abs(nums[-2])
                    if strike not in chain_map:
                        chain_map[strike] = {"strike": strike, "callSettle": 0, "callOI": 0, "putSettle": 0, "putOI": 0}
                    if opt_type == "C":
                        chain_map[strike]["callSettle"] = settle
                        chain_map[strike]["callOI"] = oi
                    else:
                        chain_map[strike]["putSettle"] = settle
                        chain_map[strike]["putOI"] = oi
                continue

            # 情況 B：區塊標題格式 (包含 CALL / PUT)
            if "CALL" in line.upper():
                in_target_section = True
                current_type = "C"
                continue
            elif "PUT" in line.upper():
                in_target_section = True
                current_type = "P"
                continue

        # 如果進入了其他月份區塊則退出
        if in_target_section and re.search(r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[-\s]\d{2}", line):
            if target_code not in line and alt_code not in line:
                in_target_section = False
                current_type = None
                continue

        # 情況 B 的數據行：以 4-5 位行權價開頭
        if in_target_section and current_type:
            m_row = re.match(r"^(\d{4,5})\s+(.*)$", line.replace(",", ""))
            if m_row:
                strike = int(m_row.group(1))
                rest = re.split(r"\s+", m_row.group(2).strip())
                # 抽出所有數字（保留 '-' 為 0）
                vals = [int(x) if re.match(r"^-?\d+$", x) else 0 for x in rest]
                if len(vals) >= 4:
                    # 港交所全表常見欄位: OPEN, HIGH, LOW, O.Q.P.(結算價), CHG, IV%, VOL, OI
                    # 透過標準位置提取結算價與 OI
                    oi = abs(vals[-1])
                    settle = abs(vals[3]) if len(vals) >= 7 else abs(vals[1])
                    if strike not in chain_map:
                        chain_map[strike] = {"strike": strike, "callSettle": 0, "callOI": 0, "putSettle": 0, "putOI": 0}
                    if current_type == "C":
                        chain_map[strike]["callSettle"] = settle
                        chain_map[strike]["callOI"] = oi
                    else:
                        chain_map[strike]["putSettle"] = settle
                        chain_map[strike]["putOI"] = oi

    chain_list = sorted(chain_map.values(), key=lambda x: x["strike"])

    if len(chain_list) < 3:
        # 印出報告前 40 行含數字的樣本，方便萬一改版時即時對齊
        sample = [l.strip() for l in text.splitlines() if target_code in l or "23000" in l][:15]
        print("診斷樣本行:", sample)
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
