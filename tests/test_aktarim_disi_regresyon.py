"""Regresyon: data/clinical/sonuc_aktarim_disi.json'daki üç kararın (JCM-2024-13-4600 #42, #345, #346 tedavi_id)
gerekçesi olan sözlük sorunu güncel sözlükte giderildi mi?

Üretim akışı karar UYGULANMADAN çalıştırılır: dogrula süzgeci -> sonuc_baglanti.baglantilari_coz (depodaki gerçek
sözlük ve kayıt defteri) -> sonuc_aktarim.plan_olustur (ilişki çıktısının kilitli NULL kararları,
tablo_bolumu_zorunlu, sözlükteki kimlikler, haric boş). Girdi, bu üç SQL satırıyla aynı kanıtı taşıyan BÜTÜN kabul
edilmiş RAG kayıtlarıdır (donmuş kopyada 4 kayıt: sıra 284, 285, 338, 339; aday_hash'leri sabit). SQL satırları
2771'lik dökümden (sonuc 1444) birebir.

  - Güncel sözlükle: dört kaydın tedavi_id'si NULL; plan bu üç satıra tedavi_id tamamlaması önermez.
  - Önceki sözlükle (kontrol): plan 345 -> 98, 346 -> 98, 42 -> 37 önerir (kararların konma nedeni; testin
    regresyonu yakaladığını gösterir).

Not: Bu test kodun ve güncel sözlüğün doğru davrandığını gösterir. Aktarım bağlantıları yeniden çözmez,
kayitlar.json'daki kimlikleri kullanır; kararların kaldırılması için aktarımda kullanılan kayıtların güncel sözlükle
yenilenmiş olması da gerekir (baglanti_kaynagi.json). DB / PDF / API yok."""
import copy
import json
import unittest
from pathlib import Path

from src import sonuc_aktarim as A
from src import sonuc_baglanti as B
from src.normal_sozluk import kayit_oku
from src.sonuc_cikarim import dogrula

MAKALE = 'JCM-2024-13-4600'
DOC = '1d5842c9f78b3edb071cd62429cafcfef2bd80e2048687e43b5a73c677515a21'
KANIT_DAPA = ('Despite limited evidence, in patients with HF with preserved LVEF, dapagliflozin and empagliflozin have '
              'been shown to significantly reduce the risk of CV death and hospitalization for HF regardless of the '
              'presence of type 2 diabetes [174,175].')
KANIT_EGZ = ('Although exercise, dobutamine and vasodilators have comparable effectiveness in inducing wall '
             'abnormalities in clinical practice, pharmacological SE is often preferred [22].')
OLCUT_DAPA = 'dapagliflozin ve empagliflozin → '
OLCUT_EGZ = 'egzersiz, dobutamine ve vazodilatörler → duvar anormalliklerini ortaya çıkarmadaki etkinlik'
BIRLESIK_EGZ = 'exercise, dobutamine and vasodilators → effectiveness in inducing wall abnormalities'


def _kayit(**kw):
    """Donmuş RAG kaydı (bağlantı alanları çıkarılmış)."""
    k = {'makale_id': MAKALE, 'document_id': DOC, 'kanit_turu': 'metin', 'olcu': None, 'karsilastirma': None,
         'analiz': None, 'etki_kodu': 'NITEL', 'etki_turu': 'sayısal değer yok', 'deger': None, 'ci95': None,
         'p': None, 'ek_istatistik': [], 'yon': None, 'baglam': 'literatür', 'tablo': None, 'olcut_durumu': 'tamam',
         'dogrulama': {'kabul': True, 'tur': 'otomatik_kabul', 'surum': 'sonuc-dogrulayici-v2'}}
    k.update(kw)
    return k


DAPA = dict(sayfa=22, kanit_cumle=KANIT_DAPA, etken='dapagliflozin and empagliflozin',
            hasta_grubu='patients with HF with preserved LVEF', kaynak='llm')
EGZ = dict(sayfa=4, kanit_cumle=KANIT_EGZ, etken='exercise, dobutamine and vasodilators',
           olcut_en='effectiveness in inducing wall abnormalities', kaynak='llm+revizyon')
KAYITLAR = [
    _kayit(**DAPA, olcut_en='risk of CV death', yon='olumlu',
           olcut=OLCUT_DAPA + 'CV ölüm riski – grup: korunmuş LVEF ile HF olan hastalar',
           olcut_en_birlesik='dapagliflozin and empagliflozin → risk of CV death – group: patients with HF with '
                             'preserved LVEF'),
    _kayit(**DAPA, olcut_en='hospitalization for HF',
           olcut=OLCUT_DAPA + 'HF nedeniyle hastaneye yatış – grup: korunmuş LVEF ile HF olan hastalar',
           olcut_en_birlesik='dapagliflozin and empagliflozin → hospitalization for HF – group: patients with HF '
                             'with preserved LVEF'),
    _kayit(**EGZ, hasta_grubu=None, olcut=OLCUT_EGZ, olcut_en_birlesik=BIRLESIK_EGZ),
    _kayit(**EGZ, hasta_grubu='clinical practice', olcut=OLCUT_EGZ + ' – grup: klinik uygulama',
           olcut_en_birlesik=BIRLESIK_EGZ + ' – group: clinical practice'),
]
# Donmuş kopyadaki (data/sonuc_cikarim/rag, 2026-12-04) aday kimlikleri: fixture'ın kaynak kayıtlarla birebir aynı
# olduğunu gösterir (sözlüğün kaynak_adaylar eşlemesi bu hash'le bulunur).
ADAY_HASH = ['a39c95b99e47e461540cddd63049a86a2d259907265dd24b55dc66ae1cae4f4e',
             'ae94d7be57b775aaefe9aa9e5f1fda4d68928d76c99564bb5c4ac6ef7c7e2dba',
             'a8bceb7e03cf8664291edfe5908ac5f5b7f0415e965990a72723433b5ea44543',
             '4afcc015125f9fe95518850770e8dd5b1875e8210286c37b050af70e738cd187']


