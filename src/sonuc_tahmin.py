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
