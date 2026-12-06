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
import unicodedata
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

_DUMP_CREATE = re.compile(r'^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?\s*\((.*)\)[^)]*$', re.S | re.I)
_DUMP_INSERT = re.compile(r'^INSERT\s+(?:IGNORE\s+)?INTO\s+`?(\w+)`?\s*(?:\(([^)]*)\))?\s*VALUES\s*(.*)$', re.S | re.I)
_KISIT = re.compile(r'^(PRIMARY|UNIQUE|KEY|INDEX|CONSTRAINT|FOREIGN|CHECK|FULLTEXT|SPATIAL)\b', re.I)
_SUTUN = re.compile(r'^`?(\w+)`?\s+(\w+)')


def _isimler(s):
    return tuple(c.strip(' `') for c in s.split(','))


def dump_semasi(stmt):
    """CREATE TABLE -> {'sutunlar': [ad], 'tipler': {ad: tip}, 'not_null': {ad}, 'pk': (..), 'fk': [(cols, tablo,
    cols)]}. Biçimden bağımsız: backtick isteğe bağlı, sütun özellikleri (CHARACTER SET, COLLATE, DEFAULT …) yok
    sayılır, kısıt satırları sütun sayılmaz. normal_sema.tablo_semasi'nın katı denetimi burada aranmaz."""
    m = _DUMP_CREATE.match(stmt)
    sema = {'ad': m.group(1), 'sutunlar': [], 'tipler': {}, 'not_null': set(), 'pk': (), 'fk': []}
    for parca in NS._ust_duzey_bol(m.group(2)):
        p = parca.strip()
        if _KISIT.match(p):
            if re.match(r'PRIMARY\s+KEY', p, re.I):
                sema['pk'] = _isimler(re.search(r'\((.*?)\)', p).group(1))
            fm = re.search(r'FOREIGN\s+KEY\s*\((.*?)\)\s*REFERENCES\s+`?(\w+)`?\s*\((.*?)\)', p, re.I)
            if fm:
                sema['fk'].append((_isimler(fm.group(1)), fm.group(2), _isimler(fm.group(3))))
            continue
        cm = _SUTUN.match(p)
        if not cm:
            continue
        ad, tip = cm.group(1), cm.group(2).lower()
        sema['sutunlar'].append(ad)
        sema['tipler'][ad] = tip
        if re.search(r'\bNOT\s+NULL\b', p, re.I):
            sema['not_null'].add(ad)
        if re.search(r'\bPRIMARY\s+KEY\b', p, re.I):
            sema['pk'] = (ad,)
    sema['not_null'] |= set(sema['pk'])
    return sema


def dump_oku(yol, tablolar=None):
    """Bir SQL dosyasındaki tablolar ve satırlar: (şemalar {tablo: dump_semasi}, satırlar {tablo: [dict]}).
    mysqldump (sütun listesiz INSERT, sütun özellikli DDL) ve el yazımı dosya (sütun listeli INSERT, backtick'siz DDL)
    aynı okunur. Sütun listesiz INSERT'te sıra tablonun CREATE TABLE'ından gelir; değer sayısı tutmazsa hata.
    Tamsayı sütunlar int olur. tablolar verilirse yalnız onlar."""
    semalar, satirlar = {}, defaultdict(list)
    for st in NS.ifadeler(Path(yol).read_text(encoding='utf-8')):
        if m := _DUMP_CREATE.match(st):
            semalar[m.group(1)] = dump_semasi(st)
            continue
        m = _DUMP_INSERT.match(st)
        if not m or (tablolar is not None and m.group(1) not in tablolar):
            continue
        tablo = m.group(1)
        sema = semalar.get(tablo) or {'sutunlar': [], 'tipler': {}}
        cols = _isimler(m.group(2)) if m.group(2) else tuple(sema['sutunlar'])
        if not cols:
            raise NS.NormalSemaHatasi(f'{yol}: {tablo} INSERT sütun listesiz ve CREATE TABLE önce gelmiyor')
        for row in NS._degerler(m.group(3)):
            if len(row) != len(cols):
                raise NS.NormalSemaHatasi(f'{yol}: {tablo} {len(cols)} sütun, {len(row)} değer')
            satirlar[tablo].append({c: (int(v) if v is not None and INT_TIP.match(sema['tipler'].get(c, '')) else v)
                                    for c, v in zip(cols, row)})
    if not semalar:
        raise NS.NormalSemaHatasi(f'{yol}: CREATE TABLE bulunamadı')
    return semalar, dict(satirlar)


