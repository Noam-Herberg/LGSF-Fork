# Interests scrapers

The scraper classes for councillors' registers of interests, and the records
they produce. For running them see [running-scrapers.md](running-scrapers.md).

Every councillor has to keep a register of their interests (employment,
sponsorship, contracts with the council, land, shareholdings and so on), and
the council has to publish it. This is the standing register. It is not the
same as the declarations made at a particular meeting, which the minutes
scraper already records.

All classes read `base_url` from the council's `metadata.json`
(`services.interests.base_url`), not from the class.

Interests use `StorageMode.REPLACE`: each run is the current state of every
register, so a councillor who has left, or an interest taken off a register,
disappears from the latest commit. The git history of the data repository is
the record of what changed and when.

### `ModGovInterestsScraper`

For ModernGov sites. Usually all you need:

```python
from lgsf.interests.scrapers import ModGovInterestsScraper


class Scraper(ModGovInterestsScraper):
    pass
```

It lists councillors from the same `GetCouncillorsByWard` web service the
councillors scraper uses, then reads each councillor's profile page
(`mgUserInfo.aspx`) for the link to their register. That link goes to one
of:

| Register | What is stored |
| --- | --- |
| An HTML page (`mgRofI.aspx`, which usually redirects to `mgDeclarationSubmission.aspx`) | One entry in `interests` per `table.mgInterestsTable`, plus any documents the page links |
| A document, often through `mgConvert2PDF.aspx` | `interests` is empty; the document is in `documents` and downloaded |

If the profile page has no link, `mgRofI.aspx?UID=<id>` is tried. A page with
no interest tables and no documents is skipped rather than stored, so that an
error page or an unpublished register isn't recorded as a councillor having
declared nothing.

Links to "Declarations at meetings" (`mgListDeclarationsOfInterest.aspx`) are
ignored.

**A ModernGov install shared by two councils** (Adur and Worthing, for
example) lists both councils' members. Override `exclude_councillor_hook` to
leave out the other council's, the way the council's `councillors.py` does:

```python
class Scraper(ModGovInterestsScraper):
    def exclude_councillor_hook(self, ward, councillor_xml):
        email = getattr(councillor_xml.find("email"), "text", "") or ""
        return "adur.gov.uk" not in email
```

The 12 councils on shared installs don't have an interests scraper yet for
this reason.

### The record

One JSON file per councillor, `json/<councillor id>-<name>.json`:

| Field | |
| --- | --- |
| `raw_identifier`, `raw_councillor_id` | The councillor's ModernGov id |
| `raw_councillor_name` | As ModernGov gives it |
| `councillor_url` | Their profile page |
| `division` | Ward or division |
| `url` | The register itself (page or document) |
| `published_date` | ISO date from the register's "published on ..." line, or null |
| `interests` | `[{"category": "1. Employment ...", "rows": [{"You": "...", "Spouse/partner": "..."}]}]`. Each row is keyed by the table's column headers. A row whose cell count doesn't match the headers is kept as a plain list |
| `documents` | `[{"title", "url", ...}]`, with `storage_key`, `content_hash` and the rest once downloaded (see [document-pipeline.md](document-pipeline.md)) |

The raw HTML of each register is kept in `raw/`. `_index.json` records which
document URLs are already stored, so later runs don't download them again.

A run that finds fewer than 10 registers commits nothing, as for councillors.

### What isn't parsed yet

- Registers published only as PDFs are downloaded but not read. Turning them
  into the same `interests` structure is a separate job, best done from the
  document store.
- Councils not on ModernGov (CMIS and custom sites) have no interests
  scraper.
