"""src/normal_iliski.py: klinik ilişki kurucu. Sentetik adaylar ve sentetik normal-sozluk-v1 sözlüğü (Zehra'nın gerçek
çıktısı henüz yok). Veritabanı / API yok."""
import copy
import unittest
from unittest import mock

from src import normal_iliski as R
from src import normal_sema as NS
from src import rag_aktarim as A

DOC, DOC2 = 'a' * 64, 'b' * 64
MAKALE = {DOC: 'M-1', DOC2: 'M-2'}
SEMA = NS.beklenen_sema()['tablolar']


def aday(bilgi, metin, kanit, baglam='study_finding', sayfa=1, **kw):
    return dict(bilgi_turu=bilgi, baglam=baglam, klinik_bilgi_en=metin, kanit_cumle=kanit, sayfa=sayfa,
                kanit_turu=kw.pop('kanit_turu', 'metin'), **kw)


def h(c, doc=DOC):
    return A.satir_hash(doc, c)


def sozluk(eslesme, doc=DOC):
    """eslesme: {tür: [(id, ad_en, yüzey biçimleri, [aday...])]}"""
    out = {'arayuz_surumu': NS.ARAYUZ_SURUMU}
    for kind, idcol in NS.SOZLUK_TABLOLARI.items():
        out[kind] = []
        for vid, ad, forms, cands in eslesme.get(kind, []):
            it = {idcol: vid, 'ad_tr': f'TR {ad}', 'ad_en': ad,
                  'kaynak_adaylar': [h(c, doc) for c in cands] or [f'{vid:064x}'], 'yuzey_bicimleri': forms}
            if kind == 'hastalik':
                it['icd10'] = None
            if kind in ('tani', 'tedavi'):
                it['tur'] = None
            out[kind].append(it)
    return out


AF_FORMS = ['atrial fibrillation', 'AFib']
HT_FORMS = ['hypertension']
CAD_FORMS = ['coronary artery disease', 'CAD']
HF_FORMS = ['heart failure']


def hastaliklar(*extra_cands):
    return [(1, 'Atrial fibrillation', AF_FORMS, list(extra_cands)), (2, 'Hypertension', HT_FORMS, []),
            (3, 'Coronary artery disease', CAD_FORMS, []), (4, 'Heart failure', HF_FORMS, [])]


def durum(c, det='gecti', sem=None, **kontrol):
    k = {'tablo_hucre': 'gecti' if c.get('kanit_turu') == 'tablo' else 'uygulanamaz', 'klinik_iliski': 'uygulanamaz'}
    k.update(kontrol)
    return {'deterministik': det, 'kontroller': k, 'semantik': sem, 'insan': None}


def kur(cands, eslesme, makale=None, sayfalar=None, durumlar=None, doc=DOC):
    dog = {h(c, doc): durum(c) for c in cands}
    dog.update(durumlar or {})
    return R.iliski_kur({doc: cands}, sozluk(eslesme, doc), MAKALE if makale is None else makale, dog, sayfalar)


def neden(out, c, tablo=None):
    return [r['neden'] if r['asama'].endswith('_null') else r['asama'] for r in out['inceleme']
            if r['satir_hash'] == h(c) and (tablo is None or r['tablo'] == tablo)]


class BilesenEntegrasyonTest(unittest.TestCase):
    def test_unstable_angina_does_not_link_as_symptom(self):
        forms = {1: ['angina', 'stable angina']}
        self.assertFalse(R.semptom_bahisleri('ACS includes unstable angina pectoris.', forms))
        self.assertTrue(R.bahisler('ACS includes unstable angina pectoris.', {98: ['unstable angina']}))
        c = aday('semptom', 'angina', 'ACS includes unstable angina pectoris.')
        self.assertEqual(R._kendi_varlik(c, 'semptom', 1, {'semptom': forms}),
                         (None, 'kendi_varlik_metinde_yok'))
        mixed = 'Unlike unstable angina, stable angina is present.'
        self.assertEqual([mixed[s:e] for _, s, e, _ in R.semptom_bahisleri(mixed, forms)], ['stable angina'])
        self.assertTrue(R.semptom_bahisleri('Patients presented with angina.', forms))

    def test_esikteki_olcu_ile_esikten_bagimsiz_auc(self):
        from src.normal_sonuc_inceleme import troponin_denetle

        sutun = 'Delta HS Trop I 3h-1h %'
        table = ('Table II: Delta HS Trop I 1h-0h % Delta HS Trop I 3h-0h % Delta HS Trop I 3h-1h % '
                 '(A) (B) (C) Cut oﬀ >66.7 >148.3 >47.2 Specificity 79.8% 85.1% 89.4% '
                 'AUC±SE. 0.755 ± 0.072 0.809 ± 0.074 0.838 ± 0.066 Table III:')
        def kayit(olcu, deger, kanit):
            return aday('olcum', olcu, kanit, mudahale_en=sutun, deger=deger,
                        taslak_notu={'tablo_no': 2, 'degisken': olcu, 'sutun': sutun, 'ust_baslik': sutun})

        specificity = kayit('Specificity', '89.4%', '|Specificity|79.8%|85.1%|89.4%|')
        self.assertTrue(troponin_denetle(specificity, 'Delta >47.2%', table)[0])
        auc = kayit('AUC±SE.', '0.838', '|AUC±SE.|0.755 ± 0.072|0.809 ± 0.074|0.838 ± 0.066|')
        self.assertFalse(troponin_denetle(auc, 'Delta >47.2%', table)[0])
        with self.assertRaises(R.IliskiHatasi):
            troponin_denetle(specificity, 'Delta >66.7%', table)

    def test_tablo_satir_adi_yan_hucreden_oncelikli(self):
        c = aday('olcum', 'CCTA', '|CCTA|96%|Functional assessment (CT-FFR)|',
                 mudahale_en='CT-FFR', kanit_turu='tablo')
        forms = {'tani': {15: ['CCTA'], 28: ['CT-FFR']}}
        self.assertTrue(R.varlik_iliskisi(c, 'tani', 15, forms, {'tablo_hucre': 'gecti'})[0])
        self.assertEqual(R.varlik_iliskisi(c, 'tani', 28, forms, {'tablo_hucre': 'gecti'}),
                         (False, 'baska_varlik_tablo_satir_adi'))
        self.assertFalse(R.varlik_iliskisi(c, 'tani', 15, forms, {'tablo_hucre': 'belirsiz'})[0])

    def test_ayni_aday_iki_yeni_satir_ve_mevcut_satir(self):
        from src.normal_iliski_bilesen import bilesenleri_ekle

        tablo = 'hastalik_tani'
        kanit = 'ECG, ultrasound, and cardiac biomarkers were evaluated.'
        eski = aday('teshis_yontemi', 'ECG', kanit)
        yeni = aday('teshis_yontemi', 'ECG, ultrasound, and cardiac biomarkers', kanit)
        us = aday('teshis_yontemi', 'ultrasound', 'Ultrasound was evaluated.')
        bio = aday('teshis_yontemi', 'cardiac biomarkers', 'Cardiac biomarkers were evaluated.')
        voc = {'tani': [(1, 'ECG', ['ECG'], [eski]), (2, 'Ultrasound', ['ultrasound'], [us]),
                        (3, 'Cardiac biomarkers', ['cardiac biomarkers'], [bio])]}
        base = kur([eski], voc)
        base['inceleme'].append({'asama': 'sozluk_id_yok', 'tablo': tablo, 'satir_hash': h(yeni)})
        before = copy.deepcopy(base)
        adaylar = {h(c): {'aday': c, 'document_id': DOC, 'makale_id': 'M-1', 'dogrulama': durum(c)}
                   for c in (eski, yeni, us, bio)}
        ortak = dict(satir_hash=h(yeni), hedef_tablo=tablo, sozluk_turu='tani', makale_id='M-1',
                     document_id=DOC, aday_metni=yeni['klinik_bilgi_en'], kanit_cumle=kanit, sayfa=1,
                     sayfa_bitis=1, baglam='study_finding', olumsuzluk='olumlu')
        liste = {'bicim': 'normal-sozluk-kurtarma-eslesme-v1', 'bekleyen_bilesenler': [],
                 'eslesmeler': [dict(ortak, sozluk_id=1, kanit_bicimi='ECG', durum='mevcut_iliski', mevcut_satir_no=[1]),
                                dict(ortak, sozluk_id=2, kanit_bicimi='ultrasound', durum='potansiyel'),
                                dict(ortak, sozluk_id=3, kanit_bicimi='cardiac biomarkers', durum='potansiyel')]}
        out = bilesenleri_ekle(base, sozluk(voc), adaylar, MAKALE, {DOC: {1: kanit}}, liste,
                               {'bicim': 'normal-iliski-bilesen-karar-v1', 'kararlar': []})
        self.assertEqual(base, before)
        self.assertEqual(out['satirlar'][tablo][0], base['satirlar'][tablo][0])
        self.assertEqual([(r['satir_no'], r['tani_id']) for r in out['satirlar'][tablo]], [(1, 1), (2, 2), (3, 3)])
        self.assertEqual([(r['satir_hash'], r['bilesen']['sozluk_id']) for r in out['eslesme'][1:]],
                         [(h(yeni), 2), (h(yeni), 3)])


