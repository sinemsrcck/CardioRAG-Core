"""Tanımlayıcı tablo satırı (eşlik eden hastalık) kuralına aykırı bağlı sonuç satırları: salt okunur rapor.

Kural src.sonuc_baglanti.tanimlayici_satir_hastaligi: tablo kanıtlı satırın bilgi sınıfı tablo_yapisi.SONLANIM_DISI
('grup_karsilastirmasi', 'hasta_ozelligi'), değişken türü 'klinik_ozellik' ve bağlı hastalık satır etiketinde geçiyorsa
hastalik_id bağlanmaz. Bu araç bir SQL dökümündeki (ör. 2778) hastalik_id'si dolu tablo satırlarını sınıflar:
  - sınıf kaynağı: aynı satır kimliğine (sonuc_baglanti_duzeltme.satir_kimligi) sahip Phase 1 kaydı (bilgi_sinifi,
    degisken_turu; tablo_yapisi ile üretilmiş) ya da yoksa tablo_yapisi'nin kendisi (PDF markdown'undan tablo envanteri,
    capala tekil çapa, bilgi_sinifi, degisken_turu);
  - aykırı: kural sağlanıyor (Sinem'e karar için listelenir; görev 10 planına EKLENMEZ, aktarım dolu alanı silmez);
  - sınır: tanımlayıcı sınıf ve hastalık etikette, ama değişken türü klinik özellik değil (ör. laboratuvar);
  - sınıf belirlenemedi (Phase 1 eşi yok, çapa tekil değil) / etiket boş (devam satırı): kural uygulanamadı.
Ayrıca Phase 1 kayıtlarından kuralın NULL'a çekeceği hastalık bağlantıları ve dökümdeki karşılıkları, Sinem'in karar
dosyasıyla çapraz kontrol. DB / API yok; hiçbir girdi değişmez.

  python -m evaluation.eslik_eden_hastalik [--sql <dump>] [--phase1 <rag kökü>] [--kararlar <json>] [--cikti <dizin>]
"""
import argparse
import json
from collections import Counter
from pathlib import Path

from evaluation.sonuc_baglanti_duzeltme import satir_kimligi
from src import normal_iliski as R
from src import sonuc_baglanti as B

SQL = 'data/review/sinem_girdi_20261206/cardiorag_normal_phase1_2778.sql'
PHASE1 = 'data/review/sinem_girdi_20261206/phase1_rag_1311/phase1_1311/rag'
KARARLAR = 'data/normal/sonuc_baglanti_kararlari_20261206.json'
CIKTI = Path('evaluation/reports/eslik_eden_hastalik')


def tablo_satiri_mi(kanit):
    return str(kanit or '').lstrip().startswith('|')


def phase1_oku(kok):
    """[(manifest, kayıtlar, tablo özeti {tablo_id: {tur, baslik}})] belge sırasıyla."""
    out = []
    for m in sorted(Path(kok).glob('*/manifest.json')):
        man = json.loads(m.read_text(encoding='utf-8'))
        kayitlar = json.loads((m.parent / 'kayitlar.json').read_text(encoding='utf-8'))
        env = m.parent / 'tablo_envanteri.json'
        tablolar = {}
        if env.exists():
            tablolar = {t['tablo_id']: {'tur': t.get('tur'), 'baslik': t.get('baslik')}
                        for t in json.loads(env.read_text(encoding='utf-8')).get('tablolar', [])}
        out.append((man, kayitlar, tablolar))
    return out


def hastalik_bicimleri(sozluk, metinler):
    """{hid: yüzey biçimleri + metinlerde tanımlanan kısaltmalar} (baglantilari_coz ile aynı genişletme)."""
    _, forms = R._varlik_indeksi(sozluk)
    hastaliklar = {vid: list(fs) for vid, fs in forms['hastalik'].items()}
    for kisa, vid in R.kisaltmalar(metinler, forms['hastalik']).items():
        if kisa not in hastaliklar[vid]:
            hastaliklar[vid].append(kisa)
    return hastaliklar


