"""Yapısal tablo modeli: mantıksal tablo, hücre envanteri, yapısal adaylar, hücre çapası, tablo denetimi, hücre
muhasebesi. LLM / API / embedding / SQL yok; makaleye, yazara ya da sayısal değere özel kural yok.

Kaynaklar (yalnız okunur, değiştirilmez):
  - Sayfa markdown'u (pymupdf4llm; src.pilot_clinical.pdf_pages) ve src.sonuc_istatistik.tablo_bloklari: tablo bölgesi,
    çok satırlı başlık, tablo içi tekrar başlık satırında bölünen bloklar, <br> ile yığılmış hücreler.
  - src.pilot_tablo (ortak modül; yalnız çağrılır): sütun rolleri (grup / p / etki / katsayı / test), (n=) grup adları,
    bölüm satırları, p sütunundaki etki ölçüsü, tanısal tablo, devam sayfası, dipnot satırları, hücre başına önizleme.
  - src.rag_tablo_ozel: pilot_tablo'nun modelleyemediği tablolar (çalışma özet tablosu, öneri, test listesi, yan yana
    bölümler) ve tablo altı dipnot / kısaltma satırları.

Mantıksal tablo: aynı başlık numarasıyla devam eden parçalar ("Table 2 (continued)", başlıksız ve aynı sütun başlıklı
sonraki sayfa) ve tablo içi tekrar başlık satırıyla bölünen bloklar tek tablodur. Bir tablo ancak yapı modüllerinden
biri onu KESİN tanırsa yapısal aday üretir; tanınmayan tablo 'belirsiz' kalır (zorla birleştirme / tahmin yok), hücreleri
yine envantere girer ve LLM görevleriyle işlenir.

Hücre envanteri birimi 'değer parçası'dır: <br> ile yığılmış bir hücredeki her dolu parça ayrı sayılır (bir hücrede üç
değer varsa tek kayıtla 'kapsandı' sayılmaz). Etiket sütunu (ilk sütun), bölüm satırı ve dipnot satırı veri değildir.

Hücre çapası (capala): bir kaydın değeri (ve p / GA'sı) kanıt satırında hangi hücre parçasından geliyor. Değer satırda
birden çok parçada geçiyorsa yalnız değer eşitliğiyle seçilmez: sütun başlığı (yığılmış alt başlık dahil) kaydın grup /
ölçü / analiz / etki ipuçlarıyla tekil olarak örtüşmelidir; örtüşmezse çapa 'belirsiz' kalır.

Tablo denetimi (tablo_denetimi): satır, sütun, başlık, hasta grubu, ölçüt ve istatistiksel değer üzerinden deterministik
ve yalnız sıkılaştırıcı denetim. Mevcut doğrulama kurallarının yerine geçmez; onlara ek koşuldur.
"""
import hashlib
import re

from src import pilot_tablo as PT
from src import rag_tablo_ozel as O
from src import sonuc_istatistik as I

SURUM = 'tablo-yapisi-v2'

# Hücre muhasebesi durumları (öncelik sırası: bir parçanın durumu, ona bağlı kayıtların en iyisidir).
DURUMLAR = ('kabul', 'bekleyen', 'belirsiz', 'ret', 'bekleyen_gorev', 'aday_yok', 'islenmedi')
BILGI_SINIFLARI = ('iliski_etki', 'tanisal_performans', 'grup_karsilastirmasi', 'hasta_ozelligi', 'literatur_ozeti',
                   'nitel_bulgu', 'oneri', 'diger')
# Bu sınıflar klinik sonlanım ya da tedavi etkinliği değildir: etki ölçüsü (OR / HR / RR …), sonlanım yönü ve
# etken (müdahale) taşıyamaz.
SONLANIM_DISI = ('grup_karsilastirmasi', 'hasta_ozelligi')

_SAYI = re.compile(I.SAYI)
_ISARET = re.compile(r'^(?:[a-z]{1,2}|[*†‡§¶#]+|\^[a-z0-9]{1,2})$')   # hücre dipnot / test işareti parçası
_DUZ_ETIKET = re.compile(r'^[\s\(\[]*[A-Za-z]{0,3}[\)\]]?\s*$')
_PARANTEZ_ETIKET = re.compile(r'^\(.*\)$')
_GRUP_KELIME = re.compile(r'\(\s*n\s*=\s*\d|\bgroups?\b|\bpresent\b|\babsent\b|\bcontrols?\b|\btotal\b|\bcases?\b|'
                          r'\bpatients\b|\bcohort\b|\barm\b', re.I)
_ANALIZ = {'univariate': 'univariate', 'univariable': 'univariate', 'unadjusted': 'univariate',
           'multivariate': 'multivariate', 'multivariable': 'multivariate', 'adjusted': 'multivariate'}
_PILOT_ETKI = {'OR': 'OR', 'HR': 'HR', 'RR': 'RR', 'IRR': 'IRR', 'AUC / C-istatistigi': 'AUC',
               'oran / yuzde': 'YUZDE', 'diger': 'DIGER'}
_TANI_OLCU = {'sensitivity': 'SEN', 'specificity': 'SPE', 'ppv': 'PPV', 'npv': 'NPV', 'accuracy': 'ACC',
              'auc': 'AUC', 'sen': 'SEN', 'spe': 'SPE', 'acc': 'ACC'}
_ETIKET_DESEN = {'OR': r'\ba?OR\b|odds|exp\s*\(?\s*b', 'HR': r'\ba?HR\b|hazard', 'RR': r'\bRR\b|relative\s+risk|risk\s+ratio',
                 'IRR': r'\bIRR\b|incidence\s+rate', 'AUC': r'\bAUC\b|area\s+under|c[- ]statistic|\bROC\b',
                 'SEN': r'sensitiv|\bSEN\b', 'SPE': r'specific|\bSPE\b', 'ACC': r'accura|\bACC\b',
                 'PPV': r'\bPPV\b|positive\s+predictive', 'NPV': r'\bNPV\b|negative\s+predictive',
                 'B': r'^\s*B\s*$|\bbeta\b|\bβ\b|coefficient', 'CUTOFF': r'cut[- ]?off|threshold',
                 'MD': r'mean\s+difference|\bMD\b', 'R': r'correlation|\br\b'}
_ORAN_ETKI = ('OR', 'HR', 'RR', 'IRR')
# Ortak şemada ayrı etki_turu değerine giden ölçüler: etiketleri tablo bağlamında birebir aranır (SEN / SPE / ACC …
# şemada 'oran / yüzde'dir; adları ölçü alanında taşınır, etiket denetimi sonuc_cikarim.etki_etiketi_destekli ile aynı).
_SEMA_ETKI = ('OR', 'HR', 'RR', 'IRR', 'AUC', 'MD', 'R')
_YUZDE_ETKI = ('SEN', 'SPE', 'PPV', 'NPV', 'ACC')
_SONLANIM_DISI_ETKI = (None, 'YUZDE', 'DIGER', 'NITEL')
_SONLANIM_DISI_YON = (None, 'nötr / anlamsız', 'belirsiz')
# Genel değişken sözlüğü (makaleye özel değil): demografik ve laboratuvar satırlarını ayırmak için.
_DEMOGRAFIK = re.compile(r'\b(?:age|sex|gender|male|female|men|women|bmi|body\s+mass|weight|height|ethnic\w*|race|'
                         r'smok\w*|education|income|marital|residence)\b', re.I)
_LAB_BIRIM = re.compile(r'(?:mg|g|ng|pg|µg|ug|mmol|µmol|umol|nmol|meq|iu|u|mu|kiu)\s*/\s*(?:dl|l|ml|µl|ul)\b|'
                        r'[x×]\s*10\s*\^?\s*\d|/\s*(?:mm3|µl|ul)\b|\bfl\b', re.I)
_LAB_AD = re.compile(r'\b(?:h(?:a)?emoglobin|hba1c|creatinine|troponin|trop|glucose|cholesterol|ldl|hdl|triglycerides?|'
                     r'crp|hs-?crp|sodium|potassium|platelets?|wbc|leukocytes?|lymphocytes?|neutrophils?|egfr|bnp|'
                     r'nt-?probnp|albumin|bilirubin|alt|ast|urea|bun|ferritin|d-?dimer|inr|aptt|fibrinogen|'
                     r'uric\s+acid|ck-?mb|lactate|tsh|hematocrit)\b', re.I)


