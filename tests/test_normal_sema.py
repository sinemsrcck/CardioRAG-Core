"""src/normal_sema.py: ortak normalize şemanın birebir kurulum planı, şema denetimi ve sözlük arayüzü denetimi.
Kaynak: sql/kardiyo_tam_metin_6_normal.sql (yalnız okunur). Veritabanı / API yok; information_schema sahte imleçle."""
import copy
import hashlib
import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import normal_sema as N

ROOT = Path(__file__).resolve().parents[1]
SRC = N.KAYNAK_SQL
TEXT = SRC.read_text(encoding='utf-8')
KAYNAK = N.kaynak_oku()
SEMA = N.beklenen_sema()
SHAS = {}
for st in KAYNAK['insertler']['makaleler']:
    m = N.INSERT_RE.match(st)
    cols = [c.strip(' `') for c in m.group(2).split(',')]
    for row in N._degerler(m.group(3)):
        rec = dict(zip(cols, row))
        SHAS[rec['makale_id']] = rec['pdf_sha256']


def info_rows(sema, db='hedef', bozma=None):
    """Beklenen şemadan information_schema satırları (TABLES, COLUMNS, TABLE_CONSTRAINTS x KEY_COLUMN_USAGE)."""
    tables, columns, cons = [], [], []
    for t, s in sema['tablolar'].items():
        tables.append((t, 'BASE TABLE', 'InnoDB', s['harmanlama']))
        for i, c in enumerate(s['sutunlar'], 1):
            text = c['tip'].split('(')[0] in N.METIN_TIPLERI
            columns.append((t, c['ad'], i, c['tip'], 'NO' if c['null_olamaz'] else 'YES', None, 'utf8mb4_bin' if text else None))
        for k, col in enumerate(s['pk'], 1):
            cons.append((t, 'PRIMARY', 'PRIMARY KEY', col, k, None, None))
        for cols in s['unique']:
            for k, col in enumerate(cols, 1):
                cons.append((t, cols[0], 'UNIQUE', col, k, None, None))
        for j, (cols, rt, rc) in enumerate(s['fk'], 1):
            for k, (col, r) in enumerate(zip(cols, rc), 1):
                cons.append((t, f'{t}_ibfk_{j}', 'FOREIGN KEY', col, k, rt, r))
    for v, vc in sema['viewler'].items():
        tables.append((v, 'VIEW', None, None))
        for i, c in enumerate(vc, 1):
            columns.append((v, c, i, 'text', 'YES', None, 'utf8mb4_bin'))
    if bozma:
        tables, columns, cons = bozma(tables, columns, cons)
    return tables, columns, cons


class FakeCursor:
    def __init__(self, conn):
        self.c, self.r = conn, []

    def execute(self, sql, params=()):
        self.c.log.append(sql)
        tables, columns, cons = self.c.info
        if sql == 'SELECT DATABASE()':
            self.r = [(self.c.db,)]
        elif sql.startswith('SELECT COUNT(*) FROM information_schema.TABLES'):
            self.r = [(self.c.existing,)]
        elif 'FROM information_schema.TABLES' in sql:
            self.r = [(t, k, e, c) for t, k, e, c in tables]
        elif 'FROM information_schema.COLUMNS' in sql:
            self.r = list(columns)
        elif 'information_schema.TABLE_CONSTRAINTS' in sql:
            self.r = list(cons)
        else:
            self.r = []

    def fetchone(self):
        return self.r[0]

    def fetchall(self):
        return list(self.r)

    def close(self):
        pass


class FakeConn:
    def __init__(self, db='hedef_db', existing=0, bozma=None):
        self.db, self.existing, self.log, self.commits = db, existing, [], 0
        self.info = info_rows(SEMA, bozma=bozma)

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1


