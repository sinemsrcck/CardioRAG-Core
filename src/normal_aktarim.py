"""Normalize şemaya veri aktarımı: normal-sozluk-v1 sözlüğü + normal_iliski çıktısı -> kardiyo_tam_metin_6_normal_cardiorag.

Hedef YALNIZ normal_sema.VARSAYILAN_HEDEF; şema normal_sema.kur ile kurulmuş olmalı (referans verisi ve doğrulanmış makale
kimlikleri oradan gelir). Şema değiştirilmez: DDL, DELETE, REPLACE, ON DUPLICATE KEY UPDATE yok.

Aktarım sırası şemadaki FOREIGN KEY'lerden türetilir (fk_sirasi): makaleler (yalnız metadata tamamlama) -> hastalik ->
semptom, tani, tedavi -> makale_hastalik, hastalik_semptom, hastalik_tani, hastalik_tedavi, sonuc. FOREIGN_KEY_CHECKS
açık kalır.

Makale metadata'sı YALNIZ kendi sistemimizin makaleler tablosundan (article_metadata'nın PDF'ten çıkardığı alanlar),
document_id = pdf_sha256 eşleşmesiyle: kaynak, baslik, dergi, yil, baglanti, pdf_sayfa, tam_metin; ozet_tr yalnız PDF'teki
özgün Türkçe özetse (ozet_tr_kaynak = 'orijinal'; LLM çevirisi aktarılmaz). calisma_turu, hasta_grubu, yas, cinsiyet,
konular, ana_bulgu_tr: bizde kaynaklı değer yok -> NULL. Diğer sistemin makale / klinik verisi kullanılmaz.

Ön denetim (veritabanı yok, aktarim_plani): sözlük arayüzü (normal_sema.sozluk_dogrula), ilişki satırlarının sütun / zorunlu
alan / uzunluk / ortak değer kümesi uyumu (normal_iliski.satir_denetle), satir_no, PRIMARY KEY ve UNIQUE tekilliği,
FOREIGN KEY bütünlüğü (sözlük ID'leri, doğrulanmış makale kimlikleri, referans icd10_who), metadata uzunlukları.
Aktarım (aktar): hedef adı ve bağlantının veritabanı, canlı şema = kaynak şema (sema_farklari boş), makale satırları kurulu;
tek transaction; mevcut satır aynıysa atlanır. İzinli sonuç istatistikleri ve tedavi dozu yalnız NULL ise tamamlanır.
Diğer farklar, aynı içeriğin başka satir_no ile bulunması ve UNIQUE çakışmaları hata verir; makale metadata'sı yalnız NULL alanlara yazılır (farklı dolu değer ->
hata); yazım sonrası okuma denetimi. Varsayılan prova: sonda ROLLBACK; commit yalnız yaz=True. Hata -> ROLLBACK.

    python -m src.normal_aktarim denetle --sozluk <sozluk.json> --iliski <iliski.json>          # veritabanı yok
    python -m src.normal_aktarim aktar   --sozluk <sozluk.json> --iliski <iliski.json> [--yaz]  # varsayılan prova
"""
import json
import re

from src import normal_iliski as R
from src import normal_sema as NS

HEDEF = NS.VARSAYILAN_HEDEF
ILISKI_TABLOLARI = R.ILISKI_TABLOLARI
SOZLUK_TABLOLARI = tuple(NS.SOZLUK_TABLOLARI)
YAZILABILIR = SOZLUK_TABLOLARI + ILISKI_TABLOLARI
# Kendi makaleler tablomuzdan aynen alınan alanlar (hedef sütun = kaynak sütun).
METADATA_ALANLARI = ('kaynak', 'baslik', 'dergi', 'yil', 'baglanti', 'pdf_sayfa', 'tam_metin')
NULL_ALANLAR = ('calisma_turu', 'hasta_grubu', 'yas', 'cinsiyet', 'konular', 'ana_bulgu_tr')
TAMSAYI = ('yil', 'pdf_sayfa')