def yapidan_bilgi(envanter, r):
    """tablo_yapisi ile satırın sınıfı: capala tekil değilse None."""
    from src import tablo_yapisi as Y
    capa = Y.capala(envanter, r['kanit_cumle'], r.get('deger'), p=r.get('p'), ci95=r.get('ci95'),
                    ipucu=r.get('olcut') or '')
    h = capa.get('deger') or capa.get('p')
    if capa['durum'] != 'tekil' or h is None:
        return None, capa['durum']
    t = next(x for x in envanter if x['tablo_id'] == capa['tablo_id'])
    sinif = Y.bilgi_sinifi(t, h)
    return {'bilgi_sinifi': sinif, 'degisken_turu': Y.degisken_turu(h['satir_etiketi'], h['bolum']),
            'etiket': h['satir_etiketi'] or '', 'tablo_tur': t['tur'], 'tablo_baslik': t.get('baslik'),
            'kaynak': 'tablo_yapisi'}, 'tekil'


def kayittan_bilgi(k, tablolar):
    t = tablolar.get((k.get('hucre') or {}).get('tablo_id')) or {}
    return {'bilgi_sinifi': k.get('bilgi_sinifi'), 'degisken_turu': k.get('degisken_turu'),
            'etiket': B.satir_etiketi(k['kanit_cumle']), 'tablo_tur': t.get('tur'),
            'tablo_baslik': t.get('baslik') or k.get('tablo'), 'kaynak': 'phase1_kaydi'}


def durum(r_hid, bilgi, bicimler):
    """'aykiri' | 'sinir' | 'kapsam_disi' | 'etiket_bos' | 'sinif_bilinmiyor'."""
    from src import tablo_yapisi as Y
    if bilgi is None or bilgi['bilgi_sinifi'] is None:
        return 'sinif_bilinmiyor'
    if not bilgi['etiket']:
        return 'etiket_bos'
    etikette = any(not neg for *_, neg in R.bahisler(bilgi['etiket'], {r_hid: bicimler.get(r_hid, [])}))
    if not etikette or bilgi['bilgi_sinifi'] not in Y.SONLANIM_DISI:
        return 'kapsam_disi'
    return 'aykiri' if bilgi['degisken_turu'] == B.ESLIK_DEGISKEN_TURU else 'sinir'


def karar_indeksi(kararlar):
    idx = {}
    for tur in ('kabul', 'dokunulmayacak'):
        for x in kararlar.get(tur, []):
            idx.setdefault((x['makale_id'], x['satir_no']), []).append(
                {'tur': tur, 'alan': x['alan'], **{a: x.get(a) for a in ('onerilen', 'korunan_deger', 'neden_kodu')}})
    return idx