def sql_dosyasindan(yol):
    """SQL dump'ındaki karşılaştırma tabloları (TABLOLAR). Tamsayı sütunlar dump'ın kendi CREATE TABLE tiplerine göre
    int olur; mysqldump ve sütun listeli el yazımı dosyalar aynı okunur (dump_oku)."""
    _, satirlar = dump_oku(yol, set(TABLOLAR))
    out = bos()
    for tablo in TABLOLAR:
        out[tablo] = satirlar.get(tablo, [])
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


# ---------------------------------------------------------------------------
# İlişki karşılaştırması
# ---------------------------------------------------------------------------

VARLIK_SUTUNU = {'hastalik_id': 'hastalik', 'semptom_id': 'semptom', 'tani_id': 'tani', 'tedavi_id': 'tedavi'}
ANA_VARLIK = {'makale_hastalik': ('hastalik_id',), 'hastalik_semptom': ('semptom_id',), 'hastalik_tani': ('tani_id',),
              'hastalik_tedavi': ('tedavi_id',), 'sonuc': ()}   # eşleşme anahtarındaki varlıklar (sonuc: yalnız kanıt)
SONUC_BAGLANTI = ('tedavi_id', 'tani_id')                      # sonuc'ta alan uyumu + çift seçimi önceliği
SAYISAL = ('deger', 'ci95', 'p')
KANIT_ICERME_EN_KISA = 20       # içerme eşleşmesinde kısa olan kanıtın en az uzunluğu (normalize karakter)
TIRE = re.compile(r'[‐-―−]')


def varlik_anahtarlari(bizim, diger):
    """Sözlük eşleşmesinden ortak varlık anahtarları: ({tür: {bizim_id: anahtar}}, {tür: {diger_id: anahtar}}, adlar).
    Ortak varlıklar iki tarafta aynı anahtarı alır; eşleşmeyenler yalnız kendi tarafında geçerli bir anahtar alır."""
    kb, kd, adlar = {}, {}, {}
    for tur in SOZLUK:
        idcol = NS.SOZLUK_TABLOLARI[tur]
        ortak, yb, yd = eslestir(tur, bizim.get(tur) or [], diger.get(tur) or [])
        kb[tur], kd[tur] = {}, {}
        for _, b, d in ortak:
            k = f"{tur}:{'|'.join(sorted({anahtar(b.get('ad_en') or b.get('ad_tr') or ''), anahtar(d.get('ad_en') or d.get('ad_tr') or '')}))}"
            kb[tur][b[idcol]], kd[tur][d[idcol]] = k, k
            adlar[k] = b.get('ad_en') or d.get('ad_en') or b.get('ad_tr')
        for taraf, kalan, hedef in (('b', yb, kb), ('d', yd, kd)):
            for r in kalan:
                k = f'{tur}:yalniz-{taraf}:{r[idcol]}'
                hedef[tur][r[idcol]] = k
                adlar[k] = r.get('ad_en') or r.get('ad_tr')
    return kb, kd, adlar


def kanit_normalize(s):
    s = unicodedata.normalize('NFKC', s or '').casefold()
    return re.sub(r'[\W_]+', ' ', s).strip()


def kanit_uyumu(a, b):
    """'esit' | 'icerme' | None (normalize kanıtlar)."""
    if not a or not b:
        return None
    if a == b:
        return 'esit'
    kisa, uzun = sorted((a, b), key=len)
    return 'icerme' if len(kisa) >= KANIT_ICERME_EN_KISA and kisa in uzun else None