_READ = re.compile(r'^\s*(?:SELECT|SHOW)\b', re.I)
_INSERT = re.compile(r'^\s*INSERT\s+INTO\s+`(\w+)`\s*\(', re.I)
_UPDATE = re.compile(r'^\s*UPDATE\s+`makaleler`\s+SET\s+[^;]+\s+WHERE\s+`makale_id`\s*=\s*%s\s*$', re.I | re.S)
_TAMAMLAMA = {'sonuc': {'etki_turu', 'deger', 'ci95', 'p'}, 'hastalik_tedavi': {'doz'}}
_SONUC_BAGLANTI = {'tedavi_id', 'tani_id'}
INCELENMIS_NULL_ALANLARI = {
    'hastalik_tani': {'ajan'},
    'hastalik_semptom': {'iliski'},
    'hastalik_tedavi': {'rol', 'yol', 'sure'},
    'sonuc': {'yon', 'etki_turu', 'deger', 'ci95'},
}
_ILISKI_UPDATE = re.compile(
    r'UPDATE `(sonuc|hastalik_tedavi|hastalik_tani|hastalik_semptom)` SET (.+)'
    r' WHERE `makale_id` = %s AND `satir_no` = %s AND (.+)'
)
_YASAK = re.compile(r'\b(?:ON\s+DUPLICATE|REPLACE|DELETE|DROP|ALTER|TRUNCATE|CREATE)\b', re.I)


def _tamamlama_sorgusu(sql, incelenmis=False):
    match = _ILISKI_UPDATE.fullmatch(sql)
    if not match:
        return False
    tablo, set_sql, where_sql = match.groups()
    alanlar = [re.fullmatch(r'`(\w+)` = %s', parca) for parca in set_sql.split(', ')]
    if not all(alanlar):
        return False
    adlar = [alan[1] for alan in alanlar]
    izinli = _TAMAMLAMA.get(tablo, set()) | (_SONUC_BAGLANTI if tablo == 'sonuc' else set())
    if incelenmis:
        izinli = INCELENMIS_NULL_ALANLARI.get(tablo, set())
    return (len(set(adlar)) == len(adlar) and set(adlar) <= izinli
            and where_sql == ' AND '.join(f'`{alan}` IS NULL' for alan in adlar))


class AktarimHatasi(RuntimeError):
    pass


class HedefBaglantisi:
    """SELECT / SHOW, düz INSERT, makale metadata ve izinli NULL alanlar için korumalı UPDATE.
    commit() yalnız izinle."""

    def __init__(self, conn, commit_izni=False, incelenmis_null=False):
        self._conn, self._commit_izni = conn, commit_izni
        self._incelenmis_null = incelenmis_null

    def cursor(self, *args, **kwargs):
        inner = self._conn.cursor(*args, **kwargs)
        incelenmis = self._incelenmis_null

        class Imlec:
            def execute(self, sql, params=None):
                text = str(sql)
                m = _INSERT.match(text)
                ok = (_READ.match(text) or (not incelenmis and ((m and m.group(1) in YAZILABILIR) or _UPDATE.match(text)))
                      or _tamamlama_sorgusu(text, incelenmis)) and not (
                    (incelenmis and ';' in text) or (not _READ.match(text) and _YASAK.search(text)))
                if not ok:
                    raise AktarimHatasi(f'hedef bağlantısında izin verilmeyen ifade: {text[:70]!r}')
                return inner.execute(sql, params) if params is not None else inner.execute(sql)

            def __getattr__(self, name):
                return getattr(inner, name)

        return Imlec()

    def commit(self):
        if not self._commit_izni:
            raise AktarimHatasi('commit yalnız --yaz ile')
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()


# ---------------------------------------------------------------------------
# Sıra ve plan (veritabanı yok)
# ---------------------------------------------------------------------------

def fk_sirasi(sema):
    """Şemadaki FOREIGN KEY'lere göre topolojik sıra (bağımlılıklar önce; eşitlikte kaynak sırası)."""
    kalan, sira = list(sema), []
    while kalan:
        hazir = [t for t in kalan if all(ref in sira or ref == t for _, ref, _ in sema[t]['fk'])]
        if not hazir:
            raise AktarimHatasi(f'FOREIGN KEY döngüsü: {kalan}')
        sira.append(hazir[0])
        kalan.remove(hazir[0])
    return sira


