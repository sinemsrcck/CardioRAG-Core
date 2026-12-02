"""src/normal_aktarim.py: sentetik sözlük + ilişki satırları, bellek içi sahte MySQL (PK / UNIQUE / FK zorlanır,
transaction ve ROLLBACK taklit edilir). Gerçek veritabanı / API yok; diğer sistemin klinik verisi kullanılmaz."""
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import normal_aktarim as T
from src import normal_iliski as R
from src import normal_sema as NS
from src import rag_aktarim as A
from tests.test_normal_sema import info_rows

SEMA_TAM = NS.beklenen_sema()
SEMA = SEMA_TAM['tablolar']
DOC1, DOC2 = '1' * 64, '2' * 64
ESLESME = {DOC1: 'M-1', DOC2: 'M-2'}
H = lambda c: c * 64  # noqa: E731


def sozluk():
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU,
            'hastalik': [{'hastalik_id': 1, 'ad_tr': 'Atriyal fibrilasyon', 'ad_en': 'Atrial fibrillation', 'icd10': 'I48',
                          'kaynak_adaylar': [H('a')], 'yuzey_bicimleri': ['atrial fibrillation', 'AF']}],
            'semptom': [{'semptom_id': 1, 'ad_tr': 'Çarpıntı', 'ad_en': 'Palpitations', 'kaynak_adaylar': [H('b')],
                         'yuzey_bicimleri': ['palpitations']}],
            'tani': [{'tani_id': 1, 'ad_tr': 'Elektrokardiyografi', 'ad_en': 'Electrocardiography', 'tur': 'EKG / ritim izlemi',
                      'kaynak_adaylar': [H('c')], 'yuzey_bicimleri': ['ECG']}],
            'tedavi': [{'tedavi_id': 1, 'ad_tr': 'Antikoagülasyon', 'ad_en': 'Anticoagulation', 'tur': 'ilaç',
                        'kaynak_adaylar': [H('d')], 'yuzey_bicimleri': ['anticoagulation']}]}


def satir(tablo, **kw):
    row = {c['ad']: None for c in SEMA[tablo]['sutunlar']}
    row.update(makale_id='M-1', satir_no=1, kanit_sayfa='1', kanit_cumle='Synthetic evidence sentence.')
    row.update(kw)
    return row


def iliski():
    return {'satirlar': {
        'makale_hastalik': [satir('makale_hastalik', hastalik_id=1, baglam='çalışma bulgusu')],
        'hastalik_semptom': [satir('hastalik_semptom', hastalik_id=1, semptom_id=1)],
        'hastalik_tani': [satir('hastalik_tani', hastalik_id=None, tani_id=1, olcut='ECG', baglam='literatür')],
        'hastalik_tedavi': [satir('hastalik_tedavi', hastalik_id=1, tedavi_id=1, baglam='öneri / kılavuz')],
        'sonuc': [satir('sonuc', hastalik_id=1, olcut='Synthetic outcome (%)', etki_turu='oran / yüzde', deger='30',
                        baglam='çalışma bulgusu'),
                  satir('sonuc', makale_id='M-2', hastalik_id=None, tani_id=1, olcut='Synthetic AUC', deger='0.8',
                        etki_turu='AUC / C-istatistiği', baglam='çalışma bulgusu')]}}


def kendi_makaleler():
    return [{'document_id': DOC1, 'kaynak': 'Türkiye Klinikleri', 'baslik': 'Synthetic title 1', 'dergi': 'Synthetic J',
             'yil': '2024', 'baglanti': 'https://doi.org/10.0/x1', 'pdf_sayfa': '8', 'tam_metin': '=== Sayfa 1 ===\n\nx',
             'ozet_tr': 'Özgün Türkçe özet.', 'ozet_tr_kaynak': 'orijinal'},
            {'document_id': DOC2, 'kaynak': 'PubMed', 'baslik': 'Synthetic title 2', 'dergi': None, 'yil': 2025,
             'baglanti': None, 'pdf_sayfa': 28, 'tam_metin': 'y', 'ozet_tr': 'LLM çevirisi.', 'ozet_tr_kaynak': 'llm_ceviri'},
            {'document_id': '9' * 64, 'kaynak': 'X', 'baslik': 'Not in target', 'dergi': None, 'yil': None, 'baglanti': None,
             'pdf_sayfa': None, 'tam_metin': None, 'ozet_tr': None, 'ozet_tr_kaynak': None}]


