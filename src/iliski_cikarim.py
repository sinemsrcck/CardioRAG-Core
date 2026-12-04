"""Tanı / tedavi / semptom ilişkileri için RAG görev planı, doğrulama ve (bütçeli) çalıştırma.

Modlar:
  python -m src.iliski_cikarim --klasor data/pdfs --plan    -> data/iliski_cikarim/plan/<belge_kimligi>/plan.json
  python -m src.iliski_cikarim --klasor data/pdfs --tahmin  -> çağrı / token tahmini (API yok)
  python -m src.iliski_cikarim --klasor data/pdfs --calistir [--model M] --max-calls N
      -> data/iliski_cikarim/<belge_kimligi>/{kayitlar,reddedilenler,manifest}.json (N=0: yalnız önbellek)

Belge kimliği, belge yükleme, kaynakça sayfaları ve sayfa bölme src.sonuc_cikarim'dan; token tahmini
src.sonuc_tahmin.token'dan gelir. Veritabanına bağlanmaz, .env okumaz.
"""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from src import normal_sema as NS
from src import sonuc_cikarim as C
from src.sonuc_tahmin import token, KARAKTER_TOKEN

CIKTI_KOK = Path('data/iliski_cikarim')
ILISKI_PROMPT_SURUMU = 'iliski-cikarim-istem-v1'
KATEGORILER = ('tani', 'tedavi', 'semptom')
TOP_K = 6
SPLIT_LIMIT = C.SPLIT_LIMIT
GOREV_BASINA_CIKTI_TOKEN = 350          # varsayım: görev başına beklenen JSON çıktı (ilişki listesi)

ILISKI_SORGULARI = {
    'tani': [
        'diagnosis diagnostic method criteria imaging echocardiography ECG biomarker test',
        'diagnostic threshold cut-off value sensitivity specificity troponin BNP ejection fraction',
        'diagnosed defined as classification staging confirmed by',
    ],
    'tedavi': [
        'treatment therapy drug medication dose mg daily administered',
        'route of administration intravenous oral duration of therapy weeks months',
        'intervention procedure surgery PCI catheter ablation device implantation management',
    ],
    'semptom': [
        'symptoms presenting complaint chest pain dyspnea palpitations syncope fatigue',
        'clinical presentation signs and symptoms patients presented with',
    ],
}

# İstem metni (bu modülde LLM çağrısı yok; --tahmin gerçek uzunluğu kullanır). Sürüm: ILISKI_PROMPT_SURUMU.
ILISKI_SYSTEM = """You extract DIAGNOSIS, TREATMENT and SYMPTOM records from ONE page excerpt of a medical article.
Return a JSON object {"findings": [...]}; empty list if nothing.

Every record has:
- "kategori": "tani" (diagnostic method / criterion / threshold), "tedavi" (drug / procedure / intervention)
  or "semptom" (symptom / complaint).
- "varlik_en": the entity name exactly as written in the text.
- "hastalik_en": the disease / condition if it appears in the evidence sentence, otherwise null.
- "kanit_cumle": the evidence sentence copied VERBATIM from the excerpt (no paraphrase, no merging).
- "baglam_kodu": one of study_finding | study_method | exclusion | literature | recommendation.

Category-specific fields. Fill them ONLY if explicitly written in the evidence sentence; otherwise null.
Never guess or infer.
- tani: "olcut" (threshold / criterion text, verbatim), "ajan" (contrast or stress agent name, verbatim).
- tedavi: "rol_kodu" (studied | background), "doz" (verbatim), "yol_kodu" (oral | intravenous | parenteral),
  "sure" (duration, verbatim).
- semptom: "iliski_kodu" (seen_in_diagnosis | other).

Rules:
- Use only information in the excerpt; do not add outside knowledge.
- Reference / citation lists are not records.
- If one sentence names several entities, output a separate record for each.
- Extract only the categories listed in "categories" of the input; "fields" lists their category-specific fields."""

KATEGORI_ALANLARI = {'tani': ('olcut', 'ajan'), 'tedavi': ('rol_kodu', 'doz', 'yol_kodu', 'sure'),
                     'semptom': ('iliski_kodu',)}