def _sql(no, **kw):
    r = {'makale_id': MAKALE, 'satir_no': no, 'hastalik_id': None, 'tedavi_id': None, 'tani_id': None,
         'etki_turu': 'sayısal değer yok', 'deger': None, 'ci95': None, 'p': None, 'yon': None,
         'baglam': 'literatür'}
    r.update(kw)
    return r


# 2771'lik döküm (cardiorag_guncel.sql, sha256 71db4846…) sonuc satırları.
SQL = [_sql(42, tani_id=54, kanit_sayfa='4', kanit_cumle=KANIT_EGZ,
            olcut='exercise, dobutamine and vasodilators have comparable effectiveness in inducing wall '
                  'abnormalities in clinical practice'),
       _sql(345, yon='olumlu', kanit_sayfa='22', kanit_cumle=KANIT_DAPA,
            olcut=OLCUT_DAPA + 'CV ölüm riski – grup: korunmuş LVEF ile HF olan hastalar'),
       _sql(346, kanit_sayfa='22', kanit_cumle=KANIT_DAPA,
            olcut=OLCUT_DAPA + 'HF nedeniyle hastaneye yatış – grup: korunmuş LVEF ile HF olan hastalar')]
KARARLAR = {(MAKALE, 42, 'tedavi_id'), (MAKALE, 345, 'tedavi_id'), (MAKALE, 346, 'tedavi_id')}


def _json(yol):
    return json.loads(Path(yol).read_text(encoding='utf-8'))


def akis(sozluk_yolu):
    """Kararlar uygulanmadan üretim akışı. Dönüş: (çözülmüş kayıtlar, {(makale, satir_no): tamamlama değerleri})."""
    sozluk = _json(sozluk_yolu)
    kayitlar = [k for k in copy.deepcopy(KAYITLAR)
                if not [h for h in dogrula(k, k['kanit_cumle']) if 'pdf_sayfasinda' not in h]]
    B.baglantilari_coz(kayitlar, sozluk, None, kayit_oku(B.GUNCEL_SOZLUK_KAYDI))
    kimlikler = {t: {v[f'{t}_id'] for v in sozluk[t]} for t in ('hastalik', 'tani', 'tedavi')}
    plan = A.plan_olustur(copy.deepcopy(kayitlar), copy.deepcopy(SQL),
                          kilitli=A.kilitli_bos_alanlar(_json(A.ILISKI_CIKTISI)), kimlikler=kimlikler,
                          haric=frozenset(), tablo_bolumu_zorunlu=True)
    return kayitlar, plan, {(t['pk'][0], int(t['pk'][1])): t['degerler'] for t in plan['tamamla']}


class AktarimDisiKararlari(unittest.TestCase):
    def test_fixture_kaynak_kayitlarla_ayni(self):
        self.assertEqual([B.aday_hash(k) for k in KAYITLAR], ADAY_HASH)
        anahtar = {A._kanit_anahtari(r['kanit_cumle']) for r in SQL}
        self.assertEqual({A._kanit_anahtari(k['kanit_cumle']) for k in KAYITLAR}, anahtar)

    def test_guncel_sozlukle_tedavi_baglanmaz_ve_tamamlama_onerilmez(self):
        kayitlar, plan, tamamla = akis(B.GUNCEL_SOZLUK)
        self.assertEqual(len(kayitlar), 4)                                   # süzgeçten hepsi geçer
        self.assertEqual([(k['tedavi_id'], k['baglanti_nedenleri']['tedavi']) for k in kayitlar],
                         [(None, 'birden_fazla_tedavi'), (None, 'birden_fazla_tedavi'),
                          (None, 'sozlukte_eslesme_yok'), (None, 'sozlukte_eslesme_yok')])
        self.assertEqual([(m, s, a) for (m, s), d in tamamla.items() for a in d if (m, s, a) in KARARLAR], [])
        self.assertEqual(plan['ekle'], [])                                   # aynı satırlar, yeni satır yok
        self.assertEqual(plan['eksik_kimlik'], [])

    def test_onceki_sozlukle_kararlarin_engelledigi_oneriler(self):
        """Kontrol: kararlar bu önerileri engellemek için kondu; regresyon olursa bu öneriler geri gelir."""
        kayitlar, _, tamamla = akis(B.ONCEKI_SOZLUK)
        self.assertEqual([k['tedavi_id'] for k in kayitlar], [98, 98, 37, 37])
        self.assertEqual({(m, s, a): d[a] for (m, s), d in tamamla.items() for a in d if (m, s, a) in KARARLAR},
                         {(MAKALE, 42, 'tedavi_id'): 37, (MAKALE, 345, 'tedavi_id'): 98,
                          (MAKALE, 346, 'tedavi_id'): 98})


if __name__ == '__main__':
    unittest.main()