def _temiz(s):
    return I.temiz(s or '')


def _norm(s):
    return re.sub(r'\*\*|<br\s*/?>|<sup>.*?</sup>|\s+', ' ', str(s or ''), flags=re.I).strip().casefold()


def _kelimeler(s):
    return {w for w in re.findall(r'[a-z0-9%]+', _norm(re.sub(r'<[^>]+>', ' ', str(s or '')))) if len(w) > 1}


_GENEL_KELIME = {'n', 'no', 'value', 'values', 'group', 'groups', 'patients', 'the', 'of', 'and', 'or', 'with', 'in',
                 'ci', '95', '95%', 'sd', 'iqr', 'mean', 'median', 'vs', 'versus'}


def _icerik(s):
    """Ayırt edici sözcükler: (n=…) sayıları ve genel başlık sözcükleri dışarıda."""
    s = re.sub(r'\(\s*n\s*=\s*\d+\s*\)', ' ', str(s or ''), flags=re.I)
    return {w for w in _kelimeler(s) if w not in _GENEL_KELIME and not w.isdigit()}


def sayilar(s):
    """Metindeki sayılar (binlik ayraçsız): '2.42 (2.17–2.71)' -> ['2.42', '2.17', '2.71']. Rakamdan hemen sonra
    gelen tire aralık ayracıdır, eksi işareti değildir: '0.892-1.372' -> ['0.892', '1.372']."""
    s = re.sub(r'<sup>.*?</sup>|\^\S+', ' ', str(s or ''), flags=re.I).replace('−', '-')
    out = []
    for m in _SAYI.finditer(s):
        v = m.group(0)
        if v[0] in '+-' and m.start() > 0 and re.match(r'[\d%)\]]', s[m.start() - 1]):
            v = v[1:]
        out.append(v.replace(',', ''))
    return out


def _alt_dizi(a, b):
    return bool(a) and any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1))


def _parcalar(hucre):
    return [_temiz(p) for p in I._BR.split(hucre or '')]


_TARIH = re.compile(r'\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*\d{2,4}\b|'
                    r'^\s*(?:19|20)\d{2}\s*[-–]\s*(?:19|20)\d{2}\s*$', re.I)


def _parca_turu(metin):
    if not metin or I._BOS.match(metin):
        return 'bos'
    if _ISARET.match(metin):
        return 'isaret'
    if _TARIH.search(metin):
        return 'tarih'                                    # dönem / tarih hücresi: ölçüm değeri değil
    if re.search(r'\d', metin):
        return 'sayisal'
    if I._NITEL.match(metin):
        return 'nitel'
    return 'metin'


def satir_anahtari(ham):
    return hashlib.sha1(_norm(ham).encode('utf-8')).hexdigest()[:10]


# ---------------------------------------------------------------------------
# Mantıksal tablolar ve hücre envanteri
# ---------------------------------------------------------------------------

def _bolgeler(satirlar):
    """[(bas, son)]: ardışık '|' satırları; içinde ayırıcı satır (son satır değil) varsa tablo bölgesidir
    (sonuc_istatistik.tablo_bloklari ile aynı tanım)."""
    out, i = [], 0
    while i < len(satirlar):
        if not satirlar[i].strip().startswith('|'):
            i += 1
            continue
        j = i
        while j < len(satirlar) and satirlar[j].strip().startswith('|'):
            j += 1
        blok = [s.strip() for s in satirlar[i:j]]
        ayirici = next((k for k, s in enumerate(blok) if I._AYIRICI.match(s)), None)
        if ayirici is not None and ayirici < len(blok) - 1:
            out.append((i, j))
        i = j
    return out


def _pilot_baslangiclari(satirlar):
    """pilot_tablo.parse_tables ile aynı sırada tablo başlangıç satırları (başlık + ayırıcı)."""
    out, i = [], 0
    while i < len(satirlar):
        if not (satirlar[i].strip().startswith('|') and i + 1 < len(satirlar)
                and PT.SEPARATOR.match(satirlar[i + 1].strip())):
            i += 1
            continue
        out.append(i)
        end = i + 2
        while end < len(satirlar) and satirlar[end].strip().startswith('|'):
            end += 1
        i = end
    return out


def _bolge_bloklari(satirlar, bas, son):
    """Bölgenin tablo_bloklari blokları (başlık için bölgeden önceki en çok 8 metin satırıyla)."""
    once = []
    for s in reversed(satirlar[max(0, bas - 8):bas]):
        if s.strip().startswith('|'):
            break
        once.insert(0, s)
    bloklar = I.tablo_bloklari('\n'.join(once + satirlar[bas:son]))
    return _basliga_dusen_veri(bloklar, [s.strip() for s in satirlar[bas:son]])


def _basliga_dusen_veri(bloklar, bolge):
    """Ayırıcıdan sonra gelip başlık devamı sayılan, etiketli ve değer hücresinde rakam taşıyan satır veridir:
    başlıktan çıkarılıp bloğun veri satırlarına (bölgedeki sırasıyla) geri konur. Etiketsiz alt başlık satırı
    ("| |(n=96)|(n=93)|") başlıkta kalır."""
    ayirici = next((k for k, s in enumerate(bolge) if I._AYIRICI.match(s)), None)
    if ayirici is None:
        return bloklar
    verideki = {ham for b in bloklar for ham, _ in b['satirlar']}
    sira = {ham: k for k, ham in enumerate(bolge)}
    for b in bloklar:
        geri = []
        for cells in list(b['basliklar']):
            ham = next((s for s in bolge[ayirici + 1:] if s not in verideki and I.hucreler(s) == cells), None)
            dolu = [c.strip() for c in cells if I.temiz(c)]
            kalin = bool(dolu) and all(c.startswith(('**', '__')) for c in dolu)
            deger_hucresi = any(I._SAYI_HUCRE.match(p) for c in cells[1:] for p in _parcalar(c) if p)
            if ham and cells and I.temiz(cells[0]) and deger_hucresi and not kalin:
                b['basliklar'].remove(cells)
                geri.append((ham, cells))
                verideki.add(ham)
        if geri:
            b['satirlar'] = sorted(geri + list(b['satirlar']), key=lambda x: sira.get(x[0], 10 ** 6))
            b['baslik_duzeltme'] = len(geri)
    return bloklar


def _tablo_id(tablo_no, basliksiz, sayfa, sira):
    return f'S{sayfa}-{sira}' if basliksiz else f'T{tablo_no}'


def _satir_turu(cells):
    temiz = [_temiz(c) for c in cells]
    if PT.is_footnote_row(cells):
        return 'dipnot'
    if temiz and temiz[0] and not any(temiz[1:]):
        return 'bolum'
    if not any(temiz):
        return 'bos'
    return 'veri'


