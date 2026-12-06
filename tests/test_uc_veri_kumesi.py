import re
import tempfile
import unittest
from pathlib import Path

from evaluation import uc_veri_kumesi as U
from src import normal_karsilastir as K
from src import normal_sema as NS

ORTAK = """
CREATE TABLE icd10_who (kod varchar(10) NOT NULL, PRIMARY KEY (kod));
CREATE TABLE hastalik (hastalik_id int NOT NULL, ad_tr varchar(200) NOT NULL, ad_en varchar(200), icd10 varchar(10),
  PRIMARY KEY (hastalik_id), FOREIGN KEY (icd10) REFERENCES icd10_who (kod));
CREATE TABLE tedavi (tedavi_id int NOT NULL, ad_tr varchar(200) NOT NULL, ad_en varchar(200), PRIMARY KEY (tedavi_id));
CREATE TABLE sonuc (makale_id varchar(40) NOT NULL, satir_no int NOT NULL, hastalik_id int, tedavi_id int,
  etki_turu varchar(40), deger varchar(40), ci95 varchar(40), p varchar(40), kanit_cumle text, kanit_sayfa int,
  PRIMARY KEY (makale_id, satir_no), FOREIGN KEY (hastalik_id) REFERENCES hastalik (hastalik_id),
  FOREIGN KEY (tedavi_id) REFERENCES tedavi (tedavi_id));
"""


def kume(tmp, ad, ek_ddl='', insert=''):
    p = Path(tmp) / f'{ad}.sql'
    p.write_text(ORTAK + ek_ddl + insert, encoding='utf-8')
    return p


class OlcumTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ortak, _ = K.dump_oku(kume(self.tmp.name, 'ortak'))

    def tearDown(self):
        self.tmp.cleanup()

    def oku(self, insert, ek_ddl=''):
        return K.dump_oku(kume(self.tmp.name, 'k', ek_ddl, insert))

    def test_doluluk_null_bos_dizge_ve_ek_sutun(self):
        se, sa = self.oku("INSERT INTO hastalik (hastalik_id, ad_tr, ad_en, icd10) VALUES (1,'A','Sepsis',NULL),"
                          "(2,'B','  ',NULL);",
                          ek_ddl="CREATE TABLE ek (x int);")
        d = U.doluluk(se, sa, self.ortak)
        self.assertEqual(d['hastalik']['ad_en'], {'dolu': 1, 'null': 0, 'bos_dizge': 1, 'yalniz_bu_kumede': False})
        self.assertEqual(d['hastalik']['icd10']['null'], 2)
        se2, _ = K.dump_oku(kume(self.tmp.name, 'k2', 'CREATE TABLE tkd (a int, yeni int);'))
        o2, _ = K.dump_oku(kume(self.tmp.name, 'o2', 'CREATE TABLE tkd (a int);'))
        self.assertTrue(U.doluluk(se2, {}, o2)['tkd']['yeni']['yalniz_bu_kumede'])
        self.assertEqual(U.sema_farki(se2, o2)['tkd'], {'ek_sutun': ['yeni']})

    def test_sayilar_tanimi(self):
        _, sa = self.oku("INSERT INTO icd10_who (kod) VALUES ('I48');"
                         "INSERT INTO hastalik (hastalik_id, ad_tr) VALUES (1,'A');"
                         "INSERT INTO sonuc (makale_id, satir_no) VALUES ('M',1),('M',2);")
        s = U.sayilar(sa)
        self.assertEqual((s['klinik_sozluk'], s['fiziksel']), (3, 4))   # icd10_who klinik+sözlük sayımına girmez

    def test_zorunlu_sema_ve_icerik(self):
        _, sa = self.oku("INSERT INTO sonuc (makale_id, satir_no, kanit_cumle, kanit_sayfa) VALUES "
                         "('M',1,'x',3),('M',2,NULL,NULL);")
        z = U.zorunlu(sa, self.ortak)
        self.assertEqual(z['sema_not_null_bos']['sonuc'], {'makale_id': 0, 'satir_no': 0})
        self.assertEqual(z['icerik']['sonuc']['kanit_cumle'], {'dolu': 1, 'toplam': 2})
        self.assertIn('kanit_cumle / kanit_sayfa', z['dayanak'])

    def test_tekrar_satir_no_disinda_birebir(self):
        _, sa = self.oku("INSERT INTO sonuc (makale_id, satir_no, deger, kanit_cumle) VALUES "
                         "('M',1,'2','k'),('M',2,'2','k'),('M',3,'2','k'),('M',4,'3','k');")
        t = U.tekrar(sa)['iliski']['sonuc']
        self.assertEqual((t['fazla'], t['toplam'], t['grup']), (2, 4, 1))

    def test_sozlukte_normalize_ad_tekrari(self):
        _, sa = self.oku("INSERT INTO hastalik (hastalik_id, ad_tr, ad_en) VALUES "
                         "(1,'A','Atrial fibrillation'),(2,'B','atrial  Fibrillation'),(3,'C','Sepsis');")
        s = U.tekrar(sa)['sozluk_normalize_ad']['hastalik']
        self.assertEqual(s['ad_en']['fazla_olasi'], 1)
        self.assertEqual(s['ad_tr']['fazla_olasi'], 0)

    def test_fk_ihlali_ve_pk_tekrari(self):
        se, sa = self.oku("INSERT INTO icd10_who (kod) VALUES ('I48');"
                          "INSERT INTO hastalik (hastalik_id, ad_tr, icd10) VALUES (1,'A','I48'),(2,'B','Z99'),"
                          "(2,'C',NULL);"
                          "INSERT INTO sonuc (makale_id, satir_no, hastalik_id, tedavi_id) VALUES ('M',1,1,NULL),"
                          "('M',2,7,NULL);")
        f = U.fk_butunlugu(se, sa, self.ortak)
        self.assertEqual(f['fk']['hastalik(icd10) -> icd10_who(kod)']['ihlal'], 1)
        self.assertEqual(f['fk']['hastalik(icd10) -> icd10_who(kod)']['kontrol'], 2)
        self.assertEqual(f['fk']['sonuc(hastalik_id) -> hastalik(hastalik_id)']['ihlal'], 1)
        self.assertEqual(f['fk']['sonuc(tedavi_id) -> tedavi(tedavi_id)']['kontrol'], 0)
        self.assertEqual(f['pk_tekrari']['hastalik'], 1)

    def test_null_sinifi(self):
        _, sa = self.oku(
            "INSERT INTO hastalik (hastalik_id, ad_tr, ad_en) VALUES (1,'A','Heart failure');"
            "INSERT INTO tedavi (tedavi_id, ad_tr, ad_en) VALUES (1,'D','Dapagliflozin'),(2,'X','AF');"
            "INSERT INTO sonuc (makale_id, satir_no, hastalik_id, tedavi_id, etki_turu, deger, ci95, p, kanit_cumle)"
            " VALUES ('M',1,NULL,NULL,'OR',NULL,NULL,NULL,'In heart failure, OR 1.5 (1.1-2.0), p<0.01.'),"
            "('M',2,NULL,NULL,'OR',NULL,NULL,NULL,'Patients were enrolled in 2019 (n=120).'),"
            "('M',3,NULL,NULL,'sayısal değer yok',NULL,NULL,NULL,'Dapagliflozin was given.'),"
            "('M',4,NULL,NULL,'OR',NULL,NULL,NULL,NULL),"
            "('M',5,1,1,'OR','1.5','1.1-2.0','0.01','x');")
        n = U.null_sinifi(sa, U.terim_kaliplari([sa]))
        self.assertEqual(n['sonuc.hastalik_id'], {'cikarim_baglanti_eksikligi_olasi': 1, 'kaynakta_yok_olasi': 2,
                                                  'siniflanamaz': 1})
        self.assertEqual(n['sonuc.tedavi_id'], {'cikarim_baglanti_eksikligi_olasi': 1, 'kaynakta_yok_olasi': 2,
                                                'siniflanamaz': 1})
        for alan in ('deger', 'ci95', 'p'):          # 'sayısal değer yok' dışarıda; yıl / n sayısı kalıp sayılmaz
            self.assertEqual(n[f'sonuc.{alan}'], {'cikarim_eksikligi_olasi': 1, 'kaynakta_yok_olasi': 1,
                                                  'siniflanamaz': 1}, alan)

    def test_kisa_ad_kalipta_yok(self):
        _, sa = self.oku("INSERT INTO tedavi (tedavi_id, ad_tr, ad_en) VALUES (1,'X','AF'),(2,'Y','Aspirin');")
        k = U.terim_kaliplari([sa])['tedavi']
        self.assertIsNone(k.search('AF was seen'))
        self.assertIsNotNone(k.search('aspirin.'))
        self.assertIsNone(k.search('aspirinate'))


