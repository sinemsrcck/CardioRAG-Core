"""src/tablo_yapisi.py + sonuc_cikarim tablo modu: yapısal tablo modeli (çok parçalı tablo, bölüm / devam satırı, dipnot,
çok düzeyli başlık), hücre çapası (aynı değer birden çok hücrede), satır / sütun / başlık / grup / ölçü / istatistik
denetimi, sınıf koruması (grup karşılaştırması klinik sonlanım değildir), hücre muhasebesi, hücre çapalı uzlaştırma ve
yalnız önbellek tablo modu. Yalnız sentetik Markdown; API ve veritabanı yok."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import sonuc_cikarim as C
from src import tablo_yapisi as Y

GRUP = """Table 1: Baseline characteristics of the study population

|**Variable**|**Cases (n=40)**|**Controls (n=60)**|**p value**|
|---|---|---|---|
|**Demographics**||||
|Age (years)|61±9|55±10|0.004|
|Male sex n (%)|25 (62.5)|30 (50.0)|0.21|
|Glucose (mg/dL)|120±30|110±25|0.08<br>a|
|(fasting)||||
|Smoking n (%)|20 (50.0)|30 (50.0)|0.99|

a Student t test.
"""
ETKI = """Table 2: Logistic regression for the outcome

|**Variable**|**Univariate analysis**<br>**Odds ratio (95% CI)**|**p value**|**Multivariate analysis**<br>**Odds ratio (95% CI)**|**p value**|
|---|---|---|---|---|
|Age|1.20 (1.05-1.37)|0.002|1.10 (0.95-1.27)|0.20|
|Diabetes|2.50 (1.40-4.46)|0.001|2.50 (1.30-4.81)|0.006|
"""
DEVAM1 = """Table 3: Laboratory values

|**Parameter**|**Group A (n=30)**|**Group B (n=30)**|**p value**|
|---|---|---|---|
|Hemoglobin (g/dL)|13.1±1.2|12.8±1.4|0.37|
"""
DEVAM2 = """|**Parameter**|**Group A (n=30)**|**Group B (n=30)**|**p value**|
|---|---|---|---|
|Creatinine (mg/dL)|1.0±0.2|1.1±0.3|0.12|
"""
KARMASIK = """Table 4: Outcomes by arm

