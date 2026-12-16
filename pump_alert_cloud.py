#!/usr/bin/env python3
"""
OKX Pump Alarmı & v5 All-Weather Quant Simülasyon Motoru — GitHub Actions
--------------------------------------------------------------------------
- Boğa / Toparlanma Rejimi (Kanal B — Spot Long):
  `vol24h >= $300K`, `Close >= 24s VWAP`, `RSI(14) <= 70`, `4s ön yükseliş <= %12`,
  `OFI >= 0`, `Taker >= %50` koşullarını geçen sinyalleri Göreli Güç (`CSM`) puanına göre
  sıralar; OTE `Fib 0.65` limit emri, `+%1.6R`'de `%50` kısmi kâr + Chandelier ATR iz süren
  stop ve `12s` zombi zaman stopu uygular. AYI rejiminde Spot Long açmaz (nakitte korur).
- Teyitli Ayı Rejimi (Kanal S — OKX USDT-SWAP Short):
  BTC `1H EMA50 < 1H EMA200` ve `7g TSMOM <= -%5` olduğunda saatlik kapanışlarda yüksek hacimli
  (`vol24h >= $800K`) zayıf coinlerin `20s Donchian` destek kırılımlarına `2.5x ATR` SL /
  `2.2R` TP ve `72s` zaman stopu ile Short açar.
"""
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import ml_scorer as ml
import paper_trader as pt

BASE = os.path.dirname(os.path.abspath(__file__))
LIST_PATH = os.environ.get("COINS_FILE", os.path.join(BASE, "coins.txt"))
STATE_PATH = os.environ.get("STATE_FILE", os.path.join(BASE, "state.json"))
TRADES_JSON = os.environ.get("TRADES_FILE", os.path.join(BASE, "data", "sim_trades.json"))
DATA_DIR = os.path.dirname(TRADES_JSON)
TRADES_CSV = os.path.join(DATA_DIR, "sim_trades.csv")
FAKE_JSON = os.environ.get("FAKE_FILE", os.path.join(DATA_DIR, "fake_pumps.json"))
EQUITY_SVG = os.path.join(DATA_DIR, "equity_curve.svg")
REPORT_MD = os.environ.get("REPORT_FILE", os.path.join(BASE, "RAPOR.md"))
DASHBOARD_JSON = os.environ.get("DASHBOARD_FILE", os.path.join(BASE, "docs", "data.json"))
OKX = "https://www.okx.com"


def env_num(name, default, cast=float):
    v = os.environ.get(name)
    try:
        return cast(v) if v not in (None, "") else default
    except ValueError:
        return default


def env_bool(name, default=True):
    v = os.environ.get(name)
    if v in (None, ""):
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


THRESHOLD = env_num("THRESHOLD_PCT", 5.0)
WINDOW = env_num("WINDOW_MINUTES", 15, int)
COOLDOWN = env_num("COOLDOWN_MINUTES", 720, int)       # 12 saat
HEARTBEAT_HOUR = env_num("HEARTBEAT_HOUR", 9, int)     # -1 = kapalı
MIN_VOL_MED_X = env_num("MIN_VOL_MEDIAN_MULT", 1.8)    # kendi kısa vade medyanının >= 1.8x
MIN_VOL_24H_X = env_num("MIN_VOL_24H_MULT", 1.8)       # 24s ortalama 15dk hacminin >= 1.8x
MIN_VOL_15M = env_num("MIN_VOL_15M", 1000.0)           # boş tahta alt sınırı ($)
MIN_VOL_24H = env_num("MIN_VOL_24H", 300000.0)         # sığ altcoin kayıplarını kesen $300K eşiği
MAX_SPREAD = env_num("MAX_SPREAD_PCT", 1.0)            # maks bid-ask makası (%)
MAX_WICK = env_num("MAX_WICK_PCT", 45.0)               # maks üst fitil (%)
MAX_DROP_PEAK = env_num("MAX_DROP_PEAK_PCT", 1.5)      # tepeden maks geri çekilme (%)
BTC_MAX_DROP = env_num("BTC_MAX_DROP_15M", -1.5)       # BTC 15dk çöküş eşiği (%)
REQUIRE_GREEN = env_bool("REQUIRE_GREEN_CANDLE", True) # giriş mumu yeşil olmalı
MAX_OPEN_TRADES = env_num("MAX_OPEN_TRADES", 5, int)   # kanal başına maks açık işlem
MAX_PER_CATEGORY = env_num("MAX_PER_CATEGORY", 2, int) # aynı kategoriden (örn. MEME) maks açık işlem
DAILY_MAX_LOSS_R = env_num("DAILY_MAX_LOSS_R", -3.0)   # günlük zarar freni (-3R = -$60)
MAX_ASK_WALL_RATIO = env_num("MAX_ASK_WALL_RATIO", 4.0)
MIN_OFI = env_num("MIN_OFI", 0.0)
MIN_TAKER_BUY_PCT = env_num("MIN_TAKER_BUY_PCT", 50.0)
BTC_MACRO_FILTER = env_bool("BTC_MACRO_FILTER", True)
BEAR_VOL_MULT = env_num("BEAR_VOL_MULT", 3.0)
ENABLE_MARKET_A = env_bool("ENABLE_MARKET_A", False)
ENABLE_PULLBACK_B = env_bool("ENABLE_PULLBACK_B", True)   # Kanal B: OTE 0.65 + 24s VWAP + Chandelier Long
ENABLE_BEAR_SHORT_S = env_bool("ENABLE_BEAR_SHORT_S", True) # Kanal S: TSMOM Ayı 1H Donchian SWAP Short
SHORT_MIN_VOL_24H = env_num("SHORT_MIN_VOL_24H", 800000.0)
SHORT_COOLDOWN_MIN = env_num("SHORT_COOLDOWN_MINUTES", 1440, int)
ENABLE_ML_FILTER = env_bool("ENABLE_ML_FILTER", False)
ML_MIN_PROB = env_num("ML_MIN_PROB", 0.28)

MAX_LOOKBACK = 60
WARN_EVERY = 3 * 3600
TR = timezone(timedelta(hours=3))

# Duyuru başlıklarında sık geçen İngilizce kelimelerle çakışan kısa ticker'lar
COMMON_WORDS = {
    "ONE", "DATA", "SAFE", "MOVE", "LAYER", "CORE", "GAS", "BABY", "MASK",
    "ID", "CAT", "DOG", "FUN", "WIN", "HOT", "SUN", "KEY", "BOX", "ICE",
    "PRO", "MAX", "CITY", "FLOW", "OPEN", "LIVE", "HIGH", "LOW", "NEW",
}
BAD_NEWS_KW = (
    "delist", "suspend", "cease", "halt", "reverse stock split",
    "termination", "post-only", "hack", "exploit", "insolvency",
)


def log(m):
    print(f"[{datetime.now(TR):%Y-%m-%d %H:%M:%S}] {m}", flush=True)


