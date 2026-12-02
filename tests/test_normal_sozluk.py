import json
import tempfile
import unittest
from pathlib import Path

from src import normal_sozluk as ns
from src.rag_aktarim import satir_hash
from src.normal_sema import referans_icd10, sozluk_dogrula


def aday(ad, kanit, tur='hastalik', doc='d1', no=None, parcalar=None, bilgi_turu='tani', kontroller=None, **ek):
    icerik = {'bilgi_turu': bilgi_turu, 'baglam': 'literature_background', 'klinik_bilgi_en': ad, 'kanit_cumle': kanit,
              'sayfa': no, **ek}
    if parcalar:
        icerik['kanit_parcalari'] = [{'metin': m, 'sayfa': no} for m in parcalar]
    return {'satir_hash': satir_hash(doc, icerik), 'document_id': doc, 'makale_id': f'M-{doc}', 'sozluk_turu': tur,
            'dogrulama': {'deterministik': 'gecti', 'kontroller': kontroller or {}}, 'aday': icerik}


def aday_dosyasi(adaylar):
    say = {}
    for a in adaylar:
        say[a['document_id']] = say.get(a['document_id'], 0) + 1
    return {'bicim': 'normal-aday-v1', 'sayilar': {'aday': len(adaylar)},
            'belgeler': [{'document_id': d, 'makale_id': f'M-{d}', 'aday': n} for d, n in sorted(say.items())],
            'adaylar': adaylar}


def satir(a):
    return {'satir_hash': a['satir_hash'], 'document_id': a['document_id'], 'sozluk_turu': a['sozluk_turu'],
            'klinik_bilgi_en': a['aday']['klinik_bilgi_en'], 'kanit_cumle': a['aday']['kanit_cumle'],
            'kanit_parcalari': [p['metin'] for p in a['aday'].get('kanit_parcalari') or []],
            'bilgi_turu': a['aday']['bilgi_turu'], 'aday': a['aday'], 'dogrulama': a['dogrulama']}


def kur_saf(adaylar, kayit=None, terimler=None):
    return ns.sozluk_kur([satir(a) for a in adaylar], kayit or ns.bos_kayit(), terimler)


def ad_en_ler(s, tur='hastalik'):
    return {v['ad_en']: v for v in s['sozluk'][tur]}


def gerekceler(s):
    return {i['klinik_bilgi_en']: i['gerekce'] for i in s['inceleme']}


class KurtarmaTest(unittest.TestCase):
    def test_yeni_kimlik_ve_belge_ici_tanim(self):
        a = aday('CFR', 'Coronary physiology included CFR.', 'tani', no=2, bilgi_turu='teshis_yontemi')
        h = a['satir_hash']
        kayit = ns.bos_kayit()
        kayit['tani']['son_id'] = 9
        onceki = {'inceleme': [{'satir_hash': h, 'tablo': 'hastalik_tani', 'asama': 'sozluk_id_yok'}], 'satirlar': {}}
        kararlar = {'bicim': 'normal-sozluk-kurtarma-karar-v1', 'yeni_varliklar': [
            {'sozluk_turu': 'tani', 'ad_en': 'Coronary flow reserve', 'ad_tr': 'Koroner akım rezervi',
             'kanit_bicimi': 'CFR', 'kaynak_aday': h}],
            'adaylar': [{'satir_hash': h, 'bilesenler': [
                {'yeni_ad': 'Coronary flow reserve', 'kanit_bicimi': 'CFR',
                 'belge_tanimi': {'sayfa': 1, 'metin': 'Coronary flow reserve (CFR)'}}]}]}
        sozluk = kur_saf([])['sozluk']
        a = {**satir(a), 'makale_id': a['makale_id']}
        sayfalar = {'d2': {1: 'Coronary flow reserve (CFR)'}}
        with self.assertRaisesRegex(ns.SozlukHatasi, 'belge içi açık tanım'):
            ns.kurtarma_kur([a], sozluk, kayit, onceki, kararlar, sayfalar)
        sayfalar['d1'] = sayfalar['d2']
        yeni, defter, cikti = ns.kurtarma_kur([a], sozluk, kayit, onceki, kararlar, sayfalar)
        self.assertEqual(yeni['tani'][0]['tani_id'], 10)
        self.assertEqual(defter['tani']['son_id'], 10)
        self.assertEqual(cikti['eslesmeler'][0]['sozluk_id'], 10)
        self.assertEqual(kayit['tani']['son_id'], 9)
        self.assertFalse(sozluk['tani'])
        self.assertEqual(ns.kurtarma_kur([a], sozluk, defter, onceki, kararlar, sayfalar),
                         (yeni, defter, cikti))

    def test_coklu_semptom_mevcut_satiri_korur(self):
        a = aday('palpitations with or without dyspnea', 'AF: palpitations with or without dyspnea',
                 'semptom', no=5, bilgi_turu='semptom')
        kaynak = [aday('palpitations', 'palpitations', 'semptom'), aday('dyspnea', 'dyspnea', 'semptom')]
        temel = kur_saf(kaynak)
        sozluk = temel['sozluk']
        for row in sozluk['semptom']:
            row['ad_tr'] = row['ad_en']
        h = a['satir_hash']
        onceki = {'inceleme': [{'satir_hash': h, 'tablo': 'hastalik_semptom', 'asama': 'sozluk_id_yok'}],
                  'satirlar': {'hastalik_semptom': [{'makale_id': a['makale_id'], 'satir_no': 1, 'hastalik_id': 14,
                                                   'semptom_id': 1, 'kanit_cumle': 'dyspnea'}]}}
        kararlar = {'bicim': 'normal-sozluk-kurtarma-karar-v1', 'yeni_varliklar': [],
                    'adaylar': [{'satir_hash': h, 'bilesenler': [
                        {'sozluk_id': 1, 'kanit_bicimi': 'dyspnea', 'kosul': 'with or without dyspnea', 'hastalik_id': 14},
                        {'sozluk_id': 2, 'kanit_bicimi': 'palpitations', 'hastalik_id': 14}]}]}
        girdiler = [{**satir(x), 'makale_id': x['makale_id']} for x in [a, *kaynak]]
        yeni, _, cikti = ns.kurtarma_kur(girdiler, sozluk, temel['kayit'], onceki, kararlar, {})
        self.assertEqual(yeni, sozluk)
        bir, iki = cikti['eslesmeler']
        self.assertEqual((bir['durum'], bir['mevcut_satir_no'], bir['kosul']),
                         ('mevcut_iliski', [1], 'with or without dyspnea'))
        self.assertEqual((iki['durum'], iki['satir_hash'], iki['sayfa']), ('potansiyel', h, 5))
        kararlar['adaylar'][0]['bilesenler'][0]['kosul'] = 'unsupported condition'
        with self.assertRaisesRegex(ns.SozlukHatasi, 'koşul kayıtlı kanıtta yok'):
            ns.kurtarma_kur(girdiler, sozluk, temel['kayit'], onceki, kararlar, {})


