import copy
import json
import tempfile
from pathlib import Path
import unittest

from src import iliski_birlestir as B


def _s(ad, tip, nn=False):
    return {'ad': ad, 'tip': tip, 'null_olamaz': nn}


SEMA = {
    'hastalik_tedavi': {'sutunlar': [
        _s('makale_id', 'int', True), _s('satir_no', 'int', True), _s('hastalik_id', 'int'),
        _s('tedavi_id', 'int', True), _s('rol', 'varchar(64)'), _s('doz', 'varchar(255)'), _s('yol', 'varchar(64)'),
        _s('sure', 'varchar(255)'), _s('kanit_sayfa', 'varchar(16)'), _s('kanit_cumle', 'text', True)]},
    'hastalik_tani': {'sutunlar': [
        _s('makale_id', 'int', True), _s('satir_no', 'int', True), _s('hastalik_id', 'int'),
        _s('tani_id', 'int', True), _s('olcut', 'varchar(500)'), _s('ajan', 'varchar(255)'),
        _s('kanit_sayfa', 'varchar(16)'), _s('kanit_cumle', 'text', True)]},
    'hastalik_semptom': {'sutunlar': [
        _s('makale_id', 'int', True), _s('satir_no', 'int', True), _s('hastalik_id', 'int'),
        _s('semptom_id', 'int', True), _s('iliski', 'varchar(64)'),
        _s('kanit_sayfa', 'varchar(16)'), _s('kanit_cumle', 'text', True)]},
}

K1 = 'Aspirin 100 mg daily was administered orally for 12 months in all enrolled patients.'
K2 = 'Beta blockers were part of the background guideline-directed medical therapy in this cohort.'


def _mevcut():
    return {
        'hastalik_tedavi': [
            {'makale_id': 1, 'satir_no': 1, 'hastalik_id': 20, 'tedavi_id': 10, 'rol': None, 'doz': None,
             'yol': None, 'sure': '12 months', 'kanit_sayfa': '3', 'kanit_cumle': K1},
            {'makale_id': 1, 'satir_no': 2, 'hastalik_id': 21, 'tedavi_id': 11, 'rol': 'arka plan', 'doz': None,
             'yol': None, 'sure': None, 'kanit_sayfa': '4', 'kanit_cumle': K2},
        ],
        'hastalik_tani': [], 'hastalik_semptom': [],
        'sonuc': [{'makale_id': 1, 'satir_no': 1, 'olcut': 'mortality', 'deger': '1.5'}],
        'makale_hastalik': [{'makale_id': 1, 'hastalik_id': 20}],
        'makaleler': [{'makale_id': 1, 'baslik': 'Makale'}],
        'hastalik': [{'hastalik_id': 20, 'ad_en': 'Heart failure'}],
    }


KATEGORI_TABLOLARI = {'hastalik_tani', 'hastalik_tedavi', 'hastalik_semptom'}


def _k(varlik_id=10, hastalik_id=20, kanit=K1, **alanlar):
    return {'kategori': 'tedavi', 'makale_id': 1, 'varlik_id': varlik_id, 'hastalik_id': hastalik_id,
            'kanit_cumle': kanit, 'sayfa': 3, **alanlar}


