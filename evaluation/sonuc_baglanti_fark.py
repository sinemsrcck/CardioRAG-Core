"""Kabul edilmiş Clinical Outcomes kayıtlarının bağlantılarını önceki ve güncel sözlükle karşılaştırır (değerlendirme
aracı; test değil). Veritabanı, API, yazma yok: girdi dosyaları salt okunur, her çözüm ayrı kopya üzerinde yapılır.

  python -m evaluation.sonuc_baglanti_fark --rag <kok> --onceki-sozluk <json> --guncel-sozluk <json> \\
      --sql <mysqldump.sql> [--sozluk-kayit ...] [--pdf-klasoru data/pdfs] [--aktarim-disi ...] [--cikti ...]

Rapor (rapor.json + rapor.md, deterministik):
  sozluk_farki   önceki -> güncel sözlük: ID kümeleri, sayılar, varlık alanları (yüzey biçimleri +/-). --beklenen-fark
                 dışında fark varsa çıkış kodu 2.
  taban          önceki sözlükle yeniden çözüm donmuş kayıtlardaki bağlantıları aynen veriyor mu (vermiyorsa çıkış 3:
                 farkın sözlükten geldiği gösterilemez).
  kayitlar       güncel sözlükle eklenen / kaldırılan / değişen hastalik_id, tani_id, tedavi_id; önceki ve yeni gerekçe.
  exercise       kanıtında / etkeninde 'exercise' geçen ya da önce / sonra Exercise training'e bağlı kayıtlar.
  aktarim_disi   sonuc_aktarim.plan_olustur (aktarım planı; değiştirilmeden kullanılır) önceki ve güncel bağlantılarla:
                 aktarım dışı kararlardaki (makale_id, satir_no, alan) için hâlâ öneri üretiliyor mu.
"""
import argparse
import copy
import json
import re
import sys
from collections import Counter
from pathlib import Path

from src import normal_sema as NS
from src import sonuc_baglanti as B

ALANLAR = ('hastalik_id', 'tani_id', 'tedavi_id')
SOZLUK_TURLERI = ('hastalik', 'semptom', 'tani', 'tedavi')
CIKTI = Path('evaluation/reports/sonuc_baglanti_fark')
# Bu karşılaştırmanın beklediği sözlük değişikliği: 34 / 37 yüzey biçimleri (iliski_sozluk_kararlar.json, 5 Aralık
# 2026) ve hastalık 40 icd10 = J82 (kayıt defteri, 6 Aralık 2026; bağlantı çözümünü etkilemez).
YUZEY_FARKI = [{'tur': 'tedavi', 'id': 34, 'alan': 'yuzey_bicimleri', 'eklenen': ['empagliflozin'], 'cikan': []},
               {'tur': 'tedavi', 'id': 37, 'alan': 'yuzey_bicimleri', 'eklenen': [], 'cikan': ['exercise']}]
# TKD ad düzeltmesi (7 Aralık 2026, görev 20): yalnız ad_tr; bağlantı çözümü ad_tr kullanmaz.
TKD_AD_FARKI = [{'tur': 'hastalik', 'id': 72, 'alan': 'ad_tr', 'onceki': 'ST segment yükselmesiz miyokart enfarktüsü',
                 'guncel': 'ST yükselmesiz miyokart enfarktüsü'},
                {'tur': 'hastalik', 'id': 90, 'alan': 'ad_tr', 'onceki': 'ST segment yükselmeli miyokart enfarktüsü',
                 'guncel': 'ST yükselmeli miyokart enfarktüsü'}]
BEKLENEN_FARK = [{'tur': 'hastalik', 'id': 40, 'alan': 'icd10', 'onceki': None, 'guncel': 'J82'}, *TKD_AD_FARKI,
                 *YUZEY_FARKI]
EXERCISE_ID = 37
EXERCISE_RE = re.compile(r'\bexercise\b', re.I)
INT_TIP = re.compile(r'^(tiny|small|medium|big)?int\b', re.I)


# --- Girdi ------------------------------------------------------------------------------------------------------------

