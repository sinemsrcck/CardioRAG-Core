"""evaluation/sonuc_baglanti_duzeltme.py: sınıflandırma, satır hizası, oynatma, metin taraması, düzeltme planı ve
çıkış kodları. Sentetik veri; DB / PDF / API yok (plan_olustur, süzgeç ve bağlantı çözücü sahte)."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from evaluation import sonuc_baglanti_duzeltme as D
from evaluation import sonuc_baglanti_fark as F
from src import normal_sema as NS
from src import sonuc_baglanti as B

DOC = 'd' * 64


def _satir(no, **kw):
    r = {'makale_id': 'M1', 'satir_no': no, 'hastalik_id': None, 'tedavi_id': None, 'tani_id': None,
         'olcut': f'olcut {no}', 'etki_turu': None, 'deger': None, 'ci95': None, 'p': None, 'yon': None,
         'baglam': None, 'kanit_sayfa': '1', 'kanit_cumle': f'kanit {no}'}
    r.update(kw)
    return r


def _sozluk(empa=('empaglifozin',), egz=('exercise training', 'exercise')):
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU, 'hastalik': [], 'semptom': [], 'tani': [],
            'tedavi': [{'tedavi_id': 34, 'ad_en': 'Empagliflozin', 'yuzey_bicimleri': list(empa)},
                       {'tedavi_id': 37, 'ad_en': 'Exercise training', 'yuzey_bicimleri': list(egz)},
                       {'tedavi_id': 98, 'ad_en': 'Dapagliflozin', 'yuzey_bicimleri': ['dapagliflozin']}]}


class Sinif(unittest.TestCase):
    def test_bes_durum(self):
        self.assertEqual(D.sinif(1, 1, 1), 'degisiklik_yok')
        self.assertEqual(D.sinif(None, None, None), 'degisiklik_yok')
        self.assertEqual(D.sinif(98, 98, None), 'duzeltme')
        self.assertEqual(D.sinif(16, None, 16), 'zaten_guncel')
        self.assertEqual(D.sinif(5, 98, None), 'inceleme')
        self.assertEqual(D.sinif(53, None, None), 'sozlukten_bagimsiz')

    def test_siniflandir_hiza_kayma_replay_disi_ve_toplam(self):
        sql = [_satir(1, tedavi_id=98), _satir(2, tedavi_id=98), _satir(3), _satir(4, tedavi_id=7)]
        # 2: oynatmada aynı numara başka satır (satir_no kayması) -> düzeltme önerilmez
        once = {('M1', 1): _satir(1, tedavi_id=98), ('M1', 2): _satir(2, tedavi_id=98, kanit_cumle='baska'),
                ('M1', 3): _satir(3)}
        sonra = {('M1', 1): _satir(1), ('M1', 2): _satir(2, kanit_cumle='baska'), ('M1', 3): _satir(3)}
        kaynak = {('M1', 1): 'yeni', ('M1', 2): 'yeni', ('M1', 3): 'taban'}
        alanlar = D.siniflandir(sql, once, sonra, kaynak, {('M1', 1, 'tedavi_id')})
        ted = {x['satir_no']: x for x in alanlar if x['alan'] == 'tedavi_id'}
        self.assertEqual(ted[1]['sinif'], 'duzeltme')
        self.assertTrue(ted[1]['aktarim_disi'])
        self.assertEqual(ted[2]['sinif'], 'inceleme')
        self.assertEqual(ted[2]['hiza_farki'], ['kanit_cumle'])
        self.assertEqual(ted[3]['sinif'], 'degisiklik_yok')
        self.assertEqual(ted[4]['sinif'], 'replay_disi')
        sayi = D.sinif_sayilari(alanlar)
        self.assertTrue(all(sum(s.values()) == len(sql) for s in sayi.values()))

    def test_int_ve_metin_degerleri_esit_sayilir(self):
        self.assertEqual(D.hiza_farki(_satir(1, deger='5'), _satir(1, deger=5)), [])

    def test_aktarim_disi_notu_yeni_satir_ve_taban_ayri(self):
        yeni = D.aktarim_disi_notu({'aktarim_disi': True, 'satir_kaynagi': 'yeni'})
        taban = D.aktarim_disi_notu({'aktarim_disi': True, 'satir_kaynagi': 'taban'})
        self.assertIn('etkilemez', yeni)
        self.assertIn('engelliyor', taban)
        self.assertIsNone(D.aktarim_disi_notu({'aktarim_disi': False, 'satir_kaynagi': 'yeni'}))


class Oynatma(unittest.TestCase):
    def test_tamamla_yalniz_null_ekle_yeni_haric_bos(self):
        taban = [_satir(1, tedavi_id=5), _satir(2)]
        cagri = {}

        def plan(kayitlar, mevcut, **kw):
            cagri.update(kw)
            return {'tamamla': [{'pk': ['M1', '1'], 'degerler': {'tedavi_id': 9}},
                                {'pk': ['M1', 2], 'degerler': {'tedavi_id': 9, 'p': '0.01'}}],
                    'ekle': [_satir(3, tedavi_id=98)], 'ozet': {}}
        once = copy.deepcopy(taban)
        _, satirlar, kaynak = D.oynat(taban, [], kilitli={('M1', 2, 'tani_id')}, kimlikler={'tedavi': {9}},
                                      plan_olustur=plan)
        self.assertEqual(taban, once)
        self.assertEqual(satirlar[('M1', 1)]['tedavi_id'], 5)              # dolu alan ezilmez
        self.assertEqual((satirlar[('M1', 2)]['tedavi_id'], satirlar[('M1', 2)]['p']), (9, '0.01'))
        self.assertEqual(kaynak, {('M1', 1): 'taban', ('M1', 2): 'taban', ('M1', 3): 'yeni'})
        self.assertEqual(cagri['haric'], frozenset())
        self.assertTrue(cagri['tablo_bolumu_zorunlu'])
        self.assertEqual(cagri['kilitli'], {('M1', 2, 'tani_id')})
        self.assertEqual(cagri['kimlikler'], {'tedavi': {9}})

    def test_yeni_satir_var_olan_anahtarla_cakisirsa_hata(self):
        with self.assertRaises(D.OynatmaHatasi):
            D.oynat([_satir(1)], [], kilitli=set(), kimlikler={},
                    plan_olustur=lambda *a, **k: {'tamamla': [], 'ekle': [_satir(1)], 'ozet': {}})

    def test_tutarlilik_anahtar_ve_icerik(self):
        a = {('M1', 1): _satir(1), ('M1', 2): _satir(2)}
        self.assertEqual(D.oynatma_tutarliligi(a, copy.deepcopy(a)), [])
        b = {('M1', 1): _satir(1, deger='2'), ('M1', 3): _satir(3)}
        hatalar = D.oynatma_tutarliligi(a, b)
        self.assertEqual(len(hatalar), 2)
        self.assertIn('anahtar', hatalar[0])
        self.assertIn('deger', hatalar[1])

    def test_aktarim_suzgeci_girdiyi_degistirmez(self):
        kayitlar = [{'kanit_cumle': 'a', 'kanit_turu': 'tablo'}, {'kanit_cumle': 'b'}]
        once = copy.deepcopy(kayitlar)

        def bolum(ks, pdf):
            for k in ks:
                k['tablo_bolumu'] = None
        with mock.patch('src.sonuc_cikarim.dogrula', side_effect=lambda k, c: ['hata'] if c == 'b' else []), \
                mock.patch('src.sonuc_aktarim.tablo_bolumlerini_ekle', side_effect=bolum) as m:
            out = D.aktarim_suzgeci(kayitlar, 'pdfler')
        self.assertEqual(kayitlar, once)
        self.assertEqual(out, [{'kanit_cumle': 'a', 'kanit_turu': 'tablo', 'tablo_bolumu': None}])
        self.assertEqual(m.call_args.args[1], 'pdfler')


class SatirKimligi(unittest.TestCase):
    def test_null_atlanir_concat_ws_gibi(self):
        r = _satir(1, kanit_cumle='k', olcut=None, deger='0.5')
        self.assertEqual(D.satir_kimligi(r), hashlib.sha256('k\x1f0.5'.encode('utf-8')).hexdigest())

    def test_dokumden_okunan_metin_ham_dizgeyle_ayni(self):
        dump = ("CREATE TABLE `sonuc` (\n  `makale_id` varchar(64) NOT NULL,\n  `satir_no` int NOT NULL,\n"
                "  `olcut` varchar(500) DEFAULT NULL,\n  `deger` varchar(255) DEFAULT NULL,\n"
                "  `kanit_cumle` text\n) ENGINE=InnoDB;\n"
                "INSERT INTO `sonuc` VALUES ('M1',1,'a\\\\b','1','sat\\nır \\'x\\' ≥ 5%');\n")
        r = F.dump_tablosu(dump, 'sonuc')[0]
        self.assertEqual(r['kanit_cumle'], "sat\nır 'x' ≥ 5%")
        self.assertEqual(r['olcut'], 'a\\b')
        self.assertEqual(D.satir_kimligi(r), hashlib.sha256(
            "sat\nır 'x' ≥ 5%\x1fa\\b\x1f1".encode('utf-8')).hexdigest())

    def test_update_onizleme_korumali_ve_kacisli(self):
        o = {'alan': 'tedavi_id', 'onerilen': None, 'mevcut': 98, 'makale_id': "M'1", 'satir_no': 366,
             'satir_kimligi': 'ab'}
        s = D.update_onizleme(o)
        self.assertIn("SET `tedavi_id` = NULL", s)
        self.assertIn("`makale_id` = 'M''1'", s)
        self.assertIn('`tedavi_id` <=> 98', s)
        self.assertIn("SHA2(CONCAT_WS(0x1f, `kanit_cumle`, `olcut`, `deger`), 256) = 'ab'", s)


class MetinTaramasi(unittest.TestCase):
    def test_bicimler_sozluk_farkindan_ve_kayit_defterinden(self):
        fark = F.sozluk_farki(_sozluk(), _sozluk(empa=('empaglifozin', 'empagliflozin'), egz=('exercise training',)))
        kayit = {'tedavi': {'varliklar': [{'id': 34, 'belge_yuzey_bicimleri': {DOC: ['EMPA']}}]}}
        bic = D.degisen_bicimler(fark, kayit, [DOC, 'e' * 64])
        self.assertEqual([(b['id'], b['bicimler'], b['belge_bicimleri']) for b in bic],
                         [(34, ['empagliflozin'], {DOC: ['EMPA']}), (37, ['exercise'], {})])
        sql = [_satir(1, kanit_cumle='Exercise capacity'), _satir(2, kanit_cumle='exercised'),
               _satir(3, kanit_cumle='EMPA-REG trial', tedavi_id=34), _satir(4, kanit_cumle='x', olcut='empagliflozin')]
        alan = {('M1', 1, 'tedavi_id'): {'sinif': 'degisiklik_yok', 'satir_kaynagi': 'taban', 'onceki': None,
                                         'guncel': None},
                ('M1', 4, 'tedavi_id'): {'sinif': 'duzeltme', 'satir_kaynagi': 'yeni', 'onceki': 98, 'guncel': None}}
        out = D.metin_taramasi(sql, bic, {'M1': DOC}, alan, {('M1', 1): {'tedavi': 'x'}})
        self.assertEqual([(x['satir_no'], x['id'], x['eslesen']) for x in out],
                         [(1, 37, ['exercise']), (3, 34, ['EMPA']), (4, 34, ['empagliflozin'])])
        self.assertEqual([x['taban_metin_eslesmesi'] for x in out], [True, False, False])
        self.assertEqual(out[0]['iliski_gerekcesi'], {'tedavi': 'x'})


# --- Uçtan uca (sahte çözücü ve plan) ---------------------------------------------------------------------------------

SQL_DUMP = """CREATE TABLE `sonuc` (
  `makale_id` varchar(64) NOT NULL,
  `satir_no` int NOT NULL,
  `hastalik_id` int DEFAULT NULL,
  `tedavi_id` int DEFAULT NULL,
  `tani_id` int DEFAULT NULL,
  `olcut` varchar(500) DEFAULT NULL,
  `kanit_sayfa` varchar(255) DEFAULT NULL,
  `kanit_cumle` text
) ENGINE=InnoDB;
INSERT INTO `sonuc` VALUES ('M1',1,NULL,NULL,NULL,'o1','1','taban kanit'),('M1',2,NULL,98,NULL,'o2','2','dapagliflozin and empagliflozin');
CREATE TABLE `tedavi` (
  `tedavi_id` int NOT NULL,
  `ad_en` varchar(255) DEFAULT NULL
) ENGINE=InnoDB;
INSERT INTO `tedavi` VALUES (34,'Empagliflozin'),(37,'Exercise training'),(98,'Dapagliflozin');
CREATE TABLE `hastalik` (
  `hastalik_id` int NOT NULL
) ENGINE=InnoDB;
CREATE TABLE `tani` (
  `tani_id` int NOT NULL
) ENGINE=InnoDB;
"""


def _cozucu(kayitlar, sozluk, sayfalar=None, kayit=None):
    empa = 'empagliflozin' in next(v for v in sozluk['tedavi'] if v['tedavi_id'] == 34)['yuzey_bicimleri']
    for k in kayitlar:
        k['tedavi_id'] = None if empa else 98
        k['baglanti_nedenleri'] = {'tedavi': 'birden_fazla_tedavi' if empa else 'ayni_yan_cumle'}
    return kayitlar


def _sahte_plan(kayitlar, mevcut, *, kimlikler, eksik=(), **kw):
    assert kimlikler['tedavi'] == {34, 37, 98}                  # kimlikler dökümden
    ekle = [{**_satir(2, olcut='o2', kanit_sayfa='2', kanit_cumle=k['kanit_cumle']), 'tedavi_id': k['tedavi_id']}
            for k in kayitlar]
    return {'tamamla': [], 'ekle': ekle, 'ozet': {'ekle': len(ekle)}, 'eksik_kimlik': list(eksik)}


class UctanUca(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        k = Path(self.tmp.name)
        (k / 'rag' / DOC).mkdir(parents=True)
        (k / 'rag' / DOC / 'manifest.json').write_text(json.dumps(
            {'document_id': DOC, 'pdf': 'x.pdf', 'makale_id': 'M1'}), encoding='utf-8')
        (k / 'rag' / DOC / 'kayitlar.json').write_text(json.dumps(
            [{'makale_id': 'M1', 'document_id': DOC, 'sayfa': 2, 'kanit_cumle': 'dapagliflozin and empagliflozin',
              'etken': 'dapagliflozin', 'hastalik_id': None, 'tani_id': None, 'tedavi_id': 98,
              'baglanti_nedenleri': {'tedavi': 'ayni_yan_cumle'}}]), encoding='utf-8')
        (k / 'dump.sql').write_text(SQL_DUMP, encoding='utf-8')
        (k / 'iliski.json').write_text(json.dumps(
            {'satirlar': {'sonuc': [_satir(1, olcut='o1', kanit_cumle='taban kanit')]}, 'eslesme': [],
             'inceleme': []}), encoding='utf-8')
        (k / 'disi.json').write_text(json.dumps({'bicim': 'sonuc-aktarim-disi-v1', 'kararlar': []}),
                                     encoding='utf-8')
        (k / 'onceki.json').write_text(json.dumps(_sozluk()), encoding='utf-8')
        (k / 'guncel.json').write_text(json.dumps(
            _sozluk(empa=('empaglifozin', 'empagliflozin'), egz=('exercise training',))), encoding='utf-8')
        self.args = SimpleNamespace(rag=str(k / 'rag'), sql=str(k / 'dump.sql'), onceki_sozluk=str(k / 'onceki.json'),
                                    guncel_sozluk=str(k / 'guncel.json'), sozluk_kayit=None,
                                    iliski=str(k / 'iliski.json'), aktarim_disi=str(k / 'disi.json'),
                                    pdf_klasoru=None, beklenen_fark=F.BEKLENEN_FARK, sayfalar={DOC: {}})

    def tearDown(self):
        self.tmp.cleanup()

    def _calistir(self, plan=_sahte_plan):
        with mock.patch.object(B, 'baglantilari_coz', side_effect=_cozucu):
            return D.rapor_olustur(self.args, suzgec=lambda ks, pdf: copy.deepcopy(ks), plan_olustur=plan)

    def test_tek_duzeltme_ve_deterministik_plan(self):
        rapor, plan = self._calistir()
        self.assertEqual(D.cikis_kodu(rapor), 0)
        self.assertEqual([(o['satir_no'], o['alan'], o['mevcut'], o['onerilen']) for o in plan['oneriler']],
                         [(2, 'tedavi_id', 98, None)])
        self.assertTrue(plan['uygulanmadi'])
        self.assertEqual(plan['oneriler'][0]['kaynak_kayitlar'][0]['gerekce']['guncel'],
                         {'tedavi': 'birden_fazla_tedavi'})
        self.assertEqual(rapor['siniflar']['tedavi_id']['duzeltme'], 1)
        self.assertEqual(rapor['siniflar']['tedavi_id']['degisiklik_yok'], 1)
        self.assertEqual([x['satir_no'] for x in rapor['metin_taramasi']['satirlar']], [2])
        _, plan2 = self._calistir()
        self.assertEqual(json.dumps(plan, sort_keys=True), json.dumps(plan2, sort_keys=True))
        md = D.markdown(rapor, plan)
        self.assertIn('UPDATE `sonuc` SET `tedavi_id` = NULL', md)

    def test_beklenmeyen_sozluk_farki_cikis_2(self):
        self.args.beklenen_fark = []
        rapor, _ = self._calistir()
        self.assertEqual(D.cikis_kodu(rapor), 2)

    def test_donmus_baglantidan_sapma_cikis_3(self):
        yol = Path(self.args.rag) / DOC / 'kayitlar.json'
        kay = json.loads(yol.read_text(encoding='utf-8'))
        kay[0]['tedavi_id'] = 37
        yol.write_text(json.dumps(kay), encoding='utf-8')
        rapor, _ = self._calistir()
        self.assertEqual(D.cikis_kodu(rapor), 3)

    def test_eksik_kimlik_cikis_4(self):
        rapor, _ = self._calistir(plan=lambda *a, **kw: _sahte_plan(*a, eksik=[{'kimlik': 999}], **kw))
        self.assertEqual(D.cikis_kodu(rapor), 4)

    def test_oynatmalar_farkli_icerik_cikis_4(self):
        def plan(kayitlar, mevcut, **kw):
            p = _sahte_plan(kayitlar, mevcut, **kw)
            if kayitlar[0]['tedavi_id'] is None:                   # güncel sözlük oynatması farklı ölçüt üretir
                p['ekle'][0]['olcut'] = 'baska'
            return p
        rapor, _ = self._calistir(plan=plan)
        self.assertEqual(D.cikis_kodu(rapor), 4)


if __name__ == '__main__':
    unittest.main()
