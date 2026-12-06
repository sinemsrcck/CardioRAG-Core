"""sonuc_baglanti.tanimlayici_satir_hastaligi (eşlik eden hastalık satırı hastalik_id'ye bağlanmaz) ve
evaluation.eslik_eden_hastalik raporu. DB / PDF / API yok."""
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from evaluation import eslik_eden_hastalik as E
from src import sonuc_baglanti as B

HT = ['hypertension']
SATIR = '|Hypertension n (%)|156 (41.93)|358 (41.96)|0.537|'
PHASE1 = Path(E.PHASE1)
RAG_971 = Path('data/review/sinem_girdi_20261205/zehra_karsilastirma_girdileri/rag')


def _k(**kw):
    k = {'makale_id': 'M', 'document_id': 'd' * 64, 'sayfa': 3, 'kanit_turu': 'tablo', 'kanit_cumle': SATIR,
         'olcut': 'Hypertension n (%) — A', 'deger': '156 (41.93)', 'bilgi_sinifi': 'grup_karsilastirmasi',
         'degisken_turu': 'klinik_ozellik', 'hasta_grubu': 'Ischemic event', 'baglam': 'çalışma bulgusu'}
    k.update(kw)
    return k


class Kural(unittest.TestCase):
    def test_tanimlayici_klinik_ozellik_etikette(self):
        self.assertTrue(B.tanimlayici_satir_hastaligi(_k(), 48, HT))
        self.assertTrue(B.tanimlayici_satir_hastaligi(_k(bilgi_sinifi='hasta_ozelligi'), 48, HT))

    def test_kapsam_disi(self):
        for kw in ({'degisken_turu': 'laboratuvar'}, {'degisken_turu': None}, {'bilgi_sinifi': 'literatur_ozeti'},
                   {'bilgi_sinifi': 'iliski_etki'}, {'bilgi_sinifi': None}, {'kanit_turu': 'metin'},
                   {'kanit_cumle': '|Age|64|63|0.1|'}, {'kanit_cumle': '||A-B|<0.001|'}):
            self.assertFalse(B.tanimlayici_satir_hastaligi(_k(**kw), 48, HT), kw)
        self.assertFalse(B.tanimlayici_satir_hastaligi(_k(), None, HT))

    def test_hastalik_yalniz_grupta_bagli_kalir(self):
        k = _k(kanit_cumle='|Age|64|63|0.1|', hasta_grubu='Hypertension')
        self.assertFalse(B.tanimlayici_satir_hastaligi(k, 48, HT))

    def test_belge_kisaltmasi_bicimlerle_gelir(self):
        k = _k(kanit_cumle='|HT n (%)|156 (41.93)|358 (41.96)|0.537|')
        self.assertFalse(B.tanimlayici_satir_hastaligi(k, 48, HT))
        self.assertTrue(B.tanimlayici_satir_hastaligi(k, 48, HT + ['HT']))

    def test_satir_etiketi_tablo_yapisi_temizligi(self):
        self.assertEqual(B.satir_etiketi('|Sex<br>Female|44|\n|x|'), 'Sex Female')
        self.assertEqual(B.satir_etiketi('||A-B|<0.001|'), '')
        self.assertEqual(B.satir_etiketi('metin'), '')


class BaglantilariCoz(unittest.TestCase):
    def test_hastalik_null_ve_gerekce(self):
        sozluk = json.loads(Path(B.GUNCEL_SOZLUK).read_text(encoding='utf-8'))
        sinifsiz = _k(bilgi_sinifi=None, degisken_turu=None, hasta_grubu=None)
        sinifli = _k(hasta_grubu=None)
        with mock.patch('src.normal_iliski.hastalik_bagla', return_value=(48, 'kanit_yan_cumlesi')):
            B.baglantilari_coz([sinifsiz, sinifli], copy.deepcopy(sozluk))
        self.assertEqual((sinifsiz['hastalik_id'], sinifsiz['baglanti_nedenleri']['hastalik']),
                         (48, 'kanit_yan_cumlesi'))                    # sınıf yok: kural uygulanmaz
        self.assertEqual((sinifli['hastalik_id'], sinifli['baglanti_nedenleri']['hastalik']), (None, B.ESLIK_NEDENI))


def _bilgi(sinif, degisken, etiket):
    return {'bilgi_sinifi': sinif, 'degisken_turu': degisken, 'etiket': etiket, 'tablo_tur': 'grup_karsilastirmasi',
            'tablo_baslik': 'T1', 'kaynak': 'tablo_yapisi'}


