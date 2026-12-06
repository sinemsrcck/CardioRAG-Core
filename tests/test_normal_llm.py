import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src import normal_llm as nl
from src import normal_sozluk as ns
from src.rag_klinik_cikarim import Cache
from tests.test_normal_sozluk import aday, aday_dosyasi


class SahteIstemci:
    """chat.completions.create uyumlu; yanit(payload) -> tek bulgu dict'i."""

    def __init__(self, yanit):
        self.yanit = yanit
        self.cagrilar = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, model, response_format, messages):
        payload = json.loads(messages[1]['content'])
        self.cagrilar.append(payload)
        icerik = json.dumps({'findings': [self.yanit(payload)]})
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=icerik))])


class Fabrika:
    def __init__(self, yanit):
        self.istemciler = []
        self.yanit = yanit

    def __call__(self):
        i = SahteIstemci(self.yanit)
        self.istemciler.append(i)
        return i

    @property
    def cagri(self):
        return sum(len(i.cagrilar) for i in self.istemciler)


def terim_yaniti(payload):
    return {'karar': 'terim', 'terim': payload['metin'].split(' was')[0], 'gerekce': 'single entity'}


ADAYLAR = [aday('**Catheter ablation** was performed', 'Catheter ablation was performed in all.', tur='tedavi'),
           aday('Echocardiography', 'Echocardiography was done.', tur='tani', parcalar=['Transthoracic echocardiography.']),
           aday('hypertension', 'hypertension', tur='hastalik')]


