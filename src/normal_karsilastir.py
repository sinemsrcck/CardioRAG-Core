"""İki normal şema çıktısını (bizim sistem / diğer sistem) karşılaştırır. Hiçbir taraf referans değildir.

Ortak iç biçim: {tablo: [satır dict]} — makaleler + 4 sözlük + 5 ilişki tablosu.
Okuyucular: SQL dump (INSERT'ler), normal-sozluk-v1 JSON (+ normal_iliski 'satirlar'), MySQL (yalnız SELECT).

Varlık eşleştirme ID kullanmaz: önce anahtar(ad_en), eşleşmeyenlerde anahtar(ad_tr); tek-tek ve deterministik.
ICD-10 tek başına eşleşme sayılmaz; eşleşmeyen varlıklarda ortak ICD ayrıca raporlanır.
Rapor "örtüşme / uyum" dilindedir; doğruluk / precision / recall hesaplanmaz.

Kullanım:
    python -m src.normal_karsilastir sozluk --bizim-json <sozluk.json> --diger-sql sql/kardiyo_tam_metin_6_normal.sql
                                             --cikti-dizini data/review/karsilastirma
"""
import csv
import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from src import normal_sema as NS
from src.normal_iliski import ILISKI_TABLOLARI
from src.normal_sozluk import anahtar

SOZLUK = tuple(NS.SOZLUK_TABLOLARI)                       # hastalik, semptom, tani, tedavi
TABLOLAR = ('makaleler',) + SOZLUK + tuple(ILISKI_TABLOLARI)
SOZLUK_BICIMI = 'normal-sozluk-v1'
ATILAN = {'kaynak_adaylar', 'yuzey_bicimleri'}
EK_ALAN = {'hastalik': ('icd10',), 'semptom': (), 'tani': ('tur',), 'tedavi': ('tur',)}
IDENT = re.compile(r'^[A-Za-z0-9_]+$')
INT_TIP = re.compile(r'^(?:tiny|small|medium|big)?int\b', re.I)


def bos():
    return {t: [] for t in TABLOLAR}


# ---------------------------------------------------------------------------
# Okuyucular
# ---------------------------------------------------------------------------

def sql_dosyasindan(yol):
    """Diğer sistemin SQL dump'ındaki INSERT'ler. Tamsayı sütunlar dump'ın kendi CREATE TABLE tiplerine göre int olur."""
    kaynak = NS.kaynak_oku(yol)
    sema = {t: NS.tablo_semasi(st) for t, st in kaynak['tablolar']}
    out = bos()
    for tablo in TABLOLAR:
        tipler = {c['ad']: c['tip'] for c in (sema.get(tablo) or {}).get('sutunlar', [])}
        for st in kaynak['insertler'].get(tablo, []):
            m = NS.INSERT_RE.match(st)
            cols = [c.strip(' `') for c in m.group(2).split(',')]
            for row in NS._degerler(m.group(3)):
                out[tablo].append({c: (int(v) if v is not None and INT_TIP.match(tipler.get(c, '')) else v)
                                   for c, v in zip(cols, row)})
    return out


def json_dosyalarindan(sozluk_json, iliski_json=None):
    """normal-sozluk-v1 listeleri (kaynak_adaylar / yuzey_bicimleri atılır) + varsa normal_iliski çıktısının 'satirlar'ı."""
    data = json.loads(Path(sozluk_json).read_text(encoding='utf-8'))
    if data.get('arayuz_surumu') != SOZLUK_BICIMI:
        raise ValueError(f"{sozluk_json}: arayuz_surumu {data.get('arayuz_surumu')!r}, beklenen {SOZLUK_BICIMI!r}")
    out = bos()
    for t in SOZLUK:
        out[t] = [{k: v for k, v in it.items() if k not in ATILAN} for it in data.get(t) or []]
    if iliski_json:
        satirlar = json.loads(Path(iliski_json).read_text(encoding='utf-8')).get('satirlar') or {}
        for t in ILISKI_TABLOLARI:
            out[t] = [dict(r) for r in satirlar.get(t) or []]
    return out


def mysqlden(conn, db):
    """Aktarımdan sonra bir veritabanı: tablo başına yalnız SELECT * (salt okuma)."""
    if not IDENT.match(db or ''):
        raise ValueError(f'geçersiz veritabanı adı: {db!r}')
    out = bos()
    cur = conn.cursor(dictionary=True)
    try:
        for t in TABLOLAR:
            cur.execute(f'SELECT * FROM `{db}`.`{t}`')
            out[t] = [dict(r) for r in cur.fetchall()]
    finally:
        cur.close()
    return out


