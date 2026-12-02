"""Doğrulanmış RAG adaylarından (normal-aday-v1) hastalık / semptom / tanı / tedavi sözlüğü kurar.

Deterministiktir: bu modül LLM çağırmaz, veritabanına bağlanmaz, bulanık eşleme yapmaz. Aynı anahtar = aynı varlık.
tani / tedavi adaylarında ad, normal_llm terim-calistir çıktısındaki (normal-terim-v1) kabul edilmiş terimdir.
Kimlikler kayıt defterinde (data/clinical/normal_sozluk_kayit.json) tutulur; yalnız --kayit-guncelle ile yazılır.

Kullanım:
    python -m src.normal_sozluk kur --adaylar <dosya> --cikti-dizini data/review/normal [--terimler <json>]
                                    [--kayit-guncelle] [--nihai]
"""
import copy
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from src.normal_iliski import ABBR, bahisler, varlik_iliskisi
from src import normal_sema as NS
from src.normal_sema import ARAYUZ_SURUMU, SOZLUK_TABLOLARI, referans_icd10, sozluk_dogrula

ROOT = Path(__file__).resolve().parents[1]
KAYIT_YOLU = ROOT / 'data' / 'clinical' / 'normal_sozluk_kayit.json'
ADAY_BICIMI = NS.ADAY_BICIMI
KAYIT_BICIMI = 'normal-sozluk-kayit-v1'
TERIM_YOLU = ROOT / 'data' / 'clinical' / 'normal_terim_sonuclari.json'
TERIM_BICIMI = 'normal-terim-v1'
ISLENEN = ('hastalik', 'semptom', 'tani', 'tedavi')
TERIM_TURLERI = ('tani', 'tedavi')                    # adı LLM terim seçiminden gelen türler
SONUC_BILGI_TURLERI = ('klinik_sonuc', 'olcum')       # tani / tedavi varlıklarına sonuç bağlama
SONUC_ALANLARI = ('kanit_cumle', 'klinik_bilgi_en', 'mudahale_en', 'sonuc_olcutu_tr')
EK_SUTUNLAR = {'hastalik': ('icd10',), 'semptom': (), 'tani': ('tur',), 'tedavi': ('tur',)}   # kayıt defterinden; yoksa NULL
TUR_DEGERLERI = {'tani': NS.TANI_TUR, 'tedavi': NS.TEDAVI_TUR}


class SozlukHatasi(ValueError):
    pass

ISARET = re.compile(r'<br\s*/?>|</?mark>|</?sup>|\*\*|_', re.I)
TIRE_BOSLUK = re.compile(r'[\s\-­‐-―−]+')
SON_NOKTALAMA = re.compile(r'[\s.,;:!?]+$')
OLUMSUZ = re.compile(r'^(?:no|without|non)(?: |$)')
LISTE = re.compile(r'(?:^| )(?:and|or)(?: |$)|[,;&/]')
YAZIM = ((re.compile(r'aemia'), 'emia'), (re.compile(r'^oe'), 'e'), (re.compile(r'isation'), 'ization'),
         (re.compile(r'ise$'), 'ize'))                # İngiliz -> Amerikan yazım birliği (kelime başına)
GENEL = {'symptom', 'disease', 'disorder', 'condition', 'illness', 'sign', 'comorbidity', 'complication', 'finding'}


# ---------------------------------------------------------------------------
# Okuma
# ---------------------------------------------------------------------------

