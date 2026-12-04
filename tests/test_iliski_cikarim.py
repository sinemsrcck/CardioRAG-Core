import json
import tempfile
import unittest
from pathlib import Path

from src import iliski_cikarim as R

PAGES = {
    1: 'Patients presented with chest pain and dyspnea.',
    2: 'Diagnosis was confirmed by echocardiography; troponin cut-off 14 ng/L.',
    3: 'Aspirin 100 mg daily was administered orally for 12 months.',
    4: 'References 1. Smith J. Heart. 2020.',
}
CHUNKS = [{'page_number': n, 'chunk_index': 0, 'text': t} for n, t in PAGES.items()]
SAYFA = {'tani': 2, 'tedavi': 3, 'semptom': 1}


def sahte_arama(sorgu, chunks, k):
    kat = next(kat for kat, sorgular in R.ILISKI_SORGULARI.items() if sorgu in sorgular)
    return [{'page_number': SAYFA[kat]}, {'page_number': 4}]


def _plan():
    return R.gorev_plani_iliski(PAGES, CHUNKS, arama=sahte_arama, haric=[4])


class IliskiCikarimTest(unittest.TestCase):
    def test_kategori_basina_gorev(self):
        gorevler = _plan()
        for kat in R.KATEGORILER:
            self.assertTrue(any(kat in g['kategoriler'] and g['sayfa'] == SAYFA[kat] for g in gorevler))
        self.assertTrue(all({'kategoriler', 'sayfa', 'parca'} <= set(g) for g in gorevler))

    def test_kaynakca_sayfasi_haric(self):
        self.assertTrue(all(g['sayfa'] != 4 for g in _plan()))

    def test_plan_json_yaziliyor(self):
        with tempfile.TemporaryDirectory() as d:
            kok = Path(d)
            yol = R.plan_yaz('abc123', 'x.pdf', _plan(), kok=kok)
            self.assertEqual(yol, kok / 'plan' / 'abc123' / 'plan.json')
            veri = json.loads(yol.read_text(encoding='utf-8'))
            self.assertEqual(veri['istem_surumu'], R.ILISKI_PROMPT_SURUMU)
            self.assertEqual(veri['gorev_sayisi'], 3)

    def test_tahmin_pozitif(self):
        t = R.tahmin(_plan())
        self.assertGreater(t['api_cagrisi'], 0)
        self.assertGreater(t['girdi_token'], 0)
        self.assertGreater(t['cikti_token'], 0)
        self.assertTrue(all(v > 0 for v in t['kategori_gorev'].values()))

    def test_ayni_girdi_ayni_plan(self):
        self.assertEqual(_plan(), _plan())

    def test_kapsama_sayfalari_ekleniyor_kaynakca_haric(self):
        pages = {**PAGES, 5: 'Discussion of heart failure outcomes.', 6: '   '}
        gorevler = R.gorev_plani_iliski(pages, CHUNKS, arama=sahte_arama, haric=[4])
        kapsama = [g for g in gorevler if g['kaynak'] == 'kapsama']
        self.assertEqual([g['sayfa'] for g in kapsama], [5])
        self.assertEqual(kapsama[0]['kategoriler'], list(R.KATEGORILER))
        self.assertTrue(all(g['sayfa'] != 4 for g in gorevler))
        self.assertTrue(all(g['kaynak'] == 'retrieval' for g in gorevler if g['sayfa'] in SAYFA.values()))
        kapali = R.gorev_plani_iliski(pages, CHUNKS, arama=sahte_arama, haric=[4], kapsama=False)
        self.assertNotIn(5, [g['sayfa'] for g in kapali])

    def test_kod_esleme_normal_sema_kumelerinde(self):
        for alan, esleme in R.KOD_ESLEME.items():
            for deger in esleme.values():
                self.assertIn(deger, R.KOD_KUMESI[alan])

    def test_bilinmeyen_kod_none(self):
        self.assertIsNone(R.kod_esle('rol_kodu', 'unknown'))
        self.assertIsNone(R.kod_esle('yok_alan', 'studied'))
        self.assertIsNone(R.kod_esle('yol_kodu', None))
        self.assertEqual(R.kod_esle('yol_kodu', 'intravenous'), 'intravenöz')

    def test_istek_yalniz_gorev_kategorileri(self):
        gorev = {'kategoriler': ['tedavi'], 'sayfa': 3, 'parca': 0, 'page_excerpt': PAGES[3]}
        payload = R.istek(gorev)
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload['categories'], ['tedavi'])
        self.assertEqual(list(payload['fields']), ['tedavi'])
        metin = R.payload_metni(payload)
        self.assertNotIn('tani', metin)
        self.assertNotIn('semptom', metin)
        self.assertEqual(payload['excerpt'], PAGES[3])
        self.assertEqual(payload['page'], 3)

    # --- doğrulama ---------------------------------------------------------
    def _tedavi(self, **k):
        kayit = {'kategori': 'tedavi', 'varlik_en': 'Aspirin', 'hastalik_en': None, 'kanit_cumle': PAGES[3],
                 'baglam_kodu': 'study_method', 'rol_kodu': 'studied', 'doz': '100 mg', 'yol_kodu': None,
                 'sure': '12 months'}
        kayit.update(k)
        return kayit

    def test_kanit_sayfada_yok_red(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(kanit_cumle='Heparin was given.'), PAGES[3])
        self.assertIsNone(temiz)
        self.assertEqual(notlar, ['kanit_sayfada_yok'])

    def test_varlik_kanitta_yok_red(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(varlik_en='Clopidogrel'), PAGES[3])
        self.assertIsNone(temiz)
        self.assertEqual(notlar, ['varlik_kanitta_yok'])

    def test_doz_kanitta_yok_none(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(doz='325 mg'), PAGES[3])
        self.assertIsNotNone(temiz)
        self.assertIsNone(temiz['doz'])
        self.assertIn('alan_kanitta_yok:doz', notlar)
        self.assertEqual(temiz['sure'], '12 months')
        self.assertEqual(temiz['rol'], 'incelenen')

    def test_yol_destekli_ve_desteksiz(self):
        sayfa = 'Furosemide 40 mg was given intravenous daily.'
        kayit = self._tedavi(varlik_en='Furosemide', kanit_cumle=sayfa, doz='40 mg', sure=None,
                             yol_kodu='intravenous')
        temiz, _ = R.dogrula_kayit(kayit, sayfa)
        self.assertEqual(temiz['yol'], 'intravenöz')
        temiz, notlar = R.dogrula_kayit(self._tedavi(yol_kodu='intravenous'), PAGES[3])
        self.assertIsNone(temiz['yol'])
        self.assertIn('alan_kanitta_yok:yol_kodu', notlar)

    def test_yol_nyha_class_iv_none(self):
        sayfa = 'Aspirin was used in NYHA class IV patients.'
        temiz, _ = R.dogrula_kayit(self._tedavi(kanit_cumle=sayfa, doz=None, sure=None, yol_kodu='intravenous'),
                                   sayfa)
        self.assertIsNone(temiz['yol'])

    def test_yol_given_iv_intravenoz(self):
        sayfa = 'Aspirin was given IV over 2 hours.'
        temiz, _ = R.dogrula_kayit(self._tedavi(kanit_cumle=sayfa, doz=None, sure=None, yol_kodu='intravenous'),
                                   sayfa)
        self.assertEqual(temiz['yol'], 'intravenöz')

    def test_rol_arka_plan_kilavuz_baglaminda_none(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(rol_kodu='background', baglam_kodu='recommendation'), PAGES[3])
        self.assertIsNone(temiz['rol'])
        self.assertIn('rol_baglam_disi', notlar)

    def test_rol_arka_plan_calisma_bulgusunda_kalir(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(rol_kodu='background', baglam_kodu='study_finding'), PAGES[3])
        self.assertEqual(temiz['rol'], 'arka plan')
        self.assertNotIn('rol_baglam_disi', notlar)

    def test_rol_incelenen_literaturde_kalir(self):
        temiz, notlar = R.dogrula_kayit(self._tedavi(rol_kodu='studied', baglam_kodu='literature'), PAGES[3])
        self.assertEqual(temiz['rol'], 'incelenen')
        self.assertNotIn('rol_baglam_disi', notlar)

    def test_yol_olumsuz_yan_cumle(self):
        sayfa = 'Aspirin was given intravenously when oral administration is not possible.'
        kayit = self._tedavi(kanit_cumle=sayfa, doz=None, sure=None, yol_kodu='oral')
        temiz, notlar = R.dogrula_kayit(kayit, sayfa)
        self.assertIsNone(temiz['yol'])
        self.assertIn('yol_olumsuz', notlar)

    # --- çalıştırma --------------------------------------------------------
    def _calistir(self, kok, cagir, butce):
        gorevler = [g for g in _plan() if g['sayfa'] in (1, 3)]
        return R.belge_calistir({'pdf': 'x.pdf', 'makale_id': 'M1'}, gorevler, 'abc', cagir, 'model-x',
                                R.Butce(butce), kok)

    def test_bozuk_yanit_isi_durdurmuyor(self):
        yanitlar = iter([ValueError('bozuk'), {'findings': [self._tedavi()]}])

        def sahte(s, p, n):
            y = next(yanitlar)
            if isinstance(y, Exception):
                raise y
            return y
        with tempfile.TemporaryDirectory() as d:
            m = self._calistir(d, sahte, 5)
            self.assertEqual(m['cagri'], 2)
            self.assertEqual(m['yanit_bozuk'], 1)
            self.assertEqual(m['kayit'], 1)
            kayitlar = json.loads((Path(d) / 'abc' / 'kayitlar.json').read_text(encoding='utf-8'))
            self.assertEqual(kayitlar[0]['makale_id'], 'M1')
            self.assertEqual(kayitlar[0]['istem_surumu'], R.ILISKI_PROMPT_SURUMU)
            red = json.loads((Path(d) / 'abc' / 'reddedilenler.json').read_text(encoding='utf-8'))
            self.assertEqual(red[0]['neden'], 'yanit_bozuk')

    def test_ikinci_calistirma_onbellekten(self):
        with tempfile.TemporaryDirectory() as d:
            self._calistir(d, lambda s, p, n: {'findings': []}, 5)
            cagrilar = []

            def sahte(s, p, n):
                cagrilar.append(p)
                return {'findings': []}
            m = self._calistir(d, sahte, 5)
            self.assertEqual(cagrilar, [])
            self.assertEqual(m['onbellek'], 2)
            self.assertEqual(m['cagri'], 0)

    def test_makale_id_eslemesi_yaziliyor(self):
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'eslesme.json'
            yol.write_text(json.dumps({'belgeler': [{'document_id': 'DOC1', 'makale_id': 42}]}), encoding='utf-8')
            eslesme = R.makale_eslesmesi_oku(yol)
            makale_id = R.makale_id_bul({'document_id': 'DOC1'}, 'abc', eslesme)
            self.assertEqual(makale_id, 42)
            self.assertIsNone(R.makale_id_bul({'document_id': 'YOK'}, 'abc', eslesme))
            gorevler = [g for g in _plan() if g['sayfa'] == 3]
            m = R.belge_calistir({'pdf': 'x.pdf', 'makale_id': makale_id}, gorevler, 'abc',
                                 lambda s, p, n: {'findings': [self._tedavi()]}, 'model-x', R.Butce(5), d)
            self.assertFalse(m['makale_id_yok'])
            kayitlar = json.loads((Path(d) / 'abc' / 'kayitlar.json').read_text(encoding='utf-8'))
            self.assertEqual([k['makale_id'] for k in kayitlar], [42])
            m = R.belge_calistir({'pdf': 'y.pdf', 'makale_id': None}, gorevler, 'def',
                                 lambda s, p, n: {'findings': []}, 'model-x', R.Butce(5), d)
            self.assertTrue(m['makale_id_yok'])

    def test_butce_sifir_cagri_yok(self):
        cagrilar = []
        with tempfile.TemporaryDirectory() as d:
            m = self._calistir(d, lambda s, p, n: cagrilar.append(p) or {'findings': []}, 0)
            self.assertEqual(cagrilar, [])
            self.assertEqual(m['bekliyor'], 2)
            self.assertEqual(m['durum'], 'bekliyor')


if __name__ == '__main__':
    unittest.main()
