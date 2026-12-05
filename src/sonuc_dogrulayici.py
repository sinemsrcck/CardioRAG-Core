"""Üretim bileşeni: otomatik klinik sonuç kayıtlarının LLM ile klinik anlam doğrulaması ve tek seferlik revizyonu.

Referans kümesine bağımlı değildir: yalnız kaydın kanıtını, kaynak sayfadaki bağlamını (çevre metin; tabloda başlık /
sütun etiketleri) ve gerektiğinde aynı belgeden RAG ile getirilen ek bağlamı kullanır.

Akış (dogrulama_hatti):
  1. Deterministik ön eleme: yöntem / dışlama ölçütü cümlesi, tablo başlık / etiket satırı -> ret. İstatistik ölçüsü adı
     sonuç ölçütü yerine yazılmışsa (ör. olcut_en "SEN") ölçü alanına taşınır, ölçüt NULL kalır.
  2. LLM doğrulaması (DOGRULAMA_SYSTEM): sonuç niteliği (klinik sonuç mu, yöntem / tanım / başlık / sonuçsuz öneri mi),
     etken-ölçüt eşi, hasta grubu, karşılaştırma, analiz türü, istatistiksel değerler, yön, bağlam.
       dogru  -> otomatik kabul
       yanlis -> otomatik ret
       kismen -> en fazla BİR revizyon (REVIZYON_SYSTEM; kanıt + sayfa bağlamı + RAG ek bağlam); revize kayıt
                 sonuc_cikarim'in bütün kaynak / deterministik denetimlerinden yeniden geçer ve BİR kez yeniden
                 doğrulanır: dogru -> revizyonla kurtarıldı; yanlis -> ret; kismen -> belirsiz (aktarılmaz).
  3. Yalnız ad eksikliğiyle (etken / ölçüt kaynakta birebir yok) deterministik doğrulamada elenmiş, kanıtı sayfada olan
     kayıtlar da aynı tek revizyon + yeniden doğrulama yolundan geçer (kurallar gevşetilmez: revize kayıt aynı denetimleri
     geçmek zorundadır).
  Yanıtı alınamayan aday 'bekleyen' kalır (aktarılmaz; sonraki çalıştırmada yalnız o aday yeniden gönderilir).

Önbellek: aday başına (anahtar = sha256(SURUM, model, istem, aday girdisi)); aynı aday için ikinci çağrı yapılmaz.
Paketleme + kontrollü paralellik + bütçe (sonuc_cikarim.Butce) desteklenir.
"""
import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SURUM = 'sonuc-dogrulayici-v2'
PAKET = 10
ALANLAR = ('etken', 'olcut_en', 'olcu', 'hasta_grubu', 'karsilastirma', 'analiz', 'etki_turu', 'deger', 'ci95', 'p',
           'ek_istatistik', 'yon', 'baglam')
REVIZE_ALANLAR = ('etken', 'olcut_en', 'hasta_grubu', 'karsilastirma', 'analiz', 'etki_turu', 'deger', 'ci95', 'p',
                  'yon_ifadesi', 'baglam')
NITELIKLER = ('klinik_sonuc', 'yontem', 'tanim', 'tablo_basligi', 'oneri_sonucsuz', 'diger')
ONARILABILIR = {'istatistik_ve_yon_yok', 'olcut_bileseni_yok'}

