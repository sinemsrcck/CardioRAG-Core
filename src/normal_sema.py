"""Ortak normalize şema (sql/kardiyo_tam_metin_6_normal.sql) için kurulum altyapısı, şema denetimi ve sözlük arayüzü.

Kaynak SQL dosyası yalnız OKUNUR ve değiştirilmez. Bu modül:
  1. Kurulum planı (kurulum_plani): dosyadaki CREATE TABLE ve CREATE VIEW ifadeleri BİREBİR (metin olarak aynen), kaynak
     sırasıyla; ardından yalnız ortak referans verisi (icd10_who, tkd_kurallari INSERT'leri aynen) ve PDF SHA-256'sı bizim
     PDF'lerimizle doğrulanan makale kimlikleri (makaleler: YALNIZ makale_id ve pdf_sha256; diğer sistemin özet / klinik
     alanları kopyalanmaz). Diğer sistemin sözlük (hastalik, semptom, tani, tedavi) ve ilişki INSERT'leri kullanılmaz.
     Plan CREATE DATABASE / USE / DROP içermez; hedef veritabanı bağlantıyla seçilir.
  2. Kurulum (kur): yalnız açıkça verilen, üretim / kaynak adı olmayan ve BOŞ bir hedef veritabanında; sonra şema denetimi.
  3. Şema denetimi (beklenen_sema, okunan_sema, sema_farklari): tablo / view kümesi, sütun adı, sırası, tipi, NULL
     olabilirliği, varsayılanı, harmanlaması, tablo motoru ve harmanlaması, PRIMARY KEY, UNIQUE ve FOREIGN KEY kısıtları
     kaynak DDL'den türetilen beklentiyle birebir karşılaştırılır; view sütunları da denetlenir.
  4. Sözlük arayüzü (sozluk_dogrula): Zehra'nın sözlük modülünün üreteceği JSON'un sözleşmesi ve denetimi.

SÖZLÜK ARAYÜZÜ (sözlük modülü -> ilişki modülü), tek JSON dosyası:
    {
      "arayuz_surumu": "normal-sozluk-v1",
      "hastalik": [{"hastalik_id": 1, "ad_tr": "...", "ad_en": "..."|null, "icd10": "I48"|null,
                    "kaynak_adaylar": ["<satir_hash>", ...], "yuzey_bicimleri": ["atrial fibrillation", ...]}],
      "semptom":  [{"semptom_id": 1, "ad_tr": "...", "ad_en": ...,             "kaynak_adaylar": [...], "yuzey_bicimleri": [...]}],
      "tani":     [{"tani_id": 1,    "ad_tr": "...", "ad_en": ..., "tur": "..."|null, "kaynak_adaylar": [...], "yuzey_bicimleri": [...]}],
      "tedavi":   [{"tedavi_id": 1,  "ad_tr": "...", "ad_en": ..., "tur": "..."|null, "kaynak_adaylar": [...], "yuzey_bicimleri": [...]}]
    }
  - id, ad_tr, ad_en, icd10, tur: hedef sözlük tablolarının sütunlarıdır (adlar ve kısıtlar şemadan; bu modül denetler).
  - kaynak_adaylar: bu varlığa eşlenen CardioRAG adaylarının satir_hash'leri (kardiyo_rag_sunum.aday_bulgular.satir_hash).
    İlişki modülü bir adayın sözlük ID'sini YALNIZ buradan alır; bir aday bir sözlük türünde en çok bir varlığa eşlenir.
  - yuzey_bicimleri: varlığın PDF metninde geçtiği biçimler (kanıttan birebir; ör. "AF", "atrial fibrillation"). İlişki
    modülü hastalık bağlantısını yalnız bir ilişki satırının KENDİ kanıtında bu biçimlerden biri geçiyorsa kurar.
  Sözlük tablolarına yazılacak satırlar yalnız id / ad_tr / ad_en / icd10 / tur'dur; kaynak_adaylar ve yuzey_bicimleri
  şemaya yazılmaz (yeni sütun yok).

    python -m src.normal_sema plan [--pdf-klasoru data/pdfs]     # kurulum planı özeti (veritabanı yok)
    python -m src.normal_sema uyarlama-plani --hedef <veritabanı>  # salt okunur DDL ve referans planı

Mevcut hedefe uyarlama: bakım penceresinde yedek alın, salt okunur önizlemeyi inceleyin, yalnız üretilen
ALTER ifadesini uygulayın ve önizlemeyi yeniden çalıştırın. MySQL DDL örtük commit yapar.
Referans DML'ini DDL'den sonra ayrı ve yeni bir bağlantıda referanslari_uyarla ile uygulayın.
"""
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KAYNAK_SQL = ROOT / 'sql' / 'kardiyo_tam_metin_6_normal.sql'
KAYNAK_DB = 'kardiyo_tam_metin_6_normal'
VARSAYILAN_HEDEF = 'kardiyo_tam_metin_6_normal_cardiorag'
YASAK_HEDEFLER = ('kardiyo_tam_metin', 'kardiyo_sunum', 'kardiyo_clinical_data', 'kardiyo_rag_sunum', KAYNAK_DB,
                  'mysql', 'sys', 'information_schema', 'performance_schema')
REFERANS_TABLOLARI = ('icd10_who', 'tkd_kurallari')
SOZLUK_TABLOLARI = {'hastalik': 'hastalik_id', 'semptom': 'semptom_id', 'tani': 'tani_id', 'tedavi': 'tedavi_id'}
ARAYUZ_SURUMU = 'normal-sozluk-v1'

