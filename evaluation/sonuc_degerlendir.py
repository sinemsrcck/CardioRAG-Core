"""Otomatik klinik sonuç çıkarımının (src.sonuc_cikarim) referans kümeye göre değerlendirilmesi.

Referans: insan incelemeli manuel Clinical Outcomes kayıtları (kardiyo_clinical_data.clinical_outcomes; 478 satır),
YALNIZ bu modülde ve salt okunur kullanılır. Üretim kodu (src/) bu modülü ya da referans dosyasını içe aktarmaz;
referans hiçbir istem, önbellek, retrieval indeksi ya da SQL aktarımına girmez (tests/test_sonuc_degerlendir.py denetler).

Ölçütler:
  kapsama            : eşleşen referans / referans (tümü; istatistikli; tablo; metin)
  alan_dogrulugu     : istatistikli eşleşmelerde etki_turu / deger / ci95 / p / analiz doğru oranı
  null_orani         : otomatik kayıtlarda alan başına NULL oranı
  mukerrer           : aynı tekil anahtarı taşıyan fazladan otomatik kayıt sayısı
  kanit_dogrulugu    : kanıtı PDF sayfasında birebir bulunan otomatik kayıt oranı (sayfalar verilirse)
  sure / api         : manifestlerden toplam süre ve API çağrısı
  kaynak             : kayıtların ve eşleşmelerin kaynağa göre dağılımı (llm+ayristirici / llm / ayristirici / …)
Parser-only (mod 'ayristirici') ve RAG (mod 'rag') çıktıları AYRI değerlendirilir; kök verilirse her mod klasörü ayrı
rapor bölümü olur.

    python -m evaluation.sonuc_degerlendir --referans <kardiyo_clinical_data.sql> --kayitlar data/sonuc_cikarim
"""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from src import sonuc_istatistik as I
from src.sonuc_cikarim import (_karsilastir, _sayi_anahtari, etki_etiketi_destekli, kanitta, kaynakta,
                               tekil_anahtar)

REFERANS_SUTUNLARI = ('finding', 'statistical_result', 'clinical_context', 'evidence', 'source', 'page')
ALANLAR = ('etki_turu', 'deger', 'ci95', 'p', 'yon', 'olcut')


def _tuple_ayristir(govde):
    satirlar, cur, buf, i, tirnak = [], [], '', 0, False
    while i < len(govde):
        c = govde[i]
        if tirnak:
            if c == '\\':
                buf += govde[i + 1]
                i += 2
                continue
            if c == "'":
                tirnak = False
            else:
                buf += c
        elif c == "'":
            tirnak = True
        elif c == ',':
            cur.append(buf)
            buf = ''
        elif c == ')' and govde[i:i + 3] == '),(':
            cur.append(buf)
            satirlar.append(cur)
            cur, buf = [], ''
            i += 3
            continue
        else:
            buf += c
        i += 1
    cur.append(buf)
    satirlar.append(cur)
    return satirlar


def referans_oku(yol):
    """mysqldump (INSERT INTO `clinical_outcomes` VALUES …) ya da JSON listesi -> referans satırları."""
    yol = Path(yol)
    metin = yol.read_text(encoding='utf-8', errors='replace')
    if yol.suffix == '.json':
        return json.loads(metin)
    m = re.search(r"INSERT INTO `clinical_outcomes` VALUES \((.*?)\);\n", metin, re.S)
    if not m:
        raise ValueError('clinical_outcomes INSERT bulunamadı')
    out = []
    for r in _tuple_ayristir(m.group(1)):
        d = dict(zip(REFERANS_SUTUNLARI, [None if v == 'NULL' else v for v in r]))
        out.append(d)
    return out


def beklenen(ref):
    """Referansın statistical_result'ından beklenen alanlar (aynı ayrıştırıcıyla; yoksa ilk değer)."""
    s = ref.get('statistical_result')
    if not s:
        return None
    ogeler = I.ayristir_metin(s)
    analiz = I._analiz(s)
    if ogeler and ogeler[0].get('etki'):
        # 'B 7.912, OR 2,735.621' -> etki ölçüsü OR; B ayrı kayıt olarak beklenir
        o = next((x for x in ogeler if x['etki'] not in (None, 'B')), ogeler[0])
        return {'etki_turu': I.ETKI_SEMA.get(o['etki']), 'deger': o['deger'], 'ci95': o['ci95'],
                'p': o['p'] or _p(s), 'analiz': o['analiz'] or analiz}
    sayi = re.match(r'^\s*([^,]+?)(?:,|$)', s)
    d = sayi.group(1).strip() if sayi else None
    if d and re.match(r'^p\s*[=<>]', d, re.I):
        d = None
    return {'etki_turu': None, 'deger': d, 'ci95': None, 'p': _p(s), 'analiz': analiz}


