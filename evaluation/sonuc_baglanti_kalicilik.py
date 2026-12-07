"""NULL'a çekilen / NULL korunan sonuc bağlantılarının bir sonraki aktarımda geri gelmeyeceğinin doğrulanması
(değerlendirme aracı; test değil). Veritabanı, API, yazma yok: Sinem'in dosyaları ve döküm salt okunur, kayıtlar
kopyada çözülür, rapor yalnız --cikti klasörüne yazılır.

  python -m evaluation.sonuc_baglanti_kalicilik --sql <2778.sql> --rag971 <kok> --phase1 <kok> \\
      --kaynak <baglanti_kaynagi.json> [--kararlar ...] [--pdf-klasoru data/pdfs] [--izle MAKALE:SATIR ...] [--cikti ...]

Yöntem
  1. Hedef: döküm sonuc satırlarına karar dosyasının 27 kabulü bellekte uygulanır (sonuc_baglanti_aktarim_plani;
     yalnız uygulanabilir / zaten uygulanmış; başka sınıf -> çıkış 2).
  2. Girdi kayıtları (971 RAG kopyası, Phase 1 1311) iki hâlde: 'sakli' = kayitlar.json'daki bağlantılar (gerçek
     aktarım bağlantıları yeniden çözmez, bunları okur); 'guncel' = kopyada güncel sözlük + kayıt defteri + PDF sayfa
     metniyle yeniden çözülmüş (sonuc_baglanti.baglantilari_yenile ile aynı çağrı, dosyaya yazmadan).
  3. Kimlik: güncel sözlük ve kayıt defterinin içerik hash'i --kaynak'takiyle (Sinem'in 971 yenilemesi) aynı olmalı;
     değilse çıkış 2. Yeniden çözülmüş 971'in belge başına içerik hash'i --kaynak 'belgeler' ile karşılaştırılır
     (bilgi; güvence yalnız birebir yeniden üretilen belgeler için Sinem'in ortamını temsil eder).
  4. Ana aktarımın süzgeci (dogrula + tablo_bolumlerini_ekle) her kayıt listesinde bir kez; plan_olustur(haric boş,
     kilitli = ilişki çıktısının NULL kararları, kimlikler = dökümün sözlük tabloları, tablo_bolumu_zorunlu).
     'acik' = bu planın kopyasına aktarım dışı kararlar (_haric_uygula) bir kez uygulanmış hâli; plan['aktarim_disi']
     kararların süzdüğü değerlerdir.
  5. İzlenen alanlar karar dosyasından: onerilen NULL kabuller (eski = beklenen_mevcut), korunan_deger NULL
     dokunulmayacaklar (eski = reddedilen_oneri) ve hedefte NULL olan aktarım dışı karar alanları (eski = onerilen_id).
     ihlal = bu alana plan['tamamla']'da değer. uyari = aynı kanıt anahtarıyla eklenen yeni satırda bu alan eski
     değere eşit (eski bağlantı yeni satırla geri gelir). Farklı dolu değerli yeni satırlar yalnız bilgi.
     İhlal / uyarıyı üreten kayıt öneklerle bulunur (koşulun ilk doğru olduğu önek; plan öneklerde monoton).
  6. İzleme (--izle, varsayılan JCM-2024-13-4600:304): izlenen satırla aynı kanıt anahtarını taşıyan her kaydın tam
     bağlamdaki etkisi = plan(kayitlar[:i+1]) - plan(kayitlar[:i]) İÇERİK farkı (tamamla değerleri pk başına, mevcut
     eşleşme sayıları, eklenen satırlar, çatışma / belirsiz / red). Denetim: izlenen satıra hiçbir bağlantı
     tamamlaması yok; izlenen satırdakinden farklı dolu bağlantı taşıyan kayıt (ör. aynı kanıttaki başka kolun
     tani_id'si) izlenen satırla eşleşmiyor. Satırın kendi kaydı (bağlantıları satırla aynı ya da NULL) eşleşebilir.
Hız: PDF sayfa metinleri süreçte bir kez okunur (pdf_onbellegi; yeniden çözüm ve tablo bölümü süzgeci aynı önbelleği
kullanır). Her senaryonun planı tam listede bir kez kurulur. Atıf ve izleme önekleri yalnız ilgili makalenin kayıt ve
satırlarıyla kurulur: plan_olustur'un bütün durumu makaleye bağlıdır (kanıt anahtarı, satir_no sayacı, pk kümeleri,
yeni satır anahtarı). Bu varsayım her koşuda denetlenir: makalenin alt planı tam planın o makaleye düşen kısmına
eşit değilse çıkış 2.
Senaryolar: girdi {971, 1311} × bağlantı {sakli, guncel} × karar {acik, kapali}; belirleyici olanlar 971-guncel,
1311-sakli, 1311-guncel. 971-sakli (donmuş, yenileme öncesi) ve birleşik 971+1311 / 1311+971 (gerçek aktarım tek kök
okur; sonuç sıraya bağlı) yalnız bilgi.

Çıkış kodları: 0 temiz; 2 girdi / kimlik / karar tutarsız; 3 belirleyici senaryoda kararlar AÇIKKEN ihlal / uyarı
ya da izleme ihlali (kapalı durum yalnız raporlanır: gerçek aktarım karar dosyasını her zaman uygular).
"""
import argparse
import contextlib
import copy
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from evaluation import sonuc_baglanti_aktarim_plani as AP
from evaluation import sonuc_baglanti_fark as F
from evaluation.sonuc_baglanti_duzeltme import aktarim_suzgeci
from src import sonuc_aktarim as A
from src import sonuc_baglanti as B
from src.normal_sozluk import kayit_oku

