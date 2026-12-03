"""Son klinik onayı taşıyan alan kararlarını sabit ilişki çıktısına uygular."""
import argparse
import copy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from src import normal_aktarim as A, normal_iliski as R, normal_sema as S
from src.rag_aktarim import satir_hash, source_check

TABAN = S.ROOT / 'data' / 'normal' / 'aktarim' / 'iliski_semptom.json'
TABAN_SHA256 = '52e2d9810a3fcf63d8453280d5941d7492a850d98b9d7af6de300df4bc7bfe62'
# Sabit tabanlar (dosya adı -> içerik SHA-256). Her tur bir önceki turun çıktısını taban alır.
TABANLAR = {
    TABAN.name: TABAN_SHA256,
    'iliski_null_tamamlama.json': '82e0947cdf48991483807c0cb4ad357e9e1f1cf6989b2dadbf361ee2b9208304',
    'iliski_null_tamamlama_2.json': '3f5e3abc11fd6e64103701c6865211375946a8993f4850161f2612fecbd6cde3',
    'iliski_null_tamamlama_3.json': 'ab7325dd9e38d691427bbc8d1006931142b2456235c6ea607acb67f46d4fc44f',
}
KARAR_BICIMI = 'normal-null-tamamlama-v1'
KARAR_ALANLARI = {'tablo', 'makale_id', 'satir_no', 'sutun', 'satir_hash', 'mevcut', 'onerilen_deger',
                 'pdf', 'pdf_sayfasi', 'kanit_cumle', 'dayanak_ifadesi', 'karar'}


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def taban_sha256(taban):
    return hashlib.sha256(_json(taban).encode('utf-8')).hexdigest()


def _kararlari_oku(taban, belge):
    if not isinstance(belge, dict) or belge.get('bicim') != KARAR_BICIMI:
        raise R.IliskiHatasi('son klinik onay dosyasının biçimi geçersiz')
    if belge.get('taban_sha256') != taban_sha256(taban):
        raise R.IliskiHatasi('NULL kararlarının tabanı eski veya farklı')
    kararlar = belge.get('kararlar')
    if not isinstance(kararlar, list) or not kararlar:
        raise R.IliskiHatasi('onaylı NULL kararı yok')
    for d in kararlar:
        if (not isinstance(d, dict) or not KARAR_ALANLARI <= d.keys() or d['karar'] != 'onay'
                or d['mevcut'] is not None or type(d['satir_no']) is not int or d['satir_no'] <= 0
                or any(not isinstance(d[k], str) or not d[k].strip() for k in KARAR_ALANLARI - {'mevcut', 'satir_no'})
                or not re.fullmatch(r'[0-9a-f]{64}', d['satir_hash'])):
            raise R.IliskiHatasi('geçersiz veya onaylanmamış NULL kararı')
    return kararlar