def adaylari_oku(path):
    """Adayların tek giriş noktası; okuma ve denetim ortak okuyucuda (normal_sema.aday_kumesi_oku).
    Dönüş: [{satir_hash, document_id, sozluk_turu, bilgi_turu, klinik_bilgi_en, kanit_cumle, kanit_parcalari: [metin],
             aday: {kaynaktaki aday kaydının tamamı}, dogrulama}]."""
    kume = NS.aday_kumesi_oku([path])
    for dosya, bicim in kume['bicimler'].items():
        if bicim != ADAY_BICIMI:
            raise ValueError(f"{dosya}: aday biçimi {bicim!r}, beklenen {ADAY_BICIMI!r}")
    out = []
    for a in kume['kayitlar']:
        aday = a.get('aday') or {}
        out.append({'satir_hash': a['satir_hash'], 'document_id': a['document_id'], 'sozluk_turu': a.get('sozluk_turu'),
                    'klinik_bilgi_en': aday.get('klinik_bilgi_en') or '', 'kanit_cumle': aday.get('kanit_cumle') or '',
                    'kanit_parcalari': [p['metin'] for p in aday.get('kanit_parcalari') or []
                                        if isinstance(p, dict) and isinstance(p.get('metin'), str) and p['metin']],
                    'bilgi_turu': aday.get('bilgi_turu') or a.get('bilgi_turu'), 'aday': aday,
                    'dogrulama': a.get('dogrulama')})
    return out


def terimleri_oku(path):
    """normal-terim-v1 sonuçları -> {satir_hash: sonuç}. Dosya yoksa None."""
    p = Path(path)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding='utf-8'))
    if data.get('bicim') != TERIM_BICIMI:
        raise SozlukHatasi(f"{p}: terim biçimi {data.get('bicim')!r}, beklenen {TERIM_BICIMI!r}")
    out = {}
    for s in data.get('sonuclar') or []:
        if s['satir_hash'] in out:
            raise SozlukHatasi(f"{p}: satir_hash tekrar ediyor ({s['satir_hash'][:12]})")
        out[s['satir_hash']] = s
    return out


def bos_kayit():
    return {'bicim': KAYIT_BICIMI, **{t: {'varliklar': [], 'son_id': 0, 'birlestir': {}, 'reddet': [],
                                                        'olumsuz_degil': [], 'kendi_adi': []} for t in SOZLUK_TABLOLARI}}


def kayit_oku(path):
    kayit = bos_kayit()
    p = Path(path)
    if p.exists():
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        if data.get('bicim') != KAYIT_BICIMI:
            raise ValueError(f"kayıt biçimi {data.get('bicim')!r}, beklenen {KAYIT_BICIMI!r}")
        for t in SOZLUK_TABLOLARI:
            kayit[t].update(data.get(t) or {})
    return kayit


# ---------------------------------------------------------------------------
# Ad, anahtar, kısaltma
# ---------------------------------------------------------------------------

def temizle(s):
    s = ISARET.sub(lambda m: ' ' if m.group(0).lower().startswith('<br') else '', s or '')
    return SON_NOKTALAMA.sub('', re.sub(r'\s+', ' ', s)).strip()


def anahtar(s):
    """NFKC + casefold + tire/boşluk birliği + sondaki noktalama silinir + son kelimede basit çoğul -s (ss/is/us hariç)
    + İngiliz/Amerikan yazım birliği (aemia->emia, kelime başında oe->e, isation->ization, kelime sonunda ise->ize)."""
    s = TIRE_BOSLUK.sub(' ', unicodedata.normalize('NFKC', temizle(s))).strip()
    s = SON_NOKTALAMA.sub('', s)
    kelimeler = s.split(' ') if s else []
    if kelimeler:
        son = kelimeler[-1]
        if not ABBR.match(son) and len(son) > 2 and son.casefold().endswith('s') and not son.casefold().endswith(('ss', 'is', 'us')):
            kelimeler[-1] = son[:-1]
    kelimeler = [k.casefold() for k in kelimeler]
    for i, k in enumerate(kelimeler):
        for kalip, yerine in YAZIM:
            k = kalip.sub(yerine, k)
        kelimeler[i] = k
    return ' '.join(kelimeler)


def ayir(ad):
    """'Uzun ad (ABBR)' / 'ABBR (uzun ad)' / 'ABBR' / 'ad' -> (uzun, abbr).
    'X (ABBR)' içinde ABBR'nin tanımladığı uzun ad X değilse (ör. 'acute heart failure (HF)' -> 'heart failure'),
    ABBR bu adayın biçimi sayılmaz: (X, None)."""
    m = re.fullmatch(r'(.+?)\s*\(\s*([^()]+?)\s*\)', ad)
    if m:
        dis, ic = m.group(1).strip(), m.group(2).strip()
        if ABBR.match(ic) and not ABBR.match(dis):
            tanim = uzun_bicim(ic, dis)
            return (dis, ic) if tanim and anahtar(tanim) == anahtar(dis) else (dis, None)
        if ABBR.match(dis) and not ABBR.match(ic):
            return ic, dis
    if ABBR.match(ad):
        return None, ad
    return ad, None


