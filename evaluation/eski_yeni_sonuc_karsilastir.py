"""Eski Clinical Outcomes kümelerinin güncel sonuc tablosuyla karşılaştırılması (değerlendirme aracı; test değil).
Veritabanı, API, yazma yok; girdiler salt okunur. Eski kayıtlar YALNIZ bu araçta okunur: üretim hattına, istemlere,
önbelleğe ya da SQL aktarımına girmez (tests/test_eski_yeni_sonuc_karsilastir.py src/ için denetler).

  python -m evaluation.eski_yeni_sonuc_karsilastir --sql <mysqldump.sql> --insan <478.json> --otomatik <906.json> \\
      --rag <rag kökü (manifest.json: document_id -> makale_id)> [--cikti ...]

İki küme AYRI karşılaştırılır (478 insan doğrulamalı; 906 eski otomatik). 478'lik küme eksiksiz bir referans
değildir: oranlar 'içerik/kanıt örtüşmesi'dir (eski kaydın kanıtı / içeriği güncel tabloda bir satırla örtüşüyor mu);
klinik eşdeğerlik ya da doğruluk diye sunulmaz. Ana oran tekil (birebir) atamadır; çoktan bire oran ek bilgidir.
Aynı kanıt cümlesindeki farklı ölçüt / grup / karşılaştırma / yön (ör. aynı cümlede iki sonlanım ya da iki kol)
yanlış eşleşme oluşturabilir: örtüşme kanıt ve istatistik üzerinden kurulur, ölçütün anlamı denetlenmez.

Aday (yalnız aynı makale):
  metin referansı  eski kanıt ([s.N] işaretleri silinip normalize) güncel kanıtın ilk satırıyla eşit ya da biri
                   diğerini kapsıyor (ilk 80 karakter kuralı dahil).
  tablo referansı  ('Table N – <satır etiketi>'): sayfa kümeleri kesişen, kanıtı tablo satırı olan güncel satır; satır
                   etiketinin sözcükleri satırın İLK hücresinin sözcükleriyle aynı (birebir) ya da onların alt kümesi.
İstatistik: eski statistical_result -> etki türü, değer, CI95, p, analiz (906'daki 'oran / yuzde', 'diger',
'univariate', 'multivariate' önekleri ayrıştırılır). Güncel analiz olcut'tan (sonuc_aktarim.satir_analizi).
  tam      eskide dolu bütün istatistik alanları güncelde aynı (değer sonuc_degerlendir.alan_dogru; CI tire
           normalize; p işleçli eşitlik); niteliksel eski değerde (Decreased …) güncel satır 'sayısal değer yok'.
  eksik    çelişki yok, ama eskide dolu bir alan güncelde boş.
  celiski  iki tarafta dolu bir alan farklı.
Durum (eski kayıt başına en iyi aday; öncelik birebir > icerik > olasi):
  birebir   metin: kanıt eşit, sayfa eşit, istatistik tam (eskide istatistik yoksa güncelde değer de yok), bağlam
            eşit. tablo: etiket ilk hücreye eşit, sayfa eşit, istatistik tam, bağlam eşit, tek en iyi aday.
  icerik    kanıt / etiket eşleşiyor ve istatistik tam (eskide istatistik yoksa: kanıt eşleşmesi yeter); fark yalnız
            biçim / sayfa / bağlam / kanıt kapsamında.
  olasi     kanıt / etiket eşleşiyor ama istatistik eksik / çelişkili; ya da
            kanıt eşleşmeden aynı sayfada bulgunun en az 3 anlamlı sözcüğü ve en az yarısı güncel kanıtta. Elle
            inceleme gerektirir.
  eslesmeme aday yok.
  belirsiz  eşit puanlı birden çok aday (aynı kanıt ve istatistik; beraberlik istatistik uyuşması, kanıt eşitliği,
            sayfa, bulgu ile güncel olcut sözcük örtüşmesi, satir_no sırasıyla bozulamadı): birebir -> icerik,
            ayrıca sayılır.
Metin referansında statistical_result boşsa bulgu metnindeki tek belirsizliksiz istatistik kullanılır.
  yeni      (küme başına) hiçbir eski kayıtla birebir / içerik eşleşmesi almayan güncel satır; bunların olası
            eşleşmesi olanları ayrıca sayılır.
Karşılanma iki biçimde: (a) çoktan bire izinli; (b) birebir atama (durum sırasıyla, deterministik açgözlü).
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from evaluation import sonuc_baglanti_fark as F
from evaluation import sonuc_degerlendir as SD
from src import sonuc_istatistik as I
from src.sonuc_aktarim import _kanit_anahtari, satir_analizi
from src.sonuc_cikarim import _karsilastir, _sayi_anahtari

CIKTI = Path('evaluation/reports/eski_yeni_sonuc')
DURUMLAR = ('birebir', 'icerik', 'olasi', 'eslesmeme')
SIRA = {d: i for i, d in enumerate(DURUMLAR)}
IST_ALANLARI = ('etki_turu', 'deger', 'ci95', 'p', 'analiz')
ONEK = {'oran / yuzde': ('etki_turu', 'oran / yüzde'), 'diger': ('etki_turu', 'diğer'),
        'univariate': ('analiz', 'univariate'), 'multivariate': ('analiz', 'multivariate')}
_ONEK_RE = re.compile(r'^(oran / yuzde|diger|univariate|multivariate)\s+', re.I)
_PARANTEZ_CI = re.compile(r'^\s*(-?\d+(?:[.,]\d+)?%?)\s*\((?:95%\s*CI[:,]?\s*)?(-?\d+(?:\.\d+)?\s*[–-]\s*-?\d+(?:\.\d+)?)\)\s*$',
                          re.I)
_SN = re.compile(r'\[s\.(\d+)\]')
_SUP = re.compile(r'<sup>.*?</sup>|\^\S+', re.I)
_DURAK = {'the', 'and', 'of', 'in', 'with', 'for', 'to', 'a', 'an', 'or', 'by', 'was', 'were', 'is', 'are', 'be', 'as',
          'on', 'at', 'that', 'this', 'from', 'than', 'not', 'no', 'its', 'it', 'has', 'have', 'been'}


# --- Okuma ------------------------------------------------------------------------------------------------------------

def kume_oku(yol):
    data = F._json(yol)
    return data, data['kayitlar']


def belge_makale(rag_kok):
    return {man['document_id']: man['makale_id'] for man, _ in F.rag_oku(rag_kok)}


def makale_ata(kayitlar, belge_makale_esleme):
    """906: makale_id belge_kimligi'nden. Eşlenemeyen kayıtlar listelenir (karşılaştırmaya girmez)."""
    eslenmeyen = []
    for k in kayitlar:
        if not k.get('makale_id'):
            k['makale_id'] = belge_makale_esleme.get(k.get('belge_kimligi') or k.get('document_id'))
        if not k['makale_id']:
            eslenmeyen.append(k.get('id', k.get('sira')))
    return eslenmeyen


