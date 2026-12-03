import copy
import unittest

from src import normal_iliski as R, normal_null_tamamlama as N
from src.rag_aktarim import satir_hash
from tests.test_normal_aktarim import DOC1, ESLESME, satir


class NullTamamlamaTest(unittest.TestCase):
    def setUp(self):
        self.kanit = 'No significant difference (HR, 0.80, 95% CI 0.61–1.05).'
        c = {'klinik_bilgi_en': self.kanit, 'kanit_cumle': self.kanit, 'bilgi_turu': 'klinik_sonuc',
             'baglam': 'study_finding', 'kanit_turu': 'metin', 'sayfa': 1}
        self.h = satir_hash(DOC1, c)
        self.adaylar = [{'satir_hash': self.h, 'document_id': DOC1, 'makale_id': 'M-1', 'pdf': 'source.pdf',
                         'aday': c, 'dogrulama': {'deterministik': 'gecti'}}]
        rows = [satir('sonuc', satir_no=i, olcut=olcut, kanit_cumle=self.kanit)
                for i, olcut in ((17, 'First component'), (24, 'Second component'))]
        self.taban = {'satirlar': {'sonuc': rows}, 'eslesme': [
            {'tablo': 'sonuc', 'makale_id': 'M-1', 'satir_no': i, 'satir_hash': self.h} for i in (17, 24)]}
        self.sayfalar = {DOC1: {1: self.kanit}}
        self.korunan = {'bicim': R.INCELEME_BICIMI, 'kayitlar': []}
        self.karar = {'tablo': 'sonuc', 'makale_id': 'M-1', 'satir_no': 24, 'sutun': 'deger',
                      'satir_hash': self.h, 'mevcut': None, 'onerilen_deger': '0.80', 'pdf': 'source.pdf',
                      'pdf_sayfasi': '1', 'kanit_cumle': self.kanit, 'dayanak_ifadesi': 'HR, 0.80', 'karar': 'onay'}

    def belge(self, *kararlar):
        return {'bicim': N.KARAR_BICIMI, 'taban_sha256': N.taban_sha256(self.taban), 'kararlar': list(kararlar)}

    def uygula(self, belge):
        return N.uygula(self.taban, belge, self.adaylar, ESLESME, self.sayfalar, self.korunan)

    def test_same_hash_multiple_rows_preserved_and_multiple_fields_written(self):
        belge = self.belge(self.karar, {**self.karar, 'sutun': 'etki_turu', 'onerilen_deger': 'HR'})
        before = copy.deepcopy(self.taban)
        out = self.uygula(belge)
        self.assertEqual(self.taban, before)
        self.assertEqual(out['eslesme'], before['eslesme'])
        self.assertEqual(out['satirlar']['sonuc'][0], before['satirlar']['sonuc'][0])
        self.assertEqual(out['satirlar']['sonuc'][1], {**before['satirlar']['sonuc'][1], 'deger': '0.80', 'etki_turu': 'HR'})
        self.assertEqual(out, self.uygula(belge))

    def test_rejects_draft_stale_duplicate_or_invalid_target(self):
        cases = [
            ({**self.belge(self.karar), 'bicim': 'null-alan-inceleme-v1'}, 'biçimi'),
            ({**self.belge(self.karar), 'taban_sha256': '0' * 64}, 'tabanı eski'),
            (self.belge(self.karar, self.karar), 'mükerrer'),
            (self.belge({**self.karar, 'satir_no': 25}), 'hedef aday hash'),
            (self.belge({**self.karar, 'satir_hash': '0' * 64}), 'hedef aday hash'),
            (self.belge({**self.karar, 'sutun': 'tani_id'}), 'sütun'),
            (self.belge({**self.karar, 'karar': 'beklemede'}), 'onaylanmamış'),
            (self.belge({**self.karar, 'pdf_sayfasi': '2'}), 'sayfa'),
            (self.belge({**self.karar, 'dayanak_ifadesi': 'missing quote'}), 'dayanak'),
            (self.belge({**self.karar, 'onerilen_deger': '0.8'}), 'birebir'),
            (self.belge({**self.karar, 'sutun': 'yon', 'onerilen_deger': 'invalid'}), 'ortak değer'),
            (self.belge({**self.karar, 'sutun': 'yon', 'onerilen_deger': 'a' * 65}), 'en çok 64'),
        ]
        before = copy.deepcopy(self.taban)
        for belge, hata in cases:
            with self.subTest(hata=hata), self.assertRaisesRegex(R.IliskiHatasi, hata):
                self.uygula(belge)
            self.assertEqual(self.taban, before)

    def test_rejects_filled_protected_and_missing_pdf_evidence(self):
        row = self.taban['satirlar']['sonuc'][1]
        row['deger'] = '0.80'
        with self.assertRaisesRegex(R.IliskiHatasi, 'hâlâ NULL'):
            self.uygula(self.belge(self.karar))
        row['deger'] = None
        self.sayfalar[DOC1][1] = 'The quote is absent.'
        with self.assertRaisesRegex(R.IliskiHatasi, 'PDF kaynak'):
            self.uygula(self.belge(self.karar))
        self.taban['satirlar']['sonuc'].pop(0)
        self.taban['eslesme'].pop(0)
        self.korunan['kayitlar'] = [{'tablo': 'sonuc', 'satir_hash': self.h, 'alan': 'tani_id'}]
        with self.assertRaisesRegex(R.IliskiHatasi, 'korunan NULL'):
            self.uygula(self.belge({**self.karar, 'sutun': 'tani_id'}))


