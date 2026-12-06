"""Sözlük değişikliğinin (önceki -> güncel sözlük) sonuc tablosunun SQL satırlarındaki bağlantılara etkisi ve ayrı
düzeltme planı (değerlendirme aracı; test değil). Veritabanı, API, yazma yok: girdiler salt okunur, düzeltme planı
yalnız dosyaya yazılır, SQL'e uygulanmaz.

  python -m evaluation.sonuc_baglanti_duzeltme --rag <kok> --sql <mysqldump.sql> [--onceki-sozluk ...] \\
      [--guncel-sozluk ...] [--sozluk-kayit ...] [--iliski ...] [--aktarim-disi ...] [--pdf-klasoru ...] [--cikti ...]

Yöntem. sonuc_aktarim.plan_olustur yalnız NULL alanı doldurur; SQL'deki dolu bir bağlantının yeni sözlükle düşmesi
gerektiği ancak tabandan yeniden oynatmayla görülebilir. Taban = ilişki modülünün sonuc satırları (--iliski,
satirlar.sonuc). Donmuş RAG kayıtları önceki ve güncel sözlükle ayrı kopyalarda çözülür (sonuc_baglanti_fark.coz),
ana aktarım komutuyla aynı süzgeçten geçer (dogrula, tablo_bolumlerini_ekle, tablo_bolumu_zorunlu, kilitli NULL
kararları) ve her biri tabana ayrı oynatılır. Aktarım dışı kararlar oynatmada UYGULANMAZ (ham sözlük etkisi); her
alan için ayrıca işaretlenir. Kararlar yalnız tamamlamaları süzer (sonuc_aktarim._haric_uygula): yeni satırı
etkilemez.

Her SQL satırı ve bağlantı alanı için s = SQL, o = önceki sözlükle oynatma, g = güncel sözlükle oynatma:
  degisiklik_yok      s == o == g
  duzeltme            o != g, s == o       öneri: s -> g (yalnız satır hizası doğrulanmışsa)
  zaten_guncel        o != g, s == g
  inceleme            o != g, s ne o ne g; ya da satırın bağlantı dışı sütunları oynatmayla uyuşmuyor (satir_no kayması)
  sozlukten_bagimsiz  o == g, s != o       (sözlük değişikliğinden gelmiyor; yalnız bilgi, öneri yok)
  replay_disi         satır oynatmada yok  (ör. başka bir aktarımın satırı; öneri yok)
Alan başına sınıf sayılarının toplamı SQL satır sayısına eşittir.

Ek denetim (kesin kanıt değil): değişen yüzey biçimleri sözlük farkından ve kayıt defterinin belgeye özel
biçimlerinden türetilir (kodda sabit sözcük yok); SQL'de kanit_cumle / olcut içinde geçen satırlar listelenir.
Bağlama aday metnini (klinik_bilgi_en) de kullanır; SQL'de o alan yoktur. Oynatmanın yeniden hesaplamadığı taban
satırları (o == g) 'taban_metin_eslesmesi' olarak elle incelemeye ayrılır.

Çıkış kodları: 2 sözlük farkı beklenenden farklı (beklenmeyen ya da eksik); 3 önceki sözlükle yeniden çözüm donmuş
bağlantıları vermiyor; 4 iki oynatma tutarsız (anahtar kümesi / bağlantı dışı sütunlar farklı) ya da hedefte
olmayan kimlik.
"""
import argparse
import copy
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from evaluation import sonuc_baglanti_fark as F
from src import sonuc_baglanti as B

ALANLAR = F.ALANLAR
ALAN_TURU = {'hastalik_id': 'hastalik', 'tani_id': 'tani', 'tedavi_id': 'tedavi'}
ICERIK_SUTUNLARI = ('olcut', 'etki_turu', 'deger', 'ci95', 'p', 'yon', 'baglam', 'kanit_sayfa', 'kanit_cumle')
SINIFLAR = ('degisiklik_yok', 'duzeltme', 'zaten_guncel', 'inceleme', 'sozlukten_bagimsiz', 'replay_disi')
BICIM = 'sonuc-baglanti-duzeltme-v1'
CIKTI = Path('evaluation/reports/sonuc_baglanti_duzeltme')
KIMLIK_AYRAC = '\x1f'