# --- Normalizasyon ----------------------------------------------------------------------------------------------------

def sayfalar(*degerler):
    """'5, 6', '3-4', '[s.7]' ... -> {5, 6, 3, 4, 7}."""
    out = set()
    for d in degerler:
        for a, b in re.findall(r'(\d+)\s*(?:[–-]\s*(\d+))?', str(d or '')):
            out.update(range(int(a), int(b) + 1) if b and int(b) >= int(a) and int(b) - int(a) < 20 else [int(a)])
    return out


def tablo_ref(r):
    return SD._tablo_ref(r)


def etiketler(r):
    """'Table 2 – AUC; Table 2 – P' -> ['auc', 'p'] (normalize)."""
    out = []
    for parca in str(r.get('evidence') or '').split(';'):
        m = re.match(r'^\s*Table\s+\S+\s*[–-]\s*(.+)$', parca.strip(), re.I)
        if m:
            out.append(_norm_etiket(m.group(1)))
    return [e for e in out if e]


def _norm_etiket(s):
    return ' '.join(re.findall(r'[a-z0-9%]+', _karsilastir(_SUP.sub(' ', s or ''))))


def ilk_hucre(kanit):
    satir = str(kanit or '').split('\n')[0].strip()
    if not satir.startswith('|'):
        return None
    hucreler = [h for h in satir.strip('|').split('|')]
    return _norm_etiket(hucreler[0]) if hucreler else None


