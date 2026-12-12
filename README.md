# OKX Pump Alarmı (GitHub Actions)

`coins.txt` içindeki coinleri her 5 dakikada OKX'ten tarar. Herhangi bir 15 dakikalık
pencerede dipten %5+ yükseliş olursa Telegram (ve opsiyonel e-posta) bildirimi gönderir.
Bilgisayar kapalıyken de GitHub sunucularında çalışır — ücretsiz.

## Kurulum (bir kerelik, ~5 dk)

1. **github.com** → sağ üst **+** → **New repository**
   - Ad: `pump-alarm` · **Public** seçin (public depolarda Actions süresi sınırsız ve ücretsizdir;
     token/şifreler *Secrets*'ta gizli kalır, kodda yer almaz).
2. Depo sayfasında **uploading an existing file** → bu klasördeki her şeyi sürükleyip bırakın
   (`.github` klasörü dahil — Finder'da gizli dosyaları görmek için `Cmd+Shift+.`) → **Commit**.
3. **Settings → Secrets and variables → Actions → New repository secret**:
   | Ad | Değer |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | BotFather token'ı |
   | `TELEGRAM_CHAT_ID` | Telegram chat id |
   | `SMTP_USER` *(ops.)* | Gönderen Gmail adresi |
   | `SMTP_APP_PASSWORD` *(ops.)* | Gmail uygulama şifresi |
4. Aynı sayfada **Variables** sekmesi *(opsiyonel)*: `EMAIL_TO`, `THRESHOLD_PCT` (5),
   `WINDOW_MINUTES` (15), `COOLDOWN_MINUTES` (60).
5. **Actions** sekmesi → workflow'ları etkinleştirin → **Pump Alarmi → Run workflow**
   → `test` kutusunu işaretleyin → Telegram'a test mesajı gelmeli.

## Bilinmesi gerekenler
- GitHub zamanlanmış işleri yoğunlukta **birkaç dakika geciktirebilir**. Script her çalışmada
  son çalıştırmadan bu yana geçen tüm 1 dk'lık mumları kontrol ettiği için arada kaçan pump olmaz.
- Aynı coin için 60 dk içinde tekrar bildirim gelmez.
- Listeyi güncellemek için `coins.txt` dosyasını GitHub üzerinden düzenleyin.
- `Keepalive` işi ayda bir commit atar (GitHub 60 gün işlem olmayan depolarda zamanlayıcıyı durdurur).
- Durdurmak için: Actions → Pump Alarmi → `···` → **Disable workflow**.

