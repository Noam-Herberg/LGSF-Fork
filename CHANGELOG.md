# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [Unreleased]

### Added

- **Register of Interests scraper type** (`interests`) — new data type scraped
  from every council's published register of interests.
  - `lgsf/interests/` package: `models.py`, `scrapers.py`, `exceptions.py`,
    `commands.py`, and a full test suite with fixture files.
  - `BaseInterestsScraper` — abstract base; `StorageMode.REPLACE` (interests
    are a current snapshot, not a historical record).
  - `ModGovInterestsScraper` — concrete implementation for ModernGov councils.
    Discovers each councillor's register via their profile page
    (`mgUserInfo.aspx`), handling both HTML tables and direct PDF/document
    links (e.g. `mgConvert2PDF.aspx`).
  - `interests_scraper_modgov` scaffolding template registered in
    `lgsf/templates/helpers.py`.
  - `"interests"` added to `settings.APPS` and the `test_runner` help-text
    assertion.
  - `--skip-documents` flag: finds and records document links without
    downloading, matching the `minutes` behaviour.
  - Documents (registers published as PDFs, and documents linked from HTML
    registers) go through the shared `DocumentSavingMixin`: stored once per
    council under a key made from their content, recorded in
    `Interests/_index.json`, and not downloaded again by later runs or by
    another data type that links the same file.
  - Interest categories stored as `{"category": ..., "rows": [{"You": ..., "Spouse/partner": ...}]}` —
    each row is a dict keyed by the column header, making the
    councillor/partner mapping explicit without needing to zip separately.
  - Download counters (downloaded, already stored, failed, unavailable)
    reported at the end of each run.
  - `published_date` stored as an ISO date, read from the register's
    "published on ..." line in the formats councils use ("Tuesday, 10 March
    2026, 11.00 a.m.", "Friday, 27th June, 2025, 5.05 pm.").
  - A run that finds fewer than 10 registers commits nothing
    (`check_before_commit`), as for councillors, so a misread council doesn't
    look like every register being withdrawn.
  - A page with no interest tables and no documents is skipped rather than
    stored as an empty register.
  - `exclude_councillor_hook` for ModernGov installs shared between councils.
  - `"interests"` registered in `lgsf/scraper_types.py`, not in the daily
    run (`daily: False`), so it can be run on request in AWS before it is
    scheduled.
  - Per-council `interests.py` and a `services.interests` block in
    `metadata.json` for 293 ModernGov councils: every live council with a
    ModernGov minutes scraper, carrying over that scraper's connection
    settings (retries, `verify_requests`, `run_on_aws` and the like).
    Councils abolished since, and the 12 councils that share a ModernGov
    install with a neighbour (Adur/Worthing, Babergh/Mid Suffolk,
    Broadland/South Norfolk, Eastbourne/Lewes, High Peak/Staffordshire
    Moorlands, South Hams/West Devon), are left out until each has an
    `exclude_councillor_hook`.

### Changed

- `docs/running-scrapers.md` — updated to include `interests` in the list of
  supported scraper types, `--skip-documents` flag table, output directory
  layout, and scaffolding template list.
- `docs/interests-scrapers.md` — new: what the interests scraper reads and
  the record it writes.
- Minutes and decisions also look in the interests index before downloading
  a document (`DocumentSavingMixin` reads every registered type's index).
