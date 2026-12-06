"""evaluation/eski_yeni_sonuc_karsilastir.py: istatistik ayrıştırma (478 ve 906 biçimleri), aday ve durum kuralları,
tablo referansı, belirsizlik, birebir atama, yeni kayıt, rapor dili ve eski kayıtların üretim koduna sızmaması.
Sentetik veri; DB / PDF / API yok."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from evaluation import eski_yeni_sonuc_karsilastir as E

KOK = Path(__file__).resolve().parents[1]
DOC = 'd' * 64


def _g(no, kanit, **kw):
    s = {'makale_id': 'M1', 'satir_no': no, 'hastalik_id': None, 'tedavi_id': None, 'tani_id': None, 'olcut': 'o',
         'etki_turu': None, 'deger': None, 'ci95': None, 'p': None, 'yon': None, 'baglam': 'literatür',
         'kanit_sayfa': '3', 'kanit_cumle': kanit}
    s.update(kw)
    return s


def _e(sira, evidence, **kw):
    r = {'sira': sira, 'finding': 'f', 'statistical_result': None, 'clinical_context': 'literature',
         'evidence': evidence, 'source': 'S', 'page': '3', 'makale_id': 'M1'}
    r.update(kw)
    return r


KANIT = 'Atrial fibrillation increased the risk of stroke in older adults.'
SATIR = '|Stroke|2.42 (2.17–2.71)|3.6|7.1|'


class Istatistik(unittest.TestCase):
    def test_478_bicimleri(self):
        b = E.istatistik('univariate OR 1.254 (95% CI 0.892-1.372), p=0.002')
        self.assertEqual((b['etki_turu'], b['deger'], b['ci95'], b['p'], b['analiz']),
                         ('OR', '1.254', '0.892-1.372', '0.002', 'univariate'))
        self.assertTrue(E.istatistik('Decreased')['nitel'])
        self.assertIsNone(E.istatistik(None))
        self.assertIsNone(E.istatistik('  '))

    def test_906_onekleri(self):
        b = E.istatistik('diger 6.2 (5.9–6.6)')
        self.assertEqual((b['etki_turu'], b['deger'], b['ci95']), ('diğer', '6.2', '5.9–6.6'))
        b = E.istatistik('oran / yuzde 21.4 (95% CI 20.6–22.3)')
        self.assertEqual((b['etki_turu'], b['deger'], b['ci95']), ('oran / yüzde', '21.4', '20.6–22.3'))
        b = E.istatistik('multivariate OR 1.472 (95% CI 1.120-1.823), p=0.031')
        self.assertEqual((b['etki_turu'], b['analiz']), ('OR', 'multivariate'))
        self.assertTrue(E.istatistik('diger Non-invasive')['ayristirilamadi'])

    def test_bulgu_metnindeki_tek_istatistik(self):
        b = E.eski_istatistik(_e(1, KANIT, finding='PLR (OR=1.005, p=0.007)'))
        self.assertEqual((b['deger'], b['p'], b['kaynak']), ('1.005', '0.007', 'finding'))
        self.assertIsNone(E.eski_istatistik(_e(1, KANIT, finding='stroke risk')))


class AlanKarsilastirma(unittest.TestCase):
    def test_p_islec_ve_bicim(self):
        s = _g(1, KANIT)
        self.assertEqual(E.alan_karsilastir('p', '0.007', s, '**0.007**'), 'ayni')
        self.assertEqual(E.alan_karsilastir('p', '<0.001', s, 'p < 0.001'), 'ayni')
        self.assertEqual(E.alan_karsilastir('p', '<0.001', s, '0.001'), 'farkli')          # işleç ayırt edilir
        self.assertEqual(E.alan_karsilastir('p', None, s, None), 'ikisinde_yok')
        self.assertEqual(E.alan_karsilastir('p', None, s, '0.1'), 'eskide_yok')

    def test_ci_tire_ve_degerde_tutulan_ci(self):
        self.assertEqual(E.alan_karsilastir('ci95', '2.17–2.71', _g(1, KANIT), '2.17 - 2.71'), 'ayni')
        s = _g(1, KANIT, deger='6.2 (5.9–6.6)')
        self.assertEqual(E.alan_karsilastir('ci95', '5.9–6.6', s, None), 'ayni')
        self.assertEqual(E.alan_karsilastir('ci95', '5.0–6.6', s, None), 'yenide_yok')

    def test_deger_ek_istatistikli_gosterim(self):
        self.assertEqual(E.alan_karsilastir('deger', '0.755 ± 0.072', _g(1, KANIT, deger='0.755'), '0.755'), 'farkli')
        s = _g(1, KANIT, deger='0.755', ek_istatistik=['± 0.072'])
        self.assertEqual(E.alan_karsilastir('deger', '0.755 ± 0.072', s, '0.755'), 'ayni')

    def test_analiz_guncelde_yoksa_eksik_sayilmaz_farkliysa_celiski(self):
        b = E.istatistik('univariate OR 1.5 (95% CI 1.1–2.0), p=0.01')
        s = _g(1, SATIR, etki_turu='OR', deger='1.5', ci95='1.1–2.0', p='0.01')
        self.assertEqual(E.istatistik_uyumu(b, s)[0], 'tam')
        self.assertEqual(E.istatistik_uyumu(b, {**s, 'olcut': 'x – çok değişkenli'})[0], 'celiski')

    def test_niteliksel(self):
        b = E.istatistik('Decreased')
        self.assertEqual(E.istatistik_uyumu(b, _g(1, SATIR, etki_turu='sayısal değer yok'))[0], 'tam')
        self.assertEqual(E.istatistik_uyumu(b, _g(1, SATIR, deger='decreased'))[0], 'tam')
        self.assertEqual(E.istatistik_uyumu(b, _g(1, SATIR, deger='Increased'))[0], 'celiski')

    def test_sayfa_kumeleri_ve_baglam(self):
        self.assertEqual(E.sayfalar('5, 6', '3-4', '7'), {3, 4, 5, 6, 7})
        self.assertIsNone(E.baglam_esit({'clinical_context': 'study method'}, _g(1, KANIT)))
        self.assertTrue(E.baglam_esit({'clinical_context': 'literature'}, _g(1, KANIT)))


class Durumlar(unittest.TestCase):
    def _tek(self, eski, guncel):
        return E.eslestir([eski], guncel)[0]

    def test_metin_birebir_icerik_eslesmeme(self):
        g = [_g(1, KANIT)]
        self.assertEqual(self._tek(_e(1, KANIT), g)['durum'], 'birebir')
        self.assertEqual(self._tek(_e(1, f'[s.3] {KANIT}'), g)['durum'], 'birebir')        # [s.N] silinir
        self.assertEqual(self._tek(_e(1, KANIT, page='4'), g)['durum'], 'icerik')           # sayfa farkı
        self.assertEqual(self._tek(_e(1, KANIT, clinical_context='study finding'), g)['durum'], 'icerik')
        self.assertEqual(self._tek(_e(1, KANIT[:40]), g)['durum'], 'icerik')                 # kapsama
        self.assertEqual(self._tek(_e(1, 'Something entirely different here.'), g)['durum'], 'eslesmeme')
        self.assertEqual(self._tek(_e(1, KANIT, makale_id='M2'), g)['durum'], 'eslesmeme')  # yalnız aynı makale

    def test_istatistik_eksik_ya_da_celiskili_olasi(self):
        e = _e(1, KANIT, statistical_result='HR 1.5 (95% CI 1.1–2.0)')
        self.assertEqual(self._tek(e, [_g(1, KANIT, etki_turu='HR', deger='1.5', ci95='1.1–2.0')])['durum'], 'birebir')
        self.assertEqual(self._tek(e, [_g(1, KANIT, etki_turu='HR', deger='1.5')])['durum'], 'olasi')
        self.assertEqual(self._tek(e, [_g(1, KANIT, etki_turu='HR', deger='1.7', ci95='1.1–2.0')])['durum'], 'olasi')

    def test_kisa_bulgu_sozcuk_ortusmesiyle_olasi_olmaz(self):
        g = [_g(1, 'Stroke occurred in patients with atrial fibrillation and heart failure.')]
        self.assertEqual(self._tek(_e(1, 'Other sentence.', finding='Stroke'), g)['durum'], 'eslesmeme')
        uzun = _e(1, 'Other sentence.', finding='stroke atrial fibrillation heart failure')
        self.assertEqual(self._tek(uzun, g)['durum'], 'olasi')

    def test_tablo_ilk_hucre_sayfa_ve_istatistik(self):
        g = [_g(1, SATIR, etki_turu='RR', deger='2.42', ci95='2.17–2.71'),
             _g(2, SATIR, etki_turu='diğer', deger='3.6'),
             _g(3, '|Stroke risk score|5|', deger='5'),
             _g(4, SATIR + '\n|P|0.01|', deger='7.1', etki_turu='oran / yüzde')]
        e1 = self._tek(_e(1, 'Table 1 – Stroke', statistical_result='RR 2.42 (95% CI 2.17–2.71)'), g)
        self.assertEqual((e1['durum'], e1['secilen']['satir_no']), ('birebir', 1))
        e2 = self._tek(_e(2, 'Table 1 – Stroke', statistical_result='diger 3.6'), g)
        self.assertEqual((e2['durum'], e2['secilen']['satir_no']), ('birebir', 2))
        e3 = self._tek(_e(3, 'Table 1 – Stroke', statistical_result='oran / yuzde 7.1'), g)
        self.assertEqual((e3['durum'], e3['secilen']['satir_no']), ('birebir', 4))       # bağlı P satırı
        self.assertEqual(self._tek(_e(4, 'Table 1 – Stroke', statistical_result='RR 2.42', page='9'), g)['durum'],
                         'eslesmeme')                                                    # sayfa kesişmeli
        e5 = self._tek(_e(5, 'Table 1 – Stroke', statistical_result='RR 9.99'), g)
        self.assertEqual(e5['durum'], 'olasi')

    def test_etiket_ust_simge_ve_coklu_etiket(self):
        g = [_g(1, '|Physical fitness<sup>g</sup>|B-R|', etki_turu='sayısal değer yok'),
             _g(2, '|P|0.291|', p='0.291')]
        e = self._tek(_e(1, 'Table 2 – Physical fitness^g', statistical_result='Increased'), g)
        self.assertEqual(e['durum'], 'birebir')
        e = self._tek(_e(2, 'Table 2 – AUC; Table 2 – P', statistical_result='p=0.291'), g)
        self.assertEqual((e['durum'], e['secilen']['satir_no']), ('birebir', 2))

    def test_belirsiz_birebir_iddia_etmez(self):
        g = [_g(1, KANIT), _g(2, KANIT)]
        e = self._tek(_e(1, KANIT), g)
        self.assertTrue(e['belirsiz'])
        self.assertEqual(e['durum'], 'icerik')
        # İngilizce olcut beraberliği bozar
        g = [_g(1, KANIT, olcut='heart failure outcome'), _g(2, KANIT, olcut='stroke risk older adults')]
        e = self._tek(_e(1, KANIT, finding='stroke risk in older adults'), g)
        self.assertEqual((e['belirsiz'], e['durum'], e['secilen']['satir_no']), (False, 'birebir', 2))


class KumeRaporu(unittest.TestCase):
    def test_coktan_bire_birebir_atama_ve_yeni_kayit(self):
        guncel = [_g(1, KANIT), _g(2, 'A completely new finding about kidney disease outcomes.')]
        eski = [_e(1, KANIT), _e(2, KANIT), _e(3, 'Unrelated old sentence here.')]
        r = E.kume_raporu('k', eski, guncel)
        self.assertEqual(r['durumlar'], {'birebir': 2, 'icerik': 0, 'olasi': 0, 'eslesmeme': 1})
        self.assertEqual(r['karsilanma']['coktan_bire']['karsilanan'], 2)
        self.assertEqual(r['karsilanma']['birebir_atama']['karsilanan'], 1)            # tek güncel satır
        self.assertEqual(r['paylasilan_guncel_satir'], [['M1', 1, 2]])
        self.assertEqual(r['yeni_kayit']['sayi'], 1)
        self.assertEqual(sum(r['makale']['M1'].values()), 3)

    def test_olasi_eslesme_yeni_kayittan_dusmez(self):
        guncel = [_g(1, KANIT, etki_turu='HR', deger='1.5')]
        eski = [_e(1, KANIT, statistical_result='HR 1.5 (95% CI 1.1–2.0)')]
        r = E.kume_raporu('k', eski, guncel)
        self.assertEqual(r['yeni_kayit'], {'sayi': 1, 'olasi_eslesmesi_olan': 1, 'ortusme_orani': 0.0})

    def test_iki_kume_ayri_ve_rapor_dili(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'rag' / DOC).mkdir(parents=True)
            (d / 'rag' / DOC / 'manifest.json').write_text(json.dumps({'document_id': DOC, 'makale_id': 'M1'}),
                                                           encoding='utf-8')
            (d / 'rag' / DOC / 'kayitlar.json').write_text('[]', encoding='utf-8')
            (d / 'dump.sql').write_text(
                "CREATE TABLE `sonuc` (\n  `makale_id` varchar(64) NOT NULL,\n  `satir_no` int NOT NULL,\n"
                "  `kanit_sayfa` varchar(255) DEFAULT NULL,\n  `kanit_cumle` text\n) ENGINE=InnoDB;\n"
                f"INSERT INTO `sonuc` VALUES ('M1',1,'3','{KANIT}');\n", encoding='utf-8')
            (d / 'i.json').write_text(json.dumps({'kayitlar': [_e(1, KANIT)]}), encoding='utf-8')
            oto = _e(1, 'Unrelated old sentence here.', id=1, belge_kimligi=DOC, uretim_tekrar_durumu='yeni_aday',
                     deterministik_dogrulama='gecti')
            oto.pop('makale_id')
            (d / 'o.json').write_text(json.dumps({'kayitlar': [oto]}), encoding='utf-8')
            args = type('A', (), {'sql': str(d / 'dump.sql'), 'insan': str(d / 'i.json'), 'otomatik': str(d / 'o.json'),
                                  'rag': str(d / 'rag')})
            r = E.rapor_olustur(args)
        self.assertEqual(r['insan_478']['durumlar']['icerik'] + r['insan_478']['durumlar']['birebir'], 1)
        self.assertEqual(r['otomatik_906']['durumlar']['eslesmeme'], 1)                 # makale belge kimliğinden
        self.assertEqual(r['otomatik_906']['yeni_kayit']['sayi'], 1)                    # yeni kayıt küme başına
        self.assertEqual(r['insan_478']['yeni_kayit']['sayi'], 0)
        self.assertIn('uretim_tekrar_durumu', r['otomatik_906']['kirilim'])
        metin = E.markdown(r) + json.dumps(r, ensure_ascii=False) + (E.__doc__ or '')
        self.assertIsNone(re.search(r'recall|precision|\bf1\b|duyarlılık|kesinlik', metin, re.I))
        md = E.markdown(r)
        self.assertIn('İçerik/kanıt örtüşmesi', md)
        self.assertIn('tekil atama: 1 (%100,00)', md)
        self.assertIn('Aynı kanıt cümlesindeki farklı ölçüt / grup / karşılaştırma / yön', md)
        self.assertNotIn('arşılanma', md)
        self.assertNotIn('arşılandığı', md)

    def test_yuzde_bicimi(self):
        self.assertEqual((E._yuzde(0.8996), E._yuzde(0.6457), E._yuzde(None)), ('%89,96', '%64,57', '—'))


class SizintiYok(unittest.TestCase):
    def test_uretim_kodu_eski_kumeleri_ve_araci_kullanmaz(self):
        for dosya in sorted((KOK / 'src').rglob('*.py')):
            metin = dosya.read_text(encoding='utf-8')
            for yasak in ('eski_yeni_sonuc_karsilastir', 'insan_dogrulamali_478', 'otomatik_906',
                          'eski_clinical_outcomes'):
                self.assertNotIn(yasak, metin, dosya)


if __name__ == '__main__':
    unittest.main()
