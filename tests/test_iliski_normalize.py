import json
import tempfile
import unittest
from pathlib import Path

from src import iliski_normalize as N
from src.normal_sozluk import KAYIT_BICIMI, anahtar


def _v(vid, ad_en, ad_tr=None):
    return {'id': vid, 'ad_en': ad_en, 'ad_tr': ad_tr, 'anahtar': anahtar(ad_en)}


KAYIT = {
    'bicim': KAYIT_BICIMI,
    'tani': {'varliklar': [_v(1, 'Echocardiography', 'Ekokardiyografi'),
                           _v(2, 'Cardiac magnetic resonance (CMR)'),
                           _v(3, 'Cardiac scintigraphy (CS)'),
                           _v(4, 'Coronary sinus study (CS)'),
                           _v(5, 'Transthoracic echo')],
             'son_id': 5, 'birlestir': {anahtar('Transthoracic echo'): anahtar('Echocardiography')},
             'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
    'tedavi': {'varliklar': [_v(10, 'Aspirin'), _v(11, 'Beta blocker')], 'son_id': 11, 'birlestir': {},
               'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
    'hastalik': {'varliklar': [_v(20, 'Heart failure')], 'son_id': 20, 'birlestir': {},
                 'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
}


def _k(kategori, varlik, hastalik=None, makale='M1', kanit='kanit'):
    return {'kategori': kategori, 'varlik_en': varlik, 'hastalik_en': hastalik, 'kanit_cumle': kanit,
            'makale_id': makale}


class IliskiNormalizeTest(unittest.TestCase):
    def setUp(self):
        self.ix = N.indeksler_kur(KAYIT)

    def _tek(self, kayit):
        return N.normalize_et([kayit], self.ix)[0]

    def test_birebir(self):
        k = self._tek(_k('tedavi', 'Aspirin', 'Heart failure'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu'], k['hastalik_id']), (10, 'birebir', 20))

    def test_cogul_yazim_farki_anahtar(self):
        k = self._tek(_k('tedavi', 'Beta blockers'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (11, 'birebir'))

    def test_birlestir_takip(self):
        k = self._tek(_k('tani', 'Transthoracic echo'))
        self.assertEqual(k['varlik_id'], 1)

    def test_tur_kisiti(self):
        k = self._tek(_k('tani', 'Aspirin'))
        self.assertIsNone(k['varlik_id'])
        self.assertEqual(k['eslesme_yolu'], 'yok')

    def test_uzun_ad_kisaltma(self):
        k = self._tek(_k('tani', 'Cardiac magnetic resonance imaging (CMR)'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (2, 'uzun_ad'))

    def test_kisaltma_tek_ve_cok_anlamli(self):
        k = self._tek(_k('tani', 'CMR'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (2, 'kisaltma'))
        k = self._tek(_k('tani', 'CS'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (None, 'belirsiz'))

    def test_eslesmeyen_oneri_gruplu(self):
        n = N.normalize_et([_k('tani', 'Holter monitoring', makale='M1', kanit='a'),
                            _k('tani', 'Holter monitorings', makale='M2', kanit='b'),
                            _k('tedavi', 'Aspirin')], self.ix)
        oneriler = N.yeni_varlik_onerileri(n)
        self.assertEqual(len(oneriler), 1)
        o = oneriler[0]
        self.assertEqual((o['tur'], o['kayit_sayisi'], o['makale_idler']), ('tani', 2, ['M1', 'M2']))
        self.assertEqual(o['ornek_kanitlar'], ['a', 'b'])

    @staticmethod
    def _sozluk(**tablolar):
        return {'arayuz_surumu': 'normal-sozluk-v1', 'hastalik': [], 'semptom': [], 'tani': [], 'tedavi': [],
                **tablolar}

    def test_sozluk_yuzey_bicimi_eslesme(self):
        sozluk = self._sozluk(tedavi=[{'tedavi_id': 10, 'ad_en': 'Aspirin', 'ad_tr': 'Aspirin',
                                       'yuzey_bicimleri': ['acetylsalicylic acid', 'ASA']}])
        ix = N.indeksler_kur(KAYIT, sozluk)
        k = N.normalize_et([_k('tedavi', 'Acetylsalicylic acid')], ix)[0]
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (10, 'birebir'))
        o = N.ozet([k], ix)
        self.assertEqual(o['yuzey_bicimi_sayisi'], 2)
        self.assertEqual(o['sozluk_uyumsuz'], [])

    def test_sozluk_kimlik_uyumsuz(self):
        sozluk = self._sozluk(tedavi=[{'tedavi_id': 99, 'ad_en': 'Aspirin', 'yuzey_bicimleri': ['ASA']},
                                      {'tedavi_id': 11, 'ad_en': 'Clopidogrel', 'yuzey_bicimleri': ['Plavix']}])
        ix = N.indeksler_kur(KAYIT, sozluk)
        n = N.normalize_et([_k('tedavi', 'ASA'), _k('tedavi', 'Plavix')], ix)
        self.assertTrue(all(k['varlik_id'] is None for k in n))
        o = N.ozet(n, ix)
        self.assertEqual(o['yuzey_bicimi_sayisi'], 0)
        self.assertEqual([(u['kimlik'], u['neden']) for u in o['sozluk_uyumsuz']],
                         [(99, 'kimlik_yok'), (11, 'ad_en_farkli')])
        with self.assertRaises(ValueError):
            N.indeksler_kur(KAYIT, {'arayuz_surumu': 'normal-sozluk-v1', 'tani': []})

    def test_makale_id_none_reddediliyor(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kayit_yolu = d / 'kayit.json'
            kayit_yolu.write_text(json.dumps(KAYIT, ensure_ascii=False), encoding='utf-8')
            (d / 'girdi' / 'abc').mkdir(parents=True)
            (d / 'girdi' / 'abc' / 'kayitlar.json').write_text(
                json.dumps([_k('tedavi', 'Aspirin', makale=None), _k('tedavi', 'Aspirin')]), encoding='utf-8')
            o = N.calistir(d / 'girdi', kayit_yolu)
            self.assertEqual(o['makale_id_yok'], 1)
            self.assertEqual(o['kayit'], 1)
            red = json.loads((d / 'girdi' / 'normalize' / 'reddedilenler.json').read_text(encoding='utf-8'))
            self.assertEqual([r['neden'] for r in red], ['makale_id_yok'])

    def test_kayit_defteri_degismiyor(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kayit_yolu = d / 'kayit.json'
            kayit_yolu.write_text(json.dumps(KAYIT, ensure_ascii=False), encoding='utf-8')
            once = kayit_yolu.read_bytes()
            (d / 'girdi' / 'abc').mkdir(parents=True)
            (d / 'girdi' / 'abc' / 'kayitlar.json').write_text(
                json.dumps([_k('tedavi', 'Aspirin'), _k('tani', 'CS'), _k('tani', 'Holter monitoring')]),
                encoding='utf-8')
            o = N.calistir(d / 'girdi', kayit_yolu)
            self.assertEqual(kayit_yolu.read_bytes(), once)
            self.assertEqual(o['eslesme_yolu'], {'birebir': 1, 'belirsiz': 1, 'yok': 1})
            cikti = d / 'girdi' / 'normalize'
            for ad in ('eslesen', 'yeni_varlik_onerileri', 'belirsiz', 'ozet'):
                self.assertTrue((cikti / f'{ad}.json').exists())


if __name__ == '__main__':
    unittest.main()