def tablo_envanteri(pages):
    """[mantıksal tablo]. pages: {sayfa: markdown}. Her tablo:
    {tablo_id, tablo_no, baslik, sayfalar, yapi ('pilot' | 'ozel:<tür>' | 'belirsiz'), yapi_notlari, tur,
     segmentler: [{sayfa, bas, son, basliklar, satirlar: [{ham, hucreler, tur, etiket, bolum, devam}]}],
     dipnotlar: {isaretler, sozluk, ham}, hucreler: [hücre parçası], adaylar: [yapısal aday]}."""
    pilot = PT.parse_tables(pages)
    ozel = O.build(pages)
    pilot_i = 0
    tablolar, son_anahtar = [], {}
    for sayfa in sorted(pages):
        satirlar = (pages[sayfa] or '').splitlines()
        baslangic = _pilot_baslangiclari(satirlar)
        parcalar = [(b, pilot[pilot_i + k]) for k, b in enumerate(baslangic)]
        pilot_i += len(baslangic)
        for sira, (bas, son) in enumerate(_bolgeler(satirlar), 1):
            ilgili = [t for b, t in parcalar if bas <= b < son]
            pt = ilgili[0] if ilgili else None
            basliksiz = pt is None or any(s['tur'] == 'tablo_basligi_yok' for s in pt['sorunlar'])
            no = pt['tablo_no'] if pt is not None else None
            anahtar = ('s', sayfa, sira) if basliksiz else ('no', no)
            onceki = son_anahtar.get(anahtar)
            if onceki is not None and onceki['sayfalar'][-1] < sayfa - 1:
                anahtar = anahtar + (sayfa,)              # aynı numara, ardışık olmayan sayfa: ayrı tablo
                onceki = son_anahtar.get(anahtar)
            if onceki is None:
                onceki = {'tablo_id': _tablo_id(no, basliksiz, sayfa, sira), 'tablo_no': None if basliksiz else no,
                          'baslik': pt.get('tablo_basligi') if pt else None, 'sayfalar': [],
                          'pilot_parcalari': [], 'segmentler': [], 'yapi_notlari': [],
                          'dipnotlar': {'isaretler': {}, 'sozluk': {}, 'ham': []}}
                son_anahtar[anahtar] = onceki
                tablolar.append(onceki)
            if sayfa not in onceki['sayfalar']:
                onceki['sayfalar'].append(sayfa)
            if len(ilgili) > 1:
                onceki['yapi_notlari'].append(f's.{sayfa}: bölgede {len(ilgili)} başlık + ayırıcı; ilk tablo kullanıldı')
            onceki['pilot_parcalari'] += ilgili
            sozluk, isaretler, ham_notlar = O.notes_below(satirlar, son)
            onceki['dipnotlar']['sozluk'].update(sozluk)
            onceki['dipnotlar']['isaretler'].update(isaretler)
            onceki['dipnotlar']['ham'] += [PT.clean(s) for s in ham_notlar]
            for pp in ilgili:
                onceki['dipnotlar']['ham'] += list(pp.get('dipnot') or [])
            for blok in _bolge_bloklari(satirlar, bas, son):
                onceki['segmentler'].append(_segment(sayfa, bas, son, blok))
    for t, (lt, tur, kayitlar, inceleme) in _ozel_eslesmesi(tablolar, ozel):
        t['_ozel'] = (lt, tur, kayitlar, inceleme)
    for t in tablolar:
        _yapi_belirle(t)
        t['hucreler'] = _hucreler(t)
        t['adaylar'] = _yapisal_adaylar(t, pages)
        t.pop('_ozel', None)
    return tablolar


def _segment(sayfa, bas, son, blok):
    satirlar, bolum, onceki_etiket, onceki_tur = [], None, None, None
    for ham, cells in blok['satirlar']:
        tur = _satir_turu(cells)
        etiket = (_temiz(cells[0]) if cells else '') or (I._satir_etiketi(cells) or '')
        devam = None
        if tur == 'bolum' and onceki_tur == 'veri' and onceki_etiket and _PARANTEZ_ETIKET.match(etiket):
            tur, devam = 'etiket_devami', 'parantez_etiket'   # değersiz parantez satırı: üst etiketin devamı, bölüm değil
            etiket = onceki_etiket
        elif tur == 'bolum':
            bolum = etiket
        elif tur == 'veri':
            if not etiket or _PARANTEZ_ETIKET.match(etiket):
                devam = 'etiket_bos' if not etiket else 'parantez_etiket'
                etiket = onceki_etiket or etiket          # devam satırı: üst satırın etiketi (değerler birleşmez)
            else:
                onceki_etiket = etiket
        satirlar.append({'ham': ham, 'hucreler': cells, 'tur': tur, 'etiket': etiket, 'bolum': bolum,
                         'devam': devam})
        if tur != 'bos':
            onceki_tur = tur
    return {'sayfa': sayfa, 'bas': bas, 'son': son, 'basliklar': blok['basliklar'], 'satirlar': satirlar,
            'baslik_metni': blok.get('baslik_metni')}


def _ozel_eslesmesi(tablolar, ozel):
    """rag_tablo_ozel mantıksal tablolarını envanter tablolarına bağlar (sayfa + bölge satırı)."""
    out = []
    for lt, tur, kayitlar, inceleme in ozel:
        seg = lt['segmentler'][0]
        for t in tablolar:
            if any(s['sayfa'] == seg['sayfa'] and s['bas'] <= seg['sep'] < s['son'] for s in t['segmentler']):
                out.append((t, (lt, tur, kayitlar, inceleme)))
                break
    return out


def _yapi_belirle(t):
    pilot_ok = [p for p in t['pilot_parcalari'] if not p.get('elle_inceleme_satirlari')]
    oz = t.get('_ozel')
    if pilot_ok and len(pilot_ok) == len(t['pilot_parcalari']):
        t['yapi'] = 'pilot'
        turler = {p.get('tablo_turu') for p in pilot_ok}
        roller = {c['rol'] for p in pilot_ok for c in p['sutunlar']}
        if PT.TABLO_TANISAL in turler:
            t['tur'] = 'tanisal'
        elif 'etki' in roller:
            t['tur'] = 'etki'
        elif 'grup' in roller and 'p' in roller:
            t['tur'] = 'grup_karsilastirmasi'
        elif 'grup' in roller:
            t['tur'] = 'tanimlayici'
        else:
            t['tur'] = 'diger'
    elif oz is not None and oz[1] is not None:
        t['yapi'] = f'ozel:{oz[1]}'
        t['tur'] = {'calisma_satir': 'literatur', 'calisma_sutun': 'literatur', 'oneri': 'oneri',
                    'test_listesi': 'tanisal', 'yan_yana': 'diger'}.get(oz[1], 'diger')
        t['dipnotlar']['sozluk'].update(oz[0].get('sozluk') or {})
        t['dipnotlar']['isaretler'].update(oz[0].get('dipnotlar') or {})
    else:
        t['yapi'] = 'belirsiz'
        t['tur'] = 'belirsiz'
        nedenler = sorted({s for p in t['pilot_parcalari'] for x in p['sorunlar']
                           if x['tur'] == 'elle_inceleme_gerekli' for s in (x.get('parca') or [])})
        t['yapi_notlari'].append('yapı modüllerince tanınmadı' + (f": {'; '.join(nedenler)}" if nedenler else ''))
    sorunlar = sorted({x['tur'] for p in t['pilot_parcalari'] for x in p['sorunlar']})
    if sorunlar:
        t['yapi_notlari'].append('pilot_tablo sorunları: ' + ', '.join(sorunlar))


def _sutun_bilgisi(seg, genislik):
    """Sütun başına (tam etiket, [alt etiketler], son etiket, rol, grup_mu)."""
    out = []
    for tam, alt, son in I.sutun_etiketleri(seg['basliklar'], genislik):
        rol = I._rol(tam)[0]
        out.append({'tam': tam, 'alt': alt, 'son': son, 'rol': rol,
                    'grup': rol is None and bool(_GRUP_KELIME.search(tam))})
    return out


def _hucreler(t):
    out, onceki = [], None
    for si, seg in enumerate(t['segmentler']):
        genislik = max([len(r['hucreler']) for r in seg['satirlar']] + [0])
        sutunlar = _sutun_bilgisi(seg, genislik)
        if onceki and not any(s['tam'] for s in sutunlar) and len(onceki) == len(sutunlar):
            sutunlar = onceki                             # başlıksız devam parçası: aynı genişlikteki önceki başlık
            seg['baslik_devraldi'] = True
        onceki = sutunlar
        for ri, r in enumerate(seg['satirlar']):
            if r['tur'] != 'veri':
                continue
            for j, hucre in enumerate(r['hucreler']):
                if j == 0:
                    continue
                parcalar = _parcalar(hucre)
                dolu = [p for p in parcalar if p]
                isaretler = [p for p in dolu if _parca_turu(p) == 'isaret']
                sol = [_temiz(c) for c in r['hucreler'][:j]
                       if _temiz(c) and not _DEGER_BASI.match(_temiz(c)) and _parca_turu(_temiz(c)) != 'isaret']
                for i, metin in enumerate(parcalar):
                    tur = _parca_turu(metin)
                    if tur in ('bos', 'isaret'):
                        continue
                    sut = sutunlar[j] if j < len(sutunlar) else {'tam': '', 'alt': [], 'son': '', 'rol': None,
                                                                 'grup': False}
                    alt = sut['alt'][i] if len(sut['alt']) == len(parcalar) and len(parcalar) > 1 else None
                    out.append({'anahtar': [seg['sayfa'], satir_anahtari(r['ham']), j, i], 'tablo_id': t['tablo_id'],
                                'sayfa': seg['sayfa'], 'segment': si, 'satir': ri, 'j': j, 'i': i, 'metin': metin,
                                'tur': tur, 'sutun': sut['tam'], 'alt_sutun': alt, 'rol': sut['rol'],
                                'grup_sutunu': sut['grup'], 'satir_etiketi': r['etiket'], 'bolum': r['bolum'],
                                'devam': r['devam'], 'isaretler': isaretler, 'sol_etiketler': sol})
    return out