# LLM kodu -> normal_sema'daki Türkçe izinli değer.
KOD_ESLEME = {
    'baglam_kodu': {'study_finding': 'çalışma bulgusu', 'study_method': 'çalışma yöntemi',
                    'exclusion': 'dışlama ölçütü', 'literature': 'literatür', 'recommendation': 'öneri / kılavuz'},
    'rol_kodu': {'studied': 'incelenen', 'background': 'arka plan'},
    'yol_kodu': {'oral': 'oral', 'intravenous': 'intravenöz', 'parenteral': 'parenteral'},
    'iliski_kodu': {'seen_in_diagnosis': 'semptom tanıda görülür', 'other': 'diğer'},
}
KOD_KUMESI = {'baglam_kodu': NS.BAGLAM, 'rol_kodu': NS.ROL, 'yol_kodu': NS.YOL, 'iliski_kodu': NS.ILISKI}


def kod_esle(alan, kod):
    """LLM kodunu Türkçe izinli değere çevirir; bilinmeyen alan / kod -> None."""
    if not isinstance(kod, str):
        return None
    return KOD_ESLEME.get(alan, {}).get(kod.strip().lower())


def gorev_plani_iliski(pages, chunks, arama=None, top_k=TOP_K, haric=(), kapsama=True):
    """pages: {sayfa: metin}. Kategori başına sorgularla sayfa seçer; kaynakça (haric) sayfaları atılır.
    kapsama: retrieval'ın seçmediği, boş olmayan her gövde sayfası üç kategoriyle görev olur.
    Görev: {'kategoriler', 'sayfa', 'parca', 'kaynak': 'retrieval' | 'kapsama', 'page_excerpt'}. Sıra deterministik."""
    from src.pilot_auto_extract import split_page
    arama = arama or C._varsayilan_arama
    haric = set(haric)
    sayfa_kat, kaynak = {}, {}
    for kat in KATEGORILER:
        for sorgu in ILISKI_SORGULARI[kat]:
            for hit in arama(sorgu, chunks, top_k):
                p = hit.get('page_number')
                if p in pages and p not in haric:
                    sayfa_kat.setdefault(p, set()).add(kat)
                    kaynak[p] = 'retrieval'
    if kapsama:
        for p, metin in pages.items():
            if p not in sayfa_kat and p not in haric and (metin or '').strip():
                sayfa_kat[p] = set(KATEGORILER)
                kaynak[p] = 'kapsama'
    gorevler = []
    for sayfa in sorted(sayfa_kat):
        kats = [k for k in KATEGORILER if k in sayfa_kat[sayfa]]
        for i, parca in enumerate(split_page(pages[sayfa], limit=SPLIT_LIMIT)):
            gorevler.append({'kategoriler': kats, 'sayfa': sayfa, 'parca': i, 'kaynak': kaynak[sayfa],
                             'page_excerpt': parca})
    return gorevler


def kaynak_sayilari(gorevler):
    return {k: sum(g.get('kaynak') == k for g in gorevler) for k in ('retrieval', 'kapsama')}


def istek(gorev):
    """LLM payload'ı (dict): yalnız görevin kategorileri ve onların alanları."""
    kats = [k for k in KATEGORILER if k in gorev['kategoriler']]
    return {'categories': kats, 'fields': {k: list(KATEGORI_ALANLARI[k]) for k in kats},
            'page': gorev['sayfa'], 'excerpt': gorev['page_excerpt']}


def payload_metni(payload):
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def plan_yaz(kimlik, pdf_adi, gorevler, kok=CIKTI_KOK):
    yol = Path(kok) / 'plan' / kimlik / 'plan.json'
    yol.parent.mkdir(parents=True, exist_ok=True)
    veri = {'document_id': kimlik, 'pdf': pdf_adi, 'istem_surumu': ILISKI_PROMPT_SURUMU,
            'gorev_sayisi': len(gorevler), 'kaynak_gorev': kaynak_sayilari(gorevler), 'gorevler': gorevler}
    yol.write_text(json.dumps(veri, ensure_ascii=False, indent=1), encoding='utf-8')
    return yol


def tahmin(gorevler):
    """Görev listesinden çağrı ve token tahmini (karakter / KARAKTER_TOKEN)."""
    girdi = 0
    for g in gorevler:
        girdi += token(ILISKI_SYSTEM) + token(json.dumps(istek(g), ensure_ascii=False))
    kat = {k: sum(k in g['kategoriler'] for g in gorevler) for k in KATEGORILER}
    return {'api_cagrisi': len(gorevler), 'girdi_token': girdi,
            'cikti_token': len(gorevler) * GOREV_BASINA_CIKTI_TOKEN, 'kategori_gorev': kat,
            'kaynak_gorev': kaynak_sayilari(gorevler)}


