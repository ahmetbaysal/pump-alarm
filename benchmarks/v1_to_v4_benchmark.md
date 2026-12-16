# v1 → v4 Self-Learning ML Evrim ve 44 Günlük Backtest Benchmarkı

> **Test Kapsamı:** `2026-11-01 → 2026-12-14` (`44 gün`), OKX Spot `272` coin, `1R = $20`, `1:2.5 R:R`, `%0.1/yön` (`%0.2` gidiş-dönüş) komisyon, `1 dakikalık` OKX mum doğrulaması.
> **Makro Arka Plan:** Bu 44 günde BTC **`$77,776 → $47,088` (`-%39.46%`)** düşüş yaşamış, altcoin medyan getirisi **`-%36.95%`** olmuştur.

## 1. v3 Stratejisi Neden Zarar Yazdı? (Kök Neden Analizi)

| Kanal / Strateji (44 Gün, 1m Doğrulanmış) | Kapalı İşlem | TP / SL | Başarı | Net K/Z ($) | Kök Neden |
|---|---:|---:|---:|---:|---|
| **v3 Kanal A** (Anlık +5% Momentum Long) | 163 | 16 / 147 | %9.8 | **-$2,409.30** | Kriptoda 15dk `+5%` sıçraması anlık piyasa emriyle alındığında %90.2 oranında ortalamaya dönüşle `-2.5%` stop vuruyor; en iyi kural filtresi bile (`pos_24h>=0.95 & wick<=15%`) %21.6 WR (`-$240.40`) ile başabaş %31 sınırının altında kalıyor. |
| **v3 Kanal B** (Fib 0.5 Limit Pullback Long) | 184 | 42 / 142 | %22.8 | **-$999.97** | Sığ altcoinlerde (`vol_24h < $300K`) pump sönümlenip geri dönemiyor ve aşırı uzamış (`RSI > 65`, `ret_4h > 4%`) coinlerde derin düşüşler oluyor. |

## 2. Alternatif Strateji ve Walk-Forward ML Deneyleri (Sızıntısız OOS)

Tüm Walk-Forward ML testleri **yalnızca işlem açılış saatinden önce kapanmış geçmiş işlemlerle** (`closed_ts <= opened_ts`) eğitilerek sızıntısız değerlendirilmiştir:

| Yöntem / Deney (OOS Doğrulama) | Örneklem | WR | Net K/Z ($) | Yorum |
|---|---:|---:|---:|---|
| **Kanal B — OOS ML Yok (Baseline)** | 149 | %21.5 | -$950.18 | H1: `-$398.56` · H2: `-$551.62` |
| **Kanal B — Kural (`vol_24h >= $300K`)** | 88 | %27.3 | -$202.46 | Sığ coin elemesi tek başına `+$747.72` kurtardı |
| **Kanal B — Ridge LogReg (`ML P >= 0.28`)** | 38 | **%31.6** | **+$16.96** | **İlk yarı `+$7.48`, ikinci yarı `+$9.48` (ikiside kârda!)** |
| **Kanal B — `vol24h >= $300K & ML >= 0.30`** | 21 | **%38.1** | **+$105.49** | Ayı piyasasında en yüksek seçici net kâr |
| **Kanal B — `+1.0R BE` eklenmesi (`ML>=0.28`)** | 38 | %18.4 TP (+12 BE) | -$69.09 | 1m mumlarda 5 adet TP adayını erken kesti — **BE kapalı kaldı** |
| **Dip Flush Mean Reversion Long (`15m <= -4.5%`)** | 99 | %8.1 | -$1,598.90 | Düşen bıçak yakalama sert ayı piyasasında çalıştıramadı |
| **Early Quiet-Range Breakout (`%2.2–%4.8`)** | 126 | %5.6 | -$2,229.57 | Sahte kırılımlarda yüksek SL oranı |
| **SMC 48s Range Sweep (`15m` kuralı, Sızıntısız OOS)** | 501 | %26.9 | -$1,423.87 | Sızıntı temizlendiğinde ML ayrışması kayboldu |
| **Pump Exhaustion Fade Short (`SWAP`, 1m doğrulama)** | 111 | %35.1 | -$40.76 | Spot-dışı vadeli gerektirir; başabaş seviyesine yakın |

## 3. Sabit Kural vs Makine Öğrenmesi (ML) vs LLM Karşılaştırması

| Kriter | Sabit Kurallar (v3) | Çevrimiçi Ridge ML (v4) | Büyük Dil Modeli (LLM / Gemini-GPT) |
|---|---|---|---|
| **Sayısal Karar Kalitesi** | Doğrusal olmayan etkileşimleri göremez | 8 sürekli özniteliği olasılıkla (`P(Win)`) ağırlıklar | Sayısal tablo verisinde tutarsız / stokastik |
| **Backtest / Sızıntısızlık** | Tam backtest edilebilir | **Walk-Forward OOS ile birebir ölçülebilir** | Geçmiş fiyat/tarih eğitim sızıntısı ve maliyet yüzünden sadık backtest edilemez |
| **Maliyet & Hız** | Sıfır maliyet, `<1 ms` | **Sıfır API maliyeti, `~2 ms`, saf Python** | Token maliyeti + 1–5 sn gecikme |
| **Adaptasyon** | Elle kod değişimi ister | **Kapanan her canlı işlemden otomatik yeniden eğitilir** | Ağırlık güncellemez |

## 4. v4 Sürümüyle Canlıya Alınan İyileştirmeler

1. **`Kanal A` anlık tepe kovalaması kapatıldı** (`ENABLE_MARKET_A=False`, 44g `%9.8` WR kaybı durduruldu).
2. **`MIN_VOL_24H = $300,000`** zorunluluğu eklendi (sığ manipülasyon pump'ları elendi).
3. **Saf Python Çevrimiçi L2 Ridge Lojistik Regresyon (`ml_scorer.py`)** eklendi (`P(Win) >= %28` eşiği; canlı kapanan işlemler biriktikçe 45 günlük zaman-zayıflaması ile kendi kendini günceller).
4. **1m Tutarlılık:** Aday sinyallerde 15m `RSI(14)` ve OKX 24s `pos_24h` ölçülür; `ML < %28` sinyaller `data/fake_pumps.json`'a kaydedilerek izlenir.