class OynatmaHatasi(ValueError):
    pass


def _pk(r):
    return (r['makale_id'], int(r['satir_no']))


def _deger(v):
    """Karşılaştırma için: NULL ayrı, diğerleri metin (dökümdeki int / str ile JSON'daki aynı değer eşit)."""
    return None if v is None else str(v)


# --- Oynatma ----------------------------------------------------------------------------------------------------------

def aktarim_suzgeci(kayitlar, pdf_klasoru):
    """Ana aktarım komutunun (sonuc_aktarim.main) süzgeci, kopya üzerinde: dogrula (sayfa metni gerektirmeyen
    denetimler) + tablo_bolumlerini_ekle. Girdi kayıtları değişmez."""
    from src import sonuc_aktarim as A
    from src.sonuc_cikarim import dogrula
    gecerli = [copy.deepcopy(k) for k in kayitlar
               if not [h for h in dogrula(k, k['kanit_cumle']) if 'pdf_sayfasinda' not in h]]
    A.tablo_bolumlerini_ekle(gecerli, pdf_klasoru)
    return gecerli


def oynat(taban, kayitlar, *, kilitli, kimlikler, plan_olustur=None):
    """Tabana plan_olustur'u (aktarım dışı kararlar uygulanmadan) uygular. Dönüş: (plan, {pk: satır}, {pk: 'taban' |
    'yeni'}). Tamamlama yalnız NULL alanı doldurur; yeni satır var olan anahtarı ezerse hata."""
    if plan_olustur is None:
        from src.sonuc_aktarim import plan_olustur
    plan = plan_olustur(copy.deepcopy(kayitlar), copy.deepcopy(taban), kilitli=kilitli, kimlikler=kimlikler,
                        haric=frozenset(), tablo_bolumu_zorunlu=True)
    satirlar = {_pk(r): dict(r) for r in taban}
    kaynak = {pk: 'taban' for pk in satirlar}
    for t in plan['tamamla']:
        pk = (t['pk'][0], int(t['pk'][1]))
        for a, v in t['degerler'].items():
            if satirlar[pk].get(a) is None:
                satirlar[pk][a] = v
    for e in plan['ekle']:
        pk = _pk(e)
        if pk in satirlar:
            raise OynatmaHatasi(f'yeni satır var olan anahtarla çakışıyor: {pk}')
        satirlar[pk] = dict(e)
        kaynak[pk] = 'yeni'
    return plan, satirlar, kaynak


def oynatma_tutarliligi(once, sonra):
    """İki oynatmanın anahtar kümeleri ve bağlantı dışı sütunları aynı olmalı; değilse hata listesi."""
    hatalar = []
    if set(once) != set(sonra):
        hatalar.append(f'anahtar kümesi farklı: yalnız önce {sorted(set(once) - set(sonra))[:5]}, '
                       f'yalnız sonra {sorted(set(sonra) - set(once))[:5]}')
    for pk in sorted(set(once) & set(sonra)):
        fark = [c for c in ICERIK_SUTUNLARI if _deger(once[pk].get(c)) != _deger(sonra[pk].get(c))]
        if fark:
            hatalar.append(f'{pk}: bağlantı dışı sütun farklı {fark}')
    return hatalar


# --- Sınıflandırma ----------------------------------------------------------------------------------------------------

def sinif(s, o, g):
    if o == g:
        return 'degisiklik_yok' if s == o else 'sozlukten_bagimsiz'
    if s == o:
        return 'duzeltme'
    if s == g:
        return 'zaten_guncel'
    return 'inceleme'


def hiza_farki(sql_satiri, oynatma_satiri):
    """SQL satırı ile oynatmadaki aynı anahtarlı satırın farklı bağlantı dışı sütunları (boş = hizalı)."""
    return [c for c in ICERIK_SUTUNLARI if _deger(sql_satiri.get(c)) != _deger(oynatma_satiri.get(c))]


