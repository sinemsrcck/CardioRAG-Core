import json
import tempfile
import unittest
from pathlib import Path

from src import iliski_normalize as N
from src.normal_sozluk import KAYIT_BICIMI, anahtar


def _v(vid, ad_en, ad_tr=None):
    return {'id': vid, 'ad_en': ad_en, 'ad_tr': ad_tr, 'anahtar': anahtar(ad_en)}


KAYIT = {
    'bicim': KAYIT_BICIMI,
    'tani': {'varliklar': [_v(1, 'Echocardiography', 'Ekokardiyografi'),
                           _v(2, 'Cardiac magnetic resonance (CMR)'),
                           _v(3, 'Cardiac scintigraphy (CS)'),
                           _v(4, 'Coronary sinus study (CS)'),
                           _v(5, 'Transthoracic echo')],
             'son_id': 5, 'birlestir': {anahtar('Transthoracic echo'): anahtar('Echocardiography')},
             'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
    'tedavi': {'varliklar': [_v(10, 'Aspirin'), _v(11, 'Beta blocker')], 'son_id': 11, 'birlestir': {},
               'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
    'hastalik': {'varliklar': [_v(20, 'Heart failure')], 'son_id': 20, 'birlestir': {},
                 'reddet': [], 'olumsuz_degil': [], 'kendi_adi': []},
}


def _k(kategori, varlik, hastalik=None, makale='M1', kanit='kanit'):
    return {'kategori': kategori, 'varlik_en': varlik, 'hastalik_en': hastalik, 'kanit_cumle': kanit,
            'makale_id': makale}


class IliskiNormalizeTest(unittest.TestCase):
    def setUp(self):
        self.ix = N.indeksler_kur(KAYIT)

    def _tek(self, kayit):
        return N.normalize_et([kayit], self.ix)[0]

    def test_birebir(self):
        k = self._tek(_k('tedavi', 'Aspirin', 'Heart failure'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu'], k['hastalik_id']), (10, 'birebir', 20))

    def test_cogul_yazim_farki_anahtar(self):
        k = self._tek(_k('tedavi', 'Beta blockers'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (11, 'birebir'))

    def test_birlestir_takip(self):
        k = self._tek(_k('tani', 'Transthoracic echo'))
        self.assertEqual(k['varlik_id'], 1)

    def test_tur_kisiti(self):
        k = self._tek(_k('tani', 'Aspirin'))
        self.assertIsNone(k['varlik_id'])
        self.assertEqual(k['eslesme_yolu'], 'yok')

    def test_uzun_ad_kisaltma(self):
        k = self._tek(_k('tani', 'Cardiac magnetic resonance imaging (CMR)'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (2, 'uzun_ad'))

    def test_kisaltma_tek_ve_cok_anlamli(self):
        k = self._tek(_k('tani', 'CMR'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (2, 'kisaltma'))
        k = self._tek(_k('tani', 'CS'))
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (None, 'belirsiz'))

    def test_eslesmeyen_oneri_gruplu(self):
        n = N.normalize_et([_k('tani', 'Holter monitoring', makale='M1', kanit='a'),
                            _k('tani', 'Holter monitorings', makale='M2', kanit='b'),
                            _k('tedavi', 'Aspirin')], self.ix)
        oneriler = N.yeni_varlik_onerileri(n)
        self.assertEqual(len(oneriler), 1)
        o = oneriler[0]
        self.assertEqual((o['tur'], o['kayit_sayisi'], o['makale_idler']), ('tani', 2, ['M1', 'M2']))
        self.assertEqual(o['ornek_kanitlar'], ['a', 'b'])

    @staticmethod
    def _sozluk(**tablolar):
        return {'arayuz_surumu': 'normal-sozluk-v1', 'hastalik': [], 'semptom': [], 'tani': [], 'tedavi': [],
                **tablolar}

    def test_sozluk_yuzey_bicimi_eslesme(self):
        sozluk = self._sozluk(tedavi=[{'tedavi_id': 10, 'ad_en': 'Aspirin', 'ad_tr': 'Aspirin',
                                       'yuzey_bicimleri': ['acetylsalicylic acid', 'ASA']}])
        ix = N.indeksler_kur(KAYIT, sozluk)
        k = N.normalize_et([_k('tedavi', 'Acetylsalicylic acid')], ix)[0]
        self.assertEqual((k['varlik_id'], k['eslesme_yolu']), (10, 'birebir'))
        o = N.ozet([k], ix)
        self.assertEqual(o['yuzey_bicimi_sayisi'], 2)
        self.assertEqual(o['sozluk_uyumsuz'], [])

    def test_sozluk_kimlik_uyumsuz(self):
        sozluk = self._sozluk(tedavi=[{'tedavi_id': 99, 'ad_en': 'Aspirin', 'yuzey_bicimleri': ['ASA']},
                                      {'tedavi_id': 11, 'ad_en': 'Clopidogrel', 'yuzey_bicimleri': ['Plavix']}])
        ix = N.indeksler_kur(KAYIT, sozluk)
        n = N.normalize_et([_k('tedavi', 'ASA'), _k('tedavi', 'Plavix')], ix)
        self.assertTrue(all(k['varlik_id'] is None for k in n))
        o = N.ozet(n, ix)
        self.assertEqual(o['yuzey_bicimi_sayisi'], 0)
        self.assertEqual([(u['kimlik'], u['neden']) for u in o['sozluk_uyumsuz']],
                         [(99, 'kimlik_yok'), (11, 'ad_en_farkli')])
        with self.assertRaises(ValueError):
            N.indeksler_kur(KAYIT, {'arayuz_surumu': 'normal-sozluk-v1', 'tani': []})

    def test_makale_id_none_reddediliyor(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kayit_yolu = d / 'kayit.json'
            kayit_yolu.write_text(json.dumps(KAYIT, ensure_ascii=False), encoding='utf-8')
            (d / 'girdi' / 'abc').mkdir(parents=True)
            (d / 'girdi' / 'abc' / 'kayitlar.json').write_text(
                json.dumps([_k('tedavi', 'Aspirin', makale=None), _k('tedavi', 'Aspirin')]), encoding='utf-8')
            o = N.calistir(d / 'girdi', kayit_yolu)
            self.assertEqual(o['makale_id_yok'], 1)
            self.assertEqual(o['kayit'], 1)
            red = json.loads((d / 'girdi' / 'normalize' / 'reddedilenler.json').read_text(encoding='utf-8'))
            self.assertEqual([r['neden'] for r in red], ['makale_id_yok'])

    def test_kayit_defteri_degismiyor(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            kayit_yolu = d / 'kayit.json'
            kayit_yolu.write_text(json.dumps(KAYIT, ensure_ascii=False), encoding='utf-8')
            once = kayit_yolu.read_bytes()
            (d / 'girdi' / 'abc').mkdir(parents=True)
            (d / 'girdi' / 'abc' / 'kayitlar.json').write_text(
                json.dumps([_k('tedavi', 'Aspirin'), _k('tani', 'CS'), _k('tani', 'Holter monitoring')]),
                encoding='utf-8')
            o = N.calistir(d / 'girdi', kayit_yolu)
            self.assertEqual(kayit_yolu.read_bytes(), once)
            self.assertEqual(o['eslesme_yolu'], {'birebir': 1, 'belirsiz': 1, 'yok': 1})
            cikti = d / 'girdi' / 'normalize'
            for ad in ('eslesen', 'yeni_varlik_onerileri', 'belirsiz', 'ozet'):
                self.assertTrue((cikti / f'{ad}.json').exists())


    # --- elle sözlük kararları ----------------------------------------------
    @staticmethod
    def _kararlar(d, kararlar, yeni=()):
        yol = Path(d) / 'kararlar.json'
        yol.write_text(json.dumps({'bicim': N.KARAR_BICIMI, 'kararlar': kararlar, 'yeni_varliklar': list(yeni)},
                                  ensure_ascii=False), encoding='utf-8')
        return yol

    @staticmethod
    def _ortam(d, kayitlar):
        d = Path(d)
        kayit_yolu = d / 'kayit.json'
        kayit_yolu.write_text(json.dumps(KAYIT, ensure_ascii=False), encoding='utf-8')
        (d / 'girdi' / 'abc').mkdir(parents=True)
        (d / 'girdi' / 'abc' / 'kayitlar.json').write_text(json.dumps(kayitlar, ensure_ascii=False), encoding='utf-8')
        return kayit_yolu

    YUZEY = {'tur': 'tedavi', 'anahtar': anahtar('ASA tablet'), 'yuzey_bicimi': 'ASA tablet',
             'karar': 'yuzey_bicimi', 'varlik_id': 10}
    YENI_KARAR = {'tur': 'tani', 'anahtar': anahtar('Holter monitoring'), 'yuzey_bicimi': 'Holter monitoring',
                  'karar': 'yeni_varlik'}
    YENI = {'tur': 'tani', 'id': 6, 'ad_en': 'Holter monitoring', 'ad_tr': 'Holter izlemi', 'tur_degeri': 'test'}

    def test_karar_yuzey_mevcut_id(self):
        with tempfile.TemporaryDirectory() as d:
            kararlar = N.kararlar_oku(self._kararlar(d, [self.YUZEY]))
        n = N.normalize_et([_k('tedavi', 'ASA tablet')], self.ix)
        kalan, red = N.kararlari_uygula(n, kararlar)
        self.assertEqual(red, [])
        self.assertEqual((kalan[0]['varlik_id'], kalan[0]['eslesme_yolu']), (10, 'karar_yuzey'))
        self.assertEqual(len(kalan[0]['kayit_kimligi']), 64)

    def test_karar_yeni_varlik_id(self):
        with tempfile.TemporaryDirectory() as d:
            kararlar = N.kararlar_oku(self._kararlar(d, [self.YENI_KARAR], [self.YENI]))
        kalan, _ = N.kararlari_uygula(N.normalize_et([_k('tani', 'Holter monitorings')], self.ix), kararlar)
        self.assertEqual((kalan[0]['varlik_id'], kalan[0]['eslesme_yolu']), (6, 'karar_yeni'))

    def test_karar_reddet_iliskiye_girmiyor(self):
        karar = {'tur': 'tani', 'anahtar': anahtar('AF symptoms'), 'yuzey_bicimi': 'AF symptoms',
                 'karar': 'reddet', 'neden': 'genel ifade'}
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [_k('tani', 'AF symptoms'), _k('tedavi', 'Aspirin')])
            o = N.calistir(Path(d) / 'girdi', kayit_yolu, kararlar_yolu=self._kararlar(d, [karar]))
            cikti = Path(d) / 'girdi' / 'normalize'
            eslesen = json.loads((cikti / 'eslesen.json').read_text(encoding='utf-8'))
            red = json.loads((cikti / 'reddedilenler.json').read_text(encoding='utf-8'))
            oneriler = json.loads((cikti / 'yeni_varlik_onerileri.json').read_text(encoding='utf-8'))
        self.assertEqual([k['varlik_en'] for k in eslesen], ['Aspirin'])
        self.assertEqual([r['neden'] for r in red], ['karar_reddet'])
        self.assertEqual(oneriler, [])
        self.assertEqual(o['karar_reddet'], 1)

    def test_kayit_guncelle_bayragi(self):
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [_k('tani', 'Holter monitoring')])
            kararlar = self._kararlar(d, [self.YENI_KARAR], [self.YENI])
            once = kayit_yolu.read_bytes()
            o = N.calistir(Path(d) / 'girdi', kayit_yolu, kararlar_yolu=kararlar)
            self.assertEqual(kayit_yolu.read_bytes(), once)
            self.assertFalse(o['kayit_guncelleme']['yazildi'])
            self.assertEqual(o['eslesme_yolu'], {'karar_yeni': 1})
            N.calistir(Path(d) / 'girdi', kayit_yolu, kararlar_yolu=kararlar, kayit_guncelle=True)
            tani = json.loads(kayit_yolu.read_text(encoding='utf-8'))['tani']
        self.assertEqual(tani['son_id'], 6)
        self.assertEqual(tani['varliklar'][-1], {'id': 6, 'anahtar': anahtar('Holter monitoring'),
                                                 'ad_en': 'Holter monitoring', 'ad_tr': 'Holter izlemi',
                                                 'icd10': None, 'tur': 'test'})

    def test_sira_disi_id_hata(self):
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [_k('tani', 'Holter monitoring')])
            kararlar = self._kararlar(d, [self.YENI_KARAR], [dict(self.YENI, id=8)])
            once = kayit_yolu.read_bytes()
            with self.assertRaises(ValueError):
                N.calistir(Path(d) / 'girdi', kayit_yolu, kararlar_yolu=kararlar, kayit_guncelle=True)
            self.assertEqual(kayit_yolu.read_bytes(), once)
            self.assertFalse((Path(d) / 'girdi' / 'normalize').exists())

    def test_sozluk_cikti_yeni_varlik_ve_yuzey(self):
        sozluk = self._sozluk(tedavi=[{'tedavi_id': 10, 'ad_en': 'Aspirin', 'ad_tr': 'Aspirin',
                                       'yuzey_bicimleri': []}])
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [
                _k('tani', 'Holter monitoring', kanit='24-hour Holter monitoring was performed.'),
                _k('tedavi', 'ASA tablet', kanit='Each ASA tablet contained 100 mg.')])
            kararlar = self._kararlar(d, [self.YUZEY, self.YENI_KARAR], [self.YENI])
            cikti = Path(d) / 'sozluk_yeni.json'
            N.calistir(Path(d) / 'girdi', kayit_yolu, sozluk=sozluk, kararlar_yolu=kararlar, sozluk_cikti=cikti,
                       sozluk_denetle=lambda data, icd10: [], icd10_kodlari=set())
            yeni = json.loads(cikti.read_text(encoding='utf-8'))
        tani = [v for v in yeni['tani'] if v.get('tani_id') == 6]
        self.assertEqual(len(tani), 1)
        self.assertEqual(tani[0]['yuzey_bicimleri'], ['Holter monitoring'])
        self.assertEqual(len(tani[0]['kaynak_adaylar']), 1)
        self.assertEqual((tani[0]['ad_tr'], tani[0]['tur']), ('Holter izlemi', 'test'))
        self.assertEqual(yeni['tedavi'][0]['yuzey_bicimleri'], ['ASA tablet'])
        self.assertEqual(sozluk['tedavi'][0]['yuzey_bicimleri'], [])   # girdi değişmez

    def test_yeni_varlik_yuzey_ad_en_anahtarinda_bos_degil(self):
        kayitlar = [dict(_k('tani', 'Holter monitorings', kanit='Holter monitorings were reviewed.'),
                         kayit_kimligi='x', varlik_id=6, eslesme_yolu='karar_yeni'),
                    dict(_k('tani', 'Holter monitorings', kanit='Holter monitorings were reviewed.'),
                         kayit_kimligi='y', varlik_id=6, eslesme_yolu='karar_yeni')]
        out, _ = N.sozluk_ciktisi(self._sozluk(), kayitlar, [self.YENI])
        self.assertEqual(out['tani'][0]['yuzey_bicimleri'], ['Holter monitorings'])
        with self.assertRaises(ValueError):
            N.sozluk_ciktisi(self._sozluk(), [dict(kayitlar[0], kanit_cumle='yok')], [self.YENI])

    def test_kayit_guncelle_sonrasi_sozluk_yeniden_uretiliyor(self):
        """Kayıt defteri güncellendikten sonra yeni varlığın kayıtları karar_yeni değil birebir eşleşir;
        sözlük çıktısı yine aynı biçimlerle üretilmeli."""
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [_k('tani', 'Holter monitoring', kanit='24-hour Holter monitoring was performed.')])
            kararlar = self._kararlar(d, [self.YENI_KARAR], [self.YENI])
            cikti = Path(d) / 'sozluk_yeni.json'
            ortak = dict(sozluk=self._sozluk(), kararlar_yolu=kararlar, sozluk_cikti=cikti,
                         sozluk_denetle=lambda data, icd10: [], icd10_kodlari=set())
            N.calistir(Path(d) / 'girdi', kayit_yolu, kayit_guncelle=True, **ortak)
            ilk = cikti.read_bytes()
            o = N.calistir(Path(d) / 'girdi', kayit_yolu, **ortak)
            self.assertEqual(o['eslesme_yolu'], {'birebir': 1})
            self.assertEqual(cikti.read_bytes(), ilk)

    def test_karar_makale_siniri(self):
        karar = dict(self.YUZEY, makale_idler=['M1'])
        with tempfile.TemporaryDirectory() as d:
            kararlar = N.kararlar_oku(self._kararlar(d, [karar]))
        n = N.normalize_et([_k('tedavi', 'ASA tablet', makale='M1'), _k('tedavi', 'ASA tablet', makale='M2')], self.ix)
        kalan, red = N.kararlari_uygula(n, kararlar)
        self.assertEqual(red, [])
        self.assertEqual([(k['makale_id'], k['eslesme_yolu'], k.get('varlik_id')) for k in kalan],
                         [('M1', 'karar_yuzey', 10), ('M2', 'yok', None)])

    def test_makale_idler_olmayan_karar_her_yerde(self):
        with tempfile.TemporaryDirectory() as d:
            kararlar = N.kararlar_oku(self._kararlar(d, [self.YUZEY]))
        n = N.normalize_et([_k('tedavi', 'ASA tablet', makale='M1'), _k('tedavi', 'ASA tablet', makale='M2')], self.ix)
        kalan, _ = N.kararlari_uygula(n, kararlar)
        self.assertEqual([k['eslesme_yolu'] for k in kalan], ['karar_yuzey', 'karar_yuzey'])

    def _sozluk_aspirin(self, yuzey=()):
        return self._sozluk(tedavi=[{'tedavi_id': 10, 'ad_en': 'Aspirin', 'ad_tr': 'Aspirin',
                                     'yuzey_bicimleri': list(yuzey)}])

    def test_sozluk_yuzey_bicimi_false_karar_uygulaniyor_bicim_yazilmiyor(self):
        karar = dict(self.YUZEY, sozluk_yuzey_bicimi=False)
        with tempfile.TemporaryDirectory() as d:
            kararlar = N.kararlar_oku(self._kararlar(d, [karar]))
        kalan, _ = N.kararlari_uygula(N.normalize_et([_k('tedavi', 'ASA tablet', kanit='One ASA tablet daily.')],
                                                     self.ix), kararlar)
        self.assertEqual((kalan[0]['varlik_id'], kalan[0]['eslesme_yolu']), (10, 'karar_yuzey'))
        self.assertNotIn('sozluk_yuzey_bicimi', kalan[0])            # eslesen.json değişmez
        out, _ = N.sozluk_ciktisi(self._sozluk_aspirin(), kalan, [], kararlar)
        self.assertEqual(out['tedavi'][0]['yuzey_bicimleri'], [])

    def _ek(self, bicim='aspirine'):
        return {'kararlar': {}, 'yeni_varliklar': [],
                'ek_yuzey_bicimleri': [{'tur': 'tedavi', 'varlik_id': 10, 'yuzey_bicimi': bicim}]}

    def test_ek_yuzey_bicimi_birebir_kayittan(self):
        kayitlar = N.normalize_et([_k('tedavi', 'Aspirin', kanit='Aspirin (aspirine) was given.')], self.ix)
        self.assertEqual(kayitlar[0]['eslesme_yolu'], 'birebir')
        out, ist = N.sozluk_ciktisi(self._sozluk_aspirin(['Aspirin']), kayitlar, [], self._ek())
        self.assertEqual(out['tedavi'][0]['yuzey_bicimleri'], ['Aspirin', 'aspirine'])
        self.assertEqual(ist['ek_yuzey_bicimi'], 1)
        out, ist = N.sozluk_ciktisi(self._sozluk_aspirin(['Aspirin', 'aspirine']), kayitlar, [], self._ek())
        self.assertEqual(out['tedavi'][0]['yuzey_bicimleri'], ['Aspirin', 'aspirine'])
        self.assertNotIn('ek_yuzey_bicimi', ist)

    def test_ek_yuzey_bicimi_kanitta_yoksa_hata(self):
        kayitlar = N.normalize_et([_k('tedavi', 'Aspirin', kanit='Aspirin was given.')], self.ix)
        with self.assertRaises(ValueError):
            N.sozluk_ciktisi(self._sozluk_aspirin(), kayitlar, [], self._ek())
        with self.assertRaises(ValueError):                           # varlık sözlükte yok
            N.sozluk_ciktisi(self._sozluk(), kayitlar, [], self._ek('Aspirin'))

    def test_ek_yuzey_bicimi_gecersiz_karar_dosyasi(self):
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'k.json'
            yol.write_text(json.dumps({'bicim': N.KARAR_BICIMI, 'kararlar': [], 'ek_yuzey_bicimleri': [
                {'tur': 'tedavi', 'varlik_id': '10', 'yuzey_bicimi': 'x'}]}), encoding='utf-8')
            with self.assertRaises(ValueError):
                N.kararlar_oku(yol)

    def test_sozluk_dogrulama_basarisiz_kayit_degismiyor(self):
        with tempfile.TemporaryDirectory() as d:
            kayit_yolu = self._ortam(d, [_k('tani', 'Holter monitoring', kanit='Holter monitoring was used.')])
            kararlar = self._kararlar(d, [self.YENI_KARAR], [self.YENI])
            once = kayit_yolu.read_bytes()
            cikti = Path(d) / 'sozluk_yeni.json'
            with self.assertRaises(ValueError):
                N.calistir(Path(d) / 'girdi', kayit_yolu, sozluk=self._sozluk(), kararlar_yolu=kararlar,
                           kayit_guncelle=True, sozluk_cikti=cikti, sozluk_denetle=lambda data, icd10: ['hata'], icd10_kodlari=set())
            self.assertEqual(kayit_yolu.read_bytes(), once)
            self.assertFalse(cikti.exists())
            self.assertFalse((Path(d) / 'girdi' / 'normalize').exists())


if __name__ == '__main__':
    unittest.main()
