"""Klinik sonuç istatistiklerinin deterministik ayrıştırılması (LLM yok, makaleye özel kural yok).

Metin kanıtı (ayristir_metin):
  Bir cümlede birden fazla etki ölçüsü (OR / HR / RR / IRR / AUC / duyarlılık …), %95 GA ve p geçebilir. Her GA ve p
  kendinden ÖNCE gelen en yakın etki ölçüsüne bağlanır; arada başka etki ölçüsü varsa o ölçüye aittir. Önünde etki
  ölçüsü olmayan GA / p, cümlede tek etki ölçüsü varsa ona, yoksa (etki ölçüsü hiç yoksa ve tek p varsa) yalnız p
  taşıyan kayda gider; başka her durumda bağlanmaz (NULL). Analiz türü (univariate / multivariate) önce ölçünün kendi
  yan cümlesinden, yoksa cümlede tek tür geçiyorsa cümleden alınır; iki tür birden geçip yerel ipucu yoksa NULL.

Tablo kanıtı (ayristir_tablo):
  Markdown tablo bloğu (pdf_loader çıktısı) -> başlık satırları + veri satırları. Sütun etiketleri (çok satırlı başlık
  birleştirilir; '<br>' ile yığılmış etiketler ayrı alt sütundur) rollerine ayrılır: etki, GA, p, B, SE, tanısal ölçü.
  Satır yönlü tabloda her analiz grubu (ör. "Univariate analysis" / "Multivariate analysis") AYRI kayıttır; tanısal
  ölçülerin her biri ayrı kayıttır; regresyon katsayısı B ayrı kayıttır (etki_turu 'diğer'). Devrik tabloda (satır
  etiketi tanısal ölçü, sütunlar test) her hücre bir kayıttır. Niteliksel etki hücreleri (Increased / Decreased …)
  'sayısal değer yok' kaydıdır. Hasta grubu karşılaştırma tabloları (yalnız grup sütunları + p) burada üretilmez.

Ek istatistikler (SE / SD / SEM / IQR) 'ek' listesinde taşınır; değer alanına karışmaz, kaybolmaz.

Yön (yon_belirle): hasta açısından klinik yarar ('olumlu') / zarar ('olumsuz'); yalnız kanıttaki açık ifadeden.
  Anlamsızlık ifadesi -> 'nötr / anlamsız'; yön fiili + sonucun niteliği (kötü sonuç: mortalite, risk, olay …;
  iyi sonuç: sağkalım, iyileşme …). Varsayım / amaç cümlesi, çelişen ya da eksik ipucu -> None. Sayısal değerden
  (ör. GA 1'i içeriyor) yön ÇIKARILMAZ.

Bütün değerler kaynağın birebir alt dizgisidir (hesaplama / yuvarlama / birim dönüştürme yok). Tek istisna: alt / üst
sınırı ayrı sütunlarda verilen GA 'alt-üst' olarak birleştirilir (sayılar değişmez).
"""
import re

SURUM = 'sonuc-istatistik-v4'

SAYI = r'[+−-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)'
_ARALIK = rf'{SAYI}\s*%?\s*(?:[–−-]|\bto\b)\s*{SAYI}\s*%?'

# Etki ölçüsü adları -> iç kod. Uzun adlar önce (regex alternasyonu soldan eşleşir).
_ETKI_ADLARI = [
    (r'adjusted\s+odds\s+ratio', 'OR', 'multivariate'), (r'adjusted\s+hazard\s+ratio', 'HR', 'multivariate'),
    (r'odds\s+ratio', 'OR', None), (r'hazard\s+ratio', 'HR', None), (r'relative\s+risk', 'RR', None),
    (r'risk\s+ratio', 'RR', None), (r'incidence\s+rate\s+ratio', 'IRR', None),
    (r'area\s+under\s+the\s+(?:ROC\s+)?curve', 'AUC', None), (r'c[- ]statistic', 'AUC', None),
    (r'positive\s+predictive\s+value', 'PPV', None), (r'negative\s+predictive\s+value', 'NPV', None),
    (r'sensitivity', 'SEN', None), (r'specificity', 'SPE', None), (r'accuracy', 'ACC', None),
    (r'mean\s+difference', 'MD', None), (r'correlation\s+coefficient', 'R', None),
    (r'(?-i:aOR)', 'OR', 'multivariate'), (r'(?-i:aHR)', 'HR', 'multivariate'), (r'(?-i:aRR)', 'RR', 'multivariate'),
    (r'(?-i:OR)', 'OR', None), (r'(?-i:HR)', 'HR', None), (r'(?-i:RR)', 'RR', None), (r'(?-i:IRR)', 'IRR', None),
    (r'(?-i:AUC)', 'AUC', None), (r'(?-i:PPV)', 'PPV', None), (r'(?-i:NPV)', 'NPV', None),
]
_ETKI_AD = '|'.join(f'(?P<e{i}>{p})' for i, (p, _, _) in enumerate(_ETKI_ADLARI))
# Ad ile değer arasında: köşeli / normal parantezli kısaltma, 'of', ':', '=', ',' ve boşluk (rakam yok).
_ETKI = re.compile(rf'\b(?:{_ETKI_AD})\b(?:\s*[\[(]\s*[A-Za-z-]{{1,6}}\s*[\])])?(?:\s+per\s+[^,;()\[\]]{{1,40}},)?\s*(?:,|:|=|\bof\b|\bwas\b|\bwere\b)?'
                   rf'\s*(?:\(|\[)?\s*(?P<deger>{SAYI}\s*%?(?:\s*±\s*{SAYI})?)(?![\w-]|[.,]\d)', re.I)
