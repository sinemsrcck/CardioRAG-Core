"""evaluation.sonuc_baglanti_aktarim_plani: sentetik döküm ve karar dosyasıyla sınıflar, dokunulmayacak bayrakları,
karar dosyası denetimi, UPDATE önizlemesi ve çıkış kodları. Veritabanı yok."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from evaluation import sonuc_baglanti_aktarim_plani as P
from evaluation.sonuc_baglanti_duzeltme import satir_kimligi

M = 'MAK-1'


def _q(v):
    return 'NULL' if v is None else (str(v) if isinstance(v, int) else "'" + v.replace("'", "''") + "'")


def _dump(satirlar, tani=((67, 'PLR tr', 'Platelet-to-lymphocyte ratio'),)):
    s = ["CREATE TABLE `hastalik` (\n  `hastalik_id` int NOT NULL,\n  `ad_tr` varchar(500) NOT NULL,\n"
         "  `ad_en` varchar(500) DEFAULT NULL,\n  PRIMARY KEY (`hastalik_id`)\n) ENGINE=InnoDB;",
         "INSERT INTO `hastalik` VALUES (1,'Akut koroner sendromlar','Acute coronary syndromes');",
         "CREATE TABLE `tani` (\n  `tani_id` int NOT NULL,\n  `ad_tr` varchar(500) NOT NULL,\n"
         "  `ad_en` varchar(500) DEFAULT NULL,\n  PRIMARY KEY (`tani_id`)\n) ENGINE=InnoDB;"]
    if tani:
        s.append('INSERT INTO `tani` VALUES ' + ','.join(f'({i},{_q(a)},{_q(b)})' for i, a, b in tani) + ';')
    s += ["CREATE TABLE `tedavi` (\n  `tedavi_id` int NOT NULL,\n  `ad_tr` varchar(500) NOT NULL,\n"
          "  `ad_en` varchar(500) DEFAULT NULL,\n  PRIMARY KEY (`tedavi_id`)\n) ENGINE=InnoDB;",
          "INSERT INTO `tedavi` VALUES (98,'Dapagliflozin','Dapagliflozin');",
          "CREATE TABLE `sonuc` (\n  `makale_id` varchar(64) NOT NULL,\n  `satir_no` int NOT NULL,\n"
          "  `hastalik_id` int DEFAULT NULL,\n  `tedavi_id` int DEFAULT NULL,\n  `tani_id` int DEFAULT NULL,\n"
          "  `olcut` varchar(500) DEFAULT NULL,\n  `deger` varchar(255) DEFAULT NULL,\n"
          "  `kanit_sayfa` varchar(255) DEFAULT NULL,\n  `kanit_cumle` text,\n"
          "  PRIMARY KEY (`makale_id`,`satir_no`)\n) ENGINE=InnoDB;"]
    vals = [f"({_q(r['makale_id'])},{r['satir_no']},{_q(r.get('hastalik_id'))},{_q(r.get('tedavi_id'))},"
            f"{_q(r.get('tani_id'))},{_q(r['olcut'])},{_q(r.get('deger'))},'3',{_q(r['kanit_cumle'])})"
            for r in satirlar]
    s.append('INSERT INTO `sonuc` VALUES ' + ','.join(vals) + ';')
    return '\n'.join(s) + '\n'


def _satir(no, **k):
    r = {'makale_id': M, 'satir_no': no, 'olcut': f'ölçüt {no}', 'deger': f'{no}.5',
         'kanit_cumle': f"Kanıt cümlesi {no} (O'Brien)."}
    r.update(k)
    return r


def _kabul(r, alan, beklenen, onerilen, ad=None):
    return {'makale_id': r['makale_id'], 'satir_no': r['satir_no'], 'alan': alan, 'beklenen_mevcut': beklenen,
            'onerilen': onerilen, 'onerilen_ad': ad, 'referans_satir_kimligi': satir_kimligi(r), 'kaynak': 'test'}


def _dokunma(r, alan, korunan, red=None):
    return {'makale_id': r['makale_id'], 'satir_no': r['satir_no'], 'alan': alan, 'korunan_deger': korunan,
            'reddedilen_oneri': red, 'referans_satir_kimligi': satir_kimligi(r), 'neden_kodu': 'test', 'neden': 't'}


PLR = {'ad_tr': 'PLR tr', 'ad_en': 'Platelet-to-lymphocyte ratio', 'kaynak': 'test'}


def _kararlar(kabul, dokunma=()):
    return {'bicim': P.KARAR_BICIMI, 'kabul': list(kabul), 'dokunulmayacak': list(dokunma)}


class SiniflarTesti(unittest.TestCase):
    def setUp(self):
        self.r1 = _satir(1, tedavi_id=98)
        self.r2 = _satir(2)
        self.r3 = _satir(3, tani_id=67)

    def _sinif(self, karar, satirlar, **k):
        plan = P.plan_olustur(_kararlar([karar]), [], _dump(satirlar, **k))
        return plan['kabul'][0]

    def test_uygulanabilir_null_ve_id(self):
        o = self._sinif(_kabul(self.r1, 'tedavi_id', 98, None), [self.r1])
        self.assertEqual(o['sinif'], 'uygulanabilir')
        self.assertIn('kalicilik', o)
        self.assertFalse(o['kalicilik']['aktarim_disi_karari_var'])
        self.assertIn("`tedavi_id` <=> 98", o['update_onizleme'])
        self.assertIn(satir_kimligi(self.r1), o['update_onizleme'])
        o = self._sinif(_kabul(self.r2, 'tani_id', None, 67, PLR), [self.r2])
        self.assertEqual(o['sinif'], 'uygulanabilir')
        self.assertNotIn('kalicilik', o)
        self.assertIn("SET `tani_id` = 67", o['update_onizleme'])
        self.assertIn("`tani_id` <=> NULL", o['update_onizleme'])

    def test_zaten_uygulanmis(self):
        o = self._sinif(_kabul(self.r3, 'tani_id', None, 67, PLR), [self.r3])
        self.assertEqual(o['sinif'], 'zaten_uygulanmis')
        self.assertNotIn('update_onizleme', o)

    def test_hizasiz_satir_yok_ve_kayma(self):
        k = _kabul(self.r2, 'tani_id', None, 67, PLR)
        o = self._sinif(k, [self.r1])
        self.assertEqual((o['sinif'], o['nedenler']), ('hizasiz', ['satir_yok']))
        kaymis = dict(self.r2, satir_no=7)
        degisik = dict(self.r2, deger='9.9')
        o = self._sinif(k, [degisik, kaymis])
        self.assertEqual(o['sinif'], 'hizasiz')
        self.assertEqual(o['nedenler'], ['kimlik_tutmuyor'])
        self.assertEqual(o['ayni_kimlik_baska_satir'], [7])
        self.assertNotIn('update_onizleme', o)

    def test_mevcut_degismis(self):
        o = self._sinif(_kabul(self.r1, 'tedavi_id', 53, None), [self.r1])
        self.assertEqual(o['sinif'], 'mevcut_degismis')
        self.assertNotIn('update_onizleme', o)

    def test_hedef_yok_ve_ad_farki(self):
        k = _kabul(self.r2, 'tani_id', None, 67, PLR)
        self.assertEqual(self._sinif(k, [self.r2], tani=())['sinif'], 'hedef_yok')
        o = self._sinif(k, [self.r2], tani=((67, 'PLR tr', 'Başka ad'),))
        self.assertEqual(o['sinif'], 'hedef_yok')
        # ad_en ikisinde de NULL olsa bile ad_tr karşılaştırılır
        k2 = _kabul(self.r2, 'tani_id', None, 67, {'ad_tr': 'X', 'ad_en': None})
        self.assertEqual(self._sinif(k2, [self.r2], tani=((67, 'Y', None),))['sinif'], 'hedef_yok')


class DokunulmayacakTesti(unittest.TestCase):
    def test_bayraklar_ve_aktarim_disi(self):
        r1, r2, r4 = _satir(1, tani_id=54), _satir(2, tani_id=20), _satir(4, tedavi_id=37)
        dokunma = [_dokunma(r1, 'tani_id', 54), _dokunma(r2, 'tani_id', 2)]
        disi = [{'makale_id': M, 'satir_no': 4, 'alan': 'tedavi_id', 'onerilen_id': 37, 'neden': 'n'},
                {'makale_id': M, 'satir_no': 1, 'alan': 'tedavi_id', 'onerilen_id': 37, 'neden': 'n'}]
        plan = P.plan_olustur(_kararlar([], dokunma), disi, _dump([r1, r2, r4]))
        d = {(x['satir_no'], x['alan']): x for x in plan['dokunulmayacak']}
        self.assertEqual(d[(1, 'tani_id')]['bayraklar'], [])
        self.assertEqual(d[(2, 'tani_id')]['bayraklar'], ['korunan_deger_degismis'])
        self.assertEqual(d[(4, 'tedavi_id')]['bayraklar'], ['aktarim_disi_onerisi_hedefte'])
        self.assertEqual(d[(1, 'tedavi_id')]['bayraklar'], [])
        self.assertEqual(plan['sayilar']['bayrakli_dokunulmayacak'], 2)
        self.assertEqual(P.cikis_kodu(plan), 3)

    def test_kimlik_tutmuyor(self):
        r = _satir(1, tani_id=54)
        plan = P.plan_olustur(_kararlar([], [_dokunma(r, 'tani_id', 54)]), [], _dump([dict(r, olcut='başka')]))
        self.assertEqual(plan['dokunulmayacak'][0]['bayraklar'], ['kimlik_tutmuyor'])


class KararDenetimiTesti(unittest.TestCase):
    def setUp(self):
        self.r = _satir(1, tedavi_id=98)

    def _hata(self, kararlar, disi=()):
        with self.assertRaises(P.KararHatasi) as c:
            P.plan_olustur(kararlar, list(disi), _dump([self.r]))
        return str(c.exception)

    def test_cift_ve_cakisma(self):
        k = _kabul(self.r, 'tedavi_id', 98, None)
        self.assertIn('iki kez', self._hata(_kararlar([k, copy.deepcopy(k)])))
        self.assertIn('iki kez', self._hata(_kararlar([k], [_dokunma(self.r, 'tedavi_id', 98)])))
        disi = [{'makale_id': M, 'satir_no': 1, 'alan': 'tedavi_id', 'onerilen_id': 98}]
        self.assertIn('aktarım dışı', self._hata(_kararlar([k]), disi))

    def test_beklenen_esit_onerilen_ve_ad_eksik(self):
        self.assertIn('beklenen_mevcut = onerilen', self._hata(_kararlar([_kabul(self.r, 'tedavi_id', 98, 98, PLR)])))
        self.assertIn('onerilen_ad yok', self._hata(_kararlar([_kabul(self.r, 'tedavi_id', None, 5)])))

    def test_bicim(self):
        k = _kararlar([])
        k['bicim'] = 'baska'
        self.assertIn('bicim', self._hata(k))


class CiktiTesti(unittest.TestCase):
    def test_onizleme_sql_ve_main(self):
        r1, r2 = _satir(1, tedavi_id=98), _satir(2)
        kararlar = _kararlar([_kabul(r1, 'tedavi_id', 98, None), _kabul(r2, 'tani_id', None, 67, PLR)])
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / 'd.sql').write_text(_dump([r1, r2]), encoding='utf-8')
            (t / 'k.json').write_text(json.dumps(kararlar, ensure_ascii=False), encoding='utf-8')
            (t / 'a.json').write_text(json.dumps({'kararlar': []}), encoding='utf-8')
            sql_once = (t / 'd.sql').read_bytes()
            kod = P.main(['--sql', str(t / 'd.sql'), '--kararlar', str(t / 'k.json'), '--aktarim-disi',
                          str(t / 'a.json'), '--cikti', str(t / 'c')])
            self.assertEqual(kod, 0)
            self.assertEqual((t / 'd.sql').read_bytes(), sql_once)
            sql = (t / 'c' / 'onizleme.sql').read_text(encoding='utf-8')
            plan = json.loads((t / 'c' / 'plan.json').read_text(encoding='utf-8'))
            self.assertTrue(plan['uygulanmadi'])
            self.assertEqual(set(plan['girdiler']), {'sql', 'kararlar', 'aktarim_disi'})
            self.assertTrue((t / 'c' / 'rapor.md').is_file())
        satirlar = [s for s in sql.splitlines() if s and not s.startswith('--')]
        self.assertEqual(satirlar[0], 'START TRANSACTION;')
        self.assertEqual(satirlar[-1], 'ROLLBACK;')
        self.assertFalse([s for s in satirlar if 'COMMIT' in s.upper()])
        self.assertEqual(sum(s.startswith('UPDATE') for s in satirlar), 2)
        self.assertEqual(satirlar.count('SELECT ROW_COUNT();'), 2)

    def test_cikis_kodu_oneri_yok(self):
        r = _satir(1, tedavi_id=98)
        plan = P.plan_olustur(_kararlar([_kabul(r, 'tedavi_id', 53, None)]), [], _dump([r]))
        self.assertEqual(P.cikis_kodu(plan), 3)

    def test_karar_hatasi_cikis_2(self):
        r = _satir(1, tedavi_id=98)
        k = _kabul(r, 'tedavi_id', 98, None)
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / 'd.sql').write_text(_dump([r]), encoding='utf-8')
            (t / 'k.json').write_text(json.dumps(_kararlar([k, k])), encoding='utf-8')
            (t / 'a.json').write_text(json.dumps({'kararlar': []}), encoding='utf-8')
            self.assertEqual(P.main(['--sql', str(t / 'd.sql'), '--kararlar', str(t / 'k.json'),
                                     '--aktarim-disi', str(t / 'a.json'), '--cikti', str(t / 'c')]), 2)
            self.assertFalse((t / 'c').exists())


class GercekKararDosyasiTesti(unittest.TestCase):
    """Depodaki karar dosyası: 27 kabul, 20 dokunulmayacak, kendi içinde ve aktarım dışı kararlarla tutarlı."""

    def test_karar_dosyasi(self):
        k = json.loads(P.KARARLAR.read_text(encoding='utf-8'))
        disi = json.loads(P.AKTARIM_DISI.read_text(encoding='utf-8'))['kararlar']
        self.assertEqual(P.kararlari_denetle(k, disi), [])
        self.assertEqual(len(k['kabul']), 27)
        self.assertEqual(len(k['dokunulmayacak']), 20)
        from collections import Counter
        self.assertEqual(Counter(x['kaynak'] for x in k['kabul']),
                         {'sozluk_duzeltme': 1, 'sozlukten_bagimsiz': 11, 'phase1_oneri': 15})


if __name__ == '__main__':
    unittest.main()
