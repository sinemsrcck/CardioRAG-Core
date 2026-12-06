"""Sözlük için LLM adımları: tani/tedavi adaylarından terim seçimi ve sözlük varlıklarının Türkçe çevirisi.

Gerçek API çağrısı yalnız --api-onay ile yapılır; yoksa yalnız önbellekte olmayan çağrı sayısı raporlanır.
--max-calls aşılırsa hiç çağrı yapılmaz. Yanıtlar önbelleğe (JSONL) yazılır; aynı model + istem + girdi yeniden sorulmaz.

Kullanım (python -m src.normal_llm ...):
    terim-girdi    --adaylar <dosya> --cikti <json>
    terim-calistir --girdi <json> --cikti <json> [--api-onay] [--max-calls N] [--model M] [--onbellek <jsonl>]
    ceviri-girdi   --sozluk <sozluk_taslak.json> --cikti <json>
    ceviri-calistir --girdi <json> --cikti <json> [--api-onay] [--max-calls N] [--model M] [--onbellek <jsonl>]
    ceviri-yukle   --sonuclar <json> --kayit <yol> [--kayit-guncelle]

TKD 'X (Y değil)' denetimi (tkd_denetle) yalnız raporlar: çeviri sonucunda 'tkd', sayılarda 'tkd_uyari', yükleme
raporunda 'tkd_uyari'. Adı değiştirmez, kabulü engellemez. Sözlük geneli rapor: python -m evaluation.tkd_denetimi.
"""
import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path

from src import normal_sema as NS
from src import normal_sozluk as NSZ
from src.normal_sozluk import adaylari_oku, kayit_oku, temizle
from src.pilot_auto_extract import request_with_retry
from src.rag_klinik_cikarim import Cache

TERIM_ISTEMI = """You select the single main clinical entity of a sentence for a medical dictionary. Input: tur ("tani" = diagnostic test, method, score or diagnostic criterion; "tedavi" = drug, drug class, procedure, device, surgery or lifestyle intervention), metin, kanit (context only).
Return JSON: {"findings":[{"karar":"terim"|"yok"|"belirsiz","terim":string|null,"gerekce":string}]}
Rules:
1. terim is copied character for character from metin as one contiguous span. Never paraphrase, translate, expand abbreviations or fix spelling.
2. Use the shortest span that names the entity: no articles (a, an, the), dose, route, duration, timing, patient group, outcome or evaluative words (first-line, recommended, early). Keep an abbreviation in parentheses only if it directly follows the name.
3. karar="terim" only if metin is about exactly one entity of the given tur.
4. If two or more entities of the given tur are equally central (e.g. "AADs or catheter ablation", "ACE I, ARB"), karar="belirsiz", terim=null.
5. If metin names no specific entity of the given tur (a general statement, a disease, a result, a population, study logistics such as blood draw timing), karar="yok", terim=null.
6. A drug class or a named strategy (e.g. "oral anticoagulants", "rhythm control") is a valid entity.
7. gerekce: at most 15 English words."""

CEVIRI_ISTEMI = """You translate English cardiology terms into standard Turkish medical terminology as used in Turkish cardiology literature (Türk Kardiyoloji Derneği usage). Input: tur, ad_en, yuzey_bicimleri (context only).
Return JSON: {"findings":[{"ad_tr":string}]}
Rules:
1. Use the established Turkish medical term, not a word-by-word translation; drug names in Turkish spelling (e.g. apiksaban, varfarin).
2. Sentence case: first letter capital, the rest lowercase except abbreviations and proper names. Do not add abbreviations, explanations or parentheses that are not part of the term.
3. Follow these preferred forms: atriyal (not atrial), kalp yetersizliği (not yetmezliği), enfarktüs (not infarktüs), miyokart enfarktüsü, kılavuz (not rehber), aort darlığı (not aortik), kardiyomiyopati, ekokardiyografi, anjiyografi, perkütan koroner girişim, kalp pili."""

TERIM_TURLERI = ('tani', 'tedavi')
TERIM_KARARLARI = {'terim', 'yok', 'belirsiz'}
AD_TR_EN_UZUN = 500
COMBINING_DOT = chr(0x0307)                            # 'İ'.casefold() -> 'i' + U+0307


def istem_surumu(istem):
    return hashlib.sha256(istem.encode('utf-8')).hexdigest()[:12]


def _oku(path, bicim):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('bicim') != bicim:
        raise ValueError(f"{path}: biçim {data.get('bicim')!r}, beklenen {bicim!r}")
    return data


