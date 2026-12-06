import csv
import hashlib
import json
import re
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

    def test_mysqldump_bicimi(self):
        """mysqldump: sütun özellikli DDL (CHARACTER SET … COLLATE), kısıt satırları, sütun listesiz INSERT."""
        dump = ("-- MySQL dump\n/*!40101 SET NAMES utf8mb4 */;\nDROP TABLE IF EXISTS `hastalik`;\n"
                "CREATE TABLE `hastalik` (\n  `hastalik_id` int NOT NULL AUTO_INCREMENT,\n"
                "  `ad_tr` varchar(200) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,\n"
                "  `ad_en` varchar(200) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL,\n"
                "  `icd10` varchar(10) DEFAULT NULL,\n  PRIMARY KEY (`hastalik_id`),\n"
                "  UNIQUE KEY `ad_tr` (`ad_tr`),\n  KEY `icd10` (`icd10`),\n"
                "  CONSTRAINT `fk1` FOREIGN KEY (`icd10`) REFERENCES `icd10_who` (`kod`)\n"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;\n"
                "LOCK TABLES `hastalik` WRITE;\n"
                "INSERT INTO `hastalik` VALUES (1,'Sepsis','Sepsis','A41.9'),(2,'Şok;x','Shock',NULL);\n"
                "UNLOCK TABLES;\n")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'd.sql'
            p.write_text(dump, encoding='utf-8')
            d = K.sql_dosyasindan(p)
            sema, _ = K.dump_oku(p)
            self.assertEqual(d['hastalik'], [h(1, 'Sepsis', 'Sepsis', 'A41.9'), h(2, 'Shock', 'Şok;x')])
            self.assertEqual(sema['hastalik']['sutunlar'], ['hastalik_id', 'ad_tr', 'ad_en', 'icd10'])
            self.assertEqual(sema['hastalik']['not_null'], {'hastalik_id', 'ad_tr'})
            self.assertEqual(sema['hastalik']['fk'], [(('icd10',), 'icd10_who', ('kod',))])
            p.write_text(dump.replace("'A41.9')", "'A41.9',9)"), encoding='utf-8')
            with self.assertRaises(NS.NormalSemaHatasi):                # değer sayısı tutmuyor: sessiz kesme yok
                K.sql_dosyasindan(p)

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


def iliski_taraflari():
    """Aynı varlıklar farklı id'lerle; ilişki satırları farklı satir_no'larla."""
    a = taraf([h(1, 'Atrial fibrillation', 'Atriyal fibrilasyon', 'I48')],
              [t(1, 'Warfarin', 'Varfarin'), t(2, 'Apixaban', 'Apiksaban')])
    b = taraf([h(70, 'atrial fibrillation', 'Atriyal fibrilasyon', 'I48')],
              [t(9, 'warfarin', 'Varfarin'), t(8, 'Dabigatran', 'Dabigatran')])
    a['makale_hastalik'] = [
        {'makale_id': 'M1', 'satir_no': 1, 'hastalik_id': 1, 'baglam': 'literatür', 'kanit_sayfa': '1',
         'kanit_cumle': 'AF affects 10 million adults.'}]
    b['makale_hastalik'] = [
        {'makale_id': 'M1', 'satir_no': 4, 'hastalik_id': 70, 'baglam': 'literatür', 'kanit_sayfa': '1',
         'kanit_cumle': 'In the US, AF affects 10 million adults in total.'}]
    a['hastalik_tedavi'] = [
        {'makale_id': 'M1', 'satir_no': 1, 'hastalik_id': 1, 'tedavi_id': 1, 'baglam': 'literatür', 'kanit_sayfa': '2',
         'kanit_cumle': 'Warfarin is used in AF.'},
        {'makale_id': 'M1', 'satir_no': 2, 'hastalik_id': 1, 'tedavi_id': 2, 'baglam': 'literatür', 'kanit_sayfa': '2',
         'kanit_cumle': 'Apixaban is used in AF.'}]
    b['hastalik_tedavi'] = [
        {'makale_id': 'M1', 'satir_no': 7, 'hastalik_id': 70, 'tedavi_id': 9, 'baglam': 'çalışma bulgusu',
         'kanit_sayfa': '2', 'kanit_cumle': 'Warfarin is used in AF.'},
        {'makale_id': 'M1', 'satir_no': 8, 'hastalik_id': None, 'tedavi_id': 8, 'baglam': 'literatür',
         'kanit_sayfa': '2', 'kanit_cumle': 'Apixaban is used in AF.'}]               # farklı tedavi: ortak değil
    a['sonuc'] = [
        {'makale_id': 'M1', 'satir_no': 1, 'hastalik_id': 1, 'tedavi_id': 1, 'tani_id': None, 'olcut': 'Stroke risk',
         'etki_turu': 'HR', 'deger': '0,36', 'ci95': '0,2–0,5', 'p': '<0,001', 'yon': 'olumlu', 'baglam': 'çalışma bulgusu',
         'kanit_sayfa': '3', 'kanit_cumle': 'Warfarin lowered stroke risk (HR 0.36).'}]
    b['sonuc'] = [
        {'makale_id': 'M1', 'satir_no': 3, 'hastalik_id': None, 'tedavi_id': 9, 'tani_id': None,
         'olcut': 'İnme riski — varfarin', 'etki_turu': 'HR', 'deger': '0.36', 'ci95': '0.2-0.5', 'p': '< 0.01',
         'yon': 'olumlu', 'baglam': 'çalışma bulgusu', 'kanit_sayfa': '3',
         'kanit_cumle': 'Warfarin lowered stroke risk (HR 0.36).'},
        {'makale_id': 'M2', 'satir_no': 1, 'hastalik_id': None, 'tedavi_id': None, 'tani_id': None, 'olcut': 'x',
         'etki_turu': None, 'deger': None, 'ci95': None, 'p': None, 'yon': None, 'baglam': None, 'kanit_sayfa': '1',
         'kanit_cumle': 'Mortality was 5%.'}]
    return a, b