def rapor_olustur(sonuc, phase1, sozluk, envanter_fn, kararlar):
    """sonuc: döküm satırları; phase1: phase1_oku çıktısı; envanter_fn(makale_id) -> tablo_yapisi envanteri."""
    kimlikte = {}
    for man, kayitlar, tablolar in phase1:
        for k in kayitlar:
            if k.get('kanit_turu') == 'tablo':
                kimlikte.setdefault((k['makale_id'], satir_kimligi(k)), []).append((k, tablolar))
    metinler = {}
    for r in sonuc:
        metinler.setdefault(r['makale_id'], []).append(r['kanit_cumle'] or '')
    for _, kayitlar, _ in phase1:
        for k in kayitlar:
            metinler.setdefault(k['makale_id'], []).append(k['kanit_cumle'] or '')
    bicimler = {m: hastalik_bicimleri(sozluk, t) for m, t in metinler.items()}
    kidx = karar_indeksi(kararlar)
    satirlar, sayac = [], Counter()
    for r in sonuc:
        if r.get('hastalik_id') is None or not tablo_satiri_mi(r.get('kanit_cumle')):
            continue
        eslerin = kimlikte.get((r['makale_id'], satir_kimligi(r)), [])
        bilgiler = {json.dumps(kayittan_bilgi(k, t), sort_keys=True, ensure_ascii=False) for k, t in eslerin}
        capa = None
        if len(bilgiler) == 1:
            bilgi = json.loads(bilgiler.pop())
        else:
            bilgi, capa = yapidan_bilgi(envanter_fn(r['makale_id']), r)
        d = durum(r['hastalik_id'], bilgi, bicimler[r['makale_id']])
        sayac[(r['makale_id'], d)] += 1
        satirlar.append({'makale_id': r['makale_id'], 'satir_no': r['satir_no'], 'hastalik_id': r['hastalik_id'],
                         'durum': d, 'phase1_esi': len(eslerin), 'capa': capa, **(bilgi or {}),
                         'kanit_cumle': r['kanit_cumle'], 'kararlar': kidx.get((r['makale_id'], r['satir_no']), [])})
    dokum_kimlik, dokum_kanit = {}, {}
    for r in sonuc:
        dokum_kimlik.setdefault((r['makale_id'], satir_kimligi(r)), []).append(r)
        dokum_kanit.setdefault((r['makale_id'], r['kanit_cumle'], r.get('deger')), []).append(r)
    phase1_etki = []
    for man, kayitlar, tablolar in phase1:
        for k in kayitlar:
            hid = k.get('hastalik_id')
            if hid is None or not B.tanimlayici_satir_hastaligi(k, hid, bicimler[k['makale_id']].get(hid, [])):
                continue
            eslesen = dokum_kimlik.get((k['makale_id'], satir_kimligi(k)), [])
            phase1_etki.append({'makale_id': k['makale_id'], 'hastalik_id': hid,
                                'etiket': B.satir_etiketi(k['kanit_cumle']), 'bilgi_sinifi': k.get('bilgi_sinifi'),
                                'degisken_turu': k.get('degisken_turu'),
                                **{a: v for a, v in kayittan_bilgi(k, tablolar).items() if a.startswith('tablo_')},
                                'dokumde': [{'satir_no': r['satir_no'], 'hastalik_id': r['hastalik_id']}
                                            for r in eslesen],
                                # Ölçüt metni farklı olabilir: aynı kanıt satırı + aynı değer (bilgi; kimlik değil).
                                'dokumde_kanit_deger': [{'satir_no': r['satir_no'], 'hastalik_id': r['hastalik_id']}
                                                        for r in dokum_kanit.get((k['makale_id'], k['kanit_cumle'],
                                                                                  k.get('deger')), [])],
                                'kanit_cumle': k['kanit_cumle']})
    ozet = {d: sum(n for (_, dd), n in sayac.items() if dd == d)
            for d in ('aykiri', 'sinir', 'kapsam_disi', 'etiket_bos', 'sinif_bilinmiyor')}
    return {'kural': {'fonksiyon': 'src.sonuc_baglanti.tanimlayici_satir_hastaligi', 'neden': B.ESLIK_NEDENI,
                      'degisken_turu': B.ESLIK_DEGISKEN_TURU},
            'ozet': {'hastalikli_tablo_satiri': len(satirlar), **ozet,
                     'makale': {f'{m}:{d}': n for (m, d), n in sorted(sayac.items())},
                     'phase1_kural_null': len(phase1_etki),
                     'phase1_kural_null_dokumde': sum(bool(x['dokumde']) for x in phase1_etki),
                     'phase1_kural_null_dokumde_kanit_deger': sum(bool(x['dokumde_kanit_deger'])
                                                                  for x in phase1_etki)},
            'satirlar': satirlar, 'phase1_etki': phase1_etki}


def _satir_md(x):
    k = '; '.join(f"{c['tur']} {c['alan']}" for c in x.get('kararlar') or []) or '—'
    return (f"| {x['makale_id']} | {x['satir_no']} | {x['hastalik_id']} | {x.get('etiket') or ''} | "
            f"{x.get('bilgi_sinifi')} | {x.get('degisken_turu')} | {x.get('tablo_tur')} | "
            f"{(x.get('tablo_baslik') or '')[:60]} | {x.get('kaynak')} | {k} |")


