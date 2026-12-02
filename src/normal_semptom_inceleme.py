"""PDF ile doğrulanan semptom kararlarını önceki aktarımın üzerine yalnız ekler."""
import argparse
import copy
import json
from collections import Counter
from pathlib import Path

from src import normal_iliski as R, normal_sema as S, normal_sozluk as Z
from src.rag_aktarim import source_check


def uygula(onceki, sozluk, kayit, adaylar, makaleler, sayfalar, kararlar):
    if kararlar.get('bicim') != 'semptom-entegrasyon-kararlari-v1':
        raise R.IliskiHatasi('semptom karar dosyası biçimi geçersiz')
    out, kayit = copy.deepcopy((onceki, kayit))
    tablo = 'hastalik_semptom'
    rows = out['satirlar'][tablo]
    mevcut = {(r['makale_id'], r['semptom_id'], r['kanit_cumle']) for r in rows}
    sayac = Counter()
    for r in rows:
        sayac[r['makale_id']] = max(sayac[r['makale_id']], r['satir_no'])
    sema = S.beklenen_sema()['tablolar']
    by_hash = {a['satir_hash']: a for a in adaylar}
    icd = S.referans_icd10()
    if S.sozluk_dogrula(sozluk, icd, set(by_hash)) or Z.kayit_denetle(kayit, icd):
        raise R.IliskiHatasi('sözlük veya kayıt defteri doğrulanamadı')
    varliklar = {r['semptom_id']: r for r in sozluk['semptom']}
    defter = {r['id']: r for r in kayit['semptom']['varliklar']}
    gorulen, kabul = set(), {}
    rapor = []
    for grup, durum in (('dogrulanan_iliskiler', 'eklendi'), ('mukerrer_kayitlar', 'mukerrer'), ('elenen_adaylar', 'elenen')):
        for d in kararlar[grup]:
            h = d['satir_hash']
            a = by_hash[h]
            c, doc = a['aday'], a['document_id']
            mid = makaleler.get(doc)
            kanit = c['kanit_cumle']
            sayfa = R._kanit_sayfa(c)
            if (h in gorulen or not mid or mid != d['makale_id'] or mid != a['makale_id']
                    or kanit != d['kanit_cumle'] or sayfa != str(d['kanit_sayfa'])
                    or c['bilgi_turu'] != d['bilgi_turu'] or R.dogrulama_karari(a['dogrulama'])[0] != 'kabul'):
                raise R.IliskiHatasi(f'{h}: karar ve kaynak aday uyuşmuyor')
            gorulen.add(h)
            sorun = source_check({**c, 'taslak_notu': R._note(c)}, sayfalar[doc])
            if sorun:
                raise R.IliskiHatasi(f'{h}: PDF kaynak denetimi: {sorun}')
            denetim = {**d, 'document_id': doc, 'durum': durum}
            rapor.append(denetim)
            if durum == 'elenen':
                if R.semptom_bahisleri(kanit, {1: [d['yuzey']]}):
                    raise R.IliskiHatasi(f'{h}: elenen anjina ifadesi semptom olarak algılandı')
                continue
            vid, yuzey = d['semptom_id'], d['yuzey_bicimi']
            hedef = varliklar[vid]
            if (d['document_id'] != doc or d['pdf'] != a['pdf'] or d['baglam'] != c['baglam']
                    or d['kanit_turu'] != c['kanit_turu'] or d['klinik_bilgi_en'] != c['klinik_bilgi_en']
                    or any(d[f'semptom_{ad}'] != hedef[ad] or defter[vid][ad] != hedef[ad] for ad in ('ad_tr', 'ad_en'))):
                raise R.IliskiHatasi(f'{h}: semptom hedefi veya kaynak bağlamı uyuşmuyor')
            key = (mid, vid, kanit)
            if durum == 'mukerrer':
                if kabul.get(d['tercih_edilen']) != key:
                    raise R.IliskiHatasi(f'{h}: tercih edilen eşdeğer semptom bulunamadı')
                continue
            if (not any(not b[3] for b in R.semptom_bahisleri(kanit, {vid: [yuzey]}))
                    or d['klinik_nitelik'] not in yuzey or key in mevcut):
                raise R.IliskiHatasi(f'{h}: semptom kanıtta desteklenmiyor veya mükerrer')
            onerilen = {'tablo': tablo, 'makale_id': mid, 'hastalik_id': None, 'semptom_id': vid,
                        'iliski': None, 'kanit_sayfa': sayfa, 'kanit_cumle': kanit}
            if d['onerilen_iliski'] != onerilen or d['hastalik_karari']['hastalik_id'] is not None:
                raise R.IliskiHatasi(f'{h}: önerilen kayıt kaynakla uyuşmuyor')
            sayac[mid] += 1
            row = {x['ad']: sayac[mid] if x['ad'] == 'satir_no' else onerilen[x['ad']] for x in sema[tablo]['sutunlar']}
            sorun = R.satir_denetle(tablo, row, sema)
            if sorun:
                raise R.IliskiHatasi(f'{h}: {sorun}')
            rows.append(row)
            mevcut.add(key)
            kabul[h] = key
            denetim['satir_no'] = row['satir_no']
            out['eslesme'].append({'tablo': tablo, 'makale_id': mid, 'satir_no': row['satir_no'], 'satir_hash': h,
                                  'karar': 'kabul', 'dogrulama': {x: a['dogrulama'].get(x) for x in ('deterministik', 'semantik', 'insan')},
                                  'baglantilar': {'hastalik': d['hastalik_karari']['gerekce']},
                                  'semptom': {'bilgi_turu': c['bilgi_turu'], 'yuzey_bicimi': yuzey,
                                              'klinik_nitelik': d['klinik_nitelik']}})
    kaynaklar = {x['satir_hash']: x for x in rapor if x['durum'] == 'eklendi'}
    for karar in kararlar['yuzey_bicimleri'].values():
        vid, yuzey = karar['semptom_id'], karar['onerilen_yuzey_bicimi']
        kanitlar = [kaynaklar[h] for h in karar['kanit_adaylari'] if h in kaynaklar]
        belgeler = {d['document_id'] for d in kanitlar if d['semptom_id'] == vid
                    and R.semptom_bahisleri(d['kanit_cumle'], {vid: [yuzey]})}
        if not belgeler or karar['semptom_ad_en'] != varliklar[vid]['ad_en']:
            raise R.IliskiHatasi(f'{yuzey}: kayıt defteri için kaynak bulunamadı')
        for doc in sorted(belgeler):
            bicimler = defter[vid].setdefault('belge_yuzey_bicimleri', {}).setdefault(doc, [])
            if yuzey not in bicimler:
                bicimler.append(yuzey)
    if Z.kayit_denetle(kayit, icd):
        raise R.IliskiHatasi('semptom yüzey biçimleri kayıt defteriyle uyuşmuyor')
    out['semptom_denetimi'] = rapor
    out['ozet']['satir'][tablo] = len(rows)
    out['ozet']['semptom_inceleme'] = dict(Counter(d['durum'] for d in rapor))
    return out, kayit