# Ortak değer kümeleri: kaynak SQL'deki değerlerle birebir (testte kaynakla karşılaştırılır). Bu kümeler yalnız normalize
# şemaya yazılacak satırlar içindir; mevcut çıkarım / doğrulama modüllerinin kümeleri (clinical_validation, pilot_clinical
# vb.) bunlardan bağımsızdır ve değiştirilmez.
TANI_TUR = ('görüntüleme', 'laboratuvar / biyobelirteç', 'EKG / ritim izlemi', 'risk / prognoz skoru',
            'tanı ölçütü / eşik', 'invaziv tanı işlemi', 'fizik muayene / klinik skor', 'diğer')
TEDAVI_TUR = ('ilaç', 'girişimsel işlem', 'cihaz', 'cerrahi', 'yaşam tarzı / rehabilitasyon', 'diğer')
ROL = ('incelenen', 'arka plan')
ILISKI = ('semptom tanıda görülür', 'diğer')
YON = ('olumlu', 'olumsuz', 'nötr / anlamsız', 'belirsiz')
ETKI_TURU = ('OR', 'RR', 'HR', 'IRR', 'ortalama fark', 'oran / yüzde', 'AUC / C-istatistiği', 'korelasyon',
             'sayısal değer yok', 'diğer')
BAGLAM = ('çalışma bulgusu', 'çalışma yöntemi', 'dışlama ölçütü', 'literatür', 'öneri / kılavuz')
YOL = ('oral', 'intravenöz', 'parenteral')
# (tablo, sütun) -> izinli değerler. NULL, sütun NULL olabiliyorsa ayrıca serbesttir (şema denetimi).
DEGER_KUMELERI = {
    ('tani', 'tur'): TANI_TUR,
    ('tedavi', 'tur'): TEDAVI_TUR,
    ('hastalik_tedavi', 'rol'): ROL,
    ('hastalik_semptom', 'iliski'): ILISKI,
    ('sonuc', 'yon'): YON,
    ('sonuc', 'etki_turu'): ETKI_TURU,
    ('makale_hastalik', 'baglam'): BAGLAM,
    ('hastalik_tani', 'baglam'): BAGLAM,
    ('hastalik_tedavi', 'baglam'): BAGLAM,
    ('sonuc', 'baglam'): BAGLAM,
    ('hastalik_tedavi', 'yol'): YOL,
}


def deger_hatasi(tablo, sutun, deger):
    """Ortak değer kümesi olan bir sütunda kümede olmayan değer -> hata metni; aksi halde None (NULL serbest)."""
    kume = DEGER_KUMELERI.get((tablo, sutun))
    if kume is None or deger is None or deger in kume:
        return None
    return f'{tablo}.{sutun} {deger!r} ortak değer kümesinde yok'
IDENT = re.compile(r'^[A-Za-z0-9_]{1,64}$')
CREATE_TABLE_RE = re.compile(r'^CREATE\s+TABLE\s+`?(\w+)`?\s*\((.*)\)\s*(.*)$', re.S | re.I)
CREATE_VIEW_RE = re.compile(r'^CREATE\s+VIEW\s+`?(\w+)`?\s+AS\s+(.*)$', re.S | re.I)
INSERT_RE = re.compile(r'^INSERT\s+INTO\s+`?(\w+)`?\s*\(([^)]*)\)\s*VALUES\s*(.*)$', re.S | re.I)


