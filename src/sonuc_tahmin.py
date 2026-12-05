"""Yeni istemle RAG çalıştırmasının API çağrı / token / maliyet / süre tahmini (API ÇAĞRISI YOK).

Kesin olanlar: görev sayısı (gerçek görev planı: retrieval + tablo sayfaları + sayfa bölme), her isteğin metni
(istem + payload, ek bağlam dahil), önbellekte hazır görevler (yeni istemin anahtarıyla), yeniden kullanılan retrieval.
Tahmin olanlar:
  - token: tokenizer yerel değil -> karakter / KARAKTER_TOKEN (İngilizce + markdown tablo ortalaması), ±%20.
  - çıktı: görev başına beklenen bulgu sayısı = sayfadaki ayrıştırıcı öğeleri + önceki aday kümesinde o sayfadaki
    klinik sonuç adayı (yalnız sayım; içerik kullanılmaz) ; bulgu başına token = (kanıt uzunluğu + alan iskeleti).
    Alt / üst sınır: x1.0 / x1.6 (LLM'in ayrıntı ve tekrar payı). Muhakeme tokenı ücretlendiren modelde ek maliyet olur.
  - çeviri: kayıt terimlerinden sabit / kısaltma / sözlük / önbellekte olmayanlar; PAKET terim / çağrı.
  - süre: çağrı / paralel x çağrı gecikmesi (varsayım aralığı; gerçek gecikme ilk çağrılarla ölçülmeli).
  - maliyet: fiyat verilirse (USD / 1M token); verilmezse null (fiyat uydurulmaz).
"""
import json
import math
from collections import Counter
from pathlib import Path

KARAKTER_TOKEN = 3.6
BULGU_ISKELETI_KARAKTER = 320
GECIKME_SN = (15, 45)


def token(metin):
    return math.ceil(len(metin) / KARAKTER_TOKEN)


def onceki_aday_sayilari(yol='data/normal/rag_kabul_adaylar.json'):
    """{(document_id, sayfa): klinik sonuç aday sayısı} ve ortalama kanıt uzunluğu. Yalnız sayım."""
    p = Path(yol)
    if not p.exists():
        return {}, 200
    data = json.loads(p.read_text(encoding='utf-8'))
    say, uzunluk = Counter(), []
    for a in data.get('adaylar', []):
        if a.get('bilgi_turu') == 'klinik_sonuc':
            say[(a['document_id'], a['aday'].get('sayfa'))] += 1
            uzunluk.append(len(a['aday'].get('kanit_cumle') or ''))
    return say, (sum(uzunluk) / len(uzunluk) if uzunluk else 200)