_GA = re.compile(rf'(?:95\s*%\s*(?:CI|confidence\s+intervals?|GA)|CI\s*95\s*%?)\s*(?:[,:=]|\bof\b)?\s*[\[(]?\s*'
                 rf'(?P<ga>{_ARALIK})', re.I)
_P = re.compile(r'(?<![\w.])P(?:[\s-]*values?)?\s*(?:(?P<op>[=<>≤≥])\s*|\bof\s+|\bwas\s+)(?P<p>\d*\.\d+|\d+(?:\.\d+)?)'
                r'(?![\w]|[.,]\d)', re.I)
# Ek istatistikler (etki değerinin yanındaki SE / SD / SEM / IQR): kaybolmaz, ayrı alan olarak taşınır.
_EK = re.compile(rf'\b(?P<ad>SEM|SE|SD|IQR|standard\s+error|standard\s+deviation|interquartile\s+range)\b\s*[,:=]?\s*'
                 rf'(?P<d>{SAYI}(?:\s*[–−-]\s*{SAYI})?)(?![\w]|[.,]\d)', re.I)
_EK_ADI = {'standard error': 'SE', 'standard deviation': 'SD', 'interquartile range': 'IQR'}


def ek_adi(ad):
    a = re.sub(r'\s+', ' ', ad).strip()
    return _EK_ADI.get(a.lower(), a.upper())
_ANALIZ = (('multivariate', re.compile(r'\b(?:multivariate|multivariable|adjusted|aOR|aHR)\b', re.I)),
           ('univariate', re.compile(r'\b(?:univariate|univariable|unadjusted|crude)\b', re.I)))
_SINIR = re.compile(r'[;]|,\s*(?:and|while|whereas|but|followed\s+by)\b|\b(?:whereas|while)\b')
_BAS_KELIME = re.compile(r'^(?:[\s,;:()\[\]]|and\b|followed\s+by\b|while\b|whereas\b|but\b|with\b|for\b|'
                         r'the\b|an?\b|of\b)+', re.I)

# iç kod -> ortak şema etki_turu (src.normal_sema.ETKI_TURU)
ETKI_SEMA = {'OR': 'OR', 'HR': 'HR', 'RR': 'RR', 'IRR': 'IRR', 'AUC': 'AUC / C-istatistiği',
             'SEN': 'oran / yüzde', 'SPE': 'oran / yüzde', 'PPV': 'oran / yüzde', 'NPV': 'oran / yüzde',
             'ACC': 'oran / yüzde', 'YUZDE': 'oran / yüzde', 'MD': 'ortalama fark', 'R': 'korelasyon',
             'B': 'diğer', 'CUTOFF': 'diğer', 'NITEL': 'sayısal değer yok', 'DIGER': 'diğer'}
OLCU_ADI = {'SEN': 'sensitivity', 'SPE': 'specificity', 'PPV': 'PPV', 'NPV': 'NPV', 'ACC': 'accuracy', 'AUC': 'AUC',
            'B': 'regression coefficient (B)', 'CUTOFF': 'cut-off'}
TANISAL = ('SEN', 'SPE', 'PPV', 'NPV', 'ACC', 'AUC')


def _bosluk(s):
    return re.sub(r'\s+', ' ', s or '').strip()


_ATIF = [re.compile(r'\s*_\(\d+(?:\s*[,–-]\s*\d+)*\)_'),             # markdown italik atıf: _(13)_
         re.compile(r'\s*<sup>.*?</sup>', re.I),                          # üst simge atıf
         re.compile(r'\s*\^\d+(?:\s*[,–-]\s*\d+)*\^')]
_KOSELI_ATIF = re.compile(r'(?<=[\d%)])\s*\[\d+(?:\s*[,–-]\s*\d+)*\](?=\s|$|[,;.)])')


