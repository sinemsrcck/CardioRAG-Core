import csv
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from src import normal_karsilastir as K
from src import normal_sema as NS

GERCEK_SQL = NS.KAYNAK_SQL


def h(i, ad_en, ad_tr, icd10=None):
    return {'hastalik_id': i, 'ad_tr': ad_tr, 'ad_en': ad_en, 'icd10': icd10}


def t(i, ad_en, ad_tr, tur=None):
    return {'tedavi_id': i, 'ad_tr': ad_tr, 'ad_en': ad_en, 'tur': tur}


def taraf(hastalik=(), tedavi=()):
    d = K.bos()
    d['hastalik'], d['tedavi'] = list(hastalik), list(tedavi)
    return d


BIZIM = taraf([h(1, 'Atrial fibrillation', 'Atriyal fibrilasyon', 'I48'),
               h(2, 'Heart failure', 'Kalp yetersizliği', 'I50'),
               h(3, 'Coronary artery diseases', 'Koroner arter hastalığı', None),
               h(4, 'Sepsis', 'Sepsis', 'A41.9'),
               h(5, 'Hypertension', 'Hipertansiyon', 'I10')],
              [t(1, 'Warfarin', 'Varfarin', 'ilaç')])
DIGER = taraf([h(70, 'atrial fibrillation', 'Atriyal fibrilasyon', 'I48.9'),
               h(71, 'Cardiac failure', 'Kalp yetersizliği', 'I50'),
               h(72, 'Coronary artery disease', 'Koroner arter hastalığı', 'I25'),
               h(73, 'Septicemia', 'Septisemi', 'A41.9'),
               h(74, 'Stroke', 'İnme', None)],
              [t(9, 'warfarin', 'Varfarin', 'girişimsel işlem')])


def ozet(s, tur='hastalik'):
    return s['ozet']['turler'][tur]


def ciftler(s, tur='hastalik', ters=False):
    out = set()
    for r in s['satirlar'][tur]:
        if r['durum'] == 'ortak':
            a, b = r['bizim_id'], r['diger_id']
            out.add((r['eslesme_yolu'], b, a) if ters else (r['eslesme_yolu'], a, b))
    return out


class EslesmeTest(unittest.TestCase):
    def test_id_farkli_ad_ayni_ortak(self):
        s = K.sozluk_karsilastir(BIZIM, DIGER)
        self.assertIn(('ad_en', 1, 70), ciftler(s))
        self.assertIn(('ad_en', 3, 72), ciftler(s))                    # çoğul / harf farkı anahtarla birleşir
        self.assertIn(('ad_en', 1, 9), ciftler(s, 'tedavi'))

    def test_ad_tr_yolu(self):
        s = K.sozluk_karsilastir(BIZIM, DIGER)
        self.assertIn(('ad_tr', 2, 71), ciftler(s))                    # ad_en farklı, ad_tr aynı
        o = ozet(s)
        self.assertEqual(o['ortak_yol'], {'ad_en': 2, 'ad_tr': 1})
        self.assertEqual((o['ortak'], o['yalniz_bizde'], o['yalniz_digerde']), (3, 2, 2))
        r = next(r for r in s['satirlar']['hastalik'] if r['bizim_id'] == 2)
        self.assertEqual(r['farklar'], 'ad_en')

    def test_icd_farki_raporlanir_ve_tek_basina_eslesme_sayilmaz(self):
        s = K.sozluk_karsilastir(BIZIM, DIGER)
        o = ozet(s)
        self.assertEqual(o['icd10'], {'ikisinde_ayni': 1, 'farkli': 1, 'yalniz_bizde_dolu': 0,
                                      'yalniz_digerde_dolu': 1, 'ikisinde_bos': 0})
        self.assertEqual(o['ortaklarda_alan_farki']['icd10'], 2)
        self.assertNotIn((4, 73), {(a, b) for _, a, b in ciftler(s)})   # Sepsis / Septicemia: yalnız ICD ortak
        self.assertEqual(o['icd10_ortak_ad_eslesmeyen'], [{'icd10': 'A41.9', 'bizde': ['Sepsis'], 'digerde': ['Septicemia']}])
        self.assertEqual(ozet(s, 'tedavi')['ortaklarda_alan_farki'], {'ad_en': 1, 'ad_tr': 0, 'tur': 1})

    def test_simetri(self):
        ab, ba = K.sozluk_karsilastir(BIZIM, DIGER), K.sozluk_karsilastir(DIGER, BIZIM)
        for tur in K.SOZLUK:
            self.assertEqual(ciftler(ab, tur), ciftler(ba, tur, ters=True))
            x, y = ozet(ab, tur), ozet(ba, tur)
            self.assertEqual((x['ortak'], x['yalniz_bizde'], x['yalniz_digerde']), (y['ortak'], y['yalniz_digerde'], y['yalniz_bizde']))
            self.assertEqual(x['ortaklarda_alan_farki'], y['ortaklarda_alan_farki'])

    def test_ayni_anahtar_birden_cok_tek_tek_ve_deterministik(self):
        a = taraf([h(1, 'Angina', 'Anjina'), h(2, 'angina', 'Anjina pektoris')])
        b = taraf([h(5, 'ANGINA', 'Anjina')])
        s = K.sozluk_karsilastir(a, b)
        self.assertEqual((ozet(s)['ortak'], ozet(s)['yalniz_bizde']), (1, 1))
        self.assertEqual(ciftler(s), ciftler(K.sozluk_karsilastir(a, b)))
        self.assertEqual(ciftler(s), ciftler(K.sozluk_karsilastir(b, a), ters=True))

    def test_rapor_dili(self):
        metin = json.dumps(K.sozluk_karsilastir(BIZIM, DIGER)['ozet'], ensure_ascii=False).lower()
        for yasak in ('dogruluk', 'doğruluk', 'precision', 'recall', 'accuracy', 'referans_dogru'):
            self.assertNotIn(yasak, metin)