|**Outcome**|**Arm A**||**Arm B**||
|---|---|---|---|---|
|**Measure**|**n**|**%**|**n**|**%**|
|Death|5|10|8|16|
|Stroke|2|4|3|6|
"""
SAYFALAR = {1: GRUP, 2: ETKI, 3: DEVAM1, 4: DEVAM2, 5: KARMASIK}
SATIR_YAS = '|Age (years)|61±9|55±10|0.004|'
SATIR_DM = '|Diabetes|2.50 (1.40-4.46)|0.001|2.50 (1.30-4.81)|0.006|'
SATIR_AGE = '|Age|1.20 (1.05-1.37)|0.002|1.10 (0.95-1.27)|0.20|'


def envanter():
    return Y.tablo_envanteri(SAYFALAR)


def tablo(env, tid):
    return next(t for t in env if t['tablo_id'] == tid)


def kayit(kanit, **ek):
    k = {'kanit_turu': 'tablo', 'kanit_cumle': kanit, 'sayfa': 1, 'etken': None, 'olcut_en': None, 'olcu': None,
         'hasta_grubu': None, 'karsilastirma': None, 'analiz': None, 'etki_kodu': None, 'deger': None, 'ci95': None,
         'p': None, 'yon': None}
    k.update(ek)
    return k


class Envanter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = envanter()

    def test_algilanan_her_tablo_envanterde(self):
        self.assertEqual([t['tablo_id'] for t in self.env], ['T1', 'T2', 'T3', 'T4'])

    def test_devam_sayfasi_tek_mantiksal_tablo(self):
        t = tablo(self.env, 'T3')
        self.assertEqual((t['sayfalar'], len(t['segmentler'])), ([3, 4], 2))
        self.assertEqual({a['olcut_en'] for a in t['adaylar']}, {'Hemoglobin (g/dL)', 'Creatinine (mg/dL)'})

    def test_bolum_satiri_parantez_devami_ve_dipnot(self):
        t = tablo(self.env, 'T1')
        satirlar = {r['etiket']: r for s in t['segmentler'] for r in s['satirlar'] if r['tur'] == 'veri'}
        self.assertEqual(satirlar['Age (years)']['bolum'], 'Demographics')
        devam = [r for s in t['segmentler'] for r in s['satirlar'] if r['tur'] == 'etiket_devami']
        self.assertEqual([(r['etiket'], r['devam']) for r in devam], [('Glucose (mg/dL)', 'parantez_etiket')])
        self.assertEqual(satirlar['Smoking n (%)']['bolum'], 'Demographics')   # parantez satırı bölüm açmaz
        self.assertEqual(t['dipnotlar']['isaretler'], {'a': 'Student t test.'})
        isaretli = [h for h in t['hucreler'] if h['isaretler']]            # işaret değer parçasına bağlanır
        self.assertEqual([(h['satir_etiketi'], h['metin'], h['isaretler'], h['rol']) for h in isaretli],
                         [('Glucose (mg/dL)', '0.08', ['a'], 'p')])

    def test_grup_tablosu_sonlanim_degil(self):
        t = tablo(self.env, 'T1')
        self.assertEqual(t['tur'], 'grup_karsilastirmasi')
        self.assertTrue(t['adaylar'])
        for a in t['adaylar']:
            self.assertIn(a['bilgi_sinifi'], Y.SONLANIM_DISI)
            self.assertIn(a['etki'], (None, 'YUZDE', 'DIGER'))        # etki ölçüsü (OR / HR …) yok
            self.assertEqual(a['capa']['durum'], 'tekil')
        etki = {a['olcut_en']: (a['etki'], a.get('olcu')) for a in t['adaylar']}
        self.assertEqual(etki['Male sex n (%)'], ('YUZDE', 'n (%)'))   # satır etiketinde açık
        self.assertEqual(etki['Age (years)'], (None, None))             # kaynakta istatistik türü bildirilmemiş
        yas = [a for a in t['adaylar'] if a['olcut_en'] == 'Age (years)']
        self.assertEqual({(a['deger'], a['hasta_grubu'], a['p']) for a in yas},
                         {('61±9', 'Cases', '0.004'), ('55±10', 'Controls', '0.004')})
        self.assertTrue(all(a['degisken_turu'] == 'demografik' for a in yas))
        lab = tablo(self.env, 'T3')['adaylar']
        self.assertTrue(all(a['degisken_turu'] == 'laboratuvar' for a in lab))

    def test_etki_tablosu_analiz_sutunlari(self):
        t = tablo(self.env, 'T2')
        dm = {(a['analiz'], a['deger'], a['p']) for a in t['adaylar'] if a['etken'] == 'Diabetes'}
        self.assertEqual(dm, {('univariate', '2.50', '0.001'), ('multivariate', '2.50', '0.006')})
        self.assertTrue(all(a['bilgi_sinifi'] == 'iliski_etki' and a['etki'] == 'OR' for a in t['adaylar']))

    def test_belirsiz_cok_duzeyli_baslik_zorla_aday_uretmez(self):
        t = tablo(self.env, 'T4')
        self.assertNotEqual(t['yapi'], 'pilot')
        self.assertEqual(t['adaylar'], [])
        self.assertTrue(t['hucreler'])                    # hücreler muhasebede yine sayılır

    def test_sayilar_aralik_tiresi_eksi_degil(self):
        self.assertEqual([float(x) for x in Y.sayilar('0.892-1.372')], [0.892, 1.372])
        self.assertEqual([float(x) for x in Y.sayilar('-0.5 (-1.2 to 0.3)')], [-0.5, -1.2, 0.3])


class Capa(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = envanter()

    def test_ayni_deger_iki_hucrede_ipucusuz_belirsiz(self):
        c = Y.capala(self.env, SATIR_DM, '2.50')
        self.assertEqual(c['durum'], 'belirsiz')
        self.assertEqual(len(c['deger_adaylari']), 2)

    def test_analiz_ipucu_hucreyi_ayirir(self):
        c = Y.capala(self.env, SATIR_DM, '2.50', p='0.006', ipucu='multivariate OR Diabetes')
        self.assertEqual(c['durum'], 'tekil')
        self.assertIn('Multivariate', c['deger']['sutun'])
        self.assertEqual(c['p']['metin'], '0.006')

    def test_satir_modelde_yok(self):
        ihlal, _ = Y.tablo_denetimi(kayit('|Weight|70|72|0.5|', deger='70'), self.env)
        self.assertEqual(ihlal, ['tablo:satir_modelde_yok'])

    def test_metin_kaydi_denetlenmez(self):
        self.assertEqual(Y.tablo_denetimi({'kanit_turu': 'metin', 'kanit_cumle': 'x'}, self.env), ([], None))


class Denetim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = envanter()

    def ihlal(self, k):
        return Y.tablo_denetimi(k, self.env)[0]

    def test_dogru_etki_kaydi_gecer(self):
        k = kayit(SATIR_DM, etken='Diabetes', olcut_en='outcome', analiz='multivariate', etki_kodu='OR',
                  deger='2.50', ci95='1.30-4.81', p='0.006')
        self.assertEqual(self.ihlal(k), [])

    def test_ayni_deger_belirsiz_kayit(self):
        k = kayit(SATIR_DM, etken='Diabetes', olcut_en='outcome', etki_kodu='OR', deger='2.50')
        self.assertIn('tablo:deger_hucresi_belirsiz', self.ihlal(k))

    def test_p_baska_analizde(self):
        k = kayit(SATIR_DM, etken='Diabetes', olcut_en='outcome', analiz='multivariate', etki_kodu='OR',
                  deger='2.50', ci95='1.30-4.81', p='0.001')
        self.assertIn('tablo:p_baska_analizde', self.ihlal(k))

    def test_deger_p_sutununda(self):
        k = kayit(SATIR_AGE, etken='Age', olcut_en='outcome', etki_kodu='OR', deger='0.002')
        self.assertIn('tablo:deger_p_sutununda', self.ihlal(k))

    def test_etki_sutun_celiskisi(self):
        k = kayit(SATIR_AGE, etken='Age', olcut_en='outcome', analiz='univariate', etki_kodu='HR', deger='1.20',
                  p='0.002')
        self.assertIn('tablo:etki_sutun_celiskisi', self.ihlal(k))

    def test_istatistik_ga_disinda(self):
        k = kayit(SATIR_AGE, etken='Age', olcut_en='outcome', analiz='univariate', etki_kodu='OR', deger='1.20',
                  ci95='1.30-1.37', p='0.002')
        self.assertTrue(any(i.startswith('istatistik:') for i in self.ihlal(k)))

    def test_satir_etiketi_kayitta_yok(self):
        k = kayit(SATIR_AGE, etken='Weight', olcut_en='outcome', analiz='univariate', etki_kodu='OR', deger='1.20',
                  p='0.002')
        self.assertIn('tablo:satir_etiketi_kayitta_yok', self.ihlal(k))

    def test_grup_kaydi_gecer_ve_grup_denetimi(self):
        dogru = kayit(SATIR_YAS, olcut_en='Age (years)', hasta_grubu='Cases', karsilastirma='Controls',
                      deger='61±9', p='0.004')
        self.assertEqual(self.ihlal(dogru), [])
        yanlis = dict(dogru, hasta_grubu='Controls', karsilastirma='Cases')
        self.assertTrue({'tablo:grup_sutunu_kayitta_yok', 'tablo:hasta_grubu_baska_sutunda'} & set(self.ihlal(yanlis)))
        eksik = dict(dogru, hasta_grubu=None, karsilastirma=None)
        self.assertIn('tablo:grup_sutunu_kayitta_yok', self.ihlal(eksik))

    def test_grup_hucresi_sonlanim_veya_etkinlik_olarak_yazilamaz(self):
        temel = dict(olcut_en='Age (years)', hasta_grubu='Cases', deger='61±9', p='0.004')
        self.assertIn('sinif:grup_hucresinde_etki_olcusu', self.ihlal(kayit(SATIR_YAS, etki_kodu='OR', **temel)))
        self.assertIn('sinif:grup_hucresinde_sonlanim_yonu', self.ihlal(kayit(SATIR_YAS, yon='olumlu', **temel)))
        iliski = kayit(SATIR_YAS, **dict(temel, etken='Age (years)', olcut_en='mortality'))
        self.assertIn('sinif:grup_hucresi_sonlanim_iliskisi', self.ihlal(iliski))
        self.assertEqual(self.ihlal(kayit(SATIR_YAS, yon='nötr / anlamsız', **temel)), [])


class Muhasebe(unittest.TestCase):
    def test_islenme_ve_kapsam_ayri_en_iyi_durum(self):
        env = envanter()
        dogru = kayit(SATIR_YAS, olcut_en='Age (years)', hasta_grubu='Cases', deger='61±9', p='0.004')
        ayni = dict(dogru)
        hucreler, ozet = Y.hucre_muhasebesi(env, [(ayni, 'ret'), (dogru, 'kabul')])
        h = next(x for x in hucreler if x['tablo_id'] == 'T1' and x['durum'] == 'kabul')
        self.assertEqual(h['bilgi_sinifi'], 'grup_karsilastirmasi')
        islenme = {x['tablo_id']: x['islenme'] for x in hucreler}
        self.assertEqual(islenme['T1'], 'yalniz_yapisal')
        self.assertEqual(islenme['T4'], 'yalniz_yapisal' if tablo(env, 'T4')['yapi'] != 'belirsiz' else 'islenmedi')
        self.assertEqual(ozet['kapsam']['kabul'], 2)                     # değer + p hücresi
        self.assertEqual(ozet['hucre_parcasi'], sum(ozet['kapsam'].values()))
        t4 = tablo(env, 'T4')
        satirlar = {(h['anahtar'][0], h['anahtar'][1]) for h in t4['hucreler']}
        hucreler2, _ = Y.hucre_muhasebesi(env, [], bekleyen_satirlar=satirlar)
        self.assertTrue(all(x['islenme'] in ('yapisal_llm_bekliyor', 'bekleyen_gorev')
                            and x['durum'] == 'bekleyen_gorev' for x in hucreler2 if x['tablo_id'] == 'T4'))

    def test_kayit_durumu(self):
        self.assertEqual(C.kayit_durumu({'neden': 'dogrulama_yaniti_yok'}), 'bekleyen')
        self.assertEqual(C.kayit_durumu({'neden': 'guvenlik:olcut_tr_yok'}), 'bekleyen')
        self.assertEqual(C.kayit_durumu({'neden': 'tablo_denetimi:tablo:deger_hucresi_belirsiz'}), 'belirsiz')
        self.assertEqual(C.kayit_durumu({'neden': 'tablo_denetimi:tablo:p_baska_analizde'}), 'ret')
        self.assertEqual(Y.DURUMLAR.index('kabul'), 0)


class Uzlastirma(unittest.TestCase):
    def test_llm_kapsadigi_hucrede_yapisal_aday_yedek_ihlalli_llm_ret(self):
        env = envanter()
        llm = C._kayit('M', 'd', 1, 'tablo', SATIR_YAS, olcut_en='Age (years)', grup='Cases',
                       karsilastirma='Controls', deger='61±9', p='0.004', kaynak='llm')
        yanlis = C._kayit('M', 'd', 2, 'tablo', SATIR_DM, etken='Diabetes', olcut_en='outcome', etki='OR',
                          deger='2.50', kaynak='llm')
        metin = C._kayit('M', 'd', 1, 'metin', 'Age was higher in cases.', kaynak='llm')
        secilen, ret, yedekler, ozet = C.tablo_uzlastir([llm, yanlis, metin], env, 'M', 'd')
        self.assertIn(metin, secilen)
        self.assertIn(llm, secilen)
        self.assertEqual([r['kayit'] for r in ret if r['kayit']['kaynak'] == 'llm'], [yanlis])
        self.assertTrue(ret[0]['neden'].startswith('tablo_denetimi:'))
        yedek = [y for y in yedekler if y['deger'] == '61±9']
        self.assertEqual(len(yedek), 1)
        self.assertEqual(yedek[0]['kaynak'], 'yapisal')
        self.assertFalse(any(k.get('kaynak') == 'yapisal' and k['deger'] == '61±9' for k in secilen))
        # Kapsanmayan hücreler yapısal adaydan; hiçbir hücre iki kez seçilmez.
        hucre = [C._hucre_kimligi(k) for k in secilen if k.get('kanit_turu') == 'tablo']
        self.assertEqual(len(hucre), len(set(hucre)))
        self.assertEqual(ozet['yapisal_aday_eklenen'] + ozet['yapisal_aday_yedek'] + ozet['yapisal_aday_ret'],
                         sum(len(t['adaylar']) for t in env))
        self.assertTrue(all('_capa' not in C._json_kaydi(k) for k in secilen))


class Planlama(unittest.TestCase):
    def test_tanimlayici_tablo_sayfasi_gorev_olur(self):
        tanim = 'Table 1: Characteristics\n\n|Variable|Group A|Group B|\n|---|---|---|\n|Age|60|58|\n'
        pages = {1: 'Introduction text without any table.', 2: tanim}
        bos = lambda sorgu, items, k: []
        g0, _ = C.gorev_plani(pages, [], arama=bos, govde_sayfalari=False)
        g1, kayit1 = C.gorev_plani(pages, [], arama=bos, govde_sayfalari=False, tum_tablo_sayfalari=True)
        self.assertNotIn(2, {g['sayfa'] for g in g0})
        self.assertIn(2, {g['sayfa'] for g in g1})
        self.assertEqual(kayit1['tablo_sayfalari'], [2])

    def test_tablo_gorevi_yalniz_sayfaya_sigmayan_tablo_icin(self):
        env = envanter()
        gorevler = [{'sayfa': s, 'page_excerpt': m, 'ek_baglam': []} for s, m in SAYFALAR.items()]
        tg = C.tablo_gorevleri(env, gorevler, SAYFALAR, [], arama=lambda *a: [])
        self.assertEqual([(g['tablo_id'], g['sayfalar']) for g in tg], [('T3', [3, 4])])
        self.assertIn('Hemoglobin', tg[0]['page_excerpt'])
        self.assertIn('Creatinine', tg[0]['page_excerpt'])

    def test_tablo_modu_kapaliyken_imza_degismez(self):
        self.assertEqual(C.surum_imzasi('rag'), C.surum_imzasi('rag', False))
        self.assertNotEqual(C.surum_imzasi('rag'), C.surum_imzasi('rag', True))


class YalnizOnbellekTabloModu(unittest.TestCase):
    def test_api_yok_bekleyenler_ve_muhasebe_yazilir(self):
        belge = {'document_id': 'f' * 64, 'pdf': 't.pdf', 'makale_id': 'M-T', 'pages': dict(SAYFALAR)}
        gorevler = [{'sayfa': s, 'page_excerpt': m, 'ek_baglam': []} for s, m in SAYFALAR.items()]
        api = mock.Mock(side_effect=AssertionError('API çağrısı yapılmamalı'))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(C, '_varsayilan_arama', lambda sorgu, items, k: []):
            m = C.belge_isle(belge, None, 'm', cikti_kok=d, planla=lambda b: (gorevler, {'sayfalar': sorted(SAYFALAR)}),
                             cagir=api, ceviri_cagir=api, dogrulayici_cagir=api, yalniz_onbellek=True,
                             tablo_modu=True)
            api.assert_not_called()
            self.assertEqual(m['api_cagrisi'], 0)
            self.assertEqual(m['durum'], 'cikarim_bekliyor')
            klasor = Path(d) / 'rag' / belge['document_id']
            istek = json.loads((klasor / 'bekleyen_istekler.json').read_text(encoding='utf-8'))
            muhasebe = json.loads((klasor / 'tablo_muhasebesi.json').read_text(encoding='utf-8'))
            self.assertTrue((klasor / 'tablo_envanteri.json').exists())
            self.assertGreaterEqual(len(istek['cikarim']), len(gorevler))      # sayfa + tablo görevleri bekliyor
            self.assertTrue(any(g.get('tur') == 'tablo' for g in istek['cikarim']))
            self.assertEqual(muhasebe['ozet']['kapsam'].get('kabul', 0), 0)   # API yoksa kabul yok
            self.assertIn('tablo', m)
            kayitlar = json.loads((klasor / 'kayitlar.json').read_text(encoding='utf-8')) \
                if (klasor / 'kayitlar.json').exists() else []
            self.assertEqual(kayitlar, [])


ORTALAMA = """Table 5: Clinical characteristics