class SabitTabanTest(unittest.TestCase):
    def test_pinned_bases_match_repository_files(self):
        import hashlib
        for ad, beklenen in N.TABANLAR.items():
            with self.subTest(taban=ad):
                metin = N.TABAN.with_name(ad).read_text(encoding='utf-8')
                self.assertEqual(hashlib.sha256(metin.encode('utf-8')).hexdigest(), beklenen)


class EtiketDuzeltmeTest(unittest.TestCase):
    def setUp(self):
        self.kanit = '|Pairwise comparation for AUC|P (A-B)=0.291|P (A-C)=0.323|P (B-C)=0.613|'
        self.sayfa = '|Delta HS Trop I 1h-0h %|Delta HS Trop I 3h-0h %|Delta HS Trop I 3h-1h %|\n' + self.kanit
        c = {'klinik_bilgi_en': 'Pairwise comparation for AUC', 'kanit_cumle': self.kanit, 'bilgi_turu': 'klinik_sonuc',
             'baglam': 'study_finding', 'kanit_turu': 'tablo', 'sayfa': 1}
        self.h = satir_hash(DOC1, c)
        self.adaylar = [{'satir_hash': self.h, 'document_id': DOC1, 'makale_id': 'M-1', 'aday': c}]
        self.taban = {'satirlar': {'sonuc': [satir('sonuc', satir_no=87, kanit_cumle=self.kanit, p='0.323',
                                                   olcut='Delta HS Trop I 3h-0h % vs Delta HS Trop I 3h-1h %')]},
                      'eslesme': [{'tablo': 'sonuc', 'makale_id': 'M-1', 'satir_no': 87, 'satir_hash': self.h}]}
        self.d = {'tablo': 'sonuc', 'makale_id': 'M-1', 'satir_no': 87, 'sutun': 'olcut', 'satir_hash': self.h,
                  'eski': 'Delta HS Trop I 3h-0h % vs Delta HS Trop I 3h-1h %',
                  'yeni': 'Delta HS Trop I 1h-0h % vs Delta HS Trop I 3h-1h %', 'pdf_sayfasi': '1',
                  'kanit_cumle': self.kanit, 'dayanak_ifadesi': 'P (A-C)=0.323', 'karar': 'onay'}

    def duzelt(self, *ds):
        belge = {'bicim': N.DUZELTME_BICIMI, 'taban_sha256': N.taban_sha256(self.taban), 'duzeltmeler': list(ds)}
        return N.duzelt(self.taban, belge, self.adaylar, {DOC1: {1: self.sayfa}})

    def test_label_corrected_only_in_copy(self):
        before = copy.deepcopy(self.taban)
        out = self.duzelt(self.d)
        self.assertEqual(self.taban, before)
        self.assertEqual(out['satirlar']['sonuc'][0], {**before['satirlar']['sonuc'][0], 'olcut': self.d['yeni']})

    def test_rejects_stale_value_numeric_column_or_unsupported_label(self):
        cases = [({**self.d, 'eski': 'other'}, 'eski değer'),
                 ({**self.d, 'sutun': 'p', 'eski': '0.323', 'yeni': '0.613'}, 'izinli olmayan'),
                 ({**self.d, 'dayanak_ifadesi': 'P (B-C)=0.613'}, 'doğrulanamadı'),
                 ({**self.d, 'yeni': 'Delta HS Trop I 1h-0h % vs Delta HS Trop I 9h %'}, 'doğrulanamadı'),
                 ({**self.d, 'yeni': 'Delta HS Trop I 3h-1h % vs Delta HS Trop I 3h-1h %'}, 'doğrulanamadı')]
        for d, hata in cases:
            with self.subTest(hata=hata), self.assertRaisesRegex(R.IliskiHatasi, hata):
                self.duzelt(d)