class Rapor(unittest.TestCase):
    def test_durumlar_phase1_esi_ve_kararlar(self):
        sozluk = json.loads(Path(B.GUNCEL_SOZLUK).read_text(encoding='utf-8'))
        satir = {'makale_id': 'M', 'satir_no': 1, 'hastalik_id': 48, 'kanit_cumle': SATIR,
                 'olcut': 'Hypertension n (%) — A', 'deger': '156 (41.93)', 'p': None, 'ci95': None}
        sonuc = [satir,
                 {**satir, 'satir_no': 2, 'olcut': 'başka'},              # Phase 1 eşi yok -> tablo_yapisi
                 {**satir, 'satir_no': 3, 'olcut': 'üçüncü'},
                 {**satir, 'satir_no': 4, 'kanit_cumle': 'Metin cümlesi.'},  # tablo değil: sayılmaz
                 {**satir, 'satir_no': 5, 'hastalik_id': None}]
        p1 = _k(makale_id='M', hastalik_id=48)
        phase1 = [({'makale_id': 'M', 'pdf': 'x.pdf'}, [p1], {})]
        yapi = {2: (_bilgi('grup_karsilastirmasi', 'laboratuvar', 'Hypertension n (%)'), 'tekil'),
                3: (None, 'belirsiz')}
        kararlar = {'kabul': [{'makale_id': 'M', 'satir_no': 1, 'alan': 'tani_id', 'onerilen': 3}],
                    'dokunulmayacak': []}
        with mock.patch.object(E, 'yapidan_bilgi', side_effect=lambda env, r: yapi[r['satir_no']]):
            r = E.rapor_olustur(sonuc, phase1, sozluk, lambda m: [], kararlar)
        self.assertEqual([(x['satir_no'], x['durum'], x['kaynak'] if 'kaynak' in x else None)
                          for x in r['satirlar']],
                         [(1, 'aykiri', 'phase1_kaydi'), (2, 'sinir', 'tablo_yapisi'), (3, 'sinif_bilinmiyor', None)])
        self.assertEqual(r['satirlar'][0]['kararlar'], [{'tur': 'kabul', 'alan': 'tani_id', 'onerilen': 3,
                                                         'korunan_deger': None, 'neden_kodu': None}])
        self.assertEqual(r['ozet']['phase1_kural_null'], 1)
        self.assertEqual(r['phase1_etki'][0]['dokumde'], [{'satir_no': 1, 'hastalik_id': 48},
                                                          {'satir_no': 5, 'hastalik_id': None}])
        self.assertEqual([x['satir_no'] for x in r['phase1_etki'][0]['dokumde_kanit_deger']], [1, 2, 3, 5])
        self.assertIn('## Aykırı satırlar (Sinem kararı) (1)', E.markdown(r, {}))


@unittest.skipUnless(PHASE1.is_dir() and RAG_971.is_dir(), "Sinem'in Phase 1 / 971 girdileri yok")
class GercekVeri(unittest.TestCase):
    """Kural, Phase 1 1311 kaydında yalnız TK-2024 Table 1 eşlik eden hastalık satırlarını (12) etkiler; 971'de hiçbirini."""

    def _etkilenen(self, kok):
        sozluk = json.loads(Path(B.GUNCEL_SOZLUK).read_text(encoding='utf-8'))
        out = []
        for f in sorted(Path(kok).glob('*/kayitlar.json')):
            ks = json.loads(f.read_text(encoding='utf-8'))
            bic = E.hastalik_bicimleri(sozluk, [k['kanit_cumle'] for k in ks])
            out += [(k['makale_id'], k['hastalik_id'], B.satir_etiketi(k['kanit_cumle'])) for k in ks
                    if B.tanimlayici_satir_hastaligi(k, k.get('hastalik_id'), bic.get(k.get('hastalik_id'), []))]
        return sorted(out)

    def test_phase1_ve_971(self):
        beklenen = sorted([('TK-2024-104964', h, e) for h, e in ((31, 'CAD n (%)'), (37, 'Diabetes mellitus n (%)'),
                                                                  (48, 'Hypertension n (%)'),
                                                                  (47, 'Hyperlipidemia n (%)'), (42, 'HF n (%)'),
                                                                  (64, 'Mild mitral stenosis n (%)'))] * 2)
        self.assertEqual(self._etkilenen(PHASE1), beklenen)
        self.assertEqual(self._etkilenen(RAG_971), [])


if __name__ == '__main__':
    unittest.main()