|**Characteristic**|**Survivors (n=50)**|**Non-survivors (n=20)**|**p value**|
|---|---|---|---|
|Age (years)|58±11|67±9|0.002|
|Diabetes|12 (24.0)|9 (45.0)|0.08|
|Heart rate (bpm)|80 (70-92)|95 (84-110)|0.01|

Values are mean ± SD or n (%).
"""


class IstatistikTuru(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = Y.tablo_envanteri({1: ORTALAMA})[0]

    def tur(self, etiket):
        return {(a['etki'], a.get('olcu')) for a in self.t['adaylar'] if a['olcut_en'] == etiket}

    def test_dipnot_bildirimi_hucre_bicimiyle_secilir(self):
        self.assertEqual(self.tur('Age (years)'), {('DIGER', 'mean ± SD')})
        self.assertEqual(self.tur('Diabetes'), {('YUZDE', 'n (%)')})

    def test_bildirilmeyen_bicim_yazilmaz(self):
        # "80 (70-92)" aralık biçimi: dipnot yalnız mean ± SD / n (%) bildiriyor -> medyan tahmin edilmez.
        self.assertEqual(self.tur('Heart rate (bpm)'), {(None, None)})

    def test_tanimlayici_etki_sinif_korumasini_gecer(self):
        a = next(a for a in self.t['adaylar'] if a['olcut_en'] == 'Age (years)' and a['deger'] == '58±11')
        k = C.yapisal_kayit(a, 'M', 'd', self.t['baslik'])
        self.assertEqual(C.tablo_kaydini_isle(k, [self.t]), [])
        self.assertEqual((k['etki_turu'], k['yon'], k['bilgi_sinifi']), ('diğer', None, 'grup_karsilastirmasi'))


class HucreKimligi(unittest.TestCase):
    def kayit(self, deger, metin='54.7 (GP); 61'):
        return {'deger': deger, '_capa': {'durum': 'tekil', 'deger': {'anahtar': [1, 'x', 2, 0], 'metin': metin},
                                          'p': {'anahtar': [1, 'x', 3, 0], 'metin': '0.01'}}}

    def test_alt_degerler_ayri_hucre_kimligi(self):
        self.assertNotEqual(C._ana_hucre(self.kayit('54.7')), C._ana_hucre(self.kayit('61')))
        self.assertEqual(C._ana_hucre(self.kayit('2', metin='2 (40.0)')), (1, 'x', 2, 0))   # tek değerli parça
        self.assertEqual(C._ek_hucreler(self.kayit('54.7')), {(1, 'x', 3, 0)})

    def test_p_hucresi_kapsanmis_sayilir(self):
        """LLM kaydının p'si olarak kullandığı hücreyi değer sayan yapısal aday seçilmez, yedek olur."""
        env = envanter()
        llm = C._kayit('M', 'd', 1, 'tablo', SATIR_YAS, olcut_en='Age (years)', grup='Cases',
                       karsilastirma='Controls', deger='61±9', p='0.004', kaynak='llm')
        C.tablo_kaydini_isle(llm, env)
        p_hucre = C._ek_hucreler(llm)
        self.assertEqual(len(p_hucre), 1)
        secilen, _, yedekler, _ = C.tablo_uzlastir([llm], env, 'M', 'd')
        self.assertFalse(any(C._ana_hucre(k) and C._ana_hucre(k)[:4] in p_hucre for k in secilen if k is not llm))


