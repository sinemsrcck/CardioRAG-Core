"""src/sonuc_cikarim.py: istem/önbellek sürümü, uyum denetimli LLM + ayrıştırıcı birleştirme, tekilleştirme, güvenlik
doğrulaması, retrieval yeniden kullanımı, toplu / paralel / devam edebilir çalıştırma, tahmin. API yok (sahte çağrı),
veritabanı yok."""
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from src import sonuc_cikarim as C

METIN = ('In multivariate analysis, diabetes (OR 1.47, 95% CI 1.12-1.82, p=0.03) and age (OR 0.85, 95% CI 0.54-0.92, '
         'p=0.679) were independent predictors of stroke.')
TABLO = """**TABLE 2:** Regression analysis for ischemic events

|**Variable**|**Univariate analysis**<br>**Odds ratio (95% CI)**|**p value**|**Multivariate analysis**<br>**Odds ratio (95% CI)**|**p value**|
|---|---|---|---|---|
|Age|1.254 (0.892-1.372)|0.002|0.852 (0.542-0.915)|0.679|
"""
SAYFA = f'Results\n\n{METIN}\n\n{TABLO}\n'
SATIR = '|Age|1.254 (0.892-1.372)|0.002|0.852 (0.542-0.915)|0.679|'


def gorev(metin=SAYFA, sayfa=4):
    return {'sayfa': sayfa, 'page_excerpt': metin, 'ek_baglam': []}


def ceviri(client, model, system, payload):
    return [{'en': t, 'tr': f'tr {t}'} for t in payload['terimler']]


