import tempfile
import unittest
from pathlib import Path

from src import sonuc_cikarim as C
from src import sonuc_dogrulayici as D

METIN = ('Patients were followed for 12 months. Diabetes was associated with stroke (OR 1.47, 95% CI 1.10-1.96, '
         'p < .001) in the adjusted model. Results are discussed below.')
KANIT = 'Diabetes was associated with stroke (OR 1.47, 95% CI 1.10-1.96, p < .001) in the adjusted model.'


def kayit(**ek):
    a = dict(etken='Diabetes', olcut_en='stroke', etki='OR', deger='1.47', ci95='1.10-1.96', p='< .001',
             yon='olumsuz', kaynak='llm')
    a.update(ek)
    return C._kayit('M', 'D', 1, 'metin', KANIT, **a)


class OnEleme(unittest.TestCase):
    def test_yontem_ve_dislama_cumlesi_reddedilir(self):
        self.assertEqual(D.on_eleme(kayit(baglam='çalışma yöntemi')), 'yontem_veya_dislama_cumlesi')
        self.assertEqual(D.on_eleme(kayit(baglam='dışlama ölçütü')), 'yontem_veya_dislama_cumlesi')
        self.assertIsNone(D.on_eleme(kayit()))

    def test_tablo_baslik_satiri_reddedilir(self):
        baslik = C._kayit('M', 'D', 1, 'tablo', 'Variable | Odds ratio | 95% CI | P value', etken='Variable')
        self.assertEqual(D.on_eleme(baslik), 'tablo_basligi')
        satir = C._kayit('M', 'D', 1, 'tablo', 'Diabetes | 1.47 | 1.10-1.96 | 0.01', etken='Diabetes', etki='OR',
                         deger='1.47')
        self.assertIsNone(D.on_eleme(satir))
        nitel = C._kayit('M', 'D', 1, 'tablo', 'Diabetes | Increased', etken='Diabetes', etki='NITEL')
        self.assertIsNone(D.on_eleme(nitel))

    def test_istatistik_adi_olcut_degildir(self):
        k = D.olcut_normalize(kayit(olcut_en='Sensitivity'))
        self.assertIsNone(k['olcut_en'])
        self.assertEqual(k['olcu'], 'Sensitivity')
        k = D.olcut_normalize(kayit())
        self.assertEqual(k['olcut_en'], 'stroke')


class Revizyon(unittest.TestCase):
    def test_kaynakta_olmayan_alanlar_null(self):
        rev = {'etken': 'Diabetes mellitus type 2', 'olcut_en': 'stroke', 'deger': '2.10', 'ci95': '1.10-1.96',
               'p': '.001', 'etki_turu': 'OR', 'yon_ifadesi': 'was associated with stroke', 'baglam': 'study_finding',
               'analiz': 'propensity matched'}
        y = D.revizyonu_uygula(kayit(), rev, METIN)
        self.assertIsNone(y['etken'])                    # kaynakta birebir yok
        self.assertIsNone(y['deger'])                    # kanıtta yok
        self.assertIsNone(y['p'])                        # "< .001" ile ".001" eşdeğer değil
        self.assertIsNone(y['analiz'])                   # sayfada desteklenmiyor
        self.assertEqual((y['olcut_en'], y['ci95']), ('stroke', '1.10-1.96'))
        self.assertTrue(y['kaynak'].endswith('+revizyon'))
        self.assertEqual((y['kanit_cumle'], y['sayfa']), (KANIT, 1))

    def test_desteklenen_revizyon_korunur(self):
        rev = {'etken': 'Diabetes', 'olcut_en': 'stroke', 'deger': '1.47', 'ci95': '1.10-1.96', 'p': '< .001',
               'etki_turu': 'OR', 'baglam': 'study_finding'}
        y = D.revizyonu_uygula(kayit(etken=None), rev, METIN)
        self.assertEqual((y['etken'], y['deger'], y['p'], y['etki_kodu']), ('Diabetes', '1.47', '< .001', 'OR'))


class RevizyonKorumasi(unittest.TestCase):
    def test_isaretlenmemis_alan_ve_yon_korunur(self):
        rev = {'etken': 'Diabetes', 'olcut_en': 'stroke', 'etki_turu': 'OR', 'deger': '1.47', 'ci95': None,
               'p': None, 'yon_ifadesi': None, 'baglam': 'study_finding'}
        y = D.revizyonu_uygula(kayit(), rev, METIN, hatali=['etken'])
        self.assertEqual((y['ci95'], y['p'], y['yon']), ('1.10-1.96', '< .001', 'olumsuz'))

    def test_isaretli_alan_korunmaz(self):
        rev = {'etken': 'Diabetes', 'olcut_en': 'stroke', 'etki_turu': 'OR', 'deger': '1.47', 'ci95': None,
               'p': None, 'yon_ifadesi': None, 'baglam': 'study_finding'}
        y = D.revizyonu_uygula(kayit(), rev, METIN, hatali=['p', 'yon'])
        self.assertIsNone(y['p'])
        self.assertIsNone(y['yon'])
        self.assertEqual(y['ci95'], '1.10-1.96')

    def test_ayni_sonuc_degilse_yon_aktarilmaz(self):
        rev = {'etken': 'Diabetes', 'olcut_en': 'adjusted model', 'etki_turu': 'OR', 'deger': '1.47',
               'yon_ifadesi': None, 'baglam': 'study_finding'}
        y = D.revizyonu_uygula(kayit(), rev, METIN, hatali=['olcut_en'])
        self.assertIsNone(y['yon'])


