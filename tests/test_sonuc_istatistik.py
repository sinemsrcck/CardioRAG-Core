"""src/sonuc_istatistik.py: çok istatistikli kanıtta değer-ölçüt eşleştirmesi, tablo analiz grupları, yön. Sentetik."""
import unittest

from src import sonuc_istatistik as I


def blok(metin):
    bloklar = I.tablo_bloklari(metin)
    assert bloklar, 'tablo bulunamadı'
    return bloklar


class MetinAyristirma(unittest.TestCase):
    def test_her_ga_ve_p_kendi_etki_olcusune(self):
        s = ('In multivariate analysis, diabetes (OR 1.47, 95% CI 1.12-1.82, p=0.03) and age '
             '(OR 0.85, 95% CI 0.54-0.92, P = .679) were predictors.')
        a, b = I.ayristir_metin(s)
        self.assertEqual((a['etki'], a['deger'], a['ci95'], a['p']), ('OR', '1.47', '1.12-1.82', '0.03'))
        self.assertEqual((b['etki'], b['deger'], b['ci95'], b['p']), ('OR', '0.85', '0.54-0.92', '.679'))
        self.assertEqual(b['etiket'], 'age')
        self.assertEqual({a['analiz'], b['analiz']}, {'multivariate'})

    def test_farkli_olculer_ve_kisaltmali_ad(self):
        s = ('Logistic regression identified ELR as the strongest independent predictor [odds ratio (OR)=2,735.621, '
             'p=0.002], followed by PLR (OR=1.005, p=0.007).')
        a, b = I.ayristir_metin(s)
        self.assertEqual((a['deger'], a['p']), ('2,735.621', '0.002'))
        self.assertEqual((b['deger'], b['p'], b['etiket']), ('1.005', '0.007', 'PLR'))

    def test_per_birim_ifadesi(self):
        s = 'Older age is associated with AF (hazard ratio [HR] per 5-year increase in age, 1.66 [95% CI, 1.59–1.74]).'
        (a,) = I.ayristir_metin(s)
        self.assertEqual((a['etki'], a['deger'], a['ci95']), ('HR', '1.66', '1.59–1.74'))

    def test_baglanamayan_deger_null(self):
        # Önünde etki ölçüsü olmayan p, cümlede iki etki ölçüsü varken hiçbirine bağlanmaz.
        s = 'p<0.001 for trend; OR 1.2 in men and OR 1.5 in women.'
        a, b = I.ayristir_metin(s)
        self.assertIsNone(a['p'])
        self.assertIsNone(b['p'])

    def test_analiz_turu_yerel_ipucu(self):
        s = 'Univariate OR was 2.1 (p=0.01), whereas the adjusted OR was 1.4 (p=0.20).'
        a, b = I.ayristir_metin(s)
        self.assertEqual((a['analiz'], b['analiz']), ('univariate', 'multivariate'))

    def test_tanisal_olculer_ayri(self):
        s = 'The sensitivity was 75.0% and specificity 82.5% with an AUC of 0.755 (p<0.001).'
        kayitlar = I.ayristir_metin(s)
        self.assertEqual([k['etki'] for k in kayitlar], ['SEN', 'SPE', 'AUC'])
        self.assertEqual(kayitlar[2]['p'], '<0.001')
        self.assertIsNone(kayitlar[0]['p'])

    def test_ek_istatistik_kendi_olcusune(self):
        s = 'The AUC was 0.81 (SE 0.04, p<0.001) and the OR was 2.3 (SD 0.5).'
        a, b = I.ayristir_metin(s)
        self.assertEqual((a['deger'], a['ek'], a['p']), ('0.81', ['SE 0.04'], '<0.001'))
        self.assertEqual((b['deger'], b['ek']), ('2.3', ['SD 0.5']))

    def test_yerel_bolge(self):
        s = 'Diabetes (OR 1.47, p=0.03) and age (OR 0.85, p=0.679) were predictors.'
        a, b = I.ayristir_metin(s)
        self.assertIn('Diabetes', s[a['yerel_bas']:a['son']])
        self.assertNotIn('Diabetes', s[b['yerel_bas']:b['son']])
        self.assertIn('age', s[b['yerel_bas']:b['son']])

    def test_yalniz_p(self):
        (a,) = I.ayristir_metin('Mortality was significantly higher in group A (p=0.01).')
        self.assertEqual((a['etki'], a['deger'], a['p']), (None, None, '0.01'))

    def test_istatistik_yok(self):
        self.assertEqual(I.ayristir_metin('Atrial fibrillation is common in older adults.'), [])


