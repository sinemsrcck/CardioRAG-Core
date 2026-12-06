"""TKD terim denetimi (yalnız rapor): ortak şemadaki 'X (Y değil)' kurallarının hepsi sözlük ad_tr'lerine uygulanır.
Değerlendirme aracı (test değil); veritabanı, API yok. Hiçbir adı değiştirmez, hiçbir şeyi engellemez; yalnız --cikti
klasörüne rapor.json ve rapor.md yazar. Bulgular 'olası'dır, kesin TKD ihlali sayılmaz (Sinem kararı: TKD'de yanlış
pozitif üretebilecek otomatik yaptırım yok).

  python -m evaluation.tkd_denetimi [--ortak-sema sql/kardiyo_tam_metin_6_normal.sql]
      [--sozluk data/normal/sozluk_guncel.json] [--cikti evaluation/reports/tkd_denetimi]

Eşleşme normal_llm.tkd_denetle ile: harf ve tire/boşluk duyarsız. 'kelime' (Y sözcük sınırlarıyla; bağlam yok),
'alt_dizge' (ekli gerçek ihlal ya da yanlış pozitif), tire_bosluk (yalnız tire/boşluk eşitlenince). Kalıba uymayan
kurallar (ör. 'anjiyografi', 'kalp pili (ekli pacemaker)') yasak biçim tanımlamadığı için denetlenmez, ayrı listelenir.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from evaluation.uc_veri_kumesi import _sha
from src import normal_sema as NS
from src.normal_llm import tkd_denetle, tkd_kural_ayristir, tkd_kurallari_oku

CIKTI = Path('evaluation/reports/tkd_denetimi')
SOZLUK_JSON = Path('data/normal/sozluk_guncel.json')
SOZLUK = ('hastalik', 'semptom', 'tani', 'tedavi')
NOTLAR = ["Eşleşmeler olasıdır, kesin ihlal sayılmaz. Hiçbir ad değiştirilmedi ya da engellenmedi.",
          "kelime: bağlam yok ('yetmezliği' böbrek yetmezliğinde de çıkar). alt_dizge: ekli gerçek ihlal "
          "('infarktüsü') ya da yanlış pozitif ('miyokard' ⊂ 'miyokardit') olabilir.",
          "Çekimler kapsanmaz: 'yetmezliği' 'yetmezlik'i, 'inflamasyon' 'inflamatuvar'ı yakalamaz."]


def _goreli(y):
    p = Path(y).resolve()
    try:
        return p.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def rapor_olustur(ortak_sql=NS.KAYNAK_SQL, sozluk_yol=SOZLUK_JSON):
    kurallar = tkd_kurallari_oku(NS.kaynak_oku(ortak_sql))
    denetlenen = [{'kural': k, 'tercih': a[0], 'yasak': a[1]} for k in kurallar if (a := tkd_kural_ayristir(k))]
    if not denetlenen:
        raise ValueError(f"{ortak_sql}: 'X (Y değil)' kalıbında kural okunamadı")
    yasaklar = sorted({d['yasak'] for d in denetlenen})
    sozluk = json.loads(Path(sozluk_yol).read_text(encoding='utf-8'))
    eslesmeler = [{'tur': tur, 'id': e[f'{tur}_id'], 'ad_tr': e.get('ad_tr'), 'ad_en': e.get('ad_en'), **b}
                  for tur in SOZLUK for e in sozluk.get(tur, []) for b in tkd_denetle(e.get('ad_tr'), yasaklar)]
    sayi = Counter(x['yasak'] for x in eslesmeler)
    for d in denetlenen:
        d['eslesme_sayisi'] = sayi[d['yasak']]
    return {'bicim': 'tkd-denetimi-v1', 'yalniz_rapor': True, 'notlar': NOTLAR,
            'girdiler': {'ortak_sema': {'yol': _goreli(ortak_sql), 'sha256': _sha(ortak_sql)},
                         'sozluk': {'yol': _goreli(sozluk_yol), 'sha256': _sha(sozluk_yol)}},
            'kural_sayisi': len(kurallar), 'denetlenen_kurallar': denetlenen,
            'denetlenmeyen_kurallar': [k for k in kurallar if not tkd_kural_ayristir(k)],
            'denetlenen_ad': sum(1 for tur in SOZLUK for e in sozluk.get(tur, []) if e.get('ad_tr')),
            'eslesmeler': eslesmeler,
            'ozet': {'eslesme': len(eslesmeler), 'eslesme_turu': dict(Counter(x['eslesme'] for x in eslesmeler)),
                     'tire_bosluk': sum(1 for x in eslesmeler if x['tire_bosluk'])}}


def markdown(r):
    st = ['# TKD terim denetimi (yalnız rapor)', ''] + [f'- {n}' for n in r['notlar']]
    st += ['', f"Ortak şema: `{r['girdiler']['ortak_sema']['yol']}` ({r['girdiler']['ortak_sema']['sha256'][:12]}…); "
               f"sözlük: `{r['girdiler']['sozluk']['yol']}` ({r['girdiler']['sozluk']['sha256'][:12]}…); "
               f"ad_tr'si dolu {r['denetlenen_ad']} ad.", '',
           f"## Denetlenen kurallar ({len(r['denetlenen_kurallar'])} / {r['kural_sayisi']})", '',
           '| kural | yasak biçim | eşleşme |', '|---|---|---|']
    st += [f"| {d['kural']} | {d['yasak']} | {d['eslesme_sayisi']} |" for d in r['denetlenen_kurallar']]
    st += ['', f"Kalıba uymadığı için denetlenmeyen ({len(r['denetlenmeyen_kurallar'])}): "
               f"{'; '.join(r['denetlenmeyen_kurallar']) or 'yok'}", '',
           f"## Eşleşmeler ({r['ozet']['eslesme']}; olası)", '',
           '| tür | id | ad_tr | ad_en | yasak | eşleşme | tire/boşluk |', '|---|---|---|---|---|---|---|']
    st += [f"| {x['tur']} | {x['id']} | {x['ad_tr']} | {x['ad_en']} | {x['yasak']} | {x['eslesme']} | "
           f"{'evet' if x['tire_bosluk'] else 'hayır'} |" for x in r['eslesmeler']]
    return '\n'.join(st) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--ortak-sema', default=NS.KAYNAK_SQL)
    ap.add_argument('--sozluk', default=str(SOZLUK_JSON))
    ap.add_argument('--cikti', default=str(CIKTI))
    a = ap.parse_args(argv)
    r = rapor_olustur(a.ortak_sema, a.sozluk)
    c = Path(a.cikti)
    c.mkdir(parents=True, exist_ok=True)
    (c / 'rapor.json').write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding='utf-8')
    (c / 'rapor.md').write_text(markdown(r), encoding='utf-8')
    print(f"denetlenen kural: {len(r['denetlenen_kurallar'])}; eşleşme: {r['ozet']['eslesme']}; rapor: {c / 'rapor.md'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
