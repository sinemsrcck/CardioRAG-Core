"""Kabul edilmiş sonuc bağlantı kararlarının güvenli aktarım planı (değerlendirme aracı; test değil). Veritabanı, API,
yazma yok: girdiler salt okunur, plan yalnız dosyaya yazılır, SQL'e uygulanmaz.

  python -m evaluation.sonuc_baglanti_aktarim_plani --sql <mysqldump.sql> [--kararlar ...] [--aktarim-disi ...] \\
      [--cikti evaluation/reports/sonuc_baglanti_aktarim_plani]

Girdi: karar dosyası (sonuc-baglanti-kararlari-v1; varsayılan data/normal/sonuc_baglanti_kararlari_20261206.json),
hedef döküm (ör. Phase 1 sonrası 2778) ve aktarım dışı kararlar (data/clinical/sonuc_aktarim_disi.json, yalnız okunur).
Satır kimliği = SHA2(CONCAT_WS(0x1f, kanit_cumle, olcut, deger), 256) (sonuc_baglanti_duzeltme.satir_kimligi).

Her 'kabul' maddesi hedef dökümde şu sınıflardan birine girer; yalnız ilki öneri (UPDATE önizlemesi) alır:
  uygulanabilir     satır var, kimlik = referans, mevcut = beklenen_mevcut, önerilen id hedefin sözlük tablosunda var
                    ve ad_tr / ad_en karar dosyasındakiyle aynı (önerilen NULL ise tablo denetimi yok)
  zaten_uygulanmis  kimlik tutuyor, mevcut = önerilen
  hizasiz           satır yok ya da kimlik tutmuyor (aynı kimlik makalenin başka satir_no'sunda varsa bilgi olarak yazılır)
  mevcut_degismis   kimlik tutuyor, mevcut ne beklenen ne önerilen
  hedef_yok         önerilen id hedefte yok ya da adı farklı
'dokunulmayacak' maddeleri ve aktarım dışı kararların alanları için hedefteki değer ve kimlik raporlanır; korunan değer
değişmişse 'korunan_deger_degismis' bayrağı (yalnız rapor). Bağlantıyı NULL'a çeken kabuller için kalıcılık notu:
sonuc_aktarim.plan_olustur yalnız NULL alanı doldurur; RAG kayıtları güncel sözlükle yenilenmeden aktarım yeniden
çalışırsa eski değer geri gelebilir.

onizleme.sql yalnız metindir: START TRANSACTION ile başlar, her UPDATE'ten sonra SELECT ROW_COUNT() (1 olmalı) ve
sonda ROLLBACK vardır; COMMIT yoktur.

Çıkış kodları: 0 bütün kabuller uygulanabilir / zaten uygulanmış ve bayrak yok; 2 karar dosyası tutarsız (çift madde,
kabul ile dokunulmayacak ya da aktarım dışı çakışması, beklenen = önerilen); 3 en az bir kabul öneri almadı ya da
korunan değer değişmiş.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from evaluation.sonuc_baglanti_duzeltme import satir_kimligi, update_onizleme
from evaluation.sonuc_baglanti_fark import ALANLAR, dump_tablosu

BICIM = 'sonuc-baglanti-aktarim-plani-v1'
KARAR_BICIMI = 'sonuc-baglanti-kararlari-v1'
KARARLAR = Path('data/normal/sonuc_baglanti_kararlari_20261206.json')
AKTARIM_DISI = Path('data/clinical/sonuc_aktarim_disi.json')
CIKTI = Path('evaluation/reports/sonuc_baglanti_aktarim_plani')
SINIFLAR = ('uygulanabilir', 'zaten_uygulanmis', 'hizasiz', 'mevcut_degismis', 'hedef_yok')
KALICILIK_NOTU = ("Bağlantı NULL'a çekiliyor. sonuc_aktarim.plan_olustur yalnız NULL alanı doldurur: RAG kayıtları güncel "
                  "sözlükle yenilenmeden (sonuc_baglanti) aktarım yeniden çalışırsa eski değer geri gelebilir. UPDATE'ten "
                  "önce kayıtların yenilendiği (baglanti_kaynagi.json) doğrulanmalı ya da alan için aktarım dışı karar "
                  "eklenmeli.")


class KararHatasi(ValueError):
    pass


def _anahtar(x):
    return (x['makale_id'], int(x['satir_no']), x['alan'])


def kararlari_denetle(kararlar, aktarim_disi):
    """Karar dosyasının iç tutarlılığı; hata mesajları listesi (boş = tutarlı)."""
    hatalar = []
    if kararlar.get('bicim') != KARAR_BICIMI:
        hatalar.append(f"bicim {kararlar.get('bicim')!r}, beklenen {KARAR_BICIMI!r}")
    gorulen = Counter(_anahtar(x) for x in kararlar.get('kabul', []) + kararlar.get('dokunulmayacak', []))
    hatalar += [f'{k}: iki kez geçiyor (kabul / dokunulmayacak)' for k, n in sorted(gorulen.items()) if n > 1]
    disi = {_anahtar(x) for x in aktarim_disi}
    for x in kararlar.get('kabul', []):
        k = _anahtar(x)
        if x['alan'] not in ALANLAR:
            hatalar.append(f'{k}: bilinmeyen alan')
        if k in disi:
            hatalar.append(f'{k}: kabul edilen değişiklik aktarım dışı kararla çakışıyor')
        if x['beklenen_mevcut'] == x['onerilen']:
            hatalar.append(f'{k}: beklenen_mevcut = onerilen ({x["onerilen"]})')
        if x['onerilen'] is not None and not x.get('onerilen_ad'):
            hatalar.append(f'{k}: onerilen_ad yok')
    return hatalar


def sozluk_tablolari(metin):
    """Hedef dökümün hastalik / tani / tedavi tabloları: {alan: {id: (ad_tr, ad_en)}}."""
    return {a: {r[a]: (r.get('ad_tr'), r.get('ad_en')) for r in dump_tablosu(metin, a[:-3])} for a in ALANLAR}


def _ayni_kimlik_baska_satir(satirlar, makale_id, satir_no, kimlik):
    return sorted(s for (m, s), r in satirlar.items()
                  if m == makale_id and s != satir_no and satir_kimligi(r) == kimlik)


def kabul_sinifi(x, satirlar, sozluk):
    """(sınıf, ayrıntı) — ayrıntı: hedefteki mevcut değer, kimlik, nedenler."""
    m, s, a = _anahtar(x)
    r = satirlar.get((m, s))
    d = {'mevcut': None, 'hedef_satir_kimligi': None, 'nedenler': []}
    if r is None:
        d['nedenler'].append('satir_yok')
        d['ayni_kimlik_baska_satir'] = _ayni_kimlik_baska_satir(satirlar, m, s, x['referans_satir_kimligi'])
        return 'hizasiz', d
    d['mevcut'], d['hedef_satir_kimligi'] = r.get(a), satir_kimligi(r)
    if d['hedef_satir_kimligi'] != x['referans_satir_kimligi']:
        d['nedenler'].append('kimlik_tutmuyor')
        d['ayni_kimlik_baska_satir'] = _ayni_kimlik_baska_satir(satirlar, m, s, x['referans_satir_kimligi'])
        return 'hizasiz', d
    if d['mevcut'] == x['onerilen']:
        return 'zaten_uygulanmis', d
    if d['mevcut'] != x['beklenen_mevcut']:
        d['nedenler'].append(f"mevcut {d['mevcut']} != beklenen {x['beklenen_mevcut']}")
        return 'mevcut_degismis', d
    if x['onerilen'] is not None:
        hedef = sozluk[a].get(x['onerilen'])
        ad = x['onerilen_ad']
        if hedef is None:
            d['nedenler'].append(f"{a[:-3]} tablosunda id {x['onerilen']} yok")
            return 'hedef_yok', d
        if hedef != (ad.get('ad_tr'), ad.get('ad_en')):
            d['nedenler'].append(f'ad farklı: hedef {hedef}, karar {(ad.get("ad_tr"), ad.get("ad_en"))}')
            return 'hedef_yok', d
    return 'uygulanabilir', d


def korunan_durumu(x, satirlar, korunan, referans_kimlik):
    """Dokunulmayacak alan için hedefteki değer; bayraklar (yalnız rapor)."""
    m, s, a = _anahtar(x)
    r = satirlar.get((m, s))
    if r is None:
        return {'mevcut': None, 'hedef_satir_kimligi': None, 'bayraklar': ['satir_yok']}
    o = {'mevcut': r.get(a), 'hedef_satir_kimligi': satir_kimligi(r), 'bayraklar': []}
    if referans_kimlik is not None and o['hedef_satir_kimligi'] != referans_kimlik:
        o['bayraklar'].append('kimlik_tutmuyor')
    if o['mevcut'] != korunan:
        o['bayraklar'].append('korunan_deger_degismis')
    return o


def _sha256(yol):
    return hashlib.sha256(Path(yol).read_bytes()).hexdigest()


def plan_olustur(kararlar, aktarim_disi, sql_metni):
    """Karar dosyası + aktarım dışı kararlar + hedef döküm metni -> plan sözlüğü. Karar dosyası tutarsızsa KararHatasi."""
    hatalar = kararlari_denetle(kararlar, aktarim_disi)
    if hatalar:
        raise KararHatasi('; '.join(hatalar))
    satirlar = {(r['makale_id'], int(r['satir_no'])): r for r in dump_tablosu(sql_metni, 'sonuc')}
    sozluk = sozluk_tablolari(sql_metni)
    disi = {_anahtar(x): x for x in aktarim_disi}
    kabuller = []
    for x in kararlar['kabul']:
        sinif, d = kabul_sinifi(x, satirlar, sozluk)
        r = satirlar.get((x['makale_id'], int(x['satir_no'])), {})
        o = {**{k: x[k] for k in ('makale_id', 'satir_no', 'alan', 'beklenen_mevcut', 'onerilen', 'onerilen_ad',
                                  'referans_satir_kimligi', 'kaynak')},
             'sinif': sinif, **d, 'kanit_sayfa': r.get('kanit_sayfa'), 'olcut': r.get('olcut')}
        if x['onerilen'] is None:
            o['kalicilik'] = {'not': KALICILIK_NOTU, 'aktarim_disi_karari_var': _anahtar(x) in disi}
        if sinif == 'uygulanabilir':
            o['update_onizleme'] = update_onizleme({'alan': x['alan'], 'onerilen': x['onerilen'],
                                                    'makale_id': x['makale_id'], 'satir_no': x['satir_no'],
                                                    'mevcut': d['mevcut'],
                                                    'satir_kimligi': d['hedef_satir_kimligi']})
        kabuller.append(o)
    dokunma = []
    for x in kararlar['dokunulmayacak']:
        dokunma.append({**{k: x.get(k) for k in ('makale_id', 'satir_no', 'alan', 'korunan_deger', 'reddedilen_oneri',
                                                 'neden_kodu', 'neden', 'referans_satir_kimligi')},
                        'grup': 'karar_dosyasi',
                        **korunan_durumu(x, satirlar, x['korunan_deger'], x['referans_satir_kimligi'])})
    for x in aktarim_disi:
        # Aktarım dışı karar: önerilen id gelmemeli; korunan = dökümdeki değer önerilen değilse olduğu gibi.
        m, s, a = _anahtar(x)
        r = satirlar.get((m, s))
        mevcut = None if r is None else r.get(a)
        o = {'makale_id': m, 'satir_no': s, 'alan': a, 'korunan_deger': mevcut, 'reddedilen_oneri': x['onerilen_id'],
             'neden_kodu': 'aktarim_disi_karar', 'neden': x.get('neden'), 'referans_satir_kimligi': None,
             'grup': 'aktarim_disi', **korunan_durumu(x, satirlar, mevcut, None)}
        if mevcut is not None and mevcut == x['onerilen_id']:
            o['bayraklar'].append('aktarim_disi_onerisi_hedefte')
        dokunma.append(o)
    sayilar = Counter(o['sinif'] for o in kabuller)
    return {'bicim': BICIM, 'uygulanmadi': True,
            'aciklama': ("Kabul edilmiş sonuc bağlantı kararlarının hedef dökümle hizalanmış aktarım planı. SQL'e "
                         "uygulanmadı; yazım kararı aktarım sahibinindir. UPDATE yalnız mevcut değer ve satır kimliği "
                         "tutarsa 1 satır etkiler."),
            'sayilar': {'kabul': len(kabuller), **{c: sayilar.get(c, 0) for c in SINIFLAR},
                        'dokunulmayacak': len(dokunma),
                        'bayrakli_dokunulmayacak': sum(1 for d in dokunma if d['bayraklar'])},
            'hedef_sonuc_satiri': len(satirlar),
            'kabul': kabuller, 'dokunulmayacak': dokunma}


def onizleme_sql(plan):
    satirlar = ['-- ÇALIŞTIRILMADI. Yalnız önizleme: ' + BICIM,
                '-- Her UPDATE tam 1 satır etkilemeli (SELECT ROW_COUNT() = 1). 0 ise mevcut değer ya da satır kimliği',
                '-- tutmuyor demektir: durun. Dosya ROLLBACK ile biter; COMMIT yoktur.',
                'START TRANSACTION;']
    for o in plan['kabul']:
        if o['sinif'] == 'uygulanabilir':
            satirlar += [f"-- {o['makale_id']} #{o['satir_no']} {o['alan']}: {_d(o['mevcut'])} -> {_d(o['onerilen'])} "
                         f"({o['kaynak']})", o['update_onizleme'], 'SELECT ROW_COUNT();']
    satirlar.append('ROLLBACK;')
    return '\n'.join(satirlar) + '\n'


def _d(v):
    return 'NULL' if v is None else str(v)


def markdown(plan, girdiler):
    s = plan['sayilar']
    L = ['# sonuc bağlantı kararları: güvenli aktarım planı', '',
         "SQL'e yazılmadı. Hedef döküm: " + f"`{girdiler['sql']['yol']}` (sha256 {girdiler['sql']['sha256'][:12]}…, "
         f"{plan['hedef_sonuc_satiri']} sonuc satırı).", '',
         f"Kabul {s['kabul']}: " + ', '.join(f'{c} {s[c]}' for c in SINIFLAR) + '.',
         f"Dokunulmayacak {s['dokunulmayacak']} (bayraklı {s['bayrakli_dokunulmayacak']}).", '',
         '## Kabul edilen değişiklikler', '',
         '| makale | satır | alan | 2778 mevcut | önerilen | sınıf | kaynak | satır kimliği |',
         '|---|---|---|---|---|---|---|---|']
    for o in plan['kabul']:
        ad = f" {o['onerilen_ad']['ad_en']}" if o['onerilen_ad'] else ''
        L.append(f"| {o['makale_id']} | {o['satir_no']} | {o['alan']} | {_d(o['mevcut'])} | {_d(o['onerilen'])}{ad} | "
                 f"{o['sinif']}{' (' + '; '.join(o['nedenler']) + ')' if o['nedenler'] else ''} | {o['kaynak']} | "
                 f"`{o['referans_satir_kimligi'][:12]}…` |")
    oneri_yok = [o for o in plan['kabul'] if o['sinif'] not in ('uygulanabilir', 'zaten_uygulanmis')]
    L += ['', '## Hizalanmayan / öneri verilmeyen kabuller', '']
    L += [f"- {o['makale_id']} #{o['satir_no']} {o['alan']}: {o['sinif']} ({'; '.join(o['nedenler'])})"
          + (f"; aynı kimlik başka satırda: {o['ayni_kimlik_baska_satir']}" if o.get('ayni_kimlik_baska_satir') else '')
          for o in oneri_yok] or ['Yok: bütün kabuller hedefte satır numarası ve içerik kimliğiyle hizalı.']
    null = [o for o in plan['kabul'] if 'kalicilik' in o]
    L += ['', '## Kalıcılık (NULL\'a çekilen bağlantılar)', '', KALICILIK_NOTU, '',
          f"{len(null)} alan: " + ', '.join(f"{o['makale_id']} #{o['satir_no']} {o['alan']}"
                                            f"{' (aktarım dışı kararı var)' if o['kalicilik']['aktarim_disi_karari_var'] else ''}"
                                            for o in null) + '.']
    L += ['', '## Dokunulmayacaklar', '', '| makale | satır | alan | korunan | 2778 değeri | reddedilen öneri | neden | bayrak |',
          '|---|---|---|---|---|---|---|---|']
    for d in plan['dokunulmayacak']:
        L.append(f"| {d['makale_id']} | {d['satir_no']} | {d['alan']} | {_d(d['korunan_deger'])} | {_d(d['mevcut'])} | "
                 f"{_d(d['reddedilen_oneri'])} | {d['neden_kodu']} | {', '.join(d['bayraklar']) or '-'} |")
    L += ['', '## Korumalı UPDATE önizlemesi', '', 'Ayrıca `onizleme.sql` (START TRANSACTION … ROLLBACK).', '', '```sql']
    L += [o['update_onizleme'] for o in plan['kabul'] if o['sinif'] == 'uygulanabilir']
    L += ['```', '']
    return '\n'.join(L)


def cikis_kodu(plan):
    s = plan['sayilar']
    return 3 if (s['kabul'] - s['uygulanabilir'] - s['zaten_uygulanmis']) or s['bayrakli_dokunulmayacak'] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--sql', required=True, help='hedef mysqldump (ör. Phase 1 sonrası 2778)')
    ap.add_argument('--kararlar', default=str(KARARLAR))
    ap.add_argument('--aktarim-disi', default=str(AKTARIM_DISI))
    ap.add_argument('--cikti', default=str(CIKTI))
    args = ap.parse_args(argv)
    for p in (args.sql, args.kararlar, args.aktarim_disi):
        if not Path(p).is_file():
            print(f'girdi yok: {p}', file=sys.stderr)
            return 1
    kararlar = json.loads(Path(args.kararlar).read_text(encoding='utf-8'))
    disi = json.loads(Path(args.aktarim_disi).read_text(encoding='utf-8')).get('kararlar', [])
    try:
        plan = plan_olustur(kararlar, disi, Path(args.sql).read_text(encoding='utf-8'))
    except KararHatasi as e:
        print(f'karar dosyası tutarsız: {e}', file=sys.stderr)
        return 2
    plan['girdiler'] = {k: {'yol': str(p), 'sha256': _sha256(p)}
                        for k, p in (('sql', args.sql), ('kararlar', args.kararlar), ('aktarim_disi', args.aktarim_disi))}
    cikti = Path(args.cikti)
    cikti.mkdir(parents=True, exist_ok=True)
    (cikti / 'plan.json').write_text(json.dumps(plan, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    (cikti / 'onizleme.sql').write_text(onizleme_sql(plan), encoding='utf-8')
    (cikti / 'rapor.md').write_text(markdown(plan, plan['girdiler']), encoding='utf-8')
    print(json.dumps(plan['sayilar'], ensure_ascii=False))
    return cikis_kodu(plan)


if __name__ == '__main__':
    sys.exit(main())
