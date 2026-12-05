"""Normalize edilmiş ilişki kayıtlarını (eslesen.json) mevcut normal_iliski satırlarıyla birleştirir.

  python -m src.iliski_birlestir --mysql <DB>             (normal_karsilastir.mysqlden: yalnız SELECT)
  python -m src.iliski_birlestir --mevcut-iliski <json>   ({'satirlar': {tablo: [...]}})

Kurallar: mevcut hiçbir satır silinmez, dolu hiçbir alan değişmez; eşleşen satırda yalnız NULL alanlar doldurulur.
Eşleşmeyen kayıt yeni satır olur (satir_no None); satir_denetle'den geçmeyen reddedilir. Veritabanına yazmaz.
Mevcut veri makaleler, sözlük ve tüm ilişki tablolarını içerebilir; çıktı yalnız KATEGORI'deki 3 tabloyu
(hastalik_tani, hastalik_tedavi, hastalik_semptom) içerir, diğerleri (sonuc, makale_hastalik …) kopyalanmaz.
"""
import argparse
import copy
import json
from collections import Counter, defaultdict
from pathlib import Path

from src.normal_karsilastir import kanit_normalize, kanit_uyumu

GIRDI = Path('data/iliski_cikarim/normalize/eslesen.json')
ELLE_KARARLAR = Path('data/clinical/iliski_elle_kararlar.json')
ELLE_BICIM = 'iliski-elle-karar-v1'
CIKTI = Path('data/iliski_cikarim/birlestir')
KATEGORI = {
    'tani': {'tablo': 'hastalik_tani', 'id': 'tani_id', 'alanlar': ('olcut', 'ajan')},
    'tedavi': {'tablo': 'hastalik_tedavi', 'id': 'tedavi_id', 'alanlar': ('rol', 'doz', 'yol', 'sure')},
    'semptom': {'tablo': 'hastalik_semptom', 'id': 'semptom_id', 'alanlar': ('iliski',)},
}
ESLESME = ('esit', 'icerme')


def _ayni(a, b):
    return str(a).strip() == str(b).strip()


def _hastalik_uyumlu(satir_h, kayit_h):
    return satir_h is None or kayit_h is None or satir_h == kayit_h


def yeni_satir(tablo, kayit, kat, sema):
    """Hedef sütun sırasıyla normal_iliski satırı; bilinmeyen sütun None."""
    deger = {'makale_id': kayit.get('makale_id'), 'satir_no': None, 'hastalik_id': kayit.get('hastalik_id'),
             kat['id']: kayit.get('varlik_id'), 'kanit_cumle': kayit.get('kanit_cumle'),
             'kanit_sayfa': None if kayit.get('sayfa') is None else str(kayit['sayfa']),
             'baglam': kayit.get('baglam')}
    deger.update({a: kayit.get(a) for a in kat['alanlar']})
    return {c['ad']: deger.get(c['ad']) for c in sema[tablo]['sutunlar']}


def _elle_anahtar(tablo, makale_id, satir_no, alan):
    return (tablo, str(makale_id), None if satir_no is None else str(satir_no), alan)


def elle_kararlar_oku(yol=ELLE_KARARLAR):
    """{(tablo, makale_id, satir_no, alan)}: yapılmayacak tamamlamalar. Dosya yoksa boş küme."""
    p = Path(yol)
    if not p.exists():
        return set()
    data = json.loads(p.read_text(encoding='utf-8'))
    if data.get('bicim') != ELLE_BICIM:
        raise ValueError(f"elle karar biçimi {data.get('bicim')!r}, beklenen {ELLE_BICIM!r}")
    return {_elle_anahtar(r['tablo'], r['makale_id'], r['satir_no'], r['alan']) for r in data.get('reddet') or []}