def _yaz(path, data):
    NSZ._yaz(path, data)


# ---------------------------------------------------------------------------
# İstemci ve çağrı katmanı
# ---------------------------------------------------------------------------

def _env_yukle():
    try:
        from dotenv import load_dotenv
    except ImportError:          # pragma: no cover - requirements.txt'de var
        return
    load_dotenv()


def varsayilan_model():
    _env_yukle()
    return os.getenv('LLM_MODEL')


def istemci_olustur():
    """abstract_translation'daki kalıp: .env (LLM_BASE_URL / LLM_API_KEY) ile OpenAI uyumlu istemci."""
    from src.rag import get_llm_client
    return get_llm_client()


def cagrilari_yap(ogeler, istem, payload_fn, model, cache, api_onay=False, max_calls=None, istemci_fabrikasi=None):
    """Her öğe için bir çağrı (önbellekte yoksa). Dönüş: (findings listesi ya da None, rapor).
    None: çağrı yapılmadı (onay yok ya da --max-calls aşıldı); rapor nedenini söyler."""
    anahtarlar = [Cache.key(model, istem, payload_fn(o)) for o in ogeler]
    eksik = [i for i, k in enumerate(anahtarlar) if cache.get(k) is None]
    rapor = {'oge': len(ogeler), 'onbellekte': len(ogeler) - len(eksik), 'cagri_gerekli': len(eksik), 'cagri_yapilan': 0}
    if eksik and not api_onay:
        rapor['durum'] = 'api_onayi_yok'
        return None, rapor
    if eksik and max_calls is not None and len(eksik) > max_calls:
        rapor['durum'] = 'max_calls_asildi'
        return None, rapor
    if eksik:
        istemci = (istemci_fabrikasi or istemci_olustur)()
        for i in eksik:
            findings = request_with_retry(istemci, model, istem, payload_fn(ogeler[i]), i)
            cache.put(anahtarlar[i], findings)
            rapor['cagri_yapilan'] += 1
    rapor['durum'] = 'tamam'
    return [cache.get(k) for k in anahtarlar], rapor


def tek_bulgu(findings):
    if isinstance(findings, list) and len(findings) == 1 and isinstance(findings[0], dict):
        return findings[0]
    return None


# ---------------------------------------------------------------------------
# 1-2. Terim
# ---------------------------------------------------------------------------

def terim_girdisi(adaylar):
    ogeler = [{'satir_hash': a['satir_hash'], 'tur': a['sozluk_turu'], 'metin': temizle(a['klinik_bilgi_en']),
               'kanit': [a['kanit_cumle'], *a.get('kanit_parcalari', [])]}
              for a in sorted(adaylar, key=lambda a: a['satir_hash']) if a['sozluk_turu'] in TERIM_TURLERI]
    sayilar = {'oge': len(ogeler), **{t: sum(1 for o in ogeler if o['tur'] == t) for t in TERIM_TURLERI}}
    return {'bicim': 'normal-terim-girdi-v1', 'istem': TERIM_ISTEMI, 'istem_surumu': istem_surumu(TERIM_ISTEMI),
            'sayilar': sayilar, 'ogeler': ogeler}


def terim_payload(o):
    return {'tur': o['tur'], 'metin': o['metin'], 'kanit': o['kanit']}


def terim_denetle(o, findings):
    b = tek_bulgu(findings)
    sonuc = {'satir_hash': o['satir_hash'], 'tur': o['tur'], 'karar': None, 'terim': None, 'gerekce': None,
             'durum': 'inceleme', 'neden': None}
    if b is None:
        sonuc['neden'] = 'gecersiz_yanit'
        return sonuc
    sonuc['karar'], sonuc['gerekce'] = b.get('karar'), b.get('gerekce')
    if sonuc['karar'] not in TERIM_KARARLARI:
        sonuc['neden'] = 'gecersiz_karar'
        return sonuc
    if sonuc['karar'] != 'terim':                     # yok / belirsiz: kabul, terimsiz
        sonuc['durum'] = 'kabul'
        return sonuc
    terim = b.get('terim')
    sonuc['terim'] = terim
    if not isinstance(terim, str) or not terim.strip():
        sonuc['neden'] = 'terim_bos'
    elif terim not in o['metin']:
        sonuc['neden'] = 'metinde_birebir_yok'
    elif not any(terim.casefold() in k.casefold() for k in o['kanit'] if isinstance(k, str)):
        sonuc['neden'] = 'kanitta_yok'
    else:
        sonuc['durum'] = 'kabul'
    return sonuc


