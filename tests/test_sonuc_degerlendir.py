"""evaluation/sonuc_degerlendir.py: referans okuma, ölçütler ve referansın üretim yoluna sızmaması. Sentetik."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from evaluation import sonuc_degerlendir as E
from src.sonuc_cikarim import _kayit

DUMP = ("INSERT INTO `clinical_outcomes` VALUES ('Age','univariate OR 1.254 (95% CI 0.892-1.372), p=0.002',"
        "'study finding','Table 2 – Age','Makale A','5'),('Age','multivariate OR 0.852 (95% CI 0.542-0.915), p=0.679',"
        "'study finding','Table 2 – Age','Makale A','5'),('AF is common.',NULL,'literature',"
        "'Atrial fibrillation is common in older adults.','Makale A','1'),('Test – AUC','AUC 0.755 ± 0.072, p<0.001',"
        "'study finding','Table 3 – AUC','Makale A','6');\n")
SATIR = '|Age|1.254 (0.892-1.372)|0.002|0.852 (0.542-0.915)|0.679|'


class Referans(unittest.TestCase):
    def test_dump_okuma_ve_beklenen(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'r.sql'
            p.write_text(DUMP, encoding='utf-8')
            ref = E.referans_oku(p)
        self.assertEqual(len(ref), 4)
        self.assertIsNone(ref[2]['statistical_result'])
        self.assertEqual(E.beklenen(ref[0]), {'etki_turu': 'OR', 'deger': '1.254', 'ci95': '0.892-1.372', 'p': '0.002',
                                              'analiz': 'univariate'})
        self.assertEqual(E.beklenen(ref[3])['deger'], '0.755 ± 0.072')
        self.assertEqual(E.beklenen({'statistical_result': 'p=0.291'}), {'etki_turu': None, 'deger': None,
                                                                          'ci95': None, 'p': '0.291', 'analiz': None})


class Olcutler(unittest.TestCase):
    def test_kapsama_dogruluk_null_mukerrer(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'r.sql'
            p.write_text(DUMP, encoding='utf-8')
            ref = E.referans_oku(p)
        uni = _kayit('M', 'D', 5, 'tablo', SATIR, etken='Age', etki='OR', deger='1.254', ci95='0.892-1.372',
                     p='0.002', analiz='univariate')
        multi = _kayit('M', 'D', 5, 'tablo', SATIR, etken='Age', etki='OR', deger='0.852', ci95='0.542-0.915',
                       p='0.679', analiz=None)                       # analiz eksik -> alan doğruluğunda yanlış
        sayfalar = {'D': {1: 'Atrial fibrillation is common in older adults.', 5: SATIR}}
        r = E.degerlendir(ref, [uni, multi, dict(uni)], sayfalar=sayfalar,
                          manifestler=[{'sure_sn': 2.5, 'api_cagrisi': 7}])
        self.assertEqual(r['kaynak_belge'], {'Makale A': 'D'})
        self.assertEqual(r['kapsama']['istatistikli'], {'referans': 3, 'eslesen': 2, 'oran': 0.6667})
        self.assertEqual(r['alan_dogrulugu']['analiz'], {'dogru': 1, 'toplam': 2, 'oran': 0.5})
        self.assertEqual(r['alan_dogrulugu']['deger']['oran'], 1.0)
        self.assertEqual(r['mukerrer'], 1)
        self.assertEqual(r['kanit_dogrulugu'], 1.0)
        self.assertEqual((r['sure_sn'], r['api_cagrisi']), (2.5, 7))
        self.assertEqual(len(r['eslesmeyen_istatistikli_ornek']), 1)


    def test_parser_only_ve_rag_ayri_degerlendirilir(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'r.sql'
            p.write_text(DUMP, encoding='utf-8')
            ref = E.referans_oku(p)
            uni = _kayit('M', 'D', 5, 'tablo', SATIR, etken='Age', etki='OR', deger='1.254', ci95='0.892-1.372',
                         p='0.002', analiz='univariate')
            multi = _kayit('M', 'D', 5, 'tablo', SATIR, etken='Age', etki='OR', deger='0.852', ci95='0.542-0.915',
                           p='0.679', analiz='multivariate', kaynak='llm+ayristirici')
            for mod, kayitlar, cagri in (('ayristirici', [uni], 0), ('rag', [uni, multi], 3)):
                k = Path(d) / 'cikti' / mod / 'D'
                k.mkdir(parents=True)
                (k / 'kayitlar.json').write_text(json.dumps(kayitlar), encoding='utf-8')
                (k / 'manifest.json').write_text(json.dumps({'api_cagrisi': cagri, 'sure_sn': 1}), encoding='utf-8')
            r = E.modlari_degerlendir(ref, Path(d) / 'cikti', sayfalar={'D': {1: 'Atrial fibrillation is common in older adults.', 5: SATIR}})
        self.assertEqual(set(r), {'ayristirici', 'rag'})
        self.assertEqual((r['ayristirici']['kapsama']['istatistikli']['eslesen'], r['ayristirici']['api_cagrisi']),
                         (1, 0))
        self.assertEqual((r['rag']['kapsama']['istatistikli']['eslesen'], r['rag']['api_cagrisi']), (2, 3))
        self.assertEqual(r['rag']['kaynak']['kayit'], {'ayristirici': 1, 'llm+ayristirici': 1})


    def test_deger_ek_istatistik_ayrimi_bicim_farki(self):
        k = {'deger': '0.755', 'ek_istatistik': ['SE 0.072']}
        self.assertTrue(E.alan_dogru('deger', '0.755 ± 0.072', k))
        self.assertFalse(E.alan_dogru('deger', '0.755 ± 0.072', dict(k, ek_istatistik=['SE 0.07'])))
        self.assertFalse(E.alan_dogru('deger', '0.755 ± 0.072', dict(k, deger='0.756')))
        self.assertFalse(E.alan_dogru('p', '0.01', {'p': '0.001'}))


    def test_metin_alan_dogrulugu_ve_otomatik_denetim(self):
        kanit = 'In our study, smoking was associated with stroke (OR 2.1, p=0.01).'
        ref = [{'finding': 'smoking was associated with stroke', 'statistical_result': None, 'evidence': kanit,
                'clinical_context': 'study finding', 'source': 'A', 'page': '2'}]
        k = _kayit('M', 'D', 2, 'metin', kanit, etken='smoking', olcut_en='stroke', etki='OR', deger='2.1', p='0.01')
        k['olcut'] = 'x'
        r = E.degerlendir(ref, [k], sayfalar={'D': {2: kanit}}, kaynak_belge={'A': 'D'})
        self.assertEqual(r['metin_alan_dogrulugu']['baglam']['oran'], 1.0)
        self.assertEqual(r['metin_alan_dogrulugu']['icerik']['oran'], 1.0)
        self.assertEqual((r['metin_alan_dogrulugu']['deger']['oran'], r['metin_alan_dogrulugu']['p']['oran']), (1.0, 1.0))
        d = E.otomatik_denetim(k, kanit)
        self.assertTrue(all(v is not False for v in d.values()), d)
        yanlis = dict(k, baglam='literatür', etki_kodu='HR', etki_turu='HR')
        d = E.otomatik_denetim(yanlis, kanit)
        self.assertEqual((d['baglam_tutarli'], d['etki_etiketi']), (False, False))


class Hakem(unittest.TestCase):
    def test_yalniz_kanit_ve_alanlar_gonderilir_onbellekli(self):
        from evaluation import sonuc_hakem as H
        k = _kayit('M', 'D', 2, 'metin', 'Smoking increased stroke risk.', etken='Smoking', olcut_en='stroke risk',
                   etki='NITEL', yon='olumsuz')
        gonderilen = []

        def cagir(c, m, system, payload):
            gonderilen.append(payload)
            return [{'id': x['id'], 'karar': 'dogru', 'sonuc_niteligi': 'klinik_sonuc', 'hatali_alanlar': []}
                    for x in payload['records']]
        with tempfile.TemporaryDirectory() as d:
            kararlar, n = H.hakem([k], None, 'm', Path(d) / 'h.jsonl', max_calls=5, cagir=cagir)
            self.assertEqual((n, list(kararlar.values())[0]['karar']), (1, 'dogru'))
            self.assertNotIn('finding', json.dumps(gonderilen))
            kararlar2, n2 = H.hakem([k], None, 'm', Path(d) / 'h.jsonl', max_calls=5, cagir=cagir)
            self.assertEqual((n2, len(kararlar2)), (0, 1))                    # önbellekten
        self.assertEqual(H.ozet(kararlar, [k])['dogru_orani'], 1.0)


class SizintiYok(unittest.TestCase):
    def test_uretim_kodu_referansi_kullanmaz(self):
        for dosya in sorted(Path('src').glob('sonuc_*.py')):
            metin = Path(dosya).read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'^\s*(from|import)\s+evaluation', metin, re.M), dosya)
            self.assertNotIn('clinical_outcomes', metin, dosya)
            self.assertNotIn('kardiyo_clinical_data', metin, dosya)
            self.assertNotIn('statistical_result', metin, dosya)


if __name__ == '__main__':
    unittest.main()
