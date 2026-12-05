"""Otomatik klinik sonuç kayıtlarının (src.sonuc_cikarim) ortak şemanın sonuc tablosuna güvenli aktarımı.

Şema DEĞİŞMEZ: yalnız sonuc'un mevcut sütunları yazılır. hastalik_id / tedavi_id / tani_id yalnız sözlük arayüzüyle
(src.sonuc_baglanti) çözülmüşse dolu, aksi halde NULL. Çözülmüş ama hedef sözlük tablosunda bulunmayan kimlik sessizce
NULL yapılmaz: plan 'eksik_kimlik' listesinde raporlar, aktarım durur. Üretim aktarımı yalnız RAG modunun kayıtlarını okur (parser-only
çıktısı ayrı klasördedir ve Türkçe olcut zorunlu değildir). Mevcut satırlarla mükerrer kayıt oluşmaz:
  - Eşleşme anahtarı: makale_id + kanıt (biçim farkı yok sayılır) + sayısal imza (etki_turu, deger, p).
  - Aynı kanıt ve aynı değer -> 'mevcut' (yazılmaz). Mevcut satırın NULL alanları yeni kayıtta doluysa 'tamamla':
    yalnız NULL sütunlar, `WHERE <sütun> IS NULL` ile güncellenir (dolu değer asla ezilmez).
  - Aynı kanıt, mevcut satırın deger'i NULL: kanıttaki yeni kayıtlardan etken / ölçüt sözcükleri en iyi örtüşen TEK
    kayıt o satırı tamamlar; diğerleri (ör. aynı satırın multivariate sonucu) yeni satır olur.
  - Mevcut satırın olcut'u analiz türü belirtiyorsa (tek / çok değişkenli) farklı analizdeki kayıtla eşleşmez.
  - Birden çok aday satır eşit puanla eşleşiyorsa -> 'belirsiz' (ne yazılır ne tamamlanır, raporlanır).
  - Niteliksel / değersiz kayıt, kanıt cümlesi mevcut bir satırda zaten varsa yeni satır olmaz: klinik terimi örtüşen
    satır başka kayıtla eşleştiyse 'mevcut' (kapsanıyor), hiçbir satırla örtüşmüyorsa 'belirsiz' (aynı cümlenin farklı
    ifadesi mi yeni bulgu mu otomatik ayırt edilemez).
  - Aynı kanıt, aynı değer ama farklı dolu alan (ör. p farkı) -> 'catisma' (yazılmaz, raporlanır).
  - Aynı hücre, farklı gösterim (hucre_eslesmesi): yeni kaydın değeri aynı kanıttaki bir satırın değeriyle aynı hücre
    bilgisinin başka yazımıysa ('13%' ile '4 (13%)', ya da aynı çekirdek sayı) ve o sayı / yüzde kanıt satırında TEK
    kez geçiyorsa yeni satır açılmaz -> 'mevcut' (ayrıntı 'ayni_hucre'). Sayı satırda birden çok kez geçiyorsa (başka
    grup / ölçüt / zaman aralığında aynı değer) -> 'belirsiz'; aynı hücre ama farklı dolu istatistik türü -> 'catisma'.
    Yalnız sayısal benzerlikle (farklı kanıt satırı, farklı yüzde) birleştirme yapılmaz.
  - Sonuc tablosuna uygun olmayan kayıt (sonuc_cikarim.sonuc_uygunluk_hatalari: ör. yöntemin değerlendirme yeteneği)
    -> 'reddedilen'.
  - Yeni kayıt -> makale başına mevcut en büyük satir_no'dan sonra 'ekle'. Yeni satırdan önce: yapısal tablo kaydının
    bilgi sınıfı literatur_ozeti ise baglam 'literatür' (sonuc_cikarim.literatur_baglami; alıntılanan çalışma kaynakta
    gösterilemiyorsa 'reddedilen'); tablo bölümü (zaman aralığı / ölçüm koşulu) olcut'a eklenir
    (sonuc_olcut_tr.bolum_eki). Standart komutta tablo bölümü PDF'ten belirlenemeyen tablo kaydı yeni satır olmaz.
  - --baglantisiz: hastalik_id / tani_id / tedavi_id plana hiç girmez (yeni satırda NULL, tamamlama yok); bağlantılar
    bağlantı modülünün sorumluluğundadır.
Yazım tek transaction; hedef veritabanı normal_sema.hedef_denetle'den geçmeli (üretim / kaynak veritabanı yasak).
Yalnız üretim doğrulayıcısının kabul ettiği kayıtlar (k['dogrulama']['kabul']) plana girer.
Varsayılan kuru çalıştırmadır (plan JSON'u): mevcut satırlar --mevcut verilmezse canlı hedeften salt okunur transaction
ile okunur (plan her zaman güncel veritabanına göre). --rollback-testi: aynı yazım ifadeleri gerçek transaction'da
çalışır, satır sayıları denetlenir, geri alınır. Kalıcı yazım yalnız --yaz ile.
Aktarım dışı kararlar (AKTARIM_DISI, veri dosyası) ve ilişki modülünün NULL kararları (kilitli) her çalıştırmada uygulanır:
bu alanlar plana girmez; elle hazırlanmış bir plan bunları içerse bile yaz() reddeder.

    python -m src.sonuc_aktarim                      # canlı hedefe göre plan (yazım yok)
    python -m src.sonuc_aktarim --rollback-testi     # gerçek transaction + geri alma
"""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from src import normal_sema as NS
from src.sonuc_cikarim import (SUTUN_SINIRI, _karsilastir, _sayi_anahtari, dogrula, kanitta, literatur_baglami,
                               sonuc_uygunluk_hatalari)
from src.sonuc_istatistik import p_kaynakta
from src.sonuc_olcut_tr import bolum_eki

SONUC_SUTUNLARI = ('makale_id', 'satir_no', 'hastalik_id', 'tedavi_id', 'tani_id', 'olcut', 'etki_turu', 'deger',
                   'ci95', 'p', 'yon', 'baglam', 'kanit_sayfa', 'kanit_cumle')
