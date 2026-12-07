"""evaluation.sonuc_baglanti_kalicilik: izlenen alanlar, ihlal / uyarı denetimi, öneklerle kayıt atfı (ikinci kaydın
var olan tamamlamayı genişletmesi dahil), içerik farkı ve izleme; açık / kapalı plan. DB / PDF yok."""
import unittest

from evaluation import sonuc_baglanti_kalicilik as K
from src import sonuc_aktarim as A
from src import sonuc_baglanti as B
from tests import test_aktarim_disi_kapali as T
from tests import test_aktarim_disi_regresyon as R

M = 'MAK-1'
KANIT = 'Ortak kanıt cümlesi.'


def _satir(no, **kw):
    r = {'makale_id': M, 'satir_no': no, 'hastalik_id': None, 'tani_id': None, 'tedavi_id': None,
         'olcut': f'ölçüt {no}', 'deger': None, 'kanit_cumle': KANIT}
    r.update(kw)
    return r


def sahte_plan(kayitlar, mevcut, **_):
    """plan_olustur yerine: kayıt {'hedef': satir_no, 'degerler': {...}} o satırı tamamlar (aynı pk'ye ikinci kayıt
    var olan tamamlamayı genişletir); {'yeni': satir_no, ...} yeni satır ekler."""
    plan = {a: [] for a in ('ekle', 'tamamla', 'mevcut', 'catisma', 'belirsiz', 'reddedilen', 'ayni_hucre')}
    idx = {}
    for k in kayitlar:
        if 'hedef' in k:
            pk = [M, k['hedef']]
            if k['hedef'] in idx:
                idx[k['hedef']].update(k['degerler'])
                plan['mevcut'].append(pk)
            elif k['degerler']:
                idx[k['hedef']] = dict(k['degerler'])
                plan['tamamla'].append({'pk': pk, 'degerler': idx[k['hedef']]})
            else:
                plan['mevcut'].append(pk)
        else:
            plan['ekle'].append(_satir(k['yeni'], **k.get('degerler', {})))
    plan['aktarim_disi'] = []
    return plan


def _kayit(**kw):
    return {'makale_id': M, 'kanit_cumle': KANIT, 'olcut': 'x', **kw}


KARARLAR = {'kabul': [{'makale_id': M, 'satir_no': 4, 'alan': 'tani_id', 'beklenen_mevcut': 26, 'onerilen': None},
                      {'makale_id': M, 'satir_no': 5, 'alan': 'tani_id', 'beklenen_mevcut': None, 'onerilen': 7}],
            'dokunulmayacak': [{'makale_id': M, 'satir_no': 6, 'alan': 'hastalik_id', 'korunan_deger': None,
                                'reddedilen_oneri': 31, 'neden_kodu': 'phase1_oneri_ret'},
                               {'makale_id': M, 'satir_no': 7, 'alan': 'tani_id', 'korunan_deger': 2,
                                'reddedilen_oneri': None, 'neden_kodu': 'ret'}]}
DISI = [{'makale_id': M, 'satir_no': 8, 'alan': 'tedavi_id', 'onerilen_id': 98},
        {'makale_id': M, 'satir_no': 9, 'alan': 'tedavi_id', 'onerilen_id': 37}]
SATIRLAR = [_satir(n) for n in range(4, 9)] + [_satir(9, tedavi_id=37)]


class IzlenenAlanlar(unittest.TestCase):
    def test_turetme_ve_koruma(self):
        z = K.izlenen_alanlar(KARARLAR, DISI, SATIRLAR, kilitli={(M, 4, 'tani_id')})
        self.assertEqual([(x['satir_no'], x['alan'], x['eski'], x['grup'], x['koruma']) for x in z],
                         [(4, 'tani_id', 26, 'kabul_null', ['kilitli']),
                          (6, 'hastalik_id', 31, 'phase1_oneri_ret', ['yok']),
                          (8, 'tedavi_id', 98, 'aktarim_disi_karar', ['aktarim_disi'])])   # 5 dolu, 7 dolu, 9 dolu