def dogrulayici(kararlar):
    """Sahte doğrulayıcı: kararlar(system, kayıt) -> yanıt öğesi; çağrılan istemler kaydedilir."""
    cagrilar = []

    def cagir(client, model, system, payload):
        cagrilar.append((system, [r['id'] for r in payload['records']]))
        return [dict(kararlar(system, r), id=r['id']) for r in payload['records']]
    return cagir, cagrilar


class SinifaDuyarliDogrulama(unittest.TestCase):
    def setUp(self):
        from src import sonuc_dogrulayici as D
        self.D = D
        self.env = envanter()
        a = next(a for a in tablo(self.env, 'T1')['adaylar'] if a['deger'] == '61±9')
        self.yapisal = C.yapisal_kayit(a, 'M', 'd', 'Table 1')
        C.tablo_kaydini_isle(self.yapisal, self.env)
        self.llm = C._kayit('M', 'd', 2, 'tablo', SATIR_AGE, etken='Age', olcut_en='outcome', etki='OR',
                            deger='1.20', p='0.002', kaynak='llm')

    def hat(self, kararlar, kayitlar):
        cagir, cagrilar = dogrulayici(kararlar)
        dg = self.D.Dogrulayici(None, 'm', cagir=cagir)
        return self.D.dogrulama_hatti(kayitlar, [], SAYFALAR, dg), cagrilar

    def test_yonlendirme_ve_genel_istem_onbellek_anahtari_degismez(self):
        self.assertTrue(self.D.sinif_duyarli_mi(self.yapisal))
        self.assertFalse(self.D.sinif_duyarli_mi(self.llm))
        self.assertNotIn('tablo_sinifi', self.D.aday_girdisi(self.llm, SAYFALAR[2]))
        self.assertIn('tablo_sinifi', self.D.aday_girdisi(self.yapisal, SAYFALAR[1], sinif=True))
        sonuc, cagrilar = self.hat(lambda s, r: {'karar': 'dogru', 'sonuc_niteligi': 'grup_karsilastirmasi'
                                                 if s == self.D.SINIF_SYSTEM else 'klinik_sonuc'},
                                   [self.yapisal, self.llm])
        self.assertEqual({s for s, _ in cagrilar}, {self.D.SINIF_SYSTEM, self.D.DOGRULAMA_SYSTEM})
        self.assertEqual(len(sonuc['kabul']), 2)
        k = next(k for k in sonuc['kabul'] if k['kaynak'] == 'yapisal')
        self.assertEqual(k['dogrulama']['surum'], self.D.SINIF_SURUM)
        self.assertEqual((k['bilgi_sinifi'], k['yon']), ('grup_karsilastirmasi', None))

    def test_genel_istem_tanimlayici_kaydi_reddeder_sinif_istemi_kabul_eder(self):
        def k(s, r):
            return {'karar': 'dogru', 'sonuc_niteligi': 'hasta_ozelligi' if s == self.D.SINIF_SYSTEM else 'diger'}
        sonuc, _ = self.hat(k, [self.yapisal, self.llm])
        self.assertEqual([x['kaynak'] for x in sonuc['kabul']], ['yapisal'])        # LLM: nitelik klinik değil
        self.assertTrue(sonuc['ret'][0]['neden'].startswith('dogrulayici_yanlis:diger'))
        # Genel istem 'hasta_ozelligi' niteliğini tanımaz: geçersiz yanıt kaydedilmez, aday bekler.
        sonuc2, _ = self.hat(lambda s, r: {'karar': 'dogru', 'sonuc_niteligi': 'hasta_ozelligi'}, [self.llm])
        self.assertEqual(sonuc2['bekleyen'][0]['neden'], 'dogrulama_yaniti_yok')

    def test_baslik_satiri_reddedilir(self):
        sonuc, _ = self.hat(lambda s, r: {'karar': 'dogru', 'sonuc_niteligi': 'tablo_basligi'}, [self.yapisal])
        self.assertEqual((len(sonuc['kabul']), len(sonuc['ret'])), (0, 1))

    def test_yapisal_hucre_degeri_tartismaliysa_revizyonsuz_belirsiz(self):
        sonuc, cagrilar = self.hat(lambda s, r: {'karar': 'kismen', 'sonuc_niteligi': 'grup_karsilastirmasi',
                                                 'hatali_alanlar': ['deger']}, [self.yapisal])
        self.assertEqual(len(sonuc['belirsiz']), 1)
        self.assertTrue(sonuc['belirsiz'][0]['neden'].startswith('yapisal_hucre_degeri_tartismali'))
        self.assertEqual(C.kayit_durumu(sonuc['belirsiz'][0]), 'belirsiz')
        self.assertNotIn(self.D.REVIZYON_SYSTEM, {s for s, _ in cagrilar})

    def test_literatur_kaydi_hasta_ozelligi_olarak_yeniden_siniflanir(self):
        self.yapisal['bilgi_sinifi'] = 'literatur_ozeti'
        self.yapisal['yon'] = 'olumlu'
        sonuc, _ = self.hat(lambda s, r: {'karar': 'dogru', 'sonuc_niteligi': 'hasta_ozelligi'}, [self.yapisal])
        k = sonuc['kabul'][0]
        self.assertEqual((k['bilgi_sinifi'], k['yon']), ('hasta_ozelligi', None))
        self.assertIn('sinif:grup_hucresinde_sonlanim_yonu',
                      Y.tablo_denetimi(dict(k, yon='olumlu'), self.env)[0])          # sınıf koruması kayıt sınıfıyla