def tablo_ozeti(s, tablo):
    return s['ozet']['tablolar'][tablo]


def iliski_ciftleri(s, tablo, ters=False):
    return {(r['bizim_satir_no'], r['diger_satir_no'])[::-1 if ters else 1]
            for r in s['satirlar'][tablo] if r['durum'] == 'ortak'}


class IliskiTest(unittest.TestCase):
    def test_kanit_icerme_eslesmesi(self):
        a, b = iliski_taraflari()
        s = K.iliski_karsilastir(a, b)
        o = tablo_ozeti(s, 'makale_hastalik')
        self.assertEqual((o['ortak'], o['eslesme']), (1, {'esit': 0, 'icerme': 1}))
        self.assertEqual(K.kanit_uyumu(K.kanit_normalize('AF.'), K.kanit_normalize('AF is common in adults.')), None)
        self.assertEqual(K.kanit_uyumu(K.kanit_normalize('Warfarin  is used.'), K.kanit_normalize('warfarin is USED')),
                         'esit')

    def test_id_farkli_ad_ayni_iliski_ortak(self):
        a, b = iliski_taraflari()
        s = K.iliski_karsilastir(a, b)
        o = tablo_ozeti(s, 'hastalik_tedavi')
        self.assertEqual((o['ortak'], o['yalniz_bizde'], o['yalniz_digerde']), (1, 1, 1))
        self.assertEqual(iliski_ciftleri(s, 'hastalik_tedavi'), {(1, 7)})
        self.assertEqual(o['alan_uyumu']['hastalik']['ayni'], 1)
        self.assertEqual(o['alan_uyumu']['baglam']['farkli'], 1)
        self.assertEqual(o['varligi_ortak_olmayan'], {'bizde': 1, 'digerde': 1})
        r = next(r for r in s['satirlar']['hastalik_tedavi'] if r['durum'] == 'ortak')
        self.assertEqual(r['varliklar'], 'Warfarin')

    def test_sayisal_normalize(self):
        n = K.sayi_normalize
        self.assertEqual(n('0,36'), n('0.36'))
        self.assertEqual(n('0.360'), n('0.36'))
        self.assertEqual(n('12 %'), n('12%'))
        self.assertEqual(n('0,2–0,5'), n('0.2-0.5'))
        self.assertEqual(n('<0,001'), n('< 0.001'))
        self.assertNotEqual(n('0.36'), n('0.37'))
        self.assertIsNone(n(None))
        a, b = iliski_taraflari()
        o = tablo_ozeti(K.iliski_karsilastir(a, b), 'sonuc')
        self.assertEqual(o['ortak'], 1)                                    # olcut farklı ama eşleşme olcut'a bakmaz
        u = {k: next(d for d, n_ in v.items() if n_) for k, v in o['alan_uyumu'].items()}
        self.assertEqual(u, {'kanit_sayfa': 'ayni', 'baglam': 'ayni', 'hastalik': 'birinde_bos', 'tedavi': 'ayni',
                             'tani': 'ikisinde_bos', 'deger': 'ayni', 'ci95': 'ayni', 'p': 'farkli', 'etki_turu': 'ayni',
                             'yon': 'ayni'})

    def test_simetri(self):
        a, b = iliski_taraflari()
        ab, ba = K.iliski_karsilastir(a, b), K.iliski_karsilastir(b, a)
        for tablo in K.ILISKI_TABLOLARI:
            x, y = tablo_ozeti(ab, tablo), tablo_ozeti(ba, tablo)
            self.assertEqual((x['ortak'], x['yalniz_bizde'], x['yalniz_digerde']),
                             (y['ortak'], y['yalniz_digerde'], y['yalniz_bizde']))
            self.assertEqual(x['alan_uyumu'], y['alan_uyumu'])
            self.assertEqual(iliski_ciftleri(ab, tablo), iliski_ciftleri(ba, tablo, ters=True))
            self.assertEqual(x['ortusme_bizim_icinde'], y['ortusme_diger_icinde'])

    def test_ayni_cumleden_birden_cok_sonuc_alan_uyumuyla_eslesir(self):
        a, b = taraf(), taraf()
        satir = lambda no, deger: {'makale_id': 'M', 'satir_no': no, 'hastalik_id': None, 'tedavi_id': None,
                                   'tani_id': None, 'olcut': 'o', 'etki_turu': 'HR', 'deger': deger, 'ci95': None,
                                   'p': None, 'yon': None, 'baglam': None, 'kanit_sayfa': '1',
                                   'kanit_cumle': 'HR was 0.5 and 0.7 respectively.'}
        a['sonuc'] = [satir(1, '0,5'), satir(2, '0,7')]
        b['sonuc'] = [satir(9, '0.7'), satir(8, '0.5')]
        s = K.iliski_karsilastir(a, b)
        self.assertEqual(iliski_ciftleri(s, 'sonuc'), {(1, 8), (2, 9)})
        self.assertEqual(tablo_ozeti(s, 'sonuc')['alan_uyumu']['deger']['ayni'], 2)

    def test_sonuc_ayni_kanit_tedavi_bir_tarafta_bos_ortak(self):
        a, b = iliski_taraflari()
        b['sonuc'][0]['tedavi_id'] = None                              # diğer tarafta tedavi bağlantısı yok
        s = K.iliski_karsilastir(a, b)
        o = tablo_ozeti(s, 'sonuc')
        self.assertEqual((o['ortak'], o['yalniz_bizde']), (1, 0))
        self.assertEqual(o['alan_uyumu']['tedavi'], {'ayni': 0, 'farkli': 0, 'birinde_bos': 1, 'ikisinde_bos': 0})
        r = next(r for r in s['satirlar']['sonuc'] if r['durum'] == 'ortak')
        self.assertEqual((r['uyum_tedavi'], r['bizim_tedavi'], r['diger_tedavi']), ('birinde_bos', 'Warfarin', ''))
        b['sonuc'][0]['tedavi_id'] = 8                                 # farklı tedavi: yine ortak, uyum 'farkli'
        o = tablo_ozeti(K.iliski_karsilastir(a, b), 'sonuc')
        self.assertEqual((o['ortak'], o['alan_uyumu']['tedavi']['farkli']), (1, 1))

    def test_sonuc_cift_secimi_once_deger_sonra_tedavi(self):
        a, b = iliski_taraflari()
        kanit = 'Warfarin and apixaban gave HR 0.5 and 0.7.'
        satir = lambda no, tedavi, deger: {
            'makale_id': 'M3', 'satir_no': no, 'hastalik_id': None, 'tedavi_id': tedavi, 'tani_id': None,
            'olcut': 'o', 'etki_turu': 'HR', 'deger': deger, 'ci95': None, 'p': None, 'yon': None, 'baglam': None,
            'kanit_sayfa': '5', 'kanit_cumle': kanit}
        a['sonuc'] = [satir(1, 1, '0,5'), satir(2, None, '0,7')]
        b['sonuc'] = [satir(9, 9, '0.7'), satir(8, None, '0.5')]       # tedavi uyumu deger uyumuyla çelişiyor
        s = K.iliski_karsilastir(a, b)
        self.assertEqual(iliski_ciftleri(s, 'sonuc'), {(1, 8), (2, 9)})          # deger önce
        a['sonuc'] = [satir(1, 1, '0,5'), satir(2, None, '0,5')]
        b['sonuc'] = [satir(8, None, '0.5'), satir(9, 9, '0.5')]
        s = K.iliski_karsilastir(a, b)
        self.assertEqual(iliski_ciftleri(s, 'sonuc'), {(1, 9), (2, 8)})          # deger eşitse tedavi uyumu
        self.assertEqual(iliski_ciftleri(s, 'sonuc'),
                         iliski_ciftleri(K.iliski_karsilastir(b, a), 'sonuc', ters=True))

    def test_makale_tablo_raporu_ve_dil(self):
        a, b = iliski_taraflari()
        s = K.iliski_karsilastir(a, b)
        m2 = tablo_ozeti(s, 'sonuc')['makaleler']['M2']
        self.assertEqual(m2, {'bizde': 0, 'digerde': 1, 'ortak': 0, 'yalniz_bizde': 0, 'yalniz_digerde': 1,
                              'ortusme_bizim_icinde': None, 'ortusme_diger_icinde': 0.0})
        self.assertIn({'makale_id': 'M1', 'tablo': 'hastalik_tedavi', 'bizde': 2, 'digerde': 2, 'ortak': 1,
                       'yalniz_bizde': 1, 'yalniz_digerde': 1, 'ortusme_bizim_icinde': 0.5,
                       'ortusme_diger_icinde': 0.5}, s['makale_tablo'])
        metin = json.dumps(s['ozet'], ensure_ascii=False).lower()
        for yasak in ('doğruluk', 'dogruluk', 'precision', 'recall', 'accuracy'):
            self.assertNotIn(yasak, metin)

    def test_hepsi_mysql_yalniz_select_ve_csv(self):
        a, b = iliski_taraflari()
        dbs = {'bizim_db': a, 'diger_db': b}

        class Imlec:
            def __init__(self, sorgular):
                self.sorgular, self.son = sorgular, None

            def execute(self, sql):
                self.sorgular.append(sql)
                m = re.match(r'SELECT \* FROM `(\w+)`\.`(\w+)`$', sql)
                self.son = dbs[m.group(1)][m.group(2)]

            def fetchall(self):
                return [dict(r) for r in self.son]

            def close(self):
                pass

        class Baglanti:
            sorgular = []
            kapandi = False

            def cursor(self, dictionary=False):
                return Imlec(self.sorgular)

            def close(self):
                Baglanti.kapandi = True

        with tempfile.TemporaryDirectory() as tmp:
            kod = K.main(['hepsi', '--mysql', 'bizim_db', 'diger_db', '--cikti-dizini', tmp],
                         log=lambda *_: None, baglanti_fabrikasi=Baglanti)
            self.assertEqual(kod, 0)
            d = next(Path(tmp).iterdir())
            adlar = sorted(p.name for p in d.iterdir())
            ozet_ = json.loads((d / 'ozet.json').read_text(encoding='utf-8'))
            mt = list(csv.DictReader((d / 'iliski_makale_tablo.csv').open(encoding='utf-8-sig')))
            ht = list(csv.DictReader((d / 'iliski_hastalik_tedavi.csv').open(encoding='utf-8-sig')))
        self.assertTrue(all(q.startswith('SELECT ') for q in Baglanti.sorgular))
        self.assertEqual(len(Baglanti.sorgular), 2 * len(K.TABLOLAR))
        self.assertTrue(Baglanti.kapandi)
        self.assertIn('iliski_sonuc.csv', adlar)
        self.assertIn('hastalik.csv', adlar)
        self.assertEqual(ozet_['kaynaklar'], {'bizim': 'mysql:bizim_db', 'diger': 'mysql:diger_db'})
        self.assertEqual(ozet_['turler']['tedavi']['ortak'], 1)
        self.assertEqual(ozet_['iliski']['tablolar']['hastalik_tedavi']['ortak'], 1)
        self.assertEqual(len(mt), 4)
        self.assertEqual(sorted(r['durum'] for r in ht), ['ortak', 'yalniz_bizde', 'yalniz_digerde'])

    def test_workbench_sorgulari_salt_okunur(self):
        kok = Path(__file__).resolve().parents[1] / 'sql' / 'karsilastirma'
        dosyalar = sorted(kok.glob('*.sql'))
        self.assertEqual(len(dosyalar), 3)
        yazan = re.compile(r'\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|GRANT|RENAME)\b', re.I)
        for p in dosyalar:
            sql = '\n'.join(l for l in p.read_text(encoding='utf-8').splitlines() if not l.lstrip().startswith('--'))
            self.assertIsNone(yazan.search(sql), p.name)
            self.assertIn('{{BIZIM_DB}}', sql)
            self.assertIn('{{DIGER_DB}}', sql)
        self.assertTrue((kok / 'README.md').exists())


if __name__ == '__main__':
    unittest.main()