def satir_kimligi(r):
    """kanit_cumle, olcut, deger'in sha256'sı; NULL'lar atlanır (MySQL CONCAT_WS(0x1f, ...) ile aynı)."""
    parcalar = [r.get(c) for c in ('kanit_cumle', 'olcut', 'deger')]
    metin = KIMLIK_AYRAC.join(str(p) for p in parcalar if p is not None)
    return hashlib.sha256(metin.encode('utf-8')).hexdigest()


def siniflandir(sql, once, sonra, kaynak, haric):
    """sql: SQL sonuc satırları; once / sonra: oynatma satırları {pk: satır}; kaynak: {pk: 'taban' | 'yeni'};
    haric: aktarım dışı kararlar {(makale_id, satir_no, alan)}. Dönüş: alan kayıtları listesi (SQL sırası)."""
    out = []
    for r in sorted(sql, key=_pk):
        pk = _pk(r)
        hiza = None if pk not in once else hiza_farki(r, once[pk])
        for alan in ALANLAR:
            s = r.get(alan)
            o = once[pk].get(alan) if pk in once else None
            g = sonra[pk].get(alan) if pk in sonra else None
            if pk not in once:
                snf = 'replay_disi'
            else:
                snf = sinif(s, o, g)
                if hiza and snf != 'degisiklik_yok':
                    snf = 'inceleme'
            out.append({'makale_id': pk[0], 'satir_no': pk[1], 'alan': alan, 'sinif': snf,
                        'sql': s, 'onceki': o, 'guncel': g, 'satir_kaynagi': kaynak.get(pk),
                        'hiza_farki': hiza, 'aktarim_disi': (*pk, alan) in haric})
    return out


def sinif_sayilari(alanlar):
    sayac = {a: Counter() for a in ALANLAR}
    for x in alanlar:
        sayac[x['alan']][x['sinif']] += 1
    return {a: {s: sayac[a][s] for s in SINIFLAR} for a in ALANLAR}


def aktarim_disi_notu(x):
    if not x['aktarim_disi']:
        return None
    if x['satir_kaynagi'] == 'yeni':
        return ('aktarım dışı karar bu satırı etkilemez (yeni satır; kararlar yalnız tamamlamayı süzer): SQL değeri '
                'ne kararla ne sözlükle açıklanır')
    return 'taban satırı: karar tamamlamayı engelliyor; güncel sözlükle karar sözlük açısından gereksiz olabilir'


# --- Kaynak kayıtlar --------------------------------------------------------------------------------------------------

def ayni_kanitli_kayitlar(makale_id, kanit, once_bel, sonra_bel):
    """SQL satırıyla aynı makale ve kanıt anahtarındaki RAG kayıtları; önceki / güncel bağlantı ve gerekçe."""
    from src.sonuc_aktarim import _kanit_anahtari
    anahtar = _kanit_anahtari(kanit)
    out = []
    for (man, xs), (_, ys) in zip(once_bel, sonra_bel):
        for i, (x, y) in enumerate(zip(xs, ys)):
            if y.get('makale_id') == makale_id and _kanit_anahtari(y.get('kanit_cumle')) == anahtar:
                out.append({'sira': i, 'document_id': man['document_id'], 'sayfa': y.get('sayfa'),
                            'etken': y.get('etken'), 'olcut': y.get('olcut'),
                            'onceki': {a: x.get(a) for a in ALANLAR}, 'guncel': {a: y.get(a) for a in ALANLAR},
                            'gerekce': {'onceki': x.get('baglanti_nedenleri'), 'guncel': y.get('baglanti_nedenleri')}})
    return out


# --- Metin taraması ---------------------------------------------------------------------------------------------------