def ortadaki_abbr_sil(ad):
    """Adın ortasındaki '(ABBR)' parçasını çıkarır: 'Left ventricular (LV) dysfunction' -> 'Left ventricular dysfunction'."""
    yeni = re.sub(r'\s*\(\s*([A-Za-z0-9-]{2,8})\s*\)(?=\s*\S)', lambda m: ' ' if ABBR.match(m.group(1)) else m.group(0), ad)
    return re.sub(r'\s+', ' ', yeni).strip()


def uzun_bicim(kisa, onceki):
    """'uzun ad (KISA)' tanımında parantezden önceki metinden uzun adı bulur (Schwartz-Hearst)."""
    onceki = re.split(r'[()\[\];:]', onceki)[-1].strip()
    kelimeler = onceki.split()
    uzun = ' '.join(kelimeler[-min(len(kisa) + 5, 2 * len(kisa)):])
    s, l = len(kisa) - 1, len(uzun) - 1
    while s >= 0:
        c = kisa[s].lower()
        if not c.isalnum():
            s -= 1
            continue
        while l >= 0 and (uzun[l].lower() != c or (s == 0 and l > 0 and uzun[l - 1].isalnum())):
            l -= 1
        if l < 0:
            return None
        l -= 1
        s -= 1
    bas = uzun.rfind(' ', 0, l + 1) + 1
    onceki_kelime = uzun[:bas].split()[-1:]               # hemen önceki kelime büyük harfliyse ve kısaltmanın başıysa (ST + STEMI)
    if onceki_kelime and re.fullmatch(r'[A-Z0-9]*[A-Z][A-Z0-9]*', onceki_kelime[0]) and kisa.startswith(onceki_kelime[0]):
        bas = uzun.rfind(onceki_kelime[0], 0, bas)
    sonuc = SON_NOKTALAMA.sub('', uzun[bas:]).strip()
    if len(sonuc) <= len(kisa) or ABBR.match(sonuc):
        return None
    return sonuc


def belge_tanimlari(adaylar):
    """{document_id: {ABBR: {anahtar: Counter(uzun biçim)}}} — aynı belgedeki tüm adayların kanit_cumle'sinden."""
    out = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    for doc, kanit in sorted({(a['document_id'], a['kanit_cumle']) for a in adaylar}):
        metin = temizle(kanit)
        for m in re.finditer(r'\(\s*([A-Za-z0-9-]{2,8})\s*\)', metin):
            kisa = m.group(1)
            if not ABBR.match(kisa):
                continue
            uzun = uzun_bicim(kisa, metin[:m.start()])
            if uzun:
                out[doc][kisa][anahtar(uzun)][uzun] += 1
    return out