BICIM = 'sonuc-baglanti-kalicilik-v1'
CIKTI = Path('evaluation/reports/sonuc_baglanti_kalicilik')
IZLE = ('JCM-2024-13-4600:304',)
BELIRLEYICI = {('971', 'guncel'), ('1311', 'sakli'), ('1311', 'guncel')}
BAGLANTI = tuple(A.BAGLANTI_ALANLARI)


class GirdiHatasi(ValueError):
    pass


# --- Hedef ve izlenen alanlar -----------------------------------------------------------------------------------------

def hedef_satirlar(kararlar, aktarim_disi, sql_metni):
    """27 kabul uygulanmış sonuc satırları ve aktarım planı. Uygulanamayan kabul -> GirdiHatasi."""
    plan = AP.plan_olustur(kararlar, aktarim_disi, sql_metni)
    kotu = [(o['makale_id'], o['satir_no'], o['alan'], o['sinif']) for o in plan['kabul']
            if o['sinif'] not in ('uygulanabilir', 'zaten_uygulanmis')]
    if kotu:
        raise GirdiHatasi(f'uygulanamayan kabuller: {kotu}')
    satirlar = {(r['makale_id'], int(r['satir_no'])): dict(r) for r in F.dump_tablosu(sql_metni, 'sonuc')}
    for o in plan['kabul']:
        satirlar[(o['makale_id'], int(o['satir_no']))][o['alan']] = o['onerilen']
    return list(satirlar.values()), plan


def izlenen_alanlar(kararlar, aktarim_disi, satirlar, kilitli=frozenset()):
    """[{makale_id, satir_no, alan, eski, grup, koruma}] — hedefte NULL olması gereken alanlar."""
    satir = {(r['makale_id'], int(r['satir_no'])): r for r in satirlar}
    disi = {(x['makale_id'], int(x['satir_no']), x['alan']) for x in aktarim_disi}
    out = []

    def ekle(m, s, a, eski, grup):
        k = (m, int(s), a)
        out.append({'makale_id': m, 'satir_no': int(s), 'alan': a, 'eski': eski, 'grup': grup,
                    'koruma': [ad for ad, var in (('kilitli', k in kilitli), ('aktarim_disi', k in disi)) if var]
                    or ['yok']})
    for x in kararlar['kabul']:
        if x['onerilen'] is None:
            ekle(x['makale_id'], x['satir_no'], x['alan'], x['beklenen_mevcut'], 'kabul_null')
    for x in kararlar['dokunulmayacak']:
        if x['korunan_deger'] is None:
            ekle(x['makale_id'], x['satir_no'], x['alan'], x['reddedilen_oneri'], x['neden_kodu'])
    gorulen = {(z['makale_id'], z['satir_no'], z['alan']) for z in out}
    for x in aktarim_disi:
        r = satir.get((x['makale_id'], int(x['satir_no'])))
        # Karar dosyasında zaten izlenen alan (ör. Phase 1 reddi + aktarım dışı karar) bir kez izlenir; korumasında
        # aktarim_disi görünür.
        if r is not None and r.get(x['alan']) is None \
                and (x['makale_id'], int(x['satir_no']), x['alan']) not in gorulen:
            ekle(x['makale_id'], x['satir_no'], x['alan'], x['onerilen_id'], 'aktarim_disi_karar')
    return out