def degisen_bicimler(fark, kayit=None, belgeler=()):
    """Sözlük farkından değişen (tür, id) ve biçimleri: yüzey biçimi eklenen / çıkan + kayıt defterindeki belgeye
    özel biçimler. Dönüş: [{'tur', 'id', 'bicimler': [...], 'belge_bicimleri': {document_id: [...]}}]."""
    from src.normal_sozluk import belge_yuzey_bicimleri
    out = []
    for f in fark:
        if f.get('alan') != 'yuzey_bicimleri':
            continue
        belge = {}
        if kayit:
            for doc in belgeler:
                b = belge_yuzey_bicimleri(kayit, f['tur'], f['id'], doc)
                if b:
                    belge[doc] = list(b)
        out.append({'tur': f['tur'], 'id': f['id'], 'bicimler': [*f.get('eklenen', []), *f.get('cikan', [])],
                    'belge_bicimleri': belge})
    return out


def metin_taramasi(sql, bicimler, makale_belge, alan_sinifi, iliski_gerekce=None):
    """kanit_cumle / olcut içinde değişen biçim geçen SQL satırları (sözcük sınırıyla, büyük-küçük harf duyarsız)."""
    out = []
    for r in sorted(sql, key=_pk):
        pk = _pk(r)
        metin = f"{r.get('kanit_cumle') or ''} {r.get('olcut') or ''}"
        doc = makale_belge.get(r['makale_id'])
        for b in bicimler:
            formlar = [*b['bicimler'], *b['belge_bicimleri'].get(doc, [])]
            eslesen = sorted({f for f in formlar if re.search(rf'(?<!\w){re.escape(f)}(?!\w)', metin, re.I)})
            if not eslesen:
                continue
            alan = f"{b['tur']}_id"
            x = alan_sinifi.get((*pk, alan), {})
            out.append({'makale_id': pk[0], 'satir_no': pk[1], 'tur': b['tur'], 'id': b['id'], 'eslesen': eslesen,
                        'alan': alan, 'sql': r.get(alan), 'sinif': x.get('sinif'),
                        'satir_kaynagi': x.get('satir_kaynagi'),
                        'taban_metin_eslesmesi': x.get('satir_kaynagi') == 'taban' and x.get('onceki') == x.get('guncel'),
                        'iliski_gerekcesi': (iliski_gerekce or {}).get(pk), 'kanit_cumle': r.get('kanit_cumle')})
    return out


def iliski_gerekceleri(iliski):
    """İlişki modülü çıktısında sonuc satırlarının bağlantı gerekçeleri {pk: baglantilar}."""
    return {_pk(x): x.get('baglantilar') for x in (iliski or {}).get('eslesme') or [] if x.get('tablo') == 'sonuc'}


# --- Düzeltme planı ---------------------------------------------------------------------------------------------------

def _sql_dizge(s):
    return "'" + str(s).replace('\\', '\\\\').replace("'", "''") + "'"


def _sql_deger(v):
    return 'NULL' if v is None else str(int(v))


def update_onizleme(o):
    """Yalnız metin: çalıştırılmaz. Mevcut değer ve satır kimliği tutmazsa 0 satır etkiler."""
    return (f"UPDATE `sonuc` SET `{o['alan']}` = {_sql_deger(o['onerilen'])} "
            f"WHERE `makale_id` = {_sql_dizge(o['makale_id'])} AND `satir_no` = {int(o['satir_no'])} "
            f"AND `{o['alan']}` <=> {_sql_deger(o['mevcut'])} "
            f"AND SHA2(CONCAT_WS(0x1f, `kanit_cumle`, `olcut`, `deger`), 256) = '{o['satir_kimligi']}';")