TAMAMLANABILIR = ('etki_turu', 'deger', 'ci95', 'p', 'yon')
ILISKI_CIKTISI = 'data/normal/aktarim/iliski_null_tamamlama_4.json'   # sonuc tablosunu kuran son ilişki çıktısı
BAGLANTI_ALANLARI = {'hastalik_id': ('hastalik', 'hastalik'), 'tani_id': ('tani', 'tani'),
                     'tedavi_id': ('tedavi', 'tedavi')}          # sütun -> (sözlük tablosu, gerekçe anahtarı)
# Aktarım dışı kararlar (veri dosyası; kodda makaleye özel kural yok): bu (makale_id, satir_no, sütun) alanları
# otomatik doldurulmaz. Standart komut her zaman okur; plan ve yazım ikisi de uygular.
AKTARIM_DISI = 'data/clinical/sonuc_aktarim_disi.json'
AKTARIM_DISI_BICIMI = 'sonuc-aktarim-disi-v1'


def aktarim_disi_oku(yol=AKTARIM_DISI):
    """{(makale_id, satir_no, sütun)}. Dosya yoksa ya da biçim / sütun hatalıysa NormalSemaHatasi: koruma sessizce
    devre dışı kalmaz (karar yoksa dosya boş 'kararlar' listesiyle bulunur)."""
    p = Path(yol)
    if not p.is_file():
        raise NS.NormalSemaHatasi(f'aktarım dışı karar dosyası bulunamadı: {p} (aktarım durduruldu)')
    data = json.loads(p.read_text(encoding='utf-8'))
    if data.get('bicim') != AKTARIM_DISI_BICIMI:
        raise NS.NormalSemaHatasi(f"aktarım dışı karar biçimi {data.get('bicim')!r}, beklenen {AKTARIM_DISI_BICIMI!r}")
    out = set()
    for x in data.get('kararlar') or []:
        if x.get('alan') not in set(TAMAMLANABILIR) | set(BAGLANTI_ALANLARI) or not x.get('makale_id') \
                or not str(x.get('satir_no', '')).isdigit():
            raise NS.NormalSemaHatasi(f'geçersiz aktarım dışı karar: {x}')
        out.add((x['makale_id'], int(x['satir_no']), x['alan']))
    return frozenset(out)


def _haric_uygula(plan, haric):
    """Plandaki tamamlamalardan aktarım dışı alanları çıkarır (boşalan tamamlama düşer); çıkarılanlar raporlanır."""
    plan['aktarim_disi'], kalan = [], []
    for t in plan['tamamla']:
        pk = (t['pk'][0], int(t['pk'][1]))
        for alan in [a for a in t['degerler'] if (*pk, a) in haric]:
            plan['aktarim_disi'].append({'pk': list(pk), 'alan': alan, 'deger': t['degerler'].pop(alan)})
        if t['degerler']:
            kalan.append(t)
    plan['tamamla'] = kalan


def baglanti_degeri(k, alan, kimlikler=None):
    """Kaydın bağlantı kimliği yalnız şunlar sağlanırsa kullanılır: kimlik dolu, bağlantının kanıt gerekçesi
    kayıtlı (sonuc_baglanti.baglantilari_coz: kanıt desteği olmadan kimlik atanmaz) ve kimlik hedef sözlük tablosunda
    var (yabancı anahtar). Aksi halde None (bağlantı yazılmaz)."""
    v = k.get(alan)
    tablo, neden = BAGLANTI_ALANLARI[alan]
    if v is None or not (k.get('baglanti_nedenleri') or {}).get(neden):
        return None
    if kimlikler is not None and v not in kimlikler.get(tablo, set()):
        return None                                      # plan_olustur bunu 'eksik_kimlik' olarak raporlar; plan yazılamaz
    return v


def eksik_kimlikler(kayitlar, kimlikler):
    """Kanıt gerekçeli, NULL olmayan ama hedef sözlük tablosunda bulunmayan bağlantı kimlikleri. Bunlar sessizce NULL
    yapılmaz: plan_denetle hata verir, yazım durur. Kanıta göre bilinçli NULL (kimlik yok ya da gerekçe yok) eksik
    sayılmaz."""
    if kimlikler is None:
        return []
    out = []
    for k in kayitlar:
        for alan, (tablo, neden) in BAGLANTI_ALANLARI.items():
            v = k.get(alan)
            if v is not None and (k.get('baglanti_nedenleri') or {}).get(neden) \
                    and v not in kimlikler.get(tablo, set()):
                out.append({'makale_id': k.get('makale_id'), 'sayfa': k.get('sayfa'), 'alan': alan, 'tablo': tablo,
                            'kimlik': v, 'kanit_cumle': k.get('kanit_cumle')})
    return out


def sonuc_satiri(k, satir_no, kimlikler=None):
    return {'makale_id': k['makale_id'], 'satir_no': satir_no,
            'hastalik_id': baglanti_degeri(k, 'hastalik_id', kimlikler),
            'tedavi_id': baglanti_degeri(k, 'tedavi_id', kimlikler),
            'tani_id': baglanti_degeri(k, 'tani_id', kimlikler), 'olcut': bolum_eki(k['olcut'], k),
            'etki_turu': k.get('etki_turu'), 'deger': k.get('deger'),
            'ci95': k.get('ci95'), 'p': k.get('p'), 'yon': k.get('yon'), 'baglam': k.get('baglam'),
            'kanit_sayfa': str(k['sayfa'])[:SUTUN_SINIRI['kanit_sayfa']], 'kanit_cumle': k['kanit_cumle']}


def _cekirdek(deger):
    """Değerin ana sayısı ('0.755 ± 0.072' -> '0.755'; '**1.851**' -> '1.851'); sayı yoksa metnin kendisi."""
    s = _sayi_anahtari(deger)
    m = re.match(r'^[<>≤≥]?-?[\d.,]+%?', s)
    return m.group(0) if m else s