# --- Plan ve denetim --------------------------------------------------------------------------------------------------

def plan_kur(kayitlar, satirlar, *, kilitli, kimlikler, plan_fn=None):
    """haric boş plan (kapalı). Girdiler değişmez."""
    plan_fn = plan_fn or A.plan_olustur
    return plan_fn(copy.deepcopy(kayitlar), copy.deepcopy(satirlar), kilitli=kilitli, kimlikler=kimlikler,
                   haric=frozenset(), tablo_bolumu_zorunlu=True)


def acik_plan(kapali, haric):
    p = copy.deepcopy(kapali)
    A._haric_uygula(p, haric)
    return p


def denetle(plan, izlenen, satirlar):
    """(ihlaller, uyarilar, bilgi). ihlal: izlenen alana tamamlama. uyari: aynı kanıtlı yeni satırda eski değer."""
    satir = {(r['makale_id'], int(r['satir_no'])): r for r in satirlar}
    tam = {(t['pk'][0], int(t['pk'][1])): t['degerler'] for t in plan['tamamla']}
    ihlal, uyari, bilgi = [], [], []
    for z in izlenen:
        pk = (z['makale_id'], z['satir_no'])
        if z['alan'] in tam.get(pk, {}):
            ihlal.append({**z, 'gelen': tam[pk][z['alan']]})
        r = satir.get(pk)
        if r is None:
            continue
        anahtar = A._kanit_anahtari(r.get('kanit_cumle'))
        for e in plan['ekle']:
            if e['makale_id'] != z['makale_id'] or A._kanit_anahtari(e.get('kanit_cumle')) != anahtar:
                continue
            v = e.get(z['alan'])
            if v is None:
                continue
            kayit = {**z, 'yeni_satir_no': int(e['satir_no']), 'gelen': v, 'olcut': e.get('olcut')}
            (uyari if v == z['eski'] else bilgi).append(kayit)
    return ihlal, uyari, bilgi


