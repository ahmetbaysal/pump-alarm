#!/usr/bin/env python3
"""
OKX Pump Alarmı & v4 Self-Learning ML Simülasyon Takipçisi — GitHub Actions
--------------------------------------------------------------------------
- coins.txt listesindeki coinlerin son 100 adet 1 dakikalık mumunu OKX'ten çeker.
- Delist / kötü haber duyurulu, sığ ($300K altı 24s hacim), düşük hacimli (<1.5x medyan,
  AYI rejiminde <3.0x), yüksek spread'li, bayat tepeli, fitil dump'lı ve satıcı baskın
  (OFI < 0, Taker < %50) fake pump'ları eler.
- Geçen adaylara saf Python Çevrimiçi L2 Ridge Lojistik Regresyon (`ml_scorer.py`)
  uygular; P(Win) < %28 olan zayıf sinyalleri eler (fake_pumps.json'da 12s izler).
- 44 günlük gerçek 1m backtestte %9.8 başarıyla zarar yazan Kanal A anlık tepe alımını
  varsayılan olarak kapatır; ML-onaylı Kanal B (Fib 0.5 limit geri çekilme, 1R=$20,
  2.5R=+$50, BE kapalı) ile pozisyon açar. Canlı işlemler kapandıkça ML kendini eğitir.
"""
import json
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
MIN_VOL_MED_X = env_num("MIN_VOL_MEDIAN_MULT", 1.5)    # kendi kısa vade medyanının >= 1.5x
MIN_VOL_24H_X = env_num("MIN_VOL_24H_MULT", 1.5)       # 24s ortalama 15dk hacminin >= 1.5x
MIN_VOL_15M = env_num("MIN_VOL_15M", 1000.0)           # boş tahta alt sınırı ($)
MIN_VOL_24H = env_num("MIN_VOL_24H", 300000.0)         # Eski sabit eşik: yalnızca coinin günlük geçmişi alınamazsa yedek
DYN_VOL_MULT = env_num("DYN_VOL_MULT", 0.5)            # Dinamik: 24s hacim >= coinin kendi 14g medyan günlük hacminin 0.5x'i
DYN_VOL_ABS_FLOOR = env_num("DYN_VOL_ABS_FLOOR", 100000.0)  # Dinamik eşiğin altına inemeyeceği mutlak güvenlik tabanı ($)
DYN_VOL_DAYS = env_num("DYN_VOL_DAYS", 14, int)
MAX_SPREAD = env_num("MAX_SPREAD_PCT", 1.0)            # maks bid-ask makası (%)
MAX_WICK = env_num("MAX_WICK_PCT", 55.0)               # maks üst fitil (%)
MAX_DROP_PEAK = env_num("MAX_DROP_PEAK_PCT", 1.5)      # tepeden maks geri çekilme (%)
BTC_MAX_DROP = env_num("BTC_MAX_DROP_15M", -1.5)       # BTC 15dk çöküş eşiği (%)
REQUIRE_GREEN = env_bool("REQUIRE_GREEN_CANDLE", True) # giriş mumu yeşil olmalı
MAX_OPEN_TRADES = env_num("MAX_OPEN_TRADES", 5, int)   # aynı anda maks açık işlem
DAILY_MAX_LOSS_R = env_num("DAILY_MAX_LOSS_R", -3.0)   # günlük zarar freni (-3R = -$60)
MAX_ASK_WALL_RATIO = env_num("MAX_ASK_WALL_RATIO", 4.0) # top-20 satış/alış duvarı oranı sınırı
MIN_OFI = env_num("MIN_OFI", 0.0)                       # top-20 emir defteri alış/satış dengesi alt sınırı (OFI >= 0)
MIN_TAKER_BUY_PCT = env_num("MIN_TAKER_BUY_PCT", 50.0)  # son 5m gerçekleşen taker alış hacmi alt sınırı (%)
BTC_MACRO_FILTER = env_bool("BTC_MACRO_FILTER", True)   # BTC 1G EMA200 / 4S EMA50 makro rejim koruması
BEAR_VOL_MULT = env_num("BEAR_VOL_MULT", 3.0)           # BTC ayı rejiminde gereken minimum medyan hacim katı
FAIL_CLOSED = env_bool("FAIL_CLOSED", True)             # Hata/eksik veri durumunda geçişe izin verme (reddet)
MAX_CANDLE_AGE_SEC = env_num("MAX_CANDLE_AGE_SEC", 300, int)  # Son 1m mum yaşı > 5 dk ise bayat veri
MAX_BOOK_AGE_SEC = env_num("MAX_BOOK_AGE_SEC", 30, int)       # Emir defteri > 30 sn eski ise bayat defter
MIN_BOOK_DEPTH_USD = env_num("MIN_BOOK_DEPTH_USD", 10000.0)   # Top-20 emir defteri min toplam derinlik ($)
ENABLE_MARKET_A = env_bool("ENABLE_MARKET_A", False)    # v4: Kanal A anlık tepe alımı kapalı (44g %9.8 WR)
ENABLE_PULLBACK_B = env_bool("ENABLE_PULLBACK_B", True) # Kanal B (Fib 0.5 geri çekilme limit) ana strateji
ENABLE_ML_FILTER = env_bool("ENABLE_ML_FILTER", True)   # v4: Çevrimiçi Ridge Lojistik Regresyon filtresi
ML_MIN_PROB = env_num("ML_MIN_PROB", 0.28)              # 44g OOS pozitif eşik P(Win) >= 0.28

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


