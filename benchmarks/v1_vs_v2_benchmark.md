# v1 vs v2 Strateji & Filtre Benchmark Raporu

**Tarih:** 14 Aralık 2026  
**Arşivlenen v1 Veri:** [`archive/v1_2026-12-13/`](../archive/v1_2026-12-13/) (`35` işlem · `2 TP / 32 SL / 1 Açık` · `-$440.00` gerçekleşen zarar)

---

## 1. v1 Sisteminde Tespit Edilen Sorunlar

1. **Delist Edilmiş Coinlere Giriş (`4` işlem = `-$80`):** OKX'in delist duyurusu yapıp bitiş tarihi (`expTime`) atadığı `ZKJ`, `NAVX` (spread `%120–133`) ve `SD` (spread `%11.5`, 15 dk hacim `$18`) paritelerine giriş yapıldı.
2. **Sabit Hacim vs Medyan Hacim Yanılgısı:** İlk analizde `JOE` sabit USDT hacim eşiği nedeniyle fake pump sanılmıştı; ancak kendi geçmiş 15 dk medyan hacmine bakıldığında `JOE` girişlerinin `3.9x–12.7x` gerçek hacim artışı taşıdığı ve sonrası `+%10.4` ile `+%18.4` arasında yükseldiği görüldü. Sorun hacimsizlik değil, dar `-%2` stop ve `+%10` hedefti.
3. **Bayat Tepe Girişi (`max_rise` hatası, 35 işlemin 16'sı):** Son 15 dk içindeki *eski* tepeye göre `%5+` hesaplandığı için fiyat tarama anında tepeden `%1.5–%5.3` düşmüşken alım yapıldı (`MENGO -%5.3`, `PROMPT #33 -%4.6`, `WOO -%4.0`).
4. **Tek Mum Fitil (Wick) Tuzakları:** `AEON` (`%92` üst fitil), `ZAMA` (`%66` fitil, `413.7x` medyan tek mum iğnesi), `PROMPT #25` (`%62` fitil), `CITY` (`%57` fitil).
5. **Kısa Cooldown (`60 dk`):** `PROMPT` (6 işlem), `JOE` (5 işlem), `ACT` (3 işlem), `GOAT` (3 işlem) gibi aynı coinlerde art arda stop olundu.
6. **Sabit `+10% / -2%` (1:5 R:R):** 32 SL'in 14'ü ilk 1–2 dakikada stop oldu; stop olan 6 işlem sonradan `+%10.4` ile `+%62.9` arasında yükseldi.

---

## 2. Aynı 35 Sinyal Üzerinde Alternatif Senaryo Karşılaştırması

Tüm testler `archive/v1_2026-12-13/sim_trades.json` sinyalleri ve OKX 1 dakikalık gerçek mum geçmişi üzerinde yapılmıştır:

| Senaryo | İşlem | TP | SL | BE (Başabaş) | Açık | Başarı | Gerçekleşen K/Z | Net K/Z |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **1) Eski v1:** `$1,000` sabit · `+10% / -2%` · 1s CD | 35 | 2 | 32 | 0 | 1 | %5.9 | `-$440` | `-$437` |
| **2) Sadece 12s Cooldown:** `$1,000` · `+10% / -2%` | 21 | 1 | 19 | 0 | 1 | %5.0 | `-$280` | `-$277` |
| **3) Seçenek B (`%2–3` SL, 2.5R TP):** Filtresiz · 12s CD | 21 | 5 | 16 | 0 | 0 | %23.8 | `-$70` | `-$70` |
| **4) Seçenek B + Delist + Spread + Medyan Hacim >= 1.3x** | 15 | 4 | 11 | 0 | 0 | %26.7 | `-$20` | `-$20` |
| **5) Seçenek B (`%2–3` SL) + Tüm Filtreler (Fitil + Bayat Tepe)** | 7 | 3 | 4 | 0 | 0 | %42.9 | **`+$70`** | **`+$70`** |
| **6) Seçenek B (`%2–3` SL) + Tüm Filtreler + Yeşil Mum Teyidi** | 7 | 3 | 4 | 0 | 0 | %42.9 | **`+$70`** | **`+$70`** |
| **7) Seçenek B (`%2–3` SL) + Tüm Filtreler + `1.2R` Başabaş (BE)** | 7 | 3 | 3 | 1 | 0 | %42.9 | **`+$90`** | **`+$90`** |
| **8) Seçenek B (`%2–2.5` dar SL, 2.5R TP) + Tüm Filtreler** | 7 | 4 | 3 | 0 | 0 | **%57.1** | **`+$140`** | **`+$140`** |

---

## 3. v2 ile Devreye Alınan Nihai Kurallar

1. **R:R Pozisyon Boyutlandırma (`1R = $20`, `2.5R = +$50`):**
   - Stop yüzdesi son 15 dk Swing Low yapısına göre **`%2.0` – `%2.5`** (Seçenek B dar bandı; `SIM_SL_MIN=2.0`, `SIM_SL_MAX=2.5`) arasında belirlenir; `Pozisyon = $20 / SL%` (`$800` – `$1,000`), `TP = 2.5 × SL%` (`%5.0` – `%6.25`).
   - `+1.2R` kâra geçildiğinde stop otomatik giriş fiyatına (`$0` Başabaş / Break-Even) çekilir.
2. **Coine Özgü Medyan Hacim Kontrolü:**
   - Son 15 dakikalık USDT hacmi, o coinin önceki 15 dakikalık bloklarının **medyan hacminin en az `1.3x` katı** olmalıdır (`MIN_VOL_MEDIAN_MULT=1.3`).
   - Boş/ölü tahta koruması: `vol15 >= $1,000`, `vol24h >= $50,000`, `spread <= %1.0`.
3. **Fake Pump Tespiti ve Takip Listesi (`data/fake_pumps.json`):**
   - Bayat tepe (`tepeden düşüş > %1.5`), fitil dump (`üst fitil > %55`), kırmızı giriş mumu (`close < open`), hacim yetersizliği (`< 1.3x medyan`), yüksek spread veya BTC `-1.5%` çöküş rejiminde sinyal engellenir.
   - Elenen hareketler `fake_pumps.json` ve `RAPOR.md` içinde takip edilip sonraki 12 saatteki gerçek fiyat değişimiyle doğrulanır.
4. **12 Saat Cooldown (`COOLDOWN_MINUTES=720`):**
   - Herhangi bir coin sinyale takıldıktan sonra **12 saat** boyunca tekrar işleme alınmaz.
5. **Otomatik Delist & Kötü Haber Blokajı:**
   - OKX `instruments` (`state != live` veya `expTime != ""`) ve `support/announcements` delist/trading-updates duyurularındaki pariteler otomatik engellenir.