def uygula(taban, belge, adaylar, makaleler, sayfalar, korunan):
    """Yalnız onaylı kararları PK üzerinden tabanın bir kopyasına yazar, veritabanına bağlanmaz."""
    kararlar = _kararlari_oku(taban, belge)
    out = copy.deepcopy(taban)
    rows = {(t, r['makale_id'], r['satir_no']): r for t, rs in out['satirlar'].items() for r in rs}
    eslesmeler = {(e['tablo'], e['makale_id'], e['satir_no']): e['satir_hash'] for e in out['eslesme']}
    if (len(rows) != sum(map(len, out['satirlar'].values())) or len(eslesmeler) != len(out['eslesme'])
            or rows.keys() != eslesmeler.keys()):
        raise R.IliskiHatasi('NULL tabanında ilişki anahtarları ve eşleşmeler birebir olmalı')
    if korunan.get('bicim') != R.INCELEME_BICIMI:
        raise R.IliskiHatasi('korunan NULL kararlarının biçimi geçersiz')
    korunan_alanlar = set()
    for p in korunan['kayitlar']:
        hedefler = [k for k, h in eslesmeler.items() if k[0] == p['tablo'] and h == p['satir_hash']]
        if len(hedefler) != 1 or p['alan'] not in rows[hedefler[0]] or rows[hedefler[0]][p['alan']] is not None:
            raise R.IliskiHatasi('korunan NULL kararı sabit tabanda tekil ve boş olmalı')
        korunan_alanlar.add((*hedefler[0], p['alan']))
    aday = {a['satir_hash']: a for a in adaylar}
    sema = S.beklenen_sema()['tablolar']
    gorulen, denetlenen, degisen_tablolar = set(), set(), set()
    for d in kararlar:
        t, alan, h = d['tablo'], d['sutun'], d['satir_hash']
        pk = (t, d['makale_id'], d['satir_no'])
        hedef = (*pk, alan)
        if hedef in gorulen or hedef in korunan_alanlar:
            raise R.IliskiHatasi(f'{hedef}: mükerrer veya korunan NULL kararı')
        gorulen.add(hedef)
        if alan not in A.INCELENMIS_NULL_ALANLARI.get(t, ()) or eslesmeler.get(pk) != h:
            raise R.IliskiHatasi(f'{hedef}: sütun veya hedef aday hash’i uyuşmuyor')
        row = rows[pk]
        if row[alan] is not None:
            raise R.IliskiHatasi(f'{hedef}: hedef alan hâlâ NULL olmalı')
        a = aday.get(h)
        if a is None or R.dogrulama_karari(a['dogrulama'])[0] != 'kabul':
            raise R.IliskiHatasi(f'{hedef}: kabul edilmiş aday bulunamadı')
        c, doc = a['aday'], a['document_id']
        kanit, sayfa = d['kanit_cumle'], d['pdf_sayfasi']
        notlar = R._note(c)
        parcalar = c.get('kanit_parcalari') or notlar.get('kanit_parcalari') or []
        ifadeler = [c['kanit_cumle'], *(p['metin'] for p in parcalar)]
        if (satir_hash(doc, c) != h or makaleler.get(doc) != pk[1] or a['makale_id'] != pk[1] or a['pdf'] != d['pdf']
                or row['kanit_cumle'] != kanit or c['kanit_cumle'] != kanit
                or row['kanit_sayfa'] != sayfa or R._kanit_sayfa(c) != sayfa
                or not any(d['dayanak_ifadesi'] in metin for metin in ifadeler)):
            raise R.IliskiHatasi(f'{hedef}: aday, sayfa veya dayanak ifadesi kanıtla uyuşmuyor')
        if h not in denetlenen:
            sorun = source_check({**c, 'taslak_notu': notlar}, sayfalar[doc]) if doc in sayfalar else 'belge yok'
            if sorun:
                raise R.IliskiHatasi(f'{hedef}: PDF kaynak denetimi başarısız: {sorun}')
            denetlenen.add(h)
        deger = d['onerilen_deger']
        if (alan in {'ajan', 'sure', 'deger', 'ci95'}
                and not re.search(r'(?<![\w.])' + re.escape(deger) + r'(?!\w)', d['dayanak_ifadesi'])):
            raise R.IliskiHatasi(f'{hedef}: onaylı değer dayanak ifadesinde birebir bulunamadı')
        row[alan] = deger
        sorun = R.satir_denetle(t, row, sema)
        if sorun:
            raise R.IliskiHatasi(f'{hedef}: {sorun}')
        degisen_tablolar.add(t)
    for t in degisen_tablolar:
        # İçerik tekilliği SQL aktarımındaki satir_no hariç karşılaştırmayla aynı.
        eski = Counter(tuple(v for k, v in r.items() if k != 'satir_no') for r in taban['satirlar'][t])
        yeni = Counter(tuple(v for k, v in r.items() if k != 'satir_no') for r in out['satirlar'][t])
        if any(n > 1 and n > eski[k] for k, n in yeni.items()):
            raise R.IliskiHatasi(f'{t}: NULL tamamlama mükerrer içerik üretiyor')
    out['null_tamamlama'] = {'taban_sha256': belge['taban_sha256'], 'kararlar': copy.deepcopy(kararlar)}
    return out