def _json(yol):
    p = Path(yol)
    if not p.is_file():
        raise FileNotFoundError(f'girdi yok: {p}')
    return json.loads(p.read_text(encoding='utf-8'))


def dump_tablosu(metin, tablo):
    """mysqldump metninden bir tablonun satırları ({sütun: değer}). Sütun sırası CREATE TABLE'dan; INSERT'ler sütun
    listesiz (INSERT INTO `t` VALUES ...) ya da listeli olabilir. int sütunlar int'e çevrilir."""
    sutunlar, tipler, satirlar = None, {}, []
    create = re.compile(rf'^CREATE\s+TABLE\s+`?{re.escape(tablo)}`?\s*\((.*)\)[^)]*$', re.S | re.I)
    insert = re.compile(rf'^INSERT\s+INTO\s+`?{re.escape(tablo)}`?\s*(?:\(([^)]*)\))?\s*VALUES\s*(.*)$', re.S | re.I)
    for st in NS.ifadeler(metin):
        m = create.match(st)
        if m:
            sutunlar = []
            for parca in NS._ust_duzey_bol(m.group(1)):
                cm = re.match(r'`(\w+)`\s+(\w+)', parca.strip())
                if cm:
                    sutunlar.append(cm.group(1))
                    tipler[cm.group(1)] = cm.group(2)
            continue
        m = insert.match(st)
        if m:
            cols = [c.strip(' `') for c in m.group(1).split(',')] if m.group(1) else sutunlar
            if not cols:
                raise NS.NormalSemaHatasi(f'{tablo}: INSERT CREATE TABLE\'dan önce ve sütun listesiz')
            for row in NS._degerler(m.group(2)):
                if len(row) != len(cols):
                    raise NS.NormalSemaHatasi(f'{tablo}: {len(cols)} sütun, {len(row)} değer')
                satirlar.append({c: (int(v) if v is not None and INT_TIP.match(tipler.get(c, '')) else v)
                                 for c, v in zip(cols, row)})
    return satirlar


def rag_oku(kok):
    """[(manifest, kayıtlar)] belge klasörü sırasıyla."""
    out = []
    for m in sorted(Path(kok).glob('*/manifest.json')):
        kay = m.parent / 'kayitlar.json'
        if kay.is_file():
            out.append((_json(m), _json(kay)))
    if not out:
        raise FileNotFoundError(f'RAG kayıtları yok: {kok}')
    return out


# --- Sözlük farkı -----------------------------------------------------------------------------------------------------

def sozluk_farki(onceki, guncel):
    """[{'tur', 'id', 'alan', ...}]: varlık eklendi / çıktı, alan değişti; yüzey biçimlerinde eklenen / çıkan."""
    fark = []
    for tur in SOZLUK_TURLERI:
        idcol = f'{tur}_id'
        a = {v[idcol]: v for v in onceki.get(tur) or []}
        b = {v[idcol]: v for v in guncel.get(tur) or []}
        for vid in sorted(set(a) | set(b), key=str):
            if vid not in b:
                fark.append({'tur': tur, 'id': vid, 'alan': 'varlik', 'durum': 'cikti'})
            elif vid not in a:
                fark.append({'tur': tur, 'id': vid, 'alan': 'varlik', 'durum': 'eklendi'})
            else:
                for alan in sorted(set(a[vid]) | set(b[vid])):
                    x, y = a[vid].get(alan), b[vid].get(alan)
                    if x == y:
                        continue
                    if alan == 'yuzey_bicimleri':
                        fark.append({'tur': tur, 'id': vid, 'alan': alan,
                                     'eklenen': [f for f in y or [] if f not in (x or [])],
                                     'cikan': [f for f in x or [] if f not in (y or [])]})
                    else:
                        fark.append({'tur': tur, 'id': vid, 'alan': alan, 'onceki': x, 'guncel': y})
    ust = sorted(k for k in set(onceki) | set(guncel) if k not in SOZLUK_TURLERI and onceki.get(k) != guncel.get(k))
    fark.extend({'tur': None, 'id': None, 'alan': k, 'onceki': onceki.get(k), 'guncel': guncel.get(k)} for k in ust)
    return fark


# --- Bağlantı çözümü ve fark ------------------------------------------------------------------------------------------