# ---------------------------------------------------------------------------
# Doğrulama: alanlar yalnız silinir, hiçbir alan tahminle doldurulmaz
# ---------------------------------------------------------------------------

ORTAK_ALANLAR = ('kategori', 'varlik_en', 'hastalik_en', 'kanit_cumle', 'baglam_kodu')
BIREBIR_ALANLAR = ('olcut', 'ajan', 'doz', 'sure')
_ORAL = re.compile(r'\b(?:oral|orally|by mouth)\b|\bp\.o\.', re.I)
_IV_UZUN = re.compile(r'\b(?:intravenous|intravenously)\b|\bi\.v\.', re.I)
_IV_KISA = re.compile(r'\bIV\b')                     # yalnız büyük harf
_IV_DEGIL_ONCESI = {'class', 'stage', 'grade', 'type', 'nyha', 'phase'}
_PARENTERAL = re.compile(r'\b(?:parenteral|subcutaneous|intramuscular)\b|\bs\.c\.|\bi\.m\.', re.I)


def _iv_eslesmeleri(kanit):
    spans = [m.span() for m in _IV_UZUN.finditer(kanit)]
    for m in _IV_KISA.finditer(kanit):
        onceki = re.findall(r'[A-Za-z]+', kanit[:m.start()])
        if not onceki or onceki[-1].lower() not in _IV_DEGIL_ONCESI:
            spans.append(m.span())
    return spans


def _iv_destekli(kanit):
    return bool(_iv_eslesmeleri(kanit))


# Yol kodu -> kanıttaki destek kelimelerinin konumları.
YOL_DESTEGI = {
    'oral': lambda k: [m.span() for m in _ORAL.finditer(k)],
    'intravenous': _iv_eslesmeleri,
    'parenteral': lambda k: [m.span() for m in _PARENTERAL.finditer(k)],
}
_OLUMSUZ = re.compile(r'\b(?:not|without|non|cannot|unable|impossible)\b', re.I)
_YAN_CUMLE_SINIRI = re.compile(r'[,;.()]')
ROL_ARKA_PLAN_BAGLAMLARI = ('çalışma bulgusu', 'çalışma yöntemi', 'dışlama ölçütü')


def _yan_cumle(metin, bas, son):
    """(önce, sonra): destek kelimesinin yan cümlesinde (, ; . ( ) sınırları) kelimeden önceki ve sonraki metin.
    Kısaltma noktaları (p.o., i.v.) kelimenin içinde kaldığından sınır sayılmaz."""
    sol = 0
    for m in _YAN_CUMLE_SINIRI.finditer(metin, 0, bas):
        sol = m.end()
    m = _YAN_CUMLE_SINIRI.search(metin, son)
    return metin[sol:bas], metin[son:m.start() if m else len(metin)]


def yol_durumu(kod, kanit):
    """'destekli' | 'olumsuz' (her destek kelimesinin yan cümlesinde önünde ya da arkasında olumsuzluk) | 'yok'."""
    destek = YOL_DESTEGI.get((kod or '').lower())
    spans = destek(kanit) if destek else []
    if not spans:
        return 'yok'
    if all(any(_OLUMSUZ.search(parca) for parca in _yan_cumle(kanit, b, s)) for b, s in spans):
        return 'olumsuz'
    return 'destekli'


def _metin(d):
    return d.strip() if isinstance(d, str) and d.strip() else None