# ---------------- OKX ----------------
def get_json(url, timeout=15, retries=3):
    last_err = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pump-alert/2.2"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            if d.get("code") == "50011":
                time.sleep(1 + i)
                continue
            return d
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            if e.code in (401, 403, 451):
                break
        except Exception as e:
            last_err = str(e)
        time.sleep(1 + i)
    raise RuntimeError(last_err or "bilinmeyen hata")


def fetch_candles(sym, limit=100):
    """1m mumlar, eskiden yeniye: [(ts_ms, open, high, low, close, vol_usdt), ...]"""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=1m&limit={limit}")
    if d.get("code") not in ("0", None):
        raise RuntimeError(f"OKX {d.get('code')}: {d.get('msg')}")
    out = [
        (int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7] or 0))
        for r in (d.get("data") or [])
    ]
    out.reverse()
    return out


def fetch_15m_context(sym, limit=100):
    """Aday coin için son 100 adet 15m mumu çeker: 24s VWAP, ön RSI(14), 4s/24s getiri ve ATR(14) üretir."""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=15m&limit={limit}", timeout=10, retries=2)
    if d.get("code") not in ("0", None):
        raise RuntimeError(f"OKX 15m {d.get('code')}: {d.get('msg')}")
    bars = [
        (int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7] or 0.0))
        for r in reversed(d.get("data") or [])
    ]
    if len(bars) < 25:
        return None
    closes = [b[4] for b in bars]
    rsi_pre = ml.calc_rsi(closes[:-2] if len(closes) > 16 else closes[:-1], 14)
    ret_4h_pre = ((closes[-2] / closes[-18] - 1.0) * 100.0) if len(closes) >= 19 and closes[-18] > 0 else 0.0
    ret_24h = ((closes[-1] / bars[max(0, len(bars) - 96)][1] - 1.0) * 100.0) if bars[max(0, len(bars) - 96)][1] > 0 else 0.0
    w24 = bars[-96:]
    vn = vd = 0.0
    for b in w24:
        typ = (b[2] + b[3] + b[4]) / 3.0
        if typ > 0 and b[5] > 0:
            vn += b[5]
            vd += b[5] / typ
    vwap_24h = (vn / vd) if vd > 0 else closes[-1]
    trs = [
        max(bars[k][2] - bars[k][3], abs(bars[k][2] - bars[k - 1][4]), abs(bars[k][3] - bars[k - 1][4]))
        for k in range(max(1, len(bars) - 14), len(bars))
    ]
    atr15 = (sum(trs) / len(trs)) if trs else (closes[-1] * 0.015)
    return {
        "rsi14": rsi_pre,
        "ret_4h_pre": round(ret_4h_pre, 2),
        "ret_24h": round(ret_24h, 2),
        "vwap_24h": vwap_24h,
        "atr15": atr15,
    }


def fetch_1h_bars(sym, limit=65):
    """Kanal S 1H Donchian destek kırılımı taraması için son 65 adet tamamlanmış 1H mumu çeker."""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=1H&limit={limit}", timeout=10, retries=2)
    if d.get("code") not in ("0", None):
        raise RuntimeError(f"OKX 1H {d.get('code')}: {d.get('msg')}")
    rows = [
        (int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7] or 0.0), int(r[8] or 1))
        for r in reversed(d.get("data") or [])
    ]
    # Son mum henüz kapanmadıysa (confirm == 0) çıkar
    if rows and rows[-1][6] == 0:
        rows = rows[:-1]
    return [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]


_ANN_CACHE = {"ts": 0.0, "titles": []}
_MACRO_CACHE = {"ts": 0.0, "info": None}
_SWAP_CACHE = {"ts": 0.0, "bases": set()}


def fetch_swap_bases():
    now = time.time()
    if _SWAP_CACHE["bases"] and (now - _SWAP_CACHE["ts"]) < 3600:
        return _SWAP_CACHE["bases"]
    try:
        d = get_json(f"{OKX}/api/v5/public/instruments?instType=SWAP", timeout=12, retries=2)
        bases = {
            it["instId"].replace("-USDT-SWAP", "")
            for it in (d.get("data") or [])
            if it.get("settleCcy") == "USDT" and it.get("state") == "live"
        }
        if bases:
            _SWAP_CACHE.update(ts=now, bases=bases)
    except Exception as e:
        log(f"SWAP listesi uyarısı: {e}")
    return _SWAP_CACHE["bases"]


