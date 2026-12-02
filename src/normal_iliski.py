"""Klinik ilişki kurucu: CardioRAG adaylarından ortak normalize şemanın ilişki tablolarının satırları.

Hedef tablolar (sql/kardiyo_tam_metin_6_normal.sql; sütunlar src.normal_sema.beklenen_sema'dan, birebir):
    makale_hastalik   <- bilgi_turu 'tani'
    hastalik_semptom  <- 'semptom'
    hastalik_tani     <- 'teshis_yontemi', 'tani_kriteri'
    hastalik_tedavi   <- 'tedavi', 'ilac', 'doz'
    sonuc             <- 'klinik_sonuc', 'olcum'
    ('tani', 'ilac', 'hasta_grubu', 'diger': hücre ve grup denetimli sayısal sonuçlar da sonuc'a yazılabilir)

Kimlikler:
  - makale_id: YALNIZ doğrulanmış PDF SHA-256 eşleşmesinden (normal_sema.dogrulanan_makaleler; aday belgesi = PDF SHA-256).
  - Sözlük ID'leri: YALNIZ normal-sozluk-v1 arayüzünden (kaynak_adaylar: adayın satir_hash'i). Adayın kendi varlığı
    (semptom / tani / tedavi; sonuc'ta tani / tedavi) sözlükte eşleşmeli VE yüzey biçimlerinden biri adayın bilgi metninde
    ya da kanıtında olumsuzlanmadan geçmeli; aksi hâlde zorunlu ID yoksa satır üretilmez, isteğe bağlıysa NULL.
  - Hastalık bağlantısı (hastalik_semptom / hastalik_tani / hastalik_tedavi / sonuc.hastalik_id) makale düzeyinde
    KURULMAZ. Yalnız adayın kendi metninde, sözlükteki yüzey biçimleri (ve makalede '<uzun ad> (<KISALTMA>)' biçiminde
    tanımlanmış kısaltmaları) üzerinden, şu sırayla aranır: hasta grubu etiketi, bilgi metni, kanıt cümlesi (adayın
    kendi varlığıyla aynı yan cümlede), tablo başlığı. Olumsuzlanan (no / without / non- …), dışlama ölçütündeki,
    karşılaştırma (vs / versus / with and without / compared with) içindeki ya da birden fazla hastalığın geçtiği
    belirsiz durumda bağlantı kurulmaz (NULL) ve gerekçesi inceleme kaydına yazılır.

Değerler: deger, ci95, p kaynaktaki gibi aynen; birim (şemada sütunu yok) olcut'a ' (birim)' olarak eklenir, deger
değişmez. doz, 'doz' adayının kendi metninden veya 'ilac' adayındaki tek ve kanıtlı dozdan gelir; ajan / yol / sure / yon / rol /
iliski / tur kanıtsız doldurulmaz (ortak değer kümeleri henüz yok -> NULL). baglam ve etki_turu yalnız mevcut değerlerin
şemadaki karşılıklarına eşlenir (baglam 1:1; etki_turu yalnız Türkçe karakter farkı); karşılığı olmayan değer satırı
durdurmaz, olduğu gibi kalır ve inceleme kaydı alır.

Doğrulama kapısı (aday ile doğrulanmış klinik kayıt ayrımı korunur; bu çıktı insan onaylı değildir):
  mevcut sonuçlar kullanılır (dogrulama_durumlari: rag_dogrulama raporları + semantik sonuçlar, rag_dogrulama.kalite_satirlari
  ile; hash eşlemesi dahil). Satıra girer: deterministik 'gecti' ve semantik 'destekleniyor' ya da kontrol edilmemiş.
  Girmez: deterministik 'basarisiz' / semantik 'kaynakla_celisiyor' (ret); deterministik 'belirsiz' / semantik
  'kismen_destekleniyor', 'yetersiz_kanit', 'belirsiz' / doğrulama sonucu olmayan (belirsiz). İnsan onayı adaylarda yok.
Sonuç-tedavi / sonuç-tanı: varlık adının kanıtta geçmesi yetmez; tablo kaydında hücre bağı (tablo_hucre 'gecti') ve
varlığın kaydın test / satır adında olması, metin kaydında varlığın bilgi metniyle AYNI yan cümlede, karşılaştırmasız ve
mevcut klinik_iliski kontrolünün 'belirsiz' / 'basarisiz' olmaması gerekir.
Aktarım denetimi: sonuc satırında deger, ci95, p kaynaktaki gösterimle; birim ve hasta grubu olcut'ta; kanıt ve sayfa adayınki.
Kaynakta açıkça bulunan istatistiklerle doldurulan alanlar eşleşmede 'turetilen' olarak kaydedilir.

İzlenebilirlik (şema dışı; yeni sütun yok): 'eslesme' (tablo, makale_id, satir_no -> adayın satir_hash'i, doğrulama
durumları ve bağlantı gerekçeleri; karar 'kabul') ve 'inceleme' (satir_hash, asama, neden, karar: 'ret' / 'belirsiz' /
'null' (satır yazıldı, isteğe bağlı ID boş) / 'bilgi'; rag_aktarim taslağının inceleme kaydı biçimi).

    python -m src.normal_iliski kur --adaylar <aday klasörü|*.taslak.json …> --sozluk <sozluk.json>
        --rapor <deterministik rapor klasörü> [--semantik sonuclar.json [--hash-esleme hash_esleme.json]]
        [--pdf-klasoru data/pdfs] [--kaynak-dogrulama] --cikti <yeni.json>      # veritabanı yok, yalnız JSON
    python -m src.normal_iliski kur --adaylar data/normal/rag_kabul_adaylar.json --sozluk <sozluk.json> --cikti <yeni.json>
        # normal-aday-v1: doğrulama durumları ve makale_id dosyadan (makale_id PDF doğrulamasıyla karşılaştırılır)
"""
import json
import re
from collections import Counter
from pathlib import Path

from src import normal_sema as NS
from src.rag_anlam_denetimi import HEDGE, NEGATION, NEGATION_AFTER

ILISKI_TABLOLARI = ('makale_hastalik', 'hastalik_semptom', 'hastalik_tani', 'hastalik_tedavi', 'sonuc')
HEDEF = {'tani': 'makale_hastalik', 'semptom': 'hastalik_semptom', 'teshis_yontemi': 'hastalik_tani',
         'tani_kriteri': 'hastalik_tani', 'tedavi': 'hastalik_tedavi', 'ilac': 'hastalik_tedavi', 'doz': 'hastalik_tedavi',
         'klinik_sonuc': 'sonuc', 'olcum': 'sonuc'}
KENDI_VARLIK = {'makale_hastalik': 'hastalik', 'hastalik_semptom': 'semptom', 'hastalik_tani': 'tani',
                'hastalik_tedavi': 'tedavi'}
# Mevcut bağlam kümesinin (pilot_clinical.CONTEXTS) şemadaki karşılıkları (1:1).
BAGLAM = {'study_finding': 'çalışma bulgusu', 'study_method': 'çalışma yöntemi', 'exclusion_criterion': 'dışlama ölçütü',
          'literature_background': 'literatür', 'recommendation': 'öneri / kılavuz'}
# Mevcut etki türü kümesi (clinical_validation.ETKI_TURU): yalnız Türkçe karakter farkı olanlar.
ETKI_TURU = {'oran / yuzde': 'oran / yüzde', 'sayisal deger yok': 'sayısal değer yok',
             'AUC / C-istatistigi': 'AUC / C-istatistiği', 'diger': 'diğer'}