class NormalSemaHatasi(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Kaynak SQL okuma
# ---------------------------------------------------------------------------

def ifadeler(text):
    """SQL metnini ifadelere böler: tek tırnaklı dizgeler (\\ kaçışı ve '' dahil) ve dizge dışındaki '--' satır yorumları
    dikkate alınır; dizge içindeki ';' ifadeyi bölmez. Dönüş: boş olmayan, kırpılmış ifadeler (';' olmadan)."""
    out, buf, i, n = [], [], 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            buf.append(c)
            if c == '\\' and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if c == "'":
                if i + 1 < n and text[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_str = False
            i += 1
            continue
        if c == "'":
            in_str = True
            buf.append(c)
        elif c == '-' and text.startswith('--', i) and (i == 0 or text[i - 1] in '\r\n' or ''.join(buf).strip() == ''
                                                        or text[i - 1] in ' \t'):
            j = text.find('\n', i)
            i = n if j < 0 else j
            continue
        elif c == ';':
            stmt = ''.join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(c)
        i += 1
    if in_str:
        raise NormalSemaHatasi('SQL metni kapanmamış dizgeyle bitiyor')
    stmt = ''.join(buf).strip()
    if stmt:
        out.append(stmt)
    return out


def _degerler(values_text):
    """VALUES sonrası (…), (…) demetleri -> [[değer, ...]]; NULL -> None, sayılar metin olarak."""
    rows, i, n = [], 0, len(values_text)
    ws = ' \t\r\n'
    while i < n:
        while i < n and values_text[i] in ws + ',':
            i += 1
        if i >= n:
            break
        if values_text[i] != '(':
            raise NormalSemaHatasi(f'beklenmeyen VALUES biçimi: {values_text[i:i + 40]!r}')
        i += 1
        row = []
        while True:
            while values_text[i] in ws:
                i += 1
            if values_text[i] == "'":
                i += 1
                buf = []
                while True:
                    c = values_text[i]
                    if c == '\\':
                        nxt = values_text[i + 1]
                        buf.append({'n': '\n', 'r': '\r', 't': '\t', '0': '\0', 'Z': '\x1a'}.get(nxt, nxt))
                        i += 2
                    elif c == "'" and values_text[i + 1:i + 2] == "'":
                        buf.append("'")
                        i += 2
                    elif c == "'":
                        i += 1
                        break
                    else:
                        buf.append(c)
                        i += 1
                row.append(''.join(buf))
            else:
                m = re.compile(r'NULL|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?').match(values_text, i)
                if not m:
                    raise NormalSemaHatasi(f'beklenmeyen değer: {values_text[i:i + 40]!r}')
                row.append(None if m.group(0) == 'NULL' else m.group(0))
                i = m.end()
            while values_text[i] in ws:
                i += 1
            if values_text[i] == ',':
                i += 1
                continue
            if values_text[i] != ')':
                raise NormalSemaHatasi(f'beklenmeyen demet sonu: {values_text[i:i + 40]!r}')
            i += 1
            break
        rows.append(row)
    return rows


def kaynak_oku(path=KAYNAK_SQL):
    """{'tablolar': [(ad, ifade)], 'viewler': [(ad, ifade)], 'insertler': {tablo: [ifade]}} (kaynak sırasıyla, aynen)."""
    out = {'tablolar': [], 'viewler': [], 'insertler': {}}
    for st in ifadeler(Path(path).read_text(encoding='utf-8')):
        if m := CREATE_TABLE_RE.match(st):
            out['tablolar'].append((m.group(1), st))
        elif m := CREATE_VIEW_RE.match(st):
            out['viewler'].append((m.group(1), st))
        elif m := INSERT_RE.match(st):
            out['insertler'].setdefault(m.group(1), []).append(st)
    if not out['tablolar']:
        raise NormalSemaHatasi(f'{path}: CREATE TABLE bulunamadı')
    return out


def dogrulanan_makaleler(kaynak, belge_kimlikleri):
    """makaleler INSERT'lerinden yalnız makale_id ve pdf_sha256; pdf_sha256 bizim PDF'lerimizin SHA-256 kümesindeyse.
    Dönüş: (doğrulanan [(makale_id, pdf_sha256)], doğrulanamayan [makale_id])."""
    ok, bad = [], []
    for st in kaynak['insertler'].get('makaleler', []):
        m = INSERT_RE.match(st)
        cols = [c.strip(' `') for c in m.group(2).split(',')]
        for row in _degerler(m.group(3)):
            rec = dict(zip(cols, row))
            sha = (rec.get('pdf_sha256') or '').lower()
            (ok.append((rec['makale_id'], sha)) if sha in belge_kimlikleri else bad.append(rec['makale_id']))
    if len({s for _, s in ok}) != len(ok) or len({m for m, _ in ok}) != len(ok):
        raise NormalSemaHatasi('makale kimliği / PDF SHA-256 eşlemesi tekil değil')
    return ok, bad


def pdf_kimlikleri(klasor):
    """Klasördeki PDF'lerin SHA-256'sı (CardioRAG document_id ile aynı formül: dosya baytlarının SHA-256'sı)."""
    return {hashlib.sha256(p.read_bytes()).hexdigest(): p.name for p in sorted(Path(klasor).glob('*.pdf'))}


# ---------------------------------------------------------------------------
# Kurulum planı ve kurulum
# ---------------------------------------------------------------------------

def hedef_denetle(hedef):
    if not IDENT.match(hedef or '') or hedef.lower() in YASAK_HEDEFLER:
        raise NormalSemaHatasi(f'geçersiz hedef veritabanı: {hedef!r} (üretim, kaynak ya da sistem veritabanı olamaz)')
    return hedef


def _sql_dize(v):
    return 'NULL' if v is None else "'" + str(v).replace('\\', '\\\\').replace("'", "\\'") + "'"


def kurulum_plani(belge_kimlikleri, path=KAYNAK_SQL):
    """Sıralı ifade listesi: SET FOREIGN_KEY_CHECKS = 0, CREATE TABLE'lar (aynen, kaynak sırası), CREATE VIEW (aynen),
    referans INSERT'leri (aynen), doğrulanan makale kimlikleri, SET FOREIGN_KEY_CHECKS = 1."""
    kaynak = kaynak_oku(path)
    plan = ['SET FOREIGN_KEY_CHECKS = 0']
    plan += [st for _, st in kaynak['tablolar']]
    plan += [st for _, st in kaynak['viewler']]
    for t in REFERANS_TABLOLARI:
        plan += kaynak['insertler'].get(t, [])
    ok, bad = dogrulanan_makaleler(kaynak, belge_kimlikleri)
    if ok:
        plan.append('INSERT INTO `makaleler` (`makale_id`, `pdf_sha256`) VALUES '
                    + ', '.join(f'({_sql_dize(m)}, {_sql_dize(s)})' for m, s in ok))
    plan.append('SET FOREIGN_KEY_CHECKS = 1')
    yasak = [st[:60] for st in plan if re.match(r'^\s*(DROP|USE|CREATE\s+(DATABASE|SCHEMA)|DELETE|UPDATE|TRUNCATE|ALTER)\b', st, re.I)]
    if yasak:
        raise NormalSemaHatasi(f'kurulum planında izin verilmeyen ifade: {yasak}')
    return {'ifadeler': plan, 'makaleler': ok, 'dogrulanamayan_makaleler': bad,
            'tablolar': [t for t, _ in kaynak['tablolar']], 'viewler': [v for v, _ in kaynak['viewler']]}


def kur(conn, hedef, belge_kimlikleri, path=KAYNAK_SQL):
    """Boş hedef veritabanına kurulum + şema denetimi. conn hedef veritabanına bağlı olmalı. DDL örtük commit yapar;
    hata olursa hiçbir şey silinmez (elle incelenir). Dönüş: {'plan': ..., 'farklar': [...]}."""
    hedef_denetle(hedef)
    cur = conn.cursor()
    try:
        cur.execute('SELECT DATABASE()')
        db = cur.fetchone()[0]
        if db != hedef:
            raise NormalSemaHatasi(f'bağlantı veritabanı {db!r}; beklenen hedef {hedef!r}')
        cur.execute('SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s', (hedef,))
        if cur.fetchone()[0]:
            raise NormalSemaHatasi(f'{hedef} boş değil; kurulum yalnız boş veritabanına yapılır (hiçbir şey silinmez)')
        plan = kurulum_plani(belge_kimlikleri, path)
        for st in plan['ifadeler']:
            cur.execute(st)
        conn.commit()
        farklar = sema_farklari(beklenen_sema(path), okunan_sema(cur, hedef))
        return {'plan': plan, 'farklar': farklar}
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# Şema denetimi
# ---------------------------------------------------------------------------

def _ust_duzey_bol(text, sep=','):
    parts, depth, buf, in_str = [], 0, [], False
    for c in text:
        if c == "'":
            in_str = not in_str
        if not in_str:
            depth += c == '('
            depth -= c == ')'
            if c == sep and depth == 0:
                parts.append(''.join(buf).strip())
                buf = []
                continue
        buf.append(c)
    if ''.join(buf).strip():
        parts.append(''.join(buf).strip())
    return parts


def _cols(text):
    return tuple(c.strip(' `') for c in text.split(','))


def tablo_semasi(stmt):
    """CREATE TABLE ifadesinden beklenen yapı."""
    m = CREATE_TABLE_RE.match(stmt)
    name, body, opts = m.group(1), m.group(2), m.group(3)
    cols, pk, uniques, fks = [], (), [], []
    for part in _ust_duzey_bol(body):
        up = part.upper()
        if up.startswith('PRIMARY KEY'):
            pk = _cols(re.search(r'\((.*)\)', part).group(1))
        elif up.startswith('UNIQUE'):
            uniques.append(_cols(re.search(r'\((.*?)\)', part).group(1)))
        elif up.startswith('FOREIGN KEY'):
            fm = re.match(r'FOREIGN\s+KEY\s*\((.*?)\)\s*REFERENCES\s+`?(\w+)`?\s*\((.*?)\)', part, re.I)
            fks.append((_cols(fm.group(1)), fm.group(2), _cols(fm.group(3))))
        elif up.startswith(('KEY ', 'INDEX ', 'CONSTRAINT ', 'CHECK')):
            raise NormalSemaHatasi(f'{name}: desteklenmeyen tablo öğesi: {part[:60]}')
        else:
            cm = re.match(r'`?(\w+)`?\s+([A-Za-z]+(?:\(\d+(?:,\d+)?\))?)(.*)$', part, re.S)
            if not cm:
                raise NormalSemaHatasi(f'{name}: sütun tanımı ayrıştırılamadı: {part[:60]}')
            rest = cm.group(3).upper()
            extra = re.sub(r'\s+', ' ', rest.replace('NOT NULL', '')).strip()
            if extra:
                raise NormalSemaHatasi(f'{name}.{cm.group(1)}: beklenmeyen sütun özelliği: {extra}')
            cols.append({'ad': cm.group(1), 'tip': cm.group(2).lower(), 'null_olamaz': 'NOT NULL' in rest})
    for c in cols:
        c['null_olamaz'] = c['null_olamaz'] or c['ad'] in pk
    engine = re.search(r'ENGINE\s*=\s*(\w+)', opts, re.I)
    coll = re.search(r'COLLATE\s*=?\s*(\w+)', opts, re.I)
    return {'sutunlar': cols, 'pk': pk, 'unique': sorted(uniques), 'fk': sorted(fks),
            'motor': engine.group(1).lower() if engine else None, 'harmanlama': coll.group(1).lower() if coll else None}


def view_sutunlari(stmt):
    """CREATE VIEW ifadesinin ilk SELECT'indeki sütun adları (AS takma adı ya da son tanımlayıcı)."""
    body = CREATE_VIEW_RE.match(stmt).group(2)
    select = re.match(r'\s*SELECT\s+(.*?)\s+FROM\s', body, re.S | re.I).group(1)
    names = []
    for part in _ust_duzey_bol(select):
        am = re.search(r'\bAS\s+`?(\w+)`?\s*$', part, re.I)
        names.append(am.group(1) if am else re.split(r'[.\s]', part.strip())[-1].strip('`'))
    return names


def beklenen_sema(path=KAYNAK_SQL):
    kaynak = kaynak_oku(path)
    return {'tablolar': {t: tablo_semasi(st) for t, st in kaynak['tablolar']},
            'viewler': {v: view_sutunlari(st) for v, st in kaynak['viewler']}}


def okunan_sema(cur, db):
    """information_schema'dan aynı biçimde yapı (yalnız okuma)."""
    cur.execute('SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION FROM information_schema.TABLES '
                'WHERE TABLE_SCHEMA = %s', (db,))
    meta = {r[0]: r[1:] for r in cur.fetchall()}
    cur.execute('SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLLATION_NAME '
                'FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME, ORDINAL_POSITION', (db,))
    cols = {}
    for t, c, _, typ, nullable, default, coll in cur.fetchall():
        cols.setdefault(t, []).append({'ad': c, 'tip': str(typ).lower(), 'null_olamaz': nullable == 'NO',
                                       'varsayilan': default, 'harmanlama': coll})
    cur.execute('SELECT tc.TABLE_NAME, tc.CONSTRAINT_NAME, tc.CONSTRAINT_TYPE, k.COLUMN_NAME, k.ORDINAL_POSITION, '
                'k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME FROM information_schema.TABLE_CONSTRAINTS AS tc '
                'JOIN information_schema.KEY_COLUMN_USAGE AS k ON k.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA '
                'AND k.TABLE_NAME = tc.TABLE_NAME AND k.CONSTRAINT_NAME = tc.CONSTRAINT_NAME '
                "WHERE tc.TABLE_SCHEMA = %s AND tc.CONSTRAINT_TYPE IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY') "
                'ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME, k.ORDINAL_POSITION', (db,))
    cons = {}
    for t, name, kind, col, _, rt, rc in cur.fetchall():
        e = cons.setdefault(t, {}).setdefault(name, {'tur': kind, 'cols': [], 'rt': rt, 'rc': []})
        e['cols'].append(col)
        if rc:
            e['rc'].append(rc)
    views = {}
    for t, (kind, _, _) in meta.items():
        if kind == 'VIEW':
            views[t] = [c['ad'] for c in cols.get(t, [])]
    tables = {}
    for t, (kind, engine, coll) in meta.items():
        if kind != 'BASE TABLE':
            continue
        c = cons.get(t, {}).values()
        tables[t] = {'sutunlar': cols.get(t, []),
                     'pk': next((tuple(e['cols']) for e in c if e['tur'] == 'PRIMARY KEY'), ()),
                     'unique': sorted(tuple(e['cols']) for e in c if e['tur'] == 'UNIQUE'),
                     'fk': sorted((tuple(e['cols']), e['rt'], tuple(e['rc'])) for e in c if e['tur'] == 'FOREIGN KEY'),
                     'motor': (engine or '').lower(), 'harmanlama': (coll or '').lower()}
    return {'tablolar': tables, 'viewler': views}


METIN_TIPLERI = ('varchar', 'char', 'text', 'longtext', 'mediumtext', 'tinytext')


def sema_farklari(beklenen, okunan):
    """Beklenen (kaynak DDL) ile okunan (hedef) arasındaki farklar; boş liste = birebir aynı."""
    farklar = []
    be, ok = beklenen['tablolar'], okunan['tablolar']
    if set(be) != set(ok):
        farklar.append(f'tablo kümesi farklı: eksik {sorted(set(be) - set(ok))}, fazla {sorted(set(ok) - set(be))}')
    if set(beklenen['viewler']) != set(okunan['viewler']):
        farklar.append(f"view kümesi farklı: {sorted(beklenen['viewler'])} / {sorted(okunan['viewler'])}")
    for v in set(beklenen['viewler']) & set(okunan['viewler']):
        if beklenen['viewler'][v] != okunan['viewler'][v]:
            farklar.append(f"{v}: view sütunları farklı: {okunan['viewler'][v]}")
    for t in sorted(set(be) & set(ok)):
        b, o = be[t], ok[t]
        bc, oc = [c['ad'] for c in b['sutunlar']], [c['ad'] for c in o['sutunlar']]
        if bc != oc:
            farklar.append(f'{t}: sütun adları / sırası farklı: {oc} (beklenen {bc})')
        for x, y in zip(b['sutunlar'], o['sutunlar']):
            if x['ad'] != y['ad']:
                continue
            if x['tip'] != y['tip']:
                farklar.append(f"{t}.{x['ad']}: tip {y['tip']} (beklenen {x['tip']})")
            if x['null_olamaz'] != y['null_olamaz']:
                farklar.append(f"{t}.{x['ad']}: NOT NULL {y['null_olamaz']} (beklenen {x['null_olamaz']})")
            if y.get('varsayilan') is not None:
                farklar.append(f"{t}.{x['ad']}: beklenmeyen varsayılan {y['varsayilan']!r}")
            if x['tip'].split('(')[0] in METIN_TIPLERI and b['harmanlama'] and (y.get('harmanlama') or '').lower() != b['harmanlama']:
                farklar.append(f"{t}.{x['ad']}: harmanlama {y.get('harmanlama')} (beklenen {b['harmanlama']})")
        for key in ('pk', 'unique', 'fk'):
            if b[key] != o[key]:
                farklar.append(f'{t}: {key} farklı: {o[key]} (beklenen {b[key]})')
        for key in ('motor', 'harmanlama'):
            if b[key] and b[key] != o[key]:
                farklar.append(f'{t}: {key} farklı: {o[key]} (beklenen {b[key]})')
    return farklar


TKD_KILAVUZ_SUTUNLARI = (
    'tkd_kilavuzunda_tercih_sayisi',
    'tkd_kilavuzunda_kacinilan_sayisi',
)
ICD_AD_DUZELTMELERI = frozenset(('U07.1', 'N18.5'))


def uyarlama_ddl(okunan, path=KAYNAK_SQL):
    """Bilinen eski veya kısmen uyarlanmış yapıda yalnız eksik TKD sütunlarını ekler."""
    beklenen = beklenen_sema(path)
    tablo = 'tkd_kurallari'
    taslak = deepcopy(okunan)
    sutunlar = taslak['tablolar'].get(tablo, {}).get('sutunlar', [])
    beklenen_sutunlar = beklenen['tablolar'][tablo]['sutunlar']
    adlar = {s['ad'] for s in sutunlar}
    eklemeler = []
    for i, sutun in enumerate(beklenen_sutunlar):
        ad = sutun['ad']
        if ad not in TKD_KILAVUZ_SUTUNLARI or ad in adlar:
            continue
        onceki = beklenen_sutunlar[i - 1]['ad']
        if onceki not in adlar:
            raise NormalSemaHatasi(f'TKD sütununun konumu doğrulanamadı: {onceki}')
        konum = next(j for j, s in enumerate(sutunlar) if s['ad'] == onceki)
        sutunlar.insert(konum + 1, dict(sutun))
        adlar.add(ad)
        eklemeler.append(f'ADD COLUMN `{ad}` INT NULL AFTER `{onceki}`')
    farklar = sema_farklari(beklenen, taslak)
    if farklar:
        raise NormalSemaHatasi('Uyarlama kapsamı dışındaki şema farkları: ' + '; '.join(farklar))
    return ['ALTER TABLE `tkd_kurallari` ' + ', '.join(eklemeler)] if eklemeler else []


def _referans_satirlari(path):
    kaynak = kaynak_oku(path)
    return {
        tablo: [dict(zip(_cols(m[2]), row))
                for st in kaynak['insertler'].get(tablo, [])
                for m in [INSERT_RE.match(st)]
                for row in _degerler(m[3])]
        for tablo in REFERANS_TABLOLARI
    }


def _referans_anahtarlari(satirlar, anahtar):
    sonuc = {}
    for satir in satirlar:
        deger = satir[anahtar]
        if not deger or deger in sonuc:
            raise NormalSemaHatasi(f'Boş veya yinelenen referans anahtarı: {anahtar}={deger!r}')
        sonuc[deger] = satir
    return sonuc


def referans_uyarlama_plani(mevcut, path=KAYNAK_SQL):
    """(SQL, parametreler) çiftleri. Fazla referanslar, eski sayaçlar ve dolu yeni sayaçlar korunur."""
    plan = []
    for tablo, satirlar in _referans_satirlari(path).items():
        anahtar = 'kod' if tablo == 'icd10_who' else 'kural'
        eski = _referans_anahtarlari(mevcut[tablo], anahtar)
        for deger, hedef in _referans_anahtarlari(satirlar, anahtar).items():
            if deger not in eski:
                sutunlar = ', '.join(f'`{s}`' for s in hedef)
                yerler = ', '.join(['%s'] * len(hedef))
                plan.append((f'INSERT INTO `{tablo}` ({sutunlar}) VALUES ({yerler})', tuple(hedef.values())))
                continue
            simdiki = eski[deger]
            if tablo == 'icd10_who':
                alanlar = ('who_adi_en', 'saglik_bakanligi_adi_tr') if deger in ICD_AD_DUZELTMELERI else ()
                alanlar = [s for s in alanlar if simdiki[s] != hedef[s]]
            else:
                alanlar = [s for s in TKD_KILAVUZ_SUTUNLARI if simdiki.get(s) is None and hedef[s] is not None]
            if alanlar:
                atamalar = ', '.join(f'`{s}` = %s' for s in alanlar)
                plan.append((f'UPDATE `{tablo}` SET {atamalar} WHERE BINARY `{anahtar}` = BINARY %s',
                             tuple(hedef[s] for s in alanlar) + (deger,)))
    return plan


def _uyarlama_oku(cur, hedef, path, *, kilitle=False):
    hedef_denetle(hedef)
    cur.execute('SELECT DATABASE()')
    if cur.fetchone()[0] != hedef:
        raise NormalSemaHatasi(f'Bağlantı uyarlama hedefini seçmemiş: {hedef!r}')
    sema = okunan_sema(cur, hedef)
    ddl = uyarlama_ddl(sema, path)
    if kilitle and ddl:
        raise NormalSemaHatasi('Önce DDL uyarlamasını ayrı olarak uygulayın')
    mevcut = {}
    for tablo in REFERANS_TABLOLARI:
        cur.execute(f'SELECT * FROM `{tablo}`' + (' FOR UPDATE' if kilitle else ''))
        mevcut[tablo] = [dict(zip(cur.column_names, r)) for r in cur.fetchall()]
    cur.execute('SELECT DISTINCT icd10 FROM hastalik WHERE icd10 IS NOT NULL')
    kullanilan = {r[0] for r in cur.fetchall()}
    var_olan = {r['kod'] for r in mevcut['icd10_who']}
    if eksik := kullanilan - var_olan:
        raise NormalSemaHatasi(f'Uyarlama öncesi eksik ICD-10 referansları: {sorted(eksik)}')
    return {'ddl': ddl, 'referans_dml': referans_uyarlama_plani(mevcut, path)}


def uyarlama_onizleme(conn, hedef, path=KAYNAK_SQL):
    """Sadece SELECT kullanarak şema ve referans işlemlerini ayrı listeler."""
    cur = conn.cursor()
    try:
        return _uyarlama_oku(cur, hedef, path)
    finally:
        cur.close()


def referanslari_uyarla(conn, hedef, path=KAYNAK_SQL):
    """DDL tamamlandıktan sonra, yazıcılar durdurulmuşken yalnız referans DML'ini uygular."""
    if conn.in_transaction:
        raise NormalSemaHatasi('Referans uyarlaması için yeni bir bağlantı kullanın')
    conn.start_transaction()
    try:
        cur = conn.cursor()
        try:
            plan = _uyarlama_oku(cur, hedef, path, kilitle=True)['referans_dml']
            for sql, parametreler in plan:
                cur.execute(sql, parametreler)
                if cur.rowcount != 1:
                    raise NormalSemaHatasi(f'Beklenmeyen referans satırı sayısı: {cur.rowcount}')
        finally:
            cur.close()
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(plan)


# ---------------------------------------------------------------------------
# Sözlük arayüzü denetimi
# ---------------------------------------------------------------------------

def sozluk_dogrula(data, icd10_kodlari, aday_hashleri=None, path=KAYNAK_SQL):
    """Sözlük JSON'unu arayüz sözleşmesine ve hedef şemanın kısıtlarına göre denetler. Dönüş: hata listesi (boş = geçerli).
    icd10_kodlari: referans icd10_who.kod kümesi; aday_hashleri: bilinen aday satir_hash kümesi (verilirse denetlenir)."""
    hatalar = []
    if data.get('arayuz_surumu') != ARAYUZ_SURUMU:
        hatalar.append(f"arayuz_surumu {data.get('arayuz_surumu')!r}, beklenen {ARAYUZ_SURUMU!r}")
    sema = beklenen_sema(path)['tablolar']
    for tablo, idcol in SOZLUK_TABLOLARI.items():
        items = data.get(tablo)
        if not isinstance(items, list):
            hatalar.append(f'{tablo}: liste yok')
            continue
        cols = {c['ad']: c for c in sema[tablo]['sutunlar']}
        izinli = set(cols) | {'kaynak_adaylar', 'yuzey_bicimleri'}
        ids, ad_tr, ad_en, eslenen = set(), set(), set(), {}
        for k, it in enumerate(items):
            yer = f'{tablo}[{k}]'
            fazla = set(it) - izinli
            if fazla:
                hatalar.append(f'{yer}: şemada olmayan alan {sorted(fazla)} (yeni sütun eklenmez)')
            for c, spec in cols.items():
                v = it.get(c)
                if spec['null_olamaz'] and (v is None or (isinstance(v, str) and not v.strip())):
                    hatalar.append(f'{yer}: {c} zorunlu')
                    continue
                if v is None:
                    continue
                m = re.match(r'(\w+)(?:\((\d+)\))?', spec['tip'])
                if m.group(1) == 'int':
                    if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                        hatalar.append(f'{yer}: {c} pozitif tamsayı olmalı')
                elif not isinstance(v, str):
                    hatalar.append(f'{yer}: {c} metin olmalı')
                elif m.group(2) and len(v) > int(m.group(2)):
                    hatalar.append(f'{yer}: {c} {len(v)} karakter (en çok {m.group(2)})')
            if it.get(idcol) in ids:
                hatalar.append(f'{yer}: {idcol} tekrar ediyor: {it.get(idcol)}')
            ids.add(it.get(idcol))
            for col, seen in (('ad_tr', ad_tr), ('ad_en', ad_en)):     # utf8mb4_bin: büyük / küçük harf duyarlı tekillik
                if it.get(col) is not None:
                    if it[col] in seen:
                        hatalar.append(f'{yer}: {col} tekrar ediyor (UNIQUE): {it[col]!r}')
                    seen.add(it[col])
            hata = deger_hatasi(tablo, 'tur', it.get('tur'))
            if hata:
                hatalar.append(f'{yer}: {hata}')
            if tablo == 'hastalik' and it.get('icd10') is not None and it['icd10'] not in icd10_kodlari:
                hatalar.append(f"{yer}: icd10 {it['icd10']!r} referans icd10_who'da yok")
            kaynak = it.get('kaynak_adaylar')
            if not isinstance(kaynak, list) or not kaynak or not all(isinstance(h, str) and re.fullmatch(r'[0-9a-f]{64}', h) for h in kaynak):
                hatalar.append(f'{yer}: kaynak_adaylar boş olmayan satir_hash listesi olmalı')
                kaynak = []
            for h in kaynak:
                if h in eslenen:
                    hatalar.append(f'{yer}: aday {h[:12]} iki varlığa eşlenmiş ({eslenen[h]}, {it.get(idcol)})')
                eslenen[h] = it.get(idcol)
                if aday_hashleri is not None and h not in aday_hashleri:
                    hatalar.append(f'{yer}: aday {h[:12]} bilinen adaylar arasında yok')
            yuzey = it.get('yuzey_bicimleri')
            if not isinstance(yuzey, list) or not yuzey or not all(isinstance(s, str) and s.strip() for s in yuzey):
                hatalar.append(f'{yer}: yuzey_bicimleri boş olmayan metin listesi olmalı')
    return hatalar


# ---------------------------------------------------------------------------
# Ortak aday okuyucu (ilişki modülü ve sözlük modülü aynı girdiyi buradan okur)
# ---------------------------------------------------------------------------

ADAY_BICIMI = 'normal-aday-v1'


def _aday_dosyasi(path):
    """Tek dosya -> (bicim, [kayıt], {document_id: makale_id}). Kaynak içerik değiştirilmez; aday dict'leri aynen döner."""
    from src.rag_aktarim import satir_hash
    d = json.loads(Path(path).read_text(encoding='utf-8'))
    if 'bicim' in d:
        if d['bicim'] != ADAY_BICIMI:
            raise NormalSemaHatasi(f"{path}: bilinmeyen aday biçimi {d['bicim']!r} (beklenen {ADAY_BICIMI!r})")
        kayitlar = d.get('adaylar')
        if not isinstance(kayitlar, list):
            raise NormalSemaHatasi(f'{path}: adaylar listesi yok')
        belgeler = {b['document_id']: b for b in d.get('belgeler', [])}
        say, gorulen = {}, set()
        for i, k in enumerate(kayitlar):
            eksik = {'satir_hash', 'document_id', 'aday', 'dogrulama'} - set(k)
            if eksik:
                raise NormalSemaHatasi(f'{path}: adaylar[{i}] eksik alan {sorted(eksik)}')
            if satir_hash(k['document_id'], k['aday']) != k['satir_hash']:
                raise NormalSemaHatasi(f"{path}: adaylar[{i}] satir_hash aday içeriğiyle uyuşmuyor ({k['satir_hash'][:12]})")
            if k['satir_hash'] in gorulen:
                raise NormalSemaHatasi(f"{path}: adaylar[{i}] satir_hash tekrar ediyor ({k['satir_hash'][:12]})")
            gorulen.add(k['satir_hash'])
            b = belgeler.get(k['document_id'])
            if b is None or k.get('makale_id') != b.get('makale_id'):
                raise NormalSemaHatasi(f"{path}: adaylar[{i}] belgeler listesiyle uyuşmuyor ({k['document_id'][:12]})")
            say[k['document_id']] = say.get(k['document_id'], 0) + 1
        if (d.get('sayilar') or {}).get('aday') != len(kayitlar) or any(b.get('aday') != say.get(doc, 0) for doc, b in belgeler.items()):
            raise NormalSemaHatasi(f'{path}: aday sayıları (sayilar / belgeler) kayıtlarla uyuşmuyor')
        return ADAY_BICIMI, kayitlar, {doc: b['makale_id'] for doc, b in belgeler.items()}
    if 'document_id' not in d or not isinstance(d.get('adaylar'), list):
        raise NormalSemaHatasi(f'{path}: tanınmayan aday dosyası (ne {ADAY_BICIMI} ne belge bazlı taslak)')
    doc = d['document_id']
    kayitlar = [{'satir_hash': satir_hash(doc, c), 'document_id': doc, 'pdf': d.get('pdf'), 'makale_id': None,
                 'aday_sirasi': i, 'bilgi_turu': c.get('bilgi_turu'), 'dogrulama': None, 'aday': c}
                for i, c in enumerate(d['adaylar'])]
    return 'taslak', kayitlar, {}


def aday_kumesi_oku(paths):
    """Ortak aday okuyucu. paths: normal-aday-v1 birleşik JSON dosyası, belge bazlı *.taslak.json dosyası ya da taslak
    klasörü (karışık verilebilir). Dönüş:
      'adaylar':   {document_id: [aday]}   (aday dict'leri kaynaktaki gibi; iliski_kur girdisi)
      'kayitlar':  [kayıt]                 (satir_hash, document_id, pdf, makale_id, aday_sirasi, bilgi_turu, dogrulama,
                                            aday; v1 kayıtları dosyadaki gibi, ek alanlarıyla birlikte, aynen)
      'dogrulama': {satir_hash: durum}     (yalnız v1 dosyalarından; taslakta doğrulama raporları ayrıca okunur)
      'makale':    {document_id: makale_id} (yalnız v1 dosyalarından)
      'bicimler':  {dosya: 'normal-aday-v1' | 'taslak'}
    Denetim: v1'de satir_hash aday içeriğinden yeniden hesaplanır, tekil olmalı ve sayılar tutmalıdır; bir belge iki
    kaynakta olamaz (satir_hash document_id'yi içerdiğinden kaynaklar arası hash tekrarı da olamaz). Sözlük modülü kaynak_adaylar için 'kayitlar'daki satir_hash'leri kullanır."""
    out = {'adaylar': {}, 'kayitlar': [], 'dogrulama': {}, 'makale': {}, 'bicimler': {}}
    kaynak_belge = {}
    for p in paths:
        path = Path(p)
        for f in (sorted(path.glob('*.taslak.json')) if path.is_dir() else [path]):
            bicim, kayitlar, makale = _aday_dosyasi(f)
            out['bicimler'][str(f)] = bicim
            for doc in dict.fromkeys(k['document_id'] for k in kayitlar):
                if kaynak_belge.setdefault(doc, str(f)) != str(f):
                    raise NormalSemaHatasi(f'aynı belge iki aday dosyasında: {doc[:12]}')
            for k in kayitlar:
                out['adaylar'].setdefault(k['document_id'], []).append(k['aday'])
                out['kayitlar'].append(k)
                if bicim == ADAY_BICIMI:
                    out['dogrulama'][k['satir_hash']] = k['dogrulama']
            out['makale'].update(makale)
    return out


def referans_icd10(path=KAYNAK_SQL):
    return {r['kod'] for r in _referans_satirlari(path)['icd10_who']}


def main(argv=None):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_sema')
    sub = p.add_subparsers(dest='komut', required=True)
    pl = sub.add_parser('plan', help='kurulum planı özeti (veritabanı bağlantısı yok)')
    pl.add_argument('--pdf-klasoru', default=str(ROOT / 'data' / 'pdfs'))
    uy = sub.add_parser('uyarlama-plani', help='mevcut hedef için salt okunur uyarlama önizlemesi')
    uy.add_argument('--hedef', required=True)
    args = p.parse_args(argv)
    if args.komut == 'uyarlama-plani':
        from src.rag_sunum_tablolari import baglanti

        conn = baglanti(hedef_denetle(args.hedef))
        try:
            print(json.dumps(uyarlama_onizleme(conn, args.hedef), ensure_ascii=False, indent=1))
        finally:
            conn.close()
        return
    plan = kurulum_plani(set(pdf_kimlikleri(args.pdf_klasoru)))
    print(json.dumps({'ifade_sayisi': len(plan['ifadeler']), 'tablolar': plan['tablolar'], 'viewler': plan['viewler'],
                      'makaleler': plan['makaleler'], 'dogrulanamayan_makaleler': plan['dogrulanamayan_makaleler']},
                     ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