def _calc_ema(vals, period):
    if not vals:
        return 0.0
    k = 2.0 / (period + 1)
    ema = vals[0]
    for v in vals[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def fetch_btc_macro():
    """
    v5 Hızlı Çoklu-Zaman-Dilimi Makro Rejimi:
    - BTC 1H EMA50 vs 1H EMA200 (~4S EMA50) ile gecikmesiz BOĞA / TOPARLANMA / AYI tespiti (Bug #9 Fix).
    - 7 günlük TSMOM (<= -%5.0) ile teyitli Ayı Kırılım Short (Kanal S) aktivasyonu.
    """
    now = time.time()
    if _MACRO_CACHE["info"] and (now - _MACRO_CACHE["ts"]) < 600:
        return _MACRO_CACHE["info"]
    info = {
        "regime": "BOĞA" if not BTC_MACRO_FILTER else "TOPARLANMA",
        "btc_price": 0.0,
        "ema50_4h": 0.0,
        "ema200_1d": 0.0,
        "btc_ret_24h": 0.0,
        "btc_ret_7d": 0.0,
        "tsmom_bear": False,
        "req_vol_med_x": MIN_VOL_MED_X,
    }
    if not BTC_MACRO_FILTER:
        info["regime"] = "KAPALI"
        _MACRO_CACHE.update(ts=now, info=info)
        return info
    try:
        dh = get_json(f"{OKX}/api/v5/market/candles?instId=BTC-USDT&bar=1H&limit=220", timeout=12, retries=2)
        d1 = get_json(f"{OKX}/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=220", timeout=12, retries=2)
        closes_1h = [float(r[4]) for r in reversed(dh.get("data") or [])]
        closes_1d = [float(r[4]) for r in reversed(d1.get("data") or [])]
        if len(closes_1h) >= 170 and closes_1d:
            px = closes_1h[-1]
            ema50_1h = _calc_ema(closes_1h, 50)
            ema200_1h = _calc_ema(closes_1h, 200)
            ema200_1d = _calc_ema(closes_1d, 200)
            ret_24h = (px / closes_1h[-25] - 1.0) * 100.0 if closes_1h[-25] > 0 else 0.0
            ret_7d = (px / closes_1h[-169] - 1.0) * 100.0 if closes_1h[-169] > 0 else 0.0
            if px < ema200_1h and ema50_1h < ema200_1h:
                regime = "AYI"
                req_x = max(MIN_VOL_MED_X, BEAR_VOL_MULT)
            elif px > ema200_1h and ema50_1h > ema200_1h:
                regime = "BOĞA"
                req_x = MIN_VOL_MED_X
            else:
                regime = "TOPARLANMA"
                req_x = 2.25
            info = {
                "regime": regime,
                "btc_price": round(px, 1),
                "ema50_4h": round(ema200_1h, 1),
                "ema200_1d": round(ema200_1d, 1),
                "btc_ret_24h": round(ret_24h, 2),
                "btc_ret_7d": round(ret_7d, 2),
                "tsmom_bear": bool(regime == "AYI" and ret_7d <= -5.0),
                "req_vol_med_x": req_x,
            }
            _MACRO_CACHE.update(ts=now, info=info)
    except Exception as e:
        log(f"BTC makro rejim uyarısı: {e}")
    return info


def fetch_market_context(syms):
    """Tickers (hacim/spread) ve OKX delist/kötü haber engellerini tek seferde çeker."""
    tickers = {}
    try:
        d = get_json(f"{OKX}/api/v5/market/tickers?instType=SPOT")
        for t in d.get("data") or []:
            last = float(t.get("last") or 0)
            bid = float(t.get("bidPx") or 0)
            ask = float(t.get("askPx") or 0)
            spread = ((ask - bid) / bid * 100) if (bid > 0 and ask > 0) else 99.0
            tickers[t["instId"]] = {
                "last": last,
                "vol24h": float(t.get("volCcy24h") or 0),
                "high24h": float(t.get("high24h") or 0),
                "low24h": float(t.get("low24h") or 0),
                "spread": spread,
            }
    except Exception as e:
        log(f"Ticker çekme uyarısı: {e}")

    blocked = {}
    # 1) OKX Instruments: state != live veya expTime (delist tarihi) olanlar
    try:
        inst_d = get_json(f"{OKX}/api/v5/public/instruments?instType=SPOT")
        for it in inst_d.get("data") or []:
            sid = it.get("instId")
            if sid not in syms:
                continue
            if it.get("state") != "live":
                blocked[sid] = f"OKX durum: {it.get('state')}"
            elif it.get("expTime"):
                blocked[sid] = "OKX Delist planlandı (expTime)"
    except Exception as e:
        log(f"Instruments kontrol uyarısı: {e}")

    # 2) OKX Duyurular (30 dk önbellekli)
    now = time.time()
    if now - _ANN_CACHE["ts"] > 1800:
        titles = []
        for q in ("annType=announcements-delistings", "page=1"):
            try:
                ad = get_json(f"{OKX}/api/v5/support/announcements?{q}")
                for blk in ad.get("data") or []:
                    for det in blk.get("details") or []:
                        t_str = det.get("title") or ""
                        p_ms = int(det.get("pTime") or 0)
                        # Son 30 gün duyuruları
                        if t_str and (not p_ms or (now * 1000 - p_ms) < 30 * 86400_000):
                            titles.append((det.get("annType", ""), t_str))
            except Exception:
                continue
        _ANN_CACHE["titles"] = titles
        _ANN_CACHE["ts"] = now

    for sym in syms:
        if sym in blocked:
            continue
        coin = sym.replace("-USDT", "")
        if len(coin) < 2:
            continue
        pat = re.compile(rf"(?<![A-Z0-9]){re.escape(coin)}(?:USDT|/USDT|-USDT)?(?![A-Z0-9])")
        for ann_type, title in _ANN_CACHE["titles"]:
            tl = title.lower()
            is_bad = (ann_type == "announcements-delistings") or any(k in tl for k in BAD_NEWS_KW)
            if not is_bad:
                continue
            if coin in COMMON_WORDS and f"{coin}USDT" not in title and f"{coin}/USDT" not in title:
                continue
            if pat.search(title):
                blocked[sym] = f"OKX Duyuru: {title[:65]}"
                break

    return tickers, blocked


def fetch_microstructure(sym):
    """Yalnızca aday coin için OKX top-20 emir defteri (OFI / satış duvarı) ve 5m taker alış oranını çeker."""
    info = {"ofi": None, "ask_wall_ratio": None, "taker_buy_pct": None}
    try:
        bd = get_json(f"{OKX}/api/v5/market/books?instId={sym}&sz=20", timeout=10, retries=2)
        rows = bd.get("data") or []
        if rows:
            bids = sum(float(p) * float(sz) for p, sz, *_ in (rows[0].get("bids") or []))
            asks = sum(float(p) * float(sz) for p, sz, *_ in (rows[0].get("asks") or []))
            if bids + asks > 0:
                info["ofi"] = round((bids - asks) / (bids + asks), 2)
                info["ask_wall_ratio"] = round(asks / max(bids, 1.0), 2)
    except Exception:
        pass
    try:
        coin = sym.split("-")[0]
        td = get_json(f"{OKX}/api/v5/rubik/stat/taker-volume?ccy={coin}&instType=SPOT&period=5m", timeout=10, retries=2)
        trows = td.get("data") or []
        if trows:
            buy_v = float(trows[0][1] or 0)
            sell_v = float(trows[0][2] or 0)
            if buy_v + sell_v > 0:
                info["taker_buy_pct"] = round(buy_v / (buy_v + sell_v) * 100.0, 1)
    except Exception:
        pass
    return info


def max_rise(candles, window, check_from_ms):
    """1m mumlarda check_from_ms sonrasında dipten en yüksek kapanışa yükseliş."""
    best = None
    for i, (ts, _o, _h, _l, _c, _v) in enumerate(candles):
        if ts < check_from_ms:
            continue
        win = candles[max(0, i - window + 1): i + 1]
        lo_idx = min(range(len(win)), key=lambda k: win[k][3])
        lo = win[lo_idx][3]
        if lo <= 0:
            continue
        peak = max(c[4] for c in win[lo_idx:])
        pct = (peak / lo - 1) * 100
        if best is None or pct > best[0]:
            best = (pct, lo, peak, ts)
    return best


def analyze_quality(sym, candles, tickers, blocked, btc_chg_15m, macro_info=None):
    """Aday coini makro rejime duyarlı hacim, spread, fitil, bayat tepe, BTC ve delist açısından ölçer."""
    last_c = candles[-1]
    _ts, c_open, c_high, c_low, c_close, _v = last_c
    win15 = candles[-WINDOW:]
    vol15 = sum(c[5] for c in win15)

    # Önceki 15 dakikalık blokların medyanı (5 blok = 75 dk'ya kadar)
    prev_blocks = []
    hist = candles[:-WINDOW]
    for end_i in range(len(hist), 0, -WINDOW):
        blk = hist[max(0, end_i - WINDOW): end_i]
        if len(blk) >= 5:
            prev_blocks.append(sum(c[5] for c in blk))
    med15 = statistics.median(prev_blocks) if prev_blocks else 0.0
    vol_med_x = (vol15 / med15) if med15 > 0 else 0.0

    peak15 = max(c[4] for c in win15)
    peak15_high = max(c[2] for c in win15)  # Bug #8 Fix: gerçek fitil zirvesi
    swing_low = min(c[3] for c in win15)
    drop_from_peak = (1 - c_close / peak15) * 100 if peak15 > 0 else 0.0
    impulse_wick_pct = ((peak15_high - c_close) / (peak15_high - swing_low) * 100) if peak15_high > swing_low else 0.0
    wick_1m = ((c_high - max(c_open, c_close)) / (c_high - c_low) * 100) if c_high > c_low else 0.0
    wick_pct = max(wick_1m, impulse_wick_pct)  # Bug #6 Fix: çok-mumlu tepe reddi kontrolü
    green = c_close >= c_open

    swing_sl_pct = (1 - swing_low / c_close) * 100 if c_close > 0 else 2.0

    tk = tickers.get(sym, {})
    vol24h = tk.get("vol24h", 0.0)
    high24h = tk.get("high24h", 0.0)
    low24h = tk.get("low24h", 0.0)
    pos_24h = ((c_close - low24h) / (high24h - low24h)) if (high24h > low24h > 0) else 0.5
    spread = tk.get("spread", 99.0)
    avg15_24h = vol24h / 96.0
    vol_24h_x = (vol15 / avg15_24h) if avg15_24h > 0 else 0.0

    req_med_x = macro_info["req_vol_med_x"] if macro_info else MIN_VOL_MED_X
    reasons = []
    if sym in blocked:
        reasons.append("Delist/Haber")
    if spread > MAX_SPREAD:
        reasons.append(f"Spread(%{spread:.1f})")
    if vol24h < MIN_VOL_24H:
        reasons.append(f"Düşük24sVol(<${MIN_VOL_24H/1000:.0f}K)")
    if vol15 < MIN_VOL_15M:
        reasons.append("BoşTahta")
    if med15 <= 0 or vol_med_x < req_med_x:
        tag = f"[{macro_info['regime']}]" if (macro_info and req_med_x > MIN_VOL_MED_X) else ""
        reasons.append(f"HacimMed({vol_med_x:.1f}x<{req_med_x:g}x{tag})")
    if avg15_24h <= 0 or vol_24h_x < MIN_VOL_24H_X:
        reasons.append(f"Hacim24s({vol_24h_x:.1f}x<{MIN_VOL_24H_X:g}x)")
    if drop_from_peak > MAX_DROP_PEAK:
        reasons.append(f"BayatTepe(-%{drop_from_peak:.1f})")
    if wick_pct > MAX_WICK:
        reasons.append(f"Fitil(%{wick_pct:.0f})")
    if REQUIRE_GREEN and not green:
        reasons.append("KırmızıMum")
    if sym != "BTC-USDT" and btc_chg_15m <= BTC_MAX_DROP:
        reasons.append(f"BTC({btc_chg_15m:+.1f}%)")

    return {
        "vol15": vol15,
        "med15": med15,
        "vol_med_x": vol_med_x,
        "vol_24h_x": vol_24h_x,
        "vol24h": vol24h,
        "spread_pct": spread,
        "wick_pct": wick_pct,
        "drop_from_peak_pct": drop_from_peak,
        "swing_sl_pct": swing_sl_pct,
        "swing_low": swing_low,
        "peak15": peak15,
        "peak15_high": peak15_high,
        "pos_24h": round(pos_24h, 4),
        "reasons": reasons,
    }


# ---------------- Liste / durum ----------------
def load_symbols():
    with open(LIST_PATH, encoding="utf-8") as f:
        raw = f.read()
    syms, cat = {}, ""
    for it in raw.replace("\n", ",").split(","):
        it = it.strip()
        if not it:
            continue
        if it.startswith("###"):
            cat = it.lstrip("#").strip()
            continue
        s = it.split(":")[-1]
        if s.endswith("USDT"):
            syms[f"{s[:-4]}-USDT"] = cat
    return syms


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("last_alert", {})
    st.setdefault("last_short_alert", {})
    st.setdefault("last_1h_short_ts", 0)
    st.setdefault("last_run", 0)
    st.setdefault("last_warn", 0)
    st.setdefault("hb_date", "")
    st.setdefault("hb_scans", 0)
    st.setdefault("hb_alerts", 0)
    return st


def save_state(st):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f)