def alan_dogru(alan, beklenen_deger, k):
    """Alan eşitliği. deger için: referans '0.755 ± 0.072' gibi değer ile ek istatistiği tek metinde tutabilir; otomatik
    kayıt bunları deger + ek_istatistik olarak ayırır. Ana sayı eşit ve referanstaki tüm sayılar kayıtta (deger + ek)
    varsa doğru sayılır; herhangi bir sayı farklıysa yanlış."""
    if _sayi_anahtari(beklenen_deger) == _sayi_anahtari(k.get(alan)):
        return True
    if alan != 'deger' or not k.get('deger'):
        return False
    sayilar = lambda t: re.findall(r'\d+(?:[.,]\d+)*', _sayi_anahtari(t))
    ref, oto = sayilar(beklenen_deger), sayilar(' '.join([k['deger'], *(k.get('ek_istatistik') or [])]))
    return bool(ref) and ref[0] == (sayilar(k['deger']) or [None])[0] and set(ref) <= set(oto)


def _p(s):
    m = re.search(r'\bp\s*([=<>≤≥])\s*(\d*\.\d+)', s or '', re.I)
    return I.p_degeri(m.group(1), m.group(2)) if m else None


def _kelimeler(s):
    return {w for w in re.findall(r'[a-z0-9%]+', _karsilastir(s)) if len(w) > 1}


def _kayit_metni(k):
    """Eşleştirme için kaydın İngilizce adları (olcut Türkçe olabilir; kaynak dilindeki bileşenler kullanılır)."""
    return ' '.join(str(k.get(a) or '') for a in ('etken', 'olcut_en', 'olcu', 'olcut_en_birlesik', 'olcut'))


BAGLAM_REF = {'literature': 'literatür', 'study finding': 'çalışma bulgusu', 'recommendation': 'öneri / kılavuz'}