def dogrula_kayit(kayit, sayfa_metni):
    """(temiz_kayit | None, notlar). Kodlu alanlar Türkçe değerle (sonek '_kodu' olmadan) döner."""
    if not isinstance(kayit, dict):
        return None, ['kayit_bozuk']
    kat = kayit.get('kategori')
    if kat not in KATEGORILER:
        return None, ['kategori_gecersiz']
    kanit = _metin(kayit.get('kanit_cumle'))
    if not kanit or not C.kaynakta(kanit, sayfa_metni):
        return None, ['kanit_sayfada_yok']
    varlik = _metin(kayit.get('varlik_en'))
    if not varlik or not C.kanitta(varlik, kanit):
        return None, ['varlik_kanitta_yok']
    notlar = []
    temiz = {'kategori': kat, 'varlik_en': varlik, 'kanit_cumle': kanit}
    hastalik = _metin(kayit.get('hastalik_en'))
    if hastalik and not C.kanitta(hastalik, kanit):
        notlar.append('alan_kanitta_yok:hastalik_en')
        hastalik = None
    temiz['hastalik_en'] = hastalik
    for alan in ('baglam_kodu',) + KATEGORI_ALANLARI[kat]:
        deger = _metin(kayit.get(alan))
        if alan in BIREBIR_ALANLAR:
            if deger and not C.kaynakta(deger, kanit):
                notlar.append(f'alan_kanitta_yok:{alan}')
                deger = None
            temiz[alan] = deger
            continue
        if alan == 'yol_kodu' and deger:
            durum = yol_durumu(deger, kanit)
            if durum != 'destekli':
                notlar.append('yol_olumsuz' if durum == 'olumsuz' else 'alan_kanitta_yok:yol_kodu')
                deger = None
        tr = kod_esle(alan, deger)
        if deger and tr is None:
            notlar.append(f'kod_gecersiz:{alan}')
        temiz[alan[:-len('_kodu')]] = tr
    if temiz.get('rol') == 'arka plan' and temiz.get('baglam') not in ROL_ARKA_PLAN_BAGLAMLARI:
        temiz['rol'] = None
        notlar.append('rol_baglam_disi')
    return temiz, notlar


# ---------------------------------------------------------------------------
# Çalıştırma: önbellek + bütçe; LLM çağrısı yalnız `cagir(system, payload, sayfa)` üzerinden
# ---------------------------------------------------------------------------

class Butce:
    def __init__(self, n):
        self.kalan = max(0, int(n or 0))

    def al(self):
        if self.kalan <= 0:
            return False
        self.kalan -= 1
        return True


class Onbellek:
    def __init__(self, yol):
        self.yol = Path(yol)
        self.veri = {}
        if self.yol.exists():
            for satir in self.yol.read_text(encoding='utf-8').splitlines():
                try:
                    d = json.loads(satir)
                    self.veri[d['anahtar']] = d['yanit']
                except (json.JSONDecodeError, KeyError, TypeError):
                    continue

    @staticmethod
    def anahtar(model, system, payload):
        return hashlib.sha256('\n'.join([model, system, payload_metni(payload)]).encode('utf-8')).hexdigest()

    def get(self, k):
        return self.veri.get(k)

    def put(self, k, yanit):
        self.veri[k] = yanit
        self.yol.parent.mkdir(parents=True, exist_ok=True)
        with self.yol.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'anahtar': k, 'yanit': yanit}, ensure_ascii=False) + '\n')


def yanit_kayitlari(yanit):
    """Yanıt -> kayıt listesi; {"findings": [...]} ya da JSON listesi değilse None."""
    if isinstance(yanit, str):
        t = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', yanit)
        try:
            yanit = json.loads(t)
        except json.JSONDecodeError:
            return None
    if isinstance(yanit, dict) and isinstance(yanit.get('findings'), list):
        yanit = yanit['findings']
    return yanit if isinstance(yanit, list) else None