def birlestir(eslesen, mevcut, sema, denetle=None, elle_red=None):
    """eslesen: [kayıt]; mevcut: {tablo: [satır]}; sema: beklenen_sema() biçimi. Girdi değiştirilmez.
    Çıktının 'satirlar'ı yalnız KATEGORI tablolarını içerir; mevcut'taki diğer tablolar atılır."""
    if denetle is None:
        from src.normal_iliski import satir_denetle as denetle
    satirlar = {k['tablo']: copy.deepcopy(mevcut.get(k['tablo']) or []) for k in KATEGORI.values()}
    oneriler = defaultdict(list)            # (tablo, indeks, alan) -> [(değer, kayıt)]
    yeni, gorulen = defaultdict(list), set()
    reddedilenler = []
    say = defaultdict(Counter)
    for kayit in eslesen:
        if kayit.get('makale_id') is None:
            reddedilenler.append({'neden': 'makale_id_yok', 'kayit': kayit})
            continue
        kat = KATEGORI.get(kayit.get('kategori'))
        if kat is None or kayit.get('varlik_id') is None:
            reddedilenler.append({'neden': 'kategori_ya_da_varlik_id_yok', 'kayit': kayit})
            continue
        tablo = kat['tablo']
        kn = kanit_normalize(kayit.get('kanit_cumle'))
        eslesen_satir = [
            i for i, s in enumerate(satirlar[tablo])
            if s.get('makale_id') == kayit.get('makale_id') and s.get(kat['id']) == kayit['varlik_id']
            and kanit_uyumu(kanit_normalize(s.get('kanit_cumle')), kn) in ESLESME
            and _hastalik_uyumlu(s.get('hastalik_id'), kayit.get('hastalik_id'))]
        if eslesen_satir:
            for i in eslesen_satir:
                for alan in ('hastalik_id',) + kat['alanlar']:
                    if kayit.get(alan) is not None:
                        oneriler[(tablo, i, alan)].append((kayit[alan], kayit))
            continue
        anahtar = (kayit.get('makale_id'), kayit['varlik_id'], kayit.get('hastalik_id'), kn)
        if (tablo, anahtar) in gorulen:
            say[tablo]['tekrar'] += 1
            continue
        gorulen.add((tablo, anahtar))
        satir = yeni_satir(tablo, kayit, kat, sema)
        sorun = denetle(tablo, satir, sema)
        if sorun:
            reddedilenler.append({'tablo': tablo, 'neden': sorun, 'satir': satir, 'kayit': kayit})
            say[tablo]['red'] += 1
            continue
        yeni[tablo].append(satir)
    tamamlama, celiski = [], []
    tamamlanan = defaultdict(Counter)
    for (tablo, i, alan), liste in sorted(oneriler.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
        s = satirlar[tablo][i]
        mevcut_deger = s.get(alan)
        temel = {'tablo': tablo, 'makale_id': s.get('makale_id'), 'satir_no': s.get('satir_no'), 'alan': alan}
        degerler = []
        for d, _ in liste:
            if not any(_ayni(d, x) for x in degerler):
                degerler.append(d)
        if mevcut_deger is not None:
            farkli = [d for d in degerler if not _ayni(d, mevcut_deger)]
            if farkli:
                celiski.append({**temel, 'neden': 'mevcut_farkli', 'mevcut': mevcut_deger, 'onerilen': farkli,
                                'kanit_cumleler': [k.get('kanit_cumle') for _, k in liste]})
                say[tablo]['celiski'] += 1
            continue
        if _elle_anahtar(tablo, s.get('makale_id'), s.get('satir_no'), alan) in (elle_red or set()):
            say['_elle']['reddedilen'] += 1
            reddedilenler.append({**temel, 'neden': 'elle_red', 'onerilen': degerler})
            continue
        if len(degerler) > 1:
            celiski.append({**temel, 'neden': 'farkli_degerler', 'mevcut': None, 'onerilen': degerler,
                            'kanit_cumleler': [k.get('kanit_cumle') for _, k in liste]})
            say[tablo]['celiski'] += 1
            continue
        s[alan] = degerler[0]
        tamamlanan[tablo][alan] += 1
        tamamlama.append({**temel, 'eski': None, 'yeni': degerler[0], 'kanit_cumle': liste[0][1].get('kanit_cumle')})
    for tablo, ek in yeni.items():
        satirlar[tablo].extend(ek)
    ozet = {}
    for kat in KATEGORI.values():
        t = kat['tablo']
        ozet[t] = {'mevcut_satir': len(mevcut.get(t) or []), 'toplam_satir': len(satirlar[t]),
                   'tamamlanan_alan': dict(tamamlanan[t]), 'yeni_satir': len(yeni[t]),
                   'celiski': say[t]['celiski'], 'red': say[t]['red'], 'tekrar_atlanan': say[t]['tekrar']}
    ozet['elle_reddedilen'] = say['_elle']['reddedilen']
    ozet['makale_id_yok'] = sum(1 for r in reddedilenler if r['neden'] == 'makale_id_yok')
    ozet['kategori_disi_red'] = sum(1 for r in reddedilenler if r['neden'] == 'kategori_ya_da_varlik_id_yok')
    return {'iliski': {'satirlar': satirlar, 'ozet': ozet}, 'tamamlama': tamamlama, 'celiski': celiski,
            'reddedilenler': reddedilenler, 'ozet': ozet}


def yaz(sonuc, cikti=CIKTI):
    cikti = Path(cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    for ad in ('iliski', 'tamamlama', 'celiski', 'reddedilenler', 'ozet'):
        (cikti / f'{ad}.json').write_text(json.dumps(sonuc[ad], ensure_ascii=False, indent=1, default=str),
                                          encoding='utf-8')


def main(argv=None, baglanti_fabrikasi=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    kaynak = ap.add_mutually_exclusive_group(required=True)
    kaynak.add_argument('--mysql', help='mevcut satırların okunacağı veritabanı (yalnız SELECT)')
    kaynak.add_argument('--mevcut-iliski', help="normal_iliski JSON ('satirlar' anahtarlı)")
    ap.add_argument('--girdi', default=str(GIRDI))
    ap.add_argument('--cikti', default=str(CIKTI))
    ap.add_argument('--elle-kararlar', default=str(ELLE_KARARLAR), help='yapılmayacak tamamlamalar (elle karar)')
    args = ap.parse_args(argv)
    eslesen = json.loads(Path(args.girdi).read_text(encoding='utf-8'))
    if args.mysql:
        from src.normal_karsilastir import mysqlden
        if baglanti_fabrikasi is None:
            from src.database import get_connection as baglanti_fabrikasi
        conn = baglanti_fabrikasi()
        try:
            mevcut = mysqlden(conn, args.mysql)
        finally:
            conn.close()
    else:
        mevcut = json.loads(Path(args.mevcut_iliski).read_text(encoding='utf-8'))['satirlar']
    from src.normal_sema import beklenen_sema
    sonuc = birlestir(eslesen, mevcut, beklenen_sema()['tablolar'], elle_red=elle_kararlar_oku(args.elle_kararlar))
    yaz(sonuc, args.cikti)
    print(json.dumps(sonuc['ozet'], ensure_ascii=False, indent=1))
    return sonuc['ozet']


if __name__ == '__main__':
    main()
