"""
╔══════════════════════════════════════════════════════════════╗
║         MACD 瀑布動能傳導系統  v3.0                          ║
║                                                              ║
║  設計原理：                                                   ║
║  1. 時框瀑布傳導：1m→5m→15m→30m→1h→1d→1w                   ║
║     小時框動能積累，逐層推動大時框翻轉                         ║
║                                                              ║
║  2. 大時框定方向（1d/1w）確認主趨勢                           ║
║     小時框找入場點（30m Histogram D+1 預測翻正）              ║
║                                                              ║
║  3. D+1/D+2/D+3 = 提前預判翻轉時間點                        ║
║     不是等信號發生才通知，而是提前告知「即將翻正」             ║
║     讓用戶有時間準備，而不是追漲                              ║
║                                                              ║
║  4. 觸發邏輯：                                               ║
║     確認時框(1d/1h) Histogram > 0  ← 大方向多頭              ║
║     觸發時框(30m)  當前 Hist < 0   ← 尚未入場                ║
║     觸發時框(30m)  D+1 預測 > 0    ← 預計翻正 → 預警         ║
║                                                              ║
║  ── v2.1 新增（2026-07-03，因應 07-02 TSLA 暴跌）──          ║
║  5. 空頭側對稱警報：                                         ║
║     a) Hist > 0 且 D+1 < 0        → 預警：預測翻負           ║
║     b) 前根 ≥ 0 → 當根 < 0        → 警報：實際翻負           ║
║     c) Hist < 0 且 D+1 < Hist                                 ║
║        且大時框半數同向轉空       → 警報：瀑布下行           ║
║  6. 「接近反轉」閾值改用 Hist 滾動σ歸一化（0.15σ）           ║
║  7. Telegram 警報自動推送（MD5 去重，每訊號每小時一次）      ║
║  8. 空頭警報：紅色橫幅 + 反向 ATR 止損/目標                  ║
║                                                              ║
║  ── v2.2/v2.3 新增（量能整合 + 計分制 + 交易建議）──         ║
║  9. RVOL 相對量能：日內用「過去10天同時段」基準，            ║
║     解決日內 U 形量能造成的開盤誤報                          ║
║  10. VWAP 當日錨定：價格在 VWAP 上/下方作方向確認            ║
║  11. 開盤缺口偵測：跳空 ≥1.5% 直接高分警報                   ║
║  12. 計分制警報（多空對稱）：                                ║
║      翻轉 +2｜D+1 預測翻轉 +1｜加速>1.5σ +2                  ║
║      RVOL ≥2.5 +3｜1.5–2.5 +1｜<0.8 −2（記到陰/陽方向）     ║
║      VWAP 方向 +1｜大時框同向每個 +1｜缺口 +3                ║
║      ≥5 分 🔴 警報｜3–4 分 🟠 觀察｜<3 分靜默                ║
║  13. 訊號判定含未收盤 bar（INCLUDE_FORMING，可改回 False）   ║
║  14. 時間戳修正為真正的美東時間；休市/非交易時段標註         ║
╚══════════════════════════════════════════════════════════════╝

v3.0 改進摘要（回測可信度 + 效能 + 穩定性）
 15. 回測前視偏誤修正：高時框(5m/15m/1h/1d)只採用「已收盤」的 bar，
     1d 只用前一交易日；舊版會偷看當天收盤的 1d/1h Histogram，勝率虛高
 16. 回測成交更貼近現實：止損/止盈改用 bar 的 High/Low 判定，
     跳空用開盤價成交，同根觸及雙邊時保守視為先止損；ATR 用「入場當下」值
 17. 回測新增單邊成本（含滑價）、最大回撤；出場原因統計不再漏掉動態出場
 18. 數據層：全 session 共享快取 + 依時框分級 TTL + 並行預載；
     抓取失敗時保留上次好數據，不再被空表覆蓋；自動刷新不再每次清空全部快取
 19. Telegram：Markdown 解析失敗自動退回純文字；去重跨分頁/重新整理共享
 20. 清理：重複 footer、裸 except、無用 f-string、classify_status 提速
"""

import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from datetime import datetime, time as dtime
import requests
import time
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