class SahteLLM:
    def __init__(self, karar='dogru', nitelik='klinik_sonuc', revizyon=None, eksik=False):
        self.karar, self.nitelik, self.revizyon, self.eksik = karar, nitelik, revizyon, eksik
        self.cagrilar = []

    def __call__(self, client, model, system, payload):
        self.cagrilar.append(system)
        if self.eksik:
            return []
        if system == D.REVIZYON_SYSTEM:
            return [dict(self.revizyon, id=r['id']) for r in payload['records']]
        karar = self.karar(len(self.cagrilar)) if callable(self.karar) else self.karar
        return [{'id': r['id'], 'karar': karar, 'sonuc_niteligi': self.nitelik, 'hatali_alanlar': ['etken']}
                for r in payload['records']]


class Hat(unittest.TestCase):
    def calistir(self, llm, adaylar, onarim=(), yol=None):
        dg = D.Dogrulayici(yol, 'm', cagir=llm, paralel=2)
        return D.dogrulama_hatti(adaylar, list(onarim), {1: METIN}, dg), dg

    def test_dogru_kabul_ve_onbellek(self):
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'o.jsonl'
            llm = SahteLLM()
            s, dg = self.calistir(llm, [kayit()], yol=yol)
            self.assertEqual(len(s['kabul']), 1)
            self.assertEqual(s['kabul'][0]['dogrulama']['tur'], 'otomatik_kabul')
            self.assertEqual(dg.cagri, 1)
            s2, dg2 = self.calistir(llm, [kayit()], yol=yol)            # aynı aday: yeni çağrı yok
            self.assertEqual((dg2.cagri, len(s2['kabul']), len(llm.cagrilar)), (0, 1, 1))

    def test_klinik_sonuc_olmayan_yanlis_sayilir(self):
        s, _ = self.calistir(SahteLLM(nitelik='yontem'), [kayit()])
        self.assertEqual((len(s['kabul']), len(s['ret'])), (0, 1))
        self.assertIn('yontem', s['ret'][0]['neden'])

    def test_on_eleme_llm_cagirmaz(self):
        llm = SahteLLM()
        s, dg = self.calistir(llm, [kayit(baglam='çalışma yöntemi')])
        self.assertEqual((len(s['ret']), dg.cagri), (1, 0))

    def test_kismen_tek_revizyon_ve_yeniden_dogrulama(self):
        rev = {'etken': 'Diabetes', 'olcut_en': 'stroke', 'deger': '1.47', 'ci95': '1.10-1.96', 'p': '< .001',
               'etki_turu': 'OR', 'yon_ifadesi': 'was associated with stroke', 'baglam': 'study_finding'}
        s, _ = self.calistir(SahteLLM(karar=lambda n: 'kismen' if n == 1 else 'dogru', revizyon=rev), [kayit()])
        self.assertEqual(len(s['kabul']), 1)
        self.assertEqual(s['kabul'][0]['dogrulama']['tur'], 'revizyonla_kurtarildi')
        llm = SahteLLM(karar='kismen', revizyon=rev)                 # ikinci kez kismen -> belirsiz, döngü yok
        s, _ = self.calistir(llm, [kayit()])
        self.assertEqual((len(s['kabul']), len(s['belirsiz'])), (0, 1))
        self.assertEqual(llm.cagrilar.count(D.REVIZYON_SYSTEM), 1)

    def test_yanit_yoksa_bekleyen(self):
        s, _ = self.calistir(SahteLLM(eksik=True), [kayit()])
        self.assertEqual((len(s['kabul']), len(s['bekleyen'])), (0, 1))

    def test_yalniz_onbellek_ve_butce_cagri_yapmaz(self):
        llm = SahteLLM()
        dg = D.Dogrulayici(None, 'm', cagir=llm, yalniz_onbellek=True)
        self.assertEqual(dg.dogrula([D.aday_girdisi(kayit(), METIN)]), {})
        dg = D.Dogrulayici(None, 'm', cagir=llm, butce=C.Butce(0))
        self.assertEqual(dg.dogrula([D.aday_girdisi(kayit(), METIN)]), {})
        self.assertEqual(llm.cagrilar, [])

    def test_girdi_baglam_icerir_referans_icermez(self):
        g = D.aday_girdisi(kayit(), METIN)
        self.assertIn('followed for 12 months', g['baglam_metni'])
        self.assertEqual(set(g) - set(D.ALANLAR) - {'id'}, {'kanit_turu', 'kanit_cumle', 'baglam_metni'})


if __name__ == '__main__':
    unittest.main()