def atif_temizle(s, koseli=True):
    """Değerden atıf işaretlerini çıkarır ('5.1% _(13)_ to 30% _(18)_' -> '5.1% to 30%'). Sayılar değişmez.
    Köşeli parantez yalnız bir sayı / % / ')' ardından ve içi tam sayı listesi ise atıftır (GA '[1.2-1.5]' değildir)."""
    if s is None:
        return None
    t = str(s)
    for r in _ATIF:
        t = r.sub('', t)
    if koseli:
        t = _KOSELI_ATIF.sub('', t)
    return re.sub(r'\s+', ' ', t).strip()


_P_OP = re.compile(r'^\s*([<>≤≥=]?)\s*(.+?)\s*$')


def p_kaynakta(p, kanit):
    """p değeri kanıtta AYNI işleçle geçiyor mu ('<.001' ile '.001' farklıdır; '=' ile işleçsiz eşdeğerdir)."""
    if p in (None, ''):
        return True
    m = _P_OP.match(re.sub(r'\*\*|__', '', str(p)))
    op, sayi = (m.group(1) or '='), m.group(2)
    metin = atif_temizle(re.sub(r'\*\*|__|<br\s*/?>', ' ', str(kanit or ''), flags=re.I), koseli=False)
    for t in re.finditer(rf'(?<![\d.]){re.escape(sayi)}(?![\d])', metin):
        onceki = metin[:t.start()].rstrip()[-1:]
        if (onceki if onceki and onceki in '<>≤≥=' else '=') == op:
            return True
    return False


def p_degeri(op, sayi):
    """Kaynaktaki p gösterimi: '=' atılır (sunum görünümü '=' ekler), '<' / '>' / '≤' / '≥' korunur."""
    return f'{op}{sayi}' if op and op != '=' else sayi


def _analiz(metin):
    bulunan = {ad for ad, desen in _ANALIZ if desen.search(metin or '')}
    return bulunan.pop() if len(bulunan) == 1 else None


def _etiket(onceki):
    """Etki ölçüsünden önceki metnin son yan cümlesi (en çok 12 kelime): ölçüt / etken ipucu."""
    parca = _SINIR.split(onceki)[-1] if onceki else ''
    parca = re.split(r'[\[(]\s*$', parca)[0]
    parca = _BAS_KELIME.sub('', _bosluk(parca)).rstrip(' ,:=([')
    kelimeler = parca.split()
    return ' '.join(kelimeler[-12:]) or None


def ayristir_metin(cumle):
    """Cümledeki istatistik kayıtları: [{etki, deger, ci95, p, ek, analiz, etiket, bas, son, yerel_bas}] (iç kodlar).
    yerel_bas..son: öğenin yerel bölgesi (önceki öğenin bitişinden kendi bitişine); etken / grup / karşılaştırma
    uyumu bu bölgeye göre denetlenir. ek: ['SE 0.072', …] (etki değerine bağlı ek istatistikler)."""
    cumle = cumle or ''
    etkiler = []
    for m in _ETKI.finditer(cumle):
        i = next(int(k[1:]) for k, v in m.groupdict().items() if k.startswith('e') and v)
        _, kod, analiz = _ETKI_ADLARI[i]
        etkiler.append({'etki': kod, 'deger': _bosluk(m['deger']), 'ci95': None, 'p': None, 'ek': [],
                        'analiz_ipucu': analiz, 'bas': m.start(), 'son': m.end()})
    ekler = [('ci95', m.start(), m.end(), _bosluk(m['ga'])) for m in _GA.finditer(cumle)]
    ekler += [('p', m.start(), m.end(), p_degeri(m['op'], m['p'])) for m in _P.finditer(cumle)]
    ekler += [('ek', m.start(), m.end(), f"{ek_adi(m['ad'])} {_bosluk(m['d'])}") for m in _EK.finditer(cumle)]
    ekler.sort(key=lambda e: e[1])
    sahipsiz = []
    for alan, bas, son, deger in ekler:
        onceki = [e for e in etkiler if e['son'] <= bas]
        hedef = onceki[-1] if onceki else (etkiler[0] if len(etkiler) == 1 else None)
        if hedef is None or (alan != 'ek' and hedef[alan] is not None):
            sahipsiz.append((alan, deger))
            continue
        if alan == 'ek':
            hedef['ek'].append(deger)
        else:
            hedef[alan] = deger
        hedef['son'] = max(hedef['son'], son)
    if not etkiler:
        pler = [d for a, d in sahipsiz if a == 'p']
        if len(pler) == 1 and not any(a == 'ci95' for a, _ in sahipsiz):
            return [{'etki': None, 'deger': None, 'ci95': None, 'p': pler[0], 'ek': [], 'analiz': _analiz(cumle),
                     'etiket': None, 'bas': 0, 'son': len(cumle), 'yerel_bas': 0}]
        return []
    cumle_analizi = _analiz(cumle)
    sonuc, onceki_son = [], 0
    for e in etkiler:
        yerel = cumle[onceki_son:e['son']]
        yerel_analiz = e.pop('analiz_ipucu') or _analiz(_SINIR.split(yerel)[-1] if yerel else '')
        e['analiz'] = yerel_analiz or cumle_analizi
        e['etiket'] = _etiket(cumle[onceki_son:e['bas']])
        e['yerel_bas'] = onceki_son
        onceki_son = e['son']
        sonuc.append(e)
    return sonuc


