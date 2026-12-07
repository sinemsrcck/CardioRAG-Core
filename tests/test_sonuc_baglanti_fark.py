"""evaluation/sonuc_baglanti_fark.py: sözlük farkı, kayıt bazında bağlantı farkı, exercise seçimi, mysqldump okuma,
aktarım dışı öneri eşlemesi. Sentetik veri; DB / PDF yok. Ek olarak depodaki önceki ve güncel sözlük dosyalarının farkı
(regresyon)."""
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from evaluation import sonuc_baglanti_fark as F
from src import normal_sema as NS
from src import sonuc_baglanti as B

DUMP = """-- MySQL dump
/*!40101 SET @saved_cs_client     = @@character_set_client */;
CREATE TABLE `sonuc` (
  `makale_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  `satir_no` int NOT NULL,
  `tedavi_id` int DEFAULT NULL,
  `olcut` varchar(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL,
  `kanit_cumle` text CHARACTER SET utf8mb4 COLLATE utf8mb4_bin,
  PRIMARY KEY (`makale_id`,`satir_no`),
  KEY `tedavi_id` (`tedavi_id`),
  CONSTRAINT `sonuc_ibfk_1` FOREIGN KEY (`tedavi_id`) REFERENCES `tedavi` (`tedavi_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
/*!40101 SET character_set_client = @saved_cs_client */;
INSERT INTO `sonuc` VALUES ('M1',1,NULL,'a, b; c','It\\'s 0.5 (95% CI 0.1-0.9)'),('M1',2,98,'x → y',NULL);
INSERT INTO `sonuc` (`makale_id`,`satir_no`,`tedavi_id`,`olcut`,`kanit_cumle`) VALUES ('M2',1,34,'o','k');
"""


def _sozluk(empa=('empaglifozin',), egz=('exercise training', 'exercise')):
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU, 'hastalik': [], 'semptom': [], 'tani': [],
            'tedavi': [{'tedavi_id': 34, 'ad_en': 'Empagliflozin', 'yuzey_bicimleri': list(empa)},
                       {'tedavi_id': 37, 'ad_en': 'Exercise training', 'yuzey_bicimleri': list(egz)}]}


def _k(**kw):
    k = {'makale_id': 'M1', 'sayfa': 1, 'kanit_cumle': 'kanit', 'etken': None, 'olcut': None,
         'hastalik_id': None, 'tani_id': None, 'tedavi_id': None, 'baglanti_nedenleri': {'tedavi': 'yok'}}
    k.update(kw)
    return k


MAN = {'document_id': 'd' * 64, 'pdf': 'x.pdf'}


class DumpOkuma(unittest.TestCase):
    def test_sutun_listesiz_ve_listeli_insert(self):
        satirlar = F.dump_tablosu(DUMP, 'sonuc')
        self.assertEqual([(r['makale_id'], r['satir_no'], r['tedavi_id']) for r in satirlar],
                         [('M1', 1, None), ('M1', 2, 98), ('M2', 1, 34)])
        self.assertEqual(satirlar[0]['olcut'], 'a, b; c')                  # virgül / noktalı virgül dizgede
        self.assertEqual(satirlar[0]['kanit_cumle'], "It's 0.5 (95% CI 0.1-0.9)")
        self.assertIsNone(satirlar[1]['kanit_cumle'])
        self.assertEqual(F.dump_tablosu(DUMP, 'tedavi'), [])

    def test_create_table_yoksa_sutun_listesiz_insert_hata(self):
        with self.assertRaises(NS.NormalSemaHatasi):
            F.dump_tablosu("INSERT INTO `sonuc` VALUES ('M1',1);", 'sonuc')


