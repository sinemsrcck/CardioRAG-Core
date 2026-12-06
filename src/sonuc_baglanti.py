"""Klinik sonuç kayıtlarının hastalık / tanı / tedavi bağlantıları: sözlük modülüyle (normal-sozluk-v1) uyumlu arayüz.

Sözlük ve ilişki modüllerine YAZILMAZ; yalnız onların yayımlanmış arayüzleri kullanılır:
  - Dışa aktarım: kayıtlar ortak aday biçiminde (normal_sema.ADAY_BICIMI = 'normal-aday-v1') yazılır. Sözlük modülü bu
    dosyayı diğer aday dosyaları gibi okur ve tanı / tedavi varlıklarının kaynak_adaylar listesine bu kayıtların
    satir_hash'lerini ekleyebilir. satir_hash, rag_aktarim.satir_hash ile (ortak formül) hesaplanır.
  - Çözümleme: sözlük JSON'u (normal-sozluk-v1) verilirse bağlantılar normal_iliski'nin mevcut kurallarıyla kurulur
    (hastalik_bagla: kanıtta tek, olumsuzlanmamış, karşılaştırmasız hastalık; varlik_iliskisi: sözlüğün bu adaya
    eşlediği tanı / tedavi varlığı kanıtta destekleniyorsa). Sözlük kaydı eşlemiyorsa bağlantı NULL kalır.

  python -m src.sonuc_baglanti [--sozluk <json>] [--sozluk-sha256 <h>] [--sozluk-kayit <json>] [--sozluk-kayit-sha256 <h>]

Varsayılan sözlük GUNCEL_SOZLUK (git'te izlenen güncel kopya). Kullanılan sözlük ve kayıt defterinin yolu ve içerik
hash'i --kayitlar kökündeki baglanti_kaynagi.json'a yazılır; geçmiş bir çalıştırma aynı dosyalar ve hash'lerle
(--sozluk ONCEKI_SOZLUK --sozluk-sha256 ...) aynen yeniden üretilir. Dosya yoksa ya da hash uyuşmazsa hiçbir şey yazılmaz.
"""
from src import normal_sema as NS

BAGLAM_EN = {'çalışma bulgusu': 'study_finding', 'literatür': 'literature_background', 'öneri / kılavuz': 'recommendation',
             'çalışma yöntemi': 'study_method', 'dışlama ölçütü': 'exclusion_criterion'}


def klinik_bilgi(k):
    """İlişki metni: etken ve sonuç ölçütü kanıtta geçiyorsa ikisini kapsayan kanıt aralığı (birebir; normal_iliski
    ilişki desteğini bu aralığın yan cümlesinde arar); geçmiyorsa adların birleşimi."""
    import re
    kanit = k.get('kanit_cumle') or ''
    adlar = [t for t in (k.get('etken'), k.get('olcut_en') or k.get('olcu')) if t]
    konum = [m.span() for t in adlar for m in [re.search(re.escape(t), kanit, re.I)] if m]
    if konum and len(konum) == len(adlar) and k.get('kanit_turu') != 'tablo':
        return kanit[min(s for s, _ in konum):max(e for _, e in konum)]
    return ' '.join(adlar) or None


def aday(k):
    """Kaydın ortak aday (rag / pilot) biçimi. Yalnız kaynakta birebir bulunan alanlar taşınır."""
    c = {'bilgi_turu': 'klinik_sonuc', 'baglam': BAGLAM_EN.get(k.get('baglam'), 'study_finding'),
         'klinik_bilgi_en': klinik_bilgi(k),
         'kanit_cumle': k['kanit_cumle'], 'sayfa': k['sayfa'], 'kanit_turu': k.get('kanit_turu') or 'metin'}
    for alan, kaynak in (('hasta_grubu', 'hasta_grubu'), ('deger', 'deger'), ('p', 'p'), ('ci95', 'ci95'),
                         ('etki_turu', 'etki_turu'), ('comparator', 'karsilastirma'), ('sonuc_olcutu_tr', 'olcut')):
        if k.get(kaynak) not in (None, ''):
            c[alan] = k[kaynak]
    return c


