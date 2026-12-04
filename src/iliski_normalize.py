"""İlişki çıkarım kayıtlarını (iliski_cikarim kayitlar.json) sözlük kayıt defterindeki varlık ID'lerine bağlar.

  python -m src.iliski_normalize --girdi data/iliski_cikarim [--sozluk <json>] [--kayit <kayit_defteri>]

Eşleşme (tür kısıtlı: tani -> tani, tedavi -> tedavi, semptom -> semptom, hastalik_en -> hastalik), sırayla:
  1) anahtar(varlik_en) birebir; 2) "Uzun ad (ABBR)": uzun ad ve kısaltma ayrı ayrı;
  3) yalnız kısaltma: tek varlığa çıkıyorsa kabul, birden çoksa 'belirsiz'. Bulanık eşleme YOK.
Yeni ID üretmez; eşleşmeyenler yalnız öneri listesine girer. Kayıt defteri salt okunur; veritabanı yok.
"""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from src.normal_iliski import ABBR
from src.normal_sozluk import anahtar, hedef_anahtar, kayit_oku

VARSAYILAN_KAYIT = Path('data/clinical/normal_sozluk_kayit.json')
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
        # Sözlük yüzey biçimleri: "<tablo>_id" kayıt defterindeki id ile ve ad_en birebir aynı olmalı;
        # değilse yüzey biçimleri alınmaz, varlık 'uyumsuz' listesine yazılır.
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


def normalize_et(kayitlar, indeksler):
    out = []
    for k in kayitlar:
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


def calistir(girdi=GIRDI_KOK, kayit_yolu=VARSAYILAN_KAYIT, sozluk=None, cikti=None):
    kayit = kayit_oku(kayit_yolu)                 # salt okunur
    indeksler = indeksler_kur(kayit, sozluk)
    kayitlar = kayitlari_oku(girdi)
    reddedilenler = [{'neden': 'makale_id_yok', 'kayit': k} for k in kayitlar if k.get('makale_id') is None]
    normalize = normalize_et([k for k in kayitlar if k.get('makale_id') is not None], indeksler)
    cikti = Path(cikti) if cikti else Path(girdi) / CIKTI_ALT
    cikti.mkdir(parents=True, exist_ok=True)
    o = {**ozet(normalize, indeksler), 'makale_id_yok': len(reddedilenler)}
    dosyalar = {
        'reddedilenler': reddedilenler,
        'eslesen': [k for k in normalize if k['varlik_id'] is not None],
        'yeni_varlik_onerileri': yeni_varlik_onerileri(normalize),
        'belirsiz': [k for k in normalize if k['eslesme_yolu'] == 'belirsiz'],
        'ozet': o,
    }
    for ad, veri in dosyalar.items():
        (cikti / f'{ad}.json').write_text(json.dumps(veri, ensure_ascii=False, indent=1), encoding='utf-8')
    return o


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--girdi', default=str(GIRDI_KOK))
    ap.add_argument('--kayit', default=str(VARSAYILAN_KAYIT), help='sözlük kayıt defteri (salt okunur)')
    ap.add_argument('--sozluk', help='normal-sozluk-v1 JSON (yüzey biçimleri için)')
    ap.add_argument('--cikti', help=f'varsayılan: <girdi>/{CIKTI_ALT}')
    args = ap.parse_args(argv)
    sozluk = json.loads(Path(args.sozluk).read_text(encoding='utf-8')) if args.sozluk else None
    o = calistir(args.girdi, args.kayit, sozluk, args.cikti)
    print(json.dumps(o, ensure_ascii=False, indent=1))
    return o


if __name__ == '__main__':
    main()