class Denetim(unittest.TestCase):
    def setUp(self):
        self.izlenen = K.izlenen_alanlar(KARARLAR, DISI, SATIRLAR)

    def test_temiz(self):
        p = sahte_plan([_kayit(hedef=4, degerler={}), _kayit(yeni=20, degerler={'tani_id': 9})], SATIRLAR)
        ihlal, uyari, bilgi = K.denetle(p, self.izlenen, SATIRLAR)
        self.assertEqual((ihlal, uyari), ([], []))
        self.assertEqual([(x['satir_no'], x['gelen']) for x in bilgi], [(4, 9)])    # farklı dolu değer: bilgi

    def test_ihlal_uyari_ve_atif_ikinci_kayit(self):
        """#4'e tani_id, tamamlamayı açan kayıttan değil sonraki 'ikinci kayıt'tan gelir: atıf onu bulmalı."""
        ks = [_kayit(hedef=1, degerler={'deger': '1'}), _kayit(hedef=4, degerler={'deger': '2'}),
              _kayit(hedef=5, degerler={}), _kayit(hedef=4, degerler={'tani_id': 26}),
              _kayit(yeni=21, degerler={'hastalik_id': 31})]
        kur = lambda x, s: K.plan_kur(x, s, kilitli=set(), kimlikler=None, plan_fn=sahte_plan)
        s = K.senaryo('t', ks, SATIRLAR, self.izlenen, frozenset(), kur=kur)
        d = s['durumlar']['kapali']
        self.assertEqual([(x['satir_no'], x['gelen'], x['kaynak_kayit']['sira']) for x in d['ihlal']], [(4, 26, 3)])
        self.assertEqual([(x['satir_no'], x['yeni_satir_no'], x['kaynak_kayit']['sira']) for x in d['uyari']],
                         [(6, 21, 4)])

    def test_ilk_onek(self):
        self.assertEqual(K.ilk_onek(10, lambda k: k >= 7), 7)
        self.assertEqual(K.ilk_onek(1, lambda k: True), 1)


class PlanFarki(unittest.TestCase):
    def test_yerinde_genisleme_icerikten_gorulur(self):
        a = sahte_plan([_kayit(hedef=4, degerler={'deger': '2'})], SATIRLAR)
        b = sahte_plan([_kayit(hedef=4, degerler={'deger': '2'}), _kayit(hedef=4, degerler={'tani_id': 26})],
                       SATIRLAR)
        f = K.plan_farki(a, b)
        self.assertEqual(f['tamamla'], {(M, 4): {'tani_id': 26}})
        self.assertEqual(f['mevcut'], [(M, 4)])
        self.assertEqual(len(a['tamamla']), len(b['tamamla']))          # uzunluk farkı yok, içerik farkı var

    def test_izleme(self):
        ks = [_kayit(hedef=5, degerler={}, tani_id=26), _kayit(hedef=4, degerler={'deger': '1'}),
              _kayit(hedef=4, degerler={'tani_id': 26})]
        kur = lambda x, s: K.plan_kur(x, s, kilitli=set(), kimlikler=None, plan_fn=sahte_plan)
        z = K.izle(ks, SATIRLAR, (M, 4), kur)
        self.assertEqual([o['eslesen_satirlar'] for o in z['kayitlar']], [[5], [4], [4]])
        self.assertEqual([x['neden'] for x in z['ihlaller']], ['izlenen_satira_baglanti_tamamlamasi'])
        self.assertEqual(z['ihlaller'][0]['sira'], 2)
        temiz = K.izle(ks[:2], SATIRLAR, (M, 4), kur)
        self.assertEqual(temiz['ihlaller'], [])

    def test_izleme_farkli_baglantili_eslesme(self):
        satirlar = [_satir(4, hastalik_id=69), _satir(5, hastalik_id=69, tani_id=26)]
        kur = lambda x, s: K.plan_kur(x, s, kilitli=set(), kimlikler=None, plan_fn=sahte_plan)
        kendi = _kayit(hedef=4, degerler={}, hastalik_id=69)                 # satırın kendi kaydı: ihlal değil
        oteki = _kayit(hedef=5, degerler={}, hastalik_id=69, tani_id=26)     # öteki kol, kendi satırında
        self.assertEqual(K.izle([kendi, oteki], satirlar, (M, 4), kur)['ihlaller'], [])
        yanlis = _kayit(hedef=4, degerler={}, hastalik_id=69, tani_id=26)    # öteki kolun kaydı #4'e eşleşirse
        z = K.izle([yanlis], satirlar, (M, 4), kur)
        self.assertEqual([(x['neden'], x['degerler']) for x in z['ihlaller']],
                         [('farkli_baglantili_kayit_izlenen_satirla_eslesti', {'tani_id': 26})])


