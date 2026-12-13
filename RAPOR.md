# Simülasyon Kâr / Zarar Raporu

> **Son Güncelleme:** 13.12.2026 09:12 TSİ · **Strateji:** Her alarmda `$1,000` giriş · Kar Al (`TP`): `+10%` · Stop (`SL`): `-2%`

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

## Genel Özet

| Metrik | Değer |
|---|---|
| Toplam İşlem | 6 (4 kapalı, 2 açık) |
| Kar Al (`TP`) / Stop (`SL`) | 1 TP / 3 SL (**%25** başarı) |
| Gerçekleşen Kâr / Zarar | **+$40.00** |
| Açık Pozisyon Anlık K/Z | +$24.02 |
| **Toplam Net Kâr / Zarar** | **+$64.02** |

## Günlük Kâr / Zarar Özeti

| Tarih | Açılan | TP | SL | Günlük Net ($) |
|---|---:|---:|---:|---:|
| 2026-12-13 | 6 | 1 | 3 | +$40.00 |

## Açık Pozisyonlar

| # | Coin | Açılış (TSİ) | Giriş | Güncel | Anlık K/Z | TP Hedefi | Stop Seviyesi |
|---:|---|---|---:|---:|---:|---:|---:|
| 6 | **WOO** | 2026-12-13 08:37 | 0.01256 | 0.01284 | +$22.29 | 0.013816 | 0.0123088 |
| 3 | **MENGO** | 2026-12-13 07:02 | 0.01155 | 0.01157 | +$1.73 | 0.012705 | 0.011319 |

## Kapanan İşlemler (Son 100)

| # | Coin | Sonuç | Açılış → Kapanış | Süre | Giriş → Çıkış | K/Z ($) |
|---:|---|---|---|---|---|---:|
| 5 | **BARD** | 🟢 TP | 12-13 08:27 → 12-13 09:09 | 41 dk | 0.07867 → 0.086537 | **+$100.00** |
| 4 | **KAIA** | 🔴 SL | 12-13 07:17 → 12-13 07:22 | 4 dk | 0.02789 → 0.0273322 | **-$20.00** |
| 2 | **ZKJ** | 🔴 SL | 12-13 06:52 → 12-13 06:58 | 5 dk | 0.00221 → 0.0021658 | **-$20.00** |
| 1 | **JOE** | 🔴 SL | 12-13 06:37 → 12-13 06:39 | 1 dk | 0.02352 → 0.0230496 | **-$20.00** |

---
Ham veri: [`data/sim_trades.json`](data/sim_trades.json) · [`data/sim_trades.csv`](data/sim_trades.csv) · Not: Aynı coinde açık pozisyon varken yeni bir alarm gelirse üst üste ikinci pozisyon açılmaz; aynı 1 dakikalık mum içinde hem TP hem SL seviyesine değerse muhafazakar olarak SL önce sayılır.
