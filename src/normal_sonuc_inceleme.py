"""Zehra'nın kaynakla doğrulanan sonuç bağlantılarını sabit aktarım tabanına uygular."""
import argparse
import copy
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from src import normal_iliski as R, normal_sema as S, normal_sozluk as Z
from src.rag_aktarim import source_check


_YUZEY_KANITI = {
    'Ablation': (27, 'Randomized Clinical Trials of Catheter Ablation for Atrial Fibrillation'),
    'SPECT': (3, 'SPECT, single-photon-emission computed tomography'),
    'CACS': (3, 'CACS, coronary artery calcium score'),
    'ICA': (5, 'ICA, invasive coronary angiography'),
}
_ARALIKLAR = ('Delta HS Trop I 1h-0h %', 'Delta HS Trop I 3h-0h %', 'Delta HS Trop I 3h-1h %')
_ESIK_OLCULERI = {
    'Sensitivity': 'Sensitivity',
    'Specificity': 'Specificity',
    'Accuracyrate': r'Accuracy\s+rate',
    'Odds Ratio (SE.)': r'Odds Ratio\s*\(SE\.\)',
}


def _duz(metin):
    return ' '.join(unicodedata.normalize('NFKC', metin).split())


def troponin_denetle(c, hedef, sayfa):
    """PDF Tablo II'de sütun, kesim noktası, satır ve değerin birlikte doğrulanması."""
    pdf = _duz(sayfa)
    _, _, kalan = pdf.partition('Table II:')
    tablo, _, _ = kalan.partition('Table III:')
    tablo = tablo.strip()
    if not tablo or not all(x in tablo for x in _ARALIKLAR):
        raise R.IliskiHatasi('PDF Tablo II ve üç zaman sütunu bulunamadı')
    header = r'\s+'.join(re.escape(s) for s in _ARALIKLAR)
    esit = re.search(header + r'\s+\(\s*A\s*\)\s+\(\s*B\s*\)\s+\(\s*C\s*\)\s+Cut\s*off\s+'
                     r'(>\d+\.\d+)\s+(>\d+\.\d+)\s+(>\d+\.\d+)', tablo)
    notlar = R._note(c)
    sutun = c.get('mudahale_en')
    if (not esit or notlar.get('tablo_no') != 2 or sutun not in _ARALIKLAR
            or notlar.get('degisken') != c['klinik_bilgi_en']):
        raise R.IliskiHatasi('troponin sütunu veya tablo satırı kaynakla uyuşmuyor')
    index = _ARALIKLAR.index(sutun)
    if not hedef.endswith(esit[index + 1] + '%'):
        raise R.IliskiHatasi('önerilen tanı eşiği PDF sütunuyla uyuşmuyor')
    olcu = c['klinik_bilgi_en']
    ara = {'sutun': sutun, 'esik': esit[index + 1] + '%', 'pdf_tablo': tablo}
    if olcu == 'AUC±SE.':
        auc = re.search(r'AUC±SE\.\s+' + r'\s+'.join([r'(\d+\.\d+\s*±\s*\d+\.\d+)'] * 3), tablo)
        if not auc or auc[index + 1].split()[0] != c.get('deger'):
            raise R.IliskiHatasi('AUC değeri PDF sütunuyla uyuşmuyor')
        return False, 'ROC AUC bütün eşikler üzerinden hesaplanır; tek kesim noktasına bağlanamaz.', ara
    if olcu == 'Pairwise comparation for AUC':
        pairs = dict(re.findall(r'P\s*\(([ABC]-[ABC])\)\s*=\s*(\d+\.\d+)', tablo))
        pair = notlar.get('karsilastirma')
        if (pair not in pairs or pairs[pair] != c.get('p')
                or notlar.get('karsilastirilan_sutunlar') != [_ARALIKLAR['ABC'.index(x)] for x in pair.split('-')]):
            raise R.IliskiHatasi('ikili AUC karşılaştırması PDF ile uyuşmuyor')
        ara['karsilastirma'] = pair
        return False, 'P değeri iki zaman aralığının ROC AUC değerlerini karşılaştırır; tek eşik performansı değildir.', ara
    if (olcu not in _ESIK_OLCULERI or notlar.get('sutun') != sutun
            or notlar.get('ust_baslik') != sutun):
        raise R.IliskiHatasi('ölçütün eşik ve sütun bağı doğrulanamadı')
    hucre = r'(\d+\.\d+\s*\(\d+\.\d+\))' if olcu.startswith('Odds Ratio') else r'(\d+\.\d+%)'
    row = re.search(_ESIK_OLCULERI[olcu] + r'\s+' + r'\s+'.join([hucre] * 3), tablo)
    aday_hucreleri = c['kanit_cumle'].strip('|').split('|')
    if (not row or len(aday_hucreleri) != 4 or _duz(aday_hucreleri[index + 1]) != _duz(row[index + 1])
            or row[index + 1].split()[0] != c.get('deger')):
        raise R.IliskiHatasi('ölçüt hücresi PDF sütunuyla uyuşmuyor')
    return True, 'Tablo II kesim noktası ve eşikteki ölçüt aynı PDF sütununda doğrulandı.', ara