_YUZDE = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*%')
_SAYI = re.compile(r'\d+(?:\.\d+)?')


def _hucre_metni(s):
    s = re.sub(r'\*\*|__|<sup>.*?</sup>|<br\s*/?>', ' ', str(s or ''), flags=re.I)
    return s.replace('−', '-').replace('–', '-')


def hucre_eslesmesi(k, r):
    """Yeni kaydın değeri ile aynı kanıttaki mevcut satırın değeri aynı hücre bilgisini gösterebilir mi ->
    (tür, n) ya da None. tür 'cekirdek': aynı çekirdek sayı ('0.755 ± 0.072' ~ '0.755'); 'gosterim': yazım farklı ama
    ikisinde de tek bir yüzde var, yüzdeler aynı ve sayılardan biri diğerinin alt kümesi ('13%' ~ '4 (13%)',
    '63%' ~ '22<br>(63%)'; '13%' ile '13 (23%)' eşdeğer DEĞİL). n: belirtecin (çekirdek sayı ya da yüzde) kanıt
    satırında geçiş sayısı; n > 1 ise hangi hücre olduğu (grup / ölçüt / zaman aralığı) yalnız değerden ayırt edilemez.
    Karar plan_olustur'dadır: yalnız sayısal benzerlik birleştirme nedeni değildir."""
    a, b = k.get('deger'), r.get('deger')
    if not a or not b:
        return None
    if _cekirdek(a) == _cekirdek(b):
        tur, belirtec = 'cekirdek', _cekirdek(a)
        yuzde = belirtec.endswith('%')
        belirtec = belirtec.rstrip('%')
    else:
        ya, yb = set(_YUZDE.findall(_hucre_metni(a))), set(_YUZDE.findall(_hucre_metni(b)))
        sa, sb = set(_SAYI.findall(_hucre_metni(a))), set(_SAYI.findall(_hucre_metni(b)))
        if not (len(ya) == 1 and ya == yb and (sa <= sb or sb <= sa)):
            return None
        tur, belirtec, yuzde = 'gosterim', ya.pop(), True
    if not belirtec:
        return None
    satir = _hucre_metni(str(r.get('kanit_cumle') or '').split('\n')[0])
    desen = rf'(?<![\d.]){re.escape(belirtec)}' + (r'\s*%' if yuzde else r'(?![\d])')
    n = len(re.findall(desen, satir))
    return (tur, n) if n else None


def hucre_anahtari(k):
    """Yapısal tablo modelinin kayda verdiği değer hücresi çapası (sayfa, satır, sütun, parça); yoksa None."""
    h = ((k or {}).get('hucre') or {}).get('deger')
    return tuple(h) if h else None


def _kanit_anahtari(kanit):
    """Tablo kaydının kanıtı bağlı P satırını da içerebilir: eşleşmede ilk satır (ölçü satırı) esas alınır."""
    return _karsilastir(str(kanit or '').split('\n')[0])


def _kelimeler(s):
    return {w for w in re.findall(r'[a-z0-9%]+', _karsilastir(s)) if len(w) > 1}


_ANALIZ_IPUCU = {'univariate': re.compile(r'tek değişkenli|univariate|univariable|unadjusted', re.I),
                 'multivariate': re.compile(r'çok değişkenli|multivariate|multivariable|adjusted', re.I)}


def kaynak_destegi(alan, r, k):
    """Çakışan alanda hangi değer kanıtla destekleniyor: 'mevcut' / 'yeni' / 'ikisi' / 'hicbiri'. Çakışma hangi
    sonuçta olursa olsun yazılmaz (dolu değer ezilmez); bu yalnız raporlama ve kalite izlemesi içindir. p'de işleç
    ayırt edilir ('< .001' ile '.001' eşdeğer değildir)."""
    def var(deger, kanit):
        return p_kaynakta(deger, kanit) if alan == 'p' else kanitta(deger, kanit)
    m, y = var(r.get(alan), r.get('kanit_cumle')), var(k.get(alan), k.get('kanit_cumle'))
    return {(True, True): 'ikisi', (True, False): 'mevcut', (False, True): 'yeni'}.get((m, y), 'hicbiri')


def satir_analizi(olcut):
    """Mevcut satırın olcut metninden analiz türü; ikisi birden ya da hiçbiri yoksa None."""
    s = str(olcut or '')
    bulunan = {a for a, r in _ANALIZ_IPUCU.items()
               if r.search(re.sub(r'unadjusted', '', s, flags=re.I) if a == 'multivariate' else s)}
    return bulunan.pop() if len(bulunan) == 1 else None


def analiz_uyumlu(k, r):
    a = satir_analizi(r.get('olcut'))
    return a is None or not k.get('analiz') or a == k['analiz']


def kilitli_bos_alanlar(iliski):
    """İlişki modülünün çıktısında (normal_iliski / normal_aktarim plan JSON'u: 'eslesme' + 'inceleme') bir sonuc
    satırının bağlantısı için açıkça verilmiş NULL / ret kararları -> {(makale_id, satir_no, sütun)}. Bu alanlar
    otomatik doldurulmaz (ör. kanıtta birden çok hastalık, farklı yan cümle, karşılaştırma)."""
    if not iliski:
        return set()
    pk = {x['satir_hash']: (x['makale_id'], int(x['satir_no'])) for x in iliski.get('eslesme') or []
          if x.get('tablo') == 'sonuc' and x.get('satir_hash')}
    out = set()
    for x in iliski.get('inceleme') or []:
        if x.get('tablo') != 'sonuc' or x.get('karar') not in ('null', 'ret') or x.get('satir_hash') not in pk:
            continue
        metin = f"{x.get('asama') or ''} {x.get('neden') or ''}"
        for alan, (tablo, _) in BAGLANTI_ALANLARI.items():
            if f'{tablo}_null' in metin or f'{tablo} sözlüğü' in metin:
                out.add((*pk[x['satir_hash']], alan))
    return out