class IstemVeOnbellek(unittest.TestCase):
    def test_istem_degisince_eski_yanit_kullanilmaz(self):
        _, payload = C.istek(gorev())
        eski = C.Onbellek.anahtar('m', 'ESKI ISTEM', payload)
        yeni = C.Onbellek.anahtar('m', C.SONUC_SYSTEM, payload)
        self.assertNotEqual(eski, yeni)

    def test_istem_sema_alanlarini_ister(self):
        for alan in ('etki_turu', 'deger', 'ci95', '"p"', 'analiz', 'hasta_grubu', 'karsilastirma', 'yon_ifadesi',
                     'olcut_en', 'regresyon_katsayisi', 'ek_istatistik'):
            self.assertIn(alan.strip('"'), C.SONUC_SYSTEM)
        self.assertNotIn('olcut_tr', C.SONUC_SYSTEM)                       # Türkçe olcut LLM yorumundan değil

    def test_surum_imzasi_moda_ve_isteme_bagli(self):
        self.assertNotEqual(C.surum_imzasi('rag'), C.surum_imzasi('ayristirici'))
        with mock.patch.object(C, 'SONUC_SYSTEM', C.SONUC_SYSTEM + 'x'):
            yeni = C.surum_imzasi('rag')
        self.assertNotEqual(yeni, C.surum_imzasi('rag'))

    def test_yarim_satir_onbellegi_bozmaz(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'o.jsonl'
            p.write_text(json.dumps({'anahtar': 'a', 'findings': []}) + '\n{"anahtar": "b", "fin', encoding='utf-8')
            o = C.Onbellek(p)
            self.assertEqual(o.get('a'), [])
            self.assertIsNone(o.get('b'))


class UyumDenetimi(unittest.TestCase):
    """Çoklu istatistikte eşleşme yalnız yakınlıkla değil ölçü / analiz / karşılaştırma / etken bölgesiyle."""

    def f(self, **kw):
        base = {'kanit_turu': 'metin', 'kanit_cumle': METIN, 'baglam': 'study_finding'}
        base.update(kw)
        return base

    def test_baska_etkenin_degeri_null(self):
        # LLM 'diabetes' için age'in değerini yazmış: değer eşit ama etken başka öğenin bölgesinde -> NULL.
        kayitlar, _ = C.birlestir(gorev(), [self.f(etken='diabetes', etki_turu='OR', deger='0.85')], SAYFA, 'M', 'D')
        llm = [k for k in kayitlar if k['kaynak'] == 'llm_uyumsuz_deger_null']
        self.assertEqual(len(llm), 1)
        self.assertEqual((llm[0]['deger'], llm[0]['p'], llm[0]['etken']), (None, None, 'diabetes'))
        yas = [k for k in kayitlar if k['deger'] == '0.85']                  # age sonucu ayrıştırıcıdan korunur
        self.assertEqual([(k['kaynak'], k['p']) for k in yas], [('ayristirici', '0.679')])

    def test_analiz_turu_uyumsuz_null(self):
        kayitlar, _ = C.birlestir(gorev(), [self.f(etken='diabetes', etki_turu='OR', deger='1.47',
                                                   analiz='univariate')], SAYFA, 'M', 'D')
        self.assertTrue(any(k['kaynak'] == 'llm_uyumsuz_deger_null' for k in kayitlar))
        self.assertFalse(any(k['kaynak'] == 'llm+ayristirici' for k in kayitlar))

    def test_etki_olcusu_uyumsuz(self):
        ok, neden = C.uyumlu({'etki_turu': 'HR'}, {'etki': 'OR', 'deger': '1.47'}, [], METIN)
        self.assertEqual((ok, neden), (False, 'etki_olcusu'))

    def test_karsilastirma_uyumsuz(self):
        ok, neden = C.uyumlu({'karsilastirma': 'placebo'}, {'etki': None, 'karsilastirma': 'Test B'}, [], '')
        self.assertEqual((ok, neden), (False, 'karsilastirma'))

    def test_tablo_analiz_grubu(self):
        f = {'kanit_turu': 'tablo', 'kanit_cumle': SATIR, 'etken': 'Age', 'etki_turu': 'OR', 'deger': '0.852',
             'analiz': 'univariate'}
        kayitlar, _ = C.birlestir(gorev(), [f], SAYFA, 'M', 'D')
        self.assertTrue(any(k['kaynak'] == 'llm_uyumsuz_deger_null' for k in kayitlar))
        tablo = sorted((k['analiz'], k['deger']) for k in kayitlar if k['deger'])
        self.assertEqual(tablo, [('multivariate', '0.852'), ('univariate', '1.254')])


class Birlestirme(unittest.TestCase):
    def test_llm_kaydi_ayristirici_degerleriyle(self):
        f = {'kanit_turu': 'metin', 'kanit_cumle': METIN, 'etken': 'diabetes', 'olcut_en': 'stroke',
             'etki_turu': 'OR', 'deger': '1.47', 'ci95': None, 'p': None, 'analiz': 'multivariate',
             'baglam': 'study_finding'}
        kayitlar, ret = C.birlestir(gorev(), [f], SAYFA, 'M-1', 'D')
        self.assertEqual(ret, [])
        dm = [k for k in kayitlar if k['deger'] == '1.47'][0]
        self.assertEqual((dm['ci95'], dm['p'], dm['analiz'], dm['kaynak']), ('1.12-1.82', '0.03', 'multivariate',
                                                                              'llm+ayristirici'))
        yas = [k for k in kayitlar if k['deger'] == '0.85' and k['kanit_turu'] == 'metin']
        self.assertEqual(len(yas), 1)
        self.assertEqual(yas[0]['p'], '0.679')

    def test_kanit_sayfada_yoksa_ret(self):
        f = {'kanit_turu': 'metin', 'kanit_cumle': 'Uydurma cümle OR 2.0.', 'deger': '2.0'}
        _, ret = C.birlestir(gorev(), [f], SAYFA, 'M-1', 'D')
        self.assertEqual(ret[0]['neden'], 'kanit_gorev_sayfasinda_yok')

    def test_tablo_llmden_bagimsiz_islenir_ve_analizler_ayri(self):
        kayitlar, _ = C.birlestir(gorev(), [], SAYFA, 'M-1', 'D')
        tablo = [k for k in kayitlar if k['kanit_turu'] == 'tablo']
        self.assertEqual(sorted((k['analiz'], k['deger']) for k in tablo),
                         [('multivariate', '0.852'), ('univariate', '1.254')])
        self.assertTrue(all(k['analiz'] in k['olcut_en_birlesik'] for k in tablo))

    def test_llm_tablo_satirini_tuketince_kopya_olmaz(self):
        f = {'kanit_turu': 'tablo', 'kanit_cumle': SATIR, 'etken': 'Age', 'olcut_en': 'ischemic events',
             'etki_turu': 'OR', 'deger': '0.852', 'analiz': 'multivariate', 'baglam': 'study_finding'}
        kayitlar = C.tekillestir(C.birlestir(gorev(), [f], SAYFA, 'M-1', 'D')[0])
        tablo = [k for k in kayitlar if k['kanit_turu'] == 'tablo']
        self.assertEqual(sorted(k['deger'] for k in tablo), ['0.852', '1.254'])

    def test_ek_istatistik_korunur(self):
        kanit = 'The AUC was 0.81 (SE 0.04, p<0.001) for ELR.'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'ELR', 'etki_turu': 'AUC', 'deger': '0.81'}
        (k,), _ = C.birlestir(gorev(kanit), [f], kanit, 'M', 'D')
        self.assertEqual((k['ek_istatistik'], k['p'], k['kaynak']), (['SE 0.04'], '<0.001', 'llm+ayristirici'))
        self.assertIn('SE 0.04', k['olcut_en_birlesik'])
        f2 = dict(f, ek_istatistik='SD 9.9')                                 # kanıtta olmayan ek istatistik alınmaz
        (k2,), _ = C.birlestir(gorev(kanit), [f2], kanit, 'M', 'D')
        self.assertEqual(k2['ek_istatistik'], ['SE 0.04'])