def uygula(onceki, sozluk, kayit, kume, makaleler, sayfalar, ham_sayfalar, inceleme, korunan):
    if inceleme.get('bicim') != 'zehra-inceleme-28-v1':
        raise R.IliskiHatasi('Zehra karar dosyası biçimi geçersiz')
    out, kayit = copy.deepcopy((onceki, kayit))
    adaylar = {a['satir_hash']: a for a in kume}
    icd = S.referans_icd10()
    if S.sozluk_dogrula(sozluk, icd, set(adaylar)) or Z.kayit_denetle(kayit, icd):
        raise R.IliskiHatasi('sözlük veya kayıt defteri doğrulanamadı')
    by_pk = {(r['makale_id'], r['satir_no']): r for r in out['satirlar']['sonuc']}
    kaynaklar = {}
    for e in out['eslesme']:
        if e['tablo'] == 'sonuc':
            kaynaklar.setdefault(e['satir_hash'], []).append(e)
    korunacak = {(e['satir_hash'], e['alan']) for e in korunan['kayitlar'] if e['tablo'] == 'sonuc'}
    for h, alan in korunacak:
        if any(by_pk[e['makale_id'], e['satir_no']][alan] is not None for e in kaynaklar[h]):
            raise R.IliskiHatasi('önceki manuel NULL kararı tabanda korunmamış')
    rapor, gorulen = [], set()
    for k in inceleme['adaylar']:
        h, tur, vid = k['satir_hash'], k['tur'], k['id']
        alan = S.SOZLUK_TABLOLARI[tur]
        a = adaylar[h]
        c, doc = a['aday'], a['document_id']
        if h in gorulen or len(kaynaklar.get(h, ())) != 1 or tur not in Z.TERIM_TURLERI:
            raise R.IliskiHatasi(f'{h}: tekil sonuç eşleşmesi yok')
        gorulen.add(h)
        e, = kaynaklar[h]
        row = by_pk[e['makale_id'], e['satir_no']]
        hedef, = [x for x in sozluk[tur] if x[alan] == vid]
        defter, = [x for x in kayit[tur]['varliklar'] if x['id'] == vid]
        if (makaleler.get(doc) != k['makale_id'] or k['makale_id'] != row['makale_id']
                or R._kanit_sayfa(c) != k['kanit_sayfa'] or row['kanit_sayfa'] != k['kanit_sayfa']
                or row['kanit_cumle'] != c['kanit_cumle'] or c.get('mudahale_en') != k['mudahale_en']
                or c['klinik_bilgi_en'] != k['klinik_bilgi_en'] or hedef['ad_en'] != k['ad_en']
                or defter['ad_en'] != hedef['ad_en'] or k['karar'] != 'bagla' or row[alan] is not None
                or (h, alan) in korunacak or R.dogrulama_karari(a['dogrulama'])[0] != 'kabul'):
            raise R.IliskiHatasi(f'{h}: aday, taban, hedef veya korunan alan uyuşmuyor')
        kontroller = a['dogrulama']['kontroller']
        problem = source_check({**c, 'taslak_notu': R._note(c)}, sayfalar[doc])
        if problem or kontroller.get('tablo_hucre') != 'gecti':
            raise R.IliskiHatasi(f'{h}: kaynak tablo doğrulanamadı: {problem}')
        data = {**k, 'tablo': 'sonuc', 'satir_no': row['satir_no'], 'document_id': doc,
                'alan': alan, 'kanit_cumle': c['kanit_cumle']}
        yontem = k['yontem']
        eklensin = True
        if yontem == 'elle_bagla':
            eklensin, neden, ayrinti = troponin_denetle(c, hedef['ad_en'], ham_sayfalar[doc][c['sayfa']])
            data.update(ayrinti)
        elif yontem in ('yuzey_bicimi_ekle', 'satir_adi_onceligi'):
            if yontem == 'yuzey_bicimi_ekle':
                bicim = k['yuzey_bicimi']
                sayfa, quote = _YUZEY_KANITI[bicim]
                if quote not in _duz(ham_sayfalar[doc][sayfa]) or bicim != c['mudahale_en']:
                    raise R.IliskiHatasi(f'{h}: belge kapsamlı yüzey biçimi doğrulanamadı')
                bicimler = defter.setdefault('belge_yuzey_bicimleri', {}).setdefault(doc, [])
                if bicim not in bicimler:
                    bicimler.append(bicim)
                data.update(tanim_sayfa=sayfa, tanim_kaniti=quote)
            if yontem == 'satir_adi_onceligi' and not Z.tablo_satir_bicimi(c, kontroller):
                raise R.IliskiHatasi(f'{h}: tablo satır adı doğrulanamadı')
            aday = {**a, 'klinik_bilgi_en': c['klinik_bilgi_en'], 'kanit_cumle': c['kanit_cumle']}
            deneme = copy.deepcopy(sozluk)
            belge_adaylari = [{**x, 'kanit_cumle': x['aday']['kanit_cumle'], 'bilgi_turu': None}
                              for x in kume if x['document_id'] == doc and x['satir_hash'] != h]
            Z.sonuclari_bagla([aday, *belge_adaylari], deneme, kayit)
            if not any(v[alan] == vid and h in v['kaynak_adaylar'] for v in deneme[tur]):
                raise R.IliskiHatasi(f'{h}: standart sonuç eşlemesi önerilen hedefi doğrulamadı')
            neden = 'Belge kapsamı ve kaynak tablo hücresi standart eşleme ile doğrulandı.'
        else:
            raise R.IliskiHatasi(f'{h}: bilinmeyen karar yöntemi')
        if eklensin:
            row[alan] = vid
            e['baglantilar'][tur] = 'zehra_incelemesi+' + yontem
        data.update(uygulanan_karar='baglandi' if eklensin else 'elenen', gerekce=neden)
        rapor.append(data)
    out['zehra_denetimi'] = rapor
    out['ozet']['zehra'] = dict(Counter(x['uygulanan_karar'] for x in rapor))
    if Z.kayit_denetle(kayit, icd):
        raise R.IliskiHatasi('belge kapsamlı kayıt defteri doğrulanamadı')
    return out, kayit