def _bos_baglantilar(k, r, kilitli, kimlikler):
    """Mevcut satırın NULL bağlantı alanlarından kayıtla doldurulabilecekler (dolu bağlantı asla değişmez; farklı
    dolu bağlantı çatışma sayılmaz, mevcut değer korunur)."""
    out = {}
    for alan in BAGLANTI_ALANLARI:
        if r.get(alan) is not None or (r['makale_id'], int(r['satir_no']), alan) in kilitli:
            continue
        v = baglanti_degeri(k, alan, kimlikler)
        if v is not None:
            out[alan] = v
    return out


def sonuc_kimligi(k):
    """Aynı klinik sonucun kimliği: etken, ölçüt, hasta grubu, karşılaştırma, analiz ve etki türü."""
    return tuple(_karsilastir(k.get(a) or '') for a in ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma',
                                                        'analiz', 'etki_turu'))


def _farkli(a, x, y):
    return _cekirdek(x) != _cekirdek(y) if a == 'deger' else _sayi_anahtari(x) != _sayi_anahtari(y)


def _birlestir(plan, hedef, k, satir, kimlikler, pk, kilitli=frozenset()):
    """Aynı sonucun ikinci kaydı: hedef (bekleyen tamamlama değerleri ya da planlanan yeni satır) yalnız satırda VE
    hedefte boş alanlarla genişler; dolu bir değerle çelişen alan varsa hiçbir şey yazılmaz -> 'catisma'."""
    celisen = [a for a in TAMAMLANABILIR if k.get(a) and (hedef.get(a) or satir.get(a))
               and _farkli(a, hedef.get(a) or satir.get(a), k[a])]
    if celisen:
        plan['catisma'].append({'pk': list(pk), 'alanlar': celisen, 'kayit': k, 'neden': 'ayni_sonucun_ikinci_kaydi'})
        return False
    for a in TAMAMLANABILIR:
        if k.get(a) and not satir.get(a) and not hedef.get(a):
            hedef[a] = k[a]
    for a, v in _bos_baglantilar(k, {**satir, **{x: y for x, y in hedef.items() if y is not None}}, kilitli,
                                 kimlikler).items():
        if hedef.get(a) is None:
            hedef[a] = v
    return True