def kanit_metni(r):
    return _karsilastir(_SN.sub(' ', r.get('evidence') or ''))


def anlamli(s):
    return {w for w in re.findall(r'[a-z0-9%]+', _karsilastir(s or '')) if len(w) > 2 and w not in _DURAK}


# --- İstatistik -------------------------------------------------------------------------------------------------------

def istatistik(s):
    """statistical_result -> {etki_turu, deger, ci95, p, analiz, nitel} ya da None. Ayrıştırılamayan değer metin
    olarak deger'de kalır ('ayristirilamadi' bayrağı)."""
    if not s or not str(s).strip():
        return None
    s = str(s).strip()
    ek = {}
    while True:
        m = _ONEK_RE.match(s)
        if not m:
            break
        alan, deger = ONEK[m.group(1).lower()]
        ek[alan] = deger
        s = s[m.end():]
    b = dict(SD.beklenen({'statistical_result': s}) or {})
    if b.get('etki_turu') is None and b.get('deger'):
        m = _PARANTEZ_CI.match(b['deger'])
        if m:
            b['deger'], b['ci95'] = m.group(1), m.group(2)
    for a, v in ek.items():
        if not b.get(a):
            b[a] = v
    b['nitel'] = SD.nitel_beklenen({**b, 'etki_turu': None} if b.get('etki_turu') in (None, 'diğer') else b)
    b['ayristirilamadi'] = bool(b.get('deger') and not b['nitel'] and not re.search(r'\d', b['deger']))
    return b


def eski_istatistik(r):
    """statistical_result; boşsa metin referansında bulgu (finding) metnindeki TEK belirsizliksiz istatistik
    (sonuc_degerlendir.kanittan_beklenen ile aynı kural). Kaynak 'kaynak' anahtarında."""
    b = istatistik(r.get('statistical_result'))
    if b:
        return {**b, 'kaynak': 'statistical_result'}
    if tablo_ref(r):
        return None
    f = SD.kanittan_beklenen({'evidence': r.get('finding')})
    if not f:
        return None
    return {'etki_turu': None, 'analiz': None, 'deger': None, 'ci95': None, 'p': None, **f, 'nitel': False,
            'ayristirilamadi': False, 'kaynak': 'finding'}


def _tire(s):
    return re.sub(r'\s+', '', str(s or '')).replace('–', '-').replace('—', '-')


def _p_norm(s):
    s = str(s or '').replace('≤', '<=').replace('≥', '>=')
    return re.sub(r'[^\d.<>=]', '', s).lstrip('=')


def alan_karsilastir(alan, eski, guncel_satir, guncel_deger):
    """'ayni' / 'farkli' / 'eskide_yok' / 'yenide_yok' / 'ikisinde_yok'."""
    if eski in (None, ''):
        return 'ikisinde_yok' if guncel_deger in (None, '') else 'eskide_yok'
    if guncel_deger in (None, ''):
        if alan == 'ci95' and _tire(eski) and _tire(eski) in _tire(guncel_satir.get('deger')):
            return 'ayni'                                   # güncel satır CI'yi değer metninde tutuyor
        return 'yenide_yok'
    if alan == 'deger':
        esit = SD.alan_dogru('deger', eski, guncel_satir)
    elif alan == 'ci95':
        esit = _tire(eski) == _tire(guncel_deger)
    elif alan == 'p':
        esit = _p_norm(eski) == _p_norm(guncel_deger) or _sayi_anahtari(eski) == _sayi_anahtari(guncel_deger) \
            and not re.search(r'[<>]', str(eski) + str(guncel_deger))
    elif alan == 'etki_turu':
        esit = str(eski).casefold() == str(guncel_deger).casefold()
    else:
        esit = eski == guncel_deger
    return 'ayni' if esit else 'farkli'


def guncel_istatistik(s):
    return {'etki_turu': s.get('etki_turu'), 'deger': s.get('deger'), 'ci95': s.get('ci95'), 'p': s.get('p'),
            'analiz': satir_analizi(s.get('olcut'))}


