"""İlişki çıkarım kayıtlarını (iliski_cikarim kayitlar.json) sözlük kayıt defterindeki varlık ID'lerine bağlar.

  python -m src.iliski_normalize --girdi data/iliski_cikarim [--sozluk <json>] [--kayit <kayit_defteri>]

Eşleşme (tür kısıtlı: tani -> tani, tedavi -> tedavi, semptom -> semptom, hastalik_en -> hastalik), sırayla:
  1) anahtar(varlik_en) birebir; 2) "Uzun ad (ABBR)": uzun ad ve kısaltma ayrı ayrı;
  3) yalnız kısaltma: tek varlığa çıkıyorsa kabul, birden çoksa 'belirsiz'. Bulanık eşleme YOK.
Eşleşmeyen kayıt için elle sözlük kararı (--kararlar, iliski-sozluk-karar-v1) varsa uygulanır: yuzey_bicimi /
yeni_varlik -> varlik_id ('karar_yuzey' / 'karar_yeni'), reddet -> reddedilenler.json. Kararı olmayan -> öneri listesi.
makale_idler'i olan karar yalnız o makalelerin kayıtlarına uygulanır.
Kendiliğinden ID üretmez. Kayıt defteri yalnız --kayit-guncelle ile (karar dosyasının yeni_varliklar'ı) yazılır;
--sozluk-cikti: --sozluk kopyası + yeni varlıklar + karar yüzey bicimleri (sozluk_yuzey_bicimi: false olan karar hariç)
+ ek_yuzey_bicimleri (kanıtta birebir geçmeli) (normal_sema.sozluk_dogrula denetimli).
Veritabanı yok.
"""
import copy
import hashlib
import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from src.normal_iliski import ABBR
from src.normal_sozluk import anahtar, hedef_anahtar, kayit_oku

VARSAYILAN_KAYIT = Path('data/clinical/normal_sozluk_kayit.json')
VARSAYILAN_KARARLAR = Path('data/clinical/iliski_sozluk_kararlar.json')
KARAR_BICIMI = 'iliski-sozluk-karar-v1'
GIRDI_KOK = Path('data/iliski_cikarim')
CIKTI_ALT = 'normalize'
KATEGORI_TABLO = {'tani': 'tani', 'tedavi': 'tedavi', 'semptom': 'semptom'}
HASTALIK_TABLO = 'hastalik'
TABLOLAR = tuple(KATEGORI_TABLO.values()) + (HASTALIK_TABLO,)
ORNEK_KANIT = 3

_PARANTEZ = re.compile(r'^(?P<uzun>.*\S)\s*\((?P<kisa>[^()]+)\)\s*$')


def uzun_ve_kisaltma(ad):
    """'Uzun ad (ABBR)' -> ('Uzun ad', 'ABBR'); kalıp değilse ya da parantez içi kısaltma değilse None."""
    m = _PARANTEZ.match(ad or '')
    if not m or not ABBR.match(m.group('kisa').strip()):
        return None
    return m.group('uzun').strip(), m.group('kisa').strip()


