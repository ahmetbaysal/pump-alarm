# Simülasyon Kâr / Zarar Raporu

> **Son Güncelleme:** 13.12.2026 14:38 TSİ · **Strateji:** Her alarmda `$1,000` giriş · Kar Al (`TP`): `+10%` · Stop (`SL`): `-2%`

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

## Genel Özet

| Metrik | Değer |
|---|---|
| Toplam İşlem | 17 (14 kapalı, 3 açık) |
| Kar Al (`TP`) / Stop (`SL`) | 1 TP / 13 SL (**%7.1** başarı) |
| Gerçekleşen Kâr / Zarar | **-$160.00** |
| Açık Pozisyon Anlık K/Z | +$48.69 |
| **Toplam Net Kâr / Zarar** | **-$111.31** |

## Günlük Kâr / Zarar Özeti

| Tarih | Açılan | TP | SL | Günlük Net ($) |
|---|---:|---:|---:|---:|
| 2026-12-13 | 17 | 1 | 13 | -$160.00 |

## Açık Pozisyonlar

| # | Coin | Açılış (TSİ) | Giriş | Güncel | Anlık K/Z | TP Hedefi | Stop Seviyesi |
|---:|---|---|---:|---:|---:|---:|---:|
| 16 | **JOE** | 2026-12-13 14:27 | 0.02325 | 0.02395 | +$30.11 | 0.025575 | 0.022785 |
| 12 | **ACT** | 2026-12-13 12:42 | 0.008939 | 0.008958 | +$2.13 | 0.0098329 | 0.00876022 |
| 3 | **MENGO** | 2026-12-13 07:02 | 0.01155 | 0.01174 | +$16.45 | 0.012705 | 0.011319 |

## Kapanan İşlemler (Son 100)

| # | Coin | Sonuç | Açılış → Kapanış | Süre | Giriş → Çıkış | K/Z ($) |
|---:|---|---|---|---|---|---:|
| 17 | **TNSR** | 🔴 SL | 12-13 14:32 → 12-13 14:35 | 2 dk | 0.01731 → 0.0169638 | **-$20.00** |
| 14 | **UMA** | 🔴 SL | 12-13 14:17 → 12-13 14:28 | 10 dk | 0.2328 → 0.228144 | **-$20.00** |
| 13 | **CTC** | 🔴 SL | 12-13 14:12 → 12-13 14:28 | 15 dk | 0.05881 → 0.0576338 | **-$20.00** |
| 15 | **GOAT** | 🔴 SL | 12-13 14:17 → 12-13 14:23 | 5 dk | 0.011167 → 0.0109437 | **-$20.00** |
| 10 | **NAVX** | 🔴 SL | 12-13 11:22 → 12-13 12:39 | 1 sa 16 dk | 0.004826 → 0.00472948 | **-$20.00** |
| 11 | **ACT** | 🔴 SL | 12-13 11:27 → 12-13 11:31 | 3 dk | 0.010281 → 0.0100754 | **-$20.00** |
| 9 | **CITY** | 🔴 SL | 12-13 10:12 → 12-13 10:33 | 20 dk | 0.2081 → 0.203938 | **-$20.00** |
| 8 | **GOAT** | 🔴 SL | 12-13 09:42 → 12-13 10:10 | 27 dk | 0.011366 → 0.0111387 | **-$20.00** |
| 6 | **WOO** | 🔴 SL | 12-13 08:37 → 12-13 09:34 | 56 dk | 0.01256 → 0.0123088 | **-$20.00** |
| 7 | **BARD** | 🔴 SL | 12-13 09:27 → 12-13 09:29 | 1 dk | 0.09279 → 0.0909342 | **-$20.00** |
| 5 | **BARD** | 🟢 TP | 12-13 08:27 → 12-13 09:09 | 41 dk | 0.07867 → 0.086537 | **+$100.00** |
| 4 | **KAIA** | 🔴 SL | 12-13 07:17 → 12-13 07:22 | 4 dk | 0.02789 → 0.0273322 | **-$20.00** |
| 2 | **ZKJ** | 🔴 SL | 12-13 06:52 → 12-13 06:58 | 5 dk | 0.00221 → 0.0021658 | **-$20.00** |
| 1 | **JOE** | 🔴 SL | 12-13 06:37 → 12-13 06:39 | 1 dk | 0.02352 → 0.0230496 | **-$20.00** |

---
Ham veri: [`data/sim_trades.json`](data/sim_trades.json) · [`data/sim_trades.csv`](data/sim_trades.csv) · Not: Aynı coinde açık pozisyon varken yeni bir alarm gelirse üst üste ikinci pozisyon açılmaz; aynı 1 dakikalık mum içinde hem TP hem SL seviyesine değerse muhafazakar olarak SL önce sayılır.