def aday_hash(k):
    from src.rag_aktarim import satir_hash
    return satir_hash(k['document_id'], aday(k))


def _kontroller(k):
    # Tablo kaydının değerleri satırın hücreleridir (sonuc_cikarim.dogrula kanıtta birebir denetledi).
    return {'kaynak_kanit': 'gecti', 'tablo_hucre': 'gecti' if k.get('kanit_turu') == 'tablo' else 'uygulanamaz'}


def _semantik(k):
    """Üretim LLM doğrulayıcısının kararı, ortak aday biçiminin semantik sözcük dağarcığıyla: kabul edilen kayıt
    (otomatik kabul ya da revizyonla kurtarılmış) 'destekleniyor'; doğrulanmamış kayıt None (kontrol edilmemiş)."""
    d = k.get('dogrulama') or {}
    return 'destekleniyor' if d.get('kabul') else None


def normal_aday_v1(kayitlar, pdf_adlari=None):
    """Ortak aday dosyası içeriği (normal_sema._aday_dosyasi denetiminden geçer). Aynı aday bir kez yazılır."""
    pdf_adlari = pdf_adlari or {}
    adaylar, gorulen, belgeler = [], set(), {}
    for k in kayitlar:
        if not k.get('makale_id'):
            continue
        h = aday_hash(k)
        if h in gorulen:
            continue
        gorulen.add(h)
        doc = k['document_id']
        b = belgeler.setdefault(doc, {'document_id': doc, 'pdf': pdf_adlari.get(doc), 'makale_id': k['makale_id'],
                                      'aday': 0})
        adaylar.append({'satir_hash': h, 'document_id': doc, 'pdf': b['pdf'], 'makale_id': k['makale_id'],
                        'aday_sirasi': b['aday'], 'bilgi_turu': 'klinik_sonuc', 'hedef_tablo': 'sonuc',
                        'dogrulama': {'deterministik': 'gecti', 'kontroller': _kontroller(k),
                                      'semantik': _semantik(k), 'insan': None,
                                      'otomatik_dogrulayici': k.get('dogrulama')},
                        'aday': aday(k)})
        b['aday'] += 1
    return {'bicim': NS.ADAY_BICIMI, 'aciklama': 'src.sonuc_cikarim otomatik klinik sonuç kayıtları',
            'kaynak': 'sonuc_cikarim', 'belgeler': list(belgeler.values()), 'sayilar': {'aday': len(adaylar)},
            'adaylar': adaylar}


# Sözlük modülünün güncel (kalıcı kimlikli) çıktısı: iliski_normalize --sozluk-cikti sonucunun git'te izlenen kopyası
# (data/iliski_cikarim/ git'e girmez). Önceki sözlük yalnız açıkça verilirse kullanılır (geçmiş çalıştırmaları
# yeniden üretmek için); hangi sözlükle çalışıldığı baglanti_kaynagi.json'a yazılır.
GUNCEL_SOZLUK = 'data/normal/sozluk_guncel.json'
# 4 Aralık 2026 düzeltme öncesi sözlük (34'te yalnız 'empaglifozin', 37'de 'exercise'): 5 Aralık'ta donan 971 kabul
# edilmiş kaydın bağlantıları bununla birebir üretilir. (sozluk_kurtarma.json daha eski; 55 yeni varlık yok.)
ONCEKI_SOZLUK = 'data/normal/sozluk_onceki_20261204.json'
GUNCEL_SOZLUK_KAYDI = 'data/clinical/normal_sozluk_kayit.json'  # kalıcı kimlik kayıt defteri (normal_sozluk.KAYIT_YOLU)
KAYNAK_DOSYASI = 'baglanti_kaynagi.json'
KAYNAK_BICIMI = 'sonuc-baglanti-kaynagi-v1'