def terim_calistir(girdi, model, cache, api_onay=False, max_calls=None, istemci_fabrikasi=None):
    if girdi.get('istem_surumu') != istem_surumu(TERIM_ISTEMI):
        raise ValueError('girdi dosyasının istem_surumu güncel terim istemiyle uyuşmuyor; terim-girdi yeniden üretilmeli')
    ogeler = girdi['ogeler']
    findings, rapor = cagrilari_yap(ogeler, TERIM_ISTEMI, terim_payload, model, cache, api_onay, max_calls,
                                    istemci_fabrikasi)
    if findings is None:
        return None, rapor
    sonuclar = [terim_denetle(o, f) for o, f in zip(ogeler, findings)]
    return {'bicim': 'normal-terim-v1', 'istem_surumu': istem_surumu(TERIM_ISTEMI), 'model': model,
            'sayilar': _durum_sayilari(sonuclar), 'sonuclar': sonuclar}, rapor


# ---------------------------------------------------------------------------
# 3-5. Çeviri
# ---------------------------------------------------------------------------

def ceviri_girdisi(sozluk):
    ogeler, gorulen = [], set()
    for tur, idcol in NS.SOZLUK_TABLOLARI.items():
        for v in sorted(sozluk.get(tur) or [], key=lambda v: v[idcol]):
            if v.get('ad_tr') or (tur, v['ad_en']) in gorulen:
                continue
            gorulen.add((tur, v['ad_en']))
            ogeler.append({'tur': tur, 'id': v[idcol], 'ad_en': v['ad_en'], 'yuzey_bicimleri': v.get('yuzey_bicimleri') or []})
    return {'bicim': 'normal-ceviri-girdi-v1', 'istem': CEVIRI_ISTEMI, 'istem_surumu': istem_surumu(CEVIRI_ISTEMI),
            'sayilar': {'oge': len(ogeler), **{t: sum(1 for o in ogeler if o['tur'] == t) for t in NS.SOZLUK_TABLOLARI}},
            'ogeler': ogeler}


def ceviri_payload(o):
    return {'tur': o['tur'], 'ad_en': o['ad_en'], 'yuzey_bicimleri': o['yuzey_bicimleri']}


def tr_katla(s):
    """Harf duyarsız karşılaştırma için Türkçe uyumlu katlama: 'İ' -> 'i' (casefold i + U+0307 üretmesin)."""
    return s.replace('İ', 'i').casefold().replace(COMBINING_DOT, '')


TKD_KURAL_RE = re.compile(r'\s*(.+?)\s*\(\s*(.+?)\s+değil\s*\)\s*')
TIRE_BOSLUK_RE = re.compile(r'[\s\-‐-―]+')


def tkd_kurallari_oku(kaynak=None):
    """tkd_kurallari tablosundaki bütün kural metinleri (SQL'deki sırayla)."""
    kaynak = kaynak or NS.kaynak_oku()
    kurallar = []
    for st in kaynak['insertler'].get('tkd_kurallari', []):
        m = NS.INSERT_RE.match(st)
        cols = [c.strip(' `') for c in m.group(2).split(',')]
        kurallar += [dict(zip(cols, row)).get('kural') or '' for row in NS._degerler(m.group(3))]
    return kurallar


def tkd_kural_ayristir(kural):
    """'X (Y değil)' -> (X, Y); kalıba uymayan kural -> None."""
    k = TKD_KURAL_RE.fullmatch(kural or '')
    return (k.group(1), k.group(2)) if k else None


def tkd_yasaklari(kaynak=None):
    """tkd_kurallari'ndaki 'X (Y değil)' kurallarından yasak Y biçimleri."""
    return sorted({a[1] for k in tkd_kurallari_oku(kaynak) if (a := tkd_kural_ayristir(k))})


def _tkd_normal(s):
    return TIRE_BOSLUK_RE.sub(' ', tr_katla(s)).strip()