class YedekKapisi(unittest.TestCase):
    def test_birincil_bekliyorsa_yedek_dogrulamaya_gitmez(self):
        env = envanter()
        a = next(a for a in tablo(env, 'T1')['adaylar'] if a['deger'] == '61±9')
        yedek = C.yapisal_kayit(a, 'M', 'd', 'Table 1')
        C.tablo_kaydini_isle(yedek, env)
        yedek['yedek_hucre'] = list(C._ana_hucre(yedek))
        birincil = C._kayit('M', 'd', 1, 'tablo', SATIR_YAS, olcut_en='Age (years)', grup='Cases', deger='61±9',
                            p='0.004', kaynak='llm')
        reddedilen = dict(birincil, hasta_grubu='Cases', kaynak='llm+ayristirici')
        for k in (birincil, reddedilen):
            C.tablo_kaydini_isle(k, env)
        sonuc = {'kabul': [], 'ret': [{'kayit': reddedilen, 'neden': 'dogrulayici_yanlis:x'}], 'belirsiz': [],
                 'bekleyen': [{'kayit': birincil, 'neden': 'dogrulama_yaniti_yok'}]}
        ozet = {}
        dg = mock.Mock(side_effect=AssertionError('doğrulama çağrılmamalı'))
        C._tablo_dogrulama_sonrasi(sonuc, env, [yedek], {'pages': SAYFALAR}, lambda ks: None, dg, None, None, ozet)
        self.assertEqual(ozet['yedek_dogrulamaya_giden'], 0)
        sonuc['bekleyen'] = []
        with mock.patch('src.sonuc_dogrulayici.dogrulama_hatti',
                        return_value={'kabul': [], 'ret': [], 'belirsiz': [], 'bekleyen': []}) as hat:
            C._tablo_dogrulama_sonrasi(sonuc, env, [yedek], {'pages': SAYFALAR}, lambda ks: None, dg, None, None,
                                       ozet)
        self.assertEqual(ozet['yedek_dogrulamaya_giden'], 1)
        self.assertEqual(hat.call_args[0][0], [yedek])