class ArticleDiseaseTests(unittest.TestCase):
    def test_several_diseases_in_one_article_each_from_its_own_candidate(self):
        af = aday('tani', 'atrial fibrillation', 'Atrial fibrillation is the most common arrhythmia.', sayfa=2)
        ht = aday('tani', 'hypertension', 'Hypertension is a major risk factor.', sayfa=1)
        ex = aday('tani', 'heart failure', 'Patients with heart failure were excluded.', baglam='exclusion_criterion', sayfa=3)
        out = kur([af, ht, ex], {'hastalik': [(1, 'Atrial fibrillation', AF_FORMS, [af]), (2, 'Hypertension', HT_FORMS, [ht]),
                                              (4, 'Heart failure', HF_FORMS, [ex])]})
        rows = out['satirlar']['makale_hastalik']
        self.assertEqual([(r['satir_no'], r['hastalik_id'], r['baglam']) for r in rows],
                         [(1, 2, 'çalışma bulgusu'), (2, 1, 'çalışma bulgusu'), (3, 4, 'dışlama ölçütü')])  # sayfa sırası
        self.assertEqual({e['satir_hash'] for e in out['eslesme']}, {h(af), h(ht), h(ex)})

    def test_negated_disease_mention_not_written_as_article_disease(self):
        neg = aday('tani', 'atrial fibrillation', 'No patient developed atrial fibrillation during follow-up.')
        out = kur([neg], {'hastalik': [(1, 'Atrial fibrillation', AF_FORMS, [neg])]})
        self.assertEqual(out['satirlar']['makale_hastalik'], [])
        self.assertIn('kendi_varlik_olumsuz', neden(out, neg))

    def test_duplicate_rows_are_not_repeated(self):
        k = 'Atrial fibrillation (AFib) increases stroke risk.'
        a1 = aday('tani', 'Atrial fibrillation', k)
        a2 = aday('tani', 'AFib', k)
        out = kur([a1, a2], {'hastalik': [(1, 'Atrial fibrillation', AF_FORMS, [a1, a2])]})
        self.assertEqual(len(out['satirlar']['makale_hastalik']), 1)
        self.assertIn('tekrar', neden(out, a2))


class DiseaseLinkTests(unittest.TestCase):
    def tedavi(self, metin, kanit, **kw):
        c = aday('tedavi', metin, kanit, **kw)
        return c, kur([c], {'hastalik': hastaliklar(), 'tedavi': [(10, 'Anticoagulation', ['anticoagulation', 'statins',
                                                                                            'beta-blockers'], [c])]})

    def test_single_supported_disease_in_same_clause(self):
        c, out = self.tedavi('statins', 'Statins reduce events in patients with coronary artery disease.')
        self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 3)

    def test_two_diseases_in_same_evidence_left_null(self):
        c, out = self.tedavi('beta-blockers', 'Beta-blockers are used in atrial fibrillation and hypertension.')
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])
        self.assertIn('birden_fazla_hastalik', neden(out, c))

    def test_wrong_treatment_disease_pair_not_created(self):
        c, out = self.tedavi('statins', 'In CAD, statins reduce events; anticoagulation is used for atrial fibrillation.')
        self.assertNotEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 1)       # statin -> AF değil
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])           # iki hastalık: belirsiz

    def test_disease_only_in_other_clause_or_elsewhere_is_insufficient(self):
        c, out = self.tedavi('statins', 'Statins were prescribed at discharge, but heart failure was common.')
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])
        self.assertIn('farkli_yan_cumle', neden(out, c))
        c, out = self.tedavi('statins', 'Statins were prescribed at discharge.')
        self.assertIn('kanitta_hastalik_yok', neden(out, c))

    def test_comparison_negation_and_exclusion(self):
        c, out = self.tedavi('anticoagulation', 'Anticoagulation in patients with versus without atrial fibrillation.')
        self.assertIn('karsilastirma', neden(out, c))
        c, out = self.tedavi('anticoagulation', 'Anticoagulation was given to patients without atrial fibrillation.')
        self.assertIn('olumsuz_ifade', neden(out, c))
        c, out = self.tedavi('anticoagulation', 'Anticoagulation in patients with atrial fibrillation.', baglam='exclusion_criterion')
        self.assertIn('dislama_olcutu', neden(out, c))
        self.assertTrue(all(r['hastalik_id'] is None for r in out['satirlar']['hastalik_tedavi']))

    def test_abbreviation_defined_in_article_and_dictionary_synonym(self):
        defin = aday('tani', 'coronary artery disease', 'Coronary artery disease (CAD) is common.')
        c = aday('tedavi', 'statins', 'Statins are recommended in CAD patients.')
        syn = aday('tedavi', 'anticoagulation', 'Anticoagulation is indicated in AFib.')
        voc = {'hastalik': [(1, 'Atrial fibrillation', AF_FORMS, []), (3, 'Coronary artery disease', ['coronary artery disease'], [defin])],
               'tedavi': [(10, 'Statins', ['statins'], [c]), (11, 'Anticoagulation', ['anticoagulation'], [syn])]}
        out = kur([defin, c, syn], voc)
        rows = {r['tedavi_id']: r['hastalik_id'] for r in out['satirlar']['hastalik_tedavi']}
        self.assertEqual(rows, {10: 3, 11: 1})                        # CAD makalede tanımlı kısaltma; AFib sözlük biçimi
        lower = aday('tedavi', 'statins', 'Statins and cad were discussed.')
        out = kur([defin, lower], {**voc, 'tedavi': [(10, 'Statins', ['statins'], [lower])]})
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])   # kısaltma büyük / küçük harf duyarlı

    def test_patient_group_label_resolves_comparison_table_cells(self):
        cell = aday('olcum', 'Troponin', 'Troponin | 14.2 | 9.1', kanit_turu='tablo', hasta_grubu='Atrial fibrillation',
                    deger='14.2', unit='ng/L')
        non = aday('olcum', 'Troponin', 'Troponin | 14.2 | 9.1', kanit_turu='tablo', hasta_grubu='Non-atrial fibrillation',
                   deger='9.1', unit='ng/L')
        out = kur([cell, non], {'hastalik': hastaliklar()})
        rows = sorted(out['satirlar']['sonuc'], key=lambda r: r['deger'])
        self.assertEqual([(r['deger'], r['hastalik_id']) for r in rows], [('14.2', 1), ('9.1', None)])
        self.assertIn('karsilastirma_grubu_olumsuz', neden(out, non))

    def test_wrong_diagnosis_disease_pair_not_created(self):
        echo = aday('teshis_yontemi', 'Echocardiography', 'Echocardiography assesses heart failure, whereas ECG detects atrial fibrillation.')
        out = kur([echo], {'hastalik': hastaliklar(), 'tani': [(20, 'Echocardiography', ['Echocardiography'], [echo])]})
        row = out['satirlar']['hastalik_tani'][0]
        self.assertNotEqual(row['hastalik_id'], 1)
        self.assertIsNone(row['hastalik_id'])
        ok = aday('teshis_yontemi', 'Coronary angiography', 'Coronary angiography was performed in patients with CAD.')
        out = kur([ok], {'hastalik': hastaliklar(), 'tani': [(21, 'Coronary angiography', ['Coronary angiography'], [ok])]})
        self.assertEqual(out['satirlar']['hastalik_tani'][0]['hastalik_id'], 3)


