"""Doğrulanmış RAG adaylarından (normal-aday-v1) hastalık / semptom / tanı / tedavi sözlüğü kurar.

Deterministiktir: bu modül LLM çağırmaz, veritabanına bağlanmaz, bulanık eşleme yapmaz. Aynı anahtar = aynı varlık.
tani / tedavi adaylarında ad, normal_llm terim-calistir çıktısındaki (normal-terim-v1) kabul edilmiş terimdir.
Kimlikler kayıt defterinde (data/clinical/normal_sozluk_kayit.json) tutulur; yalnız --kayit-guncelle ile yazılır.

Kullanım:
    python -m src.normal_sozluk kur --adaylar <dosya> --cikti-dizini data/review/normal [--terimler <json>]
                                    [--kayit-guncelle] [--nihai]
    python -m src.normal_sozluk kurtar --adaylar ... --sozluk ... --onceki-iliski ... --kararlar ... --cikti-dizini ...
    python -m src.normal_sozluk ek-esitle --sozluk <json> --cikti <json> [--kayit <kayit_defteri>]

ek-esitle: sözlüğün kayıt defterinden gelen ek sütunlarını (hastalik.icd10, tani.tur, tedavi.tur) ve kayıtta dolu
olan ad_tr'yi kayıttaki aynı id'li varlıktan yeniden yazar; başka alan, sıra, varlık değişmez. Önce kayit_denetle, sonra normal_sema.sozluk_dogrula;
hata varsa hiçbir şey yazılmaz. Çıktı iliski_normalize --sozluk-cikti ile aynı biçimde (indent=1, LF, sonda satır sonu
yok).
data/normal/sozluk_guncel.json üretim zinciri: kur --nihai -> iliski_normalize --sozluk-cikti -> ek-esitle (kayıt
defterinde elle girilen icd10 / tur / ad_tr değişikliği, ör. hastalık 40 J82, hastalık 72 / 90 TKD adları, taban
sözlüğe yansımadığı için son adım gereklidir).
"""
import copy
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from src.normal_iliski import ABBR, bahisler, tablo_satir_bicimi, varlik_iliskisi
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
# Kayıt defterindeki ad (kur zinciri ad_tr'yi kayıttan alır): ek-esitle yalnız kayıtta dolu olanı yazar (boş ad_tr
# çevrilmemiş demektir, sözlükteki ad silinmez). Bağlantıda kullanılmaz (eşleme yuzey_bicimleri ile).
KAYIT_ADLARI = ('ad_tr',)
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

def adaylari_oku(path, makale_id_dahil=False):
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
        if makale_id_dahil:
            out[-1]['makale_id'] = a.get('makale_id')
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


def ek_sutunlari_esitle(sozluk, kayit):
    """Sözlüğün EK_SUTUNLAR değerlerini ve kayıtta dolu KAYIT_ADLARI'nı kayıt defterindeki aynı id'li varlıktan alır
    (kopya; girdi değişmez).
    Dönüş: (yeni sözlük, [{'tur', 'id', 'alan', 'onceki', 'yeni'}]). Sözlükte olup kayıtta olmayan id -> SozlukHatasi."""
    yeni = copy.deepcopy(sozluk)
    degisiklikler = []
    for tur, sutunlar in EK_SUTUNLAR.items():
        kayittaki = {e['id']: e for e in kayit[tur]['varliklar']}
        for v in yeni.get(tur, []):
            vid = v[f'{tur}_id']
            if vid not in kayittaki:
                raise SozlukHatasi(f'{tur} id={vid}: kayıt defterinde yok')
            adlar = tuple(c for c in KAYIT_ADLARI if kayittaki[vid].get(c))
            for c in (*sutunlar, *adlar):
                deger = kayittaki[vid].get(c)
                if v.get(c) != deger:
                    degisiklikler.append({'tur': tur, 'id': vid, 'alan': c, 'onceki': v.get(c), 'yeni': deger})
                    v[c] = deger
    return yeni, degisiklikler


def ek_esitle(sozluk_yolu, cikti_yolu, kayit_yolu=KAYIT_YOLU, log=print):
    """ek-esitle komutu. Dönüş kodu: 0 yazıldı, 3 sozluk_dogrula hatası (yazılmaz). Kayıt geçersizse SozlukHatasi."""
    kayit, icd10_kodlari = kayit_oku(kayit_yolu), referans_icd10()
    hatalar = kayit_denetle(kayit, icd10_kodlari)
    if hatalar:
        raise SozlukHatasi('kayıt defteri geçersiz:\n' + '\n'.join(hatalar))
    sozluk = json.loads(Path(sozluk_yolu).read_text(encoding='utf-8'))
    yeni, degisiklikler = ek_sutunlari_esitle(sozluk, kayit)
    hatalar = sozluk_dogrula(yeni, icd10_kodlari)
    if hatalar:
        for h in hatalar:
            log(f'sozluk_dogrula: {h}')
        return 3
    Path(cikti_yolu).write_text(json.dumps(yeni, ensure_ascii=False, indent=1), encoding='utf-8', newline='\n')
    log(json.dumps({'sozluk_dogrula': 'hatasiz', 'degisiklik': degisiklikler}, ensure_ascii=False))
    return 0