class SozlukFarki(unittest.TestCase):
    def test_beklenen_iki_fark(self):
        fark = F.sozluk_farki(_sozluk(), _sozluk(empa=('empaglifozin', 'empagliflozin'), egz=('exercise training',)))
        self.assertEqual(fark, F.YUZEY_FARKI)

    def test_beklenmeyen_farklar_raporlanir(self):
        g = _sozluk()
        g['tedavi'][0]['ad_en'] = 'Empa'
        g['tedavi'].pop(1)
        g['tani'].append({'tani_id': 5, 'ad_en': 'X'})
        fark = F.sozluk_farki(_sozluk(), g)
        self.assertIn({'tur': 'tedavi', 'id': 34, 'alan': 'ad_en', 'onceki': 'Empagliflozin', 'guncel': 'Empa'}, fark)
        self.assertIn({'tur': 'tedavi', 'id': 37, 'alan': 'varlik', 'durum': 'cikti'}, fark)
        self.assertIn({'tur': 'tani', 'id': 5, 'alan': 'varlik', 'durum': 'eklendi'}, fark)

    def test_depodaki_onceki_ve_guncel_sozluk_yalniz_beklenen_farkla_ayrilir(self):
        """Regresyon: ID'ler, sayılar ve diğer içerik aynı; farklar yalnız 34 +empagliflozin, 37 -exercise ve
        hastalık 40 icd10 = J82, hastalık 72 / 90 ad_tr (TKD)."""
        onceki = json.loads(Path(B.ONCEKI_SOZLUK).read_text(encoding='utf-8'))
        guncel = json.loads(Path(B.GUNCEL_SOZLUK).read_text(encoding='utf-8'))
        self.assertEqual(F.sozluk_farki(onceki, guncel), F.BEKLENEN_FARK)
        self.assertEqual(NS.sozluk_dogrula(onceki, NS.referans_icd10()), [])


class BaglantiFarki(unittest.TestCase):
    def test_eklendi_kaldirildi_degisti_ve_yalniz_gerekce(self):
        once = [(MAN, [_k(tedavi_id=98), _k(), _k(tani_id=1), _k(), _k()])]
        sonra = [(MAN, [_k(tedavi_id=None, baglanti_nedenleri={'tedavi': 'birden_fazla_tedavi'}),
                        _k(tedavi_id=16), _k(tani_id=2), _k(baglanti_nedenleri={'tedavi': 'baska'}), _k()])]
        fark = F.baglanti_farklari(once, sonra)
        self.assertEqual([f['kayit']['sira'] for f in fark], [0, 1, 2, 3])
        self.assertEqual([[d['durum'] for d in f['degisiklikler']] for f in fark],
                         [['kaldirildi'], ['eklendi'], ['degisti'], []])
        self.assertEqual(fark[0]['gerekce']['guncel'], {'tedavi': 'birden_fazla_tedavi'})

    def test_coz_girdiyi_degistirmez(self):
        belgeler = [(MAN, [_k(kanit_cumle='x', document_id=MAN['document_id'])])]
        once = copy.deepcopy(belgeler)

        def cozucu(kayitlar, *a, **kw):
            for k in kayitlar:
                k['tedavi_id'] = 99
        with mock.patch.object(B, 'baglantilari_coz', side_effect=cozucu):
            sonuc = F.coz(belgeler, {}, None, {MAN['document_id']: {}})
        self.assertEqual(belgeler, once)
        self.assertEqual(sonuc[0][1][0]['tedavi_id'], 99)

    def test_exercise_secimi(self):
        once = [(MAN, [_k(kanit_cumle='Exercise capacity improved.'), _k(tedavi_id=37), _k(etken='exercise'),
                       _k(kanit_cumle='exercised muscles'), _k()])]
        sonra = [(MAN, [_k(), _k(), _k(), _k(), _k(tedavi_id=37)])]
        sec = F.exercise_kayitlari(once, sonra)
        self.assertEqual([e['kayit']['sira'] for e in sec], [0, 1, 2, 4])  # 'exercised' kelime değil
        self.assertEqual([e['degisti'] for e in sec], [False, True, False, True])


class AktarimDisi(unittest.TestCase):
    def test_karar_basina_plan_onerisi(self):
        plan = {'tamamla': [{'pk': ['M1', '345'], 'degerler': {'tedavi_id': 98, 'deger': '1'}}], 'ozet': {}}
        with mock.patch('src.sonuc_aktarim.plan_olustur', return_value=plan), \
                mock.patch('src.sonuc_cikarim.dogrula', return_value=[]):
            oneri, _ = F.aktarim_onerileri([_k()], [], {}, set(), {('M1', 345, 'tedavi_id'), ('M1', 42, 'tedavi_id')})
        self.assertEqual(oneri, {'M1#345#tedavi_id': 98, 'M1#42#tedavi_id': None})


if __name__ == '__main__':
    unittest.main()
