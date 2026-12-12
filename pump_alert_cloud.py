#!/usr/bin/env python3
"""
OKX Pump Alarmı — Bulut (GitHub Actions) sürümü
------------------------------------------------
Her çalıştırmada coins.txt listesindeki coinlerin son 1 dakikalık mumlarını
OKX'ten çeker. Herhangi bir 15 dakikalık pencerede fiyat, pencerenin en düşük
seviyesinden %5'ten fazla yükseldiyse Telegram (ve opsiyonel e-posta) bildirimi
gönderir. Ek paket gerekmez.

Ayarlar ortam değişkenleri ile verilir (GitHub Secrets / Variables):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID           (zorunlu - Telegram için)
  SMTP_USER, SMTP_APP_PASSWORD, EMAIL_TO          (opsiyonel - e-posta için)
  THRESHOLD_PCT=5  WINDOW_MINUTES=15  COOLDOWN_MINUTES=60  LOOKBACK_MINUTES=20

Durum (cooldown) state.json dosyasında tutulur; workflow bunu cache ile saklar.
Kullanım:
  python3 pump_alert_cloud.py           # tarama
  python3 pump_alert_cloud.py --test    # test bildirimi
"""
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText

BASE = os.path.dirname(os.path.abspath(__file__))
LIST_PATH = os.environ.get("COINS_FILE", os.path.join(BASE, "coins.txt"))
STATE_PATH = os.environ.get("STATE_FILE", os.path.join(BASE, "state.json"))
OKX = "https://www.okx.com"

THRESHOLD = float(os.environ.get("THRESHOLD_PCT") or 5)
WINDOW = int(os.environ.get("WINDOW_MINUTES") or 15)
COOLDOWN = int(os.environ.get("COOLDOWN_MINUTES") or 60)
# Son çalıştırmadan bu yana geçen süre kadar geriye bakar (GitHub gecikmelerini telafi eder)
MAX_LOOKBACK = int(os.environ.get("LOOKBACK_MAX_MINUTES") or 60)
TR = timezone(timedelta(hours=3))


def log(m):
    print(f"[{datetime.now(TR):%Y-%m-%d %H:%M:%S}] {m}", flush=True)


def get_json(url, timeout=15, retries=3):
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pump-alert/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            if d.get("code") == "50011":  # rate limit
                time.sleep(1 + i)
                continue
            return d
        except Exception as e:
            if i == retries - 1:
                raise
            time.sleep(1 + i)
    return {}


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
        return json.load(open(STATE_PATH, encoding="utf-8"))
    except Exception:
        return {"last_alert": {}, "last_run": 0}


def save_state(st):
    json.dump(st, open(STATE_PATH, "w", encoding="utf-8"))


def fetch_candles(sym, limit):
    """1m mumlar, eskiden yeniye: [(ts_ms, high, low, close), ...]"""
    d = get_json(f"{OKX}/api/v5/market/candles?instId={sym}&bar=1m&limit={limit}")
    rows = d.get("data") or []
    out = [(int(r[0]), float(r[2]), float(r[3]), float(r[4])) for r in rows]
    out.reverse()
    return out


def max_rise(candles, window, check_from_ms):
    """check_from_ms sonrası biten her 15 dk'lık pencere için
    (close veya high) / pencere min(low) oranının en büyüğü."""
    best = None
    for i, (ts, high, low, close) in enumerate(candles):
        if ts < check_from_ms:
            continue
        win = candles[max(0, i - window + 1): i + 1]
        lo_idx = min(range(len(win)), key=lambda k: win[k][2])
        lo = win[lo_idx][2]
        if lo <= 0:
            continue
        # tepe noktası dibe göre sonra gelmeli (yükseliş)
        peak = max(c[3] for c in win[lo_idx:])
        pct = (peak / lo - 1) * 100
        if best is None or pct > best[0]:
            best = (pct, lo, peak, ts)
    return best


# ---------------- Bildirim ----------------
def send_telegram(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        log("Telegram ayarı yok")
        return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(
                f"https://api.telegram.org/bot{tok}/sendMessage", data=body), timeout=15) as r:
            ok = json.loads(r.read().decode()).get("ok", False)
        log(f"Telegram: {ok}")
        return ok
    except Exception as e:
        log(f"Telegram HATA: {e}")
        return False


