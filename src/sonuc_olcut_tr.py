"""Klinik sonuç kayıtları için otomatik Türkçe olcut (sonuc.olcut) üretimi.

olcut, kaydın İngilizce bileşenlerinden (etken, sonuç ölçütü, ölçü adı, hasta grubu, karşılaştırma) ve analiz türü / ek
istatistiklerden şablonla kurulur: "<etken> → <sonuç ölçütü> – <ölçü> – grup: … – çok değişkenli – karşılaştırma: …".
Her İngilizce terim şu sırayla Türkçeleştirilir (insan müdahalesi yok):
  1. Sabit istatistik terimleri (sensitivity -> duyarlılık …; makaleden bağımsız, genel terminoloji).
  2. Kısaltma / sembol (ELR, CHA2DS2-VASc, Neu%): olduğu gibi kalır.
  3. normal-sozluk-v1 sözlüğü (salt okunur; ad_en / yuzey_bicimleri -> ad_tr). Sözlük modülüne yazılmaz.
  4. Önbellekli toplu LLM çevirisi (CEVIRI_SYSTEM; anahtar = sha256(model, istem, terim)). Kısaltmalar çeviriden ÖNCE
     yer tutucularla (⟦0⟧, ⟦1⟧ …) maskelenir ve çeviriden sonra geri konur: model kısaltmayı Türkçeleştiremez (ör.
     CAD -> KAH). Çeviri doğrulanır: yer tutucuların hepsi tam bir kez korunmalı, sayılar korunmalı, boş / aşırı uzun
     olmamalı; geçmeyen çeviri kullanılmaz (terim çevrilmemiş sayılır).
olcut_durumu: 'tamam' | 'bilesen_yok' (kayıtta ölçüt adı yok: çeviri sorunu değil) | 'ceviri_eksik' (bir bileşen
çevrilemedi: kayıt aktarılmaz, sonraki çalıştırmada yeniden denenir).
"""
import hashlib
import json
import re
import threading
from pathlib import Path

SURUM = 'sonuc-olcut-tr-v2'
PAKET = 40

SABIT = {
    'sensitivity': 'duyarlılık', 'specificity': 'özgüllük', 'ppv': 'pozitif öngörü değeri',
    'npv': 'negatif öngörü değeri', 'positive predictive value': 'pozitif öngörü değeri',
    'negative predictive value': 'negatif öngörü değeri', 'accuracy': 'doğruluk', 'accuracy rate': 'doğruluk oranı',
    'auc': 'eğri altındaki alan (AUC)', 'area under the curve': 'eğri altındaki alan (AUC)', 'cut-off': 'eşik değer',
    'cut off': 'eşik değer', 'regression coefficient (b)': 'regresyon katsayısı (B)', 'odds ratio': 'olasılık oranı (OR)',
    'hazard ratio': 'tehlike oranı (HR)', 'relative risk': 'göreli risk (RR)', 'risk ratio': 'risk oranı (RR)',
    'mortality': 'mortalite', 'all-cause mortality': 'tüm nedenlere bağlı mortalite', 'survival': 'sağkalım',
    'pairwise comparison for auc': 'AUC ikili karşılaştırması', 'pairwise comparation for auc': 'AUC ikili karşılaştırması',
}
ANALIZ_TR = {'univariate': 'tek değişkenli', 'multivariate': 'çok değişkenli'}

CEVIRI_SYSTEM = """Translate each English clinical term or short phrase into standard Turkish medical terminology.
Return JSON: {"findings": [{"en": "<term exactly as given>", "tr": "<Turkish>"}]} with one item per input term.
Rules: translate only; do not add, explain or drop information. Placeholders such as ⟦0⟧, ⟦1⟧ stand for
abbreviations: copy every placeholder exactly once, unchanged, into the Turkish text. Keep drug/score names, units,
symbols and all numbers exactly as written. If a term is already a proper name, return it unchanged."""

_YER = re.compile(r'⟦\d+⟧')
_KISALTMA = re.compile(r'^[A-Z0-9][A-Za-z0-9₂%+\-/().,≥≤<>=±\s]*$')
_BUYUK = re.compile(r'\b[A-Z][A-Z0-9]{1,}[a-z0-9]*\b')


