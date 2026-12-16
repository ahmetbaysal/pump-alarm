#!/usr/bin/env python3
"""
Kağıt (simülasyon) işlem takipçisi, fake pump izleyici ve rapor üreticisi (v2).
-------------------------------------------------------------------------------
- Dinamik Seçenek B risk yönetimi: 1R = $20 risk, 2.5R = +$50 kâr hedefi.
- Stop yüzdesi son 15 dk Swing Low yapısına göre %2.0–%2.5 arası belirlenir;
  pozisyon boyutu $20 / SL% olarak ayarlanır ($800–$1,000).
- +1.2R kâra ulaşıldığında stop otomatik giriş fiyatına (Başabaş / BE) çekilir.
- Fake pump olarak elenen sinyalleri data/fake_pumps.json'da saklar ve 12 saat
  boyunca gerçek fiyat seyrini günceller.
"""
import csv
import html
import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

TR = timezone(timedelta(hours=3))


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


def sim_params():
    return {
        "risk_usd": env_num("SIM_RISK_USD", 20.0),
        "rr": env_num("SIM_RR", 2.5),
        "sl_min": env_num("SIM_SL_MIN", 1.8),
        "sl_max": env_num("SIM_SL_MAX", 2.5),
        "be_r": env_num("SIM_BE_R", 0.0),
        "fee_pct": env_num("SIM_FEE_PCT", 0.1),   # tek yön borsa komisyonu (%0.1 -> %0.2 gidiş-dönüş)
        "enable_market_a": env_bool("ENABLE_MARKET_A", False),
        "pb_enabled": env_bool("ENABLE_PULLBACK_B", True),
        "pb_fib": env_num("PB_FIB_LEVEL", 0.65),  # v5 OTE Golden Pocket (0.62-0.705 orta noktası)
        "pb_sl_max": env_num("PB_SL_MAX", 3.6),
        "pb_expire_min": env_num("PB_EXPIRE_MIN", 75, int),
        "pb_partial_r": env_num("PB_PARTIAL_R", 1.6),         # %50 kısmi kâr al (tepe testi)
        "pb_trail_atr_mult": env_num("PB_TRAIL_ATR_MULT", 2.2),  # Chandelier ATR iz süren stop çarpanı
        "pb_max_r": env_num("PB_MAX_R", 5.0),                 # nihai tavan hedef
        "pb_time_stop_h": env_num("PB_TIME_STOP_H", 12, int), # 12 saat zombi işlem zaman stopu
        "enable_bear_short_s": env_bool("ENABLE_BEAR_SHORT_S", True),  # v5 Kanal S: TSMOM Ayı 1H Donchian SWAP Short
        "short_rr": env_num("SHORT_RR", 2.2),
        "short_time_stop_h": env_num("SHORT_TIME_STOP_H", 72, int),
        "max_per_cat": env_num("MAX_PER_CATEGORY", 2, int),   # sektör/kategori yoğunlaşma sınırı
        "ml_enabled": env_bool("ENABLE_ML_FILTER", False),    # v5'te VWAP+OTE+TSMOM ana motor; ML opsiyonel
        "ml_min_prob": env_num("ML_MIN_PROB", 0.28),
        "min_vol_24h": env_num("MIN_VOL_24H", 300000.0),
    }


def _fmt_dt(ts_ms):
    return datetime.fromtimestamp(ts_ms / 1000, TR).strftime("%Y-%m-%d %H:%M")


