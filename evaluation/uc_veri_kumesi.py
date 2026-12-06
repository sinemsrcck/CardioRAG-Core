"""Üç normal şema veri kümesinin karşılaştırması (değerlendirme aracı; test değil). Veritabanı, API, yazma yok.

  python -m evaluation.uc_veri_kumesi --ilk <1652.sql> --guncel <2771.sql> --diger <innova.sql> [--cikti ...]

Kümeler: (a) ilk kalıcı aktarım (1652; yeniden üretilmiş dosya, makaleler metadata'sı en eski dump'tan), (b) güncel
(2771), (c) diğer ekip (Innova). Hiçbir küme referans değildir; doluluk artışı doğruluk değildir.

Küme başına:
  sayilar      tablo başına satır; 'klinik_sozluk' = 4 sözlük + 5 ilişki tablosu; 'fiziksel' = bütün tablolar
               (makaleler, icd10_who, tkd_kurallari dahil).
  doluluk      tablo × sütun (kümenin kendi sütunları): dolu / NULL / boş dizge; ortak şemada olmayan sütun işaretli.
  sema_farki   kümenin kendi DDL'i ile ortak şema (sql/kardiyo_tam_metin_6_normal.sql): ek / eksik sütun, NOT NULL,
               FK farkı.
  zorunlu      (1) şema NOT NULL (ortak şema; MySQL zaten zorlar, bütünlük denetimi), (2) içerik zorunlu: ilişki
               tablolarında kanit_cumle ve kanit_sayfa (CLAUDE.md: kanıt PDF sayfasında birebir) ve ana varlık
               (normal_karsilastir.ANA_VARLIK).
  baglantilar  ilişki tablolarında hastalik_id / semptom_id / tani_id / tedavi_id doluluğu ve farklı varlık sayısı.
  tekrar       ilişki tabloları: satir_no dışındaki bütün sütunları birebir aynı fazla satır / toplam. Ölçüt
               normal_iliski'nin tekrar elemesiyle aynıdır; ancak o eleme yalnız normal_iliski'nin ürettiği satırlara
               uygulanır (sonuc_aktarim / iliski_birlestir satırlarına değil), burada nihai tablo ölçülür. Sözlükler:
               normalize ad tekrarı (normal_sozluk.anahtar; UNIQUE(ad_tr / ad_en) birebir tekrarı zaten engeller).
  fk           ortak şema + kümenin kendi FK'leri: NULL olmayan değeri hedefte bulunmayan satır; PK tekrarı.
  null_sinifi  sezgisel ve 'olası'; kesin ayrım yapılamaz, kanıtsız NULL hata sayılmaz:
               bağlantı NULL'ı (sonuc hastalik/tani/tedavi, hastalik_tedavi.hastalik_id): kanıt cümlesinde aynı türden
               bir varlığın İngilizce adı (üç kümenin sözlük adlarının birleşimi; en az 4 karakter, sözcük sınırı)
               geçiyorsa 'cikarim_baglanti_eksikligi_olasi', geçmiyorsa 'kaynakta_yok_olasi'. Ad geçmesi bağlantı
               gerektirmez (birden çok varlık, olumsuzlama, farklı yan cümle); kısaltma ve yüzey biçimleri SQL'de
               olmadığı için kapsanmaz ('kaynakta yok' yönüne yanlılık).
               sayısal NULL (sonuc deger / ci95 / p; etki_turu 'sayısal değer yok' satırları hariç): kanıtta ilgili
               kalıp (p işleci; 95% CI ya da parantezli aralık; etki türü kısaltması + sayı) varsa
               'cikarim_eksikligi_olasi', yoksa 'kaynakta_yok_olasi'. Kanıt yoksa 'siniflanamaz'.
Kümeler arası: normal_karsilastir.sozluk_karsilastir / iliski_karsilastir (ID değil normalize ad + kanıt),
(b) ↔ (c) ve bilgi için (a) ↔ (c).
"""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from src import normal_karsilastir as K
from src import normal_sema as NS
from src.normal_iliski import ILISKI_TABLOLARI
from src.normal_sozluk import anahtar

