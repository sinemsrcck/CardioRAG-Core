# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

CardioRAG answers Turkish questions about 6 cardiovascular PDF articles with cited sources. It also extracts structured clinical data from them (findings, outcomes, and diagnosis/treatment/symptom relations) into MySQL. The code, identifiers, docstrings, CLI flags, commit messages and README are in **Turkish**: keep new code and messages in the same style. `README.md` is the authoritative, detailed reference (setup, every table, every CLI). Read the relevant section before changing a subsystem. Module docstrings document each CLI's modes and rules.

## Environment and commands

- Python 3.11 (conda env `cardiorag`), `pip install -r requirements.txt`. MySQL 8.4 on Windows; the user's shell is PowerShell.
- `.env` (from `.env.example`) holds `MYSQL_*` and `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` (an OpenAI-compatible server, default `Qwen/Qwen3-8B`). Never leave `LLM_MODEL` empty: `os.getenv` returns `""`, not the default.
- `data/pdfs/` (the 6 PDFs), `data/review/`, `backups/` and the generated output folders (`data/rag_cikarim/`, `data/sonuc_cikarim/`, `data/iliski_cikarim/`, `evaluation/reports/` …) are gitignored. `document_id` is the PDF's SHA-256, so the files must be byte-identical.
- Run everything as a module from the repo root: `python -m src.<module>` and `python -m evaluation.<test>`.

Setup and fill the database, in this order:
```powershell
python -m src.database --init          # idempotent; --check (default) only reports
python -m src.ingest                   # PDF -> chunks -> embeddings (minilm; --model bge-m3)
python -m src.article_metadata --write --tam-metin temiz
python -m src.load_translations
```

Tests:
- Tests under `tests/` use `unittest` and run in the `cardiorag` env with `python -m unittest` (no pytest). Some `evaluation/test_*.py` files are standalone scripts run directly with `python -m evaluation.<name>` (e.g. `python -m evaluation.test_chunking`). Run a single test with `python -m unittest evaluation.test_pipeline.<Class>.<test>`. README "Testler" lists which tests need MySQL, which need the PDFs and which download models.
- MySQL-backed tests write inside a transaction and roll back. Several also assert that the professor's tables keep fixed row counts (`icd10_who` = 43, `tkd_kurallari` = 15, the others 0).
- `tests/` holds unittest tests for code that must not touch the database. Run them with the connection guard so that any `mysql.connector` connect raises:
  ```powershell
  $env:PYTHONPATH="tests/db_engeli;."; python -m unittest discover tests
  ```
- `evaluate_rag.py`, `evidence_threshold.py`, `chunk_remap_report.py` and similar files in `evaluation/` are evaluation tools, not tests. After a chunking or extraction version change, `test_questions.csv` chunk ids go stale; see the README section "Chunk sürümü değiştikten sonra".

## Architecture

There are three layers. Each newer layer reuses the earlier ones.

1. **RAG Q&A** (`src/rag.py: answer_question`): `pdf_loader` (pymupdf4llm markdown, rotated table pages fixed in memory) → `pdf_processing` (drops the reference list, keeps the tables after it) → `chunking` (1500/250, table-aware, `CHUNKING_VERSION`) → `embeddings` → MySQL via `ingest` / `database` → `retrieval` (cosine + BM25 → RRF) → `reranker` → `evidence_guard` → `source_diversity` → LLM → `citation_validator`. `answer_question` does not save. `database.save_rag_result` does. `pdf_belgeleri.processing_version` combines the extraction, cleaning and chunking versions. Old-version chunks are never deleted, and `load_chunks_for_rag` reads only the current version.

2. **Clinical findings → `klinik_bulgular`** (source DB `kardiyo_tam_metin`): `clinical_candidates` → `clinical_pipeline` / `run_clinical_batch` (cached, resumable LLM batch), the pilot path (`pilot_clinical`, `aktarim`), and the RAG extraction path (`rag_klinik_cikarim` → `rag_aktarim taslak` → human review via `scripts/rag_inceleme.py` → `rag_aktarim aktar`). `clinical_validation.validate_row` and `pilot_clinical.validate_records` are the source checks. `data_quality` writes flags to `kalite_isaretleri` and never edits findings. `rag_dogrulama` (deterministic) and `rag_semantik_dogrulama` (LLM) record automatic verdicts under separate `rag-*` versions. Presentation layers: `sunum.py` (views in the source DB), `sunum_hoca.py` (`kardiyo_sunum`, from `sql/sunum_hoca/*.sql` with `{{KAYNAK_DB}}`/`{{SUNUM_DB}}` placeholders), and `rag_sunum_tablolari.py` (`kardiyo_rag_sunum`).