class OutcomeTests(unittest.TestCase):
    def test_values_units_ci_p_preserved_and_unit_not_lost(self):
        c = aday('olcum', 'hs-troponin I', 'hs-troponin I | 14.2 (11.0–18.5) | <0.001', kanit_turu='tablo',
                 deger='14.2 (11.0–18.5)', unit='ng/L', p='<0.001', ci95='11.0–18.5', etki_turu='oran / yuzde')
        out = kur([c], {'hastalik': hastaliklar()})
        r = out['satirlar']['sonuc'][0]
        self.assertEqual((r['deger'], r['ci95'], r['p']), ('14.2 (11.0–18.5)', '11.0–18.5', '<0.001'))
        self.assertTrue(r['olcut'].endswith('(ng/L)'))
        self.assertEqual(r['etki_turu'], 'oran / yüzde')
        self.assertEqual((r['yon'], r['tedavi_id'], r['tani_id'], r['hastalik_id']), (None, None, None, None))

    def test_treatment_and_diagnosis_outcome_links_only_when_supported(self):
        ok = aday('klinik_sonuc', 'Warfarin reduced stroke', 'Warfarin reduced stroke in atrial fibrillation (HR 0.36).',
                  deger='0.36', etki_turu='HR')
        neg = aday('klinik_sonuc', 'stroke rates were higher', 'Patients not receiving warfarin had higher stroke rates.')
        absent = aday('klinik_sonuc', 'mortality was 5%', 'Mortality was 5% at one year.', deger='5%')
        test = aday('olcum', 'Sensitivity', 'Delta hs-TnI | 85.0 |', kanit_turu='tablo', mudahale_en='Delta hs-TnI',
                    deger='85.0', outcome_type='tanısal performans')
        out = kur([ok, neg, absent, test], {'hastalik': hastaliklar(),
                                           'tedavi': [(30, 'Warfarin', ['warfarin'], [ok, neg, absent])],
                                           'tani': [(40, 'Delta hs-TnI', ['Delta hs-TnI'], [test])]})
        by = {r['kanit_cumle']: r for r in out['satirlar']['sonuc']}
        self.assertEqual((by[ok['kanit_cumle']]['tedavi_id'], by[ok['kanit_cumle']]['hastalik_id']), (30, 1))
        self.assertIsNone(by[neg['kanit_cumle']]['tedavi_id'])
        self.assertIn('kendi_varlik_olumsuz', neden(out, neg))     # tedavi_null: olumsuz bahis
        self.assertIsNone(by[absent['kanit_cumle']]['tedavi_id'])
        self.assertEqual(by[test['kanit_cumle']]['tani_id'], 40)

    def test_fields_without_evidence_stay_null(self):
        t = aday('tedavi', 'apixaban', 'Apixaban was given to patients with atrial fibrillation.')
        d = aday('tani_kriteri', 'troponin above the 99th percentile', 'MI requires troponin above the 99th percentile.')
        s = aday('semptom', 'palpitations', 'Palpitations are typical of atrial fibrillation.')
        out = kur([t, d, s], {'hastalik': hastaliklar(), 'tedavi': [(10, 'Apixaban', ['apixaban'], [t])],
                              'tani': [(20, 'Troponin', ['troponin'], [d])], 'semptom': [(50, 'Palpitations', ['palpitations'], [s])]})
        td = out['satirlar']['hastalik_tedavi'][0]
        self.assertEqual((td['rol'], td['doz'], td['yol'], td['sure']), (None, None, None, None))
        tn = out['satirlar']['hastalik_tani'][0]
        self.assertEqual((tn['olcut'], tn['ajan']), ('troponin above the 99th percentile', None))
        sm = out['satirlar']['hastalik_semptom'][0]
        self.assertEqual((sm['iliski'], sm['hastalik_id']), (None, 1))