def plan_olustur(kayitlar, mevcut, *, kilitli=frozenset(), kimlikler=None, haric=frozenset(), baglantisiz=False,
                 tablo_bolumu_zorunlu=False):
    """kayitlar: doğrulanmış otomatik kayıtlar; mevcut: sonuc satırları. -> plan sözlüğü.
    kilitli: kilitli_bos_alanlar çıktısı. kimlikler: {tablo: {id}} (canlı sözlük tabloları; yabancı anahtar denetimi).
    haric: aktarim_disi_oku çıktısı; bu alanlar hiçbir tamamlamaya girmez (plan['aktarim_disi']).
    baglantisiz: bağlantı kimlikleri plana girmez (yeni satırda NULL; bağlantı tamamlaması yok).
    tablo_bolumu_zorunlu: tablo bölümü belirlenmemiş ('tablo_bolumu' anahtarı yok) tablo kaydı yeni satır olmaz.
    Girdi kayıtları değiştirilmez (kopya üzerinde çalışılır)."""
    kanita_gore = defaultdict(list)
    en_buyuk = defaultdict(int)
    for r in mevcut:
        kanita_gore[(r['makale_id'], _kanit_anahtari(r.get('kanit_cumle')))].append(r)
        en_buyuk[r['makale_id']] = max(en_buyuk[r['makale_id']], int(r['satir_no']))
    plan = {'ekle': [], 'tamamla': [], 'mevcut': [], 'catisma': [], 'belirsiz': [], 'reddedilen': [],
            'ayni_hucre': []}
    baglanti_disi = 0
    tamamlanan = set()
    kullanilan = set()                                    # her mevcut satır en çok bir otomatik kayıtla eşleşir
    yeni_anahtar = {}                                    # anahtar -> planlanan yeni satır
    kullanan = {}                                        # pk -> o satırla eşleşen (ilk) kaydın sonuç kimliği
    kullanan_hucre = {}                                  # pk -> o satırla eşleşen (ilk) kaydın yapısal hücre çapası
    tamamla_idx = {}                                     # pk -> bekleyen tamamlama değerleri
    dagilim = defaultdict(lambda: defaultdict(int))     # eylem -> doğrulama türü -> kayıt
    izlenen = [a for a in plan]
    onceki = None

    def isle(o):
        if o is None:
            return
        k0, boy = o
        for a in izlenen:
            if len(plan[a]) > boy[a]:
                dagilim[a][(k0.get('dogrulama') or {}).get('tur') or 'yok'] += 1
                return

    for k in kayitlar:
        k = dict(k)
        isle(onceki)
        onceki = (k, {a: len(plan[a]) for a in izlenen})
        if not (k.get('dogrulama') or {}).get('kabul'):
            plan['reddedilen'].append({'neden': 'dogrulayici_kabulu_yok', 'kayit': k})
            continue
        if not k.get('makale_id'):
            plan['reddedilen'].append({'neden': 'makale_id_yok', 'kayit': k})
            continue
        uygunluk = sonuc_uygunluk_hatalari(k)
        if uygunluk:
            plan['reddedilen'].append({'neden': ';'.join(uygunluk), 'kayit': k})
            continue
        if baglantisiz:
            for alan in BAGLANTI_ALANLARI:
                if k.get(alan) is not None:
                    baglanti_disi += 1
                    k[alan] = None
        satirlar = [r for r in kanita_gore.get((k['makale_id'], _kanit_anahtari(k['kanit_cumle'])), [])
                    if analiz_uyumlu(k, r)]
        d, p = _sayi_anahtari(k.get('deger')), _sayi_anahtari(k.get('p'))
        dc = _cekirdek(k.get('deger'))
        ayni = [r for r in satirlar if dc and _cekirdek(r.get('deger')) == dc
                and r.get('etki_turu') in (None, k.get('etki_turu'))]
        if not d and p:
            ayni = [r for r in satirlar if not r.get('deger') and _sayi_anahtari(r.get('p')) == p]
        elif not d:
            # Niteliksel / yalnız yön taşıyan kayıt: aynı kanıtta değersiz ve p'siz, klinik terimleri örtüşen satır.
            hedef = _kelimeler(f"{k.get('etken') or ''} {k.get('olcut_en') or ''} {k.get('olcu') or ''}")
            ayni = [r for r in satirlar if not r.get('deger') and not r.get('p')
                    and hedef & _kelimeler(r.get('olcut'))]
        tukenen = [r for r in ayni if (r['makale_id'], r['satir_no']) in kullanilan]
        ayni = [r for r in ayni if (r['makale_id'], r['satir_no']) not in kullanilan]
        ayni_sonuc = [r for r in tukenen if kullanan.get((r['makale_id'], r['satir_no'])) == sonuc_kimligi(k)]
        if not ayni and len(ayni_sonuc) == 1:
            # Aynı sonucun ikinci kaydı (ör. biri p'siz): yeni satır açılmaz; satırın yalnız boş alanları tamamlanır.
            r = ayni_sonuc[0]
            pk = (r['makale_id'], r['satir_no'])
            hedef = tamamla_idx.get(pk, {})
            once = dict(hedef)
            if _birlestir(plan, hedef, k, r, kimlikler, pk, kilitli):
                if pk not in tamamla_idx and hedef:
                    tamamla_idx[pk] = hedef
                    tamamlanan.add(pk)
                    plan['tamamla'].append({'pk': list(pk), 'degerler': hedef})
                elif hedef == once:
                    plan['mevcut'].append(list(pk))
                else:
                    plan['mevcut'].append(list(pk))      # değerler bekleyen tamamlamaya eklendi
            continue
        if ayni:
            hedef = _kelimeler(f"{k.get('etken') or ''} {k.get('olcut_en') or ''} {k.get('olcut') or ''}")
            puan = sorted(((len(hedef & _kelimeler(x.get('olcut'))), i) for i, x in enumerate(ayni)), reverse=True)
            if len(puan) > 1 and puan[0][0] == puan[1][0]:
                plan['belirsiz'].append({'adaylar': [[x['makale_id'], x['satir_no']] for x in ayni], 'kayit': k})
                continue
            r = ayni[puan[0][1]]
            kullanilan.add((r['makale_id'], r['satir_no']))
            kullanan[(r['makale_id'], r['satir_no'])] = sonuc_kimligi(k)
            kullanan_hucre[(r['makale_id'], r['satir_no'])] = hucre_anahtari(k)
            celisen = [a for a in TAMAMLANABILIR if r.get(a) and k.get(a)
                       and (_cekirdek(r[a]) != _cekirdek(k[a]) if a == 'deger'
                            else _sayi_anahtari(r[a]) != _sayi_anahtari(k[a]))]
            if celisen:
                plan['catisma'].append({'pk': [r['makale_id'], r['satir_no']], 'alanlar': celisen, 'kayit': k,
                                        'kaynak_destegi': {a: kaynak_destegi(a, r, k) for a in celisen}})
                continue
            eksik = {a: k[a] for a in TAMAMLANABILIR if not r.get(a) and k.get(a)}
            eksik.update(_bos_baglantilar(k, r, kilitli, kimlikler))
            if eksik and (r['makale_id'], r['satir_no']) not in tamamlanan:
                tamamlanan.add((r['makale_id'], r['satir_no']))
                tamamla_idx[(r['makale_id'], r['satir_no'])] = eksik
                plan['tamamla'].append({'pk': [r['makale_id'], r['satir_no']], 'degerler': eksik})
            else:
                plan['mevcut'].append([r['makale_id'], r['satir_no']])
            continue
        bos = [r for r in satirlar if not r.get('deger') and not r.get('p')
               and (r['makale_id'], r['satir_no']) not in tamamlanan | kullanilan]
        if bos and (k.get('deger') or k.get('p')):
            hedef = _kelimeler(f"{k.get('etken') or ''} {k.get('olcut_en') or ''} {k.get('olcut') or ''}")
            puan = sorted(((len(hedef & _kelimeler(r.get('olcut'))), i) for i, r in enumerate(bos)), reverse=True)
            if puan[0][0] > 0 and len(puan) > 1 and puan[0][0] == puan[1][0]:
                plan['belirsiz'].append({'adaylar': [[bos[i]['makale_id'], bos[i]['satir_no']] for s_, i in puan
                                                     if s_ == puan[0][0]], 'kayit': k})
                continue
            if puan[0][0] > 0:
                r = bos[puan[0][1]]
                pk = (r['makale_id'], r['satir_no'])
                tamamlanan.add(pk)
                kullanilan.add(pk)
                kullanan[pk] = sonuc_kimligi(k)
                kullanan_hucre[pk] = hucre_anahtari(k)
                tamamla_idx[pk] = {**{a: k[a] for a in TAMAMLANABILIR if not r.get(a) and k.get(a)},
                                   **_bos_baglantilar(k, r, kilitli, kimlikler)}
                plan['tamamla'].append({'pk': list(pk), 'degerler': tamamla_idx[pk]})
                continue
        if not d and satirlar:
            hedef = _kelimeler(f"{k.get('etken') or ''} {k.get('olcut_en') or ''} {k.get('olcu') or ''}")
            ortusen = [r for r in satirlar if hedef & _kelimeler(r.get('olcut'))]
            if ortusen:
                plan['mevcut'].append([ortusen[0]['makale_id'], ortusen[0]['satir_no']])
            else:
                plan['belirsiz'].append({'neden': 'ayni_kanitta_mevcut_satir', 'adaylar': [
                    [r['makale_id'], r['satir_no']] for r in satirlar], 'kayit': k})
            continue
        if d and satirlar:
            # Aynı hücre bilgisi mevcut satırda zaten var mı (kullanılmış satırlar dahil)? Yalnız şu durumlarda:
            #  - gösterim farkı ('13%' ~ '4 (13%)') ve yüzde kanıt satırında tek -> aynı hücre (birden çoksa belirsiz);
            #  - aynı çekirdek değer, değer satırda tek ve farklı dolu istatistik türü -> çatışma;
            #  - aynı çekirdek değer ve aynı hücre: satırı kullanan kayıtla yapısal hücre çapaları eşit, ya da (çapa
            #    karşılaştırılamıyorsa) tablo kanıtında değer satırda tek (tablo satırında tek hücre = tek sütun grubu).
            # Farklı hücre / grup / ölçüt olabilecek her durumda (değer satırda birden çok, çapalar farklı, metin
            # kanıtı) eski akış sürer: yalnız sayısal benzerlik birleştirme nedeni değildir.
            ayni_h, belirsiz_h, catisma_h = [], [], []
            ka = hucre_anahtari(k)
            tablo_kaniti = k.get('kanit_turu') == 'tablo' or str(k.get('kanit_cumle') or '').lstrip().startswith('|')
            for r in satirlar:
                e = hucre_eslesmesi(k, r)
                if not e:
                    continue
                tur, n = e
                rpk = (r['makale_id'], r['satir_no'])
                farkli_tur = bool(r.get('etki_turu') and k.get('etki_turu') and r['etki_turu'] != k['etki_turu'])
                if tur == 'gosterim':
                    (belirsiz_h if n > 1 else catisma_h if farkli_tur else ayni_h).append(r)
                    continue
                if n != 1:
                    continue
                if farkli_tur:
                    catisma_h.append(r)
                elif ka and kullanan_hucre.get(rpk):
                    if kullanan_hucre[rpk] == ka:
                        ayni_h.append(r)
                elif tablo_kaniti:
                    ayni_h.append(r)
            if ayni_h or belirsiz_h or catisma_h:
                adaylar = [[r['makale_id'], r['satir_no']] for r in ayni_h + belirsiz_h + catisma_h]
                if belirsiz_h or len(adaylar) > 1:
                    plan['belirsiz'].append({'neden': 'ayni_deger_kanitta_tekil_degil', 'adaylar': adaylar, 'kayit': k})
                elif catisma_h:
                    plan['catisma'].append({'pk': adaylar[0], 'alanlar': ['etki_turu'], 'kayit': k,
                                            'neden': 'ayni_hucre_farkli_istatistik_turu'})
                else:
                    plan['mevcut'].append(adaylar[0])
                    plan['ayni_hucre'].append({'pk': adaylar[0], 'mevcut_deger': ayni_h[0].get('deger'),
                                               'kayit_deger': k.get('deger'), 'kanit_sayfa': k.get('sayfa')})
                continue
        # Yeni satır öncesi: literatür bağlamı, tablo bölümü, olcut uzunluğu.
        hata = list(literatur_baglami(k))
        if tablo_bolumu_zorunlu and k.get('kanit_turu') == 'tablo' and 'tablo_bolumu' not in k:
            hata.append('tablo_bolumu_belirlenemedi')
        if len(bolum_eki(k['olcut'], k) or '') > SUTUN_SINIRI['olcut']:
            hata.append('olcut_bolum_ekiyle_sutun_sinirini_asiyor')
        if hata:
            plan['reddedilen'].append({'neden': ';'.join(hata), 'kayit': k})
            continue
        anahtar = (k['makale_id'], _karsilastir(k['kanit_cumle']), _karsilastir(bolum_eki(k['olcut'], k)),
                   _cekirdek(k.get('deger')))
        if anahtar in yeni_anahtar:
            # Aynı sonucun ikinci kaydı (aynı kanıt, Türkçe ölçüt ve değer): ikinci satır açılmaz; planlanan satırın
            # boş alanları tamamlanır, çelişki varsa 'catisma'.
            hedef = yeni_anahtar[anahtar]
            if _birlestir(plan, hedef, k, {}, kimlikler, (hedef['makale_id'], hedef['satir_no'])):
                plan['mevcut'].append(None)
            continue
        en_buyuk[k['makale_id']] += 1
        satir = sonuc_satiri(k, en_buyuk[k['makale_id']], kimlikler)
        yeni_anahtar[anahtar] = satir
        plan['ekle'].append(satir)
    isle(onceki)
    _haric_uygula(plan, haric)
    plan['eksik_kimlik'] = [] if baglantisiz else eksik_kimlikler(
        [k for k in kayitlar if (k.get('dogrulama') or {}).get('kabul') and k.get('makale_id')], kimlikler)
    plan['baglanti_disi_alan'] = baglanti_disi
    plan['ozet'] = {a: len(v) for a, v in plan.items() if isinstance(v, list)}
    plan['ozet_dogrulama'] = {a: dict(v) for a, v in dagilim.items()}
    return plan