# ---------------------------------------------------------------------------
# Eşleştirme ve karşılaştırma
# ---------------------------------------------------------------------------

def _sira(tur, r):
    """Tarafa bağlı olmayan deterministik sıra (ID yalnız son eşitlik bozucu)."""
    return (r.get('ad_en') or '', r.get('ad_tr') or '', *[str(r.get(k) or '') for k in EK_ALAN[tur]],
            str(r.get(NS.SOZLUK_TABLOLARI[tur])))


def eslestir(tur, bizim, diger):
    """Tek-tek eşleşme. Dönüş: ([(yol, bizim_satir, diger_satir)], yalniz_bizde, yalniz_diger)."""
    kalan_b = sorted(bizim, key=lambda r: _sira(tur, r))
    kalan_d = sorted(diger, key=lambda r: _sira(tur, r))
    ortak = []
    for yol in ('ad_en', 'ad_tr'):
        gb, gd = defaultdict(list), defaultdict(list)
        for r in kalan_b:
            if r.get(yol):
                gb[anahtar(r[yol])].append(r)
        for r in kalan_d:
            if r.get(yol):
                gd[anahtar(r[yol])].append(r)
        eslesen_b, eslesen_d = set(), set()
        for k in sorted(set(gb) & set(gd)):
            for b, d in zip(gb[k], gd[k]):                  # aynı anahtarda birden çoksa sıraya göre tek-tek
                ortak.append((yol, b, d))
                eslesen_b.add(id(b))
                eslesen_d.add(id(d))
        kalan_b = [r for r in kalan_b if id(r) not in eslesen_b]
        kalan_d = [r for r in kalan_d if id(r) not in eslesen_d]
    return ortak, kalan_b, kalan_d


def _farklar(tur, b, d):
    return [k for k in ('ad_en', 'ad_tr', *EK_ALAN[tur]) if (b.get(k) or None) != (d.get(k) or None)]


def icd_ozeti(ortak):
    out = {'ikisinde_ayni': 0, 'farkli': 0, 'yalniz_bizde_dolu': 0, 'yalniz_digerde_dolu': 0, 'ikisinde_bos': 0}
    for _, b, d in ortak:
        x, y = b.get('icd10') or None, d.get('icd10') or None
        key = ('ikisinde_bos' if x is None and y is None else 'yalniz_digerde_dolu' if x is None else
               'yalniz_bizde_dolu' if y is None else 'ikisinde_ayni' if x == y else 'farkli')
        out[key] += 1
    return out


def icd_eslesmeyenler(yalniz_b, yalniz_d):
    """Ad ile eşleşmeyen ama aynı ICD-10 kodunu taşıyan varlıklar (eşleşme sayılmaz, bilgi amaçlı)."""
    gb, gd = defaultdict(list), defaultdict(list)
    for r in yalniz_b:
        if r.get('icd10'):
            gb[r['icd10']].append(r.get('ad_en'))
    for r in yalniz_d:
        if r.get('icd10'):
            gd[r['icd10']].append(r.get('ad_en'))
    return [{'icd10': k, 'bizde': sorted(gb[k], key=str), 'digerde': sorted(gd[k], key=str)}
            for k in sorted(set(gb) & set(gd))]


def _oran(pay, payda):
    return round(pay / payda, 4) if payda else None