def istatistik_uyumu(b, s):
    """('tam' | 'eksik' | 'celiski' | 'yok', {alan: durum})."""
    if not b:
        return 'yok', {}
    g = guncel_istatistik(s)
    if b.get('nitel'):
        gd = str(s.get('deger') or '').strip()
        if not gd:
            d = {'deger': 'ayni' if s.get('etki_turu') == 'sayısal değer yok' else 'yenide_yok'}
        else:                                               # taban satırı niteliksel değeri metin olarak tutar
            d = {'deger': 'ayni' if gd.casefold() == str(b['deger']).strip().casefold() else 'farkli'}
        return {'ayni': 'tam', 'farkli': 'celiski'}.get(d['deger'], 'eksik'), d
    d = {a: alan_karsilastir(a, b.get(a), s, g[a]) for a in IST_ALANLARI}
    if any(v == 'farkli' for v in d.values()):
        return 'celiski', d
    # analiz sonuc'ta ayrı sütun değil (olcut ekinden okunur): güncelde yoksa eksik sayılmaz, yalnız raporlanır
    if any(v == 'yenide_yok' for a, v in d.items() if a != 'analiz'):
        return 'eksik', d
    return 'tam', d


def baglam_esit(r, s):
    hedef = SD.BAGLAM_REF.get(str(r.get('clinical_context') or '').strip().lower())
    if hedef is None:
        return None                                         # eşlenemez bağlam
    return hedef == s.get('baglam')


# --- Eşleştirme -------------------------------------------------------------------------------------------------------

def kanit_iliskisi(r, s):
    """Metin referansı: 'esit' / 'kapsiyor' / None."""
    a, b = kanit_metni(r).strip(), _kanit_anahtari(s.get('kanit_cumle')).strip()
    if not a or not b:
        return None
    if a == b:
        return 'esit'
    if a in b or b in a or a[:80] in b or b[:80] in a:
        return 'kapsiyor'
    return None


def etiket_iliskisi(r, s):
    hucre = ilk_hucre(s.get('kanit_cumle'))
    if not hucre:
        return None
    hw = set(hucre.split())
    sonuc = None
    for e in etiketler(r):
        if e == hucre:
            return 'esit'
        if set(e.split()) and set(e.split()) <= hw:
            sonuc = 'kapsiyor'
    return sonuc


def aday_degerlendir(r, s):
    """(durum, ayrıntı) ya da None (aday değil)."""
    b = r['_ist']
    sayfa_esit = bool(r['_sayfa'] & sayfalar(s.get('kanit_sayfa')))
    uyum, alanlar = istatistik_uyumu(b, s)
    baglam = baglam_esit(r, s)
    ayr = {'uyum': uyum, 'alanlar': alanlar, 'sayfa_esit': sayfa_esit, 'baglam_esit': baglam}
    if tablo_ref(r):
        if not sayfa_esit:
            return None
        iliski = etiket_iliskisi(r, s)
        if not iliski:
            return None
        ayr['kanit'] = iliski
        if uyum == 'tam':
            return ('birebir' if iliski == 'esit' and baglam else 'icerik'), ayr
        return 'olasi', ayr
    iliski = kanit_iliskisi(r, s)
    ayr['kanit'] = iliski
    if iliski:
        if uyum == 'yok':
            tam = iliski == 'esit' and sayfa_esit and s.get('deger') in (None, '') and baglam
            return ('birebir' if tam else 'icerik'), ayr
        if uyum == 'tam':
            return ('birebir' if iliski == 'esit' and sayfa_esit and baglam else 'icerik'), ayr
        return 'olasi', ayr
    if sayfa_esit:
        w = anlamli(r.get('finding'))
        ortak = w & anlamli(s.get('kanit_cumle'))
        if len(w) >= 3 and len(ortak) >= 3 and len(ortak) >= len(w) / 2:
            ayr['kanit'] = 'sozcuk_ortusmesi'
            ayr['ortak_sozcuk'] = len(ortak)
            return 'olasi', ayr
    return None