class Indeks:
    """Tek tablo için anahtar -> {id} ve kısaltma anahtarı -> {id}. birlestir hedef_anahtar ile çözülür."""

    def __init__(self, tablo_kaydi, sozluk_varliklari=(), tablo=None):
        tablo_kaydi = tablo_kaydi or {}
        self.uyumsuz = []
        self.yuzey_bicimi_sayisi = 0
        birlestir = tablo_kaydi.get('birlestir') or {}
        varliklar = tablo_kaydi.get('varliklar') or []
        anahtar_id = {}
        for v in varliklar:
            k = v.get('anahtar') or anahtar(v.get('ad_en'))
            if k and v.get('id') is not None:
                anahtar_id.setdefault(k, v['id'])

        def son_id(k, varsayilan=None):
            hedef = hedef_anahtar(k, birlestir)
            return anahtar_id.get(hedef, varsayilan)

        self.ad = defaultdict(set)
        self.kisa = defaultdict(set)
        for v in varliklar:
            k = v.get('anahtar') or anahtar(v.get('ad_en'))
            vid = son_id(k, v.get('id')) if k else v.get('id')
            if vid is None:
                continue
            for ad in (v.get('ad_en'), v.get('ad_tr')):
                self._ekle(ad, vid)
            if v.get('anahtar'):
                self.ad[v['anahtar']].add(vid)
        # Yalnız birlestir'de geçen kaynak anahtarlar (varlık listesinde olmasa da) hedefe gider.
        for kaynak in birlestir:
            vid = son_id(kaynak)
            if vid is not None:
                self.ad[kaynak].add(vid)
        # Sözlük yüzey bicimleri: "<tablo>_id" kayıt defterindeki id ile ve ad_en birebir aynı olmalı;
        # değilse yüzey bicimleri alınmaz, varlık 'uyumsuz' listesine yazılır.
        kayit_varlik = {v.get('id'): v for v in varliklar if v.get('id') is not None}
        kimlik_alani = f'{tablo}_id'
        for sv in sozluk_varliklari:
            sid = sv.get(kimlik_alani)
            kv = kayit_varlik.get(sid)
            if kv is None or (kv.get('ad_en') or '').strip() != (sv.get('ad_en') or '').strip():
                self.uyumsuz.append({'tablo': tablo, 'kimlik': sid, 'ad_en': sv.get('ad_en'),
                                     'neden': 'kimlik_yok' if kv is None else 'ad_en_farkli',
                                     'kayit_ad_en': kv.get('ad_en') if kv else None})
                continue
            k = kv.get('anahtar') or anahtar(kv.get('ad_en'))
            vid = son_id(k, sid) if k else sid
            for yb in sv.get('yuzey_bicimleri') or []:
                if isinstance(yb, str) and yb.strip():
                    self._ekle(yb, vid)
                    self.yuzey_bicimi_sayisi += 1

    def _ekle(self, ad, vid):
        if not isinstance(ad, str) or not ad.strip():
            return
        self.ad[anahtar(ad)].add(vid)
        uk = uzun_ve_kisaltma(ad)
        if uk:
            self.ad[anahtar(uk[0])].add(vid)
            self.kisa[anahtar(uk[1])].add(vid)
        elif ABBR.match(ad.strip()):
            self.kisa[anahtar(ad)].add(vid)


def eslestir(ad, ix):
    """(id | None, eslesme_yolu)."""
    if not isinstance(ad, str) or not ad.strip() or ix is None:
        return None, 'yok'
    ad = ad.strip()
    adaylar = ix.ad.get(anahtar(ad), set())
    if len(adaylar) == 1:
        return next(iter(adaylar)), 'birebir'
    if len(adaylar) > 1:
        return None, 'belirsiz'
    uk = uzun_ve_kisaltma(ad)
    if uk:
        uzun, kisa = uk
        for aday in (ix.ad.get(anahtar(uzun), set()), ix.ad.get(anahtar(kisa), set()) | ix.kisa.get(anahtar(kisa), set())):
            if len(aday) == 1:
                return next(iter(aday)), 'uzun_ad'
            if len(aday) > 1:
                return None, 'belirsiz'
    if ABBR.match(ad):
        aday = ix.kisa.get(anahtar(ad), set())
        if len(aday) == 1:
            return next(iter(aday)), 'kisaltma'
        if len(aday) > 1:
            return None, 'belirsiz'
    return None, 'yok'


def sozluk_dogrula(sozluk):
    """normal-sozluk-v1: {"arayuz_surumu", "hastalik": [...], "semptom": [...], "tani": [...], "tedavi": [...]}.
    Beklenen tablo listesi yoksa ValueError (sessizce atlanmaz)."""
    if not isinstance(sozluk, dict):
        raise ValueError('sözlük JSON nesnesi değil')
    eksik = [t for t in TABLOLAR if not isinstance(sozluk.get(t), list)]
    if eksik:
        raise ValueError(f'sözlükte beklenen tablo listesi yok: {", ".join(eksik)}')
    return sozluk