def _int(v):
    return int(v) if v is not None and not isinstance(v, bool) else v


def makale_metadata(kaynak_makaleler, makale_eslesme, sema):
    """Kendi makaleler satırlarımız ({document_id, kaynak, ...}) -> ([{makale_id, pdf_sha256, alanlar}], hatalar,
    uyarilar). Uyarı: kendi tablomuzda karşılığı olmayan makale (metadata NULL kalır)."""
    cols = {c['ad']: c for c in sema['makaleler']['sutunlar']}
    by_doc = {}
    for r in kaynak_makaleler:
        if r.get('document_id') in by_doc:
            raise AktarimHatasi(f"kendi makaleler tablosunda aynı document_id iki kez: {r['document_id'][:12]}")
        by_doc[r.get('document_id')] = r
    out, hatalar, uyarilar = [], [], []
    for doc, mid in sorted(makale_eslesme.items(), key=lambda x: x[1]):
        r = by_doc.get(doc)
        if r is None:
            uyarilar.append(f'{mid}: kendi makaleler tablomuzda bu PDF SHA-256 yok (metadata NULL kalır)')
            continue
        alanlar = {k: (_int(r.get(k)) if k in TAMSAYI else r.get(k)) for k in METADATA_ALANLARI}
        alanlar['ozet_tr'] = r.get('ozet_tr') if r.get('ozet_tr_kaynak') == 'orijinal' else None
        for k, v in alanlar.items():
            m = re.match(r'(\w+)(?:\((\d+)\))?', cols[k]['tip'])
            if v is not None and m.group(2) and len(str(v)) > int(m.group(2)):
                hatalar.append(f'{mid}: {k} {len(str(v))} karakter (en çok {m.group(2)}; kırpma yapılmaz)')
        out.append({'makale_id': mid, 'pdf_sha256': doc, 'alanlar': {k: v for k, v in alanlar.items() if v is not None}})
    return out, hatalar, uyarilar


def aktarim_plani(sozluk, iliski, makale_eslesme, kaynak_makaleler=None, path=NS.KAYNAK_SQL):
    """Ön denetim + plan. makale_eslesme: {pdf_sha256: makale_id} (normal_sema.dogrulanan_makaleler). kaynak_makaleler:
    kendi makaleler satırlarımız (None: metadata adımı yok). Hata varsa AktarimHatasi (hiçbir şey yazılmaz)."""
    sema = NS.beklenen_sema(path)['tablolar']
    icd = NS.referans_icd10(path)
    hatalar = [f'sözlük: {h}' for h in NS.sozluk_dogrula(sozluk, icd, path=path)]
    satirlar = {}
    for t in SOZLUK_TABLOLARI:
        cols = [c['ad'] for c in sema[t]['sutunlar']]
        satirlar[t] = [{c: it.get(c) for c in cols} for it in sozluk.get(t, [])]
    for t in ILISKI_TABLOLARI:
        rows = (iliski.get('satirlar') or {}).get(t, [])
        for i, row in enumerate(rows):
            sorun = R.satir_denetle(t, row, sema)
            if sorun is None and (not isinstance(row.get('satir_no'), int) or isinstance(row['satir_no'], bool)
                                  or row['satir_no'] <= 0):
                sorun = 'satir_no pozitif tamsayı olmalı'
            if sorun:
                hatalar.append(f'{t}[{i}]: {sorun}')
        satirlar[t] = [dict(r) for r in rows]
    anahtar = {'makaleler': {(m,) for m in makale_eslesme.values()}, 'icd10_who': {(k,) for k in icd}}
    for t in YAZILABILIR:
        pk = sema[t]['pk']
        anahtar[t] = set()
        for i, row in enumerate(satirlar[t]):
            k = tuple(row.get(c) for c in pk)
            if k in anahtar[t]:
                hatalar.append(f'{t}[{i}]: PRIMARY KEY tekrar ediyor {k}')
            anahtar[t].add(k)
        for uq in sema[t]['unique']:
            seen = set()
            for i, row in enumerate(satirlar[t]):
                k = tuple(row.get(c) for c in uq)
                if None not in k and k in seen:
                    hatalar.append(f'{t}[{i}]: UNIQUE {uq} tekrar ediyor {k}')
                seen.add(k)
    for t in YAZILABILIR:
        for i, row in enumerate(satirlar[t]):
            for cols, ref, ref_cols in sema[t]['fk']:
                k = tuple(row.get(c) for c in cols)
                if None not in k and k not in anahtar.get(ref, set()):
                    hatalar.append(f'{t}[{i}]: FOREIGN KEY {cols} -> {ref}{ref_cols} karşılığı yok {k}')
    makale, uyarilar = [], []
    if kaynak_makaleler is not None:
        makale, mh, uyarilar = makale_metadata(kaynak_makaleler, makale_eslesme, sema)
        hatalar += mh
    if hatalar:
        raise AktarimHatasi(f'ön denetim başarısız ({len(hatalar)}): {hatalar[:10]}')
    sira = [t for t in fk_sirasi(sema) if t in YAZILABILIR or (t == 'makaleler' and kaynak_makaleler is not None)]
    return {'sira': sira, 'satirlar': satirlar, 'makaleler': makale, 'uyarilar': uyarilar,
            'sayilar': {t: len(satirlar[t]) for t in YAZILABILIR}}


