"""src/sonuc_aktarim.py: mevcut sonuc satırlarıyla mükerrer engelleme, yalnız NULL tamamlama, güvenli yazım.
Sahte bağlantı; canlı MySQL yok."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import normal_sema as NS
from src import sonuc_aktarim as A
from src.sonuc_cikarim import _kayit as _ham_kayit


def _kayit(*a, **kw):
    k = _ham_kayit(*a, **kw)
    k['olcut'] = k['olcut_en_birlesik']                  # çeviri adımının çıktısı yerine (test)
    k['dogrulama'] = {'kabul': True, 'tur': 'otomatik_kabul'}   # üretim doğrulayıcısının kabulü (test)
    return k

SATIR = '|Age|1.254 (0.892-1.372)|0.002|0.852 (0.542-0.915)|0.679|'


def mevcut(satir_no, **kw):
    r = {'makale_id': 'M-1', 'satir_no': satir_no, 'hastalik_id': 3, 'tedavi_id': None, 'tani_id': None,
         'olcut': 'Age', 'etki_turu': 'OR', 'deger': None, 'ci95': None, 'p': None, 'yon': None,
         'baglam': 'çalışma bulgusu', 'kanit_sayfa': '5', 'kanit_cumle': SATIR}
    r.update(kw)
    return r


def yeni(**kw):
    base = dict(etken='Age', etki='OR', deger='1.254', ci95='0.892-1.372', p='0.002', analiz='univariate')
    base.update(kw)
    return _kayit('M-1', 'D', 5, 'tablo', kw.pop('kanit', SATIR), **base)


class Plan(unittest.TestCase):
    def test_ayni_kanit_ayni_deger_mevcut(self):
        p = A.plan_olustur([yeni()], [mevcut(7, deger='**1.254**', ci95='0.892-1.372', p='**0.002**')])
        self.assertEqual(p['ozet']['mevcut'], 1)
        self.assertEqual(p['ozet']['ekle'], 0)

    def test_yalniz_null_alan_tamamlanir(self):
        p = A.plan_olustur([yeni()], [mevcut(7, deger='1.254')])
        self.assertEqual(p['tamamla'], [{'pk': ['M-1', 7], 'degerler': {'ci95': '0.892-1.372', 'p': '0.002'}}])

    def test_bicim_farkli_deger_ayni_satir(self):
        k = _kayit('M-1', 'D', 3, 'tablo', '|AUC±SE.|0.755 ± 0.072|\n|P|<0.001|', etken='Test', etki='AUC',
                   deger='0.755 ± 0.072', p='<0.001')
        p = A.plan_olustur([k], [mevcut(9, olcut='AUC', etki_turu='AUC / C-istatistiği', deger='0.755',
                                         kanit_cumle='|AUC±SE.|0.755 ± 0.072|')])
        self.assertEqual(p['ozet']['ekle'], 0)
        self.assertEqual(p['tamamla'], [{'pk': ['M-1', 9], 'degerler': {'p': '<0.001'}}])

    def test_celiski_yazilmaz(self):
        p = A.plan_olustur([yeni()], [mevcut(7, deger='1.254', p='0.02')])
        self.assertEqual(p['catisma'][0]['alanlar'], ['p'])
        self.assertEqual((p['ozet']['ekle'], p['ozet']['tamamla']), (0, 0))

    def test_multivariate_yeni_satir_ve_satir_no(self):
        uni = yeni()
        multi = yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')
        p = A.plan_olustur([uni, multi], [mevcut(7, deger='1.254', ci95='0.892-1.372', p='0.002'), mevcut(12, kanit_cumle='x', olcut='y', deger='1')])
        self.assertEqual(len(p['ekle']), 1)
        self.assertEqual((p['ekle'][0]['satir_no'], p['ekle'][0]['deger']), (13, '0.852'))
        self.assertIn('multivariate', p['ekle'][0]['olcut'])
        self.assertIsNone(p['ekle'][0]['hastalik_id'])               # sözlük bağlantısı çözülmemiş
        self.assertEqual(A.plan_denetle(p), [])

    def test_mevcut_satir_bir_kez_eslesir(self):
        a = _kayit('M-1', 'D', 1, 'tablo', '|Sens|80.0%|80.0%|', etken='Test A', etki='SEN', deger='80.0%')
        b = _kayit('M-1', 'D', 1, 'tablo', '|Sens|80.0%|80.0%|', etken='Test B', etki='SEN', deger='80.0%')
        p = A.plan_olustur([a, b], [mevcut(4, olcut='Test A sensitivity', etki_turu='oran / yüzde', deger='80.0%',
                                            kanit_cumle='|Sens|80.0%|80.0%|')])
        self.assertEqual((len(p['mevcut']), len(p['ekle'])), (1, 1))
        self.assertIn('Test B', p['ekle'][0]['olcut'])

    def test_deger_null_satiri_en_iyi_eslesen_tamamlar(self):
        p = A.plan_olustur([yeni()], [mevcut(7, olcut='Age (univariate)')])
        self.assertEqual(p['tamamla'][0]['pk'], ['M-1', 7])

    def test_analiz_turu_farkli_satirla_eslesmez(self):
        # Mevcut satır tek değişkenli sonucu taşıyor ve değeri NULL: çok değişkenli kayıt onu tamamlamaz, yeni satır olur.
        multi = yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')
        p = A.plan_olustur([multi], [mevcut(7, olcut='Yaş – tek değişkenli')])
        self.assertEqual((p['ozet']['tamamla'], p['ozet']['ekle']), (0, 1))
        self.assertEqual(A.satir_analizi('OR (unadjusted)'), 'univariate')
        self.assertIsNone(A.satir_analizi('Yaş'))

    def test_esit_puanli_adaylar_belirsiz(self):
        k = _kayit('M-1', 'D', 1, 'tablo', '|Sens|80.0%|80.0%|', etken='Test', etki='SEN', deger='80.0%')
        satirlar = [mevcut(i, olcut=f'Test {h}', etki_turu='oran / yüzde', deger='80.0%',
                           kanit_cumle='|Sens|80.0%|80.0%|') for i, h in ((4, 'X'), (5, 'Y'))]
        p = A.plan_olustur([k], satirlar)
        self.assertEqual((p['ozet']['belirsiz'], p['ozet']['ekle'], p['ozet']['mevcut']), (1, 0, 0))

    def test_cozulmus_baglantilar_tasinir(self):
        k = yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')
        k.update(hastalik_id=1, tedavi_id=2, baglanti_nedenleri={'hastalik': 'kanit_yan_cumlesi',
                                                                  'tedavi': 'ayni_yan_cumle'})
        p = A.plan_olustur([k], [])
        self.assertEqual((p['ekle'][0]['hastalik_id'], p['ekle'][0]['tedavi_id'], p['ekle'][0]['tani_id']),
                         (1, 2, None))

    def test_kanit_gerekcesiz_ya_da_sozlukte_olmayan_baglanti_yazilmaz(self):
        k = yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')
        k.update(hastalik_id=1, tedavi_id=2, baglanti_nedenleri={'hastalik': 'kanit_yan_cumlesi'})
        p = A.plan_olustur([k], [], kimlikler={'hastalik': {7}, 'tani': set(), 'tedavi': {2}})
        self.assertEqual((p['ekle'][0]['hastalik_id'], p['ekle'][0]['tedavi_id']), (None, None))


class AyniSonucunIkinciKaydi(unittest.TestCase):
    KANIT = 'PCI was non-inferior to CABG for the composite outcome (HR 1.00; 95% CI, 0.79 to 1.26; p = 0.98).'

    def kayit(self, **kw):
        base = dict(etken='PCI', olcut_en='composite outcome', etki='HR', deger='1.00', ci95=None, p=None)
        base.update(kw)
        return _kayit('M-1', 'D', 5, 'metin', self.KANIT, **base)

    def test_mevcut_satira_yeni_satir_acilmaz_bos_alan_tamamlanir(self):
        r = mevcut(188, kanit_cumle=self.KANIT, olcut='PCI composite outcome', etki_turu='HR', deger='1.00')
        p = A.plan_olustur([self.kayit(), self.kayit(p='0.98')], [r])
        self.assertEqual(p['ozet']['ekle'], 0)
        self.assertEqual(p['tamamla'], [{'pk': ['M-1', 188], 'degerler': {'p': '0.98'}}])

    def test_yeni_satirlar_birlesir(self):
        p = A.plan_olustur([self.kayit(), self.kayit(p='0.98', ci95='0.79 to 1.26')], [])
        self.assertEqual(p['ozet']['ekle'], 1)
        self.assertEqual((p['ekle'][0]['p'], p['ekle'][0]['ci95']), ('0.98', '0.79 to 1.26'))

    def test_celisen_ikinci_kayit_yazilmaz(self):
        p = A.plan_olustur([self.kayit(p='0.98'), self.kayit(p='0.02')], [])
        self.assertEqual((p['ozet']['ekle'], p['ozet']['catisma']), (1, 1))
        self.assertEqual(p['ekle'][0]['p'], '0.98')

    def test_farkli_sonuc_ayni_deger_ayri_satir(self):
        r = mevcut(188, kanit_cumle=self.KANIT, olcut='PCI composite outcome', etki_turu='HR', deger='1.00')
        p = A.plan_olustur([self.kayit(), self.kayit(grup='diabetic patients', p='0.98')], [r])
        self.assertEqual(p['ozet']['ekle'], 1)                     # farklı hasta grubu: farklı sonuç


class BaglantiTamamlama(unittest.TestCase):
    def kayit(self, **kw):
        k = yeni()
        k.update(hastalik_id=5, tedavi_id=8, baglanti_nedenleri={'hastalik': 'kanit_yan_cumlesi',
                                                                 'tedavi': 'ayni_yan_cumle'}, **kw)
        return k

    def test_yalniz_null_baglanti_doldurulur(self):
        p = A.plan_olustur([self.kayit()], [mevcut(7, deger='1.254', ci95='0.892-1.372', p='0.002', hastalik_id=3)])
        self.assertEqual(p['tamamla'][0]['degerler'], {'tedavi_id': 8})     # dolu hastalik_id (3) değişmez
        self.assertEqual(p['ozet']['catisma'], 0)                           # farklı dolu bağlantı çatışma değil
        self.assertFalse(A.plan_denetle(p))

    def test_kilitli_null_karari_korunur(self):
        r = mevcut(7, deger='1.254', ci95='0.892-1.372', p='0.002', hastalik_id=None)
        p = A.plan_olustur([self.kayit()], [r], kilitli={('M-1', 7, 'hastalik_id')})
        self.assertEqual(p['tamamla'][0]['degerler'], {'tedavi_id': 8})

    def test_tekrar_calistirma_mukerrer_ve_yeni_tamamlama_uretmez(self):
        r = mevcut(7, deger='1.254', ci95='0.892-1.372', p='0.002', hastalik_id=5, tedavi_id=8)
        p = A.plan_olustur([self.kayit()], [r])
        self.assertEqual((p['ozet']['ekle'], p['ozet']['tamamla'], p['ozet']['mevcut']), (0, 0, 1))

    def test_iliski_ciktisindan_kilitli_alanlar(self):
        iliski = {'eslesme': [{'tablo': 'sonuc', 'makale_id': 'M-1', 'satir_no': 7, 'satir_hash': 'h7'},
                              {'tablo': 'makale_hastalik', 'makale_id': 'M-1', 'satir_no': 1, 'satir_hash': 'h1'}],
                  'inceleme': [{'satir_hash': 'h7', 'tablo': 'sonuc', 'asama': 'hastalik_null',
                                'neden': 'birden_fazla_hastalik', 'karar': 'null'},
                               {'satir_hash': 'h1', 'tablo': 'makale_hastalik', 'asama': 'hastalik_null',
                                'neden': 'x', 'karar': 'null'}]}
        self.assertEqual(A.kilitli_bos_alanlar(iliski), {('M-1', 7, 'hastalik_id')})

    def test_p_cakismasi_kaynakla_denetlenir_yazilmaz(self):
        kanit = 'Mortality was lower with ablation (HR 0.48, P < .001).'
        k = _kayit('M-1', 'D', 2, 'metin', kanit, etken='ablation', olcut_en='Mortality', etki='HR', deger='0.48',
                   p='<.001')
        p = A.plan_olustur([k], [mevcut(3, kanit_cumle=kanit, etki_turu='HR', deger='0.48', p='.001')])
        self.assertEqual((p['ozet']['catisma'], p['ozet']['tamamla']), (1, 0))
        self.assertEqual(p['catisma'][0]['kaynak_destegi'], {'p': 'yeni'})

    def test_niteliksel_kayit_mevcut_satiri_tamamlar_mukerrer_olmaz(self):
        kanit = 'Statin therapy reduced the risk of stroke in older adults.'
        k = _kayit('M-1', 'D', 2, 'metin', kanit, etken='Statin therapy', olcut_en='risk of stroke', etki='NITEL',
                   yon='olumlu')
        p = A.plan_olustur([k], [mevcut(3, kanit_cumle=kanit, olcut='statin therapy reduced stroke', etki_turu=None)])
        self.assertEqual(p['ozet']['ekle'], 0)
        self.assertEqual(p['tamamla'], [{'pk': ['M-1', 3], 'degerler': {'etki_turu': 'sayısal değer yok',
                                                                        'yon': 'olumlu'}}])
        ilgisiz = A.plan_olustur([k], [mevcut(3, kanit_cumle=kanit, olcut='older adults age', etki_turu=None)])
        # Aynı kanıtta mevcut satır var ama klinik terim örtüşmesi yok: yeni bulgu mu farklı ifade mi ayırt edilemez.
        self.assertEqual((ilgisiz['ozet']['ekle'], ilgisiz['ozet']['belirsiz']), (0, 1))
        kapsanan = A.plan_olustur([k, dict(k, etken='Statin')], [mevcut(3, kanit_cumle=kanit,
                                                                        olcut='statin therapy reduced stroke')])
        self.assertEqual((kapsanan['ozet']['ekle'], kapsanan['ozet']['mevcut']), (0, 1))   # ikinci kopya kapsanıyor
        bos = A.plan_olustur([k], [])
        self.assertEqual(bos['ozet']['ekle'], 1)                                           # kanıt yeni: eklenir

    def test_makale_id_yok(self):
        k = yeni()
        k['makale_id'] = None
        self.assertEqual(A.plan_olustur([k], [])['ozet']['reddedilen'], 1)


class SahteImlec:
    def __init__(self, hata_on=None):
        self.sorgular, self.rowcount, self.hata_on = [], 1, hata_on

    def execute(self, sql, params=None):
        if self.hata_on and self.hata_on in sql:
            raise RuntimeError('yazım hatası')
        self.sorgular.append((sql, params))
        self.son = [(i,) for i in (params or ()) if not getattr(self, 'eksik_kimlik', False)] \
            if sql.startswith('SELECT') else []

    def fetchall(self):
        return self.son

    def close(self):
        pass


class SahteBaglanti:
    def __init__(self, imlec):
        self.imlec, self.commit_edildi, self.geri_alindi = imlec, False, False

    def cursor(self):
        return self.imlec

    def commit(self):
        self.commit_edildi = True

    def rollback(self):
        self.geri_alindi = True


class Yazim(unittest.TestCase):
    def plan(self):
        return A.plan_olustur([yeni(), yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')],
                              [mevcut(7, deger='1.254')])

    def test_tek_transaction_ve_is_null_kosulu(self):
        im = SahteImlec()
        con = SahteBaglanti(im)
        sonuc = A.yaz(con, self.plan(), 'test_hedef')
        self.assertTrue(con.commit_edildi)
        self.assertEqual(sonuc['eklenen'], 1)
        guncellemeler = [s for s, _ in im.sorgular if s.startswith('UPDATE')]
        self.assertTrue(guncellemeler and all('IS NULL' in s for s in guncellemeler))
        self.assertFalse(any(s.startswith(('DELETE', 'DROP', 'ALTER', 'TRUNCATE')) for s, _ in im.sorgular))

    def test_hata_geri_alir(self):
        con = SahteBaglanti(SahteImlec(hata_on='INSERT'))
        with self.assertRaises(RuntimeError):
            A.yaz(con, self.plan(), 'test_hedef')
        self.assertTrue(con.geri_alindi)
        self.assertFalse(con.commit_edildi)

    def test_kalici_olmayan_yazim_denetler_ve_geri_alir(self):
        con = SahteBaglanti(SahteImlec())
        sonuc = A.yaz(con, self.plan(), 'test_hedef', kalici=False, denetim=lambda cur: 'tamam')
        self.assertEqual((sonuc['denetim'], sonuc['kalici']), ('tamam', False))
        self.assertTrue(con.geri_alindi)
        self.assertFalse(con.commit_edildi)

    def test_dolmus_alan_varsa_geri_alinir(self):
        im = SahteImlec()
        im.rowcount = 0                                       # UPDATE ... IS NULL hiçbir satırı değiştirmedi
        con = SahteBaglanti(im)
        with self.assertRaises(NS.NormalSemaHatasi):
            A.yaz(con, self.plan(), 'test_hedef')
        self.assertTrue(con.geri_alindi)
        self.assertFalse(con.commit_edildi)

    def test_sozlukte_olmayan_kimlik_transaction_icinde_reddedilir(self):
        k = yeni(deger='0.852', ci95='0.542-0.915', p='0.679', analiz='multivariate')
        k.update(hastalik_id=4, baglanti_nedenleri={'hastalik': 'kanit_yan_cumlesi'})
        p = A.plan_olustur([k], [])
        im = SahteImlec()
        im.eksik_kimlik = True
        con = SahteBaglanti(im)
        with self.assertRaises(NS.NormalSemaHatasi):
            A.yaz(con, p, 'test_hedef')
        self.assertTrue(con.geri_alindi)
        self.assertFalse(any(s.startswith('INSERT') for s, _ in im.sorgular))
        im2 = SahteImlec()
        A.yaz(SahteBaglanti(im2), p, 'test_hedef')
        self.assertTrue(any('FOR SHARE' in s for s, _ in im2.sorgular))

    def test_uretim_veritabani_yasak(self):
        for hedef in ('kardiyo_tam_metin', NS.KAYNAK_DB, 'a;b'):
            with self.assertRaises(NS.NormalSemaHatasi):
                A.yaz(SahteBaglanti(SahteImlec()), self.plan(), hedef)

    def test_denetimden_gecmeyen_plan_yazilmaz(self):
        p = self.plan()
        p['ekle'][0]['yon'] = 'pozitif'
        con = SahteBaglanti(SahteImlec())
        with self.assertRaises(NS.NormalSemaHatasi):
            A.yaz(con, p, 'test_hedef')
        self.assertEqual(con.imlec.sorgular, [])


class AktarimDisiKararlar(unittest.TestCase):
    """Aktarım dışı kararlar (veri dosyası) ve ilişki modülünün NULL kararları: plan, yazım ve standart komut."""
    KIMLIK = {'hastalik': {5}, 'tani': set(), 'tedavi': {8}}

    def kayit(self):
        k = yeni()
        k.update(hastalik_id=5, tedavi_id=8, baglanti_nedenleri={'hastalik': 'kanit_yan_cumlesi',
                                                                 'tedavi': 'ayni_yan_cumle'})
        return k

    def satir(self):
        return mevcut(7, deger='1.254', hastalik_id=None)                   # NULL: ci95, p, hastalik_id, tedavi_id

    def karar_dosyasi(self, d, kararlar, bicim=A.AKTARIM_DISI_BICIMI):
        p = Path(d) / 'aktarim_disi.json'
        p.write_text(json.dumps({'bicim': bicim, 'kararlar': kararlar}), encoding='utf-8')
        return p

    def test_haric_alan_plana_girmez_digerleri_tamamlanir(self):
        haric = {('M-1', 7, 'tedavi_id'), ('M-1', 7, 'p')}
        p = A.plan_olustur([self.kayit()], [self.satir()], kimlikler=self.KIMLIK, haric=haric)
        self.assertEqual(p['tamamla'], [{'pk': ['M-1', 7], 'degerler': {'ci95': '0.892-1.372', 'hastalik_id': 5}}])
        self.assertEqual(sorted(x['alan'] for x in p['aktarim_disi']), ['p', 'tedavi_id'])
        self.assertEqual(p['ozet']['aktarim_disi'], 2)

    def test_tum_alanlari_haric_satir_plandan_duser(self):
        haric = {('M-1', 7, a) for a in ('ci95', 'p', 'hastalik_id', 'tedavi_id')}
        p = A.plan_olustur([self.kayit()], [self.satir()], kimlikler=self.KIMLIK, haric=haric)
        self.assertEqual((p['ozet']['tamamla'], p['ozet']['ekle']), (0, 0))

    def test_haric_olmadan_ayni_plan_bagi_doldurur(self):                    # kontrol: kararın etkisi
        p = A.plan_olustur([self.kayit()], [self.satir()], kimlikler=self.KIMLIK)
        self.assertEqual(p['tamamla'][0]['degerler']['tedavi_id'], 8)
        self.assertEqual(p['aktarim_disi'], [])

    def test_kilitli_ve_haric_birlikte_korunur(self):
        p = A.plan_olustur([self.kayit()], [self.satir()], kimlikler=self.KIMLIK,
                           kilitli={('M-1', 7, 'hastalik_id')}, haric={('M-1', 7, 'tedavi_id')})
        self.assertEqual(p['tamamla'][0]['degerler'], {'ci95': '0.892-1.372', 'p': '0.002'})

    def test_yaz_haric_alani_iceren_plani_reddeder(self):
        p = A.plan_olustur([self.kayit()], [self.satir()], kimlikler=self.KIMLIK)     # karar uygulanmamış plan
        con = SahteBaglanti(SahteImlec())
        with self.assertRaises(NS.NormalSemaHatasi):
            A.yaz(con, p, 'test_hedef', haric={('M-1', 7, 'tedavi_id')})
        self.assertEqual(con.imlec.sorgular, [])                             # transaction hiç açılmadı
        self.assertFalse(con.commit_edildi)

    def test_karar_dosyasi_okuma_ve_denetim(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(NS.NormalSemaHatasi):                    # eksik dosya: sessiz boş küme değil
                A.aktarim_disi_oku(Path(d) / 'yok.json')
            self.assertEqual(A.aktarim_disi_oku(self.karar_dosyasi(d, [])), frozenset())
            p = self.karar_dosyasi(d, [{'makale_id': 'M-1', 'satir_no': 7, 'alan': 'tedavi_id', 'neden': 'x'}])
            self.assertEqual(A.aktarim_disi_oku(p), {('M-1', 7, 'tedavi_id')})
            for kararlar, bicim in (([{'makale_id': 'M-1', 'satir_no': 7, 'alan': 'olcut'}], A.AKTARIM_DISI_BICIMI),
                                    ([{'makale_id': 'M-1', 'satir_no': 'x', 'alan': 'p'}], A.AKTARIM_DISI_BICIMI),
                                    ([], 'eski')):
                with self.assertRaises(NS.NormalSemaHatasi):
                    A.aktarim_disi_oku(self.karar_dosyasi(d, kararlar, bicim))

    def standart_komut(self, d, karar, *ek):
        (Path(d) / 'kayitlar.json').write_text(json.dumps([self.kayit()]), encoding='utf-8')
        (Path(d) / 'mevcut.json').write_text(json.dumps([self.satir()]), encoding='utf-8')
        im = SahteImlec()
        con = SahteBaglanti(im)
        with mock.patch.object(A, 'canli_kimlikler', return_value=self.KIMLIK), \
                mock.patch('src.rag_sunum_tablolari.baglanti', return_value=con), \
                mock.patch('sys.stdout', new=io.StringIO()):
            plan = A.main(['--kayitlar', str(Path(d) / 'kayitlar.json'), '--mevcut', str(Path(d) / 'mevcut.json'),
                           '--plan', str(Path(d) / 'plan.json'), '--iliski', '', '--aktarim-disi', str(karar), *ek])
        return plan, im, con

    def test_standart_komut_haric_baglantiyi_yazamaz(self):
        with tempfile.TemporaryDirectory() as d:
            karar = self.karar_dosyasi(d, [{'makale_id': 'M-1', 'satir_no': 7, 'alan': 'tedavi_id', 'neden': 'x'}])
            plan, im, con = self.standart_komut(d, karar, '--yaz')
        self.assertTrue(con.commit_edildi)
        guncellenen = [sql for sql, _ in im.sorgular if sql.startswith('UPDATE')]
        self.assertTrue(guncellenen)
        self.assertFalse([sql for sql in guncellenen if '`tedavi_id`' in sql])
        self.assertEqual([x['alan'] for x in plan['aktarim_disi']], ['tedavi_id'])

    def test_standart_komut_karar_yoksa_baglanti_yazilir(self):              # kontrol: aynı girdi, boş karar listesi
        with tempfile.TemporaryDirectory() as d:
            plan, im, _ = self.standart_komut(d, self.karar_dosyasi(d, []), '--yaz')
        self.assertTrue([sql for sql, _ in im.sorgular if sql.startswith('UPDATE') and '`tedavi_id`' in sql])

    def test_standart_komut_karar_dosyasi_eksikse_durur(self):
        with tempfile.TemporaryDirectory() as d:
            for ek in ((), ('--yaz',)):
                with self.assertRaises(NS.NormalSemaHatasi):
                    self.standart_komut(d, Path(d) / 'yok.json', *ek)
                self.assertFalse((Path(d) / 'plan.json').exists())          # plan da yazılmadı
            with mock.patch.object(A, 'AKTARIM_DISI', str(Path(d) / 'yok.json')), \
                    mock.patch.object(A, 'canli_mevcut_oku') as canli:
                with self.assertRaises(NS.NormalSemaHatasi):                 # varsayılan konum
                    A.main(['--plan', str(Path(d) / 'plan.json')])
                canli.assert_not_called()                                    # veritabanına hiç gidilmedi

    def test_standart_komutta_karar_dosyasi_kapatilamaz(self):
        with self.assertRaises(SystemExit):
            A.main(['--aktarim-disi', ''])


class DogrulayiciKapisi(unittest.TestCase):
    def test_kabul_edilmemis_kayit_aktarilmaz(self):
        k = _kayit('M-1', 'D', 5, 'metin', 'Smoking increased stroke risk (OR 2.1).', etken='Smoking',
                   olcut_en='stroke risk', etki='OR', deger='2.1')
        k2 = dict(k, deger='2.1', dogrulama={'kabul': True, 'tur': 'revizyonla_kurtarildi'},
                  kanit_cumle='Age increased stroke risk (OR 1.3).', etken='Age')
        k3 = dict(k, dogrulama=None, kanit_cumle='Sex increased stroke risk (OR 1.2).')
        plan = A.plan_olustur([k, k2, k3], [])
        self.assertEqual((plan['ozet']['ekle'], plan['ozet']['reddedilen']), (2, 1))
        self.assertEqual(plan['reddedilen'][0]['neden'], 'dogrulayici_kabulu_yok')
        self.assertEqual(plan['ozet_dogrulama']['ekle'], {'otomatik_kabul': 1, 'revizyonla_kurtarildi': 1})


if __name__ == '__main__':
    unittest.main()