class TemelTest(unittest.TestCase):
    def test_ayir(self):
        self.assertEqual(ns.ayir('Atrial fibrillation (AF)'), ('Atrial fibrillation', 'AF'))
        self.assertEqual(ns.ayir('AF (atrial fibrillation)'), ('atrial fibrillation', 'AF'))
        self.assertEqual(ns.ayir('NSTEMI'), (None, 'NSTEMI'))
        self.assertEqual(ns.ayir('hypertension'), ('hypertension', None))

    def test_temizle(self):
        self.assertEqual(ns.temizle('**atrial**<br>  <mark>fibrillation</mark><sup>1</sup>_.'), 'atrial fibrillation1')

    def test_anahtar_harf_tire_cogul(self):
        self.assertEqual(ns.anahtar('ST-segment elevation'), ns.anahtar('st  segment Elevation.'))
        self.assertEqual(ns.anahtar('Acute coronary syndromes'), ns.anahtar('acute coronary syndrome'))
        self.assertEqual(ns.anahtar('sepsis'), 'sepsis')
        self.assertEqual(ns.anahtar('diabetes mellitus'), 'diabetes mellitus')
        self.assertEqual(ns.anahtar('abscess'), 'abscess')


class KurulumTest(unittest.TestCase):
    def test_abbr_ayrimi_ve_belge_ici_cozum(self):
        s = kur_saf([
            aday('Atrial fibrillation (AF)', 'Adults have atrial fibrillation (AF) often.'),
            aday('AF', 'AF increases stroke risk.'),
            aday('XYZ', 'XYZ is common.', doc='d2'),                                 # hiçbir belgede tanım yok
            aday('HF', 'acute heart failure (HF) and hepatic fibrosis (HF)'),          # çok anlamlı
        ])
        af = ad_en_ler(s)['Atrial fibrillation']
        self.assertEqual(len(af['kaynak_adaylar']), 2)
        self.assertEqual(af['yuzey_bicimleri'], ['AF', 'atrial fibrillation'])
        g = [i['gerekce'] for i in s['inceleme']]
        self.assertIn('abbr_tanim_yok', g)
        self.assertIn('abbr_cok_anlamli', g)
        self.assertEqual(len(s['sozluk']['hastalik']), 1)

    def test_harf_ve_cogul_birlesmesi(self):
        s = kur_saf([
            aday('Acute coronary syndromes', 'Acute coronary syndromes were seen.'),
            aday('acute coronary syndrome', 'An acute coronary syndrome occurred.'),
            aday('acute coronary syndrome', 'Each acute coronary syndrome case.', no=2),
        ])
        self.assertEqual(len(s['sozluk']['hastalik']), 1)
        v = s['sozluk']['hastalik'][0]
        self.assertEqual(v['ad_en'], 'Acute coronary syndrome')
        self.assertEqual(len(v['kaynak_adaylar']), 3)

    def test_olumsuz_liste_genel_incelemede(self):
        s = kur_saf([
            aday('no recurrence of pain', 'There was no recurrence of pain.', tur='semptom'),
            aday('non-valvular AF', 'non-valvular AF patients'),
            aday('acute and chronic coronary syndromes', 'acute and chronic coronary syndromes'),
            aday('palpitations, dyspnea', 'palpitations, dyspnea', tur='semptom'),
            aday('symptoms', 'symptoms were mild', tur='semptom'),
            aday('all other serious valve diseases', 'all other serious valve diseases'),
        ])
        self.assertEqual(s['sozluk']['hastalik'], [])
        self.assertEqual(s['sozluk']['semptom'], [])
        self.assertEqual(gerekceler(s), {
            'no recurrence of pain': 'olumsuz', 'non-valvular AF': 'olumsuz',
            'acute and chronic coronary syndromes': 'liste', 'palpitations, dyspnea': 'liste',
            'symptoms': 'genel_ifade', 'all other serious valve diseases': 'genel_ifade'})

    def test_yuzey_bicimi_yalniz_kanittan(self):
        s = kur_saf([
            aday('Coronary artery disease (CAD)', 'Patients with coronary artery disease were included.'),
            aday('dyspnea', 'Shortness of breath was reported.', tur='semptom'),
        ])
        self.assertEqual(s['sozluk']['hastalik'][0]['yuzey_bicimleri'], ['coronary artery disease'])
        self.assertEqual(s['sozluk']['semptom'], [])
        self.assertEqual(gerekceler(s)['dyspnea'], 'yuzey_bicimi_yok')


