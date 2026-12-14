#!/usr/bin/env python3
"""
OKX Pump Alarmı & v3 Kalite Filtreli Simülasyon Takipçisi — GitHub Actions
--------------------------------------------------------------------------
- coins.txt listesindeki coinlerin son 100 adet 1 dakikalık mumunu OKX'ten çeker.
- Delist / kötü haber duyurulu, düşük hacimli (<1.5x medyan ve <1.5x 24s ort.),
  yüksek spread'li, bayat tepeli, fitil dump'lı ve satıcı baskın (OFI < 0)
  fake pump'ları eler.
- Elenen fake pump'ları data/fake_pumps.json'da saklayıp 12 saat takip eder.
- Temiz sinyallerde Telegram alarmı gönderir, 12 saat cooldown uygular ve
  Seçenek B (1R=$20, 2.5R=+$50, SL %2.0–%2.5, BE kapalı) pozisyon açar.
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
MIN_VOL_24H = env_num("MIN_VOL_24H", 50000.0)          # 24s ölü tahta alt sınırı ($)
MAX_SPREAD = env_num("MAX_SPREAD_PCT", 1.0)            # maks bid-ask makası (%)
MAX_WICK = env_num("MAX_WICK_PCT", 55.0)               # maks üst fitil (%)
MAX_DROP_PEAK = env_num("MAX_DROP_PEAK_PCT", 1.5)      # tepeden maks geri çekilme (%)
BTC_MAX_DROP = env_num("BTC_MAX_DROP_15M", -1.5)       # BTC 15dk çöküş eşiği (%)
REQUIRE_GREEN = env_bool("REQUIRE_GREEN_CANDLE", True) # giriş mumu yeşil olmalı
MAX_OPEN_TRADES = env_num("MAX_OPEN_TRADES", 5, int)   # aynı anda maks açık işlem
DAILY_MAX_LOSS_R = env_num("DAILY_MAX_LOSS_R", -3.0)   # günlük zarar freni (-3R = -$60)
MAX_ASK_WALL_RATIO = env_num("MAX_ASK_WALL_RATIO", 4.0) # top-20 satış/alış duvarı oranı sınırı
MIN_OFI = env_num("MIN_OFI", 0.0)                       # top-20 emir defteri alış/satış dengesi alt sınırı (OFI >= 0)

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


_ANN_CACHE = {"ts": 0.0, "titles": []}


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


def analyze_quality(sym, candles, tickers, blocked, btc_chg_15m):
    """Aday coini hacim (1.5x medyan & 24s ort.), spread, fitil, bayat tepe, BTC ve delist açısından ölçer."""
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
    spread = tk.get("spread", 99.0)
    avg15_24h = vol24h / 96.0
    vol_24h_x = (vol15 / avg15_24h) if avg15_24h > 0 else 0.0

    reasons = []
    if sym in blocked:
        reasons.append("Delist/Haber")
    if spread > MAX_SPREAD:
        reasons.append(f"Spread(%{spread:.1f})")
    if vol24h < MIN_VOL_24H:
        reasons.append("Düşük24sVol")
    if vol15 < MIN_VOL_15M:
        reasons.append("BoşTahta")
    if med15 <= 0 or vol_med_x < MIN_VOL_MED_X:
        reasons.append(f"HacimMed({vol_med_x:.1f}x<{MIN_VOL_MED_X:g}x)")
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
def write_reports(trades_store, fake_store, blocked_info=None):
    params = pt.sim_params()
    trades = trades_store["trades"]
    open_cnt = sum(1 for t in trades if t["status"] == "OPEN")
    today_r = pt.today_realized_r(trades, default_risk=params["risk_usd"])
    safety_info = {
        "open_count": open_cnt,
        "max_open": MAX_OPEN_TRADES,
        "today_pnl_r": today_r,
        "daily_max_loss_r": DAILY_MAX_LOSS_R,
        "circuit_tripped": today_r <= DAILY_MAX_LOSS_R,
    }
    pt.save_trades(TRADES_JSON, trades_store)
    pt.export_csv(TRADES_CSV, trades)
    pt.save_fake_pumps(FAKE_JSON, fake_store)
    pt.render_svg(EQUITY_SVG, trades, params)
    pt.render_report(REPORT_MD, trades, fake_store["items"], blocked_info, params)
    pt.export_dashboard_json(DASHBOARD_JSON, trades, fake_store["items"], blocked_info, params, safety_info)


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


def notify(alerts, opened_by_sym, skip_notes=None):
    alerts.sort(key=lambda a: -a["pct"])
    skip_notes = skip_notes or {}
    now = datetime.now(TR).strftime("%H:%M")
    lines = [f"🚀 <b>KALİTELİ PUMP ALARMI</b> ({now}) — {WINDOW} dk'da >%{THRESHOLD:g}\n"]
    for a in alerts:
        c = a["sym"].replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX%3A{c}USDT"
        t = datetime.fromtimestamp(a["ts"] / 1000, TR).strftime("%H:%M")
        micro = []
        if a.get("ofi") is not None:
            micro.append(f"OFI {a['ofi']:+.2f}")
        if a.get("taker_buy_pct") is not None:
            micro.append(f"Taker Alış %{a['taker_buy_pct']:g}")
        micro_txt = f" · {' · '.join(micro)}" if micro else ""
        lines.append(
            f"<b>{c}</b>  +{a['pct']:.2f}%  ({a['lo']:.6g} → {a['peak']:.6g}, {t})\n"
            f"   şimdi: {a['last']:.6g} · hacim: <b>{a['vol_med_x']:.1f}x</b> med{micro_txt} · {a['cat']} · <a href=\"{tv}\">grafik</a>"
        )
        tr = opened_by_sym.get(a["sym"])
        if tr:
            lines.append(
                f"   💰 Sim (${tr['size_usd']:,.0f} | 1R=$20): TP {tr['tp_price']:.6g} (+%{tr['tp_pct']:g}) · "
                f"SL {tr['sl_price']:.6g} (-%{tr['sl_pct']:g})"
            )
        elif a["sym"] in skip_notes:
            lines.append(f"   ⚠️ {skip_notes[a['sym']]}")
    send_telegram("\n".join(lines))


# ---------------- Tarama ----------------
def scan(syms, st, trades_store, fake_store):
    """Tek tarama. (okunan_coin, hata_listesi, degisiklik_var_mi, blocked_info) döner."""
    now_ms = int(time.time() * 1000)
    since_last = (now_ms - st["last_run"]) / 60000 if st["last_run"] else 5
    lookback = int(min(max(since_last + 1, 6), MAX_LOOKBACK))
    check_from = now_ms - lookback * 60000

    tickers, blocked = fetch_market_context(syms)
    open_syms = {t["sym"] for t in trades_store["trades"] if t["status"] == "OPEN"}
    # Delist edilmiş coinleri tarama dışı bırak (açık pozisyonu olanlar hariç)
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

    # 1) Açık simülasyon işlemlerini 4-tuple (ts, high, low, close) ile güncelle
    candles_4 = {s: [(x[0], x[2], x[3], x[4]) for x in cs] for s, cs in candles_by_sym.items()}
    closed_now = pt.update_open_trades(trades_store, candles_4)
    for t in closed_now:
        log(f"SIM KAPANDI ({t['status']}): {t['sym']} {t['entry_price']:.6g} -> {t['exit_price']:.6g} ({pt._fmt_usd(t['pnl_usd'])})")

    # 2) Fake pump listesinin son 12 saatlik durumunu güncelle
    fake_updated = pt.update_fake_pumps(fake_store, tickers, now_ms)

    # 3) Aday sinyalleri kalite kontrolünden geçir
    alerts, opened_by_sym, fake_added, skip_notes = [], {}, [], {}
    params = pt.sim_params()
    open_cnt = sum(1 for t in trades_store["trades"] if t["status"] == "OPEN")
    today_r = pt.today_realized_r(trades_store["trades"], now_ms, params["risk_usd"])

    for sym, res, last, last_cts in ok:
        if not res or res[0] < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue

        pct, lo, peak, ts = res
        q = analyze_quality(sym, candles_by_sym[sym], tickers, blocked, btc_chg_15m)
        cand = {
            "sym": sym, "cat": syms[sym], "pct": pct, "lo": lo, "peak": peak,
            "ts": ts, "last": last, **q,
        }

        if not q["reasons"]:
            micro = fetch_microstructure(sym)
            cand.update(micro)
            if micro["ask_wall_ratio"] is not None and micro["ask_wall_ratio"] > MAX_ASK_WALL_RATIO:
                q["reasons"].append(f"SatışDuvarı({micro['ask_wall_ratio']:.1f}x)")
            if micro["ofi"] is not None and micro["ofi"] < MIN_OFI:
                q["reasons"].append(f"SatıcıBaskın(OFI:{micro['ofi']:+.2f})")

        if q["reasons"]:
            fp = pt.record_fake_pump(fake_store, cand, now_ms)
            if fp:
                fake_added.append(fp)
                log(f"FAKE PUMP ELENDİ: {sym} +{pct:.1f}% -> {', '.join(q['reasons'])}")
            continue

        alerts.append(cand)
        st["last_alert"][sym] = now_ms / 1000

        if today_r <= DAILY_MAX_LOSS_R:
            skip_notes[sym] = f"Günlük {DAILY_MAX_LOSS_R:g}R kayıp freni devrede — simülasyon açılmadı"
            log(f"FREN ({sym}): Günlük kayıp {today_r:.2f}R <= {DAILY_MAX_LOSS_R:g}R, işlem açılmadı.")
            continue
        if open_cnt >= MAX_OPEN_TRADES:
            skip_notes[sym] = f"Maks {MAX_OPEN_TRADES} açık işlem sınırı dolu — simülasyon açılmadı"
            log(f"SLOT DOLU ({sym}): Açık işlem {open_cnt}/{MAX_OPEN_TRADES}, yeni işlem açılmadı.")
            continue

        tr = pt.open_trade(trades_store, cand, now_ms, last_cts)
        if tr:
            opened_by_sym[sym] = tr
            open_cnt += 1
            log(f"SIM AÇILDI: #{tr['id']} {sym} ${tr['size_usd']:,.0f} @ {tr['entry_price']:.6g} "
                f"(SL -%{tr['sl_pct']:g} | TP +%{tr['tp_pct']:g} | Vol {q['vol_med_x']:.1f}x med | OFI {cand.get('ofi')})")

    top = sorted((r for r in ok if r[1]), key=lambda r: -r[1][0])[:5]
    log(f"Tarandı {len(ok)}/{len(syms)} (bloklu {len(blocked)}, BTC15m {btc_chg_15m:+.2f}%) | "
        "en yüksek: " + ", ".join(f"{s.replace('-USDT', '')} {r[0]:.2f}%" for s, r, _, _ in top))
    if errors:
        log(f"{len(errors)} hata, örn: {errors[0][0]} -> {errors[0][1]}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}% ({a['vol_med_x']:.1f}x)" for a in alerts))
        notify(alerts, opened_by_sym, skip_notes)

    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["hb_scans"] += 1
    st["hb_alerts"] += len(alerts)
    if len(ok) > 0:
        st["last_run"] = now_ms
    changed = bool(closed_now or opened_by_sym or fake_added)
    return len(ok), errors, changed or fake_updated, blocked


def heartbeat(st, n_syms, trades_store, fake_store, blocked_info):
    if HEARTBEAT_HOUR < 0:
        return False
    now = datetime.now(TR)
    today = now.strftime("%Y-%m-%d")
    if not st["hb_date"]:
        st["hb_date"] = (now - timedelta(days=1)).strftime("%Y-%m-%d") if now.hour < HEARTBEAT_HOUR else today
        return False
    if now.hour >= HEARTBEAT_HOUR and st["hb_date"] != today:
        s = pt.compute_stats(trades_store["trades"])
        params = pt.sim_params()
        f_items = fake_store.get("items", [])
        f_ok = sum(1 for x in f_items if "Haklı" in x.get("verdict", ""))
        f_miss = sum(1 for x in f_items if "Kaçan" in x.get("verdict", ""))
        repo = os.environ.get("GITHUB_REPOSITORY", "ahmetbaysal/pump-alarm")
        owner, rname = repo.split("/", 1) if "/" in repo else ("ahmetbaysal", repo)
        rapor_url = f"https://github.com/{repo}/blob/main/RAPOR.md"
        pages_url = f"https://{owner}.github.io/{rname}/"
        msg = (
            f"☀️ <b>Günlük Pump &amp; K/Z Raporu</b> ({now:%d.%m %H:%M})\n"
            f"Tarama: {st['hb_scans']} · Kaliteli Alarm: {st['hb_alerts']} · Takip: {n_syms} coin ({len(blocked_info)} delist bloklu)\n\n"
            f"📊 <b>Seçenek B</b> (1R=${params['risk_usd']:g} · {params['rr']:g}R=+${params['risk_usd']*params['rr']:g} · SL %{params['sl_min']:g}–%{params['sl_max']:g})\n"
            f"• Son 24s: {s['opened_24h']} giriş · {s['tp_24h']} TP / {s['sl_24h']} SL / {s['be_24h']} BE · <b>{pt._fmt_usd(s['pnl_24h'])}</b>\n"
            f"• Genel: {len(s['closed'])} kapalı ({s['tp']} TP / {s['sl']} SL / {s['be']} BE · %{s['win_rate']:g})\n"
            f"• Açık: {len(s['opened'])}/{MAX_OPEN_TRADES} adet (Anlık: {pt._fmt_r(s['unrealized_r'])} / {pt._fmt_usd(s['unrealized'])})\n"
            f"• Gerçekleşen: <b>{pt._fmt_r(s['realized_r'])} ({pt._fmt_usd(s['realized'])})</b> | Net: <b>{pt._fmt_r(s['net_total_r'])} ({pt._fmt_usd(s['net_total'])})</b>\n"
            f"• Fake Pump Filtresi: {len(f_items)} elenen (✅ {f_ok} haklı / ⚠️ {f_miss} kaçan)\n\n"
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
    log(f"v3 Döngü başladı: {len(syms)} coin, {minutes} dk boyunca her {every} sn | "
        f"medyan & 24s hacim>={MIN_VOL_MED_X}x | OFI>={MIN_OFI:g} | cooldown {COOLDOWN} dk | "
        f"önceki taramadan beri: {'ilk çalışma' if gap is None else f'{gap:.0f} dk'}")
    deadline = time.time() + minutes * 60
    first = True
    last_blocked = {}
    while True:
        t0 = time.time()
        try:
            syms = load_symbols()
            n_ok, errors, changed, last_blocked = scan(syms, st, trades_store, fake_store)
            if first and (gap is None or gap > 20):
                p_sim = pt.sim_params()
                be_info = f"+{p_sim['be_r']:g}R BE" if p_sim["be_r"] > 0 else "BE kapalı"
                send_telegram(
                    f"🟢 <b>Pump Alarmı v3 Aktif (Sıfır Başlangıç)</b> — {n_ok}/{len(syms)} coin ({len(last_blocked)} delist engelli), "
                    f"medyan &amp; 24s ≥{MIN_VOL_MED_X:g}x, OFI ≥{MIN_OFI:g}, max {MAX_OPEN_TRADES} slot, günlük {DAILY_MAX_LOSS_R:g}R fren, "
                    f"Seçenek B (1R=${p_sim['risk_usd']:g} / {p_sim['rr']:g}R TP, {be_info})."
                )
            warn_if_failing(st, n_ok, len(syms), errors)
            hb_sent = heartbeat(st, len(syms), trades_store, fake_store, last_blocked)
            save_state(st)
            if changed or hb_sent or not os.path.exists(REPORT_MD):
                write_reports(trades_store, fake_store, last_blocked)
                sync_github_reports("sabah raporu" if hb_sent else "v3 islem ve fake-pump guncellemesi")
        except Exception as e:
            log(f"Tarama hatası: {e}")
        first = False
        nxt = t0 + every
        if nxt + 30 > deadline:
            break
        time.sleep(max(0, nxt - time.time()))
    save_state(st)
    write_reports(trades_store, fake_store, last_blocked)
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
        ok = send_telegram("✅ Pump alarmı v3 (GitHub) test mesajı — bağlantı çalışıyor.")
        sys.exit(0 if ok else 1)
    if "--check" in a:
        sys.exit(check())
    if "--report" in a:
        trades_store = pt.load_trades(TRADES_JSON)
        fake_store = pt.load_fake_pumps(FAKE_JSON)
        syms = load_symbols()
        _, blocked = fetch_market_context(syms)
        write_reports(trades_store, fake_store, blocked)
        log(f"v3 Rapor ve grafik üretildi ({len(blocked)} delist engelli).")
        return
    if "--loop" in a:
        minutes = int(a[a.index("--loop") + 1])
        every = int(a[a.index("--every") + 1]) if "--every" in a else 300
        run_loop(minutes, every)
        return
    syms, st = load_symbols(), load_state()
    trades_store, fake_store = pt.load_trades(TRADES_JSON), pt.load_fake_pumps(FAKE_JSON)
    _, _, _, blocked = scan(syms, st, trades_store, fake_store)
    save_state(st)
    write_reports(trades_store, fake_store, blocked)


if __name__ == "__main__":
    main()