class IdentityAndSchemaTests(unittest.TestCase):
    def test_missing_dictionary_id_and_unverified_article(self):
        s = aday('semptom', 'dyspnea', 'Dyspnea was reported.')
        out = kur([s], {'hastalik': hastaliklar()})
        self.assertEqual(out['satirlar']['hastalik_semptom'], [])
        self.assertIn('sozluk_id_yok', neden(out, s))
        out = kur([s], {'hastalik': hastaliklar()}, makale={})
        self.assertIn('makale', neden(out, s))
        other = aday('diger', 'age', 'Mean age was 64 years.')
        self.assertIn('hedef_tablo_yok', neden(kur([other], {'hastalik': hastaliklar()}), other))

    def test_rows_match_target_columns_exactly(self):
        t = aday('tani', 'atrial fibrillation', 'Atrial fibrillation (AF) was present in 30%.', sayfa=2, sayfa_bitis=3)
        o = aday('klinik_sonuc', 'AF was present in 30%', 'Atrial fibrillation (AF) was present in 30%.', deger='30%')
        out = kur([t, o], {'hastalik': hastaliklar(t)})
        for tablo, rows in out['satirlar'].items():
            for r in rows:
                self.assertEqual(list(r), [c['ad'] for c in SEMA[tablo]['sutunlar']])
                self.assertIsNone(R.satir_denetle(tablo, r, SEMA))
                self.assertEqual(r['makale_id'], 'M-1')
        self.assertEqual(out['satirlar']['makale_hastalik'][0]['kanit_sayfa'], '2, 3')

    def test_over_length_value_rejected_not_truncated(self):
        c = aday('klinik_sonuc', 'x' * 600, 'Evidence. ' + 'x' * 600)
        out = kur([c], {'hastalik': hastaliklar()})
        self.assertEqual(out['satirlar']['sonuc'], [])
        self.assertIn('sema', neden(out, c))

    def test_invalid_dictionary_refused(self):
        bad = sozluk({'hastalik': hastaliklar()})
        bad['hastalik'][1]['ad_tr'] = bad['hastalik'][0]['ad_tr']
        with self.assertRaises(R.IliskiHatasi):
            R.iliski_kur({DOC: []}, bad, MAKALE, {})

    def test_source_check_reused_when_pages_given(self):
        text = 'Atrial fibrillation (AF) was diagnosed in 40 patients.'
        meta = {'cikti_dizini': 'x', 'model': 'm', 'pdf': 'x.pdf', 'document_id': DOC}
        rec = dict(bilgi_turu='tani', baglam='study_finding', klinik_bilgi_en='Atrial fibrillation (AF)', kanit_cumle=text,
                   sayfa=1, kanit_turu='metin', kategoriler=['diseases'])
        cand = A.serializable(A.build_draft([rec], {1: text}, meta, [])['adaylar'][0])
        voc = {'hastalik': [(1, 'Atrial fibrillation', AF_FORMS, [cand])]}
        self.assertEqual(len(kur([cand], voc, sayfalar={DOC: {1: text}})['satirlar']['makale_hastalik']), 1)
        out = kur([cand], voc, sayfalar={DOC: {1: 'Unrelated page text.'}})
        self.assertEqual(out['satirlar']['makale_hastalik'], [])
        self.assertIn('kaynak_dogrulamasi', neden(out, cand))

    def test_row_numbers_restart_per_article(self):
        a1 = aday('tani', 'hypertension', 'Hypertension was common.')
        a2 = aday('tani', 'hypertension', 'Hypertension was frequent.')
        voc = sozluk({'hastalik': hastaliklar()})
        voc['hastalik'][1]['kaynak_adaylar'] = [h(a1), h(a2, DOC2)]
        out = R.iliski_kur({DOC: [a1], DOC2: [a2]}, voc, MAKALE, {h(a1): durum(a1), h(a2, DOC2): durum(a2)})
        self.assertEqual(sorted((r['makale_id'], r['satir_no']) for r in out['satirlar']['makale_hastalik']),
                         [('M-1', 1), ('M-2', 1)])


