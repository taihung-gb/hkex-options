import os
import re
import json
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

# 港交所最新恒指期權每日報告網址
HKEX_HSI_OPT_URL = "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/dmreport8.htm"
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

def fetch_and_parse():
    print(f"正在連線至 HKEX: {HKEX_HSI_OPT_URL}")
    resp = requests.get(HKEX_HSI_OPT_URL, headers=HEADERS, timeout=25)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    text = soup.get_text("\n")

    # 1. 提取交易日期 (Trade Date : Fri 18 December 2026)
    date_match = re.search(r"Trade Date\s*:\s*([A-Za-z0-9\s,]+)", text)
    trade_date = date_match.group(1).strip() if date_match else datetime.now().strftime("%Y-%m-%d")

    target_code, target_label = get_next_month_code()
    print(f"報告日期: {trade_date} | 目標抓取下月合約: {target_code} ({target_label})")

    # 2. 解析 HKEX 固定欄寬期權行 (格式範例: JAN-27  23000  C  ... Settle ... Vol ... OI)
    # 兼容 JAN-27 或 JAN27 格式
    alt_code = target_code.replace("-", "")
    chain_map = {}

    for line in text.splitlines():
        line_clean = line.strip()
        if not (line_clean.startswith(target_code) or line_clean.startswith(alt_code)):
            continue

        # 將逗號移除並以空白切分
        parts = re.split(r"\s+", line_clean.replace(",", ""))
        if len(parts) < 8:
            continue

        try:
            # 常見格式: [MONTH, STRIKE, C/P, OPEN, HIGH, LOW, SETTLE, CHG, VOL, OI]
            # 或尾端欄位包含 Settle, Vol, OI，透過數字欄位穩定提取
            strike = int(parts[1])
            opt_type = parts[2].upper()
            if opt_type not in ("C", "P"):
                continue

            # 抽取該行後面所有數字或 '-'
            nums = [int(x) if x.isdigit() else 0 for x in parts[3:]]
            # HKEX 標準表格最後三欄通常為: [..., Official_Settle, Chg, Volume, Open_Interest] 或倒數位置
            # 這裡針對標準欄位：若長度足夠，取 Settle 與 OI
            oi = nums[-1]
            # 尋找結算價（通常在 OI 往前第 3 或第 4 欄，過濾負數漲跌幅）
            settle = nums[-4] if len(nums) >= 4 else nums[0]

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

    # 3. 整理並排序
    chain_list = sorted(chain_map.values(), key=lambda x: x["strike"])

    # 防呆校驗：如果抓不到足夠合約（例如假期或 HKEX 臨時改版），直接報錯退出，不覆蓋舊檔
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
    fetch_and_parse()