class Gecici(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def json(self, ad):
        return json.loads((self.d / ad).read_text(encoding='utf-8'))


class TerimTest(Gecici):
    def girdi(self):
        p = self.d / 'adaylar.json'
        p.write_text(json.dumps(aday_dosyasi(ADAYLAR)), encoding='utf-8')
        self.assertEqual(nl.main(['terim-girdi', '--adaylar', str(p), '--cikti', str(self.d / 'g.json')], log=lambda *_: None), 0)
        return self.json('g.json')

    def test_girdi_oge_sayisi_ve_alanlar(self):
        g = self.girdi()
        self.assertEqual(g['bicim'], 'normal-terim-girdi-v1')
        self.assertEqual(g['istem'], nl.TERIM_ISTEMI)
        self.assertEqual(g['istem_surumu'], nl.istem_surumu(nl.TERIM_ISTEMI))
        self.assertEqual(len(g['istem_surumu']), 12)
        self.assertEqual(g['sayilar'], {'oge': 2, 'tani': 1, 'tedavi': 1})
        ogeler = {o['tur']: o for o in g['ogeler']}
        self.assertEqual(set(ogeler['tani']), {'satir_hash', 'tur', 'metin', 'kanit'})
        self.assertEqual(ogeler['tedavi']['metin'], 'Catheter ablation was performed')
        self.assertEqual(ogeler['tani']['kanit'], ['Echocardiography was done.', 'Transthoracic echocardiography.'])

    def test_birebir_olmayan_terim_incelemede(self):
        o = {'satir_hash': 'h', 'tur': 'tedavi', 'metin': 'Catheter ablation was performed',
             'kanit': ['We did catheter ablation.']}
        bul = lambda t: [{'karar': 'terim', 'terim': t, 'gerekce': 'x'}]
        self.assertEqual(nl.terim_denetle(o, bul('catheter ablation'))['neden'], 'metinde_birebir_yok')
        self.assertEqual(nl.terim_denetle(o, bul('Catheter ablation'))['durum'], 'kabul')
        o2 = dict(o, kanit=['Ablation was done.'])
        s = nl.terim_denetle(o2, bul('Catheter ablation'))
        self.assertEqual((s['durum'], s['neden']), ('inceleme', 'kanitta_yok'))
        self.assertEqual(nl.terim_denetle(o, [{'karar': 'evet'}])['neden'], 'gecersiz_karar')
        self.assertEqual(nl.terim_denetle(o, [{}, {}])['neden'], 'gecersiz_yanit')

    def test_belirsiz_ve_yok_kabul_terimsiz(self):
        o = {'satir_hash': 'h', 'tur': 'tedavi', 'metin': 'AADs or catheter ablation', 'kanit': ['AADs or catheter ablation']}
        for karar in ('belirsiz', 'yok'):
            s = nl.terim_denetle(o, [{'karar': karar, 'terim': 'AADs', 'gerekce': 'two'}])
            self.assertEqual((s['durum'], s['karar'], s['terim'], s['neden']), ('kabul', karar, None, None))

    def test_api_onayi_yokken_cagri_yok(self):
        g = self.girdi()
        f = Fabrika(terim_yaniti)
        sonuc, rapor = nl.terim_calistir(g, 'm', Cache(self.d / 'c.jsonl'), istemci_fabrikasi=f)
        self.assertIsNone(sonuc)
        self.assertEqual((rapor['durum'], rapor['cagri_gerekli'], rapor['cagri_yapilan']), ('api_onayi_yok', 2, 0))
        self.assertEqual(f.istemciler, [])
        kod = nl.main(['terim-calistir', '--girdi', str(self.d / 'g.json'), '--cikti', str(self.d / 't.json'),
                       '--model', 'm'], istemci_fabrikasi=f, log=lambda *_: None)
        self.assertEqual(kod, 0)
        self.assertFalse((self.d / 't.json').exists())
        self.assertEqual(f.istemciler, [])

    def test_max_calls_asiminda_cagri_yok(self):
        g = self.girdi()
        f = Fabrika(terim_yaniti)
        sonuc, rapor = nl.terim_calistir(g, 'm', Cache(self.d / 'c.jsonl'), api_onay=True, max_calls=1, istemci_fabrikasi=f)
        self.assertIsNone(sonuc)
        self.assertEqual(rapor['durum'], 'max_calls_asildi')
        self.assertEqual(f.istemciler, [])
        self.assertFalse((self.d / 'c.jsonl').exists())

    def test_onbellek_ikinci_kosuda_cagriyi_onler(self):
        g = self.girdi()
        f1 = Fabrika(terim_yaniti)
        s1, r1 = nl.terim_calistir(g, 'm', Cache(self.d / 'c.jsonl'), api_onay=True, max_calls=2, istemci_fabrikasi=f1)
        self.assertEqual((f1.cagri, r1['cagri_yapilan']), (2, 2))
        self.assertEqual({s['terim'] for s in s1['sonuclar']}, {'Catheter ablation', 'Echocardiography'})
        self.assertEqual({s['durum'] for s in s1['sonuclar']}, {'kabul'})
        self.assertEqual(f1.istemciler[0].cagrilar[0].keys(), {'tur', 'metin', 'kanit'})
        f2 = Fabrika(terim_yaniti)
        s2, r2 = nl.terim_calistir(g, 'm', Cache(self.d / 'c.jsonl'), api_onay=False, max_calls=0, istemci_fabrikasi=f2)
        self.assertEqual((f2.istemciler, r2['onbellekte'], r2['cagri_gerekli']), ([], 2, 0))
        self.assertEqual(s1, s2)
        self.assertEqual((s2['bicim'], s2['model'], s2['istem_surumu']), ('normal-terim-v1', 'm', nl.istem_surumu(nl.TERIM_ISTEMI)))


class CeviriTest(Gecici):
    SOZLUK = {'arayuz_surumu': 'normal-sozluk-v1',
              'hastalik': [{'hastalik_id': 1, 'ad_tr': None, 'ad_en': 'Atrial fibrillation', 'icd10': None,
                            'kaynak_adaylar': [], 'yuzey_bicimleri': ['AF', 'atrial fibrillation']},
                           {'hastalik_id': 2, 'ad_tr': 'Hipertansiyon', 'ad_en': 'Hypertension', 'icd10': None,
                            'kaynak_adaylar': [], 'yuzey_bicimleri': ['hypertension']},
                           {'hastalik_id': 3, 'ad_tr': None, 'ad_en': 'Heart failure', 'icd10': None,
                            'kaynak_adaylar': [], 'yuzey_bicimleri': ['heart failure']}],
              'semptom': [{'semptom_id': 1, 'ad_tr': None, 'ad_en': 'Dyspnea', 'kaynak_adaylar': [],
                           'yuzey_bicimleri': ['dyspnea']}], 'tani': [], 'tedavi': []}

    def test_ceviri_girdisi_yalniz_ad_tr_bos(self):
        g = nl.ceviri_girdisi(self.SOZLUK)
        self.assertEqual(g['bicim'], 'normal-ceviri-girdi-v1')
        self.assertEqual([(o['tur'], o['id'], o['ad_en']) for o in g['ogeler']],
                         [('hastalik', 1, 'Atrial fibrillation'), ('hastalik', 3, 'Heart failure'), ('semptom', 1, 'Dyspnea')])
        self.assertEqual(set(g['ogeler'][0]), {'tur', 'id', 'ad_en', 'yuzey_bicimleri'})

    TKD_YASAK = ['ST-segment', 'aortik', 'atrial', 'infarktüs', 'inflamasyon', 'miyokard', 'pediatrik', 'rehber',
                 'transmural', 'yetmezliği']

    def test_tkd_ortak_semadaki_10_kural(self):
        self.assertEqual(nl.tkd_yasaklari(), self.TKD_YASAK)
        kurallar = nl.tkd_kurallari_oku()
        self.assertEqual(len(kurallar), 20)
        self.assertEqual(sum(1 for k in kurallar if nl.tkd_kural_ayristir(k)), 10)
        self.assertEqual(nl.tkd_kural_ayristir('kalp yetersizliği (yetmezliği değil)'), ('kalp yetersizliği', 'yetmezliği'))
        self.assertIsNone(nl.tkd_kural_ayristir('kalp pili (ekli pacemaker)'))

    def test_tkd_denetle_10_kuralin_hepsi(self):
        adlar = {'ST-segment': 'ST segment yükselmeli MI', 'aortik': 'Aortik darlık', 'atrial': 'Atrial fibrilasyon',
                 'infarktüs': 'Miyokard infarktüsü', 'inflamasyon': 'Sistemik İNFLAMASYON', 'miyokard': 'Miyokard hasarı',
                 'pediatrik': 'Pediatrik hasta', 'rehber': 'Tedavi rehberi', 'transmural': 'Transmural iskemi',
                 'yetmezliği': 'Kalp yetmezliği'}
        for y, ad in adlar.items():
            with self.subTest(yasak=y):
                self.assertIn(y, [b['yasak'] for b in nl.tkd_denetle(ad, self.TKD_YASAK)])

    def test_tkd_denetle_siniflar(self):
        d = nl.tkd_denetle
        self.assertEqual(d('ST segment yükselmesiz MI', ['ST-segment']),
                         [{'yasak': 'ST-segment', 'eslesme': 'kelime', 'tire_bosluk': True}])
        self.assertEqual(d('Miyokardit', ['miyokard']), [{'yasak': 'miyokard', 'eslesme': 'alt_dizge', 'tire_bosluk': False}])
        self.assertEqual(d('Kalp YETMEZLİĞİ', ['yetmezliği']),
                         [{'yasak': 'yetmezliği', 'eslesme': 'kelime', 'tire_bosluk': False}])
        self.assertEqual(d('Atriyal fibrilasyon', ['atrial']), [])
        self.assertEqual(d('a.b (c)', ['.', '(c)']), [{'yasak': '.', 'eslesme': 'alt_dizge', 'tire_bosluk': False},
                                                      {'yasak': '(c)', 'eslesme': 'kelime', 'tire_bosluk': False}])
        self.assertEqual((d(None, ['x']), d('  ', ['x'])), ([], []))

    def test_tkd_yalniz_rapor_engellemez(self):
        yasaklar = nl.tkd_yasaklari()
        ogeler = nl.ceviri_girdisi(self.SOZLUK)['ogeler']
        s = nl.ceviri_denetle(ogeler, [[{'ad_tr': 'Atrial fibrilasyon'}], [{'ad_tr': 'Kalp YETMEZLİĞİ'}],
                                       [{'ad_tr': 'Nefes darlığı'}]], yasaklar)
        self.assertEqual([(x['durum'], x['neden'], x['ad_tr']) for x in s],
                         [('kabul', None, 'Atrial fibrilasyon'), ('kabul', None, 'Kalp YETMEZLİĞİ'),
                          ('kabul', None, 'Nefes darlığı')])
        self.assertEqual([[b['yasak'] for b in x['tkd']] for x in s], [['atrial'], ['yetmezliği'], []])
        s = nl.ceviri_denetle(ogeler[:2], [[{'ad_tr': ' '}], [{'ad_tr': 'x' * 501}]], yasaklar)
        self.assertEqual([(x['neden'], x['tkd']) for x in s], [('ad_tr_bos', []), ('ad_tr_uzun', [])])
        s = nl.ceviri_denetle(ogeler[:1], [None], yasaklar)
        self.assertEqual((s[0]['neden'], s[0]['tkd']), ('gecersiz_yanit', []))

    def test_tkd_uyarisi_yukleme_raporunda(self):
        g = nl.ceviri_girdisi(self.SOZLUK)
        ceviri = {'Atrial fibrillation': 'Atrial fibrilasyon', 'Heart failure': 'Kalp yetersizliği', 'Dyspnea': 'Nefes darlığı'}
        sonuc, _ = nl.ceviri_calistir(g, 'm', Cache(None), api_onay=True,
                                      istemci_fabrikasi=Fabrika(lambda p: {'ad_tr': ceviri[p['ad_en']]}))
        self.assertEqual((sonuc['sayilar']['kabul'], sonuc['sayilar']['tkd_uyari']), (3, 1))
        kayit = ns.bos_kayit()
        kayit['hastalik']['varliklar'] = [
            {'id': 1, 'anahtar': 'atrial fibrillation', 'ad_en': 'Atrial fibrillation', 'ad_tr': None, 'icd10': None, 'tur': None}]
        k, rapor = nl.ceviri_yukle(sonuc, kayit)
        self.assertEqual(k['hastalik']['varliklar'][0]['ad_tr'], 'Atrial fibrilasyon')     # engellenmez, değiştirilmez
        self.assertEqual([(x['id'], x['ad_tr'], [b['yasak'] for b in x['tkd']]) for x in rapor['tkd_uyari']],
                         [(1, 'Atrial fibrilasyon', ['atrial'])])
        for x in sonuc['sonuclar']:                                  # eski normal-ceviri-v1 dosyası: 'tkd' alanı yok
            x.pop('tkd')
        _, rapor = nl.ceviri_yukle(sonuc, ns.bos_kayit())
        self.assertNotIn('tkd_uyari', rapor)

    def test_ad_tr_cakismasi(self):
        ogeler = nl.ceviri_girdisi(self.SOZLUK)['ogeler']
        s = nl.ceviri_denetle(ogeler, [[{'ad_tr': 'Kalp hastalığı'}], [{'ad_tr': 'kalp hastalığı'}],
                                       [{'ad_tr': 'Kalp hastalığı'}]], [])
        self.assertEqual([(x['durum'], x['neden']) for x in s],
                         [('inceleme', 'ad_tr_cakismasi'), ('inceleme', 'ad_tr_cakismasi'), ('kabul', None)])

    def test_ceviri_calistir_ve_yukle_dolu_ad_tr_ezilmez(self):
        g = nl.ceviri_girdisi(self.SOZLUK)
        ceviri = {'Atrial fibrillation': 'Atriyal fibrilasyon', 'Heart failure': 'Kalp yetersizliği', 'Dyspnea': 'Nefes darlığı'}
        f = Fabrika(lambda p: {'ad_tr': ceviri[p['ad_en']]})
        sonuc, rapor = nl.ceviri_calistir(g, 'm', Cache(None), api_onay=True, istemci_fabrikasi=f)
        self.assertEqual(f.cagri, 3)
        self.assertEqual({s['durum'] for s in sonuc['sonuclar']}, {'kabul'})
        self.assertEqual(sonuc['bicim'], 'normal-ceviri-v1')
        (self.d / 's.json').write_text(json.dumps(sonuc, ensure_ascii=False), encoding='utf-8')

        kayit = ns.bos_kayit()
        kayit['hastalik']['varliklar'] = [
            {'id': 1, 'anahtar': 'atrial fibrillation', 'ad_en': 'Atrial fibrillation', 'ad_tr': None, 'icd10': None, 'tur': None},
            {'id': 3, 'anahtar': 'heart failure', 'ad_en': 'Heart failure', 'ad_tr': 'Kalp yetersizliği (elle)',
             'icd10': None, 'tur': None}]
        kayit['semptom']['varliklar'] = [
            {'id': 1, 'anahtar': 'dyspnea', 'ad_en': 'Dyspnea', 'ad_tr': 'Nefes darlığı', 'icd10': None, 'tur': None}]
        kp = self.d / 'kayit.json'
        kp.write_text(json.dumps(kayit, ensure_ascii=False), encoding='utf-8')
        loglar = []
        args = ['ceviri-yukle', '--sonuclar', str(self.d / 's.json'), '--kayit', str(kp)]
        self.assertEqual(nl.main(args, log=loglar.append), 0)
        self.assertEqual(json.loads(kp.read_text(encoding='utf-8')), kayit)          # bayraksız yazılmaz
        self.assertEqual(nl.main(args + ['--kayit-guncelle'], log=loglar.append), 0)
        k = ns.kayit_oku(kp)
        self.assertEqual([e['ad_tr'] for e in k['hastalik']['varliklar']], ['Atriyal fibrilasyon', 'Kalp yetersizliği (elle)'])
        self.assertEqual(k['semptom']['varliklar'][0]['ad_tr'], 'Nefes darlığı')
        _, rapor = nl.ceviri_yukle(sonuc, ns.kayit_oku(kp))
        self.assertEqual({a: len(v) for a, v in rapor.items()}, {'ayni': 2, 'korundu': 1})
        self.assertTrue(any('korundu' in m for m in loglar))


if __name__ == '__main__':
    unittest.main()