def belge_calistir(belge, gorevler, kimlik, cagir, model, butce, kok=CIKTI_KOK):
    """belge: {'pdf', 'makale_id'}. cagir(system, payload, sayfa) -> yanıt. ValueError / JSON hatası -> 'yanit_bozuk'.
    Önbellekteki görev çağrılmaz ve bütçeden düşmez; bütçe bitince kalanlar
    'bekliyor'. Çıktı: <kok>/<kimlik>/{kayitlar,reddedilenler,manifest}.json."""
    klasor = Path(kok) / kimlik
    if belge.get('makale_id') is None:
        print(f"UYARI: {belge.get('pdf') or kimlik}: makale_id eşleşmesi yok; kayıtlar makale_id=None ile yazılır",
              file=sys.stderr)
    onbellek = Onbellek(klasor / 'llm_onbellek.jsonl')
    say = Counter()
    kayitlar, reddedilenler = [], []
    for g in gorevler:
        payload = istek(g)
        k = Onbellek.anahtar(model, ILISKI_SYSTEM, payload)
        yanit = onbellek.get(k)
        if yanit is not None:
            say['onbellek'] += 1
        elif butce.al():
            say['cagri'] += 1
            try:
                yanit = cagir(ILISKI_SYSTEM, payload, g['sayfa'])
            except ValueError:                           # bozuk / şemaya uymayan yanıt (JSONDecodeError dahil)
                say['yanit_bozuk'] += 1
                reddedilenler.append({'sayfa': g['sayfa'], 'parca': g['parca'], 'neden': 'yanit_bozuk'})
                continue
            except Exception as e:                       # noqa: BLE001 - görev kaydedilir, iş durmaz
                say['cagri_hatasi'] += 1
                reddedilenler.append({'sayfa': g['sayfa'], 'parca': g['parca'], 'neden': 'cagri_hatasi',
                                      'hata': str(e)[:300]})
                continue
            onbellek.put(k, yanit)
        else:
            say['bekliyor'] += 1
            continue
        liste = yanit_kayitlari(yanit)
        if liste is None:
            say['yanit_bozuk'] += 1
            reddedilenler.append({'sayfa': g['sayfa'], 'parca': g['parca'], 'neden': 'yanit_bozuk'})
            continue
        for kayit in liste:
            temiz, notlar = dogrula_kayit(kayit, g['page_excerpt'])
            if temiz is None:
                reddedilenler.append({'sayfa': g['sayfa'], 'parca': g['parca'], 'neden': notlar[0],
                                      'kayit': kayit})
                continue
            kayitlar.append({**temiz, 'makale_id': belge.get('makale_id'), 'pdf': belge.get('pdf'),
                             'sayfa': g['sayfa'], 'parca': g['parca'], 'kaynak': g.get('kaynak'),
                             'istem_surumu': ILISKI_PROMPT_SURUMU, 'notlar': notlar})
    manifest = {
        'document_id': kimlik, 'pdf': belge.get('pdf'), 'makale_id': belge.get('makale_id'),
        'surum': ILISKI_PROMPT_SURUMU, 'model': model,
        'gorev': len(gorevler), 'cagri': say['cagri'], 'onbellek': say['onbellek'], 'bekliyor': say['bekliyor'],
        'yanit_bozuk': say['yanit_bozuk'], 'cagri_hatasi': say['cagri_hatasi'],
        'kayit': len(kayitlar), 'reddedilen': len(reddedilenler),
        'kategori_sayilari': dict(Counter(k['kategori'] for k in kayitlar)),
        'neden_sayilari': dict(Counter(r['neden'] for r in reddedilenler)),
        'makale_id_yok': belge.get('makale_id') is None,
        'durum': 'tamam' if not say['bekliyor'] else 'bekliyor',
    }
    klasor.mkdir(parents=True, exist_ok=True)
    for ad, veri in (('kayitlar', kayitlar), ('reddedilenler', reddedilenler), ('manifest', manifest)):
        (klasor / f'{ad}.json').write_text(json.dumps(veri, ensure_ascii=False, indent=1), encoding='utf-8')
    return manifest


def varsayilan_cagir(model):
    """Gerçek LLM çağrısı (yalnız --calistir ve --max-calls > 0 ile kurulur)."""
    from src.pilot_auto_extract import request_with_retry
    from src.rag_klinik_cikarim import llm_client
    client = llm_client()

    def cagir(system, payload, sayfa):
        return request_with_retry(client, model, system, payload, sayfa)
    return cagir


def _cagri_yok(system, payload, sayfa):
    raise RuntimeError('bütçe 0: LLM çağrısı yapılmaz')


VARSAYILAN_MAKALE_ESLESME = Path('data/normal/rag_kabul_adaylar.json')


def makale_eslesmesi_oku(yol=VARSAYILAN_MAKALE_ESLESME):
    """{document_id: makale_id}; dosya yoksa açık uyarı ve boş sözlük."""
    if not yol or not Path(yol).exists():
        print(f'UYARI: makale eşleşme dosyası yok: {yol}; makale_id yazılamayacak', file=sys.stderr)
        return {}
    from src.sonuc_cikarim import makale_eslesmesi
    return makale_eslesmesi(yol)


def makale_id_bul(belge, kimlik, eslesme):
    """Belgenin makale_id'si: yükleyicinin verdiği, yoksa document_id ya da belge kimliğiyle eşleşme."""
    if belge.get('makale_id') is not None:
        return belge['makale_id']
    for k in (belge.get('document_id'), kimlik):
        if k is not None and eslesme.get(k) is not None:
            return eslesme[k]
    return None