def kayit_denetle(kayit, icd10_kodlari):
    """Kayıt defterindeki elle girilen alanlar: hastalik.icd10 referans icd10_who'da, tani/tedavi.tur izinli
    değerlerde olmalı. Dönüş: hata listesi (tür / id ile)."""
    hatalar = []
    for tur in SOZLUK_TABLOLARI:
        kapsamli = set()
        for e in kayit[tur]['varliklar']:
            if tur == 'hastalik' and e.get('icd10') is not None and e['icd10'] not in icd10_kodlari:
                hatalar.append(f"{tur} id={e['id']}: icd10 {e['icd10']!r} referans icd10_who'da yok")
            if tur in TUR_DEGERLERI and e.get('tur') is not None and e['tur'] not in TUR_DEGERLERI[tur]:
                hatalar.append(f"{tur} id={e['id']}: tur {e['tur']!r} izinli değerlerde değil")
            for doc, bicimler in e.get('belge_yuzey_bicimleri', {}).items():
                if not re.fullmatch(r'[0-9a-f]{64}', doc) or not isinstance(bicimler, list) or not bicimler:
                    hatalar.append(f"{tur} id={e['id']}: belge kapsamlı yüzey biçimi geçersiz")
                    continue
                for b in bicimler:
                    if not isinstance(b, str) or not b.strip() or (doc, b.casefold()) in kapsamli:
                        hatalar.append(f"{tur} id={e['id']}: boş veya tekrarlanan belge yüzey biçimi")
                    else:
                        kapsamli.add((doc, b.casefold()))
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
    if bicim in belge_yuzey_bicimleri(kayit, tur, vid, doc):
        return True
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


def belge_yuzey_bicimleri(kayit, tur, vid, doc):
    """Kayıt defterindeki yüzey biçimleri yalnız onaylı PDF kimliğinde kullanılır."""
    varlik = next((v for v in kayit[tur]['varliklar'] if v['id'] == vid), {})
    return varlik.get('belge_yuzey_bicimleri', {}).get(doc, [])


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
            doc = a['document_id']
            bicimler = {vid: [*v['yuzey_bicimleri'], *belge_yuzey_bicimleri(kayit, tur, vid, doc)]
                        for vid, v in varliklar.items()}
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
            satir_adi = tablo_satir_bicimi(cand, kontroller)
            satir_idleri = [vid for vid in bulunan if any(b.casefold() == satir_adi.casefold() for b in eslesen[vid])]
            if len(satir_idleri) == 1:
                bulunan = satir_idleri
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