class Yon(unittest.TestCase):
    def test_yon_yalniz_kanittaki_ifadeden(self):
        kanit = 'Catheter ablation significantly reduced mortality (HR 0.60, 95% CI 0.42-0.86).'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'Catheter ablation', 'olcut_en': 'mortality',
             'etki_turu': 'HR', 'deger': '0.60', 'yon_ifadesi': 'significantly reduced', 'baglam': 'study_finding'}
        (k,), _ = C.birlestir(gorev(kanit), [f], kanit, 'M-1', 'D')
        self.assertEqual(k['yon'], 'olumlu')                                 # mortalite azalması: hasta yararı

    def test_desteksiz_yorum_null(self):
        kanit = 'ELR was the strongest independent predictor of stenosis (OR 2.7, p=0.002).'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'ELR', 'etki_turu': 'OR', 'deger': '2.7',
             'yon_ifadesi': 'worse outcome'}                                   # kanıtta yok -> kullanılmaz
        (k,), _ = C.birlestir(gorev(kanit), [f], kanit, 'M', 'D')
        self.assertIsNone(k['yon'])


class Tekillestirme(unittest.TestCase):
    def test_ayni_degerli_farkli_testler_korunur(self):
        a = C._kayit('M', 'D', 1, 'tablo', '|Sens|80%|80%|', etken='Test A', etki='SEN', deger='80%')
        b = C._kayit('M', 'D', 1, 'tablo', '|Sens|80%|80%|', etken='Test B', etki='SEN', deger='80%')
        c = C._kayit('M', 'D', 1, 'tablo', '|Sens|80%|80%|', etken=None, etki='SEN', deger='80%')
        self.assertEqual(len(C.tekillestir([a, b, c])), 2)

    def test_ayni_deger_farkli_sonuc_olcutu_ve_grup(self):
        kanit = 'OR was 1.2 for stroke and 1.2 for death in women.'
        a = C._kayit('M', 'D', 1, 'metin', kanit, etken='age', olcut_en='stroke', etki='OR', deger='1.2')
        b = C._kayit('M', 'D', 1, 'metin', kanit, etken='age', olcut_en='death', etki='OR', deger='1.2')
        c = C._kayit('M', 'D', 1, 'metin', kanit, etken='age', olcut_en='death', grup='women', etki='OR', deger='1.2')
        self.assertEqual(len(C.tekillestir([a, b, c])), 3)

    def test_ek_istatistik_farki_ayri_ve_kopya_birlesir(self):
        a = C._kayit('M', 'D', 1, 'metin', 'x', etken='A', etki='AUC', deger='0.8', ek=['SE 0.04'])
        b = C._kayit('M', 'D', 1, 'metin', 'x', etken='A', etki='AUC', deger='0.8', ek=['SD 0.04'])
        kopya = dict(a, kaynak='llm+ayristirici')
        sonuc = C.tekillestir([a, b, kopya])
        self.assertEqual(sorted(tuple(k['ek_istatistik']) for k in sonuc), [('SD 0.04',), ('SE 0.04',)])
        self.assertIn('llm+ayristirici', {k['kaynak'] for k in sonuc})


class Dogrulama(unittest.TestCase):
    def kayit(self, **kw):
        base = C._kayit('M-1', 'D', 4, 'metin', METIN, etken='diabetes', etki='OR', deger='1.47', ci95='1.12-1.82',
                        p='0.03')
        base['olcut'] = 'diyabet – OR'
        base.update(kw)
        return base

    def test_gecerli(self):
        self.assertEqual(C.dogrula(self.kayit(), SAYFA), [])

    def test_hatalar(self):
        self.assertIn('deger_kanitta_yok', C.dogrula(self.kayit(deger='2.5'), SAYFA))
        self.assertIn('kanit_pdf_sayfasinda_yok', C.dogrula(self.kayit(), 'başka sayfa'))
        self.assertTrue(any('ortak değer kümesinde yok' in h for h in C.dogrula(self.kayit(yon='pozitif'), SAYFA)))
        self.assertIn('makale_id_yok', C.dogrula(self.kayit(makale_id=None), SAYFA))
        self.assertIn('olcut_uzun', C.dogrula(self.kayit(olcut='x' * 501), SAYFA))
        self.assertIn('olcut_tr_yok', C.dogrula(self.kayit(olcut=None), SAYFA))
        self.assertIn('ek_istatistik_kanitta_yok', C.dogrula(self.kayit(ek_istatistik=['SE 0.99']), SAYFA))

    def test_ayri_sutunlu_ga_uclari(self):
        kanit = '|Age|1.2|0.9|1.6|0.04|'
        k = C._kayit('M', 'D', 1, 'tablo', kanit, etken='Age', etki='OR', deger='1.2', ci95='0.9-1.6', p='0.04')
        k['olcut'] = 'yaş'
        self.assertEqual(C.dogrula(k, kanit), [])