def plan_denetle(plan):
    """Yazımdan önce son denetim: değer kümeleri, uzunluklar, sütun adları. Hata listesi."""
    hatalar = [f"hedef sözlükte olmayan kimlik: {x['makale_id']} {x['alan']}={x['kimlik']}"
               for x in plan.get('eksik_kimlik') or []]
    for r in plan['ekle']:
        if set(r) != set(SONUC_SUTUNLARI):
            hatalar.append(f'sütun kümesi: {sorted(set(r) ^ set(SONUC_SUTUNLARI))}')
        for alan in ('etki_turu', 'yon', 'baglam'):
            h = NS.deger_hatasi('sonuc', alan, r.get(alan))
            if h:
                hatalar.append(h)
        for alan, sinir in SUTUN_SINIRI.items():
            if r.get(alan) and len(str(r[alan])) > sinir:
                hatalar.append(f'{alan} uzun: {r["makale_id"]}/{r["satir_no"]}')
    for t in plan['tamamla']:
        if not set(t['degerler']) <= set(TAMAMLANABILIR) | set(BAGLANTI_ALANLARI):
            hatalar.append(f'izinsiz tamamlama sütunu: {t["degerler"]}')
        for alan in set(t['degerler']) & set(BAGLANTI_ALANLARI):
            if not isinstance(t['degerler'][alan], int):
                hatalar.append(f'bağlantı kimliği tamsayı değil: {t["pk"]} {alan}')
        for alan in ('etki_turu', 'yon'):
            h = NS.deger_hatasi('sonuc', alan, t['degerler'].get(alan))
            if h:
                hatalar.append(h)
    return hatalar