ETKI_AYNI = {'OR', 'RR', 'HR', 'IRR', 'ortalama fark'}
EXCLUSION = re.compile(r'\b(?:exclu\w*|ineligib\w*|ruled\s+out|were\s+not\s+eligible|did\s+not\s+meet)\b', re.I)
COMPARISON = re.compile(r'\b(?:with\s+and\s+without|vs\.?|versus|compared\s+(?:with|to)|comparing|in\s+contrast\s+to)\b',
                        re.I)
NON_PREFIX = re.compile(r'\bnon[-\s]?$', re.I)
# Yan cümle sınırı (yalnız bu modülde; doğrulama kapısının rag_anlam_denetimi.CLAUSE_BREAK'i değişmez). Ondalık nokta
# ('HR 0.36') ve kısaltma noktası ('vs.', 'e.g.', 'i.e.', 'et al.', 'cf.') sınır değildir; diğer sınırlar aynıdır.
YAN_CUMLE = re.compile(r'(?P<kisa>\b(?:vs|e\.g|i\.e|et\s+al|cf)\.)|(?<=\d)\.(?=\d)|(?P<sinir>[.;:!?]|'
                       r'\b(?:but|whereas|while|although|however|though)\b)', re.I)
# Bahsin hemen ardından gelen ve varlığı ilişkinin konusu olmaktan çıkaran ek / dönem ifadesi: 'OAC-ineligible
# patients' (OAC verilemeyen hasta), 'in the PCI era' (zaman dilimi). Meşru tireli biçimler ('FFR-guided',
# 'CMR-derived', '1S-PCI group') etkilenmez.
BAGLAM_DISI = re.compile(r'^-(?:ineligible|intolerant|contraindicated|naive|naïve|free|unsuitable)\b|^\s+(?:era|period)\b',
                         re.I)
# Varlığın yokluğunu bildiren ardıl niteleyici: 'AMI absent', 'AF was absent'.
YOK_SONRA = re.compile(r'^\W{0,3}(?:(?:is|are|was|were)\s+)?absent\b', re.I)
KOSULLU_DISLAMA = re.compile(r'^\s*(?:\w+,\s*)?(?:when|if)\b[^,]*\bexcluded\s*,', re.I)
ISIM_OLUMSUZLUGU = re.compile(r'\b(?:without|no|absence\s+of|lack\s+of)\b', re.I)
YENI_OBEK = re.compile(r'\b(?:on|by|using|via)\b', re.I)
OZNE_SONU = re.compile(
    r'^(?:\s*\([^)]*\))?(?:\s+(?:testing|imaging|levels?|findings?|assessment|measurements?))?'
    r'\s+(?:is|are|was|were|has|have|had|showed|revealed|demonstrated|identified|confirmed|detected)\b', re.I
)
# Varlığın dışlandığı / doğrulanmadığı değerlendirme: 'after a negative or inconclusive evaluation for ACS'.
NEGATIF_DEGERLENDIRME = re.compile(r'\bnegative(?:\s+or\s+\w+)?\s+(?:evaluation|work-?up|testing|tests?|results?)\s+for\s*$',
                                   re.I)
BILESIK = re.compile(r'\bcomposite\s+(?:(?:primary\s+|secondary\s+)?(?:end\s*-?\s*points?|outcomes?)\s+)?(?:of|including)\b',
                     re.I)
BILESIK_SON = re.compile(r'\)|\b(?:in|among)\s+(?:\w+\s+){0,3}?(?:patients?|subjects?|participants?|individuals?|adults?|'
                         r'women|men|people)\b', re.I)     # bileşik tanımın bittiği yer: kapanış parantezi / hasta grubu
KARSILASTIRMA_PENCERE = 6     # parantez içi karşılaştırmanın iki yanında, kolu sayılan sözcük sayısı
ABBR = re.compile(r'^(?=(?:[^A-Z]*[A-Z]){2})[A-Za-z0-9-]{2,8}$')     # en az iki büyük harf: 'AF', 'NSTEMI', 'HFrEF'


SEMANTIK_RET = {'kaynakla_celisiyor'}
SEMANTIK_BELIRSIZ = {'kismen_destekleniyor', 'yetersiz_kanit', 'belirsiz'}
KARAR = {'ret': {'makale', 'hedef_tablo_yok', 'kaynak_dogrulamasi', 'baglam', 'sozluk_id_yok', 'kendi_varlik_olumsuz',
                 'kendi_varlik_metinde_yok', 'dogrulama_ret', 'sema', 'aktarim_denetimi'},
         'belirsiz': {'dogrulama_belirsiz', 'dogrulama_yok'},
         'null': {'hastalik_null', 'tedavi_null', 'tani_null'},
         'bilgi': {'tekrar', 'etki_turu'}}


class IliskiHatasi(RuntimeError):
    pass


def dogrulama_durumlari(rapor_yollari, semantik=None, hash_esleme=None):
    """Mevcut doğrulama sonuçları -> {satir_hash: {'deterministik', 'kontroller', 'semantik', 'insan'}}. Raporlar
    rag_dogrulama.kalite_satirlari ile (özet satırı: genel sonuç + kontrol sonuçları), semantik sonuçlar aynı fonksiyonla
    (yalnız tamamlananlar; metaveri hash eşlemesi uygulanır) okunur. İnsan onayı adaylarda yoktur (None)."""
    from src import rag_dogrulama as V
    out = {}
    files = []
    for p in rapor_yollari:
        path = Path(p)
        files += sorted(path.glob('*.dogrulama.json')) if path.is_dir() else [path]
    for f in files:
        report = json.loads(f.read_text(encoding='utf-8'))
        for r in V.kalite_satirlari(report)[V.SURUM]:
            if r['kontrol_kodu'] == 'rag_det_ozet':
                out[r['satir_hash']] = {'deterministik': r['ayrinti']['genel_sonuc'],
                                        'kontroller': r['ayrinti']['kontrol_sonuclari'], 'semantik': None, 'insan': None}
    if semantik:
        sem = json.loads(Path(semantik).read_text(encoding='utf-8'))['sonuclar']
        links = json.loads(Path(hash_esleme).read_text(encoding='utf-8'))['eslesme'] if hash_esleme else None
        for rows in V.kalite_satirlari({'kayitlar': []}, sem, hash_map=links).values():
            for r in rows:
                if r['satir_hash'] in out:
                    out[r['satir_hash']]['semantik'] = r['ayrinti']['karar']
    return out


def dogrulama_karari(durum):
    """(karar, neden): 'kabul' | 'ret' | 'belirsiz'."""
    if not durum:
        return 'belirsiz', 'dogrulama_yok'
    det, sem = durum.get('deterministik'), durum.get('semantik')
    if det == 'basarisiz':
        return 'ret', 'deterministik basarisiz'
    if sem in SEMANTIK_RET:
        return 'ret', f'semantik {sem}'
    if det != 'gecti':
        return 'belirsiz', f'deterministik {det}'
    kotu = sorted(k for k, v in (durum.get('kontroller') or {}).items() if v in ('belirsiz', 'basarisiz'))
    if kotu:                                  # genel sonuç kontrollerin en kötüsüdür; çelişki kabul edilmez
        return 'belirsiz', f'deterministik gecti ama kontroller tutarsız: {kotu}'
    if sem in SEMANTIK_BELIRSIZ:
        return 'belirsiz', f'semantik {sem}'
    return 'kabul', f"deterministik gecti; semantik {sem or 'kontrol_edilmedi'}"


# ---------------------------------------------------------------------------
# Yüzey biçimleri, kısaltmalar, bahis bulma
# ---------------------------------------------------------------------------

def _kalip(form):
    """Sözcük sınırlı kalıp; kısa büyük harfli kısaltmalar büyük / küçük harf duyarlı."""
    flags = 0 if (len(form) <= 6 and form.upper() == form and any(ch.isalpha() for ch in form)) else re.I
    return re.compile(r'(?<![A-Za-z0-9])' + re.escape(form) + r'(?![A-Za-z0-9])', flags)


