#!/usr/bin/env python3
"""
OKX Pump Alarmı & Simülasyon Takipçisi — GitHub Actions sürümü
-----------------------------------------------------------------
coins.txt listesindeki coinlerin 1 dakikalık mumlarını OKX'ten çeker. Herhangi bir
15 dakikalık pencerede fiyat, pencerenin en düşük seviyesinden %5'ten fazla
yükseldiyse Telegram bildirimi gönderir ve $1,000 simülasyon pozisyonu açar
(+%10 Kar Al / -%2 Stop Loss). Sabah raporunu Telegram'a atar, verileri ve
SVG grafiği GitHub deposuna kaydeder.
"""
import json
import os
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
TRADES_CSV = os.path.join(os.path.dirname(TRADES_JSON), "sim_trades.csv")
EQUITY_SVG = os.path.join(os.path.dirname(TRADES_JSON), "equity_curve.svg")
REPORT_MD = os.environ.get("REPORT_FILE", os.path.join(BASE, "RAPOR.md"))
OKX = "https://www.okx.com"


def env_num(name, default, cast=float):
    v = os.environ.get(name)
    try:
        return cast(v) if v not in (None, "") else default
    except ValueError:
        return default


THRESHOLD = env_num("THRESHOLD_PCT", 5.0)
WINDOW = env_num("WINDOW_MINUTES", 15, int)
COOLDOWN = env_num("COOLDOWN_MINUTES", 60, int)
HEARTBEAT_HOUR = env_num("HEARTBEAT_HOUR", 9, int)   # -1 = kapalı
MAX_LOOKBACK = 60          # zincir koparsa en fazla 60 dk geriye bakar
WARN_EVERY = 3 * 3600      # OKX hata uyarısı en sık 3 saatte bir
TR = timezone(timedelta(hours=3))


def log(m):
    print(f"[{datetime.now(TR):%Y-%m-%d %H:%M:%S}] {m}", flush=True)


# ---------------- OKX ----------------
def get_json(url, timeout=15, retries=3):
    last_err = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pump-alert/2.1"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            if d.get("code") == "50011":  # rate limit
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


def fetch_candles(sym, limit):
    """1m mumlar, eskiden yeniye: [(ts_ms, high, low, close), ...]"""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=1m&limit={limit}")
    if d.get("code") not in ("0", None):
        raise RuntimeError(f"OKX {d.get('code')}: {d.get('msg')}")
    out = [(int(r[0]), float(r[2]), float(r[3]), float(r[4])) for r in d.get("data") or []]
    out.reverse()
    return out


def max_rise(candles, window, check_from_ms):
    """check_from_ms sonrasında biten her pencere için dipten sonraki tepeye yükseliş."""
    best = None
    for i, (ts, _h, _l, _c) in enumerate(candles):
        if ts < check_from_ms:
            continue
        win = candles[max(0, i - window + 1): i + 1]
        lo_idx = min(range(len(win)), key=lambda k: win[k][2])
        lo = win[lo_idx][2]
        if lo <= 0:
            continue
        peak = max(c[3] for c in win[lo_idx:])   # dipten SONRA görülen en yüksek kapanış
        pct = (peak / lo - 1) * 100
        if best is None or pct > best[0]:
            best = (pct, lo, peak, ts)
    return best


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
def write_reports(trades_store):
    params = pt.sim_params()
    pt.save_trades(TRADES_JSON, trades_store)
    pt.export_csv(TRADES_CSV, trades_store["trades"])
    pt.render_svg(EQUITY_SVG, trades_store["trades"], params)
    pt.render_report(REPORT_MD, trades_store["trades"], params)