# ---------------------------------------------------------------------------
# Sahte MySQL
# ---------------------------------------------------------------------------

class FakeDB:
    def __init__(self, db=T.HEDEF, info=None, makaleler=(('M-1', DOC1), ('M-2', DOC2)), kaynak=None):
        self.db, self.info = db, info or info_rows(SEMA_TAM)
        cols = [c['ad'] for c in SEMA['makaleler']['sutunlar']]
        self.tables = {t: [] for t in SEMA}
        self.tables['makaleler'] = [dict({c: None for c in cols}, makale_id=m, pdf_sha256=s) for m, s in makaleler]
        self.tables['icd10_who'] = [{'kod': k, 'who_adi_en': None, 'saglik_bakanligi_adi_tr': None, 'kaynak': None}
                                    for k in NS.referans_icd10()]
        self.kaynak = kaynak if kaynak is not None else kendi_makaleler()
        self.commits = self.rollbacks = 0
        self.snapshot = None
        self.log = []

    def cursor(self):
        return FakeCur(self)

    def _begin(self):
        if self.snapshot is None:
            self.snapshot = copy.deepcopy(self.tables)

    def commit(self):
        self.commits += 1
        self.snapshot = None

    def rollback(self):
        self.rollbacks += 1
        if self.snapshot is not None:
            self.tables, self.snapshot = self.snapshot, None


class FakeCur:
    def __init__(self, db):
        self.d, self.r = db, []

    def execute(self, sql, params=None):
        d = self.d
        d.log.append(sql)
        tables, columns, cons = d.info
        sel = re.match(r'^SELECT (.+?) FROM `(\w+)`(?:\.`(\w+)`)?(?: WHERE `(\w+)` (= %s|IS NOT NULL))?(?: FOR UPDATE)?$', sql)
        if sql == 'SELECT DATABASE()':
            self.r = [(d.db,)]
        elif 'FROM information_schema.TABLES' in sql:
            self.r = list(tables)
        elif 'FROM information_schema.COLUMNS' in sql:
            self.r = list(columns)
        elif 'information_schema.TABLE_CONSTRAINTS' in sql:
            self.r = list(cons)
        elif sel and sel.group(3):                                   # kendi makaleler tablomuz (başka veritabanı)
            cols = re.findall(r'`(\w+)`', sel.group(1))
            self.r = [tuple(r.get(c) for c in cols) for r in d.kaynak if r.get('document_id') is not None]
        elif sel:
            cols = re.findall(r'`(\w+)`', sel.group(1))
            rows = d.tables[sel.group(2)]
            if sel.group(4):
                rows = [r for r in rows if r[sel.group(4)] == params[0]]
            self.r = [tuple(r[c] for c in cols) for r in rows]
        elif m := re.match(r'^INSERT INTO `(\w+)` \((.+?)\) VALUES', sql):
            d._begin()
            t = m.group(1)
            row = dict(zip(re.findall(r'`(\w+)`', m.group(2)), params))
            spec = SEMA[t]
            for key in [spec['pk']] + list(spec['unique']):
                k = tuple(row[c] for c in key)
                if None not in k and any(tuple(r[c] for c in key) == k for r in d.tables[t]):
                    raise RuntimeError(f'1062 Duplicate entry {t} {key}')
            for cols, ref, rc in spec['fk']:                        # FOREIGN_KEY_CHECKS = 1
                k = tuple(row[c] for c in cols)
                if None not in k and not any(tuple(r[c] for c in rc) == k for r in d.tables[ref]):
                    raise RuntimeError(f'1452 FK {t}{cols} -> {ref}')
            d.tables[t].append(row)
            self.r = []
        elif m := re.match(r'^UPDATE `makaleler` SET (.+) WHERE `makale_id` = %s$', sql):
            d._begin()
            cols = re.findall(r'`(\w+)` = %s', m.group(1))
            for r in d.tables['makaleler']:
                if r['makale_id'] == params[-1]:
                    r.update(zip(cols, params[:-1]))
            self.r = []
        elif T._tamamlama_sorgusu(sql) or T._tamamlama_sorgusu(sql, incelenmis=True):
            d._begin()
            tablo, set_sql, _ = T._ILISKI_UPDATE.fullmatch(sql).groups()
            cols = re.findall(r'`(\w+)` = %s', set_sql)
            self.rowcount = 0
            for r in d.tables[tablo]:
                if (r['makale_id'], r['satir_no']) == params[-2:] and all(r[c] is None for c in cols):
                    r.update(zip(cols, params[:-2]))
                    self.rowcount += 1
        else:
            raise AssertionError(f'beklenmeyen SQL: {sql[:80]}')

    def fetchone(self):
        return self.r[0]

    def fetchall(self):
        return list(self.r)

    def close(self):
        pass