def sozluk_karsilastir(bizim, diger):
    """Tür başına sözlük örtüşmesi. Dönüş: {'ozet': {...}, 'satirlar': {tür: [csv satırı]}}."""
    ozet, satirlar = {'not': 'Örtüşme / uyum raporu; hiçbir taraf referans değildir.', 'turler': {}}, {}
    for tur in SOZLUK:
        ortak, yb, yd = eslestir(tur, bizim.get(tur) or [], diger.get(tur) or [])
        alan_farki = defaultdict(int)
        rows = []
        for yol, b, d in ortak:
            fark = _farklar(tur, b, d)
            for f in fark:
                alan_farki[f] += 1
            rows.append(_csv_satiri(tur, 'ortak', yol, b, d, fark))
        rows += [_csv_satiri(tur, 'yalniz_bizde', None, b, None, []) for b in yb]
        rows += [_csv_satiri(tur, 'yalniz_digerde', None, None, d, []) for d in yd]
        nb, nd = len(bizim.get(tur) or []), len(diger.get(tur) or [])
        t = {'bizde': nb, 'digerde': nd, 'ortak': len(ortak),
             'ortak_yol': {y: sum(1 for o in ortak if o[0] == y) for y in ('ad_en', 'ad_tr')},
             'yalniz_bizde': len(yb), 'yalniz_digerde': len(yd),
             'ortusme_bizim_icinde': _oran(len(ortak), nb), 'ortusme_diger_icinde': _oran(len(ortak), nd),
             'ortaklarda_alan_farki': {k: alan_farki.get(k, 0) for k in ('ad_en', 'ad_tr', *EK_ALAN[tur])},
             'ortaklarda_tam_uyum': sum(1 for r in rows if r['durum'] == 'ortak' and not r['farklar'])}
        if tur == 'hastalik':
            t['icd10'] = icd_ozeti(ortak)
            t['icd10_ortak_ad_eslesmeyen'] = icd_eslesmeyenler(yb, yd)
        ozet['turler'][tur] = t
        satirlar[tur] = rows
    return {'ozet': ozet, 'satirlar': satirlar}


def _csv_satiri(tur, durum, yol, b, d, fark):
    idcol = NS.SOZLUK_TABLOLARI[tur]
    row = {'durum': durum, 'eslesme_yolu': yol or ''}
    for ad, r in (('bizim', b), ('diger', d)):
        r = r or {}
        row[f'{ad}_id'] = r.get(idcol, '')
        for k in ('ad_en', 'ad_tr', *EK_ALAN[tur]):
            row[f'{ad}_{k}'] = r.get(k) or ''
    row['farklar'] = ';'.join(fark)
    return row


# ---------------------------------------------------------------------------
# Çıktı ve CLI
# ---------------------------------------------------------------------------

def kosu_dizini(kok, simdi=None):
    """Zaman damgalı yeni alt klasör; var olanı ezmez (aynı saniyede ikinci koşu -2, -3 … alır)."""
    kok = Path(kok)
    damga = (simdi or datetime.now()).strftime('%Y%m%d-%H%M%S')
    for i in range(1, 1000):
        d = kok / (damga if i == 1 else f'{damga}-{i}')
        try:
            d.mkdir(parents=True, exist_ok=False)
            return d
        except FileExistsError:
            continue
    raise RuntimeError(f'{kok}: yeni koşu klasörü oluşturulamadı')


def yaz(sonuc, kok, kaynaklar=None, simdi=None):
    d = kosu_dizini(kok, simdi)
    ozet = {**sonuc['ozet'], 'kaynaklar': kaynaklar or {}}
    (d / 'ozet.json').write_text(json.dumps(ozet, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for tur, rows in sonuc['satirlar'].items():
        alanlar = ['durum', 'eslesme_yolu', 'bizim_id', 'diger_id']
        for k in ('ad_en', 'ad_tr', *EK_ALAN[tur]):
            alanlar += [f'bizim_{k}', f'diger_{k}']
        alanlar.append('farklar')
        with open(d / f'{tur}.csv', 'w', encoding='utf-8-sig', newline='') as f:   # BOM: Excel UTF-8'i tanır
            w = csv.DictWriter(f, fieldnames=alanlar)
            w.writeheader()
            w.writerows(rows)
    return d


def main(argv=None, log=print):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_karsilastir')
    sub = p.add_subparsers(dest='komut', required=True)
    s = sub.add_parser('sozluk', help='sözlük örtüşmesi (bizim JSON / diğer SQL dump)')
    s.add_argument('--bizim-json', required=True)
    s.add_argument('--bizim-iliski-json')
    s.add_argument('--diger-sql', required=True)
    s.add_argument('--cikti-dizini', default='data/review/karsilastirma')
    args = p.parse_args(argv)
    bizim = json_dosyalarindan(args.bizim_json, args.bizim_iliski_json)
    diger = sql_dosyasindan(args.diger_sql)
    sonuc = sozluk_karsilastir(bizim, diger)
    d = yaz(sonuc, args.cikti_dizini, {'bizim': str(args.bizim_json), 'diger': str(args.diger_sql)})
    log(json.dumps({t: {k: v[k] for k in ('bizde', 'digerde', 'ortak', 'yalniz_bizde', 'yalniz_digerde')}
                    for t, v in sonuc['ozet']['turler'].items()}, ensure_ascii=False))
    log(f'çıktı: {d}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