class NitelVeKaynakDestegi(unittest.TestCase):
    def test_niteliksel_deger_null_ve_dogrulamadan_gecer(self):
        kanit = 'Statin therapy reduced the risk of stroke in older adults [12].'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'Statin therapy', 'olcut_en': 'risk of stroke',
             'etki_turu': 'qualitative', 'deger': 'reduced the risk', 'yon_ifadesi': 'reduced the risk of stroke',
             'baglam': 'literature'}
        (k,), _ = C.birlestir(gorev(kanit), [f], kanit, 'M', 'D')
        self.assertEqual((k['etki_turu'], k['deger'], k['yon'], k['baglam']),
                         ('sayısal değer yok', None, 'olumlu', 'literatür'))
        k['olcut'] = 'statin tedavisi → inme riski'
        self.assertEqual(C.dogrula(k, kanit), [])
        adsiz = dict(k, etken=None, yon=None)                                 # ad yoksa niteliksel istisna yok
        self.assertIn('istatistik_ve_yon_yok', C.dogrula(adsiz, kanit))

    def test_atifli_deger_temizlenir_kanit_degismez(self):
        kanit = 'Survival ranged from 5.1% _(13)_ to 30% _(18)_ in registries.'
        k = C._kayit('M', 'D', 1, 'metin', kanit, etken='registries', olcut_en='Survival', etki='YUZDE',
                     deger='5.1% _(13)_ to 30% _(18)_')
        k['olcut'] = 'x'
        self.assertEqual((k['deger'], k['kanit_cumle']), ('5.1% to 30%', kanit))
        self.assertEqual(C.dogrula(k, kanit), [])

    def test_p_islec_farkliysa_alinmaz(self):
        kanit = 'Ablation reduced mortality (HR 0.60, P < .001).'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'Ablation', 'olcut_en': 'mortality',
             'etki_turu': 'HR', 'deger': '0.60', 'p': '.001'}
        k = [x for x in C.birlestir(gorev(kanit), [f], kanit, 'M', 'D')[0] if x['deger'] == '0.60'][0]
        self.assertEqual(k['p'], '<.001')                                     # ayrıştırıcı işleçli değeri verir
        k2 = dict(k, p='.001')
        self.assertIn('p_kanitta_yok', C.dogrula(dict(k2, olcut='x'), kanit))

    def test_analiz_ve_etiket_kaynak_destegi(self):
        kanit = 'Smoking was associated with stroke in 12% of patients.'
        f = {'kanit_turu': 'metin', 'kanit_cumle': kanit, 'etken': 'Smoking', 'olcut_en': 'stroke',
             'etki_turu': 'OR', 'deger': '12%', 'analiz': 'multivariate'}
        (k,), _ = C.birlestir(gorev(kanit), [f], kanit, 'M', 'D')
        self.assertIsNone(k['analiz'])                                        # sayfada analiz ipucu yok
        self.assertIsNone(k['etki_turu'])                                     # 'OR' etiketi kanıtta yok
        g = dict(gorev(kanit), ek_baglam=[{'sayfa': 2, 'metin': 'Multivariate logistic regression was used.'}])
        (k2,), _ = C.birlestir(g, [f], kanit, 'M', 'D')
        self.assertEqual(k2['analiz'], 'multivariate')

    def test_olcut_bileseni_yok_ceviriden_ayri(self):
        k = C._kayit('M', 'D', 1, 'metin', METIN, etki='OR', deger='1.47')
        self.assertIn('olcut_bileseni_yok', C.dogrula(k, SAYFA))
        k2 = C._kayit('M', 'D', 1, 'metin', METIN, etken='diabetes', etki='OR', deger='1.47')
        self.assertIn('olcut_tr_yok', C.dogrula(k2, SAYFA))

    def test_govde_sayfalari_gorev_olur(self):
        pages = {1: 'Background. Hypertension increases the risk of stroke and is associated with mortality.',
                 2: 'Author information and funding.', 3: 'References list.'}
        chunks = [{'page_number': n, 'chunk_index': 0, 'text': t} for n, t in pages.items()]
        gorevler, kayit = C.gorev_plani(pages, chunks, arama=lambda q, c, k: [], haric=[3])
        self.assertEqual(sorted({g['sayfa'] for g in gorevler}), [1])
        self.assertEqual(kayit['retrieval_sayfalari'], [])
        gorevler, _ = C.gorev_plani(pages, chunks, arama=lambda q, c, k: [], haric=[3], govde_sayfalari=False)
        self.assertEqual(gorevler, [])

    def test_istemde_makale_ornegi_yok(self):
        for ifade in ('ELR', 'carotid', 'Delta HS', 'Trop'):
            self.assertNotIn(ifade, C.SONUC_SYSTEM)