def plan(soz=None, ili=None, kaynak='varsayilan'):
    return T.aktarim_plani(soz or sozluk(), ili or iliski(), ESLESME, kendi_makaleler() if kaynak == 'varsayilan' else kaynak)


# ---------------------------------------------------------------------------

class OrderTests(unittest.TestCase):
    def test_fk_order_derived_from_schema(self):
        sira = T.fk_sirasi(SEMA)
        for t in SEMA:
            for _, ref, _ in SEMA[t]['fk']:
                self.assertLess(sira.index(ref), sira.index(t), (ref, t))
        self.assertEqual(plan()['sira'], ['makaleler', 'hastalik', 'semptom', 'tani', 'tedavi', 'makale_hastalik',
                                          'hastalik_semptom', 'hastalik_tani', 'hastalik_tedavi', 'sonuc'])
        self.assertNotIn('makaleler', plan(kaynak=None)['sira'])

    def test_wrong_order_fails_on_foreign_keys(self):
        p = plan(kaynak=None)
        p['sira'] = list(reversed(p['sira']))
        db = FakeDB()
        with self.assertRaisesRegex(RuntimeError, '1452 FK'):
            T.aktar(db, p, yaz=True)
        self.assertEqual((db.commits, db.tables['sonuc']), (0, []))

    def test_cycle_detected(self):
        bad = {'a': {'fk': [(('x',), 'b', ('y',))]}, 'b': {'fk': [(('y',), 'a', ('x',))]}}
        with self.assertRaisesRegex(T.AktarimHatasi, 'döngü'):
            T.fk_sirasi(bad)


class PlanCheckTests(unittest.TestCase):
    def test_dictionary_rows_only_schema_columns(self):
        p = plan()
        self.assertEqual(p['satirlar']['hastalik'], [{'hastalik_id': 1, 'ad_tr': 'Atriyal fibrilasyon',
                                                      'ad_en': 'Atrial fibrillation', 'icd10': 'I48'}])
        self.assertEqual(p['sayilar']['sonuc'], 2)

    def test_errors_stop_before_any_write(self):
        cases = []
        s = sozluk(); s['semptom'].append(dict(s['semptom'][0], semptom_id=2, ad_en='X', kaynak_adaylar=[H('e')])); cases.append((s, None, 'ad_tr tekrar'))
        s = sozluk(); s['tani'][0]['tur'] = 'EKG'; cases.append((s, None, 'ortak değer kümesinde yok'))
        i = iliski(); i['satirlar']['sonuc'][0]['hastalik_id'] = 7; cases.append((None, i, 'FOREIGN KEY'))
        i = iliski(); i['satirlar']['hastalik_tedavi'][0]['tedavi_id'] = 5; cases.append((None, i, "tedavi_id',) -> tedavi"))
        i = iliski(); i['satirlar']['sonuc'][0]['makale_id'] = 'M-9'; cases.append((None, i, 'makaleler'))
        i = iliski(); i['satirlar']['sonuc'][1]['makale_id'] = 'M-1'; cases.append((None, i, 'PRIMARY KEY tekrar'))
        i = iliski(); i['satirlar']['sonuc'][0]['satir_no'] = None; cases.append((None, i, 'satir_no pozitif'))
        i = iliski(); i['satirlar']['sonuc'][0]['yon'] = 'notr / anlamsiz'; cases.append((None, i, 'ortak değer kümesinde yok'))
        i = iliski(); i['satirlar']['sonuc'][0]['deger'] = 'x' * 256; cases.append((None, i, 'deger 256 karakter'))
        i = iliski(); i['satirlar']['makale_hastalik'][0]['hastalik_id'] = None; cases.append((None, i, 'hastalik_id zorunlu'))
        i = iliski(); i['satirlar']['sonuc'][0]['fazla'] = 1; cases.append((None, i, 'sütunlar hedefle aynı değil'))
        for s, i, want in cases:
            with self.assertRaisesRegex(T.AktarimHatasi, re.escape(want)):
                plan(s, i)

    def test_metadata_only_from_our_rows(self):
        p = plan()
        m = {x['makale_id']: x for x in p['makaleler']}
        self.assertEqual(m['M-1']['alanlar'], {'kaynak': 'Türkiye Klinikleri', 'baslik': 'Synthetic title 1',
                                               'dergi': 'Synthetic J', 'yil': 2024, 'baglanti': 'https://doi.org/10.0/x1',
                                               'pdf_sayfa': 8, 'tam_metin': '=== Sayfa 1 ===\n\nx',
                                               'ozet_tr': 'Özgün Türkçe özet.'})
        self.assertNotIn('ozet_tr', m['M-2']['alanlar'])                    # LLM çevirisi aktarılmaz
        self.assertNotIn('dergi', m['M-2']['alanlar'])                      # bizde NULL -> NULL
        for x in p['makaleler']:
            self.assertFalse(set(x['alanlar']) & set(T.NULL_ALANLAR))
        self.assertEqual(p['uyarilar'], [])
        p = plan(kaynak=kendi_makaleler()[:1])
        self.assertEqual([x['makale_id'] for x in p['makaleler']], ['M-1'])
        self.assertIn('M-2', p['uyarilar'][0])
        uzun = kendi_makaleler(); uzun[0]['dergi'] = 'x' * 256
        with self.assertRaisesRegex(T.AktarimHatasi, 'dergi 256 karakter'):
            plan(kaynak=uzun)