def tkd_denetle(ad, yasaklar):
    """Yalnız rapor: ad içinde geçen yasak Y biçimleri. Harf ve tire/boşluk duyarsız. Dönüş:
    [{'yasak', 'eslesme': 'kelime' | 'alt_dizge', 'tire_bosluk'}]. 'kelime': Y sözcük sınırlarıyla geçiyor (bağlam
    yok: 'yetmezliği' böbrek yetmezliğinde de çıkar); 'alt_dizge': ekli gerçek ihlal ('infarktüsü') ya da yanlış
    pozitif ('miyokard' ⊂ 'miyokardit') olabilir; tire_bosluk: yalnız tire/boşluk eşitlenince eşleşti
    ('ST-segment' ~ 'ST segment'). Çekimli biçimler kapsanmaz ('yetmezliği' 'yetmezlik'i yakalamaz). Hiçbiri kesin
    ihlal değildir; adı değiştirmez, engellemez."""
    if not isinstance(ad, str) or not ad.strip():
        return []
    n_ad, bulgular = _tkd_normal(ad), []
    for y in yasaklar:
        n_y = _tkd_normal(y)
        if not n_y or n_y not in n_ad:
            continue
        kelime = re.search(rf'(?<!\w){re.escape(n_y)}(?!\w)', n_ad)
        bulgular.append({'yasak': y, 'eslesme': 'kelime' if kelime else 'alt_dizge',
                         'tire_bosluk': tr_katla(y) not in tr_katla(ad)})
    return bulgular


def ceviri_denetle(ogeler, findings_listesi, yasaklar):
    """Çeviri yanıtlarının denetimi. TKD 'X (Y değil)' denetimi yalnız raporlanır (s['tkd']); durumu değiştirmez,
    ad_tr'yi düzeltmez (Sinem kararı: TKD'de yanlış pozitif üretebilecek otomatik yaptırım yok)."""
    sonuclar = []
    for o, f in zip(ogeler, findings_listesi):
        b = tek_bulgu(f)
        ad_tr = b.get('ad_tr') if b else None
        ad_tr = ad_tr.strip() if isinstance(ad_tr, str) else None
        s = {'tur': o['tur'], 'id': o['id'], 'ad_en': o['ad_en'], 'ad_tr': ad_tr or None, 'durum': 'inceleme', 'neden': None,
             'tkd': tkd_denetle(ad_tr, yasaklar)}
        if b is None:
            s['neden'] = 'gecersiz_yanit'
        elif not ad_tr:
            s['neden'] = 'ad_tr_bos'
        elif len(ad_tr) > AD_TR_EN_UZUN:
            s['neden'] = 'ad_tr_uzun'
        else:
            s['durum'] = 'kabul'
        sonuclar.append(s)
    gruplar = defaultdict(list)                       # aynı türde iki farklı ad_en aynı ad_tr'yi alamaz
    for s in sonuclar:
        if s['ad_tr']:
            gruplar[(s['tur'], tr_katla(s['ad_tr']))].append(s)
    for grup in gruplar.values():
        if len({s['ad_en'] for s in grup}) > 1:
            for s in grup:
                s['durum'] = 'inceleme'
                s['neden'] = s['neden'] or 'ad_tr_cakismasi'
    return sonuclar


def ceviri_calistir(girdi, model, cache, api_onay=False, max_calls=None, istemci_fabrikasi=None, yasaklar=None):
    if girdi.get('istem_surumu') != istem_surumu(CEVIRI_ISTEMI):
        raise ValueError('girdi dosyasının istem_surumu güncel çeviri istemiyle uyuşmuyor; ceviri-girdi yeniden üretilmeli')
    ogeler = girdi['ogeler']
    findings, rapor = cagrilari_yap(ogeler, CEVIRI_ISTEMI, ceviri_payload, model, cache, api_onay, max_calls,
                                    istemci_fabrikasi)
    if findings is None:
        return None, rapor
    sonuclar = ceviri_denetle(ogeler, findings, tkd_yasaklari() if yasaklar is None else yasaklar)
    return {'bicim': 'normal-ceviri-v1', 'istem_surumu': istem_surumu(CEVIRI_ISTEMI), 'model': model,
            'sayilar': {**_durum_sayilari(sonuclar), 'tkd_uyari': sum(1 for s in sonuclar if s['tkd'])},
            'sonuclar': sonuclar}, rapor