DOGRULAMA_SYSTEM = """You verify automatically extracted clinical result records against their source.
Each record has the evidence (kanit_cumle), its surrounding page text (baglam_metni; for tables also the caption and
column labels in tablo_basligi) and the extracted fields. Judge ONLY from this source; never use outside knowledge.
Return JSON: {"findings": [{"id": <id>, "sonuc_niteligi": "<one of: klinik_sonuc, yontem, tanim, tablo_basligi,
oneri_sonucsuz, diger>", "karar": "dogru" | "kismen" | "yanlis", "hatali_alanlar": [<field names>],
"neden": "<max 20 words>"}]} with exactly one item per record.

sonuc_niteligi:
- klinik_sonuc: the evidence states a result or claim linking a factor, exposure, condition, test or treatment to a
  clinical outcome, risk, prognosis, diagnostic performance, incidence/prevalence, benefit or harm (the study's own
  result or one reported from other studies).
- yontem: study design, procedures, statistical methods, inclusion/exclusion criteria, without a result.
- tanim: a definition, classification or pathophysiological description without a clinical outcome.
- tablo_basligi: a table caption, header or label row, not a data row with a result.
- oneri_sonucsuz: a recommendation or guidance that states no clinical effect or outcome.
- diger: anything else that is not a clinical result.
Any sonuc_niteligi other than klinik_sonuc means karar "yanlis".

Field checks (null fields are not errors when the source does not state them):
- etken and olcut_en are the correct factor/outcome pair of this result; olcu is the measure name.
- hasta_grubu, karsilastirma: the stated patient group and comparator of THIS result.
- analiz (univariate / multivariate) only if the source says so for this result.
- etki_turu, deger, ci95, p, ek_istatistik belong to this result (not to another result in the same sentence/row).
- yon: olumlu = clinical benefit for patients, olumsuz = harm, nötr / anlamsız = not significant / no difference;
  must be stated by the evidence.
- baglam: çalışma bulgusu = this study's own result, literatür = other studies / background, öneri / kılavuz =
  recommendation.
karar: dogru = clinical result and every filled field correct; kismen = the evidence states a real clinical result
but at least one field is wrong, misattributed, swapped (e.g. the factor written as the outcome) or a required name is
missing, and the source contains the correct value (list the fields in hatali_alanlar); yanlis = not a clinical
result, or the record's claim (relation, direction or values) is not stated by or contradicts the evidence."""

REVIZYON_SYSTEM = """You correct one automatically extracted clinical result record using only its source.
Each record has the evidence (kanit_cumle), page text (baglam_metni), table caption / labels (tablo_basligi), extra
context retrieved from the same article (ek_baglam), the current fields and the problems found (hatali_alanlar, neden).
Return JSON: {"findings": [{"id": <id>, "etken": ..., "olcut_en": ..., "hasta_grubu": ..., "karsilastirma": ...,
"analiz": ..., "etki_turu": ..., "deger": ..., "ci95": ..., "p": ..., "yon_ifadesi": ..., "baglam": ...}]}.
Rules: keep the same result (same evidence); fix the listed problems; copy every text value verbatim from the evidence
(etken, values, yon_ifadesi) or from the page / table labels (olcut_en, hasta_grubu, karsilastirma); use ek_baglam only
to resolve abbreviations, the analysis type or an outcome named elsewhere; set a field to null when the source does
not state it. etki_turu: OR, HR, RR, IRR, AUC, sensitivity, specificity, PPV, NPV, accuracy, percentage, mean
difference, correlation, regression coefficient, cut-off, qualitative, other or null. analiz: univariate, multivariate
or null. baglam: study_finding, literature, recommendation. yon_ifadesi: exact words of the evidence stating benefit,
harm or non-significance, or null. Never invent values."""

# Sınıfa duyarlı doğrulama (tablo modu): yapısal tablo modelinden gelen tanımlayıcı / grup karşılaştırması / literatür
# özeti / yan yana tablo kayıtları ayrı istemle doğrulanır. Hasta özelliği ve grup karşılaştırması kapsamdadır ama klinik
# sonlanım ya da tedavi etkinliği DEĞİLDİR (sonuc_cikarim / tablo_yapisi sınıf koruması: etki ölçüsü, yön, etken yok).
# Diğer kayıtlar (LLM kayıtları dahil) DOGRULAMA_SYSTEM ile doğrulanır; önbellek anahtarları değişmez.
SINIF_SURUM = 'sinif-dogrulayici-v1'
TANIMLAYICI_SINIFLAR = ('grup_karsilastirmasi', 'hasta_ozelligi')
SINIF_DUYARLI = TANIMLAYICI_SINIFLAR + ('literatur_ozeti', 'diger')
SINIF_NITELIKLER = ('hasta_ozelligi', 'grup_karsilastirmasi', 'klinik_sonuc', 'tablo_basligi', 'yontem', 'tanim',
                    'oneri_sonucsuz', 'diger')