def tahmin_et(pdfler, eslesme, model, *, cikti_kok='data/sonuc_cikarim', yeniden_sirala=None, sozluk=None,
              paralel=3, fiyat_girdi=None, fiyat_cikti=None, belge_yukleyici=None):
    from src import sonuc_cikarim as C
    from src import sonuc_istatistik as I
    from src import sonuc_olcut_tr as TR
    belge_yukleyici = belge_yukleyici or (lambda pdf: C.belge_yukle(pdf, eslesme))
    onceki, kanit_ort = onceki_aday_sayilari()
    cevirmen = TR.Cevirmen(sozluk, Path(cikti_kok) / 'ceviri_onbellek.jsonl')
    belgeler, terimler = [], set()
    top = Counter()
    for pdf in pdfler:
        b = belge_yukleyici(pdf)
        gorevler, retrieval = C.belge_plani(b, yeniden_sirala)
        onbellek = C.Onbellek(Path(cikti_kok) / 'rag' / b['document_id'] / 'llm_onbellek.jsonl')
        girdi = cikti_alt = hazir = 0
        sayfa_gorev = Counter(g['sayfa'] for g in gorevler)
        for g in gorevler:
            system, payload = C.istek(g)
            if onbellek.get(C.Onbellek.anahtar(model, system, payload)) is not None:
                hazir += 1
                continue
            girdi += token(system) + token(json.dumps(payload, ensure_ascii=False))
            ayr = [o for blok in I.tablo_bloklari(g['page_excerpt']) for o in I.ayristir_tablo(blok)]
            bulgu = len(ayr) + onceki.get((b['document_id'], g['sayfa']), 0) / sayfa_gorev[g['sayfa']]
            cikti_alt += math.ceil(bulgu * (kanit_ort + BULGU_ISKELETI_KARAKTER) / KARAKTER_TOKEN) + 20
            for o in ayr:
                terimler.update(t for t in (o.get('etken'), o.get('olcu')) if t)
        cagri = len(gorevler) - hazir
        belgeler.append({'pdf': b['pdf'], 'makale_id': b.get('makale_id'), 'sayfa': len(b['pages']),
                         'gorev': len(gorevler), 'gorev_sayfalari': retrieval.get('sayfalar'),
                         'onbellekte_hazir': hazir, 'api_cagrisi': cagri,
                         'retrieval_yeniden_kullanilan_sorgu': len(retrieval.get('yeniden_kullanilan_sorgu', [])),
                         'retrieval_hesaplanan_sorgu': len(retrieval.get('hesaplanan_sorgu', [])),
                         'girdi_token': girdi, 'cikti_token_alt': cikti_alt,
                         'cikti_token_ust': math.ceil(cikti_alt * 1.6)})
        top.update({'gorev': len(gorevler), 'api_cagrisi': cagri, 'girdi_token': girdi, 'cikti_token_alt': cikti_alt,
                    'cikti_token_ust': math.ceil(cikti_alt * 1.6)})
    # Çeviri: tablo terimleri kesin; metin bulgularının terimleri (etken + sonuç ölçütü) bulgu başına ~1.5 yeni terim.
    metin_bulgu = sum(onceki.values())
    eksik = len(cevirmen.eksikler(terimler, model)) + math.ceil(metin_bulgu * 1.5 * 0.6)
    ceviri_cagri = math.ceil(eksik / TR.PAKET)
    ceviri_girdi = ceviri_cagri * (token(TR.CEVIRI_SYSTEM) + 40 * 12)
    ceviri_cikti = ceviri_cagri * 40 * 18
    toplam_cagri = top['api_cagrisi'] + ceviri_cagri
    girdi = top['girdi_token'] + ceviri_girdi
    cikti = (top['cikti_token_alt'] + ceviri_cikti, top['cikti_token_ust'] + ceviri_cikti)

    def maliyet(g, c):
        if fiyat_girdi is None or fiyat_cikti is None:
            return None
        return round(g / 1e6 * fiyat_girdi + c / 1e6 * fiyat_cikti, 4)

    return {
        'model': model, 'paralel': paralel, 'belgeler': belgeler,
        'cikarim': dict(top), 'ceviri': {'eksik_terim_tahmini': eksik, 'api_cagrisi': ceviri_cagri,
                                         'girdi_token': ceviri_girdi, 'cikti_token': ceviri_cikti},
        'toplam': {'api_cagrisi': toplam_cagri, 'girdi_token': girdi, 'girdi_token_aralik_20': [
            math.floor(girdi * 0.8), math.ceil(girdi * 1.2)], 'cikti_token_aralik': list(cikti),
                   'maliyet_usd_aralik': [maliyet(girdi * 0.8, cikti[0]), maliyet(girdi * 1.2, cikti[1])],
                   'sure_dk_aralik': [round(math.ceil(toplam_cagri / paralel) * s / 60, 1) for s in GECIKME_SN]},
        'varsayimlar': {'karakter_token': KARAKTER_TOKEN, 'cikti_carpani_ust': 1.6, 'gecikme_sn': GECIKME_SN,
                        'fiyat_usd_1m': {'girdi': fiyat_girdi, 'cikti': fiyat_cikti},
                        'not': 'Önerilen --max-calls bütçesi: toplam çağrı + yeniden deneme payı (%15).'},
        'onerilen_max_calls': math.ceil(toplam_cagri * 1.15),
    }


# ---------------------------------------------------------------------------
# Tablo akışı: yalnız önbellek çalıştırmasının bekleyen istekleri üzerinden tahmin (API ÇAĞRISI YOK)
# ---------------------------------------------------------------------------