def _puan(durum, ayr, r, s):
    alanlar = ayr.get('alanlar') or {}
    olcut_ortak = len(anlamli(r.get('finding')) & anlamli(s.get('olcut')))   # İngilizce olcut'ta ayırt eder
    return (SIRA[durum], -sum(v == 'ayni' for v in alanlar.values()), -(ayr.get('kanit') == 'esit'),
            -bool(ayr.get('sayfa_esit')), -olcut_ortak, -(ayr.get('ortak_sozcuk') or 0))


def eslestir(eski, guncel):
    """Her eski kayıt için bütün adaylar ve en iyisi. Dönüş: [{'eski', 'durum', 'secilen', 'adaylar', 'belirsiz'}]."""
    makaleye_gore = defaultdict(list)
    for s in guncel:
        makaleye_gore[s['makale_id']].append(s)
    out = []
    for r in eski:
        r['_ist'] = eski_istatistik(r)
        r['_sayfa'] = sayfalar(r.get('page'), *_SN.findall(r.get('evidence') or ''))
        adaylar = []
        for s in makaleye_gore.get(r.get('makale_id'), []):
            d = aday_degerlendir(r, s)
            if d:
                adaylar.append((_puan(d[0], d[1], r, s), s['satir_no'], d[0], d[1], s))
        adaylar.sort(key=lambda x: (x[0], x[1]))
        if not adaylar:
            out.append({'eski': r, 'durum': 'eslesmeme', 'secilen': None, 'adaylar': [], 'belirsiz': False})
            continue
        en_iyi = adaylar[0]
        # Belirsiz: eşit puanlı birden çok aday (aynı kanıt / istatistik, ayırt edici alan yok). Eski kayıt içerik
        # olarak karşılanır, ama hangi satır olduğu belli olmadığından 'birebir' iddia edilmez.
        belirsiz = len(adaylar) > 1 and adaylar[1][0] == en_iyi[0] and en_iyi[2] != 'olasi'
        durum = 'icerik' if belirsiz and en_iyi[2] == 'birebir' else en_iyi[2]
        out.append({'eski': r, 'durum': durum, 'secilen': en_iyi[4], 'ayrinti': en_iyi[3], 'belirsiz': belirsiz,
                    'adaylar': [(a[4]['satir_no'], a[2]) for a in adaylar]})
    return out


def birebir_atama(eslesmeler):
    """Her güncel satır en çok bir eski kayda: bütün (eski, aday) çiftleri durum ve puan sırasıyla. {eski indeks: durum}."""
    ciftler = []
    for i, e in enumerate(eslesmeler):
        r = e['eski']
        for satir_no, durum in e['adaylar']:
            d = 'icerik' if e['belirsiz'] and durum == 'birebir' else durum
            ciftler.append((SIRA[d], i, satir_no, d, r.get('makale_id')))
    ciftler.sort()
    kullanilan, atanan = set(), {}
    for _, i, satir_no, d, makale in ciftler:
        if i in atanan or (makale, satir_no) in kullanilan:
            continue
        atanan[i] = d
        kullanilan.add((makale, satir_no))
    return atanan


# --- Özet -------------------------------------------------------------------------------------------------------------

KARSILASTIRILAMAZ = ('hasta_grubu', 'karsilastirilan_gruplar', 'birim_operator', 'baglantilar')


def guncel_doluluk(guncel):
    n = len(guncel)
    sayi = {'satir': n,
            'hasta_grubu_eki': sum('– grup:' in str(s.get('olcut') or '') for s in guncel),
            'karsilastirma_eki': sum('– karşılaştırma:' in str(s.get('olcut') or '') for s in guncel),
            'hastalik_id': sum(s.get('hastalik_id') is not None for s in guncel),
            'tani_id': sum(s.get('tani_id') is not None for s in guncel),
            'tedavi_id': sum(s.get('tedavi_id') is not None for s in guncel)}
    return sayi


NOTLAR = ['Ana oran tekil (birebir) atamadır: her güncel satır en çok bir eski kayda sayılır. Çoktan bire oran aynı '
          'güncel satırı birden çok eski kayda sayar; ek bilgidir.',
          'Aynı kanıt cümlesindeki farklı ölçüt / grup / karşılaştırma / yön yanlış eşleşme oluşturabilir (ör. bir cümlede '
          'iki sonlanım ya da iki kol): örtüşme kanıt ve istatistik üzerinden kurulur, ölçütün anlamı denetlenmez.']