def indeksler_kur(kayit, sozluk=None):
    if sozluk is not None:
        sozluk_dogrula(sozluk)
    return {t: Indeks(kayit.get(t), [v for v in (sozluk or {}).get(t) or [] if isinstance(v, dict)], t)
            for t in TABLOLAR}


def kayit_kimligi(k):
    parcalar = [k.get('makale_id'), k.get('sayfa'), k.get('kategori'), k.get('varlik_en'), k.get('kanit_cumle')]
    return hashlib.sha256('|'.join('' if x is None else str(x) for x in parcalar).encode('utf-8')).hexdigest()


def normalize_et(kayitlar, indeksler):
    out = []
    for k in kayitlar:
        k = {**k, 'kayit_kimligi': kayit_kimligi(k)}
        tablo = KATEGORI_TABLO.get(k.get('kategori'))
        vid, yol = eslestir(k.get('varlik_en'), indeksler.get(tablo)) if tablo else (None, 'yok')
        hid, _ = eslestir(k.get('hastalik_en'), indeksler.get(HASTALIK_TABLO))
        out.append({**k, 'varlik_id': vid, 'hastalik_id': hid, 'eslesme_yolu': yol})
    return out


def yeni_varlik_onerileri(normalize):
    gruplar = {}
    for k in normalize:
        if k['eslesme_yolu'] != 'yok':
            continue
        anah = anahtar(k.get('varlik_en'))
        g = gruplar.setdefault((k.get('kategori'), anah), {'adlar': Counter(), 'makale': set(), 'kanit': [],
                                                             'sayi': 0})
        g['sayi'] += 1
        g['adlar'][k.get('varlik_en')] += 1
        if k.get('makale_id') is not None:
            g['makale'].add(k['makale_id'])
        if k.get('kanit_cumle') and k['kanit_cumle'] not in g['kanit'] and len(g['kanit']) < ORNEK_KANIT:
            g['kanit'].append(k['kanit_cumle'])
    return [{'tur': tur, 'anahtar': anah,
             'onerilen_ad_en': sorted(g['adlar'].items(), key=lambda x: (-x[1], str(x[0])))[0][0],
             'kayit_sayisi': g['sayi'], 'makale_idler': sorted(g['makale'], key=str), 'ornek_kanitlar': g['kanit']}
            for (tur, anah), g in sorted(gruplar.items(), key=lambda x: (str(x[0][0]), x[0][1]))]


def kayitlari_oku(girdi):
    kok = Path(girdi)
    out = []
    for f in sorted(kok.rglob('kayitlar.json')):
        if CIKTI_ALT in f.relative_to(kok).parts:
            continue
        data = json.loads(f.read_text(encoding='utf-8'))
        out.extend(d for d in data if isinstance(d, dict))
    return out


def ozet(normalize, indeksler=None):
    tur = defaultdict(Counter)
    for k in normalize:
        tur[k.get('kategori')][k['eslesme_yolu']] += 1
    ix = list((indeksler or {}).values())
    return {'kayit': len(normalize), 'eslesme_yolu': dict(Counter(k['eslesme_yolu'] for k in normalize)),
            'tur': {t: dict(c) for t, c in sorted(tur.items(), key=lambda x: str(x[0]))},
            'hastalik_id_dolu': sum(k['hastalik_id'] is not None for k in normalize),
            'yuzey_bicimi_sayisi': sum(i.yuzey_bicimi_sayisi for i in ix),
            'sozluk_uyumsuz': [u for i in ix for u in i.uyumsuz]}


# ---------------------------------------------------------------------------
# Elle sözlük kararları
# ---------------------------------------------------------------------------