# ---------------------------------------------------------------------------
# Tablo
# ---------------------------------------------------------------------------

_AYIRICI = re.compile(r'^\|\s*:?-{3,}')
_BR = re.compile(r'<br\s*/?>', re.I)
_ISARET = re.compile(r'\*\*|__|<sup>.*?</sup>|</?(?:b|i|em|strong)>|_', re.I)
_ROL_DESEN = [
    ('B', re.compile(r'^(?:B|β|beta|coefficient|regression\s+coefficient)$', re.I)),
    ('SE', re.compile(r'^(?:SE|S\.E\.?|SEM|standard\s+error)$', re.I)),
    ('SD', re.compile(r'^(?:SD|S\.D\.?|standard\s+deviation)$', re.I)),
    ('p', re.compile(r'^(?:p|p[\s-]*values?|sig\.?|significance)$', re.I)),
    ('ci_alt', re.compile(r'^(?:lower|lower\s+bound|lower\s+limit)$', re.I)),
    ('ci_ust', re.compile(r'^(?:upper|upper\s+bound|upper\s+limit)$', re.I)),
    ('ci95', re.compile(r'^(?:95\s*%\s*(?:CI|confidence\s+interval)|CI|CI\s*95\s*%?)(?:\s+for\s+.*)?$', re.I)),
    ('SEN', re.compile(r'^(?:SEN|sens\.?|sensitivity)(?:\s*\(%\)|\s*%)?$', re.I)),
    ('SPE', re.compile(r'^(?:SPE|spec\.?|specificity)(?:\s*\(%\)|\s*%)?$', re.I)),
    ('PPV', re.compile(r'^(?:PPV|positive\s+predictive\s+value)(?:\s*\(%\)|\s*%)?$', re.I)),
    ('NPV', re.compile(r'^(?:NPV|negative\s+predictive\s+value)(?:\s*\(%\)|\s*%)?$', re.I)),
    ('ACC', re.compile(r'^(?:accuracy|accuracy\s*rate|diagnostic\s+accuracy)(?:\s*\(%\)|\s*%)?$', re.I)),
    ('CUTOFF', re.compile(r'^(?:cut[\s-]*off(?:\s+value)?|threshold)$', re.I)),
    ('AUC', re.compile(r'^(?:AUC|AUROC|area\s+under\s+(?:the\s+)?(?:ROC\s+)?curve|c[- ]statistic)$', re.I)),
]
_ETKI_SUTUN = re.compile(r'\b(?P<ad>adjusted\s+odds\s+ratio|odds\s+ratio|hazard\s+ratio|relative\s+risk|risk\s+ratio|'
                         r'(?-i:aOR|aHR|OR|HR|RR|IRR)|exp\s*\(\s*B\s*\))\b', re.I)
_ETKI_SUTUN_KOD = {'odds ratio': 'OR', 'adjusted odds ratio': 'OR', 'hazard ratio': 'HR', 'relative risk': 'RR',
                   'risk ratio': 'RR', 'aor': 'OR', 'ahr': 'HR', 'or': 'OR', 'hr': 'HR', 'rr': 'RR', 'irr': 'IRR',
                   'exp(b)': 'OR'}
_GRUP_BASLIK = re.compile(r'\(\s*n\s*=\s*\d|\bgroup\b|\bpresent\b|\babsent\b|\bcontrol\b|\btotal\b', re.I)
_NITEL = re.compile(r'^(?:increased?|decreased?|improved?|reduced?|worsened?|no\s+(?:change|effect|difference)|'
                    r'unchanged|lower|higher|↑+|↓+|↔)$', re.I)
_TABLO_ADI = re.compile(r'^TABLE[IVX\d]+', re.I)
_BOS = re.compile(r'^(?:|-|–|—|NA|N/A|NR|\.\.\.)$', re.I)
_SAYISAL = re.compile(rf'^[<>≤≥=]?\s*{SAYI}\s*%?')
# Hücrenin bütünü sayısal mı (başlık tespiti için; '5-y risk, %' sayısal değildir).
_SAYI_HUCRE = re.compile(rf'^[<>≤≥=]?\s*{SAYI}\s*%?(?:\s*(?:±|\(|\[|[-–]\s*\d).*)?$')


def temiz(hucre):
    return _bosluk(_ISARET.sub('', _BR.sub(' ', hucre or '')))


def hucreler(satir):
    satir = satir.strip()
    return [c for c in satir[1:-1].split('|')] if satir.startswith('|') and satir.endswith('|') else []


