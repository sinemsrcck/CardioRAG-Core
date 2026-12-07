"""Regresyon (görev 11): data/clinical/sonuc_aktarim_disi.json'daki üç karar (JCM-2024-13-4600 #42 tedavi_id 37,
#345 / #346 tedavi_id 98) AÇIKKEN (haric = aktarim_disi_oku()) ve KAPALIYKEN (haric boş), güncel sözlükle, aktarımın
İKİ yolunda da bu satırlara 37/98 gelmediğini gösterir (matris: durum × yol × satır). Kararlar kaldırılmaz; bu test
kaldırma kararının dayanağıdır.

  1. Mevcut kayıt tamamlama yolu: satırlar SQL'de var (bağlantılar 2778'deki gibi), kayıt eşleşir -> plan['tamamla'].
  2. Yeni kayıt ekleme yolu: aynı kanıtlı satır SQL'de yok -> plan['ekle']. Kararlar (_haric_uygula) yalnız
     tamamlamaları süzer; bu yolda hiçbir zaman koruma sağlamadı. Bu yüzden güvence sözlük çözümünden gelmeli.

Her iki yol için önceki sözlükle kontrol: 37/98 gelir (testin regresyonu yakaladığını gösterir). Güncel sözlükle
kararlar açık ya da kapalı, plan aynıdır (kararlar etkisiz).

Fixture (kayıtlar, SQL satırları, akış) tests/test_aktarim_disi_regresyon.py'den. Gerçek veri denetimleri (Sinem'in
girdileri, git dışı) yoksa atlanır:
  - 2778 dökümündeki üç satır fixture ile aynı.
  - Phase 1 (1311) kayıtlarında bu kanıtları taşıyan JCM kayıtlarının tedavi_id'si saklı hâlinde ve güncel sözlükle
    yeniden çözüldüğünde NULL; bu kayıtlarla, 2778'in JCM satırlarına karşı, kararlar kapalı plan 37/98 önermez.
  - 971 kayıtlık RAG yenilemesinin baglanti_kaynagi.json'u güncel sözlük ve kayıt defterinin içerik hash'lerini
    taşır (aktarımda kullanılan kayıtlar güncel sözlükle yenilenmiş).
DB / PDF / API yok."""
import copy
import json
import unittest
from pathlib import Path

from src import sonuc_aktarim as A
from src import sonuc_baglanti as B
from src.normal_sozluk import kayit_oku
from src.sonuc_cikarim import dogrula
from tests import test_aktarim_disi_regresyon as R

GIRDI = Path('data/review/sinem_girdi_20261206')
DUMP_2778 = GIRDI / 'cardiorag_normal_phase1_2778.sql'
PHASE1_JCM = GIRDI / 'phase1_rag_1311/phase1_1311/rag' / R.DOC / 'kayitlar.json'
YENILEME = GIRDI / 'phase1_rag_1311/eski_rag_971_referans/baglanti_kaynagi.json'
YASAK = {(R.MAKALE, 42, 'tedavi_id'): 37, (R.MAKALE, 345, 'tedavi_id'): 98, (R.MAKALE, 346, 'tedavi_id'): 98}
KANITLAR = {A._kanit_anahtari(R.KANIT_DAPA), A._kanit_anahtari(R.KANIT_EGZ)}
# Aynı makalenin başka bir satırı: yeni satır numaraları bunun üstünden verilir (kanıtı farklı, eşleşmez).
DIGER = R._sql(400, kanit_sayfa='1', kanit_cumle='Unrelated evidence sentence.', olcut='başka ölçüt')


def _kimlikler(sozluk):
    return {t: {v[f'{t}_id'] for v in sozluk[t]} for t in ('hastalik', 'tani', 'tedavi')}