# ---------------------------------------------------------------------------
# Yapısal adaylar (pilot_tablo / rag_tablo_ozel çıktısından; değerler hücreden birebir)
# ---------------------------------------------------------------------------

def degisken_turu(ad, bolum=None, ilac=False):
    if ilac:
        return 'ilac_kullanimi'
    metin = f'{ad or ""} {bolum or ""}'
    if _LAB_BIRIM.search(metin) or _LAB_AD.search(metin):
        return 'laboratuvar'
    if _DEMOGRAFIK.search(metin):
        return 'demografik'
    return 'klinik_ozellik'


# Kaynakta açıkça bildirilen tanımlayıcı istatistik türü (satır / sütun etiketi, başlık, dipnot). Şemada ortalama /
# medyan için ayrı etki_turu yoktur: 'diğer' (DIGER) + ölçü adı; yüzde 'oran / yüzde' (YUZDE). Hücre biçimi yalnız
# kaynağın bildirdiği türler arasında seçim yapar; bildirim yoksa tür yazılmaz (tahmin yok).
_IST_TUR = (
    ('mean ± SD', 'DIGER', r'\bmean\s*(?:±|\+/-|\+-|\(\s*±?\s*)\s*(?:s\.?d\.?|standard\s+deviation)\b|'
                           r'(?<![a-z])x̄?\s*±\s*s\.?d\b'),                 # X̄ ± SD gösterimi
    ('mean ± SE', 'DIGER', r'\bmean\s*(?:±|\+/-|\+-|\(\s*±?\s*)\s*(?:s\.?e\.?m?\.?|standard\s+error)\b'),
    ('median (IQR)', 'DIGER', r'\bmedian\s*[\(\[,]?\s*(?:iqr|interquartile\s+range|q1\s*[-–,]\s*q3)\b'),
    ('median (range)', 'DIGER', r'\bmedian\s*[\(\[,]?\s*(?:range|min\w*\s*[-–,]\s*max\w*)\b'),
    ('n (%)', 'YUZDE', r'\bn\s*\(\s*%\s*\)|\bno\.?\s*\(\s*%\s*\)|\(\s*%\s*\)|%'),
    ('mean', 'DIGER', r'\bmean\b'),
    ('median', 'DIGER', r'\bmedian\b'),
)
_GA_ETIKETI = re.compile(r'\d{2}(?:\.\d)?\s*%\s*(?:CI|C\.I\.|confidence)', re.I)


def _hucre_bicimi(metin):
    m = str(metin or '').strip()
    if '±' in m or '+/-' in m:
        return 'pm'
    if re.match(r'^-?[\d.,]+\s*[\(\[]\s*-?[\d.,]+\s*(?:[-–—]|to|,)\s*-?[\d.,]+\s*[\)\]]', m):
        return 'aralik'
    if re.match(r'^\d[\d,]*\s*[\(\[]\s*[\d.,]+\s*%?\s*[\)\]]', m):
        return 'n_yuzde'
    if re.match(r'^-?[\d.,]+\s*%$', m):
        return 'yuzde'
    if re.match(r'^-?[\d.,]+$', m):
        return 'duz'
    return None


def _bicim_uyar(ad, bicim, satir_duzeyi):
    if ad.startswith('mean ±'):
        return bicim == 'pm' or (satir_duzeyi and bicim == 'duz')
    if ad.startswith('median ('):
        return bicim == 'aralik' or (satir_duzeyi and bicim == 'duz')
    if ad == 'n (%)':
        return bicim in ('n_yuzde', 'yuzde') or (satir_duzeyi and bicim == 'duz')
    return satir_duzeyi and bicim in ('duz', 'pm', 'aralik')        # yalın 'mean' / 'median': satır / sütun etiketi


def istatistik_turu(t, h):
    """(etki kodu, ölçü adı, kaynak ifadesi) ya da (None, None, None). Sıra: satır etiketi + bölüm, sütun etiketi,
    tablo düzeyi (başlık satırları, tablo başlığı, dipnot). Bir düzeyde biçimle uyumlu tek tür varsa o; birden çoksa
    belirsiz (yazılmaz); hiç yoksa sonraki düzey."""
    if h is None:
        return None, None, None
    bm = _baglam_metni(t, h)
    seg = t['segmentler'][h['segment']]
    duzeyler = [(' '.join(x for x in (h['satir_etiketi'], h['bolum']) if x), True), (bm['sutun'], True),
                (' '.join([' '.join(PT.clean(c) for satir in seg['basliklar'] for c in satir), t.get('baslik') or '',
                           ' '.join(t['dipnotlar']['ham'])]), False)]
    bicim = _hucre_bicimi(h['metin'])
    for metin, satir_duzeyi in duzeyler:
        metin = _GA_ETIKETI.sub(' ', PT.clean(metin or ''))
        bulunan, gorulen = [], set()
        for ad, kod, desen in _IST_TUR:
            m = re.search(desen, metin, re.I)
            if not m or not _bicim_uyar(ad, bicim, satir_duzeyi):
                continue
            temel = ad.split(' ')[0]
            if temel in gorulen:                          # 'mean ± SD' bulunduysa yalın 'mean' ayrıca sayılmaz
                continue
            gorulen.add(temel)
            bulunan.append((kod, ad, m.group(0).strip()))
        if len(bulunan) == 1:
            return bulunan[0]
        if len(bulunan) > 1:
            return None, None, None
    return None, None, None


def _baslik_adi(baslik):
    return re.sub(r'^\W*t\s*a\s*b\s*l\s*e\s*[\dIVX]+\s*[.:]?\s*', '', PT.clean(baslik or ''), flags=re.I) or None


def _not(onizleme):
    import json
    try:
        return json.loads(onizleme.get('taslak_notu') or '{}')
    except ValueError:
        return {}


def _pilot_adaylari(t, pt, pages):
    out = []
    baslik = _baslik_adi(pt.get('tablo_basligi'))
    for row in pt['satirlar']:
        for on in PT.sql_preview({'kanit_cumle': row['ham']}, pt, row):
            n = _not(on)
            etki_ham = on.get('etki_turu')
            otype = on.get('outcome_type')
            aday = {'kanit': row['ham'], 'sayfa': pt['sayfa'], 'satir_etiketi': row['degisken'],
                    'bolum': row.get('alt_bolum'), 'sutun': n.get('sutun'), 'p_sutun': n.get('p_sutun'),
                    'deger': on.get('deger') or None, 'ci95': on.get('ci95') or None, 'p': on.get('p') or None,
                    'yapi': 'pilot', 'baglam': 'çalışma bulgusu', 'karsilastirma': None, 'hasta_grubu': None,
                    'etken': None, 'olcut_en': None, 'olcu': None, 'analiz': None, 'ek': []}
            if otype == PT.OUTCOME_TANISAL:
                olcu_kodu = _TANI_OLCU.get((n.get('tani_olcusu') or '').casefold())
                aday.update(etken=on.get('mudahale_en'), olcu=row['degisken'], karsilastirma=on.get('comparator'),
                            etki=olcu_kodu or _PILOT_ETKI.get(etki_ham), bilgi_sinifi='tanisal_performans')
                if n.get('se'):
                    aday['ek'] = [f"SE {n['se']}"]
            elif otype in (PT.OUTCOME_POPULASYON, PT.OUTCOME_KULLANIM):
                ilac = otype == PT.OUTCOME_KULLANIM
                ad = row.get('degisken_ham') or row['degisken']
                aday.update(olcut_en=ad, hasta_grubu=on.get('hasta_grubu'), karsilastirma=on.get('comparator'),
                            etki=None, degisken_turu=degisken_turu(ad, row.get('alt_bolum'), ilac),
                            bilgi_sinifi='grup_karsilastirmasi' if on.get('comparator') and on.get('p')
                            else 'hasta_ozelligi')
            else:                                         # etki / analiz tablosu (satır = değişken / risk etkeni)
                analiz = _ANALIZ.get((n.get('analiz') or '').casefold())
                aday.update(etken=row['degisken'], olcut_en=baslik, analiz=analiz,
                            etki=_PILOT_ETKI.get(etki_ham, 'DIGER'), bilgi_sinifi='iliski_etki')
                if n.get('regresyon_katsayisi'):
                    out.append(dict(aday, etki='B', deger=n['regresyon_katsayisi'], ci95=None,
                                    sutun=n.get('katsayi_sutunu'), olcu=I.OLCU_ADI['B']))
            out.append(aday)
    return out


