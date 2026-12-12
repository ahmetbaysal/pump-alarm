# OKX Pump Alarmı & K/Z Simülasyonu (GitHub Actions)

[![Günlük Rapor](https://img.shields.io/badge/Rapor-RAPOR.md-blue)](RAPOR.md)

`coins.txt` dosyasındaki coinleri her 5 dakikada bir OKX'ten tarar. Herhangi bir
15 dakikalık pencerede fiyat, pencerenin en düşük noktasından **%5'ten fazla**
yükselirse Telegram'a bildirim gönderir ve aynı anda sanal **$1,000** yatırım açıp
**+%10 Kar Al / -%2 Stop Loss** performansını takip eder. Sabahları Telegram'a
günlük K/Z özeti yollar, tüm işlemleri ve grafiği [`RAPOR.md`](RAPOR.md)
dosyasında görselleştirir.

![Simülasyon Kâr/Zarar Grafiği](data/equity_curve.svg)

---

## Neyi Değiştirmek İstediğimde Ne Yapmalıyım?

| Ne değiştirmek istiyorsun? | Nereden ve nasıl yapılır? |
|---|---|
| **Coin eklemek / çıkarmak** | GitHub'da [`coins.txt`](coins.txt) dosyasını aç → sağ üst kalem (**Edit**) simgesine bas → coin ekle/sil (örn. `OKX:BTCUSDT,`) → **Commit changes** de. Bir sonraki 5.5 saatlik devirde otomatik geçerli olur (hemen geçerli olsun istersen Actions'ta çalışan işi iptal edip yeniden başlat). |
| **Artış oranını değiştirmek** *(örn. %5 yerine %3 veya %7)* | Repo **Settings → Secrets and variables → Actions → Variables** sekmesi → **New repository variable** → Ad: `THRESHOLD_PCT`, Değer: `3` (veya `7`). |
| **Zaman penceresini değiştirmek** *(örn. 15 dk yerine 30 dk)* | **Variables** sekmesi → Ad: `WINDOW_MINUTES`, Değer: `30`. |
| **Aynı coin için tekrar alarm süresini değiştirmek** *(varsayılan 60 dk)* | **Variables** sekmesi → Ad: `COOLDOWN_MINUTES`, Değer: `30` (veya `120`). |
| **Günlük "çalışıyor" özet saatini değiştirmek / kapatmak** *(varsayılan 09:00 TSİ)* | **Variables** sekmesi → Ad: `HEARTBEAT_HOUR`, Değer: `21` (saat 21:00 için) veya `-1` (tamamen kapatmak için). |
| **Simülasyon tutarı / TP / SL / komisyon değiştirmek** *(varsayılan $1,000 · +%10 · -%2)* | **Variables** sekmesi → `SIM_TRADE_USD` (`1000`), `SIM_TP_PCT` (`10`), `SIM_SL_PCT` (`2`), `SIM_FEE_PCT` (`0`, örn. `0.1` borsa komisyonu). |
| **K/Z raporunu ve grafiği görmek** | Depodaki [`RAPOR.md`](RAPOR.md) dosyasını aç; ham veriler [`data/sim_trades.json`](data/sim_trades.json) ve [`data/sim_trades.csv`](data/sim_trades.csv) içindedir. |
| **Tarama sıklığını değiştirmek** *(varsayılan 5 dk = 300 sn)* | [`.github/workflows/pump-alarm.yml`](.github/workflows/pump-alarm.yml) dosyasında `--loop 340 --every 300` satırındaki `300` değerini saniye cinsinden değiştir (örn. 3 dk için `180`). |
| **Telegram bot token veya Chat ID değiştirmek** | **Settings → Secrets and variables → Actions → Secrets** sekmesi → `TELEGRAM_BOT_TOKEN` veya `TELEGRAM_CHAT_ID` yanındaki kalem (**Update**) simgesine basıp yeni değeri kaydet. |
| **Alarmı geçici olarak durdurmak** | **Actions → Pump Alarmi → `···` → Disable workflow**. Ardından hâlâ çalışan bir iş varsa üzerine girip sağ üstten **Cancel workflow**'a bas. |
| **Alarmı yeniden başlatmak** | Eğer devre dışıysa önce **Enable workflow**'a bas; ardından **Run workflow** düğmesine tıkla (`test` ve `once` kutularını boş bırak). |
| **Tarama kayıtlarını / hataları görmek** | **Actions → Pump Alarmi** → en üstteki çalışmaya tıkla → **scan** → **Sürekli tarama döngüsü** adımını aç. |
| **Bağlantıyı test etmek** | **Actions → Pump Alarmi → Run workflow** → `test` kutusunu işaretle → **Run workflow**. Döngüyü bozmadan Telegram'a test mesajı atar. |

> **Not:** **Variables** veya **Secrets** üzerinden yaptığın değişiklikler bir sonraki 5.5 saatlik döngü devrinde otomatik devreye girer. Hemen devreye girmesini istersen çalışan işi **Cancel** edip **Run workflow** ile yeniden başlatabilirsin.

---

## TradingView Linkini Mobil Uygulamada Açma

Telegram botları güvenlik kısıtı gereği yalnızca `https://` bağlantıları gönderebilir; doğrudan uygulama açan özel adreslere (`tradingview://` gibi) Telegram izin vermez ve TradingView'ın da resmi bir özel URL şeması yoktur.

Linke dokunduğunda web sitesi yerine doğrudan **TradingView mobil uygulamasının** açılması için telefonundaki Telegram ayarını değiştirmen yeterli:
- **Android:** Telegram → **Ayarlar → Sohbet Ayarları → Uygulama İçi Tarayıcı** (*In-App Browser*) seçeneğini **kapat**.
- **iPhone (iOS):** Telegram → **Ayarlar → Veri ve Depolama** (veya Sohbet Ayarları) → **Bağlantıları Şurada Aç** (*Open Links In*) → **Safari** seç (veya Telegram tarayıcısı açıldığında üstteki/alttaki **TradingView'da Aç** düğmesini kullan).

---

## Nasıl Çalışır?
- GitHub'ın `schedule` zamanlayıcısı 5 dakikalık işleri sıkça atladığı için iş akışı **kendi kendini devreden sürekli döngü** şeklinde çalışır.
- Her çalışma 340 dakika (~5.5 saat) boyunca her 5 dakikada bir 1 dakikalık mumları tarar, durumu (`state.json`) önbelleğe kaydeder ve bitmeden önce bir sonraki çalışmayı `workflow_dispatch` ile sıraya alır.
- `schedule` (6 saatte bir) yalnızca zincir koparsa yedek kurtarma olarak durur.
- `Keepalive` işi ayda bir küçük bir commit atarak GitHub'ın zamanlanmış yedek işini aktif tutar.

## Uzun Vadeli Çalışma ve Sağlık Kontrolü
- **Sistemin hayatta olduğunu anlama:** Her gün **09:00 (TSİ)** civarı Telegram'a günlük özet mesajı gelir. O mesaj geliyorsa taramalar kesintisiz devam ediyor demektir.
- **Geçici kesintiler:** OKX API'de kısa bakım olursa tarama döngüsü kırılmaz; 5 dakikada bir tekrar dener. Kesinti uzarsa en fazla 3 saatte bir Telegram'dan uyarı verir.
- **Kaynak limitleri:** Depo `public` olduğu için GitHub Actions dakikası ücretsiz ve sınırsızdır. `state.json` 24 saatten eski kayıtları otomatik temizler; `RAPOR.md` son 100 işlemi gösterir.
- **Yıllık bakım notları:** Birkaç yılda bir GitHub eski action sürümlerini (ör. `@v6`) güncelleyebilir veya `coins.txt` içindeki delist olmuş coinleri yenilemek isteyebilirsin.