class EkKararTest(unittest.TestCase):
    def test_olumsuz_degil(self):
        adaylar = [aday('non-ST segment elevation myocardial infarction (NSTEMI)',
                        'non-ST segment elevation myocardial infarction (NSTEMI) was diagnosed.'),
                   aday('NSTEMI', 'NSTEMI patients were treated.')]
        self.assertEqual(kur_saf(adaylar)['sozluk']['hastalik'], [])
        kayit = ns.bos_kayit()
        kayit['hastalik']['olumsuz_degil'] = ['non st segment elevation myocardial infarction']
        s = kur_saf(adaylar, kayit)
        self.assertEqual(s['inceleme'], [])
        v = s['sozluk']['hastalik'][0]
        self.assertEqual(v['ad_en'], 'Non-ST segment elevation myocardial infarction')
        self.assertEqual(len(v['kaynak_adaylar']), 2)
        self.assertIn('NSTEMI', v['yuzey_bicimleri'])

    def test_kendi_adi(self):
        adaylar = [aday('COVID-19', 'Patients with COVID-19 infection.')]
        self.assertEqual(gerekceler(kur_saf(adaylar)), {'COVID-19': 'abbr_tanim_yok'})
        kayit = ns.bos_kayit()
        kayit['hastalik']['kendi_adi'] = ['COVID-19']
        s = kur_saf(adaylar, kayit)
        v = s['sozluk']['hastalik'][0]
        self.assertEqual((v['ad_en'], v['yuzey_bicimleri']), ('COVID-19', ['COVID-19']))

    def test_yazim_birligi_ve_birlesen_tanim_cok_anlamli_degil(self):
        self.assertEqual(ns.anahtar('coexist'), 'coexist')                 # oe->e yalnız kelime başında
        self.assertEqual(ns.anahtar('coeliac oedema'), 'coeliac edema')
        for gb, us in (('hyperlipidaemia', 'hyperlipidemia'), ('oedema', 'edema'), ('oesophagitis', 'esophagitis'),
                       ('hospitalisation', 'hospitalization'), ('Hospitalisations', 'hospitalization'),
                       ('catheterise', 'catheterize')):
            self.assertEqual(ns.anahtar(gb), ns.anahtar(us))
        # yazım farkı: anahtar aynı -> tek varlık
        s = kur_saf([aday('HL', 'HL was common.'),
                     aday('hyperlipidaemia', 'hyperlipidaemia (HL) and later hyperlipidemia (HL)')])
        self.assertEqual(s['inceleme'], [])
        self.assertEqual(len(s['sozluk']['hastalik']), 1)
        # farklı anahtar: birlestir sonrası tek varlık -> çok anlamlı değil
        adaylar = [aday('AF', 'AF was common.'),
                   aday('AF', 'atrial fibrillation (AF) or auricular fibrillation (AF)', no=2)]
        self.assertEqual(set(gerekceler(kur_saf(adaylar)).values()), {'abbr_cok_anlamli'})
        kayit = ns.bos_kayit()
        kayit['hastalik']['birlestir'] = {'auricular fibrillation': 'atrial fibrillation'}
        s = kur_saf(adaylar, kayit)
        self.assertEqual(s['inceleme'], [])
        self.assertEqual([len(v['kaynak_adaylar']) for v in s['sozluk']['hastalik']], [2])


class DuzeltmeTest(unittest.TestCase):
    def test_onceki_buyuk_harfli_kelime_uzun_ada_eklenir(self):
        self.assertEqual(ns.uzun_bicim('STEMI', 'Patients with ST segment elevated myocardial infarction'),
                         'ST segment elevated myocardial infarction')
        s = kur_saf([aday('STEMI', 'ST segment elevated myocardial infarction (STEMI) was seen.')])
        self.assertEqual(s['sozluk']['hastalik'][0]['ad_en'], 'ST segment elevated myocardial infarction')

    def test_tanimlamayan_abbr_bicim_degil_ve_yuzey_cakismasi(self):
        self.assertEqual(ns.ayir('acute heart failure (HF)'), ('acute heart failure', None))
        self.assertEqual(ns.ayir('Heart failure (HF)'), ('Heart failure', 'HF'))
        s = kur_saf([aday('acute heart failure (HF)', 'Admissions for acute heart failure (HF) rose.')])
        v = s['sozluk']['hastalik'][0]
        self.assertEqual((v['ad_en'], v['yuzey_bicimleri']), ('Acute heart failure', ['acute heart failure']))
        self.assertEqual(s['ozet']['yuzey_cakismasi'], [])
        s = kur_saf([aday('Heart failure (HF)', 'heart failure (HF) is common'),
                     aday('Hepatic fibrosis (HF)', 'hepatic fibrosis (HF) was graded', doc='d2')])
        self.assertEqual(s['ozet']['yuzey_cakismasi'], [{'tur': 'hastalik', 'bicim': 'HF', 'idler': [1, 2]}])

    def test_yuzey_kanit_parcalarindan_da_aranir(self):
        a = aday('dyspnea', 'Shortness of breath was reported.', tur='semptom', parcalar=['dyspnea on exertion'])
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'a.json'
            p.write_text(json.dumps(aday_dosyasi([a])), encoding='utf-8')
            rows = ns.adaylari_oku(p)
        self.assertEqual(rows[0]['kanit_parcalari'], ['dyspnea on exertion'])
        s = ns.sozluk_kur(rows, ns.bos_kayit())
        self.assertEqual(s['sozluk']['semptom'][0]['yuzey_bicimleri'], ['dyspnea'])

    def test_ortadaki_abbr_ad_ve_anahtardan_cikar(self):
        s = kur_saf([aday('Left ventricular (LV) dysfunction', 'Left ventricular (LV) dysfunction was present.'),
                     aday('left ventricular dysfunction', 'Severe left ventricular dysfunction.')])
        self.assertEqual(len(s['sozluk']['hastalik']), 1)
        v = s['sozluk']['hastalik'][0]
        self.assertEqual(v['ad_en'], 'Left ventricular dysfunction')
        self.assertEqual(len(v['kaynak_adaylar']), 2)
        self.assertEqual(v['yuzey_bicimleri'], ['Left ventricular (LV) dysfunction', 'left ventricular dysfunction'])

    def test_kayitta_ad_en_degismez(self):
        kayit = kur_saf([aday('hypertension', 'hypertension')])['kayit']
        s = kur_saf([aday('Hypertensions', 'Hypertensions a'), aday('Hypertensions', 'Hypertensions b'),
                     aday('obesity', 'obesity')], kayit)
        self.assertEqual({v['ad_en'] for v in s['sozluk']['hastalik']}, {'Hypertension', 'Obesity'})
        self.assertEqual({e['anahtar']: e['ad_en'] for e in s['kayit']['hastalik']['varliklar']},
                         {'hypertension': 'Hypertension', 'obesity': 'Obesity'})