# ---------------------------------------------------------------------------
# Aktarım
# ---------------------------------------------------------------------------

def _txt(v):
    return v.decode('utf-8') if isinstance(v, (bytes, bytearray)) else v


def _oku(cur, tablo, cols, kilitle=False):
    kilit = ' FOR UPDATE' if kilitle else ''
    cur.execute(f"SELECT {', '.join(f'`{c}`' for c in cols)} FROM `{tablo}`{kilit}")
    return [dict(zip(cols, map(_txt, r))) for r in cur.fetchall()]


def kaynak_makaleleri(cur, db):
    """Kendi sistemimizin makaleler satırları (salt okunur SELECT; yalnız PDF'lerimize ait, document_id dolu)."""
    if not NS.IDENT.match(db or ''):
        raise AktarimHatasi(f'geçersiz kaynak veritabanı adı: {db!r}')
    cols = ('document_id',) + METADATA_ALANLARI + ('ozet_tr', 'ozet_tr_kaynak')
    cur.execute(f"SELECT {', '.join(f'`{c}`' for c in cols)} FROM `{db}`.`makaleler` WHERE `document_id` IS NOT NULL")
    return [dict(zip(cols, map(_txt, r))) for r in cur.fetchall()]


def aktar(conn, plan, hedef=HEDEF, yaz=False, path=NS.KAYNAK_SQL, yalniz_ekle=False, yalniz_sonuc_bagla=False,
          null_taban=None):
    """Planı tek transaction'da uygular. conn: hedef veritabanına bağlı ham bağlantı (autocommit kapalı). Dönüş: rapor."""
    if hedef != HEDEF:
        raise AktarimHatasi(f'aktarım yalnız {HEDEF} veritabanına yapılır (verilen: {hedef!r})')
    if yalniz_ekle and plan['makaleler']:
        raise AktarimHatasi('yalnız ekleme planında makale metadata güncellemesi olamaz')
    if yalniz_sonuc_bagla and (yalniz_ekle or plan['makaleler']):
        raise AktarimHatasi('sonuç bağlama planı ekleme ve metadata değişikliği içeremez')
    incelenmis_null = null_taban is not None
    if incelenmis_null and (yalniz_ekle or yalniz_sonuc_bagla or plan['makaleler'] or null_taban['makaleler']
                            or plan['sira'] != null_taban['sira'] or set(plan['sira']) != set(YAZILABILIR)
                            or len(plan['sira']) != len(YAZILABILIR)):
        raise AktarimHatasi('incelenmiş NULL planı aynı tabloları içermeli ve diğer aktarım kipleriyle birleştirilemez')
    NS.hedef_denetle(hedef)
    g = HedefBaglantisi(conn, commit_izni=yaz, incelenmis_null=incelenmis_null)
    cur = g.cursor()
    sema = NS.beklenen_sema(path)['tablolar']
    rapor = {'hedef': hedef, 'yazildi': False, 'makaleler': {}, 'tablolar': {}}
    try:
        cur.execute('SELECT DATABASE()')
        db = _txt(cur.fetchone()[0])
        if db != hedef:
            raise AktarimHatasi(f'bağlantı veritabanı {db!r}; beklenen {hedef!r}')
        farklar = NS.sema_farklari(NS.beklenen_sema(path), NS.okunan_sema(cur, hedef))
        if farklar:
            raise AktarimHatasi(f'canlı şema kaynak şemadan farklı: {farklar[:5]}')
        cur.execute('SELECT `makale_id`, `pdf_sha256` FROM `makaleler`')
        kurulu = {_txt(m): _txt(s) for m, s in cur.fetchall()}
        gerekli = {r['makale_id'] for t in ILISKI_TABLOLARI for r in plan['satirlar'][t]} | {m['makale_id'] for m in plan['makaleler']}
        eksik = sorted(m for m in gerekli if m not in kurulu)
        if eksik:
            raise AktarimHatasi(f'makaleler tablosunda kurulu olmayan makale: {eksik} (önce normal_sema.kur)')
        if incelenmis_null:
            _null_tabani_denetle(cur, sema, null_taban, plan)
        for t in plan['sira']:
            if t == 'makaleler':
                rapor['makaleler'] = _makale_tamamla(cur, plan['makaleler'], kurulu)
                continue
            rapor['tablolar'][t] = _tablo_yaz(cur, t, sema[t], plan['satirlar'][t], yalniz_ekle, yalniz_sonuc_bagla,
                                              incelenmis_null)
        for t in plan['sira']:                                   # yazım sonrası okuma denetimi
            if t == 'makaleler':
                continue
            cols = [c['ad'] for c in sema[t]['sutunlar']]
            mevcut = _oku(cur, t, cols)
            r = rapor['tablolar'][t]
            beklenen_sayi = len(plan['satirlar'][t]) if incelenmis_null else r['onceki'] + r['eklenen']
            if len(mevcut) != beklenen_sayi or any(row not in mevcut for row in plan['satirlar'][t]):
                raise AktarimHatasi(f'{t}: yazım sonrası denetim tutmadı')
        if yaz:
            g.commit()
            rapor['yazildi'] = True
        else:
            g.rollback()
        return rapor
    except Exception:
        g.rollback()
        raise
    finally:
        cur.close()


