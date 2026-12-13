# 🐋 DeFi Radar: Solana Balina Kopyalama Botu (Sanal Para)

Büyük paralı cüzdanların henüz borsalarda olmayan, yeni çıkmış Solana coinlerine girişini yakalar.
Bot onların yaptığını **sanal parayla** kopyalar: balina alınca alır, balina sattığı oranda satar.

> ⚠️ Bu sürüm **gerçek para kullanmaz**, cüzdan anahtarı istemez. Sadece test ve gözlem içindir.

## Nasıl çalışır (v2)

Her çalışma yaklaşık 7,5 dakika sürer. Bot bu sürede döngü halinde çalışır:

1. **Tarama:** Solana'daki trend (son 5 dk ve 1 saat) ve yeni havuzları alır, son 1 saatte en çok hacim yapanlardan başlayarak tek tek tarar. Bir çalışmada onlarca havuz taranır.
2. **Balina davranışı:** Tek cüzdanın son 2 saatte ≥ 5.000$ alım yaptığı coinleri arar. Şu durumlarda sinyal elenir:
   - Balina zaten satıyorsa.
   - İşlem fiyatları tutarsızsa ya da hacim likiditenin 60 katını aşıyorsa (sahte hacim şüphesi).
   - Fiyat balinanın giriş ortalamasından %40'tan fazla yükselmişse (geç kalındı).
3. **Coin güvenliği:** Honeypot, açık mint/freeze yetkisi, en büyük 10 cüzdanın payı (> %50), geliştiricinin payı (> %15), düşük GeckoTerminal puanı, balinanın coinin yaratıcısı olması.
4. **Cüzdan:** Toplam ≥ 50.000$ olmalı ve balina aldığının en az %70'ini hâlâ tutuyor olmalı. Daha önce iki kez zarar ettiren balina bir daha kopyalanmaz.
5. **Güven puanı (0-100):** Alım büyüklüğü, cüzdan büyüklüğü, taze cüzdan, aynı coinde birden fazla balina, balinanın girişine yakınlık, likidite ve balinanın geçmiş karnesinden hesaplanır. Puana göre 6$, 10$ ya da 15$ ile girilir; 40'ın altı girilmez. Kasanın %15'i her zaman nakitte durur.
6. **Çıkışlar** (pozisyonlar ~60 saniyede bir kontrol edilir):
   - Balina sattığı oranda bot da satar, balina çıkınca bot da çıkar. Balina ekleme yaparsa bot da 5$ ekler (en fazla 2 kez).
   - Fiyat maliyetin 2 katına çıkınca yarısı satılır (ana para cebe girer).
   - 1,6 kattan sonra fiyat zirveden %35 düşerse kalan satılır (kâr korunur).
   - %50 zararda stop-loss, likidite %60 düşerse rug çıkışı, 10 gün dolunca kapanış.
7. **İzlenen cüzdanlar:** Bot gerçek bir balinayı bulduğunda (fiyat çoktan kaçmış olsa bile) cüzdanını izleme listesine alır (en fazla 20). Bu cüzdanlar her ~90 saniyede kontrol edilir; yeni bir coine 1.500$ üstü alım yaptıklarında bot dakikalar içinde, balinanın fiyatına yakın girer.
8. **Filtre karnesi:** Elenen ve yer/nakit olmadığı için girilmeyen coinler 48 saat gölgede izlenir. Panelde filtrelerin botu gerçekten koruyup korumadığı görülür.

Sanal işlemlerde %1 komisyon, 0,05$ sabit ücret ve likiditeye göre fiyat kayması hesaba katılır.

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
| `islem_dusuk_usd` / `islem_orta_usd` / `islem_yuksek_usd` | Güven puanına göre giriş miktarları |
| `max_kovalama_yuzde` | Fiyat balinanın girişinden bu kadar yükseldiyse girilmez |
| `kar_al_kat` | Fiyat kaç kat olunca yarısı satılsın |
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