DUZELTME_BICIMI = 'normal-etiket-duzeltme-v1'
# Yalnız karşılaştırma etiketi (olcut, "X vs Y") düzeltilir; sayısal değerler ve kimlikler bu yolla değişmez.
DUZELTILEBILIR = {'sonuc': {'olcut'}}
DUZELTME_ALANLARI = {'tablo', 'makale_id', 'satir_no', 'sutun', 'satir_hash', 'eski', 'yeni', 'pdf_sayfasi',
                     'kanit_cumle', 'dayanak_ifadesi', 'karar'}


def duzelt(taban, belge, adaylar, sayfalar):
    """Doğrulanmış etiket düzeltmelerini tabanın kopyasına yazar. Her düzeltme: mevcut değer == eski, dayanak kanıtta
    ve satırın p değerini içeriyor, yeni "X vs Y" etiketinin iki tarafı PDF sayfasında. Veritabanına bağlanmaz."""
    if not isinstance(belge, dict) or belge.get('bicim') != DUZELTME_BICIMI:
        raise R.IliskiHatasi('düzeltme dosyasının biçimi geçersiz')
    if belge.get('taban_sha256') != taban_sha256(taban):
        raise R.IliskiHatasi('düzeltmelerin tabanı eski veya farklı')
    duzeltmeler = belge.get('duzeltmeler')
    if not isinstance(duzeltmeler, list) or not duzeltmeler:
        raise R.IliskiHatasi('onaylı düzeltme yok')
    out = copy.deepcopy(taban)
    rows = {(t, r['makale_id'], r['satir_no']): r for t, rs in out['satirlar'].items() for r in rs}
    eslesmeler = {(e['tablo'], e['makale_id'], e['satir_no']): e['satir_hash'] for e in out['eslesme']}
    aday = {a['satir_hash']: a for a in adaylar}
    sema = S.beklenen_sema()['tablolar']
    gorulen = set()
    for d in duzeltmeler:
        if (not isinstance(d, dict) or not DUZELTME_ALANLARI <= d.keys() or d['karar'] != 'onay'
                or type(d['satir_no']) is not int
                or any(not isinstance(d[k], str) or not d[k].strip() for k in DUZELTME_ALANLARI - {'satir_no'})):
            raise R.IliskiHatasi('geçersiz veya onaylanmamış düzeltme')
        pk = (d['tablo'], d['makale_id'], d['satir_no'])
        if (*pk, d['sutun']) in gorulen or d['sutun'] not in DUZELTILEBILIR.get(d['tablo'], ()):
            raise R.IliskiHatasi(f'{pk}: mükerrer veya izinli olmayan düzeltme')
        gorulen.add((*pk, d['sutun']))
        row, a = rows.get(pk), aday.get(d['satir_hash'])
        if row is None or eslesmeler.get(pk) != d['satir_hash'] or a is None:
            raise R.IliskiHatasi(f'{pk}: hedef satır veya aday hash’i uyuşmuyor')
        if row[d['sutun']] != d['eski'] or d['eski'] == d['yeni']:
            raise R.IliskiHatasi(f'{pk}: mevcut değer düzeltmenin eski değeriyle aynı değil')
        sayfa = sayfalar.get(a['document_id'], {}).get(int(d['pdf_sayfasi']), '')
        taraflar = d['yeni'].split(' vs ')
        if (row['kanit_cumle'] != d['kanit_cumle'] or row['kanit_sayfa'] != d['pdf_sayfasi']
                or d['dayanak_ifadesi'] not in d['kanit_cumle'] or not row.get('p') or row['p'] not in d['dayanak_ifadesi']
                or len(taraflar) != 2 or len(set(taraflar)) != 2
                or any(not t.strip() or ' '.join(t.split()) not in ' '.join(sayfa.split()) for t in taraflar)):
            raise R.IliskiHatasi(f'{pk}: düzeltme kanıt, p değeri veya PDF sayfasıyla doğrulanamadı')
        row[d['sutun']] = d['yeni']
        sorun = R.satir_denetle(pk[0], row, sema)
        if sorun:
            raise R.IliskiHatasi(f'{pk}: {sorun}')
    out['etiket_duzeltme'] = {'taban_sha256': belge['taban_sha256'], 'duzeltmeler': copy.deepcopy(duzeltmeler)}
    return out