def plan(kayitlar, mevcut, sozluk_yolu, *, haric=frozenset(), coz=True):
    """Üretim akışı: dogrula süzgeci -> (isteğe bağlı) güncel çözüm -> plan_olustur (haric'i kendi içinde, bir kez
    _haric_uygula ile uygular; plan['aktarim_disi'] = kararların süzdüğü değerler)."""
    sozluk = R._json(sozluk_yolu)
    kayitlar = [k for k in copy.deepcopy(kayitlar)
                if not [h for h in dogrula(k, k['kanit_cumle']) if 'pdf_sayfasinda' not in h]]
    if coz:
        B.baglantilari_coz(kayitlar, sozluk, None, kayit_oku(B.GUNCEL_SOZLUK_KAYDI))
    p = A.plan_olustur(copy.deepcopy(kayitlar), copy.deepcopy(mevcut),
                       kilitli=A.kilitli_bos_alanlar(R._json(A.ILISKI_CIKTISI)), kimlikler=_kimlikler(sozluk),
                       haric=haric, tablo_bolumu_zorunlu=True)
    return kayitlar, p


def tamamlanan_yasaklar(p):
    return {(t['pk'][0], int(t['pk'][1]), a): v for t in p['tamamla'] for a, v in t['degerler'].items()
            if (t['pk'][0], int(t['pk'][1]), a) in YASAK}


def yeni_satir_tedavileri(p):
    """Bu kanıtlarla eklenen yeni satırların tedavi_id'leri."""
    return sorted((e['tedavi_id'] for e in p['ekle'] if A._kanit_anahtari(e['kanit_cumle']) in KANITLAR),
                  key=lambda v: (v is not None, v or 0))


def _hedef_satir(e):
    """Yeni satırın karşılık geldiği SQL satırı: egzersiz kanıtı -> 42; dapagliflozin kanıtı ölçütle -> 345 / 346."""
    if A._kanit_anahtari(e['kanit_cumle']) == A._kanit_anahtari(R.KANIT_EGZ):
        return 42
    return 345 if 'CV ölüm' in (e.get('olcut') or '') else 346


def matris(kayitlar, sql, *, coz=True, sozluk_yolu=None):
    """{(durum, yol, satir): değerler}. Değer = bu satıra önerilen tedavi_id'ler (tamamlama: plan['tamamla'];
    yeni: aynı kanıtla eklenen satırlar, sql'den bu üç satır çıkarılarak). Boş liste = öneri yok."""
    sozluk_yolu = sozluk_yolu or B.GUNCEL_SOZLUK
    ucu = {42, 345, 346}
    sonuc = {}
    for durum, haric in (('acik', A.aktarim_disi_oku()), ('kapali', frozenset())):
        _, p = plan(kayitlar, sql, sozluk_yolu, haric=haric, coz=coz)
        for s in sorted(ucu):
            sonuc[(durum, 'tamamlama', s)] = [t['degerler']['tedavi_id'] for t in p['tamamla']
                                              if (t['pk'][0], int(t['pk'][1])) == (R.MAKALE, s)
                                              and 'tedavi_id' in t['degerler']]
        mevcut = [r for r in sql if not (r['makale_id'] == R.MAKALE and int(r['satir_no']) in ucu)]
        _, p = plan(kayitlar, mevcut, sozluk_yolu, haric=haric, coz=coz)
        yeni = [e for e in p['ekle'] if A._kanit_anahtari(e['kanit_cumle']) in KANITLAR]
        for s in sorted(ucu):
            sonuc[(durum, 'yeni', s)] = [e['tedavi_id'] for e in yeni if _hedef_satir(e) == s]
    return sonuc