def fetch_candles_15m(sym, limit=30):
    """Aday coin için 15m mum kapanışlarını çeker (ML RSI(14) tutarlılığı için)."""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=15m&limit={limit}", timeout=10, retries=2)
    if d.get("code") not in ("0", None):
        raise RuntimeError(f"OKX 15m {d.get('code')}: {d.get('msg')}")
    out = [float(r[4]) for r in reversed(d.get("data") or [])]
    return out


_DAILY_CACHE = {}


def coin_vol_threshold(sym):
    """Coine özel 24s hacim eşiği: max(mutlak taban, DYN_VOL_MULT x coinin son N gün medyan günlük USDT hacmi).
    Günlük veri alınamazsa eski sabit eşiğe (MIN_VOL_24H) döner. 6 saat önbellekli. (eşik, medyan_gunluk) döner."""
    now = time.time()
    hit = _DAILY_CACHE.get(sym)
    if hit and now - hit[0] < 6 * 3600:
        return hit[1], hit[2]
    try:
        d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=1D&limit={DYN_VOL_DAYS + 1}", timeout=10, retries=2)
        rows = d.get("data") or []
        # data yeniden eskiye; ilk satır bugünün (tamamlanmamış) mumu, onu hariç tut
        vols = [float(r[7] or 0) for r in rows[1:] if float(r[7] or 0) > 0]
        if len(vols) < 5:
            raise RuntimeError("yetersiz günlük veri")
        med = statistics.median(vols)
        thr = max(DYN_VOL_ABS_FLOOR, DYN_VOL_MULT * med)
    except Exception as e:
        log(f"Dinamik hacim eşiği alınamadı ({sym}): {e} -> sabit ${MIN_VOL_24H:,.0f}")
        med, thr = 0.0, MIN_VOL_24H
    _DAILY_CACHE[sym] = (now, thr, med)
    return thr, med


_ANN_CACHE = {"ts": 0.0, "titles": []}
_MACRO_CACHE = {"ts": 0.0, "info": None}


