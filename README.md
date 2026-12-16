# OKX Pump Alarmı & v5 All-Weather Quant Simülasyonu (GitHub Actions)

[![Canlı Web Paneli](https://img.shields.io/badge/Web%20Paneli-Canlı%20Dashboard-brightgreen)](https://ahmetbaysal.github.io/pump-alarm/)
[![Günlük Rapor](https://img.shields.io/badge/Rapor-RAPOR.md-blue)](RAPOR.md)
[![Benchmark](https://img.shields.io/badge/Analiz-Mayıs--Temmuz%2060g%20Benchmark-green)](benchmarks/v5_may_jul_2026_benchmark.md)

`coins.txt` dosyasındaki coinleri her 5 dakikada bir OKX'ten tarayan çift rejimli kantitatif simülasyon ve Telegram alarm motoru:
- **Boğa / Toparlanma Rejimi — Kanal B (Spot Long):** `24s Hacim >= $300K`, **`Close >= 24s Rolling VWAP`**, `ön RSI(14) <= 70`, `4s ön yükseliş <= %12`, `OFI >= 0`, `Taker >= %50` koşullarını geçen sinyalleri **Göreli Güç (`CSM`)** puanına göre sıralar; **OTE `Fib 0.65` (Golden Pocket)** limit emri, **`+1.6R`'de `%50` kısmi kâr alımı + Chandelier ATR iz süren stop** ve `12s` zaman stopu uygular. **`AYI` rejiminde Spot Long açmaz (nakitte korur).**
- **Teyitli Ayı Rejimi — Kanal S (`OKX USDT-SWAP` Short):** BTC `1H EMA50 < 1H EMA200` ve **`7 günlük TSMOM <= -%5.0`** olduğunda saatlik kapanışlarda yüksek likiditeli (`24s Hacim >= $800K`) ve BTC'den zayıf (`RS < 0`) coinlerin **`20s Donchian` destek kırılımlarına** `2.5x ATR` SL / `2.2R` TP ve `72s` zaman stopu ile Short açar.

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

---

## Neyi Değiştirmek İstediğimde Ne Yapmalıyım?

| Ne değiştirmek istiyorsun? | Nereden ve nasıl yapılır? |
|---|---|
| **Coin eklemek / çıkarmak** | [`coins.txt`](coins.txt) dosyasını düzenleyip `main` dalına commit at; workflow otomatik yeniden başlar. |
| **Kanal B (Long) & Kanal S (Short) aç/kapat** | **Settings → Secrets and variables → Actions → Variables**: `ENABLE_PULLBACK_B` (`1`), `ENABLE_BEAR_SHORT_S` (`1`, sadece Spot takip için `0`), `ENABLE_MARKET_A` (`0`). |
| **OTE Fib, kısmi kâr & Chandelier ATR ayarları** | **Variables**: `PB_FIB_LEVEL` (`0.65`), `PB_PARTIAL_R` (`1.6`), `PB_TRAIL_ATR_MULT` (`2.2`), `PB_EXPIRE_MIN` (`75`), `PB_TIME_STOP_H` (`12`), `SHORT_RR` (`2.2`). |
| **Risk, komisyon ve yoğunlaşma frenleri** | **Variables**: `SIM_RISK_USD` (`20`), `SIM_FEE_PCT` (`0.1`), `MAX_OPEN_TRADES` (`5`), `MAX_PER_CATEGORY` (`2`), `DAILY_MAX_LOSS_R` (`-3.0`), `MIN_VOL_24H` (`300000`), `SHORT_MIN_VOL_24H` (`800000`). |
| **Sabah raporu saati** *(varsayılan 09:00 TSİ)* | **Variables**: `HEARTBEAT_HOUR` (`9`, kapatmak için `-1`). |
| **Arşivler & Benchmarklar** | [60 Günlük Mayıs–Temmuz 2026 Benchmark (`+$409.57`)](benchmarks/v5_may_jul_2026_benchmark.md) · [v4 Arşivi](archive/v4_2026-12-15/RAPOR.md) · [v3 Arşivi](archive/v3_2026-12-14/RAPOR.md) · [v2 Arşivi](archive/v2_2026-12-14/RAPOR.md) |