def _jsonl(yol):
    p = Path(yol)
    if not p.exists():
        return []
    out = []
    for satir in p.read_text(encoding='utf-8').splitlines():
        try:
            out.append(json.loads(satir))
        except ValueError:
            continue
    return out


def onbellek_ortalamalari(onbellek_kok):
    """Önbellekteki yanıt boyları (karakter) ve görev başına bulgu sayısı: çıktı / yeni aday tahmini için."""
    cik, bulgu = [], []
    for f in Path(onbellek_kok).glob('rag/*/llm_onbellek.jsonl'):
        for r in _jsonl(f):
            if isinstance(r.get('findings'), list):
                cik.append(len(json.dumps(r['findings'], ensure_ascii=False)))
                bulgu.append(len(r['findings']))
    dog, rev = [], []
    for r in _jsonl(Path(onbellek_kok) / 'dogrulayici_onbellek.jsonl'):
        (rev if r.get('tur') == 'revizyon' else dog).append(len(json.dumps(r.get('sonuc'), ensure_ascii=False)))
    ort = lambda x, v: sum(x) / len(x) if x else v  # noqa: E731
    return {'cikarim': ort(cik, 4000), 'dogrulama': ort(dog, 250), 'revizyon': ort(rev, 400),
            'gorev_basina_bulgu': ort(bulgu, 8)}


def revizyon_orani(onbellek_kok):
    """Önceki çalıştırmalarda doğrulanan adayların revizyona giden payı (manifest 'dogrulama' sayımları)."""
    top = Counter()
    for m in Path(onbellek_kok).glob('rag/*/manifest.json'):
        try:
            d = json.loads(m.read_text(encoding='utf-8')).get('dogrulama') or {}
        except ValueError:
            continue
        rn = d.get('ret_nedeni') or {}
        top['dogrulanan'] += sum(d.get(a, 0) for a in ('otomatik_kabul', 'revizyonla_kurtarilan', 'reddedilen',
                                                         'belirsiz'))
        top['revize'] += d.get('revizyonla_kurtarilan', 0) + d.get('belirsiz', 0) + sum(
            v for k, v in rn.items() if k.startswith(('revizyon_sonrasi', 'revizyon_deterministik')))
    return top['revize'] / top['dogrulanan'] if top['dogrulanan'] else 0.3