class TransferTests(unittest.TestCase):
    def test_reviewed_null_updates_both_fields_and_rolls_back(self):
        db = FakeDB()
        base = plan(kaynak=None)
        T.aktar(db, base, yaz=True)
        yeni = copy.deepcopy(base)
        yeni['satirlar']['hastalik_tedavi'][0].update(rol='incelenen', yol='oral')
        before = copy.deepcopy(db.tables)
        report = T.aktar(db, yeni, null_taban=base)
        self.assertEqual(report['tablolar']['hastalik_tedavi']['guncellenen'], 1)
        self.assertEqual(db.tables, before)
        self.assertIn('AND `rol` IS NULL AND `yol` IS NULL', next(s for s in db.log if s.startswith('UPDATE')))

    def test_reviewed_null_rejects_stale_target_and_unlisted_changes_before_writing(self):
        db = FakeDB()
        base = plan(kaynak=None)
        T.aktar(db, base, yaz=True)
        yeni = copy.deepcopy(base)
        yeni['satirlar']['hastalik_tedavi'][0]['rol'] = 'incelenen'
        db.tables['sonuc'][0]['yon'] = 'olumlu'
        db.log.clear()
        with self.assertRaisesRegex(T.AktarimHatasi, 'canlı içerik'):
            T.aktar(db, yeni, null_taban=base)
        self.assertFalse(any(s.startswith('UPDATE') for s in db.log))
        db.tables['sonuc'][0]['yon'] = None
        yeni['satirlar']['sonuc'][0]['p'] = '0.05'
        with self.assertRaisesRegex(T.AktarimHatasi, 'izinli NULL'):
            T.aktar(db, yeni, null_taban=base)
        self.assertFalse(any(s.startswith('UPDATE') for s in db.log))

    def test_reviewed_null_keeps_pk_set_and_rolls_back_partial_failure(self):
        db = FakeDB()
        base = plan(kaynak=None)
        T.aktar(db, base, yaz=True)
        yeni = copy.deepcopy(base)
        yeni['satirlar']['hastalik_tani'][0]['ajan'] = 'Contrast agent'
        yeni['satirlar']['sonuc'][0]['yon'] = 'olumlu'
        before = copy.deepcopy(db.tables)
        execute = FakeCur.execute

        def fail(cur, sql, params=None):
            if sql.startswith('UPDATE `sonuc`'):
                self.assertEqual(db.tables['hastalik_tani'][0]['ajan'], 'Contrast agent')
                raise RuntimeError('synthetic SQL failure')
            return execute(cur, sql, params)

        with mock.patch.object(FakeCur, 'execute', fail), self.assertRaisesRegex(RuntimeError, 'synthetic SQL failure'):
            T.aktar(db, yeni, null_taban=base, yaz=True)
        self.assertEqual(db.tables, before)
        self.assertEqual(db.commits, 1)
        yeni['satirlar']['sonuc'].pop()
        with self.assertRaisesRegex(T.AktarimHatasi, 'anahtarlar birebir'):
            T.aktar(db, yeni, null_taban=base)

    def test_result_link_mode_only_completes_missing_links(self):
        db = FakeDB()
        eski = iliski()
        eski['satirlar']['sonuc'][0]['tani_id'] = None
        T.aktar(db, plan(ili=eski, kaynak=None), yaz=True)
        snapshot = copy.deepcopy(db.tables)
        yeni = copy.deepcopy(eski)
        yeni['satirlar']['sonuc'][0]['tani_id'] = 1
        rapor = T.aktar(db, plan(ili=yeni, kaynak=None), yalniz_sonuc_bagla=True)
        self.assertEqual(rapor['tablolar']['sonuc']['guncellenen'], 1)
        self.assertEqual(db.tables, snapshot)
        yeni['satirlar']['sonuc'][0]['p'] = '0.05'
        with self.assertRaises(T.AktarimHatasi):
            T.aktar(db, plan(ili=yeni, kaynak=None), yalniz_sonuc_bagla=True)
        self.assertEqual(db.tables, snapshot)

    def test_insert_only_rejects_null_completion(self):
        db = FakeDB()
        eski = iliski()
        eski['satirlar']['sonuc'][0]['p'] = None
        T.aktar(db, plan(ili=eski, kaynak=None), yaz=True)
        snapshot = copy.deepcopy(db.tables)
        yeni = copy.deepcopy(eski)
        yeni['satirlar']['sonuc'][0]['p'] = '<0.05'
        with self.assertRaisesRegex(T.AktarimHatasi, 'aynı anahtarlı farklı satır'):
            T.aktar(db, plan(ili=yeni, kaynak=None), yalniz_ekle=True)
        self.assertEqual(db.tables, snapshot)

    def test_relationship_completion_rollback_and_filled_value_conflict(self):
        db = FakeDB()
        eski = iliski()
        eski['satirlar']['sonuc'][0].update(p=None, ci95=None)
        T.aktar(db, plan(ili=eski), yaz=True)
        snapshot = copy.deepcopy(db.tables)
        yeni = copy.deepcopy(eski)
        yeni['satirlar']['sonuc'][0].update(p='<0.05', ci95='1.2–1.7')
        report = T.aktar(db, plan(ili=yeni))
        self.assertEqual(report['tablolar']['sonuc']['guncellenen'], 1)
        self.assertIn('AND `ci95` IS NULL AND `p` IS NULL', next(s for s in db.log if s.startswith('UPDATE `sonuc`')))
        self.assertEqual(db.tables, snapshot)
        T.aktar(db, plan(ili=yeni), yaz=True)
        self.assertEqual(T.aktar(db, plan(ili=yeni))['tablolar']['sonuc']['atlanan'], 2)
        yeni['satirlar']['sonuc'][0]['p'] = '<0.01'
        with self.assertRaisesRegex(T.AktarimHatasi, 'aynı anahtarlı farklı satır'):
            T.aktar(db, plan(ili=yeni))

    def test_dry_run_rolls_back(self):
        db = FakeDB()
        before = copy.deepcopy(db.tables)
        rapor = T.aktar(db, plan())
        self.assertFalse(rapor['yazildi'])
        self.assertEqual((db.commits, db.tables), (0, before))
        self.assertEqual(rapor['tablolar']['sonuc'], {'onceki': 0, 'eklenen': 2, 'atlanan': 0})
        self.assertEqual(rapor['makaleler']['M-1']['doldurulan'], ['baglanti', 'baslik', 'dergi', 'kaynak', 'ozet_tr',
                                                                   'pdf_sayfa', 'tam_metin', 'yil'])

    def test_write_then_rerun_is_idempotent(self):
        db = FakeDB()
        T.aktar(db, plan(), yaz=True)
        self.assertEqual(db.commits, 1)
        self.assertEqual(len(db.tables['sonuc']), 2)
        m1 = next(r for r in db.tables['makaleler'] if r['makale_id'] == 'M-1')
        self.assertEqual((m1['yil'], m1['ozet_tr'], m1['calisma_turu'], m1['pdf_sha256']), (2024, 'Özgün Türkçe özet.', None, DOC1))
        snapshot = copy.deepcopy(db.tables)
        rapor = T.aktar(db, plan(), yaz=True)
        self.assertEqual(db.tables, snapshot)
        self.assertTrue(all(r['eklenen'] == 0 for r in rapor['tablolar'].values()))
        self.assertEqual(rapor['tablolar']['hastalik']['atlanan'], 1)
        self.assertEqual(rapor['makaleler']['M-1']['doldurulan'], [])

    def test_conflicts_roll_back_whole_transaction(self):
        def yazili():
            db = FakeDB()
            T.aktar(db, plan(), yaz=True)
            return db
        cases = []
        s = sozluk(); s['hastalik'][0]['ad_en'] = 'AF changed'; cases.append((s, None, None, 'aynı anahtarlı farklı satır'))
        s = sozluk(); s['semptom'] = [dict(s['semptom'][0], semptom_id=2)]
        i = iliski(); i['satirlar']['hastalik_semptom'][0]['semptom_id'] = 2; cases.append((s, i, None, 'UNIQUE'))
        i = iliski(); i['satirlar']['sonuc'][0]['satir_no'] = 5; cases.append((None, i, None, 'mükerrer'))
        k = kendi_makaleler(); k[0]['baslik'] = 'Different'; cases.append((None, None, k, 'üzerine yazılmaz'))
        for s, i, k, want in cases:
            db = yazili()
            snapshot = copy.deepcopy(db.tables)
            with self.assertRaisesRegex(T.AktarimHatasi, want):
                T.aktar(db, plan(s, i, k or kendi_makaleler()), yaz=True)
            self.assertEqual((db.tables, db.commits), (snapshot, 1), want)

    def test_partial_failure_rolls_back_earlier_inserts(self):
        db = FakeDB()
        db.tables['sonuc'].append(dict(satir('sonuc', satir_no=1, olcut='other'), makale_id='M-1'))
        db.tables['hastalik'] = []                                         # sahte: FK'siz önceden var olan satır
        before = copy.deepcopy(db.tables)
        with self.assertRaisesRegex(T.AktarimHatasi, 'aynı anahtarlı'):
            T.aktar(db, plan(), yaz=True)
        self.assertEqual((db.tables, db.commits), (before, 0))
        self.assertGreaterEqual(db.rollbacks, 1)

    def test_target_and_schema_guards(self):
        with self.assertRaisesRegex(T.AktarimHatasi, 'yalnız kardiyo_tam_metin_6_normal_cardiorag'):
            T.aktar(FakeDB(), plan(), hedef='kardiyo_rag_sunum')
        with self.assertRaisesRegex(T.AktarimHatasi, 'yalnız'):
            T.aktar(FakeDB(), plan(), hedef='kardiyo_tam_metin')
        with self.assertRaisesRegex(T.AktarimHatasi, 'bağlantı veritabanı'):
            T.aktar(FakeDB(db='kardiyo_tam_metin'), plan())
        info = info_rows(SEMA_TAM, bozma=lambda t, c, k: (t, [x for x in c if x[1] != 'yon'], k))
        with self.assertRaisesRegex(T.AktarimHatasi, 'canlı şema'):
            T.aktar(FakeDB(info=info), plan())
        with self.assertRaisesRegex(T.AktarimHatasi, 'kurulu olmayan makale'):
            T.aktar(FakeDB(makaleler=(('M-1', DOC1),)), plan())
        with self.assertRaisesRegex(T.AktarimHatasi, 'pdf_sha256'):
            T.aktar(FakeDB(makaleler=(('M-1', DOC2), ('M-2', DOC1))), plan())

    def test_statement_guard(self):
        db = FakeDB()
        cur = T.HedefBaglantisi(db).cursor()
        for sql in ('DELETE FROM `sonuc`', 'DROP TABLE `sonuc`', 'TRUNCATE `sonuc`', 'ALTER TABLE `sonuc` ADD x int',
                    'INSERT INTO `makaleler` (`makale_id`) VALUES (%s)', 'INSERT INTO `icd10_who` (`kod`) VALUES (%s)',
                    'INSERT INTO `sonuc` (`x`) VALUES (%s) ON DUPLICATE KEY UPDATE x = 1', 'REPLACE INTO `sonuc` (`x`) VALUES (1)',
                    'UPDATE `sonuc` SET `deger` = %s WHERE `makale_id` = %s', 'UPDATE `makaleler` SET `baslik` = %s',
                    'SET FOREIGN_KEY_CHECKS = 0', 'CREATE TABLE `x` (`a` int)'):
            with self.assertRaisesRegex(T.AktarimHatasi, 'izin verilmeyen', msg=sql):
                cur.execute(sql)
        with self.assertRaisesRegex(T.AktarimHatasi, 'commit'):
            T.HedefBaglantisi(db).commit()

    def test_reads_our_metadata_read_only(self):
        db = FakeDB()
        rows = T.kaynak_makaleleri(T.HedefBaglantisi(db).cursor(), 'kardiyo_tam_metin')
        self.assertEqual({r['document_id'] for r in rows}, {DOC1, DOC2, '9' * 64})
        self.assertTrue(all(s.startswith('SELECT') for s in db.log))
        with self.assertRaises(T.AktarimHatasi):
            T.kaynak_makaleleri(T.HedefBaglantisi(db).cursor(), 'x`; DROP')