class RaporTest(unittest.TestCase):
    def test_rapor_notlari_ve_dil(self):
        with tempfile.TemporaryDirectory() as tmp:
            ins = ("INSERT INTO hastalik (hastalik_id, ad_tr, ad_en) VALUES (1,'Sepsis','Sepsis');"
                   "INSERT INTO sonuc (makale_id, satir_no, hastalik_id, kanit_cumle, kanit_sayfa) VALUES "
                   "('M',1,1,'Sepsis was common in the cohort.',2);")
            yollar = {ad: kume(tmp, ad, insert=ins) for ad in ('ilk', 'guncel', 'diger')}
            r = U.rapor_olustur(yollar, kume(tmp, 'ortak'))
            md = U.markdown(r)
            cikti = Path(tmp) / 'c'
            self.assertEqual(U.main(['--ilk', str(yollar['ilk']), '--guncel', str(yollar['guncel']), '--diger',
                                     str(yollar['diger']), '--ortak-sema', str(Path(tmp) / 'ortak.sql'),
                                     '--cikti', str(cikti)]), 0)
            self.assertTrue((cikti / 'rapor.json').exists() and (cikti / 'rapor.md').exists())
        self.assertEqual(set(r['karsilastirma']), {'guncel_diger', 'ilk_diger'})
        self.assertEqual(r['karsilastirma']['guncel_diger']['iliski']['sonuc']['ortak'], 1)
        for n in ('referans değildir', 'Doluluk artışı doğruluk değildir', "makaleler metadata'sı", "'olası'"):
            self.assertIn(n, md)
        self.assertIsNone(re.search(r'doğruluk oranı|precision|recall|accuracy|F1', md, re.I))

    def test_gercek_ortak_sema_okunur(self):
        se, _ = K.dump_oku(NS.KAYNAK_SQL)
        self.assertIn(('icd10',), [fk[0] for fk in se['hastalik']['fk']])
        self.assertEqual(se['sonuc']['not_null'], {'makale_id', 'satir_no'})


if __name__ == '__main__':
    unittest.main()