class TabloAkisiUcuncuTur(unittest.TestCase):
    """Uçtan uca (sahte API): LLM bulgu döndürmez; yapısal adaylar sınıfa duyarlı doğrulanır; çeviri yalnız kabul
    edilen kayıtların terimleri için istenir."""

    def test_ceviri_dogrulamadan_sonra_yalniz_kabul_edilenler(self):
        from src import sonuc_dogrulayici as D
        belge = {'document_id': 'a' * 64, 'pdf': 't.pdf', 'makale_id': 'M-T', 'pages': {1: GRUP}}
        gorevler = [{'sayfa': 1, 'page_excerpt': GRUP, 'ek_baglam': []}]
        istenen = []

        def ceviri_cagir(client, model, system, payload):
            istenen.extend(payload['terimler'])
            return [{'en': t, 'tr': f'tr {t}'} for t in payload['terimler']]

        def karar(s, r):
            if s == D.SINIF_SYSTEM and r.get('olcut_en') == 'Age (years)':
                return {'karar': 'dogru', 'sonuc_niteligi': 'grup_karsilastirmasi'}
            return {'karar': 'yanlis', 'sonuc_niteligi': 'tablo_basligi'}
        dcagir, _ = dogrulayici(karar)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(C, '_varsayilan_arama', lambda sorgu, items, k: []):
            m = C.belge_isle(belge, None, 'm', cikti_kok=d, planla=lambda b: (gorevler, {'sayfalar': [1]}),
                             cagir=lambda *a: [], ceviri_cagir=ceviri_cagir, dogrulayici_cagir=dcagir,
                             tablo_modu=True, tamamlama=False)
            kayitlar = json.loads((Path(d) / 'rag' / belge['document_id'] / 'kayitlar.json').read_text(
                encoding='utf-8'))
        self.assertEqual(m['durum'], 'tamam')
        self.assertEqual({k['olcut_en'] for k in kayitlar}, {'Age (years)'})
        self.assertTrue(all(k['bilgi_sinifi'] == 'grup_karsilastirmasi' and k['yon'] is None and k['olcut']
                            for k in kayitlar))
        self.assertNotIn('Male sex n (%)', istenen)                  # reddedilen kaydın terimi çevrilmedi
        self.assertIn('Age (years)', istenen)