def kisaltmalar(metinler, varliklar):
    """Makale metinlerinde tanımlanan kısaltmalar: '<yüzey biçimi> (<KISALTMA>)' ya da '<KISALTMA> (<yüzey biçimi>)'.
    Dönüş {kısaltma: varlık_id}; aynı kısaltma birden çok varlığa ya da başka bir varlığın yüzey biçimine denk
    geliyorsa kullanılmaz."""
    known = {f.lower(): vid for vid, forms in varliklar.items() for f in forms}
    found = {}
    for text in metinler:
        for vid, forms in varliklar.items():
            for f in forms:
                e = re.escape(f)
                for m in re.finditer(r'(?<![A-Za-z0-9])' + e + r'\s*\(\s*([A-Za-z][A-Za-z0-9-]{1,7})\s*\)', text, re.I):
                    found.setdefault(m.group(1), set()).add(vid)
                for m in re.finditer(r'(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9-]{1,7})\s*\(\s*' + e + r'\s*\)', text, re.I):
                    found.setdefault(m.group(1), set()).add(vid)
    return {a: next(iter(v)) for a, v in found.items()
            if len(v) == 1 and ABBR.match(a) and known.get(a.lower(), next(iter(v))) == next(iter(v))}


_ISTATISTIK_SE = re.compile(r'(?:\bAUC\s*[±+−-]\s*SE\b|\bOdds\s+Ratio\s*\(\s*SE\b)', re.I)


def bahisler(text, varliklar):
    """Metindeki varlık bahisleri: [(varlık_id, başlangıç, bitiş, olumsuz_mu)]. Uzun biçim önce; örtüşen kısa bahis
    atlanır. Olumsuzluk: aynı yan cümlede bahisten önce (en çok 8 sözcük) olumsuzluk / dışlama ifadesi, 'non-' öneki
    ya da hemen ardından olumsuz yüklem (rag_anlam_denetimi kalıpları); 'with or without' gibi iki yönlü kalıplar hariç."""
    if not text:
        return []
    forms = sorted(((f, vid) for vid, fs in varliklar.items() for f in fs if f and f.strip()), key=lambda x: -len(x[0]))
    taken, out = [], []
    for f, vid in forms:
        for m in _kalip(f).finditer(text):
            s, e = m.span()
            if f == 'SE' and any(x.start() <= s < x.end() for x in _ISTATISTIK_SE.finditer(text)):
                continue
            if any(s < te and ts < e for ts, te in taken):
                continue
            taken.append((s, e))
            out.append((vid, s, e, _olumsuz(text, s, e)))
    return sorted(out, key=lambda x: x[1])


def _sinirlar(text):
    """Yan cümle sınırlarının [(başlangıç, bitiş)] listesi (YAN_CUMLE)."""
    return [m.span() for m in YAN_CUMLE.finditer(text) if m.group('sinir')]


def _olumsuz(text, s, e):
    before = text[:s]
    breaks = _sinirlar(before)
    clause = before[breaks[-1][1]:] if breaks else before
    after = text[e:]
    dislama = KOSULLU_DISLAMA.match(clause + text[s:])
    if dislama and dislama.end() > len(clause):
        return True
    # Markdown tablosunda önceki satır ve baştaki sınıflandırma hücreleri bağlam dışıdır.
    clause = re.split(r'\|[^\n]*\n\|(?:[^|\n]*\|){2}', clause)[-1]
    clause = re.sub(r'^\s*\|(?:[^|\n]*\|){2}', '', clause)
    clause = KOSULLU_DISLAMA.sub('', clause)
    clause = re.sub(r'<br\s*/?>', ' ', clause, flags=re.I)
    onceki, virgul, ozne = clause.rpartition(',')
    if virgul and re.fullmatch(r'\s*(?:the\s+)?', ozne, re.I) and OZNE_SONU.match(after):
        clause = ozne
    for neg in reversed(list(ISIM_OLUMSUZLUGU.finditer(clause))):
        obek = YENI_OBEK.search(clause, neg.end())
        if obek and clause[neg.end():obek.start()].strip():
            clause = clause[:neg.start()] + clause[obek.start():]
            break
    window = ' '.join(clause.split()[-8:])
    if NON_PREFIX.search(clause.rstrip('(').rstrip()) or NON_PREFIX.search(before[-5:]):
        return True
    if BAGLAM_DISI.match(after) or YOK_SONRA.match(after) or NEGATIF_DEGERLENDIRME.search(clause):
        return True
    if HEDGE.search(clause + text[s:e + 20]):
        return False
    if NEGATION.search(window) or EXCLUSION.search(clause):
        return True
    cut = _sinirlar(after)
    return bool(NEGATION_AFTER.search(after[:cut[0][0]] if cut else after))


def _yan_cumle(text, pos):
    """pos'u içeren yan cümlenin (başlangıç, bitiş) aralığı (_sinirlar)."""
    start = 0
    for bas, son in _sinirlar(text):
        if son <= pos:
            start = son
        elif bas >= pos:
            return start, bas
    return start, len(text)


def _bilesenleri_ayir(text, mentions):
    """(kalan bahisler, bileşen bahisi var mı). Bileşik sonlanım tanımının içindeki hastalık bahsi ('primary outcome
    (composite of death from any cause and nonfatal MI)') sonlanımın bileşenidir, hasta grubu değildir; yalnız hastalık
    bağlantısında ayrılır. Tanım aynı yan cümlede sürer; kapanış parantezinde ya da hasta grubu öbeğinde ('in patients
    with …') biter."""
    kalan, var = [], False
    for b in mentions:
        once = text[:b[1]]
        m = None
        for m in BILESIK.finditer(once):
            pass
        if m is not None and not BILESIK_SON.search(once[m.end():]) and not _sinirlar(once[m.end():]):
            var = True
        else:
            kalan.append(b)
    return kalan, var


def _karsilastirma(text, varliklar):
    """Yan cümlede ilişkiyi belirsizleştiren karşılaştırma var mı. Parantez dışındaki her karşılaştırma sayılır (önceki
    kural). Parantez / köşeli parantez içindeki karşılaştırma ('(0.88 events … vs the control group, 1.09 events)',
    '(PCI 8.7% vs. CABG 6.7%)', '(… Bypass Surgery vs. Angioplasty …) trial') yalnız kollarında varliklar'dan biri
    geçiyorsa sayılır: ifadenin iki yanındaki ve parantezin hemen önündeki KARSILASTIRMA_PENCERE sözcük
    ('(with versus without AF)', 'randomized to ILR (0.88 events … vs the control group …)')."""
    for m in COMPARISON.finditer(text):
        once = text[:m.start()]
        acik = []
        for i, ch in enumerate(once):
            if ch in '([':
                acik.append(i)
            elif ch in ')]' and acik:
                acik.pop()
        if not acik:
            return True
        n = KARSILASTIRMA_PENCERE
        kollar = (' '.join(once.split()[-n:]), ' '.join(text[m.end():].split()[:n]),
                  ' '.join(text[:acik[0]].split()[-n:]))
        if any(_kalip(f).search(kol) for kol in kollar for forms in varliklar.values() for f in forms):
            return True
    return False


# ---------------------------------------------------------------------------
# Hastalık bağlantısı
# ---------------------------------------------------------------------------

