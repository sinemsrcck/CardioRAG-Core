"""src/sonuc_baglanti.py: sözlük arayüzüyle (normal-sozluk-v1) uyumlu bağlantı ve ortak aday dışa aktarımı.
Sözlük / ilişki modüllerine yazılmaz; yalnız arayüzleri kullanılır. Sentetik veri."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


def sozluk_rol(tani=(), tedavi=(), hastalik=()):
    """Rol kuralı testleri için sözlük: [(id, ad_en, [yüzey biçimleri])]."""
    def varliklar(tur, liste):
        return [{f'{tur}_id': i, 'ad_tr': ad, 'ad_en': ad, 'yuzey_bicimleri': fs, 'kaynak_adaylar': []}
                for i, ad, fs in liste]
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU,
            'hastalik': varliklar('hastalik', [('H1', 'atrial fibrillation', ['atrial fibrillation']), *hastalik]),
            'tani': varliklar('tani', tani), 'tedavi': varliklar('tedavi', tedavi), 'semptom': []}


def coz(k, sz, sayfa=None):
    B.baglantilari_coz([k], sz, {k['document_id']: {k['sayfa']: sayfa or k['kanit_cumle']}})
    return k


class RolDenetimi(unittest.TestCase):
    """rol_denetimi: tür belirsizliği, kısa kod yazımı, tedavi / tanı rolü; tablo bağlamı. Her kural için doğru
    bağlantının engellenmediği (pozitif) ve hatalı bağlantının NULL kaldığı (negatif) örnek."""

    # 1. Tür belirsizliği -------------------------------------------------------------------------------------------
    def test_hastalik_adi_olan_tani_bahsi_baglanmaz(self):
        sz = sozluk_rol(tani=[('D1', 'Blood pressure >=140/90 mmHg', ['140/90 mmHg', 'hypertension'])],
                        hastalik=[('H2', 'hypertension', ['hypertension'])])
        kanit = 'In patients with atrial fibrillation, hypertension increased the risk of stroke (HR 1.50, 95% CI 1.2-1.9).'
        k = coz(kayit(kanit_cumle=kanit, etken='hypertension', olcut_en='risk of stroke', deger='1.50',
                      ci95='1.2-1.9'), sz)
        self.assertIsNone(k['tani_id'])
        self.assertEqual(k['baglanti_nedenleri']['tani'], 'tani_hastalik_adi_belirsiz')

    def test_hastalik_adi_olmayan_tani_bahsi_baglanir(self):
        sz = sozluk_rol(tani=[('D1', 'Blood pressure >=140/90 mmHg', ['140/90 mmHg', 'hypertension'])],
                        hastalik=[('H2', 'hypertension', ['hypertension'])])
        kanit = ('In patients with atrial fibrillation, blood pressure above 140/90 mmHg increased the risk of stroke '
                 '(HR 1.50, 95% CI 1.2-1.9).')
        k = coz(kayit(kanit_cumle=kanit, etken='blood pressure above 140/90 mmHg', olcut_en='risk of stroke',
                      deger='1.50', ci95='1.2-1.9'), sz)
        self.assertEqual(k['tani_id'], 'D1')

    # 2. Kısa kod yazımı ----------------------------------------------------------------------------------------------
    def test_kisa_kod_farkli_yazimla_baglanmaz(self):
        sz = sozluk_rol(tani=[('D1', 'AF stage 3d', ['3d'])])
        kanit = 'In atrial fibrillation, 3D information improved vessel tracking success (OR 2.10, 95% CI 1.3-3.4).'
        k = coz(kayit(kanit_cumle=kanit, etken='3D information', olcut_en='vessel tracking success', deger='2.10',
                      ci95='1.3-3.4'), sz)
        self.assertIsNone(k['tani_id'])
        self.assertEqual(k['baglanti_nedenleri']['tani'], 'tani_kisa_bicim_yazim_farki')

    def test_kisa_kod_ayni_yazimla_ve_uzun_bicim_harf_farkiyla_baglanir(self):
        sz = sozluk_rol(tani=[('D1', 'AF stage 3d', ['3d'])])
        kanit = 'In atrial fibrillation, stage 3d disease predicted stroke (OR 2.10, 95% CI 1.3-3.4).'
        k = coz(kayit(kanit_cumle=kanit, etken='stage 3d disease', olcut_en='stroke', deger='2.10', ci95='1.3-3.4'),
                sz)
        self.assertEqual(k['tani_id'], 'D1')                                 # aynı yazım: kısa kod engel değil
        sz2 = sozluk_rol(tedavi=[('T1', 'Catheter ablation', ['Catheter ablation'])])
        self.assertEqual(coz(kayit(), sz2)['tedavi_id'], 'T1')               # uzun biçim: harf farkı engel değil

    # 3. Tedavi rolü --------------------------------------------------------------------------------------------------
    def test_sonuc_olcutundeki_tedavi_baglanmaz(self):
        sz = sozluk_rol(tedavi=[('T1', 'Revascularization', ['revascularization'])])
        kanit = ('In atrial fibrillation, the FFR-guided group had a lower need for revascularization '
                 '(HR 0.70, 95% CI 0.5-0.9).')
        k = coz(kayit(kanit_cumle=kanit, etken='FFR-guided group', olcut_en='need for revascularization',
                      deger='0.70', ci95='0.5-0.9'), sz)
        self.assertIsNone(k['tedavi_id'])
        self.assertEqual(k['baglanti_nedenleri']['tedavi'], 'tedavi_mudahalede_degil')

    def test_mudahaledeki_tedavi_baglanir(self):
        sz = sozluk_rol(tedavi=[('T1', 'Revascularization', ['revascularization'])])
        kanit = 'In atrial fibrillation, complete revascularization improved health status (OR 1.40, 95% CI 1.1-1.8).'
        k = coz(kayit(kanit_cumle=kanit, etken='complete revascularization', olcut_en='health status',
                      deger='1.40', ci95='1.1-1.8'), sz)
        self.assertEqual(k['tedavi_id'], 'T1')

    # 4. Tanı rolü ----------------------------------------------------------------------------------------------------
    def test_baska_degiskenin_yanindaki_tani_baglanmaz(self):
        sz = sozluk_rol(tani=[('D1', 'CHA2DS2-VASc score', ['CHA2DS2-VASc score'])])
        kanit = ('In atrial fibrillation, age and CHA2DS2-VASc score were higher in patients with ischemic events '
                 '(p = 0.01).')
        k = coz(kayit(kanit_cumle=kanit, etken='age', olcut_en='ischemic events', deger=None, ci95=None, p='0.01'),
                sz)
        self.assertIsNone(k['tani_id'])
        self.assertEqual(k['baglanti_nedenleri']['tani'], 'tani_rol_alaninda_degil')

    def test_hasta_grubundaki_ya_da_olcutteki_tani_baglanir(self):
        sz = sozluk_rol(tani=[('D1', 'SYNTAX score', ['SYNTAX score'])])
        kanit = ('In atrial fibrillation patients with low SYNTAX score, catheter ablation reduced mortality '
                 '(HR 0.60, 95% CI 0.42-0.86).')
        k = coz(kayit(kanit_cumle=kanit, hasta_grubu='patients with low SYNTAX score'), sz)
        self.assertEqual(k['tani_id'], 'D1')
        kanit2 = 'In atrial fibrillation, catheter ablation lowered the SYNTAX score (HR 0.60, 95% CI 0.42-0.86).'
        k2 = coz(kayit(kanit_cumle=kanit2, olcut_en='SYNTAX score'), sz)
        self.assertEqual(k2['tani_id'], 'D1')

    # Tablo bağlamı ---------------------------------------------------------------------------------------------------
    def tablo_kaydi(self, satir, **kw):
        k = C._kayit('M-1', 'a' * 64, 3, 'tablo', satir, etken=kw.pop('etken'), olcut_en=kw.pop('olcut_en'),
                     etki='OR', deger='2.10', ci95='1.3-3.4', yon=None)
        k.update(kw)
        return k

    def test_tablo_satir_adindaki_tedavi_hucre_bicimi_farkiyla_baglanir(self):
        sz = sozluk_rol(tedavi=[('T1', 'Weight loss', ['Weight loss', 'Weight loss, targeting >=10% weight reduction'])])
        satir = '|Weight loss, targeting >=10%<br>weight reduction|2.10 (1.3-3.4)|'
        k = self.tablo_kaydi(satir, etken='Weight loss, targeting >=10% weight reduction', olcut_en='AF burden',
                             tablo='Table 2. Lifestyle modification in atrial fibrillation')
        self.assertEqual(coz(k, sz, 'Table 2 ' + satir)['tedavi_id'], 'T1')

    def test_tablo_olmasi_tek_basina_yetmez(self):
        sz = sozluk_rol(tani=[('D1', 'Cardiac troponin', ['Troponin I'])])
        satir = '|Risk of ACS|52 (45.6)|9.6 (2.6-34.9)|'
        k = self.tablo_kaydi(satir, etken='delta hs Trop I (0-3)h', olcut_en='AMI', hasta_grubu='Total (n=114)',
                             tablo='Table I: Delta HS troponin I and AMI relationship')
        k['olcut'] = 'Yüksek duyarlıklı troponin I değişimi → AMI'           # varlık yalnız türetilmiş çeviride
        k = coz(k, sz)
        self.assertIsNone(k['tani_id'])
        self.assertNotEqual(k['baglanti_nedenleri']['tani'], None)

    def test_tablo_rol_alanindaki_bahis_kaynakta_yoksa_baglanmaz(self):
        sz = sozluk_rol(tedavi=[('T1', 'Weight loss', ['Weight loss'])])
        satir = '|Overweight|2.10 (1.3-3.4)|'
        k = self.tablo_kaydi(satir, etken='Weight loss', olcut_en='AF burden', tablo='Table 2. Outcomes')
        k = coz(k, sz, 'Table 2 Outcomes ' + satir)
        self.assertIsNone(k['tedavi_id'])



# --- Sözlük girdisi: varsayılan, kimlik kaydı ve yeniden üretilebilirlik ----------------------------------------------

DOC = 'b' * 64
KANIT_IKI = ('In patients with heart failure, dapagliflozin and empagliflozin have been shown to significantly '
             'reduce the risk of hospitalization (HR 0.80, 95% CI 0.70-0.90).')


def iki_ilac_kaydi():
    return kayit(document_id=DOC, kanit_cumle=KANIT_IKI, etken='dapagliflozin and empagliflozin',
                 olcut_en='hospitalization', deger='0.80', ci95='0.70-0.90')


def iki_ilac_sozlugu(empagliflozin_dogru_yazim, dapa_hash=()):
    """A (önceki): Empagliflozin yalnız PDF yazım hatası 'empaglifozin'; B (güncel): + 'empagliflozin'."""
    empa = ['empaglifozin'] + (['empagliflozin'] if empagliflozin_dogru_yazim else [])
    return {'arayuz_surumu': NS.ARAYUZ_SURUMU, 'semptom': [], 'tani': [],
            'hastalik': [{'hastalik_id': 1, 'ad_tr': 'kalp yetmezliği', 'ad_en': 'heart failure',
                          'yuzey_bicimleri': ['heart failure'], 'kaynak_adaylar': []}],
            'tedavi': [{'tedavi_id': 34, 'ad_tr': 'Empagliflozin', 'ad_en': 'Empagliflozin',
                        'yuzey_bicimleri': empa, 'kaynak_adaylar': []},
                       {'tedavi_id': 98, 'ad_tr': 'Dapagliflozin', 'ad_en': 'Dapagliflozin',
                        'yuzey_bicimleri': ['dapagliflozin'], 'kaynak_adaylar': list(dapa_hash)}]}


class SozlukGirdisi(unittest.TestCase):
    def test_varsayilan_guncel_sozluk_izlenen_ve_gecerli(self):
        self.assertEqual(B.GUNCEL_SOZLUK, 'data/normal/sozluk_guncel.json')
        self.assertNotEqual(B.GUNCEL_SOZLUK, B.ONCEKI_SOZLUK)
        yol = Path(B.GUNCEL_SOZLUK)
        self.assertTrue(yol.is_file())
        sz = json.loads(yol.read_text(encoding='utf-8'))
        self.assertEqual(NS.sozluk_dogrula(sz, NS.referans_icd10()), [])
        empa = next(v for v in sz['tedavi'] if v['tedavi_id'] == 34)
        self.assertEqual(empa['yuzey_bicimleri'], ['empaglifozin', 'empagliflozin'])

    def test_icerik_hash_bicimden_bagimsiz(self):
        sz = iki_ilac_sozlugu(True)
        crlf = json.dumps(sz, indent=4).replace('\n', '\r\n')                # core.autocrlf: farklı dosya baytları
        self.assertEqual(B.icerik_hash(sz), B.icerik_hash(json.loads(crlf)))
        self.assertEqual(B.icerik_hash(sz), B.icerik_hash(dict(reversed(list(sz.items())))))
        self.assertNotEqual(B.icerik_hash(sz), B.icerik_hash(iki_ilac_sozlugu(False)))
        self.assertIsNone(B.dosya_kimligi(None, None))
        kimlik = B.dosya_kimligi('x/s.json', sz)
        self.assertEqual((kimlik['yol'], kimlik['varlik_sayilari']['tedavi']), ('x/s.json', 2))

    def test_onceki_sozluk_acikca_verilince_eski_davranis(self):
        """Regresyon (sabit beklenen değer): önceki sözlükte ikinci ilaç tanınmaz, kayıt Dapagliflozin'e bağlanır."""
        k = iki_ilac_kaydi()
        B.baglantilari_coz([k], iki_ilac_sozlugu(False, [B.aday_hash(k)]), {DOC: {3: KANIT_IKI}})
        self.assertEqual((k['hastalik_id'], k['tani_id'], k['tedavi_id']), (1, None, 98))

    def test_guncel_sozlukte_iki_ilac_taninir_tedavi_null(self):
        kayitlar = [iki_ilac_kaydi()]
        B.baglantilari_coz(kayitlar, iki_ilac_sozlugu(True, [B.aday_hash(kayitlar[0])]), {DOC: {3: KANIT_IKI}})
        self.assertEqual(len(kayitlar), 1)                                    # kayıt çoğaltılmaz
        k = kayitlar[0]
        self.assertIsNone(k['tedavi_id'])
        self.assertEqual(k['baglanti_nedenleri']['tedavi'], 'kanitta_baska_tedavi_bahsi')
        self.assertIn('dapagliflozin and empagliflozin', k['kanit_cumle'])   # iki ilaç kanıtta korunur
        self.assertEqual(k['hastalik_id'], 1)

    def test_sozluk_eslemeden_iki_ilac_belirsiz_null(self):
        k = iki_ilac_kaydi()
        B.baglantilari_coz([k], iki_ilac_sozlugu(True), {DOC: {3: KANIT_IKI}})
        self.assertIsNone(k['tedavi_id'])


