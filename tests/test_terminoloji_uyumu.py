import json
import re
import tempfile
import unittest
from pathlib import Path

from evaluation import terminoloji_uyumu as T

WHO = ("3;N;X;09;I30;I46.-;I46;I46;Cardiac arrest;Cardiac arrest;;;150;4-044;3-030;2-054;1-068\n"
       "4;T;X;09;I30;I46.9;I46.9;I469;Cardiac arrest, unspecified;Cardiac arrest;;;150;4-044;3-030;2-054;1-068\n"
       "4;T;X;10;J80;J82;J82;J82;Pulmonary eosinophilia, not elsewhere classified;x;;;;;;;\n"
       "4;T;X;22;U00;U07.1;U07.1;U071;COVID-19, virus identified;x;;;;;;;\n"
       "4;T;X;03;C80;C84.1;C84.1;C841;Sézary disease;x;;;;;;;\n")

DDL = """CREATE TABLE icd10_who (kod varchar(10) NOT NULL, who_adi_en varchar(200), saglik_bakanligi_adi_tr varchar(200),
  kaynak text, PRIMARY KEY (kod));
CREATE TABLE hastalik (hastalik_id int NOT NULL, ad_tr varchar(200) NOT NULL, ad_en varchar(200), icd10 varchar(10),
  PRIMARY KEY (hastalik_id));
"""
TKD_BIZ = ("CREATE TABLE tkd_kurallari (kural varchar(200) NOT NULL, kaynak text);\n"
           "INSERT INTO tkd_kurallari (kural, kaynak) VALUES ('atriyal (atrial değil)','A'),('anjiyografi','A');\n")
TKD_DIGER = ("CREATE TABLE tkd_kurallari (kural varchar(200) NOT NULL, tkd_kilavuzunda_tercih_sayisi int, kaynak text);\n"
             "INSERT INTO tkd_kurallari (kural, tkd_kilavuzunda_tercih_sayisi, kaynak) VALUES ('atriyal (atrial değil)',4,'A'),"
             "('anjiyografi',3,'A'),('miyokart (miyokard değil)',4,'A'),('ST yükselmeli (ST-segment değil)',0,'A');\n")
BIZIM = DDL + TKD_BIZ + (
    "INSERT INTO icd10_who (kod, who_adi_en, saglik_bakanligi_adi_tr, kaynak) VALUES ('I46','Cardiac arrest','Kalp durması','k'),"
    "('U07.1','COVID-19, virus identified','MERS COV Hastalığı','k');"
    "INSERT INTO hastalik (hastalik_id, ad_tr, ad_en, icd10) VALUES (52,'Kardiyak arrest','Cardiac arrest','I46'),"
    "(40,'Eozinofilik astım','Eosinophilic asthma',NULL),(9,'Anjina','Angina with non-obstructive CAD',NULL),"
    "(34,'COVID-19','COVID-19','U07.1');")
DIGER = DDL + TKD_DIGER + (
    "INSERT INTO icd10_who (kod, who_adi_en, saglik_bakanligi_adi_tr, kaynak) VALUES ('J82','Pulmonary eosinophilia','x','k'),"
    "('U07.1','COVID-19, virus identified','COVID-19, virüs tanımlanmış','k'),('I46.9','Cardiac arrest, unspecified','y','k');"
    "INSERT INTO hastalik (hastalik_id, ad_tr, ad_en, icd10) VALUES (1,'Kalp durması','Cardiac arrest','I46.9'),"
    "(2,'Astım','Eosinophilic asthma','J82');")
DENETIM = ('import os\nos.system("echo calistirilmamali")\n'
           'ICD_DUZELTME = {\n  "eosinophilic asthma": "J82",  # yorum\n  "anoca": "I20.9",\n  "ischemia": None,\n'
           '  "cardiac arrest": "I46",\n}\n')
SOZLUK = {'hastalik': [
    {'hastalik_id': 52, 'ad_tr': 'Kardiyak arrest', 'ad_en': 'Cardiac arrest', 'icd10': 'I46', 'yuzey_bicimleri': []},
    {'hastalik_id': 40, 'ad_tr': 'Eozinofilik astım', 'ad_en': 'Eosinophilic asthma', 'icd10': None, 'yuzey_bicimleri': []},
    {'hastalik_id': 9, 'ad_tr': 'Anjina', 'ad_en': 'Angina with non-obstructive CAD', 'icd10': None,
     'yuzey_bicimleri': ['ANOCA']},
    {'hastalik_id': 72, 'ad_tr': 'ST segment yükselmesiz miyokart enfarktüsü', 'ad_en': 'NSTEMI', 'icd10': None},
    {'hastalik_id': 80, 'ad_tr': 'Miyokardit', 'ad_en': 'Myocarditis', 'icd10': None},
    {'hastalik_id': 81, 'ad_tr': 'Atrial flutter', 'ad_en': 'Atrial flutter', 'icd10': None}],
    'semptom': [], 'tani': [], 'tedavi': []}


class TerminolojiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.yol = {}
        for ad, metin in (('bizim.sql', BIZIM), ('diger.sql', DIGER), ('ortak.sql', BIZIM), ('denetim.py', DENETIM),
                          ('who.txt', WHO), ('sozluk.json', json.dumps(SOZLUK, ensure_ascii=False))):
            (d / ad).write_text(metin, encoding='utf-8')
            self.yol[ad] = d / ad
        self.r = T.rapor_olustur(self.yol['bizim.sql'], self.yol['diger.sql'], self.yol['denetim.py'],
                                 self.yol['who.txt'], self.yol['sozluk.json'], self.yol['ortak.sql'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_who_ayristirma(self):
        w = T.who_oku(self.yol['who.txt'])
        self.assertEqual(w['I46'], {'terminal': False, 'baslik': 'Cardiac arrest'})
        self.assertTrue(w['I46.9']['terminal'])
        self.assertEqual(w['C84.1']['baslik'], 'Sézary disease')

    def test_denetim_import_edilmez(self):
        d = T.icd_duzeltme_oku(self.yol['denetim.py'])
        self.assertEqual(d['ischemia'], None)
        self.assertEqual(len(d), 4)

    def test_icd_bolumu(self):
        i = self.r['icd']
        self.assertEqual((i['yalniz_bizde'], i['yalniz_digerde']), (['I46'], ['I46.9', 'J82']))
        self.assertEqual(i['bizim_kullanip_digerde_olmayan'][0]['hastalik_id'], [52])
        self.assertFalse(i['bizim_kullanip_digerde_olmayan'][0]['who_terminal'])
        self.assertEqual([x['kod'] for x in i['ortak_kodda_ad_farki']], ['U07.1'])

    def test_hastalik_icd_uyumu(self):
        h = self.r['hastalik']
        self.assertEqual(h['icd_ozeti']['farkli'], 1)
        self.assertEqual(h['farkli_ayni_ust_kod'], 1)

    def test_icd_duzeltme_durumlari(self):
        d = {x['ad']: x for x in self.r['icd_duzeltme']['kayitlar']}
        self.assertEqual(d['eosinophilic asthma']['durum'], 'bizde_kodsuz')
        self.assertFalse(d['eosinophilic asthma']['diger_kod_bizim_icd10_who_da'])
        self.assertEqual((d['anoca']['durum'], d['anoca']['bizim_id']), ('bizde_yuzey_bicimi', 9))
        self.assertEqual(d['ischemia']['durum'], 'bizde_yok')
        self.assertEqual(d['cardiac arrest']['durum'], 'ayni')

    def test_tkd(self):
        t = self.r['tkd']
        self.assertEqual(set(t['yeni_yasak']), {'miyokard', 'ST-segment'})
        self.assertEqual(t['sema_farki'], {'ek_sutun': ['tkd_kilavuzunda_tercih_sayisi']})
        self.assertEqual(t['denetlenmeyen_kurallar']['digerde'], ['anjiyografi'])
        self.assertEqual(t['denetlenmeyen_kurallar']['bizde'], ['anjiyografi'])
        # yalnız yeni yasaklar değil, bizdeki yasaklar da (atrial) denetlenir
        self.assertEqual(sorted((x['id'], x['yasak'], x['yasak_kaynagi'], x['eslesme'], x['tire_bosluk'])
                                for x in t['eslesmeler']),
                         [(72, 'ST-segment', 'yalniz_digerde', 'kelime', True),
                          (80, 'miyokard', 'yalniz_digerde', 'alt_dizge', False),
                          (81, 'atrial', 'bizde', 'kelime', False)])
        k = next(k for k in self.r['kararlar'] if k['konu'].startswith('Yeni TKD'))
        self.assertEqual(k['engelleyen_denetim'], [])
        self.assertEqual({x['id'] for x in k['ilgili']['eslesmeler']}, {72, 80})
        self.assertIn('| 81 | Atrial flutter | atrial | bizde | kelime (olası) | hayır |', T.markdown(self.r))

    def test_bos_yasak_listesi_hata(self):
        p = Path(self.tmp.name) / 'bos.sql'
        p.write_text(DDL + "CREATE TABLE tkd_kurallari (kural varchar(200));\n"
                           "INSERT INTO tkd_kurallari VALUES ('atriyal (atrial değil)');", encoding='utf-8')
        with self.assertRaises(ValueError):                 # sütun listesiz INSERT: kaynak_oku okuyamaz -> sessiz boş değil
            T.rapor_olustur(self.yol['bizim.sql'], self.yol['diger.sql'], self.yol['denetim.py'], self.yol['who.txt'],
                            self.yol['sozluk.json'], p)

    def test_kararlar_kod_onermez_ve_dosya_degismez(self):
        once = {a: p.read_bytes() for a, p in self.yol.items()}
        k = self.r['kararlar']
        self.assertTrue(all(x['karar'].startswith('kullanıcı / Sinem') for x in k))
        k40 = next(x for x in k if isinstance(x['ilgili'], dict) and x['ilgili'].get('bizim_id') == 40)
        self.assertIn('normal_sozluk_kayit.json (icd10 alanı; ID değişmez)', ' '.join(k40['dokunulacak']))
        self.assertIn('ortak şema', k40['dokunulacak'][0])
        md = T.markdown(self.r)
        self.assertIsNone(re.search(r'önerilen kod|doğru kod|hatalı', md, re.I))
        self.assertIn('referans değildir', md)
        cikti = Path(self.tmp.name) / 'c'
        self.assertEqual(T.main(['--bizim', str(self.yol['bizim.sql']), '--diger', str(self.yol['diger.sql']),
                                 '--denetim', str(self.yol['denetim.py']), '--who', str(self.yol['who.txt']),
                                 '--sozluk', str(self.yol['sozluk.json']), '--ortak-sema', str(self.yol['ortak.sql']),
                                 '--cikti', str(cikti)]), 0)
        self.assertTrue((cikti / 'rapor.md').exists())
        self.assertEqual(once, {a: p.read_bytes() for a, p in self.yol.items()})


if __name__ == '__main__':
    unittest.main()