SINIF_KABUL = ('hasta_ozelligi', 'grup_karsilastirmasi', 'klinik_sonuc')
# Yapısal kayıtta değer alanları hücreden birebir gelir: doğrulayıcı bunları yanlış bulursa revizyon hücre çapasını
# düzeltemez; kayıt revizyonsuz 'belirsiz' kalır (gereksiz revizyon + yeniden doğrulama çağrısı yok).
HUCRE_DEGER_ALANLARI = frozenset({'deger', 'ci95', 'p'})
TABLO_ALANLARI = ('bilgi_sinifi', 'degisken_turu', 'yapi', '_sutun', 'kaynak_calisma', 'istatistik_ifadesi')

SINIF_SYSTEM = """You verify automatically extracted TABLE records against their source table.
Records come from tables of patient characteristics (baseline, demographic, laboratory, clinical characteristics,
comorbidities, medication use), comparisons of a variable between patient groups, summaries of other studies, or
side-by-side result tables. Each record has the evidence row (kanit_cumle), page text (baglam_metni), caption and column
labels (tablo_basligi), the structural table class (tablo_sinifi) and the extracted fields. Judge ONLY from this source.
Return JSON: {"findings": [{"id": <id>, "sonuc_niteligi": "<one of: hasta_ozelligi, grup_karsilastirmasi,
klinik_sonuc, tablo_basligi, yontem, tanim, oneri_sonucsuz, diger>", "karar": "dogru" | "kismen" | "yanlis",
"hatali_alanlar": [<field names>], "neden": "<max 20 words>"}]} with exactly one item per record.

sonuc_niteligi:
- hasta_ozelligi: a descriptive value of a variable (demographic, laboratory, clinical characteristic, comorbidity,
  medication use) for a patient group or the whole sample, without a between-group comparison.
- grup_karsilastirmasi: the value of a variable in one patient group reported together with another group and/or the
  p value of that comparison.
- klinik_sonuc: a clinical outcome, risk, prognosis, diagnostic performance, incidence/prevalence or treatment effect
  result (for example an outcome rate reported for a study in a summary table).
- tablo_basligi: a caption, header or label row, not a data row; yontem / tanim / oneri_sonucsuz / diger: no result.
A difference in a baseline or descriptive variable between groups is a group comparison, NOT a clinical outcome or a
treatment effect.

Field checks (null fields are not errors when the table does not state them):
- olcut_en is the variable (row label) or outcome of THIS value; olcu is the statistic name if stated.
- hasta_grubu is the group / column of THIS value; karsilastirma is the other group compared; both from table labels.
- deger, ci95, p come from this variable's row and this group's column; p belongs to this comparison.
- etki_turu, if filled, is the statistic type stated by the table labels or footnotes (percentage for n (%), other for
  mean / median); it must be null when the table does not state the statistic.
- for hasta_ozelligi and grup_karsilastirmasi: etken and yon must be null.
- baglam: çalışma bulgusu = this study's own patients; literatür = other studies.
karar: dogru = every filled field correctly represents this cell; kismen = a real data value but a name field
(olcut_en, olcu, hasta_grubu, karsilastirma, analiz, etki_turu, baglam) is wrong or missing and the source contains the
correct one (list them in hatali_alanlar); yanlis = the value, p or statistic does not belong to this variable and group,
or the row is not data."""

_ISTATISTIK_ADI = re.compile(
    r'^(?:sen|spe|sens|spec|sensitivity|specificity|ppv|npv|acc|accuracy(?: rate)?|auc|auroc|area under (?:the )?curve|'
    r'or|hr|rr|irr|odds ratio|hazard ratio|relative risk|risk ratio|p|p ?value|p-value|95% ?ci|ci|mean|median|sd|se|'
    r'sem|n|%|percentage|rate|cut-?off(?: value)?|b|beta|coefficient)$', re.I)