def _makale_tamamla(cur, makaleler, kurulu):
    out = {}
    for m in makaleler:
        if kurulu.get(m['makale_id']) != m['pdf_sha256']:
            raise AktarimHatasi(f"{m['makale_id']}: kurulu pdf_sha256 kendi PDF'imizle eşleşmiyor")
        cols = list(m['alanlar'])
        cur.execute(f"SELECT {', '.join(f'`{c}`' for c in cols) or '1'} FROM `makaleler` WHERE `makale_id` = %s",
                    (m['makale_id'],))
        mevcut = dict(zip(cols, map(_txt, cur.fetchone())))
        yaz = {}
        for k, v in m['alanlar'].items():
            if mevcut.get(k) is None:
                yaz[k] = v
            elif mevcut[k] != v:
                raise AktarimHatasi(f"{m['makale_id']}.{k}: hedefte farklı bir değer var (üzerine yazılmaz)")
        if yaz:
            cur.execute(f"UPDATE `makaleler` SET {', '.join(f'`{k}` = %s' for k in yaz)} WHERE `makale_id` = %s",
                        tuple(yaz.values()) + (m['makale_id'],))
        out[m['makale_id']] = {'doldurulan': sorted(yaz), 'zaten_ayni': sorted(set(m['alanlar']) - set(yaz))}
    return out