def _anahtar_metni(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def _norm(s):
    return _anahtar_metni(s).casefold()


def kisaltma_mi(terim):
    """Yalnız kısaltma / sembol / sayıdan oluşan terim (küçük harfli tam kelime yok): çevrilmez."""
    t = _anahtar_metni(terim)
    return bool(t) and bool(_KISALTMA.match(t)) and not re.search(r'\b[a-z]{3,}\b', t)


def ceviri_gecerli(en, tr):
    if not isinstance(tr, str) or not tr.strip() or len(tr) > 3 * len(en) + 30:
        return False
    if set(re.findall(r'\d+(?:[.,]\d+)?', en)) - set(re.findall(r'\d+(?:[.,]\d+)?', tr)):
        return False                                     # sayı kaybolmuş / değişmiş
    return all(k in tr for k in _BUYUK.findall(en))      # kısaltmalar korunmuş


def maskele(terim):
    """Kısaltmaları (büyük harfli belirteçler, ör. CAD, AHREs, CHA2DS2-VASc) yer tutucuyla değiştirir: (maskeli, liste)."""
    liste = []

    def yer(m):
        liste.append(m.group(0))
        return f'⟦{len(liste) - 1}⟧'
    return re.sub(r'(?<![\w-])[A-Z][A-Za-z0-9]*[A-Z0-9][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*(?![\w-])', yer, terim), liste


def maske_coz(metin, liste):
    """Yer tutucuları geri koyar; her yer tutucu tam bir kez geçmiyorsa None."""
    if sorted(_YER.findall(metin)) != sorted(f'⟦{i}⟧' for i in range(len(liste))):
        return None
    for i, k in enumerate(liste):
        metin = metin.replace(f'⟦{i}⟧', k)
    return metin


def sozluk_terimleri(sozluk):
    """normal-sozluk-v1 -> {İngilizce biçim (küçük harf): ad_tr}. Birden çok farklı ad_tr'ye giden biçim kullanılmaz."""
    out, celisen = {}, set()
    for tur in ('hastalik', 'semptom', 'tani', 'tedavi'):
        for it in (sozluk or {}).get(tur, []):
            tr = it.get('ad_tr')
            if not tr:
                continue
            for bicim in [it.get('ad_en'), *(it.get('yuzey_bicimleri') or [])]:
                k = _norm(bicim)
                if not k:
                    continue
                if k in out and out[k] != tr:
                    celisen.add(k)
                out.setdefault(k, tr)
    return {k: v for k, v in out.items() if k not in celisen}


class Cevirmen:
    def __init__(self, sozluk=None, onbellek_yolu=None):
        self.sozluk = sozluk_terimleri(sozluk)
        self.yol = Path(onbellek_yolu) if onbellek_yolu else None
        self.onbellek, self.kilit = {}, threading.Lock()
        if self.yol and self.yol.exists():
            for line in self.yol.read_text(encoding='utf-8').splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.onbellek[row['anahtar']] = row['tr']

    @staticmethod
    def anahtar(model, terim):
        raw = json.dumps([model, CEVIRI_SYSTEM, _anahtar_metni(terim)], ensure_ascii=False)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def bilinen(self, terim, model):
        t = _anahtar_metni(terim)
        if not t:
            return ''
        if _norm(t) in SABIT:
            return SABIT[_norm(t)]
        if kisaltma_mi(t):
            return t
        if _norm(t) in self.sozluk:
            return self.sozluk[_norm(t)]
        return self.onbellek.get(self.anahtar(model, t))

    def eksikler(self, terimler, model):
        return sorted({_anahtar_metni(t) for t in terimler if t and self.bilinen(t, model) is None})

    def _yaz(self, model, en, tr):
        with self.kilit:
            k = self.anahtar(model, en)
            self.onbellek[k] = tr
            if self.yol:
                self.yol.parent.mkdir(parents=True, exist_ok=True)
                with self.yol.open('a', encoding='utf-8') as f:
                    f.write(json.dumps({'anahtar': k, 'en': en, 'tr': tr}, ensure_ascii=False) + '\n')

    def cevir_toplu(self, client, model, terimler, *, butce=None, cagir=None, paket=PAKET):
        """Eksik terimleri paketler halinde çevirir. Dönüş: (API çağrısı, hatalar). Bütçe yetmezse kalan paket bekler."""
        from src.pilot_auto_extract import request_with_retry
        cagir = cagir or (lambda c, m, s, p: request_with_retry(c, m, s, p, 0))
        eksik = self.eksikler(terimler, model)
        cagri, hatalar = 0, []
        for i in range(0, len(eksik), paket):
            grup = eksik[i:i + paket]
            if butce is not None and not butce.al():
                break
            cagri += 1
            maske = {t: maskele(t) for t in grup}
            geri = {m: t for t, (m, _) in maske.items()}
            try:
                yanit = cagir(client, model, CEVIRI_SYSTEM, {'terimler': [maske[t][0] for t in grup]})
            except Exception as exc:  # noqa: BLE001 - terimler çevrilmemiş kalır, sonraki çalıştırmada yeniden denenir
                hatalar.append(str(exc)[:200])
                continue
            for it in yanit if isinstance(yanit, list) else []:
                m = _anahtar_metni(it.get('en') if isinstance(it, dict) else None)
                en = geri.get(m)
                if en is None or not isinstance(it.get('tr'), str):
                    continue
                tr = maske_coz(_anahtar_metni(it['tr']), maske[en][1])
                if tr is not None and ceviri_gecerli(en, tr):
                    self._yaz(model, en, tr)
        return cagri, hatalar


def kayit_terimleri(k):
    return [t for t in (k.get('etken'), k.get('olcut_en'), k.get('olcu'), k.get('hasta_grubu'),
                        k.get('karsilastirma')) if t]


def olcut_tr(k, cevirmen, model):
    """Kaydın Türkçe olcut'u; bir bileşen çevrilemezse ya da ölçüt adı yoksa None."""
    return olcut_durumu(k, cevirmen, model)[0]


def olcut_durumu(k, cevirmen, model):
    """(olcut | None, 'tamam' | 'bilesen_yok' | 'ceviri_eksik')."""
    if not any(k.get(a) for a in ('etken', 'olcut_en', 'olcu')):
        return None, 'bilesen_yok'

    def tr(t):
        return cevirmen.bilinen(t, model) if t else ''

    parcalar = {a: tr(k.get(a)) for a in ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma')}
    if any(v is None for v in parcalar.values()):
        return None, 'ceviri_eksik'
    temel = ' → '.join(dict.fromkeys(p for p in (parcalar['etken'], parcalar['olcut_en']) if p))
    if parcalar['olcu'] and parcalar['olcu'].casefold() not in temel.casefold():
        temel = f"{temel} – {parcalar['olcu']}" if temel else parcalar['olcu']
    if not temel:
        return None, 'bilesen_yok'
    ekler = [f"grup: {parcalar['hasta_grubu']}" if parcalar['hasta_grubu'] else None, ANALIZ_TR.get(k.get('analiz')),
             f"karşılaştırma: {parcalar['karsilastirma']}" if parcalar['karsilastirma'] else None,
             ', '.join(k.get('ek_istatistik') or []) or None]
    return bolum_eki(' – '.join([temel] + [e for e in ekler if e]), k)[:500], 'tamam'


def bolum_eki(olcut, k):
    """Tablo bölüm başlığı (k['tablo_bolumu']: yapısal modelin kanıt satırına atadığı bölüm; zaman aralığı / ölçüm
    koşulu taşır, ör. 'Marker change (0-3)h') olcut'ta ya da kaydın ad bileşenlerinde yoksa kaynaktaki biçimiyle
    eklenir: aynı satır etiketli farklı bölüm satırları SQL'de ayırt edilebilir. Çeviri / API yok; tekrar uygulanırsa
    ikinci kez eklenmez."""
    bolum = re.sub(r'\s+', ' ', str(k.get('tablo_bolumu') or '')).strip()
    if not olcut or not bolum:
        return olcut
    bilesen = ' '.join(str(x or '') for x in (olcut, k.get('etken'), k.get('olcut_en'), k.get('olcu'),
                                              k.get('hasta_grubu'), k.get('karsilastirma')))
    if bolum.casefold() in re.sub(r'\s+', ' ', bilesen).casefold():
        return olcut
    return f'{olcut} – bölüm: {bolum}'