UNI_MULTI = """**TABLE 2:** Univariate and multivariate regression analysis for ischemic events

|**Variable**|**Univariate analysis**<br>**Odds ratio (95% CI)**|**p value**|**Multivariate analysis**<br>**Odds ratio (95% CI)**|**p value**|
|---|---|---|---|---|
|Age|1.254 (0.892-1.372)|0.002|0.852 (0.542-0.915)|0.679|
|Diabetes mellitus|**1.851 (1.032-1.984)**|**0.007**|-|-|
"""

YIGIN_B = """|**TABL**|**E 3:**Multivariate logistic regression analysis|
|---|---|
|**Variable**|**B**<br>**Exp (B) (OR)**<br>**p value**|
|ELR|7.912<br>2,735.621<br>0.002|
"""

DEVRIK = """**Table II:** Cutoff values

||**Test 1h %**|**Test 3h %**|
|---|---|---|
||**( A )**|**( B )**|
|Cut off|>66.7|>148.3|
|Sensitivity|75.0%|80.0%|
|AUC±SE.|0.755 ± 0.072|0.809 ± 0.074|
|P|<0.001|0.004|
|Pairwise comparation for AUC|P (A-B)=0.291||
|Odds Ratio (SE.)|11.84 (0.70)|22.86 (0.77)|
"""

GRUP = """**Table 1:** Baseline characteristics

|**Variable**|**Study group (n=96)**|**Control group (n=93)**|**p value**|
|---|---|---|---|
|Age (years)|71.54±7.19|71.31±8.17|0.637|
"""

NITEL = """**Table 2.** Benefits of risk factor management

|**Risk factor**|**Recommendation**|**AF**<br>**symptoms**|**AF**<br>**recurrence**|
|---|---|---|---|
|Obesity|Weight loss|Decreased|Decreased|
"""

ARA_BASLIK = """**Table 1.** Risks

||**Study A**|**Study B**|
|---|---|---|
|Study design|Meta-analysis|Cohort|
|**Outcome**|**Relative risk (95% CI)**|**5-y risk, %**|
|Stroke|2.42 (2.17–2.71)|7.1|
"""


class TabloAyristirma(unittest.TestCase):
    def test_univariate_multivariate_ayri_kayit(self):
        kayitlar = I.ayristir_tablo(blok(UNI_MULTI)[0])
        yas = [k for k in kayitlar if k['etken'] == 'Age']
        self.assertEqual([(k['analiz'], k['deger'], k['ci95'], k['p']) for k in yas],
                         [('univariate', '1.254', '0.892-1.372', '0.002'),
                          ('multivariate', '0.852', '0.542-0.915', '0.679')])
        dm = [k for k in kayitlar if k['etken'] == 'Diabetes mellitus']
        self.assertEqual([(k['analiz'], k['deger']) for k in dm], [('univariate', '1.851')])   # '-' hücresi boş

    def test_yigilmis_hucre_ve_regresyon_katsayisi(self):
        b = blok(YIGIN_B)[0]
        self.assertIn('TABL', b['baslik_metni'])
        kayitlar = I.ayristir_tablo(b)
        self.assertEqual({(k['etki'], k['deger'], k['p'], k['analiz']) for k in kayitlar},
                         {('OR', '2,735.621', '0.002', 'multivariate'), ('B', '7.912', '0.002', 'multivariate')})

    def test_devrik_tanisal_tablo(self):
        kayitlar = I.ayristir_tablo(blok(DEVRIK)[0])
        auc = [k for k in kayitlar if k['etki'] == 'AUC']
        self.assertEqual([(k['etken'], k['deger'], k['ek'], k['p']) for k in auc],
                         [('Test 1h %', '0.755', ['SE 0.072'], '<0.001'), ('Test 3h %', '0.809', ['SE 0.074'], '0.004')])
        self.assertIn('\n', auc[0]['satir'])                      # kanıt: AUC satırı + bağlı P satırı
        ikili = [k for k in kayitlar if k.get('karsilastirma')]
        self.assertEqual([(k['etken'], k['karsilastirma'], k['p']) for k in ikili], [('Test 1h %', 'Test 3h %', '0.291')])
        orr = [k for k in kayitlar if k['etki'] == 'OR']
        self.assertEqual([(k['deger'], k['olcu'], k['ek']) for k in orr][0], ('11.84', 'Odds Ratio', ['SE 0.70']))
        self.assertEqual(len([k for k in kayitlar if k['etki'] == 'CUTOFF']), 2)
        self.assertEqual(len([k for k in kayitlar if k['etki'] == 'SEN']), 2)

    def test_grup_karsilastirma_tablosu_sonuc_degil(self):
        self.assertEqual(I.ayristir_tablo(blok(GRUP)[0]), [])

    def test_niteliksel_sonuc_korunur(self):
        kayitlar = I.ayristir_tablo(blok(NITEL)[0])
        self.assertEqual([(k['etki'], k['deger'], k['olcu']) for k in kayitlar],
                         [('NITEL', 'Decreased', 'AF symptoms'), ('NITEL', 'Decreased', 'AF recurrence')])

    def test_veri_arasindaki_baslik_satiri_blogu_boler(self):
        bloklar = blok(ARA_BASLIK)
        kayitlar = [k for b in bloklar for k in I.ayristir_tablo(b)]
        self.assertEqual([(k['etken'], k['etki'], k['deger'], k['ci95']) for k in kayitlar],
                         [('Stroke', 'RR', '2.42', '2.17–2.71')])