def kararlar_oku(yol):
    """{'kararlar': {(tur, anahtar): karar}, 'yeni_varliklar': [...], 'ek_yuzey_bicimleri': [...]};
    yol None / dosya yok -> boş. İsteğe bağlı alanlar: kararda makale_idler (karar yalnız bu makalelerde uygulanır),
    sozluk_yuzey_bicimi: false (karar uygulanır, biçim sözlük çıktısına yazılmaz); üstte ek_yuzey_bicimleri."""
    bos = {'kararlar': {}, 'yeni_varliklar': [], 'ek_yuzey_bicimleri': []}
    if not yol or not Path(yol).exists():
        return bos
    data = json.loads(Path(yol).read_text(encoding='utf-8'))
    if data.get('bicim') != KARAR_BICIMI:
        raise ValueError(f"karar biçimi {data.get('bicim')!r}, beklenen {KARAR_BICIMI!r}")
    kararlar = {}
    for kr in data.get('kararlar') or []:
        anah = (kr.get('tur'), kr.get('anahtar') or anahtar(kr.get('yuzey_bicimi')))
        if anah in kararlar and kararlar[anah] != kr:
            raise ValueError(f'aynı (tur, anahtar) için iki farklı karar: {anah}')
        kararlar[anah] = kr
    ek = list(data.get('ek_yuzey_bicimleri') or [])
    for e in ek:
        if e.get('tur') not in ('tani', 'tedavi', 'semptom', 'hastalik') or not isinstance(e.get('varlik_id'), int) \
                or not isinstance(e.get('yuzey_bicimi'), str) or not e['yuzey_bicimi'].strip():
            raise ValueError(f'geçersiz ek yüzey biçimi: {e}')
    return {'kararlar': kararlar, 'yeni_varliklar': list(data.get('yeni_varliklar') or []), 'ek_yuzey_bicimleri': ek}


def kararlari_uygula(normalize, kararlar):
    """Yalnız eşleşmeyen ('yok') kayıtlara; makale_idler'i olan karar yalnız o makalelerin kayıtlarına.
    Dönüş: (kalan kayıtlar, reddedilenler)."""
    yeni_id = {(v.get('tur'), anahtar(v.get('ad_en'))): v.get('id') for v in kararlar['yeni_varliklar']}
    kalan, red = [], []
    for k in normalize:
        kr = kararlar['kararlar'].get((k.get('kategori'), anahtar(k.get('varlik_en')))) \
            if k['eslesme_yolu'] == 'yok' else None
        if kr is not None and kr.get('makale_idler') is not None and k.get('makale_id') not in kr['makale_idler']:
            kr = None
        if kr is None:
            kalan.append(k)
            continue
        if kr.get('karar') == 'reddet':
            red.append({'neden': 'karar_reddet', 'karar_nedeni': kr.get('neden'), 'kayit': k})
            continue
        if kr.get('karar') not in ('yuzey_bicimi', 'yeni_varlik'):
            red.append({'neden': 'karar_gecersiz', 'karar': kr.get('karar'), 'kayit': k})
            continue
        vid = kr.get('varlik_id')
        if vid is None and kr['karar'] == 'yeni_varlik':
            vid = yeni_id.get((kr.get('tur'), kr.get('anahtar')))
        if vid is None:
            red.append({'neden': 'karar_varlik_id_yok', 'kayit': k})
            continue
        kalan.append({**k, 'varlik_id': vid,
                      'eslesme_yolu': 'karar_yuzey' if kr['karar'] == 'yuzey_bicimi' else 'karar_yeni'})
    return kalan, red


def kayit_guncellenmis(ham_kayit, yeni_varliklar):
    """Kayıt defterinin (ham JSON) yeni varlıklar eklenmiş kopyası. id son_id+1'den sırayla değilse ya da anahtar
    tabloda başka varlıkta varsa ValueError (girdi değişmez)."""
    yeni = copy.deepcopy(ham_kayit)
    for v in yeni_varliklar:
        tablo = KATEGORI_TABLO.get(v.get('tur')) or (v.get('tur') if v.get('tur') == HASTALIK_TABLO else None)
        if tablo is None or not isinstance(yeni.get(tablo), dict):
            raise ValueError(f"yeni varlık için kayıt defterinde tablo yok: {v.get('tur')!r} ({v.get('ad_en')!r})")
        t = yeni[tablo]
        beklenen = int(t.get('son_id') or 0) + 1
        if v.get('id') != beklenen:
            raise ValueError(f"{tablo}: id {v.get('id')!r} sıra dışı, beklenen {beklenen} ({v.get('ad_en')!r})")
        anah = anahtar(v.get('ad_en'))
        if any((x.get('anahtar') or anahtar(x.get('ad_en'))) == anah for x in t.get('varliklar') or []):
            raise ValueError(f"{tablo}: anahtar {anah!r} başka varlıkta var ({v.get('ad_en')!r})")
        t.setdefault('varliklar', []).append({'id': v['id'], 'anahtar': anah, 'ad_en': v.get('ad_en'),
                                              'ad_tr': v.get('ad_tr'), 'icd10': None, 'tur': v.get('tur_degeri')})
        t['son_id'] = v['id']
    return yeni