# ══════════════════════════════════════════════════════════════
# 頁面設定
# ══════════════════════════════════════════════════════════════
st.set_page_config(
    page_title="MACD 瀑布動能系統",
    page_icon="🌊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ══════════════════════════════════════════════════════════════
# 設計系統 CSS
# ══════════════════════════════════════════════════════════════
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600;700&family=Noto+Sans+TC:wght@400;500;700&display=swap');

html, body, [class*="css"] {
    font-family: 'Noto Sans TC', sans-serif;
    background-color: #f5f2ed;
    color: #2c2c2c;
}
.stApp { background-color: #f5f2ed; }
[data-testid="stSidebar"] {
    background-color: #ede9e2;
    border-right: 1px solid #d4cfc6;
}
h1,h2,h3 { font-family: 'IBM Plex Mono', monospace; color: #2c2c2c; }

/* ── 指標卡片 ── */
.metric-card {
    background: #fff8f0;
    border: 1px solid #d4cfc6;
    border-radius: 12px;
    padding: 14px 16px;
    margin: 4px 0;
    font-family: 'IBM Plex Mono', monospace;
    height: 100%;
    box-sizing: border-box;
}
.metric-card .label {
    font-size: 10px; color: #999;
    text-transform: uppercase; letter-spacing: 1px;
}
.metric-card .value {
    font-size: 22px; font-weight: 700; margin: 4px 0 2px;
}
.metric-card .sub { font-size: 12px; color: #777; }

/* ── 顏色 ── */
.pos { color: #3d8b5e; }
.neg { color: #c0392b; }
.neu { color: #7a7a7a; }

/* ── Badge ── */
.badge {
    display: inline-block; padding: 2px 8px;
    border-radius: 4px; font-size: 11px; font-weight: 700;
}
.badge-bull { background:#d4edda; color:#1e6b3d; }
.badge-bear { background:#fde8e8; color:#9b2335; }
.badge-warn { background:#fff3cd; color:#7d5a00; }
.badge-neu  { background:#e8e8e8; color:#555; }

/* ── MACD 表格 ── */
.macd-table {
    width:100%; border-collapse:collapse;
    font-family:'IBM Plex Mono',monospace; font-size:12px;
    background:#fff8f0; border-radius:10px;
    overflow:hidden; border:1px solid #d4cfc6;
}
.macd-table th {
    background:#e8e3da; color:#555; padding:9px 10px;
    text-align:center; font-weight:700; font-size:10px;
    letter-spacing:0.5px; white-space:nowrap;
}
.macd-table td {
    padding:8px 10px; text-align:center;
    border-bottom:1px solid #ede9e2; white-space:nowrap;
}
.macd-table tr:last-child td { border-bottom:none; }
.macd-table tr:hover td { background:#f0ece5; }
.cell-pos { color:#3d8b5e; font-weight:700; }
.cell-neg { color:#c0392b; font-weight:700; }

/* ── 預警卡片 ── */
.alert-card {
    background:linear-gradient(135deg,#fffbf0,#fff3d4);
    border:2px solid #f0c040; border-radius:12px;
    padding:16px 20px; margin:8px 0;
}
.alert-card-bear {
    background:linear-gradient(135deg,#fff5f4,#fde8e8);
    border:2px solid #c0392b; border-radius:12px;
    padding:16px 20px; margin:8px 0;
}
.alert-body {
    font-size:13px; color:#444; line-height:2;
    font-family:'IBM Plex Mono',monospace;
}

/* ── 共振評分 ── */
.resonance-score {
    display:inline-flex; align-items:center; gap:4px;
    background:#fff8f0; border:1px solid #d4cfc6;
    border-radius:20px; padding:4px 14px;
    font-family:'IBM Plex Mono',monospace; font-size:12px;
}
.star-on  { color:#f0a500; font-size:15px; }
.star-off { color:#ddd;    font-size:15px; }

/* ── Telegram 預覽 ── */
.tg-box {
    background:#fff8f0; border:1px solid #d4cfc6;
    border-left:4px solid #4a8c6f; border-radius:8px;
    padding:14px 18px; font-size:12px;
    white-space:pre-wrap; font-family:'IBM Plex Mono',monospace;
    line-height:1.8;
}

/* ── 趨勢 pill ── */
.pill-bull { background:#d4edda; color:#1e6b3d; padding:3px 10px; border-radius:20px; font-weight:700; font-size:11px; display:inline-block; }
.pill-bear { background:#fde8e8; color:#9b2335; padding:3px 10px; border-radius:20px; font-weight:700; font-size:11px; display:inline-block; }
.pill-neu  { background:#e8e8e8; color:#555;    padding:3px 10px; border-radius:20px; font-weight:700; font-size:11px; display:inline-block; }
.pill-warn { background:#fff3cd; color:#7d5a00; padding:3px 10px; border-radius:20px; font-weight:700; font-size:11px; display:inline-block; }

hr { border-color:#d4cfc6; }
</style>
""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════
# 常數
# ══════════════════════════════════════════════════════════════
CASCADE_CHAIN = ["1m","5m","15m","30m","1h","1d","1w"]

TIMEFRAME_MAP = {
    "1m":  {"period":"1d",   "interval":"1m"},
    "5m":  {"period":"5d",   "interval":"5m"},
    "15m": {"period":"10d",  "interval":"15m"},
    "30m": {"period":"30d",  "interval":"30m"},
    "1h":  {"period":"60d",  "interval":"1h"},
    "1d":  {"period":"180d", "interval":"1d"},
    "1w":  {"period":"2y",   "interval":"1wk"},
    "1mo": {"period":"5y",   "interval":"1mo"},
}

DEFAULT_SYMBOLS = ["QQQ", "TSLA", "TSLL", "SPCX", "AAPL", "GOOGL", "XPEV", "NIO", "META", "MSFT", "NVDA", "AMD", "INTC", "TSM", "XOM" , "VST", "RKLB", "ARM", "SNDK","MU","NKE","AVGO"]

# ── v2.7：大時框「形成中 bar」偵測 ──────────────────────────────
# 日內時框（1m–1h）在 analyze_cascade() 已用 hist_c/hist_c_prev（永遠丟最後一根未收盤
# bar）處理過；但主時框頂部卡片（收盤/Hist/趨勢…）與 build_macd_table 一直是用
# df 最後一列，日/週/月線在「當天/當週/當月尚未收盤」時會把 yfinance 回傳的
# 即時/預覽價格當成「收盤」顯示 —— 這正是 AAPL 卡片數字與實際昨收不符的原因。
def is_bar_forming(bar_ts, interval):
    """判斷 df 最後一根 K 線是否仍在形成中（尚未真正收盤）。僅處理 1d/1wk/1mo；
    分鐘級時框由 analyze_cascade 的已收盤邏輯另外處理，這裡一律回傳 False。"""
    try:
        ny = datetime.now(ZoneInfo("America/New_York"))
        bts = bar_ts.tz_convert("America/New_York") if bar_ts.tzinfo else bar_ts
    except Exception:
        return False
    if interval == "1d":
        return bts.date() == ny.date() and ny.time() < dtime(16, 0)
    if interval == "1wk":
        bw = bts.isocalendar()[:2]; nw = ny.isocalendar()[:2]
        # 本週只有週一～週四、或週五 16:00 前才算未收盤；週末時本週已收完
        return bw == nw and (ny.weekday() < 4 or (ny.weekday() == 4 and ny.time() < dtime(16, 0)))
    if interval == "1mo":
        return (bts.year, bts.month) == (ny.year, ny.month)
    return False

# True＝尚未收盤的最後一根 K 線也納入表格與訊號判定（會隨價格重繪）
# False＝舊行為：只用已收盤 K 線。回測不受此開關影響。
INCLUDE_FORMING = True

def bar_forming(bar_ts, interval):
    """任何時框的最後一根是否仍在形成中。"""
    if interval in _IV_MIN:
        return intraday_bar_forming(bar_ts, interval)
    return is_bar_forming(bar_ts, interval)

def drop_forming_bar(df, interval):
    """INCLUDE_FORMING=False 時，丟棄尚未收盤的最後一根。"""
    if not INCLUDE_FORMING and len(df) > 1 and is_bar_forming(df.index[-1], interval):
        return df.iloc[:-1]
    return df

STATUS_NEXT_DAY = {
    "空頭動能強":    ("跌勢延續",    "bear"),
    "空頭減弱":      ("跌速放慢",    "warn"),
    "跌勢放緩":      ("接近底部",    "warn"),
    "空頭衰退":      ("技術反彈",    "warn"),
    "接近金叉":      ("金叉概率提升","neu"),
    "接近死叉":      ("死叉概率提升","warn"),
    "接近反轉":      ("方向待確認",  "neu"),     # 舊狀態名，保留相容
    "多頭開始回補":  ("動能轉正",    "bull"),
    "Histogram翻正": ("金叉已成，短線突破", "bull"),
    "Histogram翻負": ("死叉已成，跌勢展開", "bear"),
    "MACD金叉確認":  ("多頭加速",    "bull"),
    "多頭加速":      ("趨勢延續",    "bull"),
    "強勢多頭":      ("趨勢延續",    "bull"),
}


# ══════════════════════════════════════════════════════════════
# 核心計算
# ══════════════════════════════════════════════════════════════
def calc_ema(series, span):
    return series.ewm(span=span, adjust=False).mean()

def calc_macd(close, fast=12, slow=26, signal=9):
    ml  = calc_ema(close, fast) - calc_ema(close, slow)
    sl  = calc_ema(ml, signal)
    return ml, sl, ml - sl

def calc_atr(df, period=14):
    h, l, cp = df["High"], df["Low"], df["Close"].shift(1)
    tr = pd.concat([h-l, (h-cp).abs(), (l-cp).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean().iloc[-1]

# ── v2.2 量能指標 ────────────────────────────────────────────
INTRADAY_IVS = {"1m","5m","15m","30m","1h","60m","90m"}

def calc_rvol(df):
    """
    RVOL（日內版）：當前 bar 成交量 ÷ 過去10天「同一時段」平均量。
    日內量能天然呈 U 形（開盤/尾盤爆量、午盤清淡），
    用同時段基準才不會在開盤時段永遠誤報放量。
    """
    try:
        tod  = df.index.strftime("%H:%M")
        base = df["Volume"].groupby(tod).transform(
            lambda s: s.shift(1).rolling(10, min_periods=3).mean())
        return df["Volume"] / base
    except Exception:
        return pd.Series(np.nan, index=df.index)

def calc_rvol_simple(df, n=20):
    """RVOL（日/週線版）：當前量 ÷ 前 n 根平均量"""
    base = df["Volume"].shift(1).rolling(n, min_periods=5).mean()
    return df["Volume"] / base

def calc_vwap(df):
    """當日錨定 VWAP（僅日內時框有意義）"""
    tp  = (df["High"] + df["Low"] + df["Close"]) / 3
    day = df.index.normalize()
    cum_pv = (tp * df["Volume"]).groupby(day).cumsum()
    cum_v  = df["Volume"].groupby(day).cumsum()
    return cum_pv / cum_v.replace(0, np.nan)

FIB_RETR = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]
FIB_EXT  = [1.272, 1.618, 2.0, 2.618]

def calc_fib_levels(df, lookback=60):
    """
    斐波那契回撤／延伸位。
    取最近 lookback 根「已收盤」K 線的最高高點與最低低點，
    用高低點出現的先後順序判斷目前擺動方向：
      低點在後（低→高後才拉回）→ 上升段回撤：100%=高點、0%=低點，
                                   回撤位由高往低算，是「拉回找支撐」。
      高點在後（高→低後才反彈）→ 下降段反彈：100%=低點、0%=高點，
                                   回撤位由低往高算，是「反彈找壓力」。
    延伸位（127.2%…）沿原擺動方向越過終點：上升段在高點上方、下降段在低點下方。
    回傳最近 K 線收盤價相對各回撤/延伸位的位置，及「最近關鍵位」。
    """
    if len(df) < 10:
        return None
    win   = df.iloc[-lookback:] if len(df) > lookback else df
    hi_i  = win["High"].idxmax(); lo_i = win["Low"].idxmin()
    hi    = float(win["High"].loc[hi_i]); lo = float(win["Low"].loc[lo_i])
    if hi <= lo:
        return None
    rng   = hi - lo
    swing = "up" if lo_i < hi_i else "down"   # 低點先出現＝上升段；反之為下降段

    levels = {}
    for r in FIB_RETR:
        levels[r] = (hi - rng*r) if swing == "up" else (lo + rng*r)
    for r in FIB_EXT:
        # 延伸位（v2.14 修正）：沿「原擺動方向」越過終點的量測目標。
        #   上升段：由低點往上量 → 高點上方（多方目標）
        #   下降段：由高點往下量 → 低點下方（空方目標）
        # 舊版把上升段的延伸位算到低點下方，那是「跌破後的下檔」而非買方目標。
        levels[r] = (lo + rng*r) if swing == "up" else (hi - rng*r)

    px = float(df["Close"].iloc[-1])
    nearest_r = min(levels, key=lambda r: abs(levels[r] - px))
    nearest_v = levels[nearest_r]
    dist_pct  = (px/nearest_v - 1) * 100 if nearest_v else 0.0
    # 上升段：價格在關鍵位之上＝該位是支撐；下降段：價格在關鍵位之下＝該位是壓力
    if swing == "up":
        role = "支撐" if px >= nearest_v else "壓力"
    else:
        role = "壓力" if px <= nearest_v else "支撐"

    return {
        "swing": swing, "high": hi, "low": lo,
        "levels": levels, "nearest_ratio": nearest_r,
        "nearest_level": nearest_v, "dist_pct": dist_pct, "role": role,
    }

def _pivot_clusters(df, window=5, tol_pct=0.006):
    """
    擺動高低點聚類（供圖上支撐壓力線與支撐/阻力面板共用）。
    左右各 window 根都不比它更高/更低的 K 線記為 pivot；最後 window 根無法確認，不納入。
    價差 ≤ tol_pct 的 pivot 合併為同一價位，touches＝觸及次數。
    """
    n = len(df)
    if n < window * 2 + 3:
        return []
    hi = df["High"].values; lo = df["Low"].values
    piv = []
    for i in range(window, n - window):
        if hi[i] >= hi[i-window:i+window+1].max(): piv.append((float(hi[i]), i))
        if lo[i] <= lo[i-window:i+window+1].min(): piv.append((float(lo[i]), i))
    if not piv:
        return []
    piv.sort()
    clusters = []                       # [價格清單, 位置清單]
    for p, i in piv:
        if clusters and abs(p / (sum(clusters[-1][0]) / len(clusters[-1][0])) - 1) <= tol_pct:
            clusters[-1][0].append(p); clusters[-1][1].append(i)
        else:
            clusters.append([[p], [i]])
    return [{"price": sum(ps)/len(ps), "touches": len(ps), "last_i": max(ids)}
            for ps, ids in clusters]

def calc_sr_levels(df, window=5, tol_pct=0.006, max_each=3):
    """
    圖上的支撐／壓力線：現價下方取最強 max_each 個為「支撐」、上方取最強 max_each 個為「壓力」；
    至少觸及 2 次才算可靠，若一個都沒有則退而取最近的單點，避免整張圖空白。
    """
    lv = _pivot_clusters(df, window, tol_pct)
    if not lv:
        return []
    px = float(df["Close"].iloc[-1])

    def pick(lst):
        strong = sorted([c for c in lst if c["touches"] >= 2],
                        key=lambda c: (-c["touches"], -c["last_i"]))[:max_each]
        if not strong and lst:
            strong = sorted(lst, key=lambda c: abs(c["price"] - px))[:1]
        return strong

    out = [dict(c, kind="支撐") for c in pick([c for c in lv if c["price"] < px])]
    out += [dict(c, kind="壓力") for c in pick([c for c in lv if c["price"] > px])]
    return out

# ══════════════════════════════════════════════════════════════
# v2.18 支撐／阻力面板（量比、量價狀態、最近阻力/支撐、R1–R3/S1–S3 表、樞軸點）
# ══════════════════════════════════════════════════════════════
def calc_sr_table(df, atr, n_each=3, window=5, tol_pct=0.006):
    """
    面板用：現價上方由近到遠 R1–R3、下方由近到遠 S1–S3（觸及 1 次也列出，並標觸及次數）。
    與圖上的線不同：圖上只畫較可靠（≥2 次）的；表格要看「最近的幾個價位」。
    """
    lv = _pivot_clusters(df, window, tol_pct)
    px = float(df["Close"].iloc[-1])
    res = sorted([c for c in lv if c["price"] > px], key=lambda c: c["price"])[:n_each]
    sup = sorted([c for c in lv if c["price"] < px], key=lambda c: -c["price"])[:n_each]
    mk = lambda c, tag, k: {"tag": f"{tag}{k}", "price": c["price"],
                            "pct": (c["price"] / px - 1) * 100,
                            "atr": (abs(c["price"] - px) / atr) if atr else None,
                            "touches": c["touches"]}
    return {"px": px, "R": [mk(c, "R", i + 1) for i, c in enumerate(res)],
            "S": [mk(c, "S", i + 1) for i, c in enumerate(sup)]}

def calc_pivots(df):
    """經典樞軸點，以『最新那根的前一根 K 線』的 H/L/C 計算（與你原本面板標示一致）。"""
    if len(df) < 2:
        return None
    p = df.iloc[-2]
    H, L, C = float(p["High"]), float(p["Low"]), float(p["Close"])
    P = (H + L + C) / 3
    return {"P": P, "R1": 2*P - L, "S1": 2*P - H, "R2": P + (H - L), "S2": P - (H - L),
            "H": H, "L": L, "C": C}

def calc_obv(df):
    return (np.sign(df["Close"].diff().fillna(0)) * df["Volume"]).cumsum()

def obv_state(df, n=5):
    """OBV 資金流向：近 n 根 OBV 淨變化與 OBV 相對 10 期 EMA 同向 → 流入／流出，否則持平。"""
    if len(df) < n + 12:
        return "資料不足"
    obv = calc_obv(df); ema = obv.ewm(span=10, adjust=False).mean()
    d = obv.iloc[-1] - obv.iloc[-1 - n]
    if d > 0 and obv.iloc[-1] > ema.iloc[-1]: return "資金流入"
    if d < 0 and obv.iloc[-1] < ema.iloc[-1]: return "資金流出"
    return "資金持平"

def vol_price_label(rvol, chg_pct):
    """量價狀態：RVOL ≥2.5 爆量、≥1.5 放量、<0.8 縮量，其餘為量能正常；並標示當根漲跌。"""
    if rvol is None or (isinstance(rvol, float) and np.isnan(rvol)):
        return "量能資料不足"
    tag = "爆量" if rvol >= 2.5 else ("放量" if rvol >= 1.5 else ("縮量" if rvol < 0.8 else None))
    if tag is None:
        return "量能正常"
    return tag + ("上漲" if chg_pct > 0 else ("下跌" if chg_pct < 0 else ""))

def range_position_label(px, R, S):
    """目前位置：以面板列出的最遠阻力 R3 與最遠支撐 S3 為區間，三等分。"""
    if not R or not S:
        return "無明確區間"
    lo, hi = S[-1]["price"], R[-1]["price"]
    if hi <= lo:
        return "無明確區間"
    r = (px - lo) / (hi - lo)
    return "區間下段" if r < 1/3 else ("區間中段" if r < 2/3 else "區間上段")

def build_sr_panel(df_c, interval, atr, forming=False):
    """
    支撐/阻力面板所需數據（只用已收盤 K 線 df_c）。
    RVOL：日內用「過去 10 天同時段」基準，日線以上用前 20 根均量；均量＝量 ÷ RVOL。
    """
    if df_c is None or len(df_c) < 30 or not atr:
        return None
    intr = interval in INTRADAY_IVS
    rv_s = calc_rvol(df_c) if intr else calc_rvol_simple(df_c)
    rv   = rv_s.iloc[-1]
    rvol = float(rv) if pd.notna(rv) else None
    vol  = float(df_c["Volume"].iloc[-1])
    chg  = float(df_c["Close"].iloc[-1] - df_c["Close"].iloc[-2])
    pct  = chg / float(df_c["Close"].iloc[-2]) * 100
    tbl  = calc_sr_table(df_c, atr)
    return {
        "rvol": rvol, "vol": vol, "avg_vol": (vol / rvol) if rvol else None,
        "vp_state": ("量能累計中" if forming and (rvol is None or rvol < 1.5)
                     else vol_price_label(rvol, pct)), "obv": obv_state(df_c),
        "table": tbl, "pos": range_position_label(tbl["px"], tbl["R"], tbl["S"]),
        "pivots": calc_pivots(df_c), "chg": chg, "pct": pct,
    }

def _lvl_card(title, lv, color):
    if not lv:
        return (f'<div class="metric-card"><div class="label">{title}</div>'
                f'<div class="value" style="color:#999">—</div><div class="sub">範圍內無已確認價位</div></div>')
    return (f'<div class="metric-card"><div class="label">{title}</div>'
            f'<div class="value" style="color:{color}">{lv["price"]:.2f}</div>'
            f'<div class="sub">{lv["pct"]:+.2f}% &nbsp;|&nbsp; {lv["atr"]:.1f} ATR &nbsp;|&nbsp; 觸及 {lv["touches"]} 次</div></div>')

def sr_cards_html(d, ctx):
    """8 張卡片（兩排各 4 張）。ctx＝主迴圈已算好的 close/chg/pct/macd/hist/d1/status/trend。"""
    row1, row2 = [], []
    dc, ds = ("pos", "▲") if ctx["chg"] >= 0 else ("neg", "▼")
    row1.append(f'<div class="metric-card"><div class="label">最新收盤</div>'
                f'<div class="value">{ctx["close"]:.2f}</div>'
                f'<div class="sub {dc}">{ds} {ctx["chg"]:+.2f} ({ctx["pct"]:+.2f}%)</div></div>')
    mc = "pos" if ctx["macd"] >= 0 else "neg"
    row1.append(f'<div class="metric-card"><div class="label">MACD</div>'
                f'<div class="value {mc}">{ctx["macd"]:+.3f}</div><div class="sub">{ctx["status"]}</div></div>')
    hc = "pos" if ctx["hist"] >= 0 else "neg"
    row1.append(f'<div class="metric-card"><div class="label">HISTOGRAM</div>'
                f'<div class="value {hc}">{ctx["hist"]:+.3f}</div><div class="sub">D+1 {ctx["d1"]:+.3f}</div></div>')
    row1.append(f'<div class="metric-card"><div class="label">整體趨勢</div>'
                f'<div style="margin:8px 0 4px">{trend_pill(ctx["trend"])}</div></div>')
    rv = d["rvol"]
    rvs = f"{rv:.2f}x" if rv is not None else "—"
    sub = (f'量 {d["vol"]/1e6:.2f}M / 均量 {d["avg_vol"]/1e6:.2f}M' if d["avg_vol"] else "—")
    row2.append(f'<div class="metric-card"><div class="label">量比 RVOL</div>'
                f'<div class="value" style="color:#777">{rvs}</div><div class="sub">{sub}</div></div>')
    row2.append(f'<div class="metric-card"><div class="label">量價狀態</div>'
                f'<div class="value" style="color:#777;font-size:22px">{d["vp_state"]}</div>'
                f'<div class="sub">OBV {d["obv"]}</div></div>')
    t = d["table"]
    row2.append(_lvl_card("最近阻力", t["R"][0] if t["R"] else None, "#c0392b"))
    row2.append(_lvl_card("最近支撐", t["S"][0] if t["S"] else None, "#3d8b5e"))
    return row1, row2

def sr_table_html(d):
    t = d["table"]; px = t["px"]
    hdr = "".join(f"<th>{c}</th>" for c in ["類型", "價位", "距現價", "距離（ATR）", "觸及次數"])
    def row(l, cls, name):
        a = f'{l["atr"]:.1f}' if l["atr"] is not None else "—"
        return (f'<tr><td class="{cls}">{name} {l["tag"]}</td><td>{l["price"]:.2f}</td>'
                f'<td class="{cls}">{l["pct"]:+.2f}%</td><td>{a}</td><td>{l["touches"]}</td></tr>')
    body = "".join(row(l, "cell-neg", "阻力") for l in reversed(t["R"]))
    body += (f'<tr style="background:#efebe4"><td><b>現價</b></td><td><b>{px:.2f}</b></td>'
             f'<td>—</td><td>—</td><td>—</td></tr>')
    body += "".join(row(l, "cell-pos", "支撐") for l in t["S"])
    return f'<table class="macd-table"><thead><tr>{hdr}</tr></thead><tbody>{body}</tbody></table>'

def pivots_html(pv):
    if not pv:
        return ""
    chip = lambda k: (f'<span style="font-family:\'IBM Plex Mono\',monospace;background:#e8f1ea;color:#2e6b45;'
                      f'padding:3px 9px;border-radius:5px;font-size:13px">{k} {pv[k]:.2f}</span>')
    sep = ' <span style="color:#bbb">|</span> '
    return ('<div style="margin:10px 0 2px"><b>樞軸點（前一根 K 線計算）：</b> '
            + sep.join(chip(k) for k in ["R2", "R1", "P", "S1", "S2"]) + '</div>')


# ══════════════════════════════════════════════════════════════
# v2.14 斐波那契買點掃描：週線定方向 → 日線找位置 → 4H 確認入場
#   規則 A：週線走弱 → 不因日線 61.8% 就判買入
#   規則 B：日線用 ZigZag（ATR 過濾）自動識別波段 A（低）→ B（高）
#   規則 C：回調到目標區後，須 4H 轉強訊號 + 成交量 + EMA20 + 前期支撐，缺則續等
# ══════════════════════════════════════════════════════════════
_NY = "America/New_York"

def atr_series(df, period=14):
    h, l, cp = df["High"], df["Low"], df["Close"].shift(1)
    tr = pd.concat([h-l, (h-cp).abs(), (l-cp).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()

def zigzag_pivots(df, reversal_atr=2.5, atr_period=14):
    """
    ATR 過濾的 ZigZag：價格自極值反向走了 ≥ reversal_atr × ATR 才確認一個擺動點，
    小於這個幅度的波動一律忽略。
    回傳 (已確認 pivots, tail)；tail＝目前進行中、尚未被反向確認的極值。
    pivot / tail 皆為 {"i": 位置, "price": 價格, "kind": "H"|"L"}。
    """
    n = len(df)
    if n < atr_period + 5:
        return [], None
    h = df["High"].values; l = df["Low"].values
    atr = atr_series(df, atr_period).values
    pivots, direction = [], 0
    hi_p, hi_i, lo_p, lo_i = h[0], 0, l[0], 0
    for i in range(1, n):
        thr = reversal_atr * atr[i]
        if direction == 0:
            if h[i] > hi_p: hi_p, hi_i = h[i], i
            if l[i] < lo_p: lo_p, lo_i = l[i], i
            if hi_p - lo_p >= thr:
                if hi_i > lo_i:
                    pivots.append({"i": lo_i, "price": float(lo_p), "kind": "L"}); direction = 1
                elif lo_i > hi_i:
                    pivots.append({"i": hi_i, "price": float(hi_p), "kind": "H"}); direction = -1
        elif direction == 1:                       # 上升段：追蹤最高點
            if h[i] > hi_p:
                hi_p, hi_i = h[i], i
            elif hi_p - l[i] >= thr:
                pivots.append({"i": hi_i, "price": float(hi_p), "kind": "H"})
                direction, lo_p, lo_i = -1, l[i], i
        else:                                      # 下降段：追蹤最低點
            if l[i] < lo_p:
                lo_p, lo_i = l[i], i
            elif h[i] - lo_p >= thr:
                pivots.append({"i": lo_i, "price": float(lo_p), "kind": "L"})
                direction, hi_p, hi_i = 1, h[i], i
    tail = None
    if direction == 1:    tail = {"i": hi_i, "price": float(hi_p), "kind": "H"}
    elif direction == -1: tail = {"i": lo_i, "price": float(lo_p), "kind": "L"}
    return pivots, tail

def pick_up_leg(pivots, tail, atr_d, min_leg_atr=4.0, max_back=4):
    """最近一個「主要」上升波段 A（低）→ B（高）；幅度須 ≥ min_leg_atr × 日線 ATR。"""
    seq = list(pivots) + ([tail] if tail else [])
    tried = 0
    for k in range(len(seq) - 1, 0, -1):
        if seq[k]["kind"] == "H" and seq[k-1]["kind"] == "L":
            a, b = seq[k-1], seq[k]
            tried += 1
            if b["price"] - a["price"] >= min_leg_atr * atr_d:
                return {"A": a, "B": b, "b_confirmed": b is not tail}
            if tried >= max_back:
                break
    return None

def weekly_context(dfw, reversal_atr=2.0):
    """
    規則 A：週線背景。5 項計分：收盤>20週EMA、10週EMA>20週EMA、20週EMA 向上、
    週 MACD Hist>0、擺動結構 HH+HL（+1）／LH+LL（−1）。
    ≥4 分＝上升；≤1 分＝走弱；其餘＝盤整。
    """
    if dfw is None or len(dfw) < 30:
        return None
    c = dfw["Close"]
    ema10 = c.ewm(span=10, adjust=False).mean()
    ema20 = c.ewm(span=20, adjust=False).mean()
    _, _, hist = calc_macd(c)
    piv, tail = zigzag_pivots(dfw, reversal_atr=reversal_atr)
    pts = piv + ([tail] if tail else [])
    Hs = [p for p in pts if p["kind"] == "H"]; Ls = [p for p in pts if p["kind"] == "L"]
    structure, struct_src = "mixed", "擺動點"
    if len(Hs) >= 2 and len(Ls) >= 2:
        if Hs[-1]["price"] > Hs[-2]["price"] and Ls[-1]["price"] > Ls[-2]["price"]:
            structure = "HH_HL"
        elif Hs[-1]["price"] < Hs[-2]["price"] and Ls[-1]["price"] < Ls[-2]["price"]:
            structure = "LH_LL"
    elif len(dfw) >= 52:
        # 備援：趨勢平穩、回調淺於 ZigZag 門檻時找不到足夠擺動點，
        # 改比較「近 26 週」與「前 26 週」的高低點（半年窗口的 HH/HL、LH/LL）
        r_, p_ = dfw.iloc[-26:], dfw.iloc[-52:-26]
        if r_["High"].max() > p_["High"].max() and r_["Low"].min() > p_["Low"].min():
            structure, struct_src = "HH_HL", "半年窗口"
        elif r_["High"].max() < p_["High"].max() and r_["Low"].min() < p_["Low"].min():
            structure, struct_src = "LH_LL", "半年窗口"
    px = float(c.iloc[-1])
    conds = [
        (px > ema20.iloc[-1],                         "收盤>20週EMA"),
        (ema10.iloc[-1] > ema20.iloc[-1],             "10週EMA>20週EMA"),
        (len(ema20) > 5 and ema20.iloc[-1] > ema20.iloc[-5], "20週EMA 向上"),
        (hist.iloc[-1] > 0,                           "週MACD Hist>0"),
    ]
    score = sum(1 for ok, _ in conds if ok)
    score += 1 if structure == "HH_HL" else (-1 if structure == "LH_LL" else 0)
    label = "上升" if score >= 4 else ("走弱" if score <= 1 else "盤整")
    ds = lambda p: dfw.index[p["i"]].strftime("%Y-%m-%d")
    if Hs:   last_high = (Hs[-1]["price"], ds(Hs[-1]))
    else:    r_ = dfw.iloc[-26:]; last_high = (float(r_["High"].max()), r_["High"].idxmax().strftime("%Y-%m-%d"))
    if Ls:   last_low = (Ls[-1]["price"], ds(Ls[-1]))
    else:    r_ = dfw.iloc[-26:]; last_low = (float(r_["Low"].min()), r_["Low"].idxmin().strftime("%Y-%m-%d"))
    return {
        "label": label, "score": score, "structure": structure, "struct_src": struct_src,
        "checks": [(ok, t) for ok, t in conds],
        "ema10": float(ema10.iloc[-1]), "ema20": float(ema20.iloc[-1]), "close": px,
        "last_high": last_high, "last_low": last_low,
    }

def build_4h(df1h, now_ny=None):
    """
    1h → 美股 4H：每個交易日 2 根（09:30–13:30、13:30–16:00），
    並丟掉「還在走」的最後一根（與全站「只用已收盤 bar」同一原則）。
    """
    if df1h is None or len(df1h) < 8:
        return pd.DataFrame()
    d = df1h.copy()
    idx = d.index
    idx = idx.tz_localize(_NY) if idx.tz is None else idx.tz_convert(_NY)
    d.index = idx
    d["_day"] = idx.date
    d["_blk"] = ((idx.hour * 60 + idx.minute) >= 13*60 + 30).astype(int)
    d["_ts"]  = idx
    g = d.groupby(["_day", "_blk"], sort=True).agg(
        Open=("Open", "first"), High=("High", "max"), Low=("Low", "min"),
        Close=("Close", "last"), Volume=("Volume", "sum"), ts=("_ts", "first"))
    g = g.reset_index()
    out = g[["Open", "High", "Low", "Close", "Volume"]].copy()
    out.index = pd.DatetimeIndex(g["ts"])
    now = now_ny or datetime.now(ZoneInfo(_NY))
    last = g.iloc[-1]
    end_h, end_m = (13, 30) if last["_blk"] == 0 else (16, 0)
    end_dt = datetime(last["_day"].year, last["_day"].month, last["_day"].day,
                      end_h, end_m, tzinfo=ZoneInfo(_NY))
    forming = now < end_dt
    if forming and not INCLUDE_FORMING:
        out = out.iloc[:-1]
        forming = False
    out.attrs["forming"] = forming
    return out

def _scan_breakout(dfd, atr_d, lookback=20):
    """爆升前／突破：20 日高點（Donchian）突破與蓄勢（整理收斂）偵測，只看已收盤日線。"""
    n = len(dfd)
    if n < lookback + 10:
        return None
    hi = dfd["High"].values; lo = dfd["Low"].values
    cl = dfd["Close"].values; vol = dfd["Volume"].values
    fresh = None
    for k in (2, 1, 0):                         # 最近 3 根內，取最早一根有效突破
        j = n - 1 - k
        lvl = hi[j-lookback:j].max()
        vma = vol[j-lookback:j].mean()
        rv  = vol[j] / vma if vma > 0 else float("nan")
        if cl[j] > lvl and rv >= 1.5 and cl[-1] >= lvl - 0.5 * atr_d:
            fresh = {"level": float(lvl), "rvol": float(rv), "days_ago": k,
                     "date": dfd.index[j].strftime("%Y-%m-%d")}
            break
    res    = float(hi[-lookback:].max())
    near   = (res - cl[-1] <= 1.0 * atr_d) and cl[-1] <= res
    rng8   = float(hi[-8:].max() - lo[-8:].min())
    tight  = rng8 <= 2.5 * atr_d
    hl     = bool(lo[-4:].min() >= lo[-8:-4].min())
    v_done = vol[:-1] if dfd.attrs.get("forming") else vol
    dry    = bool(v_done[-5:].mean() <= 0.85 * v_done[-20:].mean())
    return {"fresh": fresh, "res": res, "near": bool(near), "tight": bool(tight),
            "higher_lows": hl, "vol_dry": dry, "rng8_atr": rng8 / atr_d,
            "base_low": float(lo[-8:].min()),
            "coil": bool(near and tight and (hl or dry))}

def _targets_above(ref, cands, atr_d):
    """從斐波那契候選價挑出高於 ref 的兩個目標；不足時以 ATR 倍數補。"""
    ups = sorted(set(round(c, 4) for c in cands if c is not None and c > ref + 0.5 * atr_d))
    src = "斐波那契"
    if len(ups) >= 2:
        return ups[0], ups[1], src
    if len(ups) == 1:
        return ups[0], ref + 3.5 * atr_d, "斐波那契+ATR"
    return ref + 2.0 * atr_d, ref + 3.5 * atr_d, "ATR"

def _rr(entry, stop, tgt):
    risk = entry - stop
    return (tgt - entry) / risk if (risk > 0 and tgt is not None) else None

SETUP_PRIO = {"✅": 1, "🚀": 2, "🟡": 3, "👀": 4, "🎯": 5, "⏳回": 6, "⏳等": 7,
              "⚠️": 8, "⛔": 9, "❌": 10, "—": 11}

def calc_fib_setup(dfw, dfd, df4, reversal_atr=2.5, min_leg_atr=4.0, loose=False):
    """
    斐波那契買點掃描（週線定方向｜日線找位置｜4H 確認）。
    回傳 dict：status / prio / grade / weekly / A / B / levels / zone / checks / plan / breakout …

    loose=False（預設）＝原規則，行為完全不變。
    loose=True（寬鬆模式，只放寬第三步「4H 確認」，週線／日線規則不變）：
      ① 第③項由「收盤站上 4H EMA20」改為「站上 4H EMA8」（EMA20≈10 個交易日，剛轉折時幾乎不可能站上）
      ② 深回調區（61.8%～78.6%）由「4/4」改為「轉強 K 線＋前期支撐＋另一項」（至少 3/4 且含這兩項）
      ③ 確認有效期放寬到最近 3 根 4H：只要其中一根達標、且現價仍在該根低點之上
    """
    out = {"status": "— 資料不足", "prio": 11, "grade": None, "weekly": None,
           "A": None, "B": None, "levels": None, "checks": None, "plan": None,
           "breakout": None, "notes": [], "loose": bool(loose)}

    def _confirmed(chk, deep):
        """4H 是否達「入場確認」：轉強 K 線必須成立；主區 ≥3/4；深區嚴格版 4/4，寬鬆版＝≥3/4 且含前期支撐。"""
        if not chk["candle"]["ok"]:
            return False
        n = sum(1 for v in chk.values() if v["ok"])
        if deep:
            return (n >= 3 and chk["support"]["ok"]) if loose else n == 4
        return n >= 3
    if dfd is None or len(dfd) < 60:
        return out

    atr_d = float(atr_series(dfd).iloc[-1]); out["atr_d"] = atr_d
    wk = weekly_context(dfw); out["weekly"] = wk
    w_label = wk["label"] if wk else None
    has4 = df4 is not None and len(df4) >= 25
    px = float(df4["Close"].iloc[-1]) if has4 else float(dfd["Close"].iloc[-1])
    src_df = df4 if has4 else dfd
    out["px"] = px; out["px_src"] = ("4H" if has4 else "日線") + ("未收盤" if src_df.attrs.get("forming") else "已收盤")
    out["ema20_d"] = float(dfd["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
    out["ema50_d"] = float(dfd["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
    out["pivots_d"] = _pivot_clusters(dfd)

    def done(status, prio, **kw):
        out["status"], out["prio"] = status, prio; out.update(kw); return out

    piv, tail = zigzag_pivots(dfd, reversal_atr)
    leg = pick_up_leg(piv, tail, atr_d, min_leg_atr)
    bo  = _scan_breakout(dfd, atr_d); out["breakout"] = bo
    if wk is None:
        out["notes"].append("週線資料不足，無法判斷大方向")
    if leg is None:
        return done("— 無有效波段", 11,
                    notes=out["notes"] + [f"近期無 ≥{min_leg_atr:g}×ATR 的主要上升波段"])

    A, B = leg["A"], leg["B"]
    a, b = A["price"], B["price"]; rng = b - a
    levels = {r: b - rng * r for r in (0.236, 0.382, 0.5, 0.618, 0.786)}
    ext    = {1.272: a + 1.272 * rng, 1.618: a + 1.618 * rng}
    ds = lambda p: dfd.index[p["i"]].strftime("%Y-%m-%d")
    out.update({"A": {"price": a, "date": ds(A)}, "B": {"price": b, "date": ds(B),
                "confirmed": leg["b_confirmed"]},
                "levels": levels, "ext": ext, "leg_atr": rng / atr_d,
                "zone": (levels[0.618], levels[0.382]),
                "golden": (levels[0.618], levels[0.5])})
    ret = (b - px) / rng; out["ret"] = ret
    out["in_zone"] = (0.382 - 0.03) <= ret <= (0.786 + 0.03)      # 價格是否已進入回調區（含深回調區）

    # 回調低點（B 之後的日線低點 + 之後新增的 4H 低點）
    after = dfd["Low"].iloc[B["i"] + 1:]
    pb_low = float(after.min()) if len(after) else px
    if has4:
        last_d = dfd.index[-1].date()
        m = [t.date() > last_d for t in df4.index]
        if any(m):
            pb_low = min(pb_low, float(df4["Low"][m].min()))
    out["pb_low"] = pb_low
    closes_after = dfd["Close"].iloc[B["i"] + 1:]
    closed_below = bool((px < a) or (len(closes_after) and float(closes_after.min()) < a))
    broken = closed_below or pb_low < a          # 盤中最低價跌穿 A 也算失效
    out["broken"] = broken

    # 回調量能：回調段平均量 ÷ 上升段平均量（<1 為健康的量縮回調）
    up_vol = dfd["Volume"].iloc[A["i"]:B["i"] + 1].mean()
    v_done = dfd["Volume"].iloc[:-1] if dfd.attrs.get("forming") else dfd["Volume"]
    pb_vol = v_done.iloc[B["i"] + 1:].mean() if len(after) else float("nan")
    out["pb_vol_ratio"] = float(pb_vol / up_vol) if up_vol and not np.isnan(pb_vol) else None

    # ── 規則 C：4H 確認（4 項）─────────────────────────────
    checks = None
    trig_age = 1                                    # 確認訊號出現在幾根 4H 前（1＝最新一根）
    if has4:
        zlo, zhi = levels[0.786] - 0.5 * atr_d, levels[0.382] + 0.5 * atr_d
        sr = [l for l in calc_sr_levels(dfd) if l["kind"] == "支撐"]
        hold = [l for l in sr if zlo <= l["price"] <= zhi and pb_low >= l["price"] - 0.5 * atr_d
                and px >= l["price"]]
        sup_ok = bool(hold)
        s_txt = (f"日線支撐 {hold[0]['price']:.2f}（觸及 {hold[0]['touches']} 次）守住"
                 if hold else "回調區內無已守住的前期支撐")
        ema_n   = 8 if loose else 20
        ema_key = "ema8" if loose else "ema20"

        def eval4(sub):
            """以 sub 的最後一根當「觸發根」計算 4 項確認（sub＝df4 截到該根為止）。"""
            last, prev = sub.iloc[-1], sub.iloc[-2]
            rng4 = float(last["High"] - last["Low"])
            body_up = last["Close"] > last["Open"]
            lw = float(min(last["Open"], last["Close"]) - last["Low"])
            brk   = last["Close"] > prev["High"]
            engulf = (prev["Close"] < prev["Open"] and last["Close"] > prev["Open"]
                      and last["Open"] <= prev["Close"])
            hammer = rng4 > 0 and lw >= 0.5 * rng4 and last["Close"] >= last["Low"] + 0.6 * rng4
            candle = bool(body_up and (brk or engulf or hammer))
            c_txt = ("收陽並突破前根高點" if (body_up and brk) else
                     "陽包陰" if (body_up and engulf) else
                     "長下影錘子線" if (body_up and hammer) else "未出現轉強 K 線")
            blk = (sub.index.hour * 60 + sub.index.minute) >= 13*60 + 30
            same = sub["Volume"][blk == blk[-1]].iloc[:-1].tail(10).mean()
            vr = float(last["Volume"] / same) if same and same > 0 else None
            vol_ok = bool(body_up and vr is not None and vr >= 1.2)
            ema4 = sub["Close"].ewm(span=ema_n, adjust=False).mean().iloc[-1]
            ema_ok = bool(last["Close"] > ema4)
            return {
                "candle":  {"ok": candle,  "text": c_txt},
                "volume":  {"ok": vol_ok,  "text": (f"同類 4H 均量 {vr:.2f}×" if vr is not None else "量能資料不足")
                                                    + ("（收陽放量）" if vol_ok else "（未達 1.2× 或非陽線）")},
                ema_key:   {"ok": ema_ok,  "text": f"4H 收 {last['Close']:.2f} {'>' if ema_ok else '≤'} EMA{ema_n} {ema4:.2f}"},
                "support": {"ok": sup_ok,  "text": s_txt},
            }

        checks = eval4(df4)
        if loose:                                   # ③ 最近 3 根 4H 內有達標即可（現價須守在該根低點之上）
            deep_now = (0.618 + 0.03) < ret <= (0.786 + 0.03)
            if not _confirmed(checks, deep_now):
                for k in (2, 3):
                    sub = df4.iloc[:len(df4) - k + 1]
                    if len(sub) < 25:
                        break
                    c_k = eval4(sub)
                    if _confirmed(c_k, deep_now) and float(df4["Close"].iloc[-1]) >= float(sub["Low"].iloc[-1]):
                        checks, trig_age = c_k, k
                        break
        out["checks"] = checks
        out["n_ok"] = sum(1 for v in checks.values() if v["ok"])
        out["bar4_time"] = df4.index[-trig_age].strftime("%m-%d %H:%M")
        out["confirm_age"] = trig_age
    eps = 0.03
    n_ok = out.get("n_ok", 0)

    def plan_pullback():
        entry = px; stop = pb_low - 0.5 * atr_d
        t1, t2, src = b, ext[1.272], "斐波那契"
        t3 = ext[1.618]
        return {"kind": "回調買入", "entry": entry, "stop": stop, "t1": t1, "t2": t2, "t3": t3,
                "rr1": _rr(entry, stop, t1), "rr2": _rr(entry, stop, t2), "src": src}

    def plan_wait():
        entry = (levels[0.5] + levels[0.618]) / 2; stop = levels[0.786] - 0.5 * atr_d
        return {"kind": "等待回調（預估）", "entry": entry, "stop": stop, "t1": b, "t2": ext[1.272],
                "t3": ext[1.618], "rr1": _rr(entry, stop, b), "rr2": _rr(entry, stop, ext[1.272]),
                "src": "斐波那契"}

    def plan_break(entry, stop, ref):
        t1, t2, src = _targets_above(ref, [b, ext[1.272], ext[1.618], a + 2.0 * rng], atr_d)
        return {"kind": "突破買入", "entry": entry, "stop": stop, "t1": t1, "t2": t2, "t3": None,
                "rr1": _rr(entry, stop, t1), "rr2": _rr(entry, stop, t2), "src": src}

    weekly_ok  = (w_label == "上升")
    weekly_mid = (w_label == "盤整")

    # ── 狀態判定（規則 A 最優先）────────────────────────────
    if broken:
        how = "現價／收盤已跌破" if closed_below else f"盤中低點 {pb_low:.2f} 已跌穿"
        return done("❌ 跌破 A 點，波段失效", 10, notes=out["notes"] + [
            f"{how} A {a:.2f}，不使用此波段的斐波那契；等新波段形成再重畫"])
    if w_label == "走弱":
        out["plan"] = plan_wait()
        return done("⛔ 週線走弱，不買", 9, grade=None,
                    notes=out["notes"] + ["規則 A：週線走弱，日線即使到 61.8% 也不判買入"])

    if wk is None:                                  # 沒有週線就不能判斷大方向（規則 A 無法執行）
        out["plan"] = plan_wait()
        return done("— 週線資料不足，無法判斷大方向", 11,
                    notes=out["notes"] + ["規則 A 需要至少 30 根週線"])

    grade = "A" if weekly_ok else ("B" if weekly_mid else None)
    out["grade"] = grade
    wk_tag = "" if weekly_ok else "（週線盤整，輕倉）"

    # 突破（20 日新高 + 放量）
    if bo and bo["fresh"]:
        f = bo["fresh"]
        out["plan"] = plan_break(px, f["level"] - 0.5 * atr_d, px)
        st_txt = ("🚀 突破成立" if weekly_ok else "🟡 突破成立，週線盤整（輕倉）")
        return done(st_txt, 2 if weekly_ok else 3, notes=out["notes"] + [
            f"{f['date']} 收盤突破前 20 日高 {f['level']:.2f}，RVOL {f['rvol']:.2f}×"])

    if ret < 0:                                     # 現價在 B 之上
        out["plan"] = plan_break(b + 0.1 * atr_d, b - 1.0 * atr_d, b + 0.1 * atr_d)
        out["plan"]["kind"] = "回測 B 買入（預估）"
        return done("⏳ 已突破 B，等回測", 6, notes=out["notes"] + ["現價高於波段高點 B，追高風險大，等回測 B 附近"])

    if ret < 0.382 - eps:                           # 淺回調，尚未進目標區
        if bo and bo["coil"]:
            entry = bo["res"] + 0.1 * atr_d; stop = bo["base_low"] - 0.3 * atr_d
            out["plan"] = plan_break(entry, stop, entry)
            st_txt = "🎯 蓄勢待突破" if weekly_ok else "🟡 蓄勢待突破，週線盤整（輕倉）"
            return done(st_txt, 5 if weekly_ok else 3, notes=out["notes"] + [
                f"近 8 日區間僅 {bo['rng8_atr']:.1f}×ATR，貼近 20 日高 {bo['res']:.2f}；"
                f"突破 {entry:.2f} 才進場"])
        out["plan"] = plan_wait()
        return done("⏳ 等待回調", 7, notes=out["notes"] + [
            f"目標區 {levels[0.618]:.2f}～{levels[0.382]:.2f}（38.2%～61.8%）"])

    in_main = ret <= 0.618 + eps
    in_deep = (not in_main) and ret <= 0.786 + eps
    if not (in_main or in_deep):
        return done("⚠️ 回調過深（>78.6%）", 8, notes=out["notes"] + ["回調超過 78.6%，波段偏弱，不追"])

    out["plan"] = plan_pullback()
    pending = "回調買入預案（未確認，暫不進場）"
    if checks is None:
        out["plan"]["kind"] = pending
        return done("👀 到位待確認（缺 4H 資料）", 4, notes=out["notes"])
    need_all = in_deep
    confirmed = _confirmed(checks, in_deep)         # 嚴格版＝原規則：candle 必過，深區 4/4、主區 ≥3/4
    missing = [k for k, v in checks.items() if not v["ok"]]
    name = {"candle": "轉強K線", "volume": "放量", "ema20": "站上EMA20", "ema8": "站上EMA8",
            "support": "前期支撐"}
    zone_txt = "深回調區 61.8%～78.6%" if in_deep else "回調區 38.2%～61.8%"
    if confirmed:
        st_txt = "✅ 入場確認" if weekly_ok else "🟡 到位且確認，週線盤整（輕倉）"
        extra = []
        if loose:
            st_txt += "（寬鬆模式）"
            if trig_age > 1:
                extra.append(f"寬鬆模式：轉強訊號出自 {trig_age - 1} 根 4H 之前（{out['bar4_time']}），"
                             "現價仍在該根低點之上，跌破即視為失效")
        return done(st_txt, 1 if weekly_ok else 3, notes=out["notes"] + extra + [
            f"價格在{zone_txt}，4H 確認 {n_ok}/4"])
    out["plan"]["kind"] = pending
    deep_hint = ("（深回調需 轉強K線＋前期支撐＋另一項）" if loose else "（深回調需 4/4）") if need_all else ""
    return done("👀 到位待確認" + deep_hint, 4, notes=out["notes"] + [
        f"價格在{zone_txt}，4H 確認 {n_ok}/4，缺：" + "、".join(name[k] for k in missing)])

def fetch_setup_data(symbol):
    """週線（2y）＋日線（1y）＋ 4H（由 1h 合成）；週/日線已排除形成中的最後一根。"""
    dfw = drop_forming_bar(fetch_data(symbol, TIMEFRAME_MAP["1w"]["period"], "1wk"), "1wk")
    dfd = drop_forming_bar(fetch_data(symbol, "1y", "1d"), "1d")
    d1h = fetch_data(symbol, TIMEFRAME_MAP["1h"]["period"], "1h")
    dfd = dfd.copy()
    dfd.attrs["forming"] = bool(len(dfd)) and is_bar_forming(dfd.index[-1], "1d")
    return dfw, dfd, build_4h(d1h)

def scan_fib_setup(symbol, reversal_atr=2.5, min_leg_atr=4.0, loose=False):
    dfw, dfd, df4 = fetch_setup_data(symbol)
    return calc_fib_setup(dfw, dfd, df4, reversal_atr, min_leg_atr, loose=loose)


# ── v2.14 買點掃描：顯示輔助（純函數）────────────────────────────
_STRUCT_TXT = {"HH_HL": "高點與低點同步抬高（HH+HL）", "LH_LL": "高點與低點同步下移（LH+LL）",
               "mixed": "高低點結構不明確"}

def setup_color(prio):
    return {1: "#2e7d4f", 2: "#2e7d4f", 3: "#c27a00", 4: "#c27a00", 5: "#2f6fb0",
            6: "#6b6b6b", 7: "#6b6b6b", 8: "#b8651b", 9: "#c0392b", 10: "#c0392b"}.get(prio, "#6b6b6b")

def _f2(v):
    return "—" if v is None else f"{v:.2f}"

def setup_score_text(wk):
    """分數含結構加減分時寫出算式，避免「4 個 ✓ 卻只有 3 分」看起來像錯誤。"""
    n = sum(1 for ok, _ in wk["checks"] if ok)
    if wk["structure"] == "HH_HL":
        return f"{wk['score']}分＝{n}項通過+1高低點抬高"
    if wk["structure"] == "LH_LL":
        return f"{wk['score']}分＝{n}項通過−1高低點下移"
    return f"{wk['score']}分"

def setup_weekly_text(wk):
    if not wk:
        return "週線資料不足"
    ok = "、".join(t for o, t in wk["checks"] if o) or "無"
    bad = "、".join(t for o, t in wk["checks"] if not o)
    s = (f"{wk['label']}（{setup_score_text(wk)}｜結構：{_STRUCT_TXT.get(wk['structure'], wk['structure'])}"
         f"〔{wk.get('struct_src', '')}〕）｜通過：{ok}")
    if bad:
        s += f"｜未通過：{bad}"
    return s

def setup_weekly_brief(wk):
    if not wk:
        return "資料不足"
    marks = " ".join(("✓" if ok else "✗") + t for ok, t in wk["checks"])
    st_mk = {"HH_HL": "✓高低點抬高", "LH_LL": "✗高低點下移", "mixed": "－結構不明"}[wk["structure"]]
    return f"{wk['label']}（{setup_score_text(wk)}：{marks} {st_mk}）"

def setup_checks_text(checks):
    if not checks:
        return None
    name = {"candle": "轉強K線", "volume": "成交量", "ema20": "站上4H EMA20", "ema8": "站上4H EMA8",
            "support": "前期支撐"}
    return [(("✓" if v["ok"] else "✗"), name[k], v["text"]) for k, v in checks.items()]

def setup_zone_note(s):
    """4H 確認旁的提示：分清「失效／尚未回到／已跌穿」回調區。"""
    if s.get("broken"):
        return "波段已失效，僅供紀錄"
    if s.get("in_zone", True):
        return ""
    if s["ret"] < 0.382:
        return "價格尚未回調到回調區，僅供參考"
    return "價格已跌穿回調區（回撤超過 78.6%），僅供參考"

def setup_plan_text(plan):
    if not plan:
        return None
    rr = lambda x: "—" if x is None else f"{x:.2f}"
    t3 = f"｜T3 {plan['t3']:.2f}" if plan.get("t3") else ""
    low = "｜⚠️ R:R<2，風險報酬偏低" if (plan.get("rr1") is not None and plan["rr1"] < 2) else ""
    return (f"{plan['kind']}：進場 {plan['entry']:.2f}｜止損 {plan['stop']:.2f}｜"
            f"T1 {plan['t1']:.2f}｜T2 {plan['t2']:.2f}{t3}｜R:R {rr(plan.get('rr1'))} / {rr(plan.get('rr2'))}"
            f"（目標來源：{plan.get('src', '—')}）{low}")

def setup_card_html(symbol, s):
    col = setup_color(s["prio"])
    L = [f"<b>① 週線定方向</b>　{setup_weekly_text(s.get('weekly'))}"]
    if s.get("A"):
        zl, zh = s["zone"]; gl, gh = s["golden"]
        bconf = "" if s["B"].get("confirmed") else "（進行中）"
        L.append(f"<b>② 日線找位置</b>　A {s['A']['price']:.2f}（{s['A']['date']}）→ "
                 f"B {s['B']['price']:.2f}（{s['B']['date']}）{bconf}｜幅度 {s['leg_atr']:.0f}×ATR"
                 f"｜現價 {s['px']:.2f}（{s['px_src']}）已回撤 <b>{s['ret']*100:.1f}%</b>")
        L.append(f"　　回調區 38.2%–61.8%：<b>{zl:.2f} ～ {zh:.2f}</b>｜核心 50%–61.8%：{gl:.2f} ～ {gh:.2f}"
                 f"｜78.6% = {s['levels'][0.786]:.2f}｜跌破 A {s['A']['price']:.2f} 波段失效")
        if s.get("pb_vol_ratio") is not None:
            L.append(f"　　回調量能 {s['pb_vol_ratio']:.2f}×（相對上升段；<1 為量縮的健康回調）"
                     f"｜日線 EMA20 {s['ema20_d']:.2f}／EMA50 {s['ema50_d']:.2f}")
    rows = setup_checks_text(s.get("checks"))
    if rows:
        L.append(f"<b>③ 4H 確認</b>（{s.get('bar4_time', '')}｜{s.get('n_ok', 0)}/4）"
                 + (f"　<span style='color:#999'>{setup_zone_note(s)}</span>" if setup_zone_note(s) else ""))
        for mk, nm, tx in rows:
            c = "#2e7d4f" if mk == "✓" else "#c0392b"
            L.append(f"　　<span style='color:{c};font-weight:700'>{mk}</span> {nm}：{tx}")
    elif s.get("A"):
        L.append("<b>③ 4H 確認</b>　4H 資料不足")
    bo = s.get("breakout")
    if bo:
        flag = []
        flag.append(f"貼近20日高 {bo['res']:.2f}" if bo["near"] else "未貼近20日高")
        flag.append(f"近8日區間 {bo['rng8_atr']:.1f}×ATR{'（收斂）' if bo['tight'] else ''}")
        if bo["higher_lows"]: flag.append("低點抬高")
        if bo["vol_dry"]:     flag.append("量縮")
        L.append("<b>爆升前</b>　" + "｜".join(flag))
    pt = setup_plan_text(s.get("plan"))
    if pt:
        L.append(f"<b>計畫</b>　{pt}")
    for n in s.get("notes", []):
        L.append(f"<span style='color:#888'>· {n}</span>")
    return (f'<div class="metric-card" style="margin-top:8px">'
            f'<div class="label">🎯 斐波那契買點｜{symbol}｜週線定方向 → 日線找位置 → 4H 確認入場</div>'
            f'<div style="font-size:19px;font-weight:700;color:{col};margin:4px 0 6px">{s["status"]}</div>'
            f'<div class="sub" style="line-height:1.85;font-family:\'IBM Plex Mono\',monospace">'
            + "<br>".join(L) + '</div></div>')

# ══════════════════════════════════════════════════════════════
# v3.4 斐波那契圖解：把買點掃描的數字畫成「位置條 + 價格階梯圖」（顯示在瀑布傳導鏈上方）
# ══════════════════════════════════════════════════════════════
_FIB_ZONES = [   # (起, 終, 底色, 區名)
    (0.0,   0.382, "#e8e3da", "偏淺"),
    (0.382, 0.5,   "#cfe5d6", "回調區"),
    (0.5,   0.618, "#e9c46a", "黃金區"),
    (0.618, 0.786, "#f0b27a", "深回調"),
    (0.786, 1.0,   "#e6a6a0", "過深"),
]

def fib_zone_text(s):
    """一句白話：現價在回調的哪個位置、該怎麼理解。"""
    ret = s.get("ret")
    if ret is None:
        return ""
    if s.get("broken"):
        return "已跌破 A 點，這個波段失效，下方的斐波那契位置不再適用，等新波段形成。"
    if ret < 0:
        return "價格已高於波段高點 B，追高風險大，等回測 B 附近再看。"
    if ret < 0.382:
        return "回調偏淺，還沒到 38.2% 的買點區。"
    if ret <= 0.5:
        return "已進入回調區（38.2%–50%），留意 4H 是否出現轉強確認。"
    if ret <= 0.618:
        return "已進入黃金回調區（50%–61.8%），是最常見的買點區，等 4H 確認。"
    if ret <= 0.786:
        return "在深回調區（61.8%–78.6%），波段偏弱，需 4H 四項全過才算確認。"
    return "回調過深（超過 78.6%），波段偏弱，不追。"

def fib_strip_html(s):
    """橫條：左＝波段高點 B（0%），右＝起漲點 A（100%）；▼ 標出現價回調了多少。"""
    ret = float(s["ret"])
    p = min(max(ret, 0.0), 1.0) * 100
    p = min(max(p, 0.8), 99.2)                  # ▼ 不要貼到條外
    lab_x = min(max(p, 9), 91)
    if ret < 0:
        tag = f"現價高於 B（{ret*100:+.1f}%）"
    elif ret > 1:
        tag = f"現價低於 A（回撤 {ret*100:.0f}%）"
    else:
        tag = f"現價 {s['px']:.2f}｜已回調 {ret*100:.1f}%"
    segs = "".join(
        f'<div style="width:{(e - b0) * 100:.2f}%;background:{c};text-align:center;font-size:11px;'
        f'line-height:24px;color:#4a4a4a;white-space:nowrap;overflow:hidden">{n}</div>'
        for b0, e, c, n in _FIB_ZONES)
    lv = s.get("levels") or {}
    ticks = ""
    for r, name in [(0.0, "0%"), (0.382, "38.2%"), (0.5, "50%"), (0.618, "61.8%"), (0.786, "78.6%"), (1.0, "100%")]:
        price = s["B"]["price"] if r == 0 else (s["A"]["price"] if r == 1 else lv.get(r))
        ptxt = "" if price is None else f"<br><span style='color:#999'>{price:.2f}</span>"
        shift, al = ("0", "left") if r == 0 else (("-100%", "right") if r == 1 else ("-50%", "center"))
        ticks += (f'<div style="position:absolute;left:{r*100:.1f}%;transform:translateX({shift});text-align:{al};'
                  f'font-size:11px;line-height:1.35;color:#555;top:0">{name}{ptxt}</div>')
    return (
        '<div style="font-family:IBM Plex Mono,monospace;margin:6px 0 2px">'
        '<div style="display:flex;justify-content:space-between;font-size:11px;color:#888;margin-bottom:2px">'
        '<span>← 波段高點 B（剛起跌）</span><span>起漲點 A（跌破＝失效）→</span></div>'
        '<div style="position:relative;padding-top:24px">'
        f'<div style="position:absolute;top:0;left:{lab_x:.1f}%;transform:translateX(-50%);white-space:nowrap;'
        'font-size:12px;font-weight:700;color:#b35a00;background:#fff3e0;border:1px solid #e0a35a;'
        f'border-radius:5px;padding:1px 8px">{tag}</div>'
        f'<div style="position:absolute;top:15px;left:{p:.1f}%;transform:translateX(-50%);color:#b35a00;'
        'font-size:13px;line-height:10px">▼</div>'
        f'<div style="display:flex;border-radius:5px;overflow:hidden;border:1px solid #d4cfc6">{segs}</div>'
        f'<div style="position:relative;height:36px;margin-top:3px">{ticks}</div></div></div>')

def build_fib_chart(symbol, s):
    """日線 K 線 + 斐波那契階梯（色帶＝回調區）+ A/B 點 + 現價 + 進場／止損／目標。"""
    dfd = drop_forming_bar(fetch_data(symbol, "1y", "1d"), "1d")
    if dfd is None or dfd.empty:
        return None
    a, b = float(s["A"]["price"]), float(s["B"]["price"])
    rng = b - a
    lv, ext, plan = s["levels"], s.get("ext") or {}, s.get("plan")
    dates = list(dfd.index.strftime("%Y-%m-%d"))
    pos = dates.index(s["A"]["date"]) if s["A"]["date"] in dates else max(len(dfd) - 60, 8)
    d = dfd.iloc[max(pos - 8, 0):]
    x = list(d.index.strftime("%Y-%m-%d"))
    px = float(s["px"])

    fig = go.Figure()
    # 回調色帶（先畫，墊在 K 線底下）
    for r0, r1, col, alpha in [(0.382, 0.5, "61,139,94", 0.12), (0.5, 0.618, "233,196,106", 0.42),
                               (0.618, 0.786, "224,130,100", 0.20)]:
        fig.add_hrect(y0=lv[r1], y1=lv[r0], fillcolor=f"rgba({col},{alpha})", line_width=0, layer="below")
    fig.add_trace(go.Candlestick(x=x, open=d["Open"], high=d["High"], low=d["Low"], close=d["Close"],
                                 increasing_line_color="#3d8b5e", decreasing_line_color="#c0392b",
                                 showlegend=False, name=symbol))

    shown = []        # (價格, 標籤, 線色, 線型, 線寬)
    shown.append((b, "0%  波段高點 B", "#1b3a5c", "solid", 1.4))
    for r in (0.236, 0.382, 0.5, 0.618, 0.786):
        key = r in (0.382, 0.5, 0.618, 0.786)
        shown.append((lv[r], f"{r*100:.1f}%" + ("  黃金" if r in (0.5, 0.618) else ""),
                      "#7a8ca5" if key else "#b9c2cf", "solid" if key else "dot", 1.1 if key else 0.8))
    shown.append((a, "100%  起漲點 A（跌破失效）", "#c0392b", "solid", 1.4))
    if 1.272 in ext:
        shown.append((ext[1.272], "127.2%  延伸目標", "#3d8b5e", "dot", 1.1))

    def tag(price):
        for i, (p, lab, c, ds, w) in enumerate(shown):
            if abs(p - price) / max(abs(price), 1e-9) < 0.002:
                return i
        return None

    tags = {}
    if plan:
        for k, nm in (("t1", "T1"), ("t2", "T2")):
            t = plan.get(k)
            if t:
                i = tag(t)
                if i is None:
                    shown.append((t, f"{nm} 目標", "#3d8b5e", "dot", 1.1))
                else:
                    tags.setdefault(i, []).append(nm)
    for i, (p, lab, c, ds, w) in enumerate(shown):
        fig.add_hline(y=p, line=dict(color=c, width=w, dash=ds), layer="below")
        extra = ("（" + "、".join(tags[i]) + "）") if i in tags else ""
        fig.add_annotation(xref="paper", x=1.005, y=p, yref="y", xanchor="left", yanchor="middle",
                           showarrow=False, text=f"{lab}{extra}  {p:.2f}", font=dict(size=10, color=c))

    # A→B 波段、A/B 標記
    xa = s["A"]["date"] if s["A"]["date"] in x else None
    xb = s["B"]["date"] if s["B"]["date"] in x else None
    if xa and xb:
        fig.add_trace(go.Scatter(x=[xa, xb], y=[a, b], mode="lines", showlegend=False, hoverinfo="skip",
                                 line=dict(color="#1b3a5c", width=1.6, dash="dash")))
        fig.add_trace(go.Scatter(x=[xa, xb], y=[a, b], mode="markers+text", showlegend=False, hoverinfo="skip",
                                 text=["A 起漲", "B 波段高"], textposition=["bottom center", "top center"],
                                 textfont=dict(size=11, color="#1b3a5c"),
                                 marker=dict(size=10, color="#1b3a5c", symbol=["triangle-up", "triangle-down"])))

    # 現價
    same_entry = bool(plan) and abs(plan["entry"] - px) / px < 0.002
    fig.add_hline(y=px, line=dict(color="#e07b00", width=1.2, dash="dash"), layer="above")
    fig.add_annotation(xref="paper", x=0.005, y=px, yref="y", xanchor="left", yanchor="bottom", showarrow=False,
                       text=f"現價 {px:.2f}｜回調 {s['ret']*100:.1f}%" + ("（計畫進場價）" if same_entry else ""),
                       font=dict(size=11, color="#b35a00"), bgcolor="rgba(255,243,224,0.9)",
                       bordercolor="#e0a35a", borderwidth=1, borderpad=2)
    fig.add_trace(go.Scatter(x=[x[-1]], y=[px], mode="markers", showlegend=False, hoverinfo="skip",
                             marker=dict(size=11, color="#e07b00", symbol="diamond", line=dict(color="#fff", width=1))))
    # 計畫：進場（與現價不同才畫）／止損
    if plan:
        if not same_entry:
            fig.add_hline(y=plan["entry"], line=dict(color="#1b7fd9", width=1.2, dash="dash"))
            fig.add_annotation(xref="paper", x=0.005, y=plan["entry"], yref="y", xanchor="left", yanchor="bottom",
                               showarrow=False, text=f"預計進場 {plan['entry']:.2f}", font=dict(size=11, color="#1b7fd9"),
                               bgcolor="rgba(255,255,255,0.85)", borderpad=2)
        fig.add_hline(y=plan["stop"], line=dict(color="#c0392b", width=1.2, dash="dash"))
        fig.add_annotation(xref="paper", x=0.005, y=plan["stop"], yref="y", xanchor="left", yanchor="top",
                           showarrow=False, text=f"止損 {plan['stop']:.2f}", font=dict(size=11, color="#c0392b"),
                           bgcolor="rgba(255,255,255,0.85)", borderpad=2)

    ys = [float(d["Low"].min()), float(d["High"].max()), a, b, px]
    if 1.272 in ext: ys.append(ext[1.272])
    if plan: ys += [plan["stop"], plan["entry"]] + [plan[k] for k in ("t1", "t2") if plan.get(k)]
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.05
    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0", height=420,
        font=dict(family="IBM Plex Mono, Noto Sans TC", color="#2c2c2c", size=11),
        margin=dict(l=10, r=200, t=10, b=10), xaxis_rangeslider_visible=False,
        xaxis=dict(type="category", nticks=8, tickangle=0, gridcolor="#e8e3da"),
        yaxis=dict(range=[lo - pad, hi + pad], gridcolor="#eee8dc", side="left"))
    return fig

def render_fib_visual(symbol, s):
    if not s or not s.get("A") or not s.get("levels") or s.get("ret") is None:
        st.caption(f"📐 {symbol} 斐波那契圖解：{(s or {}).get('status', '—')}（目前沒有有效的上升波段可畫）")
        return
    with st.expander(f"📐 {symbol} 斐波那契圖解：現價在回調的哪個位置", expanded=True):
        st.markdown(fib_strip_html(s), unsafe_allow_html=True)
        try:
            fig = build_fib_chart(symbol, s)
        except Exception as e:
            fig = None
            st.caption(f"圖表繪製失敗：{type(e).__name__}: {str(e)[:80]}")
        if fig is not None:
            st.plotly_chart(fig, use_container_width=True, key=f"fib_chart_{symbol}")
        L = [f"**怎麼看**：{fib_zone_text(s)}"]
        p = s.get("plan")
        if p and p.get("entry") and p.get("stop"):
            risk = (p["entry"] - p["stop"]) / p["entry"] * 100
            t1 = f"｜T1 {p['t1']:.2f}（{(p['t1'] / p['entry'] - 1) * 100:+.1f}%）" if p.get("t1") else ""
            rr = f"｜R:R {p['rr1']:.2f}" if p.get("rr1") is not None else ""
            L.append(f"**計畫**（{p['kind']}）：進場 {p['entry']:.2f}｜止損 {p['stop']:.2f}（約 -{risk:.1f}%）{t1}{rr}")
        st.markdown("  \n".join(L))
        st.caption("色帶：金色＝黃金回調區 50%–61.8%、綠＝38.2%–50%、橘＝深回調 61.8%–78.6%｜"
                   "橫線＝斐波那契回撤位｜橘色虛線＝現價｜紅色虛線＝止損｜A→B 為判定的上升波段")

def setup_tg_lines(s):
    if not s or s["prio"] == 11 and not s.get("A"):
        return []
    L = ["\n【斐波那契買點】" + s["status"]]
    wk = s.get("weekly")
    if wk:
        L.append(f"  週線 {setup_weekly_brief(wk)}")
    if s.get("broken"):           # 失效波段：只交代原因，不列回調區、4H 確認與計畫
        L.append(f"  原波段 A {s['A']['price']:.2f} → B {s['B']['price']:.2f}")
        L.append("  " + s["notes"][-1])
        return L
    if s.get("A"):
        zl, zh = s["zone"]
        L.append(f"  波段 A {s['A']['price']:.2f} → B {s['B']['price']:.2f}（{s['leg_atr']:.0f}×ATR）")
        L.append(f"  現價 {s['px']:.2f} 回撤 {s['ret']*100:.1f}%｜回調區 {zl:.2f}～{zh:.2f}")
    rows = setup_checks_text(s.get("checks"))
    if rows:
        L.append(f"  4H 確認 {s.get('n_ok', 0)}/4：" + " ".join(f"{m}{n}" for m, n, _ in rows)
                 + (f"（{setup_zone_note(s)}）" if setup_zone_note(s) else ""))
    pt = setup_plan_text(s.get("plan"))
    if pt:
        L.append("  " + pt)
    return L

def setup_prompt_lines(s):
    if not s:
        return []
    L = [f"- 斐波那契買點掃描（週線定方向｜日線找位置｜4H 確認）：{s['status']}"]
    L.append(f"  - 週線：{setup_weekly_text(s.get('weekly'))}")
    if s.get("A"):
        zl, zh = s["zone"]; gl, gh = s["golden"]
        lv = s["levels"]
        L.append(f"  - 日線波段（ZigZag，ATR 過濾）：A {s['A']['price']:.2f}（{s['A']['date']}）→ "
                 f"B {s['B']['price']:.2f}（{s['B']['date']}），幅度 {s['leg_atr']:.1f}×日線ATR（{s['atr_d']:.3f}）")
        L.append(f"  - 回撤位：23.6%={lv[0.236]:.2f}、38.2%={lv[0.382]:.2f}、50%={lv[0.5]:.2f}、"
                 f"61.8%={lv[0.618]:.2f}、78.6%={lv[0.786]:.2f}；延伸 127.2%={s['ext'][1.272]:.2f}、"
                 f"161.8%={s['ext'][1.618]:.2f}")
        L.append(f"  - 現價 {s['px']:.2f}（{s['px_src']}）已回撤 {s['ret']*100:.1f}%；回調區 {zl:.2f}～{zh:.2f}；"
                 f"回調低點 {s['pb_low']:.2f}")
        if s.get("pb_vol_ratio") is not None:
            L.append(f"  - 回調量能 {s['pb_vol_ratio']:.2f}×（相對上升段）；日線 EMA20 {s['ema20_d']:.2f}、EMA50 {s['ema50_d']:.2f}")
    rows = setup_checks_text(s.get("checks"))
    if rows:
        L.append(f"  - 4H 確認 {s.get('n_ok', 0)}/4（{s.get('bar4_time', '')}）：")
        for mk, nm, tx in rows:
            L.append(f"    - {mk} {nm}：{tx}")
    bo = s.get("breakout")
    if bo:
        L.append(f"  - 爆升前：20日高 {bo['res']:.2f}｜貼近={'是' if bo['near'] else '否'}｜近8日區間 "
                 f"{bo['rng8_atr']:.1f}×ATR｜收斂={'是' if bo['tight'] else '否'}｜低點抬高={'是' if bo['higher_lows'] else '否'}"
                 f"｜量縮={'是' if bo['vol_dry'] else '否'}｜蓄勢={'是' if bo['coil'] else '否'}"
                 + (f"｜突破成立：{bo['fresh']['date']} 收破 {bo['fresh']['level']:.2f}（RVOL {bo['fresh']['rvol']:.2f}×）"
                    if bo.get("fresh") else ""))
    pt = setup_plan_text(s.get("plan"))
    if pt:
        L.append(f"  - {pt}")
    for n in s.get("notes", []):
        L.append(f"  - 備註：{n}")
    return L

def setup_table_rows(results):
    """跨股票掃描表：依狀態優先序（✅ > 🚀 > 🟡 > 👀 > 🎯 > ⏳ …），同級以 R:R 高者優先。"""
    items = sorted(results.items(),
                   key=lambda kv: (kv[1]["prio"], -(((kv[1].get("plan") or {}).get("rr1")) or 0)))
    rows = []
    for i, (sym, s) in enumerate(items, 1):
        p = s.get("plan") or {}
        wk = s.get("weekly")
        rows.append({
            "排名": i, "代碼": sym, "狀態": s["status"],
            "週線": (f"{wk['label']}({wk['score']})" if wk else "—"),
            "波段 A→B": (f"{s['A']['price']:.2f}→{s['B']['price']:.2f}" if s.get("A") else "—"),
            "現價": _f2(s.get("px")),
            "回撤": (f"{s['ret']*100:.1f}%" if s.get("ret") is not None else "—"),
            "回調區(61.8–38.2%)": (f"{s['zone'][0]:.2f}～{s['zone'][1]:.2f}" if s.get("zone") else "—"),
            "4H確認": (f"{s['n_ok']}/4" if s.get("checks") else "—"),
            "進場": _f2(p.get("entry")), "止損": _f2(p.get("stop")),
            "T1": _f2(p.get("t1")), "T2": _f2(p.get("t2")),
            "R:R(T1)": ("—" if p.get("rr1") is None else f"{p['rr1']:.2f}"),
        })
    return rows


def calc_rolling_vwap(df, n=20):
    """
    滾動 VWAP（日線／週線用）。
    日線一根 K = 一天，用「當日錨定」會退化成該根自己的典型價
    （價格跟自己比恆等於零，毫無資訊量），故改用 n 根滾動的
    成交量加權均價，作為中期持倉成本錨。
    """
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    pv = (tp * df["Volume"]).rolling(n, min_periods=max(3, n//4)).sum()
    v  = df["Volume"].rolling(n, min_periods=max(3, n//4)).sum()
    return pv / v.replace(0, np.nan)

def predict_next3(hist):
    """
    D+1: 線性外推（延續當前動能斜率）
    D+2: 動能開始鈍化（斜率減半）
    D+3: 慣性衰減（大概率回落）
    """
    if len(hist) < 3:
        return 0.0, 0.0, 0.0
    v = hist.iloc[-3:].values
    slope = (v[-1] - v[0]) / 2
    d1 = v[-1] + slope
    d2 = d1 + slope * 0.5
    d3 = d2 - abs(slope) * 0.3
    return d1, d2, d3

def classify_status(hist, macd, signal):
    out = []
    # 反轉閾值用 Histogram 滾動標準差歸一化（取代固定 0.005，
    # 否則 TSLA 5m 級別的 Hist 永遠不會命中「接近反轉」）
    h_a = hist.to_numpy(dtype=float)
    m_a = macd.to_numpy(dtype=float)
    s_a = signal.to_numpy(dtype=float)
    sig_roll = hist.rolling(40, min_periods=5).std().to_numpy(dtype=float)
    for i in range(len(h_a)):
        h  = h_a[i]
        hp = h_a[i-1] if i > 0 else h
        m  = m_a[i]
        s  = s_a[i]
        mp = m_a[i-1] if i > 0 else m
        sp = s_a[i-1] if i > 0 else s
        sg = sig_roll[i]
        thr = max(0.005, 0.15 * sg) if not np.isnan(sg) else 0.005
        # v2.17：已發生的交叉優先判定；「接近交叉」必須看 Hist 的走向
        if   i>0 and hp<0 and h>=0:               st = "Histogram翻正"          # 金叉已成
        elif i>0 and hp>=0 and h<0:               st = "Histogram翻負"          # 死叉已成
        elif i>0 and abs(h) < thr and h<0 and h>hp:  st = "接近金叉"
        elif i>0 and abs(h) < thr and h>0 and h<hp:  st = "接近死叉"
        elif i>0 and m>s and mp<=sp:              st = "MACD金叉確認"
        elif h>0 and m>0:                          st = "強勢多頭"
        elif h>0 and i>0 and h>hp:                st = "多頭加速"
        elif h<0 and i>0 and h<hp:                st = "空頭動能強"
        elif h<0 and i>0 and abs(h)<abs(hp):      st = "空頭減弱" if h<=hp else "跌勢放緩"
        elif h<0:                                  st = "空頭動能強"
        else:                                      st = "多頭加速"
        out.append(st)
    return out

def get_trend(macd_val, hist_val, status):
    if macd_val>0 and hist_val>0:   return "強勢多頭"
    elif hist_val>0:                 return "多頭趨勢"
    elif hist_val<0 and macd_val<0: return "空頭趨勢"
    elif any(k in status for k in ["接近反轉","翻正","金叉","接近死叉"]): return "趨勢反轉中"
    else:                            return "震盪觀望"

def trend_pill(tr):
    m = {"強勢多頭":"bull","多頭趨勢":"bull","空頭趨勢":"bear","趨勢反轉中":"warn"}
    c = m.get(tr,"neu")
    i = {"bull":"▲","bear":"▼","warn":"◆","neu":"●"}[c]
    return f'<span class="pill-{c}">{i} {tr}</span>'

def badge_html(st):
    if "接近" in st:
        return f'<span class="badge badge-warn">◆ {st}</span>'
    if any(k in st for k in ["多頭","翻正","金叉","放緩"]):
        return f'<span class="badge badge-bull">▲ {st}</span>'
    elif any(k in st for k in ["空頭","動能強","翻負"]):
        return f'<span class="badge badge-bear">▼ {st}</span>'
    elif any(k in st for k in ["接近反轉","減弱"]):
        return f'<span class="badge badge-warn">◆ {st}</span>'
    return f'<span class="badge badge-neu">● {st}</span>'

def nd_badge(status):
    txt, typ = STATUS_NEXT_DAY.get(status, ("待觀察","neu"))
    i = {"bull":"▲","bear":"▼","warn":"◆","neu":"●"}.get(typ,"●")
    return f'<span class="badge badge-{typ}">{i} {txt}</span>'

def fmt(v, d=3):
    return f"{v:+.{d}f}"

def fmt_vol(v):
    """成交量縮寫：1.23B / 12.34M / 123.4K；缺值顯示 —。"""
    if v is None or pd.isna(v):
        return "—"
    a = abs(float(v))
    if a >= 1e9: return f"{a/1e9:.2f}B"
    if a >= 1e6: return f"{a/1e6:.2f}M"
    if a >= 1e3: return f"{a/1e3:.1f}K"
    return f"{a:.0f}"

def pc(v):
    if v == "—": return "<td>—</td>"
    fv = float(v.replace("+",""))
    c  = "cell-pos" if fv>=0 else "cell-neg"
    return f'<td class="{c}">{v}</td>'


# ══════════════════════════════════════════════════════════════
# 資料獲取
# ══════════════════════════════════════════════════════════════
# 各時框的最短重抓間隔（秒）。大時框一分鐘內不會變，沒必要每次刷新都重抓
_FETCH_TTL = {"1m": 60, "2m": 60, "5m": 60, "15m": 120, "30m": 180,
              "60m": 300, "1h": 300, "90m": 300,
              "1d": 600, "1wk": 1800, "1mo": 3600}


@st.cache_resource
def _data_store():
    """跨 session 共享的數據倉庫（同一個 Streamlit 進程內所有分頁共用）。"""
    return {"lock": threading.Lock(), "data": {}, "errors": {}, "last_fetch": 0.0}


def _ttl_for(interval):
    base = st.session_state.get("refresh_interval", 60)
    # 減 5 秒：避免「剛好差零點幾秒沒過期」導致多等一整輪
    return max(5, max(base, _FETCH_TTL.get(interval, 60)) - 5)


def _download(symbol, period, interval):
    df = yf.Ticker(symbol).history(period=period, interval=interval)
    if df is None or df.empty:
        return pd.DataFrame()
    return df[["Open", "High", "Low", "Close", "Volume"]].dropna()


def _fetch_one(store, symbol, period, interval, ttl):
    """執行緒安全：不碰 st.session_state，可放進 ThreadPoolExecutor。"""
    key = (symbol, period, interval)
    now = time.time()
    with store["lock"]:
        ent = store["data"].get(key)
    if ent is not None and now - ent["ts"] < ttl:
        return ent["df"]
    err = None
    try:
        df = _download(symbol, period, interval)
        if df.empty:
            err = "Yahoo 回傳空數據"
    except Exception as e:
        df, err = pd.DataFrame(), f"{type(e).__name__}: {str(e)[:80]}"
    with store["lock"]:
        if df.empty:
            store["errors"][key] = err
            if ent is not None and not ent["df"].empty:
                # 失敗：保留上次好數據，15 秒後再試（不要用空表覆蓋）
                ent["ts"] = now - ttl + 15
                return ent["df"]
            store["data"][key] = {"df": df, "ts": now - ttl + 15}
            return df
        store["errors"].pop(key, None)
        store["data"][key] = {"df": df, "ts": now}
        store["last_fetch"] = now
    return df


def backfill_daily(daily, hourly):
    """
    Yahoo 日線偶爾缺最新的交易日（未更新或含空值被 dropna 丟掉）。
    用 1h 線合成缺少的日子；合成日期記在 attrs["filled"] 供畫面標示。
    合成值可能與官方日線略有出入（收盤競價、成交量）。
    """
    if daily.empty or hourly.empty:
        return daily
    days = hourly.index.normalize()
    if daily.index.tz is not None:
        days = days.tz_convert(daily.index.tz).normalize()
    else:
        days = days.tz_localize(None)
    missing = days > daily.index[-1].normalize()
    if not missing.any():
        return daily
    add = hourly[missing].groupby(days[missing]).agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
    out = pd.concat([daily, add])
    out.attrs["filled"] = [d.strftime("%m/%d") for d in add.index]
    return out


def fetch_data(symbol, period, interval):
    """共享快取 + 分級 TTL；失敗時保留上次成功的數據。"""
    store = _data_store()
    df = _fetch_one(store, symbol, period, interval, _ttl_for(interval))
    if interval == "1d":
        cfg = TIMEFRAME_MAP["1h"]
        df = backfill_daily(df, _fetch_one(store, symbol, cfg["period"], "1h", _ttl_for("1h")))
    st.session_state["_last_any_fetch_ts"] = store["last_fetch"] or time.time()
    return df


def prefetch_all(specs, max_workers=6):
    """並行預載 [(symbol, period, interval), ...]；之後的 fetch_data 直接命中快取。"""
    store = _data_store()
    ttl = {iv: _ttl_for(iv) for _, _, iv in specs}
    jobs = sorted(specs)
    if not jobs:
        return
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        list(ex.map(lambda j: _fetch_one(store, j[0], j[1], j[2], ttl[j[2]]), jobs))
    st.session_state["_last_any_fetch_ts"] = store["last_fetch"] or time.time()


# ══════════════════════════════════════════════════════════════
# v3.2 基本面：近 20 季營收／營業利潤（顯示在 MACD 圖表下方）
#   資料源：SEC EDGAR companyfacts（美股申報公司，可回溯 20 季；Q4 由年報減前三季推得）
#   備援：yfinance quarterly_income_stmt（TSM／NIO 等外國發行人，通常只有最近 4–5 季）
#   SEC 要求 User-Agent 帶聯絡方式，請設環境變數  SEC_USER_AGENT="MyApp you@email.com"
# ══════════════════════════════════════════════════════════════
SEC_UA = os.environ.get("SEC_USER_AGENT", "MACD-Cascade-App admin@example.com")
_FUND_TTL = 6 * 3600          # 財報一季才更新一次，6 小時重抓足夠
_SEC_REV_TAGS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                 "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"]
_SEC_OP_TAGS = ["OperatingIncomeLoss"]


@st.cache_resource
def _fund_store():
    return {"lock": threading.Lock(), "data": {}, "cik": None}


def _sec_get(url):
    r = requests.get(url, headers={"User-Agent": SEC_UA, "Accept-Encoding": "gzip, deflate"},
                     timeout=25)
    r.raise_for_status()
    return r.json()


def _sec_cik(store, symbol):
    with store["lock"]:
        m = store["cik"]
    if m is None:
        raw = _sec_get("https://www.sec.gov/files/company_tickers.json")
        m = {v["ticker"].upper(): int(v["cik_str"]) for v in raw.values()}
        with store["lock"]:
            store["cik"] = m
    s = symbol.upper()
    return m.get(s) or m.get(s.replace("-", ".")) or m.get(s.replace(".", "-"))


def _sec_quarters(rows):
    """
    從 SEC facts 的單一概念取出「單季」數值：
      · 期間 80–100 天 → 直接視為一季（同一季多次申報以最新申報為準）
      · Q4 沒有單獨申報 → 用 350–380 天的全年值減去同一財年前三季
    回傳 pd.Series（index＝季度結束日）。
    """
    qd, ad = {}, {}
    for r in sorted(rows, key=lambda r: r.get("filed", "")):
        if "start" not in r or "end" not in r or r.get("val") is None:
            continue
        s, e = pd.Timestamp(r["start"]), pd.Timestamp(r["end"])
        d = (e - s).days
        if 80 <= d <= 100:
            qd[e] = (s, float(r["val"]))
        elif 350 <= d <= 380:
            ad[e] = (s, float(r["val"]))
    out = {e: v for e, (s, v) in qd.items()}
    for e, (s, tot) in ad.items():
        if e in out:
            continue
        inside = [v for qe, (qs, v) in qd.items()
                  if qs >= s - pd.Timedelta(days=5) and qe <= e - pd.Timedelta(days=60)]
        if len(inside) == 3:
            out[e] = tot - sum(inside)
    return pd.Series(out).sort_index() if out else None


def _sec_series(facts, tags):
    """多個概念標籤合併（公司會中途換標籤）：依序優先，後面的只補缺口。"""
    us = facts.get("facts", {}).get("us-gaap", {})
    merged = None
    for tag in tags:
        rows = (us.get(tag) or {}).get("units", {}).get("USD")
        if not rows:
            continue
        s = _sec_quarters(rows)
        if s is None:
            continue
        merged = s if merged is None else merged.combine_first(s)
    return merged


def _fund_from_sec(store, symbol):
    cik = _sec_cik(store, symbol)
    if cik is None:
        return None
    facts = _sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
    rev = _sec_series(facts, _SEC_REV_TAGS)
    if rev is None or len(rev) < 4:
        return None
    return {"rev": rev, "op": _sec_series(facts, _SEC_OP_TAGS), "src": "SEC EDGAR",
            "ccy": "USD", "name": facts.get("entityName", symbol)}


def _fund_from_yf(symbol):
    t = yf.Ticker(symbol)
    df = t.quarterly_income_stmt
    if df is None or df.empty:
        return None

    def pick(names):
        for n in names:
            if n in df.index:
                s = df.loc[n].dropna().astype(float)
                if len(s):
                    s.index = pd.DatetimeIndex(pd.to_datetime(s.index)).tz_localize(None)
                    return s.sort_index()
        return None

    rev = pick(["Total Revenue", "Operating Revenue"])
    if rev is None or len(rev) < 2:
        return None
    ccy = "USD"
    try:
        ccy = (t.get_info() or {}).get("financialCurrency") or "USD"
    except Exception:
        pass
    return {"rev": rev, "op": pick(["Operating Income", "Total Operating Income As Reported"]),
            "src": "yfinance（僅近幾季）", "ccy": ccy, "name": symbol}


def fetch_fundamentals(symbol, store=None):
    """執行緒安全（不碰 st.session_state）；成功快取 6 小時，失敗 10 分鐘後再試並保留舊資料。"""
    store = store or _fund_store()
    now = time.time()
    with store["lock"]:
        ent = store["data"].get(symbol)
    if ent and now - ent["ts"] < _FUND_TTL:
        return ent
    res, errs = None, []
    try:
        res = _fund_from_sec(store, symbol)
    except Exception as e:
        errs.append(f"SEC {type(e).__name__}: {str(e)[:60]}")
    if res is None:
        try:
            res = _fund_from_yf(symbol)
        except Exception as e:
            errs.append(f"yfinance {type(e).__name__}: {str(e)[:60]}")
    if res is None and ent and ent.get("res"):
        new = {"res": ent["res"], "err": None, "ts": now - _FUND_TTL + 600}
    else:
        new = {"res": res, "err": ("；".join(errs) or None) if res is None else None,
               "ts": now if res else now - _FUND_TTL + 600}
    with store["lock"]:
        store["data"][symbol] = new
    return new


def _qlabel(ts):
    """期間結束日 → 日曆季度標籤（往前推 10 天，避免 4/1、1/3 這類財季尾日被算進下一季）。"""
    t = ts - pd.Timedelta(days=10)
    return f"{t.year}Q{(t.month - 1) // 3 + 1}"


def _fmt_money(v, ccy="USD"):
    if v is None or pd.isna(v):
        return "—"
    pre = "$" if ccy == "USD" else f"{ccy} "
    sg, a = ("-" if v < 0 else ""), abs(v)
    return f"{sg}{pre}{a/1e8:,.0f} 億" if a >= 1e8 else f"{sg}{pre}{a/1e6:,.1f} 百萬"


def fund_summary(res, n=20):
    rev = res["rev"].tail(n)
    if len(rev) < 4:
        return None
    op = res.get("op")
    op = op.reindex(rev.index) if op is not None else pd.Series(np.nan, index=rev.index)
    o4 = op.iloc[-4:]
    ttm_rev = float(rev.iloc[-4:].sum())
    ttm_op = float(o4.sum()) if o4.notna().all() else None
    prev_rev = prev_op = None
    if len(rev) >= 8:
        prev_rev = float(rev.iloc[-8:-4].sum())
        po = op.iloc[-8:-4]
        prev_op = float(po.sum()) if po.notna().all() else None
    yoy = None
    if len(rev) >= 5 and 340 <= (rev.index[-1] - rev.index[-5]).days <= 390 and rev.iloc[-5] > 0:
        yoy = float(rev.iloc[-1] / rev.iloc[-5] - 1)
    return {"rev": rev, "op": op, "n": len(rev), "ttm_rev": ttm_rev, "ttm_op": ttm_op,
            "prev_rev": prev_rev, "prev_op": prev_op, "yoy": yoy,
            "margin": (ttm_op / ttm_rev) if (ttm_op is not None and ttm_rev > 0) else None,
            "prev_margin": ((prev_op / prev_rev) if (prev_op is not None and prev_rev and prev_rev > 0)
                            else None),
            "rng": f"{_qlabel(rev.index[-4])} – {_qlabel(rev.index[-1])}",
            "last_label": _qlabel(rev.index[-1])}


def build_fund_chart(s, ccy="USD"):
    """左：季度營收；右：季度營業利潤。最近四季深色、其餘淺色（營業虧損為紅色）。"""
    rev, op = s["rev"], s["op"]
    labels = [_qlabel(t) for t in rev.index]
    has_op = bool(op.notna().any())
    mx = float(max(rev.abs().max(), op.abs().max() if has_op else 0))
    div, unit = (1e8, "億") if mx >= 1e8 else (1e6, "百萬")
    pre = "$" if ccy == "USD" else f"{ccy} "
    n = len(rev)
    LIGHT, DARK, NEG = "#5bbcec", "#1b7fd9", "#c0392b"

    def span(series):
        v = series.dropna()
        if len(v) < 2:
            return ""
        return f"　{pre}{v.iloc[0]/div:,.0f} {unit} → {pre}{v.iloc[-1]/div:,.0f} {unit}"

    titles = ["季度營收" + span(rev)] + (["季度營業利潤" + span(op)] if has_op else [])
    fig = make_subplots(rows=1, cols=len(titles), subplot_titles=titles, horizontal_spacing=0.07)

    def add(series, col):
        y = (series / div).values
        colors = [NEG if (pd.notna(v) and v < 0) else (DARK if i >= n - 4 else LIGHT)
                  for i, v in enumerate(series.values)]
        fig.add_trace(go.Bar(x=labels, y=y, marker_color=colors, showlegend=False,
                             hovertemplate="%{x}<br>" + pre + "%{y:,.1f} " + unit + "<extra></extra>"),
                      row=1, col=col)

    add(rev, 1)
    if has_op:
        add(op, 2)
    yrs = [l for l in labels if l.endswith("Q1")]
    tv, tt = (yrs, [l[:4] for l in yrs]) if len(yrs) >= 2 else (labels, labels)
    xcfg = dict(type="category", tickvals=tv, ticktext=tt, gridcolor="#e8e3da")
    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0",
        font=dict(family="IBM Plex Mono, Noto Sans TC", color="#2c2c2c", size=11),
        margin=dict(l=10, r=10, t=38, b=10), height=270, bargap=0.25,
        xaxis=xcfg, **({"xaxis2": xcfg} if has_op else {}))
    fig.update_yaxes(gridcolor="#e8e3da", zeroline=True, zerolinecolor="#c0bbb2")
    fig.update_annotations(font=dict(size=12, color="#555"), xanchor="left")
    return fig


def render_fundamentals(symbol, fd):
    res = (fd or {}).get("res")
    if not res:
        msg = f"{symbol} 沒有可用的財報數據（ETF／槓桿 ETF，或資料源未提供）"
        if fd and fd.get("err"):
            msg += f"｜{fd['err']}"
        st.info(msg)
        return
    s = fund_summary(res)
    if s is None:
        st.info(f"{symbol} 財報不足 4 季，無法計算近四季合計")
        return
    ccy = res.get("ccy", "USD")
    cls = lambda v: "pos" if v >= 0 else "neg"

    def delta(cur, prev):
        if cur is None or prev is None or prev <= 0:
            return "—"
        d = (cur / prev - 1) * 100
        return f'<span class="{cls(d)}">{d:+.1f}%</span> 較前四季'

    m, pm = s["margin"], s["prev_margin"]
    cards = [
        ("近四季營收", _fmt_money(s["ttm_rev"], ccy), "", delta(s["ttm_rev"], s["prev_rev"])),
        ("近四季營業利潤", _fmt_money(s["ttm_op"], ccy), "" if s["ttm_op"] is None else cls(s["ttm_op"]),
         delta(s["ttm_op"], s["prev_op"])),
        ("營業利益率（近四季）", "—" if m is None else f"{m*100:.1f}%", "",
         "—" if pm is None else f"前四季 {pm*100:.1f}%"),
        (f"最新一季營收（{s['last_label']}）", _fmt_money(float(s["rev"].iloc[-1]), ccy), "",
         "—" if s["yoy"] is None else f'<span class="{cls(s["yoy"])}">{s["yoy"]*100:+.1f}%</span> 年增'),
    ]
    st.caption(f"最近四個季度 · {s['rng']}｜資料來源：{res['src']}｜季度依財季結束日換算為日曆季度")
    for col, (lab, val, vcls, sub) in zip(st.columns(4), cards):
        col.markdown(f'<div class="metric-card"><div class="label">{lab}</div>'
                     f'<div class="value {vcls}" style="font-size:20px">{val}</div>'
                     f'<div class="sub">{sub}</div></div>', unsafe_allow_html=True)
    st.plotly_chart(build_fund_chart(s, ccy), use_container_width=True, key=f"fund_chart_{symbol}")
    if "yfinance" in res["src"]:
        st.caption(f"⚠️ 此標的的財報來自 yfinance，只有最近 {s['n']} 季（Yahoo 的限制）；"
                   "SEC EDGAR 沒有收錄（外國發行人／ETF）。")
    elif s["n"] < 20:
        st.caption(f"SEC 資料只有 {s['n']} 季（公司上市或申報歷史較短）。")


# ══════════════════════════════════════════════════════════════
# v3.3 機構持股：前 20 大機構及最近一季增減（顯示在基本面圖表下方）
#   資料源：yfinance institutional_holders（13F 申報）。Yahoo 常只提供前 10 名，
#   所以「有多少顯示多少」；季度增減＝持股量 − 持股量/(1+pctChange)。
# ══════════════════════════════════════════════════════════════
def fetch_institutions(symbol, store=None, top_n=20):
    """執行緒安全；成功快取 6 小時，失敗 10 分鐘後重試並保留舊資料。"""
    store = store or _fund_store()
    key, now = ("inst", symbol), time.time()
    with store["lock"]:
        ent = store["data"].get(key)
    if ent and now - ent["ts"] < _FUND_TTL:
        return ent
    res, err = None, None
    try:
        raw = yf.Ticker(symbol).institutional_holders
        if raw is not None and not raw.empty and "Shares" in raw.columns:
            d = raw.copy()
            d["Shares"] = pd.to_numeric(d["Shares"], errors="coerce")
            d = d.dropna(subset=["Shares"]).sort_values("Shares", ascending=False).head(top_n)
            pct = pd.to_numeric(d["pctHeld"], errors="coerce") if "pctHeld" in d else pd.Series(np.nan, index=d.index)
            pch = pd.to_numeric(d["pctChange"], errors="coerce") if "pctChange" in d else pd.Series(np.nan, index=d.index)
            chg = d["Shares"] - d["Shares"] / (1 + pch)      # pctChange=-1（清倉）時分母為 0 → inf → 視為缺值
            chg = chg.where(np.isfinite(chg))
            dates = pd.to_datetime(d["Date Reported"], errors="coerce") if "Date Reported" in d else pd.Series(pd.NaT, index=d.index)
            res = {"rows": [{"name": str(h), "shares": float(sh), "pct": (None if pd.isna(p) else float(p)),
                             "chg": (None if pd.isna(c) else float(c))}
                            for h, sh, p, c in zip(d["Holder"], d["Shares"], pct, chg)],
                   "asof": (dates.max().strftime("%Y-%m-%d") if dates.notna().any() else None)}
    except Exception as e:
        err = f"yfinance {type(e).__name__}: {str(e)[:60]}"
    if res is None and ent and ent.get("res"):
        new = {"res": ent["res"], "err": None, "ts": now - _FUND_TTL + 600}
    else:
        new = {"res": res, "err": err if res is None else None, "ts": now if res else now - _FUND_TTL + 600}
    with store["lock"]:
        store["data"][key] = new
    return new


def _fmt_shares(v, signed=False):
    if v is None or pd.isna(v):
        return "—"
    a = abs(v)
    sg = ("+" if v >= 0 else "−") if signed else ("−" if v < 0 else "")
    if a >= 1e9: return f"{sg}{a/1e9:.2f}B"
    if a >= 1e6: return f"{sg}{a/1e6:.2f}M"
    if a >= 1e3: return f"{sg}{a/1e3:.0f}K"
    return f"{sg}{a:.0f}"


def render_institutions(symbol, ent):
    import html as _html
    res = (ent or {}).get("res")
    if not res or not res["rows"]:
        msg = f"{symbol} 沒有機構持股資料（ETF、新上市或資料源未提供）"
        if ent and ent.get("err"):
            msg += f"｜{ent['err']}"
        st.info(msg)
        return
    rows = res["rows"]
    n = len(rows)
    tot = sum(r["shares"] for r in rows)
    pcts = [r["pct"] for r in rows if r["pct"] is not None]
    tot_pct = sum(pcts) * 100 if len(pcts) == n else None
    chgs = [r["chg"] for r in rows if r["chg"] is not None]
    net = sum(chgs) if chgs else None
    net_cls = "" if net is None else ("pos" if net >= 0 else "neg")

    st.markdown(f"##### 🏦 {symbol} 機構持股：前 {n} 大機構與最近一季增減")
    cards = [(f"這 {n} 家合計持股", _fmt_shares(tot), "", "股"),
             ("佔流通股比例", "—" if tot_pct is None else f"{tot_pct:.2f}%", "", "其餘持有人 " + ("—" if tot_pct is None else f"{100 - tot_pct:.2f}%")),
             ("最近一季淨增減", _fmt_shares(net, signed=True), net_cls,
              "有增減資料的 %d 家合計" % len(chgs) if len(chgs) < n else "股")]
    for col, (lab, val, vcls, sub) in zip(st.columns(3), cards):
        col.markdown(f'<div class="metric-card"><div class="label">{lab}</div>'
                     f'<div class="value {vcls}" style="font-size:20px">{val}</div>'
                     f'<div class="sub">{sub}</div></div>', unsafe_allow_html=True)

    if tot_pct is not None:
        st.markdown(
            f'<div style="margin:10px 0 4px;font-size:12px;color:#777">佔全部流通股</div>'
            f'<div style="display:flex;height:22px;border-radius:5px;overflow:hidden;background:#e8e3da;font-size:11px;'
            f'font-family:IBM Plex Mono,monospace;line-height:22px">'
            f'<div style="width:{min(tot_pct, 100):.2f}%;background:#1b3a5c;color:#fff;padding-left:8px;white-space:nowrap">'
            f'這 {n} 家 {tot_pct:.2f}%</div>'
            f'<div style="flex:1;text-align:right;padding-right:8px;color:#555">其他 {max(100 - tot_pct, 0):.2f}%</div></div>',
            unsafe_allow_html=True)

    mx = max(r["shares"] for r in rows) or 1
    th = "padding:5px 8px;font-size:11px;color:#999;font-weight:600;text-align:%s;border-bottom:2px solid #c9a24b"
    body = ""
    for i, r in enumerate(rows, 1):
        bg = "#fff8f0" if i % 2 else "#f1ebe0"
        if r["chg"] is None:
            chg_html = '<span style="color:#999">—</span>'
        else:
            pos = r["chg"] >= 0
            chg_html = (f'<span style="background:{"#dff0e5" if pos else "#f6dcd8"};color:{"#2f7a4d" if pos else "#b03a2e"};'
                        f'padding:2px 8px;border-radius:5px;font-weight:700">{_fmt_shares(r["chg"], signed=True)}</span>')
        pct_txt = "—" if r["pct"] is None else "%.2f%%" % (r["pct"] * 100)
        body += (f'<tr style="background:{bg}">'
                 f'<td style="padding:5px 8px;color:#c9a24b;font-weight:700">{i}</td>'
                 f'<td style="padding:5px 8px;font-weight:600">{_html.escape(r["name"])}</td>'
                 f'<td style="padding:5px 8px;text-align:right;font-weight:600">{_fmt_shares(r["shares"])}</td>'
                 f'<td style="padding:5px 8px;width:22%"><div style="background:#ddd6c8;border-radius:4px;height:9px">'
                 f'<div style="width:{r["shares"]/mx*100:.1f}%;background:#1b3a5c;height:9px;border-radius:4px"></div></div></td>'
                 f'<td style="padding:5px 8px;text-align:right">{pct_txt}</td>'
                 f'<td style="padding:5px 8px;text-align:right">{chg_html}</td></tr>')
    st.markdown(
        '<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-family:IBM Plex Mono,monospace;'
        'font-size:13px;color:#2c2c2c"><thead><tr>'
        f'<th style="{th % "left"}">#</th><th style="{th % "left"}">機構</th>'
        f'<th style="{th % "right"}">持股</th><th style="{th % "left"}"></th>'
        f'<th style="{th % "right"}">佔流通股</th><th style="{th % "right"}">近一季增減</th>'
        f'</tr></thead><tbody>{body}</tbody></table></div>', unsafe_allow_html=True)
    cap = f"資料來源：Yahoo Finance（13F 申報{'，截至 ' + res['asof'] if res.get('asof') else ''}）"
    if n < 20:
        cap += f"｜Yahoo 只提供前 {n} 名，有多少顯示多少"
    st.caption(cap + "｜近一季增減由 Yahoo 的持股變動百分比換算，僅供參考")


# ══════════════════════════════════════════════════════════════
# 瀑布傳導分析
# ══════════════════════════════════════════════════════════════
def analyze_cascade(symbol, chain, now_ny=None):
    results = []
    ny = now_ny or datetime.now(ZoneInfo("America/New_York"))
    for tf in chain:
        cfg = TIMEFRAME_MAP.get(tf)
        if not cfg:
            continue
        df = fetch_data(symbol, cfg["period"], cfg["interval"])
        df = drop_forming_bar(df, cfg["interval"])
        if df.empty or len(df) < 3:       # 少於 3 根連 D+1 外推都做不了才略過；新上市標的有多少用多少
            results.append({"tf":tf, "valid":False})
            continue
        intraday = cfg["interval"] in INTRADAY_IVS
        # last_closed 反映真實狀態（顯示用）；use_last 決定訊號是否採用最後一根
        last_closed = not bar_forming(df.index[-1], cfg["interval"]) if not intraday else (
            not intraday_bar_forming(df.index[-1], cfg["interval"], ny))
        use_last = last_closed or INCLUDE_FORMING
        ci = -1 if use_last else -2             # 「訊號用那根」的位置
        macd, sig, hist = calc_macd(df["Close"])
        sts  = classify_status(hist, macd, sig)
        hv   = hist.iloc[-1]     # 最後一根（未收盤時僅顯示用）
        mv   = macd.iloc[-1]
        sv   = sts[-1]

        # ── v2.2：訊號判定一律用「已收盤」bar，避免未收盤 bar 重繪 ──
        hist_closed = hist if (use_last or len(hist) < 2) else hist.iloc[:-1]
        hc  = hist_closed.iloc[-1]
        hcp = hist_closed.iloc[-2] if len(hist_closed) > 1 else hc
        # D+1/D+2/D+3 由已收盤序列外推（= 對「當前形成中 bar」的預測，不重繪）
        d1, d2, d3 = predict_next3(hist_closed)
        sigma = hist_closed.iloc[-40:].std() if len(hist_closed) >= 10 else max(abs(hc), 1e-9)

        # 動能加速（已收盤最後 3 根，>1.5σ 才算，過濾雜訊）
        accel_dn = accel_up = False
        if len(hist_closed) >= 3 and pd.notna(sigma) and sigma > 0:
            h3 = hist_closed.iloc[-3:].values
            accel_dn = bool(hc < 0 and h3[0] > h3[1] > h3[2] and (h3[0]-h3[2]) > 1.5*sigma)
            accel_up = bool(hc > 0 and h3[0] < h3[1] < h3[2] and (h3[2]-h3[0]) > 1.5*sigma)

        # ── 量能：RVOL（已收盤 bar）──
        rv_series = calc_rvol(df) if intraday else calc_rvol_simple(df)
        rvol = rv_series.iloc[ci] if len(rv_series) > 1 else np.nan

        # ── VWAP（已收盤 bar 位置）──
        #    日內：當日錨定 VWAP｜日/週線：20 根滾動 VWAP
        vwap_val, below_vwap = None, None
        vwap_kind = "當日VWAP" if intraday else "20期滾動VWAP"
        vw = calc_vwap(df) if intraday else calc_rolling_vwap(df)
        if len(vw) > 1 and pd.notna(vw.iloc[ci]):
            vwap_val   = float(vw.iloc[ci])
            below_vwap = bool(df["Close"].iloc[ci] < vwap_val)

        # ── 缺口（日內：當日開盤跳空｜日/週線：該根開盤 vs 前一根收盤）──
        gap_pct, gap_stale = None, False
        if intraday:
            days = df.index.normalize()
            uday = days.unique()
            if len(uday) >= 2:
                prev_close = df["Close"][days == uday[-2]].iloc[-1]
                gap_pct    = float(df["Open"][days == uday[-1]].iloc[0] / prev_close - 1)
                # v2.16：缺口只在「它發生的那個交易日、盤中」才算新事件。
                # 盤前/盤後/隔日看到的是已過去的缺口，只顯示、不計分。
                gap_stale = not (uday[-1].date() == ny.date() and market_state(ny) == "盤中")
        elif len(df) >= 3:
            prev_close = df["Close"].iloc[-2]          # df 已全為已收盤：最後一根的開盤 vs 前一根收盤
            if prev_close:
                gap_pct = float(df["Open"].iloc[-1] / prev_close - 1)

        bar_dn = bool(df["Close"].iloc[ci] < df["Open"].iloc[ci]) if len(df) > 1 else False

        # ── 斐波那契：日內丟最後一根形成中 bar（與 hist_c 同一慣例）；
        #    日/週/月線的 df 在抓取時已經過 drop_forming_bar，本身就是已收盤的 ──
        fib_df = df if (use_last or len(df) < 2) else df.iloc[:-1]
        fib    = calc_fib_levels(fib_df)

        results.append({
            "tf":tf, "valid":True, "n_bars":len(df),
            "hist":hv, "macd":mv, "status":sv,
            "hist_prev": hist.iloc[-2] if len(hist) > 1 else hv,
            "hist_c":hc, "hist_c_prev":hcp,
            "d1":d1, "d2":d2, "d3":d3,
            "sigma":sigma, "accel_dn":accel_dn, "accel_up":accel_up,
            "rvol": float(rvol) if pd.notna(rvol) else None,
            "vwap":vwap_val, "below_vwap":below_vwap, "vwap_kind":vwap_kind,
            "gap_pct":gap_pct, "gap_stale":gap_stale, "bar_dn":bar_dn,
            "last_closed": last_closed, "bar_time": df.index[ci],
            "partial": INCLUDE_FORMING and not last_closed,   # 訊號用那根的量尚未走完
            "last_bar_day": str(df.index[-1].date()),
            "trend":get_trend(mv,hv,sv),
            "atr":calc_atr(df),
            "close":df["Close"].iloc[-1],
            # v2.9：已收盤價──與 hist_c / vwap_val / below_vwap / rvol / bar_dn
            # 同一根 K 棒，VWAP 上下方判定與距離%務必用這個，不要混用形成中價格
            "close_c": df["Close"].iloc[ci] if len(df) > 1 else df["Close"].iloc[-1],
            "fib": fib,
        })
    return results


ALERT_RED    = 5   # >= 5 分 → 紅色警報（立即行動級）
ALERT_YELLOW = 3   # 3–4 分  → 橙色觀察（提高注意）

def calc_resonance(cascade, confirm_tfs, trigger_tf):
    """
    v2.2 計分制警報引擎（多空完全對稱，全部用已收盤 bar 判定）：

      事件分：
        Histogram 翻轉          +2
        D+1 預測翻轉            +1
        動能加速（3根遞減>1.5σ） +2
        開盤缺口 |gap| >= 1.5%   +3
        大時框同向               每個 +1
      量能分（記到已收盤 K 線的陰/陽方向）：
        RVOL >= 2.5  +3（機構級）
        RVOL 1.5–2.5 +1（顯著放量）
        RVOL <  0.8  −2（縮量 → 大概率洗盤，壓制警報）
      位置分：
        價格 < VWAP → 空方 +1；價格 > VWAP → 多方 +1

      判定：事件錨定 — 必須至少有一個「事件分」訊號才能構成警報，
        同向/量能/VWAP 分只能加成、不能單獨發起（防止全天亂響）；
        取多/空較高分方向（同分空方優先＝風險優先）
        >= 5 分 → 紅色警報（推送）
        3–4 分 → 橙色觀察（推送）
        <  3 分 → 靜默
    """
    valid = [r for r in cascade if r.get("valid")]
    confirm_score, bear_score, confirm_max = 0, 0, 0
    for r in valid:
        if r["tf"] in confirm_tfs:
            confirm_max += 1
            h_ref = r.get("hist_c", r["hist"])
            if   h_ref > 0: confirm_score += 1
            elif h_ref < 0: bear_score    += 1

    trig      = next((r for r in valid if r["tf"] == trigger_tf), None)
    alert     = False
    atype     = None
    direction = None
    level     = None
    pts, detail = 0, []
    bear_pts, bull_pts = 0, 0
    bear_dt,  bull_dt  = [], []

    if trig:
        hc   = trig.get("hist_c", 0)
        hcp  = trig.get("hist_c_prev", hc)
        d1   = trig.get("d1", 0)
        rvol = trig.get("rvol")
        bvw  = trig.get("below_vwap")
        gap  = None if trig.get("gap_stale") else trig.get("gap_pct")   # v2.16：隔日/盤前的舊缺口不計分

        # ── 空頭事件 ──────────────────────────────────────
        bear_evt = bull_evt = False
        if hcp >= 0 and hc < 0:
            bear_pts += 2; bear_dt.append("Histogram 翻負 +2"); bear_evt = True
        if hc > 0 and d1 < 0:
            bear_pts += 1; bear_dt.append("D+1 預測翻負 +1"); bear_evt = True
        if trig.get("accel_dn"):
            bear_pts += 2; bear_dt.append("空頭加速 >1.5σ +2"); bear_evt = True
        if gap is not None and gap <= -0.015:
            bear_pts += 3; bear_dt.append(f"開盤缺口 {gap*100:+.2f}% +3"); bear_evt = True
        if bear_score:
            bear_pts += bear_score
            bear_dt.append(f"大時框同向 ×{bear_score} +{bear_score}")

        # ── 多頭事件（鏡像）──────────────────────────────
        if hcp <= 0 and hc > 0:
            bull_pts += 2; bull_dt.append("Histogram 翻正 +2"); bull_evt = True
        if hc < 0 and d1 > 0:
            bull_pts += 1; bull_dt.append("D+1 預測翻正 +1"); bull_evt = True
        if trig.get("accel_up"):
            bull_pts += 2; bull_dt.append("多頭加速 >1.5σ +2"); bull_evt = True
        if gap is not None and gap >= 0.015:
            bull_pts += 3; bull_dt.append(f"開盤缺口 {gap*100:+.2f}% +3"); bull_evt = True
        if confirm_score:
            bull_pts += confirm_score
            bull_dt.append(f"大時框同向 ×{confirm_score} +{confirm_score}")

        # ── 量能分（依已收盤 K 線陰陽記方向）─────────────
        if rvol is not None and not np.isnan(rvol):
            vp, vtxt = 0, None
            if   rvol >= 2.5: vp, vtxt =  3, f"RVOL {rvol:.1f}× 機構級 +3"
            elif rvol >= 1.5: vp, vtxt =  1, f"RVOL {rvol:.1f}× 放量 +1"
            elif rvol <  0.8 and not trig.get("partial"): vp, vtxt = -2, f"RVOL {rvol:.1f}× 縮量 −2"
            if vtxt:
                if trig.get("bar_dn"):
                    bear_pts += vp; bear_dt.append(vtxt)
                else:
                    bull_pts += vp; bull_dt.append(vtxt)

        # ── VWAP 位置分 ──────────────────────────────────
        if bvw is True:
            bear_pts += 1; bear_dt.append("價格 < VWAP +1")
        elif bvw is False:
            bull_pts += 1; bull_dt.append("價格 > VWAP +1")

        # ── 斐波那契共振分（只加成，不能單獨發起警報；仍受事件錨定約束）──
        #    價格距 0.382/0.5/0.618/0.786 任一回撤位 ≤ 0.5×ATR 才算「貼近關鍵位」；
        #    該位是支撐 → 多方加分；是壓力 → 空方加分；0.618 黃金分割位權重 +2
        fib = trig.get("fib")
        if fib and trig.get("atr"):
            r_  = fib["nearest_ratio"]
            px_ = trig.get("close_c", trig.get("close"))
            if r_ in (0.382, 0.5, 0.618, 0.786) and px_ is not None \
                    and abs(px_ - fib["nearest_level"]) <= 0.5 * trig["atr"]:
                w = 2 if r_ == 0.618 else 1
                lbl = f"斐波那契 {r_*100:.1f}% {fib['role']} +{w}"
                if fib["role"] == "支撐":
                    bull_pts += w; bull_dt.append(lbl)
                else:
                    bear_pts += w; bear_dt.append(lbl)

        # ── 判定（事件錨定：無觸發框事件則不構成警報，
        #    同向分/量能分/VWAP分只能「加成」不能「發起」）──
        cands = []
        if bear_evt and bear_pts >= ALERT_YELLOW:
            cands.append(("bear", bear_pts, bear_dt))
        if bull_evt and bull_pts >= ALERT_YELLOW:
            cands.append(("bull", bull_pts, bull_dt))
        if cands:
            # 同分時取列表首位 = 空方優先（風險優先原則）
            direction, pts, detail = max(cands, key=lambda c: c[1])
            alert = True
            level = "red" if pts >= ALERT_RED else "yellow"
            # v2.16 品質閘門：紅色警報須「多數確認時框同向」或「放量（RVOL≥1.5）」其一。
            # 逆大時框又沒量 → 多半只是趨勢內的回調/反彈，降為橙色觀察。
            # （放量的逆勢崩跌仍是紅色，不影響 07-02 型行情。）
            if level == "red" and confirm_max:
                aligned = bear_score if direction == "bear" else confirm_score
                rv_ok = rvol is not None and not np.isnan(rvol) and rvol >= 1.5
                if aligned < confirm_max * 0.5 and not rv_ok:
                    level  = "yellow"
                    detail = list(detail) + [
                        f"逆大時框（同向 {aligned}/{confirm_max}）且量能不足"
                        + (f"（RVOL {rvol:.2f}×）" if rvol is not None and not np.isnan(rvol) else "")
                        + " → 降為觀察"]
            if direction == "bear":
                atype = (f"警報：空頭 {pts} 分，建議減倉/離場" if level == "red"
                         else f"觀察：空頭訊號累積 {pts} 分")
            else:
                atype = (f"預警：多頭 {pts} 分，準備做多" if level == "red"
                         else f"觀察：多頭訊號累積 {pts} 分")

    # 星級共振分（沿用原顯示邏輯，按警報方向計對齊數）
    base  = bear_score if direction == "bear" else confirm_score
    total = base + (1 if alert else 0)
    return {
        "score":     total,
        "max":       confirm_max + 1,
        "alert":     alert,
        "atype":     atype,
        "direction": direction,
        "level":     level,
        "pts":       pts,
        "bear_pts":  bear_pts,
        "bull_pts":  bull_pts,
        "detail":    detail,
        "trigger":   trig,
    }


def stars_html(score, max_score):
    n      = 5
    filled = round(score / max_score * n) if max_score > 0 else 0
    s = "".join([
        '<span class="star-on">★</span>' if i < filled
        else '<span class="star-off">★</span>'
        for i in range(n)
    ])
    return f'<span class="resonance-score">{s} &nbsp;共振 {score}/{max_score}</span>'


# ══════════════════════════════════════════════════════════════
# 圖表
# ══════════════════════════════════════════════════════════════
def fmt_labels(index, interval):
    intraday = interval in ["1m","5m","15m","30m","1h","60m","90m"]
    out = []
    for ts in index:
        dt = pd.Timestamp(ts)
        try: dt = dt.tz_convert("America/New_York") if dt.tzinfo else dt
        except: pass
        out.append(dt.strftime("%m/%d %H:%M") if intraday else dt.strftime("%m/%d"))
    return out

def make_ticks(labels, interval):
    intraday = interval in ["1m","5m","15m","30m","1h","60m","90m"]
    step     = max(1, len(labels)//12)
    sel      = labels[::step]
    if not intraday:
        return sel, sel
    tt, prev = [], None
    for lbl in sel:
        parts = lbl.split(" ")
        d, t  = parts[0], (parts[1] if len(parts)>1 else lbl)
        tt.append(lbl if d != prev else t)
        prev = d
    return sel, tt

def build_macd_chart(df, symbol, macd, signal, hist, interval="1d", overlays=None,
                    show_volume=False, rvol=None):
    xl = fmt_labels(df.index,     interval)
    xm = fmt_labels(macd.index,   interval)
    xh = fmt_labels(hist.index,   interval)
    xs = fmt_labels(signal.index, interval)

    # v2.13：成交量副圖（價格 / 成交量 / MACD 三格）；無量能數據時退回原本兩格
    has_vol = bool(show_volume and "Volume" in df.columns
                   and float(df["Volume"].fillna(0).sum()) > 0)
    mr = 3 if has_vol else 2                    # MACD 所在的 row
    if has_vol:
        fig = make_subplots(rows=3, cols=1, shared_xaxes=True,
                            row_heights=[0.46, 0.18, 0.36], vertical_spacing=0.045,
                            subplot_titles=[f"{symbol} 收盤價",
                                            "成交量（粗框＝RVOL≥2.5×｜淡色＝縮量 <0.8×）",
                                            "MACD (12,26,9)"])
    else:
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                            row_heights=[0.52,0.48], vertical_spacing=0.05,
                            subplot_titles=[f"{symbol} 收盤價", "MACD (12,26,9)"])

    fig.add_trace(go.Scatter(x=xl, y=df["Close"].values, mode="lines",
        name="收盤價", line=dict(color="#5a7fa8",width=2)), row=1,col=1)

    # ── v2.12 價格圖疊加：主力成本線 / 斐波那契 / 支撐壓力 ──────────────
    if overlays:
        _c  = df["Close"].dropna()
        _lo, _hi = float(_c.min()), float(_c.max())
        _pad = (_hi - _lo) * 0.08 if _hi > _lo else _hi * 0.01
        _vis = lambda v: (_lo - _pad) <= v <= (_hi + _pad)   # 只畫落在可視範圍內的線，避免價格被壓扁

        vw = overlays.get("vwap")
        if vw is not None and len(vw) == len(df) and vw.notna().any():
            fig.add_trace(go.Scatter(x=xl, y=vw.values, mode="lines",
                name=overlays.get("vwap_label", "主力成本線（VWAP）"),
                line=dict(color="#8e44ad", width=2.4)), row=1, col=1)

        fb = overlays.get("fib")
        if fb:
            _sty = {0.0:("#6b6b6b","solid",1.0), 1.0:("#6b6b6b","solid",1.0),
                    0.236:("#b0b0b0","dash",1.0), 0.382:("#8c8c8c","dash",1.2),
                    0.5:("#8e6bbf","dash",1.2), 0.618:("#c9a227","dash",2.0),
                    0.786:("#8c8c8c","dash",1.2),
                    1.272:("#b07a3a","dot",1.2), 1.618:("#b07a3a","dot",1.2)}
            for r_, (col, dsh, wd) in _sty.items():
                v_ = fb["levels"].get(r_)
                if v_ is None or not _vis(v_):
                    continue
                fig.add_hline(y=v_, line_color=col, line_dash=dsh, line_width=wd,
                    annotation_text=f"Fib {r_*100:.1f}%  {v_:.2f}",
                    annotation_position="top right",
                    annotation_font=dict(size=9, color=col), row=1, col=1)

        stp = overlays.get("setup")
        if stp and stp.get("A") and not stp.get("broken"):
            zl, zh = stp["zone"]
            if _vis(zl) or _vis(zh):
                fig.add_hrect(y0=max(zl, _lo - _pad), y1=min(zh, _hi + _pad),
                              fillcolor="rgba(61,139,94,0.12)", line_width=0, row=1, col=1)
                fig.add_annotation(xref="x domain", yref="y", x=0.0, y=(zl + zh) / 2,
                                   text="回調買入區 38.2–61.8%", showarrow=False,
                                   xanchor="left", font=dict(size=9, color="#2e7d4f"))
            for nm, pv, cl in (("B 波段高", stp["B"]["price"], "#2e7d4f"),
                               ("A 波段低（跌破失效）", stp["A"]["price"], "#c0392b")):
                if _vis(pv):
                    fig.add_hline(y=pv, line_color=cl, line_dash="solid", line_width=1.4,
                                  annotation_text=f"{nm} {pv:.2f}", annotation_position="bottom right",
                                  annotation_font=dict(size=9, color=cl), row=1, col=1)

        for lv in (overlays.get("sr") or []):
            if not _vis(lv["price"]):
                continue
            col = "#3d8b5e" if lv["kind"] == "支撐" else "#c0392b"
            fig.add_hline(y=lv["price"], line_color=col, line_dash="dashdot", line_width=1.6,
                annotation_text=f"{lv['kind']} {lv['price']:.2f} ×{lv['touches']}",
                annotation_position="top left",
                annotation_font=dict(size=9, color=col), row=1, col=1)

    if has_vol:
        vol  = df["Volume"].fillna(0).values
        up   = (df["Close"].values >= df["Open"].values)
        vcol = ["#3d8b5e" if u else "#c0392b" for u in up]
        n_   = len(vol)
        op, lw = [0.70] * n_, [0.0] * n_
        if rvol is not None and len(rvol) == n_:
            for i, v in enumerate(rvol.values):
                if pd.isna(v):
                    continue
                if   v >= 2.5: op[i], lw[i] = 1.00, 1.8      # 機構級放量：不透明 + 粗框
                elif v >= 1.5: op[i]        = 0.90           # 顯著放量
                elif v <  0.8: op[i]        = 0.35           # 縮量：淡化
        fig.add_trace(go.Bar(x=xl, y=vol, name="成交量",
            marker=dict(color=vcol, opacity=op,
                        line=dict(color="#222", width=lw))), row=2, col=1)
        vma = pd.Series(vol).rolling(20, min_periods=5).mean()
        fig.add_trace(go.Scatter(x=xl, y=vma.values, mode="lines", name="均量(20)",
            line=dict(color="#e07b39", width=1.4)), row=2, col=1)
        fig.update_yaxes(tickformat=".2s", row=2, col=1)

    colors = ["#3d8b5e" if v>=0 else "#c0392b" for v in hist.values]
    fig.add_trace(go.Bar(x=xh, y=hist.values, name="Histogram",
        marker_color=colors, opacity=0.85), row=mr,col=1)
    fig.add_trace(go.Scatter(x=xm, y=macd.values, mode="lines", name="MACD",
        line=dict(color="#5a7fa8",width=1.5)), row=mr,col=1)
    fig.add_trace(go.Scatter(x=xs, y=signal.values, mode="lines", name="Signal",
        line=dict(color="#e07b39",width=1.5,dash="dot")), row=mr,col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="#bbb", row=mr, col=1)

    tv, tt = make_ticks(xl, interval)
    xcfg = dict(type="category", tickvals=tv, ticktext=tt,
                tickangle=-35, gridcolor="#e8e3da", showgrid=True)
    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0",
        font=dict(family="IBM Plex Mono, Noto Sans TC", color="#2c2c2c", size=11),
        margin=dict(l=10,r=10,t=36,b=20),
        legend=dict(orientation="h", y=1.02, x=0),
        height=620 if has_vol else 480, xaxis_rangeslider_visible=False,
        xaxis=xcfg, xaxis2=xcfg,
    )
    if has_vol:
        fig.update_layout(xaxis3=xcfg)
    fig.update_yaxes(gridcolor="#e8e3da", zeroline=True, zerolinecolor="#c0bbb2")
    return fig


def build_cascade_chart(cascade):
    """
    瀑布傳導總覽圖：
    - 實色柱 = 當前 Histogram
    - 半透明柱 = D+1 預測
    一眼看清傳導方向是否對齊
    """
    valid  = [r for r in cascade if r.get("valid")]
    tfs    = [r["tf"]   for r in valid]
    hists  = [r["hist"] for r in valid]
    d1s    = [r["d1"]   for r in valid]

    c_now  = ["#3d8b5e" if h>=0 else "#c0392b" for h in hists]
    c_pred = ["rgba(61,139,94,0.35)" if d>=0 else "rgba(192,57,43,0.35)" for d in d1s]
    b_pred = ["#3d8b5e" if d>=0 else "#c0392b" for d in d1s]

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=tfs, y=hists, name="當前 Histogram",
        marker_color=c_now,
        text=[fmt(h,3) for h in hists],
        textposition="outside",
        textfont=dict(size=10, family="IBM Plex Mono"),
    ))
    fig.add_trace(go.Bar(
        x=tfs, y=d1s, name="D+1 預測",
        marker_color=c_pred,
        marker_line=dict(width=2, color=b_pred),
        text=[fmt(d,3) for d in d1s],
        textposition="outside",
        textfont=dict(size=10, family="IBM Plex Mono"),
    ))
    fig.add_hline(y=0, line_dash="dot", line_color="#aaa")
    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0",
        font=dict(family="IBM Plex Mono", color="#2c2c2c", size=11),
        margin=dict(l=10,r=10,t=10,b=10),
        height=230, barmode="group",
        legend=dict(orientation="h", y=1.12, x=0),
        xaxis=dict(gridcolor="#e8e3da", type="category"),
        yaxis=dict(gridcolor="#e8e3da", zeroline=False),
    )
    return fig


# ══════════════════════════════════════════════════════════════
# MACD 表格
# ══════════════════════════════════════════════════════════════
def build_macd_table(df, n=10, forming=False):
    macd, signal, hist = calc_macd(df["Close"])
    sts = classify_status(hist, macd, signal)
    d1,d2,d3 = predict_next3(hist)
    tail = df.tail(n)
    rows = []
    for i in range(len(tail)):
        h   = hist.tail(n).iloc[i]
        m   = macd.tail(n).iloc[i]
        st  = sts[-n:][i]
        last= i == len(tail)-1
        rows.append({
            "日線":  tail.index[i].strftime("%m/%d") + (" ⏳" if forming and last else ""),
            "收盤":  f"{tail['Close'].iloc[i]:.2f}",
            "成交量": fmt_vol(tail['Volume'].iloc[i]),
            "MACD":  fmt(m,3),
            "Hist":  fmt(h,3),
            "狀態":  st,
            "下一交易日": st,
            "D+1":   fmt(d1,3) if last else "—",
            "D+2":   fmt(d2,3) if last else "—",
            "D+3":   fmt(d3,3) if last else "—",
            "_h":h, "_m":m, "_st":st,
        })
    return pd.DataFrame(rows), macd, signal, hist

_IV_MIN = {"1m": 1, "2m": 2, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "1h": 60, "90m": 90}

def intraday_bar_forming(bar_ts, interval, now_ny=None):
    """
    日內最後一根 K 線現在是否「真的還在走」。
    舊版一律把最後一根當形成中；盤前/盤後/週末時那根其實早已收完，
    導致訊號多落後一根、「未收盤」標籤也是錯的。
    美股 1h 在 15:30 開始的那根實際只有 30 分鐘 → 結束時間取 min(開始+週期, 16:00)。
    """
    mins = _IV_MIN.get(interval)
    if mins is None:
        return False
    ny  = now_ny or datetime.now(ZoneInfo("America/New_York"))
    bts = (bar_ts.tz_convert("America/New_York") if bar_ts.tzinfo
           else bar_ts.tz_localize("America/New_York"))
    end = min(bts + pd.Timedelta(minutes=mins), bts.normalize() + pd.Timedelta(hours=16))
    return pd.Timestamp(ny) < end

def market_state(now_ny=None):
    """美股目前狀態（以美東時間判斷）。"""
    ny = now_ny or datetime.now(ZoneInfo("America/New_York"))
    if ny.weekday() >= 5:
        return "休市"
    t = ny.time()
    if t < dtime(9, 30):  return "盤前"
    if t < dtime(16, 0):  return "盤中"
    return "盤後"

def live_quote(df_raw, df_closed, interval="1d", now_ny=None):
    """
    日/週/月線：被 drop_forming_bar 排除的「形成中」那根 → 即時報價（僅供顯示，不納入訊號）。
    若最後一根本來就已收盤（沒被排除），回傳 None。
    """
    if df_raw is None or df_closed is None or len(df_closed) == 0 or len(df_raw) <= len(df_closed):
        return None
    r   = df_raw.iloc[-1]
    ref = float(df_closed["Close"].iloc[-1])
    px  = float(r["Close"])
    macd, _, hist = calc_macd(df_raw["Close"])
    return {
        "date": df_raw.index[-1], "price": px, "open": float(r["Open"]),
        "high": float(r["High"]), "low": float(r["Low"]), "volume": float(r["Volume"]),
        "ref_close": ref, "ref_date": df_closed.index[-1],
        "chg": px - ref, "pct": (px / ref - 1) * 100 if ref else 0.0,
        "macd": float(macd.iloc[-1]), "hist": float(hist.iloc[-1]),
        "state": market_state(now_ny),
        "unit": {"1d": "今日", "1wk": "本週", "1mo": "本月"}.get(interval, "目前"),
    }

def live_row_html(lq):
    """已收盤表格下方的『形成中』即時列（獨立小表，視覺上與已收盤資料區隔）。"""
    if not lq:
        return ""
    cc = "cell-pos" if lq["chg"] >= 0 else "cell-neg"
    hc = "cell-pos" if lq["hist"] >= 0 else "cell-neg"
    mc = "cell-pos" if lq["macd"] >= 0 else "cell-neg"
    return (
        f'<div style="margin:6px 0 2px;font-size:12px;color:#8a6d1d">'
        f'⏳ {lq["unit"]}{lq["state"]}・尚未收盤的預覽（不納入上表與任何訊號判定）</div>'
        f'<table class="macd-table" style="opacity:0.92"><thead><tr>'
        f'<th>形成中</th><th>即時價</th><th>較最新收盤</th><th>MACD(預覽)</th><th>Hist(預覽)</th>'
        f'<th>高 / 低</th><th>累計量</th></tr></thead><tbody><tr style="background:#fff8e6">'
        f'<td>{lq["date"]:%m/%d} ⏳</td><td><b>{lq["price"]:.2f}</b></td>'
        f'<td class="{cc}">{lq["chg"]:+.2f}（{lq["pct"]:+.2f}%）</td>'
        f'<td class="{mc}">{lq["macd"]:+.3f}</td><td class="{hc}">{lq["hist"]:+.3f}</td>'
        f'<td>{lq["high"]:.2f} / {lq["low"]:.2f}</td><td>{lq["volume"]/1e6:.1f}M</td>'
        f'</tr></tbody></table>')

def render_table(df_t):
    cols = ["日線","收盤","成交量","MACD","Hist","狀態","下一交易日","D+1","D+2","D+3"]
    hdr  = "".join(f"<th>{c}</th>" for c in cols)
    body = ""
    for _, r in df_t.iterrows():
        hc = "cell-pos" if r["_h"]>=0 else "cell-neg"
        mc = "cell-pos" if float(r["MACD"].replace("+",""))>=0 else "cell-neg"
        body += f"""<tr>
            <td>{r['日線']}</td><td>{r['收盤']}</td><td>{r['成交量']}</td>
            <td class="{mc}">{r['MACD']}</td>
            <td class="{hc}">{r['Hist']}</td>
            <td>{badge_html(r['狀態'])}</td>
            <td>{nd_badge(r['下一交易日'])}</td>
            {pc(r['D+1'])}{pc(r['D+2'])}{pc(r['D+3'])}
        </tr>"""
    return f'<table class="macd-table"><thead><tr>{hdr}</tr></thead><tbody>{body}</tbody></table>'


# ══════════════════════════════════════════════════════════════
# v3.5 近 10 根 K 線 MACD 圖解：價格＋成交量＋Histogram（四色動能）＋MACD/Signal＋D+1~D+3 外推
# ══════════════════════════════════════════════════════════════
_H_UP_STRONG, _H_UP_WEAK = "#1f9d55", "#9fd8b4"      # Hist>0：增強／減弱
_H_DN_STRONG, _H_DN_WEAK = "#c0392b", "#f0a8a0"      # Hist<0：加深／收斂

def _hist_color(h, hp):
    """Hist 四色：正且放大＝深綠、正但縮小＝淺綠、負且加深＝深紅、負但收斂＝淺紅。"""
    if h >= 0:
        return _H_UP_STRONG if (hp is None or h >= hp) else _H_UP_WEAK
    return _H_DN_STRONG if (hp is None or h <= hp) else _H_DN_WEAK

def macd10_legend_html():
    chip = lambda c, t: (f'<span style="display:inline-block;width:11px;height:11px;background:{c};'
                         f'border-radius:2px;margin:0 4px -1px 10px"></span>{t}')
    return ('<div style="font-size:12px;color:#555;margin:2px 0 4px">Histogram 顏色：'
            + chip(_H_UP_STRONG, "多頭動能增強") + chip(_H_UP_WEAK, "多頭動能減弱")
            + chip(_H_DN_STRONG, "空頭動能加深") + chip(_H_DN_WEAK, "空頭動能收斂")
            + '<span style="margin-left:12px;color:#888">▨ 斜線＝D+1~D+3 外推（僅供參考）</span></div>')

def macd10_summary(hist, macd, signal, sts):
    """用 2～3 句白話說明近 10 根的動能狀態。hist/macd/signal 為完整序列，sts 為近 n 根狀態。"""
    h, hp = float(hist.iloc[-1]), float(hist.iloc[-2]) if len(hist) > 1 else float(hist.iloc[-1])
    m, s = float(macd.iloc[-1]), float(signal.iloc[-1])
    d = hist.diff().dropna()
    streak = 0
    if len(d):
        sign = d.iloc[-1] >= 0
        for v in d.iloc[::-1]:
            if (v >= 0) == sign: streak += 1
            else: break
    rising = h >= hp
    if h >= 0:
        mom = "多頭動能增強" if rising else "多頭動能減弱（上漲力道在縮）"
    else:
        mom = "空頭動能收斂（跌勢放緩）" if rising else "空頭動能加深"
    parts = [f"Hist {h:+.3f}，位於零軸{'上方' if h >= 0 else '下方'}，連續 {streak} 根{'放大' if rising else '縮小'}→ **{mom}**；"
             f"MACD 在 Signal {'上方' if m >= s else '下方'}，MACD {'高於' if m >= 0 else '低於'}零軸。"]
    ev = [(len(sts) - 1 - i, x) for i, x in enumerate(sts) if x in ("Histogram翻正", "Histogram翻負", "MACD金叉確認")]
    if ev:
        ago, name = ev[-1]
        parts.append(f"最近一次轉折：{name}（{'本根' if ago == 0 else f'{ago} 根前'}）。")
    if len(hist) >= 3:
        d1, d2, d3 = predict_next3(hist)
        sg = lambda v: "正" if v >= 0 else "負"
        trend = ("維持為正" if all(v >= 0 for v in (d1, d2, d3)) else
                 "維持為負" if all(v < 0 for v in (d1, d2, d3)) else
                 f"由{sg(h)}轉{sg(d3)}")
        parts.append(f"外推：D+1 {d1:+.3f} → D+2 {d2:+.3f} → D+3 {d3:+.3f}（{trend}；用最近 3 根斜率外推，僅供參考）。")
    return "".join(parts)

def build_macd10_chart(df, macd, signal, hist, sts, n=10, forming=False, intraday=False):
    tail = df.tail(n)
    k = len(tail)
    fmtx = "%m/%d %H:%M" if intraday else "%m/%d"
    labels = [t.strftime(fmtx) for t in tail.index]
    if len(set(labels)) < len(labels):
        labels = [f"{l} #{i}" for i, l in enumerate(labels)]
    if forming:
        labels[-1] += " ⏳"
    fc = ["D+1", "D+2", "D+3"] if len(hist) >= 3 else []
    xall = labels + fc

    h_t, m_t, s_t = hist.tail(k), macd.tail(k), signal.tail(k)
    h_prev = hist.shift(1).tail(k)
    close, opn, vol = tail["Close"].astype(float), tail["Open"].astype(float), tail["Volume"].astype(float)
    sts = list(sts)[-k:]

    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.035,
                        row_heights=[0.34, 0.16, 0.50])
    # ① 價格（折線＋漲跌色點）
    prev_c = close.shift(1)
    pcol = ["#8a8a8a" if pd.isna(p) else ("#1f9d55" if c >= p else "#c0392b") for c, p in zip(close, prev_c)]
    fig.add_trace(go.Scatter(x=labels, y=close, mode="lines+markers", showlegend=False,
                             line=dict(color="#1b3a5c", width=2), marker=dict(size=8, color=pcol, line=dict(color="#fff", width=1)),
                             hovertemplate="%{x}<br>收盤 %{y:.2f}<extra></extra>"), row=1, col=1)
    fig.add_annotation(x=labels[-1], y=float(close.iloc[-1]), text=f"{close.iloc[-1]:.2f}", showarrow=False,
                       yshift=14, font=dict(size=11, color="#1b3a5c"), row=1, col=1)
    # ② 成交量（漲＝綠、跌＝紅，量縮淡色）
    vcol = ["rgba(31,157,85,0.55)" if c >= o else "rgba(192,57,43,0.55)" for c, o in zip(close, opn)]
    fig.add_trace(go.Bar(x=labels, y=vol, marker_color=vcol, showlegend=False,
                         customdata=[fmt_vol(v) for v in vol],
                         hovertemplate="%{x}<br>成交量 %{customdata}<extra></extra>"), row=2, col=1)
    vavg = float(vol.mean())
    fig.add_hline(y=vavg, line=dict(color="#999", width=1, dash="dot"), row=2, col=1)
    fig.add_annotation(xref="x2 domain", x=0.0, y=vavg, text="10 根均量", showarrow=False, xanchor="left",
                       yanchor="bottom", font=dict(size=9, color="#888"), row=2, col=1)
    # ③ Histogram（四色）＋ MACD / Signal
    hcols = [_hist_color(float(h), None if pd.isna(p) else float(p)) for h, p in zip(h_t, h_prev)]
    opac = [1.0] * k
    if forming:
        opac[-1] = 0.55
    fig.add_trace(go.Bar(x=labels, y=h_t, marker=dict(color=hcols, opacity=opac), showlegend=False,
                         text=[f"{v:+.3f}" for v in h_t], textposition="outside", textfont=dict(size=9),
                         customdata=sts, cliponaxis=False,
                         hovertemplate="%{x}<br>Hist %{y:+.3f}<br>%{customdata}<extra></extra>"), row=3, col=1)
    fig.add_trace(go.Scatter(x=labels, y=m_t, mode="lines+markers", name="MACD",
                             line=dict(color="#1b7fd9", width=1.8), marker=dict(size=5),
                             hovertemplate="%{x}<br>MACD %{y:+.3f}<extra></extra>"), row=3, col=1)
    fig.add_trace(go.Scatter(x=labels, y=s_t, mode="lines+markers", name="Signal",
                             line=dict(color="#e07b00", width=1.8, dash="dot"), marker=dict(size=5),
                             hovertemplate="%{x}<br>Signal %{y:+.3f}<extra></extra>"), row=3, col=1)
    # 轉折標記
    tag = {"Histogram翻正": ("翻正 ▲", "#1f9d55"), "Histogram翻負": ("翻負 ▼", "#c0392b"),
           "MACD金叉確認": ("金叉 ▲", "#1f9d55")}
    for lab, st_, hv in zip(labels, sts, h_t):
        if st_ in tag:
            t, c = tag[st_]
            fig.add_annotation(x=lab, y=float(hv), text=t, showarrow=True, arrowhead=2, arrowcolor=c, ax=0,
                               ay=(-38 if hv >= 0 else 38), font=dict(size=10, color=c), row=3, col=1)
    # D+1~D+3 外推（斜線）
    if fc:
        d1, d2, d3 = predict_next3(hist)
        fv = [float(d1), float(d2), float(d3)]
        fcol = [_H_UP_STRONG if v >= 0 else _H_DN_STRONG for v in fv]
        fig.add_trace(go.Bar(x=fc, y=fv, showlegend=False, text=[f"{v:+.3f}" for v in fv],
                             textposition="outside", textfont=dict(size=9, color="#666"), cliponaxis=False,
                             marker=dict(color=["rgba(255,255,255,0)"] * 3, pattern=dict(shape="/", fgcolor=fcol, size=6),
                                         line=dict(color=fcol, width=1.2)),
                             hovertemplate="%{x}<br>外推 Hist %{y:+.3f}<extra></extra>"), row=3, col=1)
        fig.add_vrect(x0=k - 0.5, x1=k + 2.5, fillcolor="rgba(150,150,150,0.10)", line_width=0, layer="below",
                      row=3, col=1)
        fig.add_annotation(x=fc[1], y=1.0, yref="y3 domain", text="外推（參考）", showarrow=False,
                           font=dict(size=10, color="#888"), yanchor="bottom", row=3, col=1)
    fig.add_hline(y=0, line=dict(color="#555", width=1), row=3, col=1)

    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0", height=600, bargap=0.28,
        font=dict(family="IBM Plex Mono, Noto Sans TC", color="#2c2c2c", size=11),
        margin=dict(l=10, r=10, t=26, b=10),
        legend=dict(orientation="h", x=0.0, xanchor="left", y=0.485, yanchor="bottom", font=dict(size=11)),
        xaxis3=dict(type="category", categoryorder="array", categoryarray=xall),
        xaxis=dict(type="category", categoryorder="array", categoryarray=xall),
        xaxis2=dict(type="category", categoryorder="array", categoryarray=xall))
    fig.update_xaxes(gridcolor="#eee8dc", showticklabels=False, row=1, col=1)
    fig.update_xaxes(gridcolor="#eee8dc", showticklabels=False, row=2, col=1)
    fig.update_xaxes(gridcolor="#eee8dc", tickangle=0, row=3, col=1)
    fig.update_yaxes(gridcolor="#e8e3da", title_text="收盤", title_font=dict(size=10), row=1, col=1)
    fig.update_yaxes(gridcolor="#e8e3da", title_text="量", title_font=dict(size=10), row=2, col=1)
    fig.update_yaxes(gridcolor="#e8e3da", title_text="MACD", title_font=dict(size=10),
                     zeroline=False, row=3, col=1)
    return fig


# ══════════════════════════════════════════════════════════════
# Telegram
# ══════════════════════════════════════════════════════════════
# ── v2.4 排序比較 + 深度分析 Prompt 產生器 ──────────────────────
_LEVEL_RANK = {"red": 2, "yellow": 1, None: 0}

def leaning(r):
    """未達警報門檻時的潛在傾向：比較底層多/空分數（非正式訊號，僅供排序參考）"""
    bp, sp = r.get("bull_pts", 0), r.get("bear_pts", 0)
    if bp == 0 and sp == 0:
        return None
    return "bear" if sp >= bp else "bull"

def rank_key(r):
    """
    排序鍵（由粗到細）：
      1. 正式警報等級（紅>橙>無）
      2. 正式警報分數
      3. 底層潛在傾向分（即使未觸發警報，分數越高代表方向性越強）
         → 這一層修正「大時框很少翻轉 → 全部靜默 → 排序退化成輸入順序」的問題
      4. 同分時空頭優先（風險優先顯示）
    """
    lvl     = _LEVEL_RANK.get(r["level"], 0)
    pts     = r["pts"]
    sub     = max(r.get("bull_pts", 0), r.get("bear_pts", 0))
    eff_dir = r["direction"] or leaning(r)
    return (lvl, pts, sub, 1 if eff_dir == "bear" else 0)

# ── v3.1：週線否決 vs 日線「接近底部」的平衡規則 ──────────────────
# 「接近底部」＝ STATUS_NEXT_DAY 對狀態「跌勢放緩」的下一交易日解讀，
# 只代表下跌動能收斂（預期性訊號），不是反轉確認。
_ANTICIPATORY_BOTTOM = {"跌勢放緩", "空頭減弱", "接近金叉"}          # 預期性：只能觀察
_CONFIRMED_FLIP      = {"Histogram翻正", "MACD金叉確認", "多頭開始回補"}  # 已發生：可做反彈單

def weekly_gate_note(r):
    """
    依「週線背景 × 主時框最新狀態」回傳一行給 AI 的硬性指令；不需提示時回傳 None。
    原則：週線決定能不能做（倉位上限），日線只決定上限內何時做；不做加權平均。
    """
    wk = (r.get("setup") or {}).get("weekly")
    if not wk:
        return None
    rows = r.get("macd_rows") or []
    st_  = rows[-1]["status"] if rows else ""
    nxt  = STATUS_NEXT_DAY.get(st_, ("", ""))[0]
    rv   = r.get("rvol")
    rv_ok = rv is not None and rv >= 1.5
    tag  = f"週線{wk['label']}（{wk['score']}分）× 主時框狀態「{st_}」" + (f"（下一交易日：{nxt}）" if nxt else "")
    if wk["label"] == "走弱":
        if st_ in _ANTICIPATORY_BOTTOM:
            return (f"- ⛔ 週線否決｜{tag}：預期性底部訊號不足以推翻週線 → 結論必須是「不買、列入觀察」，"
                    "倉位 0；禁止輸出趨勢多單或『買入』。僅在日線 Hist 實際翻正後才重新評估。")
        if st_ in _CONFIRMED_FLIP:
            return (f"- ⚠️ 週線否決（反彈單例外）｜{tag}：只允許「反彈單」，倉位上限 1/3"
                    + ("（RVOL≥1.5 已達標，站上 VWAP 可加至 1/2）" if rv_ok
                       else "（RVOL 未達 1.5，維持 1/3 以下或放棄）")
                    + "；止損 −0.75×ATR，目標＝最近壓力位/VWAP，日線 Hist 再轉負即出場，不留倉過週末，"
                    "不得稱為趨勢反轉。")
        return f"- ⛔ 週線走弱｜{tag}：不買；多單僅作觀察，空方訊號按原規則解讀。"
    if wk["label"] == "盤整" and (st_ in _ANTICIPATORY_BOTTOM or st_ in _CONFIRMED_FLIP):
        return (f"- 🟡 週線盤整｜{tag}：只給「輕倉」，倉位上限 1/2；預期性訊號須等日線翻正才進場。")
    return None


def build_analysis_prompt(rank_data, main_tf, trigger_tf,
                          chain_tfs=None, confirm_tfs=None, plan_style=None):
    """
    產生可直接貼給任意 AI（ChatGPT / Claude / Gemini 等）的深度分析 Prompt。
    本系統只做「技術面 + 量能」的程式化判定；Prompt 的用途是請另一個 AI
    補上本系統做不到的部分：基本面、新聞事件、產業比較、情緒面交叉驗證。

    v2.11：內容為歷代版本的「超集」──舊版所有段落/欄位原樣保留，另補上
    系統設定、評分規則、各時框完整明細、量能/VWAP、斐波那契全部位、
    交易建議與 ATR 參考位、主時框近 10 根 MACD 表、輸出格式要求。
    """
    if not rank_data:
        return ""
    ranked = sorted(rank_data, key=rank_key, reverse=True)
    ny   = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")
    syms = "、".join(r["symbol"] for r in ranked)

    def sg(v, d=3):          # 帶正負號的數字，None 顯示為 —
        return "—" if v is None else f"{v:+.{d}f}"

    L = []
    L.append(f"# 股票技術面排行分析請求（數據時間：{ny}）")
    L.append("")
    L.append("以下是我用自建的 MACD 瀑布傳導 + RVOL/VWAP/斐波那契 量能計分系統，")
    L.append(f"對多支股票在 {main_tf} 主時框、{trigger_tf} 觸發時框下跑出的技術面排行結果。")
    _vk = next((r.get("vwap_kind") for r in rank_data if r.get("vwap_kind")), None)
    if _vk:
        L.append(f"（VWAP 定義：{_vk}；日內為當日錨定，日/週線為 20 期滾動成交量加權均價）")

    # ── 系統設定 ───────────────────────────────────────────
    L.append("")
    L.append("## 系統設定")
    L.append(f"- 標的（{len(ranked)} 支）：{syms}")
    L.append(f"- 主時框：{main_tf}｜觸發時框：{trigger_tf}")
    if chain_tfs:
        L.append("- 傳導鏈（由小到大）：" + " → ".join(chain_tfs))
    if confirm_tfs:
        L.append("- 確認時框：" + "、".join(confirm_tfs))
    if plan_style:
        L.append(f"- 交易建議風格：{plan_style}"
                 "（穩健＝等收盤確認、1.5×ATR 止損；激進＝訊號 bar 即進場、1.0×ATR 止損）")
    if rank_data and any(r.get("setup") for r in rank_data):
        L.append("- 買點掃描資料：週線（2 年）、日線（1 年）、4H（由 1h 合成，美股每日 2 根）")
    L.append("- 訊號判定包含尚未收盤的最新 K 線：盤中數值與訊號可能隨價格改變甚至消失，"
             "請勿當成收盤確認；未收盤時量能不做「縮量」扣分" if INCLUDE_FORMING else
             "- 所有訊號判定只用「已收盤」K 線")
    L.append("- Hist＝MACD 柱狀圖；D+1/D+2/D+3＝以最近 3 根線性外推的未來 3 根預測值")

    # ── 評分規則 ───────────────────────────────────────────
    L.append("")
    L.append("## 評分規則（請據此解讀分數）")
    L.append("- 事件分：Histogram 翻轉 +2｜D+1 預測翻轉 +1｜動能加速（連 3 根遞減/遞增且幅度 >1.5σ）+2｜開盤缺口 ≥1.5% +3")
    L.append("- 確認時框同向：每個 +1")
    L.append("- 量能（依最新 K 線陰/陽記方向）：RVOL ≥2.5 +3｜1.5–2.5 +1｜<0.8 −2（縮量壓制訊號）")
    L.append("- VWAP 位置：價格在 VWAP 下方 → 空方 +1；上方 → 多方 +1")
    L.append("- 斐波那契：價格距 38.2/50/61.8/78.6% 任一回撤位 ≤0.5×ATR → 該位為支撐＝多方加分、為壓力＝空方加分；61.8% +2、其餘 +1")
    L.append("- 缺口新鮮度：日內缺口只在「發生當日盤中」計分；盤前/盤後/隔日看到的舊缺口只顯示、不計分")
    L.append("- 品質閘門：紅色警報須「多數確認時框同向」或「放量（RVOL≥1.5）」其一；逆大時框又沒量 → 降為橙色觀察")
    L.append(f"- 判定：必須先有至少一個「事件分」才能發警報（確認同向/量能/VWAP/斐波那契只能加成、不能單獨發起）；"
             f"≥{ALERT_RED} 分＝🔴 紅色警報、{ALERT_YELLOW}–{ALERT_RED-1} 分＝🟠 橙色觀察、<{ALERT_YELLOW} 分＝靜默；"
             "無正式警報時改用「潛在傾向分」（底層多/空分數）排序")

    L.append("")
    L.append("## 斐波那契買點掃描規則（週線定方向｜日線找位置｜4H 確認入場）")
    L.append("- 規則 A（週線）：5 項計分——收盤>20週EMA、10週EMA>20週EMA、20週EMA 向上、週MACD Hist>0、"
             "高低點結構 HH+HL（+1）/ LH+LL（−1）；≥4 分＝上升、≤1 分＝走弱、其餘＝盤整。"
             "週線走弱時，日線即使回到 61.8% 也不判買入；週線盤整只給「輕倉」等級。")
    L.append("- 規則 B（日線）：用 ZigZag（反轉門檻＝N×日線ATR）自動識別擺動高低點，取最近一個幅度 ≥ M×ATR 的"
             "上升波段 A（低）→ B（高）；回調區＝38.2%～61.8%，深回調區＝61.8%～78.6%（需 4/4 確認），"
             ">78.6% 視為過深，收盤跌破 A 波段失效。延伸目標：127.2% / 161.8%（由 A 往上量）。")
    L.append("- 規則 C（4H 確認，含未收盤 4H）：①轉強 K 線（收陽並突破前根高點／陽包陰／長下影錘子線）"
             "②成交量 ≥ 同類 4H 均量 1.2× 且收陽 ③收盤站上 4H EMA20 ④回調區內有已守住的日線前期支撐。"
             "回調區須 4 項中至少 3 項（且必含轉強 K 線）才判「入場確認」，否則續等。")
    L.append("- 爆升前：以 20 日高（Donchian）判斷——收盤突破 20 日高且 RVOL≥1.5＝突破成立；"
             "貼近 20 日高、近 8 日區間 ≤2.5×ATR、且低點抬高或量縮＝蓄勢待突破（觸發價＝20 日高＋0.1×ATR）。")
    L.append("- 止損＝回調低點 −0.5×日線ATR；T1＝波段高點 B，T2/T3＝127.2%/161.8% 延伸。")

    L.append("")
    L.append("## 週線與日線訊號衝突時的平衡規則（硬性，優先於其他加分項）")
    L.append("核心原則：週線決定「能不能做」（倉位上限），日線決定「在上限內何時做」。"
             "兩者衝突時不得加權平均成「中性」，一律由週線否決。")
    L.append("- 名詞對照：表格中「下一交易日：接近底部」＝主時框狀態「跌勢放緩」（Hist<0 且絕對值縮小），"
             "只代表下跌動能收斂的預期性訊號，不是反轉確認；趨勢下跌中會反覆出現。")
    L.append("")
    L.append("| 週線 | 主時框日線狀態 | 結論 | 倉位上限 |")
    L.append("|---|---|---|---|")
    L.append("| 走弱 | 跌勢放緩／空頭減弱／接近金叉（預期性） | 不買，只列觀察 | 0 |")
    L.append("| 走弱 | Hist 已翻正／金叉確認，且 RVOL≥1.5 | 反彈單（非趨勢單） | 1/3 |")
    L.append("| 走弱 | 同上，且價格站上 VWAP | 反彈單 | 1/2 |")
    L.append("| 週線 Hist 收斂（跌幅放緩，尚未翻正） | 預期性底部訊號 | 到位待確認，等日線翻正再試探 | 1/3 |")
    L.append("| 盤整 | 預期性或已翻正 | 輕倉 | 1/2 |")
    L.append("| 上升 | 預期性底部訊號 | 正式買點（仍須 4H 確認） | 依原計畫 |")
    L.append("- 反彈單紀律：止損＝入場價 −0.75×ATR（比一般 1.5×ATR 更緊）；目標＝最近壓力位或日線 VWAP，"
             "不等趨勢延續；日線 Hist 再轉負即出場，不留倉過週末；"
             "週線 Hist 連續 2 根收斂，才可從「反彈單」升級為正常倉位。")
    L.append("- 理由（請在回答中遵守）：週線一根＝5 個交易日資訊，日線近 10 根只涵蓋約 2 週，樣本短、噪音大；"
             "週線下跌中做多的賠率天然偏差——賺的是反彈幅度，賠的是趨勢延續。")
    L.append("- 若你（AI）認為某檔應推翻上述規則，必須明確指出具體依據（例如基本面催化劑、週線結構已實際反轉），"
             "並仍須遵守對應的倉位上限；不可只因日線指標好看就給出滿倉買入。")

    # ── 分析任務（原 1–4 項原樣保留，新增 5–7 項）──────────
    L.append("")
    L.append("請你在此技術面基礎上，補充做以下深度分析：")
    L.append("1. 逐一檢查近期基本面／財報／新聞事件，是否與技術面訊號吻合或衝突")
    L.append("2. 若有多支同向訊號，比較哪一支的風險報酬比最佳，並說明原因")
    L.append("3. 指出技術面看似強烈、但基本面有潛在風險的標的（反之亦然）")
    L.append("4. 給出這批股票的優先順序建議（若只能選 1–2 支操作）")
    L.append("5. 驗證各標的的斐波那契關鍵位、VWAP、ATR 止損/目標是否合理，必要時給出你認為更好的進場、止損、目標價位")
    L.append("6. 檢查各時框 Histogram 是否有方向衝突或背離（例如大時框多、小時框空），並說明應以哪個時框為主")
    L.append("7. 針對下一個交易日，給出情境推演（上漲／盤整／下跌各自的觸發條件與關鍵價位）")
    L.append("8. 逐檔套用上方「週線與日線訊號衝突時的平衡規則」，標明每檔屬於哪一列、倉位上限為何；"
             "凡標註「週線否決」的標的，不得列為買入推薦")
    L.append("")
    L.append("輸出要求：請用繁體中文；先給一張總結表"
             "（代碼｜方向｜週線背景｜進場價｜止損價｜目標價｜倉位上限｜風險報酬比｜信心）再逐檔說明；"
             "請給出具體價位與明確方向，避免模稜兩可的描述。")

    # ── 排行結果 ───────────────────────────────────────────
    L.append("")
    L.append("## 排行結果（依警報等級與評分排序；無正式警報時退回「潛在傾向分」排序）")
    all_silent = all(r["pts"] == 0 for r in ranked)
    if all_silent:
        L.append("")
        L.append("⚠️ 注意：這批標的目前都沒有觸發正式警報（大時框較少翻轉是正常現象），"
                  "下表的「方向/評分」是尚未達門檻的潛在傾向分，僅供參考，"
                  "請勿當作已確認的技術訊號來解讀。")
    L.append("")
    L.append("| 排名 | 代碼 | 方向 | 等級 | 評分 | 多/空潛在分 | 收盤 | ATR% | 趨勢 | RVOL | VWAP位置 | 斐波那契 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(ranked, 1):
        eff_dir = r["direction"] or leaning(r)
        sub     = max(r.get("bull_pts", 0), r.get("bear_pts", 0))
        dirn  = {"bear":"🔴空頭","bull":"🟢多頭",None:"⚪中性"}.get(eff_dir,"⚪中性")
        if not r["direction"] and eff_dir:
            dirn += "(潛在)"
        lvl   = {"red":"紅色警報","yellow":"橙色觀察",None:"靜默"}.get(r["level"],"靜默")
        score_disp = r["pts"] if r["pts"] else f"潛在{sub}"
        rvol  = f"{r['rvol']:.2f}×" if r.get("rvol") is not None else "—"
        if r.get("vwap") and r.get("below_vwap") is not None:
            vwapp = (f"{'下方' if r['below_vwap'] else '上方'} "
                     f"{abs(r.get('close_c', r['close'])/r['vwap']-1)*100:.2f}%（{r['vwap']:.2f}）")
        else:
            vwapp = "—"
        fibp = (f"{r['fib']['nearest_ratio']*100:.1f}%{r['fib']['role']}"
                f"({r['fib']['nearest_level']:.2f}，{r['fib']['dist_pct']:+.2f}%)"
                if r.get("fib") else "—")
        L.append(f"| {i} | {r['symbol']} | {dirn} | {lvl} | {score_disp} | "
                  f"{r.get('bull_pts',0)}/{r.get('bear_pts',0)} | "
                  f"{r['close']:.2f} | {r['atr_pct']:.2f}% | {r['trend']} | {rvol} | {vwapp} | {fibp} |")

    # ── 週線否決清單（程式已判定，AI 須遵守）─────────────────
    _gates = [(r["symbol"], weekly_gate_note(r)) for r in ranked]
    _gates = [(s_, g) for s_, g in _gates if g]
    if _gates:
        L.append("")
        L.append("## 週線否決檢查（程式依規則判定，請逐檔遵守）")
        for s_, g in _gates:
            L.append(g.replace("- ", f"- **{s_}**：", 1))

    # ── 斐波那契買點掃描總表 ───────────────────────────────
    _sres = {r["symbol"]: r.get("setup") for r in ranked if r.get("setup")}
    if _sres:
        L.append("")
        L.append("## 斐波那契買點掃描（依狀態優先序；週線定方向｜日線找位置｜4H 確認）")
        L.append("")
        _rows = setup_table_rows(_sres)
        _cols = list(_rows[0].keys())
        L.append("| " + " | ".join(_cols) + " |")
        L.append("|" + "|".join(["---"] * len(_cols)) + "|")
        for _r in _rows:
            L.append("| " + " | ".join(str(_r[c]) for c in _cols) + " |")

    # ── 各標的技術細節 ─────────────────────────────────────
    L.append("")
    L.append("## 各標的技術細節")
    for r in ranked:
        trig = r.get("trig") or {}
        L.append(f"\n### {r['symbol']}")

        # 價格 / ATR
        pp = [f"主時框({main_tf})最新收盤 {r['close']:.2f}"]
        if r.get("close_c") is not None:
            pp.append(f"觸發時框訊號用價 {r['close_c']:.2f}")
        if trig.get("close") is not None:
            pp.append(f"觸發時框即時價 {trig['close']:.2f}")
        if r.get("live"):
            lq = r["live"]
            pp.append(f"主時框{lq['unit']}{lq['state']}即時價 {lq['price']:.2f}"
                      f"（較最新收盤 {lq['chg']:+.2f}／{lq['pct']:+.2f}%，未收盤）")
        pp.append(f"主時框 ATR {r['atr']:.3f}（{r['atr_pct']:.2f}%）")
        if trig.get("atr"):
            pp.append(f"觸發時框 ATR {trig['atr']:.3f}")
        L.append("- 價格與波動：" + "｜".join(pp))
        L.append(f"- 多空潛在分：多 {r.get('bull_pts',0)}｜空 {r.get('bear_pts',0)}"
                 f"｜確認時框同向 {r['score']}/{r['max']}")

        if r.get("verdict"):
            L.append("- 綜合判斷（規則式，大方向／短線／動作）：")
            for _v in r["verdict"][1:]:
                L.append(f"  - {_v.strip()}")

        # 舊版既有段落（原樣保留）
        if r["atype"]:
            L.append(f"- 判定：{r['atype']}")
        if r.get("detail"):
            L.append(f"- 評分依據：{'；'.join(r['detail'])}")
        if r.get("gap_pct") is not None and abs(r["gap_pct"]) >= 0.003:
            L.append(f"- 開盤缺口：{r['gap_pct']*100:+.2f}%")

        # 量能與位置
        vp = []
        if r.get("rvol") is not None:
            rv  = r["rvol"]
            tag = "機構級" if rv >= 2.5 else ("放量" if rv >= 1.5 else (
                "累計中" if trig.get("partial") else ("縮量" if rv < 0.8 else "正常")))
            vp.append(f"RVOL {rv:.2f}×（{tag}）")
        if r.get("vwap") and r.get("below_vwap") is not None:
            cc = r.get("close_c", r["close"])
            vp.append(f"{r.get('vwap_kind') or 'VWAP'} {r['vwap']:.2f}，訊號用價 {cc:.2f} 在"
                      f"{'下方' if r['below_vwap'] else '上方'} {abs(cc/r['vwap']-1)*100:.2f}%")
        if vp:
            L.append("- 量能與位置：" + "｜".join(vp))

        # 支撐／阻力面板（主時框）
        _s = r.get("srp")
        if _s:
            _t = _s["table"]
            L.append(f"- 支撐/阻力（主時框 {main_tf}，擺動點聚類；目前位置：{_s['pos']}）：")
            L.append("")
            L.append("| 類型 | 價位 | 距現價 | 距離(ATR) | 觸及次數 |")
            L.append("|---|---|---|---|---|")
            for _l in reversed(_t["R"]):
                L.append(f"| 阻力 {_l['tag']} | {_l['price']:.2f} | {_l['pct']:+.2f}% | {_l['atr']:.1f} | {_l['touches']} |")
            L.append(f"| 現價 | {_t['px']:.2f} | — | — | — |")
            for _l in _t["S"]:
                L.append(f"| 支撐 {_l['tag']} | {_l['price']:.2f} | {_l['pct']:+.2f}% | {_l['atr']:.1f} | {_l['touches']} |")
            L.append("")
            if _s.get("pivots"):
                _pv = _s["pivots"]
                L.append(f"- 樞軸點（前一根 K 線計算）：R2 {_pv['R2']:.2f}｜R1 {_pv['R1']:.2f}｜P {_pv['P']:.2f}｜"
                         f"S1 {_pv['S1']:.2f}｜S2 {_pv['S2']:.2f}")
            _rv = f"{_s['rvol']:.2f}×" if _s.get("rvol") is not None else "—"
            _av = (f"（量 {_s['vol']/1e6:.2f}M／均量 {_s['avg_vol']/1e6:.2f}M）" if _s.get("avg_vol") else "")
            L.append(f"- 主時框量價：RVOL {_rv}{_av}｜量價狀態 {_s['vp_state']}｜OBV {_s['obv']}")

        # 觸發時框明細
        if trig.get("valid"):
            L.append(f"- 觸發時框 {trigger_tf} Histogram：訊號用 {sg(trig.get('hist_c'))}"
                     f"（前根 {sg(trig.get('hist_c_prev'))}）｜最新 {sg(trig.get('hist'))}"
                     f"｜D+1 {sg(trig.get('d1'))} / D+2 {sg(trig.get('d2'))} / D+3 {sg(trig.get('d3'))}")
            fl = []
            if trig.get("accel_dn"): fl.append("空頭加速（>1.5σ）")
            if trig.get("accel_up"): fl.append("多頭加速（>1.5σ）")
            if trig.get("sigma"):    fl.append(f"Hist 滾動 σ={trig['sigma']:.3f}")
            if fl:
                L.append("- 觸發時框動能：" + "｜".join(fl))

        # 斐波那契（摘要原樣保留 + 全部位）
        fb = r.get("fib")
        if fb:
            sw = "上升段回撤" if fb["swing"] == "up" else "下降段反彈"
            L.append(f"- 斐波那契（{sw}）：區間 {fb['low']:.2f}～{fb['high']:.2f}；"
                     f"38.2%={fb['levels'][0.382]:.2f}、50%={fb['levels'][0.5]:.2f}、"
                     f"61.8%={fb['levels'][0.618]:.2f}；延伸 127.2%={fb['levels'][1.272]:.2f}、"
                     f"161.8%={fb['levels'][1.618]:.2f}")
            L.append("- 斐波那契全部位：" + "、".join(
                f"{x*100:.1f}%={fb['levels'][x]:.2f}" for x in (FIB_RETR + FIB_EXT)))
            L.append(f"- 斐波那契最近位：{fb['nearest_ratio']*100:.1f}%＝{fb['nearest_level']:.2f}"
                     f"（{fb['role']}，價格偏離 {fb['dist_pct']:+.2f}%）")

        # 斐波那契買點掃描（週線/日線/4H）
        L.extend(setup_prompt_lines(r.get("setup")))
        _g = weekly_gate_note(r)
        if _g:
            L.append(_g)

        # 各時框（舊版單行原樣保留 + 完整明細表）
        casc = r.get("cascade") or []
        if casc:
            tf_line = "、".join(
                f"{c['tf']}:{c['hist']:+.3f}(D+1 {c['d1']:+.3f})"
                for c in casc if c.get("hist") is not None
            )
            L.append(f"- 各時框 Histogram：{tf_line}")
            L.append("")
            L.append("| 時框 | 角色 | Hist(訊號用) | Hist(最新) | D+1 | D+2 | D+3 | 狀態 | 趨勢 | ATR |")
            L.append("|---|---|---|---|---|---|---|---|---|---|")
            for c in casc:
                L.append(f"| {c['tf']} | {c.get('role') or '—'} | {sg(c.get('hist'))} | "
                         f"{sg(c.get('hist_live'))} | {sg(c.get('d1'))} | {sg(c.get('d2'))} | "
                         f"{sg(c.get('d3'))} | {c.get('status') or '—'} | {c.get('trend') or '—'} | "
                         f"{('%.3f' % c['atr']) if c.get('atr') else '—'} |")
            L.append("")

        # 交易建議（有警報時）
        if r["alert"] and trig.get("valid"):
            style = plan_style or "穩健"
            plan  = build_trade_plan(r["direction"], r["level"], r["pts"], trig, style)
            if plan:
                L.append(f"- 交易建議（{style}）：")
                for p in plan:
                    if p.strip().startswith("【"):
                        continue
                    L.append(f"  - {p.strip()}")

        # ATR 參考位（無論有無警報，給具體價位）
        ap, px = trig.get("atr"), trig.get("close")
        if ap and px:
            L.append(f"- 日內參考位（觸發時框 ATR {ap:.3f}，以即時價 {px:.2f} 為基準）："
                     f"多單 止損 {px-1.5*ap:.2f}｜目標 {px+2.0*ap:.2f} / {px+3.5*ap:.2f}；"
                     f"空單 止損 {px+1.5*ap:.2f}｜目標 {px-2.0*ap:.2f} / {px-3.5*ap:.2f}")
        am, cm = r.get("atr"), r.get("close")
        if am and cm:
            L.append(f"- 波段參考位（主時框 {main_tf} ATR {am:.3f}，以收盤 {cm:.2f} 為基準）："
                     f"多單 止損 {cm-1.5*am:.2f}｜目標 {cm+2.0*am:.2f} / {cm+3.5*am:.2f}；"
                     f"空單 止損 {cm+1.5*am:.2f}｜目標 {cm-2.0*am:.2f} / {cm-3.5*am:.2f}")

        # 主時框近 10 根 K 線 MACD
        mrows = r.get("macd_rows") or []
        if mrows:
            L.append(f"- 主時框 {main_tf} 近 {len(mrows)} 根 K 線 MACD：")
            L.append("")
            L.append("| 日期 | 收盤 | 成交量 | MACD | Hist | 狀態 |")
            L.append("|---|---|---|---|---|---|")
            for m in mrows:
                L.append(f"| {m['date']} | {m['close']} | {m.get('volume', '—')} | {m['macd']} | {m['hist']} | {m['status']} |")
            L.append("")

    L.append("")
    L.append("---")
    L.append("以上數據為程式化技術指標計算結果，非投資建議；"
              "請結合你查得到的最新公開資訊進行判斷。")
    return "\n".join(L)


def higher_tfs(valid, confirm_tfs, trigger_tf):
    """大方向只看比觸發時框大的週期（最多取最大兩個）；沒有更大的就退回觸發時框本身。"""
    base = CASCADE_CHAIN.index(trigger_tf)
    ups = [t for t in CASCADE_CHAIN[base+1:] if t in confirm_tfs and t in valid]
    return [valid[t] for t in (ups[-2:] or [trigger_tf]) if t in valid]

def build_verdict(cascade, confirm_tfs, trigger_tf, resonance, setup=None, state=None):
    """
    v2.16 綜合判斷：把「大方向 / 觸發時框 / 買點掃描」放在一起給單一結論，
    避免同一則訊息一邊叫你空、一邊叫你等著買（空單目標常落在回調買入區裡）。
    規則式（非預測）：大方向＝確認時框中最大兩個的已收盤 Hist 正負。
    """
    valid = {r["tf"]: r for r in cascade if r.get("valid")}
    trig  = valid.get(trigger_tf)
    conf  = [valid[t] for t in confirm_tfs if t in valid]
    if not trig or not conf:
        return []
    h  = lambda r: r.get("hist_c", r["hist"])
    big   = higher_tfs(valid, confirm_tfs, trigger_tf)
    names = "/".join(r["tf"] for r in big)
    sg    = sum(1 if h(r) > 0 else -1 for r in big)
    big_dir   = "bull" if sg == len(big) else ("bear" if sg == -len(big) else "mixed")
    short_dir = "bull" if h(trig) > 0 else "bear"
    alert_dir = resonance.get("direction") if resonance.get("alert") else None
    hs   = " ".join(f"{r['tf']}{h(r):+.2f}" for r in big)

    zone_txt = None
    if setup and setup.get("zone") and setup.get("prio") not in (8, 9, 10):   # 過深／走弱／失效：不叫人等回調區
        zl, zh = setup["zone"]; zone_txt = f"{zl:.2f}～{zh:.2f}"
    s_prio = (setup or {}).get("prio", 11)

    L = ["\n【綜合判斷】"]
    bd = {"bull": "多頭", "bear": "空頭", "mixed": "分歧"}[big_dir]
    L.append(f"  大方向  {names} Hist（{hs}）→ {bd}")
    L.append(f"  短線    {trigger_tf} Hist {h(trig):+.3f} → {'偏多' if short_dir == 'bull' else '偏空'}"
             + (f"｜警報：{'空頭' if alert_dir == 'bear' else '多頭'}{'（紅）' if resonance.get('level') == 'red' else '（橙）'}"
                if alert_dir else "｜無警報"))

    if big_dir == "mixed":
        concl = "大時框方向分歧，沒有順勢優勢"
        act   = "降低倉位、不追單；等大時框同向，或等 4H 在關鍵位出現轉強/轉弱確認"
    elif big_dir == "bull" and short_dir == "bear":
        concl = f"屬大趨勢內的回調，不是趨勢反轉（{names} 動能仍向上）"
        if s_prio <= 2:
            act = "回調區已到位且 4H 確認 → 依【斐波那契買點】計畫做多，不追空"
        elif zone_txt:
            act = f"不追空（逆大趨勢、止損太近）；等價格回到 {zone_txt} 並出現 4H 轉強再買"
        else:
            act = "不追空；持多倉以回調低點為防守，等轉強再加碼"
        if alert_dir == "bear":
            act += f"。空頭警報僅供 {trigger_tf} 級別短打參考"
    elif big_dir == "bull" and short_dir == "bull":
        concl = "大小時框同向偏多（順勢）"
        act = ("順勢做多，依交易建議執行" if alert_dir == "bull" and resonance.get("level") == "red"
               else "持有；不追高，等回調買點或突破確認")
    elif big_dir == "bear" and short_dir == "bear":
        concl = "大小時框同向偏空（順勢）"
        act = "持多倉減倉/離場，不抄底；反彈至壓力位再評估"
    else:   # 大空、短多
        concl = f"屬下降趨勢內的反彈（{names} 動能仍向下）"
        act = "不追多；反彈至壓力位附近減倉，等大時框轉強再談做多"
    # 只有週線結構仍「上升」且波段未失效，才可以說是回調
    if big_dir == "bull" and short_dir == "bear":
        why = []
        wk = (setup or {}).get("weekly")
        if wk and wk["label"] != "上升":
            why.append(f"週線結構為{wk['label']}")
        if (setup or {}).get("broken"):
            why.append("日線波段已失效")
        if why:
            concl = f"{names} Hist 仍為正，但{'、'.join(why)}，不能認定只是回調"
            low = setup.get("pb_low")
            act = "不抄底、不加碼；持多倉" + (f"以 {low:.2f} 為防守，跌破減倉" if low else "收緊防守")
    L.append(f"  結論    {concl}")
    L.append(f"  動作    {act}")
    if big_dir == "bear" and ((setup or {}).get("plan") or {}).get("kind", "").startswith("回調買入"):
        L.append("  ⚠️ 下方斐波那契買入計畫與大方向相反；以本段「不抄底」為先")
    if big_dir == "mixed" and alert_dir:
        L.append(f"  ⚠️ 下方日內建議只依 {trigger_tf} 短線訊號，不改變本段「不追單」的判斷")
    missing = [t for t in confirm_tfs if t not in valid]
    if missing:
        L.append(f"  ⚠️ {'/'.join(missing)} 資料不足，未納入大方向與共振分母")
    plan = (setup or {}).get("plan") or {}
    if alert_dir == "bull" and plan.get("kind", "").startswith("等待回調"):
        L.append(f"  ⚠️ 追多只依 {trigger_tf} 短線訊號；日線斐波那契仍在等回調（預估進場 {plan['entry']:.2f}），"
                 "兩套計畫的進場與止損不可混用")
    if state and state != "盤中":
        L.append(f"  ⚠️ 目前{state}：開盤後待 {trigger_tf} 第一根收盤再確認，隔夜跳空可能改變以上判斷")
    return L

def _vwap_lines(direction, px, stop, vwap):
    """激進紅色警報的加倉／持倉處置：先看 VWAP 在價格哪一邊、有沒有超過止損。"""
    bear = direction == "bear"
    sign = -1 if bear else 1                        # 順勢方向
    add, hold = ("反抽", "持多倉") if bear else ("回踩", "持空倉")
    cross, out_ = ("跌破", "離場") if bear else ("站回", "回補")
    if not vwap:
        return ["  倉位      首倉全額", f"  {hold}    立即減半"]
    crossed = sign * (px - vwap) > 0                # 價格已越過 VWAP（順勢側）
    addable = crossed and sign * (vwap - stop) > 0  # VWAP 介於現價與止損之間才能加倉
    size = (f"  倉位      首倉全額；評分 ≥7 可於{add} VWAP {vwap:.2f} 加倉一次" if addable
            else "  倉位      首倉全額；不設 VWAP 加倉（VWAP 不在現價與止損之間）")
    exit_ = (f"  {hold}    價格已{cross} VWAP {vwap:.2f}，全部{out_}" if crossed
             else f"  {hold}    立即減半；{cross} VWAP {vwap:.2f} 全部{out_}")
    return [size, exit_]

def build_trade_plan(direction, level, pts, trig, style):
    """
    依警報方向/等級/風格產生交易建議。
    激進：訊號 bar 即進場、1.0×ATR 緊止損、允許加倉、含持倉處置
    穩健：等下一根收盤確認、1.5×ATR 止損
    ATR 一律用「觸發時框」的 ATR（日內訊號配日內止損距離）。
    """
    if not trig or not trig.get("valid"):
        return []
    px = trig.get("close")
    a  = trig.get("atr", 0)
    if not px or not a or a <= 0:
        return []
    kind = "波段" if trig.get("tf") in ("1d", "1w") else "日內"
    L = [f"\n【{kind}交易建議｜{style}（觸發時框 {trig.get('tf', '')} ATR）】"]

    if style == "激進":
        if direction == "bear":
            if level == "red":
                L += [
                    f"  空單進場  市價 {px:.2f}（訊號 bar 即進場，不等確認）",
                    f"  止損      {px + 1.0*a:.2f}（+1.0×ATR 觸發時框）",
                    f"  目標1     {px - 1.5*a:.2f}（-1.5×ATR，到手止損移保本）",
                    f"  目標2     {px - 3.0*a:.2f}（-3.0×ATR，追蹤出場）",
                    *_vwap_lines(direction, px, px + 1.0*a, trig.get("vwap")),
                ]
            else:
                L += [
                    f"  試探空單  ≤1/3 倉位 @ {px:.2f}",
                    f"  止損      {px + 0.75*a:.2f}（+0.75×ATR 收緊）",
                    "  升級      評分升至 ≥5 補至全倉；退回 <3 分立即平倉",
                ]
        else:  # bull
            if level == "red":
                L += [
                    f"  多單進場  市價 {px:.2f}（訊號 bar 即進場，不等確認）",
                    f"  止損      {px - 1.0*a:.2f}（-1.0×ATR 觸發時框）",
                    f"  目標1     {px + 1.5*a:.2f}（+1.5×ATR，到手止損移保本）",
                    f"  目標2     {px + 3.0*a:.2f}（+3.0×ATR，追蹤出場）",
                    *_vwap_lines(direction, px, px - 1.0*a, trig.get("vwap")),
                ]
            else:
                L += [
                    f"  試探多單  ≤1/3 倉位 @ {px:.2f}",
                    f"  止損      {px - 0.75*a:.2f}（-0.75×ATR 收緊）",
                    "  升級      評分升至 ≥5 補至全倉；退回 <3 分立即平倉",
                ]
    else:  # 穩健
        if level == "red":
            if direction == "bear":
                L += [
                    "  空單進場  下一根 K 線收盤確認後 @ 市價",
                    f"  止損      {px + 1.5*a:.2f}（+1.5×ATR 觸發時框）",
                    f"  目標      {px - 2.0*a:.2f} / {px - 3.5*a:.2f}",
                    f"  持多倉    減倉並收緊止損至 {px + 1.0*a:.2f}",
                ]
            else:
                L += [
                    "  多單進場  下一根 K 線收盤確認後 @ 市價",
                    f"  止損      {px - 1.5*a:.2f}（-1.5×ATR 觸發時框）",
                    f"  目標      {px + 2.0*a:.2f} / {px + 3.5*a:.2f}",
                ]
        else:
            L += ["  僅觀察，暫不建倉；等評分升級或翻轉確認"]

    L.append("  ⚠️ 程式化參考，非投資建議")
    return L


def swing_ref_lines(direction, px, atr, cascade, confirm_tfs, setup=None, main_tf=None):
    """波段參考位：有方向警報才列，並標出距離、盈虧比、沿途價位與大時框衝突。"""
    if direction not in ("bull", "bear"):
        return ["\n【波段參考位】目前無方向警報，不列多空參考位"]
    sign = 1 if direction == "bull" else -1
    side = "多單" if sign > 0 else "空單"
    stop, t1, t2 = px - sign*1.5*atr, px + sign*2.0*atr, px + sign*3.5*atr
    L = [f"\n【波段參考位（主時框 {main_tf or ''} ATR）｜{side}】 收盤 {px:.2f}"]

    valid = {r["tf"]: r for r in cascade if r.get("valid")}
    trig_tf = next((t for t in CASCADE_CHAIN if t in valid and t not in confirm_tfs), None)
    big = higher_tfs(valid, confirm_tfs, trig_tf) if trig_tf else []
    against = [r["tf"] for r in big if sign * r.get("hist_c", r["hist"]) < 0]
    if against:
        L.append(f"  ⚠️ 逆大時框：{'/'.join(against)} Hist 與{side}方向相反")

    pct = lambda x: f"{(x/px - 1)*100:+.1f}%"
    L += [f"  止損  {stop:.2f}  ({-sign*1.5:+.1f}×ATR｜{pct(stop)})",
          f"  目標1 {t1:.2f}  ({sign*2.0:+.1f}×ATR｜{pct(t1)}｜盈虧比 {2.0/1.5:.2f})",
          f"  目標2 {t2:.2f}  ({sign*3.5:+.1f}×ATR｜{pct(t2)}｜盈虧比 {3.5/1.5:.2f})",
          f"  ATR   {atr:.3f}"]

    between = [c for c in ((setup or {}).get("pivots_d") or []) if 0 < sign*(c["price"] - px) < sign*(t1 - px)]
    if between:
        between.sort(key=lambda c: sign*c["price"])
        L.append(f"  目標1 前的日線{'壓力' if sign > 0 else '支撐'}："
                 + "、".join(f"{c['price']:.2f}(×{c['touches']})" for c in between[:3])
                 + (f" 等共 {len(between)} 層" if len(between) > 3 else ""))
    return L

def build_tg_msg(symbol, cascade, resonance, confirm_tfs, trigger_tf, close_price, atr_1d, plan_style="穩健", setup=None, live=None, main_tf=None):
    atype     = resonance.get("atype","")
    trig      = resonance.get("trigger") or {}
    direction = resonance.get("direction")
    level     = resonance.get("level")
    pts       = resonance.get("pts", 0)

    if resonance["alert"] and direction == "bear" and level == "red":
        header = f"🔴 {symbol} 風險警報（空頭 {pts} 分）"
    elif resonance["alert"] and direction == "bull" and level == "red":
        header = f"⚡ {symbol} 進場預警（多頭 {pts} 分）"
    elif resonance["alert"] and direction == "bear":
        header = f"🟠 {symbol} 觀察訊號（空頭 {pts} 分）"
    elif resonance["alert"]:
        header = f"👀 {symbol} 觀察訊號（多頭 {pts} 分）"
    elif (resonance["score"] >= resonance["max"] * 0.7
          and trig.get("hist_c", 0) > 0):       # 觸發時框偏空時不稱「多頭共振」
        header = f"📈 {symbol} 多頭共振"
    else:
        header = f"📊 {symbol} 市場分析"

    ny    = datetime.now(ZoneInfo("America/New_York"))
    state = market_state(ny)
    lines = [header, "━"*32, "\n【大時框方向確認】"]
    extra = []
    if live:
        extra.append(f"⏱ {live['state']}即時 {live['price']:.2f}（{live['chg']:+.2f}｜{live['pct']:+.2f}%）"
                     f"— {live['unit']}K線未收盤，以下訊號只用已收盤數據")
    extra += build_verdict(cascade, confirm_tfs, trigger_tf, resonance, setup, state)
    lines[2:2] = extra
    n_al, n_cf = 0, 0
    for r in cascade:
        if not r.get("valid") or r["tf"] not in confirm_tfs:
            continue
        hr = r.get("hist_c", r["hist"])          # v2.16：顯示與計分都用已收盤值（舊版顯示最新、計分用前一根）
        aligned = (hr < 0) if direction == "bear" else (hr > 0)
        n_cf += 1; n_al += 1 if aligned else 0
        icon = "✅" if aligned else "❌"
        lines.append(f"  {r['tf']:>3s}  {icon}  Hist {fmt(hr,3)}  預估下一根 {fmt(r['d1'],3)}")

    if trig and trig.get("valid"):
        h, d1 = trig["hist"], trig["d1"]
        hc    = trig.get("hist_c", h)
        if   hc < 0 and d1 > 0: warn = " ← 預計翻正 🚨"
        elif hc > 0 and d1 < 0: warn = " ← 預計翻負 ⚠️"
        else:                   warn = ""
        bt  = trig.get("bar_time")
        bt_txt = f"（{bt:%m-%d %H:%M} 棒）" if hasattr(bt, "strftime") else ""
        lines += [
            f"\n【觸發時框 {trigger_tf}】",
            f"  {'未收盤' if trig.get('partial') else '已收盤'} Hist {fmt(hc,3)}{bt_txt}  ← 訊號判定用",
        ]
        if not INCLUDE_FORMING and not trig.get("last_closed", False):
            lines.append(f"  形成中 Hist {fmt(h,3)}（未收盤，僅預覽）")
        lines += [
            "  以下 D+1～D+3 是由最近 3 根外推的未來預估，不是前幾根實際值",
            f"  D+1        {fmt(d1,3)}{warn}",
            f"  D+2        {fmt(trig['d2'],3)}",
            f"  D+3        {fmt(trig['d3'],3)}",
        ]

        # ── v2.2 量能確認 ──────────────────────────────────
        vparts = []
        rv = trig.get("rvol")
        if rv is not None:
            tag = "機構級 🔥" if rv >= 2.5 else ("放量" if rv >= 1.5 else (
                "累計中" if trig.get("partial") else ("縮量" if rv < 0.8 else "正常")))
            vparts.append(f"RVOL  {rv:.2f}×（{tag}）")
        vw = trig.get("vwap")
        if vw:
            pos  = "下方" if trig.get("below_vwap") else "上方"
            dist = abs(trig.get("close_c", trig["close"])/vw - 1) * 100
            kind = trig.get("vwap_kind", "VWAP")
            if kind == "當日VWAP" and trig.get("last_bar_day") != ny.strftime("%Y-%m-%d"):
                kind = "前一交易日VWAP"
            cc = trig.get("close_c", trig["close"])
            vparts.append(f"{kind}  {vw:.2f}（{'現價' if trig.get('partial') else '已收盤價'} {cc:.2f} 在{pos} {dist:.2f}%）")
        gp = trig.get("gap_pct")
        if gp is not None and abs(gp) >= 0.003:
            vparts.append(f"缺口  {gp*100:+.2f}%" + ("（非今日盤中，已過期，不計分）" if trig.get("gap_stale") else ""))
        if vparts:
            lines += ["\n【量能確認】"] + [f"  {p}" for p in vparts]

        # ── v2.10 斐波那契位置 ───────────────────────────────
        fb = trig.get("fib")
        if fb:
            sw = "上升段回撤" if fb["swing"] == "up" else "下降段反彈"
            lines += [
                f"\n【斐波那契｜{sw}】",
                f"  區間  {fb['low']:.2f} ～ {fb['high']:.2f}",
                f"  最近位 {fb['nearest_ratio']*100:.1f}% = {fb['nearest_level']:.2f}"
                f"（{fb['role']}，價格偏離 {fb['dist_pct']:+.2f}%）",
            ]
            key = [(r, fb["levels"][r]) for r in (0.382, 0.5, 0.618)]
            lines.append("  關鍵位 " + "｜".join(f"{r*100:.1f}%:{v:.2f}" for r, v in key))
            ext = [(r, fb["levels"][r]) for r in (1.272, 1.618)]
            lines.append("  延伸目標 " + "｜".join(f"{r*100:.1f}%:{v:.2f}" for r, v in ext))

    # ── v2.2 警報評分明細 ─────────────────────────────────
    if resonance.get("detail"):
        badge = "🔴 警報" if level == "red" else "🟠 觀察"
        lines += [f"\n【警報評分 {pts} 分｜{badge}】"]
        lines += [f"  • {d}" for d in resonance["detail"]]

    # ── v2.3 交易建議 ─────────────────────────────────────
    if resonance["alert"]:
        _plan = build_trade_plan(direction, level, pts, trig, plan_style)
        if state != "盤中" and _plan:
            _plan.insert(1, f"  ⚠️ 目前{state}：以下僅供開盤參考，不是即時進場指令；隔夜跳空可能使止損失效")
        lines += _plan

    lines += [f"\n【共振強度】 {resonance['score']}/{resonance['max']}"
              + (f"（確認時框{ {'bear': '空頭', 'bull': '多頭'}.get(direction, '多頭') }同向 {n_al}/{n_cf}）" if n_cf else "")]
    if atype:
        lines.append(f"【信號類型】 {atype}")

    if atr_1d > 0:
        lines += swing_ref_lines(direction if resonance["alert"] else None,
                                 close_price, atr_1d, cascade, confirm_tfs, setup, main_tf)

    # ── v2.14 斐波那契買點掃描 ────────────────────────────
    lines += setup_tg_lines(setup)

    # ── v2.2：真正的美東時間 + 休市標註 ────────────────────
    if state != "盤中":
        lines.insert(2, f"⏸ 目前{state}，以下為最近一個交易日的已收盤數據")
    if any(not r.get("last_closed", True) for r in cascade if r.get("valid")):
        lines.insert(2, "⏳ 含未收盤 K 線，訊號可能在收盤前改變")
    lines.append(f"\n📅 {ny.strftime('%Y-%m-%d %H:%M')} ET")
    return "\n".join(lines)

def send_telegram(token, chat_id, text):
    """Markdown 解析失敗（訊息含 _ * 等字元）時自動退回純文字；截斷到 4096 上限。"""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    text = text[:4000]
    try:
        r = requests.post(url, json={"chat_id": chat_id, "text": text,
                                     "parse_mode": "Markdown"}, timeout=10)
        if r.status_code == 400 and "parse" in r.text.lower():
            r = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=10)
        return r.status_code == 200, r.text
    except Exception as e:
        return False, str(e)


@st.cache_resource
def _tg_sent_store():
    """跨分頁/重新整理共享的已推送記錄 {hash: timestamp}。"""
    return {}


# ══════════════════════════════════════════════════════════════
# 回測引擎  ── 忠實還原三步入場邏輯
# ══════════════════════════════════════════════════════════════
#
#  入場三步驟：
#  Step 1  1d + 1h Histogram > 0          ← 大方向多頭確認
#  Step 2  傳導鏈預警：
#           1m D+1 > 0 → 5m D+1 > 0 → 15m D+1 > 0 → 30m D+1 > 0
#           （小時框 D+1 依序預測翻正 → 預警發出）
#  Step 3  30m Histogram 實際翻正          ← 執行入場
#
#  回測資料：最近 60 天日內 1m/5m/15m/30m/1h + 日線 1d
#  出場：持倉 N 根 30m K 線 或 ATR 止損/止盈
# ══════════════════════════════════════════════════════════════

BACKTEST_PERIODS = {
    "1年":  "1y",
    "2年":  "2y",
    "5年":  "5y",
    "10年": "10y",
}

# 回測固定用 60 天日內數據
BT_INTRADAY_CONFIGS = {   # v3.0：1m 回測從未使用，移除（省一次請求、少一個失敗點）
    "5m":  {"period": "60d", "interval": "5m"},
    "15m": {"period": "60d", "interval": "15m"},
    "30m": {"period": "60d", "interval": "30m"},
    "1h":  {"period": "60d", "interval": "1h"},
    "1d":  {"period": "180d","interval": "1d"},
}


def fetch_bt_tf(symbol: str, period: str, interval: str) -> pd.DataFrame:
    """回測數據：session_state 快取，TTL = 300 秒（回測不需要即時數據）"""
    import time as _t
    cache_key = f"bt_{symbol}_{period}_{interval}"
    ts_key    = f"bt_ts_{symbol}_{period}_{interval}"
    now       = _t.time()
    if now - st.session_state.get(ts_key, 0) >= 300 or cache_key not in st.session_state:
        try:
            df = yf.Ticker(symbol).history(period=period, interval=interval)
            if df.empty:
                df = pd.DataFrame()
            else:
                df = df[["Open","High","Low","Close","Volume"]].dropna()
                if df.index.tz is not None:
                    df.index = df.index.tz_convert("America/New_York").tz_localize(None)
        except Exception:
            df = pd.DataFrame()
        st.session_state[cache_key] = df
        # 失敗/空數據只快取 30 秒，不要卡 5 分鐘
        st.session_state[ts_key]    = now if not df.empty else now - 270
    return st.session_state[cache_key]


def get_d1_series(df: pd.DataFrame):
    """
    每根 K 線「收盤當下」的 D+1 預測（與 predict_next3 同一公式，向量化）。
    只用截至該根為止的歷史數據 → 無未來偷看。回傳 (d1, hist)。
    """
    _, _, hist = calc_macd(df["Close"])
    d1 = hist + (hist - hist.shift(2)) / 2
    d1.iloc[:3] = np.nan                      # 與舊版一致：前 3 根不產生預測
    return d1, hist


def _ns(x) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(x).astype("datetime64[ns]")


def _bar_close_time(df: pd.DataFrame, minutes: int) -> pd.DatetimeIndex:
    """
    K 棒「收盤時間」= 開盤時間（yfinance index）+ 週期，且不超過當日 16:00
    （美股最後一根 1h 棒 15:30 開、只有 30 分鐘）。
    """
    idx   = pd.DatetimeIndex(df.index)
    close = idx + pd.Timedelta(minutes=minutes)
    cap   = idx.normalize() + pd.Timedelta(hours=16)
    return pd.DatetimeIndex(np.minimum(close.values, cap.values))


def align_to_30m(df_30m: pd.DataFrame,
                 df_5m:  pd.DataFrame,
                 df_15m: pd.DataFrame,
                 df_1h:  pd.DataFrame,
                 df_1d:  pd.DataFrame) -> pd.DataFrame:
    """
    以 30m K 線「收盤時間」為決策時點，對齊各時框「截至當時已收盤」的最新值。

    v3.0 修正（舊版前視偏誤）：
      舊版用 K 棒「開盤時間 <= 30m 開盤時間」取值，會拿到仍在形成中的 1h bar，
      以及「當天」尚未收盤的 1d bar（含當天收盤價）→ 回測等於偷看未來。
      現在：5m/15m/1h 只取收盤時間 <= 決策時點的 bar；1d 只取「前一交易日」及更早。
    """
    d1_30, h_30 = get_d1_series(df_30m)
    base = pd.DataFrame({
        "T":     _ns(_bar_close_time(df_30m, 30)),
        "time":  _ns(df_30m.index),
        "open":  df_30m["Open"].values,
        "high":  df_30m["High"].values,
        "low":   df_30m["Low"].values,
        "close": df_30m["Close"].values,
        "atr":   atr_series(df_30m).values,       # 逐根 ATR（舊版用最後一根 ATR = 前視）
        "h30":   h_30.values,
        "d1_30": d1_30.values,
    })

    for d, mins, hn, dn in [(df_5m, 5, "h5", "d1_5"),
                            (df_15m, 15, "h15", "d1_15"),
                            (df_1h, 60, "h1h", "d1_1h")]:
        d1_, h_ = get_d1_series(d)
        right = pd.DataFrame({"avail": _ns(_bar_close_time(d, mins)),
                              hn: h_.values, dn: d1_.values}).sort_values("avail")
        base = pd.merge_asof(base, right, left_on="T", right_on="avail",
                             direction="backward").drop(columns="avail")

    # 1d：當天的日線要收盤後才算數 → 最早從「隔天 00:00」起可用
    _, _, h_1d = calc_macd(df_1d["Close"])
    right = pd.DataFrame({
        "avail": _ns(pd.DatetimeIndex(df_1d.index).normalize() + pd.Timedelta(days=1)),
        "h1d":   h_1d.values,
    }).sort_values("avail")
    base = pd.merge_asof(base, right, left_on="T", right_on="avail",
                         direction="backward").drop(columns="avail")

    base = base.drop(columns="T").set_index("time").iloc[10:]
    base.index.name = "time"
    return base


def run_cascade_backtest(symbol: str, atr_sl: float = 1.5,
                          atr_tp: float = 3.0, hold_bars: int = 6,
                          exit_mode: str = "固定根數",
                          cost_pct: float = 0.05) -> dict:
    """
    三步瀑布傳導回測（最近 60 天 30m K 線）

    Step 1  h1d > 0 AND h1h > 0                    → 大方向多頭確認（皆為已收盤數據）
    Step 2  預警根：h30 < 0 且 d1_5/d1_15/d1_30 > 0 → 傳導鏈預測翻正、30m 尚未翻
    Step 3  入場根：h30_prev < 0 且 h30_now >= 0     → 當根收盤入場

    出場：ATR 止損/止盈（用 bar 的 High/Low 判定；跳空以開盤價成交；
          同一根同時觸及雙邊時保守視為先止損）＋ 三種模式之一
      固定根數 / 30m轉負 / 1d/1h轉負
    cost_pct：單邊成本（%，含滑價與手續費），每筆來回扣 2×cost_pct
    """
    dfs = {}
    for tf, cfg in BT_INTRADAY_CONFIGS.items():
        df = fetch_bt_tf(symbol, cfg["period"], cfg["interval"])
        if df.empty:
            return {"error": f"{tf} 數據載入失敗"}
        dfs[tf] = df

    try:
        aligned = align_to_30m(dfs["30m"], dfs["5m"], dfs["15m"], dfs["1h"], dfs["1d"])
    except Exception as e:
        return {"error": f"時框對齊失敗: {e}"}

    if len(aligned) < 20:
        return {"error": "有效數據不足20根30m K線"}

    diag = {"total_bars": len(aligned), "step1_pass": 0,
            "step2_alert": 0, "step3_entry": 0, "skip_nan": 0}

    trades       = []
    in_trade     = False
    entry_price  = entry_bar = entry_atr = None
    prev_alerted = False

    close_arr = aligned["close"].to_numpy(float)
    open_arr  = aligned["open"].to_numpy(float)
    high_arr  = aligned["high"].to_numpy(float)
    low_arr   = aligned["low"].to_numpy(float)
    atr_arr   = aligned["atr"].to_numpy(float)
    h30_arr   = aligned["h30"].to_numpy(float)
    d1_30_arr = aligned["d1_30"].to_numpy(float)
    d1_5_arr  = aligned["d1_5"].to_numpy(float)
    d1_15_arr = aligned["d1_15"].to_numpy(float)
    h1h_arr   = aligned["h1h"].to_numpy(float)
    h1d_arr   = aligned["h1d"].to_numpy(float)
    times     = aligned.index

    for i in range(5, len(aligned)):
        if np.isnan(h30_arr[i]) or np.isnan(close_arr[i]):
            diag["skip_nan"] += 1
            prev_alerted = False
            continue

        if not in_trade:
            step1 = (not np.isnan(h1d_arr[i]) and h1d_arr[i] > 0 and
                     not np.isnan(h1h_arr[i]) and h1h_arr[i] > 0)
            if step1:
                diag["step1_pass"] += 1
            else:
                prev_alerted = False
                continue

            # Step 3：上一根已預警，本根 30m 實際翻正 → 入場
            if prev_alerted:
                step3 = (h30_arr[i-1] < 0 and h30_arr[i] >= 0)
                if step3 and not np.isnan(atr_arr[i]) and atr_arr[i] > 0:
                    in_trade    = True
                    entry_bar   = i
                    entry_price = close_arr[i]
                    entry_atr   = atr_arr[i]          # 入場當下的 ATR，之後不變
                    diag["step3_entry"] += 1
                    prev_alerted = False
                    continue

            # Step 2：傳導鏈 D+1 全預測翻正、30m 仍為負 → 預警
            step2 = (d1_5_arr[i] > 0 and d1_15_arr[i] > 0 and
                     d1_30_arr[i] > 0 and h30_arr[i] < 0)   # NaN 比較為 False，等同舊版
            if step2:
                prev_alerted = True
                diag["step2_alert"] += 1
            else:
                prev_alerted = False

        else:
            prev_alerted = False
            bars_held = i - entry_bar
            o, hi, lo, cur = open_arr[i], high_arr[i], low_arr[i], close_arr[i]
            sl = entry_price - atr_sl * entry_atr
            tp = entry_price + atr_tp * entry_atr

            reason = exit_price = None
            # 止損優先（保守）；跳空穿價以開盤價成交，否則以止損價成交
            if o <= sl:
                reason, exit_price = "止損", o
            elif lo <= sl:
                reason, exit_price = "止損", sl
            elif o >= tp:
                reason, exit_price = "止盈", o
            elif hi >= tp:
                reason, exit_price = "止盈", tp
            elif exit_mode == "固定根數":
                if bars_held >= hold_bars:
                    reason, exit_price = "固定根數平倉", cur
            elif exit_mode == "30m轉負":
                if h30_arr[i-1] >= 0 and h30_arr[i] < 0:
                    reason, exit_price = "30m轉負出場", cur
                elif bars_held >= hold_bars * 3:
                    reason, exit_price = "保底平倉", cur
            elif exit_mode == "1d/1h轉負":
                h1h_neg = (not np.isnan(h1h_arr[i]) and not np.isnan(h1h_arr[i-1])
                           and h1h_arr[i-1] >= 0 and h1h_arr[i] < 0)
                h1d_neg = (not np.isnan(h1d_arr[i]) and not np.isnan(h1d_arr[i-1])
                           and h1d_arr[i-1] >= 0 and h1d_arr[i] < 0)
                if h1h_neg:
                    reason, exit_price = "1h轉負出場", cur
                elif h1d_neg:
                    reason, exit_price = "1d轉負出場", cur
                elif bars_held >= hold_bars * 5:
                    reason, exit_price = "保底平倉", cur

            if reason:
                gross = (exit_price - entry_price) / entry_price * 100
                pnl   = gross - 2 * cost_pct
                trades.append({
                    "entry_time":  times[entry_bar],
                    "exit_time":   times[i],
                    "entry_price": entry_price,
                    "exit_price":  exit_price,
                    "bars_held":   bars_held,
                    "gross_pct":   gross,
                    "pnl_pct":     pnl,
                    "win":         pnl > 0,
                    "exit_reason": reason,
                    "date":        pd.Timestamp(times[entry_bar]).date(),
                })
                in_trade    = False
                entry_price = entry_bar = entry_atr = None

    if not trades:
        return {
            "trades": [], "total": 0, "wins": 0, "losses": 0,
            "win_rate": 0, "avg_win": 0, "avg_loss": 0,
            "profit_factor": 0, "max_consec_loss": 0, "max_dd": 0,
            "total_return": 0, "cost_pct": cost_pct,
            "aligned": aligned, "diag": diag,
        }

    df_t   = pd.DataFrame(trades)
    wins   = df_t[df_t["win"]]
    losses = df_t[~df_t["win"]]

    mc = cur_mc = 0
    for w in df_t["win"]:
        cur_mc = 0 if w else cur_mc + 1
        mc     = max(mc, cur_mc)

    cum  = np.r_[0.0, df_t["pnl_pct"].cumsum().to_numpy()]
    max_dd = float((cum - np.maximum.accumulate(cum)).min())      # ≤ 0

    aw = wins["pnl_pct"].mean()   if len(wins)   > 0 else 0
    al = losses["pnl_pct"].mean() if len(losses) > 0 else 0
    pf = abs(aw * len(wins)) / abs(al * len(losses)) if len(losses) > 0 and al != 0 else 99

    return {
        "trades":          trades,
        "df_trades":       df_t,
        "total":           len(df_t),
        "wins":            len(wins),
        "losses":          len(losses),
        "win_rate":        len(wins) / len(df_t) * 100,
        "avg_win":         aw,
        "avg_loss":        al,
        "profit_factor":   min(pf, 99),
        "max_consec_loss": mc,
        "max_dd":          max_dd,
        "total_return":    df_t["pnl_pct"].sum(),
        "cost_pct":        cost_pct,
        "aligned":         aligned,
        "diag":            diag,
    }


# ── 回測圖表 ──────────────────────────────────────────────────

def build_bt_entry_chart(aligned: pd.DataFrame, trades: list) -> go.Figure:
    """
    在 30m Histogram 圖上標注入場/出場點
    """
    _, _, hist_vals = calc_macd(pd.Series(aligned["close"].values,
                                           index=aligned.index))
    xl     = [str(t) for t in aligned.index]
    colors = ["#3d8b5e" if v >= 0 else "#c0392b" for v in aligned["h30"]]

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        row_heights=[0.5, 0.5], vertical_spacing=0.06,
                        subplot_titles=["30m 收盤價  ▲入場  ▼出場", "30m Histogram + D+1 預測"])

    # 收盤線
    fig.add_trace(go.Scatter(
        x=xl, y=aligned["close"].values, mode="lines",
        name="收盤", line=dict(color="#5a7fa8", width=1.5),
    ), row=1, col=1)

    # 入場/出場標記
    if trades:
        entry_x = [str(t["entry_time"]) for t in trades]
        entry_y = [t["entry_price"]     for t in trades]
        exit_x  = [str(t["exit_time"])  for t in trades]
        exit_y  = [t["exit_price"]      for t in trades]
        win_clr = ["#3d8b5e" if t["win"] else "#c0392b" for t in trades]

        fig.add_trace(go.Scatter(
            x=entry_x, y=entry_y, mode="markers",
            name="入場", marker=dict(symbol="triangle-up", size=12,
                                     color=win_clr, line=dict(width=1, color="#fff")),
        ), row=1, col=1)
        fig.add_trace(go.Scatter(
            x=exit_x, y=exit_y, mode="markers",
            name="出場", marker=dict(symbol="triangle-down", size=12,
                                     color=win_clr, line=dict(width=1, color="#fff")),
        ), row=1, col=1)

    # Histogram 柱
    fig.add_trace(go.Bar(
        x=xl, y=aligned["h30"].values, name="30m Hist",
        marker_color=colors, opacity=0.8,
    ), row=2, col=1)

    # D+1 預測線
    fig.add_trace(go.Scatter(
        x=xl, y=aligned["d1_30"].values, mode="lines",
        name="D+1 預測", line=dict(color="#e07b39", width=1.5, dash="dot"),
    ), row=2, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="#bbb", row=2, col=1)

    # x 軸抽稀
    step = max(1, len(xl)//14)
    tv   = xl[::step]

    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0",
        font=dict(family="IBM Plex Mono", color="#2c2c2c", size=10),
        margin=dict(l=10, r=10, t=36, b=10),
        height=500,
        legend=dict(orientation="h", y=1.02, x=0),
        xaxis=dict(type="category", tickvals=tv, tickangle=-35, gridcolor="#e8e3da"),
        xaxis2=dict(type="category", tickvals=tv, tickangle=-35, gridcolor="#e8e3da"),
    )
    fig.update_yaxes(gridcolor="#e8e3da", zeroline=True, zerolinecolor="#c0bbb2")
    return fig


def build_equity_curve(trades: list) -> go.Figure:
    if not trades:
        return go.Figure()
    df_t    = pd.DataFrame(trades)
    cum     = df_t["pnl_pct"].cumsum().values
    colors  = ["#3d8b5e" if p > 0 else "#c0392b" for p in df_t["pnl_pct"]]
    xlabels = [str(t["entry_time"])[:16] for t in trades]

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        row_heights=[0.6, 0.4], vertical_spacing=0.06,
                        subplot_titles=["累計收益（%）", "每筆盈虧（%）"])
    fig.add_trace(go.Scatter(
        x=xlabels, y=cum, mode="lines+markers",
        name="累計收益", line=dict(color="#5a7fa8", width=2),
        fill="tozeroy", fillcolor="rgba(90,127,168,0.08)",
        marker=dict(size=5, color=colors),
    ), row=1, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="#aaa", row=1, col=1)
    fig.add_trace(go.Bar(
        x=xlabels, y=df_t["pnl_pct"].values,
        name="單筆", marker_color=colors, opacity=0.85,
    ), row=2, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="#aaa", row=2, col=1)
    step = max(1, len(xlabels)//10)
    tv   = xlabels[::step]
    fig.update_layout(
        paper_bgcolor="#fff8f0", plot_bgcolor="#fff8f0",
        font=dict(family="IBM Plex Mono", color="#2c2c2c", size=10),
        margin=dict(l=10, r=10, t=36, b=10), height=380, showlegend=False,
        xaxis=dict(type="category", tickvals=tv, tickangle=-35, gridcolor="#e8e3da"),
        xaxis2=dict(type="category", tickvals=tv, tickangle=-35, gridcolor="#e8e3da"),
    )
    fig.update_yaxes(gridcolor="#e8e3da", zeroline=True, zerolinecolor="#c0bbb2")
    return fig


def render_bt_kpi(result: dict, symbol: str, hold_bars: int,
                   atr_sl: float, atr_tp: float) -> str:
    wr  = result["win_rate"]
    pf  = result["profit_factor"]
    tr  = result["total_return"]
    wc  = "#3d8b5e" if wr >= 55 else ("#e07b39" if wr >= 45 else "#c0392b")
    pc_ = "#3d8b5e" if pf >= 1.5 else ("#e07b39" if pf >= 1.0 else "#c0392b")
    tc  = "#3d8b5e" if tr >= 0   else "#c0392b"
    return f"""
    <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:14px 0;">
        <div class="metric-card">
            <div class="label">總信號</div>
            <div class="value" style="font-size:30px;">{result['total']}</div>
            <div class="sub">最近60天 30m</div>
        </div>
        <div class="metric-card">
            <div class="label">整體勝率</div>
            <div class="value" style="color:{wc};font-size:30px;">{wr:.1f}%</div>
            <div class="sub">{result['wins']}勝 {result['losses']}負</div>
        </div>
        <div class="metric-card">
            <div class="label">盈虧比 PF</div>
            <div class="value" style="color:{pc_};font-size:30px;">{pf:.2f}</div>
            <div class="sub">勝 {result['avg_win']:.2f}% / 負 {result['avg_loss']:.2f}%</div>
        </div>
        <div class="metric-card">
            <div class="label">最大連虧</div>
            <div class="value" style="color:#c0392b;font-size:30px;">{result['max_consec_loss']}</div>
            <div class="sub">連續次數</div>
        </div>
        <div class="metric-card">
            <div class="label">累計收益</div>
            <div class="value" style="color:{tc};font-size:30px;">{tr:+.1f}%</div>
            <div class="sub">最大回撤 {result.get('max_dd', 0):.1f}% · SL {atr_sl}× TP {atr_tp}×ATR · 已扣成本</div>
        </div>
    </div>"""


def render_trades_table(trades: list, max_rows: int = 25) -> str:
    cols = ["入場時間","出場時間","入場價","出場價","持倉根","盈虧%","結果","原因"]
    hdr  = "".join(f"<th>{c}</th>" for c in cols)
    body = ""
    def _reason_cls(r):
        return "badge-bear" if "止損" in r else ("badge-bull" if "止盈" in r else "badge-neu")
    for t in trades[-max_rows:]:
        pnl = t["pnl_pct"]
        pc_ = "cell-pos" if pnl >= 0 else "cell-neg"
        rslt= '<span class="badge badge-bull">▲ 盈</span>' if t["win"]               else '<span class="badge badge-bear">▼ 虧</span>'
        rc  = _reason_cls(t["exit_reason"])
        rb  = f'<span class="badge {rc}">{t["exit_reason"]}</span>'
        et  = str(t["entry_time"])[:16]
        xt  = str(t["exit_time"])[:16]
        body += f"""<tr>
            <td>{et}</td><td>{xt}</td>
            <td>{t['entry_price']:.2f}</td><td>{t['exit_price']:.2f}</td>
            <td>{t['bars_held']}</td>
            <td class="{pc_}">{pnl:+.2f}%</td>
            <td>{rslt}</td><td>{rb}</td>
        </tr>"""
    return f'<table class="macd-table"><thead><tr>{hdr}</tr></thead><tbody>{body}</tbody></table>'


# ══════════════════════════════════════════════════════════════
# Sidebar
# ══════════════════════════════════════════════════════════════
with st.sidebar:
    st.markdown("## 🌊 系統設定")
    st.markdown("---")

    raw     = st.text_area("股票代碼（逗號分隔）", value=",".join(DEFAULT_SYMBOLS), height=75)
    symbols = [s.strip().upper() for s in raw.split(",") if s.strip()]

    st.markdown("**主時框（K線分析）**")
    main_tf = st.selectbox("時間框架", list(TIMEFRAME_MAP.keys()), index=5)

    st.markdown("**🌊 瀑布傳導鏈**")
    chain_tfs = st.multiselect(
        "選擇時框（系統自動由小到大排序）",
        CASCADE_CHAIN,
        default=["30m","1h","1d","1w"],
    )
    chain_tfs = [tf for tf in CASCADE_CHAIN if tf in chain_tfs]

    if len(chain_tfs) >= 2:
        trigger_tf  = st.selectbox("⚡ 入場觸發時框（最小）", chain_tfs, index=0)
        confirm_tfs = [tf for tf in chain_tfs if tf != trigger_tf]
    else:
        trigger_tf  = chain_tfs[0] if chain_tfs else "30m"
        confirm_tfs = []

    st.markdown("**🎯 交易建議風格**")
    plan_style = st.radio(
        "風格", ["穩健", "激進"], horizontal=True, index=0,
        label_visibility="collapsed",
        help="穩健：等下一根收盤確認、1.5×ATR 止損｜"
             "激進：訊號 bar 即進場、1.0×ATR 緊止損、允許加倉、含持倉處置",
    )

    st.markdown("**📊 圖表疊加**")
    show_fib  = st.checkbox("斐波那契線",         value=True, key="ov_fib")
    show_sr   = st.checkbox("支撐／壓力線",        value=True, key="ov_sr")
    show_vwap = st.checkbox("主力成本線（VWAP）",  value=True, key="ov_vwap")
    show_vol  = st.checkbox("成交量副圖",          value=True, key="ov_vol")
    show_srp  = st.checkbox("支撐/阻力面板（含樞軸點）", value=True, key="ov_srp")
    show_fund = st.checkbox("基本面：近 20 季營收／營業利潤（MACD 圖下方）", value=True, key="ov_fund")
    show_m10  = st.checkbox("近 10 根 MACD 圖解（表格上方）", value=True, key="ov_m10")
    show_inst = st.checkbox("機構持股：前 20 大機構與季度增減（基本面圖下方）", value=True, key="ov_inst")

    st.markdown("**🎯 斐波那契買點掃描**")
    show_fibviz = st.checkbox("斐波那契圖解（瀑布傳導鏈上方）", value=True, key="ov_fibviz")
    fib_loose = st.checkbox("寬鬆模式（只放寬第③步 4H 確認）", value=False, key="fib_loose",
                            help="預設關閉＝原規則。開啟後：①「站上 4H EMA20」改為「站上 4H EMA8」；"
                                 "②深回調區（61.8%–78.6%）改為「轉強K線＋前期支撐＋另一項」即可，不必 4/4；"
                                 "③確認訊號最近 3 根 4H 內出現過即有效（現價須守在該根低點之上）。"
                                 "訊號會變多，假訊號也會變多，週線／日線規則不變。")
    zz_rev = st.slider("ZigZag 反轉門檻（×日線ATR）", 1.5, 4.0, 2.5, 0.5, key="zz_rev",
                       help="價格自極值反向走超過 N×ATR 才確認一個擺動點；越大越只看大波段。")
    zz_leg = st.slider("最小主要波段（×日線ATR）", 2.0, 8.0, 4.0, 0.5, key="zz_leg",
                       help="A→B 的漲幅須 ≥ N×日線 ATR 才算主要波段，過濾掉小波動。")

    st.markdown("---")
    st.markdown("**⏱ 自動刷新**")
    auto_refresh     = st.checkbox("啟用", value=True, key="auto_refresh_enabled",
                                    help="Streamlit 只有在互動或此開關開啟時才會重新執行整頁；"
                                         "關閉此開關且分頁長時間沒有點擊，畫面會停在上次載入時的舊資料。")
    refresh_interval = st.selectbox("間隔（秒）", [60,120,180,300], index=0)
    # 存入 session_state 供 fetch_data 動態快取使用
    st.session_state["refresh_interval"] = refresh_interval

    st.markdown("---")
    st.markdown("**📡 Telegram**")
    tg_token = st.text_input("Bot Token", type="password", placeholder="xxxxx:ABC...")
    tg_chat  = st.text_input("Chat ID",  placeholder="-100xxxxxxxxx")
    tg_auto  = st.checkbox("🔔 警報自動推送", value=False,
                            help="偵測到預警/警報時自動推送 Telegram（同一訊號每小時最多一次），"
                                 "需配合「自動刷新」使用")
    tg_send  = st.button("📤 發送所有信號")

    st.markdown("---")
    if st.button("🔄 立即清除快取", help="強制清除所有數據快取，下次載入重新拉取"):
        # 清除所有數據快取（含刷新計時器，確保立即重新拉取）
        keys_to_del = [k for k in st.session_state.keys()
                       if k.startswith(("df_","ts_","bt_","bt_ts_","_last_page"))]
        for k in keys_to_del:
            del st.session_state[k]
        _store = _data_store()
        with _store["lock"]:
            _n_shared = len(_store["data"])
            _store["data"].clear()
            _store["errors"].clear()
        _fs = _fund_store()
        with _fs["lock"]:
            _fs["data"].clear()
        st.success(f"✅ 已清除 {len(keys_to_del) + _n_shared} 個快取，正在重新載入...")
        st.rerun()
    st.caption(f"更新：{datetime.now().strftime('%H:%M:%S')}")

if auto_refresh:
    try:
        from streamlit_autorefresh import st_autorefresh
    except ImportError:
        st_autorefresh = None
    if st_autorefresh is None:
        st.warning("⚠️ 未安裝 streamlit-autorefresh，自動刷新無法運作：pip install streamlit-autorefresh")
    else:
        # v3.0：不再每次刷新清空全部快取；各時框依自己的 TTL 過期（見 _FETCH_TTL）
        _count = st_autorefresh(interval=refresh_interval * 1000, limit=None,
                                key="autorefresh_timer")
        st.info(f"⏱ 每 {refresh_interval} 秒自動更新 · 已刷新 {_count} 次")


# ══════════════════════════════════════════════════════════════
# 主頁面
# ══════════════════════════════════════════════════════════════
st.markdown("# 🌊 MACD 瀑布動能傳導系統")
import time as _time_main

# ── v2.8：資料過期警示 ──────────────────────────────────────────
# Streamlit 只在使用者互動或 st_autorefresh 觸發時才會重新執行整頁；
# 若「自動刷新」關閉且分頁長時間沒有互動，fetch_data() 的 TTL 檢查
# 根本沒機會被執行，畫面會停在「上次腳本真的跑過」那一刻的舊快照
# （例如週一開著分頁沒動，週三看到的還是週一的收盤）。
_last_fetch_ts = st.session_state.get("_last_any_fetch_ts")
if _last_fetch_ts:
    _stale_h = (_time_main.time() - _last_fetch_ts) / 3600
    if (not auto_refresh) and _stale_h >= 2:
        st.warning(
            f"⚠️ 偵測到此分頁已約 {_stale_h:.1f} 小時沒有重新整理過(「自動刷新」目前關閉,"
            "Streamlit 只在互動或自動刷新觸發時才會重跑)。以下可能是舊快照,"
            "建議開啟自動刷新,或點側邊欄「🔄 立即清除快取」。"
        )

_ttl_now = st.session_state.get("refresh_interval", 60)
_slot_ts = (int(_time_main.time()) // _ttl_now) * _ttl_now
_data_ts = datetime.fromtimestamp(_slot_ts).strftime("%H:%M:%S")
chain_str   = "  →  ".join(chain_tfs) if chain_tfs else "未設定"
confirm_str = ", ".join(confirm_tfs)  if confirm_tfs else "—"
st.markdown(f"""
<div style="font-size:12px;color:#888;font-family:'IBM Plex Mono',monospace;margin-bottom:4px;">
傳導鏈：{chain_str} &nbsp;|&nbsp; 觸發：<b style="color:#f0a500">{trigger_tf}</b>
&nbsp;|&nbsp; 確認：{confirm_str}
&nbsp;|&nbsp; 📡 數據批次：<b style="color:#3d8b5e">{_data_ts}</b>
&nbsp;{"&nbsp;|&nbsp; ⏱ 每 " + str(_ttl_now) + " 秒更新" if auto_refresh else ""}
</div>
""", unsafe_allow_html=True)
st.markdown("---")

tf_cfg      = TIMEFRAME_MAP[main_tf]
tg_msgs_all = []
rank_data   = []
setup_results = {}

# v3.0：並行預載所有需要的數據（原本是逐檔、逐時框串行請求）
_specs = set()
for _s in symbols:
    for _tf in set(chain_tfs) | {main_tf}:
        _c = TIMEFRAME_MAP[_tf]
        _specs.add((_s, _c["period"], _c["interval"]))
    _specs.add((_s, TIMEFRAME_MAP["1w"]["period"], "1wk"))   # 斐波那契掃描用
    _specs.add((_s, "1y", "1d"))
    _specs.add((_s, TIMEFRAME_MAP["1h"]["period"], "1h"))
with st.spinner(f"並行載入 {len(symbols)} 檔數據..."):
    prefetch_all(_specs)
    if show_fund:      # 財報：SEC 限流約 10 req/s，4 條並行足夠；之後 6 小時內命中快取
        _fstore = _fund_store()
        with ThreadPoolExecutor(max_workers=4) as _ex:
            list(_ex.map(lambda _s: fetch_fundamentals(_s, _fstore), symbols))
    if show_inst:
        _fstore = _fund_store()
        with ThreadPoolExecutor(max_workers=4) as _ex:
            list(_ex.map(lambda _s: fetch_institutions(_s, _fstore), symbols))

for symbol in symbols:
    st.markdown(f"## 🔷 {symbol}")

    with st.spinner(f"載入 {symbol}..."):
        df_raw  = fetch_data(symbol, tf_cfg["period"], tf_cfg["interval"])
        df_main = drop_forming_bar(df_raw, tf_cfg["interval"])
        live    = live_quote(df_raw, df_main, tf_cfg["interval"])

    # 只有完全沒有數據（或不足 2 根、算不出漲跌）才跳過；其餘有多少顯示多少
    if df_main.empty or len(df_main) < 2:
        _err = _data_store()["errors"].get((symbol, tf_cfg["period"], tf_cfg["interval"]))
        st.warning(f"⚠️ {symbol} 沒有可用的 {main_tf} 數據，跳過" + (f"（{_err}）" if _err else ""))
        st.markdown("---")
        continue
    if len(df_main) < 30:
        st.caption(f"⚠️ {symbol} 的 {main_tf} 只有 {len(df_main)} 根 K 線（新上市或資料源僅提供這些）："
                   "MACD 尚未穩定，支撐/阻力、斐波那契、買點掃描等需要較長歷史的指標會自動省略，其餘僅供參考。")

    main_forming = bar_forming(df_main.index[-1], tf_cfg["interval"])
    df_t, macd_s, sig_s, hist_s = build_macd_table(df_main, n=10, forming=main_forming)
    last      = df_t.iloc[-1]
    macd_val  = float(last["MACD"].replace("+",""))
    hist_val  = last["_h"]
    status_v  = last["_st"]
    close_val = float(last["收盤"])
    trend     = get_trend(macd_val, hist_val, status_v)
    d1,d2,d3  = predict_next3(hist_s)
    atr_main  = calc_atr(df_main)

    # ── 頂部四格指標 ────────────────────────────────────────
    c1,c2,c3,c4 = st.columns(4)
    prev  = df_main["Close"].iloc[-2]
    chg   = close_val - prev
    pct   = chg / prev * 100
    live_card_html = ""
    if live:
        _lc = "pos" if live["chg"] >= 0 else "neg"
        live_card_html = (
            f'<div class="sub" style="margin-top:6px;padding-top:5px;border-top:1px dashed #d9d3c7">'
            f'⏱ {live["state"]}即時 <b>{live["price"]:.2f}</b> '
            f'<span class="{_lc}">{live["chg"]:+.2f}（{live["pct"]:+.2f}%）</span><br>'
            f'<span style="color:#999;font-size:11px">{live["date"]:%m/%d} 未收盤・不納入訊號</span></div>')
    with c1:
        dc,ds = ("pos","▲") if chg>=0 else ("neg","▼")
        st.markdown(f"""<div class="metric-card">
            <div class="label">{"現價・未收盤" if main_forming else "收盤"} ({main_tf})</div>
            <div class="value">{close_val:.2f}</div>
            <div class="sub {dc}">{ds} {chg:+.2f} ({pct:+.2f}%)</div>
            {live_card_html}
        </div>""", unsafe_allow_html=True)
    with c2:
        hc = "pos" if hist_val>=0 else "neg"
        st.markdown(f"""<div class="metric-card">
            <div class="label">Histogram</div>
            <div class="value {hc}">{hist_val:+.3f}</div>
            <div class="sub">{status_v}</div>
        </div>""", unsafe_allow_html=True)
    with c3:
        d1c = "pos" if d1>=0 else "neg"
        st.markdown(f"""<div class="metric-card">
            <div class="label">三日推演</div>
            <div class="value {d1c}">{d1:+.3f}</div>
            <div class="sub">D+2 {d2:+.3f} &nbsp;|&nbsp; D+3 {d3:+.3f}</div>
        </div>""", unsafe_allow_html=True)
    with c4:
        st.markdown(f"""<div class="metric-card">
            <div class="label">趨勢 / ATR</div>
            <div style="margin:8px 0 4px">{trend_pill(trend)}</div>
            <div class="sub">ATR {atr_main:.3f}</div>
        </div>""", unsafe_allow_html=True)

    # ── v2.18 支撐／阻力面板（量比、量價狀態、最近阻力/支撐、R1–R3/S1–S3、樞軸點）──
    srp = None
    if show_srp:
        _iv = tf_cfg["interval"]
        _closed_ok = INCLUDE_FORMING or (_iv not in INTRADAY_IVS) or (not intraday_bar_forming(df_main.index[-1], _iv))
        _df_c = df_main if (_closed_ok or len(df_main) < 2) else df_main.iloc[:-1]
        srp = build_sr_panel(_df_c, _iv, atr_main, forming=bar_forming(_df_c.index[-1], _iv))
        if srp:
            _ctx = {"close": float(_df_c["Close"].iloc[-1]), "chg": srp["chg"], "pct": srp["pct"],
                    "macd": macd_val, "hist": hist_val, "d1": d1, "status": status_v, "trend": trend}
            _r1, _r2 = sr_cards_html(srp, _ctx)
            st.markdown("<div style='height:6px'></div>", unsafe_allow_html=True)
            for _row in (_r1, _r2):
                for _col, _h in zip(st.columns(4), _row):
                    _col.markdown(_h, unsafe_allow_html=True)
            st.markdown(
                "#### 🧱 支撐 / 阻力 <span style='font-size:13px;color:#888;font-weight:400;"
                f"margin-left:12px'>目前位置：{srp['pos']}</span>", unsafe_allow_html=True)
            st.markdown(sr_table_html(srp), unsafe_allow_html=True)
            st.markdown(pivots_html(srp["pivots"]), unsafe_allow_html=True)

    # ── v2.10 斐波那契面板（主時框，已收盤 K 線）────────────────
    fib_main = calc_fib_levels(df_main.iloc[:-1] if (not INCLUDE_FORMING and tf_cfg["interval"] in INTRADAY_IVS and len(df_main) > 1) else df_main)
    if fib_main:
        sw_txt = "上升段回撤（找支撐）" if fib_main["swing"] == "up" else "下降段反彈（找壓力）"
        rows_html = ""
        for r_ in FIB_RETR + FIB_EXT:
            v_   = fib_main["levels"][r_]
            here = (r_ == fib_main["nearest_ratio"])
            mark = " ◀ 最近" if here else ""
            wt   = "700" if here else "400"
            rows_html += (f"<span style='display:inline-block;min-width:150px;"
                          f"font-weight:{wt}'>{r_*100:.1f}% &nbsp;{v_:.2f}{mark}</span>")
        st.markdown(f"""<div class="metric-card" style="margin-top:8px">
            <div class="label">📐 斐波那契（{main_tf}｜{sw_txt}｜{fib_main['low']:.2f} ～ {fib_main['high']:.2f}）</div>
            <div class="sub" style="line-height:2;font-family:'IBM Plex Mono',monospace">
                最近位 <b>{fib_main['nearest_ratio']*100:.1f}%</b> = {fib_main['nearest_level']:.2f}
                （{fib_main['role']}，價格偏離 {fib_main['dist_pct']:+.2f}%）<br>{rows_html}
            </div>
        </div>""", unsafe_allow_html=True)

    # ── v2.14 斐波那契買點掃描：週線定方向 → 日線找位置 → 4H 確認 ──
    try:
        with st.spinner(f"掃描 {symbol} 買點（週線/日線/4H）..."):
            setup = scan_fib_setup(symbol, reversal_atr=zz_rev, min_leg_atr=zz_leg, loose=fib_loose)
    except Exception as _e:
        setup = {"status": "— 掃描失敗", "prio": 11, "grade": None, "weekly": None, "A": None,
                 "B": None, "checks": None, "plan": None, "breakout": None,
                 "notes": [f"{type(_e).__name__}: {_e}"]}
    setup_results[symbol] = setup
    st.markdown(setup_card_html(symbol, setup), unsafe_allow_html=True)
    if show_fibviz:        # v3.4：圖解放在瀑布動能傳導鏈正上方
        render_fib_visual(symbol, setup)

    st.markdown("<br>", unsafe_allow_html=True)

    # ── 瀑布傳導核心面板 ────────────────────────────────────
    if chain_tfs:
        with st.spinner("計算傳導鏈..."):
            cascade   = analyze_cascade(symbol, chain_tfs)
            resonance = calc_resonance(cascade, confirm_tfs, trigger_tf)

        # 標題 + 共振評分
        col_t, col_s = st.columns([3,2])
        with col_t:
            st.markdown("#### 🌊 瀑布動能傳導鏈")
        with col_s:
            st.markdown(
                f"<div style='text-align:right;margin-top:10px'>{stars_html(resonance['score'],resonance['max'])}</div>",
                unsafe_allow_html=True)

        # ── 預警橫幅（v2.2 計分制：紅色警報卡 / 橙色觀察條）──
        if resonance["alert"]:
            trig_d  = resonance.get("trigger") or {}
            atype   = resonance.get("atype","")
            lvl     = resonance.get("level")
            pts_v   = resonance.get("pts",0)
            det_ls  = resonance.get("detail",[])
            det_html = "".join(f"&nbsp;&nbsp;• {d}<br>" for d in det_ls)
            plan_ls  = build_trade_plan(resonance.get("direction"), lvl, pts_v,
                                        trig_d, plan_style)
            plan_html = "".join(
                f"&nbsp;&nbsp;{p.strip()}<br>" for p in plan_ls
                if not p.startswith("\n【"))
            hc_v  = trig_d.get("hist_c",0)
            hcp_v = trig_d.get("hist_c_prev",0)
            d1_v  = trig_d.get("d1",0)
            rv_v  = trig_d.get("rvol")
            rv_txt = f"｜RVOL {rv_v:.2f}×" if rv_v is not None else ""

            if resonance.get("direction") == "bear" and lvl == "red":
                st.markdown(f"""<div class="alert-card-bear">
                    <div style="font-family:'IBM Plex Mono',monospace;font-size:15px;
                                font-weight:700;margin-bottom:10px;color:#9b2335;">
                        🔴 風險警報 {pts_v} 分｜{symbol} [{trigger_tf}]{rv_txt}
                    </div>
                    <div class="alert-body">
                    {atype}<br>
                    {trigger_tf} Histogram 前根 <b>{hcp_v:+.3f}</b> → 現在
                    <b style="color:#c0392b">{hc_v:+.3f}</b>｜D+1 預測
                    <b style="color:#c0392b">{d1_v:+.3f}</b><br>
                    <br><b>評分明細：</b><br>{det_html}
                    <br><b>交易建議（{plan_style}）：</b><br>{plan_html}
                    </div>
                </div>""", unsafe_allow_html=True)
            elif resonance.get("direction") == "bull" and lvl == "red":
                st.markdown(f"""<div class="alert-card">
                    <div style="font-family:'IBM Plex Mono',monospace;font-size:15px;
                                font-weight:700;margin-bottom:10px;">
                        ⚡ 進場預警 {pts_v} 分｜{symbol} [{trigger_tf}]{rv_txt}
                    </div>
                    <div class="alert-body">
                    {atype}<br>
                    {trigger_tf} Histogram 現在 <b>{hc_v:+.3f}</b>｜D+1 預測
                    <b style="color:#3d8b5e">{d1_v:+.3f}</b><br>
                    <br><b>評分明細：</b><br>{det_html}
                    <br><b>交易建議（{plan_style}）：</b><br>{plan_html}
                    </div>
                </div>""", unsafe_allow_html=True)
            elif resonance.get("direction") == "bear":
                plan_txt = "  \n".join(p.strip() for p in plan_ls if not p.startswith("\n【"))
                st.warning(f"🟠 {atype}｜" + "、".join(det_ls) + "  \n" + plan_txt)
            else:
                plan_txt = "  \n".join(p.strip() for p in plan_ls if not p.startswith("\n【"))
                st.info(f"👀 {atype}｜" + "、".join(det_ls) + "  \n" + plan_txt)

        # ── 傳導鏈總覽圖 ────────────────────────────────────
        st.plotly_chart(build_cascade_chart(cascade), use_container_width=True, key=f"cascade_{symbol}_{id(cascade)}")

        # ── 傳導鏈各時框卡片 ────────────────────────────────
        valid_c = [r for r in cascade if r.get("valid")]
        if valid_c:
            cols_c = st.columns(len(valid_c))
            for idx, r in enumerate(valid_c):
                hc  = "pos" if r["hist"]>=0 else "neg"
                is_trig = r["tf"] == trigger_tf
                border  = "border:2px solid #f0a500;" if is_trig else ""
                role    = "⚡ 觸發時框" if is_trig else ("✅ 確認時框" if r["tf"] in confirm_tfs else "")

                # D+1/D+2/D+3 顏色
                def dspan(v):
                    c = "pos" if v>=0 else "neg"
                    return f'<span class="{c}" style="font-weight:700;">{v:+.3f}</span>'

                # 如果是觸發時框且即將翻正，高亮 D+1
                d1_extra = ""
                if is_trig and r["hist"]<0 and r["d1"]>0:
                    d1_extra = ' style="background:#fff3cd;border-radius:4px;padding:0 4px;"'

                with cols_c[idx]:
                    st.markdown(f"""<div class="metric-card" style="{border}">
                        <div style="display:flex;justify-content:space-between;align-items:center;">
                            <div class="label">{r['tf'].upper()}{f" ⚠️僅{r['n_bars']}根" if r.get('n_bars', 99) < 30 else ""}</div>
                            <div style="font-size:10px;background:#e8e3da;color:#555;
                                        padding:1px 7px;border-radius:3px;font-weight:700;
                                        font-family:'IBM Plex Mono',monospace;">
                                ATR {r['atr']:.3f}
                            </div>
                        </div>
                        <div class="value {hc}" style="font-size:20px;margin:6px 0 2px;">
                            {r['hist']:+.3f}
                        </div>
                        <div style="margin-bottom:8px;">{trend_pill(r['trend'])}</div>
                        <div style="border-top:1px solid #e8e3da;padding-top:8px;
                                    font-family:'IBM Plex Mono',monospace;font-size:11px;">
                            <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
                                <span style="color:#aaa;">D+1</span>
                                <span{d1_extra}>{dspan(r['d1'])}</span>
                            </div>
                            <div style="display:flex;justify-content:space-between;margin-bottom:3px;">
                                <span style="color:#aaa;">D+2</span>{dspan(r['d2'])}
                            </div>
                            <div style="display:flex;justify-content:space-between;">
                                <span style="color:#aaa;">D+3</span>{dspan(r['d3'])}
                            </div>
                        </div>
                        {f'<div style="margin-top:7px;font-size:10px;color:#f0a500;font-weight:700;font-family:IBM Plex Mono,monospace;">{role}</div>' if role else ''}
                    </div>""", unsafe_allow_html=True)

        st.markdown("<br>", unsafe_allow_html=True)

    else:
        cascade   = []
        resonance = {"score":0,"max":0,"alert":False,"atype":None,"trigger":None}

    # ── MACD 表格 ────────────────────────────────────────────
    st.markdown("#### 📋 近 10 根 K 線 MACD 分析")
    if show_m10:       # v3.5：先看圖解，再看下方的明細表
        try:
            st.markdown(macd10_legend_html(), unsafe_allow_html=True)
            st.plotly_chart(
                build_macd10_chart(df_main, macd_s, sig_s, hist_s, df_t["_st"].tolist(), n=10,
                                   forming=main_forming, intraday=tf_cfg["interval"] in INTRADAY_IVS),
                use_container_width=True, key=f"macd10_{symbol}")
            st.markdown("**怎麼看**：" + macd10_summary(hist_s, macd_s, sig_s, df_t["_st"].tolist()))
        except Exception as _e:
            st.caption(f"圖解繪製失敗：{type(_e).__name__}: {str(_e)[:80]}")
    st.markdown(render_table(df_t), unsafe_allow_html=True)
    if df_main.attrs.get("filled"):
        st.caption("🧩 " + "、".join(df_main.attrs["filled"]) + " 的日線 Yahoo 未提供，以 1 小時線合成（收盤與成交量可能與官方略有出入）。")
    if main_forming:
        st.caption("⏳ 最後一列尚未收盤，已納入 MACD 計算與訊號判定；收盤前數值與訊號可能改變。")
    if live:
        st.markdown(live_row_html(live), unsafe_allow_html=True)
    st.markdown("<br>", unsafe_allow_html=True)

    # ── MACD 圖表 ────────────────────────────────────────────
    with st.expander(f"📈 {symbol} MACD 圖表", expanded=True):
        cdf = df_main.tail(60)
        # 疊加線：日內主時框丟掉形成中的最後一根（與其他訊號同一慣例）
        _intr = tf_cfg["interval"] in INTRADAY_IVS
        _ref  = df_main.iloc[:-1] if (not INCLUDE_FORMING and _intr and len(df_main) > 1) else df_main
        overlays = {}
        if show_fib:
            overlays["fib"] = calc_fib_levels(_ref)
        if show_sr:
            overlays["sr"]  = calc_sr_levels(_ref)
        if show_vwap:
            _vw = calc_vwap(df_main) if _intr else calc_rolling_vwap(df_main)
            overlays["vwap"]       = _vw.tail(60)
            overlays["vwap_label"] = ("主力成本線（當日VWAP）" if _intr
                                      else "主力成本線（20期滾動VWAP）")
        if show_fib and setup.get("A"):
            overlays["setup"] = setup
        _rv = (calc_rvol(df_main) if _intr else calc_rvol_simple(df_main)).tail(60)
        fig = build_macd_chart(cdf, symbol,
                                macd_s.tail(60), sig_s.tail(60), hist_s.tail(60),
                                interval=tf_cfg["interval"], overlays=overlays,
                                show_volume=show_vol, rvol=_rv)
        st.plotly_chart(fig, use_container_width=True, key=f"macd_chart_{symbol}")

    # ── v3.2 基本面：近 20 季營收／營業利潤（MACD 圖表正下方）──────────
    if show_fund or show_inst:
        _ftitle = ("基本面：營收與營業利潤（近 20 季）" + ("＋機構持股" if show_inst else "")) if show_fund else "機構持股"
        with st.expander(f"🏢 {symbol} {_ftitle}", expanded=True):
            if show_fund:
                render_fundamentals(symbol, fetch_fundamentals(symbol))
            if show_inst:      # 緊接在營收／營業利潤圖表下方
                render_institutions(symbol, fetch_institutions(symbol))

    # ── Telegram 信號 ─────────────────────────────────────────
    if chain_tfs:
        tg_msg = build_tg_msg(symbol, cascade, resonance,
                               confirm_tfs, trigger_tf, close_val, atr_main,
                               plan_style=plan_style, setup=setup_results.get(symbol), live=live, main_tf=main_tf)
        tg_msgs_all.append(tg_msg)

        # ── v2.4：蒐集排序比較數據（供排行榜與深度分析 Prompt 使用）──
        trig_d = resonance.get("trigger") or {}
        rank_data.append({
            "symbol": symbol, "close": close_val, "atr": atr_main,
            "atr_pct": (atr_main/close_val*100) if close_val else 0,
            "trend": trend,
            "alert": resonance["alert"], "direction": resonance.get("direction"),
            "level": resonance.get("level"), "pts": resonance.get("pts", 0),
            "bull_pts": resonance.get("bull_pts", 0), "bear_pts": resonance.get("bear_pts", 0),
            "atype": resonance.get("atype"),
            "score": resonance["score"], "max": resonance["max"],
            "detail": resonance.get("detail", []),
            "rvol": trig_d.get("rvol"), "below_vwap": trig_d.get("below_vwap"),
            "close_c": trig_d.get("close_c"),
            "fib": trig_d.get("fib"),
            "setup": setup_results.get(symbol),
            "live": live,
            "srp": srp,
            "verdict": build_verdict(cascade, confirm_tfs, trigger_tf, resonance,
                                     setup_results.get(symbol), market_state()),
            "vwap": trig_d.get("vwap"), "vwap_kind": trig_d.get("vwap_kind"),
            "gap_pct": trig_d.get("gap_pct"),
            "trigger_tf": trigger_tf,
            "cascade": [
                {"tf": r["tf"], "hist": r.get("hist_c", r.get("hist")), "d1": r.get("d1"),
                 "hist_live": r.get("hist"), "d2": r.get("d2"), "d3": r.get("d3"),
                 "status": r.get("status"), "trend": r.get("trend"), "atr": r.get("atr"),
                 "role": ("觸發" if r["tf"] == trigger_tf
                          else ("確認" if r["tf"] in confirm_tfs else None))}
                for r in cascade if r.get("valid")
            ],
            "trig": trig_d,
            "macd_rows": [
                {"date": x["日線"], "close": x["收盤"], "volume": x["成交量"], "macd": x["MACD"],
                 "hist": x["Hist"], "status": x["狀態"]}
                for _, x in df_t.iterrows()
            ],
        })
    else:
        tg_msg = ""

    # ── 警報自動推送（去重：symbol+方向+等級 每小時最多一次）──
    if chain_tfs and tg_auto and resonance["alert"] and tg_token and tg_chat:
        _dk = hashlib.md5(
            f"{tg_chat}|{symbol}|{resonance.get('direction')}|{resonance.get('level')}|{trigger_tf}|"
            f"{datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H')}".encode()
        ).hexdigest()
        _sent = _tg_sent_store()
        _now_ts = time.time()
        for _old in [k for k, t in _sent.items() if _now_ts - t > 7200]:
            _sent.pop(_old, None)
        if _dk not in _sent:
            ok_auto, _ = send_telegram(tg_token, tg_chat, tg_msg)
            if ok_auto:
                _sent[_dk] = _now_ts
                st.toast(f"🔔 已自動推送 {symbol} 警報", icon="📡")
    if chain_tfs:
        with st.expander(f"📡 Telegram 信號 — {symbol}"):
            st.markdown(f'<div class="tg-box">{tg_msg}</div>', unsafe_allow_html=True)

    st.markdown("---")


# ── v2.4 排序比較 + 深度分析 Prompt ─────────────────────────────
# ── v2.14 斐波那契買點掃描總表 ───────────────────────────────────
if setup_results:
    st.markdown("## 🎯 斐波那契買點掃描")
    st.caption("週線定方向 → 日線 ZigZag 找 A→B 波段與回調區 → 4H K 線確認入場（含未收盤，⏳ 期間結果可能改變）。"
               "排序：✅入場確認 > 🚀突破成立 > 🟡週線盤整輕倉 > 👀到位待確認 > 🎯蓄勢 > ⏳等待 > ⚠️過深 > ⛔週線走弱 > ❌波段失效。")
    st.dataframe(pd.DataFrame(setup_table_rows(setup_results)), hide_index=True,
                 use_container_width=True)
    _hits = [s for s, v in setup_results.items() if v["prio"] <= 2]
    if _hits:
        st.success("目前符合條件：" + "、".join(
            f"{s}（{setup_results[s]['status']}）" for s in _hits))
    else:
        st.info("目前沒有「入場確認」或「突破成立」的標的——沒有轉強訊號就繼續等待，不為買而買。")

if rank_data:
    st.markdown("## 🏆 排序比較")
    ranked = sorted(rank_data, key=rank_key, reverse=True)
    disp_rows = []
    for i, r in enumerate(ranked, 1):
        eff_dir = r["direction"] or leaning(r)
        sub     = max(r.get("bull_pts", 0), r.get("bear_pts", 0))
        if r["direction"]:
            dirn = {"bear":"🔴 空頭","bull":"🟢 多頭"}[r["direction"]]
        elif eff_dir:
            dirn = {"bear":f"🔴 偏空（未達門檻，潛在 {sub} 分）",
                    "bull":f"🟢 偏多（未達門檻，潛在 {sub} 分）"}[eff_dir]
        else:
            dirn = "⚪ 中性"
        lvl  = {"red":"🔴 紅色警報","yellow":"🟠 橙色觀察",None:"⚪ 靜默"}.get(r["level"],"⚪ 靜默")
        disp_rows.append({
            "排名": i, "代碼": r["symbol"], "方向": dirn, "等級": lvl,
            "評分": r["pts"] if r["pts"] else f"(潛在{sub})",
            "收盤": f"{r['close']:.2f}",
            "ATR%": f"{r['atr_pct']:.2f}%", "趨勢": r["trend"],
            "RVOL": f"{r['rvol']:.2f}×" if r.get("rvol") is not None else "—",
            "Fib": (f"{r['fib']['nearest_ratio']*100:.1f}%{r['fib']['role']}"
                    f"（{r['fib']['dist_pct']:+.2f}%）") if r.get("fib") else "—",
            "VWAP位置": (
                f"{'下方' if r['below_vwap'] else '上方'} "
                f"{abs(r.get('close_c', r['close'])/r['vwap']-1)*100:.2f}%"
                if r.get("vwap") and r.get("below_vwap") is not None else "—"
            ),
        })
    st.dataframe(pd.DataFrame(disp_rows), hide_index=True, use_container_width=True)
    if all(r["pts"] == 0 for r in rank_data):
        st.caption("⚠️ 這批標的目前都沒有正式警報（大時框本來就少見翻轉屬正常），"
                   "排序改用「潛在傾向分」——僅供參考，不代表已觸發訊號。")

    st.markdown("#### 📋 最佳股票分析 Prompt · 複製後貼入任意 AI 進行深度分析")
    st.caption("本系統只做技術面 + 量能的程式化判定；把下方內容貼給 ChatGPT / Claude / "
               "Gemini 等，可補上基本面、新聞、產業比較等本系統覆蓋不到的部分。")
    prompt_text = build_analysis_prompt(rank_data, main_tf, trigger_tf,
                                        chain_tfs=chain_tfs, confirm_tfs=confirm_tfs,
                                        plan_style=plan_style)
    st.code(prompt_text, language="markdown")

st.markdown("---")

# ── 批量發送 Telegram ─────────────────────────────────────────
if tg_send:
    if not tg_token or not tg_chat:
        st.error("請填寫 Bot Token 和 Chat ID")
    else:
        ok = 0
        for msg in tg_msgs_all:
            if send_telegram(tg_token, tg_chat, msg)[0]:
                ok += 1
            time.sleep(0.5)
        st.success(f"✅ 已發送 {ok}/{len(tg_msgs_all)} 個信號")



# ══════════════════════════════════════════════════════════════
# 回測區塊（主頁面底部）
# ══════════════════════════════════════════════════════════════
st.markdown("# 📊 三步瀑布傳導回測")
st.markdown("""
<div style="font-family:'IBM Plex Mono',monospace;font-size:12px;color:#888;
            background:#fff8f0;border:1px solid #d4cfc6;border-left:4px solid #5a7fa8;
            border-radius:8px;padding:12px 16px;margin-bottom:12px;line-height:1.9;">
<b>回測邏輯（忠實還原三步入場）：</b><br>
Step 1 &nbsp;→&nbsp; 1d + 1h Histogram > 0 &nbsp;（大方向多頭確認）<br>
Step 2 &nbsp;→&nbsp; 5m D+1 > 0 &nbsp;+&nbsp; 15m D+1 > 0 &nbsp;+&nbsp; 30m D+1 > 0 &nbsp;（傳導鏈預警）<br>
Step 3 &nbsp;→&nbsp; 30m Histogram 前根 &lt; 0 → 當根 ≥ 0 &nbsp;（實際翻正，執行入場）<br>
<b>數據範圍：最近 60 天日內數據（5m / 15m / 30m / 1h / 1d）</b>
</div>
""", unsafe_allow_html=True)
st.markdown("---")

# ── 回測參數設定 ──────────────────────────────────────────────
bc1, bc2, bc3, bc4 = st.columns(4)
with bc1:
    bt_symbols = st.multiselect(
        "回測股票",
        symbols if symbols else DEFAULT_SYMBOLS,
        default=symbols[:1] if symbols else ["TSLA"],
    )
with bc2:
    bt_exit_mode = st.radio(
        "📤 出場模式",
        ["固定根數", "30m轉負", "1d/1h轉負"],
        index=0,
        help=(
            "固定根數：持倉滿 N 根 30m K 線後平倉\n"
            "30m轉負：30m Histogram 再次轉負時出場\n"
            "1d/1h轉負：1h 或 1d Histogram 轉負時出場（跟隨大趨勢）"
        ),
    )
    bt_hold = st.slider(
        "固定根數（30m K線）" if bt_exit_mode == "固定根數" else "保底根數倍率參考",
        3, 48, 6,
        disabled=(bt_exit_mode != "固定根數"),
        help="固定根數模式：持倉 N 根後平倉\n動態模式：作為保底上限倍率的基礎",
    )
with bc3:
    bt_atr_sl = st.slider("止損 (×ATR 30m)", 0.5, 3.0, 1.5, 0.5)
    bt_atr_tp = st.slider("止盈 (×ATR 30m)", 1.0, 6.0, 3.0, 0.5)
    bt_cost   = st.slider("單邊成本 %（手續費+滑價）", 0.0, 0.20, 0.05, 0.01,
                          help="每筆來回扣 2×此值；高波動股（如 TSLA）建議 ≥0.05")
with bc4:
    st.markdown("**出場模式說明**")
    if bt_exit_mode == "固定根數":
        _md_title = "🕐 固定根數"
        _md_info  = f"持倉 <b>{bt_hold}</b> 根 30m K線 ≈ {bt_hold//2}小時<br>止損/盈：30m ATR<br><br>適合：短線、震盪市"
    elif bt_exit_mode == "30m轉負":
        _md_title = "🔄 30m 轉負出場"
        _md_info  = "30m Histogram 正→負 時出場<br>止損/盈：30m ATR<br><br>適合：日內趨勢跟蹤"
    else:
        _md_title = "📅 1d/1h 轉負出場"
        _md_info  = "1h 或 1d Histogram 轉負時出場<br>止損/盈：30m ATR<br><br>適合：波段持倉數天"
    st.markdown(
        '<div class="metric-card" style="font-size:11px;line-height:1.9;">'
        + '<div class="label">' + _md_title + '</div>'
        + '<div style="margin-top:8px;">' + _md_info + '</div></div>',
        unsafe_allow_html=True,
    )
    run_bt = st.button("🚀 開始回測", type="primary", use_container_width=True)

if run_bt and bt_symbols:
    for bt_sym in bt_symbols:
        mode_label = {
            "固定根數":  f"固定 {bt_hold} 根 30m",
            "30m轉負":   "30m Histogram 轉負",
            "1d/1h轉負": "1d/1h Histogram 轉負",
        }[bt_exit_mode]
        st.markdown(f"## 📈 {bt_sym}  —  最近60天 · 出場：{mode_label}")
        st.caption("回測規則：高時框只用已收盤數據、止損止盈以 K 線高低點判定（跳空以開盤價成交、"
                   "同根雙觸視為止損）、ATR 取入場當下值、已扣單邊成本。")

        with st.spinner(f"載入 {bt_sym} 多時框數據並計算..."):
            result = run_cascade_backtest(
                bt_sym, atr_sl=bt_atr_sl, atr_tp=bt_atr_tp,
                hold_bars=bt_hold, exit_mode=bt_exit_mode,
                cost_pct=bt_cost,
            )

        # 錯誤處理
        if "error" in result:
            st.error(f"⚠️ {bt_sym}：{result['error']}")
            continue

        if result.get("total", 0) == 0:
            diag = result.get("diag", {})
            total_bars  = diag.get("total_bars",  "?")
            step1_pass  = diag.get("step1_pass",  0)
            step2_alert = diag.get("step2_alert", 0)
            step3_entry = diag.get("step3_entry", 0)

            # 找出卡在哪一步
            if step1_pass == 0:
                bottleneck = "❌ Step 1 從未通過：1d / 1h Histogram 未同時 > 0（大方向未確認多頭）"
                tip = "目前市場可能處於空頭或震盪。建議等待 1d 和 1h 同時翻正後再回測。"
            elif step2_alert == 0:
                bottleneck = "❌ Step 2 從未觸發：Step1 通過但傳導鏈 D+1 未同時預測翻正"
                tip = "5m / 15m / 30m 的 D+1 預測未能同時 > 0。可能是震盪市，或樣本期（60天）內符合條件的機會太少。"
            elif step3_entry == 0:
                bottleneck = "❌ Step 3 從未入場：預警發出但 30m Histogram 翻正時 Step1 已失效"
                tip = "預警發出的下一根 K 線，1d 或 1h 已轉負。市場變化快，大方向短暫失效。可嘗試放寬 Step1 條件。"
            else:
                bottleneck = "⚠️ 信號找到但未生成交易記錄，請檢查數據"
                tip = ""

            st.warning(f"⚠️ {bt_sym}：60天內未找到完整三步入場信號")
            st.markdown(f"""
            <div style="background:#fff8f0;border:1px solid #d4cfc6;border-radius:10px;
                        padding:16px 20px;font-family:'IBM Plex Mono',monospace;font-size:12px;
                        line-height:2;">
            <b>📊 診斷報告</b><br>
            ─────────────────────────────────────<br>
            總 30m K 線數：<b>{total_bars}</b> 根<br>
            Step 1 通過（1d+1h 同時多頭）：<b>{step1_pass}</b> 根
            &nbsp;{"✅" if step1_pass > 0 else "❌"}<br>
            Step 2 預警觸發（傳導鏈D+1翻正）：<b>{step2_alert}</b> 次
            &nbsp;{"✅" if step2_alert > 0 else "❌"}<br>
            Step 3 實際入場（30m翻正）：<b>{step3_entry}</b> 次
            &nbsp;{"✅" if step3_entry > 0 else "❌"}<br>
            ─────────────────────────────────────<br>
            <b>瓶頸：</b>{bottleneck}<br>
            <b>建議：</b>{tip}
            </div>
            """, unsafe_allow_html=True)
            continue

        # ── KPI 卡片 ──────────────────────────────────────
        st.markdown(render_bt_kpi(result, bt_sym, bt_hold, bt_atr_sl, bt_atr_tp),
                    unsafe_allow_html=True)

        # ── 主圖：入場標注在 30m 圖上 ───────────────────────
        st.markdown("##### 🎯 30m K線入場/出場標注圖")
        st.markdown("""
        <div style="font-size:11px;color:#aaa;font-family:'IBM Plex Mono',monospace;margin-bottom:6px;">
        ▲ 綠色三角 = 盈利入場 &nbsp;|&nbsp; ▲ 紅色三角 = 虧損入場 &nbsp;|&nbsp;
        橙色虛線 = D+1預測（翻正即觸發Step2）
        </div>""", unsafe_allow_html=True)
        fig_entry = build_bt_entry_chart(result["aligned"], result["trades"])
        st.plotly_chart(fig_entry, use_container_width=True, key=f"bt_entry_{bt_sym}")

        # ── 副圖：權益曲線 ────────────────────────────────
        st.markdown("##### 📉 累計收益曲線")
        fig_eq = build_equity_curve(result["trades"])
        st.plotly_chart(fig_eq, use_container_width=True, key=f"bt_eq_{bt_sym}")

        # ── 出場原因分析 ──────────────────────────────────
        col_pie, col_reason, col_extreme = st.columns(3)
        df_t_bt = pd.DataFrame(result["trades"])

        with col_pie:
            st.markdown("##### 出場原因分佈")
            rc_counts = df_t_bt["exit_reason"].value_counts()
            fig_pie = go.Figure(go.Pie(
                labels=rc_counts.index.tolist(),
                values=rc_counts.values.tolist(),
                marker=dict(colors=["#c0392b","#3d8b5e","#5a7fa8","#e07b39","#8e6bb0","#999999"]),
                textinfo="label+percent", hole=0.4,
            ))
            fig_pie.update_layout(
                paper_bgcolor="#fff8f0",
                font=dict(family="IBM Plex Mono", size=11),
                margin=dict(l=0,r=0,t=10,b=0), height=220, showlegend=False,
            )
            st.plotly_chart(fig_pie, use_container_width=True, key=f"bt_pie_{bt_sym}")

        with col_reason:
            st.markdown("##### 各出場方式勝率")
            for reason in df_t_bt["exit_reason"].value_counts().index:
                sub = df_t_bt[df_t_bt["exit_reason"]==reason]
                if len(sub) == 0: continue
                wr_r = sub["win"].mean()*100
                wc_r = "#3d8b5e" if wr_r>=55 else ("#e07b39" if wr_r>=45 else "#c0392b")
                st.markdown(f"""<div class="metric-card" style="margin-bottom:8px;">
                    <div class="label">{reason}</div>
                    <div class="value" style="color:{wc_r};font-size:20px;">{wr_r:.1f}%</div>
                    <div class="sub">{len(sub)}筆 · 均 {sub['pnl_pct'].mean():+.2f}%</div>
                </div>""", unsafe_allow_html=True)

        with col_extreme:
            st.markdown("##### 最佳 / 最差")
            best  = df_t_bt.loc[df_t_bt["pnl_pct"].idxmax()]
            worst = df_t_bt.loc[df_t_bt["pnl_pct"].idxmin()]
            st.markdown(f"""
            <div class="metric-card" style="margin-bottom:8px;border:1.5px solid #3d8b5e;">
                <div class="label">🏆 最佳交易</div>
                <div class="value pos">{best['pnl_pct']:+.2f}%</div>
                <div class="sub">{str(best['entry_time'])[:16]}</div>
                <div class="sub">{best['exit_reason']}</div>
            </div>
            <div class="metric-card" style="border:1.5px solid #c0392b;">
                <div class="label">💥 最差交易</div>
                <div class="value neg">{worst['pnl_pct']:+.2f}%</div>
                <div class="sub">{str(worst['entry_time'])[:16]}</div>
                <div class="sub">{worst['exit_reason']}</div>
            </div>""", unsafe_allow_html=True)

        # ── 逐筆明細 ──────────────────────────────────────
        with st.expander("🔍 逐筆交易明細（最近25筆）"):
            st.markdown(render_trades_table(result["trades"], max_rows=25),
                        unsafe_allow_html=True)

        st.markdown("---")

elif not run_bt:
    st.markdown("""
    <div style="text-align:center;padding:40px;color:#aaa;
                font-family:'IBM Plex Mono',monospace;font-size:13px;">
    👆 選擇股票，設定參數，點擊「開始回測」<br><br>
    系統將嚴格按照三步入場邏輯，在最近60天30m K線上<br>
    模擬每一個信號的入場和出場，統計真實成功率
    </div>
    """, unsafe_allow_html=True)

st.markdown("""
<div style='text-align:center;color:#bbb;font-size:11px;margin-top:20px;
            font-family:IBM Plex Mono,monospace;'>
MACD 瀑布動能傳導系統 v3.0 ｜ 數據：Yahoo Finance ｜ 僅供參考，不構成投資建議
</div>
""", unsafe_allow_html=True)
