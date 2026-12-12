#!/usr/bin/env python3
"""
Kağıt (simülasyon) işlem takipçisi ve rapor üreticisi.
------------------------------------------------------
Her pump alarmında o anki fiyattan sabit tutarda (varsayılan $1,000) pozisyon açar;
sonraki 1 dakikalık mumlarda +%10 hedefe (TP) veya -%2 stopa (SL) ulaşınca kapatır.
Verileri data/sim_trades.json + .csv olarak saklar, data/equity_curve.svg grafiğini
ve RAPOR.md dosyasını üretir.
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


def sim_params():
    return {
        "usd": env_num("SIM_TRADE_USD", 1000.0),
        "tp_pct": env_num("SIM_TP_PCT", 10.0),
        "sl_pct": env_num("SIM_SL_PCT", 2.0),
        "fee_pct": env_num("SIM_FEE_PCT", 0.0),  # tek yön komisyon % (0 = komisyonsuz)
    }


def _fmt_dt(ts_ms):
    return datetime.fromtimestamp(ts_ms / 1000, TR).strftime("%Y-%m-%d %H:%M")


def _fmt_day(ts_ms):
    return datetime.fromtimestamp(ts_ms / 1000, TR).strftime("%Y-%m-%d")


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
        "id", "coin", "sym", "category", "status",
        "opened_at", "closed_at", "size_usd",
        "entry_price", "tp_price", "sl_price", "exit_price", "last_price",
        "pnl_usd", "pnl_pct", "unrealized_pnl_usd", "max_price", "min_price",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for t in trades:
            w.writerow(t)


def open_trade(store, alert, now_ms, opened_candle_ts, params=None):
    """Aynı coin için açık pozisyon yoksa yeni simülasyon işlemi açar."""
    params = params or sim_params()
    sym = alert["sym"]
    if any(t["sym"] == sym and t["status"] == "OPEN" for t in store["trades"]):
        return None
    entry = float(alert["last"])
    if entry <= 0:
        return None
    tid = store["next_id"]
    store["next_id"] += 1
    trade = {
        "id": tid,
        "sym": sym,
        "coin": sym.replace("-USDT", ""),
        "category": alert.get("cat", ""),
        "status": "OPEN",
        "opened_ts": int(now_ms),
        "opened_at": _fmt_dt(now_ms),
        "opened_candle_ts": int(opened_candle_ts),
        "last_checked_candle_ts": int(opened_candle_ts),
        "closed_ts": None,
        "closed_at": "",
        "size_usd": params["usd"],
        "entry_price": entry,
        "tp_price": entry * (1 + params["tp_pct"] / 100.0),
        "sl_price": entry * (1 - params["sl_pct"] / 100.0),
        "fee_pct": params["fee_pct"],
        "exit_price": None,
        "last_price": entry,
        "max_price": entry,
        "min_price": entry,
        "pnl_usd": 0.0,
        "pnl_pct": 0.0,
        "unrealized_pnl_usd": 0.0,
        "alert_rise_pct": round(float(alert.get("pct", 0.0)), 2),
    }
    store["trades"].append(trade)
    return trade


def _calc_pnl(size_usd, entry, exit_price, fee_pct):
    raw_ratio = exit_price / entry
    # Giriş ve çıkışta komisyon (varsayılan %0)
    net_ratio = raw_ratio * (1 - fee_pct / 100.0) * (1 - fee_pct / 100.0)
    pnl_pct = (net_ratio - 1.0) * 100.0
    pnl_usd = size_usd * (net_ratio - 1.0)
    return round(pnl_usd, 2), round(pnl_pct, 2)


def update_open_trades(store, candles_by_sym):
    """Açık işlemleri 1m mumlarla günceller; TP veya SL vurduysa kapatır.
    Kapanan işlemlerin listesini döner.
    """
    closed_now = []
    for t in store["trades"]:
        if t["status"] != "OPEN":
            continue
        candles = candles_by_sym.get(t["sym"])
        if not candles:
            continue
        last_chk = t.get("last_checked_candle_ts", t["opened_candle_ts"])
        hit = None
        for ts, high, low, close in candles:
            if ts <= last_chk:
                continue
            t["max_price"] = max(t.get("max_price", t["entry_price"]), high)
            t["min_price"] = min(t.get("min_price", t["entry_price"]), low)
            # Aynı 1m mumda ikisi de değdiyse muhafazakar olarak önce SL kabul edilir
            if low <= t["sl_price"]:
                hit = ("SL", t["sl_price"], ts + 60000)
                break
            if high >= t["tp_price"]:
                hit = ("TP", t["tp_price"], ts + 60000)
                break
        if hit:
            status, exit_p, close_ts = hit
            pnl_usd, pnl_pct = _calc_pnl(t["size_usd"], t["entry_price"], exit_p, t.get("fee_pct", 0.0))
            t["status"] = status
            t["exit_price"] = exit_p
            t["last_price"] = exit_p
            t["closed_ts"] = int(close_ts)
            t["closed_at"] = _fmt_dt(close_ts)
            t["pnl_usd"] = pnl_usd
            t["pnl_pct"] = pnl_pct
            t["unrealized_pnl_usd"] = 0.0
            closed_now.append(t)
        else:
            last_p = candles[-1][3]
            t["last_price"] = last_p
            u_usd, _ = _calc_pnl(t["size_usd"], t["entry_price"], last_p, t.get("fee_pct", 0.0))
            t["unrealized_pnl_usd"] = u_usd
            # Son kapanmış 1m muma kadar işaretle (henüz kapanmamış son mum bir sonraki taramada tekrar kontrol edilir)
            if len(candles) >= 2 and candles[-2][0] > last_chk:
                t["last_checked_candle_ts"] = int(candles[-2][0])
    return closed_now


def compute_stats(trades, now_ms=None):
    closed = sorted([t for t in trades if t["status"] in ("TP", "SL")],
                    key=lambda x: x.get("closed_ts") or 0)
    opened = [t for t in trades if t["status"] == "OPEN"]
    tp_n = sum(1 for t in closed if t["status"] == "TP")
    sl_n = sum(1 for t in closed if t["status"] == "SL")
    realized = round(sum(t["pnl_usd"] for t in closed), 2)
    unrealized = round(sum(t.get("unrealized_pnl_usd", 0.0) for t in opened), 2)
    win_rate = round((tp_n / len(closed) * 100.0), 1) if closed else 0.0

    # Günlük dağılım
    daily = defaultdict(lambda: {"opened": 0, "tp": 0, "sl": 0, "pnl": 0.0})
    for t in trades:
        daily[t["opened_at"][:10]]["opened"] += 1
    for t in closed:
        d = t["closed_at"][:10]
        if t["status"] == "TP":
            daily[d]["tp"] += 1
        else:
            daily[d]["sl"] += 1
        daily[d]["pnl"] = round(daily[d]["pnl"] + t["pnl_usd"], 2)

    # Dün ve son 24 saat özeti
    now_dt = datetime.fromtimestamp(now_ms / 1000, TR) if now_ms else datetime.now(TR)
    yday = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    today = now_dt.strftime("%Y-%m-%d")
    cutoff_24h = (now_dt.timestamp() - 86400) * 1000
    closed_24h = [t for t in closed if (t.get("closed_ts") or 0) >= cutoff_24h]
    opened_24h = [t for t in trades if (t.get("opened_ts") or 0) >= cutoff_24h]

    return {
        "total": len(trades),
        "closed": closed,
        "opened": opened,
        "tp": tp_n,
        "sl": sl_n,
        "win_rate": win_rate,
        "realized": realized,
        "unrealized": unrealized,
        "net_total": round(realized + unrealized, 2),
        "daily": dict(sorted(daily.items(), reverse=True)),
        "today": today,
        "yesterday": yday,
        "opened_24h": len(opened_24h),
        "tp_24h": sum(1 for t in closed_24h if t["status"] == "TP"),
        "sl_24h": sum(1 for t in closed_24h if t["status"] == "SL"),
        "pnl_24h": round(sum(t["pnl_usd"] for t in closed_24h), 2),
    }


def render_svg(svg_path, trades, params=None):
    params = params or sim_params()
    st = compute_stats(trades)
    closed = st["closed"]
    os.makedirs(os.path.dirname(svg_path), exist_ok=True)

    W, H = 920, 400
    pad_l, pad_r, pad_t, pad_b = 76, 36, 118, 52
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b

    # Kümülatif bakiye serisi: (0, 0) ile başlar
    pts = [(0.0, "Başlangıç", "START")]
    cum = 0.0
    for t in closed:
        cum = round(cum + t["pnl_usd"], 2)
        pts.append((cum, t["closed_at"][5:], t["status"]))

    vals = [p[0] for p in pts]
    lo_v = min(min(vals), 0.0)
    hi_v = max(max(vals), 0.0)
    if hi_v - lo_v < 50:
        hi_v += 50
        lo_v -= 50
    margin = (hi_v - lo_v) * 0.14
    y_min, y_max = lo_v - margin, hi_v + margin

    def sx(i):
        if len(pts) <= 1:
            return pad_l + pw / 2
        return pad_l + (i / (len(pts) - 1)) * pw

    def sy(v):
        return pad_t + ph - ((v - y_min) / (y_max - y_min)) * ph

    realized_col = "#3fb950" if st["realized"] >= 0 else "#f85149"
    net_col = "#3fb950" if st["net_total"] >= 0 else "#f85149"

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
        '<defs><style>',
        'text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;}',
        '.title{fill:#f0f6fc;font-size:17px;font-weight:700}',
        '.sub{fill:#8b949e;font-size:12px}',
        '.k-lbl{fill:#8b949e;font-size:11px}',
        '.k-val{font-size:17px;font-weight:700}',
        '.ax{fill:#8b949e;font-size:11px}',
        '</style></defs>',
        f'<rect width="{W}" height="{H}" rx="12" fill="#0d1117" stroke="#30363d"/>',
        f'<text x="24" y="32" class="title">Simülasyon Kâr/Zarar Grafiği (${params["usd"]:,.0f} / İşlem)</text>',
        f'<text x="24" y="50" class="sub">Kural: Alert fiyatından giriş · TP +%{params["tp_pct"]:g} · SL -%{params["sl_pct"]:g} · Son güncelleme: {datetime.now(TR):%d.%m.%Y %H:%M} TSİ</text>',
    ]

    # Üst KPI kartları
    cards = [
        ("Gerçekleşen K/Z", _fmt_usd(st["realized"]), realized_col),
        ("Açık K/Z", _fmt_usd(st["unrealized"]), "#3fb950" if st["unrealized"] >= 0 else "#f85149"),
        ("Toplam Net", _fmt_usd(st["net_total"]), net_col),
        ("TP / SL (Başarı)", f'{st["tp"]} / {st["sl"]} (%{st["win_rate"]:g})', "#58a6ff"),
        ("Açık Pozisyon", f'{len(st["opened"])} adet', "#d29922"),
    ]
    cw = (W - 48 - 4 * 10) / 5
    for idx, (lbl, val, col) in enumerate(cards):
        cx = 24 + idx * (cw + 10)
        parts.append(f'<rect x="{cx:.1f}" y="62" width="{cw:.1f}" height="44" rx="8" fill="#161b22" stroke="#30363d"/>')
        parts.append(f'<text x="{cx + 10:.1f}" y="78" class="k-lbl">{html.escape(lbl)}</text>')
        parts.append(f'<text x="{cx + 10:.1f}" y="98" class="k-val" fill="{col}">{html.escape(val)}</text>')

    # Yatay ızgara ve 0 çizgisi
    for k in range(5):
        v = y_min + (y_max - y_min) * k / 4
        y = sy(v)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W - pad_r}" y2="{y:.1f}" stroke="#21262d"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" class="ax">{_fmt_usd(v, signed=True)}</text>')

    y0 = sy(0.0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{W - pad_r}" y2="{y0:.1f}" stroke="#484f58" stroke-dasharray="5,4"/>')

    if not closed:
        parts.append(f'<text x="{pad_l + pw / 2:.1f}" y="{pad_t + ph / 2:.1f}" text-anchor="middle" fill="#8b949e" font-size="14">'
                     'Henüz TP veya SL ile kapanan işlem yok — kapanan işlemler burada çizilecek.</text>')
    else:
        coords = [(sx(i), sy(v), v, lbl, kind) for i, (v, lbl, kind) in enumerate(pts)]
        line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, *_ in coords)
        area_pts = f"{coords[0][0]:.1f},{y0:.1f} {line_pts} {coords[-1][0]:.1f},{y0:.1f}"
        parts.append(f'<polygon points="{area_pts}" fill="{realized_col}" fill-opacity="0.12"/>')
        parts.append(f'<polyline fill="none" stroke="{realized_col}" stroke-width="2.5" points="{line_pts}"/>')

        for i, (x, y, v, lbl, kind) in enumerate(coords):
            if i == 0:
                continue
            dot_col = "#3fb950" if kind == "TP" else "#f85149"
            r = 4.5 if len(coords) <= 40 else 3.0
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{dot_col}" stroke="#0d1117" stroke-width="1.2"/>')

        # Son değer etiketi
        lx, ly, lv, _, _ = coords[-1]
        parts.append(f'<text x="{min(lx + 6, W - 8):.1f}" y="{ly - 8:.1f}" fill="{realized_col}" font-size="12" font-weight="700">'
                     f'{html.escape(_fmt_usd(lv))}</text>')

        # X ekseni etiketleri (en fazla 6)
        step = max(1, (len(coords) - 1) // 5)
        shown = sorted(set([0, len(coords) - 1] + list(range(0, len(coords), step))))
        for idx in shown:
            x, _, _, lbl, _ = coords[idx]
            parts.append(f'<text x="{x:.1f}" y="{H - 18}" text-anchor="middle" class="ax">{html.escape(lbl)}</text>')

    parts.append("</svg>")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


def render_report(md_path, trades, params=None):
    params = params or sim_params()
    st = compute_stats(trades)
    closed_desc = list(reversed(st["closed"]))

    lines = [
        "# Simülasyon Kâr / Zarar Raporu",
        "",
        f"> **Son Güncelleme:** {datetime.now(TR):%d.%m.%Y %H:%M} TSİ · "
        f"**Strateji:** Her alarmda `${params['usd']:,.0f}` giriş · "
        f"Kar Al (`TP`): `+{params['tp_pct']:g}%` · Stop (`SL`): `-{params['sl_pct']:g}%`",
        "",
        "![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)",
        "",
        "## Genel Özet",
        "",
        "| Metrik | Değer |",
        "|---|---|",
        f"| Toplam İşlem | {st['total']} ({len(st['closed'])} kapalı, {len(st['opened'])} açık) |",
        f"| Kar Al (`TP`) / Stop (`SL`) | {st['tp']} TP / {st['sl']} SL (**%{st['win_rate']:g}** başarı) |",
        f"| Gerçekleşen Kâr / Zarar | **{_fmt_usd(st['realized'])}** |",
        f"| Açık Pozisyon Anlık K/Z | {_fmt_usd(st['unrealized'])} |",
        f"| **Toplam Net Kâr / Zarar** | **{_fmt_usd(st['net_total'])}** |",
        "",
        "## Günlük Kâr / Zarar Özeti",
        "",
    ]

    if not st["daily"]:
        lines.append("_Henüz kaydedilmiş işlem yok._")
    else:
        lines += [
            "| Tarih | Açılan | TP | SL | Günlük Net ($) |",
            "|---|---:|---:|---:|---:|",
        ]
        for day, row in st["daily"].items():
            lines.append(f"| {day} | {row['opened']} | {row['tp']} | {row['sl']} | {_fmt_usd(row['pnl'])} |")

    lines += ["", "## Açık Pozisyonlar", ""]
    if not st["opened"]:
        lines.append("_Şu anda açık pozisyon yok._")
    else:
        lines += [
            "| # | Coin | Açılış (TSİ) | Giriş | Güncel | Anlık K/Z | TP Hedefi | Stop Seviyesi |",
            "|---:|---|---|---:|---:|---:|---:|---:|",
        ]
        for t in reversed(st["opened"]):
            u = t.get("unrealized_pnl_usd", 0.0)
            lines.append(
                f"| {t['id']} | **{t['coin']}** | {t['opened_at']} | {t['entry_price']:.6g} | "
                f"{t['last_price']:.6g} | {_fmt_usd(u)} | {t['tp_price']:.6g} | {t['sl_price']:.6g} |"
            )

    lines += ["", "## Kapanan İşlemler (Son 100)", ""]
    if not closed_desc:
        lines.append("_Henüz kapanan işlem yok._")
    else:
        lines += [
            "| # | Coin | Sonuç | Açılış → Kapanış | Süre | Giriş → Çıkış | K/Z ($) |",
            "|---:|---|---|---|---|---|---:|",
        ]
        for t in closed_desc[:100]:
            badge = "🟢 TP" if t["status"] == "TP" else "🔴 SL"
            dur = _fmt_dur((t["closed_ts"] or t["opened_ts"]) - t["opened_ts"])
            lines.append(
                f"| {t['id']} | **{t['coin']}** | {badge} | {t['opened_at'][5:]} → {t['closed_at'][5:]} | "
                f"{dur} | {t['entry_price']:.6g} → {t['exit_price']:.6g} | **{_fmt_usd(t['pnl_usd'])}** |"
            )

    lines += [
        "",
        "---",
        "Ham veri: [`data/sim_trades.json`](data/sim_trades.json) · [`data/sim_trades.csv`](data/sim_trades.csv) · "
        "Not: Aynı coinde açık pozisyon varken yeni bir alarm gelirse üst üste ikinci pozisyon açılmaz; "
        "aynı 1 dakikalık mum içinde hem TP hem SL seviyesine değerse muhafazakar olarak SL önce sayılır.",
        "",
    ]
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