class ValidationGateTests(unittest.TestCase):
    """Aşama 3: mevcut doğrulama sonuçları satıra girişi belirler; aday ile doğrulanmış kayıt ayrımı korunur."""

    def test_only_accepted_candidates_enter_and_reasons_are_traced(self):
        cs = [aday('tani', 'hypertension', f'Hypertension was reported in study {i}.') for i in range(6)]
        voc = {'hastalik': [(2, 'Hypertension', HT_FORMS, cs)]}
        dur = {h(cs[0]): durum(cs[0]), h(cs[1]): durum(cs[1], det='basarisiz'), h(cs[2]): durum(cs[2], det='belirsiz'),
               h(cs[3]): durum(cs[3], sem='kaynakla_celisiyor'), h(cs[4]): durum(cs[4], sem='kismen_destekleniyor')}
        dog = {k: v for k, v in dur.items()}
        out = R.iliski_kur({DOC: cs}, sozluk(voc), MAKALE, dog)          # cs[5]: doğrulama sonucu yok
        self.assertEqual([e['satir_hash'] for e in out['eslesme']], [h(cs[0])])
        acc = out['eslesme'][0]
        self.assertEqual((acc['karar'], acc['dogrulama']['deterministik'], acc['dogrulama']['semantik']), ('kabul', 'gecti', None))
        got = {r['satir_hash']: (r['asama'], r['karar']) for r in out['inceleme']}
        self.assertEqual(got[h(cs[1])], ('dogrulama_ret', 'ret'))
        self.assertEqual(got[h(cs[2])], ('dogrulama_belirsiz', 'belirsiz'))
        self.assertEqual(got[h(cs[3])], ('dogrulama_ret', 'ret'))
        self.assertEqual(got[h(cs[4])], ('dogrulama_belirsiz', 'belirsiz'))
        self.assertEqual(got[h(cs[5])], ('dogrulama_yok', 'belirsiz'))
        self.assertEqual(out['ozet']['karar'], {'ret': 2, 'belirsiz': 3})

    def test_status_loader_reuses_existing_reports_and_semantic_results(self):
        import json
        import tempfile
        from pathlib import Path
        from src import rag_dogrulama as V
        text = 'Atrial fibrillation (AF) was diagnosed in 40 patients.'
        meta = {'cikti_dizini': 'x', 'model': 'm', 'pdf': 'x.pdf', 'document_id': DOC}
        rec = dict(bilgi_turu='tani', baglam='study_finding', klinik_bilgi_en='Atrial fibrillation (AF)', kanit_cumle=text,
                   sayfa=1, kanit_turu='metin', kategoriler=['diseases'])
        draft = A.build_draft([rec], {1: text}, meta, [])
        report = V.verify([rec], draft, {1: text}, DOC)
        key = report['kayitlar'][0]['kayit_kimligi']
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'x.dogrulama.json').write_text(V.dumps(report), encoding='utf-8')
            sem = Path(tmp) / 'sonuclar.json'
            sem.write_text(json.dumps({'sonuclar': [{'kimlik': key, 'durum': 'tamamlandi', 'karar': 'destekleniyor', 'belge': DOC},
                                                    {'kimlik': 'z' * 64, 'durum': 'tamamlandi', 'karar': 'belirsiz'}]}),
                           encoding='utf-8')
            dur = R.dogrulama_durumlari([tmp], sem)
        self.assertEqual(set(dur), {key})
        self.assertEqual((dur[key]['deterministik'], dur[key]['semantik'], dur[key]['insan']),
                         (report['kayitlar'][0]['genel_sonuc'], 'destekleniyor', None))
        self.assertIn('kaynak_kanit', dur[key]['kontroller'])

    def test_group_label_needs_verified_cell_binding_and_page_text(self):
        cell = aday('olcum', 'Troponin', 'Troponin | 14.2 | 9.1', kanit_turu='tablo', hasta_grubu='Atrial fibrillation',
                    deger='14.2', unit='ng/L')
        out = kur([cell], {'hastalik': hastaliklar()}, durumlar={h(cell): durum(cell, tablo_hucre='belirsiz')})
        self.assertEqual(out['ozet']['satir']['sonuc'], 0)                 # kontrol genel sonuçla çelişiyor: kabul edilmez
        self.assertIn('dogrulama_belirsiz', neden(out, cell))
        out = kur([cell], {'hastalik': hastaliklar()}, durumlar={h(cell): durum(cell, tablo_hucre='uygulanamaz')})
        self.assertIsNone(out['satirlar']['sonuc'][0]['hastalik_id'])
        self.assertIn('hasta_grubu_hucre_bagi_dogrulanmadi', neden(out, cell))
        page = 'Table 1 | Atrial fibrillation | Control\nTroponin | 14.2 | 9.1'
        with mock.patch('src.rag_aktarim.source_check', return_value=None):
            out = kur([cell], {'hastalik': hastaliklar()}, sayfalar={DOC: {1: page}})
            self.assertEqual(out['satirlar']['sonuc'][0]['hastalik_id'], 1)
            out = kur([cell], {'hastalik': hastaliklar()}, sayfalar={DOC: {1: 'Troponin | 14.2 | 9.1'}})
            self.assertIn('hasta_grubu_sayfada_yok', neden(out, cell))

    def test_extracted_fact_text_alone_is_not_evidence(self):
        c = aday('tedavi', 'statins for atrial fibrillation', 'Statins were prescribed at discharge.')
        out = kur([c], {'hastalik': hastaliklar(), 'tedavi': [(10, 'Statins', ['statins'], [c])]})
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])
        self.assertIn('bilgi_metni_kanitta_desteklenmiyor', neden(out, c))

    def test_several_diseases_kept_only_when_existing_clause_check_attributes_reliably(self):
        k = 'In coronary artery disease, statins reduce events; anticoagulation is used for atrial fibrillation.'
        c = aday('tedavi', 'statins', k)
        voc = {'hastalik': hastaliklar(), 'tedavi': [(10, 'Statins', ['statins'], [c])]}
        self.assertIsNone(kur([c], voc)['satirlar']['hastalik_tedavi'][0]['hastalik_id'])           # belirsiz: NULL
        out = kur([c], voc, durumlar={h(c): durum(c, klinik_iliski='gecti')})
        self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 3)                  # CAD, AF değil
        self.assertEqual(out['eslesme'][0]['baglantilar']['hastalik'], 'kanit_yan_cumlesi+klinik_iliski')
        both = aday('tedavi', 'beta-blockers', 'Beta-blockers are used in atrial fibrillation and hypertension.')
        out = kur([both], {'hastalik': hastaliklar(), 'tedavi': [(11, 'Beta-blockers', ['beta-blockers'], [both])]},
                  durumlar={h(both): durum(both, klinik_iliski='gecti')})
        self.assertIsNone(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'])                    # aynı yan cümlede iki

    def test_outcome_entity_link_requires_supported_relationship(self):
        comp = aday('klinik_sonuc', 'Warfarin versus aspirin reduced stroke', 'Warfarin versus aspirin reduced stroke by 40%.')
        far = aday('klinik_sonuc', 'Stroke was reduced by 40%', 'Warfarin was available; stroke was reduced by 40%.')
        unsure = aday('klinik_sonuc', 'Warfarin reduced stroke', 'Warfarin reduced stroke by 40%.')
        voc = {'hastalik': hastaliklar(), 'tedavi': [(30, 'Warfarin', ['warfarin'], [comp, far, unsure])]}
        out = kur([comp, far, unsure], voc, durumlar={h(unsure): durum(unsure, klinik_iliski='belirsiz')})
        self.assertEqual(out['ozet']['satir']['sonuc'], 2)
        self.assertIn('dogrulama_belirsiz', neden(out, unsure))            # klinik_iliski belirsiz: satıra girmez
        self.assertIn('karsilastirma', neden(out, comp))
        self.assertIn('farkli_yan_cumle', neden(out, far))
        self.assertTrue(all(r['tedavi_id'] is None for r in out['satirlar']['sonuc']))
        cell = aday('olcum', 'Sensitivity', 'Delta hs-TnI | 85.0 |', kanit_turu='tablo', mudahale_en='Delta hs-TnI', deger='85.0')
        voc = {'hastalik': hastaliklar(), 'tani': [(40, 'Delta hs-TnI', ['Delta hs-TnI'], [cell])]}
        out = kur([cell], voc, durumlar={h(cell): durum(cell, tablo_hucre='uygulanamaz')})
        self.assertIn('tablo_hucre_dogrulanmadi', neden(out, cell))

    def test_transfer_audit_and_long_measure_name(self):
        c = aday('olcum', 'Age', 'Age | 64 (53-74)', kanit_turu='tablo', deger='64 (53-74)', unit='years', hasta_grubu='Total',
                 p='0.02', ci95='53-74')
        good = {'deger': '64 (53-74)', 'ci95': '53-74', 'p': '0.02', 'olcut': 'Age — Total (years)', 'kanit_cumle': c['kanit_cumle'],
                'kanit_sayfa': '1'}
        self.assertIsNone(R.aktarim_denetle(c, good))
        for k, v, want in (('deger', '64', 'deger değişti'), ('olcut', 'Age — Total', 'birim kayboldu'),
                           ('olcut', 'Age (years)', 'hasta_grubu kayboldu'), ('kanit_sayfa', '2', 'kanıt / sayfa')):
            self.assertIn(want, R.aktarim_denetle(c, dict(good, **{k: v})))
        long = aday('klinik_sonuc', 'x' * 510, 'Evidence. ' + 'x' * 510)
        out = kur([long], {'hastalik': hastaliklar()})
        msg = [r['neden'] for r in out['inceleme'] if r['satir_hash'] == h(long) and r['asama'] == 'sema'][0]
        self.assertIn('kırpma yapılmaz', msg)
        short = dict(long, sonuc_olcutu_tr='Composite outcome')
        out = kur([short], {'hastalik': hastaliklar()})
        self.assertEqual(out['satirlar']['sonuc'][0]['olcut'], 'Composite outcome')       # mevcut kısa ölçüt adı


class ClauseAndAbbreviationContextTests(unittest.TestCase):
    """Yerel yan cümle sınırı (ondalık / kısaltma noktası), parantez içi karşılaştırma ve kısaltma bağlamı."""

    def olumsuz(self, metin, forms):
        return [b[3] for b in R.bahisler(metin, {1: forms})]

    def test_abbreviation_suffix_and_era_do_not_support_relation(self):
        for metin, form in (('Benefits of pLAAO in OAC-ineligible patients are unknown.', 'OAC'),
                            ('OAC-intolerant patients were referred.', 'OAC'),
                            ('CS is the leading cause of death in patients with MI in the PCI era.', 'PCI'),
                            ('Outcomes improved during the PCI period.', 'PCI')):
            self.assertEqual(self.olumsuz(metin, [form]), [True], metin)

    def test_legitimate_hyphenated_abbreviations_are_kept(self):
        for metin, form in (('Revascularization was lower in the FFR-guided group.', 'FFR'),
                            ('Even CMR-derived coronary flow reserve has a prognostic role.', 'CMR'),
                            ('Enzyme release in the 1S-PCI group was lower.', 'PCI'),
                            ('Stage 2, pre-AF, is defined by risk factors.', 'AF'),
                            ('The post-PCI medical treatment approach matters.', 'PCI'),
                            ('OAC-treated patients had fewer strokes.', 'OAC')):
            self.assertEqual(self.olumsuz(metin, [form]), [False], metin)

    def test_absent_after_disease_is_negation_present_is_not(self):
        self.assertEqual(self.olumsuz('||Delta hs TropI (0-1)h ±20%|75.4%|AMI Absent|94|0|100.0%|', ['AMI']), [True])
        self.assertEqual(self.olumsuz('|1|Delta hs TropI (0-3)h ±20%|72.1%|AMI Present|20|0|0.0%|', ['AMI']), [False])
        self.assertEqual(self.olumsuz('Atrial fibrillation was absent at baseline.', AF_FORMS), [True])

    def test_decimal_point_is_not_a_clause_boundary(self):
        self.assertEqual(self.olumsuz('There was no reduction in mortality with HR 0.36 in heart failure patients.',
                                      HF_FORMS), [True])
        text = 'Atrial fibrillation (HR 0.36, 95% CI 0.2-0.6) was associated with stroke.'
        self.assertEqual(R._yan_cumle(text, 0), (0, len(text) - 1))
        self.assertEqual(R._yan_cumle('Statins were given; AF was rare.', 0), (0, 18))    # diğer sınırlar aynı

    def test_outcome_after_decimal_and_abbreviation_dot_links_disease(self):
        for kanit in ('Statins reduced events (HR 0.75, 95% CI 0.61-0.92) in coronary artery disease.',
                      'Smith et al. reported that statins reduce events in coronary artery disease.'):
            c, out = DiseaseLinkTests.tedavi(self, 'statins', kanit)
            self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 3, kanit)

    def test_parenthetical_comparison_without_disease_arm_does_not_block(self):
        kanit = ('In the PRECOMBAT (Premier of Randomized Comparison of Bypass Surgery vs. Angioplasty Using '
                 'Sirolimus-Eluting Stent in Patients with Left Main Coronary Artery Disease) trial, statins were '
                 'non-inferior (cumulative event rate, 8.7% vs. 6.7%).')
        c, out = DiseaseLinkTests.tedavi(self, 'statins', kanit)
        self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 3)
        kanit = ('Even though anticoagulation was initiated in patients with atrial fibrillation, there was no '
                 'difference in stroke (0.88 events [95% CI, 0.68-1.12] vs the control group, 1.09 events).')
        c, out = DiseaseLinkTests.tedavi(self, 'anticoagulation', kanit)
        self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 1)

    def test_comparisons_with_entity_arm_still_block(self):
        c, out = DiseaseLinkTests.tedavi(self, 'anticoagulation',
                                         'Anticoagulation reduced stroke (with versus without atrial fibrillation).')
        self.assertIn('karsilastirma', neden(out, c))
        c, out = DiseaseLinkTests.tedavi(self, 'statins',
                                         'Statins vs. placebo reduced events in coronary artery disease.')
        self.assertIn('karsilastirma', neden(out, c))                  # parantez dışı: önceki kural
        r = aday('klinik_sonuc', 'Stroke was similar in patients randomized to warfarin',
                 'Stroke was similar in patients randomized to warfarin (0.9 events vs the control group, 1.1 events).')
        out = kur([r], {'hastalik': hastaliklar(), 'tedavi': [(30, 'Warfarin', ['warfarin'], [r])]})
        self.assertIsNone(out['satirlar']['sonuc'][0]['tedavi_id'])    # parantez warfarin'e bağlı: kol
        self.assertIn('karsilastirma', neden(out, r))

    def test_outcome_treatment_link_removed_for_ineligible_and_era(self):
        for kanit in ('Evidence on pLAAO is limited in OAC-ineligible patients.',
                      'Cardiogenic shock is the leading cause of death in the OAC era.'):
            r = aday('klinik_sonuc', kanit.rstrip('.'), kanit)
            out = kur([r], {'hastalik': hastaliklar(), 'tedavi': [(53, 'Oral anticoagulants', ['OAC'], [r])]})
            self.assertIsNone(out['satirlar']['sonuc'][0]['tedavi_id'], kanit)
            self.assertIn('kendi_varlik_olumsuz', neden(out, r))
        ok = aday('klinik_sonuc', 'Stroke was lower in OAC-treated patients', 'Stroke was lower in OAC-treated patients.')
        out = kur([ok], {'hastalik': hastaliklar(), 'tedavi': [(53, 'Oral anticoagulants', ['OAC'], [ok])]})
        self.assertEqual(out['satirlar']['sonuc'][0]['tedavi_id'], 53)

    def test_negative_evaluation_for_disease_is_negation(self):
        self.assertEqual(self.olumsuz('Testing after a negative or inconclusive evaluation for atrial fibrillation, '
                                      'CCTA is useful.', AF_FORMS), [True])
        self.assertEqual(self.olumsuz('Patients had a negative work-up for AFib.', AF_FORMS), [True])
        self.assertEqual(self.olumsuz('Evaluation for atrial fibrillation was performed.', AF_FORMS), [False])

    def test_comparing_treatment_with_comparator_does_not_link_comparator(self):
        r = aday('klinik_sonuc', 'pLAAO was approved based on trials comparing pLAAO with warfarin',
                 'pLAAO was approved based on trials comparing pLAAO with warfarin in eligible patients.')
        out = kur([r], {'hastalik': hastaliklar(), 'tedavi': [(70, 'Warfarin', ['warfarin'], [r])]})
        self.assertIsNone(out['satirlar']['sonuc'][0]['tedavi_id'])
        self.assertIn('karsilastirma', neden(out, r))

    def test_composite_outcome_component_is_not_patient_disease(self):
        r = aday('klinik_sonuc', 'no difference occurred in the primary outcome',
                 'In the TRIAL, no difference occurred in the primary outcome (composite of death and nonfatal atrial '
                 'fibrillation) as well as in event rates.')
        out = kur([r], {'hastalik': hastaliklar()})
        self.assertIsNone(out['satirlar']['sonuc'][0]['hastalik_id'])
        self.assertIn('bilesik_sonlanim_bileseni', neden(out, r))
        c, out = DiseaseLinkTests.tedavi(self, 'statins', 'Statins reduced the composite of death, hypertension or stroke '
                                                          'in patients with coronary artery disease.')
        self.assertEqual(out['satirlar']['hastalik_tedavi'][0]['hastalik_id'], 3)   # bileşen ayrılır, hasta grubu kalır

    def test_absent_patient_group_and_cell_not_linked_present_linked(self):
        absent = aday('olcum', 'Troponin', '|Troponin|46.3|22.5|<0.001|', kanit_turu='tablo',
                      hasta_grubu='Atrial fibrillation Absent (n=94)', deger='22.5', unit='ng/L')
        present = aday('olcum', 'Troponin', '|Troponin|46.3|22.5|<0.001|', kanit_turu='tablo',
                       hasta_grubu='Atrial fibrillation Present (n=20)', deger='46.3', unit='ng/L')
        cell = aday('olcum', 'Delta troponin ±20%', '||Delta troponin ±20%|75.4%|AFib Absent|94|0|100.0%|',
                    kanit_turu='tablo', deger='94')
        out = kur([absent, present, cell], {'hastalik': hastaliklar()})
        rows = {r['deger']: r['hastalik_id'] for r in out['satirlar']['sonuc']}
        self.assertEqual(rows, {'22.5': None, '46.3': 1, '94': None})
        self.assertIn('karsilastirma_grubu_olumsuz', neden(out, absent))
        self.assertIn('olumsuz_ifade', neden(out, cell))