def _calc_ema(vals, period):
    if not vals:
        return 0.0
    k = 2.0 / (period + 1)
    ema = vals[0]
    for v in vals[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def fetch_btc_macro():
    """BTC 1G EMA200 ve 4S EMA50 ile makro piyasa rejimini belirler (15 dk önbellekli)."""
    now = time.time()
    if _MACRO_CACHE["info"] and (now - _MACRO_CACHE["ts"]) < 900:
        return _MACRO_CACHE["info"]
    info = {
        "regime": "BOĞA" if not BTC_MACRO_FILTER else "NÖTR",
        "btc_price": 0.0,
        "ema50_4h": 0.0,
        "ema200_1d": 0.0,
        "req_vol_med_x": MIN_VOL_MED_X,
    }
    if not BTC_MACRO_FILTER:
        info["regime"] = "KAPALI"
        _MACRO_CACHE.update(ts=now, info=info)
        return info
    try:
        d4 = get_json(f"{OKX}/api/v5/market/candles?instId=BTC-USDT&bar=4H&limit=220", timeout=12, retries=2)
        d1 = get_json(f"{OKX}/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=220", timeout=12, retries=2)
        closes_4h = [float(r[4]) for r in reversed(d4.get("data") or [])]
        closes_1d = [float(r[4]) for r in reversed(d1.get("data") or [])]
        if closes_4h and closes_1d:
            px = closes_1d[-1]
            ema50_4h = _calc_ema(closes_4h, 50)
            ema200_1d = _calc_ema(closes_1d, 200)
            if px < ema200_1d and px < ema50_4h:
                regime = "AYI"
                req_x = max(MIN_VOL_MED_X, BEAR_VOL_MULT)
            elif px < ema200_1d:
                regime = "TOPARLANMA"
                req_x = round(max(MIN_VOL_MED_X, (MIN_VOL_MED_X + BEAR_VOL_MULT) / 2.0), 2)
            else:
                regime = "BOĞA"
                req_x = MIN_VOL_MED_X
            info = {
                "regime": regime,
                "btc_price": round(px, 1),
                "ema50_4h": round(ema50_4h, 1),
                "ema200_1d": round(ema200_1d, 1),
                "req_vol_med_x": req_x,
            }
            _MACRO_CACHE.update(ts=now, info=info)
    except Exception as e:
        log(f"BTC makro rejim uyarısı: {e}")
        if FAIL_CLOSED:
            info["regime"] = "AYI(VeriYok)"
            info["req_vol_med_x"] = max(MIN_VOL_MED_X, BEAR_VOL_MULT)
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


def fetch_microstructure(sym, now_ms=None):
    """Yalnızca aday coin için OKX top-20 emir defteri (OFI, satış duvarı, derinlik, tazelik) ve 5m taker alış oranını çeker."""
    info = {
        "ofi": None, "ask_wall_ratio": None, "taker_buy_pct": None,
        "book_depth_usd": None, "book_age_sec": None,
    }
    try:
        bd = get_json(f"{OKX}/api/v5/market/books?instId={sym}&sz=20", timeout=10, retries=2)
        rows = bd.get("data") or []
        if rows:
            bids = sum(float(p) * float(sz) for p, sz, *_ in (rows[0].get("bids") or []))
            asks = sum(float(p) * float(sz) for p, sz, *_ in (rows[0].get("asks") or []))
            if bids + asks > 0:
                info["ofi"] = round((bids - asks) / (bids + asks), 2)
                info["ask_wall_ratio"] = round(asks / max(bids, 1.0), 2)
                info["book_depth_usd"] = round(bids + asks, 1)
            bts = int(rows[0].get("ts") or 0)
            if bts > 0 and now_ms:
                info["book_age_sec"] = round(max(0.0, (now_ms - bts) / 1000.0), 1)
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


def analyze_quality(sym, candles, tickers, blocked, btc_chg_15m, macro_info=None, now_ms=None):
    """Aday coini makro rejime duyarlı hacim, spread, fitil, bayat tepe, tazelik, BTC ve delist açısından ölçer."""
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
    drop_from_peak = (1 - c_close / peak15) * 100 if peak15 > 0 else 0.0
    wick_pct = ((c_high - max(c_open, c_close)) / (c_high - c_low) * 100) if c_high > c_low else 0.0
    green = c_close >= c_open

    swing_low = min(c[3] for c in win15)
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
    if now_ms and _ts > 0 and (now_ms - _ts) / 1000.0 > MAX_CANDLE_AGE_SEC:
        reasons.append(f"BayatMum({int((now_ms - _ts)/1000)}s)")
    if FAIL_CLOSED and sym not in tickers:
        reasons.append("VeriEksik(Ticker)")
    if spread > MAX_SPREAD:
        reasons.append(f"Spread(%{spread:.1f})")
    vol_thr, vol_daily_med = coin_vol_threshold(sym)
    if vol24h < vol_thr:
        reasons.append(f"Düşük24sVol(${vol24h/1000:.0f}K<${vol_thr/1000:.0f}K coine özel)")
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
        "vol24h_threshold": vol_thr,
        "vol_daily_median": vol_daily_med,
        "spread_pct": spread,
        "wick_pct": wick_pct,
        "drop_from_peak_pct": drop_from_peak,
        "swing_sl_pct": swing_sl_pct,
        "swing_low": swing_low,
        "peak15": peak15,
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


def format_alert_msg(a, tr):
    """Kısa Telegram mesajı (kanal bilgisi yok; kanal detayı sadece GitHub raporunda)."""
    c = a["sym"].replace("-USDT", "")
    lines = [
        f"Coin : {c}",
        f"Price Change : {a['lo']:.6g} --> {a['peak']:.6g} (+%{a['pct']:.2f})",
        f"Current Price : {a['last']:.6g}",
    ]
    if tr:
        entry = tr.get("limit_price") or tr.get("entry_price") or a["last"]
        lines.append(f"Entry Price : {entry:.6g}")
        r_target = tr["tp_pct"] / tr["sl_pct"] if tr.get("sl_pct") else 0
        lines.append(f"R Target : {r_target:.1f}R ({tr['tp_price']:.6g})")
        lines.append(f"SL : {tr['sl_price']:.6g} (-%{tr['sl_pct']:g})")
    return "\n".join(lines)


def notify(alerts, opened_a, opened_b=None, skip_notes=None, macro_info=None):
    alerts.sort(key=lambda a: -a["pct"])
    opened_b = opened_b or {}
    blocks = []
    for a in alerts:
        tr = opened_b.get(a["sym"]) or opened_a.get(a["sym"])
        blocks.append(format_alert_msg(a, tr))
    send_telegram("\n\n".join(blocks))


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

    # 3) Aday sinyalleri kural + mikro-yapı + çevrimiçi ML filtresinden geçir
    alerts, opened_a, opened_b, fake_added, skip_notes = [], {}, {}, [], {}
    params = pt.sim_params()
    ml_model = ml.load_or_train_model(trades_store["trades"], now_ms=now_ms)
    open_cnt_a = sum(1 for t in trades_store["trades"] if t.get("channel", "A") == "A" and t["status"] == "OPEN")
    active_cnt_b = sum(1 for t in trades_store["trades"] if t.get("channel", "A") == "B" and t["status"] in ("OPEN", "PENDING"))
    today_r_a = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"], channel="A")
    today_r_b = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"], channel="B")

    for sym, res, last, last_cts in ok:
        if not res or res[0] < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue

        pct, lo, peak, ts = res
        q = analyze_quality(sym, candles_by_sym[sym], tickers, blocked, btc_chg_15m, macro_info=macro_info, now_ms=now_ms)
        cand = {
            "sym": sym, "cat": syms[sym], "pct": pct, "lo": lo, "peak": peak,
            "ts": ts, "last": last, **q,
        }

        if not q["reasons"]:
            micro = fetch_microstructure(sym, now_ms=now_ms)
            cand.update(micro)
            if FAIL_CLOSED and (micro["ofi"] is None or micro["ask_wall_ratio"] is None or micro["taker_buy_pct"] is None):
                q["reasons"].append("VeriEksik(Mikro)")
            else:
                if micro["book_age_sec"] is not None and micro["book_age_sec"] > MAX_BOOK_AGE_SEC:
                    q["reasons"].append(f"BayatDefter({micro['book_age_sec']:g}s)")
                if micro["book_depth_usd"] is not None and micro["book_depth_usd"] < MIN_BOOK_DEPTH_USD:
                    q["reasons"].append(f"SığDefter(${micro['book_depth_usd']/1000:.1f}K<${MIN_BOOK_DEPTH_USD/1000:.0f}K)")
                if micro["ask_wall_ratio"] is not None and micro["ask_wall_ratio"] > MAX_ASK_WALL_RATIO:
                    q["reasons"].append(f"SatışDuvarı({micro['ask_wall_ratio']:.1f}x)")
                if micro["ofi"] is not None and micro["ofi"] < MIN_OFI:
                    q["reasons"].append(f"SatıcıBaskın(OFI:{micro['ofi']:+.2f})")
                if micro["taker_buy_pct"] is not None and micro["taker_buy_pct"] < MIN_TAKER_BUY_PCT:
                    q["reasons"].append(f"TakerSatış(%{micro['taker_buy_pct']:g}<%{MIN_TAKER_BUY_PCT:g})")

        if not q["reasons"]:
            rsi14 = None
            try:
                c15 = fetch_candles_15m(sym, 30)
                if len(c15) >= 15:
                    rsi14 = ml.calc_rsi(c15[:-1], 14)
            except Exception:
                rsi14 = None
            if rsi14 is None:
                if FAIL_CLOSED:
                    q["reasons"].append("VeriEksik(15m)")
                else:
                    rsi14 = 55.0
            if not q["reasons"]:
                lo15, pk15 = q["swing_low"], q["peak15"]
                fib_px = pk15 - params.get("pb_fib", 0.5) * (pk15 - lo15) if pk15 > lo15 else last
                raw_pb_sl = (1.0 - lo15 / fib_px) * 100.0 if fib_px > lo15 > 0 else params["sl_min"]
                est_sl_pct = round(min(max(raw_pb_sl, params["sl_min"]), params.get("pb_sl_max", 3.5)), 2)
                feats = ml.build_features(
                    vol24h=q["vol24h"], rise_pct=pct, rsi14=rsi14, pos_24h=q["pos_24h"],
                    sl_pct=est_sl_pct, is_ayi=(macro_info.get("regime") == "AYI"),
                    wick_pct=q["wick_pct"], vol_med_x=q["vol_med_x"],
                )
                ml_prob, ml_drivers = ml.score_signal(ml_model, feats)
                cand.update(rsi14=rsi14, ml_prob=ml_prob, ml_drivers=ml_drivers, ml_features=feats)
                if ENABLE_ML_FILTER and ml_prob < ML_MIN_PROB:
                    q["reasons"].append(f"ML-Düşük(%{ml_prob*100:.1f}<%{ML_MIN_PROB*100:g})")

        if q["reasons"]:
            fp = pt.record_fake_pump(fake_store, cand, now_ms)
            if fp:
                fake_added.append(fp)
                log(f"FAKE PUMP ELENDİ: {sym} +{pct:.1f}% -> {', '.join(q['reasons'])}")
            continue

        alerts.append(cand)
        st["last_alert"][sym] = now_ms / 1000

        if ENABLE_MARKET_A:
            if today_r_a <= DAILY_MAX_LOSS_R:
                log(f"FREN ({sym}): Kanal A günlük kayıp {today_r_a:.2f}R <= {DAILY_MAX_LOSS_R:g}R.")
            elif open_cnt_a < MAX_OPEN_TRADES:
                tr = pt.open_trade(trades_store, cand, now_ms, last_cts)
                if tr:
                    opened_a[sym] = tr
                    open_cnt_a += 1
                    log(f"SIM AÇILDI [A]: #{tr['id']} {sym} ${tr['size_usd']:,.0f} @ {tr['entry_price']:.6g} "
                        f"(ML %{cand.get('ml_prob', 0)*100:.1f})")

        if ENABLE_PULLBACK_B:
            if today_r_b <= DAILY_MAX_LOSS_R:
                skip_notes[sym] = f"Kanal B günlük {DAILY_MAX_LOSS_R:g}R kayıp freni devrede — limit emri açılmadı"
                log(f"FREN [B] ({sym}): Günlük kayıp {today_r_b:.2f}R <= {DAILY_MAX_LOSS_R:g}R.")
            elif active_cnt_b >= MAX_OPEN_TRADES:
                skip_notes[sym] = f"Kanal B maks {MAX_OPEN_TRADES} aktif slot dolu — limit emri açılmadı"
                log(f"SLOT DOLU [B] ({sym}): Aktif {active_cnt_b}/{MAX_OPEN_TRADES}.")
            else:
                tr_b = pt.open_pullback_order(trades_store, cand, now_ms, last_cts)
                if tr_b:
                    opened_b[sym] = tr_b
                    active_cnt_b += 1
                    log(f"LİMİT EMRİ [B]: #{tr_b['id']} {sym} Fib {tr_b['limit_price']:.6g} "
                        f"(TP {tr_b['tp_price']:.6g} / SL {tr_b['sl_price']:.6g} | ML %{cand.get('ml_prob', 0)*100:.1f})")

    top = sorted((r for r in ok if r[1]), key=lambda r: -r[1][0])[:5]
    log(f"Tarandı {len(ok)}/{len(syms)} (bloklu {len(blocked)}, BTC15m {btc_chg_15m:+.2f}%, Makro:{macro_info['regime']} {macro_info['req_vol_med_x']:g}x, ML:{ml_model['mode']}/{ml_model['n_live']}) | "
        "en yüksek: " + ", ".join(f"{s.replace('-USDT', '')} {r[0]:.2f}%" for s, r, _, _ in top))
    if errors:
        log(f"{len(errors)} hata, örn: {errors[0][0]} -> {errors[0][1]}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}% ({a['vol_med_x']:.1f}x, ML %{a.get('ml_prob',0)*100:.0f})" for a in alerts))
        notify(alerts, opened_a, opened_b, skip_notes, macro_info=macro_info)

    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["hb_scans"] += 1
    st["hb_alerts"] += len(alerts)
    if len(ok) > 0:
        st["last_run"] = now_ms
    changed = bool(closed_now or opened_a or opened_b or fake_added or status_shifted)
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
        s_a = pt.compute_stats(trades_store["trades"], channel="A")
        params = pt.sim_params()
        ml_m = ml.load_or_train_model(trades_store["trades"])
        f_items = fake_store.get("items", [])
        f_ok = sum(1 for x in f_items if "Haklı" in x.get("verdict", ""))
        f_miss = sum(1 for x in f_items if "Kaçan" in x.get("verdict", ""))
        repo = os.environ.get("GITHUB_REPOSITORY", "ahmetbaysal/pump-alarm")
        owner, rname = repo.split("/", 1) if "/" in repo else ("ahmetbaysal", repo)
        rapor_url = f"https://github.com/{repo}/blob/main/RAPOR.md"
        pages_url = f"https://{owner}.github.io/{rname}/"
        mac_txt = f" · BTC Rejim: {macro_info['regime']} (min {macro_info['req_vol_med_x']:g}x)" if macro_info else ""
        a_line = (f"• Kanal A: {len(s_a['closed'])} kap. · {pt._fmt_usd(s_a['net_total'])}\n"
                  if params.get("enable_market_a") or s_a["total"] else "")
        msg = (
            f"☀️ <b>Günlük v4 ML K/Z Raporu</b> ({now:%d.%m %H:%M})\n"
            f"Tarama: {st['hb_scans']} · ML Onaylı Alarm: {st['hb_alerts']} · Takip: {n_syms} coin ({len(blocked_info)} delist bloklu){mac_txt}\n"
            f"🤖 ML Model: <b>{ml_m['mode']}</b> (Canlı eğitim: {ml_m['n_live']} işlem · Eşik ≥%{ML_MIN_PROB*100:g})\n\n"
            f"🎯 <b>Kanal B (ML + Fib 0.5)</b> (1R=${params['risk_usd']:g} · {params['rr']:g}R · %{params['fee_pct']:g} kom.)\n"
            f"• Son 24s: {s_b['opened_24h']} giriş · {s_b['tp_24h']} TP / {s_b['sl_24h']} SL · <b>{pt._fmt_usd(s_b['pnl_24h'])}</b>\n"
            f"• Genel: {len(s_b['closed'])} kap. ({s_b['tp']} TP / {s_b['sl']} SL · %{s_b['win_rate']:g}) · {len(s_b['pending'])} bekler\n"
            f"• Açık: {len(s_b['opened'])}/{MAX_OPEN_TRADES} adet (Anlık: {pt._fmt_r(s_b['unrealized_r'])} / {pt._fmt_usd(s_b['unrealized'])})\n"
            f"• Net: <b>{pt._fmt_r(s_b['net_total_r'])} ({pt._fmt_usd(s_b['net_total'])})</b>\n"
            f"{a_line}"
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
    log(f"v4 ML Döngü başladı: {len(syms)} coin, {minutes} dk boyunca her {every} sn | "
        f"24s hacim>=coine özel (max ${DYN_VOL_ABS_FLOOR:,.0f}, {DYN_VOL_MULT:g}x 14g medyan) | med>={MIN_VOL_MED_X}x | ML>={ML_MIN_PROB:.2f} | cooldown {COOLDOWN} dk | "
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
                be_info = f"+{p_sim['be_r']:g}R BE" if p_sim["be_r"] > 0 else "BE kapalı"
                send_telegram(
                    f"🤖 <b>Pump Alarmı v4 ML Aktif</b> — {n_ok}/{len(syms)} coin ({len(last_blocked)} delist engelli), "
                    f"Makro: <b>{last_macro['regime']}</b> (min {last_macro['req_vol_med_x']:g}x med), "
                    f"24s Vol ≥ coine özel ({DYN_VOL_MULT:g}x 14g medyan), ML({last_ml['mode']}/{last_ml['n_live']}) ≥%{ML_MIN_PROB*100:g}, "
                    f"Kanal B (Fib {p_sim['pb_fib']:g}), {be_info}."
                )
            warn_if_failing(st, n_ok, len(syms), errors)
            hb_sent = heartbeat(st, len(syms), trades_store, fake_store, last_blocked, macro_info=last_macro)
            save_state(st)
            if changed or hb_sent or not os.path.exists(REPORT_MD):
                write_reports(trades_store, fake_store, last_blocked, macro_info=last_macro, ml_model=last_ml)
                sync_github_reports("sabah raporu" if hb_sent else "v4 ml islem ve fake-pump guncellemesi")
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
        sample = format_alert_msg(
            {"sym": "TEST-USDT", "lo": 0.1234, "peak": 0.1326, "pct": 7.45, "last": 0.1318},
            {"limit_price": 0.1280, "tp_price": 0.1360, "tp_pct": 6.25, "sl_price": 0.1250, "sl_pct": 2.5},
        )
        ok = send_telegram("✅ Pump alarmı test mesajı — bağlantı çalışıyor (her 10 dk'da bir tarama).\n\nÖrnek alarm:\n\n" + sample)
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
        log(f"v4 ML Rapor ve grafik üretildi ({len(blocked)} delist engelli, Makro:{macro_info['regime']}).")
        return
    if "--loop" in a:
        minutes = int(a[a.index("--loop") + 1])
        every = int(a[a.index("--every") + 1]) if "--every" in a else 300
        run_loop(minutes, every)
        return
    syms, st = load_symbols(), load_state()
    if st.get("last_run"):
        late = (time.time() * 1000 - st["last_run"]) / 60000
        if late > 40:
            send_telegram(f"⚠️ Pump alarmı taramaları {late:.0f} dk aradan sonra devam ediyor (GitHub zamanlayıcı gecikmesi olabilir).")
    trades_store, fake_store = pt.load_trades(TRADES_JSON), pt.load_fake_pumps(FAKE_JSON)
    n_ok, errors, changed, blocked, macro_info, ml_model = scan(syms, st, trades_store, fake_store)
    warn_if_failing(st, n_ok, len(syms), errors)
    hb_sent = heartbeat(st, len(syms), trades_store, fake_store, blocked, macro_info=macro_info)
    save_state(st)
    if changed or hb_sent or not os.path.exists(REPORT_MD):
        write_reports(trades_store, fake_store, blocked, macro_info=macro_info, ml_model=ml_model)
        sync_github_reports("sabah raporu" if hb_sent else "v4 ml islem ve fake-pump guncellemesi")


if __name__ == "__main__":
    main()