def sync_github_reports(reason="update"):
    """GitHub Actions içinde çalışıyorsa rapor dosyalarındaki değişiklikleri repoya işler."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        files = [TRADES_JSON, TRADES_CSV, EQUITY_SVG, REPORT_MD]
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


def notify(alerts, opened_by_sym):
    alerts.sort(key=lambda a: -a["pct"])
    now = datetime.now(TR).strftime("%H:%M")
    lines = [f"🚀 <b>PUMP ALARMI</b> ({now}) — {WINDOW} dk'da >%{THRESHOLD:g}\n"]
    for a in alerts:
        c = a["sym"].replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX%3A{c}USDT"
        t = datetime.fromtimestamp(a["ts"] / 1000, TR).strftime("%H:%M")
        lines.append(f"<b>{c}</b>  +{a['pct']:.2f}%  ({a['lo']:.6g} → {a['peak']:.6g}, {t})\n"
                     f"   şimdi: {a['last']:.6g} · {a['cat']} · <a href=\"{tv}\">grafik</a>")
        tr = opened_by_sym.get(a["sym"])
        if tr:
            lines.append(f"   💰 Sim: ${tr['size_usd']:,.0f} giriş · TP {tr['tp_price']:.6g} · SL {tr['sl_price']:.6g}")
    send_telegram("\n".join(lines))


# ---------------- Tarama ----------------
def scan(syms, st, trades_store):
    """Tek tarama. (okunan_coin, hata_listesi, islem_degisti_mi) döner."""
    now_ms = int(time.time() * 1000)
    since_last = (now_ms - st["last_run"]) / 60000 if st["last_run"] else 5
    lookback = int(min(max(since_last + 1, 6), MAX_LOOKBACK))
    check_from = now_ms - lookback * 60000
    base_limit = min(lookback + WINDOW + 1, 100)

    open_gaps = {}
    for t in trades_store["trades"]:
        if t["status"] == "OPEN":
            gap_m = int((now_ms - t.get("last_checked_candle_ts", t["opened_candle_ts"])) / 60000) + 5
            open_gaps[t["sym"]] = max(open_gaps.get(t["sym"], 0), min(max(gap_m, base_limit), 100))

    fetch_list = list(dict.fromkeys(list(syms.keys()) + list(open_gaps.keys())))

    def work(sym):
        lim = open_gaps.get(sym, base_limit)
        try:
            c = fetch_candles(sym, lim)
            rise = max_rise(c, WINDOW, check_from) if (sym in syms and len(c) >= 2) else None
            return ("OK", sym, rise, c)
        except Exception as e:
            return ("ERR", sym, str(e), [])

    ok, errors, candles_by_sym = [], [], {}
    with ThreadPoolExecutor(max_workers=6) as ex:   # OKX limiti: 40 istek / 2 sn
        for kind, sym, res, c in ex.map(work, fetch_list):
            if kind == "ERR":
                errors.append((sym, res))
            else:
                candles_by_sym[sym] = c
                if sym in syms:
                    ok.append((sym, res, c[-1][3] if c else 0, c[-1][0] if c else now_ms))

    # 1) Önce açık simülasyon işlemlerini 1m mumlarla kontrol et
    closed_now = pt.update_open_trades(trades_store, candles_by_sym)
    for t in closed_now:
        log(f"SIM KAPANDI ({t['status']}): {t['sym']} {t['entry_price']:.6g} -> {t['exit_price']:.6g} ({pt._fmt_usd(t['pnl_usd'])})")

    # 2) Yeni alarmları ve yeni simülasyon girişlerini değerlendir
    alerts, opened_by_sym = [], {}
    for sym, res, last, last_cts in ok:
        if not res or res[0] < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue
        pct, lo, peak, ts = res
        alert = dict(sym=sym, cat=syms[sym], pct=pct, lo=lo, peak=peak, ts=ts, last=last)
        alerts.append(alert)
        st["last_alert"][sym] = now_ms / 1000
        tr = pt.open_trade(trades_store, alert, now_ms, last_cts)
        if tr:
            opened_by_sym[sym] = tr
            log(f"SIM AÇILDI: #{tr['id']} {sym} @ {tr['entry_price']:.6g} (TP {tr['tp_price']:.6g} / SL {tr['sl_price']:.6g})")

    top = sorted((r for r in ok if r[1]), key=lambda r: -r[1][0])[:5]
    log(f"Tarandı {len(ok)}/{len(syms)} (geriye {lookback} dk) | en yüksek: "
        + ", ".join(f"{s.replace('-USDT', '')} {r[0]:.2f}%" for s, r, _, _ in top))
    if errors:
        log(f"{len(errors)} hata, örn: {errors[0][0]} -> {errors[0][1]}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}%" for a in alerts))
        notify(alerts, opened_by_sym)

    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["hb_scans"] += 1
    st["hb_alerts"] += len(alerts)
    if len(ok) > 0:
        st["last_run"] = now_ms
    changed = bool(closed_now or opened_by_sym)
    return len(ok), errors, changed


def heartbeat(st, n_syms, trades_store):
    """Her gün HEARTBEAT_HOUR'da sabah K/Z + sistem özeti gönderir."""
    if HEARTBEAT_HOUR < 0:
        return False
    now = datetime.now(TR)
    today = now.strftime("%Y-%m-%d")
    if not st["hb_date"]:
        # İlk kurulum sabah saatinden önceyse bugün 09:00'da rapor gelsin
        st["hb_date"] = (now - timedelta(days=1)).strftime("%Y-%m-%d") if now.hour < HEARTBEAT_HOUR else today
        return False
    if now.hour >= HEARTBEAT_HOUR and st["hb_date"] != today:
        s = pt.compute_stats(trades_store["trades"])
        params = pt.sim_params()
        repo = os.environ.get("GITHUB_REPOSITORY", "ahmetbaysal/pump-alarm")
        rapor_url = f"https://github.com/{repo}/blob/main/RAPOR.md"
        msg = (
            f"☀️ <b>Günlük Pump &amp; K/Z Raporu</b> ({now:%d.%m %H:%M})\n"
            f"Tarama: {st['hb_scans']} · Alarm: {st['hb_alerts']} · {n_syms} coin takipte\n\n"
            f"📊 <b>Simülasyon</b> (${params['usd']:,.0f}/işlem · TP +%{params['tp_pct']:g} · SL -%{params['sl_pct']:g})\n"
            f"• Son 24s: {s['opened_24h']} giriş · {s['tp_24h']} TP / {s['sl_24h']} SL · <b>{pt._fmt_usd(s['pnl_24h'])}</b>\n"
            f"• Genel: {len(s['closed'])} kapalı ({s['tp']} TP / {s['sl']} SL · %{s['win_rate']:g})\n"
            f"• Açık: {len(s['opened'])} adet (Anlık: {pt._fmt_usd(s['unrealized'])})\n"
            f"• Gerçekleşen K/Z: <b>{pt._fmt_usd(s['realized'])}</b>\n"
            f"• Toplam Net (Açık Dahil): <b>{pt._fmt_usd(s['net_total'])}</b>\n\n"
            f"📈 <a href=\"{rapor_url}\">Grafik ve detaylı tablo (GitHub)</a>"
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
    gap = (time.time() * 1000 - st["last_run"]) / 60000 if st["last_run"] else None
    log(f"Döngü başladı: {len(syms)} coin, {minutes} dk boyunca her {every} sn | "
        f"eşik %{THRESHOLD:g}/{WINDOW}dk | sim: {len(trades_store['trades'])} kayıt | "
        f"önceki taramadan beri: {'ilk çalışma' if gap is None else f'{gap:.0f} dk'}")
    deadline = time.time() + minutes * 60
    first = True
    while True:
        t0 = time.time()
        try:
            syms = load_symbols()
            n_ok, errors, changed = scan(syms, st, trades_store)
            if first and (gap is None or gap > 20):
                send_telegram(f"🟢 Pump alarmı aktif — {n_ok}/{len(syms)} coin OKX'ten okunuyor, "
                              f"her {every // 60} dk'da tarama (eşik %{THRESHOLD:g} / {WINDOW} dk).")
            warn_if_failing(st, n_ok, len(syms), errors)
            hb_sent = heartbeat(st, len(syms), trades_store)
            save_state(st)
            if changed or hb_sent or not os.path.exists(REPORT_MD):
                write_reports(trades_store)
                sync_github_reports("sabah raporu" if hb_sent else "islem guncellemesi")
        except Exception as e:
            log(f"Tarama hatası: {e}")
        first = False
        nxt = t0 + every
        if nxt + 30 > deadline:
            break
        time.sleep(max(0, nxt - time.time()))
    save_state(st)
    write_reports(trades_store)
    sync_github_reports("dongu sonu ozeti")
    log("Döngü süresi doldu, devir yapılıyor.")


def check():
    """Preflight: OKX erişilebilir mi? (3 deneme, ~1 dk)"""
    last_err = "bilinmeyen hata"
    for i in range(3):
        try:
            c = fetch_candles("BTC-USDT", 2)
            log(f"OKX erişimi OK — BTC-USDT son fiyat {c[-1][3]}")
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
        ok = send_telegram("✅ Pump alarmı (GitHub) test mesajı — bağlantı çalışıyor.")
        sys.exit(0 if ok else 1)
    if "--check" in a:
        sys.exit(check())
    if "--report" in a:
        trades_store = pt.load_trades(TRADES_JSON)
        write_reports(trades_store)
        log("Rapor ve grafik üretildi.")
        return
    if "--loop" in a:
        minutes = int(a[a.index("--loop") + 1])
        every = int(a[a.index("--every") + 1]) if "--every" in a else 300
        run_loop(minutes, every)
        return
    syms, st, trades_store = load_symbols(), load_state(), pt.load_trades(TRADES_JSON)
    scan(syms, st, trades_store)
    save_state(st)
    write_reports(trades_store)


if __name__ == "__main__":
    main()