class SourceTests(unittest.TestCase):
    def test_statement_split_respects_strings_and_comments(self):
        sts = N.ifadeler("-- yorum; burada\nSELECT 'a;b', 'it\\'s; x';\nINSERT INTO t VALUES ('--değil');")
        self.assertEqual(sts, ["SELECT 'a;b', 'it\\'s; x'", "INSERT INTO t VALUES ('--değil')"])
        with self.assertRaises(N.NormalSemaHatasi):
            N.ifadeler("SELECT 'kapanmamış")

    def test_source_has_twelve_tables_and_one_view_verbatim(self):
        names = [t for t, _ in KAYNAK['tablolar']]
        self.assertEqual(names, ['makaleler', 'icd10_who', 'tkd_kurallari', 'hastalik', 'semptom', 'tani', 'tedavi',
                                 'makale_hastalik', 'hastalik_semptom', 'hastalik_tani', 'hastalik_tedavi', 'sonuc'])
        self.assertEqual([v for v, _ in KAYNAK['viewler']], ['hastalik_genel_bakis'])
        for _, st in KAYNAK['tablolar'] + KAYNAK['viewler']:
            self.assertIn(st, TEXT)                                                # metin olarak aynen
        kodlar = N.referans_icd10()
        self.assertEqual(len(kodlar), 119)
        self.assertTrue({'I46', 'I61', 'J45.9', 'N18', 'J82'} <= kodlar)

    def test_expected_schema_matches_ddl(self):
        h = SEMA['tablolar']['hastalik']
        self.assertEqual([(c['ad'], c['tip'], c['null_olamaz']) for c in h['sutunlar']],
                         [('hastalik_id', 'int', True), ('ad_tr', 'varchar(500)', True), ('ad_en', 'varchar(500)', False),
                          ('icd10', 'varchar(16)', False)])
        self.assertEqual((h['pk'], h['unique'], h['fk']), (('hastalik_id',), [('ad_en',), ('ad_tr',)],
                                                          [(('icd10',), 'icd10_who', ('kod',))]))
        s = SEMA['tablolar']['sonuc']
        self.assertEqual(s['pk'], ('makale_id', 'satir_no'))
        self.assertEqual({fk[1] for fk in s['fk']}, {'makaleler', 'hastalik', 'tedavi', 'tani'})
        self.assertEqual(SEMA['tablolar']['makale_hastalik']['sutunlar'][2], {'ad': 'hastalik_id', 'tip': 'int', 'null_olamaz': True})
        self.assertEqual(SEMA['viewler']['hastalik_genel_bakis'],
                         ['hastalik', 'icd10', 'katman', 'ad_tr', 'ad_en', 'tur', 'detay', 'makale_id', 'kanit_sayfa', 'kanit_cumle'])
        self.assertTrue(all(t['motor'] == 'innodb' and t['harmanlama'] == 'utf8mb4_bin' for t in SEMA['tablolar'].values()))