def duzeltme_plani(alanlar, sql, once_bel, sonra_bel, sql_kimligi):
    satir = {_pk(r): r for r in sql}
    oneriler = []
    for x in alanlar:
        if x['sinif'] != 'duzeltme':
            continue
        r = satir[(x['makale_id'], x['satir_no'])]
        o = {'makale_id': x['makale_id'], 'satir_no': x['satir_no'], 'alan': x['alan'], 'mevcut': x['sql'],
             'onerilen': x['guncel'], 'satir_kimligi': satir_kimligi(r), 'satir_kaynagi': x['satir_kaynagi'],
             'aktarim_disi': x['aktarim_disi'], 'kanit_sayfa': r.get('kanit_sayfa'), 'olcut': r.get('olcut'),
             'kanit_cumle': r.get('kanit_cumle'),
             'kaynak_kayitlar': ayni_kanitli_kayitlar(x['makale_id'], r.get('kanit_cumle'), once_bel, sonra_bel)}
        o['update_onizleme'] = update_onizleme(o)
        oneriler.append(o)
    return {'bicim': BICIM, 'uygulanmadi': True, 'sql': sql_kimligi,
            'aciklama': 'Önceki -> güncel sözlük değişikliğinin gerektirdiği sonuc bağlantı düzeltmeleri. Bu dosya SQL\'e '
                        'uygulanmadı; yazım kararı aktarım sahibinindir. Öneri yalnız mevcut değer ve satır kimliği '
                        'tutarsa geçerlidir.',
            'oneriler': oneriler}


# --- Rapor ------------------------------------------------------------------------------------------------------------

def _dosya_sha256(yol):
    return hashlib.sha256(Path(yol).read_bytes()).hexdigest()