class Retrieval(unittest.TestCase):
    def test_eski_isabetler_yalniz_uyumlu_calistirmadan(self):
        with tempfile.TemporaryDirectory() as d:
            sorgu = C.SONUC_SORGULARI[0]
            for ad, surum in (('a', 'v1'), ('b', 'v0')):
                p = Path(d) / ad / '20260101' / 'calistirma.json'
                p.parent.mkdir(parents=True)
                p.write_text(json.dumps({'document_id': 'doc', 'processing_version': surum, 'chunk_sayisi': 10,
                                         'top_k': C.TOP_K, 'retrieval_isabetleri': [
                                             {'sorgu': sorgu, 'sayfa': 3 if surum == 'v1' else 9},
                                             {'sorgu': 'tanı sorgusu', 'sayfa': 7}]}), encoding='utf-8')
            self.assertEqual(C.eski_retrieval_isabetleri('doc', 'v1', 10, kok=d), {sorgu: [3]})
            self.assertEqual(C.eski_retrieval_isabetleri('doc', 'v1', 11, kok=d), {})   # chunk sayısı farklı
            self.assertEqual(C.eski_retrieval_isabetleri('baska', 'v1', 10, kok=d), {})

    def test_gorev_plani_hazir_isabet_ve_ek_baglam(self):
        pages = {1: 'Methods. Multivariate logistic regression was used.', 2: SAYFA, 3: 'References ...',
                 6: 'Discussion text.'}
        chunks = [{'page_number': p, 'chunk_index': 0, 'text': t} for p, t in pages.items()]
        sorgular = []

        def arama(sorgu, items, k):
            sorgular.append(sorgu)
            return [c for c in items if 'regression' in c['text'].lower()][:k]

        hazir = {C.SONUC_SORGULARI[0]: [6]}
        gorevler, kayit = C.gorev_plani(pages, chunks, arama=arama, haric=[3], hazir_isabetler=hazir)
        self.assertEqual(sorted({g['sayfa'] for g in gorevler}), [1, 2, 6])
        self.assertEqual(kayit['yeniden_kullanilan_sorgu'], [C.SONUC_SORGULARI[0]])
        self.assertNotIn(C.SONUC_SORGULARI[0], sorgular)                     # yeniden hesaplanmaz
        g2 = [g for g in gorevler if g['sayfa'] == 2][0]
        self.assertTrue(all(e['sayfa'] != 2 for e in g2['ek_baglam']))
        self.assertIn('Methods', g2['ek_baglam'][0]['metin'])


def onayla(client, model, system, payload):
    """Sahte doğrulayıcı: her kaydı klinik sonuç ve doğru kabul eder."""
    return [{'id': r['id'], 'karar': 'dogru', 'sonuc_niteligi': 'klinik_sonuc', 'hatali_alanlar': []}
            for r in payload['records']]