CIKTI = Path('evaluation/reports/uc_veri_kumesi')
SOZLUK = ('hastalik', 'semptom', 'tani', 'tedavi')
ILISKI = tuple(ILISKI_TABLOLARI)
REFERANS = ('makaleler', 'icd10_who', 'tkd_kurallari')
VARLIK = ('hastalik_id', 'semptom_id', 'tani_id', 'tedavi_id')
ICERIK_ZORUNLU = ('kanit_cumle', 'kanit_sayfa')
NULL_BAGLANTI = {'sonuc': ('hastalik_id', 'tani_id', 'tedavi_id'), 'hastalik_tedavi': ('hastalik_id',)}
SAYISAL = ('deger', 'ci95', 'p')
KALIP = {'p': re.compile(r'\bp\s*[<=>≤≥]', re.I),
         'ci95': re.compile(r'95\s*%\s*(?:CI|confidence)|\bCI\b|\(\s*-?\d+(?:\.\d+)?\s*[–-]\s*-?\d+(?:\.\d+)?\s*\)', re.I),
         'deger': re.compile(r'\b(?:OR|HR|RR|IRR|AUC|SMD|MD|aOR|aHR)\b\s*[=:(]?\s*-?\d|odds ratio|hazard ratio|'
                             r'relative risk|area under the curve', re.I)}
NOTLAR = ['Hiçbir küme referans değildir; diğer ekip (c) de referans değildir.',
          'Doluluk artışı doğruluk değildir.',
          "(a) yeniden üretilmiş dosyadır (orijinal tarihsel mysqldump değil); makaleler metadata'sı en eski dump'tan "
          'alınmıştır, ilk sürümle birebir aynı olmayabilir.',
          "NULL sınıflaması sezgiseldir ve 'olası' etiketlidir; kaynakta yok ile çıkarım / bağlantı eksikliği kesin "
          'ayrılamaz. Kanıtsız NULL hata sayılmaz.']


def _bos(v):
    return v is None or (isinstance(v, str) and not v.strip())


# --- Ölçümler ---------------------------------------------------------------------------------------------------------

def sayilar(satirlar):
    t = {k: len(v) for k, v in sorted(satirlar.items())}
    return {'tablo': t, 'klinik_sozluk': sum(t.get(x, 0) for x in SOZLUK + ILISKI), 'fiziksel': sum(t.values())}


def doluluk(semalar, satirlar, ortak):
    out = {}
    for tablo, sema in sorted(semalar.items()):
        rows = satirlar.get(tablo, [])
        ortak_sut = set((ortak.get(tablo) or {}).get('sutunlar', []))
        out[tablo] = {c: {'dolu': sum(not _bos(r.get(c)) for r in rows), 'null': sum(r.get(c) is None for r in rows),
                          'bos_dizge': sum(isinstance(r.get(c), str) and not r[c].strip() for r in rows),
                          'yalniz_bu_kumede': bool(ortak) and c not in ortak_sut}
                      for c in sema['sutunlar']}
    return out


def sema_farki(semalar, ortak):
    out = {}
    for tablo in sorted(set(semalar) | set(ortak)):
        s, o = semalar.get(tablo), ortak.get(tablo)
        if s is None or o is None:
            out[tablo] = {'tablo': 'yalniz_ortak_semada' if s is None else 'yalniz_bu_kumede'}
            continue
        f = {'ek_sutun': [c for c in s['sutunlar'] if c not in o['sutunlar']],
             'eksik_sutun': [c for c in o['sutunlar'] if c not in s['sutunlar']],
             'not_null_ek': sorted(s['not_null'] - o['not_null']), 'not_null_eksik': sorted(o['not_null'] - s['not_null']),
             'fk_ek': sorted(map(list, set(s['fk']) - set(o['fk']))), 'fk_eksik': sorted(map(list, set(o['fk']) - set(s['fk'])))}
        f = {k: v for k, v in f.items() if v}
        if f:
            out[tablo] = f
    return out


def zorunlu(satirlar, ortak):
    sema_nn = {}
    for tablo, o in ortak.items():
        rows = satirlar.get(tablo, [])
        if rows:
            sema_nn[tablo] = {c: sum(_bos(r.get(c)) for r in rows) for c in sorted(o['not_null'])}
    icerik = {}
    for tablo in ILISKI:
        rows = satirlar.get(tablo, [])
        alanlar = ICERIK_ZORUNLU + K.ANA_VARLIK[tablo]
        icerik[tablo] = {c: {'dolu': sum(not _bos(r.get(c)) for r in rows), 'toplam': len(rows)} for c in alanlar}
    return {'sema_not_null_bos': sema_nn,
            'icerik': icerik,
            'dayanak': {'kanit_cumle / kanit_sayfa': 'CLAUDE.md: kanıt cümlesi belirtilen PDF sayfasında birebir',
                        'ana varlık': 'normal_karsilastir.ANA_VARLIK (ilişkinin eşleşme anahtarı)'}}