def belge_gorevleri(pdf, belge_yukleyici=None, eslesme=None):
    b = (belge_yukleyici or (lambda p: C.belge_yukle(p, eslesme)))(pdf)
    haric = C._kaynakca_sayfalari(b['doc']) if b.get('doc') else ()
    return b, gorev_plani_iliski(b['pages'], b['chunks'], haric=haric)


def main(argv=None, belge_yukleyici=None, cagir=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--pdf', nargs='*', default=[])
    ap.add_argument('--klasor')
    ap.add_argument('--cikti', default=str(CIKTI_KOK))
    mod = ap.add_mutually_exclusive_group(required=True)
    mod.add_argument('--plan', action='store_true', help='görev planını plan.json olarak yaz')
    mod.add_argument('--tahmin', action='store_true', help='API çağrısı yapmadan çağrı / token tahmini')
    mod.add_argument('--calistir', action='store_true', help='görevleri çalıştır (önbellek + bütçe)')
    ap.add_argument('--makale-eslesme', default=str(VARSAYILAN_MAKALE_ESLESME),
                    help='{document_id: makale_id} kaynağı (sonuc_cikarim.makale_eslesmesi biçimi)')
    ap.add_argument('--max-calls', type=int, default=0, help='toplam API çağrısı sınırı (0: çağrı yok)')
    ap.add_argument('--model', help='--calistir model adı (varsayılan: rag_klinik_cikarim.default_model())')
    args = ap.parse_args(argv)
    if args.calistir and not args.model:
        from src.rag_klinik_cikarim import default_model
        args.model = default_model()
    butce = Butce(args.max_calls)
    eslesme = makale_eslesmesi_oku(args.makale_eslesme) if args.calistir else {}
    if args.calistir:
        cagir = cagir or (varsayilan_cagir(args.model) if args.max_calls > 0 else _cagri_yok)
    manifestler = []
    pdfler = list(args.pdf) + (sorted(str(p) for p in Path(args.klasor).glob('*.pdf')) if args.klasor else [])
    belgeler, toplam = [], {'api_cagrisi': 0, 'girdi_token': 0, 'cikti_token': 0}
    kaynak_top = {'retrieval': 0, 'kapsama': 0}
    for pdf in pdfler:
        kimlik = C.belge_kimligi(pdf)
        b, gorevler = belge_gorevleri(pdf, belge_yukleyici, eslesme)
        if args.calistir:
            belge_bilgi = {'pdf': Path(pdf).name, 'makale_id': makale_id_bul(b, kimlik, eslesme)}
            m = belge_calistir(belge_bilgi, gorevler, kimlik,
                               cagir, args.model, butce, args.cikti)
            manifestler.append(m)
            print(f"{Path(pdf).name}: görev {m['gorev']}, çağrı {m['cagri']}, önbellek {m['onbellek']}, "
                  f"bekliyor {m['bekliyor']}, kayıt {m['kayit']}, red {m['reddedilen']}")
        elif args.plan:
            yol = plan_yaz(kimlik, Path(pdf).name, gorevler, args.cikti)
            ks = kaynak_sayilari(gorevler)
            print(f"{Path(pdf).name}: {len(gorevler)} görev (retrieval {ks['retrieval']}, "
                  f"kapsama {ks['kapsama']}) -> {yol}")
            toplam['api_cagrisi'] += len(gorevler)
        else:
            t = tahmin(gorevler)
            belgeler.append({'pdf': Path(pdf).name, **t})
            for k in toplam:
                toplam[k] += t[k]
        for k, v in kaynak_sayilari(gorevler).items():
            kaynak_top[k] += v
    if args.calistir:
        return manifestler
    if args.plan:
        print(f'Toplam: {len(pdfler)} belge, {toplam["api_cagrisi"]} görev '
              f'(retrieval {kaynak_top["retrieval"]}, kapsama {kaynak_top["kapsama"]})')
        return {**toplam, 'kaynak_gorev': kaynak_top}
    rapor = {'istem_surumu': ILISKI_PROMPT_SURUMU, 'belgeler': belgeler,
             'toplam': {**toplam, 'kaynak_gorev': kaynak_top},
             'varsayimlar': {'karakter_token': KARAKTER_TOKEN, 'gorev_basina_cikti_token': GOREV_BASINA_CIKTI_TOKEN}}
    print(json.dumps(rapor, ensure_ascii=False, indent=1))
    return rapor


if __name__ == '__main__':
    main()