def terim(a, karar='terim', t=None, durum='kabul', neden=None):
    return {'satir_hash': a['satir_hash'], 'tur': a['sozluk_turu'], 'karar': karar, 'terim': t, 'gerekce': 'g',
            'durum': durum, 'neden': neden}


def terimler(*sonuclar):
    return {s['satir_hash']: s for s in sonuclar}


class TaniTedaviTest(unittest.TestCase):
    def test_terim_dosyasindan_varlik(self):
        a1 = aday('Catheter ablation was performed in AF', 'Catheter ablation was performed in AF patients.', tur='tedavi')
        a2 = aday('ablation of the PV', 'catheter ablation remains first-line', tur='tedavi')
        s = kur_saf([a1, a2], terimler=terimler(terim(a1, t='Catheter ablation'), terim(a2, t='ablation')))
        self.assertEqual([(v['tedavi_id'], v['ad_en'], v['tur']) for v in s['sozluk']['tedavi']],
                         [(1, 'Ablation', None), (2, 'Catheter ablation', None)])
        self.assertEqual(s['sozluk']['tedavi'][1]['yuzey_bicimleri'], ['Catheter ablation'])
        self.assertEqual(s['ozet']['turler']['tedavi']['varlik'], 2)
        self.assertNotIn('tedavi', s['ozet']['islenmeyen_tur'])

    def test_yok_belirsiz_inceleme_ayrimi(self):
        a = [aday(f'metin {i}', f'metin {i}', tur='tani') for i in range(5)]
        s = kur_saf(a, terimler=terimler(terim(a[0], 'yok'), terim(a[1], 'belirsiz'),
                                         terim(a[2], t='metin', durum='inceleme', neden='kanitta_yok'),
                                         terim(a[3], t='metin 3')))
        self.assertEqual([v['ad_en'] for v in s['sozluk']['tani']], ['Metin 3'])
        self.assertEqual(gerekceler(s), {'metin 0': 'terim_yok', 'metin 1': 'terim_belirsiz',
                                         'metin 2': 'terim_kanitta_yok', 'metin 4': 'terim_yok_dosyada'})

    def test_terimde_liste_elemesi_yok(self):
        a = aday('Pulmonary vein isolation and ablation', 'Pulmonary vein isolation and ablation was done.', tur='tedavi')
        b = aday('No anticoagulation', 'No anticoagulation was given.', tur='tedavi')
        s = kur_saf([a, b], terimler=terimler(terim(a, t='Pulmonary vein isolation and ablation'),
                                              terim(b, t='No anticoagulation')))
        self.assertEqual([v['ad_en'] for v in s['sozluk']['tedavi']], ['Pulmonary vein isolation and ablation'])
        self.assertEqual(gerekceler(s), {'No anticoagulation': 'olumsuz'})
        h = kur_saf([aday('acute and chronic coronary syndromes', 'acute and chronic coronary syndromes')])
        self.assertEqual(gerekceler(h), {'acute and chronic coronary syndromes': 'liste'})   # hastalıkta eleme sürer

    def test_cogul_kisaltma_tekil_tanim(self):
        a = aday('Serial ECGs', 'Serial ECGs were recorded.', tur='tani')
        tanim = aday('electrocardiogram', 'A 12-lead electrocardiogram (ECG) was obtained.', tur='tani')
        s = kur_saf([a, tanim], terimler=terimler(terim(a, t='ECGs'), terim(tanim, t='electrocardiogram')))
        self.assertEqual(len(s['sozluk']['tani']), 1)
        v = s['sozluk']['tani'][0]
        self.assertEqual(v['ad_en'], 'Electrocardiogram')
        self.assertEqual(len(v['kaynak_adaylar']), 2)
        self.assertEqual(v['yuzey_bicimleri'], ['ECG', 'ECGs', 'electrocardiogram'])

    def test_belge_disi_tanim(self):
        tek = kur_saf([aday('Atrial fibrillation', 'Patients with atrial fibrillation (AF).', doc='d1'),
                       aday('AF', 'AF was common.', doc='d2')])
        self.assertEqual(tek['inceleme'], [])
        self.assertEqual([len(v['kaynak_adaylar']) for v in tek['sozluk']['hastalik']], [2])
        adaylar = [aday('heart failure', 'heart failure (HF) admissions', doc='d1'),
                   aday('hepatic fibrosis', 'hepatic fibrosis (HF) grade', doc='d2'),
                   aday('HF', 'HF was common.', doc='d3')]
        self.assertEqual(gerekceler(kur_saf(adaylar)), {'HF': 'abbr_cok_anlamli'})
        kayit = ns.bos_kayit()
        kayit['hastalik']['birlestir'] = {'hepatic fibrosis': 'heart failure'}       # birlestir sonrası tek varlık
        s = kur_saf(adaylar, kayit)
        self.assertEqual(s['inceleme'], [])
        self.assertEqual([len(v['kaynak_adaylar']) for v in s['sozluk']['hastalik']], [3])

    def test_hastalik_sonucu_degismez(self):
        hastalik = [aday('Atrial fibrillation (AF)', 'Adults have atrial fibrillation (AF) often.'),
                    aday('AF', 'AF increases stroke risk.'), aday('dyspnea', 'dyspnea', tur='semptom')]
        t = aday('Warfarin was given (AF)', 'Warfarin was given for atrial fibrillation (AF).', tur='tedavi')
        once = kur_saf(hastalik)
        sonra = kur_saf(hastalik + [t], terimler=terimler(terim(t, t='Warfarin')))
        for tur in ('hastalik', 'semptom'):
            self.assertEqual(once['sozluk'][tur], sonra['sozluk'][tur])
            self.assertEqual(once['ozet']['turler'][tur], sonra['ozet']['turler'][tur])
        self.assertEqual([v['ad_en'] for v in sonra['sozluk']['tedavi']], ['Warfarin'])