class Calistirma(unittest.TestCase):
    def belge(self):
        return {'document_id': 'd' * 64, 'pdf': 'x.pdf', 'makale_id': 'M-1', 'pages': {4: SAYFA, 5: METIN}}

    def planla(self, b):
        return [gorev(SAYFA, 4), gorev(METIN, 5)], {'sayfalar': [4, 5]}

    def kw(self, d, **ek):
        base = dict(cikti_kok=d, paralel=3, planla=self.planla, ceviri_cagir=ceviri, dogrulayici_cagir=onayla,
                    tamamlama=False)
        base.update(ek)
        return base

    def test_paralel_devam_ve_yeniden_islememe(self):
        cagrilar, kilit = [], threading.Lock()
        hata = {'ilk': True}

        def cagir(client, model, system, payload, sayfa):
            with kilit:
                cagrilar.append(sayfa)
                if sayfa == 5 and hata['ilk']:
                    hata['ilk'] = False
                    raise TimeoutError('geçici')
            return []

        with tempfile.TemporaryDirectory() as d:
            kw = self.kw(d, cagir=cagir)
            m1 = C.belge_isle(self.belge(), None, 'm', **kw)
            self.assertEqual((m1['durum'], m1['tamamlanan'], m1['api_cagrisi']), ('yarim', 1, 2))
            m2 = C.belge_isle(self.belge(), None, 'm', **kw)
            self.assertEqual((m2['durum'], m2['api_cagrisi']), ('tamam', 1))   # yalnız başarısız görev
            self.assertGreater(m2['ceviri_cagrisi'], 0)
            self.assertGreater(m2['dogrulayici_cagrisi'], 0)
            self.assertEqual(sorted(cagrilar), [4, 5, 5])
            m3 = C.belge_isle(self.belge(), None, 'm', **kw)
            self.assertTrue(m3['atlandi'])
            self.assertEqual(len(cagrilar), 3)
            klasor = Path(d) / 'rag' / ('d' * 64)
            kayitlar = json.loads((klasor / 'kayitlar.json').read_text(encoding='utf-8'))
            self.assertTrue(kayitlar)
            self.assertTrue(all(k['olcut'] and k['dogrulama']['kabul'] for k in kayitlar))
            self.assertEqual(m2['dogrulama']['otomatik_kabul'], len(kayitlar))
            self.assertTrue(all(not C.dogrula(k, self.belge()['pages'][k['sayfa']]) for k in kayitlar))
            with mock.patch.object(C, 'SONUC_SYSTEM', C.SONUC_SYSTEM + '\nYeni kural.'):
                m4 = C.belge_isle(self.belge(), None, 'm', **kw)
            self.assertEqual((m4['api_cagrisi'], m4['dogrulayici_cagrisi']), (2, 0))   # doğrulayıcı önbellekten

    def test_manifest_sozluk_kaynaklari_ve_degisince_yeniden_isleme(self):
        with tempfile.TemporaryDirectory() as d:
            s1, s2 = Path(d) / 'ceviri.json', Path(d) / 'baglanti.json'
            s1.write_text('{"a": 1}', encoding='utf-8')
            s2.write_text('{"b": 2}', encoding='utf-8')
            self.assertIsNone(C.sozluk_kaynagi(Path(d) / 'yok.json'))
            sozlukler = {'ceviri': C.sozluk_kaynagi(s1), 'baglanti': C.sozluk_kaynagi(s2)}
            self.assertEqual(sozlukler['baglanti'], {'yol': s2.as_posix(),
                                                     'sha256': C.hashlib.sha256(b'{"b": 2}').hexdigest()})
            kw = self.kw(d, cagir=lambda *a: [])
            m1 = C.belge_isle(self.belge(), None, 'm', sozlukler=sozlukler, **kw)
            self.assertEqual(m1['durum'], 'tamam')
            yazili = json.loads((Path(d) / 'rag' / ('d' * 64) / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(yazili['sozlukler'], sozlukler)
            self.assertTrue(C.belge_isle(self.belge(), None, 'm', sozlukler=sozlukler, **kw).get('atlandi'))
            s2.write_text('{"b": 3}', encoding='utf-8')                       # bağlantı sözlüğü içeriği değişti
            yeni = {**sozlukler, 'baglanti': C.sozluk_kaynagi(s2)}
            m3 = C.belge_isle(self.belge(), None, 'm', sozlukler=yeni, **kw)
            self.assertFalse(m3.get('atlandi'))
            self.assertEqual(m3['sozlukler']['baglanti']['sha256'], C.hashlib.sha256(b'{"b": 3}').hexdigest())

    def test_main_manifeste_sozluk_yollarini_yazar(self):
        with tempfile.TemporaryDirectory() as d:
            s = Path(d) / 'sozluk.json'
            s.write_text('{"tablolar": {}}', encoding='utf-8')
            yakalanan = {}

            def sahte_isle(belge, client, model, **kw):
                yakalanan.update(kw)
                return {'durum': 'tamam'}

            with mock.patch.object(C, 'belge_isle', side_effect=sahte_isle), \
                    mock.patch.object(C, 'belge_yukle', return_value={}), \
                    mock.patch.object(C, 'belge_kimligi', return_value='e' * 64), \
                    mock.patch('src.normal_sozluk.kayit_oku', return_value=None), \
                    mock.patch('builtins.print'):
                C.main(['--pdf', str(Path(d) / 'x.pdf'), '--cikti', d, '--model', 'm', '--sozluk', str(s),
                        '--baglanti-sozlugu', str(s), '--sozluk-kayit', str(Path(d) / 'yok.json'),
                        '--makale-eslesme', str(Path(d) / 'yok.json')])
            beklenen = {'yol': s.as_posix(), 'sha256': C.hashlib.sha256(s.read_bytes()).hexdigest()}
            self.assertEqual(yakalanan['sozlukler'], {'ceviri': beklenen, 'baglanti': beklenen})

    def test_yalniz_onbellek_ve_butce(self):
        cagrilar = []

        def cagir(*a):
            cagrilar.append(a[-1])
            return []

        with tempfile.TemporaryDirectory() as d:
            m = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=cagir, yalniz_onbellek=True))
            self.assertEqual((m['durum'], m['api_cagrisi'], cagrilar), ('yarim', 0, []))
            m = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=cagir, butce=C.Butce(1)))
            self.assertEqual((m['durum'], m['api_cagrisi']), ('yarim', 1))

    def test_butce_bitince_dogrulama_ve_ceviri_bekler(self):
        with tempfile.TemporaryDirectory() as d:
            m = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=lambda *a: [], butce=C.Butce(2)))
            # Bütçe çıkarımda bitti: çeviri yapılamaz, kayıtlar doğrulayıcıya gitmeden bekler (aktarılmaz).
            self.assertEqual(m['durum'], 'ceviri_bekliyor')
            self.assertEqual((m['ceviri_cagrisi'], m['dogrulayici_cagrisi'], m['kayit']), (0, 0, 0))
            m = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=lambda *a: [], butce=C.Butce(20)))
            self.assertEqual((m['durum'], m['api_cagrisi']), ('tamam', 0))      # çıkarım önbellekten
            self.assertGreater(m['kayit'], 0)

    def test_dogrulayici_kararlari(self):
        """dogru -> kabul; yanlis -> ret; kismen -> tek revizyon + yeniden doğrulama."""
        def karar(client, model, system, payload):
            from src import sonuc_dogrulayici as D
            out = []
            for r in payload['records']:
                if system == D.REVIZYON_SYSTEM:
                    out.append({'id': r['id'], 'etken': r.get('etken'), 'olcut_en': 'ischemic events',
                                'deger': r.get('deger'), 'p': r.get('p'), 'ci95': r.get('ci95'),
                                'etki_turu': 'OR', 'analiz': r.get('analiz'), 'baglam': 'study_finding'})
                elif r.get('etken') == 'diabetes':
                    out.append({'id': r['id'], 'karar': 'yanlis', 'sonuc_niteligi': 'klinik_sonuc'})
                elif r.get('kanit_turu') == 'tablo' and r.get('olcut_en') != 'ischemic events':
                    out.append({'id': r['id'], 'karar': 'kismen', 'sonuc_niteligi': 'klinik_sonuc',
                                'hatali_alanlar': ['olcut_en']})
                else:
                    out.append({'id': r['id'], 'karar': 'dogru', 'sonuc_niteligi': 'klinik_sonuc'})
            return out

        def llm(client, model, system, payload, sayfa):
            if sayfa != 5:
                return []
            return [{'kanit_turu': 'metin', 'kanit_cumle': METIN, 'etken': e, 'olcut_en': 'stroke', 'etki_turu': 'OR',
                     'deger': v, 'baglam': 'study_finding'} for e, v in (('diabetes', '1.47'), ('age', '0.85'))]

        with tempfile.TemporaryDirectory() as d:
            m = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=llm, dogrulayici_cagir=karar))
            dg = m['dogrulama']
            self.assertGreater(dg['reddedilen'], 0)
            self.assertGreater(dg['revizyonla_kurtarilan'], 0)
            kayitlar = json.loads((Path(d) / 'rag' / ('d' * 64) / 'kayitlar.json').read_text(encoding='utf-8'))
            self.assertFalse(any(k['etken'] == 'diabetes' for k in kayitlar))
            kurtarilan = [k for k in kayitlar if k['dogrulama']['tur'] == 'revizyonla_kurtarildi']
            self.assertTrue(all(k['olcut_en'] == 'ischemic events' and '+revizyon' in k['kaynak'] for k in kurtarilan))
            n = m['dogrulayici_cagrisi']
            m2 = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=llm, dogrulayici_cagir=karar))
            self.assertTrue(m2['atlandi'])
            (Path(d) / 'rag' / ('d' * 64) / 'manifest.json').unlink()
            m3 = C.belge_isle(self.belge(), None, 'm', **self.kw(d, cagir=llm, dogrulayici_cagir=karar))
            self.assertEqual((m3['dogrulayici_cagrisi'], m3['kayit']), (0, m['kayit']))   # aday önbelleği
            self.assertGreater(n, 0)

    def test_tamamlama_turu_kapsanmayan_cumleler(self):
        sayfa = ('Statin therapy significantly reduced mortality in older adults. '
                 'Hypertension was associated with higher stroke risk in the cohort.')
        gonderilen = []

        def cagir(client, model, system, payload, n):
            gonderilen.append(payload['page_excerpt'])
            if len(gonderilen) == 1:                                   # ana görev yalnız ilk cümleyi çıkarır
                return [{'kanit_turu': 'metin', 'kanit_cumle': 'Statin therapy significantly reduced mortality in older '
                         'adults.', 'etken': 'Statin therapy', 'olcut_en': 'mortality', 'etki_turu': 'qualitative',
                         'yon_ifadesi': 'significantly reduced mortality', 'baglam': 'study_finding'}]
            return [{'kanit_turu': 'metin', 'kanit_cumle': 'Hypertension was associated with higher stroke risk in the '
                     'cohort.', 'etken': 'Hypertension', 'olcut_en': 'stroke risk', 'etki_turu': 'qualitative',
                     'yon_ifadesi': 'associated with higher stroke risk', 'baglam': 'study_finding'}]

        belge = {'document_id': 'e' * 64, 'pdf': 'y.pdf', 'makale_id': 'M', 'pages': {1: sayfa}}
        with tempfile.TemporaryDirectory() as d:
            m = C.belge_isle(belge, None, 'm', cikti_kok=d, planla=lambda b: ([gorev(sayfa, 1)], {}), cagir=cagir,
                             ceviri_cagir=ceviri, dogrulayici_cagir=onayla)
            self.assertEqual((m['tamamlama_gorevi'], m['api_cagrisi']), (1, 2))
            self.assertEqual(gonderilen[1], 'Hypertension was associated with higher stroke risk in the cohort.')
            self.assertEqual(m['kayit'], 2)

    def test_parser_only_ayri_klasor_ve_llm_yok(self):
        with tempfile.TemporaryDirectory() as d:
            m = C.belge_isle(self.belge(), None, 'm', cikti_kok=d, mod='ayristirici', planla=self.planla,
                             cagir=mock.Mock(side_effect=AssertionError('API')))
            self.assertEqual((m['durum'], m['api_cagrisi'], m['mod']), ('tamam', 0, 'ayristirici'))
            self.assertTrue((Path(d) / 'ayristirici' / ('d' * 64) / 'kayitlar.json').exists())
            self.assertFalse((Path(d) / 'rag').exists())
            self.assertEqual(set(m['kaynak_dagilimi']) >= {'ayristirici'}, True)


