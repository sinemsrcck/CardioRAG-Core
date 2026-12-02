"""İncelenmiş sözlük bileşenlerini önceki ilişki çıktısına salt ekleme olarak uygular."""
import copy
import re
from collections import Counter

from src import normal_iliski as R
from src import normal_sema as NS
from src.rag_aktarim import source_check


def bilesenleri_ekle(onceki, sozluk, adaylar, makaleler, sayfalar, liste, kararlar):
    if liste.get('bicim') != 'normal-sozluk-kurtarma-eslesme-v1':
        raise R.IliskiHatasi('sözlük bileşen listesi biçimi geçersiz')
    if kararlar.get('bicim') != 'normal-iliski-bilesen-karar-v1':
        raise R.IliskiHatasi('ilişki bileşeni karar biçimi geçersiz')
    out = copy.deepcopy(onceki)
    sema = NS.beklenen_sema()['tablolar']
    hatalar = NS.sozluk_dogrula(sozluk, NS.referans_icd10(), set(adaylar))
    if hatalar:
        raise R.IliskiHatasi(f'sözlük doğrulaması: {hatalar[:5]}')
    _, forms = R._varlik_indeksi(sozluk)
    eksik = {(e['satir_hash'], e['tablo']) for e in onceki['inceleme'] if e['asama'] == 'sozluk_id_yok'}
    kurulu = {(t, r['makale_id'], r['satir_no']): r for t, rs in onceki['satirlar'].items() for r in rs}
    sayac = Counter()
    icerik = set()
    for (t, m, no), row in kurulu.items():
        sayac[t, m] = max(sayac[t, m], no)
        if t in R.KENDI_VARLIK:
            idcol = NS.SOZLUK_TABLOLARI[R.KENDI_VARLIK[t]]
            icerik.add((t, m, row[idcol], row['kanit_cumle']))
    inceleme = {(x['satir_hash'], x['hedef_tablo'], x['sozluk_id']): x for x in kararlar['kararlar']}
    if len(inceleme) != len(kararlar['kararlar']):
        raise R.IliskiHatasi('bileşen kararında tekrar var')
    gorulen, uygulanan, kaynak_sorunlari = set(), set(), {}
    denetim = []
    for b in liste['eslesmeler']:
        h, t, vid = b['satir_hash'], b['hedef_tablo'], b['sozluk_id']
        key = (h, t, vid)
        a = adaylar.get(h)
        if key in gorulen or (h, t) not in eksik or a is None:
            raise R.IliskiHatasi(f'{key}: önceki sözlük eksiği veya tekil bileşen kimliği yok')
        gorulen.add(key)
        c, doc = a['aday'], a['document_id']
        ev, tur = c['kanit_cumle'], R.KENDI_VARLIK[t]
        m = makaleler.get(doc)
        span = re.search(re.escape(b['kanit_bicimi']), ev) if b.get('kanit_bicimi') else None
        grup = b.get('kosul')
        if (vid not in forms[tur] or b['sozluk_turu'] != tur or R.HEDEF.get(c['bilgi_turu']) != t
                or not m or m != a['makale_id'] or m != b['makale_id'] or doc != b['document_id']
                or c['klinik_bilgi_en'] != b['aday_metni'] or ev != b['kanit_cumle'] or span is None
                or c['baglam'] != b['baglam'] or c['sayfa'] != b['sayfa']
                or (c.get('sayfa_bitis') or c['sayfa']) != b['sayfa_bitis'] or (grup and grup not in ev)):
            raise R.IliskiHatasi(f'{key}: bileşen kaynak aday veya sözlükle uyuşmuyor')
        rapor = {'satir_hash': h, 'tablo': t, 'sozluk_id': vid, 'makale_id': m,
                 'durum': b['durum'], 'sayfa': b['sayfa'], 'kanit_bicimi': b['kanit_bicimi']}
        denetim.append(rapor)
        idcol = NS.SOZLUK_TABLOLARI[tur]
        if b['durum'] == 'mevcut_iliski':
            eski = [kurulu.get((t, m, n)) for n in b['mevcut_satir_no']]
            if not eski or any(r is None or r[idcol] != vid for r in eski):
                raise R.IliskiHatasi(f'{key}: beklenen mevcut ilişki bulunamadı')
            rapor['neden'] = 'önceki aktarımda eşdeğer ilişki var'
            continue
        if b['durum'] == 'olumsuz_denetim':
            rapor['neden'] = 'bileşenin klinik kullanımı açıkça olumsuzlanmış'
            continue
        if b['durum'] != 'potansiyel':
            raise R.IliskiHatasi(f'{key}: bilinmeyen bileşen durumu')
        k = inceleme.get(key, {})
        if k:
            uygulanan.add(key)
        rapor['durum'] = 'elenen'
        durum = a['dogrulama']
        karar, neden = R.dogrulama_karari(durum)
        if karar != 'kabul':
            rapor['neden'] = neden
            continue
        if h not in kaynak_sorunlari:
            kaynak_sorunlari[h] = source_check({**c, 'taslak_notu': R._note(c)}, sayfalar[doc])
        if kaynak_sorunlari[h]:
            rapor['neden'] = 'PDF kaynak denetimi: ' + kaynak_sorunlari[h]
            continue
        if k.get('beklet'):
            rapor['neden'] = k['beklet']
            continue
        obek = k.get('olumlu_obek')
        if obek and (obek not in ev or b['kanit_bicimi'] not in obek or not k.get('gerekce')):
            raise R.IliskiHatasi(f'{key}: olumlu kapsam kaynakta bulunamadı')
        if obek:
            bas = obek.index(b['kanit_bicimi'])
            neg = R._olumsuz(obek, bas, bas + len(b['kanit_bicimi']))
        else:
            neg = R._olumsuz(ev, *span.span())
        dislama = t == 'makale_hastalik' and c['baglam'] == 'exclusion_criterion' and b['olumsuzluk'] == 'dışlama ölçütü'
        if not dislama and (neg or b['olumsuzluk'] != 'olumlu'):
            rapor['neden'] = 'olumsuzluk kapsamı güvenle ayrılamadı'
            continue
        if (t, m, vid, ev) in icerik:
            rapor['neden'] = 'aynı makale, varlık ve kaynak kanıtı zaten aktarılmış'
            continue
        baglam = R.BAGLAM.get(c['baglam'])
        if baglam is None:
            raise R.IliskiHatasi(f'{key}: bağlam şemada yok')
        row = {'makale_id': m, idcol: vid, 'baglam': baglam, 'kanit_sayfa': R._kanit_sayfa(c), 'kanit_cumle': ev}
        hastalik_nedeni = None
        if t != 'makale_hastalik':
            hid = None
            if 'hastalik_id' in k:
                hid = k['hastalik_id']
                span_h = k['hastalik_kaniti']
                bahisler = R.bahisler(span_h, {hid: forms['hastalik'][hid]})
                if not k.get('gerekce') or span_h not in ev or not any(not b[3] for b in bahisler):
                    raise R.IliskiHatasi(f'{key}: hastalık bağlantısı kaynakta doğrulanamadı')
                hastalik_nedeni = k['gerekce']
            else:
                hastalik_nedeni = 'bileşene özel hastalık bağı onaylanmadı'
            row['hastalik_id'] = hid
        if t == 'hastalik_tani' and c['bilgi_turu'] == 'tani_kriteri':
            row['olcut'] = b['kanit_bicimi']
        cols = [col['ad'] for col in sema[t]['sutunlar']]
        row = {col: row.get(col) for col in cols}
        sorun = R.satir_denetle(t, row, sema)
        if sorun:
            rapor['neden'] = sorun
            continue
        icerik.add((t, m, vid, ev))
        sayac[t, m] += 1
        row['satir_no'] = sayac[t, m]
        out['satirlar'][t].append(row)
        out['eslesme'].append({'tablo': t, 'makale_id': m, 'satir_no': row['satir_no'], 'satir_hash': h,
                              'karar': 'kabul', 'dogrulama': {x: durum.get(x) for x in ('deterministik', 'semantik', 'insan')},
                              'baglantilar': {'hastalik': hastalik_nedeni} if hastalik_nedeni else {},
                              'bilesen': {**b, 'belirlenen_kapsam': obek, 'hastalik_kaniti': k.get('hastalik_kaniti'),
                                          'inceleme_gerekcesi': k.get('gerekce')}})
        rapor.update(durum='eklendi', satir_no=row['satir_no'])
    if uygulanan != set(inceleme):
        raise R.IliskiHatasi('bazı bileşen kararları potansiyel eşleşmelerle eşleşmiyor')
    for rows in out['satirlar'].values():
        rows.sort(key=lambda row: (row['makale_id'], row['satir_no']))
    out['bilesen_denetimi'] = denetim
    out['ozet']['satir'] = {t: len(rows) for t, rows in out['satirlar'].items()}
    out['ozet']['hastalik_bagli'] = {t: sum(r['hastalik_id'] is not None for r in rows)
                                     for t, rows in out['satirlar'].items() if t != 'makale_hastalik'}
    out['ozet']['bilesen'] = dict(Counter(d['durum'] for d in denetim))
    out['ozet']['bilesen']['kaynak_kimligi_bekleyen'] = len(liste['bekleyen_bilesenler'])
    return out