ILISKI_GECTI = {'klinik_iliski': 'gecti'}


def sonuc(ad, kanit, **kw):
    kw.setdefault('kontroller', ILISKI_GECTI)
    return aday(ad, kanit, tur=None, bilgi_turu='klinik_sonuc', **kw)


class SonucBaglamaTest(unittest.TestCase):
    def setUp(self):
        self.warf = aday('Warfarin was given', 'Warfarin was given.', tur='tedavi')
        self.apix = aday('Apixaban was given', 'Apixaban was given.', tur='tedavi')
        self.temel = [self.warf, self.apix, aday('atrial fibrillation', 'atrial fibrillation'),
                      aday('dyspnea', 'dyspnea', tur='semptom')]
        self.terimler = terimler(terim(self.warf, t='Warfarin'), terim(self.apix, t='Apixaban'))

    def kur(self, ekler):
        return kur_saf(self.temel + ekler, terimler=self.terimler)

    def kaynak(self, s, ad_en):
        return next(v for v in s['sozluk']['tedavi'] if v['ad_en'] == ad_en)['kaynak_adaylar']

    def test_acik_iliski_baglanir(self):
        r = sonuc('reduced stroke risk by 40%', 'Warfarin reduced stroke risk by 40%.')
        s = self.kur([r])
        self.assertIn(r['satir_hash'], self.kaynak(s, 'Warfarin'))
        self.assertEqual((s['ozet']['sonuc_bagli'], s['sonuc_inceleme']), ({'tani': 0, 'tedavi': 1}, []))

    def test_uygun_degil_eki_ve_donem_ifadesi_baglanmaz(self):
        uygun_degil = sonuc('benefits of LAAO are unknown', 'Benefits of LAAO are unknown in Warfarin-ineligible patients.')
        donem = sonuc('cardiogenic shock is the leading cause of death', 'Cardiogenic shock is the leading cause of death in the Warfarin era.')
        mesru = sonuc('stroke risk was lower', 'Stroke risk was lower in Warfarin-treated patients.')
        s = self.kur([uygun_degil, donem, mesru])
        self.assertEqual(self.kaynak(s, 'Warfarin'), sorted([self.warf['satir_hash'], mesru['satir_hash']]))
        self.assertEqual(s['ozet']['sonuc_bagli'], {'tani': 0, 'tedavi': 1})

    def test_karsilastirma_olumsuz_farkli_yan_cumle_baglanmaz(self):
        kars = sonuc('reduced stroke risk by 40%', 'Warfarin versus placebo reduced stroke risk by 40%.')
        olum = sonuc('higher stroke risk', 'Patients not receiving warfarin had higher stroke risk.')
        yan = sonuc('stroke risk decreased at one year', 'Warfarin was started at discharge; stroke risk decreased at one year.')
        iliski = sonuc('reduced stroke risk', 'Warfarin reduced stroke risk.', kontroller={'klinik_iliski': 'belirsiz'})
        s = self.kur([kars, olum, yan, iliski])
        self.assertEqual(self.kaynak(s, 'Warfarin'), [self.warf['satir_hash']])
        self.assertEqual(s['ozet']['sonuc_bagli'], {'tani': 0, 'tedavi': 0})
        self.assertEqual({i['satir_hash']: i['gerekce'] for i in s['sonuc_inceleme']},
                         {kars['satir_hash']: 'tedavi_karsilastirma', yan['satir_hash']: 'tedavi_farkli_yan_cumle',
                          iliski['satir_hash']: 'tedavi_klinik_iliski belirsiz'})     # olumsuz bahis aday sayılmaz

    def test_ayni_turde_iki_varlik_baglanmaz(self):
        r = sonuc('reduced stroke risk', 'Warfarin and apixaban reduced stroke risk.')
        s = self.kur([r])
        self.assertEqual((self.kaynak(s, 'Warfarin'), self.kaynak(s, 'Apixaban')),
                         ([self.warf['satir_hash']], [self.apix['satir_hash']]))
        self.assertEqual([(i['gerekce'], i['varliklar']) for i in s['sonuc_inceleme']], [('birden_fazla_tedavi', [1, 2])])

    def test_tablo_kaydi(self):
        ok = sonuc('Stroke rate', 'Stroke | 2.1 | 3.4', kanit_turu='tablo', mudahale_en='Warfarin',
                   kontroller={'tablo_hucre': 'gecti'})
        dogrulanmamis = sonuc('Bleeding rate', 'Bleeding | 1.0 | 2.0', kanit_turu='tablo', mudahale_en='Warfarin',
                              kontroller={'tablo_hucre': 'basarisiz'})
        s = self.kur([ok, dogrulanmamis])
        self.assertIn(ok['satir_hash'], self.kaynak(s, 'Warfarin'))
        self.assertNotIn(dogrulanmamis['satir_hash'], self.kaynak(s, 'Warfarin'))
        self.assertEqual([i['gerekce'] for i in s['sonuc_inceleme']], ['tedavi_tablo_hucre_dogrulanmadi'])

    def test_varlik_ve_diger_turler_degismez_sozluk_dogrula_hatasiz(self):
        ekler = [sonuc('reduced stroke risk by 40%', 'Warfarin reduced stroke risk by 40%.'),
                 sonuc('reduced stroke risk', 'Warfarin and apixaban reduced stroke risk.'),
                 sonuc('Stroke rate', 'Stroke | 2.1', kanit_turu='tablo', mudahale_en='Apixaban',
                       kontroller={'tablo_hucre': 'gecti'})]
        once, sonra = self.kur([]), self.kur(ekler)
        for tur in ('hastalik', 'semptom'):
            self.assertEqual(once['sozluk'][tur], sonra['sozluk'][tur])
        for tur in ns.TERIM_TURLERI:
            alanlar = lambda s: [{k: v for k, v in x.items() if k != 'kaynak_adaylar'} for x in s['sozluk'][tur]]
            self.assertEqual(alanlar(once), alanlar(sonra))
        self.assertEqual(once['ozet']['turler'], sonra['ozet']['turler'])
        self.assertEqual(sonra['ozet']['sonuc_bagli'], {'tani': 0, 'tedavi': 2})
        self.assertEqual(sonra['inceleme'], once['inceleme'])                      # inceleme.json'a karışmaz
        sozluk = sonra['sozluk']
        for tur in ns.SOZLUK_TABLOLARI:
            for v in sozluk[tur]:
                v['ad_tr'] = 'Türkçe ' + v['ad_en']
        hashler = {a['satir_hash'] for a in self.temel + ekler}
        self.assertEqual(sozluk_dogrula(sozluk, referans_icd10(), hashler), [])

    def test_kisaltma_belge_kapsami(self):
        se = aday('Stress echocardiography (SE) was performed', 'Stress echocardiography (SE) was performed.',
                  tur='tani', doc='d1')
        t = terimler(terim(se, t='Stress echocardiography (SE)'))
        disari = sonuc('SE showed high AUC', 'SE showed high AUC.', doc='d2')
        ayni = sonuc('SE showed high AUC', 'SE showed high AUC.', doc='d1')
        auc_se = sonuc('AUC±SE', 'AUC±SE.', doc='d1')
        odds_se = sonuc('Odds Ratio (SE.)', 'Odds Ratio (SE.).', doc='d1')
        uzun = sonuc('stress echocardiography had high AUC', 'stress echocardiography had high AUC.', doc='d3')
        s = kur_saf([se, disari, ayni, auc_se, odds_se, uzun], terimler=t)
        v = s['sozluk']['tani'][0]
        self.assertEqual(v['yuzey_bicimleri'], ['SE', 'Stress echocardiography'])
        self.assertNotIn(disari['satir_hash'], v['kaynak_adaylar'])
        self.assertIn(ayni['satir_hash'], v['kaynak_adaylar'])
        self.assertNotIn(auc_se['satir_hash'], v['kaynak_adaylar'])
        self.assertNotIn(odds_se['satir_hash'], v['kaynak_adaylar'])
        self.assertIn(uzun['satir_hash'], v['kaynak_adaylar'])                         # uzun ad: belge kapsamı yok
        self.assertEqual([(i['satir_hash'], i['gerekce'], i['varliklar']) for i in s['sonuc_inceleme']],
                         [(disari['satir_hash'], 'kisaltma_belge_disi', [1])])

    def test_kendi_adi_kisaltma_belge_disinda_baglanir(self):
        pci = aday('PCI was performed', 'PCI was performed.', tur='tedavi', doc='d1')
        r = sonuc('reduced mortality by 20%', 'PCI reduced mortality by 20%.', doc='d2')
        kayit = ns.bos_kayit()
        kayit['tedavi']['kendi_adi'] = ['PCI']
        s = kur_saf([pci, r], kayit, terimler(terim(pci, t='PCI')))
        self.assertEqual(s['sozluk']['tedavi'][0]['kaynak_adaylar'], sorted([pci['satir_hash'], r['satir_hash']]))
        self.assertEqual(s['sonuc_inceleme'], [])
        kayit['tedavi']['kendi_adi'] = []
        kayit['tedavi']['varliklar'] = []
        pci_tanim = aday('percutaneous coronary intervention (PCI)', 'percutaneous coronary intervention (PCI) was done.',
                         tur='tedavi', doc='d1')
        s = kur_saf([pci_tanim, r], kayit, terimler(terim(pci_tanim, t='percutaneous coronary intervention (PCI)')))
        self.assertEqual([i['gerekce'] for i in s['sonuc_inceleme']], ['kisaltma_belge_disi'])

    def test_sonuc_inceleme_ayri_dosya(self):
        r = sonuc('reduced stroke risk', 'Warfarin and apixaban reduced stroke risk.')
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / 'a.json').write_text(json.dumps(aday_dosyasi(self.temel + [r])), encoding='utf-8')
            (d / 't.json').write_text(json.dumps({'bicim': 'normal-terim-v1', 'sonuclar': list(self.terimler.values())}),
                                      encoding='utf-8')
            ns.kur(d / 'a.json', d / 'c', d / 'k.json', log=lambda *_: None, terimler_yolu=d / 't.json')
            si = json.loads((d / 'c' / 'sonuc_inceleme.json').read_text(encoding='utf-8'))['kayitlar']
            inc = json.loads((d / 'c' / 'inceleme.json').read_text(encoding='utf-8'))['kayitlar']
            ozet = json.loads((d / 'c' / 'ozet.json').read_text(encoding='utf-8'))
        self.assertEqual([i['gerekce'] for i in si], ['birden_fazla_tedavi'])
        self.assertNotIn(r['satir_hash'], {i['satir_hash'] for i in inc})
        self.assertEqual(ozet['sonuc_inceleme'], 1)


