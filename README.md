# OKX Pump Alarmı & v3 K/Z Simülasyonu (GitHub Actions)

[![Canlı Web Paneli](https://img.shields.io/badge/Web%20Paneli-Canlı%20Dashboard-brightgreen)](https://ahmetbaysal.github.io/pump-alarm/)
[![Günlük Rapor](https://img.shields.io/badge/Rapor-RAPOR.md-blue)](RAPOR.md)
[![Benchmark](https://img.shields.io/badge/Analiz-Benchmark-green)](benchmarks/v1_vs_v2_benchmark.md)

`coins.txt` dosyasındaki coinleri her 5 dakikada bir OKX'ten tarar; **delist/kötü haber, çift çapalı hacim, spread, fitil, BTC ve emir defteri (OFI) filtresinden** geçen kaliteli yükselişlerde Telegram alarmı atar ve **Seçenek B (`1R = $20`, `2.5R = +$50`, `BE kapalı`)** risk yönetimiyle simülasyon işlemi açar. Sonuçları ve elenen fake pump'ların akıbetini hem [Canlı Web Paneli](https://ahmetbaysal.github.io/pump-alarm/) hem de [`RAPOR.md`](RAPOR.md) içinde görselleştirir.

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

---

## Otomasyon Neye Bakar / Neye Bakmaz? (Kısa Özet)

### Neye Bakar?
- **Fiyat Artışı:** Son 15 dakikada dipten **%5+** yükseliş ve güncel fiyatın son 15 dk zirvesinden **%1.5'ten fazla düşmemiş** olmasına (bayat tepe engeli).
- **Çift Çapalı Dinamik Hacim:** Son 15 dakikalık USDT hacminin hem o coinin kendi kısa vade **medyan hacminin en az `1.5x` katı**, hem de **24 saatlik 15 dk ortalamasının en az `1.5x` katı** olmasına (`vol24h / 96`). Böylece tek bir sabit eşiğe takılmadan hem uyuyan toz tahtalar hem de sahte sıçramalar elenir.
- **Tahta Sağlığı:** Alış-satış makası (`spread <= %1.0`), minimum 24s hacim (`>=$50K`) ve minimum 15dk hacim (`>=$1K`).
- **Mum Kalitesi (Fake Pump Filtresi):** Giriş mumunun yeşil (`close >= open`) ve üst fitilinin **`<= %55`** olmasına.
- **Delist & Kötü Haber:** OKX `instruments` (`expTime` / `state != live`) ve OKX resmi duyurularında delist, durdurma veya hack uyarısı olup olmadığına.
- **BTC Piyasa & Makro Rejimi:** Bitcoin son 15 dakikada **`-%1.5`** düşerse altcoin sinyallerini durdurur. Ayrıca **BTC `1G EMA200` ve `4S EMA50`** makro trendine bakar: BTC ayı trendindeyken (`AYI`) minimum medyan hacim şartını otomatik **`3.0x`** (`TOPARLANMA`'da `2.25x`, `BOĞA`'da `1.5x`) seviyesine çıkarır.
- **12 Saat Cooldown:** Bir coin sisteme takıldığı andan itibaren **12 saat (`720 dk`)** boyunca aynı pariteye tekrar işlem açmaz.
- **OKX Emir Defteri & Taker Akışı:** Aday coinlerde top-20 emir defterinde **`OFI >= 0.0`**, satış duvarı **`<= 4x`** ve gerçekleşen 5m **Taker Alış `>= %50`** şartlarını birlikte arar (pasif alış duvarına satış boşaltılan tuzakları eler).
- **Portföy Güvenlik Frenleri:** Kanal başına en fazla **5 açık/bekleyen işlem** (`MAX_OPEN_TRADES=5`) ve Kanal A için günde **`-3R` (`-$60`) kayıp freni** (`DAILY_MAX_LOSS_R=-3`).
- **Paralel A/B Simülasyon Kanalları & Gerçekçi Komisyon (`%0.1/yön`):** Her kaliteli sinyalde **`%0.1` alış + `%0.1` satış komisyonuyla** (`SIM_FEE_PCT=0.1`) iki strateji paralel yarışır:
  - **Kanal A (Momentum):** Anlık fiyattan girer, `%2.0–%2.5` dinamik SL / `2.5R` TP (`BE kapalı`).
  - **Kanal B (Pullback Fib 0.5):** Son 15 dk bacağının **`0.5` Fibonacci geri çekilmesine** 60 dk geçerli limit alış koyar, çekilmede dolarsa `%2.0–%3.5` swing low stoplu `2.5R` TP kovalar.

### Neye Bakmaz?
- **Gerçek Emir Atmaz:** Borsa API anahtarı istemez, yalnızca simülasyon ve Telegram alarmı üretir.
- **Klasik İndikatörlere Bakmaz:** RSI, MACD, Bollinger veya hareketli ortalama sinyalleri kullanmaz.
- **Sabit Hacim Tuzağına Düşmez:** Düşük piyasa değerli ama kendi medyan hacmini katlayan coinleri (örn. `JOE`) sırf sabit USDT barajı yüzünden elemez.
- **Sosyal Medya / Twitter Taramaz:** Haber ve delist kontrolünü yalnızca OKX'in resmi API ve duyuru akışı üzerinden yapar.
- **Aynı Coini Üst Üste Kovalamaz:** 12 saat dolmadan veya açık pozisyon kapanmadan ikinci pozisyon açmaz.

---

## Neyi Değiştirmek İstediğimde Ne Yapmalıyım?

| Ne değiştirmek istiyorsun? | Nereden ve nasıl yapılır? |
|---|---|
| **Coin eklemek / çıkarmak** | [`coins.txt`](coins.txt) dosyasını düzenleyip `main` dalına commit at; workflow otomatik yeniden başlar. |
| **Artış oranı / pencere / cooldown** | **Settings → Secrets and variables → Actions → Variables**: `THRESHOLD_PCT` (`5`), `WINDOW_MINUTES` (`15`), `COOLDOWN_MINUTES` (`720` = 12 saat). |
| **R:R, komisyon ve Kanal B ayarları** | **Variables**: `SIM_RISK_USD` (`20`), `SIM_RR` (`2.5`), `SIM_SL_MIN` (`2.0`), `SIM_SL_MAX` (`2.5`), `SIM_BE_R` (`0`), `SIM_FEE_PCT` (`0.1`), `ENABLE_PULLBACK_B` (`1`), `PB_FIB_LEVEL` (`0.5`), `PB_SL_MAX` (`3.5`), `PB_EXPIRE_MIN` (`60`). |
| **Hacim, makro rejim & fake pump eşikleri** | **Variables**: `MIN_VOL_MEDIAN_MULT` (`1.5`), `BEAR_VOL_MULT` (`3.0`), `BTC_MACRO_FILTER` (`1`), `MIN_VOL_24H_MULT` (`1.5`), `MAX_SPREAD_PCT` (`1.0`), `MAX_WICK_PCT` (`55`), `MAX_DROP_PEAK_PCT` (`1.5`), `BTC_MAX_DROP_15M` (`-1.5`). |
| **Portföy frenleri & emir defteri/taker** | **Variables**: `MAX_OPEN_TRADES` (`5`), `DAILY_MAX_LOSS_R` (`-3.0`), `MAX_ASK_WALL_RATIO` (`4.0`), `MIN_OFI` (`0.0`), `MIN_TAKER_BUY_PCT` (`50.0`). |
| **Sabah raporu saati** *(varsayılan 09:00 TSİ)* | **Variables**: `HEARTBEAT_HOUR` (`9`, kapatmak için `-1`). |
| **Telegram bot token veya Chat ID** | **Secrets**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. |
| **Alarmı durdurmak / başlatmak** | **Actions → Pump Alarmi → `···` → Disable workflow** (ve çalışan işi **Cancel** et). Başlatmak için **Enable → Run workflow**. |
| **Arşivler & Benchmark** | [v2 Arşivi (14 Aralık, `+$9.96`)](archive/v2_2026-12-14/RAPOR.md) · [v1 Arşivi (13 Aralık, `-$440`)](archive/v1_2026-12-13/RAPOR.md) · [Optimizasyon Benchmarkı](benchmarks/v1_vs_v2_benchmark.md) |

---

## TradingView Linkini Mobil Uygulamada Açma

Telegram'da linke dokunduğunda web sitesi yerine **TradingView mobil uygulamasının** açılması için:
- **Android:** Telegram → **Ayarlar → Sohbet Ayarları → Uygulama İçi Tarayıcı** (*In-App Browser*) seçeneğini **kapat**.
- **iPhone (iOS):** Telegram → **Ayarlar → Veri ve Depolama → Bağlantıları Şurada Aç → Safari** seç.

---

## Uzun Vadeli Çalışma ve Sağlık Kontrolü
- Her gün **09:00 (TSİ)** civarı Telegram'a günlük özet + K/Z raporu gelir.
- Geçici OKX bakımında döngü kırılmaz, 5 dk sonra devam eder; kalıcı sorunda 3 saatte bir uyarır.
- Depo `public` olduğu için GitHub Actions dakikası ücretsiz ve sınırsızdır. `fake_pumps.json` son 200 kayıtla, `RAPOR.md` son 100 işlemle sınırlıdır; [`docs/data.json`](docs/data.json) her güncellemede web panelini besler.
