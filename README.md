# OKX Pump Alarmı & v4 Self-Learning ML Simülasyonu (GitHub Actions)

[![Canlı Web Paneli](https://img.shields.io/badge/Web%20Paneli-Canlı%20Dashboard-brightgreen)](https://ahmetbaysal.github.io/pump-alarm/)
[![Günlük Rapor](https://img.shields.io/badge/Rapor-RAPOR.md-blue)](RAPOR.md)
[![Benchmark](https://img.shields.io/badge/Analiz-v1→v4%20Benchmark-green)](benchmarks/v1_to_v4_benchmark.md)

`coins.txt` dosyasındaki coinleri her 5 dakikada bir OKX'ten tarar; **delist/kötü haber, `$300K` 24s likidite alt sınırı, çift çapalı hacim, spread, fitil, BTC makro rejimi ve emir defteri (OFI / Taker)** süzgecinden geçen adayları saf Python **Çevrimiçi L2 Ridge Lojistik Regresyon (`ml_scorer.py`)** ile puanlar (`P(Win) >= %28`). Onaylanan sinyallerde Telegram alarmı gönderir ve **Kanal B (`ML + Fib 0.5 Geri Çekilme Limiti`, `1R = $20`, `2.5R = +$50`, `%0.1/yön` komisyon, `BE kapalı`)** simülasyon işlemi açar. Canlı işlemler kapandıkça ML modeli kendini otomatik yeniden eğitir.

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

---

## Otomasyon Neye Bakar / Neye Bakmaz? (v4 ML Özeti)

### Neye Bakar?
- **Kural & Likidite Süzgeci:** Son 15 dakikada `%5+` yükseliş, en az **`$300,000`** 24s USDT hacmi (`MIN_VOL_24H`), **`<= %1.0`** spread, **`<= %55`** üst fitil, tepeye yakınlık (`<= %1.5`), yeşil mum ve OKX delist/kötü haber kontrolü.
- **Makro Rejim & Emir Defteri:** BTC 15dk çöküş freni (`-%1.5`), **BTC `1G EMA200 / 4S EMA50`** rejimine göre `1.5x–3.0x` medyan hacim katı, top-20 emir defterinde **`OFI >= 0`** ve 5dk **Taker Alış `>= %50`**.
- **Çevrimiçi Makine Öğrenmesi (`ml_scorer.py`):** 8 özniteliği (`log_vol_24h`, `rise_pct`, `15m RSI(14)`, `pos_24h`, `sl_pct`, `is_ayi`, `wick_pct`, `log_vol_med_x`) 44 günlük OKX 1m kalibrasyonlu Ridge Lojistik Regresyonla puanlar; **`P(Win) < %28`** olan zayıf sinyalleri eler (`data/fake_pumps.json`'da 12s izler). Canlı işlemler biriktikçe 45 günlük üstel zaman-zayıflaması ile kendini günceller.
- **Ana Strateji — Kanal B (Pullback Fib 0.5):** 44 günlük 1m backtestte `%9.8` WR (`-$2,409`) yazan anlık tepe kovalaması (**Kanal A**) varsayılan olarak kapalıdır. Yalnızca ML-onaylı sinyallerin `0.5` Fibonacci geri çekilmesine 60 dk geçerli limit emir açılır (`1:2.5 R:R`, `BE kapalı`, maks 5 aktif slot, günde `-3R` kayıp freni).

### Neye Bakmaz?
- **Gerçek Emir Atmaz:** Borsa API anahtarı istemez, yalnızca simülasyon ve Telegram alarmı üretir.
- **LLM'e Trading Kararı Vermez:** Sayısal 5dk mum/likidite çıkarımı için pahalı ve backtest edilemeyen LLM yerine sızıntısız Walk-Forward doğrulamalı saf Python ML kullanır.
- **Sığ Coinleri ve Parabolik Tepeleri Kovalamaz:** `$300K` altı 24s hacimli coinlere ve aşırı şişmiş (`yüksek RSI + yüksek 15dk spike`) momentum tepelerine atlamaz.

---

## Neyi Değiştirmek İstediğimde Ne Yapmalıyım?

| Ne değiştirmek istiyorsun? | Nereden ve nasıl yapılır? |
|---|---|
| **Coin eklemek / çıkarmak** | [`coins.txt`](coins.txt) dosyasını düzenleyip `main` dalına commit at; workflow otomatik yeniden başlar. |
| **ML ve Kanal A/B ayarları** | **Variables**: `ENABLE_ML_FILTER` (`1`), `ML_MIN_PROB` (`0.28`), `ENABLE_MARKET_A` (`0`), `ENABLE_PULLBACK_B` (`1`), `MIN_VOL_24H` (`300000`). |
| **R:R, komisyon ve limit ayarları** | **Variables**: `SIM_RISK_USD` (`20`), `SIM_RR` (`2.5`), `SIM_SL_MIN` (`2.0`), `SIM_SL_MAX` (`2.5`), `SIM_BE_R` (`0`), `SIM_FEE_PCT` (`0.1`), `PB_FIB_LEVEL` (`0.5`), `PB_SL_MAX` (`3.5`), `PB_EXPIRE_MIN` (`60`). |
| **Hacim, makro & fake pump eşikleri** | **Variables**: `THRESHOLD_PCT` (`5`), `MIN_VOL_MEDIAN_MULT` (`1.5`), `BEAR_VOL_MULT` (`3.0`), `BTC_MACRO_FILTER` (`1`), `MAX_OPEN_TRADES` (`5`), `DAILY_MAX_LOSS_R` (`-3.0`), `MIN_OFI` (`0.0`), `MIN_TAKER_BUY_PCT` (`50.0`). |
| **Sabah raporu saati** *(varsayılan 09:00 TSİ)* | **Variables**: `HEARTBEAT_HOUR` (`9`, kapatmak için `-1`). |
| **Telegram bot token veya Chat ID** | **Secrets**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. |
| **Arşivler & Benchmark** | [v3 Arşivi](archive/v3_2026-12-14/RAPOR.md) · [v2 Arşivi](archive/v2_2026-12-14/RAPOR.md) · [v1 Arşivi](archive/v1_2026-12-13/RAPOR.md) · [44 Günlük Benchmark](benchmarks/v1_to_v4_benchmark.md) |

---

## TradingView Linkini Mobil Uygulamada Açma

Telegram'da linke dokunduğunda web sitesi yerine **TradingView mobil uygulamasının** açılması için:
- **Android:** Telegram → **Ayarlar → Sohbet Ayarları → Uygulama İçi Tarayıcı** (*In-App Browser*) seçeneğini **kapat**.
- **iPhone (iOS):** Telegram → **Ayarlar → Veri ve Depolama → Bağlantıları Şurada Aç → Safari** seç.

---

## Uzun Vadeli Çalışma ve Sağlık Kontrolü
- Her gün **09:00 (TSİ)** civarı Telegram'a günlük özet + ML durum + K/Z raporu gelir.
- Depo `public` olduğu için GitHub Actions dakikası ücretsiz ve sınırsızdır; hiçbir Python bağımlılığı gerektirmez (saf Python stdlib).