def baglantilar(satirlar):
    out = {}
    for tablo in ILISKI:
        rows = satirlar.get(tablo, [])
        out[tablo] = {c: {'dolu': sum(r.get(c) is not None for r in rows), 'toplam': len(rows),
                          'farkli_varlik': len({r[c] for r in rows if r.get(c) is not None})}
                      for c in VARLIK if rows and c in rows[0]}
    return out


def tekrar(satirlar):
    iliski = {}
    for tablo in ILISKI:
        rows = satirlar.get(tablo, [])
        c = Counter(json.dumps([[k, v] for k, v in sorted(r.items()) if k != 'satir_no'], ensure_ascii=False,
                               default=str) for r in rows)
        fazla = sum(n - 1 for n in c.values() if n > 1)
        iliski[tablo] = {'fazla': fazla, 'toplam': len(rows), 'oran': round(fazla / len(rows), 4) if rows else None,
                         'grup': sum(1 for n in c.values() if n > 1)}
    sozluk = {}
    for tablo in SOZLUK:
        rows = satirlar.get(tablo, [])
        sozluk[tablo] = {}
        for alan in ('ad_en', 'ad_tr'):
            c = Counter(anahtar(r.get(alan)) for r in rows if not _bos(r.get(alan)))
            sozluk[tablo][alan] = {'fazla_olasi': sum(n - 1 for n in c.values() if n > 1), 'toplam': len(rows),
                                   'ornek': sorted(k for k, n in c.items() if n > 1)[:10]}
    return {'iliski': iliski, 'sozluk_normalize_ad': sozluk}


def fk_butunlugu(semalar, satirlar, ortak):
    fkler = defaultdict(set)
    for kaynak in (ortak, semalar):
        for tablo, s in kaynak.items():
            for fk in s['fk']:
                fkler[tablo].add(fk)
    ihlal = {}
    for tablo, fks in sorted(fkler.items()):
        rows = satirlar.get(tablo, [])
        for cols, hedef, hcols in sorted(fks):
            hedef_deger = {tuple(r.get(c) for c in hcols) for r in satirlar.get(hedef, [])}
            kotu = [tuple(r.get(c) for c in cols) for r in rows
                    if all(r.get(c) is not None for c in cols) and tuple(r.get(c) for c in cols) not in hedef_deger]
            ihlal[f"{tablo}({','.join(cols)}) -> {hedef}({','.join(hcols)})"] = {
                'kontrol': sum(all(r.get(c) is not None for c in cols) for r in rows), 'ihlal': len(kotu),
                'ornek': sorted({str(k) for k in kotu})[:10]}
    pk = {}
    for tablo, s in sorted(semalar.items()):
        if s['pk']:
            c = Counter(tuple(r.get(x) for x in s['pk']) for r in satirlar.get(tablo, []))
            pk[tablo] = sum(n - 1 for n in c.values() if n > 1)
    return {'fk': ihlal, 'pk_tekrari': pk}


def terim_kaliplari(kumeler):
    """Tür başına üç kümenin sözlük ad_en birleşimi -> tek düzenli ifade (en az 4 karakter, sözcük sınırı)."""
    out = {}
    for tur in ('hastalik', 'tani', 'tedavi'):
        adlar = sorted({str(r['ad_en']).strip() for k in kumeler for r in k.get(tur, [])
                        if not _bos(r.get('ad_en')) and len(str(r['ad_en']).strip()) >= 4},
                       key=lambda s: (-len(s), s.casefold()))
        out[tur] = re.compile(r'(?<!\w)(?:' + '|'.join(re.escape(a) for a in adlar) + r')(?!\w)', re.I) if adlar else None
    return out


def null_sinifi(satirlar, kaliplar):
    out = {}
    for tablo, alanlar in NULL_BAGLANTI.items():
        for alan in alanlar:
            c = Counter()
            for r in satirlar.get(tablo, []):
                if r.get(alan) is not None:
                    continue
                k = r.get('kanit_cumle')
                kalip = kaliplar.get(alan[:-3])
                if _bos(k):
                    c['siniflanamaz'] += 1
                elif kalip is not None and kalip.search(k):
                    c['cikarim_baglanti_eksikligi_olasi'] += 1
                else:
                    c['kaynakta_yok_olasi'] += 1
            out[f'{tablo}.{alan}'] = dict(sorted(c.items()))
    for alan in SAYISAL:
        c = Counter()
        for r in satirlar.get('sonuc', []):
            if not _bos(r.get(alan)) or r.get('etki_turu') == 'sayısal değer yok':
                continue
            k = r.get('kanit_cumle')
            if _bos(k):
                c['siniflanamaz'] += 1
            elif KALIP[alan].search(k):
                c['cikarim_eksikligi_olasi'] += 1
            else:
                c['kaynakta_yok_olasi'] += 1
        out[f'sonuc.{alan}'] = dict(sorted(c.items()))
    return out