def hastalik_bagla(cand, hastaliklar, ozel_aralik=None, kontroller=None, sayfalar=None):
    """(hastalik_id | None, kaynak | gerekçe). Bağlantı kaynak PDF kanıtıyla desteklenmelidir; hasta grubu etiketi ya
    da çıkarılmış bilgi metni tek başına yeterli değildir.
      hastaliklar: {id: yüzey biçimleri (+ makale kısaltmaları)};
      ozel_aralik: adayın kendi varlığının kanıttaki (başlangıç, bitiş) aralığı;
      kontroller: adayın deterministik kontrol sonuçları (rag_dogrulama: tablo_hucre, klinik_iliski …);
      sayfalar: PDF sayfa metinleri (verilirse hasta grubu etiketi sayfada birebir aranır).
    Sıra: (1) hasta grubu etiketi YALNIZ tablo hücresi bağı mevcut tablo_hucre kontrolüyle doğrulanmışsa;
    (2) kanıt cümlesi: ilişkinin (adayın kendi varlığı ya da bilgi metni) yan cümlesinde tek, olumsuzlanmamış,
    karşılaştırmasız hastalık; kanıtta başka hastalık da varsa yalnız mevcut klinik_iliski kontrolü (tek yan cümle
    ilişki desteği) 'gecti' ise; bilgi metni başka bir hastalık söylüyorsa bağlanmaz; (3) tablo başlığı yalnız kanıtta
    hastalık yoksa, tek hastalık, karşılaştırmasız ve hücre bağı doğrulanmışsa."""
    from src.pilot_clinical import quote_in_pages
    kontroller = kontroller or {}
    if cand.get('baglam') == 'exclusion_criterion':
        return None, 'dislama_olcutu'
    group = cand.get('hasta_grubu') or ''
    gm = bahisler(group, hastaliklar)
    if gm:
        pos = {v for v, *_, neg in gm if not neg}
        if not pos:
            return None, 'karsilastirma_grubu_olumsuz'
        if len(pos) > 1:
            return None, 'birden_fazla_hastalik'
        if kontroller.get('tablo_hucre') != 'gecti':
            return None, 'hasta_grubu_hucre_bagi_dogrulanmadi'
        if sayfalar is not None:
            page = int(cand['sayfa'])
            if not quote_in_pages(group, sayfalar, page, int(cand.get('sayfa_bitis') or page)):
                return None, 'hasta_grubu_sayfada_yok'
        return next(iter(pos)), 'hasta_grubu+tablo_hucre'
    fact = cand.get('klinik_bilgi_en') or ''
    fm, fact_bilesen = _bilesenleri_ayir(fact, bahisler(fact, hastaliklar))
    fact_pos = {v for v, *_, neg in fm if not neg}
    if fm and COMPARISON.search(fact):
        return None, 'karsilastirma'
    if fm and not fact_pos:
        return None, 'olumsuz_ifade'
    if len(fact_pos) > 1:
        return None, 'birden_fazla_hastalik'
    ev = cand.get('kanit_cumle') or ''
    em, ev_bilesen = _bilesenleri_ayir(ev, bahisler(ev, hastaliklar))
    if not em and not fact_pos and (fact_bilesen or ev_bilesen):
        return None, 'bilesik_sonlanim_bileseni'
    if em:
        ev_pos = {v for v, *_, neg in em if not neg}
        if ozel_aralik is None and fact:
            span = re.search(re.escape(fact), ev, re.I)
            ozel_aralik = span.span() if span else None
        if ozel_aralik is None:
            if fact_pos and ev_pos == fact_pos:
                return next(iter(fact_pos)), 'bilgi_metni+kanit'
            return None, 'kanitta_iliski_konumu_yok'
        lo, hi = _yan_cumle(ev, ozel_aralik[0])
        same = [b for b in em if lo <= b[1] < hi]
        if not same:
            return None, 'farkli_yan_cumle'
        if _karsilastirma(ev[lo:hi], hastaliklar):
            return None, 'karsilastirma'
        pos = {v for v, *_, neg in same if not neg}
        if not pos:
            return None, 'olumsuz_ifade'
        if len(pos) > 1:
            return None, 'birden_fazla_hastalik'
        vid = next(iter(pos))
        if fact_pos and fact_pos != {vid}:
            return None, 'bilgi_metni_baska_hastalik'
        if ev_pos - {vid}:
            if kontroller.get('klinik_iliski') == 'gecti':
                return vid, 'kanit_yan_cumlesi+klinik_iliski'
            return None, 'birden_fazla_hastalik'
        return vid, 'kanit_yan_cumlesi'
    if fact_pos:
        return None, 'bilgi_metni_kanitta_desteklenmiyor'
    caption = str((_note(cand)).get('tablo_basligi') or '')
    cm = bahisler(caption, hastaliklar)
    if cm:
        pos = {v for v, *_, neg in cm if not neg}
        if COMPARISON.search(caption) or len({v for v, *_ in cm}) != 1 or len(pos) != 1:
            return None, 'tablo_basligi_belirsiz'
        if kontroller.get('tablo_hucre') != 'gecti':
            return None, 'tablo_basligi_hucre_bagi_dogrulanmadi'
        return next(iter(pos)), 'tablo_basligi+tablo_hucre'
    return None, 'kanitta_hastalik_yok'


def _neg_of(mentions, vid):
    return all(neg for v, *_, neg in mentions if v == vid)


def _note(cand):
    note = cand.get('taslak_notu')
    if isinstance(note, str):
        try:
            note = json.loads(note)
        except ValueError:
            return {}
    return note if isinstance(note, dict) else {}


# ---------------------------------------------------------------------------
# Satır üretimi
# ---------------------------------------------------------------------------

def _kanit_sayfa(cand):
    parts = cand.get('kanit_parcalari') or _note(cand).get('kanit_parcalari')
    if parts:
        pages = sorted({int(p['sayfa']) for p in parts if p.get('sayfa') is not None})
    else:
        start = int(cand['sayfa'])
        end = int(cand.get('sayfa_bitis') or start)
        pages = list(range(start, end + 1))
    return ', '.join(str(p) for p in pages)


def _olcut(cand):
    base = cand.get('sonuc_olcutu_tr') or cand.get('klinik_bilgi_en')
    parts = [base]
    if cand.get('hasta_grubu'):
        parts.append(cand['hasta_grubu'])
    text = ' — '.join(p for p in parts if p)
    if cand.get('comparator'):
        text += f" vs {cand['comparator']}"
    unit = cand.get('unit')
    if unit and unit not in text and unit not in str(cand.get('deger') or ''):
        text += f' ({unit})'          # birim için sütun yok: kaybolmaz, deger değişmez
    return text


_SAYI = r'[+−-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|\.\d+)'
_ETKI = re.compile(rf'\b(aHR|HR|RR|(?-i:OR)|IRR|AUC|odds ratio|relative risk|hazard ratio|incidence rate ratio)\b'
                   rf'(?:\s*\[\w+\])?(?:\s*\))?(?:\s+with\s+\w+)?\s*[,=:]?\s*({_SAYI})(?!\w|[.,]\d)', re.I)
_P = re.compile(r'(?<!\w)_?p_?\s*([=<>≤≥]\s*(?:0(?:[.,]\d+)?|1(?:[.,]0+)?|\.\d+))(?!\w|[.,]\d)', re.I)
_CI = re.compile(rf'\b95\s*%\s*CI\s*[,=:]?\s*({_SAYI}\s*(?:[–−-]|\bto\b)\s*{_SAYI})', re.I)
_DOZ = re.compile(r'(?P<miktar>\b\d+(?:[.,]\d+)?\s+(?:mg|mcg|µg|g))'
                  r'(?:(?:\s+(?!once\b|twice\b|daily\b)[a-z][a-z-]*)?'
                  r'\s+(?P<siklik>(?:(?:once|twice)\s+)?daily))?', re.I)
