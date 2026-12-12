# 🐋 DeFi Radar: Solana Balina Kopyalama Botu (Sanal Para)

Büyük paralı cüzdanların henüz borsalarda olmayan, yeni çıkmış Solana coinlerine girişini yakalar.
Bot onların yaptığını **sanal parayla** kopyalar: balina alınca alır, balina sattığı oranda satar.

> ⚠️ Bu sürüm **gerçek para kullanmaz**, cüzdan anahtarı istemez. Sadece test ve gözlem içindir.

## Nasıl çalışır

1. Her 10 dakikada bir GitHub Actions botu çalıştırır.
2. GeckoTerminal'den Solana'daki **trend** ve **yeni** havuzları alır. Filtreler: likidite ≥ 30.000$, 30 günden genç, SOL/USDC/USDT çifti.
3. Bu havuzlarda tek cüzdandan toplam **≥ 20.000$** alım arar.
4. **Coin kontrolü:** Honeypot, açık mint/freeze yetkisi, en büyük 10 cüzdanın payı (> %50 ise elenir), coini çıkaranın kendisi mi, CoinGecko'da kayıtlı eski coin mi (borsada olma ihtimali).
5. **Cüzdan kontrolü:** Cüzdanda SOL + USDC + USDT + bu coin toplamı **≥ 200.000$** olmalı ve coini hâlâ tutuyor olmalı (al-sat yapan botlar elenir). Cüzdan 14 günden yeniyse "taze cüzdan" olarak işaretlenir.
6. Hepsi geçerse sanal **10$** ile alır (başlangıç bakiyesi 100$, aynı anda en fazla 5 coin).
7. Sonraki her çalışmada balinanın elindeki coin miktarına bakar:
   - Balina %40 satarsa bot da %40 satar.
   - Balina tamamen çıkarsa bot da çıkar.
   - Balina zirvesinin %30 üstüne ekleme yaparsa bot 5$ ekler (en fazla 2 kez).
   - Likidite %60 düşerse (rug şüphesi) bot hemen satar.
   - 10 gün dolarsa veya zarar %50ye ulaşırsa bot pozisyonu kapatır.

Sanal işlemlerde %1 komisyon ve likiditeye göre fiyat kayması (slippage) da hesaba katılır.

## Kurulum (bir kerelik)

1. **Repo public olmalı.** Private repoda ücretsiz Actions dakikaları yetmez.
2. **Settings → Actions → General → Workflow permissions →** "Read and write permissions" seç → Save.
3. **Helius anahtarı (ücretsiz, önerilir):** [helius.dev](https://www.helius.dev) adresinde kayıt ol ve API key'i kopyala.
   **Settings → Secrets and variables → Actions → New repository secret** yolunu izle:
   - Ad: `HELIUS_API_KEY`, değer: anahtarın.
   - Anahtar girmezsen bot Solana'nın genel RPC'sini kullanır. O da çalışır ama sık sık limite takılır.
4. **Telegram bildirimi (isteğe bağlı):** `TELEGRAM_TOKEN` ve `TELEGRAM_CHAT_ID` secret'larını ekle.
5. **Panel:** **Settings → Pages →** Source: "Deploy from a branch", Branch: `main`, klasör: `/docs` → Save.
   Panel birkaç dakika sonra `https://KULLANICI_ADIN.github.io/defi-radar/` adresinde açılır.
6. **Actions** sekmesi → **DeFi Radar Bot** → **Run workflow** ile ilk çalıştırmayı elle başlat.

## Ayarlar

`config.json` dosyasını GitHub'da kalem ikonuyla düzenle:

| Ayar | Anlamı |
|---|---|
| `baslangic_bakiye_usd` | Sanal başlangıç parası (100$) |
| `islem_basi_usd` | Her yeni coine girilecek miktar |
| `min_balina_alim_usd` | Bir cüzdanın o coine en az ne kadar alım yapması gerektiği |
| `min_balina_cuzdan_usd` | Cüzdanın toplam en az değeri |
| `min_likidite_usd` | Havuzdaki en az likidite |
| `max_top10_yuzde` | En büyük 10 cüzdanın payı bunun üstündeyse coin elenir |
| `stop_loss_yuzde` | 0 = kapalı. Örneğin 50 yazarsan pozisyon %50 düşünce satılır |
| `max_tutma_gun` | Pozisyonun en fazla kaç gün tutulacağı |

**Sıfırlama:** Actions → DeFi Radar Bot → Run workflow → kutuya `evet` yaz.

## Bilinen sınırlar

- GitHub'ın zamanlayıcısı bazen 10-20 dakika gecikir. Gerçek bot bu kadar geç kalırsa fiyatı kaçırır. Sanal sonuçlar bu gecikme payıyla birlikte okunmalı.
- Balina coinlerini başka bir cüzdana taşırsa bot bunu satış sanar.
- GeckoTerminal ücretsiz limiti dakikada ~10 istek. Bot bu yüzden her çalışmada 4 havuz tarar ve sırayla döner.