class IliskiBirlestirTest(unittest.TestCase):
    def _calis(self, kayitlar, mevcut=None):
        return B.birlestir(kayitlar, mevcut or _mevcut(), SEMA)

    def _r1(self, sonuc):
        return sonuc['iliski']['satirlar']['hastalik_tedavi'][0]

    def test_null_alan_dolduruluyor(self):
        s = self._calis([_k(doz='100 mg')])
        self.assertEqual(self._r1(s)['doz'], '100 mg')
        self.assertEqual(s['tamamlama'], [{'tablo': 'hastalik_tedavi', 'makale_id': 1, 'satir_no': 1, 'alan': 'doz',
                                           'eski': None, 'yeni': '100 mg', 'kanit_cumle': K1}])
        self.assertEqual(s['ozet']['hastalik_tedavi']['tamamlanan_alan'], {'doz': 1})

    def test_dolu_alan_degismiyor_celiski(self):
        s = self._calis([_k(sure='6 months')])
        self.assertEqual(self._r1(s)['sure'], '12 months')
        self.assertEqual([(c['alan'], c['neden']) for c in s['celiski']], [('sure', 'mevcut_farkli')])

    def test_iki_farkli_deger_doldurulmuyor(self):
        s = self._calis([_k(doz='100 mg'), _k(doz='200 mg')])
        self.assertIsNone(self._r1(s)['doz'])
        self.assertEqual([(c['alan'], c['neden']) for c in s['celiski']], [('doz', 'farkli_degerler')])

    def test_icerme_ile_eslesme(self):
        kisa = 'Aspirin 100 mg daily was administered orally for 12 months'
        s = self._calis([_k(hastalik_id=None, kanit=kisa, rol='incelenen')])
        self.assertEqual(self._r1(s)['rol'], 'incelenen')
        self.assertEqual(self._r1(s)['hastalik_id'], 20)
        self.assertEqual(s['ozet']['hastalik_tedavi']['yeni_satir'], 0)

    def test_noktalama_farki_esit_eslesiyor(self):
        noktalamasiz = 'Aspirin 100 mg daily, was administered orally for 12 months in all enrolled patients'
        s = self._calis([_k(kanit=noktalamasiz, doz='100 mg')])
        self.assertEqual(self._r1(s)['doz'], '100 mg')
        self.assertEqual(s['ozet']['hastalik_tedavi']['yeni_satir'], 0)

    def test_farkli_hastalik_yeni_satir(self):
        s = self._calis([_k(hastalik_id=99, doz='100 mg')])
        satirlar = s['iliski']['satirlar']['hastalik_tedavi']
        self.assertIsNone(satirlar[0]['doz'])
        self.assertEqual(len(satirlar), 3)
        yeni = satirlar[2]
        self.assertEqual((yeni['hastalik_id'], yeni['satir_no'], yeni['kanit_sayfa']), (99, None, '3'))
        self.assertEqual(list(yeni), [c['ad'] for c in SEMA['hastalik_tedavi']['sutunlar']])

    def test_yeni_satir_tekillestiriliyor(self):
        k = _k(varlik_id=12, hastalik_id=20, kanit='Heparin was given intravenously before the procedure began.')
        s = self._calis([k, dict(k), dict(k, kanit_cumle='  heparin was given intravenously before the procedure began. ')])
        self.assertEqual(s['ozet']['hastalik_tedavi']['yeni_satir'], 1)
        self.assertEqual(s['ozet']['hastalik_tedavi']['tekrar_atlanan'], 2)

    def test_cikti_yalniz_kategori_tablolari(self):
        mevcut = _mevcut()
        once = copy.deepcopy(mevcut)
        s = self._calis([_k(doz='100 mg'), _k(varlik_id=12, kanit='Heparin was given.')], mevcut)
        self.assertEqual(set(s['iliski']['satirlar']), KATEGORI_TABLOLARI)
        self.assertEqual(mevcut, once)

    def test_eksik_kategori_tablosu_bos_liste(self):
        mevcut = {'hastalik_tedavi': _mevcut()['hastalik_tedavi'], 'sonuc': []}
        s = self._calis([_k(doz='100 mg')], mevcut)
        self.assertEqual(set(s['iliski']['satirlar']), KATEGORI_TABLOLARI)
        self.assertEqual(s['iliski']['satirlar']['hastalik_tani'], [])
        self.assertEqual(s['iliski']['satirlar']['hastalik_semptom'], [])

    def test_makale_id_none_reddediliyor(self):
        k = _k(doz='100 mg')
        k['makale_id'] = None
        s = self._calis([k])
        self.assertIsNone(self._r1(s)['doz'])
        self.assertEqual(s['ozet']['makale_id_yok'], 1)
        self.assertEqual(s['ozet']['hastalik_tedavi']['yeni_satir'], 0)
        self.assertEqual([r['neden'] for r in s['reddedilenler']], ['makale_id_yok'])

    def test_elle_red_uygulaniyor(self):
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'elle.json'
            yol.write_text(json.dumps({'bicim': 'iliski-elle-karar-v1', 'reddet': [
                {'tablo': 'hastalik_tedavi', 'makale_id': 1, 'satir_no': 1, 'alan': 'doz', 'neden': 'test'}]}),
                encoding='utf-8')
            elle = B.elle_kararlar_oku(yol)
        s = B.birlestir([_k(doz='100 mg', rol='incelenen')], _mevcut(), SEMA, elle_red=elle)
        self.assertIsNone(self._r1(s)['doz'])
        self.assertEqual(self._r1(s)['rol'], 'incelenen')
        self.assertEqual(s['ozet']['elle_reddedilen'], 1)
        self.assertEqual([t['alan'] for t in s['tamamlama']], ['rol'])

    def test_satir_sayisi_azalmiyor(self):
        mevcut = _mevcut()
        kayitlar = [_k(doz='100 mg'), _k(sure='6 months'), _k(hastalik_id=99), _k(varlik_id=None),
                    {'kategori': 'tani', 'makale_id': 1, 'varlik_id': 5, 'hastalik_id': 20,
                     'kanit_cumle': 'Echocardiography was performed.', 'sayfa': 2, 'olcut': None, 'ajan': None}]
        s = self._calis(kayitlar, copy.deepcopy(mevcut))
        for tablo in KATEGORI_TABLOLARI:
            satirlar = mevcut[tablo]
            self.assertGreaterEqual(len(s['iliski']['satirlar'][tablo]), len(satirlar))
        for eski, yeni in zip(mevcut['hastalik_tedavi'], s['iliski']['satirlar']['hastalik_tedavi']):
            for alan, deger in eski.items():
                if deger is not None:
                    self.assertEqual(yeni[alan], deger)


if __name__ == '__main__':
    unittest.main()
