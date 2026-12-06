"""Terminoloji ve şema uyumu: bizim ICD-10 / TKD / hastalık sözlüğümüz ↔ diğer ekip (Innova ba91e0e). Değerlendirme
aracı (test değil); veritabanı, API, yazma yok. Hiçbir dosyayı değiştirmez: şema, normal_sema, sözlük ve kayıt defteri
için yalnız 'karar gerekli' maddeleri yazar. Diğer ekip referans değildir; kod önerisi verilmez.

  python -m evaluation.terminoloji_uyumu --bizim <2771.sql> --diger <innova.sql> --denetim <innova denetim.py>
      --who <icd102019syst_codes.txt> [--sozluk data/normal/sozluk_guncel.json] [--cikti ...]

Bölümler:
  icd        icd10_who farkı (yalnız bizde / yalnız onlarda — onların tablosu yalnız kullandıkları kodlar, eksiklik
             sayılmaz), ortak kodlarda ad farkı, her kod için WHO 2019 bilgisi (var mı, terminal mi, başlık); bizim
             hastalık ID'lerinden onların tablosunda olmayan kodu kullananlar (o tablo benimsenirse önce
             normal_sozluk.kayit_denetle, sonra normal_aktarim FK denetimi durur).
  hastalik   ad eşleşen hastalıklarda ICD uyumu (normal_karsilastir.eslestir / icd_ozeti).
  tkd        kural farkı, şema farkı (uc_veri_kumesi.sema_farki), ortak kurallarda alan farkı; yasak biçim etkisi:
             normal_llm.tkd_yasaklari'nın 'X (Y değil)' kalıbı ve ceviri_denetle'nin tr_katla alt dizge kuralı bizim
             4 sözlüğün ad_tr'sine uygulanır. Kalıba uymayan kurallar denetlenmez (ayrı liste); alt dizge eşleşmesi
             'olası' (ör. 'miyokard' ⊂ 'miyokardit'), tire/boşluk duyarsız eşleşme ayrıca 'olası'. Hiçbiri kesin
             TKD ihlali sayılmaz.
  icd_duzeltme  denetim.py ICD_DUZELTME (import edilmez; ast.literal_eval): her ad bizim sözlükte normal_sozluk.anahtar
             ile ad_en ya da yuzey_bicimleri üzerinden birebir aranır (denetim.py anahtarı .strip().lower()).
  kararlar   uygulanmayan maddeler: dokunulacak dosyalar, engelleyen denetim, karar: kullanıcı / Sinem.
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

from evaluation.uc_veri_kumesi import _sha, sema_farki
from src import normal_karsilastir as K
from src import normal_sema as NS
from src.normal_llm import tkd_yasaklari, tr_katla
from src.normal_sozluk import anahtar

CIKTI = Path('evaluation/reports/terminoloji_uyumu')
SOZLUK_JSON = Path('data/normal/sozluk_guncel.json')
SOZLUK = ('hastalik', 'semptom', 'tani', 'tedavi')
KURAL_RE = re.compile(r'\s*(.+?)\s*\(\s*(.+?)\s+değil\s*\)\s*')      # normal_llm.tkd_yasaklari ile aynı kalıp
NOTLAR = ['Diğer ekip referans değildir; iki tarafın değerleri yan yana verilir, kod önerisi yoktur.',
          'Hiçbir dosya değiştirilmedi (şema, normal_sema, sözlük, kayıt defteri). Kararlar kullanıcı / Sinem ile.',
          "TKD alt dizge eşleşmeleri 'olası'dır; kesin ihlal sayılmaz."]


# --- Okuyucular -------------------------------------------------------------------------------------------------------

def who_oku(yol):
    """WHO ICD-10 2019 systematic codes (';' ayrılmış): {kod: {'terminal': bool, 'baslik': str}}. Alanlar: 2. T/N
    (terminal), 7. noktalı kod, 9. başlık. Açıkça UTF-8; okunamazsa hata."""
    out = {}
    for satir in Path(yol).read_text(encoding='utf-8').splitlines():
        a = satir.split(';')
        if len(a) < 9:
            continue
        out[a[6]] = {'terminal': a[1] == 'T', 'baslik': a[8]}
    if not out:
        raise ValueError(f'{yol}: WHO kodu okunamadı')
    return out


def icd_duzeltme_oku(yol):
    """denetim.py'deki ICD_DUZELTME sözlüğü; dosya import edilmez / çalıştırılmaz (ast.literal_eval)."""
    for node in ast.parse(Path(yol).read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'ICD_DUZELTME' for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError(f'{yol}: ICD_DUZELTME bulunamadı')


def kural_yasaklari(kurallar):
    """Kural metinleri -> (yasak biçimler, kalıba uymayan kurallar)."""
    yasak, denetlenmeyen = set(), []
    for k in kurallar:
        m = KURAL_RE.fullmatch(k or '')
        if m:
            yasak.add(m.group(2))
        else:
            denetlenmeyen.append(k)
    return sorted(yasak), sorted(denetlenmeyen)


# --- Bölümler ---------------------------------------------------------------------------------------------------------

def _who(kod, who):
    w = who.get(kod)
    return {'who_var': w is not None, 'who_terminal': w['terminal'] if w else None, 'who_baslik': w['baslik'] if w else None}


def icd_bolumu(bizim, diger, who):
    bt = {r['kod']: r for r in bizim.get('icd10_who', [])}
    dt = {r['kod']: r for r in diger.get('icd10_who', [])}
    ad_farki = [{'kod': k, 'bizde_en': bt[k]['who_adi_en'], 'digerde_en': dt[k]['who_adi_en'],
                 'bizde_tr': bt[k]['saglik_bakanligi_adi_tr'], 'digerde_tr': dt[k]['saglik_bakanligi_adi_tr'],
                 **_who(k, who)}
                for k in sorted(set(bt) & set(dt))
                if (bt[k]['who_adi_en'], bt[k]['saglik_bakanligi_adi_tr']) != (dt[k]['who_adi_en'], dt[k]['saglik_bakanligi_adi_tr'])]
    kullanan = {}
    for r in bizim.get('hastalik', []):
        if r.get('icd10'):
            kullanan.setdefault(r['icd10'], []).append(r['hastalik_id'])
    onlarda_yok = [{'kod': k, 'hastalik_id': ids, **_who(k, who)} for k, ids in sorted(kullanan.items()) if k not in dt]
    return {'bizde': len(bt), 'digerde': len(dt),
            'yalniz_bizde': sorted(set(bt) - set(dt)), 'yalniz_digerde': sorted(set(dt) - set(bt)),
            'not': 'Diğer ekibin tablosu yalnız kullandığı kodları içeriyor; yalnız bir tarafta olan kod eksiklik sayılmaz.',
            'ortak_kodda_ad_farki': ad_farki,
            'who': {k: _who(k, who) for k in sorted(set(bt) | set(dt))},
            'who_disi': sorted(k for k in set(bt) | set(dt) if k not in who),
            'bizim_kullanip_digerde_olmayan': onlarda_yok,
            'etkisi': 'Diğer ekibin icd10_who tablosu benimsenirse bu hastalık ID\'leri için önce '
                      'normal_sozluk.kayit_denetle (kayıt defterindeki icd10 referansı), sonra normal_aktarim FK '
                      'denetimi durur; ID\'ler değişmez.'}


def hastalik_bolumu(bizim, diger):
    ortak, _, _ = K.eslestir('hastalik', bizim.get('hastalik', []), diger.get('hastalik', []))
    farkli = [{'bizim_id': b['hastalik_id'], 'ad_en': b['ad_en'], 'bizde': b.get('icd10'), 'digerde': d.get('icd10'),
               'eslesme_yolu': yol}
              for yol, b, d in ortak if (b.get('icd10') or None) != (d.get('icd10') or None)]
    ust = [x for x in farkli if x['bizde'] and x['digerde'] and x['bizde'][:3] == x['digerde'][:3]]
    return {'ortak_ad': len(ortak), 'icd_ozeti': K.icd_ozeti(ortak), 'farkli_ayni_ust_kod': len(ust),
            'farkli_ya_da_tek_tarafta': farkli}


def _tirebos(s):
    return re.sub(r'[\s\-‐-―]+', ' ', tr_katla(s)).strip()


def tkd_bolumu(bizim_sema, diger_sema, diger, ortak_sql, sozluk):
    biz_kurallar = [dict(zip([c.strip(' `') for c in NS.INSERT_RE.match(st).group(2).split(',')], row))['kural']
                    for st in NS.kaynak_oku(ortak_sql)['insertler'].get('tkd_kurallari', [])
                    for row in NS._degerler(NS.INSERT_RE.match(st).group(3))]
    biz_yasak = tkd_yasaklari(NS.kaynak_oku(ortak_sql))
    if not biz_yasak:
        raise ValueError(f'{ortak_sql}: bizim TKD kurallarından yasak biçim çıkmadı (okuma hatası)')
    dk = {r['kural']: r for r in diger.get('tkd_kurallari', [])}
    diger_yasak, diger_denetlenmeyen = kural_yasaklari(dk)
    _, biz_denetlenmeyen = kural_yasaklari(biz_kurallar)
    yeni = sorted(set(diger_yasak) - set(biz_yasak))
    alt_dizge, tire_bos = [], []
    for tur in SOZLUK:
        for e in sozluk.get(tur, []):
            ad = e.get('ad_tr') or ''
            for y in yeni:
                kayit = {'tur': tur, 'id': e[f'{tur}_id'], 'ad_tr': ad, 'yasak': y}
                if tr_katla(y) in tr_katla(ad):
                    alt_dizge.append(kayit)
                elif _tirebos(y) in _tirebos(ad):
                    tire_bos.append(kayit)
    return {'bizde': len(biz_kurallar), 'digerde': len(dk),
            'yalniz_digerde': sorted(set(dk) - set(biz_kurallar)), 'yalniz_bizde': sorted(set(biz_kurallar) - set(dk)),
            'sema_farki': sema_farki({'tkd_kurallari': diger_sema['tkd_kurallari']},
                                     {'tkd_kurallari': bizim_sema['tkd_kurallari']}).get('tkd_kurallari', {}),
            'yasak_bizde': biz_yasak, 'yasak_digerde': diger_yasak, 'yeni_yasak': yeni,
            'denetlenmeyen_kurallar': {'bizde': biz_denetlenmeyen, 'digerde': diger_denetlenmeyen},
            'alt_dizge_eslesme_olasi': alt_dizge, 'tire_bosluk_duyarsiz_olasi': tire_bos,
            'not': "Alt dizge eşleşmesi olası yanlış pozitif içerir (ör. 'miyokard' ⊂ 'miyokardit'); çekimler "
                   "kapsanmaz (ör. 'inflamasyon' kuralı 'inflamatuvar'ı yakalamaz). Kesin ihlal sayılmaz. Kurallar "
                   "değişirse normal_llm çeviri denetiminin sonucu değişebilir."}


def icd_duzeltme_bolumu(duzeltme, sozluk, bizim_icd, who):
    ad, yuzey = {}, {}
    for e in sozluk.get('hastalik', []):
        ad.setdefault(anahtar(e['ad_en']), e)
        for y in e.get('yuzey_bicimleri') or []:
            yuzey.setdefault(anahtar(y), e)
    out = []
    for isim, kod in duzeltme.items():
        k = anahtar(isim)
        e, yol = (ad[k], 'ad_en') if k in ad else (yuzey[k], 'yuzey_bicimi') if k in yuzey else (None, None)
        if e is None:
            durum = 'bizde_yok'
        elif yol == 'yuzey_bicimi':
            durum = 'bizde_yuzey_bicimi'
        elif e.get('icd10') is None and kod is None:
            durum = 'ikisinde_kodsuz'
        elif e.get('icd10') is None:
            durum = 'bizde_kodsuz'
        else:
            durum = 'ayni' if e['icd10'] == kod else 'farkli'
        out.append({'ad': isim, 'diger_kod': kod, 'durum': durum,
                    'bizim_id': e['hastalik_id'] if e else None, 'bizim_ad_en': e['ad_en'] if e else None,
                    'bizim_kod': e.get('icd10') if e else None,
                    'diger_kod_bizim_icd10_who_da': kod in bizim_icd if kod else None,
                    **({'diger_kod_' + a: v for a, v in _who(kod, who).items()} if kod else {})})
    return {'kayitlar': out, 'sayi': len(out),
            'not': 'Eşleşme normal_sozluk.anahtar ile birebir (ad_en ya da yuzey_bicimleri); denetim.py anahtarı '
                   '.strip().lower(). WHO dosyası yalnız kod başlıklarını içerir; denetim.py yorumlarındaki '
                   "'Incl.' notları bu dosyadan doğrulanamaz."}


def kararlar(icd, idz, tkd):
    out = []
    if icd['bizim_kullanip_digerde_olmayan']:
        out.append({'konu': "Diğer ekibin icd10_who tablosu benimsenecek mi",
                    'ilgili': icd['bizim_kullanip_digerde_olmayan'],
                    'dokunulacak': ['sql/kardiyo_tam_metin_6_normal.sql (ortak şema)'],
                    'engelleyen_denetim': ['normal_sozluk.kayit_denetle', 'normal_aktarim FK'],
                    'karar': 'kullanıcı / Sinem'})
    for f in icd['ortak_kodda_ad_farki']:
        out.append({'konu': f"icd10_who {f['kod']} Türkçe / İngilizce ad farkı (gözlem)", 'ilgili': f,
                    'dokunulacak': ['sql/kardiyo_tam_metin_6_normal.sql (ortak şema)'], 'engelleyen_denetim': [],
                    'karar': 'kullanıcı / Sinem'})
    for r in idz['kayitlar']:
        if r['durum'] in ('ayni', 'bizde_yok', 'ikisinde_kodsuz'):
            continue
        dok = ['data/clinical/normal_sozluk_kayit.json (icd10 alanı; ID değişmez)', 'sözlük yeniden üretimi + aktarım (--yaz: Sinem)']
        if r['diger_kod'] and not r['diger_kod_bizim_icd10_who_da']:
            dok.insert(0, 'sql/kardiyo_tam_metin_6_normal.sql (icd10_who satırı; ortak şema)')
        out.append({'konu': f"hastalik {r['bizim_id']} ({r['bizim_ad_en']}) ICD-10: bizde {r['bizim_kod']}, "
                            f"diğer ekipte {r['diger_kod']} ({r['durum']})", 'ilgili': r, 'dokunulacak': dok,
                    'engelleyen_denetim': ['normal_sozluk.kayit_denetle'] if len(dok) == 3 else [],
                    'karar': 'kullanıcı / Sinem (klinik / terminoloji)'})
    if tkd['yeni_yasak']:
        out.append({'konu': 'Yeni TKD kuralları ortak şemaya alınacak mı; etkilenebilecek ad_tr',
                    'ilgili': {'yeni_yasak': tkd['yeni_yasak'], 'alt_dizge': tkd['alt_dizge_eslesme_olasi'],
                               'tire_bosluk': tkd['tire_bosluk_duyarsiz_olasi']},
                    'dokunulacak': ['sql/kardiyo_tam_metin_6_normal.sql (tkd_kurallari; ortak şema)',
                                    'sözlük ad_tr (kayıt defteri ad alanları; ID değişmez)'],
                    'engelleyen_denetim': ['normal_llm.ceviri_denetle (yeniden çeviride)'],
                    'karar': 'kullanıcı / Sinem (terminoloji)'})
    return out


def _goreli(y):
    p = Path(y).resolve()
    try:
        return p.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def rapor_olustur(bizim_sql, diger_sql, denetim, who_yol, sozluk_yol=SOZLUK_JSON, ortak_sql=NS.KAYNAK_SQL):
    bs, b = K.dump_oku(bizim_sql)
    ds, d = K.dump_oku(diger_sql)
    who = who_oku(who_yol)
    sozluk = json.loads(Path(sozluk_yol).read_text(encoding='utf-8'))
    icd = icd_bolumu(b, d, who)
    idz = icd_duzeltme_bolumu(icd_duzeltme_oku(denetim), sozluk, {r['kod'] for r in b.get('icd10_who', [])}, who)
    tkd = tkd_bolumu(bs, ds, d, ortak_sql, sozluk)
    return {'notlar': NOTLAR,
            'girdiler': {a: {'yol': _goreli(y), 'sha256': _sha(y)} for a, y in
                         (('bizim', bizim_sql), ('diger', diger_sql), ('denetim', denetim), ('who', who_yol),
                          ('sozluk', sozluk_yol), ('ortak_sema', ortak_sql))},
            'icd': icd, 'hastalik': hastalik_bolumu(b, d), 'tkd': tkd, 'icd_duzeltme': idz,
            'kararlar': kararlar(icd, idz, tkd)}


def markdown(r):
    i, h, t, z = r['icd'], r['hastalik'], r['tkd'], r['icd_duzeltme']
    st = ['# Terminoloji ve şema uyumu (bizim ↔ Innova ba91e0e)', ''] + [f'- {n}' for n in r['notlar']]
    st += [f"- {a}: `{g['yol']}` ({g['sha256'][:12]}…)" for a, g in r['girdiler'].items()]
    st += ['', '## ICD-10 tablosu', '', f"Bizde {i['bizde']}, diğerde {i['digerde']}. {i['not']}",
           f"- Yalnız bizde ({len(i['yalniz_bizde'])}): {', '.join(i['yalniz_bizde'])}",
           f"- Yalnız diğerde ({len(i['yalniz_digerde'])}): {', '.join(i['yalniz_digerde'])}",
           f"- WHO 2019 listesinde olmayan: {', '.join(i['who_disi']) or 'yok'}", '',
           '### Bizim kullanıp diğer tabloda olmayan kodlar', '',
           '| kod | hastalık ID | WHO var | WHO terminal | WHO başlığı |', '|---|---|---|---|---|']
    st += [f"| {x['kod']} | {', '.join(map(str, x['hastalik_id']))} | {x['who_var']} | {x['who_terminal']} | {x['who_baslik']} |"
           for x in i['bizim_kullanip_digerde_olmayan']]
    st += ['', i['etkisi'], '', '### Ortak kodda ad farkı', '']
    st += [f"- {x['kod']} (WHO: {x['who_baslik']}): TR bizde '{x['bizde_tr']}' / diğerde '{x['digerde_tr']}'"
           + (f"; EN bizde '{x['bizde_en']}' / diğerde '{x['digerde_en']}'" if x['bizde_en'] != x['digerde_en'] else '')
           for x in i['ortak_kodda_ad_farki']]
    st += ['', '## Ad eşleşen hastalıklarda ICD uyumu', '', f"Ortak ad: {h['ortak_ad']}; {h['icd_ozeti']}; farklı "
           f"olanlardan aynı 3 karakterli üst kodu paylaşan: {h['farkli_ayni_ust_kod']}", '',
           '| bizim id | ad_en | bizde | diğerde |', '|---|---|---|---|']
    st += [f"| {x['bizim_id']} | {x['ad_en']} | {x['bizde']} | {x['digerde']} |" for x in h['farkli_ya_da_tek_tarafta']]
    st += ['', '## denetim.py ICD_DUZELTME', '', z['not'], '',
           '| ad | diğer kod | durum | bizim id | bizim ad_en | bizim kod | bizim icd10_who\'da | WHO terminal | WHO başlığı |',
           '|---|---|---|---|---|---|---|---|---|']
    st += [f"| {x['ad']} | {x['diger_kod']} | {x['durum']} | {x['bizim_id']} | {x['bizim_ad_en']} | {x['bizim_kod']} | "
           f"{x['diger_kod_bizim_icd10_who_da']} | {x.get('diger_kod_who_terminal')} | {x.get('diger_kod_who_baslik')} |"
           for x in z['kayitlar']]
    st += ['', '## TKD kuralları', '', f"Bizde {t['bizde']}, diğerde {t['digerde']}. Şema farkı: {t['sema_farki'] or 'yok'}",
           f"- Yalnız diğerde: {'; '.join(t['yalniz_digerde'])}", f"- Yalnız bizde: {'; '.join(t['yalniz_bizde']) or 'yok'}",
           f"- Yeni yasak biçimler: {', '.join(t['yeni_yasak'])}",
           f"- Kalıba uymadığı için denetlenmeyen (diğerde): {'; '.join(t['denetlenmeyen_kurallar']['digerde'])}",
           '', t['not'], '', '| tür | id | ad_tr | yasak | eşleşme |', '|---|---|---|---|---|']
    st += [f"| {x['tur']} | {x['id']} | {x['ad_tr']} | {x['yasak']} | alt dizge (olası) |" for x in t['alt_dizge_eslesme_olasi']]
    st += [f"| {x['tur']} | {x['id']} | {x['ad_tr']} | {x['yasak']} | tire/boşluk duyarsız (olası) |"
           for x in t['tire_bosluk_duyarsiz_olasi']]
    st += ['', '## Karar gerekli (uygulanmadı)', '']
    for k in r['kararlar']:
        st.append(f"- **{k['konu']}** — dokunulacak: {'; '.join(k['dokunulacak'])}; engelleyen denetim: "
                  f"{', '.join(k['engelleyen_denetim']) or '—'}; karar: {k['karar']}")
    return '\n'.join(st) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--bizim', required=True)
    ap.add_argument('--diger', required=True)
    ap.add_argument('--denetim', required=True)
    ap.add_argument('--who', required=True)
    ap.add_argument('--sozluk', default=str(SOZLUK_JSON))
    ap.add_argument('--ortak-sema', default=NS.KAYNAK_SQL)
    ap.add_argument('--cikti', default=str(CIKTI))
    a = ap.parse_args(argv)
    r = rapor_olustur(a.bizim, a.diger, a.denetim, a.who, a.sozluk, a.ortak_sema)
    c = Path(a.cikti)
    c.mkdir(parents=True, exist_ok=True)
    (c / 'rapor.json').write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    (c / 'rapor.md').write_text(markdown(r), encoding='utf-8')
    print(f"kararlar: {len(r['kararlar'])}; rapor: {c / 'rapor.md'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