def sozluk_ciktisi(sozluk, normalize, yeni_varliklar, kararlar=None):
    """--sozluk kopyası + yeni varlıklar + karar_yuzey bicimleri (yalnız kanıtta birebir geçenler, tekrarsız)
    + kararlar['ek_yuzey_bicimleri'] (o varlığa bağlı en az bir kaydın kanıtında birebir geçmeli; yoksa ValueError).
    sozluk_yuzey_bicimi: false olan kararla eşleşen kaydın biçimi sözlüğe yazılmaz.
    Yeni varlığın biçimleri eşleşme yolundan bağımsız, o (tur, id)'ye bağlı bütün kayıtlardan alınır: kayıt defteri
    --kayit-guncelle ile güncellendikten sonra aynı kayıtlar karar_yeni yerine birebir / uzun_ad ile eşleşir.
    Dönüş: (sözlük, istatistik)."""
    out = copy.deepcopy(sozluk)
    ist = Counter()
    bicimler = defaultdict(list)        # (tur, id) -> [kayıt]; karar_yuzey / karar_yeni
    tum = defaultdict(list)             # (tur, id) -> [kayıt]; bütün eşleşme yolları
    yazilmaz = {a for a, kr in ((kararlar or {}).get('kararlar') or {}).items()
                if kr.get('sozluk_yuzey_bicimi') is False}
    for k in normalize:
        if k.get('varlik_id') is not None:
            tum[(k['kategori'], k['varlik_id'])].append(k)
        if k['eslesme_yolu'] in ('karar_yuzey', 'karar_yeni') \
                and (k['kategori'], anahtar(k.get('varlik_en'))) not in yazilmaz:
            bicimler[(k['kategori'], k['varlik_id'])].append(k)

    def kanitta(k):
        return isinstance(k.get('varlik_en'), str) and k['varlik_en'] in (k.get('kanit_cumle') or '')

    def ekle_yeni(varlik, kayitlar):
        """Yeni varlık: kanıtta birebir geçen bütün biçimler; yalnız birebir aynı metin tekrarı atılır."""
        for k in kayitlar:
            if kanitta(k) and k['varlik_en'] not in varlik['yuzey_bicimleri']:
                varlik['yuzey_bicimleri'].append(k['varlik_en'])
                ist['yeni_yuzey_bicimi'] += 1
        if not varlik['yuzey_bicimleri']:
            raise ValueError(f"yeni varlık {varlik.get('ad_en')!r}: kanıtta birebir geçen yüzey biçimi yok")

    def ekle(varlik, kayitlar):
        mevcut = {anahtar(y) for y in varlik.get('yuzey_bicimleri') or []} | {anahtar(varlik.get('ad_en'))}
        for k in kayitlar:
            if kanitta(k) and anahtar(k['varlik_en']) not in mevcut:
                varlik.setdefault('yuzey_bicimleri', []).append(k['varlik_en'])
                mevcut.add(anahtar(k['varlik_en']))
                ist['yeni_yuzey_bicimi'] += 1

    for v in yeni_varliklar:
        tur, idcol = v.get('tur'), f"{v.get('tur')}_id"
        liste = out.setdefault(tur, [])
        if any(x.get(idcol) == v.get('id') for x in liste):
            continue
        kayitlar = tum.get((tur, v.get('id')), [])
        varlik = {idcol: v.get('id'), 'ad_tr': v.get('ad_tr'), 'ad_en': v.get('ad_en'), 'tur': v.get('tur_degeri'),
                  'kaynak_adaylar': sorted({k['kayit_kimligi'] for k in kayitlar}), 'yuzey_bicimleri': []}
        ekle_yeni(varlik, kayitlar)
        liste.append(varlik)
        ist['yeni_varlik'] += 1
    yeni_idler = {(v.get('tur'), v.get('id')) for v in yeni_varliklar}
    for (tur, vid), kayitlar in sorted(bicimler.items(), key=lambda x: (x[0][0], str(x[0][1]))):
        if (tur, vid) in yeni_idler:
            continue
        varlik = next((x for x in out.get(tur) or [] if x.get(f'{tur}_id') == vid), None)
        if varlik is None:
            ist['sozluk_varlik_yok'] += 1
            continue
        ekle(varlik, kayitlar)
    for e in (kararlar or {}).get('ek_yuzey_bicimleri') or []:
        tur, vid, bicim = e['tur'], e['varlik_id'], e['yuzey_bicimi']
        varlik = next((x for x in out.get(tur) or [] if x.get(f'{tur}_id') == vid), None)
        if varlik is None:
            raise ValueError(f'ek yüzey biçimi {bicim!r}: {tur} {vid} sözlükte yok')
        if not any(bicim in (k.get('kanit_cumle') or '') for k in tum.get((tur, vid), [])):
            raise ValueError(f'ek yüzey biçimi {bicim!r}: {tur} {vid} kayıtlarının hiçbirinin kanıtında birebir geçmiyor')
        if bicim not in (varlik.get('yuzey_bicimleri') or []):
            varlik.setdefault('yuzey_bicimleri', []).append(bicim)
            ist['ek_yuzey_bicimi'] += 1
    return out, dict(ist)