def _ozel_adaylari(t, oz, pages):
    lt, tur, kayitlar, _ = oz
    out = []
    for k in kayitlar:
        tm = k.get('tablo_modeli') or {}
        if not k.get('deger') and not k.get('p'):
            continue                                      # metin hücresi (öneri / madde): LLM görevleri işler
        sayfa = int(k['sayfa']) if str(k.get('sayfa', '')).isdigit() else k.get('sayfa')
        etki = _PILOT_ETKI.get(k.get('etki_turu')) if k.get('etki_turu') else None
        aday = {'kanit': k['kanit_cumle'], 'sayfa': sayfa, 'satir_etiketi': k.get('klinik_bilgi_en'),
                'bolum': tm.get('bolum'), 'sutun': tm.get('sutun'), 'p_sutun': None, 'deger': k.get('deger'),
                'ci95': k.get('ci95'), 'p': k.get('p'), 'yapi': f'ozel:{tur}', 'karsilastirma': None,
                'hasta_grubu': None, 'etken': None, 'olcut_en': None, 'olcu': None, 'analiz': None, 'ek': [],
                'etki': etki, 'baglam': 'literatür' if k.get('baglam') == 'literature_background' else 'çalışma bulgusu'}
        if tm.get('kaynak_calisma'):
            aday['kaynak_calisma'] = tm['kaynak_calisma'].get('etiket')
        if tur == 'calisma_sutun':                        # satır = sonuç, sütun = ölçü / çalışma
            aday.update(olcut_en=k.get('klinik_bilgi_en'), bilgi_sinifi='literatur_ozeti',
                        olcu=None if etki in _ORAN_ETKI else tm.get('sutun'))
        elif tur == 'calisma_satir':                      # satır = çalışma, sütun = ölçü
            aday.update(olcut_en=k.get('sonuc_olcutu_tr') or tm.get('sutun'), bilgi_sinifi='literatur_ozeti')
        elif tur == 'test_listesi':
            kod = _TANI_OLCU.get((k.get('sonuc_olcutu_tr') or '').casefold())
            aday.update(etken=k.get('mudahale_en'), olcu=I.OLCU_ADI.get(kod, k.get('sonuc_olcutu_tr')),
                        etki=kod or etki, bilgi_sinifi='tanisal_performans')
        elif tur == 'yan_yana':
            aday.update(olcut_en=k.get('klinik_bilgi_en'), olcu=tm.get('sutun'), hasta_grubu=tm.get('orneklem'),
                        bilgi_sinifi='diger')
        else:
            continue
        out.append(aday)
    return out


def _yapisal_adaylar(t, pages):
    if t['yapi'] == 'pilot':
        adaylar = [a for pt in t['pilot_parcalari'] for a in _pilot_adaylari(t, pt, pages)]
    elif t['yapi'].startswith('ozel:') and t.get('_ozel'):
        adaylar = _ozel_adaylari(t, t['_ozel'], pages)
    else:
        return []
    out = []
    for a in adaylar:
        sayfa_metni = pages.get(a['sayfa'], '')
        if a.get('p') and not I.p_kaynakta(a['p'], a['kanit']):
            # Yapı modülü p'yi işleçsiz vermiş olabilir ("P < .001" -> ".001"): işleç kanıttan birebir okunur.
            m = re.search(rf'\bP\s*([<>=≤≥])\s*{re.escape(str(a["p"]).lstrip("=<>≤≥ "))}(?![\d])', a['kanit'], re.I)
            if m and I.p_kaynakta(m.group(1) + str(a['p']).lstrip('=<>≤≥ '), a['kanit']):
                a['p'] = m.group(1) + str(a['p']).lstrip('=<>≤≥ ')
            else:
                a.setdefault('dusen_alanlar', []).append('p')
                a['p'] = None
        for alan in ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma'):
            # Ad alanı sayfada (biçim işaretleri yok sayılarak) birebir geçmiyorsa yazılmaz (uydurma yok).
            if a.get(alan) and _norm(PT.clean(a[alan])) not in _norm(PT.clean(sayfa_metni)):
                a.setdefault('dusen_alanlar', []).append(alan)
                a[alan] = None
        a['tablo_id'] = t['tablo_id']
        c = capala([t], a['kanit'], a.get('deger'), p=a.get('p'), ci95=a.get('ci95'),
                   ipucu=' '.join(str(x) for x in (a.get('sutun'), a.get('hasta_grubu'), a.get('olcu'),
                                                   a.get('analiz')) if x),
                   sutun_ipucu=a.get('sutun'))
        a['capa'] = c
        if a.get('bilgi_sinifi') in SONLANIM_DISI and c.get('deger') is not None:
            # Tanımlayıcı hücre: kaynakta açıkça bildirilen istatistik türü (ortalama / medyan / yüzde) korunur.
            kod, ad, ifade = istatistik_turu(t, c['deger'])
            a['etki'] = kod
            if kod:
                a['olcu'] = a.get('olcu') or ad
                a['istatistik_ifadesi'] = ifade
        out.append(a)
    return out


# ---------------------------------------------------------------------------
# Hücre çapası
# ---------------------------------------------------------------------------

def _satir_dizini(envanter):
    d = {}
    for t in envanter:
        for si, seg in enumerate(t['segmentler']):
            for ri, r in enumerate(seg['satirlar']):
                d.setdefault(_norm(r['ham']), []).append((t, si, ri))
    return d


def satir_bolumu(envanter, kanit):
    """Kanıt satırının (kanıtın ilk satırı) tablo bölüm başlığı -> (bulundu, bölüm). Bölüm, yapısal modelin satıra
    atadığı en yakın üst bölüm satırıdır (ör. 'Marker change (0-3)h'); bölümsüz satırda None. Satır envanterde yoksa
    ya da farklı bölümlerdeki birden çok satırla eşleşiyorsa bulundu=False (tahmin yok)."""
    ilk = str(kanit or '').split('\n')[0].strip()
    eslesen = _satir_dizini(envanter).get(_norm(ilk), []) if ilk else []
    bolumler = {t['segmentler'][si]['satirlar'][ri]['bolum'] for t, si, ri in eslesen}
    if len(bolumler) != 1:
        return False, None
    return True, bolumler.pop()


def _deger_eslesir(deger, metin):
    a, b = sayilar(deger), sayilar(metin)
    if a:
        return _alt_dizi(a, b)
    return bool(deger) and _norm(deger) == _norm(metin)


def _hucre_ipucu_puani(h, ipucu):
    etiket = ' '.join(x for x in (h['sutun'], h.get('alt_sutun')) if x)
    return len(_icerik(etiket) & _icerik(ipucu))


def _sec(adaylar, ipucu, sutun_ipucu=None):
    """Aynı değeri taşıyan birden çok hücre parçasından başlığı ipucuyla TEKİL örtüşeni seçer; yoksa hepsi döner."""
    if len(adaylar) <= 1:
        return adaylar
    for ip in (sutun_ipucu, ipucu):
        if not ip:
            continue
        puan = sorted(((_hucre_ipucu_puani(h, ip), k) for k, h in enumerate(adaylar)), reverse=True)
        if puan[0][0] > 0 and puan[0][0] > puan[1][0]:
            return [adaylar[puan[0][1]]]
    return adaylar