class UretimAkisi(unittest.TestCase):
    def ns(self, **ek):
        import argparse
        base = dict(akis='tablo', tablo_modu=False, mod='rag', tahmin=False, yalniz_onbellek=False, cikti=None,
                    onbellek_kok=None)
        base.update(ek)
        return C.akis_coz(argparse.Namespace(**base))

    def test_varsayilan_tablo_akisi_ayri_surum_klasoru(self):
        a = self.ns()
        self.assertTrue(a.tablo_modu)
        self.assertEqual((a.cikti, a.onbellek_kok), (str(C.TABLO_CIKTI_KOK), str(C.CIKTI_KOK)))

    def test_eski_akis_onceki_surumu_birebir_uretir(self):
        a = self.ns(akis='eski')
        self.assertFalse(a.tablo_modu)
        self.assertEqual((a.cikti, a.onbellek_kok), (str(C.CIKTI_KOK), str(C.CIKTI_KOK)))
        b = self.ns(akis='eski', cikti='x')
        self.assertEqual(b.onbellek_kok, 'x')                       # önceki davranış: önbellek çıktı kökünde
        self.assertEqual(C.surum_imzasi('rag', a.tablo_modu), C.surum_imzasi('rag'))

    def test_tablo_akisi_tahmini_api_cagirmaz(self):
        a = self.ns(tahmin=True)
        self.assertTrue(a.yalniz_onbellek)

    def test_tablo_tahmini_bekleyen_isteklerden(self):
        from src import sonuc_tahmin as T
        with tempfile.TemporaryDirectory() as d:
            k = Path(d) / 'rag' / 'x'
            k.mkdir(parents=True)
            (k / 'bekleyen_istekler.json').write_text(json.dumps({
                'cikarim': [{'girdi_karakter': 3600}], 'tamamlama_bekleyen_sayfa': [4],
                'dogrulama': [{'istem': 'sinif', 'girdi_karakter': 360}] * 12 + [{'istem': 'genel',
                                                                                   'girdi_karakter': 360}] * 3,
                'revizyon': [], 'ceviri_terimleri': ['a'], 'ceviri_terimleri_kosullu': ['b', 'c'],
                'sistem_karakter': {'dogrulama': 3600, 'sinif_dogrulama': 3600, 'revizyon': 1800, 'ceviri': 360,
                                    'cikarim': 7200}, 'paket': {'dogrulama': 10, 'ceviri': 40}}), encoding='utf-8')
            r = T.tablo_tahmini(d, d, fiyat_girdi=1.0, fiyat_cikti=2.0)
        top = r['toplam']
        self.assertEqual((top['kesin']['dogrulama_adayi_sinif'], top['kesin']['dogrulama_adayi_genel']), (12, 3))
        self.assertEqual(top['kesin']['kesin_api_cagrisi'], 1 + 2 + 1 + 1)   # çıkarım + sınıf(2) + genel(1) + çeviri
        self.assertLessEqual(top['api_cagrisi_aralik'][0], top['api_cagrisi_aralik'][1])
        self.assertIsNotNone(top['maliyet_usd_aralik'])


ZAMAN = """Table 5: Marker change and outcome

|**Change**||**Outcome Absent (n=114)**|**Outcome Present (n=20)**|**p**|
|---|---|---|---|---|
|**Marker change (0-3)h**|||||
|Non risk||62 (54.4)|3 (15.0)|<0.001|
|Risk||52 (45.6)|17 (85.0)|<0.001|
|**Marker change (1-3)h**|||||
|Non risk||69 (60.5)|3 (15.0)|<0.001|
|Risk||45 (39.5)|17 (85.0)|<0.001|
"""
OZET = """Table 6: Randomized trials

|**Trial**|**Population**|**Outcome**|
|---|---|---|
|TRIAL-1,<sup>12</sup>2005|Paroxysmal AF|Recurrence Ablation: 4 (13%) AAD: 22 (63%)|
|Smith et al,<sup>7</sup>2006|Persistent AF|Freedom from AF Ablation: 57 (74%) AAD: 40 (58%)|
"""


