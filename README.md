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
- **BTC Piyasa Rejimi:** Bitcoin son 15 dakikada **`-%1.5`** veya daha fazla düşüyorsa altcoin long sinyallerini bekletir.
- **12 Saat Cooldown:** Bir coin sisteme takıldığı andan itibaren **12 saat (`720 dk`)** boyunca aynı pariteye tekrar işlem açmaz.
- **OKX Emir Defteri & Taker Akışı:** Sadece aday çıkan coinlerde top-20 emir defterine bakar: **`OFI >= 0.0`** (alış baskısı en az satış kadar güçlü olmalı) şartını arar ve **`4x`** üzeri satış duvarı varsa satıcı baskın fake pump olarak eler; **OFI** ve **Taker Alış %** bilgisini mesaja ve web paneline ekler.
- **Portföy Güvenlik Frenleri:** Aynı anda en fazla **5 açık işlem** (`MAX_OPEN_TRADES=5`) ve günde **`-3R` (`-$60`) kayıp freni** (`DAILY_MAX_LOSS_R=-3`).
- **Dinamik R:R Yönetimi (Seçenek B):** Risk sabit **`1R = $20`**, hedef **`2.5R (+$50)`**. Stop son 15 dk dibine göre **`%2.0–%2.5`** arasında belirlenir (`$800–$1,000` pozisyon). **Başabaş (`BE`) varsayılan kapalıdır (`SIM_BE_R=0`)** — temiz filtreli sinyallerde erken BE kârlı rallileri kestiği için devre dışı bırakılmıştır.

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
| **R:R ve dinamik stop ayarları** | **Variables**: `SIM_RISK_USD` (`20`), `SIM_RR` (`2.5`), `SIM_SL_MIN` (`2.0`), `SIM_SL_MAX` (`2.5`), `SIM_BE_R` (`0` = kapalı; açmak için örn. `1.2`), `SIM_FEE_PCT` (`0`). |
| **Medyan & 24s hacim & fake pump eşikleri** | **Variables**: `MIN_VOL_MEDIAN_MULT` (`1.5`), `MIN_VOL_24H_MULT` (`1.5`), `MAX_SPREAD_PCT` (`1.0`), `MAX_WICK_PCT` (`55`), `MAX_DROP_PEAK_PCT` (`1.5`), `BTC_MAX_DROP_15M` (`-1.5`). |
| **Portföy frenleri & emir defteri** | **Variables**: `MAX_OPEN_TRADES` (`5`), `DAILY_MAX_LOSS_R` (`-3.0`), `MAX_ASK_WALL_RATIO` (`4.0`), `MIN_OFI` (`0.0`). |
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