def kurtarma_kur(adaylar, sozluk, kayit, onceki, kararlar, sayfalar):
    """İncelenmiş kavramları sözlük kopyasına ve bileşen bazlı eşleşme listesine uygular."""
    from src.normal_iliski import KENDI_VARLIK, dogrulama_karari

    if kararlar.get('bicim') != 'normal-sozluk-kurtarma-karar-v1':
        raise SozlukHatasi('sözlük kurtarma karar biçimi geçersiz')
    sozluk, kayit = copy.deepcopy((sozluk, kayit))
    by_hash = {a['satir_hash']: a for a in adaylar}
    eksik = {i['satir_hash']: i['tablo'] for i in onceki['inceleme'] if i['asama'] == 'sozluk_id_yok'}
    icd = referans_icd10()
    hatalar = sozluk_dogrula(sozluk, icd, by_hash) + kayit_denetle(kayit, icd)
    if hatalar:
        raise SozlukHatasi('; '.join(hatalar))
    varliklar = {t: {r[SOZLUK_TABLOLARI[t]]: r for r in sozluk[t]} for t in ISLENEN}
    kullanilan = {t: {h for r in sozluk[t] for h in r['kaynak_adaylar']} for t in ISLENEN}
    yeni = {}
    for v in sorted(kararlar['yeni_varliklar'], key=lambda v: (v['sozluk_turu'], anahtar(v['ad_en']))):
        tur, key = v['sozluk_turu'], anahtar(v['ad_en'])
        kt = kayit[tur]
        h = v['kaynak_aday']
        a = by_hash[h]
        if ((tur, key) in yeni or key in kt['reddet'] or key in kt['birlestir']
                or any(key == anahtar(e['ad_en']) for e in sozluk[tur])):
            raise SozlukHatasi(f'{tur}: yeni ad mevcut veya ayrılmış bir kavramla çakışıyor ({key})')
        if (h in kullanilan[tur] or dogrulama_karari(a['dogrulama'])[0] != 'kabul'
                or not kanittaki_bicimler(v['kanit_bicimi'], a['kanit_cumle'])):
            raise SozlukHatasi(f'{key}: yeni varlık için benzersiz kabul edilmiş kaynak kanıtı yok')
        ek = {c: v.get(c) for c in EK_SUTUNLAR[tur]}
        adlar = {c: v[c] for c in ('ad_en', 'ad_tr')}
        alanlar = {'anahtar': key, **adlar, 'icd10': ek.get('icd10'), 'tur': ek.get('tur')}
        kayitli = next((e for e in kt['varliklar'] if e['anahtar'] == key), None)
        if kayitli:
            vid = kayitli['id']
            if vid in varliklar[tur] or any(kayitli.get(k) != v for k, v in alanlar.items()):
                raise SozlukHatasi(f'{key}: kayıtlı kimlik veya adlar kurtarma kararıyla çakışıyor')
        else:
            vid = max([kt['son_id'], *varliklar[tur], *(e['id'] for e in kt['varliklar'])]) + 1
            kt['varliklar'].append({'id': vid, **alanlar})
            kt['son_id'] = vid
        row = {SOZLUK_TABLOLARI[tur]: vid, **adlar, **ek, 'kaynak_adaylar': [h],
               'yuzey_bicimleri': [v['kanit_bicimi']]}
        sozluk[tur].append(row)
        varliklar[tur][vid] = row
        kullanilan[tur].add(h)
        yeni[tur, key] = (vid, a['document_id'])

    onceki_satirlar = {(t, r['makale_id'], r['satir_no']): r for t, rs in onceki['satirlar'].items() for r in rs}
    eslesmeler, bekleyen, gorulen = [], [], set()
    for karar in kararlar['adaylar']:
        h = karar['satir_hash']
        a = by_hash[h]
        c = a['aday']
        tablo = eksik.get(h)
        tur = KENDI_VARLIK.get(tablo)
        if not tur or h in gorulen or dogrulama_karari(a['dogrulama'])[0] != 'kabul':
            raise SozlukHatasi(f'{h}: tekil ve kabul edilmiş bir eşleşmeyen aday gerekli')
        gorulen.add(h)
        hedefler = set()
        for b in karar['bilesenler']:
            bicim = b['kanit_bicimi']
            kosul = b.get('kosul', '')
            makale = a['makale_id']
            kapsam = b.get('olumsuzluk', 'olumlu')
            if a['sozluk_turu'] != tur or not makale or kapsam not in {'olumlu', 'olumsuz', 'dışlama ölçütü'}:
                raise SozlukHatasi(f'{h}: hedef, makale veya olumsuzluk kapsamı geçersiz')
            if not kanittaki_bicimler(bicim, c['kanit_cumle']) or (kosul and kosul not in c['kanit_cumle']):
                raise SozlukHatasi(f'{h}: bileşen veya koşul kayıtlı kanıtta yok')
            tanim = b.get('belge_tanimi')
            if tanim and tanim['metin'] not in sayfalar.get(a['document_id'], {}).get(tanim['sayfa'], ''):
                raise SozlukHatasi(f'{h}: belge içi açık tanım sayfada bulunamadı')
            vid = b.get('sozluk_id')
            if 'yeni_ad' in b and not b.get('bekletme_nedeni'):
                vid, doc = yeni[tur, anahtar(b['yeni_ad'])]
                if doc != a['document_id']:
                    raise SozlukHatasi(f'{h}: yeni varlığın kaynak kanıtı başka belgede')
            hedef = vid if vid is not None else b['yeni_ad']
            if hedef in hedefler:
                raise SozlukHatasi(f'{h}: aynı bileşen tekrar ediyor ({hedef})')
            hedefler.add(hedef)
            durum = 'potansiyel'
            if vid is None:
                durum = 'beklemede'
            elif kapsam == 'olumsuz':
                durum = 'olumsuz_denetim'
            else:
                row = varliklar[tur][vid]
                if anahtar(row['ad_en']) in kayit[tur]['reddet']:
                    raise SozlukHatasi(f'{h}: reddedilmiş varlığa eşleşme')
                mevcutlar = [
                    r['satir_no'] for (t, m, _), r in onceki_satirlar.items()
                    if (t, m) == (tablo, makale) and r[SOZLUK_TABLOLARI[tur]] == vid
                    and (r['kanit_cumle'] == c['kanit_cumle']
                         or (tablo == 'hastalik_semptom' and b.get('hastalik_id') is not None
                             and r['hastalik_id'] == b['hastalik_id']))
                ]
                if mevcutlar:
                    durum = 'mevcut_iliski'
                if b.get('sozluge_ekle'):
                    if len(karar['bilesenler']) != 1 or h in kullanilan[tur] or durum != 'potansiyel':
                        raise SozlukHatasi(f'{h}: doğrudan sözlük eşleşmesi tekil olmalı')
                    row['kaynak_adaylar'].append(h)
                    kullanilan[tur].add(h)
                    if bicim not in row['yuzey_bicimleri']:
                        row['yuzey_bicimleri'].append(bicim)
            hedef_liste = bekleyen if vid is None else eslesmeler
            hedef_liste.append({**b, 'satir_hash': h, 'makale_id': makale, 'document_id': a['document_id'],
                                'hedef_tablo': tablo, 'sozluk_turu': tur, 'sozluk_id': vid, 'durum': durum,
                                'olumsuzluk': kapsam, 'kosul': kosul or None, 'baglam': c['baglam'],
                                'aday_metni': c['klinik_bilgi_en'], 'kanit_cumle': c['kanit_cumle'],
                                'sayfa': c['sayfa'], 'sayfa_bitis': c.get('sayfa_bitis') or c['sayfa'],
                                'mevcut_satir_no': mevcutlar if durum == 'mevcut_iliski' else []})
    hatalar = sozluk_dogrula(sozluk, icd, by_hash) + kayit_denetle(kayit, icd)
    if hatalar:
        raise SozlukHatasi('; '.join(hatalar))
    return sozluk, kayit, {'bicim': 'normal-sozluk-kurtarma-eslesme-v1', 'eslesmeler': eslesmeler,
                           'bekleyen_bilesenler': bekleyen}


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
    r = sub.add_parser('kurtar', help='incelenmiş kurtarma kararlarından ayrı sözlük ve eşleşme çıktıları üret')
    for ad in ('adaylar', 'sozluk', 'onceki-iliski', 'kararlar', 'cikti-dizini'):
        r.add_argument(f'--{ad}', required=True)
    r.add_argument('--kayit', default=str(KAYIT_YOLU))
    e = sub.add_parser('ek-esitle', help='sözlüğün icd10 / tur sütunlarını kayıt defterinden eşitle (denetimli)')
    e.add_argument('--sozluk', required=True)
    e.add_argument('--cikti', required=True)
    e.add_argument('--kayit', default=str(KAYIT_YOLU))
    args = p.parse_args(argv)
    try:
        if args.komut == 'ek-esitle':
            return ek_esitle(args.sozluk, args.cikti, args.kayit)
        if args.komut == 'kurtar':
            import pymupdf

            def oku(p):
                return json.loads(Path(p).read_text(encoding='utf-8'))

            adaylar = adaylari_oku(args.adaylar, makale_id_dahil=True)
            doclar = {a['document_id'] for a in adaylar}
            pdf_dizin = ROOT / 'data' / 'pdfs'
            pdfler = NS.pdf_kimlikleri(pdf_dizin)
            sayfalar = {}
            for doc in doclar:
                with pymupdf.open(pdf_dizin / pdfler[doc]) as pdf:
                    sayfalar[doc] = {n: ' '.join(p.get_text().split()) for n, p in enumerate(pdf, 1)}
            sonuc = kurtarma_kur(adaylar, oku(args.sozluk), kayit_oku(args.kayit), oku(args.onceki_iliski),
                                 oku(args.kararlar), sayfalar)
            adlar = ('sozluk_kurtarma.json', 'sozluk_kurtarma_kayit.json', 'sozluk_kurtarma_eslesme.json')
            hedefler = [Path(args.cikti_dizini) / ad for ad in adlar]
            for hedef in hedefler:
                if hedef.exists():
                    raise SozlukHatasi(f'kurtarma çıktısı zaten var: {hedef}')
            for hedef, veri in zip(hedefler, sonuc):
                _yaz(hedef, veri)
            return 0
        return kur(args.adaylar, args.cikti_dizini, args.kayit, args.kayit_guncelle, args.nihai,
                   terimler_yolu=args.terimler)
    except SozlukHatasi as exc:
        print(exc, file=sys.stderr)
        return 4


if __name__ == '__main__':
    raise SystemExit(main())