class BaglantiYenile(unittest.TestCase):
    def _kok(self, d):
        kok = Path(d) / 'rag'
        (kok / DOC).mkdir(parents=True)
        (kok / DOC / 'manifest.json').write_text(json.dumps({'document_id': DOC, 'pdf': 'x.pdf'}), encoding='utf-8')
        (kok / DOC / 'kayitlar.json').write_text(json.dumps([iki_ilac_kaydi()], ensure_ascii=False),
                                                 encoding='utf-8')
        return kok

    def _dosya(self, d, ad, veri):
        p = Path(d) / ad
        p.write_text(json.dumps(veri, ensure_ascii=False), encoding='utf-8')
        return p

    def _main(self, *argv):
        with mock.patch('src.pilot_clinical.pdf_pages', return_value=(None, {3: KANIT_IKI})):
            return B.main(list(argv))

    def test_kaynak_kaydi_ve_ayni_sozlukle_ayni_cikti(self):
        with tempfile.TemporaryDirectory() as d:
            kok, sz = self._kok(d), iki_ilac_sozlugu(True)
            s_yol, aday = self._dosya(d, 's.json', sz), Path(d) / 'aday.json'
            argv = ('--kayitlar', str(kok), '--sozluk', str(s_yol), '--sozluk-kayit', '', '--pdf-klasoru', d,
                    '--aday-disari', str(aday))
            ozet = self._main(*argv)
            ilk = (kok / DOC / 'kayitlar.json').read_bytes()
            kaynak = json.loads((kok / B.KAYNAK_DOSYASI).read_text(encoding='utf-8'))
            self._main(*argv, '--sozluk-sha256', kaynak['sozluk']['icerik_sha256'])
            self.assertEqual((kok / DOC / 'kayitlar.json').read_bytes(), ilk)
            kayitlar = json.loads(ilk)
        self.assertEqual(kaynak['bicim'], B.KAYNAK_BICIMI)
        self.assertEqual(kaynak['sozluk']['icerik_sha256'], B.icerik_hash(sz))
        self.assertEqual(kaynak['sozluk']['yol'], s_yol.as_posix())
        self.assertIsNone(kaynak['sozluk_kayit'])
        self.assertEqual(kaynak['belgeler'], {DOC: B.icerik_hash(kayitlar)})
        self.assertEqual(ozet['kaynak'], kaynak)
        self.assertIsNone(kayitlar[0]['tedavi_id'])

    def test_hash_uyusmazsa_hicbir_sey_yazilmaz(self):
        with tempfile.TemporaryDirectory() as d:
            kok = self._kok(d)
            once = (kok / DOC / 'kayitlar.json').read_bytes()
            s_yol, aday = self._dosya(d, 's.json', iki_ilac_sozlugu(True)), Path(d) / 'aday.json'
            k_yol = self._dosya(d, 'kayit.json', {'bicim': 'x'})
            ortak = ('--kayitlar', str(kok), '--sozluk', str(s_yol), '--pdf-klasoru', d, '--aday-disari', str(aday))
            for ek in (('--sozluk-kayit', '', '--sozluk-sha256', '0' * 64),
                       ('--sozluk-kayit', str(k_yol), '--sozluk-kayit-sha256', '0' * 64),
                       ('--sozluk-kayit', '', '--sozluk-kayit-sha256', '0' * 64)):
                with self.assertRaises(B.KaynakHatasi):
                    self._main(*ortak, *ek)
            with self.assertRaises(B.KaynakHatasi):
                self._main('--kayitlar', str(kok), '--sozluk', str(Path(d) / 'yok.json'), '--sozluk-kayit', '',
                           '--pdf-klasoru', d, '--aday-disari', str(aday))
            self.assertEqual((kok / DOC / 'kayitlar.json').read_bytes(), once)
            self.assertFalse(aday.exists())
            self.assertFalse((kok / B.KAYNAK_DOSYASI).exists())

    def test_varsayilan_sozluk_kullaniliyor(self):
        with tempfile.TemporaryDirectory() as d:
            kok = self._kok(d)
            s_yol = self._dosya(d, 'guncel.json', iki_ilac_sozlugu(True))
            with mock.patch.object(B, 'GUNCEL_SOZLUK', str(s_yol)):
                ozet = self._main('--kayitlar', str(kok), '--sozluk-kayit', '', '--pdf-klasoru', d,
                                  '--aday-disari', str(Path(d) / 'a.json'))
        self.assertEqual(ozet['kaynak']['sozluk']['yol'], s_yol.as_posix())


if __name__ == '__main__':
    unittest.main()
