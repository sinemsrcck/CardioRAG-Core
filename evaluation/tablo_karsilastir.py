"""Mevcut (rag) ve yeni (tablo modu) yöntemin tablo performansı karşılaştırması + bekleyen API gereksinimi (API YOK).

Salt okunur: iki çıktı kökünü, PDF sayfalarını ve (yalnız değerlendirme için) insan doğrulamalı referansı okur; hiçbir
çıktıyı, önbelleği ya da veritabanını değiştirmez. Referans hiçbir üretim adımına girdi olmaz.

Ölçüler (ikisi ayrı):
  - İŞLENME: tablo hücre parçası yapısal modelce ve / veya yanıtı alınmış bir LLM görevince işlendi mi.
  - KAPSAM: hücre parçasına bağlı en iyi kaydın durumu (kabul / bekleyen / belirsiz / ret / aday_yok).
  Eski yöntem için aynı envanter kullanılır (yapısal model yok sayılır; işlenme = eski görev sayfaları).

    python -m evaluation.tablo_karsilastir --yeni data/sonuc_cikarim/tablo_v2 --cikti <rapor.json>
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import sonuc_cikarim as C  # noqa: E402
from src import tablo_yapisi as Y  # noqa: E402

REFERANS = 'backups/uretim_gecisi/20261127_215905/yedek/kardiyo_clinical_data.sql'
KIMLIK_ALANLARI = ('kanit_cumle', 'etki_turu', 'deger', 'ci95', 'p', 'etken', 'olcut_en', 'olcu', 'hasta_grubu')


def _oku(p, varsayilan=None):
    p = Path(p)
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else varsayilan


def kimlik(k):
    return tuple(C._karsilastir(k.get(a)) if a == 'kanit_cumle' else C._sayi_anahtari(k.get(a))
                 if a in ('deger', 'ci95', 'p') else str(k.get(a) or '').casefold() for a in KIMLIK_ALANLARI)


def sayfalari_yukle(pdf_klasoru):
    from src.pilot_clinical import pdf_pages
    out = {}
    for pdf in sorted(Path(pdf_klasoru).glob('*.pdf')):
        out[C.belge_kimligi(pdf)] = pdf_pages(str(pdf))[1]
    return out


def _yapisiz(envanter):
    return [dict(t, yapi='belirsiz') for t in envanter]


def eski_muhasebe(envanter, kok, doc):
    """Eski çalıştırmanın hücre muhasebesi: kabul + ret / belirsiz kayıtları; işlenme = eski görev sayfaları."""
    klasor = Path(kok) / 'rag' / doc
    kabul = _oku(klasor / 'kayitlar.json', [])
    ret = _oku(klasor / 'reddedilenler.json', [])
    man = _oku(klasor / 'manifest.json', {})
    sayfalar = set((man.get('retrieval') or {}).get('sayfalar') or [])
    satirlar = {(s['sayfa'], Y.satir_anahtari(r['ham'])) for t in envanter for s in t['segmentler']
                for r in s['satirlar'] if s['sayfa'] in sayfalar}
    durumlu = [(k, 'kabul') for k in kabul] + [(x['kayit'], C.kayit_durumu(x)) for x in ret
                                               if isinstance(x.get('kayit'), dict) and x['kayit'].get('kanit_cumle')]
    return Y.hucre_muhasebesi(_yapisiz(envanter), durumlu, islenen_satirlar=satirlar), kabul, ret, man


def satir_kapsami(hucreler, durumlar=('kabul',)):
    """Sayısal veri satırı (en az bir sayısal parça) -> en az bir parçası verilen durumlarda mı."""
    satir = defaultdict(set)
    for h in hucreler:
        if h['tur'] == 'sayisal':
            satir[(h['tablo_id'], h['anahtar'][0], h['anahtar'][1])].add(h['durum'])
    return sum(bool(d & set(durumlar)) for d in satir.values()), len(satir)


def tablo_kapsami(hucreler):
    out = defaultdict(Counter)
    for h in hucreler:
        if h['tur'] in ('sayisal', 'nitel'):
            out[h['tablo_id']][h['durum']] += 1
            out[h['tablo_id']]['_toplam'] += 1
    return {t: dict(c) for t, c in out.items()}


def eski_kabul_durumu(eski_kabul, yeni_kabul, yeni_ret):
    """Eski kabul edilmiş tablo kayıtlarının yeni çalıştırmadaki durumu."""
    yk = Counter(kimlik(k) for k in yeni_kabul)
    yr = {}
    for x in yeni_ret:
        k = x.get('kayit')
        if isinstance(k, dict) and k.get('kanit_cumle'):
            yr.setdefault(kimlik(k), x)
    out, ornek = Counter(), []
    for k in eski_kabul:
        if k.get('kanit_turu') != 'tablo':
            continue
        a = kimlik(k)
        if yk[a]:
            yk[a] -= 1
            out['kabul_ayni'] += 1
        elif a in yr:
            out[f"yeni_{C.kayit_durumu(yr[a])}:{yr[a]['neden'].split(':')[0]}"] += 1
            ornek.append({'kanit': k['kanit_cumle'][:120], 'deger': k.get('deger'), 'neden': yr[a]['neden'][:160]})
        else:
            out['yeni_ciktida_yok'] += 1
            ornek.append({'kanit': k['kanit_cumle'][:120], 'deger': k.get('deger'), 'neden': 'yok'})
    return dict(out), ornek[:20]


def referans_degerlendirmesi(sayfalar, eski, yeni_kabul, yeni_bekleyen, referans_yolu):
    """Yalnız değerlendirme: tablo referanslarından kaçının eşleştiği (eski kabul / yeni kabul / yeni kabul + bekleyen
    üst sınırı). Eşleştirme sonuc_degerlendir.eslestir ile (değer ya da p uyumu gerekir)."""
    from evaluation import sonuc_degerlendir as E
    if not Path(referans_yolu).exists():
        return None
    ref = E.referans_oku(referans_yolu)
    kb = E.kaynak_belge_eslesmesi(ref, sayfalar)
    tablo_ref = [r for r in ref if E._tablo_ref(r) and kb.get(r['source'])]

    def say(kayitlar):
        esl = E.eslestir(tablo_ref, kayitlar, kb)
        return sum(k is not None for _, _, k in esl), [r for r, _, k in esl if k is None]

    out = {'tablo_referansi': len(tablo_ref)}
    for ad, kayitlar in (('eski_kabul', eski), ('yeni_kabul', yeni_kabul),
                         ('yeni_kabul_arti_bekleyen_ust_sinir', yeni_kabul + yeni_bekleyen)):
        n, kacan = say(kayitlar)
        out[ad] = n
        out[ad + '_kacan'] = [{'finding': r['finding'][:70], 'istatistik': (r.get('statistical_result') or '')[:60],
                               'kanit': (r.get('evidence') or '')[:40]} for r in kacan]
    return out


def karsilastir(eski_kok, yeni_kok, pdf_klasoru, referans_yolu=REFERANS, onbellek_kok=None):
    sayfalar = sayfalari_yukle(pdf_klasoru)
    rapor = {'belgeler': [], 'toplam': {}}
    top = Counter()
    eski_tum, yeni_kabul_tum, yeni_bekleyen_tum = [], [], []
    durum_top, ornekler = Counter(), []
    for doc, pages in sorted(sayfalar.items()):
        yk = Path(yeni_kok) / 'rag' / doc
        if not (yk / 'manifest.json').exists():
            continue
        env = Y.tablo_envanteri(pages)
        (e_hucre, e_ozet), e_kabul, e_ret, e_man = eski_muhasebe(env, eski_kok, doc)
        y_mu = _oku(yk / 'tablo_muhasebesi.json')
        y_hucre, y_ozet = y_mu['hucreler'], y_mu['ozet']
        y_kabul = _oku(yk / 'kayitlar.json', [])
        y_ret = _oku(yk / 'reddedilenler.json', [])
        y_man = _oku(yk / 'manifest.json', {})
        durum, ornek = eski_kabul_durumu(e_kabul, y_kabul, y_ret)
        durum_top.update(durum)
        ornekler += ornek
        bekleyen = [x['kayit'] for x in y_ret if C.kayit_durumu(x) == 'bekleyen' and isinstance(x.get('kayit'), dict)
                    and x['kayit'].get('kanit_turu') == 'tablo']
        belirsiz = [x for x in y_ret if C.kayit_durumu(x) == 'belirsiz' and isinstance(x.get('kayit'), dict)
                    and x['kayit'].get('kanit_turu') == 'tablo']
        kabul_hucre = {tuple(h['anahtar']) for h in y_hucre if h['durum'] == 'kabul'}
        kurtarilabilir = [k for k in bekleyen if (k.get('hucre') or {}).get('deger')
                          and tuple(k['hucre']['deger']) not in kabul_hucre]
        e_sr, n_sr = satir_kapsami(e_hucre)
        y_sr, _ = satir_kapsami(y_hucre)
        y_sr_b, _ = satir_kapsami(y_hucre, ('kabul', 'bekleyen'))
        d = {'makale_id': y_man.get('makale_id'), 'document_id': doc,
             'tablolar': Y.envanter_ozeti(env),
             'eski': {'kapsam': e_ozet['kapsam'], 'islenme': e_ozet['islenme'], 'kabul_orani': e_ozet['kabul_orani'],
                      'tablo': tablo_kapsami(e_hucre),
                      'tablo_kabul_kaydi': sum(k.get('kanit_turu') == 'tablo' for k in e_kabul),
                      'gorev': e_man.get('gorev')},
             'yeni': {'kapsam': y_ozet['kapsam'], 'islenme': y_ozet['islenme'], 'kabul_orani': y_ozet['kabul_orani'],
                      'kabul_veya_bekleyen_orani': y_ozet['kabul_veya_bekleyen_orani'], 'tablo': tablo_kapsami(y_hucre),
                      'tablo_kabul_kaydi': sum(k.get('kanit_turu') == 'tablo' for k in y_kabul),
                      'kabul_sinif': y_ozet['kabul_sinif'], 'gorev': y_man.get('gorev'),
                      'uzlastirma': (y_man.get('tablo') or {}).get('uzlastirma'),
                      'bekleyen_tablo_kaydi': dict(Counter(f"{k.get('kaynak')}|{k.get('bilgi_sinifi')}"
                                                           for k in bekleyen)),
                      'kurtarilabilir_aday': len(kurtarilabilir),
                      'kurtarilabilir_sinif': dict(Counter(k.get('bilgi_sinifi') for k in kurtarilabilir)),
                      'belirsiz_tablo_kaydi': dict(Counter(x['neden'].split(':')[0] for x in belirsiz))},
             'sayisal_satir': {'toplam': n_sr, 'eski_kabul': e_sr, 'yeni_kabul': y_sr, 'yeni_kabul_veya_bekleyen': y_sr_b},
             'eski_kabul_durumu': durum}
        rapor['belgeler'].append(d)
        top.update({'tablo': len(env), 'yapisal_tablo': sum(t['yapi'] != 'belirsiz' for t in env),
                    'sayisal_satir': n_sr, 'eski_satir_kabul': e_sr, 'yeni_satir_kabul': y_sr,
                    'yeni_satir_kabul_veya_bekleyen': y_sr_b, 'hucre_parcasi': y_ozet['hucre_parcasi'],
                    'eski_hucre_kabul': e_ozet['kapsam'].get('kabul', 0),
                    'yeni_hucre_kabul': y_ozet['kapsam'].get('kabul', 0),
                    'yeni_hucre_bekleyen': y_ozet['kapsam'].get('bekleyen', 0),
                    'yeni_hucre_belirsiz': y_ozet['kapsam'].get('belirsiz', 0),
                    'yeni_hucre_ret': y_ozet['kapsam'].get('ret', 0),
                    'yeni_hucre_aday_yok': y_ozet['kapsam'].get('aday_yok', 0),
                    'yeni_hucre_bekleyen_gorev': y_ozet['kapsam'].get('bekleyen_gorev', 0),
                    'eski_tablo_kabul_kaydi': d['eski']['tablo_kabul_kaydi'],
                    'yeni_tablo_kabul_kaydi': d['yeni']['tablo_kabul_kaydi'],
                    'kurtarilabilir_aday': len(kurtarilabilir), 'belirsiz_tablo_kaydi': len(belirsiz),
                    'bekleyen_tablo_kaydi': len(bekleyen)})
        for x in y_ozet['islenme']:
            top['islenme_' + x] += y_ozet['islenme'][x]
        for x in e_ozet['islenme']:
            top['eski_islenme_' + x] += e_ozet['islenme'][x]
        eski_tum += e_kabul
        yeni_kabul_tum += y_kabul
        yeni_bekleyen_tum += [x['kayit'] for x in y_ret if C.kayit_durumu(x) == 'bekleyen'
                              and isinstance(x.get('kayit'), dict) and x['kayit'].get('makale_id')]
    rapor['toplam'] = dict(top)
    rapor['eski_kabul_tablo_kayitlari_durumu'] = dict(durum_top)
    rapor['eski_kabul_degisen_ornekler'] = ornekler
    rapor['referans_yalniz_degerlendirme'] = referans_degerlendirmesi(sayfalar, eski_tum, yeni_kabul_tum,
                                                                      yeni_bekleyen_tum, referans_yolu)
    from src.sonuc_tahmin import tablo_tahmini
    rapor['api_gereksinimi'] = tablo_tahmini(yeni_kok, onbellek_kok or eski_kok)
    return rapor


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--eski', default='data/sonuc_cikarim')
    ap.add_argument('--yeni', default=str(C.TABLO_CIKTI_KOK))
    ap.add_argument('--onbellek-kok', default='data/sonuc_cikarim')
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--referans', default=REFERANS)
    ap.add_argument('--cikti')
    args = ap.parse_args(argv)
    rapor = karsilastir(args.eski, args.yeni, args.pdf_klasoru, args.referans, args.onbellek_kok)
    metin = json.dumps(rapor, ensure_ascii=False, indent=1, default=str)
    if args.cikti:
        Path(args.cikti).write_text(metin, encoding='utf-8')
    print(json.dumps({k: rapor[k] for k in ('toplam', 'eski_kabul_tablo_kayitlari_durumu')}, ensure_ascii=False,
                     indent=1))
    return rapor


if __name__ == '__main__':
    main()