class Matris(unittest.TestCase):
    """durum (açık / kapalı) × yol (tamamlama / yeni) × satır (42 / 345 / 346): hiçbirine 37/98 gelmez."""

    def test_guncel_sozluk(self):
        m = matris(R.KAYITLAR, R.SQL)
        self.assertEqual(len(m), 12)
        for k, v in m.items():
            self.assertFalse(set(v) & {37, 98}, k)
            if k[1] == 'tamamlama':
                self.assertEqual(v, [], k)                       # tamamlama önerisi hiç yok
            else:
                self.assertTrue(v and set(v) == {None}, k)       # yeni satır açıldı, tedavi_id NULL

    def test_kontrol_onceki_sozluk(self):
        m = matris(R.KAYITLAR, R.SQL, sozluk_yolu=B.ONCEKI_SOZLUK)
        beklenen = {42: 37, 345: 98, 346: 98}
        _, acik = plan(R.KAYITLAR, R.SQL, B.ONCEKI_SOZLUK, haric=A.aktarim_disi_oku())
        self.assertEqual({(x['pk'][0], int(x['pk'][1]), x['alan']): x['deger'] for x in acik['aktarim_disi']},
                         YASAK)                                  # kararların süzdüğü değerler kayıtlı
        for s, v in beklenen.items():
            self.assertEqual(m[('kapali', 'tamamlama', s)], [v])
            self.assertEqual(m[('acik', 'tamamlama', s)], [])    # kararlar tamamlamayı süzer
            self.assertIn(v, m[('kapali', 'yeni', s)])
            self.assertIn(v, m[('acik', 'yeni', s)])             # ama yeni satırı korumaz


class TamamlamaYolu(unittest.TestCase):
    def test_kararlar_kapaliyken_guncel_sozluk_37_98_tamamlamaz(self):
        _, p = plan(R.KAYITLAR, R.SQL, B.GUNCEL_SOZLUK)
        self.assertEqual(tamamlanan_yasaklar(p), {})
        self.assertEqual(p['ekle'], [])                          # üç satır da eşleşti, yeni satır yok
        self.assertEqual(p['aktarim_disi'], [])

    def test_kontrol_onceki_sozluk(self):
        _, p = plan(R.KAYITLAR, R.SQL, B.ONCEKI_SOZLUK)
        self.assertEqual(tamamlanan_yasaklar(p), YASAK)

    def test_guncel_sozlukle_kararlar_etkisiz(self):
        haric = A.aktarim_disi_oku()
        self.assertLessEqual(set(YASAK), set(haric))             # üç karar kaldırılmadı (7 Aralık: +15 başka alan)
        _, acik = plan(R.KAYITLAR, R.SQL, B.GUNCEL_SOZLUK, haric=haric)
        _, kapali = plan(R.KAYITLAR, R.SQL, B.GUNCEL_SOZLUK)
        self.assertEqual(acik['aktarim_disi'], [])               # süzülecek bir şey kalmadı
        self.assertEqual(acik, kapali)


class YeniKayitYolu(unittest.TestCase):
    def test_kararlar_kapaliyken_guncel_sozluk_yeni_satira_37_98_vermez(self):
        kayitlar, p = plan(R.KAYITLAR, [DIGER], B.GUNCEL_SOZLUK)
        tedaviler = yeni_satir_tedavileri(p)
        self.assertTrue(tedaviler)                               # yol gerçekten çalıştı
        self.assertEqual(set(tedaviler), {None})
        self.assertEqual([k['tedavi_id'] for k in kayitlar], [None] * 4)
        self.assertTrue(all(int(e['satir_no']) > 400 for e in p['ekle']))

    def test_kontrol_onceki_sozluk_ve_kararlar_bu_yolu_korumaz(self):
        _, kapali = plan(R.KAYITLAR, [DIGER], B.ONCEKI_SOZLUK)
        _, acik = plan(R.KAYITLAR, [DIGER], B.ONCEKI_SOZLUK, haric=A.aktarim_disi_oku())
        self.assertTrue({37, 98} <= set(yeni_satir_tedavileri(kapali)))
        self.assertEqual(yeni_satir_tedavileri(acik), yeni_satir_tedavileri(kapali))


@unittest.skipUnless(DUMP_2778.is_file() and PHASE1_JCM.is_file() and YENILEME.is_file(),
                     'Sinem girdileri (data/review/sinem_girdi_20261206) yok')