def sayi_normalize(v):
    """'0,36' = '0.36'; boşluk ve % atılır; tireler birleşir. Dönüş: karşılaştırılabilir demet ya da None."""
    if v is None:
        return None
    s = TIRE.sub('-', str(v)).replace('%', '').replace(' ', '').replace(' ', '').replace(',', '.')
    if not s:
        return None
    parca = re.findall(r'[<>≤≥=]|\d+(?:\.\d+)?|[A-Za-z]+', s)
    return tuple(float(p) if p[0].isdigit() else p.lower() for p in parca) or (s,)


def _durum(x, y):
    if x is None and y is None:
        return 'ikisinde_bos'
    if x is None or y is None:
        return 'birinde_bos'
    return 'ayni' if x == y else 'farkli'


def _sayfalar(v):
    return frozenset(re.findall(r'\d+', str(v))) if v not in (None, '') else None


def _metin(v):
    return v.strip() if isinstance(v, str) and v.strip() else (None if v in (None, '') else v)


def alan_uyumu(tablo, b, d):
    out = {'kanit_sayfa': _durum(_sayfalar(b.get('kanit_sayfa')), _sayfalar(d.get('kanit_sayfa'))),
           'baglam': _durum(_metin(b.get('baglam')), _metin(d.get('baglam')))}
    if tablo != 'makale_hastalik':
        out['hastalik'] = _durum(b['_v'].get('hastalik_id'), d['_v'].get('hastalik_id'))
    if tablo == 'sonuc':
        for c in SONUC_BAGLANTI:                             # tedavi / tani bağlantısı: hastalık bağlantısı gibi
            out[VARLIK_SUTUNU[c]] = _durum(b['_v'].get(c), d['_v'].get(c))
        for k in SAYISAL:
            out[k] = _durum(sayi_normalize(b.get(k)), sayi_normalize(d.get(k)))
        for k in ('etki_turu', 'yon'):
            out[k] = _durum(_metin(b.get(k)), _metin(d.get(k)))
    return out


def _hazirla(tablo, satirlar, anahtarlar):
    out = []
    for r in satirlar:
        v = {c: (anahtarlar[VARLIK_SUTUNU[c]].get(r[c]) if r.get(c) is not None else None)
             for c in VARLIK_SUTUNU if c in r or c in ANA_VARLIK[tablo]}
        out.append({**r, '_v': v, '_k': kanit_normalize(r.get('kanit_cumle')),
                    '_ana': tuple(v.get(c) for c in ANA_VARLIK[tablo])})
    return out


def _imza(r):
    """Tarafa bağlı olmayan satır imzası (id / satir_no yok; varlıklar ortak anahtarla)."""
    yansiz = lambda v: 'yalniz' if v and ':yalniz-' in v else v           # taraf etiketi sıraya girmesin
    return json.dumps([r['_k'], [yansiz(v) for v in r['_ana']], sorted((k, yansiz(v)) for k, v in r['_v'].items() if v),
                       str(r.get('kanit_sayfa')), str(r.get('baglam'))], ensure_ascii=False)