class OkuyucuTest(unittest.TestCase):
    def test_sql_okuyucu_gercek_dosya(self):
        d = K.sql_dosyasindan(GERCEK_SQL)
        self.assertEqual([len(d[t]) for t in K.SOZLUK], [171, 18, 139, 174])
        self.assertIsInstance(d['hastalik'][0]['hastalik_id'], int)
        self.assertEqual(set(d), set(K.TABLOLAR))
        s = K.sozluk_karsilastir(d, d)                                 # kendisiyle: tam örtüşme
        for tur in K.SOZLUK:
            self.assertEqual((ozet(s, tur)['yalniz_bizde'], ozet(s, tur)['yalniz_digerde']), (0, 0))
            self.assertEqual(ozet(s, tur)['ortaklarda_tam_uyum'], ozet(s, tur)['ortak'])

    def test_json_okuyucu(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, q = Path(tmp) / 's.json', Path(tmp) / 'i.json'
            p.write_text(json.dumps({'arayuz_surumu': 'normal-sozluk-v1', 'hastalik': [
                {**h(1, 'Sepsis', 'Sepsis', 'A41.9'), 'kaynak_adaylar': ['x'], 'yuzey_bicimleri': ['sepsis']}],
                'semptom': [], 'tani': [], 'tedavi': []}), encoding='utf-8')
            q.write_text(json.dumps({'satirlar': {'sonuc': [{'makale_id': 'M', 'satir_no': 1}]}}), encoding='utf-8')
            d = K.json_dosyalarindan(p, q)
        self.assertEqual(d['hastalik'], [h(1, 'Sepsis', 'Sepsis', 'A41.9')])
        self.assertEqual(d['sonuc'], [{'makale_id': 'M', 'satir_no': 1}])
        self.assertEqual(d['makale_hastalik'], [])

    def test_mysql_yalniz_select(self):
        class Imlec:
            def __init__(self):
                self.sorgular = []

            def execute(self, sql):
                self.sorgular.append(sql)

            def fetchall(self):
                return [{'x': 1}]

            def close(self):
                pass

        class Baglanti:
            def __init__(self):
                self.imlec = Imlec()

            def cursor(self, dictionary=False):
                assert dictionary
                return self.imlec

            def commit(self):
                raise AssertionError('commit çağrılmamalı')

        c = Baglanti()
        d = K.mysqlden(c, 'kardiyo_test')
        self.assertEqual(len(c.imlec.sorgular), len(K.TABLOLAR))
        self.assertTrue(all(q.startswith('SELECT * FROM `kardiyo_test`.') for q in c.imlec.sorgular))
        self.assertEqual(d['hastalik'], [{'x': 1}])
        with self.assertRaises(ValueError):
            K.mysqlden(c, 'x`; DROP TABLE y')


class CiktiTest(unittest.TestCase):
    def test_cli_yazim_girdileri_degistirmez_var_olani_ezmez(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bizim = tmp / 'sozluk.json'
            bizim.write_text(json.dumps({'arayuz_surumu': 'normal-sozluk-v1', 'hastalik': BIZIM['hastalik'],
                                         'semptom': [], 'tani': [], 'tedavi': BIZIM['tedavi']}), encoding='utf-8')
            once = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (bizim, Path(GERCEK_SQL))}
            kok = tmp / 'kars'
            args = ['sozluk', '--bizim-json', str(bizim), '--diger-sql', str(GERCEK_SQL), '--cikti-dizini', str(kok)]
            self.assertEqual(K.main(args, log=lambda *_: None), 0)
            self.assertEqual(K.main(args, log=lambda *_: None), 0)
            kosular = sorted(p for p in kok.iterdir() if p.is_dir())
            self.assertEqual(len(kosular), 2)                          # ikinci koşu ayrı klasör
            for d in kosular:
                self.assertEqual(sorted(p.name for p in d.iterdir()),
                                 ['hastalik.csv', 'ozet.json', 'semptom.csv', 'tani.csv', 'tedavi.csv'])
            ham = (kosular[0] / 'hastalik.csv').read_bytes()
            self.assertTrue(ham.startswith(b'\xef\xbb\xbf'))            # UTF-8 BOM
            rows = list(csv.DictReader((kosular[0] / 'hastalik.csv').open(encoding='utf-8-sig')))
            o = json.loads((kosular[0] / 'ozet.json').read_text(encoding='utf-8'))['turler']['hastalik']
            self.assertEqual((o['bizde'], o['digerde']), (5, 171))
            self.assertEqual(len(rows), o['ortak'] + o['yalniz_bizde'] + o['yalniz_digerde'])
            self.assertEqual({p: hashlib.sha256(p.read_bytes()).hexdigest() for p in once}, once)

    def test_ayni_saniyede_yeni_klasor(self):
        with tempfile.TemporaryDirectory() as tmp:
            an = datetime(2026, 12, 2, 10, 0, 0)
            a = K.kosu_dizini(tmp, an)
            (a / 'ozet.json').write_text('{}', encoding='utf-8')
            b = K.kosu_dizini(tmp, an)
            self.assertNotEqual(a, b)
            self.assertEqual((a / 'ozet.json').read_text(encoding='utf-8'), '{}')


if __name__ == '__main__':
    unittest.main()