def markdown(r, girdiler):
    o = r['ozet']
    lines = ['# Tanımlayıcı tablo satırı (eşlik eden hastalık) kuralı: döküm denetimi', '',
             f"Kural: `{r['kural']['fonksiyon']}` (gerekçe `{r['kural']['neden']}`): bilgi sınıfı grup_karsilastirmasi / "
             "hasta_ozelligi (tablo_yapisi.SONLANIM_DISI), değişken türü klinik_ozellik ve bağlı hastalık satır "
             "etiketinde -> hastalik_id bağlanmaz.", '',
             'Dikkat: tablo_yapisi grup + p sütunlu her tabloyu grup_karsilastirmasi sayar; kural yalnız başlangıç '
             'tablosuyla sınırlı değildir (sonlanım karşılaştırma tablosundaki hastalık satırı da kapsama girer). '
             'Aktarım dolu alanı silmez: aykırı satırlar ancak ayrı bir UPDATE kararıyla değişir. Bu liste görev 10 '
             'planına eklenmedi.', '',
             'Girdiler: ' + ', '.join(f'{a}={v}' for a, v in girdiler.items()), '',
             '## Özet', '',
             f"- hastalik_id'si dolu tablo satırı: {o['hastalikli_tablo_satiri']}",
             f"- aykırı: {o['aykiri']}; sınır (değişken türü klinik özellik değil): {o['sinir']}; kapsam dışı: "
             f"{o['kapsam_disi']}; etiket boş (devam satırı): {o['etiket_bos']}; sınıf belirlenemedi: "
             f"{o['sinif_bilinmiyor']}",
             f"- makale × durum: {o['makale']}",
             f"- Phase 1 kayıtlarında kuralın NULL'a çekeceği hastalık bağlantısı: {o['phase1_kural_null']} "
             f"(dökümde aynı satır kimliğiyle: {o['phase1_kural_null_dokumde']}; aynı kanıt satırı + değerle: "
             f"{o['phase1_kural_null_dokumde_kanit_deger']})", '']
    baslik = ('| makale | satır | hastalık | etiket | sınıf | değişken | tablo türü | tablo başlığı | sınıf kaynağı | '
              'karar dosyası |')
    for d, ad in (('aykiri', 'Aykırı satırlar (Sinem kararı)'), ('sinir', 'Sınır satırlar (bilgi)'),
                  ('etiket_bos', 'Etiket boş: kural uygulanamadı'),
                  ('sinif_bilinmiyor', 'Sınıf belirlenemedi: kural uygulanamadı')):
        xs = [x for x in r['satirlar'] if x['durum'] == d]
        lines += [f'## {ad} ({len(xs)})', '']
        if xs:
            lines += [baslik, '|' + '---|' * 10] + [_satir_md(x) for x in xs]
            if d == 'sinif_bilinmiyor':
                lines += ['', 'Çapa durumu: ' + str(dict(Counter(x['capa'] for x in xs)))]
        lines.append('')
    lines += [f"## Phase 1: kuralın NULL'a çekeceği bağlantılar ({len(r['phase1_etki'])})", '',
              '| makale | hastalık | etiket | sınıf | değişken | tablo türü | tablo başlığı | dökümde: kimlik | '
              'dökümde: kanıt + değer |', '|---|---|---|---|---|---|---|---|---|']
    for x in r['phase1_etki']:
        dk, kd = (', '.join(f"#{d['satir_no']}:{d['hastalik_id']}" for d in x[a]) or 'yok'
                  for a in ('dokumde', 'dokumde_kanit_deger'))
        lines.append(f"| {x['makale_id']} | {x['hastalik_id']} | {x['etiket']} | {x['bilgi_sinifi']} | "
                     f"{x['degisken_turu']} | {x.get('tablo_tur')} | {(x.get('tablo_baslik') or '')[:60]} | {dk} | "
                     f"{kd} |")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description='Eşlik eden hastalık kuralına aykırı bağlı döküm satırları (salt okunur).')
    ap.add_argument('--sql', default=SQL)
    ap.add_argument('--phase1', default=PHASE1)
    ap.add_argument('--sozluk', default=B.GUNCEL_SOZLUK)
    ap.add_argument('--kararlar', default=KARARLAR)
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    from src import normal_karsilastir as K
    from src import tablo_yapisi as Y
    from src.pilot_clinical import pdf_pages
    _, veri = K.dump_oku(args.sql)
    phase1 = phase1_oku(args.phase1)
    pdfler = {man['makale_id']: man['pdf'] for man, _, _ in phase1}
    onbellek = {}

    def envanter_fn(makale_id):
        if makale_id not in onbellek:
            onbellek[makale_id] = Y.tablo_envanteri(pdf_pages(Path(args.pdf_klasoru) / pdfler[makale_id])[1])
        return onbellek[makale_id]
    sozluk = json.loads(Path(args.sozluk).read_text(encoding='utf-8'))
    kararlar = json.loads(Path(args.kararlar).read_text(encoding='utf-8'))
    r = rapor_olustur(veri['sonuc'], phase1, sozluk, envanter_fn, kararlar)
    girdiler = {'sql': args.sql, 'phase1': args.phase1, 'sozluk': args.sozluk, 'kararlar': args.kararlar}
    r['girdiler'] = {a: {'yol': v, 'icerik_sha256': B.icerik_hash(json.loads(Path(v).read_text(encoding='utf-8')))}
                     if v.endswith('.json') else {'yol': v} for a, v in girdiler.items()}
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'rapor.json').write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(r, girdiler), encoding='utf-8')
    print(json.dumps(r['ozet'], ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