class TabloBolumuVeLiteratur(unittest.TestCase):
    """Bölüm başlığı (zaman aralığı / ölçüm koşulu) kayda taşınır; literatür özeti satırı 'literatür' bağlamı alır."""

    @classmethod
    def setUpClass(cls):
        cls.env = Y.tablo_envanteri({1: ZAMAN})

    def test_ayni_etiket_ve_deger_farkli_bolum(self):
        a = '|Non risk||62 (54.4)|3 (15.0)|<0.001|'
        b = '|Non risk||69 (60.5)|3 (15.0)|<0.001|'
        self.assertEqual(Y.satir_bolumu(self.env, a), (True, 'Marker change (0-3)h'))
        self.assertEqual(Y.satir_bolumu(self.env, b), (True, 'Marker change (1-3)h'))
        self.assertEqual(Y.satir_bolumu(self.env, '|Yok|1|2|'), (False, None))
        self.assertEqual(Y.satir_bolumu(envanter(), SATIR_YAS), (True, 'Demographics'))
        self.assertEqual(Y.satir_bolumu(envanter(), SATIR_DM), (True, None))      # bölümsüz tablo

    def test_tablo_kaydi_bolumu_ve_olcut_eki(self):
        from src import sonuc_olcut_tr as TR
        k = kayit('|Non risk||69 (60.5)|3 (15.0)|<0.001|', olcut_en='Non risk', olcu='n (%)',
                  hasta_grubu='Outcome Present', karsilastirma='Outcome Absent', etki_kodu='YUZDE', deger='3 (15.0)',
                  p='<0.001')
        C.tablo_kaydini_isle(k, self.env)
        self.assertEqual(k['tablo_bolumu'], 'Marker change (1-3)h')
        self.assertTrue(TR.bolum_eki('Risk taşımayan – n (%)', k).endswith('– bölüm: Marker change (1-3)h'))

    def test_literatur_ozeti_baglami(self):
        env = Y.tablo_envanteri({1: OZET})
        t = env[0]
        self.assertEqual(t['tur'], 'literatur')
        k = kayit('|TRIAL-1,<sup>12</sup>2005|Paroxysmal AF|Recurrence Ablation: 4 (13%) AAD: 22 (63%)|',
                  etken='Ablation', olcut_en='Recurrence', hasta_grubu='Paroxysmal AF', karsilastirma='AAD',
                  etki_kodu='YUZDE', deger='13%', baglam='çalışma bulgusu')
        C.tablo_kaydini_isle(k, env)
        self.assertEqual((k['bilgi_sinifi'], k['baglam']), ('literatur_ozeti', 'literatür'))
        self.assertIsNotNone(C.kaynak_calismasi('|Smith et al,<sup>7</sup>2006|x|'))
        self.assertIsNone(C.kaynak_calismasi('|Recurrence|4 (13%)|'))
        dogrulanamayan = {'bilgi_sinifi': 'literatur_ozeti', 'baglam': 'çalışma bulgusu',
                          'kanit_cumle': '|Recurrence|4 (13%)|'}
        self.assertEqual(C.literatur_baglami(dogrulanamayan), ['literatur_kaynagi_dogrulanamadi'])
        self.assertEqual(dogrulanamayan['baglam'], 'çalışma bulgusu')

    def test_yontem_yetenegi_uygunluk_kurali_genel(self):
        nitel = {'olcut_en': 'capability to assess life-threatening differential diagnoses'}
        self.assertEqual(C.sonuc_uygunluk_hatalari(nitel), ['yontem_yetenegi_sonuc_degil'])
        self.assertEqual(C.sonuc_uygunluk_hatalari({'olcut_en': 'ability of CT to rule out dissection'}),
                         ['yontem_yetenegi_sonuc_degil'])
        self.assertEqual(C.sonuc_uygunluk_hatalari({'olcut_en': 'diagnosis of CAD'}), [])
        self.assertEqual(C.sonuc_uygunluk_hatalari({'olcut_en': 'ability to detect ischemia', 'deger': '0.81'}), [])

    def test_tablo_modu_imzasi_yeni_kurallarla_degisti(self):
        self.assertNotEqual(C.surum_imzasi('rag', tablo_modu=True), C.surum_imzasi('rag'))


class Olceklenebilirlik(unittest.TestCase):
    def test_makaleye_ozel_kural_ve_referans_bagimliligi_yok(self):
        for dosya in ('src/tablo_yapisi.py', 'src/sonuc_cikarim.py'):
            metin = Path(dosya).read_text(encoding='utf-8')
            for desen in (r'JCPSP|EMHJ|JAMA-20|JCM-20|TK-\d{4,}|cardiovascular3\d|Atrial Fibrillation\.pdf',
                          r'\b[0-9a-f]{64}\b', r'makale_id\s*==\s*[\'"]', r'human_review|from evaluation|'
                          r'import evaluation|sonuc_degerlendir'):
                self.assertIsNone(re.search(desen, metin), f'{dosya}: {desen}')


if __name__ == '__main__':
    unittest.main()