def kume_raporu(semalar, satirlar, ortak, kaliplar):
    return {'sayilar': sayilar(satirlar), 'doluluk': doluluk(semalar, satirlar, ortak),
            'sema_farki': sema_farki(semalar, ortak), 'zorunlu': zorunlu(satirlar, ortak),
            'baglantilar': baglantilar(satirlar), 'tekrar': tekrar(satirlar),
            'fk': fk_butunlugu(semalar, satirlar, ortak), 'null_sinifi': null_sinifi(satirlar, kaliplar)}


def _karsilastirma(bizim, diger):
    b = {t: bizim.get(t, []) for t in K.TABLOLAR}
    d = {t: diger.get(t, []) for t in K.TABLOLAR}
    s = K.sozluk_karsilastir(b, d)['ozet']
    i = K.iliski_karsilastir(b, d)['ozet']
    return {'sozluk': {t: {k: v for k, v in x.items() if k not in ('icd10_ortak_ad_eslesmeyen',)}
                       for t, x in s['turler'].items()},
            'iliski': {t: {k: v for k, v in x.items() if k != 'makaleler'} for t, x in i['tablolar'].items()},
            'not': i['not']}


def _sha(yol):
    return hashlib.sha256(Path(yol).read_bytes()).hexdigest()


def rapor_olustur(yollar, ortak_sema=NS.KAYNAK_SQL):
    ortak, _ = K.dump_oku(ortak_sema)
    okunan = {ad: K.dump_oku(y) for ad, y in yollar.items()}
    kaliplar = terim_kaliplari([s for _, s in okunan.values()])
    return {'notlar': NOTLAR,
            'girdiler': {ad: {'yol': Path(y).as_posix(), 'sha256': _sha(y)} for ad, y in yollar.items()},
            'ortak_sema': Path(ortak_sema).as_posix(),
            'kumeler': {ad: kume_raporu(se, sa, ortak, kaliplar) for ad, (se, sa) in okunan.items()},
            'karsilastirma': {f'{x}_{y}': _karsilastirma(okunan[x][1], okunan[y][1])
                              for x, y in (('guncel', 'diger'), ('ilk', 'diger')) if x in okunan and y in okunan}}


# --- Markdown ---------------------------------------------------------------------------------------------------------