def capala(envanter, kanit, deger, *, p=None, ci95=None, ipucu='', sutun_ipucu=None, nitel=False):
    """{'durum': 'tekil' | 'belirsiz' | 'deger_yok' | 'satir_yok' | 'degersiz', 'tablo_id', 'deger': hücre | None,
    'deger_adaylari': [anahtar], 'p': hücre | None, 'ci': hücre | None, 'satirlar': [hücre anahtarı öneki]}."""
    dizin = _satir_dizini(envanter)
    ilk = str(kanit or '').split('\n')
    satirlar = [x for s in ilk for x in dizin.get(_norm(s.strip()), [])]
    if not satirlar:
        return {'durum': 'satir_yok', 'tablo_id': None, 'deger': None, 'p': None, 'ci': None, 'deger_adaylari': []}
    t = satirlar[0][0]
    anahtarlar = {(t['segmentler'][si]['sayfa'], satir_anahtari(t['segmentler'][si]['satirlar'][ri]['ham']))
                  for tt, si, ri in satirlar if tt is t}
    hucreler = [h for h in t['hucreler'] if (h['anahtar'][0], h['anahtar'][1]) in anahtarlar]
    sonuc = {'tablo_id': t['tablo_id'], 'deger': None, 'p': None, 'ci': None, 'deger_adaylari': []}
    if deger:
        aday = _deger_adaylari(hucreler, deger)
        if not aday:
            # Değer hücre içinde <br> ile iki parçaya bölünmüş ("22<br>(63%)"): hücre bütünü eşleşirse ilk parçası.
            aday = _birlesik_hucre_adaylari(hucreler, deger)
        sonuc['deger_adaylari'] = [h['anahtar'] for h in aday]
        secilen = _sec(aday, ipucu, sutun_ipucu)
        if not aday:
            sonuc['durum'] = 'deger_yok'
        elif len(secilen) == 1:
            sonuc.update(durum='tekil', deger=secilen[0])
        else:
            sonuc['durum'] = 'belirsiz'
    elif nitel:
        aday = [h for h in hucreler if h['tur'] == 'nitel']
        secilen = _sec(aday, ipucu, sutun_ipucu)
        sonuc['deger_adaylari'] = [h['anahtar'] for h in aday]
        sonuc.update(durum='tekil' if len(secilen) == 1 else ('belirsiz' if aday else 'deger_yok'),
                     deger=secilen[0] if len(secilen) == 1 else None)
    else:
        sonuc['durum'] = 'degersiz'
    d = sonuc['deger']
    if p:
        pa = [h for h in hucreler if I.p_kaynakta(p, h['metin']) and (d is None or h['anahtar'] != d['anahtar']
                                                                       or len(sayilar(h['metin'])) > 1)]
        if not pa:                                        # p hücrede <br> ile bölünmüş ("P =<br>.02")
            pa = _hucre_birlesik(hucreler, lambda metin: I.p_kaynakta(p, metin), sayilar(p)[-1:])
        sonuc['p'] = _yakin(pa, d) if d is not None or len(pa) <= 1 else next(iter(_sec(pa, ipucu, sutun_ipucu)[:1] if len(_sec(pa, ipucu, sutun_ipucu)) == 1 else []), None)
    if ci95:
        uclar = sayilar(ci95)
        ca = [h for h in hucreler if uclar and _alt_dizi(uclar, sayilar(h['metin']))]
        if not ca and uclar:
            ca = _hucre_birlesik(hucreler, lambda metin: _alt_dizi(uclar, sayilar(metin)), uclar[:1])
        sonuc['ci'] = _yakin(ca, d)
    return sonuc


_DEGER_BASI = re.compile(r'^[<>=≤≥±~+\-−]?\s*\.?\d')


def _deger_adaylari(hucreler, deger):
    """Değerin geçtiği parçalar, konum önceliğiyle: (1) parça sayıyla başlar ve değer parçanın ilk sayılarıdır
    ("2.42 (2.17–2.71)" -> 2.42), (2) değer parçanın ilk sayılarıdır, (3) değer parçanın herhangi bir yerindedir
    ("Ablation: 4 (13%)"). Üst sıradan aday varsa alt sıradakiler (ör. aynı sayı başka hücrenin GA ucu) elenir."""
    a = sayilar(deger)
    if not a:
        return [h for h in hucreler if _deger_eslesir(deger, h['metin'])]
    katman = ([], [], [])
    for h in hucreler:
        b = sayilar(h['metin'])
        if b[:len(a)] == a:
            katman[0 if _DEGER_BASI.match(h['metin']) else 1].append(h)
        elif _alt_dizi(a, b):
            katman[2].append(h)
    return next((k for k in katman if k), [])


def _hucre_birlesik(hucreler, eslesir, ilk_sayi):
    """Parçalarda bulunamayan ifade için hücre bütünü: eşleşen hücrenin ifadenin sayısını taşıyan ilk parçası."""
    hucre = {}
    for h in hucreler:
        hucre.setdefault(tuple(h['anahtar'][:3]), []).append(h)
    out = []
    for parcalar in hucre.values():
        parcalar = sorted(parcalar, key=lambda h: h['i'])
        if len(parcalar) > 1 and eslesir(' '.join(h['metin'] for h in parcalar)):
            out.append(next((h for h in parcalar if set(ilk_sayi) & set(sayilar(h['metin']))), parcalar[0]))
    return out


def _birlesik_hucre_adaylari(hucreler, deger):
    hucre = {}
    for h in hucreler:
        hucre.setdefault(tuple(h['anahtar'][:3]), []).append(h)
    out = []
    for parcalar in hucre.values():
        parcalar = sorted(parcalar, key=lambda h: h['i'])
        if len(parcalar) > 1 and _deger_eslesir(deger, ' '.join(h['metin'] for h in parcalar)):
            ilk = next(h for h in parcalar if set(sayilar(deger)[:1]) & set(sayilar(h['metin'])))
            out.append(ilk)
    return out


def _yakin(adaylar, d):
    """Birden çok aday varsa değer hücresinin kendisi, yoksa sağındaki en yakın hücre; değer yoksa tekil aday."""
    if not adaylar:
        return None
    if d is None:
        return adaylar[0] if len(adaylar) == 1 else None
    ayni = [h for h in adaylar if h['anahtar'][:3] == d['anahtar'][:3]]
    if ayni:
        return ayni[0]
    sutun = [h for h in adaylar if h['anahtar'][1] != d['anahtar'][1] and h['j'] == d['j']]
    if len(sutun) == 1:
        return sutun[0]                                   # bağlı P satırı (devrik tablo): aynı sütun
    sag = sorted((h for h in adaylar if h['anahtar'][:2] == d['anahtar'][:2] and h['j'] > d['j']),
                 key=lambda h: h['j'])
    if sag:
        return sag[0]
    return adaylar[0] if len(adaylar) == 1 else None


# ---------------------------------------------------------------------------
# Tablo denetimi (deterministik, yalnız sıkılaştırıcı)
# ---------------------------------------------------------------------------

def _tablo(envanter, tablo_id):
    return next((t for t in envanter if t['tablo_id'] == tablo_id), None)


def _baglam_metni(t, h):
    """Etki etiketi için tablo bağlamı: sütun (+ alt), satır etiketi, hücrenin işaret parçaları, başlık, dipnotlar."""
    seg = t['segmentler'][h['segment']]
    basliklar = ' '.join(PT.clean(c) for satir in seg['basliklar'] for c in satir)
    return {'sutun': ' '.join(x for x in (h['sutun'], h.get('alt_sutun')) if x),
            'baglam': ' '.join([basliklar, h['satir_etiketi'] or '', ' '.join(h['isaretler']), h['metin'],
                                t.get('baslik') or '', ' '.join(t['dipnotlar']['ham']),
                                ' '.join(f'{k} {v}' for k, v in t['dipnotlar']['isaretler'].items())])}


def _sayi(s):
    try:
        return float(str(s).replace(',', '').replace('%', '').strip())
    except (TypeError, ValueError):
        return None