def yaz(conn, plan, hedef, *, kalici=True, denetim=None, haric=frozenset()):
    """Planı tek transaction'da uygular. Herhangi bir denetim ya da beklenmeyen satır sayısı -> geri alma.
    kalici=False: aynı ifadeler çalışır, denetim(cur) transaction içinde çağrılır, sonra her durumda geri alınır
    (gerçek rollback testi). Dolu alan hiçbir zaman değişmez (UPDATE ... AND alan IS NULL); güncellenen alan sayısı
    plandakinden farklıysa (alan bu arada dolmuşsa) transaction geri alınır. haric (aktarım dışı kararlar) içindeki bir
    alanı güncelleyen plan hiç yazılmaz (transaction açılmaz)."""
    NS.hedef_denetle(hedef)
    hatalar = plan_denetle(plan)
    hatalar += [f"aktarım dışı alan: {t['pk']} {a}" for t in plan['tamamla'] for a in t['degerler']
                if (t['pk'][0], int(t['pk'][1]), a) in haric]
    if hatalar:
        raise NS.NormalSemaHatasi(f'plan denetimi başarısız: {hatalar[:5]}')
    beklenen_alan = sum(len(t['degerler']) for t in plan['tamamla'])
    kullanilan = defaultdict(set)
    for degerler in [r for r in plan['ekle']] + [t['degerler'] for t in plan['tamamla']]:
        for alan, (tablo, _) in BAGLANTI_ALANLARI.items():
            if degerler.get(alan) is not None:
                kullanilan[tablo].add(degerler[alan])
    cur = conn.cursor()
    try:
        cur.execute('START TRANSACTION')
        for tablo, ids in sorted(kullanilan.items()):          # yabancı anahtar: transaction içinde, paylaşımlı kilit
            cur.execute(f'SELECT `{tablo}_id` FROM `{hedef}`.`{tablo}` WHERE `{tablo}_id` IN '
                        f'({", ".join(["%s"] * len(ids))}) FOR SHARE', tuple(sorted(ids)))
            eksik_id = ids - {row[0] for row in cur.fetchall()}
            if eksik_id:
                raise NS.NormalSemaHatasi(f'{tablo} tablosunda olmayan kimlik: {sorted(eksik_id)[:10]}')
        sutunlar = ', '.join(f'`{c}`' for c in SONUC_SUTUNLARI)
        yer = ', '.join(['%s'] * len(SONUC_SUTUNLARI))
        eklenen = 0
        for r in plan['ekle']:
            cur.execute(f'INSERT INTO `{hedef}`.`sonuc` ({sutunlar}) VALUES ({yer})',
                        tuple(r[c] for c in SONUC_SUTUNLARI))
            eklenen += cur.rowcount
        guncellenen = 0
        for t in plan['tamamla']:
            for alan, deger in t['degerler'].items():
                cur.execute(f'UPDATE `{hedef}`.`sonuc` SET `{alan}` = %s '
                            f'WHERE `makale_id` = %s AND `satir_no` = %s AND `{alan}` IS NULL',
                            (deger, t['pk'][0], t['pk'][1]))
                guncellenen += cur.rowcount
        if eklenen != len(plan['ekle']) or guncellenen != beklenen_alan:
            raise NS.NormalSemaHatasi(f'beklenmeyen satır sayısı: eklenen {eklenen}/{len(plan["ekle"])}, '
                                      f'güncellenen alan {guncellenen}/{beklenen_alan}')
        sonuc = {'eklenen': eklenen, 'guncellenen_alan': guncellenen, 'kalici': kalici}
        if denetim is not None:
            sonuc['denetim'] = denetim(cur)
        if kalici:
            conn.commit()
        else:
            conn.rollback()
        return sonuc
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def kayitlari_oku(yol):
    """Tek kayitlar.json ya da bir mod klasörü (data/sonuc_cikarim/rag: her belge klasöründeki kayitlar.json)."""
    yol = Path(yol)
    dosyalar = [yol] if yol.is_file() else sorted(yol.glob('*/kayitlar.json'))
    out = []
    for f in dosyalar:
        out.extend(json.loads(f.read_text(encoding='utf-8')))
    return out


def canli_mevcut_oku(hedef):
    """Hedefin güncel sonuc satırları (salt okunur, tutarlı anlık görüntü)."""
    from src.rag_sunum_tablolari import baglanti
    conn = baglanti(NS.hedef_denetle(hedef))
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        cur.execute(f'SELECT * FROM `{hedef}`.`sonuc`')
        rows = cur.fetchall()
        conn.rollback()
        cur.close()
        return rows
    finally:
        conn.close()


def canli_kimlikler(hedef):
    """Hedefin sözlük tablolarındaki kimlikler (salt okunur): {tablo: {id}}."""
    from src.rag_sunum_tablolari import baglanti
    conn = baglanti(NS.hedef_denetle(hedef))
    try:
        cur = conn.cursor()
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        out = {}
        for tablo, _ in BAGLANTI_ALANLARI.values():
            cur.execute(f'SELECT `{tablo}_id` FROM `{hedef}`.`{tablo}`')
            out[tablo] = {row[0] for row in cur.fetchall()}
        conn.rollback()
        cur.close()
        return out
    finally:
        conn.close()