def _yuzde(o):
    return '—' if o is None else '%' + f'{o * 100:.2f}'.replace('.', ',')


def _oran(a, b):
    return round(a / b, 4) if b else None


def kume_raporu(ad, eski, guncel, *, ek_kirilim=()):
    eslesmeler = eslestir(eski, guncel)
    n = len(eski)
    durum = Counter(e['durum'] for e in eslesmeler)
    karsilanan = durum['birebir'] + durum['icerik']
    atanan = birebir_atama(eslesmeler)
    atanan_karsilanan = sum(d in ('birebir', 'icerik') for d in atanan.values())
    paylasilan = Counter((e['secilen']['makale_id'], e['secilen']['satir_no']) for e in eslesmeler
                         if e['secilen'] is not None and e['durum'] in ('birebir', 'icerik'))
    karsilanan_satir = set(paylasilan)
    olasi_satir = {(e['secilen']['makale_id'], e['secilen']['satir_no']) for e in eslesmeler
                   if e['secilen'] is not None and e['durum'] == 'olasi'}
    yeni = [s for s in guncel if (s['makale_id'], s['satir_no']) not in karsilanan_satir]
    alan = defaultdict(Counter)
    for e in eslesmeler:
        if e['secilen'] is None:
            continue
        a = e['ayrinti']
        for k, v in (a.get('alanlar') or {}).items():
            alan[k][v] += 1
        alan['kanit'][a.get('kanit') or 'yok'] += 1
        alan['sayfa']['ayni' if a.get('sayfa_esit') else 'farkli'] += 1
        alan['baglam']['eslenemez' if a.get('baglam_esit') is None else 'ayni' if a['baglam_esit'] else 'farkli'] += 1
    makale = defaultdict(Counter)
    for e in eslesmeler:
        makale[e['eski'].get('makale_id')][e['durum']] += 1
    kirilim = {}
    for k in ek_kirilim:
        c = defaultdict(Counter)
        for e in eslesmeler:
            c[str(e['eski'].get(k))][e['durum']] += 1
        kirilim[k] = {x: dict(v) for x, v in sorted(c.items())}
    ist = [e['eski']['_ist'] for e in eslesmeler if e['eski']['_ist']]
    return {
        'kume': ad, 'eski_kayit': n, 'guncel_satir': len(guncel),
        'durumlar': {d: durum[d] for d in DURUMLAR},
        'belirsiz': sum(e['belirsiz'] for e in eslesmeler),
        'karsilanma': {'coktan_bire': {'karsilanan': karsilanan, 'oran': _oran(karsilanan, n)},
                       'birebir_atama': {'karsilanan': atanan_karsilanan, 'oran': _oran(atanan_karsilanan, n)}},
        'karsilanma_istatistige_gore': {
            ad_: {'eski': sum(1 for e in eslesmeler if bool(e['eski']['_ist']) == ist_),
                  'karsilanan': sum(1 for e in eslesmeler if bool(e['eski']['_ist']) == ist_
                                    and e['durum'] in ('birebir', 'icerik'))}
            for ad_, ist_ in (('istatistikli', True), ('istatistiksiz', False))},
        'paylasilan_guncel_satir': sorted([[m, s, c] for (m, s), c in paylasilan.items() if c > 1]),
        'yeni_kayit': {'sayi': len(yeni), 'olasi_eslesmesi_olan': sum((s['makale_id'], s['satir_no']) in olasi_satir
                                                                      for s in yeni),
                       'ortusme_orani': _oran(len(guncel) - len(yeni), len(guncel))},
        'istatistik': {'dolu': len(ist), 'tablo_referansi': sum(tablo_ref(e['eski']) for e in eslesmeler),
                       'niteliksel': sum(b['nitel'] for b in ist),
                       'ayristirilamadi': sum(b['ayristirilamadi'] for b in ist)},
        'alanlar': {k: dict(v) for k, v in sorted(alan.items())},
        'karsilastirilamaz': {k: 'eski kümede ayrı alan yok' for k in KARSILASTIRILAMAZ},
        'makale': {m: {d: c[d] for d in DURUMLAR} for m, c in sorted(makale.items(), key=lambda x: str(x[0]))},
        'kirilim': kirilim,
        'ornekler': {d: [_ornek(e) for e in eslesmeler if e['durum'] == d][:15] for d in DURUMLAR},
        'belirsiz_ornekler': [_ornek(e) for e in eslesmeler if e['belirsiz']][:15],
        'yeni_ornekler': [{'makale_id': s['makale_id'], 'satir_no': s['satir_no'], 'olcut': s.get('olcut'),
                           'kanit_sayfa': s.get('kanit_sayfa')} for s in yeni[:15]],
    }