def markdown(r):
    ad = list(r['kumeler'])
    K_ = r['kumeler']
    st = ['# Üç veri kümesi: (a) ilk 1652, (b) güncel 2771, (c) Innova ba91e0e', '']
    st += [f'- {n}' for n in r['notlar']]
    st += [f"- {a}: `{g['yol']}` ({g['sha256'][:12]}…)" for a, g in r['girdiler'].items()]
    st += ['', '## Kayıt sayıları', '', '| tablo | ' + ' | '.join(ad) + ' |', '|---|' + '---|' * len(ad)]
    tablolar = sorted({t for k in K_.values() for t in k['sayilar']['tablo']})
    st += [f'| {t} | ' + ' | '.join(str(K_[a]['sayilar']['tablo'].get(t, '—')) for a in ad) + ' |' for t in tablolar]
    st += ['| **klinik + sözlük** | ' + ' | '.join(str(K_[a]['sayilar']['klinik_sozluk']) for a in ad) + ' |',
           '| **fiziksel (tümü)** | ' + ' | '.join(str(K_[a]['sayilar']['fiziksel']) for a in ad) + ' |']
    st += ['', '## Bağlantılar (dolu / toplam; farklı varlık)', '', '| tablo.sütun | ' + ' | '.join(ad) + ' |',
           '|---|' + '---|' * len(ad)]
    for t in ILISKI:
        for c in VARLIK:
            hucre = [K_[a]['baglantilar'][t].get(c) for a in ad]
            if any(hucre):
                st.append(f'| {t}.{c} | ' + ' | '.join(f"{h['dolu']}/{h['toplam']} ({h['farkli_varlik']})" if h else '—'
                                                      for h in hucre) + ' |')
    st += ['', '## İçerik zorunlu alanlar (dolu / toplam)', '', '| tablo.sütun | ' + ' | '.join(ad) + ' |',
           '|---|' + '---|' * len(ad)]
    for t in ILISKI:
        for c in K_[ad[0]]['zorunlu']['icerik'][t]:
            st.append(f'| {t}.{c} | ' + ' | '.join(
                f"{K_[a]['zorunlu']['icerik'][t][c]['dolu']}/{K_[a]['zorunlu']['icerik'][t][c]['toplam']}" for a in ad) + ' |')
    st += ['', 'Şema NOT NULL (ortak şema) boş değer: ' + '; '.join(
        f"{a}: {sum(v for t in K_[a]['zorunlu']['sema_not_null_bos'].values() for v in t.values())}" for a in ad)]
    st += ['', '## Tekrar (satir_no dışındaki bütün sütunlar birebir; fazla / toplam)', '',
           '| tablo | ' + ' | '.join(ad) + ' |', '|---|' + '---|' * len(ad)]
    for t in ILISKI:
        st.append(f'| {t} | ' + ' | '.join(
            f"{K_[a]['tekrar']['iliski'][t]['fazla']}/{K_[a]['tekrar']['iliski'][t]['toplam']}" for a in ad) + ' |')
    for t in SOZLUK:
        st.append(f'| {t} (normalize ad_en / ad_tr, olası) | ' + ' | '.join(
            f"{K_[a]['tekrar']['sozluk_normalize_ad'][t]['ad_en']['fazla_olasi']} / "
            f"{K_[a]['tekrar']['sozluk_normalize_ad'][t]['ad_tr']['fazla_olasi']}" for a in ad) + ' |')
    st += ['', 'Ölçüt normal_iliski tekrar elemesiyle aynı (satir_no dışındaki bütün sütunlar); o eleme yalnız '
               "normal_iliski'nin ürettiği satırlara uygulanır, burada nihai tablo ölçülür."]
    st += ['', '## FK bütünlüğü (ihlal / denetlenen) ve PK tekrarı', '']
    for a in ad:
        f = K_[a]['fk']
        kotu = {k: v for k, v in f['fk'].items() if v['ihlal']}
        st.append(f"- {a}: FK ihlali {sum(v['ihlal'] for v in f['fk'].values())} "
                  f"({ {k: (v['ihlal'], v['ornek'][:3]) for k, v in kotu.items()} }); PK tekrarı "
                  f"{sum(f['pk_tekrari'].values())}")
    st += ['', '## Şema farkı (kümenin kendi DDL\'i ↔ ortak şema)', '']
    st += [f"- {a}: {K_[a]['sema_farki'] or 'fark yok'}" for a in ad]
    st += ['', "## NULL sınıflaması (sezgisel, 'olası')", '', '| alan | ' + ' | '.join(ad) + ' |',
           '|---|' + '---|' * len(ad)]
    for alan in K_[ad[0]]['null_sinifi']:
        st.append(f'| {alan} | ' + ' | '.join(str(K_[a]['null_sinifi'][alan]) for a in ad) + ' |')
    st += ['', 'Sınırlama: ad eşleşmesi bağlantı gerektirmez (birden çok varlık, olumsuzlama, farklı yan cümle); '
               "kısaltmalar ve yüzey biçimleri SQL'de yok, kapsanmaz."]
    for anah, x in r['karsilastirma'].items():
        st += ['', f'## Kümeler arası örtüşme: {anah} (ID değil normalize ad + kanıt)', '', f"{x['not']}", '',
               '| tablo | bizde | diğerde | ortak | yalnız bizde | yalnız diğerde |', '|---|---|---|---|---|---|']
        for t, v in x['sozluk'].items():
            st.append(f"| {t} | {v['bizde']} | {v['digerde']} | {v['ortak']} | {v['yalniz_bizde']} | {v['yalniz_digerde']} |")
        for t, v in x['iliski'].items():
            st.append(f"| {t} | {v['bizde']} | {v['digerde']} | {v['ortak']} | {v['yalniz_bizde']} | {v['yalniz_digerde']} |")
    st += ['', 'Sütun bazında doluluk ayrıntısı rapor.json içinde (kumeler.<ad>.doluluk).']
    return '\n'.join(st) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--ilk', required=True, help='(a) ilk 1652 SQL')
    ap.add_argument('--guncel', required=True, help='(b) güncel 2771 mysqldump')
    ap.add_argument('--diger', required=True, help='(c) Innova SQL')
    ap.add_argument('--ortak-sema', default=NS.KAYNAK_SQL)
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    r = rapor_olustur({'ilk': args.ilk, 'guncel': args.guncel, 'diger': args.diger}, args.ortak_sema)
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'rapor.json').write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(r), encoding='utf-8')
    print(json.dumps({a: k['sayilar'] for a, k in r['kumeler'].items()}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