class GercekAkis(unittest.TestCase):
    """Gerçek plan_olustur ile (görev 11 fixture'ı): kararlar açık / kapalı, önceki sözlükle ihlal + atıf."""

    def _kur(self, satirlar):
        return lambda ks, rs: K.plan_kur(ks, rs, kilitli=set(), kimlikler=None)

    def test_guncel_temiz_onceki_ihlal(self):
        kararlar = {'kabul': [], 'dokunulmayacak': []}
        disi = [{'makale_id': R.MAKALE, 'satir_no': s, 'alan': 'tedavi_id', 'onerilen_id': v}
                for s, v in ((42, 37), (345, 98), (346, 98))]
        izlenen = K.izlenen_alanlar(kararlar, disi, R.SQL)
        haric = A.aktarim_disi_oku()
        for sozluk, beklenen in ((B.GUNCEL_SOZLUK, []), (B.ONCEKI_SOZLUK, [42, 345, 346])):
            ks, _ = T.plan(R.KAYITLAR, R.SQL, sozluk)        # çözülmüş + süzülmüş kayıtlar
            s = K.senaryo('t', ks, R.SQL, izlenen, haric, kur=self._kur(R.SQL))
            self.assertEqual(sorted(x['satir_no'] for x in s['durumlar']['kapali']['ihlal']), beklenen)
            self.assertEqual(s['durumlar']['acik']['ihlal'], [])
            self.assertEqual(len(s['durumlar']['acik']['aktarim_disi_suzulen']), len(beklenen))
            for x in s['durumlar']['kapali']['ihlal']:
                self.assertEqual(x['kaynak_kayit']['tedavi_id'], x['gelen'])


class CikisKodu(unittest.TestCase):
    def test_yalniz_belirleyici(self):
        temiz = {'ihlal': [], 'uyari': []}
        kirli = {'ihlal': [1], 'uyari': []}
        r = {'senaryolar': [{'belirleyici': False, 'durumlar': {'kapali': kirli}, 'izleme': []},
                            {'belirleyici': True, 'durumlar': {'kapali': temiz}, 'izleme': []}]}
        self.assertEqual(K.cikis_kodu(r), 0)
        r['senaryolar'][1]['durumlar'] = {'kapali': kirli, 'acik': temiz}    # kapalı yalnız bilgi
        self.assertEqual(K.cikis_kodu(r), 0)
        r['senaryolar'][1]['durumlar'] = {'kapali': temiz, 'acik': kirli}
        self.assertEqual(K.cikis_kodu(r), 3)
        r['senaryolar'][1]['durumlar'] = {'kapali': temiz, 'acik': temiz}
        r['senaryolar'][1]['izleme'] = [{'ihlaller': [1]}]
        self.assertEqual(K.cikis_kodu(r), 3)


if __name__ == '__main__':
    unittest.main()