def _ad_kelimeleri(k):
    return _kelimeler(' '.join(str(k.get(a) or '') for a in ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma')))


def icerik_orani(finding, k):
    """Kaydın klinik adlarındaki (etken, ölçüt, grup, karşılaştırma) sözcüklerin referans bulgusunda geçme oranı."""
    w = _ad_kelimeleri(k)
    return len(w & _kelimeler(finding)) / len(w) if w else 0.0


def kanittan_beklenen(ref):
    """Metin referansı: kanıt cümlesinde TEK, belirsizliksiz istatistik varsa onun alanları (aynı ayrıştırıcı)."""
    ogeler = [o for o in I.ayristir_metin(re.sub(r'\[s\.\d+\]', ' ', ref.get('evidence') or ''))
              if o.get('deger') or o.get('p')]
    if len(ogeler) != 1:
        return None
    o = ogeler[0]
    return {a: v for a, v in (('deger', o['deger']), ('ci95', o['ci95']), ('p', o['p'])) if v}


def metin_alan_dogrulugu(eslesmeler):
    """Eşleşen metin referanslarında: baglam (clinical_context), içerik (bulgu ile klinik adlar, oran >= 0.5) ve
    kanıtta tek istatistik varsa deger / ci95 / p."""
    dogru, toplam = Counter(), Counter()
    for r, _, k in eslesmeler:
        if k is None or _tablo_ref(r):
            continue
        if r.get('clinical_context') in BAGLAM_REF:
            toplam['baglam'] += 1
            dogru['baglam'] += k.get('baglam') == BAGLAM_REF[r['clinical_context']]
        toplam['icerik'] += 1
        dogru['icerik'] += icerik_orani(r['finding'], k) >= 0.5
        for a, v in (kanittan_beklenen(r) or {}).items():
            toplam[a] += 1
            dogru[a] += (I.p_kaynakta(k.get(a), v) if a == 'p' and k.get(a) else alan_dogru(a, v, k))
    return {a: {'dogru': dogru[a], 'toplam': toplam[a], 'oran': round(dogru[a] / toplam[a], 4)} for a in toplam}


_ATIF_IZI = re.compile(r'<sup>|\[\d+(?:[,–-]\d+)*\]|_\(\d+\)_|\bet al\b|\btrials?\b|\bstud(?:y|ies) (?:by|of)\b|'
                       r'\bhas been (?:shown|reported)|\bprevious(?:ly)?\b|\bmeta-analys', re.I)
_KENDI_IZI = re.compile(r'\b(?:our|this|the present|the current) (?:study|cohort|analysis|results?|data)\b|\bwe (?:found|'
                        r'observed|showed|identified)\b|\bin (?:our|this) (?:study|cohort)\b', re.I)


def otomatik_denetim(k, sayfa_metni):
    """Referanstan bağımsız kanıt + klinik anlam denetimi: {denetim: True/False/None(uygulanamaz)}. Kanıtın PDF'de
    bulunması tek başına doğruluk sayılmaz; değerler, adlar, etki etiketi, yön ve bağlam ayrıca denetlenir."""
    kanit = k.get('kanit_cumle') or ''
    tablo = k.get('kanit_turu') == 'tablo'
    d = {'kanit_pdfde': kaynakta(kanit, sayfa_metni)}
    d['degerler_kanitta'] = all(kanitta(k[a], kanit) for a in ('deger', 'ci95') if k.get(a)) and I.p_kaynakta(
        k.get('p'), kanit)
    d['etken_kaynakta'] = kaynakta(k['etken'], sayfa_metni if tablo else kanit) if k.get('etken') else None
    olcu = k.get('olcut_en') or k.get('olcu')
    d['olcut_kaynakta'] = kaynakta(olcu, sayfa_metni) if olcu else None
    from src.sonuc_istatistik import ETKI_SEMA
    kod = k.get('etki_kodu') if k.get('etki_kodu') in ETKI_SEMA else None
    d['etki_etiketi'] = etki_etiketi_destekli(kod, kanit, sayfa_metni, k.get('kanit_turu')) if kod else None
    if k.get('yon') and not tablo:
        yeniden = I.yon_belirle(kanit)
        d['yon_tutarli'] = None if yeniden is None else (yeniden == k['yon'] or k['yon'] == 'nötr / anlamsız'
                                                          or yeniden == 'nötr / anlamsız')
    else:
        d['yon_tutarli'] = None
    if not tablo and k.get('baglam') in ('çalışma bulgusu', 'literatür'):
        atif, kendi = bool(_ATIF_IZI.search(kanit)), bool(_KENDI_IZI.search(kanit))
        d['baglam_tutarli'] = (None if atif == kendi else
                               (k['baglam'] == 'literatür') if atif else (k['baglam'] == 'çalışma bulgusu'))
    else:
        d['baglam_tutarli'] = None
    return d


def denetim_ozeti(kayitlar, sayfalar):
    """Kayıt listesi için denetim geçme oranları ve bütün uygulanabilir denetimlerden geçen kayıt oranı."""
    gecen, uyg, tam = Counter(), Counter(), 0
    ornek = []
    for k in kayitlar:
        d = otomatik_denetim(k, (sayfalar or {}).get(k['document_id'], {}).get(k['sayfa'], ''))
        for a, v in d.items():
            if v is not None:
                uyg[a] += 1
                gecen[a] += bool(v)
        if all(v is not False for v in d.values()):
            tam += 1
        elif len(ornek) < 15:
            ornek.append({'kanit': k['kanit_cumle'][:140], 'etken': k.get('etken'), 'olcut_en': k.get('olcut_en'),
                          'baglam': k.get('baglam'), 'yon': k.get('yon'),
                          'kalan': [a for a, v in d.items() if v is False]})
    return {'kayit': len(kayitlar), 'tum_denetimlerden_gecen': tam,
            'oran': round(tam / len(kayitlar), 4) if kayitlar else None,
            'denetim': {a: {'gecen': gecen[a], 'uygulanan': uyg[a], 'oran': round(gecen[a] / uyg[a], 4)} for a in uyg},
            'kalan_ornek': ornek}


def kaynak_belge_eslesmesi(referans, sayfalar):
    """Referans 'source' başlığı -> document_id: metin kanıtlarının hangi belgenin sayfalarında geçtiğine göre çoğunluk."""
    oy = defaultdict(Counter)
    for r in referans:
        ev = r.get('evidence') or ''
        if re.match(r'^Table\b', ev, re.I):
            continue
        parca = re.sub(r'\[s\.\d+\]', '', ev).strip()[:120]
        for belge, pages in sayfalar.items():
            if any(kaynakta(parca, t) for t in pages.values()):
                oy[r['source']][belge] += 1
    return {s: c.most_common(1)[0][0] for s, c in oy.items() if c}


def _tablo_ref(r):
    return bool(re.match(r'^Table\b', r.get('evidence') or '', re.I))


def nitel_beklenen(b):
    """Referans istatistiği niteliksel tek sözcük mü (Decreased / Increased / Improved …)."""
    return bool(b and b.get('deger') and not b.get('etki_turu') and I._NITEL.match(b['deger'].strip()))


def eslestir(referans, kayitlar, kaynak_belge):
    """Her referans için en iyi otomatik kayıt (ya da None)."""
    belgeye_gore = defaultdict(list)
    for k in kayitlar:
        belgeye_gore[k['document_id']].append(k)
    sonuc = []
    for r in referans:
        adaylar = belgeye_gore.get(kaynak_belge.get(r['source']), [])
        b = beklenen(r)
        if _tablo_ref(r):
            etiket = _kelimeler(r['finding'])
            uygun = [k for k in adaylar if k['kanit_turu'] == 'tablo'
                     and etiket & _kelimeler(_kayit_metni(k))]
        else:
            ev = _karsilastir(re.sub(r'\[s\.\d+\]', ' ', r.get('evidence') or ''))
            uygun = [k for k in adaylar if ev[:80] and (ev[:80] in _karsilastir(k['kanit_cumle'])
                                                        or _karsilastir(k['kanit_cumle'])[:80] in ev)]
        secilen = None
        if uygun and nitel_beklenen(b):
            # Niteliksel tablo hücresi (Decreased / Increased …): kayıtta deger NULL (karar), eşleşme etki türü +
            # hücrenin sütun ölçütü + hücreden türeyen yön ile.
            aday = [k for k in uygun if k.get('etki_turu') == 'sayısal değer yok'
                    and k.get('yon') == I.nitel_yon(b['deger'], k.get('olcu'))
                    and _kelimeler(r['finding']) & _kelimeler(k.get('olcu') or k.get('olcut_en') or '')]
            secilen = max(aday, key=lambda k: len(_kelimeler(r['finding']) & _kelimeler(_kayit_metni(k))), default=None)
        elif uygun and b:
            puanli = sorted(uygun, key=lambda k: (
                -sum(bool(b.get(a)) and _sayi_anahtari(b[a]) == _sayi_anahtari(k.get(a)) for a in ('deger', 'ci95', 'p')),
                -len(_kelimeler(r['finding']) & _kelimeler(_kayit_metni(k)))))
            secilen = puanli[0]
            if _tablo_ref(r) and not any(b.get(a) and _sayi_anahtari(b[a]) == _sayi_anahtari(secilen.get(a))
                                         for a in ('deger', 'p')):
                secilen = None                            # tablo satırı bulundu ama istatistik uyuşmuyor
        elif uygun:
            # Metin referansında istatistik alanı yok: aynı cümledeki kayıtlardan bulguyla içerik örtüşmesi en yüksek olan.
            # Eşit içerikte, kanıttaki tek istatistikle uyuşan kayıt öne alınır (aynı cümlenin niteliksel kopyası değil).
            bk = kanittan_beklenen(r) or {}
            secilen = max(uygun, key=lambda k: (round(icerik_orani(r['finding'], k), 1),
                                                sum(alan_dogru(a, v, k) for a, v in bk.items() if k.get(a))))
        sonuc.append((r, b, secilen))
    return sonuc


def degerlendir(referans, kayitlar, *, sayfalar=None, manifestler=(), kaynak_belge=None):
    kaynak_belge = kaynak_belge or (kaynak_belge_eslesmesi(referans, sayfalar) if sayfalar else {})
    eslesmeler = eslestir(referans, kayitlar, kaynak_belge)

    def oran(a, b):
        return round(a / b, 4) if b else None

    gruplar = {'tumu': lambda r, b: True, 'istatistikli': lambda r, b: b is not None,
               'tablo': lambda r, b: _tablo_ref(r), 'metin': lambda r, b: not _tablo_ref(r)}
    kapsama = {}
    for ad, kosul in gruplar.items():
        alt = [(r, b, k) for r, b, k in eslesmeler if kosul(r, b)]
        kapsama[ad] = {'referans': len(alt), 'eslesen': sum(k is not None for _, _, k in alt),
                       'oran': oran(sum(k is not None for _, _, k in alt), len(alt))}
    dogru, toplam = Counter(), Counter()
    for r, b, k in eslesmeler:
        if not b or k is None:
            continue
        if nitel_beklenen(b):
            for a, ok in (('etki_turu', k.get('etki_turu') == 'sayısal değer yok'),
                          ('yon', k.get('yon') == I.nitel_yon(b['deger'], k.get('olcu')))):
                toplam[a] += 1
                dogru[a] += ok
            continue
        for a in ('etki_turu', 'deger', 'ci95', 'p', 'analiz'):
            if b.get(a):
                toplam[a] += 1
                dogru[a] += alan_dogru(a, b[a], k)
    anahtarlar = Counter(tekil_anahtar(k) for k in kayitlar)
    kanit = None
    if sayfalar:
        bulunan = sum(kaynakta(k['kanit_cumle'], sayfalar.get(k['document_id'], {}).get(k['sayfa'], ''))
                      for k in kayitlar)
        kanit = oran(bulunan, len(kayitlar))
    eksik_ornek = [{'finding': r['finding'][:120], 'statistical_result': r.get('statistical_result'),
                    'evidence': (r.get('evidence') or '')[:120], 'source': r['source'][:60]}
                   for r, b, k in eslesmeler if k is None and b][:25]
    return {
        'referans': len(referans), 'otomatik_kayit': len(kayitlar),
        'kapsama': kapsama,
        'alan_dogrulugu': {a: {'dogru': dogru[a], 'toplam': toplam[a], 'oran': oran(dogru[a], toplam[a])}
                           for a in toplam},
        'null_orani': {a: oran(sum(k.get(a) in (None, '') for k in kayitlar), len(kayitlar)) for a in ALANLAR},
        'mukerrer': sum(v - 1 for v in anahtarlar.values() if v > 1),
        'kanit_dogrulugu': kanit,
        'sure_sn': round(sum(m.get('sure_sn') or 0 for m in manifestler), 3),
        'api_cagrisi': sum(m.get('api_cagrisi') or 0 for m in manifestler),
        'metin_alan_dogrulugu': metin_alan_dogrulugu(eslesmeler),
        'eslesmeyen_kayit_denetimi': denetim_ozeti(
            [k for k in kayitlar if id(k) not in {id(x) for _, _, x in eslesmeler if x is not None}], sayfalar),
        'kaynak': {'kayit': dict(Counter(k.get('kaynak') for k in kayitlar)),
                   'eslesen_referans': dict(Counter(k.get('kaynak') for _, _, k in eslesmeler if k is not None))},
        'eslesmeyen_istatistikli_ornek': eksik_ornek,
        'kaynak_belge': kaynak_belge,
    }


MODLAR = ('ayristirici', 'rag')


def mod_kayitlari(klasor):
    """Bir mod klasöründen (…/rag ya da …/ayristirici) kayıtlar ve manifestler."""
    from src.sonuc_aktarim import kayitlari_oku
    klasor = Path(klasor)
    return kayitlari_oku(klasor), [json.loads(p.read_text(encoding='utf-8')) for p in klasor.glob('*/manifest.json')]


def modlari_degerlendir(referans, kok, *, sayfalar=None):
    """Kök altındaki her mod klasörü ayrı değerlendirilir (parser-only ve RAG karışmaz). Kök bir mod klasörü ya da
    kayitlar.json ise tek rapor döner."""
    kok = Path(kok)
    modlar = [m for m in MODLAR if (kok / m).is_dir()] if kok.is_dir() else []
    if not modlar:
        kayitlar, manifestler = mod_kayitlari(kok) if kok.is_dir() else (
            json.loads(kok.read_text(encoding='utf-8')), [])
        return degerlendir(referans, kayitlar, sayfalar=sayfalar, manifestler=manifestler)
    kaynak_belge = kaynak_belge_eslesmesi(referans, sayfalar) if sayfalar else None
    out = {}
    for m in modlar:
        kayitlar, manifestler = mod_kayitlari(kok / m)
        out[m] = degerlendir(referans, kayitlar, sayfalar=sayfalar, manifestler=manifestler, kaynak_belge=kaynak_belge)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--referans', required=True)
    ap.add_argument('--kayitlar', default='data/sonuc_cikarim')
    ap.add_argument('--sayfalar', help='belge sayfa JSON klasörü ({document_id, pages}); kanıt doğruluğu için')
    ap.add_argument('--cikti')
    args = ap.parse_args(argv)
    sayfalar = None
    if args.sayfalar:
        sayfalar = {}
        for f in Path(args.sayfalar).glob('*.json'):
            d = json.loads(f.read_text(encoding='utf-8'))
            sayfalar[d['document_id']] = {int(k): v for k, v in d['pages'].items()}
    rapor = modlari_degerlendir(referans_oku(args.referans), args.kayitlar, sayfalar=sayfalar)
    metin = json.dumps(rapor, ensure_ascii=False, indent=1)
    if args.cikti:
        Path(args.cikti).write_text(metin, encoding='utf-8')
    print(metin)
    return rapor


if __name__ == '__main__':
    main()