class IntegrationTests(unittest.TestCase):
    def test_relationship_builder_output_transfers(self):
        """normal_iliski.iliski_kur çıktısı (sentetik aday + sözlük) planlanır ve FK'ler zorlanarak aktarılır."""
        def aday(bilgi, metin, kanit, **kw):
            return dict(bilgi_turu=bilgi, baglam='study_finding', klinik_bilgi_en=metin, kanit_cumle=kanit, sayfa=1,
                        kanit_turu='metin', **kw)
        t = aday('tani', 'atrial fibrillation', 'Atrial fibrillation (AF) was present in 30%.')
        o = aday('klinik_sonuc', 'AF was present in 30%', 'Atrial fibrillation (AF) was present in 30%.', deger='30%')
        soz = sozluk()
        soz['hastalik'][0]['kaynak_adaylar'] = [A.satir_hash(DOC1, t)]
        durum = {'deterministik': 'gecti', 'kontroller': {}, 'semantik': None, 'insan': None}
        out = R.iliski_kur({DOC1: [t, o]}, soz, ESLESME, {A.satir_hash(DOC1, c): durum for c in (t, o)})
        self.assertEqual((out['ozet']['satir']['makale_hastalik'], out['ozet']['satir']['sonuc']), (1, 1))
        db = FakeDB()
        p = T.aktarim_plani(soz, json.loads(json.dumps(out)), ESLESME, kendi_makaleler())
        rapor = T.aktar(db, p, yaz=True)
        self.assertEqual(rapor['tablolar']['makale_hastalik']['eklenen'], 1)
        self.assertEqual(db.tables['sonuc'][0]['hastalik_id'], 1)

    def test_cli_check_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, i = Path(tmp) / 's.json', Path(tmp) / 'i.json'
            s.write_text(json.dumps(sozluk(), ensure_ascii=False), encoding='utf-8')
            i.write_text(json.dumps(iliski(), ensure_ascii=False), encoding='utf-8')
            with mock.patch.object(NS, 'pdf_kimlikleri', return_value={DOC1: 'a.pdf', DOC2: 'b.pdf'}), \
                    mock.patch.object(NS, 'dogrulanan_makaleler', return_value=([('M-1', DOC1), ('M-2', DOC2)], [])), \
                    mock.patch('sys.stdout'):
                p = T.main(['denetle', '--sozluk', str(s), '--iliski', str(i)])
        self.assertEqual(p['sayilar']['sonuc'], 2)
        self.assertEqual(p['makaleler'], [])


if __name__ == '__main__':
    unittest.main()