def en_sik(sayac):
    return sorted(sayac.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def elek(uzun, olumsuz_degil=frozenset(), liste=True):
    k = anahtar(uzun)
    if OLUMSUZ.match(k) and k not in olumsuz_degil:
        return 'olumsuz'
    if liste and LISTE.search(k):
        return 'liste'
    if k in GENEL or k.startswith(('all other ', 'other ')):
        return 'genel_ifade'
    return None


def kanittaki_bicimler(bicim, metin):
    """Biçimin kanıtta birebir geçtiği metin parçaları. Kısaltma harf duyarlı, uzun ad harf duyarsız aranır;
    dönen parça her durumda kanıttaki yazımın kendisidir."""
    bayrak = 0 if ABBR.match(bicim) else re.I
    return {m.group(0) for m in re.finditer(r'(?<![A-Za-z0-9])' + re.escape(bicim) + r'(?![A-Za-z0-9])', metin, bayrak)}


def hedef_anahtar(k, birlestir):
    gorulen = set()
    while k in birlestir and k not in gorulen:
        gorulen.add(k)
        k = birlestir[k]
    return k


# ---------------------------------------------------------------------------
# Kurulum (saf)
# ---------------------------------------------------------------------------

def tekil_abbr(abbr):
    """'ECGs' / 'DOACs' -> 'ECG' / 'DOAC'; çoğul değilse None."""
    return abbr[:-1] if abbr.endswith('s') and ABBR.match(abbr[:-1]) else None


def tanim_bul(abbr, doc, tanimlar):
    """Kısaltmanın tanımları {anahtar: Counter(uzun)}: önce adayın belgesinde, yoksa bütün belgelerde.
    Çoğul kısaltma ('ECGs') tekil biçimiyle ('ECG') de aranır."""
    adlar = [abbr] + [t for t in [tekil_abbr(abbr)] if t]

    def topla(belgeler):
        out = defaultdict(Counter)
        for d in belgeler:
            for x in adlar:
                for k, c in tanimlar.get(d, {}).get(x, {}).items():
                    out[k].update(c)
        return out

    return topla([doc]) or topla(sorted(tanimlar))


def baglanti(a, tanimlar, birlestir=None, olumsuz_degil=frozenset(), kendi_adi=frozenset(), ad=None, liste=True):
    """Dönüş: ('bagli', anahtar, uzun, aranacak_bicimler) ya da ('inceleme', gerekce, detay).
    kendi_adi: kısaltma kalıbına uysa da tanım aranmayan biçimler (ör. COVID-19).
    ad: verilirse klinik_bilgi_en yerine kullanılır (tani/tedavi: LLM terimi); liste=False: liste elemesi yok."""
    ad = temizle(a['klinik_bilgi_en'] if ad is None else ad)
    if not ad:
        return 'inceleme', 'bos_ad', None
    uzun, abbr = (ad, None) if ad in kendi_adi else ayir(ad)
    if uzun is None:
        tanim = tanim_bul(abbr, a['document_id'], tanimlar)
        if not tanim:
            return 'inceleme', 'abbr_tanim_yok', None
        varliga = defaultdict(Counter)                   # birden çok tanım birlestir sonrası tek varlığa gidiyorsa çok anlamlı değil
        for k, c in tanim.items():
            varliga[hedef_anahtar(k, birlestir or {})].update(c)
        if len(varliga) > 1:
            return 'inceleme', 'abbr_cok_anlamli', sorted(en_sik(c) for c in tanim.values())
        uzun = en_sik(next(iter(varliga.values())))
    aranacak = {uzun} | ({abbr} if abbr else set()) | ({tekil_abbr(abbr)} if abbr and tekil_abbr(abbr) else set())
    sade = ortadaki_abbr_sil(uzun)
    if sade != uzun:                                     # ad_en / anahtar sade; yüzey kanıttaki hâliyle (parantezli) aranır
        uzun = sade
        aranacak.add(uzun)
    gerekce = elek(uzun, olumsuz_degil, liste)
    if gerekce:
        return 'inceleme', gerekce, uzun
    return 'bagli', anahtar(uzun), uzun, aranacak


def kayit_denetle(kayit, icd10_kodlari):
    """Kayıt defterindeki elle girilen alanlar: hastalik.icd10 referans icd10_who'da, tani/tedavi.tur izinli
    değerlerde olmalı. Dönüş: hata listesi (tür / id ile)."""
    hatalar = []
    for tur in SOZLUK_TABLOLARI:
        for e in kayit[tur]['varliklar']:
            if tur == 'hastalik' and e.get('icd10') is not None and e['icd10'] not in icd10_kodlari:
                hatalar.append(f"{tur} id={e['id']}: icd10 {e['icd10']!r} referans icd10_who'da yok")
            if tur in TUR_DEGERLERI and e.get('tur') is not None and e['tur'] not in TUR_DEGERLERI[tur]:
                hatalar.append(f"{tur} id={e['id']}: tur {e['tur']!r} izinli değerlerde değil")
    return hatalar


def terim_adi(a, terimler):
    """tani/tedavi adayı için ad: ('ad', terim) ya da ('inceleme', gerekce)."""
    s = (terimler or {}).get(a['satir_hash'])
    if s is None:
        return 'inceleme', 'terim_yok_dosyada'
    if s.get('tur') != a['sozluk_turu']:
        return 'inceleme', 'terim_tur_uyusmuyor'
    if s.get('durum') != 'kabul':
        return 'inceleme', f"terim_{s.get('neden') or s.get('durum')}"
    if s.get('karar') in ('yok', 'belirsiz'):
        return 'inceleme', f"terim_{s['karar']}"
    if s.get('karar') != 'terim' or not isinstance(s.get('terim'), str) or not s['terim'].strip():
        return 'inceleme', 'terim_gecersiz'
    return 'ad', s['terim']


def sozluk_kur(adaylar, kayit, terimler=None):
    """Saf kurulum. terimler: {satir_hash: normal-terim-v1 sonucu} (tani/tedavi adları).
    Dönüş: {sozluk, inceleme, cevrilecek, ozet, kayit}."""
    tanimlar = belge_tanimlari(adaylar)
    yeni_kayit = copy.deepcopy(kayit)
    sozluk = {'arayuz_surumu': ARAYUZ_SURUMU, **{t: [] for t in SOZLUK_TABLOLARI}}
    inceleme, cevrilecek = [], []
    ozet = {'aday': len(adaylar), 'islenmeyen_tur': dict(sorted(Counter(
        str(a['sozluk_turu']) for a in adaylar if a['sozluk_turu'] not in ISLENEN).items())), 'turler': {},
            'yuzey_cakismasi': []}

    def incele(a, tur, gerekce, detay=None, k=None):
        inceleme.append({'satir_hash': a['satir_hash'], 'document_id': a['document_id'], 'sozluk_turu': tur,
                         'klinik_bilgi_en': a['klinik_bilgi_en'], 'gerekce': gerekce, 'anahtar': k, 'detay': detay})

    for tur in ISLENEN:
        kt = yeni_kayit[tur]
        birlestir, reddet = kt.get('birlestir') or {}, set(kt.get('reddet') or [])
        olumsuz_degil, kendi_adi = set(kt.get('olumsuz_degil') or []), set(kt.get('kendi_adi') or [])
        gruplar = defaultdict(list)
        turun = sorted((a for a in adaylar if a['sozluk_turu'] == tur), key=lambda a: a['satir_hash'])
        n_inceleme = len(inceleme)
        for a in turun:
            ad = None
            if tur in TERIM_TURLERI:
                t = terim_adi(a, terimler)
                if t[0] == 'inceleme':
                    incele(a, tur, t[1])
                    continue
                ad = t[1]
            r = baglanti(a, tanimlar, birlestir, olumsuz_degil, kendi_adi, ad=ad, liste=tur not in TERIM_TURLERI)
            if r[0] == 'inceleme':
                incele(a, tur, r[1], r[2])
                continue
            _, k, uzun, aranacak = r
            hedef = hedef_anahtar(k, birlestir)
            if k in reddet or hedef in reddet:
                incele(a, tur, 'elle_reddedildi', None, k)
                continue
            gruplar[hedef].append((a, uzun, aranacak))

        varliklar = []
        for k in sorted(gruplar):
            uyeler = gruplar[k]
            bicimler = set().union(*(b for _, _, b in uyeler))
            yuzey = sorted({p for b in bicimler for a, _, _ in uyeler
                            for metin in [a['kanit_cumle'], *(a.get('kanit_parcalari') or [])]
                            for p in kanittaki_bicimler(b, metin)})
            if not yuzey:
                for a, _, _ in uyeler:
                    incele(a, tur, 'yuzey_bicimi_yok', sorted(bicimler), k)
                continue
            ad_en = en_sik(Counter(u for _, u, _ in uyeler))
            varliklar.append({'anahtar': k, 'ad_en': ad_en[:1].upper() + ad_en[1:], 'yuzey_bicimleri': yuzey,
                              'kaynak_adaylar': sorted(a['satir_hash'] for a, _, _ in uyeler)})

        # kimlikler: var olan anahtar korunur; yeniler alfabetik sırayla max+1; silinen id tekrar kullanılmaz
        eski = {e['anahtar']: e for e in kt['varliklar']}
        son = max([kt.get('son_id') or 0] + [e['id'] for e in kt['varliklar']])
        yeni_sayisi = 0
        for v in varliklar:                                  # varliklar anahtara göre sıralı
            if v['anahtar'] not in eski:
                son += 1
                yeni_sayisi += 1
                eski[v['anahtar']] = {'id': son, 'anahtar': v['anahtar'], 'ad_en': v['ad_en'], 'ad_tr': None,
                                      'icd10': None, 'tur': None}
            e = eski[v['anahtar']]
            if not e.get('ad_en'):                           # ad_en bir kez yazıldıysa değişmez
                e['ad_en'] = v['ad_en']
            v['id'], v['ad_en'], v['ad_tr'] = e['id'], e['ad_en'], e.get('ad_tr') or None
            v['ek'] = {c: e.get(c) for c in EK_SUTUNLAR[tur]}     # icd10 / tur kayıttan; kayıt alanları korunur
        kt['varliklar'] = sorted(eski.values(), key=lambda e: e['id'])
        kt['son_id'] = son

        idcol = SOZLUK_TABLOLARI[tur]
        for v in sorted(varliklar, key=lambda v: v['id']):
            sozluk[tur].append({idcol: v['id'], 'ad_tr': v['ad_tr'], 'ad_en': v['ad_en'],
                                **v['ek'],
                                'kaynak_adaylar': v['kaynak_adaylar'], 'yuzey_bicimleri': v['yuzey_bicimleri']})
            if not v['ad_tr']:
                cevrilecek.append({'tur': tur, 'id': v['id'], 'ad_en': v['ad_en'], 'yuzey_bicimleri': v['yuzey_bicimleri']})
        bicim_idleri = defaultdict(set)
        for v in varliklar:
            for b in v['yuzey_bicimleri']:
                bicim_idleri[b].add(v['id'])
        ozet['yuzey_cakismasi'].extend({'tur': tur, 'bicim': b, 'idler': sorted(i)}
                                       for b, i in sorted(bicim_idleri.items()) if len(i) > 1)
        turun_incelemesi = inceleme[n_inceleme:]
        ozet['turler'][tur] = {
            'aday': len(turun), 'bagli_aday': sum(len(v['kaynak_adaylar']) for v in varliklar),
            'varlik': len(varliklar), 'yeni_varlik': yeni_sayisi,
            'ad_tr_eksik': sum(1 for v in varliklar if not v['ad_tr']),
            'icd10_dolu': sum(1 for v in varliklar if v['ek'].get('icd10') is not None),
            'inceleme': dict(sorted(Counter(i['gerekce'] for i in turun_incelemesi).items()))}
    sonuc_bagli, sonuc_inceleme = sonuclari_bagla(adaylar, sozluk, yeni_kayit, tanimlar)
    ozet['inceleme'] = len(inceleme)
    ozet['cevrilecek'] = len(cevrilecek)
    ozet['sonuc_bagli'] = sonuc_bagli
    ozet['sonuc_inceleme'] = len(sonuc_inceleme)
    return {'sozluk': sozluk, 'inceleme': inceleme, 'cevrilecek': cevrilecek, 'ozet': ozet, 'kayit': yeni_kayit,
            'sonuc_inceleme': sonuc_inceleme}


def _kisaltma_belgede_gecerli(bicim, doc, tur, vid, kayit, tanimlar, varlik_belgeleri):
    """Yalnız kısaltmayla bulunan varlık bu belgede sayılır mı: (a) kısaltma belgede tanımlı ve tanım bu varlığa
    gidiyor, (b) varlığın kendi kaynak adaylarından biri aynı belgede, (c) biçim türün kendi_adi listesinde."""
    kt = kayit[tur]
    if bicim in set(kt.get('kendi_adi') or []):                                          # (c)
        return True
    if doc in varlik_belgeleri.get(vid, set()):                                          # (b)
        return True
    anahtar_ = next((e['anahtar'] for e in kt['varliklar'] if e['id'] == vid), None)
    birlestir = kt.get('birlestir') or {}
    for ad in [bicim] + [t for t in [tekil_abbr(bicim)] if t]:                          # (a)
        if any(hedef_anahtar(k, birlestir) == anahtar_ for k in tanimlar.get(doc, {}).get(ad, {})):
            return True
    return False


def sonuclari_bagla(adaylar, sozluk, kayit=None, tanimlar=None):
    """bilgi_turu klinik_sonuc / olcum adaylarını kurulmuş tani / tedavi varlıklarına bağlar (yerinde: kaynak_adaylar).
    Yeni varlık oluşmaz; id, ad, yuzey_bicimleri değişmez. Bir aday bir türde en çok bir varlığa.
    Varlık yalnız kısaltma biçimiyle bulunuyorsa belge kapsamı aranır (_kisaltma_belgede_gecerli); yoksa
    'kisaltma_belge_disi'. Dönüş: ({tani: n, tedavi: n}, sonuc_inceleme kayıtları)."""
    kayit = kayit or bos_kayit()
    tanimlar = tanimlar if tanimlar is not None else belge_tanimlari(adaylar)
    belge = {a['satir_hash']: a['document_id'] for a in adaylar}
    varlik_belgeleri = {tur: {v[SOZLUK_TABLOLARI[tur]]: {belge.get(h) for h in v['kaynak_adaylar']} for v in sozluk[tur]}
                        for tur in TERIM_TURLERI}                                        # sonuç bağlamadan önceki kaynaklar
    bagli, inceleme = {t: 0 for t in TERIM_TURLERI}, []
    for a in sorted(adaylar, key=lambda a: a['satir_hash']):
        if a.get('bilgi_turu') not in SONUC_BILGI_TURLERI:
            continue
        cand = a.get('aday') or {'klinik_bilgi_en': a['klinik_bilgi_en'], 'kanit_cumle': a['kanit_cumle']}
        kontroller = (a.get('dogrulama') or {}).get('kontroller') or {}
        for tur in TERIM_TURLERI:
            idcol = SOZLUK_TABLOLARI[tur]
            varliklar = {v[idcol]: v for v in sozluk[tur]}
            if any(a['satir_hash'] in v['kaynak_adaylar'] for v in varliklar.values()):
                continue                                     # zaten bu türde bir varlığa bağlı
            bicimler = {vid: v['yuzey_bicimleri'] for vid, v in varliklar.items()}
            eslesen = defaultdict(set)                       # vid -> eşleşen yüzey biçimleri (olumsuz olmayan bahisler)
            for f in SONUC_ALANLARI:
                metin = cand.get(f) or ''
                for vid, s, e, olumsuz in bahisler(metin, bicimler):
                    if not olumsuz:
                        eslesen[vid] |= {b for b in bicimler[vid] if b.casefold() == metin[s:e].casefold()}
            bulunan, belge_disi = [], []
            for vid in sorted(eslesen):
                if any(not ABBR.match(b) for b in eslesen[vid]) or any(  # uzun ad eşleşmesi: belge kapsamı aranmaz
                        _kisaltma_belgede_gecerli(b, a['document_id'], tur, vid, kayit, tanimlar, varlik_belgeleri[tur])
                        for b in eslesen[vid]):
                    bulunan.append(vid)
                else:
                    belge_disi.append(vid)
            if not bulunan and not belge_disi:
                continue
            kayit_ = {'satir_hash': a['satir_hash'], 'document_id': a['document_id'], 'bilgi_turu': a.get('bilgi_turu'),
                      'tur': tur, 'klinik_bilgi_en': a['klinik_bilgi_en'], 'varliklar': bulunan or belge_disi}
            if not bulunan:
                inceleme.append({**kayit_, 'gerekce': 'kisaltma_belge_disi'})
                continue
            if len(bulunan) > 1:
                inceleme.append({**kayit_, 'gerekce': f'birden_fazla_{tur}'})
                continue
            vid = bulunan[0]
            destek, neden = varlik_iliskisi(cand, tur, vid, {tur: bicimler}, kontroller)
            if not destek:
                inceleme.append({**kayit_, 'gerekce': f'{tur}_{neden}'})
                continue
            v = varliklar[vid]
            v['kaynak_adaylar'] = sorted(v['kaynak_adaylar'] + [a['satir_hash']])
            bagli[tur] += 1
    return bagli, inceleme


# ---------------------------------------------------------------------------
# Dosya katmanı
# ---------------------------------------------------------------------------

def _yaz(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def kur(adaylar_yolu, cikti_dizini, kayit_yolu=KAYIT_YOLU, kayit_guncelle=False, nihai=False, log=print,
        terimler_yolu=None):
    """Dönüş kodu: 0 başarı, 2 ad_tr eksik (--nihai), 3 sozluk_dogrula hatası (--nihai).
    Kayıt defterinde geçersiz icd10 / tur varsa hiçbir dosya yazılmadan SozlukHatasi.
    terimler_yolu yoksa ya da dosya bulunmazsa tani/tedavi adayları terim_yok_dosyada ile incelemeye gider."""
    adaylar = adaylari_oku(adaylar_yolu)
    terimler = terimleri_oku(terimler_yolu) if terimler_yolu else None
    kayit, icd10_kodlari = kayit_oku(kayit_yolu), referans_icd10()
    hatalar = kayit_denetle(kayit, icd10_kodlari)
    if hatalar:
        raise SozlukHatasi('kayıt defteri geçersiz:\n' + '\n'.join(hatalar))
    if terimler is None:
        log(f'uyarı: terim dosyası yok ({terimler_yolu}); tani/tedavi adayları incelemeye gider')
    s = sozluk_kur(adaylar, kayit, terimler)
    s['ozet']['terim_dosyasi'] = str(terimler_yolu) if terimler is not None else None
    d = Path(cikti_dizini)
    _yaz(d / 'sozluk_taslak.json', s['sozluk'])
    _yaz(d / 'inceleme.json', {'bicim': 'normal-sozluk-inceleme-v1', 'kayitlar': s['inceleme']})
    _yaz(d / 'cevrilecek_terimler.json', {'bicim': 'normal-sozluk-cevrilecek-v1', 'terimler': s['cevrilecek']})
    _yaz(d / 'sonuc_inceleme.json', {'bicim': 'normal-sozluk-sonuc-inceleme-v1', 'kayitlar': s['sonuc_inceleme']})
    _yaz(d / 'ozet.json', s['ozet'])
    if kayit_guncelle:
        _yaz(kayit_yolu, s['kayit'])
    log(json.dumps(s['ozet'], ensure_ascii=False))
    if not nihai:
        return 0
    if s['cevrilecek']:
        log(f"--nihai: {len(s['cevrilecek'])} varlıkta ad_tr eksik; sozluk.json yazılmadı (bkz. cevrilecek_terimler.json)")
        return 2
    hatalar = sozluk_dogrula(s['sozluk'], icd10_kodlari, {a['satir_hash'] for a in adaylar})
    if hatalar:
        for h in hatalar:
            log(f'sozluk_dogrula: {h}')
        return 3
    _yaz(d / 'sozluk.json', s['sozluk'])
    return 0


def main(argv=None):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_sozluk')
    sub = p.add_subparsers(dest='komut', required=True)
    k = sub.add_parser('kur', help='hastalık / semptom / tanı / tedavi sözlüğü taslağını kur')
    k.add_argument('--adaylar', required=True)
    k.add_argument('--terimler', default=str(TERIM_YOLU), help='tani/tedavi terimleri (normal-terim-v1)')
    k.add_argument('--cikti-dizini', default=str(ROOT / 'data' / 'review' / 'normal'))
    k.add_argument('--kayit', default=str(KAYIT_YOLU), help='kayıt defteri yolu')
    k.add_argument('--kayit-guncelle', action='store_true')
    k.add_argument('--nihai', action='store_true')
    args = p.parse_args(argv)
    try:
        return kur(args.adaylar, args.cikti_dizini, args.kayit, args.kayit_guncelle, args.nihai,
                   terimler_yolu=args.terimler)
    except SozlukHatasi as exc:
        print(exc, file=sys.stderr)
        return 4


if __name__ == '__main__':
    raise SystemExit(main())