def tablo_bloklari(sayfa_metni):
    """[{'basliklar': [[hücre]], 'satirlar': [(ham satır, [hücre])], 'baslik_metni': başlık (Table N …)}]."""
    satirlar = (sayfa_metni or '').splitlines()
    bloklar, i = [], 0
    while i < len(satirlar):
        if not satirlar[i].strip().startswith('|'):
            i += 1
            continue
        j = i
        while j < len(satirlar) and satirlar[j].strip().startswith('|'):
            j += 1
        blok = [s.strip() for s in satirlar[i:j]]
        ayirici = next((k for k, s in enumerate(blok) if _AYIRICI.match(s)), None)
        if ayirici is not None and ayirici < len(blok) - 1:
            onceki = [s for s in satirlar[max(0, i - 8):i] if s.strip() and not s.strip().startswith('|')]
            baslik = next((temiz(s) for s in reversed(onceki) if re.search(r'\btable\b', s, re.I)), None)
            basliklar = [hucreler(s) for s in blok[:ayirici]]
            ic_baslik = ' '.join(temiz(c) for c in basliklar[0]) if basliklar else ''
            if _TABLO_ADI.match(ic_baslik.replace(' ', '')):      # başlık tablonun içine düşmüş (ör. '|TABL|E 3:…|')
                baslik = ic_baslik
            veri = [(s, hucreler(s)) for s in blok[ayirici + 1:]]
            # Ayırıcıdan sonra gelen, sayısal hücresi olmayan ve rol etiketi taşıyan satır başlığın devamıdır.
            while veri and _baslik_devami(veri[0][1]):
                basliklar.append(veri.pop(0)[1])
            # Veri arasında rol etiketi taşıyan başlık satırı (ör. '|**Outcome**|**Relative risk (95% CI)**|')
            # sonraki satırlar için yeni başlıktır: blok orada bölünür.
            parca = []
            for ham, cells in veri:
                if parca and _baslik_devami(cells) and any(_rol(c)[0] for c in cells if temiz(c)):
                    bloklar.append({'basliklar': basliklar, 'satirlar': parca, 'baslik_metni': baslik})
                    basliklar, parca = [cells], []
                    continue
                parca.append((ham, cells))
            bloklar.append({'basliklar': basliklar, 'satirlar': parca, 'baslik_metni': baslik})
        i = j
    return bloklar


_ETIKET_EKI = re.compile(r'\s*(?:±\s*S\.?E\.?M?\.?|\(\s*S\.?E\.?M?\.?\s*\)|\(\s*%\s*\))\s*$', re.I)


def _rol(etiket):
    e = _ETIKET_EKI.sub('', temiz(etiket)).rstrip('.: ')
    for rol, desen in _ROL_DESEN:
        if desen.match(e):
            return rol, None
    m = _ETKI_SUTUN.search(e)
    if m:
        ad = re.sub(r'\s+', ' ', m['ad'].lower()).replace('exp (b)', 'exp(b)').replace('exp ( b )', 'exp(b)')
        return 'etki', _ETKI_SUTUN_KOD.get(ad, 'OR')
    return None, None


def _baslik_devami(cells):
    ham = [c.strip() for c in cells if temiz(c)]
    dolu = [temiz(c) for c in ham]
    if not dolu or any(_SAYI_HUCRE.match(c) for c in dolu):
        return False
    return any(_rol(c)[0] for c in dolu) or (len(dolu) >= 2 and all(c.startswith('**') for c in ham))


def sutun_etiketleri(basliklar, genislik):
    """Sütun başına birleşik etiket ve yığılmış alt etiketler: [(tam etiket, [alt etiket])]."""
    out = []
    for j in range(genislik):
        parcalar = [b[j] for b in basliklar if j < len(b) and temiz(b[j])]
        tam = ' '.join(temiz(p) for p in parcalar)
        alt = [temiz(x) for x in _BR.split(parcalar[-1])] if parcalar else []
        out.append((tam, [a for a in alt if a], temiz(parcalar[-1]) if parcalar else ''))
    return out


def _ga_ayir(hucre):
    """'1.254 (0.892-1.372)' -> ('1.254', '0.892-1.372'); birleşik değilse (hücre, None)."""
    m = re.match(rf'^\s*(?P<d>{SAYI})\s*[\[(]\s*(?P<ga>{_ARALIK})\s*[\])]\s*$', hucre)
    return (m['d'], _bosluk(m['ga'])) if m else (hucre, None)


def _p_hucre(hucre):
    m = re.match(r'^\s*(?P<op>[=<>≤≥])?\s*(?P<p>\d*\.\d+|\d+(?:\.\d+)?)\s*$', hucre)
    return p_degeri(m['op'], m['p']) if m else None


def _tablo_analizi(tam):
    return _analiz(tam)


