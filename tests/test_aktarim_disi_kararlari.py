"""data/clinical/sonuc_aktarim_disi.json: 7 Aralık 2026'da eklenen 15 aktarım dışı karar (Sinem onayı) ve korunan 3
eski karar. Kararların tamamlama yolunda süzüldüğü (_haric_uygula) gösterilir. Yeni satır yolunu kararlar korumaz
(satir_no anahtarlı); o yolun regresyonu evaluation.sonuc_baglanti_kalicilik raporundadır. DB / PDF / API yok."""
import json
import unittest

from src import sonuc_aktarim as A

ESKI = {('JCM-2024-13-4600', 42, 'tedavi_id'): 37, ('JCM-2024-13-4600', 345, 'tedavi_id'): 98,
        ('JCM-2024-13-4600', 346, 'tedavi_id'): 98}
YENI = {('JCPSP-2020-30-9', 102, 'hastalik_id'): 5, ('JCPSP-2020-30-9', 114, 'hastalik_id'): 5,
        ('JAMA-2025-333-329', 136, 'tedavi_id'): 16,
        **{('TK-2024-104964', s, 'hastalik_id'): v for s, v in
           ((146, 31), (147, 31), (148, 37), (149, 37), (150, 48), (151, 48), (152, 47), (153, 47), (156, 42),
            (157, 42), (158, 64), (159, 64))}}


class Kararlar(unittest.TestCase):
    def setUp(self):
        with open(A.AKTARIM_DISI, encoding='utf-8') as f:
            self.ham = json.load(f)['kararlar']

    def test_kararlar_tam_ve_gerekceli(self):
        self.assertEqual(A.aktarim_disi_oku(), frozenset({**ESKI, **YENI}))
        onerilen = {(x['makale_id'], int(x['satir_no']), x['alan']): x['onerilen_id'] for x in self.ham}
        self.assertEqual(onerilen, {**ESKI, **YENI})
        for x in self.ham:
            self.assertTrue(x.get('neden') and x.get('tarih'), x)
        for x in self.ham:
            if (x['makale_id'], int(x['satir_no']), x['alan']) in YENI:
                self.assertEqual(x['tarih'], '2026-12-07')

    def test_jama_136_kesin_yanlis_degil(self):
        x = next(x for x in self.ham if x['makale_id'] == 'JAMA-2025-333-329')
        self.assertIn('henüz doğrulanmadı', x['neden'])

    def test_tamamlama_suzulur(self):
        plan = {'tamamla': [{'pk': [m, s], 'degerler': {a: v, 'p': '0.01'}} for (m, s, a), v in YENI.items()]
                + [{'pk': ['TK-2024-104964', 154], 'degerler': {'hastalik_id': 31}}]}
        A._haric_uygula(plan, A.aktarim_disi_oku())
        self.assertEqual(sorted((tuple(x['pk']), x['alan']) for x in plan['aktarim_disi']),
                         sorted(((m, s), a) for m, s, a in YENI))
        kalan = {tuple(t['pk']): t['degerler'] for t in plan['tamamla']}
        self.assertEqual(kalan[('TK-2024-104964', 154)], {'hastalik_id': 31})        # kararsız satır süzülmez
        for (m, s, a) in YENI:
            self.assertEqual(kalan[(m, s)], {'p': '0.01'})                           # yalnız karar alanı düşer


if __name__ == '__main__':
    unittest.main()