def main(argv=None):
    from src.pilot_clinical import pdf_pages

    p = argparse.ArgumentParser()
    for name in ('adaylar', 'onceki', 'sozluk', 'kararlar', 'cikti', 'kayit-cikti'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--kayit', default=str(Z.KAYIT_YOLU))
    args = p.parse_args(argv)

    def oku(path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    kararlar = oku(args.kararlar)
    kume = S.aday_kumesi_oku([args.adaylar])['kayitlar']
    hs = {d['satir_hash'] for key in ('dogrulanan_iliskiler', 'mukerrer_kayitlar', 'elenen_adaylar') for d in kararlar[key]}
    belgeler = {a['document_id'] for a in kume if a['satir_hash'] in hs}
    pdf_dizin = S.ROOT / 'data' / 'pdfs'
    pdfler = S.pdf_kimlikleri(pdf_dizin)
    makaleler = {doc: mid for mid, doc in S.dogrulanan_makaleler(S.kaynak_oku(), set(pdfler))[0]}
    sayfalar = {doc: pdf_pages(str(pdf_dizin / pdfler[doc]))[1] for doc in sorted(belgeler)}
    out, kayit = uygula(oku(args.onceki), oku(args.sozluk), Z.kayit_oku(args.kayit), kume, makaleler, sayfalar, kararlar)
    if any(Path(path).exists() for path in (args.cikti, args.kayit_cikti)):
        p.error('çıktı dosyası zaten var')
    for path, veri in ((args.cikti, out), (args.kayit_cikti, kayit)):
        with open(path, 'x', encoding='utf-8', newline='\n') as f:
            json.dump(veri, f, ensure_ascii=False, indent=2)
            f.write('\n')
    print(out['ozet']['semptom_inceleme'])


if __name__ == '__main__':
    main()