def tablo_tahmini(cikti_kok, onbellek_kok, *, fiyat_girdi=None, fiyat_cikti=None, paralel=3):
    """Tablo akışının (yalnız önbellek çalıştırması sonrası) kalan API ihtiyacı. Kesin: bekleyen çıkarım görevi,
    doğrulayıcı adayı (istem türüne göre), bekleyen revizyon, çevrilecek terim ve istek metin uzunlukları. Tahmin:
    revizyon oranı (önceki çalıştırma; yapısal hücre değeri tartışmalı kayıt revizyona gitmediği için üst sınır),
    tamamlama (bekleyen sayfa başına 1–2 görev), yeni çıkarım görevlerinin getireceği aday (önbellek ortalaması), koşullu
    çeviri ve yedekler (yalnız birincil kayıt reddedilirse)."""
    ort = onbellek_ortalamalari(onbellek_kok)
    r = revizyon_orani(onbellek_kok)
    top, belgeler = Counter(), []
    for f in sorted(Path(cikti_kok).glob('rag/*/bekleyen_istekler.json')):
        b = json.loads(f.read_text(encoding='utf-8'))
        mp = f.parent / 'manifest.json'
        man = json.loads(mp.read_text(encoding='utf-8')) if mp.exists() else {}
        sk, paket = b['sistem_karakter'], b['paket']
        d = {'makale_id': man.get('makale_id'), 'document_id': f.parent.name}
        d['cikarim_gorevi'] = len(b['cikarim'])
        d['cikarim_cagrisi'] = d['cikarim_gorevi']
        d['cikarim_girdi_token'] = math.ceil(sum(x['girdi_karakter'] for x in b['cikarim']) / KARAKTER_TOKEN)
        d['cikarim_cikti_token'] = math.ceil(d['cikarim_gorevi'] * ort['cikarim'] / KARAKTER_TOKEN)
        n_tam = len(b['tamamlama_bekleyen_sayfa'])
        d['tamamlama_gorevi_aralik'] = [n_tam, 2 * n_tam]
        yeni_aday = math.ceil((d['cikarim_gorevi'] + n_tam) * ort['gorev_basina_bulgu'])
        d['yeni_cikarim_adayi_tahmini'] = yeni_aday
        for istem in ('genel', 'sinif'):
            ad = [x for x in b['dogrulama'] if x.get('istem', 'genel') == istem]
            cagri = math.ceil(len(ad) / paket['dogrulama']) if ad else 0
            sistem = sk['sinif_dogrulama'] if istem == 'sinif' else sk['dogrulama']
            d[f'dogrulama_adayi_{istem}'] = len(ad)
            d[f'dogrulama_cagrisi_{istem}'] = cagri
            d[f'dogrulama_girdi_token_{istem}'] = math.ceil((cagri * sistem + sum(x['girdi_karakter'] for x in ad))
                                                            / KARAKTER_TOKEN)
        n_dog = d['dogrulama_adayi_genel'] + d['dogrulama_adayi_sinif']
        d['dogrulama_cikti_token'] = math.ceil(n_dog * ort['dogrulama'] / KARAKTER_TOKEN)
        ort_aday = (sum(x['girdi_karakter'] for x in b['dogrulama']) / n_dog) if n_dog else 1500
        rev_n = len(b.get('revizyon', [])) + math.ceil((n_dog + yeni_aday) * r)
        rev_cagri = math.ceil(rev_n / paket['dogrulama']) if rev_n else 0
        d['revizyon_adayi_ust'] = rev_n
        d['revizyon_ve_yeniden_dogrulama_cagrisi_ust'] = 2 * rev_cagri
        d['revizyon_girdi_token_ust'] = math.ceil((rev_cagri * (sk['revizyon'] + sk['dogrulama'])
                                                   + rev_n * (2 * ort_aday + 900)) / KARAKTER_TOKEN)
        d['revizyon_cikti_token_ust'] = math.ceil(rev_n * (ort['revizyon'] + ort['dogrulama']) / KARAKTER_TOKEN)
        yeni_dog_cagri = math.ceil(yeni_aday / paket['dogrulama']) if yeni_aday else 0
        d['yeni_aday_dogrulama_cagrisi'] = yeni_dog_cagri
        d['yeni_aday_dogrulama_girdi_token'] = math.ceil((yeni_dog_cagri * sk['dogrulama'] + yeni_aday * ort_aday)
                                                         / KARAKTER_TOKEN)
        d['ceviri_terimi'] = len(b['ceviri_terimleri'])
        d['kosullu_ceviri_terimi'] = len(b.get('ceviri_terimleri_kosullu', []))
        d['ceviri_cagrisi_aralik'] = [math.ceil(d['ceviri_terimi'] / paket['ceviri']) if d['ceviri_terimi'] else 0,
                                      math.ceil((d['ceviri_terimi'] + d['kosullu_ceviri_terimi']) / paket['ceviri'])
                                      if d['ceviri_terimi'] + d['kosullu_ceviri_terimi'] else 0]
        d['ceviri_girdi_token_ust'] = math.ceil(d['ceviri_cagrisi_aralik'][1] * sk['ceviri'] / KARAKTER_TOKEN) + \
            (d['ceviri_terimi'] + d['kosullu_ceviri_terimi']) * 12
        d['ceviri_cikti_token_ust'] = (d['ceviri_terimi'] + d['kosullu_ceviri_terimi']) * 18
        uz = (man.get('tablo') or {}).get('uzlastirma') or {}
        d['kosullu_yedek_adayi_ust'] = max(0, uz.get('yapisal_aday_yedek', 0) - uz.get('yedek_dogrulamaya_giden', 0))
        belgeler.append(d)
        for k, v in d.items():
            if isinstance(v, (int, float)):
                top[k] += v
            elif isinstance(v, list) and len(v) == 2:
                top[k + '_alt'] += v[0]
                top[k + '_ust'] += v[1]
    dog_cagri = top['dogrulama_cagrisi_genel'] + top['dogrulama_cagrisi_sinif']
    kesin_cagri = top['cikarim_cagrisi'] + dog_cagri + top['ceviri_cagrisi_aralik_alt']
    yedek_cagri = math.ceil(top['kosullu_yedek_adayi_ust'] / 10)
    ust_cagri = (kesin_cagri + top['tamamlama_gorevi_aralik_ust'] + top['yeni_aday_dogrulama_cagrisi']
                 + top['revizyon_ve_yeniden_dogrulama_cagrisi_ust'] + yedek_cagri
                 + top['ceviri_cagrisi_aralik_ust'] - top['ceviri_cagrisi_aralik_alt'])
    tam_girdi = 1700 + 3000                                  # tamamlama görevi: istem + kısa sayfa parçası (ortalama)
    girdi_alt = (top['cikarim_girdi_token'] + top['dogrulama_girdi_token_genel'] + top['dogrulama_girdi_token_sinif'])
    girdi_ust = (girdi_alt + top['tamamlama_gorevi_aralik_ust'] * tam_girdi + top['yeni_aday_dogrulama_girdi_token']
                 + top['revizyon_girdi_token_ust'] + top['ceviri_girdi_token_ust']
                 + math.ceil(top['kosullu_yedek_adayi_ust'] * 1500 / KARAKTER_TOKEN))
    cikti_alt = top['cikarim_cikti_token'] + top['dogrulama_cikti_token']
    cikti_ust = (cikti_alt + math.ceil((top['tamamlama_gorevi_aralik_ust'] * ort['cikarim'] + top[
        'yeni_cikarim_adayi_tahmini'] * ort['dogrulama']) / KARAKTER_TOKEN) + top['revizyon_cikti_token_ust']
        + top['ceviri_cikti_token_ust'])
    maliyet = None
    if fiyat_girdi is not None and fiyat_cikti is not None:
        maliyet = [round(girdi_alt / 1e6 * fiyat_girdi + cikti_alt / 1e6 * fiyat_cikti, 4),
                   round(girdi_ust * 1.2 / 1e6 * fiyat_girdi + cikti_ust / 1e6 * fiyat_cikti, 4)]
    return {'belgeler': belgeler, 'toplam': {
        'kesin': {'cikarim_gorevi': top['cikarim_gorevi'], 'dogrulama_adayi_genel': top['dogrulama_adayi_genel'],
                  'dogrulama_adayi_sinif': top['dogrulama_adayi_sinif'], 'ceviri_terimi': top['ceviri_terimi'],
                  'kosullu_ceviri_terimi': top['kosullu_ceviri_terimi'],
                  'kesin_api_cagrisi': kesin_cagri},
        'api_cagrisi_aralik': [kesin_cagri, ust_cagri],
        'girdi_token_aralik': [math.floor(girdi_alt * 0.8), math.ceil(girdi_ust * 1.2)],
        'cikti_token_aralik': [cikti_alt, math.ceil(cikti_ust * 1.6)],
        'maliyet_usd_aralik': maliyet,
        'sure_dk_aralik': [round(kesin_cagri / max(1, paralel) * GECIKME_SN[0] / 60, 1),
                           round(ust_cagri / max(1, paralel) * GECIKME_SN[1] / 60, 1)]},
        'varsayimlar': {'karakter_token': KARAKTER_TOKEN, 'revizyon_orani': round(r, 3),
                        'yanit_ortalama_karakter': {k: round(v) for k, v in ort.items() if k != 'gorev_basina_bulgu'},
                        'gorev_basina_bulgu': round(ort['gorev_basina_bulgu'], 1),
                        'tamamlama': 'bekleyen sayfa başına 1–2 görev',
                        'revizyon': 'üst sınır; yapısal hücre değeri tartışmalı kayıt revizyona gitmez',
                        'ceviri': 'kesin terimler + yalnız kabul edilirse çevrilecek koşullu terimler',
                        'yedek': 'yalnız birincil kaydı reddedilirse doğrulanır',
                        'fiyat': 'verilmezse maliyet null (uydurulmaz)'}}
