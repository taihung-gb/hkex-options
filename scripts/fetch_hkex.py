import os
import re
import json
import glob
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

OUTPUT_DIR = "data"
HISTORY_DIR = os.path.join(OUTPUT_DIR, "history")
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "latest.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12
}
INV_MONTH = {v: k for k, v in MONTH_MAP.items()}

def safe_int(val):
    try:
        return int(val.replace(",", "").strip())
    except Exception:
        return 0

def get_target_months(ref_dt):
    """取得參考日期對應的即月與下月合約代碼"""
    targets = []
    for offset in (0, 1):
        y = ref_dt.year + ((ref_dt.month - 1 + offset) // 12)
        m = ((ref_dt.month - 1 + offset) % 12) + 1
        code = f"{INV_MONTH[m]}-{str(y)[-2:]}"
        label = f"{y}-{m:02d}"
        targets.append((code, label))
    return targets

def parse_report_html(html_text, fallback_date, targets):
    """解析港交所 hsioYYMMDD.htm，提取結算價、IV%、總成交量、OI、OI增減"""
    soup = BeautifulSoup(html_text, "html.parser")
    text = soup.get_text("\n")

    date_match = re.search(r"Trade Date\s*:\s*([A-Za-z0-9\s,]+)", text)
    trade_date = date_match.group(1).strip() if date_match else fallback_date

    code_to_label = {code: label for code, label in targets}
    contracts = {label: {} for _, label in targets}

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

        if len(left_parts) < 3 or len(mid_parts) < 6 or len(right_parts) < 5:
            continue

        try:
            strike = safe_int(left_parts[1])
            opt_type = left_parts[2].upper()
            if opt_type not in ("C", "P") or strike == 0:
                continue

            # 段1: [日開, 日高, 日低, 結算價(O.Q.P.), 升跌, IV%, 日盤成交]
            settle = safe_int(mid_parts[3])
            iv = safe_int(mid_parts[5])
            # 段2: [合約高, 合約低, 總成交(Vol), 未平倉(OI), OI增減]
            vol = safe_int(right_parts[-3])
            oi = safe_int(right_parts[-2])
            oi_chg = safe_int(right_parts[-1])

            label = code_to_label[matched_code]
            cmap = contracts[label]
            if strike not in cmap:
                cmap[strike] = {
                    "strike": strike,
                    "callSettle": 0, "callIV": 0, "callVol": 0, "callOI": 0, "callOIChg": 0,
                    "putSettle": 0,  "putIV": 0,  "putVol": 0,  "putOI": 0,  "putOIChg": 0
                }

            if opt_type == "C":
                cmap[strike]["callSettle"] = settle
                cmap[strike]["callIV"] = iv
                cmap[strike]["callVol"] = vol
                cmap[strike]["callOI"] = oi
                cmap[strike]["callOIChg"] = oi_chg
            else:
                cmap[strike]["putSettle"] = settle
                cmap[strike]["putIV"] = iv
                cmap[strike]["putVol"] = vol
                cmap[strike]["putOI"] = oi
                cmap[strike]["putOIChg"] = oi_chg
        except Exception:
            continue

    final_contracts = {}
    for _, label in targets:
        clist = sorted(contracts[label].values(), key=lambda x: x["strike"])
        if len(clist) >= 5:
            final_contracts[label] = clist

    return trade_date, final_contracts

def fetch_and_backfill(target_days=10):
    """自動回填過去 10 個交易日並存成 data/history/YYYY-MM-DD.json 數據庫"""
    os.makedirs(HISTORY_DIR, exist_ok=True)
    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    targets = get_target_months(now)

    found_dates = []
    # 最多向後掃描 22 個日曆日，確保湊夠約 10 個交易日
    for i in range(0, 22):
        if len(found_dates) >= target_days:
            break
        dt = now - timedelta(days=i)
        if dt.weekday() >= 5:  # 跳過星期六、日
            continue

        date_str = dt.strftime("%Y-%m-%d")
        hist_path = os.path.join(HISTORY_DIR, f"{date_str}.json")

        # 如果本地歷史檔已經存在且有新欄位 callVol，直接複用，節省連線時間
        if os.path.exists(hist_path) and i > 0:
            try:
                with open(hist_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                first_m = next(iter(cached.get("contracts", {}).values()), [])
                if first_m and "callVol" in first_m[0]:
                    found_dates.append(date_str)
                    continue
            except Exception:
                pass

        yymmdd = dt.strftime("%y%m%d")
        url = f"https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio{yymmdd}.htm"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200 and "HANG SENG INDEX OPTIONS" in resp.text.upper():
                trade_date, contracts = parse_report_html(resp.text, date_str, targets)
                if contracts:
                    snapshot = {
                        "date": date_str,
                        "tradeDate": trade_date,
                        "contracts": contracts
                    }
                    with open(hist_path, "w", encoding="utf-8") as f:
                        json.dump(snapshot, f, ensure_ascii=False)
                    found_dates.append(date_str)
                    print(f"✅ 已存檔歷史數據: {date_str} ({list(contracts.keys())})")
        except Exception as e:
            print(f"略過 {date_str}: {e}")

    if not found_dates:
        raise RuntimeError("找不到任何有效的 HKEX 恒指期權報告。")

    return sorted(found_dates)

def compute_uoa(latest_snap, history_snaps):
    """計算即月與下月的異常成交量（UOA）與大戶動向研判"""
    # 建立歷史均量與前一日 IV 查找表
    vol_hist = {}   # (month, strike, type) -> [vol1, vol2, ...]
    prev_iv = {}    # (month, strike, type) -> last_iv

    for idx, snap in enumerate(history_snaps):
        is_prev_day = (idx == len(history_snaps) - 1)
        for m, chain in snap.get("contracts", {}).items():
            for row in chain:
                k = row["strike"]
                for t, vf, ivf in (("C", "callVol", "callIV"), ("P", "putVol", "putIV")):
                    key = (m, k, t)
                    vol_hist.setdefault(key, []).append(row.get(vf, 0))
                    if is_prev_day:
                        prev_iv[key] = row.get(ivf, 0)

    anomalies = []
    for m, chain in latest_snap.get("contracts", {}).items():
        for row in chain:
            k = row["strike"]
            for t, sf, vf, oif, oicf, ivf in (
                ("C", "callSettle", "callVol", "callOI", "callOIChg", "callIV"),
                ("P", "putSettle",  "putVol",  "putOI",  "putOIChg",  "putIV")
            ):
                vol = row.get(vf, 0)
                if vol < 50:
                    continue
                key = (m, k, t)
                past_vols = vol_hist.get(key, [])
                # 避免除以 0，歷史均量最少以 10 張作基準
                raw_avg = (sum(past_vols) / len(past_vols)) if past_vols else 0
                avg_vol = round(raw_avg, 1)
                ratio = round(vol / max(raw_avg, 10), 2)

                oi = row.get(oif, 0)
                oi_chg = row.get(oicf, 0)
                iv = row.get(ivf, 0)
                iv_chg = iv - prev_iv.get(key, iv)

                # 動向標籤
                if oi_chg >= 50:
                    action_tag = "🔥 真大戶新開倉"
                elif oi_chg <= -50:
                    action_tag = "📤 大戶平倉離場"
                else:
                    action_tag = "🔄 即日鮮 / 轉倉"

                if iv_chg > 0:
                    iv_hint = "IV↑ 偏向主動買入"
                elif iv_chg < 0:
                    iv_hint = "IV↓ 偏向沽出收租"
                else:
                    iv_hint = "IV持平"

                anomalies.append({
                    "month": m,
                    "strike": k,
                    "type": "Call" if t == "C" else "Put",
                    "settle": row.get(sf, 0),
                    "vol": vol,
                    "avgVol": avg_vol,
                    "ratio": ratio,
                    "oi": oi,
                    "oiChg": oi_chg,
                    "iv": iv,
                    "ivChg": iv_chg,
                    "actionTag": action_tag,
                    "ivHint": iv_hint
                })

    # 按異動倍數由高至低排序，保留前 60 條供前端自由篩選
    anomalies.sort(key=lambda x: (x["ratio"], x["vol"]), reverse=True)
    return anomalies[:60]

def main():
    dates = fetch_and_backfill(target_days=20)
    latest_date = dates[-1]
    history_dates = dates[:-1]

    with open(os.path.join(HISTORY_DIR, f"{latest_date}.json"), "r", encoding="utf-8") as f:
        latest_snap = json.load(f)

    history_snaps = []
    for d in history_dates:
        with open(os.path.join(HISTORY_DIR, f"{d}.json"), "r", encoding="utf-8") as f:
            history_snaps.append(json.load(f))

    uoa_list = compute_uoa(latest_snap, history_snaps)
    contracts = latest_snap["contracts"]
    month_keys = sorted(contracts.keys())
    default_label = month_keys[-1]

    payload = {
        "tradeDate": latest_snap["tradeDate"],
        "contractMonth": default_label,
        "updatedAtHKT": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M HKT"),
        "historyDays": len(dates),
        "historyDates": dates,
        "chain": contracts[default_label],
        "contracts": contracts,
        "uoa": uoa_list
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"✅ 成功更新 {OUTPUT_FILE} | 數據庫共 {len(dates)} 個交易日 | 偵測到 {len(uoa_list)} 條成交紀錄")

if __name__ == "__main__":
    main()
