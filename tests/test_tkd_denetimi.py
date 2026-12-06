"""evaluation.tkd_denetimi: 'X (Y değil)' kurallarının hepsi denetlenir; yalnız rapor yazılır, sözlük değişmez."""
import json
import tempfile
import unittest
from pathlib import Path

from evaluation import tkd_denetimi as T
from src import normal_sema as NS

TKD_SQL = ("CREATE TABLE tkd_kurallari (kural varchar(200) NOT NULL, kaynak text);\n"
           "INSERT INTO tkd_kurallari (kural, kaynak) VALUES ('atriyal (atrial değil)','A'),('anjiyografi','A'),"
           "('miyokart (miyokard değil)','A'),('ST yükselmeli / yükselmesiz (ST-segment değil)','A'),"
           "('kalp pili (ekli pacemaker)','A');\n")
SOZLUK = {'hastalik': [{'hastalik_id': 1, 'ad_tr': 'Atrial fibrilasyon', 'ad_en': 'Atrial fibrillation'},
                       {'hastalik_id': 2, 'ad_tr': 'Atriyal flutter', 'ad_en': 'Atrial flutter'},
                       {'hastalik_id': 72, 'ad_tr': 'ST segment yükselmesiz MI', 'ad_en': 'NSTEMI'},
                       {'hastalik_id': 80, 'ad_tr': 'Miyokardit', 'ad_en': 'Myocarditis'},
                       {'hastalik_id': 81, 'ad_tr': None, 'ad_en': 'X'}],
          'semptom': [], 'tani': [], 'tedavi': [{'tedavi_id': 5, 'ad_tr': 'Kalp pili', 'ad_en': 'Pacemaker'}]}


class TkdDenetimiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / 'ortak.sql').write_text(TKD_SQL, encoding='utf-8')
        (self.d / 'sozluk.json').write_text(json.dumps(SOZLUK, ensure_ascii=False), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_rapor_ve_yan_etkisizlik(self):
        once = {p.name: p.read_bytes() for p in self.d.iterdir()}
        cikti = self.d / 'c'
        self.assertEqual(T.main(['--ortak-sema', str(self.d / 'ortak.sql'), '--sozluk', str(self.d / 'sozluk.json'),
                                 '--cikti', str(cikti)]), 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.d.iterdir() if p.is_file()}, once)   # girdiler aynı
        self.assertEqual(sorted(p.name for p in cikti.iterdir()), ['rapor.json', 'rapor.md'])
        r = json.loads((cikti / 'rapor.json').read_text(encoding='utf-8'))
        self.assertTrue(r['yalniz_rapor'])
        self.assertEqual([d['yasak'] for d in r['denetlenen_kurallar']], ['atrial', 'miyokard', 'ST-segment'])
        self.assertEqual(r['denetlenmeyen_kurallar'], ['anjiyografi', 'kalp pili (ekli pacemaker)'])
        self.assertEqual([(x['id'], x['yasak'], x['eslesme'], x['tire_bosluk']) for x in r['eslesmeler']],
                         [(1, 'atrial', 'kelime', False), (72, 'ST-segment', 'kelime', True),
                          (80, 'miyokard', 'alt_dizge', False)])
        self.assertEqual({d['yasak']: d['eslesme_sayisi'] for d in r['denetlenen_kurallar']},
                         {'atrial': 1, 'miyokard': 1, 'ST-segment': 1})
        self.assertEqual(r['denetlenen_ad'], 5)
        self.assertIn('| hastalik | 72 | ST segment yükselmesiz MI | NSTEMI | ST-segment | kelime | evet |',
                      (cikti / 'rapor.md').read_text(encoding='utf-8'))

    def test_kalipta_kural_yoksa_hata(self):
        p = self.d / 'bos.sql'
        p.write_text("CREATE TABLE tkd_kurallari (kural varchar(200), kaynak text);\n"
                     "INSERT INTO tkd_kurallari (kural, kaynak) VALUES ('anjiyografi','A');\n", encoding='utf-8')
        with self.assertRaises(ValueError):
            T.rapor_olustur(p, self.d / 'sozluk.json')

    def test_ortak_semanin_10_kurali(self):
        r = T.rapor_olustur(NS.KAYNAK_SQL, self.d / 'sozluk.json')
        self.assertEqual((r['kural_sayisi'], len(r['denetlenen_kurallar']), len(r['denetlenmeyen_kurallar'])), (20, 10, 10))


if __name__ == '__main__':
    unittest.main()