def rapor_olustur(args, *, suzgec=aktarim_suzgeci, plan_olustur=None):
    from src import sonuc_aktarim as A
    from src.normal_sozluk import kayit_oku
    belgeler = F.rag_oku(args.rag)
    onceki, guncel = F._json(args.onceki_sozluk), F._json(args.guncel_sozluk)
    kayit = kayit_oku(args.sozluk_kayit) if args.sozluk_kayit else None
    sql_metin = Path(args.sql).read_text(encoding='utf-8')
    sql = F.dump_tablosu(sql_metin, 'sonuc')
    kimlikler = {t: {r[f'{t}_id'] for r in F.dump_tablosu(sql_metin, t)} for t in ('hastalik', 'tani', 'tedavi')}
    iliski = F._json(args.iliski)
    taban = iliski['satirlar']['sonuc']
    kilitli = A.kilitli_bos_alanlar(iliski)
    haric = A.aktarim_disi_oku(args.aktarim_disi)
    if args.sayfalar is None:
        from src.pilot_clinical import pdf_pages
        sayfalar = {man['document_id']: pdf_pages(Path(args.pdf_klasoru) / man['pdf'])[1] for man, _ in belgeler}
    else:
        sayfalar = args.sayfalar

    fark = F.sozluk_farki(onceki, guncel)
    beklenmeyen = [f for f in fark if f not in args.beklenen_fark]
    eksik = [f for f in args.beklenen_fark if f not in fark]
    once_bel = F.coz(belgeler, onceki, kayit, sayfalar)
    sonra_bel = F.coz(belgeler, guncel, kayit, sayfalar)
    donmus_fark = F.baglanti_farklari(belgeler, once_bel)

    plan_o, once, kaynak = oynat(taban, suzgec(F._duz(once_bel), args.pdf_klasoru), kilitli=kilitli,
                                 kimlikler=kimlikler, plan_olustur=plan_olustur)
    plan_g, sonra, _ = oynat(taban, suzgec(F._duz(sonra_bel), args.pdf_klasoru), kilitli=kilitli,
                             kimlikler=kimlikler, plan_olustur=plan_olustur)
    tutarsiz = oynatma_tutarliligi(once, sonra)
    eksik_kimlik = (plan_o.get('eksik_kimlik') or []) + (plan_g.get('eksik_kimlik') or [])

    alanlar = siniflandir(sql, once, sonra, kaynak, haric)
    for x in alanlar:
        x['not'] = aktarim_disi_notu(x)
    alan_sinifi = {(x['makale_id'], x['satir_no'], x['alan']): x for x in alanlar}
    makale_belge = {man['makale_id']: man['document_id'] for man, _ in belgeler}
    bicimler = degisen_bicimler(fark, kayit, sorted(makale_belge.values()))
    tarama = metin_taramasi(sql, bicimler, makale_belge, alan_sinifi, iliski_gerekceleri(iliski))
    sql_satiri = {_pk(r): r for r in sql}

    def ayrinti(x):
        r = sql_satiri[(x['makale_id'], x['satir_no'])]
        return {**x, 'olcut': r.get('olcut'), 'kanit_sayfa': r.get('kanit_sayfa'), 'kanit_cumle': r.get('kanit_cumle'),
                'kaynak_kayitlar': ayni_kanitli_kayitlar(x['makale_id'], r.get('kanit_cumle'), once_bel, sonra_bel)}

    sql_kimligi = {'yol': Path(args.sql).as_posix(), 'sha256': _dosya_sha256(args.sql), 'sonuc_satiri': len(sql)}
    plan = duzeltme_plani(alanlar, sql, once_bel, sonra_bel, sql_kimligi)
    hiza_bozuk = sorted({(x['makale_id'], x['satir_no']) for x in alanlar if x['hiza_farki']})
    rapor = {
        'bicim': BICIM,
        'girdiler': {'rag': Path(args.rag).as_posix(),
                     'rag_kayitlar_icerik_sha256': {m['document_id']: B.icerik_hash(k) for m, k in belgeler},
                     'onceki_sozluk': B.dosya_kimligi(args.onceki_sozluk, onceki),
                     'guncel_sozluk': B.dosya_kimligi(args.guncel_sozluk, guncel),
                     'sozluk_kayit': Path(args.sozluk_kayit).as_posix() if args.sozluk_kayit else None,
                     'sql': sql_kimligi, 'iliski': Path(args.iliski).as_posix(), 'taban_satiri': len(taban),
                     'aktarim_disi': Path(args.aktarim_disi).as_posix()},
        'sozluk_farki': {'farklar': fark, 'beklenmeyen': beklenmeyen, 'beklenen_eksik': eksik},
        'donmus_taban': {'kayit': sum(len(k) for _, k in belgeler), 'donmusten_farkli': len(donmus_fark),
                         'ornekler': donmus_fark[:10]},
        'oynatma': {'onceki_ozet': plan_o['ozet'], 'guncel_ozet': plan_g['ozet'], 'tutarsizlik': tutarsiz,
                    'eksik_kimlik': eksik_kimlik, 'satir': len(once),
                    'sql_de_olmayan': [list(pk) for pk in sorted(set(once) - set(sql_satiri))],
                    'oynatmada_olmayan': [list(pk) for pk in sorted(set(sql_satiri) - set(once))],
                    'hiza_bozuk': [list(pk) for pk in hiza_bozuk]},
        'siniflar': sinif_sayilari(alanlar),
        'liste': {s: [ayrinti(x) for x in alanlar if x['sinif'] == s]
                  for s in ('duzeltme', 'zaten_guncel', 'inceleme', 'sozlukten_bagimsiz')},
        'replay_disi': [[x['makale_id'], x['satir_no']] for x in alanlar
                        if x['sinif'] == 'replay_disi' and x['alan'] == ALANLAR[0]],
        'aktarim_disi': [ayrinti(x) for x in alanlar if x['aktarim_disi']],
        'metin_taramasi': {'kapsam': 'yalnız SQL kanit_cumle ve olcut; aday metni (klinik_bilgi_en) SQL\'de yok. '
                                     'Ek denetimdir, etkilenmeyen satır olduğunu kanıtlamaz.',
                           'bicimler': bicimler, 'satirlar': tarama},
        'kalicilik': ('sonuc_aktarim yalnız NULL alanı doldurur. Bir düzeltme bağlantıyı NULL yaparsa ve aktarım, '
                      'önceki sözlükle çözülmüş kayıtlarla yeniden çalıştırılırsa eski kimlik tamamlamayla geri gelir. '
                      'Düzeltmeden önce RAG kayıtları güncel sözlükle yenilenmeli (sonuc_baglanti.baglantilari_yenile) '
                      'ya da aktarım sahibine aktarım dışı karar önerilmeli.'),
    }
    return rapor, plan