class PlanTests(unittest.TestCase):
    def test_plan_uses_only_ddl_reference_data_and_verified_article_ids(self):
        ids = {SHAS['JAMA-2025-333-329'], SHAS['TK-2024-104964']}
        plan = N.kurulum_plani(ids)
        sts = plan['ifadeler']
        self.assertEqual((sts[0], sts[-1]), ('SET FOREIGN_KEY_CHECKS = 0', 'SET FOREIGN_KEY_CHECKS = 1'))
        self.assertEqual([s for s in sts if s.startswith('CREATE TABLE')], [st for _, st in KAYNAK['tablolar']])
        self.assertEqual([s for s in sts if s.startswith('CREATE VIEW')], [st for _, st in KAYNAK['viewler']])
        inserts = [N.INSERT_RE.match(s).group(1) for s in sts if s.startswith('INSERT')]
        self.assertEqual(inserts, ['icd10_who', 'icd10_who', 'tkd_kurallari', 'makaleler'])
        for t in ('icd10_who', 'tkd_kurallari'):
            self.assertTrue(all(st in sts for st in KAYNAK['insertler'][t]))
        mk = sts[-2]
        self.assertTrue(mk.startswith('INSERT INTO `makaleler` (`makale_id`, `pdf_sha256`) VALUES'))
        for banned in ('ozet', 'ana_bulgu', 'tam_metin', 'konular', 'hasta_grubu', 'baslik'):
            self.assertNotIn(banned, mk)
        self.assertEqual({m for m, _ in plan['makaleler']}, {'JAMA-2025-333-329', 'TK-2024-104964'})
        self.assertEqual(len(plan['dogrulanamayan_makaleler']), 4)
        self.assertFalse(any(re.match(r'^\s*(DROP|USE|CREATE\s+DATABASE)', s, re.I) for s in sts))

    def test_no_verified_articles_means_no_article_rows(self):
        plan = N.kurulum_plani(set())
        self.assertFalse(any(s.startswith('INSERT INTO `makaleler`') for s in plan['ifadeler']))
        self.assertEqual(len(plan['dogrulanamayan_makaleler']), 6)

    def test_pdf_ids_are_file_sha256(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'a.pdf'
            p.write_bytes(b'%PDF-1.4 test')
            self.assertEqual(N.pdf_kimlikleri(tmp), {hashlib.sha256(b'%PDF-1.4 test').hexdigest(): 'a.pdf'})

    def test_target_guard(self):
        for bad in ('kardiyo_tam_metin', 'kardiyo_sunum', 'kardiyo_clinical_data', 'kardiyo_rag_sunum',
                    'kardiyo_tam_metin_6_normal', 'mysql', 'kotu-ad', ''):
            with self.assertRaises(N.NormalSemaHatasi):
                N.hedef_denetle(bad)
        self.assertEqual(N.hedef_denetle(N.VARSAYILAN_HEDEF), N.VARSAYILAN_HEDEF)


class UyarlamaTests(unittest.TestCase):
    def test_reference_transaction_rolls_back_on_unexpected_row_count(self):
        conn = Mock(in_transaction=False)
        cur = conn.cursor.return_value
        cur.rowcount = 2
        plan = {'ddl': [], 'referans_dml': [('UPDATE `tkd_kurallari` SET x = %s', (1,))]}
        with patch.object(N, '_uyarlama_oku', return_value=plan):
            with self.assertRaisesRegex(N.NormalSemaHatasi, 'Beklenmeyen referans satırı'):
                N.referanslari_uyarla(conn, 'hedef')
        conn.start_transaction.assert_called_once_with()
        conn.rollback.assert_called_once_with()
        conn.commit.assert_not_called()
        cur.close.assert_called_once_with()

    def test_ddl_only_adds_missing_tkd_columns_and_can_resume(self):
        onceki = N.okunan_sema(FakeConn().cursor(), 'hedef_db')
        self.assertEqual(N.uyarlama_ddl(onceki), [])
        sutunlar = onceki['tablolar']['tkd_kurallari']['sutunlar']
        tercih, kacinilan = N.TKD_KILAVUZ_SUTUNLARI
        sutunlar[:] = [s for s in sutunlar if s['ad'] != kacinilan]
        self.assertEqual(N.uyarlama_ddl(onceki),
                         [f'ALTER TABLE `tkd_kurallari` ADD COLUMN `{kacinilan}` INT NULL AFTER `{tercih}`'])
        sutunlar[:] = [s for s in sutunlar if s['ad'] != tercih]
        ddl, = N.uyarlama_ddl(onceki)
        self.assertEqual(ddl.count('ADD COLUMN'), 2)
        onceki['tablolar']['sonuc']['fk'] = []
        with self.assertRaisesRegex(N.NormalSemaHatasi, 'sonuc: fk'):
            N.uyarlama_ddl(onceki)

    def test_reference_changes_preserve_existing_values_and_are_repeatable(self):
        kaynak = N._referans_satirlari(SRC)
        self.assertEqual(len(kaynak['tkd_kurallari']), 20)
        icd = {r['kod']: r for r in kaynak['icd10_who']}
        self.assertEqual(icd['U07.1']['saglik_bakanligi_adi_tr'], 'COVID-19, virüs tanımlanmış')
        self.assertEqual(icd['N18.5']['saglik_bakanligi_adi_tr'], 'Kronik böbrek hastalığı, evre 5')
        self.assertEqual(N.referans_uyarlama_plani(kaynak, SRC), [])
        mevcut = copy.deepcopy(kaynak)
        u07 = next(r for r in mevcut['icd10_who'] if r['kod'] == 'U07.1')
        u07['saglik_bakanligi_adi_tr'] = 'MERS COV Hastalığı'
        mevcut['icd10_who'].append(dict(u07, kod='EK', kaynak='yerel'))
        mevcut['icd10_who'] = [r for r in mevcut['icd10_who'] if r['kod'] != 'J82']
        kural = mevcut['tkd_kurallari'][0]
        tercih, kacinilan = N.TKD_KILAVUZ_SUTUNLARI
        kural.update(tkd_arsivinde_tercih_sayisi=101, **{tercih: 99, kacinilan: None})
        plan = N.referans_uyarlama_plani(mevcut, SRC)
        self.assertEqual(len(plan), 3)
        self.assertTrue(any(sql.startswith('INSERT INTO `icd10_who`') and args[0] == 'J82' for sql, args in plan))
        self.assertTrue(any(args == ('COVID-19, virüs tanımlanmış', 'U07.1') for _, args in plan))
        tkd_sql, tkd_args = next((sql, args) for sql, args in plan if sql.startswith('UPDATE `tkd_kurallari`'))
        self.assertIn(kacinilan, tkd_sql)
        self.assertNotIn(tercih, tkd_sql)
        self.assertNotIn('tkd_arsivinde_', tkd_sql)
        self.assertEqual(tkd_args[-1], kural['kural'])
        mevcut['tkd_kurallari'].append(dict(kural))
        with self.assertRaisesRegex(N.NormalSemaHatasi, 'yinelenen referans'):
            N.referans_uyarlama_plani(mevcut, SRC)


class SchemaCheckTests(unittest.TestCase):
    def test_identical_schema_has_no_differences(self):
        self.assertEqual(N.sema_farklari(SEMA, N.okunan_sema(FakeConn().cursor(), 'hedef')), [])

    def test_each_kind_of_difference_is_detected(self):
        def change(fn):
            return N.sema_farklari(SEMA, N.okunan_sema(FakeConn(bozma=fn).cursor(), 'hedef'))

        def tip(t, c, k):
            return t, [(a, b, i, 'text' if (a, b) == ('sonuc', 'deger') else ty, n, d, co) for a, b, i, ty, n, d, co in c], k

        def nullable(t, c, k):
            return t, [(a, b, i, ty, 'YES' if (a, b) == ('hastalik', 'ad_tr') else n, d, co) for a, b, i, ty, n, d, co in c], k

        def order(t, c, k):
            rows = [r for r in c if r[0] == 'semptom']
            rows[1], rows[2] = rows[2], rows[1]
            return t, [r for r in c if r[0] != 'semptom'] + rows, k

        def extra_col(t, c, k):
            return t, c + [('sonuc', 'yeni_sutun', 99, 'text', 'YES', None, 'utf8mb4_bin')], k

        def extra_table(t, c, k):
            return t + [('yeni_tablo', 'BASE TABLE', 'InnoDB', 'utf8mb4_bin')], c, k

        def no_unique(t, c, k):
            return t, c, [r for r in k if not (r[0] == 'tani' and r[2] == 'UNIQUE' and r[3] == 'ad_en')]

        def no_fk(t, c, k):
            return t, c, [r for r in k if not (r[0] == 'sonuc' and r[5] == 'tani')]

        def pk(t, c, k):
            return t, c, [r for r in k if not (r[0] == 'hastalik_tedavi' and r[2] == 'PRIMARY KEY' and r[3] == 'satir_no')]

        def collation(t, c, k):
            return [(a, b, e, 'utf8mb4_general_ci' if a == 'tedavi' else co) for a, b, e, co in t], c, k

        def default(t, c, k):
            return t, [(a, b, i, ty, n, "'x'" if (a, b) == ('sonuc', 'yon') else d, co) for a, b, i, ty, n, d, co in c], k

        def no_view(t, c, k):
            return [r for r in t if r[1] != 'VIEW'], [r for r in c if r[0] != 'hastalik_genel_bakis'], k

        for fn, want in ((tip, 'sonuc.deger: tip'), (nullable, 'hastalik.ad_tr: NOT NULL'), (order, 'semptom: sütun adları'),
                         (extra_col, 'sonuc: sütun adları'), (extra_table, 'tablo kümesi'), (no_unique, 'tani: unique'),
                         (no_fk, 'sonuc: fk'), (pk, 'hastalik_tedavi: pk'), (collation, 'tedavi: harmanlama'),
                         (default, 'sonuc.yon: beklenmeyen varsayılan'), (no_view, 'view kümesi')):
            diffs = change(fn)
            self.assertTrue(any(d.startswith(want) for d in diffs), (fn.__name__, diffs))

    def test_install_only_into_empty_target_then_checks_schema(self):
        conn = FakeConn(db='hedef_db')
        out = N.kur(conn, 'hedef_db', {SHAS['JAMA-2025-333-329']})
        self.assertEqual(out['farklar'], [])
        executed = [s for s in conn.log if not s.startswith('SELECT')]
        self.assertEqual(executed, out['plan']['ifadeler'])
        self.assertEqual(conn.commits, 1)
        with self.assertRaises(N.NormalSemaHatasi):
            N.kur(FakeConn(db='hedef_db', existing=3), 'hedef_db', set())       # boş değil: hiçbir şey çalışmaz
        with self.assertRaises(N.NormalSemaHatasi):
            N.kur(FakeConn(db='baska_db'), 'hedef_db', set())
        with self.assertRaises(N.NormalSemaHatasi):
            N.kur(FakeConn(db='kardiyo_tam_metin'), 'kardiyo_tam_metin', set())


def sozluk():
    h = lambda c: hashlib.sha256(c.encode()).hexdigest()  # noqa: E731
    return {'arayuz_surumu': N.ARAYUZ_SURUMU,
            'hastalik': [{'hastalik_id': 1, 'ad_tr': 'Atriyal fibrilasyon', 'ad_en': 'Atrial fibrillation', 'icd10': 'I48',
                          'kaynak_adaylar': [h('a')], 'yuzey_bicimleri': ['atrial fibrillation', 'AF']}],
            'semptom': [{'semptom_id': 1, 'ad_tr': 'Çarpıntı', 'ad_en': 'Palpitations', 'kaynak_adaylar': [h('b')],
                         'yuzey_bicimleri': ['palpitations']}],
            'tani': [{'tani_id': 1, 'ad_tr': 'Elektrokardiyografi', 'ad_en': 'ECG', 'tur': 'EKG / ritim izlemi',
                      'kaynak_adaylar': [h('c')], 'yuzey_bicimleri': ['ECG']}],
            'tedavi': [{'tedavi_id': 1, 'ad_tr': 'Antikoagülasyon', 'ad_en': 'Anticoagulation', 'tur': None,
                        'kaynak_adaylar': [h('d')], 'yuzey_bicimleri': ['anticoagulation']}]}


class DictionaryInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.icd = N.referans_icd10()
        self.assertIn('I48', self.icd)

    def test_valid_dictionary_passes(self):
        self.assertEqual(N.sozluk_dogrula(sozluk(), self.icd), [])

    def test_schema_constraints_and_interface_rules_enforced(self):
        cases = []
        d = sozluk(); d['hastalik'].append(dict(d['hastalik'][0], ad_en='X', ad_tr='Y', kaynak_adaylar=['e' * 64])); cases.append((d, 'hastalik_id tekrar'))
        d = sozluk(); d['semptom'][0]['ad_tr'] = ' '; cases.append((d, 'ad_tr zorunlu'))
        d = sozluk(); d['tani'].append(dict(d['tani'][0], tani_id=2, ad_tr='Başka', kaynak_adaylar=['f' * 64])); cases.append((d, 'ad_en tekrar'))
        d = sozluk(); d['hastalik'][0]['icd10'] = 'Z99.9'; cases.append((d, "icd10 'Z99.9'"))
        d = sozluk(); d['tedavi'].append(dict(d['tedavi'][0], tedavi_id=2, ad_tr='B', ad_en='B')); cases.append((d, 'iki varlığa eşlenmiş'))
        d = sozluk(); d['hastalik'][0]['ad_tr'] = 'x' * 501; cases.append((d, 'ad_tr 501 karakter'))
        d = sozluk(); d['hastalik'][0]['yeni_alan'] = 1; cases.append((d, 'şemada olmayan alan'))
        d = sozluk(); d['semptom'][0]['semptom_id'] = '1'; cases.append((d, 'semptom_id pozitif tamsayı'))
        d = sozluk(); d['tani'][0]['kaynak_adaylar'] = []; cases.append((d, 'kaynak_adaylar boş olmayan'))
        d = sozluk(); d['tani'][0]['yuzey_bicimleri'] = []; cases.append((d, 'yuzey_bicimleri boş olmayan'))
        d = sozluk(); d['arayuz_surumu'] = 'v0'; cases.append((d, 'arayuz_surumu'))
        d = sozluk(); del d['tedavi']; cases.append((d, 'tedavi: liste yok'))
        for data, want in cases:
            errors = N.sozluk_dogrula(data, self.icd)
            self.assertTrue(any(want in e for e in errors), (want, errors))

    def test_unknown_candidate_hash_detected_when_known_set_given(self):
        data = sozluk()
        known = {x for t in N.SOZLUK_TABLOLARI for it in data[t] for x in it['kaynak_adaylar']}
        self.assertEqual(N.sozluk_dogrula(data, self.icd, known), [])
        self.assertTrue(N.sozluk_dogrula(data, self.icd, set(list(known)[1:])))

    def test_case_sensitive_uniqueness_like_utf8mb4_bin(self):
        data = sozluk()
        data['tedavi'].append(dict(copy.deepcopy(data['tedavi'][0]), tedavi_id=2, ad_tr='antikoagülasyon',
                                   ad_en='anticoagulation', kaynak_adaylar=['a' * 64]))
        self.assertEqual(N.sozluk_dogrula(data, self.icd), [])


def kaynak_degerleri():
    """Kaynak SQL INSERT'lerinden (tablo, sütun) -> NULL olmayan değer kümesi."""
    out = {}
    for tablo, stmts in KAYNAK['insertler'].items():
        for stmt in stmts:
            m = N.INSERT_RE.match(stmt)
            cols = [c.strip(' `') for c in m.group(2).split(',')]
            for row in N._degerler(m.group(3)):
                for c, v in zip(cols, row):
                    if (tablo, c) in N.DEGER_KUMELERI and v is not None:
                        out.setdefault((tablo, c), set()).add(v)
    return out


class SharedValueSetTests(unittest.TestCase):
    def test_value_sets_equal_source_sql_values(self):
        kaynak = kaynak_degerleri()
        self.assertEqual(set(kaynak), set(N.DEGER_KUMELERI))
        birlesim = {}
        for key, kume in N.DEGER_KUMELERI.items():
            self.assertTrue(kaynak[key] <= set(kume), (key, kaynak[key] - set(kume)))   # sütundaki her değer kümede
            birlesim.setdefault(kume, set()).update(kaynak[key])
        for kume, degerler in birlesim.items():            # küme = kaynaktaki tüm sütunlarının değerlerinin birleşimi
            self.assertEqual(set(kume), degerler)

    def test_value_set_columns_exist_in_schema(self):
        for tablo, sutun in N.DEGER_KUMELERI:
            self.assertIn(sutun, [c['ad'] for c in SEMA['tablolar'][tablo]['sutunlar']], (tablo, sutun))

    def test_proposed_lists_exact(self):
        self.assertEqual(N.TANI_TUR, ('görüntüleme', 'laboratuvar / biyobelirteç', 'EKG / ritim izlemi',
                                      'risk / prognoz skoru', 'tanı ölçütü / eşik', 'invaziv tanı işlemi',
                                      'fizik muayene / klinik skor', 'diğer'))
        self.assertEqual(N.TEDAVI_TUR, ('ilaç', 'girişimsel işlem', 'cihaz', 'cerrahi', 'yaşam tarzı / rehabilitasyon', 'diğer'))
        self.assertEqual(N.ROL, ('incelenen', 'arka plan'))
        self.assertEqual(N.ILISKI, ('semptom tanıda görülür', 'diğer'))
        self.assertEqual(N.YON, ('olumlu', 'olumsuz', 'nötr / anlamsız', 'belirsiz'))
        for kume in set(N.DEGER_KUMELERI.values()):
            self.assertEqual(len(kume), len(set(kume)))
            self.assertTrue(all(v == v.strip() and v for v in kume))

    def test_deger_hatasi(self):
        self.assertIsNone(N.deger_hatasi('sonuc', 'yon', 'nötr / anlamsız'))
        self.assertIsNone(N.deger_hatasi('sonuc', 'yon', None))
        self.assertIsNone(N.deger_hatasi('sonuc', 'deger', 'serbest'))      # kümesi olmayan sütun
        self.assertIn('ortak değer kümesinde yok', N.deger_hatasi('sonuc', 'yon', 'notr / anlamsiz'))
        self.assertIn('ortak değer kümesinde yok', N.deger_hatasi('sonuc', 'etki_turu', 'oran / yuzde'))

    def test_dictionary_tur_must_be_in_shared_set(self):
        icd = N.referans_icd10()
        d = sozluk(); d['tani'][0]['tur'] = 'EKG'
        self.assertTrue(any("tani.tur 'EKG'" in e for e in N.sozluk_dogrula(d, icd)))
        d = sozluk(); d['tedavi'][0]['tur'] = 'ilac'
        self.assertTrue(any("tedavi.tur 'ilac'" in e for e in N.sozluk_dogrula(d, icd)))
        d = sozluk(); d['tedavi'][0]['tur'] = 'ilaç'
        self.assertEqual(N.sozluk_dogrula(d, icd), [])


if __name__ == '__main__':
    unittest.main()
