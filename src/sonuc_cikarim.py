"""RAG tabanlı klinik sonuç (sonuc) çıkarımı: PDF -> ortak şemanın sonuc satırına hazır, kaynağa bağlı kayıtlar.

Yalnız klinik sonuç yolu: tanı / tedavi / semptom / sözlük modüllerine yazılmaz. Hastalık / tanı / tedavi bağlantıları
src.sonuc_baglanti ile sözlük modülünün yayımlanmış arayüzünden (normal-sozluk-v1, normal-aday-v1) kurulur.
Makaleye / PDF'e özel kural yoktur.

Akış (her PDF için):
  1. pdf_loader.load_pdf -> ham sayfa metinleri; belge kimliği = PDF'in SHA-256'sı.
  2. Görev planı (mevcut altyapı): chunking + embeddings + retrieval.hybrid_search ile klinik sonuç sorgularına göre
     sayfa seçimi; klinik sonuç tablosu içeren her sayfa da görevdir. Önceki RAG çalıştırmalarının (rag_klinik_cikarim)
     retrieval isabetleri, belge kimliği + işleme sürümü + chunk sayısı + top_k + sorgu metni birebir aynıysa yeniden
     kullanılır (retrieval_onbellegi). Her görev parçasına aynı belgenin başka sayfalarından ek bağlam getirilir.
  3. LLM (SONUC_SYSTEM; sürümlü). Önbellek anahtarı = sha256(model, istem, payload): eski istemin yanıtları anahtar
     tutmadığı için ASLA yeni çıkarım sonucu sayılmaz.
  4. Birleştirme (LLM + deterministik ayrıştırıcı, sonuc_istatistik): LLM kaydı, kanıttaki istatistik öğesiyle yalnız
     değer eşitliği VE uyum (etki ölçüsü, analiz türü, karşılaştırma, etken / grup / karşılaştırmanın öğenin yerel
     bölgesinde ya da tablo satırında geçmesi) sağlanırsa eşleşir; değer eşit ama uyumsuzsa değerler NULL kalır.
     Ayrıştırıcının bulup LLM'in atladığı istatistikler ayrı kayıt olur (kaynak='ayristirici'); görev sayfasındaki
     klinik sonuç tablolarının her satırı LLM'den bağımsız işlenir (destekleyici bileşen).
  5. Türkçe olcut (sonuc_olcut_tr): sabit terimler + sözlük + önbellekli toplu LLM çevirisi; çevrilemeyen kayıt
     aktarılmaz.
  6. Güvenlik doğrulaması (insan onayı gerekmez): kanıt PDF sayfasında birebir; deger / ci95 / p / ek istatistikler
     kanıtta birebir; etki_turu / yon / baglam ortak değer kümesinde; uzunluklar sütun sınırında; olcut Türkçe.
  7. İsteğe bağlı bağlantılar (sonuc_baglanti.baglantilari_coz) ve ortak aday dışa aktarımı (--aday-disari).

Modlar: 'rag' (LLM + ayrıştırıcı) ve 'ayristirici' (LLM yok; ayrı çıktı klasörü; ayrı değerlendirme).
Ölçek: belge başına manifest (sürüm + durum) -> tamamlanmış ve sürümü aynı PDF yeniden işlenmez; yarıda kalan iş
önbellekten devam eder; paralellik ThreadPoolExecutor ile sınırlı; çağrı bütçesi aşılırsa kalan görevler bekler.

    python -m src.sonuc_cikarim --klasor data/pdfs --tahmin                       # API yok: çağrı / token tahmini
    python -m src.sonuc_cikarim --klasor data/pdfs --mod ayristirici               # API yok
    python -m src.sonuc_cikarim --klasor data/pdfs --paralel 3 --max-calls 200 --sozluk data/normal/sozluk.json
Çıktı: data/sonuc_cikarim/<mod>/<belge_kimligi>/ (manifest.json, kayitlar.json, reddedilenler.json,
llm_onbellek.jsonl, retrieval.json); çeviri önbelleği data/sonuc_cikarim/ceviri_onbellek.jsonl.
"""
import argparse
from collections import Counter
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from src import normal_sema as NS
from src import sonuc_istatistik as I

CIKTI_KOK = Path('data/sonuc_cikarim')
# Standart üretim akışı (tablo modu) ayrı sürüm klasörüne yazar; önbellekler ortak kökten okunur / eklenir (eski
# anahtarlar değişmez). Eski akış (--akis eski) CIKTI_KOK'a yazar ve önceki sürümü birebir yeniden üretir.
TABLO_CIKTI_KOK = CIKTI_KOK / 'tablo_v2'
AKISLAR = ('tablo', 'eski')
ESKI_RAG_KOK = Path('data/rag_cikarim')
SONUC_PROMPT_SURUMU = 'sonuc-cikarim-istem-v3'
SPLIT_LIMIT = 6000
TOP_K = 6
EK_BAGLAM_K = 3
EK_BAGLAM_KARAKTER = 1200

# İlk iki sorgu rag_klinik_cikarim.CATEGORY_QUERIES'teki klinik sonuç kategorisininkilerle birebir aynıdır: önceki çalıştırmaların
# retrieval isabetleri güvenle yeniden kullanılabilsin diye (sorgu metni değişirse isabet kullanılmaz).
_ESKI_SONUC_SORGULARI = ['outcome mortality survival association odds ratio hazard ratio confidence interval',
                         'sensitivity specificity area under the curve predictive value results']
SONUC_SORGULARI = _ESKI_SONUC_SORGULARI + [
    'univariate multivariate logistic regression independent predictor adjusted',
    'significantly reduced increased risk compared with control group results',
]
EK_BAGLAM_SORGULARI = [
    'statistical analysis univariate multivariate logistic regression model adjusted for covariates',
    'abbreviations definitions table footnote',
]

BAGLAM_KODU = {'study_finding': 'çalışma bulgusu', 'literature': 'literatür', 'recommendation': 'öneri / kılavuz',
               'study_method': 'çalışma yöntemi', 'exclusion_criterion': 'dışlama ölçütü'}
LLM_ETKI = {'or': 'OR', 'aor': 'OR', 'odds ratio': 'OR', 'hr': 'HR', 'ahr': 'HR', 'hazard ratio': 'HR', 'rr': 'RR',
            'relative risk': 'RR', 'risk ratio': 'RR', 'irr': 'IRR', 'auc': 'AUC', 'c-statistic': 'AUC',
            'sensitivity': 'SEN', 'specificity': 'SPE', 'ppv': 'PPV', 'npv': 'NPV', 'accuracy': 'ACC',
            'percentage': 'YUZDE', 'proportion': 'YUZDE', 'mean difference': 'MD', 'correlation': 'R',
            'regression coefficient': 'B', 'b': 'B', 'cut-off': 'CUTOFF', 'qualitative': 'NITEL', 'other': 'DIGER'}
ANALIZ = ('univariate', 'multivariate')
SUTUN_SINIRI = {'olcut': 500, 'etki_turu': 64, 'deger': 255, 'ci95': 64, 'p': 64, 'yon': 64, 'baglam': 64,
                'kanit_sayfa': 255}
KAYNAK_SIRASI = {'llm+ayristirici': 0, 'llm': 1, 'ayristirici': 2, 'llm_uyumsuz_deger_null': 3, 'yapisal': 4}

SONUC_SYSTEM = """You extract CLINICAL RESULTS and CLINICAL CLAIMS from one page excerpt of a medical article.
Return JSON: {"findings": [ ... ]}. Each finding is ONE result or claim:
one factor/test/intervention x one outcome x one analysis type x one patient group x one comparison.

What to extract (from body text and tables; quantitative AND qualitative):
- the study's own results (effect estimates, diagnostic performance, rates, predictors, significant or non-significant
  differences, even when only a p-value or no number is given);
- statements reported from other studies, trials, guidelines or background knowledge that link a factor, exposure,
  disease, test or treatment to a clinical outcome, risk, prognosis, incidence/prevalence trend, benefit or harm
  (baglam literature or recommendation);
- recommendations about a test or treatment and its clinical effect (baglam recommendation).
Do NOT extract: pure definitions, study design / methods descriptions without a result, author or funding text,
reference list entries, or baseline characteristics / group means without a comparison or effect.

Fields (use null when the page does not state it explicitly; never compute, convert, round, translate or infer):
- kanit_turu: "metin" or "tablo".
- kanit_cumle: for metin, the exact full sentence copied verbatim from page_excerpt; for tablo, the exact full table
  row line (from the first "|" to the last "|") copied verbatim. Evidence must come from page_excerpt only, never from
  ek_baglam.
- etken: the factor, exposure, test, treatment or condition exactly as written (e.g. "statin therapy", "eGFR <60").
- olcut_en: the outcome, endpoint or clinical effect exactly as written (e.g. "all-cause mortality", "stroke risk").
  Use the table caption or column header from page_excerpt when the row itself does not name it.
- hasta_grubu: the patient group/cohort phrase exactly as written, or null.
- karsilastirma: the comparator exactly as written (e.g. "placebo", "medical therapy"), or null.
- analiz: "univariate" or "multivariate" only if the page or ek_baglam explicitly says so for THIS result
  (adjusted = multivariate, unadjusted/crude = univariate); else null.
- etki_turu: one of OR, HR, RR, IRR, AUC, sensitivity, specificity, PPV, NPV, accuracy, percentage, mean difference,
  correlation, regression coefficient, cut-off, qualitative, other; null if no effect measure is stated.
  Use "qualitative" for a result or claim stated in words without an effect value.
- deger: the effect value copied exactly (e.g. "1.45", "12.5%"). A p-value is never deger. For qualitative results
  deger is null (the wording belongs in yon_ifadesi and the evidence sentence).
- ci95: the 95% confidence interval bounds copied exactly (e.g. "1.10-1.92"), only if labeled as 95% CI.
- p: the p-value copied exactly with its operator if not "=" (e.g. "<0.001", "0.04").
- ek_istatistik: additional statistics of THIS result copied exactly with their label (e.g. "SE 0.05", "SD 1.4",
  "IQR 2-5"), or null.
- regresyon_katsayisi: regression coefficient B/beta copied exactly, or null.
- yon_ifadesi: the exact words in kanit_cumle that state whether THIS result is a benefit or harm for patients or
  is not significant (e.g. "significantly reduced mortality", "increased risk of", "no significant difference"), or
  null. Never write your own interpretation; null if the sentence states no direction.
- baglam: study_finding, literature, recommendation, study_method or exclusion_criterion.

Rules:
- When one sentence or row reports several results (several factors, outcomes, groups, OR and HR, univariate AND
  multivariate, or several diagnostic measures), emit one finding per result and attach each CI, p and additional
  statistic only to its own result. Two results with the same number are still separate findings.
- Keep univariate and multivariate results as separate findings. Keep B coefficients, SE / SD values, diagnostic
  performance values and qualitative results - do not drop them.
- If a value cannot be tied unambiguously to one result, set it to null.
- Use ek_baglam only to understand abbreviations, analysis type and the outcome named in a caption elsewhere.
- Go through the whole excerpt sentence by sentence; do not stop after the first results. Do not invent results.
"""


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------