3. **Shared normalized schema** (`sql/kardiyo_tam_metin_6_normal.sql`, target DB `kardiyo_tam_metin_6_normal_cardiorag`): `normal_sema` (installs the DDL verbatim, diffs the schema, defines the `normal-sozluk-v1` dictionary contract) → `normal_llm` (term selection and translation) → `normal_sozluk` (deterministic dictionary; ids persist in `data/clinical/normal_sozluk_kayit.json`) → `normal_iliski` (relation rows) and `sonuc_cikarim` (clinical outcomes; helpers `sonuc_*`) → `iliski_cikarim` → `iliski_normalize` → `iliski_birlestir` (RAG relation extraction, which only fills NULL fields of existing rows) → `normal_aktarim` (FK-ordered insert into the target). Reviewed manual decisions are versioned JSON in `data/clinical/` and `data/normal/` (`*_kararlar.json`, `aktarim/*.json`). `normal_sema.YASAK_HEDEFLER` lists the databases this layer must never write to.

## Invariants (relied on by tests and reviewers)

- **Professor's tables** (`makaleler`, `tani_tedavi`, `sonuclar`, `semptom_iliskileri`, `icd10_who`, `tkd_kurallari`) come from a SQL dump that is not in the repo. Code must not insert into or delete from them; the only exception is adding our 6 rows to `makaleler`.
- **Nothing becomes `verified` automatically.** LLM and deterministic checks produce `pending` rows or candidates; only a human sets `review_status = 'verified'`. Keep automatic, semantic and human states separate.
- **Evidence is verbatim**: the evidence sentence must appear exactly on the stated PDF page (raw page text, not the cleaned chunk text), and every number in a field must appear in the evidence. No fuzzy matching, and no rules specific to one PDF or article.
- **DB-writing CLIs default to a dry run** (`prova`): one transaction, then ROLLBACK. A real write needs `--yaz` and usually `--yedek <dump>` taken within the last 24 h. Connections are wrapped so that commit and implicit-commit statements are blocked during a dry run (`evaluation/pilot_izolasyon.py`). Before/after fingerprints confirm that other rows are unchanged.
- **LLM calls are opt-in and budgeted** (`--api-onay`, `--max-calls N`; `N=0` means cache only). Cache keys hash model + prompt + payload, and pipeline and check versions derive from prompt and schema hashes. If you change a prompt, the version changes and the old cache is ignored. That is intended.
- Row identity across machines is `satir_hash`, not the auto-increment `id`.
- In PowerShell, take dumps with `mysqldump ... --result-file=backups/<name>.sql`, never with `>`, which writes UTF-16. Production rollout steps live in `scripts/uretim_asama*.ps1`.

## Çalışma kuralları

- Testler `cardiorag` conda ortamında `python -m unittest` ile çalışır (pytest yok).
- Sinem'in modüllerine dokunma: src/tablo_yapisi.py, src/sonuc_cikarim.py, src/sonuc_dogrulayici.py, src/sonuc_aktarim.py, tablo değerlendirme modülleri (ör. evaluation/tablo_karsilastir.py), normal_iliski, normal_aktarim. src/sonuc_baglanti.py, sözlük, ilişki, terminoloji ve karşılaştırma modülleri Zehra'nındır. data/clinical/sonuc_aktarim_disi.json'daki kararlar yalnız regresyon testiyle gereksiz olduğu gösterilirse kaldırılabilir. Ortak dosyalarda değişiklik gerekirse önce kullanıcıya sor. Ortak SQL şemasını değiştirme.
- Canlı MySQL'e yazma; `--yaz` gerektiren aktarım komutlarını çalıştırma (onları Sinem çalıştırır). DB'ye yalnız okuma için bağlan.
- Kayıt defterindeki (data/clinical/normal_sozluk_kayit.json) mevcut ID'ler değişmez.
- Alan tahminle doldurulmaz; doğrulama kuralları gevşetilmez.
- .env içeriğini hiçbir yere yazma.
- Her görev güncel main'den açılan ayrı bir branch'te yapılır.
- Test çalıştırma: ara adımlarda yalnız yeni / ilgili test dosyasını çalıştır; tam tests/ paketini görev sonunda bir kez çalıştır. Tam paketteki bilinen 20 hata (rag_dogrulama, rag_sunum vb.) temiz main'de de var; temiz main'le yeniden karşılaştırma, yalnız bu sayı değişirse incele.
- Plan birden fazla dosyayı ya da mimariyi etkiliyorsa uygulamadan önce reviewer'a incelet. Reviewer'dan geçen ve düzeltmeleri işlenen planı kullanıcı onayı beklemeden uygula. Teknik seçimleri (hangi dosya, hangi yardımcı, kapsamı dar tutma) kendin ver.
- Yalnız şu durumlarda dur ve kullanıcıya sor: ortak dosya / ortak şema ya da Sinem'in modülleri değişmesi gerekiyorsa; Sinem'e bağlı bir veri ya da karar gerekiyorsa; bir kaydın verisini değiştiren ya da kabul / ret içeren klinik bir karar gerekiyorsa; commit, push ve merge öncesinde.
- Bu projede plan onayıyla ilgili bu kural, genel CLAUDE.md'deki 'son planı onayıma sun' kuralının yerine geçer.
- Birden fazla görev verildiğinde her görev bitince dur; kullanıcı izin vermeden bir sonraki göreve geçme.