def _fmt_dur(ms):
    mins = max(0, int(ms // 60000))
    if mins < 60:
        return f"{mins} dk"
    h, m = divmod(mins, 60)
    return f"{h} sa {m} dk" if h < 24 else f"{h // 24}g {h % 24}sa"


def _fmt_usd(v, signed=True):
    if signed:
        return f"+${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}"
    return f"${v:,.2f}"


def _fmt_r(r):
    return f"+{r:.2f}R" if r >= 0 else f"-{abs(r):.2f}R"


def _trade_pnl(t, default_risk=20.0):
    risk = float(t.get("risk_usd") or default_risk) or 20.0
    if t["status"] in ("PENDING", "EXPIRED"):
        return 0.0, 0.0
    usd = float(t.get("pnl_usd", 0.0) if t["status"] != "OPEN" else t.get("unrealized_pnl_usd", 0.0))
    return round(usd, 2), round(usd / risk, 2)


# ---------------- İşlem Kaydı ----------------
def load_trades(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("trades"), list):
            return d
    except Exception:
        pass
    return {"next_id": 1, "trades": []}


def save_trades(path, store):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def export_csv(path, trades):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cols = [
        "id", "channel", "side", "coin", "sym", "category", "status",
        "opened_at", "closed_at", "size_usd", "risk_usd", "sl_pct", "tp_pct",
        "limit_price", "entry_price", "tp_price", "sl_price", "exit_price", "last_price",
        "pnl_usd", "pnl_pct", "unrealized_pnl_usd", "be_active", "partial_done", "fee_pct",
        "vol15", "med15", "vol_med_x", "spread_pct", "wick_pct", "csm_score",
        "ofi", "ask_wall_ratio", "taker_buy_pct",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for t in trades:
            w.writerow(t)


def _build_trade(store, alert, channel, status, entry, sl_pct, now_ms, candle_ts, params, extra=None, side="LONG", rr_mult=None):
    rr_use = rr_mult if rr_mult is not None else params["rr"]
    tp_pct = round(sl_pct * rr_use, 2)
    size_usd = round(params["risk_usd"] / (sl_pct / 100.0), 2)
    if side == "LONG":
        tp_price = entry * (1 + tp_pct / 100.0)
        sl_price = entry * (1 - sl_pct / 100.0)
        be_trigger = entry * (1 + (sl_pct * params["be_r"]) / 100.0) if params["be_r"] > 0 else None
    else:
        tp_price = entry * (1 - tp_pct / 100.0)
        sl_price = entry * (1 + sl_pct / 100.0)
        be_trigger = entry * (1 - (sl_pct * params["be_r"]) / 100.0) if params["be_r"] > 0 else None
    tid = store["next_id"]
    store["next_id"] += 1
    sym = alert["sym"]
    trade = {
        "id": tid,
        "channel": channel,
        "side": side,
        "sym": sym,
        "coin": sym.replace("-USDT", ""),
        "category": alert.get("cat", ""),
        "status": status,
        "opened_ts": int(now_ms),
        "opened_at": _fmt_dt(now_ms),
        "opened_candle_ts": int(candle_ts),
        "last_checked_candle_ts": int(candle_ts),
        "closed_ts": None,
        "closed_at": "",
        "size_usd": size_usd,
        "rem_size_usd": size_usd,
        "risk_usd": params["risk_usd"],
        "sl_pct": sl_pct,
        "tp_pct": tp_pct,
        "entry_price": entry,
        "tp_price": tp_price,
        "sl_price": sl_price,
        "cur_sl_price": sl_price,
        "be_trigger_price": be_trigger,
        "be_active": False,
        "partial_done": False,
        "partial_pnl_usd": 0.0,
        "fee_pct": params["fee_pct"],
        "exit_price": None,
        "last_price": float(alert["last"]),
        "max_price": entry,
        "min_price": entry,
        "pnl_usd": 0.0,
        "pnl_pct": 0.0,
        "unrealized_pnl_usd": 0.0,
        "alert_rise_pct": round(float(alert.get("pct", 0.0)), 2),
        "vol15": round(float(alert.get("vol15", 0.0)), 1),
        "med15": round(float(alert.get("med15", 0.0)), 1),
        "vol_med_x": round(float(alert.get("vol_med_x", 0.0)), 2),
        "spread_pct": round(float(alert.get("spread_pct", 0.0)), 3),
        "wick_pct": round(float(alert.get("wick_pct", 0.0)), 1),
        "ofi": alert.get("ofi"),
        "ask_wall_ratio": alert.get("ask_wall_ratio"),
        "taker_buy_pct": alert.get("taker_buy_pct"),
        "rsi14": alert.get("rsi14"),
        "pos_24h": alert.get("pos_24h"),
        "vwap_24h": alert.get("vwap_24h"),
        "csm_score": alert.get("csm_score"),
        "ml_prob": alert.get("ml_prob"),
        "ml_drivers": alert.get("ml_drivers"),
        "ml_features": alert.get("ml_features"),
    }
    if extra:
        trade.update(extra)
    store["trades"].append(trade)
    return trade


def open_trade(store, alert, now_ms, opened_candle_ts, params=None):
    """Kanal A: Aynı coin için açık momentum pozisyonu yoksa Seçenek B dinamik R:R işlemi açar."""
    params = params or sim_params()
    sym = alert["sym"]
    if any(t["sym"] == sym and t.get("channel", "A") == "A" and t["status"] == "OPEN" for t in store["trades"]):
        return None
    entry = float(alert["last"])
    if entry <= 0:
        return None
    swing_sl = float(alert.get("swing_sl_pct", params["sl_min"]))
    sl_pct = round(min(max(swing_sl * 0.5, params["sl_min"]), params["sl_max"]), 2)
    return _build_trade(store, alert, "A", "OPEN", entry, sl_pct, now_ms, opened_candle_ts, params)


def open_pullback_order(store, alert, now_ms, signal_candle_ts, params=None):
    """Kanal B (v5): Pump sonrası OTE Fib 0.65 geri çekilme limit emri + %50 kısmi kâr @1.6R + Chandelier ATR + 12s zaman stopu."""
    params = params or sim_params()
    if not params.get("pb_enabled", True):
        return None
    sym = alert["sym"]
    if any(t["sym"] == sym and t["status"] in ("OPEN", "PENDING") for t in store["trades"]):
        return None
    entry_now = float(alert["last"])
    lo15 = float(alert.get("swing_low") or 0.0)
    pk_hi = float(alert.get("peak15_high") or alert.get("peak15") or entry_now)
    if entry_now <= 0 or lo15 <= 0 or pk_hi <= lo15:
        return None
    fib_px = pk_hi - params.get("pb_fib", 0.65) * (pk_hi - lo15)
    if fib_px <= lo15 or fib_px >= entry_now * 0.995:
        return None
    raw_sl = (1.0 - (lo15 * 0.998) / fib_px) * 100.0
    sl_pct = round(min(max(raw_sl, params["sl_min"]), params.get("pb_sl_max", 3.6)), 2)
    exp_ms = int(now_ms + params.get("pb_expire_min", 75) * 60000)
    r_dist = fib_px * (sl_pct / 100.0)
    part_r = params.get("pb_partial_r", 1.6)
    max_r = params.get("pb_max_r", 5.0)
    atr15 = float(alert.get("atr15") or (r_dist * 0.6))
    return _build_trade(
        store, alert, "B", "PENDING", fib_px, sl_pct, now_ms, signal_candle_ts, params,
        rr_mult=max_r,
        extra={
            "limit_price": fib_px,
            "expires_ts": exp_ms,
            "signal_price": entry_now,
            "partial_trigger_price": fib_px + part_r * r_dist,
            "trail_atr": atr15,
            "trail_atr_mult": params.get("pb_trail_atr_mult", 2.2),
            "time_stop_hours": params.get("pb_time_stop_h", 12),
        },
    )


def open_bear_short_trade(store, alert, now_ms, opened_candle_ts, params=None):
    """Kanal S (v5): Teyitli Ayı rejiminde OKX USDT-SWAP coinlerinde 1H Donchian destek kırılımı Short pozisyonu açar."""
    params = params or sim_params()
    if not params.get("enable_bear_short_s", True):
        return None
    sym = alert["sym"]
    if any(t["sym"] == sym and t["status"] in ("OPEN", "PENDING") for t in store["trades"]):
        return None
    raw_entry = float(alert["last"])
    atr1h = float(alert.get("atr1h") or 0.0)
    if raw_entry <= 0 or atr1h <= 0:
        return None
    entry = raw_entry * 0.9995  # %0.05 taker kayma payı
    r_dist = 2.5 * atr1h
    sl_pct = round((r_dist / entry) * 100.0, 2)
    if sl_pct < 1.5 or sl_pct > 14.0:
        return None
    return _build_trade(
        store, alert, "S", "OPEN", entry, sl_pct, now_ms, opened_candle_ts, params,
        side="SHORT", rr_mult=params.get("short_rr", 2.2),
        extra={
            "atr1h": atr1h,
            "time_stop_hours": params.get("short_time_stop_h", 72),
        },
    )


def _calc_pnl(size_usd, entry, exit_price, fee_pct, side="LONG"):
    raw_ratio = (exit_price / entry) if side == "LONG" else (2.0 - exit_price / entry)
    net_ratio = raw_ratio * (1 - fee_pct / 100.0) * (1 - fee_pct / 100.0)
    pnl_pct = (net_ratio - 1.0) * 100.0
    pnl_usd = size_usd * (net_ratio - 1.0)
    return round(pnl_usd, 2), round(pnl_pct, 2)


def update_open_trades(store, candles_by_sym, now_ms=None):
    """
    Bekleyen limit (Kanal B) ve açık (LONG/SHORT) işlemleri 1m mumlarla günceller.
    - Bug #1 Fix: Limit emrinin dolduğu aynı 1m mumunda SL kontrolünü atlamaz.
    - Kanal B: +%1.6R'de %50 kısmi kâr alır, kalanı Chandelier ATR ile sürer, 12 saat zombi zaman stopu uygular.
    - Kanal S: 1H ATR bazlı SL / 2.2R TP ve 72 saat zaman stopu uygular.
    """
    closed_now = []
    for t in store["trades"]:
        if t["status"] not in ("OPEN", "PENDING"):
            continue
        side = t.get("side", "LONG")
        fee_pct = t.get("fee_pct", 0.1)
        candles = candles_by_sym.get(t["sym"])
        if not candles:
            if t["status"] == "PENDING" and now_ms and t.get("expires_ts") and now_ms >= t["expires_ts"]:
                t["status"] = "EXPIRED"
                t["closed_ts"] = int(now_ms)
                t["closed_at"] = _fmt_dt(now_ms)
            continue
        last_chk = t.get("last_checked_candle_ts", t["opened_candle_ts"])
        hit = None
        for ts, high, low, close in candles:
            if ts <= last_chk:
                continue
            if t["status"] == "PENDING":
                if t.get("expires_ts") and ts > t["expires_ts"]:
                    t["status"] = "EXPIRED"
                    t["closed_ts"] = int(t["expires_ts"])
                    t["closed_at"] = _fmt_dt(t["expires_ts"])
                    break
                if low <= t["limit_price"]:
                    t["status"] = "OPEN"
                    t["opened_ts"] = int(ts)
                    t["opened_at"] = _fmt_dt(ts)
                    t["opened_candle_ts"] = int(ts)
                    t["last_checked_candle_ts"] = int(ts)
                    t["max_price"] = max(t["limit_price"], close)
                    t["min_price"] = min(t["limit_price"], low)
                    # DİKKAT (Bug #1 Fix): continue YAPMA; aynı 1m mumda fiyat SL'ye çakıldıysa aşağıda yakala!
                else:
                    continue

            t["max_price"] = max(t.get("max_price", t["entry_price"]), high)
            t["min_price"] = min(t.get("min_price", t["entry_price"]), low)
            ep = t["entry_price"]
            r_dist = abs(ep - t["sl_price"])
            cur_sl = float(t.get("cur_sl_price") or (ep if t.get("be_active") else t["sl_price"]))
            rem_sz = float(t.get("rem_size_usd") or t["size_usd"])
            t_stop_h = float(t.get("time_stop_hours") or 0)

            if side == "LONG":
                if low <= cur_sl:
                    st_lbl = "TRAIL_TP" if t.get("partial_done") else ("BE" if t.get("be_active") else "SL")
                    hit = (st_lbl, cur_sl, ts + 60000)
                    break
                part_trig = t.get("partial_trigger_price")
                if part_trig and not t.get("partial_done") and high >= part_trig:
                    half_sz = round(t["size_usd"] * 0.5, 2)
                    p_usd, _ = _calc_pnl(half_sz, ep, part_trig, fee_pct, "LONG")
                    t["partial_pnl_usd"] = round(float(t.get("partial_pnl_usd", 0.0)) + p_usd, 2)
                    t["rem_size_usd"] = round(t["size_usd"] - half_sz, 2)
                    rem_sz = t["rem_size_usd"]
                    t["partial_done"] = True
                    cur_sl = max(cur_sl, ep + 0.35 * r_dist)
                    t["cur_sl_price"] = cur_sl
                if t.get("partial_done"):
                    atr_v = float(t.get("trail_atr") or (r_dist * 0.5))
                    mult_v = float(t.get("trail_atr_mult") or 2.2)
                    cur_sl = max(cur_sl, t["max_price"] - mult_v * max(atr_v, r_dist * 0.5))
                    t["cur_sl_price"] = cur_sl
                if high >= t["tp_price"]:
                    hit = ("TP", t["tp_price"], ts + 60000)
                    break
                if t.get("be_trigger_price") and not t.get("be_active") and high >= t["be_trigger_price"]:
                    t["be_active"] = True
                    t["cur_sl_price"] = max(cur_sl, ep)
                if t_stop_h > 0 and not t.get("partial_done") and (ts - t["opened_ts"]) >= t_stop_h * 3600_000:
                    if r_dist > 0 and ((t["max_price"] - ep) / r_dist) < 0.7:
                        hit = ("TIME_EXIT", close, ts + 60000)
                        break
            else:
                # SHORT pozisyon yönetimi
                if high >= cur_sl:
                    hit = ("SL", cur_sl, ts + 60000)
                    break
                if low <= t["tp_price"]:
                    hit = ("TP", t["tp_price"], ts + 60000)
                    break
                if t_stop_h > 0 and (ts - t["opened_ts"]) >= t_stop_h * 3600_000:
                    hit = ("TIME_EXIT", close, ts + 60000)
                    break

        if hit:
            status, exit_p, close_ts = hit
            rem_sz = float(t.get("rem_size_usd") or t["size_usd"])
            rem_usd, _ = _calc_pnl(rem_sz, t["entry_price"], exit_p, fee_pct, side)
            tot_usd = round(float(t.get("partial_pnl_usd", 0.0)) + rem_usd, 2)
            tot_pct = round((tot_usd / max(t["size_usd"], 1e-6)) * 100.0, 2)
            t["status"] = status
            t["exit_price"] = exit_p
            t["last_price"] = exit_p
            t["closed_ts"] = int(close_ts)
            t["closed_at"] = _fmt_dt(close_ts)
            t["pnl_usd"] = tot_usd
            t["pnl_pct"] = tot_pct
            t["unrealized_pnl_usd"] = 0.0
            closed_now.append(t)
        elif t["status"] == "PENDING":
            t["last_price"] = candles[-1][3]
            if now_ms and t.get("expires_ts") and now_ms >= t["expires_ts"]:
                t["status"] = "EXPIRED"
                t["closed_ts"] = int(now_ms)
                t["closed_at"] = _fmt_dt(now_ms)
            elif len(candles) >= 2 and candles[-2][0] > last_chk:
                t["last_checked_candle_ts"] = int(candles[-2][0])
        elif t["status"] == "OPEN":
            last_p = candles[-1][3]
            t["last_price"] = last_p
            rem_sz = float(t.get("rem_size_usd") or t["size_usd"])
            u_rem, _ = _calc_pnl(rem_sz, t["entry_price"], last_p, fee_pct, side)
            t["unrealized_pnl_usd"] = round(float(t.get("partial_pnl_usd", 0.0)) + u_rem, 2)
            if len(candles) >= 2:
                nxt_chk = max(int(candles[-2][0]), int(t.get("opened_candle_ts", 0)))
                if nxt_chk > last_chk:
                    t["last_checked_candle_ts"] = nxt_chk
    return closed_now


# ---------------- Fake Pump Kaydı & Takibi ----------------
def load_fake_pumps(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except Exception:
        pass
    return {"next_id": 1, "items": []}


def save_fake_pumps(path, store):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def record_fake_pump(store, cand, now_ms):
    """Aynı coin son 60 dk içinde zaten fake pump listesine yazılmadıysa ekler."""
    sym = cand["sym"]
    for it in reversed(store["items"]):
        if it["sym"] == sym and (now_ms - it["detected_ts"]) < 3600_000:
            return None
    price = float(cand["last"])
    if price <= 0:
        return None
    fid = store["next_id"]
    store["next_id"] += 1
    item = {
        "id": fid,
        "sym": sym,
        "coin": sym.replace("-USDT", ""),
        "detected_ts": int(now_ms),
        "detected_at": _fmt_dt(now_ms),
        "signal_price": price,
        "rise_pct": round(float(cand.get("pct", 0.0)), 2),
        "reasons": cand.get("reasons", []),
        "vol15": round(float(cand.get("vol15", 0.0)), 1),
        "med15": round(float(cand.get("med15", 0.0)), 1),
        "vol_med_x": round(float(cand.get("vol_med_x", 0.0)), 2),
        "spread_pct": round(float(cand.get("spread_pct", 0.0)), 2),
        "wick_pct": round(float(cand.get("wick_pct", 0.0)), 1),
        "drop_from_peak_pct": round(float(cand.get("drop_from_peak_pct", 0.0)), 2),
        "last_price": price,
        "change_pct": 0.0,
        "max_pct": 0.0,
        "min_pct": 0.0,
        "verdict": "⏳ İzleniyor",
        "updated_at": _fmt_dt(now_ms),
    }
    store["items"].append(item)
    if len(store["items"]) > 200:
        store["items"] = store["items"][-200:]
    return item


def update_fake_pumps(store, tickers, now_ms):
    """Son 12 saatteki fake pump adaylarının güncel fiyatını ve doğrulamasını günceller."""
    changed = False
    for it in store["items"]:
        if (now_ms - it["detected_ts"]) > 12 * 3600_000:
            continue
        tk = tickers.get(it["sym"])
        if not tk or tk["last"] <= 0:
            continue
        chg = round((tk["last"] / it["signal_price"] - 1) * 100, 2)
        it["last_price"] = tk["last"]
        it["change_pct"] = chg
        it["max_pct"] = max(it.get("max_pct", 0.0), chg)
        it["min_pct"] = min(it.get("min_pct", 0.0), chg)
        it["updated_at"] = _fmt_dt(now_ms)
        if it["verdict"] == "⏳ İzleniyor":
            if it["min_pct"] <= -2.0:
                it["verdict"] = "✅ Haklı Eleme"
            elif it["max_pct"] >= 5.0:
                it["verdict"] = "⚠️ Kaçan Fırsat"
        changed = True
    return changed


# ---------------- İstatistik, SVG & Markdown Rapor ----------------
CLOSED_STATUSES = ("TP", "TRAIL_TP", "SL", "BE", "TIME_EXIT")


def compute_stats(trades, now_ms=None, default_risk=20.0, channel=None):
    if channel is not None:
        trades = [t for t in trades if t.get("channel", "A") == channel]
    closed = sorted([t for t in trades if t["status"] in CLOSED_STATUSES],
                    key=lambda x: x.get("closed_ts") or 0)
    opened = [t for t in trades if t["status"] == "OPEN"]
    pending = [t for t in trades if t["status"] == "PENDING"]
    expired = [t for t in trades if t["status"] == "EXPIRED"]
    filled_trades = [t for t in trades if t["status"] not in ("PENDING", "EXPIRED")]
    tp_n = sum(1 for t in closed if t["pnl_usd"] > 0)
    sl_n = sum(1 for t in closed if t["pnl_usd"] < 0)
    be_n = sum(1 for t in closed if t["pnl_usd"] == 0)
    realized = round(sum(t["pnl_usd"] for t in closed), 2)
    realized_r = round(sum(_trade_pnl(t, default_risk)[1] for t in closed), 2)
    unrealized = round(sum(t.get("unrealized_pnl_usd", 0.0) for t in opened), 2)
    unrealized_r = round(sum(_trade_pnl(t, default_risk)[1] for t in opened), 2)
    decided = tp_n + sl_n
    win_rate = round((tp_n / decided * 100.0), 1) if decided else 0.0

    daily = defaultdict(lambda: {"opened": 0, "tp": 0, "sl": 0, "be": 0, "pnl": 0.0, "pnl_r": 0.0})
    for t in filled_trades:
        daily[t["opened_at"][:10]]["opened"] += 1
    for t in closed:
        d = t["closed_at"][:10]
        if t["pnl_usd"] > 0:
            daily[d]["tp"] += 1
        elif t["pnl_usd"] < 0:
            daily[d]["sl"] += 1
        else:
            daily[d]["be"] += 1
        u_v, r_v = _trade_pnl(t, default_risk)
        daily[d]["pnl"] = round(daily[d]["pnl"] + u_v, 2)
        daily[d]["pnl_r"] = round(daily[d]["pnl_r"] + r_v, 2)

    now_dt = datetime.fromtimestamp(now_ms / 1000, TR) if now_ms else datetime.now(TR)
    today = now_dt.strftime("%Y-%m-%d")
    today_trades = [t for t in trades if t["opened_at"].startswith(today) and t["status"] != "EXPIRED"]
    cutoff_24h = (now_dt.timestamp() - 86400) * 1000
    closed_24h = [t for t in closed if (t.get("closed_ts") or 0) >= cutoff_24h]
    opened_24h = [t for t in filled_trades if (t.get("opened_ts") or 0) >= cutoff_24h]

    return {
        "total": len(filled_trades),
        "closed": closed,
        "opened": opened,
        "pending": pending,
        "expired": expired,
        "tp": tp_n,
        "sl": sl_n,
        "be": be_n,
        "win_rate": win_rate,
        "realized": realized,
        "realized_r": realized_r,
        "unrealized": unrealized,
        "unrealized_r": unrealized_r,
        "net_total": round(realized + unrealized, 2),
        "net_total_r": round(realized_r + unrealized_r, 2),
        "daily": dict(sorted(daily.items(), reverse=True)),
        "today": today,
        "today_trades": today_trades,
        "opened_24h": len(opened_24h),
        "tp_24h": sum(1 for t in closed_24h if t["pnl_usd"] > 0),
        "sl_24h": sum(1 for t in closed_24h if t["pnl_usd"] < 0),
        "be_24h": sum(1 for t in closed_24h if t["pnl_usd"] == 0),
        "pnl_24h": round(sum(t["pnl_usd"] for t in closed_24h), 2),
    }


def _summary_dict(st):
    return {
        "total": st["total"],
        "closed": len(st["closed"]),
        "open": len(st["opened"]),
        "pending": len(st["pending"]),
        "expired": len(st["expired"]),
        "tp": st["tp"],
        "sl": st["sl"],
        "be": st["be"],
        "win_rate": st["win_rate"],
        "realized": st["realized"],
        "realized_r": st["realized_r"],
        "unrealized": st["unrealized"],
        "unrealized_r": st["unrealized_r"],
        "net_total": st["net_total"],
        "net_total_r": st["net_total_r"],
    }


def _build_curve(closed, default_risk=20.0):
    curve, cum_usd, cum_r = [], 0.0, 0.0
    for t in closed:
        u_usd, r_val = _trade_pnl(t, default_risk)
        cum_usd = round(cum_usd + u_usd, 2)
        cum_r = round(cum_r + r_val, 2)
        curve.append({
            "id": t["id"], "channel": t.get("channel", "A"), "coin": t["coin"], "status": t["status"],
            "closed_at": t["closed_at"], "pnl_usd": u_usd, "pnl_r": r_val,
            "cum_usd": cum_usd, "cum_r": cum_r,
        })
    return curve


def render_svg(svg_path, trades, params=None, macro_info=None, ml_info=None):
    params = params or sim_params()
    st_all = compute_stats(trades, default_risk=params["risk_usd"])
    st = st_all
    closed = st["closed"]
    today_rows = list(reversed(st_all["today_trades"]))[:10]
    os.makedirs(os.path.dirname(svg_path), exist_ok=True)

    W, chart_H = 900, 385
    pad_l, pad_r, pad_t, pad_b = 72, 34, 118, 44
    pw, ph = W - pad_l - pad_r, chart_H - pad_t - pad_b
    row_h = 26
    tbl_top = chart_H + 14
    tbl_h = 56 + (max(len(today_rows), 1) * row_h)
    H = tbl_top + tbl_h + 16

    pts = [(0.0, "Başlangıç", "START", 0.0)]
    cum = 0.0
    for t in closed:
        cum = round(cum + t["pnl_usd"], 2)
        pts.append((cum, f"#{t['id']} {t['coin']}", t["status"], t["pnl_usd"]))

    vals = [p[0] for p in pts] + [p[3] for p in pts]
    lo_v = min(min(vals), 0.0)
    hi_v = max(max(vals), 0.0)
    if hi_v - lo_v < 60:
        hi_v = max(hi_v, 60.0)
        lo_v = min(lo_v, -30.0)
    margin = (hi_v - lo_v) * 0.16
    y_min, y_max = lo_v - margin, hi_v + margin

    def sx(i):
        if len(pts) <= 1:
            return pad_l + pw / 2
        return pad_l + (i / (len(pts) - 1)) * pw

    def sy(v):
        return pad_t + ph - ((v - y_min) / (y_max - y_min)) * ph

    realized_col = "#3fb950" if st["realized"] >= 0 else "#f85149"
    net_col = "#3fb950" if st["net_total"] >= 0 else "#f85149"

    be_txt = f"+{params['be_r']:g}R Başabaş" if params["be_r"] > 0 else "BE Kapalı"
    fee_txt = f"%{params['fee_pct']:g} Kom." if params.get("fee_pct", 0) > 0 else "0 Kom."
    mac_txt = f"BTC:{macro_info['regime']}({macro_info['req_vol_med_x']:g}x)" if macro_info else "OFI≥0·Taker≥%50"
    ml_txt = f"ML≥%{params.get('ml_min_prob', 0.28)*100:g}" if params.get("ml_enabled", True) else "ML Kapalı"
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
        '<defs><style>',
        'text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;}',
        '.title{fill:#f0f6fc;font-size:16px;font-weight:700}',
        '.sub{fill:#8b949e;font-size:11.5px}',
        '.k-lbl{fill:#8b949e;font-size:11px}',
        '.k-val{font-size:16px;font-weight:700}',
        '.ax{fill:#8b949e;font-size:11px}',
        '.th{fill:#8b949e;font-size:11px;font-weight:600}',
        '.td{fill:#e6edf3;font-size:12px}',
        '</style></defs>',
        f'<rect width="{W}" height="{H}" rx="12" fill="#0d1117" stroke="#30363d"/>',
        f'<text x="24" y="30" class="title">v5 All-Weather Quant K/Z (Kanal B OTE {params.get("pb_fib",0.65):g} Long + Kanal S SWAP Short · 1R=${params["risk_usd"]:g} · {fee_txt})</text>',
        f'<text x="24" y="48" class="sub">24s VWAP · +%1.6R Kısmi + Chandelier ATR · TSMOM Ayı Short ({params.get("short_rr",2.2):g}R) · 24s Vol ≥${params.get("min_vol_24h",300000)/1000:.0f}K · {mac_txt} · {datetime.now(TR):%d.%m.%Y %H:%M} TSİ</text>',
    ]

    cards = [
        ("Toplam Net (R / $)", f'{_fmt_r(st["net_total_r"])} ({_fmt_usd(st["net_total"])})', net_col),
        ("Kazanma Oranı", f'%{st["win_rate"]:g}' if (st["tp"] + st["sl"]) else "—", "#58a6ff"),
        ("TP / SL / BE", f'{st["tp"]} / {st["sl"]} / {st["be"]}', "#e6edf3"),
        ("Açık Pozisyon", f'{len(st["opened"])} ({_fmt_r(st["unrealized_r"])})', "#d29922"),
    ]
    cw = (W - 48 - 3 * 12) / 4
    for idx, (lbl, val, col) in enumerate(cards):
        cx = 24 + idx * (cw + 12)
        parts.append(f'<rect x="{cx:.1f}" y="60" width="{cw:.1f}" height="46" rx="8" fill="#161b22" stroke="#30363d"/>')
        parts.append(f'<text x="{cx + 12:.1f}" y="77" class="k-lbl">{html.escape(lbl)}</text>')
        parts.append(f'<text x="{cx + 12:.1f}" y="98" class="k-val" fill="{col}">{html.escape(val)}</text>')

    for k in range(5):
        v = y_min + (y_max - y_min) * k / 4
        y = sy(v)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W - pad_r}" y2="{y:.1f}" stroke="#21262d"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" class="ax">{_fmt_usd(v, signed=True)}</text>')

    y0 = sy(0.0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{W - pad_r}" y2="{y0:.1f}" stroke="#6e7681" stroke-dasharray="5,4"/>')

    if not closed:
        parts.append(f'<text x="{pad_l + pw / 2:.1f}" y="{pad_t + ph / 2 - 6:.1f}" text-anchor="middle" fill="#c9d1d9" font-size="14" font-weight="600">'
                     'Sıfırdan Başlatıldı — İlk Kapanan İşlem Bekleniyor</text>')
        parts.append(f'<text x="{pad_l + pw / 2:.1f}" y="{pad_t + ph / 2 + 16:.1f}" text-anchor="middle" fill="#8b949e" font-size="12">'
                     'Her işlemin kâr/zarar çubuğu ve toplam bakiye eğrisi burada otomatik oluşacak.</text>')
    else:
        coords = [(sx(i), sy(v), v, lbl, kind, pnl) for i, (v, lbl, kind, pnl) in enumerate(pts)]
        bar_w = max(4.0, min(22.0, (pw / max(len(coords), 1)) * 0.45))
        for i, (x, y, v, lbl, kind, pnl) in enumerate(coords):
            if i == 0:
                continue
            b_col = "#3fb950" if pnl > 0 else ("#58a6ff" if pnl == 0 else "#f85149")
            y_bar = sy(pnl)
            top_y = min(y0, y_bar)
            bh = max(2.0, abs(y_bar - y0))
            parts.append(f'<rect x="{x - bar_w / 2:.1f}" y="{top_y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{b_col}" fill-opacity="0.32"/>')

        line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, *_ in coords)
        parts.append(f'<polyline fill="none" stroke="{realized_col}" stroke-width="2.8" points="{line_pts}"/>')

        for i, (x, y, v, lbl, kind, pnl) in enumerate(coords):
            if i == 0:
                continue
            dot_col = "#3fb950" if pnl > 0 else ("#58a6ff" if pnl == 0 else "#f85149")
            r = 4.5 if len(coords) <= 35 else 3.0
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{dot_col}" stroke="#0d1117" stroke-width="1.3"/>')

        lx, ly, lv, _, _, _ = coords[-1]
        parts.append(f'<text x="{min(lx + 8, W - 8):.1f}" y="{ly - 8:.1f}" fill="{realized_col}" font-size="12" font-weight="700">'
                     f'{html.escape(_fmt_usd(lv))}</text>')

        step = max(1, (len(coords) - 1) // 5)
        shown = sorted(set([0, len(coords) - 1] + list(range(0, len(coords), step))))
        for idx in shown:
            x, _, _, lbl, _, _ = coords[idx]
            parts.append(f'<text x="{x:.1f}" y="{chart_H - 12}" text-anchor="middle" class="ax">{html.escape(lbl)}</text>')

    # Alt Panel: Bugün Açılan İşlemler Tablosu (Açılış | Giriş | Son Fiyat | R | $)
    parts.append(f'<rect x="24" y="{tbl_top}" width="{W - 48}" height="{tbl_h}" rx="8" fill="#161b22" stroke="#30363d"/>')
    parts.append(f'<text x="38" y="{tbl_top + 22}" fill="#f0f6fc" font-size="13" font-weight="700">'
                 f'Bugün Açılan İşlemler ({st["today"]}) — {len(st["today_trades"])} adet</text>')

    hdrs = [("Coin", "start"), ("Durum", "start"), ("Açılış", "start"),
            ("Giriş", "end"), ("TP Hedef", "end"), ("SL Stop", "end"),
            ("Son Fiyat", "end"), ("K/Z (R)", "end"), ("K/Z ($)", "end")]
    xs_h = [36, 122, 185, 325, 425, 525, 630, 740, 862]
    hy = tbl_top + 42
    for (h_txt, anc), xh in zip(hdrs, xs_h):
        parts.append(f'<text x="{xh}" y="{hy}" text-anchor="{anc}" class="th">{h_txt}</text>')
    parts.append(f'<line x1="36" y1="{hy + 7}" x2="{W - 36}" y2="{hy + 7}" stroke="#30363d"/>')

    if not today_rows:
        parts.append(f'<text x="{W / 2:.1f}" y="{hy + 26}" text-anchor="middle" fill="#8b949e" font-size="12">'
                     'Bugün henüz açılan işlem yok.</text>')
    else:
        for idx, t in enumerate(today_rows):
            ry = hy + 25 + idx * row_h
            u_usd, r_val = _trade_pnl(t, params["risk_usd"])
            stt = t["status"]
            ch = t.get("channel", "A")
            st_col = "#3fb950" if stt == "TP" else ("#f85149" if stt == "SL" else ("#58a6ff" if stt == "BE" else ("#a371f7" if stt == "PENDING" else "#d29922")))
            st_lbl = "TP" if stt == "TP" else ("SL" if stt == "SL" else ("BE" if stt == "BE" else ("BEKLER" if stt == "PENDING" else "AÇIK")))
            p_col = "#3fb950" if u_usd > 0 else ("#f85149" if u_usd < 0 else "#8b949e")
            last_p = t["exit_price"] if (stt not in ("OPEN", "PENDING") and t.get("exit_price") is not None) else t["last_price"]
            sl_show = t["entry_price"] if t.get("be_active") else t["sl_price"]
            sl_col = "#58a6ff" if t.get("be_active") else "#f85149"
            row_vals = [
                (f"#{t['id']} [{ch}] {t['coin']}", "start", "#f0f6fc", "700"),
                (st_lbl, "start", st_col, "700"),
                (t["opened_at"][11:], "start", "#8b949e", "400"),
                (f"{t['entry_price']:.6g}", "end", "#e6edf3", "400"),
                (f"{t['tp_price']:.6g}", "end", "#3fb950", "400"),
                (f"{sl_show:.6g}" + (" BE" if t.get("be_active") else ""), "end", sl_col, "400"),
                (f"{last_p:.6g}", "end", "#e6edf3", "400"),
                (_fmt_r(r_val), "end", p_col, "700"),
                (_fmt_usd(u_usd), "end", p_col, "700"),
            ]
            for (txt, anc, col, fw), xh in zip(row_vals, xs_h):
                parts.append(f'<text x="{xh}" y="{ry}" text-anchor="{anc}" fill="{col}" font-size="11.5" font-weight="{fw}">{html.escape(txt)}</text>')

    parts.append("</svg>")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


def render_report(md_path, trades, fake_items=None, blocked_info=None, params=None, macro_info=None, ml_info=None):
    params = params or sim_params()
    st_a = compute_stats(trades, default_risk=params["risk_usd"], channel="A")
    st_b = compute_stats(trades, default_risk=params["risk_usd"], channel="B")
    st_s = compute_stats(trades, default_risk=params["risk_usd"], channel="S")
    st_all = compute_stats(trades, default_risk=params["risk_usd"])
    closed_desc = list(reversed(st_all["closed"]))
    today_desc = list(reversed(st_all["today_trades"]))
    active_all = list(reversed(st_all["opened"] + st_all["pending"]))
    fake_items = list(reversed(fake_items or []))
    blocked_info = blocked_info or {}

    fee_md = f"Komisyon `%{params['fee_pct']:g}/yön`" if params.get("fee_pct", 0) > 0 else "Komisyon `0`"
    mac_md = (f"BTC Rejim: **`{macro_info['regime']}`** (`${macro_info['btc_price']:,.0f}` · "
              f"7g `{macro_info.get('btc_ret_7d', 0):+.1f}%` · TSMOM Short: `{'AKTİF' if macro_info.get('tsmom_bear') else 'BEKLEMEDE'}`)") if macro_info else "Makro `Aktif`"
    lines = [
        "# v5 All-Weather Quant Kâr / Zarar Raporu",
        "",
        f"> **Son Güncelleme:** {datetime.now(TR):%d.%m.%Y %H:%M} TSİ · "
        f"**Kurallar:** `1R = ${params['risk_usd']:g}` · {fee_md} · "
        f"**Kanal B (Boğa/Toparlanma Long):** `OTE Fib {params.get('pb_fib',0.65):g} + 24s VWAP + %50@{params.get('pb_partial_r',1.6):g}R + Chandelier ATR` · "
        f"**Kanal S (TSMOM Ayı Short):** `1H Donchian20 + 2.5xATR SL / {params.get('short_rr',2.2):g}R TP` · {mac_md}",
        "",
        "## 1 Bakışta Özet (All-Weather Portföy)",
        "",
        "| Kanal / Strateji | İşlem (Kapalı / Açık / Bekleyen) | Kazanç / Kayıp | Başarı | Gerçekleşen (R / $) | Açık (R / $) | **Net Toplam (R / $)** |",
        "|---|---:|---|---:|---:|---:|---:|",
    ]
    channels_to_show = [
        (f"🎯 **Kanal B** (OTE {params.get('pb_fib',0.65):g} + VWAP Long)", st_b),
        (f"📉 **Kanal S** (TSMOM 1H Donchian SWAP Short)", st_s),
        ("🌐 **TOPLAM PORTFÖY (B + S)**", st_all),
    ]
    if params.get("enable_market_a") or st_a["total"]:
        channels_to_show.insert(2, ("🚀 **Kanal A** (Momentum Anlık)", st_a))
    for label, s_ch in channels_to_show:
        extra_b = f" · {len(s_ch['pending'])} bekler / {len(s_ch['expired'])} iptal" if s_ch is st_b else ""
        lines.append(
            f"| {label} | {s_ch['total']} ({len(s_ch['closed'])} kap., {len(s_ch['opened'])} açık{extra_b}) | "
            f"{s_ch['tp']} Kazanç / {s_ch['sl']} Kayıp / {s_ch['be']} BE | **%{s_ch['win_rate']:g}** | "
            f"{_fmt_r(s_ch['realized_r'])} / **{_fmt_usd(s_ch['realized'])}** | "
            f"{_fmt_r(s_ch['unrealized_r'])} / {_fmt_usd(s_ch['unrealized'])} | "
            f"**{_fmt_r(s_ch['net_total_r'])} / {_fmt_usd(s_ch['net_total'])}** |"
        )
    lines += [
        "",
        "![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)",
        "",
        f"## Bugün Açılan & Bekleyen İşlemler ({st_all['today']})",
        "",
    ]

    if not today_desc:
        lines.append("_Bugün henüz açılan v5 Quant işlemi yok._")
    else:
        lines += [
            "| # | Kanal | Yön | Coin | Durum | Saat (TSİ) | Giriş / Limit | TP Hedef | SL Stop | Son / Çıkış | K/Z (R) | K/Z ($) |",
            "|---:|---|---|---|---|---|---|---|---|---|---:|---:|",
        ]
        for t in today_desc:
            u_usd, r_val = _trade_pnl(t, params["risk_usd"])
            stt = t["status"]
            ch = t.get("channel", "B")
            ch_lbl = "S · Short" if ch == "S" else ("A · Mom" if ch == "A" else f"B · OTE{params.get('pb_fib', 0.65):g}")
            side_lbl = "SHORT" if t.get("side") == "SHORT" else "LONG"
            badge = "🟢 TP" if stt in ("TP", "TRAIL_TP") and u_usd > 0 else ("🔴 SL" if stt == "SL" or u_usd < 0 else ("⏱️ Zaman" if stt == "TIME_EXIT" else ("🟣 Bekliyor" if stt == "PENDING" else "🟡 Açık")))
            last_p = t["exit_price"] if (stt not in ("OPEN", "PENDING") and t.get("exit_price") is not None) else t["last_price"]
            sl_now = t.get("cur_sl_price") or t["sl_price"]
            lines.append(
                f"| {t['id']} | {ch_lbl} | `{side_lbl}` | **{t['coin']}** | {badge} | {t['opened_at'][11:]} | "
                f"{t['entry_price']:.6g} | {t['tp_price']:.6g} | {sl_now:.6g} | {last_p:.6g} | "
                f"**{_fmt_r(r_val)}** | **{_fmt_usd(u_usd)}** |"
            )

    lines += ["", "## Günlük Kâr / Zarar Tablosu (Toplam Portföy)", ""]

    if not st_all["daily"]:
        lines.append("_Henüz kaydedilmiş v5 işlemi yok._")
    else:
        lines += [
            "| Tarih | Açılan | Kazanç | Kayıp | BE | Günlük Net (R) | Günlük Net ($) |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for day, row in st_all["daily"].items():
            lines.append(
                f"| {day} | {row['opened']} | {row['tp']} | {row['sl']} | {row['be']} | "
                f"{_fmt_r(row['pnl_r'])} | {_fmt_usd(row['pnl'])} |"
            )

    lines += ["", "## Açık & Bekleyen Pozisyonlar", ""]
    if not active_all:
        lines.append("_Şu anda açık veya bekleyen pozisyon yok._")
    else:
        lines += [
            "| # | Kanal | Durum | Coin | Saat (TSİ) | Pozisyon | SL% | Giriş / Limit | Güncel | K/Z (R) | K/Z ($) | TP | Stop (BE) |",
            "|---:|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for t in active_all:
            u_usd, r_val = _trade_pnl(t, params["risk_usd"])
            ch = t.get("channel", "B")
            ch_lbl = "S · Short" if ch == "S" else ("A · Mom" if ch == "A" else f"B · OTE{params.get('pb_fib', 0.65):g}")
            stt_lbl = "🟣 Bekliyor" if t["status"] == "PENDING" else ("🟢 Trail Açık" if t.get("partial_done") else "🟡 Açık")
            sl_now = t.get("cur_sl_price") or t["sl_price"]
            sl_txt = f"{sl_now:.6g} (Trail)" if t.get("partial_done") else f"{sl_now:.6g}"
            lines.append(
                f"| {t['id']} | {ch_lbl} | {stt_lbl} | **{t['coin']}** | {t['opened_at']} | ${t['size_usd']:,.0f} | %{t.get('sl_pct', 2):g} | "
                f"{t['entry_price']:.6g} | {t['last_price']:.6g} | {_fmt_r(r_val)} | {_fmt_usd(u_usd)} | {t['tp_price']:.6g} | {sl_txt} |"
            )

    lines += ["", "## Kapanan İşlemler (Son 100)", ""]
    if not closed_desc:
        lines.append("_Henüz kapanan işlem yok._")
    else:
        lines += [
            "| # | Kanal | Coin | Sonuç | Hacim | Açılış → Kapanış | Süre | Giriş → Çıkış | TP / SL | K/Z (R) | K/Z ($) |",
            "|---:|---|---|---|---:|---|---|---|---|---:|---:|",
        ]
        for t in closed_desc[:100]:
            u_usd, r_val = _trade_pnl(t, params["risk_usd"])
            ch = t.get("channel", "B")
            ch_lbl = "S · Short" if ch == "S" else ("A · Mom" if ch == "A" else f"B · OTE{params.get('pb_fib', 0.65):g}")
            badge = f"🟢 {t['status']}" if u_usd > 0 else ("🔵 BE" if u_usd == 0 else f"🔴 {t['status']}")
            dur = _fmt_dur((t["closed_ts"] or t["opened_ts"]) - t["opened_ts"])
            vx = f"{t.get('vol_med_x', 0):.1f}x"
            lines.append(
                f"| {t['id']} | {ch_lbl} | **{t['coin']}** | {badge} | {vx} | {t['opened_at'][5:]} → {t['closed_at'][5:]} | "
                f"{dur} | {t['entry_price']:.6g} → {t['exit_price']:.6g} | {t['tp_price']:.6g} / {t['sl_price']:.6g} | "
                f"{_fmt_r(r_val)} | **{_fmt_usd(u_usd)}** |"
            )

    # Fake Pump Takip Tablosu
    hakli = sum(1 for x in fake_items if "Haklı" in x.get("verdict", ""))
    kacan = sum(1 for x in fake_items if "Kaçan" in x.get("verdict", ""))
    lines += [
        "",
        f"## Fake Pump / Elenen Sinyaller (Son 50) — Haklı: {hakli} · Kaçan: {kacan}",
        "",
    ]
    if not fake_items:
        lines.append("_Henüz fake pump filtresine takılan aday yok._")
    else:
        lines += [
            "| # | Coin | Tarih (TSİ) | Sebep | Medyan x | Sinyal → Güncel | Değişim | Min/Max | Durum |",
            "|---:|---|---|---|---:|---|---:|---:|---|",
        ]
        for f_it in fake_items[:50]:
            reasons = ", ".join(f_it.get("reasons", []))
            lines.append(
                f"| {f_it['id']} | **{f_it['coin']}** | {f_it['detected_at'][5:]} | {reasons} | "
                f"{f_it.get('vol_med_x', 0):.1f}x | {f_it['signal_price']:.6g} → {f_it['last_price']:.6g} | "
                f"{f_it.get('change_pct', 0):+.1f}% | {f_it.get('min_pct', 0):+.1f}% / {f_it.get('max_pct', 0):+.1f}% | "
                f"{f_it.get('verdict', '')} |"
            )

    # Engellenen / Delist Riski Taşıyan Coinler
    lines += ["", "## Delist / Kötü Haber Nedeniyle Engellenen Coinler", ""]
    if not blocked_info:
        lines.append("_Listede şu an engellenen coin yok._")
    else:
        for sym, why in sorted(blocked_info.items()):
            lines.append(f"- **{sym.replace('-USDT', '')}**: {why}")

    lines += [
        "",
        "---",
        "Ham veri: [`data/sim_trades.json`](data/sim_trades.json) · [`data/sim_trades.csv`](data/sim_trades.csv) · "
        "[`data/fake_pumps.json`](data/fake_pumps.json) | "
        "Arşiv & Analiz: [v4 Arşivi](archive/v4_2026-12-15/RAPOR.md) · [v3 Arşivi](archive/v3_2026-12-14/RAPOR.md) · "
        "[v2 Arşivi](archive/v2_2026-12-14/RAPOR.md) · [Mayıs-Temmuz 2026 60g Benchmark](benchmarks/v5_may_jul_2026_benchmark.md)",
        "",
    ]
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def today_realized_r(trades, now_ms=None, default_risk=20.0, channel="A"):
    now_dt = datetime.fromtimestamp(now_ms / 1000, TR) if now_ms else datetime.now(TR)
    today = now_dt.strftime("%Y-%m-%d")
    total_r = 0.0
    for t in trades:
        if channel is not None and t.get("channel", "A") != channel:
            continue
        if t["status"] in CLOSED_STATUSES and (t.get("closed_at") or "").startswith(today):
            total_r += _trade_pnl(t, default_risk)[1]
    return round(total_r, 2)


def export_dashboard_json(json_path, trades, fake_items=None, blocked_info=None, params=None, safety_info=None, macro_info=None, ml_info=None):
    """GitHub Pages canlı web paneli için docs/data.json üretir."""
    params = params or sim_params()
    st_a = compute_stats(trades, default_risk=params["risk_usd"], channel="A")
    st_b = compute_stats(trades, default_risk=params["risk_usd"], channel="B")
    st_s = compute_stats(trades, default_risk=params["risk_usd"], channel="S")
    st_all = compute_stats(trades, default_risk=params["risk_usd"])
    os.makedirs(os.path.dirname(json_path), exist_ok=True)

    curve = _build_curve(st_a["closed"], params["risk_usd"])
    curve_b = _build_curve(st_b["closed"], params["risk_usd"])
    curve_s = _build_curve(st_s["closed"], params["risk_usd"])
    curve_all = _build_curve(st_all["closed"], params["risk_usd"])

    def norm_trade(t):
        u_usd, r_val = _trade_pnl(t, params["risk_usd"])
        stt = t["status"]
        last_p = t["exit_price"] if (stt not in ("OPEN", "PENDING") and t.get("exit_price") is not None) else t["last_price"]
        return {
            **t,
            "channel": t.get("channel", "B"),
            "side": t.get("side", "LONG"),
            "last_or_exit": last_p,
            "calc_usd": u_usd,
            "calc_r": r_val,
        }

    payload = {
        "updated_at": datetime.now(TR).strftime("%d.%m.%Y %H:%M TSİ"),
        "today": st_all["today"],
        "primary_channel": "ALL",
        "rules": params,
        "macro": macro_info or {},
        "ml": ml_info or {},
        "safety": safety_info or {},
        "summary": _summary_dict(st_a),
        "summary_b": _summary_dict(st_b),
        "summary_s": _summary_dict(st_s),
        "summary_all": _summary_dict(st_all),
        "equity_curve": curve,
        "equity_curve_b": curve_b,
        "equity_curve_s": curve_s,
        "equity_curve_all": curve_all,
        "today_trades": [norm_trade(t) for t in reversed(st_all["today_trades"])],
        "daily": [{"date": d, **row} for d, row in st_all["daily"].items()],
        "trades": [norm_trade(t) for t in reversed(trades)],
        "fake_pumps": list(reversed((fake_items or [])[-100:])),
        "blocked": [{"coin": k.replace("-USDT", ""), "reason": v} for k, v in sorted((blocked_info or {}).items())],
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