class KaynakHatasi(ValueError):
    pass


def icerik_hash(veri):
    """JSON içeriğinin kanonik sha256'sı (anahtar sırası, boşluk ve satır sonundan bağımsız; core.autocrlf
    makineden makineye dosya baytlarını değiştirir, içerik hash'i değişmez)."""
    import hashlib
    import json
    metin = json.dumps(veri, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(metin.encode('utf-8')).hexdigest()


def dosya_kimligi(yol, veri):
    """{'yol', 'icerik_sha256'} (+ sözlükse arayüz sürümü ve tür başına varlık sayısı); yol None -> None."""
    if yol is None:
        return None
    from pathlib import Path
    kimlik = {'yol': Path(yol).as_posix(), 'icerik_sha256': icerik_hash(veri)}
    if isinstance(veri, dict) and 'arayuz_surumu' in veri:
        kimlik['arayuz_surumu'] = veri['arayuz_surumu']
        kimlik['varlik_sayilari'] = {t: len(v) for t, v in veri.items() if isinstance(v, list)}
    return kimlik


def _sozluk_adaylari(kayitlar):
    """normal_sozluk.sonuclari_bagla girdisi (normal_sozluk.adaylari_oku çıktısıyla aynı alanlar)."""
    out = []
    for k in kayitlar:
        c = aday(k)
        out.append({'satir_hash': aday_hash(k), 'document_id': k['document_id'], 'sozluk_turu': None,
                    'bilgi_turu': 'klinik_sonuc', 'klinik_bilgi_en': c.get('klinik_bilgi_en') or '',
                    'kanit_cumle': c['kanit_cumle'], 'kanit_parcalari': [], 'aday': c,
                    'dogrulama': {'kontroller': _kontroller(k)}})
    return out


# Varlığın kayıttaki rolü: tedavi müdahalede (etken); tanı müdahalede, sonuç ölçütünde ya da hasta grubunda.
ROL_ALANLARI = {'tedavi': ('etken',), 'tani': ('etken', 'olcut_en', 'olcu', 'hasta_grubu')}


def _sayfa_metni(sayfalar, doc, sayfa):
    belge = (sayfalar or {}).get(doc) or {}
    return belge.get(sayfa) or belge.get(str(sayfa)) or (belge.get(int(sayfa)) if str(sayfa).isdigit() else None) or ''


def _kisa_kod(bicim):
    """Kısa kod biçimi (<= 4 karakter; rakam içeren ya da tamamen büyük harfli): yazımı anlam taşır (3D / 3d)."""
    return len(bicim) <= 4 and (any(ch.isdigit() for ch in bicim)
                                or (bicim.isupper() and any(ch.isalpha() for ch in bicim)))


def _duz(metin):
    """Tablo hücresi karşılaştırması: HTML etiketleri (<br>, <sup>) ve boşluklar tek boşluk, küçük harf."""
    import re
    return ' '.join(re.sub(r'<[^>]+>', ' ', metin or '').split()).lower()


def _bahisler(metin, bicimler):
    from src import normal_iliski as R
    return [(s, e) for _, s, e, neg in R.bahisler(metin or '', {0: bicimler}) if not neg]


def rol_denetimi(k, tur, bicimler, hastaliklar, sayfa_metni=''):
    """Kabul edilmiş bir tanı / tedavi bağlantısının genel (makaleden bağımsız) son denetimi -> gerekçe ya da None.
      1. Tür belirsizliği: varlığın her bahsi bir hastalık adının içinde (ör. 'hypertension' hem hastalık hem tanı
         ölçütü biçimi) -> varlık mı hastalık mı belirsiz.
      2. Yazım: bahis yalnız kısa kod biçimleriyle ve farklı büyük / küçük harfle eşleşiyor (ör. '3D' ≠ '3d').
      3-4. Rol: tedavi bahsi müdahalede (etken), tanı bahsi müdahale / sonuç ölçütü / hasta grubunda olmalı; yalnız
         sonuç ölçütünde ya da bağlamda geçen tedavi (ör. 'need for revascularization'), başka değişkenin yanında
         sayılan tanı bağlanmaz.
    Tablo kanıtında rol alanları satır (etken), ölçüt ve grup sütunudur; rol alanındaki bahis tablo satırında, tablo
    başlığında ya da sayfa metninde birebir bulunmalı (yalnız türetilmiş metin / çeviri yetmez)."""
    tablo = k.get('kanit_turu') == 'tablo'
    rol = [(k.get(a), s, e) for a in ROL_ALANLARI[tur] for s, e in _bahisler(k.get(a), bicimler)]
    if tablo:
        kaynak = _duz(' '.join(filter(None, (k.get('kanit_cumle'), k.get('tablo'), sayfa_metni))))
        rol = [(m, s, e) for m, s, e in rol if _duz(m[s:e]) in kaynak]
        denetlenen = rol
    else:
        denetlenen = [(k['kanit_cumle'], s, e) for s, e in _bahisler(k['kanit_cumle'], bicimler)]
    if denetlenen:
        hastalik_bicimleri = [f for fs in hastaliklar.values() for f in fs]
        if all(any(hs <= s and e <= he for hs, he in _bahisler(m, hastalik_bicimleri)) for m, s, e in denetlenen):
            return f'{tur}_hastalik_adi_belirsiz'

        def yazim_farki(m, s, e):
            esit = [b for b in bicimler if b.lower() == m[s:e].lower()]
            return bool(esit) and m[s:e] not in esit and all(_kisa_kod(b) for b in esit)
        if all(yazim_farki(*x) for x in denetlenen):
            return f'{tur}_kisa_bicim_yazim_farki'
    if not rol:
        return 'tedavi_mudahalede_degil' if tur == 'tedavi' else 'tani_rol_alaninda_degil'
    return None


# Tanımlayıcı tablo satırı kuralı (6 Aralık 2026 kararı: başlangıç tablosundaki eşlik eden hastalık satırı hastalik_id'ye
# bağlanmaz). Sınıf ve değişken türü main'deki Phase 1 tablo modelinin (src.tablo_yapisi; sonuc_cikarim kayda yazar)
# değerleridir: SONLANIM_DISI ('grup_karsilastirmasi', 'hasta_ozelligi') klinik sonlanım değil, tanımlayıcı satırdır.
# Not: tablo_yapisi grup + p sütunlu her tabloyu 'grup_karsilastirmasi' sayar; kural tablo başlığına bakmaz (tahmin yok).
ESLIK_DEGISKEN_TURU = 'klinik_ozellik'
ESLIK_NEDENI = 'tanimlayici_tablo_satiri_hastalik'


def satir_etiketi(kanit):
    """Kanıt tablo satırının (ilk satır) ilk hücresi, tablo_yapisi ile aynı temizlikle (sonuc_istatistik.temiz). Devam
    satırında (ilk hücre boş) '' döner: üst satırın etiketi kayıtta yok, kural uygulanmaz."""
    from src import sonuc_istatistik as I
    hucreler = I.hucreler(str(kanit or '').strip().split('\n')[0])
    return I.temiz(hucreler[0]) if hucreler else ''


def tanimlayici_satir_hastaligi(k, hid, hastalik_bicimleri, sinif=None, degisken_turu=None, etiket=None):
    """Tablo kanıtlı kaydın hastalığı tanımlayıcı satırın değişkeni mi (eşlik eden hastalık satırı): bilgi sınıfı
    tablo_yapisi.SONLANIM_DISI'nda, değişken türü 'klinik_ozellik' ve hid'in olumsuzlanmamış bahsi satır etiketinde.
    sinif / degisken_turu / etiket verilmezse kaydın kendi alanları (bilgi_sinifi, degisken_turu) ve satir_etiketi.
    Sınıfı ya da değişken türü bilinmeyen kayıtta False (tahmin yok)."""
    from src import normal_iliski as R
    from src import tablo_yapisi as Y
    if hid is None or k.get('kanit_turu') != 'tablo':
        return False
    sinif = k.get('bilgi_sinifi') if sinif is None else sinif
    degisken_turu = k.get('degisken_turu') if degisken_turu is None else degisken_turu
    if sinif not in Y.SONLANIM_DISI or degisken_turu != ESLIK_DEGISKEN_TURU:
        return False
    etiket = satir_etiketi(k.get('kanit_cumle')) if etiket is None else etiket
    return any(not neg for *_, neg in R.bahisler(etiket or '', {hid: hastalik_bicimleri}))


def baglantilari_coz(kayitlar, sozluk, sayfalar=None, kayit=None):
    """Kayıtlara hastalik_id / tani_id / tedavi_id ve gerekçeleri ekler (yerinde). Sözlük yoksa hiçbir şey yapmaz.
    sayfalar: {document_id: {sayfa: metin}}. kayit: sözlük kayıt defteri (belge kapsamlı yüzey biçimleri, kısaltma
    kapsamı). Sözlük dosyaları değişmez (bağlama kopya üzerinde yapılır); yeni varlık oluşmaz.
      - hastalik_id: normal_iliski.hastalik_bagla (kanıtta tek, olumsuzlanmamış, karşılaştırmasız hastalık); tanımlayıcı
        tablo satırının değişkeni olan hastalık (eşlik eden hastalık: tanimlayici_satir_hastaligi) bağlanmaz. Kural
        kaydın tablo_yapisi alanlarını (bilgi_sinifi, degisken_turu) kullanır; bu alanları olmayan kayıtta uygulanmaz.
      - tani_id / tedavi_id: önce sözlüğün bu adaya eşlediği varlık (kaynak_adaylar; sözlük modülü aday dosyasını
        işlediyse), yoksa normal_sozluk.sonuclari_bagla (mevcut varlıklara, türde en çok bir varlık; birden çok varlık
        ya da belge dışı kısaltma -> bağlanmaz); her durumda normal_iliski.varlik_iliskisi kanıt desteği zorunlu;
        son olarak rol_denetimi (tür belirsizliği, kısa kod yazımı, varlığın kayıttaki rolü).
    Desteklenmeyen / belirsiz bağlantı NULL kalır; gerekçe k['baglanti_nedenleri']'nde."""
    if not sozluk:
        return kayitlar
    if sozluk.get('arayuz_surumu') != NS.ARAYUZ_SURUMU:
        raise NS.NormalSemaHatasi(f"sözlük arayüzü {sozluk.get('arayuz_surumu')!r}, beklenen {NS.ARAYUZ_SURUMU!r}")
    import copy
    from src import normal_iliski as R
    from src import normal_sozluk as NZ
    _, forms = R._varlik_indeksi(sozluk)
    kopya = copy.deepcopy(sozluk)
    adaylar = _sozluk_adaylari(kayitlar)
    _, inceleme = NZ.sonuclari_bagla(adaylar, kopya, kayit)
    by_hash, _ = R._varlik_indeksi(kopya)
    gerekce = {(x['satir_hash'], x['tur']): x['gerekce'] for x in inceleme}
    belgeye_gore = {}
    for k, a in zip(kayitlar, adaylar):
        belgeye_gore.setdefault(k['document_id'], []).append((k, a))
    for doc, grup in belgeye_gore.items():
        metinler = [a['kanit_cumle'] for _, a in grup] + [a['klinik_bilgi_en'] for _, a in grup]
        hastaliklar = {vid: list(fs) for vid, fs in forms['hastalik'].items()}
        for kisa, vid in R.kisaltmalar(metinler, forms['hastalik']).items():
            if kisa not in hastaliklar[vid]:
                hastaliklar[vid].append(kisa)
        bicimler = {tur: {vid: [*fs, *(NZ.belge_yuzey_bicimleri(kayit, tur, vid, doc) if kayit else [])]
                          for vid, fs in forms[tur].items()} for tur in ('tani', 'tedavi')}
        for k, a in grup:
            c, h, kontroller = a['aday'], a['satir_hash'], a['dogrulama']['kontroller']
            nedenler = {}
            hid, nedenler['hastalik'] = R.hastalik_bagla(c, hastaliklar, None, kontroller,
                                                         (sayfalar or {}).get(doc))
            if tanimlayici_satir_hastaligi(k, hid, hastaliklar.get(hid, [])):
                hid, nedenler['hastalik'] = None, ESLIK_NEDENI
            k['hastalik_id'] = hid
            for tur in ('tani', 'tedavi'):
                vid = by_hash[tur].get(h)
                if vid is not None:
                    destek, neden = R.varlik_iliskisi(c, tur, vid, bicimler, kontroller)
                    nedenler[tur] = neden
                    vid = vid if destek else None
                    if vid is not None and c.get('kanit_turu') != 'tablo' and any(
                            v != vid and not neg for v, _, _, neg in R.bahisler(c['kanit_cumle'], bicimler[tur])):
                        vid, nedenler[tur] = None, f'kanitta_baska_{tur}_bahsi'   # ör. "CABG and/or PCI": belirsiz
                    if vid is not None:
                        sorun = rol_denetimi(k, tur, bicimler[tur].get(vid, []), hastaliklar,
                                             _sayfa_metni(sayfalar, doc, k.get('sayfa')))
                        if sorun:
                            vid, nedenler[tur] = None, sorun
                else:
                    nedenler[tur] = gerekce.get((h, tur), 'sozlukte_eslesme_yok')
                k[f'{tur}_id'] = vid
            k['baglanti_nedenleri'] = nedenler
    return kayitlar


def baglantilari_yenile(kok, sozluk, kayit, pdf_klasoru, aday_disari=None, kaynak=None):
    """Mevcut kabul edilmiş kayıtların (kok/<belge>/kayitlar.json) bağlantılarını güncel sözlükle yeniden çözer:
    API / çıkarım / doğrulama yok, kayıtların diğer alanları değişmez. Sayfa metni PDF'ten okunur (hastalık bağlamı).
    kaynak: {'sozluk': dosya_kimligi, 'sozluk_kayit': dosya_kimligi | None}; verilirse kok/baglanti_kaynagi.json'a
    yazılır (+ belge başına yazılan kayitlar.json içerik hash'i: dosya sonradan başka araçla yeniden yazıldıysa
    anlaşılır). Dönüş: özet sayılar (+ 'kaynak')."""
    import json
    from pathlib import Path
    from src.pilot_clinical import pdf_pages
    kok, toplam, pdf_adlari, belge_hash = Path(kok), [], {}, {}
    ozet = {'kayit': 0, 'hastalik_id': 0, 'tani_id': 0, 'tedavi_id': 0, 'degisen': 0}
    for m in sorted(kok.glob('*/manifest.json')):
        man = json.loads(m.read_text(encoding='utf-8'))
        yol = m.parent / 'kayitlar.json'
        if not yol.exists():
            continue
        kayitlar = json.loads(yol.read_text(encoding='utf-8'))
        once = [(k.get('hastalik_id'), k.get('tani_id'), k.get('tedavi_id')) for k in kayitlar]
        _, pages = pdf_pages(Path(pdf_klasoru) / man['pdf'])
        baglantilari_coz(kayitlar, sozluk, {man['document_id']: pages}, kayit)
        ozet['degisen'] += sum(o != (k.get('hastalik_id'), k.get('tani_id'), k.get('tedavi_id'))
                               for o, k in zip(once, kayitlar))
        yol.write_text(json.dumps(kayitlar, ensure_ascii=False, indent=1), encoding='utf-8')
        belge_hash[man['document_id']] = icerik_hash(kayitlar)
        pdf_adlari[man['document_id']] = man['pdf']
        toplam.extend(kayitlar)
    ozet['kayit'] = len(toplam)
    for a in ('hastalik_id', 'tani_id', 'tedavi_id'):
        ozet[a] = sum(k.get(a) is not None for k in toplam)
    if aday_disari:
        Path(aday_disari).write_text(json.dumps(normal_aday_v1(toplam, pdf_adlari), ensure_ascii=False, indent=1),
                                     encoding='utf-8')
    if kaynak is not None:
        ozet['kaynak'] = {'bicim': KAYNAK_BICIMI, **kaynak, 'belgeler': dict(sorted(belge_hash.items()))}
        (kok / KAYNAK_DOSYASI).write_text(json.dumps(ozet['kaynak'], ensure_ascii=False, indent=1), encoding='utf-8')
    return ozet


def main(argv=None):
    import argparse
    import json
    from pathlib import Path
    ap = argparse.ArgumentParser(description='Kabul edilmiş sonuç kayıtlarının bağlantılarını güncel sözlükle yeniler '
                                             '(API yok).')
    ap.add_argument('--kayitlar', default='data/sonuc_cikarim/rag')
    ap.add_argument('--sozluk', default=GUNCEL_SOZLUK,
                    help=f'normal-sozluk-v1 (varsayılan: {GUNCEL_SOZLUK}; önceki: {ONCEKI_SOZLUK})')
    ap.add_argument('--sozluk-kayit', default=GUNCEL_SOZLUK_KAYDI, help="kayıt defteri ('' : kullanılmaz)")
    ap.add_argument('--sozluk-sha256', help='beklenen sözlük içerik hash\'i (baglanti_kaynagi.json); uyuşmazsa çalışmaz')
    ap.add_argument('--sozluk-kayit-sha256', help='beklenen kayıt defteri içerik hash\'i; uyuşmazsa çalışmaz')
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--aday-disari', default='data/sonuc_cikarim/sonuc_adaylar_normal_aday_v1.json')
    args = ap.parse_args(argv)
    # Bütün girdi denetimleri hiçbir dosya yazılmadan önce.
    if not Path(args.sozluk).is_file():
        raise KaynakHatasi(f'sözlük dosyası yok: {args.sozluk}')
    sozluk = json.loads(Path(args.sozluk).read_text(encoding='utf-8'))
    kayit_ham = None
    if args.sozluk_kayit:
        if not Path(args.sozluk_kayit).is_file():
            raise KaynakHatasi(f'sözlük kayıt defteri yok: {args.sozluk_kayit}')
        kayit_ham = json.loads(Path(args.sozluk_kayit).read_text(encoding='utf-8'))
    kaynak = {'sozluk': dosya_kimligi(args.sozluk, sozluk),
              'sozluk_kayit': dosya_kimligi(args.sozluk_kayit or None, kayit_ham)}
    for ad, beklenen, kimlik in (('sözlük', args.sozluk_sha256, kaynak['sozluk']),
                                 ('kayıt defteri', args.sozluk_kayit_sha256, kaynak['sozluk_kayit'])):
        if beklenen and (kimlik is None or kimlik['icerik_sha256'] != beklenen):
            raise KaynakHatasi(f"{ad} içerik hash'i uyuşmuyor: beklenen {beklenen}, "
                               f"bulunan {kimlik and kimlik['icerik_sha256']}")
    from src.normal_sozluk import kayit_oku
    kayit = kayit_oku(args.sozluk_kayit) if args.sozluk_kayit else None
    ozet = baglantilari_yenile(args.kayitlar, sozluk, kayit, args.pdf_klasoru, args.aday_disari, kaynak=kaynak)
    print(json.dumps(ozet, ensure_ascii=False))
    return ozet


if __name__ == '__main__':
    main()