def main(argv=None):
    from src.pilot_clinical import pdf_pages

    p = argparse.ArgumentParser(description='Onaylı NULL kararlarından ayrı bir dosya üretir. MySQL bağlantısı açmaz.')
    kaynak = p.add_mutually_exclusive_group(required=True)
    kaynak.add_argument('--kararlar')
    kaynak.add_argument('--duzeltmeler', help='doğrulanmış etiket düzeltmeleri (normal-etiket-duzeltme-v1)')
    p.add_argument('--cikti', required=True)
    p.add_argument('--taban', default=TABAN.name, choices=sorted(TABANLAR),
                   help='data/normal/aktarim altındaki sabit taban (varsayılan: %(default)s)')
    args = p.parse_args(argv)

    def oku(path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    taban_yolu = TABAN.with_name(args.taban)
    if hashlib.sha256(taban_yolu.read_text(encoding='utf-8').encode('utf-8')).hexdigest() != TABANLAR[args.taban]:
        raise R.IliskiHatasi('1.816 kayıtlık sabit taban dosyası değişmiş')
    if args.duzeltmeler:
        taban, belge = oku(taban_yolu), oku(args.duzeltmeler)
        adaylar = S.aday_kumesi_oku([S.ROOT / 'data' / 'normal' / 'rag_kabul_adaylar.json'])['kayitlar']
        hedef = {d.get('satir_hash') for d in belge.get('duzeltmeler') or [] if isinstance(d, dict)}
        pdf_dizin = S.ROOT / 'data' / 'pdfs'
        pdfler = S.pdf_kimlikleri(pdf_dizin)
        sayfalar = {a['document_id']: pdf_pages(str(pdf_dizin / pdfler[a['document_id']]))[1]
                    for a in adaylar if a['satir_hash'] in hedef and a['document_id'] in pdfler}
        out = duzelt(taban, belge, adaylar, sayfalar)
        makaleler = {doc: mid for mid, doc in S.dogrulanan_makaleler(S.kaynak_oku(), set(pdfler))[0]}
        A.aktarim_plani(oku(TABAN.parent.parent / 'kurtarma' / 'sozluk_kurtarma.json'), out, makaleler)
        with open(args.cikti, 'x', encoding='utf-8', newline='\n') as f:
            f.write(_json(out))
        print(f"{len(belge['duzeltmeler'])} doğrulanmış etiket düzeltmesi ayrı dosyaya yazıldı")
        return
    taban, belge = oku(taban_yolu), oku(args.kararlar)
    kararlar = _kararlari_oku(taban, belge)
    adaylar = S.aday_kumesi_oku([S.ROOT / 'data' / 'normal' / 'rag_kabul_adaylar.json'])['kayitlar']
    hedef = {d['satir_hash'] for d in kararlar}
    belgeler = {a['document_id'] for a in adaylar if a['satir_hash'] in hedef}
    pdf_dizin = S.ROOT / 'data' / 'pdfs'
    pdfler = S.pdf_kimlikleri(pdf_dizin)
    makaleler = {doc: mid for mid, doc in S.dogrulanan_makaleler(S.kaynak_oku(), set(pdfler))[0]}
    sayfalar = {doc: pdf_pages(str(pdf_dizin / pdfler[doc]))[1] for doc in sorted(belgeler) if doc in makaleler}
    korunan = oku(TABAN.with_name('iliski_inceleme.json'))
    out = uygula(taban, belge, adaylar, makaleler, sayfalar, korunan)
    sozluk = oku(TABAN.parent.parent / 'kurtarma' / 'sozluk_kurtarma.json')
    A.aktarim_plani(sozluk, out, makaleler)
    with open(args.cikti, 'x', encoding='utf-8', newline='\n') as f:
        f.write(_json(out))
    print(f'{len(kararlar)} onaylı NULL kararı ayrı dosyaya yazıldı')


if __name__ == '__main__':
    main()