def ayristir_tablo(blok):
    """Klinik sonuç tablosu kayıtları: [{etki, deger, ci95, p, analiz, etken, olcu, satir, tablo}]."""
    basliklar, veri = blok['basliklar'], blok['satirlar']
    if not veri:
        return []
    genislik = max(len(c) for _, c in veri)
    etiketler = sutun_etiketleri(basliklar, genislik)
    roller = []
    for tam, alt, _ in etiketler:
        tek = [(_rol(tam), tam)]
        yigin = [(_rol(a), a) for a in alt] if len(alt) > 1 else None
        roller.append((tek, yigin))
    satir_yonlu = any(r[0][0] in ('etki', 'B') or r[0][0] in TANISAL
                      for tek, yigin in roller for r in (yigin or []) + tek)
    kayitlar = []
    if satir_yonlu:
        for ham, cells in veri:
            kayitlar.extend(_satir_kayitlari(ham, cells, etiketler, roller, blok.get('baslik_metni')))
    else:
        kayitlar.extend(_devrik_kayitlar(veri, etiketler, blok.get('baslik_metni')))
        if not kayitlar and not any(_GRUP_BASLIK.search(t) for t, _, _ in etiketler):
            kayitlar.extend(_nitel_kayitlar(veri, etiketler, blok.get('baslik_metni')))
    return kayitlar


def _satir_etiketi(cells):
    for c in cells:
        t = temiz(c)
        if t and not _SAYISAL.match(t):
            return t
    return None


def _satir_kayitlari(ham, cells, etiketler, roller, baslik):
    etken = _satir_etiketi(cells[:1]) or _satir_etiketi(cells)
    if not etken or all(_BOS.match(temiz(c)) for c in cells[1:]):
        return []
    gruplar, grup = [], None
    for j, (tek, yigin) in enumerate(roller):
        if j >= len(cells) or j == 0:
            continue
        parcalar = [temiz(x) for x in _BR.split(cells[j])]
        if yigin and len(parcalar) == len(yigin):
            col, degerler = yigin, parcalar              # yığılmış başlık + aynı sayıda yığılmış değer
        elif len(parcalar) == 1 or not yigin:
            col, degerler = tek, [temiz(cells[j])]
        else:
            continue                                     # yığılmış hücre başlıkla hizalanmıyor: belirsiz
        tam = etiketler[j][0]
        analiz = _tablo_analizi(tam)
        for ((rol, kod), etiket), hucre in zip(col, degerler):
            if rol is None or _BOS.match(hucre):
                continue
            if rol in TANISAL or rol == 'CUTOFF':
                gruplar.append({'etki': rol, 'deger': hucre, 'ci95': None, 'p': None, 'analiz': analiz,
                                'olcu': OLCU_ADI.get(rol, rol)})
                continue
            yeni = (grup is None or (analiz and grup.get('analiz_kaynak') and analiz != grup['analiz'])
                    or (rol == 'etki' and grup.get('deger') is not None)
                    or (rol in ('ci95', 'p', 'B', 'SE') and grup.get(rol) is not None))
            if yeni:
                grup = {'etki': None, 'deger': None, 'ci95': None, 'p': None, 'B': None, 'SE': None,
                        'analiz': analiz, 'analiz_kaynak': bool(analiz)}
                gruplar.append(grup)
            elif analiz and not grup['analiz']:
                grup['analiz'], grup['analiz_kaynak'] = analiz, True
            if rol == 'etki':
                d, ga = _ga_ayir(hucre)
                grup['etki'], grup['deger'] = kod, d
                if ga and grup['ci95'] is None:
                    grup['ci95'] = ga
            elif rol == 'p':
                grup['p'] = _p_hucre(hucre)
            elif rol == 'ci95':
                grup['ci95'] = _bosluk(re.sub(r'^[\[(]\s*|\s*[\])]$', '', hucre))
            elif rol == 'ci_alt':
                grup['_alt'] = hucre
            elif rol == 'ci_ust' and grup.get('_alt'):
                grup['ci95'] = f"{grup.pop('_alt')}-{hucre}"
            elif rol in ('B', 'SE', 'SD'):
                grup[rol] = hucre
    out = []
    for g in gruplar:
        g.pop('_alt', None)
        g.pop('analiz_kaynak', None)
        b, se, sd = g.pop('B', None), g.pop('SE', None), g.pop('SD', None)
        ek = [f'{ad} {v}' for ad, v in (('SE', se), ('SD', sd)) if v]
        if g['etki'] in TANISAL or g['etki'] == 'CUTOFF':
            out.append({**g, 'ek': [], 'etken': etken, 'satir': ham, 'tablo': baslik})
            continue
        if g['deger'] is None and g['p'] is None and b is None:
            continue
        # SE regresyon tablosunda B'nin standart hatasıdır (B, SE, Wald, p, Exp(B)); B yoksa etki değerine aittir.
        if g['deger'] is not None or g['p'] is not None and b is None:
            out.append({**g, 'ek': [] if b is not None else ek, 'olcu': None, 'etken': etken, 'satir': ham,
                        'tablo': baslik})
        if b is not None:
            out.append({'etki': 'B', 'deger': b, 'ci95': None, 'p': g['p'], 'ek': ek, 'analiz': g['analiz'],
                        'olcu': OLCU_ADI['B'], 'etken': etken, 'satir': ham, 'tablo': baslik})
    return out