_ETKI_ADI = {'AHR': 'HR', 'AUC': 'AUC / C-istatistigi', 'ODDS RATIO': 'OR',
             'RELATIVE RISK': 'RR', 'HAZARD RATIO': 'HR', 'INCIDENCE RATE RATIO': 'IRR'}


def _tek_kanitli(desen, metin, kanit):
    matches = list(desen.finditer(metin))
    if len(matches) == 1 and matches[0][0] in kanit:
        return matches[0]
    return None


def _doz(c):
    es = _tek_kanitli(_DOZ, c['klinik_bilgi_en'], c['kanit_cumle'])
    if es:
        return ' '.join(parca for parca in (es['miktar'], es['siklik']) if parca)
    return None


def _istatistik(c, kontroller):
    if c.get('kanit_turu') != 'metin' and kontroller.get('tablo_hucre') != 'gecti':
        return {}
    metin = ' '.join(c['klinik_bilgi_en'].split())
    kanit = ' '.join(c['kanit_cumle'].split())
    if metin.rstrip('.').rstrip() not in kanit:
        return {}
    if any(len(list(desen.finditer(metin))) > 1 for desen in (_ETKI, _P, _CI)):
        return {}
    sonuc = {}
    etki = _tek_kanitli(_ETKI, metin, kanit)
    if etki and c.get('etki_turu') is None and c.get('deger') is None:
        tur = etki[1].upper()
        if tur != 'AHR' or re.search(r'\b(?:aHR|adjusted)\b', _olcut(c), re.I):
            sonuc.update(etki_turu=_ETKI_ADI.get(tur, tur), deger=etki[2])
    for alan, desen in (('p', _P), ('ci95', _CI)):
        es = _tek_kanitli(desen, metin, kanit)
        if es and c.get(alan) is None:
            sonuc[alan] = es[1]
    return sonuc


def _ek_sonuc(c, kontroller):
    if (c.get('kanit_turu') != 'tablo' or not c.get('hasta_grubu') or not c.get('deger')
            or any(kontroller.get(k) != 'gecti' for k in ('tablo_hucre', 'dq_grup'))):
        return False
    tur = c.get('bilgi_turu')
    return (tur in ('tani', 'ilac') or
            (tur in ('diger', 'hasta_grubu') and c.get('baglam') == 'study_finding' and bool(c.get('p'))))


def _varlik_indeksi(sozluk):
    """{tür: {satir_hash: id}}, {tür: {id: yüzey biçimleri}}."""
    by_hash, forms = {}, {}
    for kind, idcol in NS.SOZLUK_TABLOLARI.items():
        by_hash[kind], forms[kind] = {}, {}
        for it in sozluk.get(kind, []):
            forms[kind][it[idcol]] = list(it.get('yuzey_bicimleri') or [])
            for h in it.get('kaynak_adaylar') or []:
                by_hash[kind][h] = it[idcol]
    return by_hash, forms


_UNSTABLE_ANGINA = re.compile(r'\bunstable[\s\-–‑]+angina\b', re.I)


def semptom_bahisleri(text, varliklar):
    """Hastalık ifadesinin içindeki anjina, semptom bahsi olarak sayılmaz."""
    hastalik = [m.span() for m in _UNSTABLE_ANGINA.finditer(text or '')]
    return [b for b in bahisler(text, varliklar) if not any(b[1] < e and s < b[2] for s, e in hastalik)]


def _kendi_varlik(cand, kind, vid, forms):
    """Adayın sözlükteki kendi varlığı metninde olumsuzlanmadan geçiyor mu: (aralık | None, sorun | None)."""
    one = {vid: forms[kind].get(vid, [])}
    ara = semptom_bahisleri if kind == 'semptom' else bahisler
    kanit = cand.get('kanit_cumle') or ''
    em = ara(kanit, one)
    if em:                                    # kanıtta geçiyorsa karar kanıta göre: olumsuz bahis desteklemez
        pos = [b for b in em if not b[3]]
        return ((pos[0][1], pos[0][2]), None) if pos else (None, 'kendi_varlik_olumsuz')
    if (kind == 'semptom' and _UNSTABLE_ANGINA.search(kanit)
            and any(re.search(r'\bangina\b', bicim, re.I) for bicim in one[vid])):
        return None, 'kendi_varlik_metinde_yok'
    for field in ('klinik_bilgi_en', 'mudahale_en', 'sonuc_olcutu_tr'):   # tablo kaydı: varlık satır / sütun adında
        ms = ara(cand.get(field) or '', one)
        if ms:
            return (None, None) if any(not neg for *_, neg in ms) else (None, 'kendi_varlik_olumsuz')
    return None, 'kendi_varlik_metinde_yok'


def tablo_satir_bicimi(cand, kontroller):
    if cand.get('kanit_turu') == 'tablo' and kontroller.get('tablo_hucre') == 'gecti':
        satir = cand.get('kanit_cumle') or ''
        if satir.startswith('|'):
            baslik = satir.split('|', 2)[1].strip()
            if baslik in (cand.get('klinik_bilgi_en'), cand.get('mudahale_en')):
                return baslik
    return ''


def varlik_iliskisi(cand, kind, vid, forms, kontroller):
    """Sonuç satırında tedavi / tanı bağlantısının klinik ilişki desteği: (destekleniyor_mu, kaynak | gerekçe)."""
    span, sorun = _kendi_varlik(cand, kind, vid, forms)
    if sorun:
        return False, sorun
    one = {vid: forms[kind].get(vid, [])}
    if cand.get('kanit_turu') == 'tablo':
        if kontroller.get('tablo_hucre') != 'gecti':
            return False, 'tablo_hucre_dogrulanmadi'
        satir = tablo_satir_bicimi(cand, kontroller)
        satir_idleri = {v for v, s, e, neg in bahisler(satir, forms[kind]) if not neg and (s, e) == (0, len(satir))}
        if len(satir_idleri) == 1 and vid not in satir_idleri:
            return False, 'baska_varlik_tablo_satir_adi'
        if any(bahisler(cand.get(f) or '', one) for f in ('mudahale_en', 'klinik_bilgi_en', 'sonuc_olcutu_tr')):
            return True, 'tablo_hucresi+tablo_hucre'
        return False, 'varlik_hucre_satir_adinda_degil'
    if kontroller.get('klinik_iliski') in ('belirsiz', 'basarisiz'):
        return False, f"klinik_iliski {kontroller['klinik_iliski']}"
    ev, fact = cand.get('kanit_cumle') or '', cand.get('klinik_bilgi_en') or ''
    m = re.search(re.escape(fact), ev, re.I) if fact else None
    if span is None or m is None:
        return False, 'iliski_konumu_yok'
    lo, hi = _yan_cumle(ev, m.start())
    if not lo <= span[0] < hi:
        return False, 'farkli_yan_cumle'
    if _karsilastirma(ev[lo:hi], forms[kind]):
        return False, 'karsilastirma'
    return True, 'ayni_yan_cumle'


def aktarim_denetle(cand, row):
    """Sonuç satırında değer / birim / GA / p / hasta grubu / kanıt korunmuş mu: sorun metni ya da None."""
    for k in ('deger', 'ci95', 'p'):
        if row.get(k) != cand.get(k):
            return f'{k} değişti: {row.get(k)!r} != {cand.get(k)!r}'
    etki = cand.get('etki_turu')
    if row.get('etki_turu') != ETKI_TURU.get(etki, etki):
        return 'etki_turu değişti'
    olcut = row.get('olcut') or ''
    if cand.get('unit') and cand['unit'] not in olcut and cand['unit'] not in str(cand.get('deger') or ''):
        return 'birim kayboldu'
    for k in ('hasta_grubu', 'comparator'):
        if cand.get(k) and cand[k] not in olcut:
            return f'{k} kayboldu'
    if row.get('kanit_cumle') != cand.get('kanit_cumle') or str(cand['sayfa']) not in row.get('kanit_sayfa', '').split(', '):
        return 'kanıt / sayfa değişti'
    return None