def surum_imzasi(mod='rag', tablo_modu=False):
    """Boru hattı sürümü: istem + ayrıştırıcı + birleştirme + çeviri. Değişirse belge yeniden işlenir (önbellekten).
    tablo_modu: yapısal tablo modeli ve hücre çapalı uzlaştırma sürümü imzaya girer (tablo modu kapalıyken imza aynı)."""
    from src.sonuc_olcut_tr import CEVIRI_SYSTEM, SURUM as TR_SURUM
    from src import sonuc_dogrulayici as D
    rag = mod == 'rag'
    parca = [mod, SONUC_PROMPT_SURUMU, SONUC_SYSTEM if rag else None, I.SURUM, 'birlestirme-v4',
             TR_SURUM, CEVIRI_SYSTEM if rag else None, D.SURUM if rag else None,
             D.DOGRULAMA_SYSTEM if rag else None, D.REVIZYON_SYSTEM if rag else None]
    if tablo_modu:
        from src import tablo_yapisi as Y
        parca += [Y.SURUM, 'tablo-uzlastirma-v3', D.SINIF_SURUM if rag else None, D.SINIF_SYSTEM if rag else None]
    raw = json.dumps(parca, ensure_ascii=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def belge_kimligi(pdf_path):
    h = hashlib.sha256()
    with open(pdf_path, 'rb') as f:
        for blok in iter(lambda: f.read(1 << 20), b''):
            h.update(blok)
    return h.hexdigest()


def _bosluk(s):
    return re.sub(r'\s+', ' ', str(s or '')).strip()


def _karsilastir(s):
    return re.sub(r'\*\*|<br\s*/?>|<sup>.*?</sup>|\s+', ' ', str(s or ''), flags=re.I).strip().casefold()


def kaynakta(deger, kaynak):
    """deger kaynakta birebir (biçim işaretleri ve boşluk farkı yok sayılarak) geçiyor mu."""
    if deger in (None, ''):
        return True
    return _karsilastir(deger) in _karsilastir(kaynak)


def kanitta(deger, kanit):
    """Değer kanıtta birebir ya da kanıtın atıf işaretleri temizlenmiş halinde geçiyor mu (kanıt değiştirilmez)."""
    return kaynakta(deger, kanit) or kaynakta(deger, I.atif_temizle(kanit))


_ETIKET = {'OR': r'\ba?OR\b|odds', 'HR': r'\ba?HR\b|hazard', 'RR': r'\bRR\b|relative risk|risk ratio',
           'IRR': r'\bIRR\b|incidence rate ratio', 'AUC': r'\bAUC\b|area under|c-statistic|\bROC\b'}


def etki_etiketi_destekli(etki, kanit, sayfa_metni, kanit_turu):
    """Oran türü etki ölçüsünün etiketi kanıtta (tabloda: sayfada, başlık satırında) geçiyor mu."""
    desen = _ETIKET.get(etki)
    if not desen:
        return True
    return bool(re.search(desen, kanit if kanit_turu != 'tablo' else sayfa_metni, re.I))


def _sayi_anahtari(s):
    s = re.sub(r'\*\*|__|<sup>.*?</sup>|<br\s*/?>', '', str(s or ''), flags=re.I)
    return re.sub(r'[\s=]', '', s).replace('−', '-').replace('–', '-').casefold()


def _kelimeler(s):
    return {w for w in re.findall(r'[a-z0-9%]+', _karsilastir(s)) if len(w) > 1}


def _kelime_konumlari(ifade, metin):
    """ifade metinde (sözcük sınırıyla, büyük / küçük harf duyarsız) geçtiği başlangıç konumları."""
    ifade = _bosluk(ifade)
    if not ifade:
        return []
    return [m.start() for m in re.finditer(rf'(?<!\w){re.escape(ifade)}(?!\w)', metin, re.I)]


class Onbellek:
    """İş parçacığı güvenli JSONL önbellek (anahtar = sha256(model, istem, payload))."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.data, self.kilit = {}, threading.Lock()
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding='utf-8').splitlines():
                if line.strip():
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue                          # yarıda kesilmiş son satır: yok sayılır, görev yeniden çalışır
                    self.data[row['anahtar']] = row['findings']

    @staticmethod
    def anahtar(model, system, payload):
        raw = json.dumps([model, system, payload], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def get(self, key):
        return self.data.get(key)

    def put(self, key, findings):
        with self.kilit:
            self.data[key] = findings
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open('a', encoding='utf-8') as f:
                    f.write(json.dumps({'anahtar': key, 'findings': findings}, ensure_ascii=False) + '\n')


class Butce:
    def __init__(self, en_fazla):
        self.kalan, self.kilit = en_fazla, threading.Lock()

    def al(self):
        with self.kilit:
            if self.kalan <= 0:
                return False
            self.kalan -= 1
            return True


# ---------------------------------------------------------------------------
# Görev planı (retrieval + ek bağlam)
# ---------------------------------------------------------------------------

def _varsayilan_arama(sorgu, chunks, k):
    from src.retrieval import hybrid_search
    return hybrid_search(sorgu, chunks, top_k=k, candidate_k=max(20, 2 * k))


def eski_retrieval_isabetleri(document_id, processing_version, chunk_sayisi, top_k=TOP_K, kok=ESKI_RAG_KOK):
    """Önceki rag_klinik_cikarim çalıştırmalarından güvenle kullanılabilir isabetler: {sorgu: [sayfa]}.
    Koşul: aynı belge kimliği, aynı PDF işleme sürümü, aynı chunk sayısı, aynı top_k ve sorgu metni SONUC_SORGULARI'nda
    birebir var. LLM yanıtı ya da kayıt kullanılmaz (yalnız sayfa seçimi)."""
    out = {}
    for f in sorted(Path(kok).glob('*/*/calistirma.json')):
        try:
            c = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if (c.get('document_id') != document_id or c.get('processing_version') != processing_version
                or c.get('chunk_sayisi') != chunk_sayisi or c.get('top_k') != top_k):
            continue
        for hit in c.get('retrieval_isabetleri') or []:
            if hit.get('sorgu') in SONUC_SORGULARI:
                out.setdefault(hit['sorgu'], set()).add(hit['sayfa'])
    return {k: sorted(v) for k, v in out.items()}


def sonuc_tablolu_sayfalar(pages):
    return {n for n, t in pages.items() if any(I.ayristir_tablo(b) for b in I.tablo_bloklari(t))}


# Genel klinik sonuç / iddia ipuçları (dil düzeyinde; makaleye özel değil). Retrieval top-k literatür ve tartışma
# sayfalarındaki iddiaları kaçırıyordu (neden analizi: eşleşmeyen metin referanslarının yarısından fazlası); bu yüzden
# ipucu taşıyan her gövde sayfası (kaynakça hariç) görev olur, retrieval ek bağlam ve sayfa sırası için kalır.
_SONUC_IPUCU = re.compile(
    r'\b(?:associat\w*|risk\w*|predict\w*|reduc\w*|increas\w*|decreas\w*|improv\w*|mortality|survival|'
    r'significan\w*|odds|hazard|incidence|prevalence|outcomes?|benefit\w*|efficac\w*|effective\w*|recommend\w*|'
    r'sensitivity|specificity)\b|\bp\s*[<=>≤≥]', re.I)


def sonuc_ipuclu_sayfalar(pages, en_az=2):
    """En az en_az farklı yerde genel sonuç / iddia ipucu geçen sayfalar."""
    return {n for n, t in pages.items() if len(_SONUC_IPUCU.findall(t or '')) >= en_az}


def tablo_sayfalari(pages):
    """Markdown tablosu algılanan bütün sayfalar (etki sütunu ya da ipucu sözcüğü aranmaz)."""
    return {n for n, t in pages.items() if I.tablo_bloklari(t)}


def gorev_plani(pages, chunks, *, arama=None, yeniden_sirala=None, top_k=TOP_K, ek_k=EK_BAGLAM_K, haric=(),
                hazir_isabetler=None, govde_sayfalari=True, tum_tablo_sayfalari=False):
    """[{'sayfa', 'page_excerpt', 'ek_baglam'}] ve retrieval kaydı. hazir_isabetler: {sorgu: [sayfa]} (yeniden kullanım).
    govde_sayfalari: retrieval'a ek olarak sonuç ipucu taşıyan bütün gövde sayfaları.
    tum_tablo_sayfalari: tablo algılanan her sayfa görev olur (kaynakça sayfası dışlaması tabloyu dışlamaz)."""
    from src.pilot_auto_extract import split_page
    arama = arama or _varsayilan_arama
    hazir_isabetler = hazir_isabetler or {}
    secilen, kayit = set(), {'yeniden_kullanilan_sorgu': [], 'hesaplanan_sorgu': []}
    for sorgu in SONUC_SORGULARI:
        if sorgu in hazir_isabetler:
            secilen.update(hazir_isabetler[sorgu])
            kayit['yeniden_kullanilan_sorgu'].append(sorgu)
            continue
        kayit['hesaplanan_sorgu'].append(sorgu)
        for hit in arama(sorgu, chunks, top_k):
            secilen.add(hit['page_number'])
    kayit['retrieval_sayfalari'] = sorted(p for p in secilen if p in pages and p not in set(haric))
    secilen |= sonuc_tablolu_sayfalar(pages)
    if govde_sayfalari:
        secilen |= sonuc_ipuclu_sayfalar(pages)
    secilen = {p for p in secilen if p in pages and p not in set(haric)}
    if tum_tablo_sayfalari:
        ts = tablo_sayfalari(pages)
        kayit['tablo_sayfalari'] = sorted(ts)
        kayit['yalniz_tablo_icin_eklenen'] = sorted(ts - secilen)
        secilen |= ts
    gorevler = []
    for sayfa in sorted(secilen):
        for parca in split_page(pages[sayfa], limit=SPLIT_LIMIT):
            gorevler.append({'sayfa': sayfa, 'page_excerpt': parca,
                             'ek_baglam': ek_baglam(parca, sayfa, chunks, arama, yeniden_sirala, ek_k)})
    kayit['sayfalar'] = sorted(secilen)
    return gorevler, kayit


def _tablo_metinleri(t, pages):
    bolgeler = sorted({(s['sayfa'], s['bas'], s['son']) for s in t['segmentler']})
    return [(sayfa, '\n'.join((pages[sayfa] or '').splitlines()[bas:son])) for sayfa, bas, son in bolgeler]


def tablo_gorevleri(envanter, gorevler, pages, chunks, *, arama=None, yeniden_sirala=None, ek_k=EK_BAGLAM_K):
    """Bir sayfa görevine bütünüyle sığmayan mantıksal tablo (sayfadan taşan ya da sayfa bölmesiyle kesilen) için
    tablo kapsamlı görev: başlık + bütün parçalar + dipnotlar, tek görevde. Bütünüyle bir görevde olan tablo için ek
    görev yok (önbellekteki sayfa görevleri değişmez)."""
    from src.pilot_auto_extract import split_page
    arama = arama or _varsayilan_arama
    out = []
    for t in envanter:
        metinler = _tablo_metinleri(t, pages)
        if any(all(m in g['page_excerpt'] for _, m in metinler) for g in gorevler if g.get('tur') != 'tablo'):
            continue
        govde = '\n'.join([t.get('baslik') or ''] + [m for _, m in metinler] + list(t['dipnotlar']['ham'])).strip()
        sayfa = metinler[0][0]
        for parca in split_page(govde, limit=SPLIT_LIMIT):
            out.append({'sayfa': sayfa, 'page_excerpt': parca, 'tur': 'tablo', 'tablo_id': t['tablo_id'],
                        'sayfalar': sorted({s for s, _ in metinler}),
                        'ek_baglam': ek_baglam(parca, sayfa, chunks, arama, yeniden_sirala, ek_k)})
    return out


def ek_baglam(parca, sayfa, chunks, arama, yeniden_sirala=None, k=EK_BAGLAM_K):
    """Aynı belgenin başka sayfalarından bağlam: istatistik yöntemi, kısaltmalar, parçadaki tablo başlıklarına atıf."""
    diger = [c for c in chunks if c.get('page_number') != sayfa and c.get('text')]
    if not diger or k <= 0:
        return []
    sorgular = list(EK_BAGLAM_SORGULARI)
    sorgular += [b['baslik_metni'] for b in I.tablo_bloklari(parca) if b.get('baslik_metni')]
    secilen, gorulen = [], set()
    for sorgu in sorgular:
        adaylar = arama(sorgu, diger, max(k, 5))
        if yeniden_sirala:
            adaylar = yeniden_sirala(sorgu, adaylar, k)
        for c in adaylar[:k]:
            anahtar = (c.get('page_number'), c.get('chunk_index'), c.get('text', '')[:50])
            if anahtar not in gorulen:
                gorulen.add(anahtar)
                secilen.append({'sayfa': c.get('page_number'), 'metin': c['text'][:EK_BAGLAM_KARAKTER]})
    return secilen[:2 * k]


def istek(gorev):
    return SONUC_SYSTEM, {'sayfa': gorev['sayfa'], 'page_excerpt': gorev['page_excerpt'],
                          'ek_baglam': gorev['ek_baglam']}


# ---------------------------------------------------------------------------
# Birleştirme: LLM kaydı + deterministik ayrıştırıcı (uyum denetimli)
# ---------------------------------------------------------------------------

def _llm_etki(deger):
    if not deger:
        return None
    return LLM_ETKI.get(str(deger).strip().casefold(), 'DIGER')


def analiz_destekli(analiz, sayfa_metni, gorev=None):
    """LLM'in analiz türü yalnız sayfada ya da ek bağlamda açık ipucu varsa kabul edilir."""
    if analiz not in ANALIZ:
        return False
    metinler = [sayfa_metni] + [e.get('metin', '') for e in (gorev or {}).get('ek_baglam') or []]
    return any(d.search(t or '') for ad, d in I._ANALIZ if ad == analiz for t in metinler)


def _tablo_satiri(kanit, sayfa_metni):
    hedef = _karsilastir(kanit)
    for blok in I.tablo_bloklari(sayfa_metni):
        for ham, _ in blok['satirlar']:
            if _karsilastir(ham) == hedef:
                return blok, ham
    return None, None


def _yerel(oge, kanit):
    if 'yerel_bas' in oge:
        return kanit[oge['yerel_bas']:oge['son']]
    return ' '.join(str(oge.get(a) or '') for a in ('etken', 'olcu', 'karsilastirma', 'etiket'))


def uyumlu(f, oge, ayr, kanit):
    """LLM bulgusu f ile ayrıştırıcı öğesi uyumlu mu: (bool, gerekçe). Yalnız yakınlığa değil, ölçü / analiz /
    karşılaştırma ve etken / grup / karşılaştırmanın öğenin kendi bölgesinde geçmesine bakar."""
    etki = _llm_etki(f.get('etki_turu'))
    if etki not in (None, 'DIGER') and oge.get('etki') not in (None, etki):
        return False, 'etki_olcusu'
    if f.get('analiz') in ANALIZ and oge.get('analiz') in ANALIZ and f['analiz'] != oge['analiz']:
        return False, 'analiz_turu'
    if f.get('karsilastirma') and oge.get('karsilastirma') and not (
            _kelimeler(f['karsilastirma']) & _kelimeler(oge['karsilastirma'])):
        return False, 'karsilastirma'
    if f.get('olcut_en') and oge.get('olcu') and oge.get('etki') in I.TANISAL + ('CUTOFF',):
        pass                                             # tanısal ölçü adı LLM'de sonuç ölçütü olarak yazılmış olabilir
    yerel = _yerel(oge, kanit)
    for alan in ('etken', 'hasta_grubu', 'karsilastirma'):
        deger = f.get(alan)
        if not deger:
            continue
        if 'yerel_bas' in oge:
            # Metin: ifade kanıtta bir başka öğenin bölgesinde geçiyor, bu öğenin bölgesinde geçmiyorsa uyumsuz.
            if not _kelime_konumlari(deger, kanit):
                continue
            bu = bool(_kelime_konumlari(deger, yerel))
            baska = any(_kelime_konumlari(deger, _yerel(o, kanit)) for o in ayr if o is not oge)
            if not bu and baska:
                return False, f'{alan}_baska_ogede'
        elif alan == 'etken':
            # Tablo: etken satır / test adıyla örtüşmeli; başka bir öğenin etkeniyle daha iyi örtüşüyorsa uyumsuz.
            bu = len(_kelimeler(deger) & _kelimeler(oge.get('etken')))
            en_iyi = max((len(_kelimeler(deger) & _kelimeler(o.get('etken'))) for o in ayr), default=0)
            if en_iyi and bu < en_iyi:
                return False, 'etken_baska_satirda'
    return True, None


def _eslestir(f, ayr, kanit):
    """(indeks | None, durum). durum: 'eslesti' / 'uyumsuz' (değer eşit ama uyumsuz) / 'deger_yok' / 'belirsiz'."""
    if not ayr:
        return None, 'ayristirici_yok'
    d = _sayi_anahtari(f.get('deger'))
    if d:
        esit = [i for i, a in enumerate(ayr) if _sayi_anahtari(a['deger']) == d]
        if not esit:
            return None, 'deger_yok'
        uygun = [i for i in esit if uyumlu(f, ayr[i], ayr, kanit)[0]]
        if not uygun:
            return None, 'uyumsuz'
    else:
        uygun = [i for i in range(len(ayr)) if uyumlu(f, ayr[i], ayr, kanit)[0]]
    if len(uygun) == 1:
        return uygun[0], 'eslesti'
    hedef = _kelimeler(f"{f.get('etken') or ''} {f.get('olcut_en') or ''} {f.get('hasta_grubu') or ''}")
    puan = sorted(((len(hedef & _kelimeler(_yerel(ayr[i], kanit))), i) for i in uygun), reverse=True)
    if puan and puan[0][0] > 0 and (len(puan) == 1 or puan[0][0] > puan[1][0]):
        return puan[0][1], 'eslesti'
    return None, 'belirsiz'


def _ek_listesi(deger):
    if not deger:
        return []
    parcalar = deger if isinstance(deger, list) else re.split(r'\s*[;,]\s*(?=[A-Za-z])', str(deger))
    return [_bosluk(p) for p in parcalar if _bosluk(p)]


def _ek_kanitta(ek, kanit):
    sayilar = re.findall(rf'{I.SAYI}', ek)
    return bool(sayilar) and all(kaynakta(s, kanit) for s in sayilar)


def _kayit(makale_id, belge, sayfa, kanit_turu, kanit, *, etken=None, olcut_en=None, olcu=None, grup=None,
           karsilastirma=None, analiz=None, etki=None, deger=None, ci95=None, p=None, ek=None, yon=None,
           baglam='çalışma bulgusu', kaynak='ayristirici', tablo=None):
    if etki == 'NITEL':
        deger = None                                     # niteliksel sonuç: ifade kanıtta, deger NULL
    deger, ci95, p = I.atif_temizle(deger), I.atif_temizle(ci95, koseli=False), I.atif_temizle(p, koseli=False)
    k = {'makale_id': makale_id, 'document_id': belge, 'sayfa': sayfa, 'kanit_turu': kanit_turu,
         'kanit_cumle': kanit, 'etken': etken, 'olcut_en': olcut_en, 'olcu': olcu, 'hasta_grubu': grup,
         'karsilastirma': karsilastirma, 'analiz': analiz, 'etki_kodu': etki,
         'etki_turu': I.ETKI_SEMA.get(etki) if etki else None, 'deger': deger, 'ci95': ci95, 'p': p,
         'ek_istatistik': list(ek or []), 'yon': yon, 'baglam': baglam, 'kaynak': kaynak, 'tablo': tablo,
         'olcut': None, 'hastalik_id': None, 'tani_id': None, 'tedavi_id': None}
    k['olcut_en_birlesik'] = olcut_ingilizce(k)
    return k


def olcut_ingilizce(k):
    """İzlenebilirlik ve ayrıştırıcı modunda yedek: İngilizce bileşenlerden olcut."""
    temel = ' → '.join(dict.fromkeys(_bosluk(p) for p in (k.get('etken'), k.get('olcut_en')) if p))
    if k.get('olcu') and k['olcu'].casefold() not in temel.casefold():
        temel = f"{temel} – {k['olcu']}" if temel else k['olcu']
    temel = temel or _bosluk(k.get('tablo'))
    ekler = [f"group: {k['hasta_grubu']}" if k.get('hasta_grubu') else None, k.get('analiz'),
             f"vs {k['karsilastirma']}" if k.get('karsilastirma') else None, ', '.join(k.get('ek_istatistik') or [])]
    return ' – '.join([temel] + [e for e in ekler if e])[:SUTUN_SINIRI['olcut']] or None


def _yerel_yon(kanit, oge):
    if oge.get('etki') == 'NITEL':
        return I.nitel_yon(oge['deger'], oge.get('olcu'))
    if 'bas' in oge:
        bas = max(0, kanit.rfind(';', 0, oge['bas']) + 1, oge.get('yerel_bas', 0))
        return I.yon_belirle(kanit[bas:oge['son']])
    return None


def ayristirici_ogeleri(kanit, kanit_turu, sayfa_metni):
    if kanit_turu == 'tablo' or kanit.strip().startswith('|'):
        blok, ham = _tablo_satiri(kanit, sayfa_metni)
        if blok is None:
            return 'tablo', None, []
        return 'tablo', blok, [o for o in I.ayristir_tablo(blok) if o['satir'].split('\n')[0] == ham]
    return 'metin', None, I.ayristir_metin(kanit)


def birlestir(gorev, findings, sayfa_metni, makale_id, belge, yedek=False):
    """(kayıtlar, ret). LLM bulguları + ayrıştırıcı + görev sayfasındaki klinik sonuç tablolarının tüm satırları.
    yedek (tablo modu): LLM kaydına bağlanan ayrıştırıcı öğesinin kendi kaydı '_ayristirici_yedek' olarak saklanır
    (kayıt alanları değişmez); LLM kaydı doğrulamada düşerse hücrenin yedeği olur."""
    kayitlar, ret = [], []
    islenen_satirlar = set()
    sayfa = gorev['sayfa']
    gruplar = {}
    for f in findings if isinstance(findings, list) else []:
        if not isinstance(f, dict) or not isinstance(f.get('kanit_cumle'), str) or not f['kanit_cumle'].strip():
            ret.append({'sayfa': sayfa, 'neden': 'kanit_yok', 'kayit': f})
            continue
        if not kaynakta(f['kanit_cumle'], gorev['page_excerpt']):
            ret.append({'sayfa': sayfa, 'neden': 'kanit_gorev_sayfasinda_yok', 'kayit': f})
            continue
        gruplar.setdefault(_karsilastir(f['kanit_cumle']), []).append(f)
    for _, grup in gruplar.items():
        kanit = grup[0]['kanit_cumle'].strip()
        tur, blok, ayr = ayristirici_ogeleri(kanit, grup[0].get('kanit_turu'), sayfa_metni)
        if tur == 'tablo' and blok is not None:
            islenen_satirlar.add(_karsilastir(kanit))
        kullanilan = set()
        baglam = BAGLAM_KODU.get(grup[0].get('baglam'), 'çalışma bulgusu')
        for f in grup:
            serbest = [j for j in range(len(ayr)) if j not in kullanilan]
            yerel_i, durum = _eslestir(f, [ayr[j] for j in serbest], kanit)
            i = serbest[yerel_i] if yerel_i is not None else None
            oge = ayr[i] if i is not None else None
            if oge is not None:
                kullanilan.add(i)
            kayit_kaniti = oge['satir'] if oge is not None and tur == 'tablo' else kanit   # bağlı P satırı dahil
            etken = f.get('etken') if kaynakta(f.get('etken'), kanit) or tur == 'tablo' else None
            olcut_en = f.get('olcut_en') if kaynakta(f.get('olcut_en'), sayfa_metni) else None
            grup_adi = f.get('hasta_grubu') if kaynakta(f.get('hasta_grubu'), sayfa_metni) else None
            karsi = f.get('karsilastirma') if kaynakta(f.get('karsilastirma'), sayfa_metni) else None
            if oge is not None:
                etki, deger, ci95, p = oge['etki'], oge['deger'], oge['ci95'], oge['p']
                analiz = oge['analiz'] or (f.get('analiz') if analiz_destekli(f.get('analiz'), sayfa_metni, gorev)
                                           else None)
                ek = list(oge.get('ek') or [])
                ek += [e for e in _ek_listesi(f.get('ek_istatistik')) if e not in ek and _ek_kanitta(e, kayit_kaniti)]
                karsi = karsi or oge.get('karsilastirma')
                kaynak_turu = 'llm+ayristirici'
            elif ayr and durum in ('uyumsuz', 'deger_yok', 'belirsiz') and f.get('deger'):
                etki = deger = ci95 = p = analiz = None             # bağlanamayan değer: NULL (yakınlığa güvenilmez)
                ek = []
                kaynak_turu = 'llm_uyumsuz_deger_null'
            else:
                etki = _llm_etki(f.get('etki_turu'))
                deger = f.get('deger') if kanitta(f.get('deger'), kanit) else None
                ci95 = f.get('ci95') if kanitta(f.get('ci95'), kanit) else None
                p = f.get('p') if I.p_kaynakta(f.get('p'), kanit) else None
                analiz = f.get('analiz') if analiz_destekli(f.get('analiz'), sayfa_metni, gorev) else None
                if etki not in (None, 'NITEL', 'DIGER') and not etki_etiketi_destekli(etki, kanit, sayfa_metni, tur):
                    etki = None                          # etiket kaynakta yok: etki türü yorumlanmaz
                ek = [e for e in _ek_listesi(f.get('ek_istatistik')) if _ek_kanitta(e, kanit)]
                etki = etki if (deger or etki == 'NITEL') else None
                kaynak_turu = 'llm'
            yon = None
            yon_ifadesi = f.get('yon_ifadesi') if f.get('yon_ifadesi') and kaynakta(f['yon_ifadesi'], kanit) else None
            if yon_ifadesi:
                yon = I.yon_belirle(f"{yon_ifadesi} {olcut_en or ''}")
            if yon is None and oge is not None:
                yon = _yerel_yon(kanit, oge)
            kayitlar.append(_kayit(makale_id, belge, sayfa, tur, kayit_kaniti, etken=etken, olcut_en=olcut_en,
                                   olcu=oge.get('olcu') if oge else None, grup=grup_adi, karsilastirma=karsi,
                                   analiz=analiz, etki=etki, deger=deger, ci95=ci95, p=p, ek=ek, yon=yon,
                                   baglam=baglam, kaynak=kaynak_turu,
                                   tablo=blok.get('baslik_metni') if blok else None))
            if yedek and oge is not None and tur == 'tablo':
                kayitlar[-1]['_ayristirici_yedek'] = _ayristirici_kaydi(makale_id, belge, sayfa, tur, oge['satir'],
                                                                        oge, baglam)
        for j, oge in enumerate(ayr):
            if j not in kullanilan:
                kayitlar.append(_ayristirici_kaydi(makale_id, belge, sayfa, tur,
                                                   oge['satir'] if tur == 'tablo' else kanit, oge, baglam))
    for blok in I.tablo_bloklari(gorev['page_excerpt']):
        for oge in I.ayristir_tablo(blok):
            if (_karsilastir(oge['satir'].split('\n')[0]) in islenen_satirlar
                    or not kaynakta(oge['satir'], sayfa_metni)):
                continue
            kayitlar.append(_ayristirici_kaydi(makale_id, belge, sayfa, 'tablo', oge['satir'], oge,
                                               'çalışma bulgusu'))
    return kayitlar, ret


def _ayristirici_kaydi(makale_id, belge, sayfa, tur, kanit, oge, baglam):
    etken = oge.get('etken') or oge.get('etiket')
    baslik = re.sub(r'^\W*t\s*a\s*b\s*l\s*e\s*[\dIVX]+\s*[.:]?\s*', '', oge.get('tablo') or '', flags=re.I) or None
    return _kayit(makale_id, belge, sayfa, tur, kanit, etken=etken, olcu=oge.get('olcu'),
                  olcut_en=baslik if tur == 'tablo' and not oge.get('olcu') else None,
                  karsilastirma=oge.get('karsilastirma'), analiz=oge.get('analiz'), etki=oge.get('etki'),
                  deger=oge.get('deger'), ci95=oge.get('ci95'), p=oge.get('p'), ek=oge.get('ek'),
                  yon=_yerel_yon(kanit, oge), baglam=baglam, kaynak='ayristirici', tablo=oge.get('tablo'))


# ---------------------------------------------------------------------------
# Tablo uzlaştırması (hücre çapalı; src.tablo_yapisi)
# ---------------------------------------------------------------------------

def _hucre_ozeti(capa):
    if not capa:
        return None
    return {'tablo_id': capa.get('tablo_id'), 'durum': capa.get('durum'),
            'deger': (capa.get('deger') or {}).get('anahtar'), 'p': (capa.get('p') or {}).get('anahtar'),
            'ci': (capa.get('ci') or {}).get('anahtar'), 'deger_adaylari': capa.get('deger_adaylari') or []}


def _ana_hucre(k):
    """Kaydın temsil ettiği hücre parçası: değer hücresi; değersiz (yalnız p) kayıtta p hücresi. Parça ';' ile ayrılmış
    alt değerler taşıyorsa ("54.7 (GP); 61 (EMS)": aynı hücrede iki alt grup) kimliğe değerin alt dilim sırası eklenir:
    farklı alt değerler birbirinin yedeği sayılmaz."""
    capa = (k or {}).get('_capa')
    if not capa:
        return None
    h = capa.get('deger') or (capa.get('p') if capa.get('durum') == 'degersiz' else None)
    if not h:
        return None
    anahtar = tuple(h['anahtar'])
    dilimler = str(h.get('metin') or '').split(';')
    if capa.get('deger') and len(dilimler) > 1:
        from src import tablo_yapisi as Y
        ilk = Y.sayilar(k.get('deger'))[:1]
        sira = [i for i, d in enumerate(dilimler) if ilk and Y.sayilar(d)[:1] == ilk]
        if len(sira) == 1:
            anahtar += (sira[0],)
    return anahtar


def _ek_hucreler(k):
    """Kaydın p / GA olarak kullandığı hücre parçaları (değer hücresi dışında)."""
    capa = (k or {}).get('_capa') or {}
    return {tuple(capa[a]['anahtar']) for a in ('p', 'ci') if capa.get(a)}


def tablo_kaydini_isle(k, envanter):
    """Tablo denetimi + hücre çapası + bilgi sınıfı + tablo bölümü + literatür bağlamı (kayıt üzerinde). Dönüş: ihlal
    listesi."""
    from src import tablo_yapisi as Y
    ihlal, capa = Y.tablo_denetimi(k, envanter)
    if capa is None:
        return ihlal
    k['_capa'] = capa
    k['hucre'] = _hucre_ozeti(capa)
    t = next((x for x in envanter if x['tablo_id'] == capa.get('tablo_id')), None)
    h = capa.get('deger') or capa.get('p')
    if not k.get('bilgi_sinifi'):
        k['bilgi_sinifi'] = Y.bilgi_sinifi(t, h)
    if k.get('bilgi_sinifi') in Y.SONLANIM_DISI and not k.get('degisken_turu') and h is not None:
        k['degisken_turu'] = Y.degisken_turu(h['satir_etiketi'], h['bolum'])
    bulundu, bolum = Y.satir_bolumu(envanter, k.get('kanit_cumle'))
    if bulundu:
        k['tablo_bolumu'] = bolum
    return ihlal + literatur_baglami(k)


def kaynak_calismasi(kanit):
    """Kanıt satırının (tablo satırı) hücrelerinden biri alıntılanan bir çalışmanın kimliği mi ('TRIAL-1,<sup>12</sup>2005',
    'Smith et al,<sup>7</sup>2006'): rag_tablo_ozel.parse_study ile. Etiket ya da None."""
    from src import rag_tablo_ozel as O
    ilk = str(kanit or '').split('\n')[0].strip()
    if not ilk.startswith('|'):
        return None
    for hucre in ilk.strip('|').split('|'):
        s = O.parse_study(hucre)
        if s:
            return s['etiket']
    return None


def literatur_baglami(k):
    """Yapısal tablo kaydının bilgi sınıfı 'literatur_ozeti' ise (yapısal model tabloyu çalışma özeti tablosu olarak
    tanıdı) bulgu derlemenin kendi çalışma bulgusu değil, alıntılanan çalışmanındır: kaynak alıntılanan çalışmayı açıkça
    gösteriyorsa (yapısal modelin kaynak_calisma alanı ya da kanıt satırındaki çalışma kimliği hücresi) baglam
    'çalışma bulgusu' -> 'literatür'. Gösteremiyorsa kayıt aktarılmaz ('literatur_kaynagi_dogrulanamadi'). Diğer bağlam
    değerlerine (öneri, yöntem, dışlama) dokunulmaz. Dönüş: ihlal listesi."""
    if k.get('bilgi_sinifi') != 'literatur_ozeti' or (k.get('baglam') or 'çalışma bulgusu') != 'çalışma bulgusu':
        return []
    if k.get('kaynak_calisma') or kaynak_calismasi(k.get('kanit_cumle')):
        k['baglam'] = 'literatür'
        return []
    return ['literatur_kaynagi_dogrulanamadi']


# Bir yöntemin (çoğunlukla tanı testinin) bir şeyi değerlendirme / saptama yeteneği klinik sonuç ölçütü değildir:
# 'capability to assess differential diagnoses' sonuc tablosuna girmez, yönü de sonuç yönü sayılmaz.
_YONTEM_YETENEGI = re.compile(
    r'^\s*(?:the\s+)?(?:capabilit(?:y|ies)|abilit(?:y|ies)|capacity|potential|feasibility|usefulness)\s+'
    r'(?:of\s+[^,;]{1,60}?\s+)?(?:to|for|in)\s+(?:assess|evaluat|detect|diagnos|identif|visuali[sz]|exclu|'
    r'rul(?:e|ing)\s+out|determin|characteri[sz]|differentiat|distinguish|imag|measur|screen)', re.I)


def sonuc_uygunluk_hatalari(k):
    """Kaydın sonuc tablosuna uygunluğu (deterministik; makaleye / satıra özel kural yok). Değeri, p'si ve GA'sı olmayan
    niteliksel kayıtta ölçüt bir yöntemin yeteneğiyse ('capability to assess …') -> 'yontem_yetenegi_sonuc_degil'."""
    nitel = not any(k.get(a) for a in ('deger', 'p', 'ci95'))
    if nitel and _YONTEM_YETENEGI.search(str(k.get('olcut_en') or '')):
        return ['yontem_yetenegi_sonuc_degil']
    return []


def yapisal_kayit(a, makale_id, belge_id, baslik=None):
    """Yapısal aday (src.tablo_yapisi) -> sonuc kaydı. Değerler hücreden, adlar satır / sütun / başlıktan birebir."""
    k = _kayit(makale_id, belge_id, a['sayfa'], 'tablo', a['kanit'], etken=a.get('etken'), olcut_en=a.get('olcut_en'),
               olcu=a.get('olcu'), grup=a.get('hasta_grubu'), karsilastirma=a.get('karsilastirma'),
               analiz=a.get('analiz'), etki=a.get('etki'), deger=a.get('deger'), ci95=a.get('ci95'), p=a.get('p'),
               ek=a.get('ek'), yon=None, baglam=a.get('baglam') or 'çalışma bulgusu', kaynak='yapisal', tablo=baslik)
    k.update(bilgi_sinifi=a.get('bilgi_sinifi'), degisken_turu=a.get('degisken_turu'), yapi=a.get('yapi'),
             _sutun=a.get('sutun'))
    if a.get('kaynak_calisma'):
        k['kaynak_calisma'] = a['kaynak_calisma']
    return k


def tablo_uzlastir(kayitlar, envanter, makale_id, belge_id):
    """(seçilen kayıtlar, ret, yedekler, özet). Hücre çapalı uzlaştırma:
    - Her tablo kaydı (LLM, LLM + ayrıştırıcı, ayrıştırıcı) tablo denetiminden geçer; ihlalli kayıt deterministik
      olarak reddedilir (gerekçe 'tablo_denetimi:…'; API yok).
    - Denetimi geçen kayıtların hücreleri 'kapsandı' sayılır. Yapısal model (pilot_tablo / rag_tablo_ozel) kapsanmamış
      her hücre parçası için aday üretir; adaylar da aynı denetimden geçer.
    - Kapsanmış hücrenin yapısal adayı atılmaz: 'yedek' olarak saklanır; o hücrenin kaydı doğrulamada reddedilir ya
      da belirsiz kalırsa yedek doğrulamaya gider (parser'ın doğru kaydı LLM birleştirmesinde kaybolmaz)."""
    secilen, ret = [], []
    kapsanan = {}
    ayristirici_yedek = []
    for k in kayitlar:
        y = k.pop('_ayristirici_yedek', None)
        if y is not None:
            ayristirici_yedek.append(y)
        if k.get('kanit_turu') != 'tablo':
            secilen.append(k)
            continue
        ihlal = tablo_kaydini_isle(k, envanter)
        if ihlal:
            ret.append({'sayfa': k['sayfa'], 'neden': 'tablo_denetimi:' + ';'.join(ihlal), 'kayit': k})
            continue
        secilen.append(k)
        h = _ana_hucre(k)
        if h:
            kapsanan.setdefault(h, []).append(k)
    # Seçilmiş bir kaydın p / GA olarak kullandığı hücre de kapsanmıştır: o hücreyi değer sayan yapısal aday yedektir.
    ek_kapsanan = {x for k in secilen if k.get('kanit_turu') == 'tablo' for x in _ek_hucreler(k)}
    yedekler, eklenen, yapisal_ret = [], 0, 0
    for t in envanter:
        for a in t['adaylar']:
            k = yapisal_kayit(a, makale_id, belge_id, t.get('baslik'))
            ihlal = tablo_kaydini_isle(k, envanter)
            h = _ana_hucre(k)
            if ihlal:
                yapisal_ret += 1
                ret.append({'sayfa': k['sayfa'], 'neden': 'tablo_denetimi:' + ';'.join(ihlal), 'kayit': k})
            elif h in kapsanan or (h and h[:4] in ek_kapsanan):
                k['yedek_hucre'] = list(h)
                yedekler.append(k)
            else:
                secilen.append(k)
                eklenen += 1
                if h:
                    kapsanan.setdefault(h, []).append(k)
    yedek_hucre = {tuple(y['yedek_hucre']) for y in yedekler}
    ayr_yedek = 0
    for y in ayristirici_yedek:
        # Ayrıştırıcının LLM kaydına bağlanmış kendi kaydı: yapısal yedeği olmayan hücre için yedek.
        if tablo_kaydini_isle(y, envanter):
            continue
        h = _ana_hucre(y)
        if h and h in kapsanan and h not in yedek_hucre:
            y['yedek_hucre'] = list(h)
            yedekler.append(y)
            yedek_hucre.add(h)
            ayr_yedek += 1
    ozet = {'tablo_kaydi': sum(k.get('kanit_turu') == 'tablo' for k in kayitlar),
            'ayristirici_yedek': ayr_yedek,
            'tablo_denetimi_ret': len(ret) - yapisal_ret, 'yapisal_aday_eklenen': eklenen,
            'yapisal_aday_yedek': len(yedekler), 'yapisal_aday_ret': yapisal_ret,
            'ret_nedeni': dict(Counter(x for r in ret for x in r['neden'].split(':', 1)[1].split(';')))}
    return secilen, ret, yedekler, ozet


def _json_kaydi(k):
    return {a: v for a, v in k.items() if a not in ('_capa', '_ayristirici_yedek')}


# ---------------------------------------------------------------------------
# Güvenlik doğrulaması ve tekilleştirme
# ---------------------------------------------------------------------------

def dogrula(kayit, sayfa_metni, turkce_zorunlu=True):
    """Hata nedenleri listesi (boşsa kayıt otomatik aktarılabilir)."""
    hatalar = []
    if not kayit.get('makale_id'):
        hatalar.append('makale_id_yok')
    if not kaynakta(kayit['kanit_cumle'], sayfa_metni):
        hatalar.append('kanit_pdf_sayfasinda_yok')
    if kayit.get('deger') and not kanitta(kayit['deger'], kayit['kanit_cumle']):
        hatalar.append('deger_kanitta_yok')
    if kayit.get('p') and not I.p_kaynakta(kayit['p'], kayit['kanit_cumle']):
        hatalar.append('p_kanitta_yok')                  # işleç dahil ('<.001' ile '.001' aynı değildir)
    ci = kayit.get('ci95')
    if ci and not kanitta(ci, kayit['kanit_cumle']):
        uclar = re.split(r'\s*(?:[–−-]|to)\s*', ci)
        if not (len(uclar) == 2 and all(kanitta(u, kayit['kanit_cumle']) for u in uclar)):
            hatalar.append('ci95_kanitta_yok')
    if any(not _ek_kanitta(e, kayit['kanit_cumle']) for e in kayit.get('ek_istatistik') or []):
        hatalar.append('ek_istatistik_kanitta_yok')
    for alan in ('etki_turu', 'yon', 'baglam'):
        h = NS.deger_hatasi('sonuc', alan, kayit.get(alan))
        if h:
            hatalar.append(h)
    if not kayit.get('olcut'):
        if kayit.get('olcut_durumu') == 'bilesen_yok' or not any(kayit.get(a) for a in ('etken', 'olcut_en', 'olcu')):
            hatalar.append('olcut_bileseni_yok')         # ölçüt adı kaynakta yok (çeviri sorunu değil)
        else:
            hatalar.append('olcut_tr_yok' if turkce_zorunlu else 'olcut_yok')
    for alan, sinir in SUTUN_SINIRI.items():
        if kayit.get(alan) and len(str(kayit[alan])) > sinir:
            hatalar.append(f'{alan}_uzun')
    nitel = kayit.get('etki_turu') == 'sayısal değer yok' and kayit.get('etken') and (
        kayit.get('olcut_en') or kayit.get('olcu'))     # niteliksel sonuç: etken + ölçüt adı kaynakta
    if not nitel and not any(kayit.get(a) for a in ('deger', 'p', 'ci95', 'yon')):
        hatalar.append('istatistik_ve_yon_yok')
    return hatalar


def _sonuc_kimligi(k):
    """Aynı sayısal değeri taşısa da farklı klinik sonuçları ayıran kimlik (etken, sonuç ölçütü / ölçü, grup, analiz,
    karşılaştırma, ek istatistikler)."""
    return (_karsilastir(k.get('etken') or ''), _karsilastir(k.get('olcut_en') or k.get('olcu') or ''),
            _karsilastir(k.get('olcu') or ''), _karsilastir(k.get('hasta_grubu') or ''), k.get('analiz'),
            _karsilastir(k.get('karsilastirma') or ''), tuple(_sayi_anahtari(e) for e in k.get('ek_istatistik') or []))


def _hucre_kimligi(k):
    """Tablo modunda değer hücresi (aynı değer farklı hücrede ise ayrı kayıt); diğer modlarda boş (anahtar değişmez)."""
    h = (k.get('hucre') or {}).get('deger')
    return (tuple(h),) if h else ()


def tekil_anahtar(k):
    return (k.get('makale_id'), _karsilastir(k['kanit_cumle']), k.get('etki_turu'), _sayi_anahtari(k.get('deger')),
            _sayi_anahtari(k.get('ci95')), _sayi_anahtari(k.get('p'))) + _sonuc_kimligi(k) + _hucre_kimligi(k)


def tekillestir(kayitlar):
    """Yalnız aynı klinik sonucun kopyaları birleşir (örtüşen görev parçaları, LLM + ayrıştırıcı kopyası). Aynı
    kanıtta aynı değeri taşıyan farklı sonuçlar (farklı etken / ölçüt / grup / analiz / karşılaştırma) ayrı kalır.
    Etkensiz ve ölçütsüz ayrıştırıcı kopyası, aynı istatistiği taşıyan adlandırılmış kayıt varsa atılır."""
    secilen = {}
    for k in kayitlar:
        a = tekil_anahtar(k)
        if a not in secilen or KAYNAK_SIRASI.get(k['kaynak'], 9) < KAYNAK_SIRASI.get(secilen[a]['kaynak'], 9):
            secilen[a] = k
    gruplar = {}
    for k in secilen.values():
        a = (k.get('makale_id'), _karsilastir(k['kanit_cumle']), k.get('etki_turu'), _sayi_anahtari(k.get('deger')),
             _sayi_anahtari(k.get('ci95')), _sayi_anahtari(k.get('p')), k.get('analiz')) + _hucre_kimligi(k)
        gruplar.setdefault(a, []).append(k)
    sonuc = []
    for grup in gruplar.values():
        adli = [k for k in grup if k.get('etken') or k.get('olcut_en') or k.get('olcu')]
        if adli and grup[0].get('deger'):
            sonuc.extend(adli)                           # adsız kopya atılır; adlı (farklı) sonuçlar korunur
        else:
            sonuc.extend(grup)
    return sonuc


# ---------------------------------------------------------------------------
# Çalıştırma (toplu, paralel, devam edebilir)
# ---------------------------------------------------------------------------

def _manifest_oku(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None


def sozluk_kaynagi(yol):
    """Kullanılan sözlük dosyasının kaynağı: {'yol', 'sha256'} (içerik SHA-256'sı); dosya yoksa None."""
    if not yol or not Path(yol).exists():
        return None
    return {'yol': Path(yol).as_posix(), 'sha256': hashlib.sha256(Path(yol).read_bytes()).hexdigest()}


def _atlanabilir(eski, imza, model, sozlukler):
    """Tamamlanmış belge yalnız sürüm, model ve kullanılan sözlükler (yol + içerik SHA-256) aynıysa atlanır."""
    return bool(eski and eski.get('surum') == imza and eski.get('durum') == 'tamam' and eski.get('model') == model
                and eski.get('sozlukler') == sozlukler)


def _json_yaz(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    gecici = path.with_suffix(path.suffix + '.tmp')
    gecici.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    gecici.replace(path)                                  # atomik: yarıda kesilirse eski dosya bozulmaz


# Tamamlama turu: ana görevlerden sonra, sayfada güçlü sonuç ipucu taşıyıp HİÇBİR bulgunun kanıtında geçmeyen cümleler
# (yoğun sayfalarda LLM'in atladıkları) aynı istemle ayrı, odaklı bir görevde yeniden gönderilir. Genel, sayfa / makale
# bağımsız; yalnız kapsanmamış cümle varsa çağrı yapılır. Çıkan kayıtlar aynı doğrulama yolundan geçer.
_GUCLU_IPUCU = re.compile(
    r'\b(?:associat\w*|reduc\w*|increas\w*|decreas\w*|improv\w*|significan\w*|no\s+difference|did\s+not|'
    r'comparable|similar|risk|mortality|benefit\w*|superior|inferior|effective\w*|predict\w*|lower|higher|'
    r'outcomes?|efficacy)\b', re.I)
_CUMLE_SINIRI = re.compile(r'(?<=[.!?])\s+(?=[A-Z\[(<_*])')


def sayfa_cumleleri(metin):
    """Tablo satırları dışındaki cümleler (birebir alt dizgi)."""
    duz = [sat for sat in (metin or '').splitlines() if not sat.strip().startswith('|')]
    out = []
    for paragraf in re.split(r'\n\s*\n', '\n'.join(duz)):
        for c in _CUMLE_SINIRI.split(paragraf.replace('\n', ' ')):
            c = c.strip()
            if len(c) >= 40:
                out.append(c)
    return out


def _kapsaniyor(cumle, kanitlar):
    c = _karsilastir(cumle)
    return any(k and (k[:60] in c or c[:60] in k) for k in kanitlar)


def tamamlama_gorevleri(gorevler, yanitlar, pages):
    """Kapsanmamış güçlü ipuçlu cümlelerden sayfa başına odaklı görevler (ek bağlam ana görevden)."""
    kanitlar = {}
    for g, y in zip(gorevler, yanitlar):
        kanitlar.setdefault(g['sayfa'], []).extend(
            _karsilastir(f.get('kanit_cumle')) for f in (y or []) if isinstance(f, dict) and f.get('kanit_cumle'))
    ek = {}
    for g in gorevler:
        ek.setdefault(g['sayfa'], g.get('ek_baglam') or [])
    out = []
    for sayfa in sorted({g['sayfa'] for g in gorevler}):
        adaylar = [c for c in sayfa_cumleleri(pages.get(sayfa, ''))
                   if len(_GUCLU_IPUCU.findall(c)) >= 1 and not _kapsaniyor(c, kanitlar.get(sayfa, []))]
        metin = ''
        for c in adaylar:
            if len(metin) + len(c) > SPLIT_LIMIT and metin:
                out.append({'sayfa': sayfa, 'page_excerpt': metin.strip(), 'ek_baglam': ek[sayfa], 'tur': 'tamamlama'})
                metin = ''
            metin += c + '\n'
        if metin.strip():
            out.append({'sayfa': sayfa, 'page_excerpt': metin.strip(), 'ek_baglam': ek[sayfa], 'tur': 'tamamlama'})
    return out


def _gorevleri_calistir(gorevler, onbellek, client, model, cagir, *, paralel, butce, yalniz_onbellek):
    """(anahtarlar, eksik indeksler, çağrı sayısı, hatalar)."""
    istekler = [istek(g) for g in gorevler]
    anahtarlar = [Onbellek.anahtar(model, sy, py) for sy, py in istekler]
    cagri, hatalar = 0, []
    bekleyen = [i for i, a in enumerate(anahtarlar) if onbellek.get(a) is None]
    if bekleyen and not yalniz_onbellek:
        cikarim_butcesi = butce or Butce(len(bekleyen))  # verilmemişse yalnız bu görevler kadar
        izinli = [i for i in bekleyen if cikarim_butcesi.al()]
        with ThreadPoolExecutor(max_workers=max(1, paralel)) as havuz:
            isler = {havuz.submit(cagir, client, model, istekler[i][0], istekler[i][1], gorevler[i]['sayfa']): i
                     for i in izinli}
            for fut in as_completed(isler):
                i = isler[fut]
                cagri += 1
                try:
                    onbellek.put(anahtarlar[i], fut.result())
                except Exception as exc:  # noqa: BLE001 - görev bekleyen kalır, sonraki çalıştırmada yeniden denenir
                    hatalar.append({'gorev': i, 'sayfa': gorevler[i]['sayfa'], 'hata': str(exc)[:300]})
    eksik = [i for i, a in enumerate(anahtarlar) if onbellek.get(a) is None]
    return anahtarlar, eksik, cagri, hatalar


def _neden_kategorisi(neden):
    """Ret nedeninin sayılabilir kategorisi (LLM'in serbest metin gerekçesi dışarıda)."""
    parca = neden.split(':')
    if parca[0] in ('dogrulayici_yanlis', 'on_eleme', 'revizyon_deterministik') and len(parca) > 1:
        return f'{parca[0]}:{parca[1]}'
    return parca[0]


BEKLEYEN_NEDENLER = ('dogrulama_yaniti_yok', 'revizyon_yaniti_yok', 'yeniden_dogrulama_yaniti_yok')


def _tablo_gorevi_birlestir(g, yanit, belge):
    """Tablo kapsamlı görevin bulguları kanıtın geçtiği sayfaya göre birleştirilir (kayıt sayfası = kanıt sayfası)."""
    sayfalar = g.get('sayfalar') or [g['sayfa']]
    gruplar = {s: [] for s in sayfalar}
    for f in yanit if isinstance(yanit, list) else []:
        kanit = f.get('kanit_cumle') if isinstance(f, dict) else None
        s = next((s for s in sayfalar if isinstance(kanit, str) and kanit.strip()
                  and kaynakta(kanit, belge['pages'][s])), g['sayfa'])
        gruplar[s].append(f)
    kayitlar, ret = [], []
    for s, fs in gruplar.items():
        ok, bad = birlestir(dict(g, sayfa=s), fs, belge['pages'][s], belge.get('makale_id'), belge['document_id'],
                            yedek=True)
        kayitlar.extend(ok)
        ret.extend(bad)
    return kayitlar, ret


def _tablo_dogrulama_sonrasi(sonuc, envanter, yedekler, belge, cevir, dg, rag_baglam, sonlandir, ozet, onceki_ret=()):
    """Doğrulama sonrası tablo adımları: (1) kabul edilen tablo kayıtları tablo denetiminden yeniden geçer (revizyon
    alanları değiştirmiş olabilir); (2) birincil kaydı reddedilen / belirsiz kalan ve kabul edilmiş başka kaydı olmayan
    hücrenin yapısal yedeği aynı çeviri + deterministik doğrulama + LLM doğrulayıcı yolundan geçer."""
    from src import sonuc_dogrulayici as D

    def denetle(s):
        kabul = []
        for k in s['kabul']:
            ihlal = tablo_kaydini_isle(k, envanter) if k.get('kanit_turu') == 'tablo' else []
            ihlal = ihlal + sonuc_uygunluk_hatalari(k)
            if ihlal:
                s['ret'].append({'kayit': k, 'neden': 'tablo_denetimi_sonrasi:' + ';'.join(ihlal)})
            else:
                kabul.append(k)
        s['kabul'] = kabul
        for x in s['ret'] + s['belirsiz'] + s['bekleyen']:
            k = x.get('kayit')
            if isinstance(k, dict) and k.get('kanit_turu') == 'tablo' and '_capa' not in k:
                tablo_kaydini_isle(k, envanter)
        return s

    sonuc = denetle(sonuc)
    kabul_hucre = {_ana_hucre(k) for k in sonuc['kabul']} - {None}
    kabul_ek = {x for k in sonuc['kabul'] for x in _ek_hucreler(k)}
    basarisiz = [x.get('kayit') for x in list(sonuc['ret']) + list(sonuc['belirsiz']) + list(onceki_ret)]
    basarisiz_hucre = {_ana_hucre(k) for k in basarisiz if isinstance(k, dict)} - {None}
    basarisiz_hucre |= {x for k in basarisiz if isinstance(k, dict) for x in _ek_hucreler(k)}
    # Hücrenin kaydı yanıt beklerken (doğrulama / çeviri önbellekte yok) yedek gönderilmez: önce birincilin sonucu.
    bekleyen_hucre = {_ana_hucre(x.get('kayit')) for x in sonuc['bekleyen'] if isinstance(x.get('kayit'), dict)}
    bekleyen_hucre |= {_ana_hucre(x.get('kayit')) for x in onceki_ret
                       if isinstance(x.get('kayit'), dict) and kayit_durumu(x) == 'bekleyen'}
    secilen = [y for y in yedekler if tuple(y['yedek_hucre']) not in kabul_hucre | kabul_ek | bekleyen_hucre
               and tuple(y['yedek_hucre']) in basarisiz_hucre]
    ozet['yedek_dogrulamaya_giden'] = len(secilen)
    if not secilen:
        return sonuc
    cevir(secilen)
    gecerli = []
    for k in secilen:
        h = [x for x in dogrula(k, belge['pages'][k['sayfa']]) if x != 'olcut_tr_yok']   # çeviri kabulden sonra
        if h:
            sonuc['ret'].append({'kayit': k, 'neden': ';'.join(h)})
        else:
            gecerli.append(k)
    s2 = denetle(D.dogrulama_hatti(gecerli, [], belge['pages'], dg, ek_baglam_fn=rag_baglam, sonlandir=sonlandir))
    for a in ('kabul', 'ret', 'belirsiz', 'bekleyen'):
        sonuc[a] = list(sonuc[a]) + list(s2[a])
    return sonuc


def kayit_durumu(x):
    """Ret / bekleyen girdisinin muhasebe durumu: bekleyen (yanıt ya da çeviri önbellekte yok), belirsiz, ret."""
    neden = str(x.get('neden') or '')
    if neden.split(':')[0] in BEKLEYEN_NEDENLER or 'olcut_tr_yok' in neden:
        return 'bekleyen'
    if neden.startswith(('revizyon_sonrasi_kismen', 'yapisal_hucre_degeri_tartismali')) or \
            'deger_hucresi_belirsiz' in neden:
        return 'belirsiz'
    return 'ret'


def gorev_satirlari(envanter, gorevler, eksik):
    """(yanıtı olan görevlerdeki tablo satırları, yalnız bekleyen görevlerdeki satırlar): satır anahtarı kümeleri."""
    from src import tablo_yapisi as Y
    eksik = set(eksik)
    islenen, bekleyen = set(), set()
    for t in envanter:
        for seg in t['segmentler']:
            for r in seg['satirlar']:
                a = (seg['sayfa'], Y.satir_anahtari(r['ham']))
                icinde = [i for i, g in enumerate(gorevler) if r['ham'] in g['page_excerpt']]
                if any(i not in eksik for i in icinde):
                    islenen.add(a)
                elif icinde:
                    bekleyen.add(a)
    return islenen, bekleyen


def _tablo_ciktilari(klasor, envanter, gorevler, anahtarlar, eksik, onbellek, gecerli, ret, bekleyen, belge,
                     cevirmen, model, ozet, tamamlama_bekleyen):
    """tablo_envanteri.json, tablo_muhasebesi.json, bekleyen_istekler.json; manifest özeti döner."""
    from src import sonuc_dogrulayici as D
    from src import sonuc_olcut_tr as TR
    from src import tablo_yapisi as Y
    durumlu = [(k, 'kabul') for k in gecerli] + [(x['kayit'], kayit_durumu(x)) for x in ret
                                                 if isinstance(x.get('kayit'), dict) and x['kayit'].get('kanit_cumle')]
    islenen, bekleyen_satir = gorev_satirlari(envanter, gorevler, eksik)
    hucreler, muhasebe = Y.hucre_muhasebesi(envanter, durumlu, islenen_satirlar=islenen,
                                            bekleyen_satirlar=bekleyen_satir)
    _json_yaz(klasor / 'tablo_envanteri.json', {'surum': Y.SURUM, 'tablolar': Y.envanter_ozeti(envanter)})
    _json_yaz(klasor / 'tablo_muhasebesi.json', {'surum': Y.SURUM, 'ozet': muhasebe, 'hucreler': hucreler})
    cikarim = []
    for i in eksik:
        system, payload = istek(gorevler[i])
        cikarim.append({'sayfa': gorevler[i]['sayfa'], 'tur': gorevler[i].get('tur', 'sayfa'),
                        'tablo_id': gorevler[i].get('tablo_id'),
                        'girdi_karakter': len(system) + len(json.dumps(payload, ensure_ascii=False))})
    dogrulama, revizyon, ceviri_kayitlari, kosullu_ceviri = [], [], [], []
    for x in ret:
        k = x.get('kayit')
        if not isinstance(k, dict) or kayit_durumu(x) != 'bekleyen' or not k.get('kanit_cumle'):
            continue
        neden = str(x.get('neden'))
        if neden.split(':')[0] in BEKLEYEN_NEDENLER:
            s = D.sinif_duyarli_mi(k)
            g = D.aday_girdisi(k, belge['pages'].get(k.get('sayfa'), ''), sinif=s)
            (revizyon if neden.startswith('revizyon_yaniti_yok') else dogrulama).append(
                {'id': g['id'], 'sayfa': k.get('sayfa'), 'kaynak': k.get('kaynak'), 'kanit_turu': k.get('kanit_turu'),
                 'istem': 'sinif' if s else 'genel', 'bilgi_sinifi': k.get('bilgi_sinifi'),
                 'girdi_karakter': len(json.dumps(g, ensure_ascii=False))})
            kosullu_ceviri.append(k)                     # çeviri yalnız doğrulayıcı kabul ederse istenir
        else:
            ceviri_kayitlari.append(k)                   # doğrulanmış, yalnız Türkçe ölçüt bekliyor
    terimler = cevirmen.eksikler([t for k in ceviri_kayitlari for t in TR.kayit_terimleri(k)], model)
    kosullu = sorted(set(cevirmen.eksikler([t for k in kosullu_ceviri for t in TR.kayit_terimleri(k)], model))
                     - set(terimler))
    _json_yaz(klasor / 'bekleyen_istekler.json', {
        'cikarim': cikarim, 'tamamlama_bekleyen_sayfa': tamamlama_bekleyen, 'dogrulama': dogrulama,
        'revizyon': revizyon, 'ceviri_terimleri': terimler, 'ceviri_terimleri_kosullu': kosullu,
        'sistem_karakter': {'dogrulama': len(D.DOGRULAMA_SYSTEM), 'sinif_dogrulama': len(D.SINIF_SYSTEM),
                            'revizyon': len(D.REVIZYON_SYSTEM), 'ceviri': len(TR.CEVIRI_SYSTEM),
                            'cikarim': len(SONUC_SYSTEM)},
        'paket': {'dogrulama': D.PAKET, 'ceviri': TR.PAKET}})
    return {'surum': Y.SURUM, 'uzlastirma': ozet, 'muhasebe': {a: v for a, v in muhasebe.items() if a != 'tablo'},
            'bekleyen': {'cikarim_gorevi': len(cikarim), 'tamamlama_sayfasi': len(tamamlama_bekleyen),
                         'dogrulama_adayi': len(dogrulama), 'revizyon_adayi': len(revizyon),
                         'ceviri_terimi': len(terimler), 'kosullu_ceviri_terimi': len(kosullu)},
            'tablo_sayisi': len(envanter), 'yapisal_tablo': sum(t['yapi'] != 'belirsiz' for t in envanter)}


def belge_isle(belge, client, model, *, cikti_kok=CIKTI_KOK, mod='rag', paralel=3, butce=None,
               yalniz_onbellek=False, planla=None, cagir=None, cevirmen=None, ceviri_cagir=None, sozluk=None,
               dogrulayici=None, dogrulayici_cagir=None, tamamlama=True, saat=time.monotonic,
               baglanti_sozlugu=None, sozluk_kayit=None, tablo_modu=False, onbellek_kok=None, sozlukler=None):
    """belge: {'document_id', 'pdf', 'makale_id', 'pages': {sayfa: metin}, 'chunks'?}. Manifest döndürür.
    sozlukler: {'ceviri': sozluk_kaynagi(...), 'baglanti': sozluk_kaynagi(...)} -> manifest['sozlukler'] (izlenebilirlik;
    sözlük değişirse tamamlanmış belge atlanmaz).

    mod 'rag': LLM çıkarımı (+ tamamlama turu) + ayrıştırıcı + çeviri + deterministik denetim + LLM klinik doğrulayıcı
    (sonuc_dogrulayici: kabul / tek revizyon / ret / belirsiz). Yalnız kabul edilen kayıtlar kayitlar.json'a yazılır.
    mod 'ayristirici': LLM yok (yanıt boş kabul edilir; çeviri yalnız sabit terim / sözlük / önbellekten).
    planla(belge) -> (görevler, retrieval kaydı); cagir(client, model, system, payload, sayfa) -> findings;
    ceviri_cagir / dogrulayici_cagir(client, model, system, payload) -> findings (test için enjekte).

    tablo_modu (src.tablo_yapisi): tablo algılanan her sayfa görev olur, sayfaya sığmayan tablo için tablo kapsamlı
    görev eklenir, tablo kayıtları hücre çapalı uzlaştırılır ve tablo denetiminden geçer, yapısal model kapsanmamış
    hücreler için aday üretir; hücre muhasebesi (tablo_muhasebesi.json) ve bekleyen istekler (bekleyen_istekler.json)
    yazılır. yalniz_onbellek ile önbellekte olmayan görevler BEKLER (diğerleri işlenir; API çağrısı yapılmaz).
    onbellek_kok: LLM / çeviri / doğrulayıcı önbelleklerinin kökü (varsayılan cikti_kok); ayrı sürüm klasörüne
    yazarken mevcut önbellekler buradan okunur."""
    from src.pilot_auto_extract import request_with_retry
    from src import sonuc_olcut_tr as TR
    cagir = cagir or (lambda c, m, s, p, n: request_with_retry(c, m, s, p, n))
    llm = mod == 'rag'
    klasor = Path(cikti_kok) / mod / belge['document_id']
    onbellek_kok = Path(onbellek_kok or cikti_kok)
    imza = surum_imzasi(mod, tablo_modu)
    manifest_yolu = klasor / 'manifest.json'
    eski = _manifest_oku(manifest_yolu)
    if _atlanabilir(eski, imza, model, sozlukler):
        return {**eski, 'atlandi': True}
    bas = saat()
    onbellek = Onbellek(onbellek_kok / mod / belge['document_id'] / 'llm_onbellek.jsonl')
    planlanan = (planla or (lambda b: gorev_plani(b['pages'], b['chunks'], tum_tablo_sayfalari=tablo_modu)))(belge)
    gorevler, retrieval = planlanan if isinstance(planlanan, tuple) else (planlanan, {})
    envanter = None
    if tablo_modu:
        from src import tablo_yapisi as Y
        envanter = Y.tablo_envanteri(belge['pages'])
        gorevler = list(gorevler) + tablo_gorevleri(envanter, gorevler, belge['pages'], belge.get('chunks') or [])
    calistir = dict(paralel=paralel, butce=butce, yalniz_onbellek=yalniz_onbellek)
    cagri, hatalar, eksik = 0, [], []
    anahtarlar = [None] * len(gorevler)
    tamamlama_sayisi = 0
    tamamlama_bekleyen = []
    if llm:
        anahtarlar, eksik, c, h = _gorevleri_calistir(gorevler, onbellek, client, model, cagir, **calistir)
        cagri, hatalar = cagri + c, hatalar + h
        if tablo_modu and tamamlama:
            # Tamamlama turu yalnız sayfa görevlerinden (tablo görevleri girmez: önbellekteki tamamlama görevleri
            # değişmez); görevi önbellekte olmayan sayfanın tamamlaması o görevle birlikte bekler.
            eksik_kume = set(eksik)
            bekleyen_sayfa = {gorevler[i]['sayfa'] for i in eksik if gorevler[i].get('tur') != 'tablo'}
            temel = [i for i, g in enumerate(gorevler) if g.get('tur') != 'tablo' and i not in eksik_kume
                     and g['sayfa'] not in bekleyen_sayfa]
            ek_gorevler = tamamlama_gorevleri([gorevler[i] for i in temel], [onbellek.get(anahtarlar[i]) for i in temel],
                                              belge['pages'])
            tamamlama_bekleyen = sorted(bekleyen_sayfa)
            tamamlama_sayisi = len(ek_gorevler)
            a2, e2, c, h = _gorevleri_calistir(ek_gorevler, onbellek, client, model, cagir, **calistir)
            cagri, hatalar = cagri + c, hatalar + h
            eksik = eksik + [len(gorevler) + i for i in e2]
            gorevler, anahtarlar = gorevler + ek_gorevler, anahtarlar + a2
        elif not eksik and tamamlama:
            ek_gorevler = tamamlama_gorevleri(gorevler, [onbellek.get(a) for a in anahtarlar], belge['pages'])
            tamamlama_sayisi = len(ek_gorevler)
            a2, e2, c, h = _gorevleri_calistir(ek_gorevler, onbellek, client, model, cagir, **calistir)
            cagri, hatalar = cagri + c, hatalar + h
            gorevler, anahtarlar = gorevler + ek_gorevler, anahtarlar + a2
            eksik = [len(gorevler) - len(ek_gorevler) + i for i in e2]
    manifest = {'document_id': belge['document_id'], 'pdf': belge.get('pdf'), 'makale_id': belge.get('makale_id'),
                'mod': mod, 'surum': imza, 'model': model, 'gorev': len(gorevler),
                'tamamlama_gorevi': tamamlama_sayisi, 'tamamlanan': len(gorevler) - len(eksik), 'api_cagrisi': cagri,
                'ceviri_cagrisi': 0, 'dogrulayici_cagrisi': 0, 'hatalar': hatalar, 'retrieval': retrieval,
                'sozlukler': sozlukler, 'durum': 'yarim'}
    tablo_ozeti, yedekler = {}, []
    if not eksik or tablo_modu:
        kayitlar, ret = [], []
        for g, a in zip(gorevler, anahtarlar):
            yanit = onbellek.get(a) if llm else []
            if yanit is None:
                continue                                  # tablo modu: görev önbellekte yok, bekler
            if g.get('tur') == 'tablo':
                ok, bad = _tablo_gorevi_birlestir(g, yanit, belge)
            else:
                ok, bad = birlestir(g, yanit, belge['pages'][g['sayfa']], belge.get('makale_id'), belge['document_id'],
                                    yedek=tablo_modu)
            kayitlar.extend(ok)
            ret.extend(bad)
        if tablo_modu:
            kayitlar, tablo_ret, yedekler, tablo_ozeti = tablo_uzlastir(kayitlar, envanter, belge.get('makale_id'),
                                                                        belge['document_id'])
            ret.extend(tablo_ret)
        kayitlar = tekillestir(kayitlar)
        cevirmen = cevirmen or TR.Cevirmen(sozluk, onbellek_kok / 'ceviri_onbellek.jsonl')

        # Tablo modu: çeviri API'si LLM doğrulamasından SONRA ve yalnız kabul edilen kayıtlar için çağrılır (reddedilecek
        # kaydın terimi çevrilmez). Doğrulayıcı girdisi Türkçe ölçütü içermez: önbellek anahtarları değişmez.
        ertelenen_ceviri = tablo_modu and llm

        def cevir(ks, api=True):
            terimler = [t for k in ks for t in TR.kayit_terimleri(k)]
            if api and llm and not yalniz_onbellek and cevirmen.eksikler(terimler, model):
                c, h = cevirmen.cevir_toplu(client, model, terimler, butce=butce, cagir=ceviri_cagir)
                manifest['ceviri_cagrisi'] += c
                hatalar.extend({'ceviri': x} for x in h)
            for k in ks:
                k['olcut'], k['olcut_durumu'] = TR.olcut_durumu(k, cevirmen, model)
                if not llm and not k['olcut']:
                    k['olcut'] = k['olcut_en_birlesik']  # parser-only: İngilizce yedek (üretime aktarılmaz)

        cevir(kayitlar, api=not ertelenen_ceviri)
        gecerli = []
        for k in kayitlar:
            h = dogrula(k, belge['pages'][k['sayfa']], turkce_zorunlu=llm)
            if ertelenen_ceviri:
                h = [x for x in h if x != 'olcut_tr_yok']
            if h:
                ret.append({'sayfa': k['sayfa'], 'neden': ';'.join(h), 'kayit': k})
            else:
                gecerli.append(k)
        dogrulama = {}
        bekleyen = []
        ceviri_sonrasi_ret = []                          # kabul edildi, Türkçe ölçüt çevirisi bekliyor
        if llm:
            from src import sonuc_dogrulayici as D
            onarim, kalan_ret = [], []
            for x in ret:
                k = x.get('kayit')
                if (isinstance(k, dict) and 'olcut_en_birlesik' in k and set(x['neden'].split(';')) <= D.ONARILABILIR
                        and kaynakta(k['kanit_cumle'], belge['pages'][k['sayfa']])):
                    onarim.append(k)
                else:
                    kalan_ret.append(x)
            dg = dogrulayici or D.Dogrulayici(onbellek_kok / 'dogrulayici_onbellek.jsonl', model, client=client,
                                              cagir=dogrulayici_cagir, paralel=paralel, butce=butce,
                                              yalniz_onbellek=yalniz_onbellek)
            onceki_cagri = dg.cagri
            chunks = belge.get('chunks') or []

            def rag_baglam(k):
                if not chunks:
                    return []
                return [e['metin'] for e in ek_baglam(k['kanit_cumle'], k['sayfa'], chunks, _varsayilan_arama, None, 2)]

            def sonlandir(ks):
                cevir(ks, api=not ertelenen_ceviri)
                return [(k, [x for x in dogrula(k, belge['pages'][k['sayfa']])
                             if not (ertelenen_ceviri and x == 'olcut_tr_yok')]) for k in ks]

            sonuc = D.dogrulama_hatti(gecerli, onarim, belge['pages'], dg, ek_baglam_fn=rag_baglam,
                                      sonlandir=sonlandir)
            if tablo_modu:
                sonuc = _tablo_dogrulama_sonrasi(sonuc, envanter, yedekler, belge,
                                                 lambda ks: cevir(ks, api=not ertelenen_ceviri), dg, rag_baglam,
                                                 sonlandir, tablo_ozeti, onceki_ret=kalan_ret)
            if ertelenen_ceviri:
                cevir(sonuc['kabul'])                    # yalnız kabul edilenlerin eksik terimleri
                kabul = []
                for k in sonuc['kabul']:
                    h = dogrula(k, belge['pages'][k['sayfa']])
                    if h:
                        ceviri_sonrasi_ret.append({'kayit': k, 'neden': ';'.join(h)})
                    else:
                        kabul.append(k)
                sonuc['kabul'] = kabul
            manifest['dogrulayici_cagrisi'] = dg.cagri - onceki_cagri
            hatalar.extend({'dogrulayici': x} for x in dg.hatalar)
            gecerli = tekillestir(sonuc['kabul'])
            bekleyen = sonuc['bekleyen']
            ret = kalan_ret + [dict(x, sayfa=x['kayit']['sayfa']) for x in sonuc['ret'] + sonuc['belirsiz'] + bekleyen
                               + ceviri_sonrasi_ret]
            dogrulama = {'otomatik_kabul': sum(k['dogrulama']['tur'] == 'otomatik_kabul' for k in gecerli),
                         'revizyonla_kurtarilan': sum(k['dogrulama']['tur'] == 'revizyonla_kurtarildi' for k in gecerli),
                         'reddedilen': len(sonuc['ret']), 'belirsiz': len(sonuc['belirsiz']),
                         'bekleyen': len(bekleyen), 'onarim_adayi': len(onarim),
                         'ret_nedeni': dict(Counter(_neden_kategorisi(x['neden']) for x in sonuc['ret']))}
        ceviri_eksik = [x for x in ret if 'olcut_tr_yok' in x['neden']]
        bilesen_yok = [x for x in ret if 'olcut_bileseni_yok' in x['neden']]
        if baglanti_sozlugu or sozluk:                    # bağlantı: güncel sözlük; çeviri sözlüğünden bağımsız
            from src.sonuc_baglanti import baglantilari_coz
            baglantilari_coz(gecerli, baglanti_sozlugu or sozluk, {belge['document_id']: belge['pages']}, sozluk_kayit)
        if tablo_modu:
            manifest['tablo'] = _tablo_ciktilari(klasor, envanter, gorevler, anahtarlar, eksik, onbellek, gecerli, ret,
                                                 bekleyen, belge, cevirmen, model, tablo_ozeti, tamamlama_bekleyen)
        _json_yaz(klasor / 'kayitlar.json', [_json_kaydi(k) for k in gecerli])
        _json_yaz(klasor / 'reddedilenler.json', [dict(x, kayit=_json_kaydi(x['kayit'])) if isinstance(x.get('kayit'), dict)
                                                  else x for x in ret])
        durum = 'tamam'
        if llm and eksik:
            durum = 'cikarim_bekliyor'
        elif llm and bekleyen:
            durum = 'dogrulama_bekliyor'
        elif llm and ceviri_eksik:
            durum = 'ceviri_bekliyor'
        manifest.update(kayit=len(gecerli), reddedilen=len(ret), ceviri_bekleyen=len(ceviri_eksik),
                        olcut_bileseni_yok=len(bilesen_yok), dogrulama=dogrulama,
                        kaynak_dagilimi=dict(Counter(k['kaynak'] for k in gecerli)), durum=durum)
    manifest['sure_sn'] = round(saat() - bas, 3)
    _json_yaz(manifest_yolu, manifest)
    return manifest


def belge_yukle(pdf_path, makale_eslesme=None, embedder=None):
    """PDF -> belge sözlüğü (sayfalar + chunk'lar). makale_eslesme: {document_id: makale_id}."""
    from src.pilot_clinical import pdf_pages
    from src.rag_klinik_cikarim import build_chunks
    doc, pages = pdf_pages(pdf_path)
    return {'document_id': doc['document_id'], 'pdf': Path(pdf_path).name, 'pages': pages, 'doc': doc,
            'makale_id': (makale_eslesme or {}).get(doc['document_id']), 'chunks': build_chunks(doc, embedder)}


def makale_eslesmesi(path):
    """{document_id: makale_id}: 'belgeler' listesi ([{document_id, makale_id}]) ya da düz sözlük JSON'u."""
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if isinstance(data, dict) and isinstance(data.get('belgeler'), list):
        return {b['document_id']: b['makale_id'] for b in data['belgeler'] if b.get('makale_id')}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _kaynakca_sayfalari(doc):
    from src.pdf_processing import remove_document_references
    tutulan = {p['page_number'] for p in remove_document_references(doc)['pages']}
    return [p['page_number'] for p in doc['pages'] if p['page_number'] not in tutulan]


def belge_plani(belge, yeniden_sirala=None, tablo_modu=False):
    """Belgenin görev planı; önceki çalıştırmaların uygun retrieval isabetleri yeniden kullanılır. tablo_modu: tablo
    algılanan her sayfa görev olur."""
    hazir = eski_retrieval_isabetleri(belge['document_id'], belge['doc'].get('processing_version'),
                                      len(belge['chunks']))
    return gorev_plani(belge['pages'], belge['chunks'], yeniden_sirala=yeniden_sirala,
                       haric=_kaynakca_sayfalari(belge['doc']), hazir_isabetler=hazir,
                       tum_tablo_sayfalari=tablo_modu)


def akis_coz(args):
    """Akış seçimi: 'tablo' (varsayılan, rag modunda tablo modu + ayrı sürüm klasörü) / 'eski' (önceki sürüm, birebir
    yeniden üretim). --tablo-modu geriye uyumlu eş anlamlıdır. Tablo akışında --tahmin yalnız önbellek çalıştırır."""
    if args.tablo_modu:
        args.akis = 'tablo'
    args.tablo_modu = args.akis == 'tablo' and args.mod == 'rag'
    if args.tahmin and args.tablo_modu:
        args.yalniz_onbellek = True
    if args.cikti is None:
        args.cikti = str(TABLO_CIKTI_KOK if args.tablo_modu else CIKTI_KOK)
    if args.onbellek_kok is None:                     # eski akış: önceki davranış (önbellek çıktı kökünde)
        args.onbellek_kok = str(CIKTI_KOK) if args.tablo_modu else args.cikti
    return args


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--pdf', nargs='*', default=[])
    ap.add_argument('--klasor')
    ap.add_argument('--makale-eslesme', default='data/normal/rag_kabul_adaylar.json')
    ap.add_argument('--akis', choices=AKISLAR, default='tablo',
                    help="tablo (varsayılan): yapısal tablo modeli + sınıfa duyarlı doğrulama, çıktı "
                         f"{TABLO_CIKTI_KOK}; eski: önceki sürüm (tablo modu yok), çıktı {CIKTI_KOK}")
    ap.add_argument('--cikti', help=f'çıktı kökü (varsayılan akışa göre: {TABLO_CIKTI_KOK} / {CIKTI_KOK})')
    ap.add_argument('--mod', choices=('rag', 'ayristirici'), default='rag')
    ap.add_argument('--model')
    ap.add_argument('--paralel', type=int, default=3)
    ap.add_argument('--max-calls', type=int, default=0, help='toplam API çağrısı sınırı (0: çağrı yok)')
    ap.add_argument('--yalniz-onbellek', action='store_true', help='API çağrısı yapma; yalnız önbellekteki yanıtlar')
    ap.add_argument('--reranker', action='store_true', help='ek bağlamı mevcut cross-encoder ile yeniden sırala')
    ap.add_argument('--sozluk', help='normal-sozluk-v1 JSON (salt okunur): çeviri terim sözlüğü')
    ap.add_argument('--baglanti-sozlugu', help='bağlantılar için normal-sozluk-v1 (varsayılan: sözlük modülünün güncel '
                                                'çıktısı, sonuc_baglanti.GUNCEL_SOZLUK)')
    ap.add_argument('--sozluk-kayit', help='sözlük kayıt defteri (varsayılan: sonuc_baglanti.GUNCEL_SOZLUK_KAYDI)')
    ap.add_argument('--aday-disari', help='kayıtları normal-aday-v1 olarak bu dosyaya yaz (sözlük modülü için)')
    ap.add_argument('--tahmin', action='store_true', help='API çağrısı yapmadan çağrı / token tahmini')
    ap.add_argument('--tahmin-cikti', help='tahmin raporu JSON yolu')
    ap.add_argument('--fiyat-girdi', type=float, help='tahmin: USD / 1M girdi tokenı (verilmezse maliyet null)')
    ap.add_argument('--fiyat-cikti', type=float, help='tahmin: USD / 1M çıktı tokenı')
    ap.add_argument('--tablo-modu', action='store_true', help='geriye uyumluluk: --akis tablo ile aynı')
    ap.add_argument('--onbellek-kok', help=f'LLM / çeviri / doğrulayıcı önbelleklerinin kökü (varsayılan: {CIKTI_KOK}); '
                                           'ayrı sürüm klasörüne yazarken mevcut önbellekler buradan okunur')
    args = akis_coz(ap.parse_args(argv))
    tablo_tahmin = args.tahmin and args.tablo_modu
    pdfler = list(args.pdf) + (sorted(str(p) for p in Path(args.klasor).glob('*.pdf')) if args.klasor else [])
    eslesme = makale_eslesmesi(args.makale_eslesme) if Path(args.makale_eslesme).exists() else {}
    sozluk = json.loads(Path(args.sozluk).read_text(encoding='utf-8')) if args.sozluk else None
    from src import sonuc_baglanti as SB
    from src.normal_sozluk import kayit_oku
    bs_yolu = Path(args.baglanti_sozlugu or SB.GUNCEL_SOZLUK)
    baglanti_sozlugu = json.loads(bs_yolu.read_text(encoding='utf-8')) if bs_yolu.exists() else None
    kayit_yolu = Path(args.sozluk_kayit or SB.GUNCEL_SOZLUK_KAYDI)
    sozluk_kayit = kayit_oku(kayit_yolu) if kayit_yolu.exists() else None
    sozlukler = {'ceviri': sozluk_kaynagi(args.sozluk),
                 'baglanti': sozluk_kaynagi(bs_yolu) if baglanti_sozlugu is not None else None}
    from src.rag_klinik_cikarim import default_model
    model = args.model or default_model()
    rerank = None
    if args.reranker:
        from src.reranker import rerank as _rr

        def rerank(sorgu, chunks, k):
            return _rr(sorgu, chunks, top_k=k)
    if args.tahmin and not tablo_tahmin:
        from src.sonuc_tahmin import tahmin_et
        rapor = tahmin_et(pdfler, eslesme, model, cikti_kok=args.cikti, yeniden_sirala=rerank, sozluk=sozluk,
                          paralel=args.paralel, fiyat_girdi=args.fiyat_girdi, fiyat_cikti=args.fiyat_cikti)
        metin = json.dumps(rapor, ensure_ascii=False, indent=1)
        if args.tahmin_cikti:
            Path(args.tahmin_cikti).write_text(metin, encoding='utf-8')
        print(metin)
        return rapor
    yalniz = args.mod != 'rag' or args.yalniz_onbellek or args.max_calls <= 0
    client = None
    if not yalniz:
        from src.rag_klinik_cikarim import llm_client
        client = llm_client()
    butce = Butce(args.max_calls)
    ozet, tum_kayitlar, pdf_adlari = [], [], {}
    for pdf in pdfler:
        kimlik = belge_kimligi(pdf)
        pdf_adlari[kimlik] = Path(pdf).name
        klasor = Path(args.cikti) / args.mod / kimlik
        eski = _manifest_oku(klasor / 'manifest.json')
        if _atlanabilir(eski, surum_imzasi(args.mod, args.tablo_modu), model, sozlukler):
            ozet.append({**eski, 'atlandi': True})                # PDF hiç açılmaz: yeniden işleme yok
        else:
            belge = belge_yukle(pdf, eslesme)
            m = belge_isle(belge, client, model, cikti_kok=args.cikti, mod=args.mod, paralel=args.paralel,
                           butce=butce, yalniz_onbellek=yalniz, sozluk=sozluk,
                           baglanti_sozlugu=baglanti_sozlugu, sozluk_kayit=sozluk_kayit,
                           planla=lambda b: belge_plani(b, rerank, args.tablo_modu), tablo_modu=args.tablo_modu,
                           onbellek_kok=args.onbellek_kok, sozlukler=sozlukler)
            ozet.append(m)
        if (klasor / 'kayitlar.json').exists():
            tum_kayitlar.extend(json.loads((klasor / 'kayitlar.json').read_text(encoding='utf-8')))
        print(json.dumps({k: ozet[-1].get(k) for k in ('pdf', 'mod', 'durum', 'gorev', 'tamamlanan', 'api_cagrisi',
                                                       'ceviri_cagrisi', 'kayit', 'reddedilen', 'sure_sn', 'atlandi')},
                         ensure_ascii=False))
    if args.aday_disari:
        from src.sonuc_baglanti import normal_aday_v1
        _json_yaz(args.aday_disari, normal_aday_v1(tum_kayitlar, pdf_adlari))
    if tablo_tahmin:
        # Tablo akışı tahmini: yalnız önbellek çalıştırmasının bekleyen istekleri üzerinden (API çağrısı yok).
        from src.sonuc_tahmin import tablo_tahmini
        rapor = tablo_tahmini(args.cikti, args.onbellek_kok, fiyat_girdi=args.fiyat_girdi,
                              fiyat_cikti=args.fiyat_cikti, paralel=args.paralel)
        rapor['belge_durumu'] = [{k: m.get(k) for k in ('pdf', 'durum', 'kayit', 'api_cagrisi')} for m in ozet]
        metin = json.dumps(rapor, ensure_ascii=False, indent=1)
        if args.tahmin_cikti:
            Path(args.tahmin_cikti).write_text(metin, encoding='utf-8')
        print(metin)
        return rapor
    return ozet


if __name__ == '__main__':
    main()