class OkumaTest(unittest.TestCase):
    def test_ortak_okuyucu_ile_ayni_kayitlar(self):
        adaylar = [aday('hypertension', 'hypertension'), aday('AF', 'AF', doc='d2')]
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'a.json'
            p.write_text(json.dumps(aday_dosyasi(adaylar)), encoding='utf-8')
            self.assertEqual(ns.adaylari_oku(p), [satir(a) for a in adaylar])
            bozuk = aday_dosyasi(adaylar)
            bozuk['adaylar'][0]['satir_hash'] = '0' * 64
            p.write_text(json.dumps(bozuk), encoding='utf-8')
            with self.assertRaises(Exception):
                ns.adaylari_oku(p)


class KayitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.kayit = self.d / 'kayit.json'
        self.cikti = self.d / 'cikti'
        self.adaylar = [aday('hypertension', 'Hypertension and hypertension.'),
                        aday('obesity', 'obesity was present'),
                        aday('chest pain', 'chest pain at rest', tur='semptom'),
                        aday('CABG', 'CABG was performed', tur='tedavi')]

    def tearDown(self):
        self.tmp.cleanup()

    def kos(self, adaylar, **kw):
        p = self.d / 'adaylar.json'
        p.write_text(json.dumps(aday_dosyasi(adaylar)), encoding='utf-8')
        kod = ns.kur(p, self.cikti, self.kayit, log=lambda *_: None, **kw)
        return kod, json.loads((self.cikti / 'sozluk_taslak.json').read_text(encoding='utf-8'))

    def ids(self, taslak, tur='hastalik'):
        return {v['ad_en']: v[ns.SOZLUK_TABLOLARI[tur]] for v in taslak[tur]}

    def test_iki_kosu_ayni_id_ve_kayit_yalniz_bayrakla(self):
        _, t0 = self.kos(self.adaylar)
        self.assertFalse(self.kayit.exists())
        _, t1 = self.kos(self.adaylar, kayit_guncelle=True)
        _, t2 = self.kos(self.adaylar, kayit_guncelle=True)
        self.assertEqual(t0, t1)
        self.assertEqual(t1, t2)
        self.assertEqual(self.ids(t1), {'Hypertension': 1, 'Obesity': 2})
        self.assertEqual(t1['tani'], [])
        self.assertEqual(t1['tedavi'], [])
        self.assertIsNone(t1['hastalik'][0]['ad_tr'])
        self.assertIsNone(t1['hastalik'][0]['icd10'])
        cev = json.loads((self.cikti / 'cevrilecek_terimler.json').read_text(encoding='utf-8'))['terimler']
        self.assertEqual({(c['tur'], c['id'], c['ad_en']) for c in cev},
                         {('hastalik', 1, 'Hypertension'), ('hastalik', 2, 'Obesity'), ('semptom', 1, 'Chest pain')})

    def test_yeni_varlikta_eski_idler_ayni_silinen_tekrar_yok(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        k = json.loads(self.kayit.read_text(encoding='utf-8'))
        k['hastalik']['varliklar'] = [e for e in k['hastalik']['varliklar'] if e['anahtar'] != 'obesity']   # elle silindi
        self.kayit.write_text(json.dumps(k), encoding='utf-8')
        _, t = self.kos(self.adaylar + [aday('anemia', 'anemia was found'), aday('asthma', 'asthma history')],
                        kayit_guncelle=True)
        self.assertEqual(self.ids(t), {'Hypertension': 1, 'Anemia': 3, 'Asthma': 4, 'Obesity': 5})

    def test_birlestir_reddet(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        k = json.loads(self.kayit.read_text(encoding='utf-8'))
        k['hastalik']['birlestir'] = {'high blood pressure': 'hypertension'}
        k['hastalik']['reddet'] = ['obesity']
        self.kayit.write_text(json.dumps(k), encoding='utf-8')
        _, t = self.kos(self.adaylar + [aday('high blood pressure', 'high blood pressure noted'),
                                        aday('hypertension', 'hypertension again')])
        self.assertEqual(self.ids(t), {'Hypertension': 1})
        v = t['hastalik'][0]
        self.assertEqual(len(v['kaynak_adaylar']), 3)
        self.assertEqual(v['yuzey_bicimleri'], ['Hypertension', 'high blood pressure', 'hypertension'])
        inc = json.loads((self.cikti / 'inceleme.json').read_text(encoding='utf-8'))['kayitlar']
        self.assertEqual([(i['klinik_bilgi_en'], i['gerekce']) for i in inc if i['sozluk_turu'] == 'hastalik'],
                         [('obesity', 'elle_reddedildi')])

    def icd10_yaz(self, kod):
        k = json.loads(self.kayit.read_text(encoding='utf-8'))
        next(e for e in k['hastalik']['varliklar'] if e['anahtar'] == 'hypertension')['icd10'] = kod
        self.kayit.write_text(json.dumps(k), encoding='utf-8')

    def test_kayittaki_icd10_ciktiya_gecer(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        kod = sorted(referans_icd10())[0]
        self.icd10_yaz(kod)
        _, t = self.kos(self.adaylar)
        self.assertEqual({v['ad_en']: v['icd10'] for v in t['hastalik']}, {'Hypertension': kod, 'Obesity': None})
        self.assertNotIn('icd10', t['semptom'][0])
        ozet = json.loads((self.cikti / 'ozet.json').read_text(encoding='utf-8'))
        self.assertEqual((ozet['turler']['hastalik']['icd10_dolu'], ozet['turler']['semptom']['icd10_dolu']), (1, 0))

    def test_gecersiz_icd10_ve_tur_hata(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        self.icd10_yaz('Z99.ZZZ')
        for ad in ('sozluk_taslak.json', 'ozet.json'):
            (self.cikti / ad).unlink()
        with self.assertRaises(ns.SozlukHatasi) as c:
            self.kos(self.adaylar)
        self.assertIn('hastalik id=1', str(c.exception))
        self.assertFalse((self.cikti / 'ozet.json').exists())
        kayit = ns.bos_kayit()
        kayit['tedavi']['varliklar'] = [{'id': 7, 'anahtar': 'x', 'ad_en': 'X', 'ad_tr': None, 'icd10': None, 'tur': 'yanlış'}]
        self.assertEqual(ns.kayit_denetle(kayit, set()), ["tedavi id=7: tur 'yanlış' izinli değerlerde değil"])
        kayit['tedavi']['varliklar'][0]['tur'] = ns.NS.TEDAVI_TUR[0]
        self.assertEqual(ns.kayit_denetle(kayit, set()), [])

    def test_kayit_guncelle_icd10_korunur(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        kod = sorted(referans_icd10())[0]
        self.icd10_yaz(kod)
        self.kos(self.adaylar + [aday('anemia', 'anemia was found')], kayit_guncelle=True)
        k = json.loads(self.kayit.read_text(encoding='utf-8'))
        self.assertEqual({e['anahtar']: e['icd10'] for e in k['hastalik']['varliklar']},
                         {'hypertension': kod, 'obesity': None, 'anemia': None})

    def test_terim_dosyasi_okunur(self):
        cabg = self.adaylar[3]
        p = self.d / 'terimler.json'
        p.write_text(json.dumps({'bicim': 'normal-terim-v1', 'sonuclar': [terim(cabg, t='CABG')]}), encoding='utf-8')
        kucuk = [cabg, aday('coronary artery bypass grafting', 'coronary artery bypass grafting (CABG)', tur='tani')]
        _, t = self.kos(self.adaylar + kucuk[1:], terimler_yolu=p)
        self.assertEqual([(v['ad_en'], v['yuzey_bicimleri']) for v in t['tedavi']],
                         [('Coronary artery bypass grafting', ['CABG'])])
        ozet = json.loads((self.cikti / 'ozet.json').read_text(encoding='utf-8'))
        self.assertEqual(ozet['terim_dosyasi'], str(p))
        self.assertEqual(ozet['turler']['tani']['inceleme'], {'terim_yok_dosyada': 1})
        _, t = self.kos(self.adaylar, terimler_yolu=self.d / 'yok.json')
        self.assertEqual(t['tedavi'], [])

    def test_nihai_eksik_ad_tr_ile_durur(self):
        kod, _ = self.kos(self.adaylar, nihai=True)
        self.assertEqual(kod, 2)
        self.assertFalse((self.cikti / 'sozluk.json').exists())

    def test_nihai_dolu_ad_tr_sozluk_dogrula_hatasiz(self):
        self.kos(self.adaylar, kayit_guncelle=True)
        k = json.loads(self.kayit.read_text(encoding='utf-8'))
        ceviri = {'hypertension': 'Hipertansiyon', 'obesity': 'Obezite', 'chest pain': 'Göğüs ağrısı'}
        for tur in ns.ISLENEN:
            for e in k[tur]['varliklar']:
                e['ad_tr'] = ceviri[e['anahtar']]
        self.kayit.write_text(json.dumps(k, ensure_ascii=False), encoding='utf-8')
        kod, _ = self.kos(self.adaylar, nihai=True)
        self.assertEqual(kod, 0)
        sozluk = json.loads((self.cikti / 'sozluk.json').read_text(encoding='utf-8'))
        self.assertEqual(sozluk_dogrula(sozluk, referans_icd10(), {a['satir_hash'] for a in self.adaylar}), [])
        self.assertEqual(sozluk['semptom'][0]['ad_tr'], 'Göğüs ağrısı')


if __name__ == '__main__':
    unittest.main()