def calistir(girdi=GIRDI_KOK, kayit_yolu=VARSAYILAN_KAYIT, sozluk=None, cikti=None, kararlar_yolu=None,
             kayit_guncelle=False, sozluk_cikti=None, sozluk_denetle=None, icd10_kodlari=None):
    """Bütün denetimler (kayıt defteri, sözlük çıktısı) hiçbir dosya yazılmadan önce yapılır."""
    kayit = kayit_oku(kayit_yolu)                 # biçim denetimi; indeks için
    indeksler = indeksler_kur(kayit, sozluk)
    kararlar = kararlar_oku(kararlar_yolu)
    kayitlar = kayitlari_oku(girdi)
    reddedilenler = [{'neden': 'makale_id_yok', 'kayit': k} for k in kayitlar if k.get('makale_id') is None]
    normalize = normalize_et([k for k in kayitlar if k.get('makale_id') is not None], indeksler)
    normalize, karar_red = kararlari_uygula(normalize, kararlar)
    reddedilenler += karar_red
    # Kayıt defteri güncellemesi: her durumda denetlenir; yalnız bayrakla yazılır.
    guncel, guncelleme = None, {'istendi': kayit_guncelle, 'yazildi': False,
                                'eklenecek': len(kararlar['yeni_varliklar']), 'hata': None}
    if kararlar['yeni_varliklar']:
        ham = json.loads(Path(kayit_yolu).read_text(encoding='utf-8'))
        try:
            guncel = kayit_guncellenmis(ham, kararlar['yeni_varliklar'])
        except ValueError as e:
            if kayit_guncelle:
                raise
            guncelleme['hata'] = str(e)
    sozluk_yeni, sozluk_ist = None, None
    if sozluk_cikti:
        if sozluk is None:
            raise ValueError('--sozluk-cikti için --sozluk gerekli')
        sozluk_yeni, sozluk_ist = sozluk_ciktisi(sozluk, normalize, kararlar['yeni_varliklar'], kararlar)
        if sozluk_denetle is None:
            from src.normal_sema import sozluk_dogrula as sozluk_denetle
        if icd10_kodlari is None:
            from src.normal_sema import referans_icd10
            icd10_kodlari = referans_icd10()
        hatalar = sozluk_denetle(sozluk_yeni, icd10_kodlari)
        if hatalar:
            raise ValueError('sözlük çıktısı geçersiz: ' + '; '.join(map(str, hatalar[:10])))
    cikti = Path(cikti) if cikti else Path(girdi) / CIKTI_ALT
    o = {**ozet(normalize, indeksler), 'makale_id_yok': sum(r['neden'] == 'makale_id_yok' for r in reddedilenler),
         'karar_reddet': sum(r['neden'] == 'karar_reddet' for r in reddedilenler),
         'red_nedenleri': dict(Counter(r['neden'] for r in reddedilenler)), 'kayit_guncelleme': guncelleme,
         'sozluk_cikti': sozluk_ist}
    # Kayıt defteri + sözlük EN SON ve birlikte (önce geçici dosyalar, sonra ikisi de yerine konur).
    son_yazim = []
    if kayit_guncelle and guncel is not None:
        son_yazim.append((Path(kayit_yolu), json.dumps(guncel, ensure_ascii=False, indent=1)))
        guncelleme['yazildi'] = True
    if sozluk_yeni is not None:
        son_yazim.append((Path(sozluk_cikti), json.dumps(sozluk_yeni, ensure_ascii=False, indent=1)))
    dosyalar = {
        'reddedilenler': reddedilenler,
        'eslesen': [k for k in normalize if k['varlik_id'] is not None],
        'yeni_varlik_onerileri': yeni_varlik_onerileri(normalize),
        'belirsiz': [k for k in normalize if k['eslesme_yolu'] == 'belirsiz'],
        'ozet': o,
    }
    metinler = {ad: json.dumps(veri, ensure_ascii=False, indent=1) for ad, veri in dosyalar.items()}
    cikti.mkdir(parents=True, exist_ok=True)
    for ad, metin in metinler.items():
        (cikti / f'{ad}.json').write_text(metin, encoding='utf-8')
    _birlikte_yaz(son_yazim)
    return o