# ---------------- Rapor & Git senkron ----------------
def write_reports(trades_store, fake_store, blocked_info=None, macro_info=None, ml_model=None):
    params = pt.sim_params()
    trades = trades_store["trades"]
    ml_model = ml_model or ml.load_or_train_model(trades)
    ml_info = ml.model_summary(ml_model)
    primary_ch = "A" if params.get("enable_market_a") else "B"
    open_cnt = sum(1 for t in trades if t.get("channel", "A") == primary_ch and t["status"] in ("OPEN", "PENDING"))
    today_r = pt.today_realized_r(trades, default_risk=params["risk_usd"], channel=primary_ch)
    safety_info = {
        "primary_channel": primary_ch,
        "open_count": open_cnt,
        "max_open": MAX_OPEN_TRADES,
        "today_pnl_r": today_r,
        "daily_max_loss_r": DAILY_MAX_LOSS_R,
        "circuit_tripped": today_r <= DAILY_MAX_LOSS_R,
    }
    pt.save_trades(TRADES_JSON, trades_store)
    pt.export_csv(TRADES_CSV, trades)
    pt.save_fake_pumps(FAKE_JSON, fake_store)
    pt.render_svg(EQUITY_SVG, trades, params, macro_info=macro_info, ml_info=ml_info)
    pt.render_report(REPORT_MD, trades, fake_store["items"], blocked_info, params, macro_info=macro_info, ml_info=ml_info)
    pt.export_dashboard_json(
        DASHBOARD_JSON, trades, fake_store["items"], blocked_info, params, safety_info, macro_info=macro_info, ml_info=ml_info
    )


def sync_github_reports(reason="update"):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        files = [TRADES_JSON, TRADES_CSV, FAKE_JSON, EQUITY_SVG, REPORT_MD, DASHBOARD_JSON]
        rel = [os.path.relpath(p, BASE) for p in files if os.path.exists(p)]
        if not rel:
            return
        st = subprocess.run(["git", "-C", BASE, "status", "--porcelain", "--"] + rel,
                            capture_output=True, text=True, check=True)
        if not st.stdout.strip():
            return
        subprocess.run(["git", "-C", BASE, "config", "user.name", "github-actions[bot]"], check=True)
        subprocess.run(["git", "-C", BASE, "config", "user.email",
                        "41898283+github-actions[bot]@users.noreply.github.com"], check=True)
        subprocess.run(["git", "-C", BASE, "add", "--"] + rel, check=True)
        diff = subprocess.run(["git", "-C", BASE, "diff", "--cached", "--quiet"])
        if diff.returncode == 0:
            return
        subprocess.run(["git", "-C", BASE, "commit", "-m", f"chore(rapor): {reason}"], check=True)
        subprocess.run(["git", "-C", BASE, "pull", "--rebase", "--autostash", "origin", "main"], check=True)
        subprocess.run(["git", "-C", BASE, "push", "origin", "main"], check=True)
        log(f"Rapor GitHub'a işlendi ({reason}).")
    except Exception as e:
        log(f"GitHub rapor senkron hatası (devam ediliyor): {e}")


# ---------------- Telegram ----------------
def send_telegram(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        log("Telegram ayarı yok (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
        return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    f"https://api.telegram.org/bot{tok}/sendMessage", data=body), timeout=15) as r:
                ok = json.loads(r.read().decode()).get("ok", False)
            log(f"Telegram: {ok}")
            return ok
        except Exception as e:
            log(f"Telegram HATA: {e}")
            time.sleep(2 + i)
    return False


