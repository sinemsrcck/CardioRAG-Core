"""Değerlendirme katmanı: üretim doğrulayıcısının (src.sonuc_dogrulayici) kararlarını kayıt kümeleri üzerinde ölçer.

Doğrulama mantığı, istemleri ve önbelleği üretim bileşenindedir; bu modül yalnız raporlama yapar ve üretimden ayrı bir
önbellek dosyası kullanabilir. Referans kümesi doğrulayıcıya gönderilmez (yalnız kanıt + kaynak bağlamı + alanlar).
"""
import hashlib
import json
from collections import Counter

from src import sonuc_dogrulayici as D


def kayit_kimligi(k):
    raw = json.dumps([k.get('document_id'), k.get('sayfa'), k.get('kanit_cumle')] + [k.get(a) for a in D.ALANLAR],
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def hakem(kayitlar, client, model, onbellek_yolu, *, max_calls=0, paralel=3, cagir=None, sayfalar=None):
    """{kayit_kimligi: {'karar', 'sonuc_niteligi', 'hatali_alanlar', 'neden'}} ve çağrı sayısı (yalnız doğrulama;
    revizyon yok). max_calls=0: yalnız önbellek."""
    from src.sonuc_cikarim import Butce
    dg = D.Dogrulayici(onbellek_yolu, model, client=client, cagir=cagir, paralel=paralel,
                       butce=Butce(max_calls), yalniz_onbellek=max_calls <= 0)
    girdiler = {kayit_kimligi(k): D.aday_girdisi(k, (sayfalar or {}).get(k['document_id'], {}).get(k['sayfa'], ''))
                for k in kayitlar}
    sonuc = dg.dogrula(list(girdiler.values()))
    return {kid: sonuc[g['id']] for kid, g in girdiler.items() if g['id'] in sonuc}, dg.cagri


def ozet(kararlar, kayitlar):
    ids = [kayit_kimligi(k) for k in kayitlar]
    sayim = Counter(kararlar[i]['karar'] for i in ids if i in kararlar)
    alan = Counter(a for i in ids if i in kararlar for a in kararlar[i].get('hatali_alanlar') or [])
    n = sum(sayim.values())
    return {'kayit': len(ids), 'degerlendirilen': n, 'karar': dict(sayim),
            'dogru_orani': round(sayim['dogru'] / n, 4) if n else None,
            'dogru_veya_kismen': round((sayim['dogru'] + sayim['kismen']) / n, 4) if n else None,
            'hatali_alanlar': dict(alan.most_common())}


def uretim_kararlari(manifestler):
    """Üretim çalıştırmasının manifestlerindeki doğrulayıcı sayıları (toplam)."""
    top = Counter()
    for m in manifestler:
        for a, v in (m.get('dogrulama') or {}).items():
            if isinstance(v, int):
                top[a] += v
    return dict(top)