def iliski_kur(adaylar, sozluk, makale_eslesme, dogrulama, sayfalar=None, kayit_defteri=None):
    """adaylar: {document_id: [aday]} (aday dosyası sırası); sozluk: normal-sozluk-v1; makale_eslesme: {pdf_sha256:
    makale_id} (yalnız doğrulanmış); dogrulama: {satir_hash: durum} (dogrulama_durumlari; satıra yalnız 'kabul' kararlı
    adaylar girer); sayfalar: {document_id: {sayfa: metin}} verilirse kanıt rag_aktarim.source_check ile yeniden denetlenir
    ve hasta grubu etiketi sayfada aranır. Dönüş: {'satirlar', 'eslesme', 'inceleme', 'ozet'}."""
    from src.rag_aktarim import satir_hash, source_check
    hatalar = NS.sozluk_dogrula(sozluk, NS.referans_icd10())
    if hatalar:
        raise IliskiHatasi(f'sözlük arayüze uymuyor: {hatalar[:5]}')
    sema = NS.beklenen_sema()['tablolar']
    by_hash, forms = _varlik_indeksi(sozluk)
    satirlar = {t: [] for t in ILISKI_TABLOLARI}
    kaynaklar = {t: [] for t in ILISKI_TABLOLARI}
    inceleme, gorulen = [], {}

    def kayit(h, doc, asama, neden, tablo=None):
        karar = next((k for k, v in KARAR.items() if asama in v), 'bilgi')
        inceleme.append({'satir_hash': h, 'document_id': doc, 'tablo': tablo, 'asama': asama, 'neden': neden,
                         'karar': karar})

    for doc, cands in adaylar.items():
        makale = makale_eslesme.get(doc)
        hashes = [satir_hash(doc, c) for c in cands]
        if makale is None:
            for h in hashes:
                kayit(h, doc, 'makale', 'PDF SHA-256 doğrulanmış bir makale kimliğiyle eşleşmiyor')
            continue
        belge_forms = forms
        if kayit_defteri is not None:
            from src.normal_sozluk import belge_yuzey_bicimleri
            belge_forms = {**forms, **{tur: {vid: [*fs, *belge_yuzey_bicimleri(kayit_defteri, tur, vid, doc)]
                                          for vid, fs in forms[tur].items()} for tur in ('tedavi', 'tani', 'semptom')}}
        texts = [c.get('kanit_cumle') or '' for c in cands] + [c.get('klinik_bilgi_en') or '' for c in cands]
        hastaliklar = {vid: list(fs) for vid, fs in forms['hastalik'].items()}
        for abbr, vid in kisaltmalar(texts, forms['hastalik']).items():
            if abbr not in hastaliklar[vid]:
                hastaliklar[vid].append(abbr)
        for idx, (c, h) in enumerate(zip(cands, hashes)):
            tablo = HEDEF.get(c.get('bilgi_turu'))
            durum = dogrulama.get(h)
            kontroller = (durum or {}).get('kontroller') or {}
            hedefler = [(tablo, False)] if tablo else []
            if _ek_sonuc(c, kontroller):
                hedefler.append(('sonuc', True))
            if not hedefler:
                kayit(h, doc, 'hedef_tablo_yok', f"bilgi_turu {c.get('bilgi_turu')!r} i?in hedef tablo yok")
                continue
            karar, gerekce = dogrulama_karari(durum)
            if karar != 'kabul':
                kayit(h, doc, 'dogrulama_ret' if karar == 'ret' else ('dogrulama_yok' if durum is None else 'dogrulama_belirsiz'),
                      gerekce, tablo)
                continue
            for tablo, ek_sonuc in hedefler:
                baglantilar, turetilen = {}, {}
                if sayfalar is not None:
                    problem = source_check({**c, 'taslak_notu': _note(c)}, sayfalar[doc])
                    if problem:
                        kayit(h, doc, 'kaynak_dogrulamasi', problem, tablo)
                        continue
                baglam = BAGLAM.get(c.get('baglam'))
                if baglam is None:
                    kayit(h, doc, 'baglam', f"baglam {c.get('baglam')!r} şema karşılığı yok", tablo)
                    continue
                row = {'makale_id': makale}
                own_kind = KENDI_VARLIK.get(tablo)
                own_span = None
                if own_kind:
                    vid = by_hash[own_kind].get(h)
                    if vid is None:
                        kayit(h, doc, 'sozluk_id_yok', f'{own_kind} sözlüğünde bu adaya eşlenen varlık yok', tablo)
                        continue
                    own_span, sorun = _kendi_varlik(c, own_kind, vid, belge_forms)
                    if sorun and not (tablo == 'makale_hastalik' and sorun == 'kendi_varlik_olumsuz'
                                      and c.get('baglam') == 'exclusion_criterion'):
                        kayit(h, doc, sorun, f'{own_kind} varlığı {vid} adayın metninde kanıtla desteklenmiyor', tablo)
                        continue
                    row[NS.SOZLUK_TABLOLARI[own_kind]] = vid
                if tablo != 'makale_hastalik' and not ek_sonuc:
                    hid, neden = hastalik_bagla(c, hastaliklar, own_span, kontroller,
                                                sayfalar[doc] if sayfalar is not None else None)
                    row['hastalik_id'] = hid
                    baglantilar['hastalik'] = neden
                    if hid is None:
                        kayit(h, doc, 'hastalik_null', neden, tablo)
                if tablo == 'hastalik_semptom':
                    row['iliski'] = None
                elif tablo == 'hastalik_tani':
                    row.update({'olcut': c.get('klinik_bilgi_en') if c.get('bilgi_turu') == 'tani_kriteri' else None,
                                'ajan': None})
                elif tablo == 'hastalik_tedavi':
                    row.update({'rol': None, 'doz': c.get('klinik_bilgi_en') if c.get('bilgi_turu') == 'doz' else None,
                                'yol': None, 'sure': None})
                    if c.get('bilgi_turu') == 'ilac' and (doz := _doz(c)):
                        row['doz'] = turetilen['doz'] = doz
                elif tablo == 'sonuc':
                    for kind in (() if ek_sonuc else ('tedavi', 'tani')):
                        vid = by_hash[kind].get(h)
                        if vid is not None:
                            destek, neden = varlik_iliskisi(c, kind, vid, belge_forms, kontroller)
                            baglantilar[kind] = neden
                            if not destek:
                                kayit(h, doc, f'{kind}_null', neden, tablo)
                                vid = None
                        row[f'{kind}_id'] = vid
                    if not ek_sonuc:
                        turetilen = _istatistik(c, kontroller)
                    olcum = {**c, **turetilen}
                    et = olcum.get('etki_turu')
                    if et is not None and et not in ETKI_TURU and et not in ETKI_AYNI:
                        kayit(h, doc, 'etki_turu', f'etki_turu {et!r} için şema karşılığı yok; olduğu gibi bırakıldı', tablo)
                    row.update({'olcut': _olcut(c), 'etki_turu': ETKI_TURU.get(et, et), 'deger': olcum.get('deger'),
                                'ci95': olcum.get('ci95'), 'p': olcum.get('p'), 'yon': None})
                row.update({'baglam': baglam, 'kanit_sayfa': _kanit_sayfa(c), 'kanit_cumle': c.get('kanit_cumle')})
                cols = [x['ad'] for x in sema[tablo]['sutunlar']]
                ordered = {k: (None if k == 'satir_no' else row.get(k)) for k in cols}
                sorun = satir_denetle(tablo, ordered, sema)
                if sorun:
                    if tablo == 'sonuc' and sorun.startswith('olcut') and not c.get('sonuc_olcutu_tr'):
                        sorun += ('; sonuc_olcutu_tr yok ve kaynakla doğrulanmış daha kısa ölçüt adı bulunmuyor '
                                  '(kırpma yapılmaz)')
                    kayit(h, doc, 'sema', sorun, tablo)
                    continue
                if tablo == 'sonuc':
                    sorun = aktarim_denetle(olcum, ordered)
                    if sorun:
                        kayit(h, doc, 'aktarim_denetimi', sorun, tablo)
                        continue
                key = (tablo,) + tuple(v for k, v in ordered.items() if k != 'satir_no')
                if key in gorulen:
                    kayit(h, doc, 'tekrar', f'aynı satır {gorulen[key][:12]} adayından üretildi', tablo)
                    continue
                gorulen[key] = h
                satirlar[tablo].append((makale, int(c['sayfa']), idx, ordered))
                kaynaklar[tablo].append((h, {'deterministik': durum.get('deterministik'), 'semantik': durum.get('semantik'),
                                             'insan': durum.get('insan')}, baglantilar, turetilen))
    eslesme = []
    for tablo in ILISKI_TABLOLARI:
        order = sorted(range(len(satirlar[tablo])), key=lambda i: satirlar[tablo][i][:3])
        sayac, out = Counter(), []
        for i in order:
            makale, _, _, row = satirlar[tablo][i]
            sayac[makale] += 1
            row['satir_no'] = sayac[makale]
            out.append(row)
            h, durum, baglantilar, turetilen = kaynaklar[tablo][i]
            eslesme.append({'tablo': tablo, 'makale_id': makale, 'satir_no': row['satir_no'], 'satir_hash': h,
                            'karar': 'kabul', 'dogrulama': durum, 'baglantilar': baglantilar})
            if turetilen:
                eslesme[-1]['turetilen'] = {alan: row[alan] for alan in turetilen}
        satirlar[tablo] = out
    ozet = {'satir': {t: len(v) for t, v in satirlar.items()},
            'inceleme': dict(Counter(r['asama'] for r in inceleme)),
            'karar': dict(Counter(r['karar'] for r in inceleme)),
            'hastalik_bagli': {t: sum(r['hastalik_id'] is not None for r in satirlar[t]) for t in ILISKI_TABLOLARI
                               if t != 'makale_hastalik'}}
    return {'satirlar': satirlar, 'eslesme': eslesme, 'inceleme': inceleme, 'ozet': ozet}


