"""normal_sozluk.ek_sutunlari_esitle / ek-esitle: kayıt defterindeki icd10 / tur değerlerinin sözlüğe denetimli
aktarılması; depo regresyonu (hastalık 40 = J82, sözlük ile kayıt ek sütunlarda tutarlı). DB yok."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from src import normal_sema as NS
from src import normal_sozluk as N
from src import sonuc_baglanti as B


H1, H2, H3 = 'a' * 64, 'b' * 64, 'c' * 64


def _kayit():
    return {t: {'varliklar': []} for t in ('hastalik', 'semptom', 'tani', 'tedavi')}


def _ornek():
    sozluk = {'arayuz_surumu': NS.ARAYUZ_SURUMU,
              'hastalik': [{'hastalik_id': 1, 'ad_tr': 'A', 'ad_en': 'A', 'icd10': None, 'kaynak_adaylar': [H1],
                            'yuzey_bicimleri': ['a']},
                           {'hastalik_id': 2, 'ad_tr': 'B', 'ad_en': 'B', 'icd10': 'I21', 'kaynak_adaylar': [H2],
                            'yuzey_bicimleri': ['b']}],
              'semptom': [], 'tani': [{'tani_id': 1, 'ad_tr': 'T', 'ad_en': 'T', 'tur': None, 'kaynak_adaylar': [H3],
                                       'yuzey_bicimleri': ['t']}], 'tedavi': []}
    kayit = _kayit()
    kayit['hastalik']['varliklar'] = [{'id': 1, 'icd10': 'J82'}, {'id': 2, 'icd10': 'I21'}]
    kayit['tani']['varliklar'] = [{'id': 1, 'tur': None}]
    return sozluk, kayit


class EkSutunlariEsitle(unittest.TestCase):
    def test_yalniz_ek_sutunlar_degisir(self):
        sozluk, kayit = _ornek()
        once = copy.deepcopy(sozluk)
        yeni, degisiklik = N.ek_sutunlari_esitle(sozluk, kayit)
        self.assertEqual(sozluk, once)                                   # girdi değişmez
        self.assertEqual(degisiklik, [{'tur': 'hastalik', 'id': 1, 'alan': 'icd10', 'onceki': None, 'yeni': 'J82'}])
        beklenen = copy.deepcopy(once)
        beklenen['hastalik'][0]['icd10'] = 'J82'
        self.assertEqual(yeni, beklenen)
        self.assertEqual(list(yeni['hastalik'][0]), list(once['hastalik'][0]))   # alan sırası korunur

    def test_kayittaki_dolu_ad_tr_yazilir_bos_ad_silinmez(self):
        sozluk, kayit = _ornek()
        kayit['hastalik']['varliklar'][0]['icd10'] = None
        kayit['hastalik']['varliklar'][1]['ad_tr'] = 'B yeni'           # TKD ad düzeltmesi gibi
        kayit['tani']['varliklar'][0]['ad_tr'] = ''                     # çevrilmemiş: sözlükteki ad kalır
        yeni, degisiklik = N.ek_sutunlari_esitle(sozluk, kayit)
        self.assertEqual(degisiklik, [{'tur': 'hastalik', 'id': 2, 'alan': 'ad_tr', 'onceki': 'B', 'yeni': 'B yeni'}])
        self.assertEqual(yeni['tani'][0]['ad_tr'], 'T')
        self.assertEqual(yeni['hastalik'][1]['ad_en'], 'B')             # ad_en kayıttan yazılmaz

    def test_kayitta_olmayan_id_hata(self):
        sozluk, kayit = _ornek()
        kayit['hastalik']['varliklar'].pop()
        with self.assertRaises(N.SozlukHatasi):
            N.ek_sutunlari_esitle(sozluk, kayit)


class EkEsitleKomutu(unittest.TestCase):
    def _calistir(self, sozluk, kayit, icd=('J82', 'I21')):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / 's.json').write_text(json.dumps(sozluk), encoding='utf-8')
            (t / 'k.json').write_text(json.dumps({'bicim': N.KAYIT_BICIMI, **kayit}), encoding='utf-8')
            loglar = []
            eski = N.referans_icd10
            N.referans_icd10 = lambda: set(icd)
            try:
                kod = N.ek_esitle(t / 's.json', t / 'c.json', t / 'k.json', log=loglar.append)
            finally:
                N.referans_icd10 = eski
            cikti = (t / 'c.json').read_bytes() if (t / 'c.json').exists() else None
        return kod, cikti, loglar

    def test_yazar_bicim_iliski_normalize_ile_ayni(self):
        sozluk, kayit = _ornek()
        kod, cikti, loglar = self._calistir(sozluk, kayit)
        self.assertEqual(kod, 0)
        self.assertNotIn(b'\r', cikti)
        self.assertFalse(cikti.endswith(b'\n'))
        self.assertEqual(json.loads(cikti)['hastalik'][0]['icd10'], 'J82')
        self.assertIn('"hatasiz"', loglar[-1])

    def test_kayitta_gecersiz_icd10_yazmaz(self):
        sozluk, kayit = _ornek()
        with self.assertRaises(N.SozlukHatasi):
            self._calistir(sozluk, kayit, icd=('I21',))

    def test_sozluk_dogrula_hatasinda_yazmaz(self):
        sozluk, kayit = _ornek()
        sozluk['hastalik'][1]['ad_tr'] = ''                              # sozluk_dogrula: boş ad
        kod, cikti, loglar = self._calistir(sozluk, kayit)
        self.assertEqual(kod, 3)
        self.assertIsNone(cikti)
        self.assertTrue(any(x.startswith('sozluk_dogrula:') for x in loglar))


class DepoRegresyonu(unittest.TestCase):
    def setUp(self):
        self.sozluk = json.loads(Path(B.GUNCEL_SOZLUK).read_text(encoding='utf-8'))
        self.kayit = N.kayit_oku(N.KAYIT_YOLU)

    def test_hastalik_40_j82(self):
        self.assertEqual([e['icd10'] for e in self.kayit['hastalik']['varliklar'] if e['id'] == 40], ['J82'])
        self.assertEqual([e['icd10'] for e in self.sozluk['hastalik'] if e['hastalik_id'] == 40], ['J82'])
        self.assertIn('J82', NS.referans_icd10())

    def test_tkd_st_adlari_72_90(self):
        beklenen = {72: ('ST yükselmesiz miyokart enfarktüsü', 'Non–ST-segment elevation myocardial infarction'),
                    90: ('ST yükselmeli miyokart enfarktüsü', 'ST-segment elevation myocardial infarction')}
        kayit = {e['id']: (e['ad_tr'], e['ad_en']) for e in self.kayit['hastalik']['varliklar'] if e['id'] in beklenen}
        sozluk = {e['hastalik_id']: (e['ad_tr'], e['ad_en']) for e in self.sozluk['hastalik']
                  if e['hastalik_id'] in beklenen}
        self.assertEqual(kayit, beklenen)
        self.assertEqual(sozluk, beklenen)
        tedavi = [e['ad_tr'] for e in self.sozluk['tedavi'] if e['tedavi_id'] == 108]
        self.assertEqual(tedavi, ['İntraaortik balon pompası'])          # 108'e dokunulmadı

    def test_sozluk_kayitla_ek_sutunlarda_tutarli_ve_gecerli(self):
        yeni, degisiklik = N.ek_sutunlari_esitle(self.sozluk, self.kayit)
        self.assertEqual(degisiklik, [])
        self.assertEqual(N.kayit_denetle(self.kayit, NS.referans_icd10()), [])
        self.assertEqual(NS.sozluk_dogrula(self.sozluk, NS.referans_icd10()), [])


if __name__ == '__main__':
    unittest.main()