def coz(belgeler, sozluk, kayit, sayfalar):
    """Her belgenin kayıtlarını ayrı kopyada çözer; girdi değişmez. Dönüş: belgelerle aynı yapı."""
    out = []
    for man, kayitlar in belgeler:
        kopya = copy.deepcopy(kayitlar)
        B.baglantilari_coz(kopya, sozluk, {man['document_id']: sayfalar[man['document_id']]}, kayit)
        out.append((man, kopya))
    return out


def _ozet_kayit(man, i, k):
    return {'makale_id': k.get('makale_id'), 'document_id': man['document_id'], 'sira': i, 'sayfa': k.get('sayfa'),
            'kanit_turu': k.get('kanit_turu'), 'etken': k.get('etken'), 'olcut': k.get('olcut'),
            'kanit_cumle': k.get('kanit_cumle')}


def baglanti_farklari(once, sonra):
    """Kayıt bazında: {'kayit', 'degisiklikler': [{'alan', 'durum', 'onceki', 'guncel'}], 'gerekce': {önce, sonra}}.
    Yalnız bağlantısı ya da gerekçesi değişen kayıtlar."""
    out = []
    for (man, a), (_, b) in zip(once, sonra):
        for i, (x, y) in enumerate(zip(a, b)):
            degisiklik = []
            for alan in ALANLAR:
                o, g = x.get(alan), y.get(alan)
                if o != g:
                    durum = 'eklendi' if o is None else 'kaldirildi' if g is None else 'degisti'
                    degisiklik.append({'alan': alan, 'durum': durum, 'onceki': o, 'guncel': g})
            if degisiklik or x.get('baglanti_nedenleri') != y.get('baglanti_nedenleri'):
                out.append({'kayit': _ozet_kayit(man, i, x), 'degisiklikler': degisiklik,
                            'gerekce': {'onceki': x.get('baglanti_nedenleri'), 'guncel': y.get('baglanti_nedenleri')}})
    return out


def exercise_kayitlari(once, sonra, vid=EXERCISE_ID):
    """Kanıtında / etkeninde 'exercise' geçen ya da önce / sonra tedavi_id == vid olan bütün kayıtlar."""
    out = []
    for (man, a), (_, b) in zip(once, sonra):
        for i, (x, y) in enumerate(zip(a, b)):
            metin = f"{x.get('kanit_cumle') or ''} {x.get('etken') or ''}"
            if EXERCISE_RE.search(metin) or vid in (x.get('tedavi_id'), y.get('tedavi_id')):
                out.append({'kayit': _ozet_kayit(man, i, x),
                            'tedavi_id': {'onceki': x.get('tedavi_id'), 'guncel': y.get('tedavi_id')},
                            'gerekce': {'onceki': (x.get('baglanti_nedenleri') or {}).get('tedavi'),
                                        'guncel': (y.get('baglanti_nedenleri') or {}).get('tedavi')},
                            'degisti': x.get('tedavi_id') != y.get('tedavi_id')})
    return out


# --- Aktarım dışı kararlar --------------------------------------------------------------------------------------------

def _duz(belgeler):
    return [k for _, kay in belgeler for k in kay]


def aktarim_onerileri(kayitlar, mevcut, kimlikler, kilitli, kararlar):
    """sonuc_aktarim.plan_olustur'u (aktarım dışı kararlar UYGULANMADAN) çalıştırır; her karar için plandaki öneri."""
    from src import sonuc_aktarim as A
    from src.sonuc_cikarim import dogrula
    gecerli = [k for k in kayitlar if not [h for h in dogrula(k, k['kanit_cumle']) if 'pdf_sayfasinda' not in h]]
    plan = A.plan_olustur(copy.deepcopy(gecerli), mevcut, kilitli=kilitli, kimlikler=kimlikler)
    tamamla = {(t['pk'][0], int(t['pk'][1])): t['degerler'] for t in plan['tamamla']}
    return {f'{m}#{s}#{a}': tamamla.get((m, s), {}).get(a) for m, s, a in sorted(kararlar)}, plan['ozet']