def _null_tabani_denetle(cur, sema, taban, plan):
    """İlk UPDATE'ten önce bütün tabanı kilitle ve eski/yeni planı karşılaştır."""
    for t in plan['sira']:
        cols = [c['ad'] for c in sema[t]['sutunlar']]
        pk = sema[t]['pk']

        def indeks(rows):
            return {tuple(row[c] for c in pk): row for row in rows}

        mevcut = indeks(_oku(cur, t, cols, kilitle=True))
        eski = indeks(taban['satirlar'][t])
        yeni = indeks(plan['satirlar'][t])
        if mevcut != eski or len(eski) != len(taban['satirlar'][t]):
            raise AktarimHatasi(f'{t}: canlı içerik sabit NULL tabanıyla uyuşmuyor')
        if eski.keys() != yeni.keys() or len(yeni) != len(plan['satirlar'][t]):
            raise AktarimHatasi(f'{t}: incelenmiş NULL planında anahtarlar birebir eşleşmeli')
        for key, row in eski.items():
            for c in cols:
                deger = yeni[key][c]
                if deger != row[c] and (c not in INCELENMIS_NULL_ALANLARI.get(t, ()) or row[c] is not None
                                         or not isinstance(deger, str) or not deger.strip()):
                    raise AktarimHatasi(f'{t} {key}: {c} için izinli NULL tamamlama değil')
            sorun = R.satir_denetle(t, yeni[key], sema) if t in ILISKI_TABLOLARI else None
            if sorun:
                raise AktarimHatasi(f'{t} {key}: {sorun}')