def _kisa(s, n=110):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def _tablo(st, liste):
    st += ['| makale | satır | kaynak | alan | SQL | önce | güncel | aktarım dışı | olcut | kanıt (sayfa) |',
           '|---|---|---|---|---|---|---|---|---|---|']
    for x in liste:
        st.append(f"| {x['makale_id']} | {x['satir_no']} | {x['satir_kaynagi']} | {x['alan']} | {x['sql']} | "
                  f"{x['onceki']} | {x['guncel']} | {'evet' if x['aktarim_disi'] else ''} | {_kisa(x['olcut'], 60)} | "
                  f"{_kisa(x['kanit_cumle'], 90)} ({x['kanit_sayfa']}) |")


def markdown(r, plan):
    o = r['oynatma']
    st = ['# Sonuç bağlantıları: sözlük değişikliğinin SQL satırlarına etkisi', '',
          f"- SQL: `{r['girdiler']['sql']['yol']}` ({r['girdiler']['sql']['sha256'][:12]}…), "
          f"{r['girdiler']['sql']['sonuc_satiri']} sonuc satırı; taban {r['girdiler']['taban_satiri']} satır",
          f"- Sözlük: `{r['girdiler']['onceki_sozluk']['yol']}` → `{r['girdiler']['guncel_sozluk']['yol']}`; "
          f"beklenmeyen fark {len(r['sozluk_farki']['beklenmeyen'])}, eksik {len(r['sozluk_farki']['beklenen_eksik'])}",
          f"- Donmuş RAG kayıtları: {r['donmus_taban']['kayit']}; önceki sözlükle yeniden çözümden farklı "
          f"{r['donmus_taban']['donmusten_farkli']}",
          f"- Oynatma: önce {o['onceki_ozet']} / güncel {o['guncel_ozet']}; tutarsızlık {len(o['tutarsizlik'])}, "
          f"eksik kimlik {len(o['eksik_kimlik'])}, SQL'de olmayan {len(o['sql_de_olmayan'])}, oynatmada olmayan "
          f"{len(o['oynatmada_olmayan'])}, hizası bozuk satır {len(o['hiza_bozuk'])}", '',
          '## Sınıflar (alan başına; toplam = SQL satır sayısı)', '',
          '| alan | ' + ' | '.join(SINIFLAR) + ' |', '|---|' + '---|' * len(SINIFLAR)]
    for a, s in r['siniflar'].items():
        st.append(f'| {a} | ' + ' | '.join(str(s[k]) for k in SINIFLAR) + ' |')
    st += ['', f"## Düzeltme planı ({len(plan['oneriler'])} öneri; UYGULANMADI)", '']
    for x in plan['oneriler']:
        st.append(f"### {x['makale_id']} #{x['satir_no']} {x['alan']}: {x['mevcut']} → {x['onerilen']}")
        st.append(f"- Kanıt (s. {x['kanit_sayfa']}): {_kisa(x['kanit_cumle'], 300)}")
        for k in x['kaynak_kayitlar']:
            ge_o = (k['gerekce']['onceki'] or {}).get(ALAN_TURU[x['alan']])
            ge_g = (k['gerekce']['guncel'] or {}).get(ALAN_TURU[x['alan']])
            st.append(f"- RAG kaydı {k['sira']}: {x['alan']} {k['onceki'][x['alan']]} → {k['guncel'][x['alan']]}; "
                      f"gerekçe {ge_o} → {ge_g}; etken {_kisa(k['etken'], 60)!r}")
        st += ['- Önizleme (çalıştırılmadı):', '', '```sql', x['update_onizleme'], '```', '']
    st += [f"Kalıcılık: {r['kalicilik']}", '']
    for s, baslik in (('zaten_guncel', 'SQL zaten güncel sözlüğün değerinde'),
                      ('inceleme', 'İnceleme (öneri yok)'),
                      ('sozlukten_bagimsiz', 'Sözlükten bağımsız farklar (SQL ≠ önceki sözlükle oynatma; öneri yok)')):
        st += ['', f"## {baslik} ({len(r['liste'][s])})", '']
        _tablo(st, r['liste'][s])
        for x in r['liste'][s]:
            if x.get('not'):
                st.append(f"- {x['makale_id']} #{x['satir_no']} {x['alan']}: {x['not']}")
    st += ['', f"## Aktarım dışı kararlar ({len(r['aktarim_disi'])})", '']
    _tablo(st, r['aktarim_disi'])
    for x in r['aktarim_disi']:
        st.append(f"- {x['makale_id']} #{x['satir_no']} ({x['sinif']}): {x['not']}")
    mt = r['metin_taramasi']
    st += ['', f"## Metin taraması ({len(mt['satirlar'])} satır)", '', f"Kapsam: {mt['kapsam']}", '',
           'Biçimler: ' + '; '.join(f"{b['tur']} {b['id']}: {b['bicimler']} + belge {b['belge_bicimleri']}"
                                     for b in mt['bicimler']), '',
           '| makale | satır | kaynak | eşleşen | alan | SQL | sınıf | elle inceleme | ilişki gerekçesi |',
           '|---|---|---|---|---|---|---|---|---|']
    for x in mt['satirlar']:
        st.append(f"| {x['makale_id']} | {x['satir_no']} | {x['satir_kaynagi']} | {', '.join(x['eslesen'])} | "
                  f"{x['alan']} | {x['sql']} | {x['sinif']} | {'evet' if x['taban_metin_eslesmesi'] else ''} | "
                  f"{x['iliski_gerekcesi'] or ''} |")
    if r['replay_disi']:
        st += ['', f"## Oynatma dışı satırlar ({len(r['replay_disi'])})", '',
               ', '.join(f'{m}#{s}' for m, s in r['replay_disi'])]
    return '\n'.join(st) + '\n'


