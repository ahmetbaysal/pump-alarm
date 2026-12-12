#!/usr/bin/env python3
"""
OKX Pump Alarmı — GitHub Actions sürümü
---------------------------------------
coins.txt listesindeki coinlerin 1 dakikalık mumlarını OKX'ten çeker. Herhangi bir
15 dakikalık pencerede fiyat, pencerenin en düşük seviyesinden %5'ten fazla
yükseldiyse Telegram bildirimi gönderir. Ek paket gerekmez.

Modlar:
  python3 pump_alert_cloud.py --test                 Telegram test mesajı
  python3 pump_alert_cloud.py --check                OKX erişim kontrolü (preflight)
  python3 pump_alert_cloud.py                        tek tarama
  python3 pump_alert_cloud.py --loop 340 --every 300 340 dk boyunca her 5 dk'da tara

Ortam değişkenleri (GitHub Secrets / Variables):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   (zorunlu)
  THRESHOLD_PCT=5  WINDOW_MINUTES=15  COOLDOWN_MINUTES=60  HEARTBEAT_HOUR=9
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
LIST_PATH = os.environ.get("COINS_FILE", os.path.join(BASE, "coins.txt"))
STATE_PATH = os.environ.get("STATE_FILE", os.path.join(BASE, "state.json"))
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
            req = urllib.request.Request(url, headers={"User-Agent": "pump-alert/2.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            if d.get("code") == "50011":  # rate limit
                time.sleep(1 + i)
                continue
            return d
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            if e.code in (401, 403, 451):  # erişim engeli: tekrar denemenin anlamı yok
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
    raw = open(LIST_PATH, encoding="utf-8").read()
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
        st = json.load(open(STATE_PATH, encoding="utf-8"))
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
    json.dump(st, open(STATE_PATH, "w", encoding="utf-8"))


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


def notify(alerts):
    alerts.sort(key=lambda a: -a["pct"])
    now = datetime.now(TR).strftime("%H:%M")
    lines = [f"🚀 <b>PUMP ALARMI</b> ({now}) — {WINDOW} dk'da >%{THRESHOLD:g}\n"]
    for a in alerts:
        c = a["sym"].replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX%3A{c}USDT"
        t = datetime.fromtimestamp(a["ts"] / 1000, TR).strftime("%H:%M")
        lines.append(f"<b>{c}</b>  +{a['pct']:.2f}%  ({a['lo']:.6g} → {a['peak']:.6g}, {t})\n"
                     f"   şimdi: {a['last']:.6g} · {a['cat']} · <a href=\"{tv}\">grafik</a>")
    send_telegram("\n".join(lines))


# ---------------- Tarama ----------------
def scan(syms, st):
    """Tek tarama. (okunan_coin_sayısı, hata_listesi) döner, st'yi günceller."""
    now_ms = int(time.time() * 1000)
    since_last = (now_ms - st["last_run"]) / 60000 if st["last_run"] else 5
    lookback = int(min(max(since_last + 1, 6), MAX_LOOKBACK))
    check_from = now_ms - lookback * 60000
    limit = min(lookback + WINDOW + 1, 100)

    def work(sym):
        try:
            c = fetch_candles(sym, limit)
            return ("OK", sym, max_rise(c, WINDOW, check_from) if len(c) >= 2 else None,
                    c[-1][3] if c else 0)
        except Exception as e:
            return ("ERR", sym, str(e), 0)

    ok, errors = [], []
    with ThreadPoolExecutor(max_workers=6) as ex:   # OKX limiti: 40 istek / 2 sn
        for kind, sym, res, last in ex.map(work, syms):
            if kind == "ERR":
                errors.append((sym, res))
            else:
                ok.append((sym, res, last))

    alerts = []
    for sym, res, last in ok:
        if not res or res[0] < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue
        pct, lo, peak, ts = res
        alerts.append(dict(sym=sym, cat=syms[sym], pct=pct, lo=lo, peak=peak, ts=ts, last=last))
        st["last_alert"][sym] = now_ms / 1000

    top = sorted((r for r in ok if r[1]), key=lambda r: -r[1][0])[:5]
    log(f"Tarandı {len(ok)}/{len(syms)} (geriye {lookback} dk) | en yüksek: "
        + ", ".join(f"{s.replace('-USDT', '')} {r[0]:.2f}%" for s, r, _ in top))
    if errors:
        log(f"{len(errors)} hata, örn: {errors[0][0]} -> {errors[0][1]}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}%" for a in alerts))
        notify(alerts)

    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["hb_scans"] += 1
    st["hb_alerts"] += len(alerts)
    if len(ok) > 0:
        st["last_run"] = now_ms   # hiç veri alınamadıysa bir sonraki tarama daha geriye baksın
    return len(ok), errors


def heartbeat(st, n_syms):
    """Her gün HEARTBEAT_HOUR'da 'sistem çalışıyor' özeti."""
    if HEARTBEAT_HOUR < 0:
        return
    now = datetime.now(TR)
    today = now.strftime("%Y-%m-%d")
    if now.hour >= HEARTBEAT_HOUR and st["hb_date"] != today:
        if st["hb_date"]:
            send_telegram(f"✅ Pump alarmı çalışıyor — son günlük özet: {st['hb_scans']} tarama, "
                          f"{st['hb_alerts']} alarm, {n_syms} coin takipte.")
        st.update(hb_date=today, hb_scans=0, hb_alerts=0)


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
    gap = (time.time() * 1000 - st["last_run"]) / 60000 if st["last_run"] else None
    log(f"Döngü başladı: {len(syms)} coin, {minutes} dk boyunca her {every} sn | "
        f"eşik %{THRESHOLD:g}/{WINDOW}dk | önceki taramadan beri: "
        f"{'ilk çalışma' if gap is None else f'{gap:.0f} dk'}")
    deadline = time.time() + minutes * 60
    first = True
    while True:
        t0 = time.time()
        try:
            syms = load_symbols()
            n_ok, errors = scan(syms, st)
            if first and (gap is None or gap > 20):
                send_telegram(f"🟢 Pump alarmı aktif — {n_ok}/{len(syms)} coin OKX'ten okunuyor, "
                              f"her {every // 60} dk'da tarama (eşik %{THRESHOLD:g} / {WINDOW} dk).")
            warn_if_failing(st, n_ok, len(syms), errors)
            heartbeat(st, len(syms))
            save_state(st)
        except Exception as e:
            log(f"Tarama hatası: {e}")
        first = False
        nxt = t0 + every
        if nxt + 30 > deadline:      # bir sonraki tarama süreye sığmıyorsa bitir
            break
        time.sleep(max(0, nxt - time.time()))
    save_state(st)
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
    if "--loop" in a:
        minutes = int(a[a.index("--loop") + 1])
        every = int(a[a.index("--every") + 1]) if "--every" in a else 300
        run_loop(minutes, every)
        return
    syms, st = load_symbols(), load_state()
    scan(syms, st)
    save_state(st)


if __name__ == "__main__":
    main()