def _istatistik_hatalari(k):
    hatalar = []
    etki = k.get('etki_kodu')
    d = sayilar(k.get('deger'))
    d = _sayi(d[0]) if len(d) == 1 else None
    uclar = [_sayi(x) for x in sayilar(k.get('ci95'))]
    if etki in _ORAN_ETKI and d is not None:
        if d <= 0:
            hatalar.append('istatistik:oran_pozitif_degil')
        if len(uclar) == 2 and None not in uclar:
            alt, ust = min(uclar), max(uclar)
            if not (alt <= d <= ust):
                hatalar.append('istatistik:deger_ga_disinda')
    if etki == 'AUC' and d is not None and not (0 <= d <= 1 or ('%' in str(k.get('deger')) and d <= 100)):
        hatalar.append('istatistik:auc_araligi')
    if etki in _YUZDE_ETKI and d is not None and not (0 <= d <= 100):
        hatalar.append('istatistik:oran_araligi')
    p = sayilar(k.get('p'))
    if len(p) == 1 and _sayi(p[0]) is not None and not (0 <= _sayi(p[0]) <= 1):
        hatalar.append('istatistik:p_araligi')
    return hatalar


def satir_hucreleri(t, h):
    return [x for x in t['hucreler'] if x['segment'] == h['segment'] and x['satir'] == h['satir']]


def _etiket_kayitta(etiket, adlar):
    """Etiket kaydın ad alanlarında: ayırt edici sözcük örtüşmesi; etiketin sözcüğü yoksa (E/e', %) biçim
    işaretleri yok sayılarak alt dizi."""
    if not etiket or not adlar:
        return False
    e = _icerik(etiket)
    if e:
        return bool(e & _icerik(adlar))
    n = _norm(PT.clean(etiket))
    return bool(n) and n in _norm(PT.clean(adlar))