class GercekVeri(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from evaluation.sonuc_baglanti_fark import dump_tablosu
        cls.sql = [r for r in dump_tablosu(DUMP_2778.read_text(encoding='utf-8'), 'sonuc')
                   if r['makale_id'] == R.MAKALE]
        cls.phase1 = [k for k in json.loads(PHASE1_JCM.read_text(encoding='utf-8'))
                      if A._kanit_anahtari(k.get('kanit_cumle')) in KANITLAR]

    def test_2778_satirlari_fixture_ile_ayni(self):
        satir = {int(r['satir_no']): r for r in self.sql}
        for f in R.SQL:
            for c in ('kanit_cumle', 'olcut', 'kanit_sayfa', 'hastalik_id', 'tani_id', 'tedavi_id', 'deger', 'p'):
                self.assertEqual(satir[f['satir_no']].get(c), f.get(c), (f['satir_no'], c))
        self.assertEqual(satir[42]['tani_id'], 54)               # korunan değer

    def test_phase1_kayitlari_guncel_sozlukle_null(self):
        self.assertEqual(len(self.phase1), 4)                     # 2 dapagliflozin + 2 egzersiz
        self.assertEqual({k['tedavi_id'] for k in self.phase1}, {None})
        cozulmus, _ = plan(self.phase1, self.sql, B.GUNCEL_SOZLUK)
        self.assertEqual({k['tedavi_id'] for k in cozulmus}, {None})

    def test_phase1_matris(self):
        for coz in (False, True):                                # saklı kimliklerle ve yeniden çözülmüş
            m = matris(self.phase1, self.sql, coz=coz)
            for k, v in m.items():
                self.assertFalse(set(v) & {37, 98}, (coz, k))
                if k[1] == 'tamamlama':
                    self.assertEqual(v, [], (coz, k))
                else:
                    self.assertTrue(v and set(v) == {None}, (coz, k))

    def test_phase1_kayitlariyla_kararlar_kapali_plan(self):
        for coz in (False, True):                                # saklı kimliklerle ve yeniden çözülmüş
            _, p = plan(self.phase1, self.sql, B.GUNCEL_SOZLUK, coz=coz)
            self.assertEqual(tamamlanan_yasaklar(p), {}, coz)
            self.assertEqual({e['tedavi_id'] for e in p['ekle']} & {37, 98}, set(), coz)
            # yeni satır yolu: aynı kayıtlar, bu kanıtlı satırlar SQL'de yokmuş gibi
            mevcut = [r for r in self.sql if A._kanit_anahtari(r['kanit_cumle']) not in KANITLAR]
            _, p = plan(self.phase1, mevcut, B.GUNCEL_SOZLUK, coz=coz)
            self.assertTrue(yeni_satir_tedavileri(p), coz)
            self.assertEqual(set(yeni_satir_tedavileri(p)), {None}, coz)

    def test_971_yenilemesi_guncel_sozlukle(self):
        """Yenileme güncel sözlük ve kayıt defteriyle yapıldı; o tarihten sonraki değişiklikler yalnız hastalık 40 icd10
        = J82 (6 Aralık) ve hastalık 72 / 90 ad_tr TKD düzeltmesi (7 Aralık); bağlantı çözümü icd10 ve ad_tr
        kullanmaz. Bunlar geri alınınca içerik hash'leri yenilemeninkine eşit olmalı; başka bir değişiklik bu testi
        bozar ve yenilemenin tekrarı gerekir."""
        y = json.loads(YENILEME.read_text(encoding='utf-8'))
        sozluk, kayit = R._json(B.GUNCEL_SOZLUK), R._json(B.GUNCEL_SOZLUK_KAYDI)
        geri = {40: ('icd10', 'J82', None),
                72: ('ad_tr', 'ST yükselmesiz miyokart enfarktüsü', 'ST segment yükselmesiz miyokart enfarktüsü'),
                90: ('ad_tr', 'ST yükselmeli miyokart enfarktüsü', 'ST segment yükselmeli miyokart enfarktüsü')}
        for e in (*sozluk['hastalik'], *kayit['hastalik']['varliklar']):
            vid = e.get('hastalik_id', e.get('id'))
            if vid in geri:
                alan, simdi, once = geri[vid]
                self.assertEqual(e[alan], simdi)
                e[alan] = once
        self.assertEqual(y['sozluk']['icerik_sha256'], B.icerik_hash(sozluk))
        self.assertEqual(y['sozluk_kayit']['icerik_sha256'], B.icerik_hash(kayit))


if __name__ == '__main__':
    unittest.main()