def iliski_eslestir(tablo, bizim, diger):
    """Bir makale × tablo grubunda tek-tek eşleşme: aynı makale + aynı ana varlık anahtarları + kanıt eşit / içerme.
    sonuc'ta ana varlık yoktur: anahtar makale + kanıt; tedavi / tanı alan uyumu olarak raporlanır.
    Aday çiftler simetrik bir sıra anahtarıyla açgözlü seçilir. sonuc'ta önce normalize deger eşitliği, sonra
    tedavi / tanı uyumu; ardından tüm tablolarda eşit kanıt, ortak sayfa ve (aynı cümleden birden çok satır varsa)
    alanları daha çok uyan çift. olcut hiçbir aşamada kullanılmaz."""
    adaylar = []
    for i, b in enumerate(bizim):
        for j, d in enumerate(diger):
            if b['_ana'] != d['_ana']:
                continue
            uyum = kanit_uyumu(b['_k'], d['_k'])
            if uyum is None:
                continue
            sb, sd = _sayfalar(b.get('kanit_sayfa')) or frozenset(), _sayfalar(d.get('kanit_sayfa')) or frozenset()
            au = alan_uyumu(tablo, b, d)
            uyan = sum(1 for v in au.values() if v == 'ayni')                       # aynı cümlede birden çok satır
            once = ((au['deger'] != 'ayni', -sum(au[VARLIK_SUTUNU[c]] == 'ayni' for c in SONUC_BAGLANTI))
                    if tablo == 'sonuc' else ())
            sira = (*once, uyum != 'esit', 0 if sb & sd else 1, -uyan, *sorted([_imza(b), _imza(d)]),
                    *sorted([str(b.get('satir_no')), str(d.get('satir_no'))]))
            adaylar.append((sira, i, j, uyum))
    adaylar.sort(key=lambda x: x[0])
    kullanilan_b, kullanilan_d, ortak = set(), set(), []
    for _, i, j, uyum in adaylar:
        if i in kullanilan_b or j in kullanilan_d:
            continue
        kullanilan_b.add(i)
        kullanilan_d.add(j)
        ortak.append((uyum, bizim[i], diger[j]))
    return (ortak, [r for i, r in enumerate(bizim) if i not in kullanilan_b],
            [r for j, r in enumerate(diger) if j not in kullanilan_d])


def iliski_karsilastir(bizim, diger):
    """Makale × tablo bazında ilişki örtüşmesi. Dönüş: {'ozet': {...}, 'satirlar': {tablo: [csv satırı]},
    'makale_tablo': [csv satırı]}."""
    kb, kd, adlar = varlik_anahtarlari(bizim, diger)
    ozet = {'not': 'Örtüşme / uyum raporu; hiçbir taraf referans değildir. sonuc.olcut eşleşmede kullanılmaz.',
            'kanit_icerme_en_kisa': KANIT_ICERME_EN_KISA, 'tablolar': {}}
    satirlar, makale_tablo = {}, []
    for tablo in ILISKI_TABLOLARI:
        B, D = _hazirla(tablo, bizim.get(tablo) or [], kb), _hazirla(tablo, diger.get(tablo) or [], kd)
        gb, gd = defaultdict(list), defaultdict(list)
        for r in B:
            gb[r.get('makale_id')].append(r)
        for r in D:
            gd[r.get('makale_id')].append(r)
        t = {'bizde': len(B), 'digerde': len(D), 'ortak': 0, 'yalniz_bizde': 0, 'yalniz_digerde': 0,
             'eslesme': {'esit': 0, 'icerme': 0},
             'varligi_ortak_olmayan': {'bizde': sum(1 for r in B if _yalniz_varlik(r)),
                                       'digerde': sum(1 for r in D if _yalniz_varlik(r))},
             'alan_uyumu': {}, 'makaleler': {}}
        rows = []
        for makale in sorted(set(gb) | set(gd), key=str):
            ortak, yb, yd = iliski_eslestir(tablo, gb[makale], gd[makale])
            m = {'bizde': len(gb[makale]), 'digerde': len(gd[makale]), 'ortak': len(ortak),
                 'yalniz_bizde': len(yb), 'yalniz_digerde': len(yd),
                 'ortusme_bizim_icinde': _oran(len(ortak), len(gb[makale])),
                 'ortusme_diger_icinde': _oran(len(ortak), len(gd[makale]))}
            t['makaleler'][makale] = m
            makale_tablo.append({'makale_id': makale, 'tablo': tablo, **m})
            for k in ('ortak', 'yalniz_bizde', 'yalniz_digerde'):
                t[k] += m[k]
            for uyum, b, d in ortak:
                t['eslesme'][uyum] += 1
                au = alan_uyumu(tablo, b, d)
                for alan, durum in au.items():
                    t['alan_uyumu'].setdefault(alan, {'ayni': 0, 'farkli': 0, 'birinde_bos': 0, 'ikisinde_bos': 0})
                    t['alan_uyumu'][alan][durum] += 1
                rows.append(_iliski_csv(tablo, 'ortak', uyum, b, d, au, adlar))
            rows += [_iliski_csv(tablo, 'yalniz_bizde', '', b, None, {}, adlar) for b in yb]
            rows += [_iliski_csv(tablo, 'yalniz_digerde', '', None, d, {}, adlar) for d in yd]
        t['ortusme_bizim_icinde'] = _oran(t['ortak'], t['bizde'])
        t['ortusme_diger_icinde'] = _oran(t['ortak'], t['digerde'])
        ozet['tablolar'][tablo] = t
        satirlar[tablo] = rows
    return {'ozet': ozet, 'satirlar': satirlar, 'makale_tablo': makale_tablo}