def _ornek(e):
    r, s = e['eski'], e['secilen']
    return {'eski': {'kimlik': r.get('id', r.get('sira')), 'makale_id': r.get('makale_id'), 'finding': r.get('finding'),
                     'statistical_result': r.get('statistical_result'), 'evidence': r.get('evidence'),
                     'page': r.get('page')},
            'guncel': None if s is None else {'satir_no': s['satir_no'], 'olcut': s.get('olcut'), 'deger': s.get('deger'),
                                              'ci95': s.get('ci95'), 'p': s.get('p'), 'kanit_sayfa': s.get('kanit_sayfa'),
                                              'kanit_cumle': s.get('kanit_cumle')},
            'ayrinti': {k: v for k, v in (e.get('ayrinti') or {}).items()}, 'adaylar': e['adaylar'][:5]}


def rapor_olustur(args):
    sql_metin = Path(args.sql).read_text(encoding='utf-8')
    guncel = F.dump_tablosu(sql_metin, 'sonuc')
    esleme = belge_makale(args.rag)
    insan_ust, insan = kume_oku(args.insan)
    oto_ust, oto = kume_oku(args.otomatik)
    eslenmeyen = {'insan': makale_ata(insan, esleme), 'otomatik': makale_ata(oto, esleme)}
    return {
        'girdiler': {'sql': Path(args.sql).as_posix(), 'insan': Path(args.insan).as_posix(),
                     'otomatik': Path(args.otomatik).as_posix(), 'insan_kaynak': insan_ust.get('kaynak'),
                     'otomatik_kaynak': oto_ust.get('kaynak'), 'makale_eslenmeyen': eslenmeyen},
        'not': ('478 insan doğrulamalı küme eksiksiz bir referans değildir; oranlar içerik/kanıt örtüşmesidir, klinik '
                'eşdeğerlik ya da doğruluk değildir. İki küme ayrı karşılaştırıldı.'),
        'notlar': NOTLAR,
        'guncel_doluluk': guncel_doluluk(guncel),
        'insan_478': kume_raporu('insan_478', [r for r in insan if r.get('makale_id')], guncel),
        'otomatik_906': kume_raporu('otomatik_906', [r for r in oto if r.get('makale_id')], guncel,
                                    ek_kirilim=('uretim_tekrar_durumu', 'deterministik_dogrulama')),
    }


# --- Markdown ---------------------------------------------------------------------------------------------------------