def ceviri_yukle(sonuclar, kayit):
    """Yalnız durum=kabul. ad_tr boşsa yazar; doluysa ve farklıysa üzerine yazmaz, raporlar. Dönüş: (kayıt, rapor).
    TKD bulgusu olan kabul satırları (yazılan, aynı kalan, korunan…) ayrıca rapor['tkd_uyari']'da listelenir; TKD
    yüklemeyi engellemez."""
    rapor = defaultdict(list)
    for s in sonuclar['sonuclar']:
        if s.get('durum') != 'kabul':
            continue
        e = next((e for e in kayit[s['tur']]['varliklar'] if e['id'] == s['id']), None)
        ref = {'tur': s['tur'], 'id': s['id'], 'ad_en': s['ad_en'], 'ad_tr': s['ad_tr']}
        if s.get('tkd'):
            rapor['tkd_uyari'].append({**ref, 'tkd': s['tkd']})
        if e is None:
            rapor['kayitta_yok'].append(ref)
        elif e.get('ad_en') != s['ad_en']:
            rapor['ad_en_uyusmuyor'].append({**ref, 'kayit_ad_en': e.get('ad_en')})
        elif not e.get('ad_tr'):
            e['ad_tr'] = s['ad_tr']
            rapor['yazildi'].append(ref)
        elif e['ad_tr'] == s['ad_tr']:
            rapor['ayni'].append(ref)
        else:
            rapor['korundu'].append({**ref, 'kayit_ad_tr': e['ad_tr']})
    return kayit, {k: rapor[k] for k in sorted(rapor)}


def _durum_sayilari(sonuclar):
    out = defaultdict(int)
    for s in sonuclar:
        out[s['durum']] += 1
        if s.get('neden'):
            out['neden: ' + s['neden']] += 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _calistir_komutu(args, girdi_bicimi, fonk, istemci_fabrikasi=None, log=print):
    girdi = _oku(args.girdi, girdi_bicimi)
    model = args.model or varsayilan_model()
    if not model:
        log('model yok: --model ya da .env LLM_MODEL gerekli')
        return 2
    cache = Cache(args.onbellek or str(args.cikti) + '.onbellek.jsonl')
    sonuc, rapor = fonk(girdi, model, cache, args.api_onay, args.max_calls, istemci_fabrikasi)
    log(json.dumps(rapor, ensure_ascii=False))
    if sonuc is None:
        return 0 if rapor['durum'] == 'api_onayi_yok' else 2
    _yaz(args.cikti, sonuc)
    log(json.dumps(sonuc['sayilar'], ensure_ascii=False))
    return 0


def main(argv=None, istemci_fabrikasi=None, log=print):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog='python -m src.normal_llm')
    sub = p.add_subparsers(dest='komut', required=True)
    tg = sub.add_parser('terim-girdi')
    tg.add_argument('--adaylar', required=True)
    tg.add_argument('--cikti', required=True)
    cg = sub.add_parser('ceviri-girdi')
    cg.add_argument('--sozluk', required=True)
    cg.add_argument('--cikti', required=True)
    for ad in ('terim-calistir', 'ceviri-calistir'):
        c = sub.add_parser(ad)
        c.add_argument('--girdi', required=True)
        c.add_argument('--cikti', required=True)
        c.add_argument('--api-onay', action='store_true')
        c.add_argument('--max-calls', type=int)
        c.add_argument('--model')
        c.add_argument('--onbellek', help='JSONL önbellek (varsayılan <cikti>.onbellek.jsonl)')
    cy = sub.add_parser('ceviri-yukle')
    cy.add_argument('--sonuclar', required=True)
    cy.add_argument('--kayit', required=True)
    cy.add_argument('--kayit-guncelle', action='store_true')
    args = p.parse_args(argv)

    if args.komut == 'terim-girdi':
        out = terim_girdisi(adaylari_oku(args.adaylar))
        _yaz(args.cikti, out)
        log(json.dumps(out['sayilar'], ensure_ascii=False))
        return 0
    if args.komut == 'ceviri-girdi':
        out = ceviri_girdisi(json.loads(Path(args.sozluk).read_text(encoding='utf-8')))
        _yaz(args.cikti, out)
        log(json.dumps(out['sayilar'], ensure_ascii=False))
        return 0
    if args.komut == 'terim-calistir':
        return _calistir_komutu(args, 'normal-terim-girdi-v1', terim_calistir, istemci_fabrikasi, log)
    if args.komut == 'ceviri-calistir':
        return _calistir_komutu(args, 'normal-ceviri-girdi-v1', ceviri_calistir, istemci_fabrikasi, log)
    kayit, rapor = ceviri_yukle(_oku(args.sonuclar, 'normal-ceviri-v1'), kayit_oku(args.kayit))
    if args.kayit_guncelle:
        _yaz(args.kayit, kayit)
    log(json.dumps({k: len(v) for k, v in rapor.items()}, ensure_ascii=False))
    for r in rapor.get('korundu', []):
        log(f"korundu: {r['tur']} {r['id']} {r['ad_en']!r}: kayıtta {r['kayit_ad_tr']!r}, öneri {r['ad_tr']!r}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