class Tahmin(unittest.TestCase):
    def test_tahmin_api_cagirmaz_ve_onbellegi_sayar(self):
        from src import sonuc_tahmin as T
        belge = {'document_id': 'e' * 64, 'pdf': 'x.pdf', 'makale_id': 'M', 'pages': {4: SAYFA, 5: METIN},
                 'chunks': [], 'doc': {}}
        plan = ([gorev(SAYFA, 4), gorev(METIN, 5)], {'sayfalar': [4, 5], 'yeniden_kullanilan_sorgu': ['q1', 'q2'],
                                                      'hesaplanan_sorgu': ['q3']})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, 'belge_plani', return_value=plan):
            r = T.tahmin_et(['x.pdf'], {}, 'm', cikti_kok=d, belge_yukleyici=lambda p: belge,
                            fiyat_girdi=1.0, fiyat_cikti=2.0)
            self.assertEqual((r['cikarim']['gorev'], r['cikarim']['api_cagrisi']), (2, 2))
            self.assertEqual(r['belgeler'][0]['retrieval_yeniden_kullanilan_sorgu'], 2)
            self.assertGreater(r['toplam']['girdi_token'], 0)
            self.assertIsNotNone(r['toplam']['maliyet_usd_aralik'][0])
            o = C.Onbellek(Path(d) / 'rag' / belge['document_id'] / 'llm_onbellek.jsonl')
            s, p = C.istek(plan[0][0])
            o.put(C.Onbellek.anahtar('m', s, p), [])
            r2 = T.tahmin_et(['x.pdf'], {}, 'm', cikti_kok=d, belge_yukleyici=lambda p: belge)
            self.assertEqual((r2['cikarim']['api_cagrisi'], r2['belgeler'][0]['onbellekte_hazir']), (1, 1))
            self.assertIsNone(r2['toplam']['maliyet_usd_aralik'][0])           # fiyat verilmezse uydurulmaz


class Olceklenebilirlik(unittest.TestCase):
    DOSYALAR = ('src/sonuc_cikarim.py', 'src/sonuc_istatistik.py', 'src/sonuc_aktarim.py', 'src/sonuc_olcut_tr.py',
                'src/sonuc_baglanti.py', 'src/sonuc_tahmin.py', 'src/sonuc_dogrulayici.py')

    def test_makaleye_ozel_kural_yok(self):
        for dosya in self.DOSYALAR:
            metin = Path(dosya).read_text(encoding='utf-8')
            for desen in (r'JCPSP|EMHJ|JAMA-20|JCM-20|TK-20\d\d|cardiovascular3\d|Atrial Fibrillation\.pdf',
                          r'\b[0-9a-f]{64}\b', r'makale_id\s*==\s*[\'"]'):
                self.assertIsNone(re.search(desen, metin), f'{dosya}: {desen}')


if __name__ == '__main__':
    unittest.main()