def aktarim_disi_raporu(once, sonra, mevcut, kimlikler, kilitli, kararlar_yolu):
    from src import sonuc_aktarim as A
    kararlar = A.aktarim_disi_oku(kararlar_yolu)
    ham = {(x['makale_id'], int(x['satir_no']), x['alan']): x
           for x in _json(kararlar_yolu).get('kararlar') or []}
    o, o_ozet = aktarim_onerileri(_duz(once), mevcut, kimlikler, kilitli, kararlar)
    g, g_ozet = aktarim_onerileri(_duz(sonra), mevcut, kimlikler, kilitli, kararlar)
    satir = {(r['makale_id'], int(r['satir_no'])): r for r in mevcut}
    out = []
    for m, s, a in sorted(kararlar):
        r = satir.get((m, s)) or {}
        anahtar = A._kanit_anahtari(r.get('kanit_cumle'))
        ilgili = [{**_ozet_kayit(man, i, y), 'onceki': {f: x.get(f) for f in ALANLAR},
                   'guncel': {f: y.get(f) for f in ALANLAR},
                   'gerekce': {'onceki': x.get('baglanti_nedenleri'), 'guncel': y.get('baglanti_nedenleri')}}
                  for (man, xs), (_, ys) in zip(once, sonra) for i, (x, y) in enumerate(zip(xs, ys))
                  if y.get('makale_id') == m and A._kanit_anahtari(y.get('kanit_cumle')) == anahtar]
        out.append({'makale_id': m, 'satir_no': s, 'alan': a, 'karar': ham.get((m, s, a)),
                    'sql_satiri': {k: r.get(k) for k in ('olcut', 'kanit_sayfa', 'kanit_cumle', *ALANLAR)},
                    'oneri': {'onceki': o[f'{m}#{s}#{a}'], 'guncel': g[f'{m}#{s}#{a}']},
                    'karar_gereksiz': g[f'{m}#{s}#{a}'] is None, 'ayni_kanitli_kayitlar': ilgili})
    return {'kararlar': out, 'plan_ozeti': {'onceki': o_ozet, 'guncel': g_ozet}}


# --- Rapor ------------------------------------------------------------------------------------------------------------

def rapor_olustur(args):
    belgeler = rag_oku(args.rag)
    donmus_hash = {man['document_id']: B.icerik_hash(k) for man, k in belgeler}
    onceki, guncel = _json(args.onceki_sozluk), _json(args.guncel_sozluk)
    kayit_ham = _json(args.sozluk_kayit) if args.sozluk_kayit else None
    from src.normal_sozluk import kayit_oku
    kayit = kayit_oku(args.sozluk_kayit) if args.sozluk_kayit else None
    sql_metin = Path(args.sql).read_text(encoding='utf-8')
    mevcut = dump_tablosu(sql_metin, 'sonuc')
    kimlikler = {t: {r[f'{t}_id'] for r in dump_tablosu(sql_metin, t)} for t in ('hastalik', 'tani', 'tedavi')}
    from src import sonuc_aktarim as A
    iliski = _json(args.iliski) if args.iliski else None
    kilitli = A.kilitli_bos_alanlar(iliski)
    if args.sayfalar is None:
        from src.pilot_clinical import pdf_pages
        sayfalar = {man['document_id']: pdf_pages(Path(args.pdf_klasoru) / man['pdf'])[1] for man, _ in belgeler}
    else:
        sayfalar = args.sayfalar

    fark = sozluk_farki(onceki, guncel)
    beklenmeyen = [f for f in fark if f not in args.beklenen_fark]
    eksik = [f for f in args.beklenen_fark if f not in fark]
    once = coz(belgeler, onceki, kayit, sayfalar)
    taban = baglanti_farklari(belgeler, once)
    sonra = coz(belgeler, guncel, kayit, sayfalar)
    kayit_farki = baglanti_farklari(once, sonra)
    sayac = Counter((d['alan'], d['durum']) for f in kayit_farki for d in f['degisiklikler'])
    rapor = {
        'girdiler': {'rag': Path(args.rag).as_posix(), 'rag_kayitlar_icerik_sha256': donmus_hash,
                     'onceki_sozluk': B.dosya_kimligi(args.onceki_sozluk, onceki),
                     'guncel_sozluk': B.dosya_kimligi(args.guncel_sozluk, guncel),
                     'sozluk_kayit': B.dosya_kimligi(args.sozluk_kayit, kayit_ham),
                     'sql': Path(args.sql).as_posix(), 'sql_sonuc_satiri': len(mevcut),
                     'aktarim_disi': Path(args.aktarim_disi).as_posix(),
                     'iliski': Path(args.iliski).as_posix() if args.iliski else None},
        'sozluk_farki': {'farklar': fark, 'beklenmeyen': beklenmeyen, 'beklenen_eksik': eksik,
                         'sayilar': {'onceki': {t: len(onceki.get(t) or []) for t in SOZLUK_TURLERI},
                                     'guncel': {t: len(guncel.get(t) or []) for t in SOZLUK_TURLERI}}},
        'taban': {'kayit': sum(len(k) for _, k in belgeler), 'donmusten_farkli': len(taban), 'ornekler': taban[:20]},
        'kayitlar': {'farkli_kayit': len(kayit_farki),
                     'degisiklik_sayilari': {f'{a}:{d}': n for (a, d), n in sorted(sayac.items())},
                     'liste': kayit_farki},
        'exercise': exercise_kayitlari(once, sonra),
        'aktarim_disi': aktarim_disi_raporu(once, sonra, mevcut, kimlikler, kilitli, args.aktarim_disi),
    }
    rapor['girdiler']['rag_degismedi'] = donmus_hash == {m['document_id']: B.icerik_hash(k)
                                                         for m, k in rag_oku(args.rag)}
    return rapor