class RecoveryTests(unittest.TestCase):
    def test_negation_boundaries(self):
        for text, term, negated in (
            ('When CAD was excluded, imaging detected fibrosis', 'fibrosis', False),
            ('In patients with no known CAD, CCTA is effective', 'CCTA', False),
            ('In patients without CAD, no fibrosis was detected', 'fibrosis', True),
            ('Patients without CAD on anticoagulation were followed', 'anticoagulation', False),
            ('The patient has not been on anticoagulation', 'anticoagulation', True),
            ('When CAD was excluded, imaging detected fibrosis', 'CAD', True),
        ):
            with self.subTest(text=text, term=term):
                start = text.index(term)
                self.assertEqual(R._olumsuz(text, start, start + len(term)), negated)

    def test_statistics_require_single_local_evidence(self):
        metin = 'mortality was lower (aHR, 0.84; 95% CI, 0.61–0.95; p<0.05)'
        c = dict(klinik_bilgi_en=metin, kanit_cumle=metin, kanit_turu='metin')
        self.assertEqual(R._istatistik(c, {}), dict(etki_turu='HR', deger='0.84', ci95='0.61–0.95', p='<0.05'))
        for text in ('survival score 1 or 2', 'p=0.02 for mortality and p=0.05 for stroke', 'AUC=0.72, p<001'):
            c.update(klinik_bilgi_en=text, kanit_cumle=text)
            self.assertNotIn('p', R._istatistik(c, {}))
        self.assertEqual(R._istatistik(dict(c, kanit_turu='tablo'), {}), {})
        self.assertEqual(R._istatistik(dict(c, kanit_cumle='other finding AUC=0.72'), {}), {})