INCELEME_BICIMI = 'normal-iliski-inceleme-v1'


def onceki_aktarimi_koru(out, onceki):
    """Önceki aktarım anahtarlarını ve alanlarını korur, kanıtlı tamamlamaları ekler."""
    def indeks(aktarim):
        rows = {(t, r['makale_id'], r['satir_no']): r for t, rs in aktarim['satirlar'].items() for r in rs}
        return {(e['tablo'], e['makale_id'], e['satir_hash']): (rows[e['tablo'], e['makale_id'], e['satir_no']], e)
                for e in aktarim['eslesme']}

    eski, yeni = indeks(onceki), indeks(out)
    sayac = Counter()
    for (tablo, makale, _), (row, _) in eski.items():
        sayac[tablo, makale] = max(sayac[tablo, makale], row['satir_no'])
    satirlar = {t: [] for t in ILISKI_TABLOLARI}
    eslesme = []
    for kimlik, (row, e) in (eski | yeni).items():
        tablo, makale, _ = kimlik
        if kimlik in eski:
            onceki_row, onceki_e = eski[kimlik]
            tamamlanan = {alan: deger for alan, deger in e.get('turetilen', {}).items()
                          if onceki_row[alan] is None}
            row = {**onceki_row, **tamamlanan}
            e = dict(onceki_e)
            if tamamlanan:
                e['turetilen'] = tamamlanan
        else:
            sayac[tablo, makale] += 1
            row = {**row, 'satir_no': sayac[tablo, makale]}
        satirlar[tablo].append(row)
        eslesme.append({**e, 'satir_no': row['satir_no']})
    for rows in satirlar.values():
        rows.sort(key=lambda r: (r['makale_id'], r['satir_no']))
    out.update(satirlar=satirlar, eslesme=eslesme)
    out['ozet']['satir'] = {t: len(rows) for t, rows in satirlar.items()}
    out['ozet']['hastalik_bagli'] = {t: sum(r['hastalik_id'] is not None for r in rows)
                                    for t, rows in satirlar.items() if t != 'makale_hastalik'}
    return out


def inceleme_uygula(out, liste, belge, dosya_adi=None):
    """İnsan incelemesi listesini iliski_kur çıktısına yerinde uygular: listedeki her (satir_hash, tablo, alan) satırda
    NULL yazılır, bağlantı gerekçesi 'insan_incelemesi' olur ve 'insan_incelemesi' inceleme kaydı eklenir. Satır sayısı
    değişmez; kaynak aday ve sözlük değişmez. belge: {satir_hash: document_id} (kaynak aday kümesi). Kayıt kaynak adaylarda
    yoksa, satır yoksa ya da alandaki değer 'mevcut' ile aynı değilse IliskiHatasi (hiçbir şey uygulanmaz)."""
    if liste.get('bicim') != INCELEME_BICIMI:
        raise IliskiHatasi(f"inceleme listesi biçimi {liste.get('bicim')!r}, beklenen {INCELEME_BICIMI!r}")
    rows = {(t, r['makale_id'], r['satir_no']): r for t, rs in out['satirlar'].items() for r in rs}
    es = {(e['tablo'], e['satir_hash']): e for e in out['eslesme']}
    plan = []
    for k in liste['kayitlar']:
        h, alan = k['satir_hash'], k['alan']
        if h not in belge:
            raise IliskiHatasi(f'{h[:12]}: inceleme kaydı kaynak adaylarda yok')
        e = es.get((k['tablo'], h))
        if e is None:
            raise IliskiHatasi(f"{h[:12]}: {k['tablo']} satırı yok")
        r = rows[(e['tablo'], e['makale_id'], e['satir_no'])]
        if not alan.endswith('_id') or alan not in r or r[alan] != k['mevcut']:
            raise IliskiHatasi(f"{h[:12]} {alan}: {r.get(alan)!r} != beklenen {k['mevcut']!r}")
        plan.append((k, e, r))
    for k, e, r in plan:
        r[k['alan']] = None
        e['baglantilar'][k['alan'][:-3]] = 'insan_incelemesi'
        out['inceleme'].append({'satir_hash': k['satir_hash'], 'document_id': belge[k['satir_hash']], 'tablo': k['tablo'],
                                'asama': 'insan_incelemesi',
                                'neden': f"{k['alan']}={k['mevcut']} kalıcı aktarıma girmez: {k['gerekce']}", 'karar': 'null'})
    o = out['ozet']
    o['inceleme'] = dict(Counter(r['asama'] for r in out['inceleme']))
    o['karar'] = dict(Counter(r['karar'] for r in out['inceleme']))
    o['hastalik_bagli'] = {t: sum(r['hastalik_id'] is not None for r in out['satirlar'][t]) for t in out['satirlar']
                           if t != 'makale_hastalik'}
    o['inceleme_listesi'] = {'dosya': dosya_adi, 'uygulanan': len(plan)}
    return out