_HARF = re.compile(r'\(\s*([A-Z])\s*\)\s*$')
_IKILI_P = re.compile(r'^P\s*\(\s*([A-Z])\s*[-–]\s*([A-Z])\s*\)\s*(?P<op>[=<>≤≥])\s*(?P<p>\d*\.\d+)$', re.I)
_SE_HUCRE = re.compile(rf'^(?P<d>{SAYI})\s*\(\s*(?P<se>{SAYI})\s*\)$')
_PM_HUCRE = re.compile(rf'^(?P<d>{SAYI})\s*±\s*(?P<se>{SAYI})$')


def _devrik_kayitlar(veri, etiketler, baslik):
    """Satır etiketi ölçü (Sensitivity, AUC, Odds Ratio, Cut off …), sütunlar test olan tablo: hücre başına kayıt.
    Etiketi 'P' olan satır hemen üstündeki ölçü satırının aynı sütundaki kaydına p olarak bağlanır. Sütun başlığı
    '( A )' biçiminde harf taşıyorsa 'P (A-B)=…' hücresi iki sütun arasındaki karşılaştırmanın p'sidir."""
    testler, harfler = {}, {}
    for j, (tam, _, son) in enumerate(etiketler):
        m = _HARF.search(son or '')
        testler[j] = _HARF.sub('', tam).strip() if m else tam
        if m:
            harfler[m.group(1).upper()] = testler[j]
    out, onceki = [], {}
    for ham, cells in veri:
        etiket = temiz(cells[0]) if cells else ''
        if not etiket:
            etiket = _satir_etiketi(cells) or ''
        rol, kod = _rol(etiket)
        m_ek = re.search(r'\b(S\.?E\.?M?|S\.?D)\b', etiket, re.I)
        ek_ad = ('SD' if 'D' in m_ek.group(1).upper() else 'SE') if m_ek else None
        bu_satir = {}
        for j in range(1, len(cells)):
            hucre = temiz(cells[j])
            test = testler.get(j, '')
            if not test or _BOS.match(hucre) or hucre == etiket:
                continue
            if rol == 'p':
                if j in onceki and onceki[j]['p'] is None and _p_hucre(hucre):
                    onceki[j]['p'] = _p_hucre(hucre)
                    onceki[j]['satir'] = f"{onceki[j]['satir']}\n{ham}"   # kanıt: ölçü satırı + bağlı P satırı
                continue
            ikili = _IKILI_P.match(hucre)
            if ikili and ikili.group(1).upper() in harfler and ikili.group(2).upper() in harfler:
                out.append({'etki': None, 'deger': None, 'ci95': None, 'p': p_degeri(ikili['op'], ikili['p']),
                            'ek': [], 'analiz': None, 'olcu': etiket, 'etken': harfler[ikili.group(1).upper()],
                            'karsilastirma': harfler[ikili.group(2).upper()], 'satir': ham, 'tablo': baslik})
                continue
            if not (rol in TANISAL or rol in ('etki', 'CUTOFF')) or not _SAYISAL.match(hucre):
                continue
            etki = kod if rol == 'etki' else rol
            deger, ci95 = _ga_ayir(hucre) if rol == 'etki' else (hucre, None)
            olcu = OLCU_ADI.get(rol, _ETIKET_EKI.sub('', etiket).rstrip('. ') if rol == 'etki' else rol)
            ek = []
            if ek_ad:                                    # 'AUC±SE.' / 'Odds Ratio (SE.)': değer ve ek istatistik ayrı
                se = _SE_HUCRE.match(hucre) or _PM_HUCRE.match(hucre)
                if se:
                    deger, ek = se['d'], [f"{ek_ad} {se['se']}"]
            kayit = {'etki': etki, 'deger': deger, 'ci95': ci95, 'p': None, 'ek': ek, 'analiz': None, 'olcu': olcu,
                     'etken': test, 'satir': ham, 'tablo': baslik}
            out.append(kayit)
            bu_satir[j] = kayit
        if rol != 'p':
            onceki = bu_satir
    return out