def ilk_onek(n, kosul):
    """kosul(k) öneklerde monoton (False...False True...True); kosul(n) True varsayılır. İlk True olan k."""
    lo, hi = 1, n
    while lo < hi:
        mid = (lo + hi) // 2
        if kosul(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def kayit_ozeti(i, k):
    return {'sira': i, 'document_id': k.get('document_id'), 'sayfa': k.get('sayfa'), 'olcut': k.get('olcut'),
            'hasta_grubu': k.get('hasta_grubu'), 'deger': k.get('deger'),
            **{a: k.get(a) for a in BAGLANTI}, 'baglanti_nedenleri': k.get('baglanti_nedenleri'),
            'kanit_cumle': k.get('kanit_cumle')}


def makale_alt_kumesi(kayitlar, satirlar, makale_id):
    """(özgün sıralar, makalenin kayıtları, makalenin satırları)."""
    sira = [i for i, k in enumerate(kayitlar) if k.get('makale_id') == makale_id]
    return sira, [kayitlar[i] for i in sira], [r for r in satirlar if r['makale_id'] == makale_id]


def atfet(kayitlar, satirlar, makale_id, bulgu_fn, kur):
    """bulgu_fn(plan) True olduğu ilk öneğin son kaydı (bulguyu üreten kayıt). Önekler makalenin alt listesinde."""
    sira, ks, rs = makale_alt_kumesi(kayitlar, satirlar, makale_id)
    j = ilk_onek(len(ks), lambda n: bulgu_fn(kur(ks[:n], rs)))
    return kayit_ozeti(sira[j - 1], ks[j - 1])


def _eleman_makalesi(x):
    if isinstance(x, (list, tuple)):
        return x[0]
    if 'makale_id' in x:
        return x['makale_id']
    if 'pk' in x:
        return x['pk'][0]
    if isinstance(x.get('kayit'), dict):
        return x['kayit'].get('makale_id')
    raise GirdiHatasi(f'plan öğesinin makalesi belirlenemedi: {sorted(x)}')


def makale_plani(plan, makale_id):
    """Planın bir makaleye düşen kısmı (liste alanları, karşılaştırma için JSON metni)."""
    return {a: json.dumps([x for x in v if _eleman_makalesi(x) == makale_id], ensure_ascii=False, sort_keys=True,
                          default=str)
            for a, v in plan.items() if isinstance(v, list)}


def ayrisabilirlik(kayitlar, satirlar, plan, makaleler, kur):
    """Her makale için alt plan == tam planın o makaleye düşen kısmı mı; değilse GirdiHatasi."""
    for m in sorted(makaleler):
        _, ks, rs = makale_alt_kumesi(kayitlar, satirlar, m)
        alt, tam = makale_plani(kur(ks, rs), m), makale_plani(plan, m)
        fark = [a for a in tam if tam[a] != alt.get(a)]
        if fark:
            raise GirdiHatasi(f'{m}: makale alt planı tam plandan farklı ({fark}); önek kısaltması geçersiz')
    return sorted(makaleler)


# --- İçerik farkı (izleme) --------------------------------------------------------------------------------------------

def _pk(x):
    return (x[0], int(x[1]))


def plan_farki(once, sonra):
    """İki plan arasındaki içerik farkı (sonra ⊇ once varsayımı yok; yalnız değişenler)."""
    t0 = {_pk(t['pk']): t['degerler'] for t in once['tamamla']}
    t1 = {_pk(t['pk']): t['degerler'] for t in sonra['tamamla']}
    tamamla = {}
    for pk, d in t1.items():
        fark = {a: v for a, v in d.items() if t0.get(pk, {}).get(a, object()) != v}
        if fark:
            tamamla[pk] = fark
    m0, m1 = Counter(_pk(x) for x in once['mevcut']), Counter(_pk(x) for x in sonra['mevcut'])
    e0 = {(e['makale_id'], int(e['satir_no'])): e for e in once['ekle']}
    ekle = {pk: {c: v for c, v in e.items() if e0.get(pk, {}).get(c, object()) != v}
            for pk, e in ((((e['makale_id'], int(e['satir_no'])), e) for e in sonra['ekle'])) if e != e0.get(pk)}
    return {'tamamla': tamamla, 'mevcut': sorted((m1 - m0).elements()), 'ekle': ekle,
            **{a: len(sonra[a]) - len(once[a]) for a in ('catisma', 'belirsiz', 'reddedilen', 'ayni_hucre')}}


def izle(kayitlar, satirlar, hedef, kur):
    """hedef = (makale_id, satir_no). Aynı kanıt anahtarlı her kaydın tam bağlamdaki etkisi + denetim. Önekler
    makalenin alt listesinde (bkz. ayrisabilirlik); 'sira' özgün listedeki sıradır."""
    sira_haritasi, kayitlar, satirlar = makale_alt_kumesi(kayitlar, satirlar, hedef[0])
    satir = {(r['makale_id'], int(r['satir_no'])): r for r in satirlar}
    r = satir[hedef]
    anahtar = A._kanit_anahtari(r.get('kanit_cumle'))
    ayni_kanit_satirlari = sorted(pk[1] for pk, x in satir.items()
                                  if pk[0] == hedef[0] and A._kanit_anahtari(x.get('kanit_cumle')) == anahtar)
    sonuc, ihlaller = [], []
    for i, k in enumerate(kayitlar):
        if k.get('makale_id') != hedef[0] or A._kanit_anahtari(k.get('kanit_cumle')) != anahtar:
            continue
        fark = plan_farki(kur(kayitlar[:i], satirlar), kur(kayitlar[:i + 1], satirlar))
        eslesen = sorted({pk for pk in fark['tamamla']} | set(fark['mevcut']))
        o = {**kayit_ozeti(sira_haritasi[i], k), 'eslesen_satirlar': [pk[1] for pk in eslesen if pk[0] == hedef[0]],
             'tamamla': {pk[1]: d for pk, d in fark['tamamla'].items()},
             'yeni_satir': sorted(pk[1] for pk in fark['ekle']),
             **{a: fark[a] for a in ('catisma', 'belirsiz', 'reddedilen', 'ayni_hucre') if fark[a]}}
        farkli = {a: k.get(a) for a in BAGLANTI if k.get(a) is not None and k.get(a) != r.get(a)}
        hedefe_baglanti = {a: v for a, v in fark['tamamla'].get(hedef, {}).items() if a in BAGLANTI}
        if hedefe_baglanti:
            ihlaller.append({'sira': sira_haritasi[i], 'neden': 'izlenen_satira_baglanti_tamamlamasi',
                             'degerler': hedefe_baglanti})
        if farkli and hedef in eslesen:
            ihlaller.append({'sira': sira_haritasi[i], 'neden': 'farkli_baglantili_kayit_izlenen_satirla_eslesti',
                             'degerler': farkli})
        sonuc.append(o)
    return {'makale_id': hedef[0], 'satir_no': hedef[1],
            'satir': {c: r.get(c) for c in ('olcut', 'deger', *BAGLANTI, 'kanit_sayfa', 'kanit_cumle')},
            'ayni_kanitli_satirlar': ayni_kanitli_satirlar_ozet(satir, hedef[0], ayni_kanit_satirlari),
            'kayitlar': sonuc, 'ihlaller': ihlaller}


def ayni_kanitli_satirlar_ozet(satir, makale_id, nolar):
    return [{'satir_no': s, 'olcut': satir[(makale_id, s)].get('olcut'),
             **{a: satir[(makale_id, s)].get(a) for a in BAGLANTI}} for s in nolar]


# --- Senaryolar -------------------------------------------------------------------------------------------------------

def senaryo(ad, kayitlar, satirlar, izlenen, haric, *, kur, izlenecekler=()):
    """kur(kayitlar, satirlar) -> haric boş plan. Tam plan bir kez; atıf / izleme makale alt listelerinde."""
    kapali = kur(kayitlar, satirlar)
    makaleler = {z['makale_id'] for z in izlenen} | {h[0] for h in izlenecekler}
    out = {'ad': ad, 'kayit': len(kayitlar), 'durumlar': {},
           'ayrisabilirlik': ayrisabilirlik(kayitlar, satirlar, kapali, makaleler, kur)}
    for durum, plan in (('kapali', kapali), ('acik', acik_plan(kapali, haric))):
        ihlal, uyari, bilgi = denetle(plan, izlenen, satirlar)
        for liste, tur in ((ihlal, 'ihlal'), (uyari, 'uyari')):
            for x in liste:
                def var(p, x=x, tur=tur):
                    i, u, _ = denetle(p if durum == 'kapali' else acik_plan(p, haric), [x], satirlar)
                    return bool(i if tur == 'ihlal' else u)
                x['kaynak_kayit'] = atfet(kayitlar, satirlar, x['makale_id'], var, kur)
        out['durumlar'][durum] = {'ihlal': ihlal, 'uyari': uyari, 'bilgi_yeni_satir': bilgi,
                                  'aktarim_disi_suzulen': plan.get('aktarim_disi', []),
                                  'eksik_kimlik': plan.get('eksik_kimlik', []), 'ozet': plan.get('ozet')}
    out['izleme'] = [izle(kayitlar, satirlar, h, kur) for h in izlenecekler]
    return out


def sakli_guncel_farki(sakli, guncel):
    out = []
    for i, (a, b) in enumerate(zip(sakli, guncel)):
        fark = {f: [a.get(f), b.get(f)] for f in BAGLANTI if a.get(f) != b.get(f)}
        if fark:
            out.append({'sira': i, 'makale_id': a.get('makale_id'), 'olcut': a.get('olcut'), 'fark': fark})
    return out


# --- Girdiler ---------------------------------------------------------------------------------------------------------

def _sha256(yol):
    return hashlib.sha256(Path(yol).read_bytes()).hexdigest()


def kimlik_denetimi(sozluk_yolu, sozluk, kayit_yolu, kayit_ham, kaynak, belge_hashleri):
    biz = {'sozluk': B.dosya_kimligi(sozluk_yolu, sozluk), 'sozluk_kayit': B.dosya_kimligi(kayit_yolu, kayit_ham)}
    hatalar = [f"{a}: bizde {biz[a]['icerik_sha256']}, kaynakta {(kaynak.get(a) or {}).get('icerik_sha256')}"
               for a in ('sozluk', 'sozluk_kayit')
               if biz[a]['icerik_sha256'] != (kaynak.get(a) or {}).get('icerik_sha256')]
    belgeler = {d: {'bizde': h, 'kaynakta': kaynak.get('belgeler', {}).get(d),
                    'ayni': h == kaynak.get('belgeler', {}).get(d)} for d, h in sorted(belge_hashleri.items())}
    return {'biz': biz, 'kaynak': {a: kaynak.get(a) for a in ('sozluk', 'sozluk_kayit')}, 'hatalar': hatalar,
            'belgeler': belgeler}


@contextlib.contextmanager
def pdf_onbellegi():
    """src.pilot_clinical.pdf_pages'i süreç içinde önbellekli hâliyle değiştirir (yol başına bir okuma). Çağıranlar
    (cozulmus, sonuc_aktarim.tablo_bolumlerini_ekle) işlevi çağrı anında içe aktarır. Dönüş: önbellek sözlüğü."""
    from src import pilot_clinical as PC
    asil, bellek = PC.pdf_pages, {}

    def onbellekli(yol):
        anahtar = str(Path(yol).resolve())
        if anahtar not in bellek:
            bellek[anahtar] = asil(yol)
        return bellek[anahtar]
    PC.pdf_pages = onbellekli
    try:
        yield bellek
    finally:
        PC.pdf_pages = asil


def cozulmus(belgeler, sozluk, kayit, pdf_klasoru):
    from src.pilot_clinical import pdf_pages
    sayfalar = {man['document_id']: pdf_pages(Path(pdf_klasoru) / man['pdf'])[1] for man, _ in belgeler}
    return F.coz(belgeler, sozluk, kayit, sayfalar)


def _duz(belgeler):
    return [k for _, ks in belgeler for k in ks]


def cikis_kodu(rapor):
    for s in rapor['senaryolar']:
        if not s['belirleyici']:
            continue
        # Belirleyici durum 'acik': gerçek aktarım (sonuc_aktarim.main) karar dosyasını her zaman uygular. 'kapali'
        # yalnız bilgi (kararların neyi süzdüğü; ör. 1311/sakli'de 15 alan).
        d = s['durumlar'].get('acik')
        if d and (d['ihlal'] or d['uyari']):
            return 3
        if any(z['ihlaller'] for z in s['izleme']):
            return 3
    return 0


def markdown(r):
    L = ['# NULL bağlantıların kalıcılığı (görev 11b)', '',
         "SQL'e yazılmadı. Hedef: döküm + 27 kabul (bellekte). Girdi kayıtları kopyada; Sinem'in dosyaları değişmedi.", '',
         '## Kimlik', '']
    k = r['kimlik']
    for a in ('sozluk', 'sozluk_kayit'):
        L.append(f"- {a}: bizde `{k['biz'][a]['icerik_sha256'][:12]}…`, Sinem'in baglanti_kaynagi.json'unda "
                 f"`{(k['kaynak'][a] or {}).get('icerik_sha256', '')[:12]}…`")
    L.append('- 971 yeniden çözümü, belge içerik hash\'leri: ' + ', '.join(
        f"{d[:8]} {'aynı' if v['ayni'] else 'FARKLI'}" for d, v in k['belgeler'].items()))
    L += ['', '## İzlenen alanlar', '', '| makale | satır | alan | eski | grup | koruma |', '|---|---|---|---|---|---|']
    L += [f"| {z['makale_id']} | {z['satir_no']} | {z['alan']} | {z['eski']} | {z['grup']} | {', '.join(z['koruma'])} |"
          for z in r['izlenen']]
    L += ['', '## Senaryolar', '', '| girdi | bağlantı | belirleyici | durum | ihlal | uyarı | bilgi (yeni satır) | '
          'kararın süzdüğü | eksik kimlik |', '|---|---|---|---|---|---|---|---|---|']
    for s in r['senaryolar']:
        for durum, d in s['durumlar'].items():
            L.append(f"| {s['girdi']} | {s['baglanti']} | {'evet' if s['belirleyici'] else 'bilgi'} | {durum} | "
                     f"{len(d['ihlal'])} | {len(d['uyari'])} | {len(d['bilgi_yeni_satir'])} | "
                     f"{len(d['aktarim_disi_suzulen'])} | {len(d['eksik_kimlik'])} |")
    bulgular = [(s, durum, t, x) for s in r['senaryolar'] for durum, d in s['durumlar'].items()
                for t in ('ihlal', 'uyari') for x in d[t]]
    L += ['', '### İhlal / uyarı ayrıntısı', '']
    L += [f"- [{s['girdi']}/{s['baglanti']}/{durum}] {t}: {x['makale_id']} #{x['satir_no']} {x['alan']} <- {x['gelen']}"
          f" (kayıt sıra {x['kaynak_kayit']['sira']}, belge {str(x['kaynak_kayit']['document_id'])[:8]}, "
          f"olcut: {x['kaynak_kayit']['olcut']})" for s, durum, t, x in bulgular] or ['Yok.']
    L += ['', '## İzleme', '']
    for s in r['senaryolar']:
        for z in s['izleme']:
            L += [f"### {s['girdi']} / {s['baglanti']}: {z['makale_id']} #{z['satir_no']}", '',
                  f"Satır: {z['satir']['olcut']} (" + ', '.join(f'{a}={z["satir"][a]}' for a in BAGLANTI) + ')', '',
                  'Aynı kanıtlı satırlar: ' + '; '.join(
                      f"#{x['satir_no']} {x['olcut']} (tani_id={x['tani_id']})" for x in z['ayni_kanitli_satirlar']),
                  '', '| kayıt sıra | olcut | hasta_grubu | tani_id | eşleştiği satır | tamamlama | yeni satır |',
                  '|---|---|---|---|---|---|---|']
            L += [f"| {o['sira']} | {o['olcut']} | {o['hasta_grubu']} | {o['tani_id']} | "
                  f"{', '.join('#' + str(x) for x in o['eslesen_satirlar']) or '-'} | {o['tamamla'] or '-'} | "
                  f"{o['yeni_satir'] or '-'} |" for o in z['kayitlar']]
            L += ['', 'İhlal: ' + (json.dumps(z['ihlaller'], ensure_ascii=False) if z['ihlaller'] else 'yok'), '']
    return '\n'.join(L) + '\n'


def rapor_olustur(args):
    """Girdi / kimlik / ayrışabilirlik sorununda GirdiHatasi."""
    for p in (args.sql, args.kaynak, args.kararlar, args.aktarim_disi, args.sozluk, args.sozluk_kayit, args.iliski):
        if not Path(p).is_file():
            raise GirdiHatasi(f'girdi yok: {p}')
    sql_metni = Path(args.sql).read_text(encoding='utf-8')
    kararlar = F._json(args.kararlar)
    disi = F._json(args.aktarim_disi).get('kararlar', [])
    sozluk = F._json(args.sozluk)
    kayit_ham = F._json(args.sozluk_kayit)
    kayit = kayit_oku(args.sozluk_kayit)
    kilitli = A.kilitli_bos_alanlar(F._json(args.iliski))
    satirlar, aktarim_plani = hedef_satirlar(kararlar, disi, sql_metni)
    kimlikler = {a[:-3]: set(v) for a, v in AP.sozluk_tablolari(sql_metni).items()}
    haric = frozenset((x['makale_id'], int(x['satir_no']), x['alan']) for x in disi)
    izlenen = izlenen_alanlar(kararlar, disi, satirlar, kilitli)
    izlenecekler = [(h.rsplit(':', 1)[0], int(h.rsplit(':', 1)[1])) for h in (args.izle or IZLE)]
    kumeler = {'971': F.rag_oku(args.rag971), '1311': F.rag_oku(args.phase1)}
    guncel = {ad: cozulmus(b, sozluk, kayit, args.pdf_klasoru) for ad, b in kumeler.items()}
    kimlik = kimlik_denetimi(args.sozluk, sozluk, args.sozluk_kayit, kayit_ham, F._json(args.kaynak),
                             {man['document_id']: B.icerik_hash(ks) for man, ks in guncel['971']})
    if kimlik['hatalar']:
        raise GirdiHatasi('; '.join(kimlik['hatalar']))

    def kur(ks, rs):
        return plan_kur(ks, rs, kilitli=kilitli, kimlikler=kimlikler)

    suzulmus = {(ad, hal): aktarim_suzgeci(_duz(b), args.pdf_klasoru)
                for ad in kumeler for hal, b in (('sakli', kumeler[ad]), ('guncel', guncel[ad]))}
    senaryolar = []
    for (ad, hal), ks in suzulmus.items():
        s = senaryo(f'{ad}/{hal}', ks, satirlar, izlenen, haric, kur=kur,
                    izlenecekler=izlenecekler if (ad, hal) in BELIRLEYICI else ())
        senaryolar.append({'girdi': ad, 'baglanti': hal, 'belirleyici': (ad, hal) in BELIRLEYICI, **s})
    for sira in (('971', '1311'), ('1311', '971')):
        ks = suzulmus[(sira[0], 'guncel')] + suzulmus[(sira[1], 'guncel')]
        s = senaryo('+'.join(sira), ks, satirlar, izlenen, haric, kur=kur)
        senaryolar.append({'girdi': '+'.join(sira), 'baglanti': 'guncel', 'belirleyici': False, **s})
    rapor = {'bicim': BICIM, 'yazilmadi': True,
             'girdiler': {k: {'yol': str(p), 'sha256': _sha256(p)} for k, p in
                          (('sql', args.sql), ('kararlar', args.kararlar), ('aktarim_disi', args.aktarim_disi),
                           ('kaynak', args.kaynak), ('iliski', args.iliski))},
             'kayit_icerik_sha256': {f'{ad}/{man["document_id"][:12]}': B.icerik_hash(ks)
                                     for ad, b in kumeler.items() for man, ks in b},
             'kimlik': kimlik, 'kabul_siniflari': aktarim_plani['sayilar'], 'izlenen': izlenen,
             'sakli_guncel_farki': {ad: sakli_guncel_farki(_duz(kumeler[ad]), _duz(guncel[ad])) for ad in kumeler},
             'senaryolar': senaryolar}
    return rapor


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--sql', required=True)
    ap.add_argument('--rag971', required=True)
    ap.add_argument('--phase1', required=True)
    ap.add_argument('--kaynak', required=True, help="Sinem'in 971 yenilemesinin baglanti_kaynagi.json'u")
    ap.add_argument('--kararlar', default=str(AP.KARARLAR))
    ap.add_argument('--aktarim-disi', default=str(AP.AKTARIM_DISI))
    ap.add_argument('--sozluk', default=B.GUNCEL_SOZLUK)
    ap.add_argument('--sozluk-kayit', default=B.GUNCEL_SOZLUK_KAYDI)
    ap.add_argument('--iliski', default=A.ILISKI_CIKTISI)
    ap.add_argument('--pdf-klasoru', default='data/pdfs')
    ap.add_argument('--izle', action='append', help='MAKALE:SATIR (varsayılan %s)' % ', '.join(IZLE))
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    try:
        with pdf_onbellegi():
            rapor = rapor_olustur(args)
    except (GirdiHatasi, AP.KararHatasi, FileNotFoundError) as e:
        print(f'girdi tutarsız: {e}', file=sys.stderr)
        return 2
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'rapor.json').write_text(json.dumps(rapor, ensure_ascii=False, indent=1, default=str) + '\n',
                                      encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(rapor), encoding='utf-8')
    kod = cikis_kodu(rapor)
    print(json.dumps({'cikis': kod, 'senaryolar': [
        {'ad': s['ad'], **{d: [len(v['ihlal']), len(v['uyari'])] for d, v in s['durumlar'].items()},
         'izleme_ihlali': sum(len(z['ihlaller']) for z in s['izleme'])} for s in rapor['senaryolar']]},
        ensure_ascii=False))
    return kod


if __name__ == '__main__':
    sys.exit(main())