def cikis_kodu(rapor):
    if rapor['sozluk_farki']['beklenmeyen'] or rapor['sozluk_farki']['beklenen_eksik']:
        return 2
    if rapor['donmus_taban']['donmusten_farkli']:
        return 3
    if rapor['oynatma']['tutarsizlik'] or rapor['oynatma']['eksik_kimlik']:
        return 4
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--rag', required=True, help='donmuş RAG kökü (<belge>/kayitlar.json + manifest.json)')
    ap.add_argument('--sql', required=True, help='hedef veritabanının mysqldump kopyası (salt okunur)')
    ap.add_argument('--onceki-sozluk', default=B.ONCEKI_SOZLUK)
    ap.add_argument('--guncel-sozluk', default=B.GUNCEL_SOZLUK)
    ap.add_argument('--sozluk-kayit', default=B.GUNCEL_SOZLUK_KAYDI)
    ap.add_argument('--iliski', default='data/normal/aktarim/iliski_null_tamamlama_4.json',
                    help='taban sonuc satırları ve kilitli NULL kararları (sonuc_aktarim.ILISKI_CIKTISI)')
    ap.add_argument('--aktarim-disi', default='data/clinical/sonuc_aktarim_disi.json')
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    args.beklenen_fark, args.sayfalar = F.BEKLENEN_FARK, None
    rapor, plan = rapor_olustur(args)
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    yaz = lambda ad, v: (cikti / ad).write_text(json.dumps(v, ensure_ascii=False, indent=1, default=str),
                                                encoding='utf-8')
    yaz('rapor.json', rapor)
    yaz('duzeltme_plani.json', plan)
    (cikti / 'rapor.md').write_text(markdown(rapor, plan), encoding='utf-8')
    print(json.dumps({'siniflar': rapor['siniflar'], 'oneri': [(x['makale_id'], x['satir_no'], x['alan'], x['mevcut'],
                                                                x['onerilen']) for x in plan['oneriler']],
                      'cikis': cikis_kodu(rapor)}, ensure_ascii=False))
    return cikis_kodu(rapor)


if __name__ == '__main__':
    sys.exit(main())