def tablo_bolumlerini_ekle(kayitlar, pdf_klasoru):
    """'tablo_bolumu' anahtarı olmayan tablo kayıtlarına (önceki sürüm çıktıları) bölümü PDF'in yapısal tablo
    modelinden ekler (src.tablo_yapisi.satir_bolumu; API yok). Belirlenemeyen kayıtta anahtar eklenmez: standart
    komutta o kayıt yeni satır olmaz. Kayıt sayıları sözlüğü döner."""
    eksik = [k for k in kayitlar if k.get('kanit_turu') == 'tablo' and 'tablo_bolumu' not in k]
    sayim = {'eksik': len(eksik), 'eklenen': 0, 'bolumlu': 0, 'belirlenemeyen': 0, 'pdf_yok': 0}
    if not eksik:
        return sayim
    from src import tablo_yapisi as Y
    from src.pilot_clinical import pdf_pages
    from src.sonuc_cikarim import belge_kimligi
    belgeler = {k.get('document_id') for k in eksik}
    envanter = {}
    klasor = Path(pdf_klasoru) if pdf_klasoru else None
    for pdf in (sorted(klasor.glob('*.pdf')) if klasor and klasor.is_dir() else []):
        doc = belge_kimligi(pdf)
        if doc in belgeler and doc not in envanter:
            envanter[doc] = Y.tablo_envanteri(pdf_pages(str(pdf))[1])
    for k in eksik:
        env = envanter.get(k.get('document_id'))
        if env is None:
            sayim['pdf_yok'] += 1
            continue
        bulundu, bolum = Y.satir_bolumu(env, k.get('kanit_cumle'))
        if not bulundu:
            sayim['belirlenemeyen'] += 1
            continue
        k['tablo_bolumu'] = bolum
        sayim['eklenen'] += 1
        sayim['bolumlu'] += bolum is not None
    return sayim


def mevcut_oku(yol):
    data = json.loads(Path(yol).read_text(encoding='utf-8'))
    return data['satirlar']['sonuc'] if isinstance(data, dict) and 'satirlar' in data else data


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--kayitlar', default='data/sonuc_cikarim/rag')
    ap.add_argument('--mevcut', help='mevcut sonuc satırları (JSON); verilmezse canlı hedeften salt okunur okunur')
    ap.add_argument('--plan', default='data/sonuc_cikarim/aktarim_plani.json')
    ap.add_argument('--yaz', action='store_true', help='kalıcı yazım (tek transaction)')
    ap.add_argument('--rollback-testi', action='store_true', help='gerçek transaction, denetim, geri alma')
    ap.add_argument('--iliski', default=ILISKI_CIKTISI,
                    help="ilişki modülünün plan çıktısı (sonuc bağlantılarındaki NULL kararları korunur); '' ile kapalı")
    ap.add_argument('--aktarim-disi', default=AKTARIM_DISI,
                    help='aktarım dışı kararlar (sonuc-aktarim-disi-v1); plan ve yazım ikisi de uygular')
    ap.add_argument('--hedef', default=NS.VARSAYILAN_HEDEF)
    ap.add_argument('--pdf', default='data/pdfs',
                    help='tablo bölümü için PDF klasörü (bölümü belirlenemeyen tablo kaydı yeni satır olmaz)')
    ap.add_argument('--baglantisiz', action='store_true',
                    help='hastalik_id / tani_id / tedavi_id plana girmez (bağlantılar bağlantı modülünün sorumluluğunda)')
    args = ap.parse_args(argv)
    if not args.aktarim_disi:
        raise SystemExit('--aktarim-disi kapatılamaz (boş yol verilemez)')
    haric = aktarim_disi_oku(args.aktarim_disi)
    kayitlar = [k for k in kayitlari_oku(args.kayitlar)]
    # Kayıtlar çıkarım sırasında doğrulandı; aktarım öncesi sayfa metni olmadan yapılabilen denetimler tekrarlanır.
    gecerli = [k for k in kayitlar if not [h for h in dogrula(k, k['kanit_cumle']) if 'pdf_sayfasinda' not in h]]
    bolum_sayim = tablo_bolumlerini_ekle(gecerli, args.pdf)
    mevcut = mevcut_oku(args.mevcut) if args.mevcut else canli_mevcut_oku(args.hedef)
    iliski = json.loads(Path(args.iliski).read_text(encoding='utf-8')) if args.iliski and Path(args.iliski).exists()         else None
    kilitli = kilitli_bos_alanlar(iliski)
    plan = plan_olustur(gecerli, mevcut, kilitli=kilitli, kimlikler=canli_kimlikler(args.hedef), haric=haric,
                        baglantisiz=args.baglantisiz, tablo_bolumu_zorunlu=True)
    plan['tablo_bolumu'] = bolum_sayim
    yazim_haric = frozenset(haric) | kilitli               # yazım: aktarım dışı + ilişki modülünün NULL kararları
    Path(args.plan).parent.mkdir(parents=True, exist_ok=True)
    Path(args.plan).write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({'ozet': plan['ozet'], 'ozet_dogrulama': plan['ozet_dogrulama'],
                      'denetim': plan_denetle(plan)[:10]}, ensure_ascii=False))
    if args.yaz and args.rollback_testi:
        raise SystemExit('--yaz ile --rollback-testi birlikte kullanılamaz')
    if plan['eksik_kimlik']:
        raise NS.NormalSemaHatasi(f"hedef sözlükte olmayan {len(plan['eksik_kimlik'])} bağlantı kimliği (plan "
                                  f"{args.plan} 'eksik_kimlik'); aktarım durduruldu: "
                                  f"{[(x['makale_id'], x['alan'], x['kimlik']) for x in plan['eksik_kimlik'][:10]]}")
    if args.rollback_testi:
        from src.rag_sunum_tablolari import baglanti
        print(yaz(baglanti(NS.hedef_denetle(args.hedef)), plan, args.hedef, kalici=False, haric=yazim_haric))
    if args.yaz:
        from src.rag_sunum_tablolari import baglanti           # normal_aktarim ile aynı bağlantı yolu
        print(yaz(baglanti(NS.hedef_denetle(args.hedef)), plan, args.hedef, haric=yazim_haric))
    return plan


if __name__ == '__main__':
    main()