def _nitel_kayitlar(veri, etiketler, baslik):
    out = []
    for ham, cells in veri:
        etken = _satir_etiketi(cells[:1])
        if not etken:
            continue
        for j in range(1, len(cells)):
            hucre = temiz(cells[j])
            olcu = etiketler[j][2] if j < len(etiketler) else ''
            if olcu and _NITEL.match(hucre):
                out.append({'etki': 'NITEL', 'deger': hucre, 'ci95': None, 'p': None, 'ek': [], 'analiz': None,
                            'olcu': olcu, 'etken': etken, 'satir': ham, 'tablo': baslik})
    return out


# ---------------------------------------------------------------------------
# Yön
# ---------------------------------------------------------------------------

_ANLAMSIZ = re.compile(
    r'\b(?:no(?:t|n)?[- ](?:statistically[- ])?significant(?:ly)?|did\s+not\s+(?:significantly\s+)?'
    r'(?:differ|reduce|increase|improve|change|lower|affect)|(?:was|were|is|are)\s+not\s+(?:significantly\s+)?'
    r'(?:associated|different|related|correlated)|no\s+(?:statistically\s+)?significant\s+(?:difference|association|'
    r'effect|change|correlation)|no\s+(?:difference|association)|not\s+statistically\s+significant|'
    r'(?:was|were|is|are|remained)\s+(?:comparable|similar)\b(?!\s+to\b)|'
    r'comparable\s+(?:between|across|in\s+both)|similar\s+(?:between|across|in\s+both)|did\s+not\s+differ)\b', re.I)
_AZALIS = re.compile(r'\b(?:reduc\w*|decreas\w*|lower(?:ed|ing|s)?|declin\w*|prevent\w*|fewer|less\s+likely)\b', re.I)
_ARTIS = re.compile(r'\b(?:increas\w*|higher|elevat\w*|greater|more\s+likely|rais\w*|excess)\b', re.I)
_IYILESME = re.compile(r'\b(?:improv\w*|benefi\w*|protect\w*)\b', re.I)
_KOTULESME = re.compile(r'\b(?:worsen\w*|harm\w*|deteriorat\w*)\b', re.I)
_OLUMSUZ_SONUC = re.compile(r'\b(?:mortality|death\w*|died|die|risk(?!\s+(?:factors?|scores?|stratification))|events?|'
                            r'stroke|bleeding|recurrence|hospitali[sz]ation|complications?|symptoms?|burden|'
                            r'infarction|readmission\w*|morbidity|adverse|progression)\b', re.I)
_OLUMLU_SONUC = re.compile(r'\b(?:survival|sinus\s+rhythm|quality\s+of\s+life|success\w*|recovery|ROSC|'
                           r'return\s+of\s+spontaneous\s+circulation|function)\b', re.I)
# Varsayım / amaç / olasılık bildiren ifade bir sonuç değildir: yarar / zarar yorumu yapılmaz.
_VARSAYIM = re.compile(r'\b(?:may|might|could|would|aim(?:ed|s)?\s+to|whether|hypothes\w+|expected\s+to|'
                       r'potential(?:ly)?|propos\w+|to\s+(?:evaluate|assess|investigate|determine))\b', re.I)


def yon_belirle(metin):
    """Hasta açısından klinik yarar / zarar: 'olumlu' (yarar: kötü sonucu azaltır ya da iyi sonucu artırır),
    'olumsuz' (zarar: kötü sonucu artırır ya da iyi sonucu azaltır), 'nötr / anlamsız' (açıkça anlamlı fark / ilişki
    yok) ya da None. Yalnız metindeki açık ifadeden; varsayım / amaç cümlesi, sonucun niteliği belirsiz ya da çelişen
    ipucu -> None. Sayısal değerden (OR > 1, GA 1'i içeriyor …) yön çıkarılmaz."""
    metin = metin or ''
    if _ANLAMSIZ.search(metin):
        return 'nötr / anlamsız'
    if _NITEL.match(metin.strip()) or _VARSAYIM.search(metin):
        return None
    adaylar = set()
    olumsuz_sonuc, olumlu_sonuc = bool(_OLUMSUZ_SONUC.search(metin)), bool(_OLUMLU_SONUC.search(metin))
    if _IYILESME.search(metin):
        adaylar.add('olumlu')
    if _KOTULESME.search(metin):
        adaylar.add('olumsuz')
    if olumsuz_sonuc != olumlu_sonuc:                    # sonucun niteliği tek ve açık olmalı
        if _AZALIS.search(metin):
            adaylar.add('olumlu' if olumsuz_sonuc else 'olumsuz')
        if _ARTIS.search(metin):
            adaylar.add('olumsuz' if olumsuz_sonuc else 'olumlu')
    return adaylar.pop() if len(adaylar) == 1 else None


def nitel_yon(deger, olcu):
    """Niteliksel tablo hücresi (Decreased / Increased …) + sonuç ölçütü başlığı -> yön (açık değilse None)."""
    return yon_belirle(f'{deger} {olcu}') if deger and olcu else None
