"""src/sonuc_olcut_tr.py: otomatik Türkçe olcut (sabit terimler, kısaltma, sözlük, önbellekli doğrulanmış toplu çeviri)."""
import tempfile
import unittest
from pathlib import Path

from src import sonuc_cikarim as C
from src import sonuc_olcut_tr as TR

SOZLUK = {'arayuz_surumu': 'normal-sozluk-v1',
          'hastalik': [{'hastalik_id': 'H1', 'ad_tr': 'atriyal fibrilasyon', 'ad_en': 'atrial fibrillation',
                        'yuzey_bicimleri': ['atrial fibrillation', 'AF'], 'kaynak_adaylar': []}],
          'tedavi': [{'tedavi_id': 'T1', 'ad_tr': 'kateter ablasyonu', 'ad_en': 'catheter ablation',
                      'yuzey_bicimleri': ['catheter ablation'], 'kaynak_adaylar': []},
                     {'tedavi_id': 'T2', 'ad_tr': 'başka', 'ad_en': 'X', 'yuzey_bicimleri': ['ablation'],
                      'kaynak_adaylar': []},
                     {'tedavi_id': 'T3', 'ad_tr': 'farklı', 'ad_en': 'Y', 'yuzey_bicimleri': ['ablation'],
                      'kaynak_adaylar': []}],
          'tani': [], 'semptom': []}


def kayit(**kw):
    k = C._kayit('M', 'D', 1, 'metin', 'x', **kw)
    return k


class Terimler(unittest.TestCase):
    def test_sirali_kaynaklar(self):
        c = TR.Cevirmen(SOZLUK)
        self.assertEqual(c.bilinen('Sensitivity', 'm'), 'duyarlılık')            # sabit terim
        self.assertEqual(c.bilinen('CHA2DS2-VASc', 'm'), 'CHA2DS2-VASc')         # kısaltma
        self.assertEqual(c.bilinen('Delta HS Trop I 1h-0h %', 'm'), 'Delta HS Trop I 1h-0h %')  # test adı
        self.assertIsNone(c.bilinen('ischemic events in men', 'm'))             # çevrilecek
        self.assertEqual(c.bilinen('catheter ablation', 'm'), 'kateter ablasyonu')  # sözlük
        self.assertIsNone(c.bilinen('ablation', 'm'))                            # sözlükte çelişen biçim kullanılmaz
        self.assertIsNone(c.bilinen('ischemic stroke', 'm'))

    def test_ceviri_dogrulamasi(self):
        self.assertTrue(TR.ceviri_gecerli('ELR > 2.5 in men', 'erkeklerde ELR > 2.5'))
        self.assertFalse(TR.ceviri_gecerli('ELR > 2.5', 'ELR > 3'))               # sayı değişmiş
        self.assertFalse(TR.ceviri_gecerli('HbA1c level', 'şeker düzeyi'))       # kısaltma kaybolmuş
        self.assertFalse(TR.ceviri_gecerli('stroke', ''))


class TopluCeviri(unittest.TestCase):
    def test_paket_onbellek_ve_gecersiz_ceviri(self):
        cagrilar = []

        def cagir(client, model, system, payload):
            cagrilar.append(list(payload['terimler']))
            return [{'en': t, 'tr': 'iskemik inme' if t == 'ischemic stroke' else 'yanlış 9'}
                    for t in payload['terimler']]

        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'c.jsonl'
            c = TR.Cevirmen(SOZLUK, yol)
            n, hatalar = c.cevir_toplu(None, 'm', ['ischemic stroke', 'age 65 years', 'Sensitivity'], cagir=cagir,
                                       paket=1)
            self.assertEqual((n, hatalar), (2, []))                            # sabit terim çağrıya girmez
            self.assertEqual(c.bilinen('ischemic stroke', 'm'), 'iskemik inme')
            self.assertIsNone(c.bilinen('age 65 years', 'm'))                  # '65' kayboldu -> kullanılmaz
            c2 = TR.Cevirmen(SOZLUK, yol)                                       # önbellekten
            self.assertEqual(c2.bilinen('ischemic stroke', 'm'), 'iskemik inme')
            self.assertIsNone(c2.bilinen('ischemic stroke', 'baska-model'))
            self.assertEqual(c2.eksikler(['ischemic stroke', 'age 65 years'], 'm'), ['age 65 years'])

    def test_butce(self):
        c = TR.Cevirmen()
        n, _ = c.cevir_toplu(None, 'm', ['a b c', 'd e f'], cagir=lambda *a: [], butce=C.Butce(0), paket=1)
        self.assertEqual(n, 0)


class Maskeleme(unittest.TestCase):
    def test_kisaltma_maskelenir_ve_geri_konur(self):
        m, liste = TR.maskele('STEMI patients with multivessel CAD')
        self.assertEqual((m, liste), ('⟦0⟧ patients with multivessel ⟦1⟧', ['STEMI', 'CAD']))
        self.assertEqual(TR.maske_coz('çok damar ⟦1⟧ olan ⟦0⟧ hastaları', liste), 'çok damar CAD olan STEMI hastaları')
        self.assertIsNone(TR.maske_coz('çok damar KAH olan ⟦0⟧ hastaları', liste))   # yer tutucu kaybı
        self.assertEqual(TR.maskele('Age'), ('Age', []))

    def test_toplu_ceviri_kisaltmayi_koruyarak(self):
        def cagir(client, model, system, payload):
            self.assertTrue(all('CAD' not in t for t in payload['terimler']))     # kısaltma modele gitmez
            return [{'en': t, 'tr': t.replace('patients with multivessel', 'çok damar hastalığı olan') + ' hastaları'}
                    for t in payload['terimler']]
        c = TR.Cevirmen()
        c.cevir_toplu(None, 'm', ['STEMI patients with multivessel CAD'], cagir=cagir)
        self.assertEqual(c.bilinen('STEMI patients with multivessel CAD', 'm'),
                         'STEMI çok damar hastalığı olan CAD hastaları')

    def test_olcut_durumu_ayrimi(self):
        c = TR.Cevirmen(SOZLUK)
        self.assertEqual(TR.olcut_durumu(kayit(etki='OR', deger='1.2'), c, 'm'), (None, 'bilesen_yok'))
        self.assertEqual(TR.olcut_durumu(kayit(etken='ischemic stroke', etki='OR', deger='1.2'), c, 'm'),
                         (None, 'ceviri_eksik'))
        self.assertEqual(TR.olcut_durumu(kayit(etken='catheter ablation', etki='OR', deger='1.2'), c, 'm')[1], 'tamam')


class Olcut(unittest.TestCase):
    def test_sablon(self):
        c = TR.Cevirmen(SOZLUK)
        k = kayit(etken='catheter ablation', olcut_en='mortality', etki='HR', deger='0.6', analiz='multivariate',
                  ek=['SE 0.1'])
        self.assertEqual(TR.olcut_tr(k, c, 'm'), 'kateter ablasyonu → mortalite – çok değişkenli – SE 0.1')

    def test_cevrilmemis_bilesen_none(self):
        c = TR.Cevirmen(SOZLUK)
        k = kayit(etken='catheter ablation', olcut_en='ischemic stroke', etki='HR', deger='0.6')
        self.assertIsNone(TR.olcut_tr(k, c, 'm'))

    def test_tanisal_olcu(self):
        c = TR.Cevirmen()
        k = kayit(etken='ELR', olcu='Sensitivity', etki='SEN', deger='75%')
        self.assertEqual(TR.olcut_tr(k, c, 'm'), 'ELR – duyarlılık')


if __name__ == '__main__':
    unittest.main()