def _yalniz_varlik(r):
    """Ana varlığı (sonuc'ta tedavi / tanı bağlantısı) yalnız kendi sözlüğünde olan satır."""
    degerler = r['_ana'] or tuple(r['_v'].get(c) for c in SONUC_BAGLANTI)
    return any(v and ':yalniz-' in v for v in degerler)


def _iliski_alanlari(tablo):
    alanlar = ['durum', 'makale_id', 'kanit_eslesmesi', 'varliklar', 'bizim_satir_no', 'diger_satir_no',
               'bizim_kanit_sayfa', 'diger_kanit_sayfa', 'uyum_kanit_sayfa', 'bizim_baglam', 'diger_baglam', 'uyum_baglam']
    if tablo != 'makale_hastalik':
        alanlar += ['bizim_hastalik', 'diger_hastalik', 'uyum_hastalik']
    if tablo == 'sonuc':
        for c in SONUC_BAGLANTI:
            k = VARLIK_SUTUNU[c]
            alanlar += [f'bizim_{k}', f'diger_{k}', f'uyum_{k}']
        for k in ('olcut', *SAYISAL, 'etki_turu', 'yon'):
            alanlar += [f'bizim_{k}', f'diger_{k}'] + ([f'uyum_{k}'] if k != 'olcut' else [])
    return alanlar + ['bizim_kanit_cumle', 'diger_kanit_cumle']


def _iliski_csv(tablo, durum, uyum, b, d, au, adlar):
    ref = b or d
    row = {'durum': durum, 'makale_id': ref.get('makale_id'), 'kanit_eslesmesi': uyum,
           'varliklar': '; '.join(str(adlar.get(v, v)) for v in ref['_ana'] if v)}   # sonuc: ayrı tedavi / tani sütunları
    for ad, r in (('bizim', b), ('diger', d)):
        r = r or {}
        row[f'{ad}_satir_no'] = r.get('satir_no', '')
        for k in ('kanit_sayfa', 'baglam', 'kanit_cumle', 'olcut', *SAYISAL, 'etki_turu', 'yon'):
            row[f'{ad}_{k}'] = '' if r.get(k) is None else r.get(k)
        for c in ('hastalik_id', *SONUC_BAGLANTI):
            v = (r.get('_v') or {}).get(c)
            row[f'{ad}_{VARLIK_SUTUNU[c]}'] = adlar.get(v, '') if v else ''
    for alan, durum_ in au.items():
        row[f'uyum_{alan}'] = durum_
    alanlar = _iliski_alanlari(tablo)
    return {k: row.get(k, '') for k in alanlar}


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