def notify(alerts, opened_a, opened_b=None, skip_notes=None, macro_info=None):
    alerts.sort(key=lambda a: -a.get("csm_score", a["pct"]))
    opened_b = opened_b or {}
    skip_notes = skip_notes or {}
    now = datetime.now(TR).strftime("%H:%M")
    mac_lbl = f" · BTC:{macro_info['regime']}" if macro_info else ""
    lines = [f"🎯 <b>v5 QUANT PUMP &amp; OTE ALARMI</b> ({now}{mac_lbl}) — {WINDOW} dk'da >%{THRESHOLD:g}\n"]
    for a in alerts:
        c = a["sym"].replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX%3A{c}USDT"
        t = datetime.fromtimestamp(a["ts"] / 1000, TR).strftime("%H:%M")
        micro = [f"CSM {a.get('csm_score', 0):+.1f}"]
        if a.get("vwap_24h"):
            micro.append(f"VWAP üstü")
        if a.get("ofi") is not None:
            micro.append(f"OFI {a['ofi']:+.2f}")
        if a.get("taker_buy_pct") is not None:
            micro.append(f"Taker %{a['taker_buy_pct']:g}")
        micro_txt = f" · {' · '.join(micro)}" if micro else ""
        lines.append(
            f"<b>{c}</b>  +{a['pct']:.2f}%  ({a['lo']:.6g} → {a['peak']:.6g}, {t})\n"
            f"   şimdi: {a['last']:.6g} · hacim: <b>{a['vol_med_x']:.1f}x</b> med{micro_txt} · {a['cat']} · <a href=\"{tv}\">grafik</a>"
        )
        tr = opened_a.get(a["sym"])
        if tr:
            lines.append(
                f"   💰 <b>Kanal A</b> (${tr['size_usd']:,.0f}): TP {tr['tp_price']:.6g} (+%{tr['tp_pct']:g}) · "
                f"SL {tr['sl_price']:.6g} (-%{tr['sl_pct']:g})"
            )
        tr_b = opened_b.get(a["sym"])
        if tr_b:
            lines.append(
                f"   🎯 <b>Kanal B OTE Limit ({tr_b.get('limit_price'):.6g})</b>: %50 Kısmi {tr_b.get('partial_trigger_price', tr_b['tp_price']):.6g} · "
                f"Tavan {tr_b['tp_price']:.6g} · SL {tr_b['sl_price']:.6g}"
            )
        elif a["sym"] in skip_notes:
            lines.append(f"   ⚠️ {skip_notes[a['sym']]}")
    send_telegram("\n".join(lines))


def notify_shorts(opened_s, macro_info):
    if not opened_s:
        return
    now = datetime.now(TR).strftime("%H:%M")
    lines = [
        f"📉 <b>v5 KANAL S — AYI DESTEK KIRILIMI SHORT</b> ({now} · BTC 7g {macro_info.get('btc_ret_7d',0):+.1f}%)\n"
    ]
    for sym, tr in opened_s.items():
        c = sym.replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX%3A{c}USDT.P"
        lines.append(
            f"<b>{c}-SWAP</b> (SHORT · ${tr['size_usd']:,.0f}) @ {tr['entry_price']:.6g}\n"
            f"   🎯 TP (2.2R): {tr['tp_price']:.6g} · 🛑 SL (2.5xATR): {tr['sl_price']:.6g} (-%{tr['sl_pct']:g}) · <a href=\"{tv}\">grafik</a>"
        )
    send_telegram("\n".join(lines))