def _tablo_yaz(cur, tablo, spec, rows, yalniz_ekle=False, yalniz_sonuc_bagla=False, incelenmis_null=False):
    cols = [c['ad'] for c in spec['sutunlar']]
    pk = spec['pk']
    mevcut = _oku(cur, tablo, cols, kilitle=tablo in _TAMAMLAMA)
    by_pk = {tuple(r[c] for c in pk): r for r in mevcut}
    if (yalniz_sonuc_bagla or incelenmis_null) and set(by_pk) != {tuple(r[c] for c in pk) for r in rows}:
        raise AktarimHatasi(f'{tablo}: mevcut anahtarlar planla birebir eşleşmeli')
    izinli = (_SONUC_BAGLANTI if tablo == 'sonuc' else ()) if yalniz_sonuc_bagla else _TAMAMLAMA.get(tablo, ())
    if incelenmis_null:
        izinli = INCELENMIS_NULL_ALANLARI.get(tablo, ())
    icerik = {}
    if tablo in ILISKI_TABLOLARI:                     # aynı içerik başka satir_no ile -> mükerrer
        for r in mevcut:
            icerik[tuple(v for k, v in r.items() if k != 'satir_no')] = r['satir_no']
    uniq = {uq: {tuple(r[c] for c in uq): tuple(r[c] for c in pk) for r in mevcut} for uq in spec['unique']}
    eklenen = atlanan = guncellenen = 0
    for row in rows:
        k = tuple(row[c] for c in pk)
        if k in by_pk:
            onceki = by_pk[k]
            fark = [c for c in cols if onceki[c] != row[c]]
            if not fark:
                atlanan += 1
                continue
            if yalniz_ekle or any(c not in izinli or onceki[c] is not None or row[c] is None for c in fark):
                raise AktarimHatasi(f'{tablo} {k}: hedefte aynı anahtarlı farklı satır var (güncellenmez)')
            ck = tuple(row[c] for c in cols if c != 'satir_no')
            if ck in icerik:
                raise AktarimHatasi(f'{tablo} {k}: güncelleme mükerrer içerik üretiyor')
            set_sql = ', '.join(f'`{c}` = %s' for c in fark)
            where_sql = ' AND '.join(f'`{c}` = %s' for c in pk)
            null_sql = ' AND '.join(f'`{c}` IS NULL' for c in fark)
            cur.execute(f'UPDATE `{tablo}` SET {set_sql} WHERE {where_sql} AND {null_sql}',
                        tuple(row[c] for c in fark) + k)
            if cur.rowcount != 1:
                raise AktarimHatasi(f'{tablo} {k}: bir satır güncellenmesi bekleniyordu, bulunan {cur.rowcount}')
            icerik.pop(tuple(onceki[c] for c in cols if c != 'satir_no'), None)
            icerik[ck] = row['satir_no']
            by_pk[k] = row
            guncellenen += 1
            continue
        if tablo in ILISKI_TABLOLARI:
            ck = tuple(v for c, v in row.items() if c != 'satir_no')
            if ck in icerik:
                raise AktarimHatasi(f"{tablo} {k}: aynı içerik satir_no {icerik[ck]} ile zaten var (mükerrer)")
        for uq, seen in uniq.items():
            u = tuple(row[c] for c in uq)
            if None not in u and u in seen and seen[u] != k:
                raise AktarimHatasi(f'{tablo} {k}: UNIQUE {uq} değeri {u} başka satırda ({seen[u]})')
        cur.execute(f"INSERT INTO `{tablo}` ({', '.join(f'`{c}`' for c in cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                    tuple(row[c] for c in cols))
        eklenen += 1
        if tablo in ILISKI_TABLOLARI:
            icerik[ck] = row['satir_no']
    rapor = {'onceki': len(mevcut), 'eklenen': eklenen, 'atlanan': atlanan}
    if guncellenen:
        rapor['guncellenen'] = guncellenen
    return rapor


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    import argparse
    import sys
    from pathlib import Path
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_aktarim')
    sub = p.add_subparsers(dest='komut', required=True)
    for ad, yardim in (('denetle', 'ön denetim ve plan özeti (veritabanı yok)'),
                       ('aktar', f'{HEDEF} veritabanına aktarım (varsayılan prova: ROLLBACK)')):
        k = sub.add_parser(ad, help=yardim)
        k.add_argument('--sozluk', required=True)
        k.add_argument('--iliski', required=True, help='normal_iliski kur çıktısı')
        k.add_argument('--pdf-klasoru', default=str(NS.ROOT / 'data' / 'pdfs'))
        if ad == 'aktar':
            k.add_argument('--yaz', action='store_true', help='COMMIT (verilmezse sonda ROLLBACK)')
            k.add_argument('--yalniz-ekle', action='store_true', help='mevcut satırlar birebir eşleşmeli')
            k.add_argument('--yalniz-sonuc-bagla', action='store_true', help='yalnız NULL sonuç tanı/tedavi bağlantılarını doldur')
    args = p.parse_args(argv)
    oku = lambda f: json.loads(Path(f).read_text(encoding='utf-8'))  # noqa: E731
    ok, _ = NS.dogrulanan_makaleler(NS.kaynak_oku(), set(NS.pdf_kimlikleri(args.pdf_klasoru)))
    eslesme = {s: m for m, s in ok}
    if args.komut == 'denetle':
        plan = aktarim_plani(oku(args.sozluk), oku(args.iliski), eslesme)
        print(json.dumps({'sira': plan['sira'], 'sayilar': plan['sayilar'], 'uyarilar': plan['uyarilar']},
                         ensure_ascii=False, indent=1))
        return plan
    from src.database import get_db_config
    from src.rag_sunum_tablolari import baglanti
    raw = baglanti(HEDEF)
    try:
        kaynak = None
        if not (args.yalniz_ekle or args.yalniz_sonuc_bagla):
            cur = HedefBaglantisi(raw).cursor()
            try:
                kaynak = kaynak_makaleleri(cur, get_db_config()['database'])
            finally:
                cur.close()
        plan = aktarim_plani(oku(args.sozluk), oku(args.iliski), eslesme, kaynak)
        rapor = aktar(raw, plan, HEDEF, yaz=args.yaz, yalniz_ekle=args.yalniz_ekle,
                      yalniz_sonuc_bagla=args.yalniz_sonuc_bagla)
    finally:
        raw.close()
    rapor['uyarilar'] = plan['uyarilar']
    print(json.dumps(rapor, ensure_ascii=False, indent=1))
    return rapor


if __name__ == '__main__':
    main()
