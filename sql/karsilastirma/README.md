# İki veritabanı karşılaştırma sorguları (MySQL Workbench)

Bu klasördeki sorgular, aynı normal şemaya aktarılmış iki veritabanını yan yana gösterir.
Biri bizim sistemin, diğeri öteki sistemin verisidir. Hiçbir taraf referans değildir:
"yalniz_bizde" ve "yalniz_digerde" yalnız satırın hangi veritabanında bulunduğunu belirtir,
doğru ya da yanlış anlamına gelmez.

Sorguların hepsi salt okunurdur; yalnız `SELECT` içerirler, hiçbir tabloyu değiştirmezler.

| Dosya | Ne gösterir |
|---|---|
| `01_makale_tablo_sayilari.sql` | Her makale ve ilişki tablosu için iki veritabanındaki satır sayısı |
| `02_ayni_kanit_cumlesi.sql` | Aynı makale ve tabloda kanıt cümlesi birebir aynı olan satır çiftleri |
| `03_yalniz_bir_tarafta_kanit.sql` | Kanıt cümlesi yalnız bir veritabanında geçen satırlar |

## Çalıştırma

1. Workbench'te iki veritabanını da görebilen bir bağlantı açın. Okuma yetkisi yeterlidir.
2. Sorgu dosyasını açın (**File → Open SQL Script**).
3. Yer tutucuları veritabanı adlarıyla değiştirin (**Edit → Find and Replace**, Ctrl+H):
   - `{{BIZIM_DB}}` → bizim veritabanının adı
   - `{{DIGER_DB}}` → diğer veritabanının adı

   Dosyayı kaydetmeyin, ya da kaydedecekseniz bir kopyasını kaydedin. Böylece yer tutucular depoda kalır.
4. Sorguyu çalıştırın (Ctrl+Shift+Enter). Sonuç tablosunu **Export** ile CSV olarak alabilirsiniz.

## Python karşılaştırmasıyla farkı

Bu sorgular yalnız birebir aynı kanıt cümlesine bakar (baştaki ve sondaki boşluk dışında).
Python karşılaştırması daha geniş eşleşir, bu yüzden sayılar farklı çıkabilir:

- kanıt cümlesini normalize eder (büyük/küçük harf, noktalama, boşluk);
- biri diğerini içeren kanıtları da eşleştirir;
- satırdaki varlıkları id ile değil, sözlük eşleşmesiyle kurulan ortak anahtarla karşılaştırır;
- ortak satırlarda alan uyumunu da raporlar (sayfa, bağlam, hastalık bağlantısı, sonuçta deger / ci95 / p).

Python ile aynı iki veritabanını karşılaştırmak için (yalnız `SELECT` çalıştırır):

```
python -m src.normal_karsilastir hepsi --mysql BIZIM_DB DIGER_DB --cikti-dizini data/review/karsilastirma
```

Dosyalardan karşılaştırmak için:

```
python -m src.normal_karsilastir hepsi --bizim-json data/review/normal/sozluk.json \
    --bizim-iliski-json <normal_iliski çıktısı> --diger-sql sql/kardiyo_tam_metin_6_normal.sql \
    --cikti-dizini data/review/karsilastirma
```