def _kisa(s, n=110):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def markdown(r):
    sf, kf, ad = r['sozluk_farki'], r['kayitlar'], r['aktarim_disi']
    st = ['# Sonuç bağlantıları: önceki → güncel sözlük', '',
          f"- Önceki sözlük: `{r['girdiler']['onceki_sozluk']['yol']}` "
          f"({r['girdiler']['onceki_sozluk']['icerik_sha256'][:12]}…)",
          f"- Güncel sözlük: `{r['girdiler']['guncel_sozluk']['yol']}` "
          f"({r['girdiler']['guncel_sozluk']['icerik_sha256'][:12]}…)",
          f"- Kayıt: {r['taban']['kayit']}; önceki sözlükle donmuş bağlantılardan farklı: "
          f"{r['taban']['donmusten_farkli']}; girdi değişmedi: {r['girdiler']['rag_degismedi']}", '',
          '## Sözlük farkı', '']
    st += [f"- {f['tur']} {f['id']} {f['alan']}: " + (f"+{f.get('eklenen')} -{f.get('cikan')}" if 'eklenen' in f
                                                      else f"{f.get('durum') or (f.get('onceki'), f.get('guncel'))}")
           for f in sf['farklar']]
    st += [f"- Beklenmeyen fark: {len(sf['beklenmeyen'])}; eksik beklenen: {len(sf['beklenen_eksik'])}",
           f"- Sayılar önce {sf['sayilar']['onceki']} / sonra {sf['sayilar']['guncel']}", '',
           f"## Değişen bağlantılar ({kf['farkli_kayit']} kayıt)", '', f"Sayılar: {kf['degisiklik_sayilari']}", '',
           '| makale | sıra | sayfa | değişiklik | gerekçe (önce → sonra) | kanıt |', '|---|---|---|---|---|---|']
    for f in kf['liste']:
        k = f['kayit']
        dg = '; '.join(f"{d['alan']} {d['durum']} {d['onceki']}→{d['guncel']}" for d in f['degisiklikler']) or '—'
        ge = '; '.join(f"{t}: {(f['gerekce']['onceki'] or {}).get(t)} → {(f['gerekce']['guncel'] or {}).get(t)}"
                       for t in ('hastalik', 'tani', 'tedavi')
                       if (f['gerekce']['onceki'] or {}).get(t) != (f['gerekce']['guncel'] or {}).get(t))
        st.append(f"| {k['makale_id']} | {k['sira']} | {k['sayfa']} | {dg} | {ge} | {_kisa(k['kanit_cumle'])} |")
    st += ['', f"## Exercise ({len(r['exercise'])} kayıt)", '',
           '| makale | sıra | sayfa | tedavi_id önce→sonra | gerekçe (önce → sonra) | etken | kanıt |',
           '|---|---|---|---|---|---|---|']
    for e in r['exercise']:
        k = e['kayit']
        st.append(f"| {k['makale_id']} | {k['sira']} | {k['sayfa']} | {e['tedavi_id']['onceki']}→"
                  f"{e['tedavi_id']['guncel']} | {e['gerekce']['onceki']} → {e['gerekce']['guncel']} | "
                  f"{_kisa(k['etken'], 40)} | {_kisa(k['kanit_cumle'])} |")
    st += ['', '## Aktarım dışı kararlar (plan_olustur, kararlar uygulanmadan)', '']
    for x in ad['kararlar']:
        st.append(f"### {x['makale_id']} #{x['satir_no']} {x['alan']}: öneri önce {x['oneri']['onceki']} → "
                  f"güncel {x['oneri']['guncel']} (karar gereksiz: {x['karar_gereksiz']})")
        st.append(f"- SQL: olcut {_kisa(x['sql_satiri']['olcut'], 80)!r}, sayfa {x['sql_satiri']['kanit_sayfa']}, "
                  f"bağlantılar {[x['sql_satiri'][a] for a in ALANLAR]}")
        for k in x['ayni_kanitli_kayitlar']:
            st.append(f"- kayıt {k['sira']}: tedavi_id {k['onceki']['tedavi_id']}→{k['guncel']['tedavi_id']}, "
                      f"tani_id {k['onceki']['tani_id']}→{k['guncel']['tani_id']}; gerekçe tedavi "
                      f"{(k['gerekce']['onceki'] or {}).get('tedavi')} → {(k['gerekce']['guncel'] or {}).get('tedavi')}; "
                      f"olcut {_kisa(k['olcut'], 70)!r}")
        st.append('')
    st.append(f"Plan özeti önce {ad['plan_ozeti']['onceki']} / güncel {ad['plan_ozeti']['guncel']}")
    return '\n'.join(st) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--rag', required=True, help='donmuş RAG kökü (<belge>/kayitlar.json + manifest.json)')
    ap.add_argument('--onceki-sozluk', default=B.ONCEKI_SOZLUK)
    ap.add_argument('--guncel-sozluk', default=B.GUNCEL_SOZLUK)
    ap.add_argument('--sozluk-kayit', default=B.GUNCEL_SOZLUK_KAYDI)
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--sql', required=True, help='sonuc tablosunun mysqldump kopyası (salt okunur)')
    ap.add_argument('--aktarim-disi', default='data/clinical/sonuc_aktarim_disi.json')
    ap.add_argument('--iliski', default='data/normal/aktarim/iliski_null_tamamlama_4.json',
                    help='sonuc_aktarim.ILISKI_CIKTISI (kilitli NULL kararları)')
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    args.beklenen_fark, args.sayfalar = BEKLENEN_FARK, None
    rapor = rapor_olustur(args)
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'rapor.json').write_text(json.dumps(rapor, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(rapor), encoding='utf-8')
    ozet = {'sozluk_beklenmeyen': len(rapor['sozluk_farki']['beklenmeyen']),
            'sozluk_beklenen_eksik': len(rapor['sozluk_farki']['beklenen_eksik']),
            'taban_farkli': rapor['taban']['donmusten_farkli'], 'farkli_kayit': rapor['kayitlar']['farkli_kayit'],
            'degisiklik': rapor['kayitlar']['degisiklik_sayilari'], 'exercise_kayit': len(rapor['exercise']),
            'aktarim_disi': {f"{x['makale_id']}#{x['satir_no']}": x['oneri'] for x in rapor['aktarim_disi']['kararlar']},
            'rag_degismedi': rapor['girdiler']['rag_degismedi']}
    print(json.dumps(ozet, ensure_ascii=False))
    if ozet['sozluk_beklenmeyen'] or ozet['sozluk_beklenen_eksik']:
        return 2
    if ozet['taban_farkli']:
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