def _csv_yaz(yol, alanlar, rows):
    with open(yol, 'w', encoding='utf-8-sig', newline='') as f:            # BOM: Excel UTF-8'i tanır
        w = csv.DictWriter(f, fieldnames=alanlar, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def yaz(sonuc, kok, kaynaklar=None, simdi=None, iliski=None):
    """sonuc: sozluk_karsilastir çıktısı (ya da None); iliski: iliski_karsilastir çıktısı (ya da None)."""
    d = kosu_dizini(kok, simdi)
    ozet = {**(sonuc['ozet'] if sonuc else {}), **({'iliski': iliski['ozet']} if iliski else {}),
            'kaynaklar': kaynaklar or {}}
    (d / 'ozet.json').write_text(json.dumps(ozet, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for tur, rows in (sonuc['satirlar'] if sonuc else {}).items():
        alanlar = ['durum', 'eslesme_yolu', 'bizim_id', 'diger_id']
        for k in ('ad_en', 'ad_tr', *EK_ALAN[tur]):
            alanlar += [f'bizim_{k}', f'diger_{k}']
        _csv_yaz(d / f'{tur}.csv', alanlar + ['farklar'], rows)
    if iliski:
        for tablo, rows in iliski['satirlar'].items():
            _csv_yaz(d / f'iliski_{tablo}.csv', _iliski_alanlari(tablo), rows)
        _csv_yaz(d / 'iliski_makale_tablo.csv', ['makale_id', 'tablo', 'bizde', 'digerde', 'ortak', 'yalniz_bizde',
                                                 'yalniz_digerde', 'ortusme_bizim_icinde', 'ortusme_diger_icinde'],
                 iliski['makale_tablo'])
    return d


def _girdiler(args, baglanti_fabrikasi=None):
    """(bizim, diger, kaynaklar): dosyalardan ya da --mysql BIZIM_DB DIGER_DB (yalnız SELECT)."""
    if args.mysql:
        if baglanti_fabrikasi is None:
            from src.database import get_connection as baglanti_fabrikasi
        conn = baglanti_fabrikasi()
        try:
            bizim, diger = mysqlden(conn, args.mysql[0]), mysqlden(conn, args.mysql[1])
        finally:
            conn.close()
        return bizim, diger, {'bizim': f'mysql:{args.mysql[0]}', 'diger': f'mysql:{args.mysql[1]}'}
    if not args.bizim_json or not args.diger_sql:
        raise SystemExit('girdi: --bizim-json ve --diger-sql ya da --mysql BIZIM_DB DIGER_DB gerekli')
    if args.komut != 'sozluk' and not args.bizim_iliski_json:
        raise SystemExit(f'{args.komut}: dosya girdisinde --bizim-iliski-json gerekli')
    kaynaklar = {'bizim': str(args.bizim_json), 'diger': str(args.diger_sql)}
    if args.bizim_iliski_json:
        kaynaklar['bizim_iliski'] = str(args.bizim_iliski_json)
    return json_dosyalarindan(args.bizim_json, args.bizim_iliski_json), sql_dosyasindan(args.diger_sql), kaynaklar


def main(argv=None, log=print, baglanti_fabrikasi=None):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_karsilastir')
    sub = p.add_subparsers(dest='komut', required=True)
    for ad, yardim in (('sozluk', 'sözlük örtüşmesi'), ('iliski', 'ilişki tablosu örtüşmesi (makale × tablo)'),
                       ('hepsi', 'sözlük + ilişki')):
        s = sub.add_parser(ad, help=yardim)
        s.add_argument('--bizim-json')
        s.add_argument('--bizim-iliski-json')
        s.add_argument('--diger-sql')
        s.add_argument('--mysql', nargs=2, metavar=('BIZIM_DB', 'DIGER_DB'), help='iki veritabanı (yalnız SELECT)')
        s.add_argument('--cikti-dizini', default='data/review/karsilastirma')
    args = p.parse_args(argv)
    bizim, diger, kaynaklar = _girdiler(args, baglanti_fabrikasi)
    sozluk = sozluk_karsilastir(bizim, diger) if args.komut in ('sozluk', 'hepsi') else None
    iliski = iliski_karsilastir(bizim, diger) if args.komut in ('iliski', 'hepsi') else None
    d = yaz(sozluk, args.cikti_dizini, kaynaklar, iliski=iliski)
    sayilar = ('bizde', 'digerde', 'ortak', 'yalniz_bizde', 'yalniz_digerde')
    if sozluk:
        log(json.dumps({t: {k: v[k] for k in sayilar} for t, v in sozluk['ozet']['turler'].items()}, ensure_ascii=False))
    if iliski:
        log(json.dumps({t: {k: v[k] for k in sayilar} for t, v in iliski['ozet']['tablolar'].items()}, ensure_ascii=False))
    log(f'çıktı: {d}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