class AtifVeP(unittest.TestCase):
    def test_atif_isareti_temizlenir_sayilar_degismez(self):
        self.assertEqual(I.atif_temizle('5.1% _(13)_ to 30% _(18)_'), '5.1% to 30%')
        self.assertEqual(I.atif_temizle('0.82 [12, 14]'), '0.82')
        self.assertEqual(I.atif_temizle('1.4<sup>5</sup>'), '1.4')
        self.assertEqual(I.atif_temizle('[1.2-1.5]'), '[1.2-1.5]')               # GA köşeli parantez atıf değil
        self.assertIsNone(I.atif_temizle(None))

    def test_p_islec_esdegerligi(self):
        self.assertFalse(I.p_kaynakta('.001', 'mortality (P < .001)'))           # '<.001' ile '.001' farklı
        self.assertTrue(I.p_kaynakta('<.001', 'mortality (P < .001)'))
        self.assertTrue(I.p_kaynakta('.001', 'mortality (P = .001)'))
        self.assertTrue(I.p_kaynakta('0.002', '|Age|1.2|0.002|'))
        self.assertFalse(I.p_kaynakta('0.03', 'p = 0.030'))


class Yon(unittest.TestCase):
    def test_anlamsizlik(self):
        self.assertEqual(I.yon_belirle('there was no significant difference (HR, 0.80 [95% CI, 0.61–1.05])'),
                         'nötr / anlamsız')
        self.assertEqual(I.yon_belirle('ablation did not significantly reduce the primary end point'),
                         'nötr / anlamsız')

    def test_olumlu_olumsuz(self):
        self.assertEqual(I.yon_belirle('ablation significantly reduced mortality'), 'olumlu')
        self.assertEqual(I.yon_belirle('associated with increased risk of stroke'), 'olumsuz')
        self.assertEqual(I.yon_belirle('improved survival'), 'olumlu')
        self.assertEqual(I.nitel_yon('Decreased', 'AF symptoms'), 'olumlu')
        self.assertEqual(I.nitel_yon('Increased', 'Maintenance sinus rhythm'), 'olumlu')

    def test_belirsiz_null(self):
        self.assertIsNone(I.yon_belirle('ELR was the strongest independent predictor (OR 2.7)'))
        self.assertIsNone(I.yon_belirle('reduced mortality but increased bleeding'))      # çelişen ipucu
        self.assertIsNone(I.yon_belirle('OR 1.2 (95% CI 0.9-1.6)'))                       # sayıdan yön yok

    def test_varsayim_ve_risk_faktoru_yorumlanmaz(self):
        self.assertIsNone(I.yon_belirle('Ablation may reduce mortality in selected patients'))
        self.assertIsNone(I.yon_belirle('This study aimed to reduce stroke risk'))
        self.assertIsNone(I.yon_belirle('Hypertension is the more common risk factor'))
        self.assertIsNone(I.yon_belirle('ELR was higher in patients with critical stenosis'))   # sonuç niteliği yok
        self.assertEqual(I.yon_belirle('Patients were less likely to die'), 'olumlu')
        self.assertEqual(I.yon_belirle('lower survival in women'), 'olumsuz')


if __name__ == '__main__':
    unittest.main()
