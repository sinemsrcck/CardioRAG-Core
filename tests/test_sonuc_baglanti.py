"""src/sonuc_baglanti.py: sözlük arayüzüyle (normal-sozluk-v1) uyumlu bağlantı ve ortak aday dışa aktarımı.
Sözlük / ilişki modüllerine yazılmaz; yalnız arayüzleri kullanılır. Sentetik veri."""
import json
import tempfile
import unittest
from pathlib import Path

from src import normal_sema as NS
from src import sonuc_baglanti as B
from src import sonuc_cikarim as C

KANIT = ('In patients with atrial fibrillation, catheter ablation significantly reduced mortality '
         '(HR 0.60, 95% CI 0.42-0.86).')


def kayit(**kw):
    k = C._kayit('M-1', 'a' * 64, 3, 'metin', KANIT, etken='catheter ablation', olcut_en='mortality', etki='HR',
                 deger='0.60', ci95='0.42-0.86', yon='olumlu')
    k['olcut'] = 'kateter ablasyonu → mortalite'
    k.update(kw)
    return k


def sozluk(tedavi_hash=()):
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU,
            'hastalik': [{'hastalik_id': 'H1', 'ad_tr': 'atriyal fibrilasyon', 'ad_en': 'atrial fibrillation',
                          'yuzey_bicimleri': ['atrial fibrillation'], 'kaynak_adaylar': []}],
            'tedavi': [{'tedavi_id': 'T1', 'ad_tr': 'kateter ablasyonu', 'ad_en': 'catheter ablation',
                        'yuzey_bicimleri': ['catheter ablation'], 'kaynak_adaylar': list(tedavi_hash)}],
            'tani': [], 'semptom': []}


class AdayArayuzu(unittest.TestCase):
    def test_ortak_aday_dosyasi_denetimden_gecer(self):
        kayitlar = [kayit(), kayit(), kayit(deger=None, ci95=None, kaynak='llm')]
        icerik = B.normal_aday_v1(kayitlar, {'a' * 64: 'x.pdf'})
        self.assertEqual(icerik['sayilar']['aday'], 2)                       # aynı aday bir kez
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sonuc_adaylar.json'
            p.write_text(json.dumps(icerik, ensure_ascii=False), encoding='utf-8')
            bicim, adaylar, eslesme = NS._aday_dosyasi(p)
        self.assertEqual((bicim, len(adaylar), eslesme), (NS.ADAY_BICIMI, 2, {'a' * 64: 'M-1'}))
        self.assertEqual(adaylar[0]['aday']['klinik_bilgi_en'], 'catheter ablation significantly reduced mortality')

    def test_dogrulayici_karari_semantik_alanda(self):
        kabul = kayit(dogrulama={'kabul': True, 'tur': 'revizyonla_kurtarildi', 'surum': 'v'})
        a = B.normal_aday_v1([kabul, kayit(deger='0.70')])['adaylar']
        self.assertEqual(a[0]['dogrulama']['semantik'], 'destekleniyor')
        self.assertEqual(a[0]['dogrulama']['otomatik_dogrulayici']['tur'], 'revizyonla_kurtarildi')
        self.assertIsNone(a[1]['dogrulama']['semantik'])                     # doğrulanmamış: kontrol edilmemiş

    def test_makale_idsiz_kayit_disari_aktarilmaz(self):
        self.assertEqual(B.normal_aday_v1([kayit(makale_id=None)])['sayilar']['aday'], 0)


class Baglanti(unittest.TestCase):
    def test_hastalik_ve_sozlugun_esledigi_tedavi(self):
        k = kayit()
        B.baglantilari_coz([k], sozluk([B.aday_hash(k)]), {'a' * 64: {3: KANIT}})
        self.assertEqual(k['hastalik_id'], 'H1')
        self.assertEqual(k['tedavi_id'], 'T1')
        self.assertIsNone(k['tani_id'])
        self.assertIn('hastalik', k['baglanti_nedenleri'])

    def test_sozluk_eslemese_de_kanitta_destekli_mevcut_varliga_baglanir(self):
        k = kayit()
        sz = sozluk()
        once = json.dumps(sz, sort_keys=True)
        B.baglantilari_coz([k], sz, {'a' * 64: {3: KANIT}})
        self.assertEqual(k['tedavi_id'], 'T1')                               # normal_sozluk.sonuclari_bagla
        self.assertEqual(json.dumps(sz, sort_keys=True), once)              # sözlük dosyası / nesnesi değişmez

    def test_kanitta_olmayan_ya_da_olumsuz_varlik_baglanmaz(self):
        k = kayit(kanit_cumle='In patients with atrial fibrillation, mortality was reduced (HR 0.60, 95% CI 0.42-0.86).',
                  etken=None, olcut_en='mortality')
        B.baglantilari_coz([k], sozluk(), {'a' * 64: {3: k['kanit_cumle']}})
        self.assertIsNone(k['tedavi_id'])
        k2 = kayit(kanit_cumle='Without catheter ablation, mortality increased (HR 1.60, 95% CI 1.2-2.1).',
                   etken='catheter ablation', olcut_en='mortality', deger='1.60', ci95='1.2-2.1')
        B.baglantilari_coz([k2], sozluk(), {'a' * 64: {3: k2['kanit_cumle']}})
        self.assertIsNone(k2['tedavi_id'])

    def test_birden_fazla_tedavi_belirsiz_null(self):
        sz = sozluk()
        sz['tedavi'].append({'tedavi_id': 'T2', 'ad_tr': 'antikoagülan', 'ad_en': 'anticoagulation',
                             'yuzey_bicimleri': ['anticoagulation'], 'kaynak_adaylar': []})
        kanit = ('In patients with atrial fibrillation, catheter ablation plus anticoagulation reduced mortality '
                 '(HR 0.60, 95% CI 0.42-0.86).')
        k = kayit(kanit_cumle=kanit, etken='catheter ablation plus anticoagulation')
        B.baglantilari_coz([k], sz, {'a' * 64: {3: kanit}})
        self.assertIsNone(k['tedavi_id'])
        self.assertEqual(k['baglanti_nedenleri']['tedavi'], 'birden_fazla_tedavi')

    def test_kanitta_ikinci_tedavi_kisaltmasi_varsa_belirsiz_null(self):
        sz = sozluk()
        sz['tedavi'].append({'tedavi_id': 'T2', 'ad_tr': 'PKG', 'ad_en': 'PCI', 'yuzey_bicimleri': ['PCI'],
                             'kaynak_adaylar': []})
        kanit = ('In patients with atrial fibrillation, catheter ablation and/or PCI reduced mortality '
                 '(HR 0.60, 95% CI 0.42-0.86).')
        k = kayit(kanit_cumle=kanit, etken='catheter ablation')
        B.baglantilari_coz([k], sz, {'a' * 64: {3: kanit}})
        self.assertIsNone(k['tedavi_id'])
        self.assertEqual(k['baglanti_nedenleri']['tedavi'], 'kanitta_baska_tedavi_bahsi')

    def test_sozluk_yoksa_dokunulmaz_ve_surum_denetlenir(self):
        k = kayit()
        B.baglantilari_coz([k], None)
        self.assertIsNone(k['hastalik_id'])
        with self.assertRaises(NS.NormalSemaHatasi):
            B.baglantilari_coz([k], dict(sozluk(), arayuz_surumu='eski'))


if __name__ == '__main__':
    unittest.main()