def scan_bear_shorts_1h(syms, st, trades_store, tickers, blocked, macro_info, now_ms):
    """Teyitli TSMOM Ayı rejiminde her yeni 1H mum kapanışında OKX USDT-SWAP destek kırılımlarını tarar."""
    opened_s = {}
    if not (ENABLE_BEAR_SHORT_S and macro_info.get("tsmom_bear")):
        return opened_s
    cur_hour_ts = (now_ms // 3600_000) * 3600_000
    if cur_hour_ts <= int(st.get("last_1h_short_ts") or 0):
        return opened_s
    st["last_1h_short_ts"] = cur_hour_ts

    params = pt.sim_params()
    today_r_s = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"], channel="S")
    if today_r_s <= DAILY_MAX_LOSS_R:
        log(f"FREN [S]: Kanal S günlük kayıp {today_r_s:.2f}R <= {DAILY_MAX_LOSS_R:g}R.")
        return opened_s

    active_all = [t for t in trades_store["trades"] if t["status"] in ("OPEN", "PENDING")]
    active_s = [t for t in active_all if t.get("channel") == "S"]
    if len(active_s) >= MAX_OPEN_TRADES:
        return opened_s

    swap_bases = fetch_swap_bases()
    elig = [
        s for s in syms
        if s != "BTC-USDT"
        and s not in blocked
        and (not swap_bases or s.replace("-USDT", "") in swap_bases)
        and tickers.get(s, {}).get("vol24h", 0.0) >= SHORT_MIN_VOL_24H
        and (now_ms / 1000 - st["last_short_alert"].get(s, 0)) >= SHORT_COOLDOWN_MIN * 60
        and not any(t["sym"] == s for t in active_all)
    ]
    if not elig:
        return opened_s

    def work_1h(sym):
        try:
            return sym, fetch_1h_bars(sym, 60)
        except Exception:
            return sym, []

    cands_s = []
    btc_r24 = float(macro_info.get("btc_ret_24h") or 0.0)
    with ThreadPoolExecutor(max_workers=6) as ex:
        for sym, h1 in ex.map(work_1h, elig):
            if len(h1) < 52:
                continue
            ts, o, h, l, c, v = h1[-1]
            if c <= 0 or h <= l:
                continue
            closes = [b[4] for b in h1]
            ema20 = _calc_ema(closes[-30:], 20)
            ema50 = _calc_ema(closes, 50)
            d_lo = min(b[3] for b in h1[-21:-1])
            med_v = statistics.median([b[5] for b in h1[-25:-1]])
            vx = (v / med_v) if med_v > 0 else 0.0
            if vx < 1.8 or c >= d_lo or c >= ema50 or ema20 >= ema50:
                continue
            if (o / c - 1.0) * 100.0 > 8.0 or ((h - c) / (h - l)) < 0.60:
                continue
            trs = [max(h1[k][2] - h1[k][3], abs(h1[k][2] - h1[k - 1][4]), abs(h1[k][3] - h1[k - 1][4])) for k in range(len(h1) - 14, len(h1))]
            atr1h = sum(trs) / len(trs)
            if atr1h <= 0:
                continue
            c_ret24 = (c / h1[-25][4] - 1.0) * 100.0 if h1[-25][4] > 0 else 0.0
            rs = (c_ret24 - btc_r24) / max(atr1h / c * 100.0, 0.5)
            if rs >= 0:
                continue
            cands_s.append({
                "sym": sym, "cat": syms[sym], "last": tickers.get(sym, {}).get("last") or c,
                "pct": round((c / o - 1.0) * 100.0, 2), "vol15": v, "med15": med_v,
                "vol_med_x": round(vx, 2), "spread_pct": tickers.get(sym, {}).get("spread", 0.05),
                "wick_pct": 0.0, "atr1h": atr1h, "csm_score": round(-rs, 2), "last_cts": ts,
            })

    cands_s.sort(key=lambda x: -x["csm_score"])
    for cand in cands_s:
        if len(active_s) >= MAX_OPEN_TRADES:
            break
        if sum(1 for t in active_s if t.get("category") == cand["cat"]) >= MAX_PER_CATEGORY:
            continue
        tr_s = pt.open_bear_short_trade(trades_store, cand, now_ms, cand["last_cts"], params)
        if tr_s:
            opened_s[cand["sym"]] = tr_s
            active_s.append(tr_s)
            st["last_short_alert"][cand["sym"]] = now_ms / 1000
            log(f"SIM AÇILDI [S-SHORT]: #{tr_s['id']} {cand['sym']} ${tr_s['size_usd']:,.0f} @ {tr_s['entry_price']:.6g} "
                f"(SL {tr_s['sl_price']:.6g} / TP {tr_s['tp_price']:.6g} | CSM {cand['csm_score']:+.2f})")

    if opened_s:
        notify_shorts(opened_s, macro_info)
    st["last_short_alert"] = {k: v for k, v in st["last_short_alert"].items() if now_ms / 1000 - v < 172800}
    return opened_s


# ---------------- Tarama ----------------
def scan(syms, st, trades_store, fake_store):
    """Tek tarama. (okunan_coin, hata_listesi, degisiklik_var_mi, blocked_info, macro_info) döner."""
    now_ms = int(time.time() * 1000)
    since_last = (now_ms - st["last_run"]) / 60000 if st["last_run"] else 5
    lookback = int(min(max(since_last + 1, 6), MAX_LOOKBACK))
    check_from = now_ms - lookback * 60000

    macro_info = fetch_btc_macro()
    tickers, blocked = fetch_market_context(syms)
    open_syms = {t["sym"] for t in trades_store["trades"] if t["status"] in ("OPEN", "PENDING")}
    # Delist edilmiş coinleri tarama dışı bırak (açık/bekleyen pozisyonu olanlar hariç)
    scan_syms = [s for s in syms if s not in blocked]
    fetch_list = list(dict.fromkeys(scan_syms + list(open_syms) + (["BTC-USDT"] if "BTC-USDT" not in scan_syms else [])))

    def work(sym):
        try:
            c = fetch_candles(sym, 100)
            rise = max_rise(c, WINDOW, check_from) if (sym in syms and sym not in blocked and len(c) >= 20) else None
            return ("OK", sym, rise, c)
        except Exception as e:
            return ("ERR", sym, str(e), [])

    ok, errors, candles_by_sym = [], [], {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for kind, sym, res, c in ex.map(work, fetch_list):
            if kind == "ERR":
                errors.append((sym, res))
            else:
                candles_by_sym[sym] = c
                if sym in syms:
                    ok.append((sym, res, c[-1][4] if c else 0, c[-1][0] if c else now_ms))

    # BTC 15dk değişimi
    btc_c = candles_by_sym.get("BTC-USDT", [])
    btc_chg_15m = ((btc_c[-1][4] / btc_c[-WINDOW][1] - 1) * 100) if len(btc_c) >= WINDOW and btc_c[-WINDOW][1] > 0 else 0.0

    # 1) Bekleyen (Kanal B) & açık işlemleri 4-tuple (ts, high, low, close) ile güncelle
    before_st = {t["id"]: t["status"] for t in trades_store["trades"]}
    candles_4 = {s: [(x[0], x[2], x[3], x[4]) for x in cs] for s, cs in candles_by_sym.items()}
    closed_now = pt.update_open_trades(trades_store, candles_4, now_ms=now_ms)
    for t in closed_now:
        log(f"SIM KAPANDI [{t.get('channel','A')}] ({t['status']}): {t['sym']} {t['entry_price']:.6g} -> {t['exit_price']:.6g} ({pt._fmt_usd(t['pnl_usd'])})")
    status_shifted = any(before_st.get(t["id"]) != t["status"] for t in trades_store["trades"])

    # 2) Fake pump listesinin son 12 saatlik durumunu güncelle
    fake_updated = pt.update_fake_pumps(fake_store, tickers, now_ms)

    # 3) Aday sinyalleri v5 Quant (Makro Kapı + Mikro-yapı + 24s VWAP + Anti-Exhaustion + CSM Sıralama) süzgecinden geçir
    alerts, opened_a, opened_b, fake_added, skip_notes = [], {}, {}, [], {}
    params = pt.sim_params()
    ml_model = ml.load_or_train_model(trades_store["trades"], now_ms=now_ms)
    open_cnt_a = sum(1 for t in trades_store["trades"] if t.get("channel", "A") == "A" and t["status"] == "OPEN")
    active_b_trades = [t for t in trades_store["trades"] if t.get("channel", "B") == "B" and t["status"] in ("OPEN", "PENDING")]
    active_cnt_b = len(active_b_trades)
    today_r_a = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"], channel="A")
    today_r_b = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"], channel="B")

    qualified_cands = []
    for sym, res, last, last_cts in ok:
        if not res or res[0] < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue

        pct, lo, peak, ts = res
        q = analyze_quality(sym, candles_by_sym[sym], tickers, blocked, btc_chg_15m, macro_info=macro_info)
        if macro_info.get("regime") == "AYI":
            q["reasons"].append("MakroAYI(LongKapalı)")

        cand = {
            "sym": sym, "cat": syms[sym], "pct": pct, "lo": lo, "peak": peak,
            "ts": ts, "last": last, "last_cts": last_cts, **q,
        }

        if not q["reasons"]:
            micro = fetch_microstructure(sym)
            cand.update(micro)
            if micro["ask_wall_ratio"] is not None and micro["ask_wall_ratio"] > MAX_ASK_WALL_RATIO:
                q["reasons"].append(f"SatışDuvarı({micro['ask_wall_ratio']:.1f}x)")
            if micro["ofi"] is not None and micro["ofi"] < MIN_OFI:
                q["reasons"].append(f"SatıcıBaskın(OFI:{micro['ofi']:+.2f})")
            if micro["taker_buy_pct"] is not None and micro["taker_buy_pct"] < MIN_TAKER_BUY_PCT:
                q["reasons"].append(f"TakerSatış(%{micro['taker_buy_pct']:g}<%{MIN_TAKER_BUY_PCT:g})")

        if not q["reasons"]:
            ctx15 = None
            try:
                ctx15 = fetch_15m_context(sym, 100)
            except Exception:
                ctx15 = None
            if ctx15:
                cand.update(ctx15)
                if last < ctx15["vwap_24h"]:
                    q["reasons"].append("VWAP-Altı")
                if ctx15["rsi14"] > 70.0:
                    q["reasons"].append(f"AşırıAlım(RSI:{ctx15['rsi14']:.0f}>70)")
                if ctx15["ret_4h_pre"] > 12.0:
                    q["reasons"].append(f"YorgunPump(4s:+%{ctx15['ret_4h_pre']:.1f})")
                atr_pct = (ctx15["atr15"] / last * 100.0) if last > 0 else 1.5
                csm_score = ((ctx15["ret_24h"] - macro_info.get("btc_ret_24h", 0.0)) / max(atr_pct, 0.5)) + 0.6 * math.log1p(max(0.0, q["vol_med_x"]))
                cand["csm_score"] = round(csm_score, 2)
            else:
                cand["csm_score"] = round(math.log1p(max(0.0, q["vol_med_x"])), 2)

        if not q["reasons"]:
            rsi14 = cand.get("rsi14", 55.0)
            lo15, pk15 = q["swing_low"], q["peak15_high"]
            fib_px = pk15 - params.get("pb_fib", 0.65) * (pk15 - lo15) if pk15 > lo15 else last
            raw_pb_sl = (1.0 - (lo15 * 0.998) / fib_px) * 100.0 if fib_px > lo15 > 0 else params["sl_min"]
            est_sl_pct = round(min(max(raw_pb_sl, params["sl_min"]), params.get("pb_sl_max", 3.6)), 2)
            feats = ml.build_features(
                vol24h=q["vol24h"], rise_pct=pct, rsi14=rsi14, pos_24h=q["pos_24h"],
                sl_pct=est_sl_pct, is_ayi=(macro_info.get("regime") == "AYI"),
                wick_pct=q["wick_pct"], vol_med_x=q["vol_med_x"],
            )
            ml_prob, ml_drivers = ml.score_signal(ml_model, feats)
            cand.update(ml_prob=ml_prob, ml_drivers=ml_drivers, ml_features=feats)
            if ENABLE_ML_FILTER and ml_prob < ML_MIN_PROB:
                q["reasons"].append(f"ML-Düşük(%{ml_prob*100:.1f}<%{ML_MIN_PROB*100:g})")

        if q["reasons"]:
            fp = pt.record_fake_pump(fake_store, cand, now_ms)
            if fp:
                fake_added.append(fp)
                log(f"FAKE PUMP ELENDİ: {sym} +{pct:.1f}% -> {', '.join(q['reasons'])}")
            continue

        qualified_cands.append(cand)

    # Bug #2 Fix: Alfabetik sıra yerine Göreli Güç (CSM) puanına göre büyükten küçüğe sırala!
    qualified_cands.sort(key=lambda x: -x.get("csm_score", 0.0))

    for cand in qualified_cands:
        sym = cand["sym"]
        last_cts = cand["last_cts"]
        alerts.append(cand)
        st["last_alert"][sym] = now_ms / 1000

        if ENABLE_MARKET_A and today_r_a > DAILY_MAX_LOSS_R and open_cnt_a < MAX_OPEN_TRADES:
            tr = pt.open_trade(trades_store, cand, now_ms, last_cts)
            if tr:
                opened_a[sym] = tr
                open_cnt_a += 1

        if ENABLE_PULLBACK_B:
            cat_cnt = sum(1 for t in active_b_trades if t.get("category") == cand["cat"])
            if today_r_b <= DAILY_MAX_LOSS_R:
                skip_notes[sym] = f"Kanal B günlük {DAILY_MAX_LOSS_R:g}R kayıp freni devrede"
            elif active_cnt_b >= MAX_OPEN_TRADES:
                skip_notes[sym] = f"Kanal B maks {MAX_OPEN_TRADES} aktif slot dolu"
            elif cat_cnt >= MAX_PER_CATEGORY:
                skip_notes[sym] = f"{cand['cat']} kategorisi slot sınırı ({MAX_PER_CATEGORY}) dolu"
            else:
                tr_b = pt.open_pullback_order(trades_store, cand, now_ms, last_cts)
                if tr_b:
                    opened_b[sym] = tr_b
                    active_b_trades.append(tr_b)
                    active_cnt_b += 1
                    log(f"OTE LİMİT EMRİ [B]: #{tr_b['id']} {sym} Fib {tr_b['limit_price']:.6g} "
                        f"(Kısmi {tr_b.get('partial_trigger_price',0):.6g} / SL {tr_b['sl_price']:.6g} | CSM {cand.get('csm_score',0):+.2f})")

    # 4) Teyitli TSMOM Ayı rejiminde saatlik Kanal S (USDT-SWAP Donchian Kırılım Short) taraması
    opened_s = scan_bear_shorts_1h(syms, st, trades_store, tickers, blocked, macro_info, now_ms)

    top = sorted((r for r in ok if r[1]), key=lambda r: -r[1][0])[:5]
    log(f"Tarandı {len(ok)}/{len(syms)} (bloklu {len(blocked)}, BTC15m {btc_chg_15m:+.2f}%, Makro:{macro_info['regime']} 7g:{macro_info.get('btc_ret_7d',0):+.1f}% Short:{macro_info.get('tsmom_bear')}) | "
        "en yüksek: " + ", ".join(f"{s.replace('-USDT', '')} {r[0]:.2f}%" for s, r, _, _ in top))
    if errors:
        log(f"{len(errors)} hata, örn: {errors[0][0]} -> {errors[0][1]}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}% (CSM {a.get('csm_score',0):+.1f})" for a in alerts))
        notify(alerts, opened_a, opened_b, skip_notes, macro_info=macro_info)

    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["hb_scans"] += 1
    st["hb_alerts"] += len(alerts) + len(opened_s)
    if len(ok) > 0:
        st["last_run"] = now_ms
    changed = bool(closed_now or opened_a or opened_b or opened_s or fake_added or status_shifted)
    return len(ok), errors, changed or fake_updated, blocked, macro_info, ml_model


def heartbeat(st, n_syms, trades_store, fake_store, blocked_info, macro_info=None):
    if HEARTBEAT_HOUR < 0:
        return False
    now = datetime.now(TR)
    today = now.strftime("%Y-%m-%d")
    if not st["hb_date"]:
        st["hb_date"] = (now - timedelta(days=1)).strftime("%Y-%m-%d") if now.hour < HEARTBEAT_HOUR else today
        return False
    if now.hour >= HEARTBEAT_HOUR and st["hb_date"] != today:
        s_b = pt.compute_stats(trades_store["trades"], channel="B")
        s_s = pt.compute_stats(trades_store["trades"], channel="S")
        s_all = pt.compute_stats(trades_store["trades"])
        params = pt.sim_params()
        f_items = fake_store.get("items", [])
        f_ok = sum(1 for x in f_items if "Haklı" in x.get("verdict", ""))
        f_miss = sum(1 for x in f_items if "Kaçan" in x.get("verdict", ""))
        repo = os.environ.get("GITHUB_REPOSITORY", "ahmetbaysal/pump-alarm")
        owner, rname = repo.split("/", 1) if "/" in repo else ("ahmetbaysal", repo)
        rapor_url = f"https://github.com/{repo}/blob/main/RAPOR.md"
        pages_url = f"https://{owner}.github.io/{rname}/"
        mac_txt = f" · BTC: {macro_info['regime']} (7g {macro_info.get('btc_ret_7d',0):+.1f}%)" if macro_info else ""
        msg = (
            f"☀️ <b>Günlük v5 All-Weather Quant Raporu</b> ({now:%d.%m %H:%M})\n"
            f"Tarama: {st['hb_scans']} · Sinyal: {st['hb_alerts']} · Takip: {n_syms} coin ({len(blocked_info)} delist bloklu){mac_txt}\n\n"
            f"🎯 <b>Kanal B (OTE {params['pb_fib']:g} + VWAP Long):</b> {len(s_b['closed'])} kap. ({s_b['tp']}K/{s_b['sl']}Z · %{s_b['win_rate']:g}) · "
            f"{len(s_b['pending'])} bekler · Net: <b>{pt._fmt_r(s_b['net_total_r'])} ({pt._fmt_usd(s_b['net_total'])})</b>\n"
            f"📉 <b>Kanal S (TSMOM 1H SWAP Short):</b> {len(s_s['closed'])} kap. ({s_s['tp']}K/{s_s['sl']}Z · %{s_s['win_rate']:g}) · "
            f"Açık: {len(s_s['opened'])} · Net: <b>{pt._fmt_r(s_s['net_total_r'])} ({pt._fmt_usd(s_s['net_total'])})</b>\n"
            f"🌐 <b>Toplam Portföy:</b> <b>{pt._fmt_r(s_all['net_total_r'])} ({pt._fmt_usd(s_all['net_total'])})</b>\n"
            f"• Elenen/Fake Filtresi: {len(f_items)} aday (✅ {f_ok} haklı / ⚠️ {f_miss} kaçan)\n\n"
            f"🌐 <a href=\"{pages_url}\">Canlı Web Paneli</a> · 📈 <a href=\"{rapor_url}\">GitHub Raporu</a>"
        )
        send_telegram(msg)
        st.update(hb_date=today, hb_scans=0, hb_alerts=0)
        return True
    return False


def warn_if_failing(st, n_ok, n_syms, errors):
    if n_ok >= n_syms / 2:
        return
    if time.time() - st["last_warn"] < WARN_EVERY:
        return
    sample = errors[0][1] if errors else "?"
    send_telegram(f"⚠️ Pump alarmı OKX verisi alamıyor ({n_ok}/{n_syms} coin okundu). "
                  f"Hata: {sample}. Sorun sürerse 3 saatte bir hatırlatılacak.")
    st["last_warn"] = time.time()


def run_loop(minutes, every):
    syms = load_symbols()
    st = load_state()
    trades_store = pt.load_trades(TRADES_JSON)
    fake_store = pt.load_fake_pumps(FAKE_JSON)
    gap = (time.time() * 1000 - st["last_run"]) / 60000 if st["last_run"] else None
    log(f"v5 All-Weather Quant Döngü başladı: {len(syms)} coin, {minutes} dk boyunca her {every} sn | "
        f"24s hacim>=${MIN_VOL_24H:,.0f} | OTE Fib 0.65+VWAP+Chandelier | TSMOM Short:{ENABLE_BEAR_SHORT_S} | "
        f"önceki taramadan beri: {'ilk çalışma' if gap is None else f'{gap:.0f} dk'}")
    deadline = time.time() + minutes * 60
    first = True
    last_blocked = {}
    last_macro = None
    last_ml = None
    while True:
        t0 = time.time()
        try:
            syms = load_symbols()
            n_ok, errors, changed, last_blocked, last_macro, last_ml = scan(syms, st, trades_store, fake_store)
            if first and (gap is None or gap > 20):
                p_sim = pt.sim_params()
                send_telegram(
                    f"🌐 <b>Pump Alarmı v5 All-Weather Quant Aktif</b> — {n_ok}/{len(syms)} coin ({len(last_blocked)} delist engelli), "
                    f"Makro: <b>{last_macro['regime']}</b> (BTC 7g {last_macro.get('btc_ret_7d',0):+.1f}% · TSMOM Short: {'Aktif' if last_macro.get('tsmom_bear') else 'Beklemede'}), "
                    f"Kanal B (OTE {p_sim['pb_fib']:g} + 24s VWAP + Chandelier) &amp; Kanal S (1H Donchian SWAP Short)."
                )
            warn_if_failing(st, n_ok, len(syms), errors)
            hb_sent = heartbeat(st, len(syms), trades_store, fake_store, last_blocked, macro_info=last_macro)
            save_state(st)
            if changed or hb_sent or not os.path.exists(REPORT_MD):
                write_reports(trades_store, fake_store, last_blocked, macro_info=last_macro, ml_model=last_ml)
                sync_github_reports("sabah raporu" if hb_sent else "v5 quant islem ve fake-pump guncellemesi")
        except Exception as e:
            log(f"Tarama hatası: {e}")
        first = False
        nxt = t0 + every
        if nxt + 30 > deadline:
            break
        time.sleep(max(0, nxt - time.time()))
    save_state(st)
    write_reports(trades_store, fake_store, last_blocked, macro_info=last_macro, ml_model=last_ml)
    sync_github_reports("dongu sonu ozeti")
    log("Döngü süresi doldu, devir yapılıyor.")


def check():
    last_err = "bilinmeyen hata"
    for i in range(3):
        try:
            c = fetch_candles("BTC-USDT", 2)
            log(f"OKX erişimi OK — BTC-USDT son fiyat {c[-1][4]}")
            return 0
        except Exception as e:
            last_err = str(e)
            log(f"OKX erişim hatası ({i + 1}/3): {last_err}")
            time.sleep(20)
    send_telegram(f"⛔ Pump alarmı başlatılamadı: OKX API'ye GitHub sunucusundan erişilemiyor ({last_err}).")
    return 1


def main():
    a = sys.argv[1:]
    if "--test" in a:
        ok = send_telegram("✅ Pump alarmı v5 All-Weather Quant (GitHub) test mesajı — bağlantı çalışıyor.")
        sys.exit(0 if ok else 1)
    if "--check" in a:
        sys.exit(check())
    if "--report" in a:
        trades_store = pt.load_trades(TRADES_JSON)
        fake_store = pt.load_fake_pumps(FAKE_JSON)
        syms = load_symbols()
        _, blocked = fetch_market_context(syms)
        macro_info = fetch_btc_macro()
        write_reports(trades_store, fake_store, blocked, macro_info=macro_info)
        log(f"v5 All-Weather Quant Rapor ve grafik üretildi ({len(blocked)} delist engelli, Makro:{macro_info['regime']}).")
        return
    if "--loop" in a:
        minutes = int(a[a.index("--loop") + 1])
        every = int(a[a.index("--every") + 1]) if "--every" in a else 300
        run_loop(minutes, every)
        return
    syms, st = load_symbols(), load_state()
    trades_store, fake_store = pt.load_trades(TRADES_JSON), pt.load_fake_pumps(FAKE_JSON)
    _, _, _, blocked, macro_info, ml_model = scan(syms, st, trades_store, fake_store)
    save_state(st)
    write_reports(trades_store, fake_store, blocked, macro_info=macro_info, ml_model=ml_model)


if __name__ == "__main__":
    main()