def _ad_alanlari(k):
    return ' '.join(str(k.get(a) or '') for a in ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma'))


def kayit_ipucu(k):
    return ' '.join(str(k.get(a) or '') for a in ('hasta_grubu', 'olcu', 'analiz', 'etki_kodu', 'etken', 'olcut_en'))


def bilgi_sinifi(t, h):
    """Çapalanan hücrenin bilgi sınıfı (tablo yapısından)."""
    if t is None or h is None:
        return None
    if t['tur'] == 'literatur':
        return 'literatur_ozeti'
    if t['tur'] == 'tanisal':
        return 'tanisal_performans'
    if t['tur'] == 'oneri':
        return 'oneri'
    if h['rol'] in ('etki', 'B') or any(re.search(_ETIKET_DESEN[e], h['sutun'] or '', re.I) for e in _ORAN_ETKI):
        return 'iliski_etki'
    if h['grup_sutunu'] and t['tur'] in ('grup_karsilastirmasi', 'tanimlayici'):
        return 'grup_karsilastirmasi' if t['tur'] == 'grup_karsilastirmasi' else 'hasta_ozelligi'
    if h['tur'] == 'nitel':
        return 'nitel_bulgu'
    return 'diger'


def tablo_denetimi(k, envanter):
    """(ihlaller, çapa). Yalnız tablo kanıtlı kayıtlar; ihlal listesi boşsa kayıt tablo denetimini geçer."""
    if k.get('kanit_turu') != 'tablo' and not str(k.get('kanit_cumle') or '').lstrip().startswith('|'):
        return [], None
    nitel = k.get('etki_kodu') == 'NITEL'
    c = capala(envanter, k['kanit_cumle'], k.get('deger'), p=k.get('p'), ci95=k.get('ci95'),
               ipucu=kayit_ipucu(k), sutun_ipucu=k.get('_sutun'), nitel=nitel)
    if c['durum'] == 'satir_yok':
        return ['tablo:satir_modelde_yok'], c
    ihlal = []
    t = _tablo(envanter, c['tablo_id'])
    h = c['deger']
    if k.get('deger') and c['durum'] == 'deger_yok':
        ihlal.append('tablo:deger_hucresi_yok')
    if c['durum'] == 'belirsiz':
        ihlal.append('tablo:deger_hucresi_belirsiz')     # aynı değer birden çok hücrede; başlık ayırt etmiyor
    if k.get('p') and c['p'] is None:
        ihlal.append('tablo:p_hucresi_belirsiz')
    if k.get('ci95') and c['ci'] is None:
        ihlal.append('tablo:ga_hucresi_belirsiz')
    ihlal += _istatistik_hatalari(k)
    if h is None:
        return ihlal, c
    bm = _baglam_metni(t, h)
    satir = satir_hucreleri(t, h)
    etki = k.get('etki_kodu')
    # Sütun rolü: değer p / GA sütunundaysa (hücrede etki işareti yoksa) değer değildir.
    if h['rol'] in ('p', 'ci95', 'ci_alt', 'ci_ust') and not any(
            re.search(_ETIKET_DESEN[e], ' '.join(h['isaretler']), re.I) for e in _ORAN_ETKI):
        ihlal.append(f"tablo:deger_{h['rol']}_sutununda")
    # Başlık / etki etiketi: sütunda açık başka bir etki ölçüsü varsa çelişki; etiket tablo bağlamında hiç yoksa ihlal.
    if etki in _SEMA_ETKI:
        sutun_etki = [e for e in _ETIKET_DESEN if e in _ORAN_ETKI + ('AUC',) and
                      re.search(_ETIKET_DESEN[e], bm['sutun'], re.I)]
        if sutun_etki and etki not in sutun_etki and etki in _ORAN_ETKI + ('AUC',):
            ihlal.append('tablo:etki_sutun_celiskisi')
        elif not re.search(_ETIKET_DESEN[etki], bm['sutun'] + ' ' + bm['baglam'], re.I):
            ihlal.append('tablo:etki_etiketi_tabloda_yok')
    # p: p sütununda, değerle aynı hücrede, 'P =' biçiminde ya da P satırında olmalı; birden çok analiz grubunda
    # değerin analiz grubundaki (sağındaki ilk) p sütunu.
    if c['p'] is not None:
        hp = c['p']
        p_sutunu = hp['rol'] == 'p' or re.search(r'(?<![a-z])p(?![a-z])', hp['sutun'] or '', re.I)
        ayni = hp['anahtar'][:3] == h['anahtar'][:3]
        p_satiri = I._rol(hp['satir_etiketi'] or '')[0] == 'p'
        bicim = re.search(r'\bp\s*[<=>≤≥]', hp['metin'], re.I)
        if not (p_sutunu or ayni or p_satiri or bicim):
            ihlal.append('tablo:p_sutunu_degil')
        elif p_sutunu and not ayni and h['rol'] in ('etki', 'B'):
            etki_j = sorted(x['j'] for x in satir if x['rol'] in ('etki',) and x['j'] > h['j'])
            sinir = etki_j[0] if etki_j else 10 ** 6
            p_j = sorted(x['j'] for x in satir if x['rol'] == 'p' and x['j'] > h['j'])
            if p_j and (hp['j'] != p_j[0] or hp['j'] > sinir):
                ihlal.append('tablo:p_baska_analizde')
    if c['ci'] is not None and c['ci']['anahtar'][:3] != h['anahtar'][:3]:
        hc = c['ci']
        if hc['rol'] not in ('ci95', 'ci_alt', 'ci_ust') and not re.search(r'\bci\b|confidence', hc['sutun'] or '', re.I):
            ihlal.append('tablo:ga_baska_sutunda')
    # Ölçüt: satır ekseni değişken / sonuç ise satır etiketi (ya da bölümü) ad alanlarında geçmeli; satır ekseni ölçü
    # (devrik: satır etiketi Sensitivity / OR / P …) ya da çalışma ise sütun etiketi ya da hücrenin kendi etiketi
    # ("Recurrence of AF >15 s Ablation: 4 (13%)") geçmeli.
    adlar = _ad_alanlari(k)
    satir_rol = I._rol(h['satir_etiketi'] or '')[0]
    calisma_satiri = t['yapi'] == 'ozel:calisma_satir'
    hucre_metni = ' '.join(x['metin'] for x in satir if x['anahtar'][:3] == h['anahtar'][:3])
    if satir_rol is not None or calisma_satiri:
        if not any(_etiket_kayitta(e, adlar) for e in (bm['sutun'], h['satir_etiketi'], hucre_metni)):
            ihlal.append('tablo:sutun_etiketi_kayitta_yok')
    elif not any(_etiket_kayitta(e, adlar) for e in [h['satir_etiketi'], h['bolum']] + h['sol_etiketler']):
        ihlal.append('tablo:satir_etiketi_kayitta_yok')
    # Hasta grubu: grup sütunundaki değerin kaydı o grubu taşımalı; başka bir grup sütunuyla daha iyi örtüşmemeli.
    if h['grup_sutunu']:
        bu = _icerik(h['sutun'])
        alanlar = _icerik(' '.join(str(k.get(a) or '') for a in ('hasta_grubu', 'olcu', 'etken', 'olcut_en')))
        if not (bu & alanlar):
            ihlal.append('tablo:grup_sutunu_kayitta_yok')
        elif k.get('hasta_grubu'):
            hg = _icerik(k['hasta_grubu'])
            diger = [len(_icerik(x['sutun']) & hg) for x in satir if x['grup_sutunu'] and x['j'] != h['j']]
            if diger and max(diger) > len(bu & hg):
                ihlal.append('tablo:hasta_grubu_baska_sutunda')
    # Sınıf: grup karşılaştırması / hasta özelliği hücresi klinik sonlanım ya da tedavi etkinliği olarak yazılamaz.
    sinif = bilgi_sinifi(t, h)
    if k.get('bilgi_sinifi') in SONLANIM_DISI:
        sinif = k['bilgi_sinifi']                         # doğrulayıcının tanımlayıcı saydığı kayıt da korunur
    if sinif in SONLANIM_DISI:
        if etki not in _SONLANIM_DISI_ETKI:
            ihlal.append('sinif:grup_hucresinde_etki_olcusu')
        if k.get('yon') not in _SONLANIM_DISI_YON:
            ihlal.append('sinif:grup_hucresinde_sonlanim_yonu')
        if k.get('etken') and k.get('olcut_en') and not (_icerik(k['olcut_en']) & _icerik(h['satir_etiketi'])):
            ihlal.append('sinif:grup_hucresi_sonlanim_iliskisi')
    return ihlal, c


# ---------------------------------------------------------------------------
# Hücre muhasebesi (işlenme durumu ve klinik bilgi çıkarım kapsamı ayrı)
# ---------------------------------------------------------------------------

_ONCELIK = {d: i for i, d in enumerate(DURUMLAR)}


def _kayit_hucreleri(k, envanter):
    c = k.get('_capa')
    if c is None:
        _, c = tablo_denetimi(k, envanter)
    if not c:
        return []
    return [x['anahtar'] for x in (c.get('deger'), c.get('p'), c.get('ci')) if x]


def hucre_muhasebesi(envanter, durumlu_kayitlar, *, islenen_satirlar=(), bekleyen_satirlar=()):
    """durumlu_kayitlar: [(kayıt, durum)] durum ∈ kabul / bekleyen / belirsiz / ret. Dönüş: (hücre durumları, özet).
    islenen_satirlar / bekleyen_satirlar: {(sayfa, satır anahtarı)} yanıtı alınmış / önbellekte bekleyen görevlerdeki
    tablo satırları. İŞLENME (kapsamdan ayrı): satır yanıtı alınmış bir görevde ya da tablo yapısal modelde ise
    'islendi'; yalnız bekleyen görevdeyse 'bekleyen_gorev'; ikisi de değilse 'islenmedi'. KAPSAM: hücreye bağlı en iyi
    kaydın durumu; kaydı olmayan işlenmiş hücre 'aday_yok'."""
    durum, sinif = {}, {}
    for k, d in durumlu_kayitlar:
        try:
            anahtarlar = _kayit_hucreleri(k, envanter)
        except (KeyError, TypeError, AttributeError):
            continue
        for a in anahtarlar:
            a = tuple(a)
            if a not in durum or _ONCELIK[d] < _ONCELIK[durum[a]]:
                durum[a] = d
                sinif[a] = k.get('bilgi_sinifi')
    islenen, bekleyen = set(islenen_satirlar), set(bekleyen_satirlar)
    hucreler = []
    for t in envanter:
        yapisal = t['yapi'] != 'belirsiz'
        for h in t['hucreler']:
            a = tuple(h['anahtar'])
            satir = (h['anahtar'][0], h['anahtar'][1])
            llm = 'islendi' if satir in islenen else ('bekleyen' if satir in bekleyen else 'yok')
            islenme = {('islendi', True): 'yapisal_ve_llm', ('bekleyen', True): 'yapisal_llm_bekliyor',
                       ('yok', True): 'yalniz_yapisal', ('islendi', False): 'yalniz_llm',
                       ('bekleyen', False): 'bekleyen_gorev', ('yok', False): 'islenmedi'}[(llm, yapisal)]
            if a in durum:
                d = durum[a]
            elif islenme in ('bekleyen_gorev', 'islenmedi'):
                d = islenme
            elif islenme == 'yapisal_llm_bekliyor':
                d = 'bekleyen_gorev'                   # yapısal model aday üretmedi; LLM görevi bekliyor
            else:
                d = 'aday_yok'
            hucreler.append({'anahtar': list(a), 'tablo_id': t['tablo_id'], 'tur': h['tur'], 'durum': d,
                             'islenme': islenme, 'bilgi_sinifi': sinif.get(a) or bilgi_sinifi(t, h),
                             'yapi': t['yapi']})
    return hucreler, muhasebe_ozeti(hucreler)


def muhasebe_ozeti(hucreler, turler=('sayisal', 'nitel')):
    from collections import Counter
    secili = [h for h in hucreler if h['tur'] in turler]
    tablo = {}
    for h in secili:
        tablo.setdefault(h['tablo_id'], Counter())[h['durum']] += 1
    return {'hucre_parcasi': len(secili), 'metin_parcasi': sum(h['tur'] == 'metin' for h in hucreler),
            'tarih_parcasi': sum(h['tur'] == 'tarih' for h in hucreler),
            'islenme': dict(Counter(h['islenme'] for h in secili)),
            'kapsam': dict(Counter(h['durum'] for h in secili)),
            'kabul_orani': round(sum(h['durum'] == 'kabul' for h in secili) / len(secili), 4) if secili else None,
            'kabul_veya_bekleyen_orani': round(sum(h['durum'] in ('kabul', 'bekleyen') for h in secili)
                                               / len(secili), 4) if secili else None,
            'kabul_sinif': dict(Counter(h['bilgi_sinifi'] for h in secili if h['durum'] == 'kabul')),
            'tablo': {t: dict(c) for t, c in tablo.items()}}


def envanter_ozeti(envanter):
    """JSON'a yazılabilir özet (hücre ve aday listeleri sayımla)."""
    from collections import Counter
    out = []
    for t in envanter:
        out.append({'tablo_id': t['tablo_id'], 'tablo_no': t['tablo_no'], 'baslik': t['baslik'],
                    'sayfalar': t['sayfalar'], 'yapi': t['yapi'], 'tur': t['tur'], 'yapi_notlari': t['yapi_notlari'],
                    'segment': len(t['segmentler']),
                    'veri_satiri': sum(r['tur'] == 'veri' for s in t['segmentler'] for r in s['satirlar']),
                    'bolum_satiri': sum(r['tur'] == 'bolum' for s in t['segmentler'] for r in s['satirlar']),
                    'dipnot_satiri': sum(r['tur'] == 'dipnot' for s in t['segmentler'] for r in s['satirlar']),
                    'devam_satiri': sum(bool(r['devam']) for s in t['segmentler'] for r in s['satirlar']),
                    'dipnot': len(t['dipnotlar']['ham']) + len(t['dipnotlar']['isaretler']),
                    'hucre_parcasi': dict(Counter(h['tur'] for h in t['hucreler'])),
                    'yapisal_aday': len(t['adaylar']),
                    'yapisal_aday_capa': dict(Counter(a['capa']['durum'] for a in t['adaylar']))})
    return out