def _kisa(s, n=90):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def markdown(r):
    g = r['guncel_doluluk']
    st = ['# Eski Clinical Outcomes ↔ güncel sonuc', '', f"- {r['not']}",
          f"- Güncel sonuc: {g['satir']} satır (`{r['girdiler']['sql']}`)",
          f"- Güncel doluluk: '– grup:' eki {g['hasta_grubu_eki']}, '– karşılaştırma:' eki {g['karsilastirma_eki']} "
          f"(yalnız Türkçe şablonlu olcut'larda; İngilizce taban satırlarında bu ekler yok); hastalik_id "
          f"{g['hastalik_id']}, tani_id {g['tani_id']}, tedavi_id {g['tedavi_id']}",
          f"- Makalesi eşlenemeyen eski kayıt: {r['girdiler']['makale_eslenmeyen']}"]
    st += [f'- {n}' for n in r.get('notlar', NOTLAR)] + ['']
    for ad, baslik in (('insan_478', '478 insan doğrulamalı küme'), ('otomatik_906', '906 eski otomatik küme')):
        k = r[ad]
        st += [f'## {baslik}', '',
               '| birebir | içerik | olası | eşleşmeme | belirsiz (içerik içinde) |', '|---|---|---|---|---|',
               f"| {k['durumlar']['birebir']} | {k['durumlar']['icerik']} | {k['durumlar']['olasi']} | "
               f"{k['durumlar']['eslesmeme']} | {k['belirsiz']} |", '',
               f"- İçerik/kanıt örtüşmesi (birebir + içerik / {k['eski_kayit']} eski kayıt), tekil atama: "
               f"{k['karsilanma']['birebir_atama']['karsilanan']} "
               f"({_yuzde(k['karsilanma']['birebir_atama']['oran'])}); çoktan bire (ek bilgi): "
               f"{k['karsilanma']['coktan_bire']['karsilanan']} ({_yuzde(k['karsilanma']['coktan_bire']['oran'])})",
               f"- İstatistiğe göre: {k['karsilanma_istatistige_gore']} (istatistiksiz eski kayıtta örtüşme, aynı "
               f"kanıt cümlesinin güncel tabloda bulunması demektir; ölçüt Türkçe olcut'la eşitlenemez)",
               f"- Birden çok eski kaydın örtüştüğü güncel satır: {len(k['paylasilan_guncel_satir'])}",
               f"- Yeni kayıt (birebir / içerik eşleşmesi almayan güncel satır): {k['yeni_kayit']['sayi']}; bunlardan "
               f"olası eşleşmesi olan {k['yeni_kayit']['olasi_eslesmesi_olan']}; güncel satırların örtüşme oranı "
               f"{_yuzde(k['yeni_kayit']['ortusme_orani'])}",
               f"- Eski istatistik: dolu {k['istatistik']['dolu']}, tablo referansı {k['istatistik']['tablo_referansi']}, "
               f"niteliksel {k['istatistik']['niteliksel']}, ayrıştırılamayan {k['istatistik']['ayristirilamadi']}",
               '', '### Alanlar (seçilen eşleşmelerde)', '', '| alan | dağılım |', '|---|---|']
        st += [f"| {a} | {v} |" for a, v in k['alanlar'].items()]
        st += [f"| {a} | karşılaştırılamaz: {v} |" for a, v in k['karsilastirilamaz'].items()]
        st += ['', '### Makale', '', '| makale | birebir | içerik | olası | eşleşmeme |', '|---|---|---|---|---|']
        st += [f"| {m} | " + ' | '.join(str(c[d]) for d in DURUMLAR) + ' |' for m, c in k['makale'].items()]
        for kr, v in k['kirilim'].items():
            st += ['', f'### Kırılım: {kr}', '']
            st += [f'- {x}: {c}' for x, c in v.items()]
        for d in ('olasi', 'eslesmeme'):
            st += ['', f'### Örnek: {d}', '']
            for o in k['ornekler'][d][:8]:
                e = o['eski']
                gs = o['guncel']
                st.append(f"- {e['makale_id']} #{e['kimlik']} s.{e['page']}: {_kisa(e['finding'], 70)!r} "
                          f"[{e['statistical_result']}] → " + (f"#{gs['satir_no']} {_kisa(gs['olcut'], 60)!r} "
                                                               f"deger {gs['deger']}, ci {gs['ci95']}, p {gs['p']}; "
                                                               f"{o['ayrinti'].get('uyum')}" if gs else '—'))
        st.append('')
    return '\n'.join(st) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sql', required=True)
    ap.add_argument('--insan', required=True, help='insan_dogrulamali_478.json')
    ap.add_argument('--otomatik', required=True, help='otomatik_906.json')
    ap.add_argument('--rag', required=True, help='RAG kökü (manifest.json: document_id -> makale_id)')
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    rapor = rapor_olustur(args)
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'rapor.json').write_text(json.dumps(rapor, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(rapor), encoding='utf-8')
    print(json.dumps({k: {'durumlar': rapor[k]['durumlar'], 'belirsiz': rapor[k]['belirsiz'],
                          'karsilanma': rapor[k]['karsilanma'], 'yeni': rapor[k]['yeni_kayit']}
                      for k in ('insan_478', 'otomatik_906')}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