def satir_denetle(tablo, row, sema):
    """Hedef sütunlara birebir uyum: sütun adları ve sırası, NOT NULL (satir_no hariç: sonra atanır), VARCHAR uzunluğu,
    INT alanlarında tamsayı. Dönüş: sorun metni ya da None (kırpma yapılmaz)."""
    spec = sema[tablo]['sutunlar']
    if list(row) != [c['ad'] for c in spec]:
        return f'sütunlar hedefle aynı değil: {list(row)}'
    for c in spec:
        v = row[c['ad']]
        if v is None:
            if c['null_olamaz'] and c['ad'] != 'satir_no':
                return f"{c['ad']} zorunlu"
            continue
        m = re.match(r'(\w+)(?:\((\d+)\))?', c['tip'])
        if m.group(1) == 'int' and (not isinstance(v, int) or isinstance(v, bool)):
            return f"{c['ad']} tamsayı olmalı"
        if m.group(1) != 'int' and not isinstance(v, str):
            return f"{c['ad']} metin olmalı"
        if m.group(2) and len(v) > int(m.group(2)):
            return f"{c['ad']} {len(v)} karakter (en çok {m.group(2)})"
        hata = NS.deger_hatasi(tablo, c['ad'], v)
        if hata:
            return hata
    return None


def aday_kumesi(paths):
    """normal_sema.aday_kumesi_oku (ortak okuyucu; belge bazlı taslak ve normal-aday-v1); hatası IliskiHatasi olur."""
    try:
        return NS.aday_kumesi_oku(paths)
    except NS.NormalSemaHatasi as exc:
        raise IliskiHatasi(str(exc)) from exc


def aday_dosyalari(paths):
    """Aday dosyaları (belge bazlı taslak: document_id + adaylar, ya da normal-aday-v1 birleşik JSON)
    -> {document_id: [aday]}."""
    return aday_kumesi(paths)['adaylar']


def cli_dogrulama(kume, rapor=None, semantik=None, hash_esleme=None):
    """CLI doğrulama durumları: normal-aday-v1 kayıtlarının dosyadaki durumları; taslak adayları için raporlar
    (dogrulama_durumlari). İkisi aynı adayda farklıysa hata (kurallar değişmez, yalnız kaynak birleştirilir)."""
    taslak = [k['satir_hash'] for k in kume['kayitlar'] if k['satir_hash'] not in kume['dogrulama']]
    if taslak and not rapor:
        raise IliskiHatasi(f'{len(taslak)} taslak adayı için --rapor gerekli (doğrulama durumları dosyada yok)')
    durumlar = dogrulama_durumlari(rapor, semantik, hash_esleme) if rapor else {}
    for h, d in kume['dogrulama'].items():
        if h in durumlar and durumlar[h] != d:
            raise IliskiHatasi(f'{h[:12]}: dosyadaki doğrulama durumu raporlarla uyuşmuyor')
        durumlar[h] = d
    return durumlar


def main(argv=None):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_iliski')
    sub = p.add_subparsers(dest='komut', required=True)
    k = sub.add_parser('kur', help='ilişki tablolarının satırlarını JSON olarak üretir (veritabanı yok)')
    k.add_argument('--adaylar', required=True, nargs='+')
    k.add_argument('--sozluk', required=True)
    k.add_argument('--rapor', nargs='+', help='deterministik doğrulama raporları (*.dogrulama.json ya da klasör); '
                   'normal-aday-v1 dosyasında durumlar dosyadan okunur, taslak adayları için gerekli')
    k.add_argument('--semantik', help='semantik doğrulama sonuçları (sonuclar.json)')
    k.add_argument('--hash-esleme', help='semantik sonuçlar için metaveri hash eşlemesi')
    k.add_argument('--pdf-klasoru', default=str(NS.ROOT / 'data' / 'pdfs'))
    k.add_argument('--kaynak-dogrulama', action='store_true', help='kanıtı PDF sayfalarında yeniden denetle')
    k.add_argument('--inceleme', help='insan incelemesi listesi (normal-iliski-inceleme-v1): listedeki alanlar NULL yazılır')
    k.add_argument('--onceki-aktarim', help='satır anahtarları ve alanları korunacak önceki ilişki çıktısı')
    k.add_argument('--sozluk-eslesmeleri', help='önceki aktarıma eklenecek incelenmiş sözlük bileşenleri')
    k.add_argument('--bilesen-kararlari', help='sözlük bileşenlerinin kapsam ve ilişki kararları')
    k.add_argument('--cikti', required=True)
    args = p.parse_args(argv)
    if args.sozluk_eslesmeleri:
        if not args.onceki_aktarim or not args.bilesen_kararlari or args.inceleme:
            p.error('sözlük bileşenleri için önceki aktarım ve bileşen kararları gerekli; önceki inceleme kararları korunur')
    elif args.bilesen_kararlari:
        p.error('bileşen kararları için sözlük eşleşmeleri gerekli')

    def oku(path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    pdfs = NS.pdf_kimlikleri(args.pdf_klasoru)
    ok, _ = NS.dogrulanan_makaleler(NS.kaynak_oku(), set(pdfs))
    kume = aday_kumesi(args.adaylar)
    adaylar = kume['adaylar']
    makale = {s: m for m, s in ok}
    for doc, mid in kume['makale'].items():       # dosyadaki makale_id yalnız PDF doğrulamasıyla aynıysa geçerli
        if makale.get(doc) != mid:
            raise IliskiHatasi(f'{doc[:12]}: dosyadaki makale_id {mid!r} PDF SHA-256 doğrulamasıyla eşleşmiyor')
    if args.sozluk_eslesmeleri:
        from src.normal_iliski_bilesen import bilesenleri_ekle
        from src.pilot_clinical import pdf_pages
        liste = oku(args.sozluk_eslesmeleri)
        belgeler = {b['document_id'] for b in liste['eslesmeler'] if b['durum'] == 'potansiyel'}
        sayfalar = {doc: pdf_pages(str(Path(args.pdf_klasoru) / pdfs[doc]))[1] for doc in sorted(belgeler)}
        out = bilesenleri_ekle(oku(args.onceki_aktarim), oku(args.sozluk),
                               {a['satir_hash']: a for a in kume['kayitlar']}, makale, sayfalar, liste,
                               oku(args.bilesen_kararlari))
        with open(args.cikti, 'x', encoding='utf-8') as handle:
            json.dump(out, handle, ensure_ascii=False, indent=1)
        print(json.dumps(out['ozet'], ensure_ascii=False, indent=1))
        return
    sayfalar = None
    if args.kaynak_dogrulama:
        from src.pilot_clinical import pdf_pages
        sayfalar = {doc: pdf_pages(str(Path(args.pdf_klasoru) / pdfs[doc]))[1] for doc in adaylar if doc in pdfs}
    durumlar = cli_dogrulama(kume, args.rapor, args.semantik, args.hash_esleme)
    from src.normal_sozluk import KAYIT_YOLU, kayit_oku
    out = iliski_kur(adaylar, oku(args.sozluk), makale, durumlar, sayfalar, kayit_defteri=kayit_oku(KAYIT_YOLU))
    if args.inceleme:
        from src.rag_aktarim import satir_hash
        belge = {satir_hash(doc, c): doc for doc, cands in adaylar.items() for c in cands}
        inceleme_uygula(out, json.loads(Path(args.inceleme).read_text(encoding='utf-8')), belge, Path(args.inceleme).name)
    if args.onceki_aktarim:
        onceki_aktarimi_koru(out, json.loads(Path(args.onceki_aktarim).read_text(encoding='utf-8')))
    with open(args.cikti, 'x', encoding='utf-8') as handle:
        json.dump(out, handle, ensure_ascii=False, indent=1)
    print(json.dumps(out['ozet'], ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