def _bosluk(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def olcut_normalize(k):
    """İstatistik ölçüsü adı sonuç ölçütü olarak yazılmışsa ölçü alanına taşınır (ölçüt NULL)."""
    if k.get('olcut_en') and _ISTATISTIK_ADI.match(_bosluk(k['olcut_en'])):
        k['olcu'] = k.get('olcu') or k['olcut_en']
        k['olcut_en'] = None
        from src.sonuc_cikarim import olcut_ingilizce
        k['olcut_en_birlesik'] = olcut_ingilizce(k)
    return k


def tablo_basligi_mi(k):
    """Tablo kaydının satırı sayı ve niteliksel sonuç hücresi taşımıyorsa başlık / etiket satırıdır."""
    if k.get('kanit_turu') != 'tablo':
        return False
    satir = str(k.get('kanit_cumle') or '').split('\n')[0]
    satir = re.sub(r'\d{2}(?:\.\d)?\s*%\s*(?:CI|C\.I\.|confidence)', ' ', satir, flags=re.I)   # "95% CI" etiketi
    return not re.search(r'\d', satir) and k.get('etki_kodu') != 'NITEL'


def on_eleme(k):
    if k.get('baglam') in ('çalışma yöntemi', 'dışlama ölçütü'):
        return 'yontem_veya_dislama_cumlesi'
    if tablo_basligi_mi(k):
        return 'tablo_basligi'
    return None


def _konum(kanit, sayfa_metni):
    from src.sonuc_cikarim import _karsilastir
    hedef = _karsilastir(str(kanit or '').split('\n')[0])[:60]
    duz = _karsilastir(sayfa_metni)
    i = duz.find(hedef) if hedef else -1
    return duz, i


def baglam_penceresi(kanit, sayfa_metni, n=450):
    """Kanıtın sayfadaki çevresi (önce / sonra n karakter, biçim işaretleri sadeleştirilmiş)."""
    duz, i = _konum(kanit, sayfa_metni)
    if i < 0:
        return ''
    return duz[max(0, i - n):i + len(_bosluk(kanit)) + n]


def tablo_etiketleri(k, sayfa_metni):
    """Tablo kaydı: başlık (Table N …) ve sütun etiketleri."""
    if k.get('kanit_turu') != 'tablo':
        return None
    from src import sonuc_istatistik as I
    from src.sonuc_cikarim import _karsilastir
    hedef = _karsilastir(str(k.get('kanit_cumle') or '').split('\n')[0])
    for blok in I.tablo_bloklari(sayfa_metni):
        if any(_karsilastir(ham) == hedef for ham, _ in blok['satirlar']):
            basliklar = ' | '.join(' / '.join(_bosluk(h) for h in satir) for satir in blok['basliklar'])
            return _bosluk(f"{blok.get('baslik_metni') or ''} || {basliklar}")[:800]
    return None


def sinif_duyarli_mi(k):
    """Yapısal tablo modelinin tanımlayıcı / grup / literatür / yan yana kaydı: SINIF_SYSTEM ile doğrulanır."""
    return str(k.get('kaynak') or '').startswith('yapisal') and k.get('bilgi_sinifi') in SINIF_DUYARLI


def aday_girdisi(k, sayfa_metni, sinif=False):
    g = {'kanit_turu': k.get('kanit_turu'), 'kanit_cumle': k['kanit_cumle'],
         'baglam_metni': baglam_penceresi(k['kanit_cumle'], sayfa_metni)}
    t = tablo_etiketleri(k, sayfa_metni)
    if t:
        g['tablo_basligi'] = t
    if sinif:
        g['tablo_sinifi'] = k.get('bilgi_sinifi')
    for a in ALANLAR:
        if k.get(a) not in (None, '', []):
            g[a] = k[a]
    g['id'] = hashlib.sha256(json.dumps(g, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()[:16]
    return g


class Onbellek:
    """Aday başına sürümlü JSONL önbellek."""

    def __init__(self, yol):
        self.yol = Path(yol) if yol else None
        self.veri, self.kilit = {}, threading.Lock()
        if self.yol and self.yol.exists():
            for line in self.yol.read_text(encoding='utf-8').splitlines():
                try:
                    row = json.loads(line)
                    self.veri[row['anahtar']] = row['sonuc']
                except (json.JSONDecodeError, KeyError):
                    continue

    @staticmethod
    def anahtar(model, system, girdi):
        raw = json.dumps([SURUM, model, system, girdi], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def get(self, a):
        return self.veri.get(a)

    def put(self, a, sonuc, tur):
        with self.kilit:
            self.veri[a] = sonuc
            if self.yol:
                self.yol.parent.mkdir(parents=True, exist_ok=True)
                with self.yol.open('a', encoding='utf-8') as f:
                    f.write(json.dumps({'anahtar': a, 'tur': tur, 'surum': SURUM, 'sonuc': sonuc},
                                       ensure_ascii=False) + '\n')


class Dogrulayici:
    def __init__(self, onbellek_yolu, model, *, client=None, cagir=None, paralel=3, butce=None,
                 yalniz_onbellek=False, paket=PAKET):
        self.onbellek = Onbellek(onbellek_yolu)
        self.model, self.client, self.paralel, self.butce = model, client, paralel, butce
        self.yalniz_onbellek, self.paket = yalniz_onbellek, paket
        self.cagir = cagir
        self.cagri, self.hatalar = 0, []

    def _cagir(self, system, payload):
        if self.cagir:
            return self.cagir(self.client, self.model, system, payload)
        from src.pilot_auto_extract import request_with_retry
        return request_with_retry(self.client, self.model, system, payload, 0)

    def _toplu(self, tur, system, girdiler, gecerli):
        """{id: sonuç}: önbellekte olmayanlar paketler halinde çağrılır; gecerli(it) yanıt öğesini denetler."""
        sonuc, eksik = {}, []
        for g in girdiler:
            a = Onbellek.anahtar(self.model, system, g)
            v = self.onbellek.get(a)
            if v is not None:
                sonuc[g['id']] = v
            else:
                eksik.append((a, g))
        if not eksik or self.yalniz_onbellek:
            return sonuc
        paketler = [eksik[i:i + self.paket] for i in range(0, len(eksik), self.paket)]
        if self.butce is not None:
            paketler = [p for p in paketler if self.butce.al()]

        def calis(paket):
            yanit = self._cagir(system, {'records': [g for _, g in paket]})
            idler = {g['id']: (a, g) for a, g in paket}
            for it in yanit if isinstance(yanit, list) else []:
                if isinstance(it, dict) and it.get('id') in idler and gecerli(it):
                    a, _ = idler[it['id']]
                    self.onbellek.put(a, it, tur)

        with ThreadPoolExecutor(max_workers=max(1, self.paralel)) as havuz:
            for fut in as_completed([havuz.submit(calis, p) for p in paketler]):
                self.cagri += 1
                try:
                    fut.result()
                except Exception as exc:  # noqa: BLE001 - adaylar bekleyen kalır, sonraki çalıştırmada denenir
                    self.hatalar.append(str(exc)[:200])
        for a, g in eksik:
            v = self.onbellek.get(a)
            if v is not None:
                sonuc[g['id']] = v
        return sonuc

    def dogrula(self, girdiler, sinif=False):
        """sinif=False: DOGRULAMA_SYSTEM (yalnız klinik_sonuc kabul). sinif=True: SINIF_SYSTEM (hasta özelliği / grup
        karşılaştırması / klinik sonuç kabul; başlık, yöntem, tanım … ret)."""
        nitelikler, kabul = (SINIF_NITELIKLER, SINIF_KABUL) if sinif else (NITELIKLER, ('klinik_sonuc',))

        def gecerli(it):
            return it.get('karar') in ('dogru', 'kismen', 'yanlis') and it.get('sonuc_niteligi') in nitelikler
        out = {}
        if not girdiler:
            return out
        tur, system = ('sinif_dogrulama', SINIF_SYSTEM) if sinif else ('dogrulama', DOGRULAMA_SYSTEM)
        for i, v in self._toplu(tur, system, girdiler, gecerli).items():
            v = dict(v)
            if v['sonuc_niteligi'] not in kabul:
                v['karar'] = 'yanlis'                    # kabul edilebilir nitelik yoksa kabul edilmez
            out[i] = v
        return out

    def revize(self, girdiler):
        return self._toplu('revizyon', REVIZYON_SYSTEM, girdiler, lambda it: True)


_KORUNUR = ('etken', 'olcut_en', 'hasta_grubu', 'karsilastirma', 'analiz', 'deger', 'ci95', 'p')


def revizyonu_uygula(k, rev, sayfa_metni, ek_metinler=(), hatali=None):
    """Revizyon önerisini kaynak denetimleriyle uygular (sonuc_cikarim.birlestir ile aynı kurallar): desteklenmeyen
    alan NULL. Yeni kayıt döner (kanıt, belge, sayfa değişmez). hatali: doğrulayıcının işaretlediği alanlar; verilirse
    işaretlenmemiş bir alanı revizyon boş bırakırsa önceki (zaten doğrulanmış) değer korunur ve aynı denetimlerden
    yeniden geçer — revizyon yalnız işaretli alanları değiştirebilir, diğerlerini kaybettirmez."""
    from src import sonuc_cikarim as C
    from src import sonuc_istatistik as I
    if hatali is not None:
        isaretli = set(hatali)
        rev = dict(rev)
        for alan in _KORUNUR:
            if alan not in isaretli and rev.get(alan) in (None, '') and k.get(alan):
                rev[alan] = k[alan]
    kanit = k['kanit_cumle']
    tablo = k.get('kanit_turu') == 'tablo'

    def ad(alan, kaynak):
        v = rev.get(alan)
        return _bosluk(v) if isinstance(v, str) and v.strip() and C.kaynakta(v, kaynak) else None

    etki = C._llm_etki(rev.get('etki_turu'))
    deger = rev.get('deger') if isinstance(rev.get('deger'), str) and C.kanitta(rev['deger'], kanit) else None
    ci95 = rev.get('ci95') if isinstance(rev.get('ci95'), str) and C.kanitta(rev['ci95'], kanit) else None
    p = rev.get('p') if isinstance(rev.get('p'), str) and I.p_kaynakta(rev['p'], kanit) else None
    gorev = {'ek_baglam': [{'metin': t} for t in ek_metinler]}
    analiz = rev.get('analiz') if C.analiz_destekli(rev.get('analiz'), sayfa_metni, gorev) else None
    if etki not in (None, 'NITEL', 'DIGER') and not C.etki_etiketi_destekli(etki, kanit, sayfa_metni,
                                                                           k.get('kanit_turu')):
        etki = None
    etki = etki if (deger or etki == 'NITEL') else None
    if etki is None and k.get('etki_kodu') and (deger or k.get('etki_kodu') == 'NITEL') and \
            C._sayi_anahtari(deger) == C._sayi_anahtari(k.get('deger')):
        etki = k['etki_kodu']                            # değer aynı kaldıysa önceki (kaynakta etiketi olan) ölçü
    olcut_en = ad('olcut_en', sayfa_metni)
    yon_ifadesi = rev.get('yon_ifadesi') if isinstance(rev.get('yon_ifadesi'), str) and C.kaynakta(
        rev['yon_ifadesi'], kanit) else None
    yon = I.yon_belirle(f"{yon_ifadesi} {olcut_en or ''}") if yon_ifadesi else None
    if yon is None and etki == 'NITEL' and k.get('etki_kodu') == 'NITEL':
        yon = k.get('yon')                               # tablo hücresinden türemiş yön
    if yon is None and not yon_ifadesi and hatali is not None and 'yon' not in hatali and \
            olcut_en == k.get('olcut_en') and (etki == k.get('etki_kodu') or etki is None):
        yon = k.get('yon')                               # işaretlenmemiş, aynı sonuç için önceki (doğrulanmış) yön
    tablo_ek = {a: k[a] for a in TABLO_ALANLARI if a in k}   # tablo modu: yapısal sınıf / çapa ipuçları korunur
    yeni = C._kayit(k['makale_id'], k['document_id'], k['sayfa'], k['kanit_turu'], kanit,
                    etken=ad('etken', sayfa_metni if tablo else kanit), olcut_en=olcut_en, olcu=k.get('olcu'),
                    grup=ad('hasta_grubu', sayfa_metni), karsilastirma=ad('karsilastirma', sayfa_metni),
                    analiz=analiz, etki=etki, deger=deger, ci95=ci95, p=p,
                    ek=[e for e in k.get('ek_istatistik') or [] if C._ek_kanitta(e, kanit)], yon=yon,
                    baglam=C.BAGLAM_KODU.get(rev.get('baglam'), k.get('baglam')),
                    kaynak=f"{k.get('kaynak')}+revizyon", tablo=k.get('tablo'))
    yeni.update(tablo_ek)
    if yeni.get('bilgi_sinifi') in TANIMLAYICI_SINIFLAR:
        yeni['yon'] = None                               # hasta özelliği / grup karşılaştırması: sonlanım yönü yok
    return olcut_normalize(yeni)


def _dogrula_yonlendir(kayitlar, sayfalar, dogrulayici):
    """({id(kayıt): girdi}, {girdi id: karar}): sınıfa duyarlı kayıtlar SINIF_SYSTEM, diğerleri DOGRULAMA_SYSTEM."""
    girdi, sinifli, genel = {}, [], []
    for k in kayitlar:
        s = sinif_duyarli_mi(k)
        g = aday_girdisi(k, sayfalar.get(k['sayfa'], ''), sinif=s)
        girdi[id(k)] = g
        (sinifli if s else genel).append(g)
    kararlar = dict(dogrulayici.dogrula(genel))
    if sinifli:
        kararlar.update(dogrulayici.dogrula(sinifli, sinif=True))
    return girdi, kararlar


def _kabul_et(k, v, tur):
    """Kabul: doğrulama izi; sınıfa duyarlı kayıtta doğrulayıcının niteliği. Yapısal sınıfı tanımlayıcı olmayan
    (literatür / yan yana) kayıt doğrulayıcıya göre hasta özelliği / grup karşılaştırmasıysa sınıfı o olur ve sonlanım
    yönü taşımaz (tablo denetimi sınıf korumasından yeniden geçer)."""
    s = sinif_duyarli_mi(k)
    k['dogrulama'] = {'kabul': True, 'tur': tur, 'surum': SINIF_SURUM if s else SURUM}
    if s:
        k['dogrulama']['sonuc_niteligi'] = v.get('sonuc_niteligi')
        if v.get('sonuc_niteligi') in TANIMLAYICI_SINIFLAR and k.get('bilgi_sinifi') not in TANIMLAYICI_SINIFLAR:
            k['bilgi_sinifi'] = v['sonuc_niteligi']
    if k.get('bilgi_sinifi') in TANIMLAYICI_SINIFLAR:
        k['yon'] = None
    return k


def _hucre_degeri_tartismali(k, v):
    return str(k.get('kaynak') or '').startswith('yapisal') and bool(
        set(v.get('hatali_alanlar') or []) & HUCRE_DEGER_ALANLARI)


def dogrulama_hatti(adaylar, onarim, sayfalar, dogrulayici, *, ek_baglam_fn=None, sonlandir=None):
    """adaylar: deterministik doğrulamadan geçmiş kayıtlar; onarim: yalnız ad eksikliğiyle elenmiş kayıtlar.
    sayfalar: {sayfa: metin}. ek_baglam_fn(k) -> [metin] (RAG). sonlandir([kayıt]) -> [(kayıt, hatalar)]: revize kayıtlar
    için çeviri + deterministik doğrulama. Dönüş: {'kabul', 'ret', 'belirsiz', 'bekleyen'} (kabul kayıtları
    k['dogrulama'] taşır; ret / belirsiz / bekleyen: {'kayit', 'neden'})."""
    sonuc = {'kabul': [], 'ret': [], 'belirsiz': [], 'bekleyen': []}
    kalan = []
    for k in adaylar:
        olcut_normalize(k)
        neden = on_eleme(k)
        if neden:
            sonuc['ret'].append({'kayit': k, 'neden': f'on_eleme:{neden}'})
        else:
            kalan.append(k)
    girdi, kararlar = _dogrula_yonlendir(kalan, sayfalar, dogrulayici)
    revize = []
    for k in kalan:
        v = kararlar.get(girdi[id(k)]['id'])
        if v is None:
            sonuc['bekleyen'].append({'kayit': k, 'neden': 'dogrulama_yaniti_yok'})
        elif v['karar'] == 'dogru':
            sonuc['kabul'].append(_kabul_et(k, v, 'otomatik_kabul'))
        elif v['karar'] == 'yanlis':
            sonuc['ret'].append({'kayit': k, 'neden': f"dogrulayici_yanlis:{v['sonuc_niteligi']}:{v.get('neden')}"})
        elif _hucre_degeri_tartismali(k, v):
            sonuc['belirsiz'].append({'kayit': k, 'neden': 'yapisal_hucre_degeri_tartismali:'
                                      + ','.join(sorted(set(v.get('hatali_alanlar') or []) & HUCRE_DEGER_ALANLARI))})
        else:
            revize.append((k, v.get('hatali_alanlar') or [], v.get('neden')))
    for k in onarim:
        if on_eleme(olcut_normalize(k)) is None:
            revize.append((k, ['etken', 'olcut_en'], 'etken / sonuç ölçütü adı kaynakta birebir değil ya da eksik'))
    rgirdi = []
    for k, hatali, neden in revize:
        g = dict(aday_girdisi(k, sayfalar.get(k['sayfa'], ''), sinif=sinif_duyarli_mi(k)))
        g.pop('id')
        g.update(hatali_alanlar=hatali, neden=neden, ek_baglam=list(ek_baglam_fn(k) if ek_baglam_fn else []))
        g['id'] = hashlib.sha256(json.dumps(g, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()[:16]
        rgirdi.append((k, g))
    oneriler = dogrulayici.revize([g for _, g in rgirdi])
    yeniler = []
    for k, g in rgirdi:
        rev = oneriler.get(g['id'])
        if rev is None:
            sonuc['bekleyen'].append({'kayit': k, 'neden': 'revizyon_yaniti_yok'})
            continue
        yeni = revizyonu_uygula(k, rev, sayfalar.get(k['sayfa'], ''), [e for e in g['ek_baglam']],
                                hatali=g['hatali_alanlar'])
        yeniler.append((k, yeni))
    denetim = dict((id(y), h) for y, h in (sonlandir([y for _, y in yeniler]) if sonlandir else
                                           [(y, []) for _, y in yeniler]))
    ikinci = []
    for k, y in yeniler:
        h = denetim.get(id(y), [])
        if h or on_eleme(y):
            sonuc['ret'].append({'kayit': y, 'neden': 'revizyon_deterministik:' + ';'.join(h or [on_eleme(y)])})
        else:
            ikinci.append(y)
    g2, k2 = _dogrula_yonlendir(ikinci, sayfalar, dogrulayici)
    for y in ikinci:
        v = k2.get(g2[id(y)]['id'])
        if v is None:
            sonuc['bekleyen'].append({'kayit': y, 'neden': 'yeniden_dogrulama_yaniti_yok'})
        elif v['karar'] == 'dogru':
            sonuc['kabul'].append(_kabul_et(y, v, 'revizyonla_kurtarildi'))
        elif v['karar'] == 'yanlis':
            sonuc['ret'].append({'kayit': y, 'neden': f"revizyon_sonrasi_yanlis:{v.get('neden')}"})
        else:
            sonuc['belirsiz'].append({'kayit': y, 'neden': f"revizyon_sonrasi_kismen:{v.get('neden')}"})
    return sonuc