def send_email(subject, text):
    u, p, to = os.environ.get("SMTP_USER"), os.environ.get("SMTP_APP_PASSWORD"), os.environ.get("EMAIL_TO")
    if not (u and p and to):
        return False
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, u, to
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=20) as s:
            s.login(u, p.replace(" ", ""))
            s.sendmail(u, [x.strip() for x in to.split(",")], msg.as_string())
        log("E-posta gönderildi")
        return True
    except Exception as e:
        log(f"E-posta HATA: {e}")
        return False


def notify(alerts):
    alerts.sort(key=lambda a: -a["pct"])
    now = datetime.now(TR).strftime("%H:%M")
    tg = [f"🚀 <b>PUMP ALARMI</b> ({now}) — {WINDOW} dk'da >%{THRESHOLD:g}\n"]
    ml = [f"PUMP ALARMI ({now}) — {WINDOW} dakikada %{THRESHOLD:g} üzeri yükselenler:\n"]
    for a in alerts:
        c = a["sym"].replace("-USDT", "")
        tv = f"https://www.tradingview.com/chart/?symbol=OKX:{c}USDT"
        t = datetime.fromtimestamp(a["ts"] / 1000, TR).strftime("%H:%M")
        tg.append(f"<b>{c}</b>  +{a['pct']:.2f}%  ({a['lo']:.6g} → {a['peak']:.6g}, {t})\n"
                  f"   şimdi: {a['last']:.6g} · {a['cat']} · <a href=\"{tv}\">grafik</a>")
        ml.append(f"• {c}: +{a['pct']:.2f}% ({a['lo']:.6g} -> {a['peak']:.6g}, {t}) | şimdi {a['last']:.6g} | {a['cat']}\n  {tv}")
    send_telegram("\n".join(tg))
    send_email("🚀 Pump: " + ", ".join(f"{a['sym'].replace('-USDT','')} +{a['pct']:.1f}%" for a in alerts[:5]),
               "\n".join(ml))


def main():
    if "--test" in sys.argv:
        send_telegram("✅ Pump alarmı (GitHub) test mesajı — bağlantı çalışıyor.")
        send_email("✅ Pump alarmı test", "Pump alarmı (GitHub) test e-postası — bağlantı çalışıyor.")
        return

    syms = load_symbols()
    st = load_state()
    now_ms = int(time.time() * 1000)
    since_last = (now_ms - st.get("last_run", 0)) / 60000 if st.get("last_run") else 5
    lookback = int(min(max(since_last + 1, 6), MAX_LOOKBACK))
    check_from = now_ms - lookback * 60000
    limit = min(lookback + WINDOW + 1, 100)
    log(f"{len(syms)} coin taranıyor | eşik %{THRESHOLD:g}/{WINDOW}dk | geriye bakış {lookback} dk")

    def work(sym):
        try:
            c = fetch_candles(sym, limit)
            if len(c) < 2:
                return None
            r = max_rise(c, WINDOW, check_from)
            return (sym, r, c[-1][3]) if r else None
        except Exception as e:
            return ("ERR", sym, str(e))

    results, errors = [], []
    with ThreadPoolExecutor(max_workers=6) as ex:  # OKX limiti: 40 istek / 2 sn
        for res in ex.map(work, syms):
            if res is None:
                continue
            if res[0] == "ERR":
                errors.append(res[1])
            else:
                results.append(res)

    alerts = []
    for sym, (pct, lo, peak, ts), last in results:
        if pct < THRESHOLD:
            continue
        if now_ms / 1000 - st["last_alert"].get(sym, 0) < COOLDOWN * 60:
            continue
        alerts.append(dict(sym=sym, cat=syms[sym], pct=pct, lo=lo, peak=peak, ts=ts, last=last))
        st["last_alert"][sym] = now_ms / 1000

    top = sorted(results, key=lambda r: -r[1][0])[:5]
    log("En yüksek: " + ", ".join(f"{s.replace('-USDT','')} {r[0]:.2f}%" for s, r, _ in top))
    if errors:
        log(f"{len(errors)} coinde hata: {', '.join(errors[:10])}")
    if alerts:
        log("ALARM: " + ", ".join(f"{a['sym']} +{a['pct']:.2f}%" for a in alerts))
        notify(alerts)
    # 1 günden eski cooldown kayıtlarını temizle
    st["last_alert"] = {k: v for k, v in st["last_alert"].items() if now_ms / 1000 - v < 86400}
    st["last_run"] = now_ms
    save_state(st)
    if len(errors) > len(syms) / 2:
        sys.exit("Coinlerin yarısından fazlası çekilemedi")


if __name__ == "__main__":
    main()

