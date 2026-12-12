# OKX Pump Alarmı (GitHub Actions)

`coins.txt` içindeki coinleri her 5 dakikada OKX'ten tarar. Herhangi bir 15 dakikalık
pencerede dipten %5+ yükseliş olursa Telegram bildirimi gönderir.
Bilgisayar kapalıyken de tamamen GitHub Actions üzerinde ücretsiz çalışır.

## Nasıl Çalışır?
- GitHub'ın `schedule` zamanlayıcısı 5 dakikalık işleri sıkça atladığı veya geç
  başlattığı için iş akışı **kendi kendini devreden sürekli döngü** şeklinde çalışır.
- Her çalışma 340 dakika (~5.5 saat) boyunca her 5 dakikada bir tarama yapar,
  durumu (`state.json`) önbelleğe kaydeder ve bitmeden hemen önce bir sonraki
  çalışmayı `workflow_dispatch` ile sıraya alır.
- `schedule` (6 saatte bir) yalnızca zincir koparsa yedek kurtarma olarak durur.
- Günde bir kez saat 09:00 (TSİ) civarında Telegram'a "sistem çalışıyor" özeti atar.

## Kurulum (bir kerelik)

1. **Settings → Secrets and variables → Actions → Secrets**:
   - `TELEGRAM_BOT_TOKEN`: BotFather token'ı
   - `TELEGRAM_CHAT_ID`: Telegram chat id
2. Aynı sayfada **Variables** sekmesi *(opsiyonel)*:
   - `THRESHOLD_PCT` (varsayılan `5`)
   - `WINDOW_MINUTES` (varsayılan `15`)
   - `COOLDOWN_MINUTES` (varsayılan `60`)
   - `HEARTBEAT_HOUR` (varsayılan `9`, kapatmak için `-1`)
3. **Actions → Pump Alarmi → Run workflow** ile döngüyü başlatın.
   - `test`: Sadece Telegram test mesajı atar, döngü başlatmaz.
   - `once`: Tek tarama yapar, zincir başlatmaz.
   - İkisi de boş bırakılırsa 7/24 sürekli tarama döngüsü başlar.

## Durdurma ve Güncelleme
- Durdurmak için: **Actions → Pump Alarmi → `···` → Disable workflow** (ve varsa çalışan işi **Cancel** edin).
- Coin listesini güncellemek için `coins.txt` dosyasını düzenleyip `main` dalına commit atın.