def main(argv=None):
    import pymupdf
    from src.pilot_clinical import pdf_pages

    p = argparse.ArgumentParser()
    for name in ('adaylar', 'onceki', 'sozluk', 'kararlar', 'korunan', 'cikti', 'kayit-cikti'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--kayit', default=str(Z.KAYIT_YOLU))
    args = p.parse_args(argv)

    def oku(path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    kararlar = oku(args.kararlar)
    kume = S.aday_kumesi_oku([args.adaylar])['kayitlar']
    hs = {x['satir_hash'] for x in kararlar['adaylar']}
    belgeler = {a['document_id'] for a in kume if a['satir_hash'] in hs}
    pdf_dizin = S.ROOT / 'data' / 'pdfs'
    pdfler = S.pdf_kimlikleri(pdf_dizin)
    makaleler = {doc: mid for mid, doc in S.dogrulanan_makaleler(S.kaynak_oku(), set(pdfler))[0]}
    sayfalar, ham = {}, {}
    for doc in sorted(belgeler):
        path = pdf_dizin / pdfler[doc]
        sayfalar[doc] = pdf_pages(str(path))[1]
        with pymupdf.open(path) as pdf:
            ham[doc] = {n: sayfa.get_text() for n, sayfa in enumerate(pdf, 1)}
    out, kayit = uygula(oku(args.onceki), oku(args.sozluk), Z.kayit_oku(args.kayit), kume, makaleler,
                         sayfalar, ham, kararlar, oku(args.korunan))
    for hedef in (args.cikti, args.kayit_cikti):
        if Path(hedef).exists():
            p.error(f'çıktı zaten var: {hedef}')
    for hedef, veri in ((args.cikti, out), (args.kayit_cikti, kayit)):
        with open(hedef, 'x', encoding='utf-8', newline='\n') as f:
            json.dump(veri, f, ensure_ascii=False, indent=2)
            f.write('\n')
    print(out['ozet']['zehra'])


if __name__ == '__main__':
    main()