def _birlikte_yaz(yazimlar):
    """Önce hepsi geçici dosyaya yazılır; biri başarısızsa hiçbiri yerine konmaz."""
    geciciler = []
    try:
        for yol, metin in yazimlar:
            yol.parent.mkdir(parents=True, exist_ok=True)
            gecici = yol.with_name(yol.name + '.tmp')
            gecici.write_text(metin, encoding='utf-8')
            geciciler.append((gecici, yol))
    except Exception:
        for gecici, _ in geciciler:
            gecici.unlink(missing_ok=True)
        raise
    for gecici, yol in geciciler:
        os.replace(gecici, yol)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--girdi', default=str(GIRDI_KOK))
    ap.add_argument('--kayit', default=str(VARSAYILAN_KAYIT), help='sözlük kayıt defteri (salt okunur)')
    ap.add_argument('--sozluk', help='normal-sozluk-v1 JSON (yüzey bicimleri için)')
    ap.add_argument('--cikti', help=f'varsayılan: <girdi>/{CIKTI_ALT}')
    ap.add_argument('--kararlar', default=str(VARSAYILAN_KARARLAR), help=f'elle sözlük kararları ({KARAR_BICIMI})')
    ap.add_argument('--kayit-guncelle', action='store_true', help='yeni_varliklar kayıt defterine yazılır')
    ap.add_argument('--sozluk-cikti', help='--sozluk + yeni varlıklar + karar yüzey biçimleri (denetimli)')
    args = ap.parse_args(argv)
    sozluk = json.loads(Path(args.sozluk).read_text(encoding='utf-8')) if args.sozluk else None
    icd10 = None
    if args.sozluk_cikti:
        from src.normal_sema import referans_icd10
        icd10 = referans_icd10()
    o = calistir(args.girdi, args.kayit, sozluk, args.cikti, kararlar_yolu=args.kararlar,
                 kayit_guncelle=args.kayit_guncelle, sozluk_cikti=args.sozluk_cikti, icd10_kodlari=icd10)
    print(json.dumps(o, ensure_ascii=False, indent=1))
    return o


if __name__ == '__main__':
    main()