class ReviewListTests(unittest.TestCase):
    def setUp(self):
        self.r = aday('klinik_sonuc', 'Warfarin reduced stroke in atrial fibrillation',
                      'Warfarin reduced stroke in atrial fibrillation.')
        self.voc = {'hastalik': hastaliklar(), 'tedavi': [(30, 'Warfarin', ['warfarin'], [self.r])]}
        self.out = kur([self.r], self.voc)
        self.belge = {h(self.r): DOC}

    def liste(self, **kw):
        k = {'satir_hash': h(self.r), 'tablo': 'sonuc', 'alan': 'tedavi_id', 'mevcut': 30, 'gerekce': 'test'}
        k.update(kw)
        return {'bicim': R.INCELEME_BICIMI, 'kayitlar': [k]}

    def test_listed_field_becomes_null_with_review_record(self):
        row = self.out['satirlar']['sonuc'][0]
        self.assertEqual((row['hastalik_id'], row['tedavi_id']), (1, 30))
        R.inceleme_uygula(self.out, self.liste(), self.belge, 'liste.json')
        self.assertEqual((row['hastalik_id'], row['tedavi_id']), (1, None))          # yalnız listedeki alan
        self.assertEqual(self.out['eslesme'][0]['baglantilar']['tedavi'], 'insan_incelemesi')
        self.assertEqual(neden(self.out, self.r), ['insan_incelemesi'])
        self.assertEqual(self.out['ozet']['inceleme_listesi'], {'dosya': 'liste.json', 'uygulanan': 1})
        self.assertEqual(len(self.out['satirlar']['sonuc']), 1)

    def test_unknown_hash_wrong_value_or_format_applies_nothing(self):
        for liste in (self.liste(satir_hash='f' * 64), self.liste(mevcut=31), self.liste(alan='deger', mevcut=None),
                      {**self.liste(), 'bicim': 'baska'}):
            out = copy.deepcopy(self.out)
            with self.assertRaises(R.IliskiHatasi):
                R.inceleme_uygula(out, liste, self.belge)
            self.assertEqual(out, self.out)


class SharedValueSetTests(unittest.TestCase):
    def test_mappings_produce_only_shared_values(self):
        self.assertEqual(set(R.BAGLAM.values()), set(NS.BAGLAM))
        self.assertTrue(set(R.ETKI_TURU.values()) <= set(NS.ETKI_TURU))
        self.assertTrue(R.ETKI_AYNI <= set(NS.ETKI_TURU))

    def test_row_with_value_outside_shared_set_rejected(self):
        t = aday('tani', 'atrial fibrillation', 'Atrial fibrillation (AF) was present in 30%.')
        o = aday('klinik_sonuc', 'AF was present in 30%', 'Atrial fibrillation (AF) was present in 30%.', deger='30%')
        out = kur([t, o], {'hastalik': hastaliklar(t)})
        row = out['satirlar']['sonuc'][0]
        self.assertIsNone(R.satir_denetle('sonuc', row, SEMA))
        for col, bad in (('baglam', 'study_finding'), ('etki_turu', 'oran / yuzde'), ('yon', 'notr / anlamsiz')):
            self.assertIn('ortak değer kümesinde yok', R.satir_denetle('sonuc', dict(row, **{col: bad}), SEMA))


GERCEK_V1 = NS.ROOT / 'data' / 'normal' / 'rag_kabul_adaylar.json'


def v1_dosyasi(adaylar, durumlar, makale=MAKALE):
    """Sentetik normal-aday-v1 içeriği (dışa aktarılan dosyanın yapısı)."""
    import json as _json
    kayitlar = []
    for doc, cands in adaylar.items():
        for i, c in enumerate(cands):
            hh = h(c, doc)
            kayitlar.append({'satir_hash': hh, 'document_id': doc, 'pdf': 'x.pdf', 'makale_id': makale[doc], 'aday_sirasi': i,
                             'bilgi_turu': c['bilgi_turu'], 'hedef_tablo': R.HEDEF.get(c['bilgi_turu']), 'sozluk_turu': None,
                             'dogrulama': durumlar[hh], 'aday': _json.loads(_json.dumps(c))})
    return {'bicim': NS.ADAY_BICIMI, 'aciklama': 'test', 'kaynak': {}, 'kapi': {},
            'belgeler': [{'document_id': d, 'pdf': 'x.pdf', 'makale_id': makale[d], 'aday': len(cs)} for d, cs in adaylar.items()],
            'sayilar': {'aday': len(kayitlar)}, 'adaylar': kayitlar}


class CandidateReaderTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.t = aday('tani', 'atrial fibrillation', 'Atrial fibrillation (AF) was present in 30%.')
        self.o = aday('klinik_sonuc', 'AF was present in 30%', 'Atrial fibrillation (AF) was present in 30%.', deger='30%',
                      taslak_notu='{"kaynak": "rag"}')
        self.s = aday('semptom', 'dyspnea', 'Dyspnea was reported.')
        self.durumlar = {h(c, d): durum(c) for c, d in ((self.t, DOC), (self.o, DOC), (self.s, DOC2))}
        self.durumlar[h(self.s, DOC2)]['semantik'] = 'destekleniyor'

    def tearDown(self):
        self.tmp.cleanup()

    def yaz(self, ad, data):
        import json as _json
        f = self.dir / ad
        f.write_text(_json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return f

    def test_v1_read_preserves_content_hash_and_validation(self):
        data = v1_dosyasi({DOC: [self.t, self.o], DOC2: [self.s]}, self.durumlar)
        f = self.yaz('birlesik.json', data)
        before = f.read_bytes()
        kume = R.aday_kumesi([f])
        self.assertEqual(kume['adaylar'], {DOC: [self.t, self.o], DOC2: [self.s]})
        self.assertEqual(kume['kayitlar'], data['adaylar'])                      # ek alanlar dahil aynen
        self.assertEqual(kume['dogrulama'], self.durumlar)
        self.assertEqual(kume['makale'], MAKALE)
        self.assertEqual(R.aday_dosyalari([f]), kume['adaylar'])
        self.assertEqual([A.satir_hash(k['document_id'], k['aday']) for k in kume['kayitlar']],
                         [k['satir_hash'] for k in data['adaylar']])
        self.assertEqual(f.read_bytes(), before)                                 # dosya değişmez

    def test_document_draft_format_still_supported(self):
        import json as _json
        d1 = self.yaz('a.taslak.json', {'pdf': 'a.pdf', 'document_id': DOC, 'adaylar': [self.t, self.t]})   # tekrar serbest
        self.yaz('b.taslak.json', {'pdf': 'b.pdf', 'document_id': DOC2, 'adaylar': [self.s]})
        self.assertEqual(R.aday_dosyalari([self.dir]), {DOC: [self.t, self.t], DOC2: [self.s]})
        kume = R.aday_kumesi([d1])
        self.assertEqual((kume['dogrulama'], kume['makale']), ({}, {}))
        self.assertEqual([k['satir_hash'] for k in kume['kayitlar']], [h(self.t)] * 2)
        self.assertEqual(_json.loads(d1.read_text(encoding='utf-8'))['adaylar'][0], self.t)

    def test_mixed_sources_and_conflicts(self):
        v = self.yaz('v.json', v1_dosyasi({DOC2: [self.s]}, self.durumlar))
        tas = self.yaz('a.taslak.json', {'pdf': 'a.pdf', 'document_id': DOC, 'adaylar': [self.t]})
        self.assertEqual(R.aday_dosyalari([tas, v]), {DOC: [self.t], DOC2: [self.s]})
        cift = self.yaz('c.taslak.json', {'pdf': 'c.pdf', 'document_id': DOC2, 'adaylar': [self.s]})
        with self.assertRaisesRegex(R.IliskiHatasi, 'aynı belge iki aday dosyasında'):
            R.aday_dosyalari([v, cift])

    def test_corrupt_v1_rejected(self):
        import copy as _copy
        base = v1_dosyasi({DOC: [self.t, self.o]}, self.durumlar)
        cases = []
        d = _copy.deepcopy(base); d['adaylar'][0]['aday']['kanit_cumle'] += ' x'; cases.append((d, 'satir_hash aday içeriğiyle'))
        d = _copy.deepcopy(base); d['adaylar'][1] = _copy.deepcopy(d['adaylar'][0]); cases.append((d, 'tekrar ediyor'))
        d = _copy.deepcopy(base); d['sayilar']['aday'] = 3; cases.append((d, 'aday sayıları'))
        d = _copy.deepcopy(base); d['belgeler'][0]['aday'] = 1; cases.append((d, 'aday sayıları'))
        d = _copy.deepcopy(base); d['adaylar'][0]['makale_id'] = 'M-9'; cases.append((d, 'belgeler listesiyle'))
        d = _copy.deepcopy(base); del d['adaylar'][0]['dogrulama']; cases.append((d, 'eksik alan'))
        d = _copy.deepcopy(base); d['bicim'] = 'normal-aday-v0'; cases.append((d, 'bilinmeyen aday biçimi'))
        cases.append(({'adaylar': []}, 'tanınmayan aday dosyası'))
        for i, (data, want) in enumerate(cases):
            with self.assertRaisesRegex(R.IliskiHatasi, want):
                R.aday_kumesi([self.yaz(f'bozuk{i}.json', data)])

    def test_cli_validation_sources(self):
        v = self.yaz('v.json', v1_dosyasi({DOC: [self.t]}, self.durumlar))
        tas = self.yaz('b.taslak.json', {'pdf': 'b.pdf', 'document_id': DOC2, 'adaylar': [self.s]})
        self.assertEqual(R.cli_dogrulama(R.aday_kumesi([v])), {h(self.t): self.durumlar[h(self.t)]})
        with self.assertRaisesRegex(R.IliskiHatasi, '--rapor gerekli'):
            R.cli_dogrulama(R.aday_kumesi([v, tas]))
        other = dict(self.durumlar[h(self.t)], deterministik='belirsiz')
        with mock.patch.object(R, 'dogrulama_durumlari', return_value={h(self.t): other}):
            with self.assertRaisesRegex(R.IliskiHatasi, 'raporlarla uyuşmuyor'):
                R.cli_dogrulama(R.aday_kumesi([v]), ['rapor'])
        with mock.patch.object(R, 'dogrulama_durumlari', return_value={h(self.s, DOC2): self.durumlar[h(self.s, DOC2)]}):
            got = R.cli_dogrulama(R.aday_kumesi([v, tas]), ['rapor'])
        self.assertEqual(set(got), {h(self.t), h(self.s, DOC2)})

    def test_cli_runs_directly_on_v1_file(self):
        import json as _json
        v = self.yaz('v.json', v1_dosyasi({DOC: [self.t, self.o]}, self.durumlar))
        sz = self.yaz('sozluk.json', sozluk({'hastalik': hastaliklar(self.t)}))
        cikti = self.dir / 'cikti.json'
        with mock.patch.object(NS, 'pdf_kimlikleri', return_value={DOC: 'x.pdf'}), \
                mock.patch.object(NS, 'dogrulanan_makaleler', return_value=([('M-1', DOC)], [])), \
                mock.patch('sys.stdout'):
            R.main(['kur', '--adaylar', str(v), '--sozluk', str(sz), '--cikti', str(cikti)])
        out = _json.loads(cikti.read_text(encoding='utf-8'))
        self.assertEqual(out['ozet']['satir']['makale_hastalik'], 1)
        self.assertEqual(out['ozet']['satir']['sonuc'], 1)
        self.assertEqual({e['satir_hash'] for e in out['eslesme']}, {h(self.t), h(self.o)})
        with mock.patch.object(NS, 'pdf_kimlikleri', return_value={DOC: 'x.pdf'}), \
                mock.patch.object(NS, 'dogrulanan_makaleler', return_value=([('M-2', DOC)], [])):
            with self.assertRaisesRegex(R.IliskiHatasi, 'PDF SHA-256 doğrulamasıyla eşleşmiyor'):
                R.main(['kur', '--adaylar', str(v), '--sozluk', str(sz), '--cikti', str(self.dir / 'c2.json')])

    @unittest.skipUnless(GERCEK_V1.exists(), 'yerel normal-aday-v1 dosyası yok')
    def test_real_v1_file_read_completely(self):
        import hashlib
        import json as _json
        before = hashlib.sha256(GERCEK_V1.read_bytes()).hexdigest()
        raw = _json.loads(GERCEK_V1.read_text(encoding='utf-8'))
        kume = R.aday_kumesi([GERCEK_V1])
        self.assertEqual(len(kume['kayitlar']), 1755)
        self.assertEqual(sum(map(len, kume['adaylar'].values())), 1755)
        self.assertEqual([k['satir_hash'] for k in kume['kayitlar']], [k['satir_hash'] for k in raw['adaylar']])
        self.assertEqual(len(kume['dogrulama']), 1755)
        self.assertEqual(kume['kayitlar'], raw['adaylar'])
        self.assertTrue(all(R.dogrulama_karari(d)[0] == 'kabul' for d in kume['dogrulama'].values()))
        self.assertEqual(hashlib.sha256(GERCEK_V1.read_bytes()).hexdigest(), before)


if __name__ == '__main__':
    unittest.main()
