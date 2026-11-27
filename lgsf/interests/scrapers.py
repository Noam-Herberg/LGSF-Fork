import datetime
import json
import re
from functools import cached_property
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from dateutil.parser import ParserError, parse

from lgsf.aws_lambda.run_log import RunLog
from lgsf.interests.exceptions import SkipInterestsException
from lgsf.interests.models import RegisterOfInterestsBase
from lgsf.scrapers import ScraperBase
from lgsf.scrapers.documents import INDEX_FILE_NAME, DocumentSavingMixin
from lgsf.storage.backends.base import StorageMode

#: "published on Friday, 27th June, 2025, 5.05 pm." and the like: everything
#: after "published on" up to the end of the sentence.
PUBLISHED_RE = re.compile(r"published on\s+(.+?)\.(?:\s|$)", re.IGNORECASE)

#: The date within that: "27th June, 2025", "10 March 2026" or "03/04/2026".
#: Taken out before parsing because the time after it ("5.05 pm") confuses
#: dateutil.
DATE_IN_WORDS_RE = re.compile(
    r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+),?\s+(\d{4})", re.IGNORECASE
)
DATE_IN_FIGURES_RE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")


def parse_published_date(text):
    """
    The date a ModernGov register says it was published, as an ISO date, or
    None.

    ModernGov writes it in the page's own words ("This register of interests
    was published on Friday, 27th June, 2025, 5.05 pm."), and councils vary
    the wording, so only the date is kept: the time is often missing and
    adds nothing a reader needs.
    """
    match = PUBLISHED_RE.search(text or "")
    if not match:
        return None
    published = match.group(1)
    in_words = DATE_IN_WORDS_RE.search(published)
    in_figures = DATE_IN_FIGURES_RE.search(published)
    if in_words:
        date_text = " ".join(in_words.groups())
    elif in_figures:
        date_text = in_figures.group(0)
    else:
        return None
    try:
        return parse(date_text, dayfirst=True).date().isoformat()
    except (ParserError, ValueError, OverflowError):
        return None


class BaseInterestsScraper(DocumentSavingMixin, ScraperBase):
    """
    Each councillor's register of interests, as the council publishes it.

    The register is a snapshot of what each councillor has declared now, so
    a run replaces the last one (StorageMode.REPLACE): a councillor who has
    left the council, or an interest that has been taken off a register,
    disappears. Git history keeps what was there before.
    """

    tags = []
    class_tags = []
    ext = "html"
    scraper_object_type = "Interests"
    service_name = "interests"
    storage_mode = StorageMode.REPLACE

    INDEX_VERSION = 1

    #: As for councillors: a council with fewer registers than this hasn't
    #: been scraped, it has been misread, and in REPLACE mode committing it
    #: would read downstream as most of the council's registers being
    #: withdrawn.
    minimum_registers = 10

    def __init__(self, options, console):
        super().__init__(options, console)
        self.interests_registers = set()
        self.registers_skipped = 0
        self.new_data = True

    @property
    def skip_documents(self):
        """
        True when this run should find documents but not download them.
        """
        return bool(self.options.get("skip_documents"))

    @property
    def get_tags(self):
        return self.tags + self.class_tags

    @property
    def report_items(self):
        return list(self.interests_registers)

    @cached_property
    def index(self):
        """
        Which document URLs earlier runs have already stored, so that a run
        doesn't download every register PDF again. See DocumentSavingMixin.

        Written back on every run, because in REPLACE mode a file this run
        doesn't write is removed when it commits.
        """
        empty = {"version": self.INDEX_VERSION, "documents": {}}
        try:
            stored = json.loads(
                self.storage_session.open(self._file_name(INDEX_FILE_NAME))
            )
        except (FileNotFoundError, ValueError):
            return empty
        if stored.get("version") != self.INDEX_VERSION:
            return empty
        empty["documents"] = stored.get("documents") or {}
        return empty

    def save_index(self):
        self.index["updated"] = datetime.datetime.now().isoformat()
        self.storage_session.write(
            self._file_name(INDEX_FILE_NAME),
            json.dumps(self.index, indent=4, sort_keys=True),
        )

    def add_interests_register(
        self,
        url: str,
        identifier: str,
        councillor_name: str,
        councillor_id: str,
        councillor_url: str = None,
        division: str = None,
    ) -> RegisterOfInterestsBase:
        assert councillor_name, f"No councillor name for {url}"
        assert identifier, f"No identifier for {url}"
        record = RegisterOfInterestsBase(
            url=url,
            identifier=identifier,
            councillor_name=councillor_name,
            councillor_id=councillor_id,
            councillor_url=councillor_url,
            division=division,
        )
        record.interests = []
        record.documents = []
        record.published_date = None
        self.interests_registers.add(record)
        return record

    def process_interests_register(self, record: RegisterOfInterestsBase, raw: str):
        self.documents_linked += len(record.documents)
        if not self.skip_documents:
            self.save_record_documents(record)
        self.save_raw(f"{record.as_file_name()}.{self.ext}", raw)
        self.save_json(record)

    def check_before_commit(self):
        if len(self.interests_registers) < self.minimum_registers:
            raise ValueError(
                "Not many registers of interests found ({})".format(
                    len(self.interests_registers)
                )
            )

    def report(self):
        self.console.log(
            f"Found {len(self.interests_registers)} registers of interests"
            + (
                f", skipped {self.registers_skipped} that couldn't be read"
                if self.registers_skipped
                else ""
            )
        )
        if self.skip_documents:
            self.console.log(
                f"Documents: {self.documents_linked} found, none downloaded "
                "(--skip-documents)"
            )
        else:
            self.console.log(
                f"Documents: {self.documents_downloaded} downloaded, "
                f"{self.documents_skipped} already stored, "
                f"{self.documents_failed} failed, "
                f"{self.documents_unavailable} unavailable"
            )


class ModGovInterestsScraper(BaseInterestsScraper):
    """
    Registers of interests from ModernGov.

    The councillors come from the same GetCouncillorsByWard web service the
    councillors scraper uses. Each councillor's profile page
    (mgUserInfo.aspx) links to their register, which is one of:

    - an HTML page of tables (mgRofI.aspx, which usually redirects to
      mgDeclarationSubmission.aspx), one table per category of interest,
      parsed into ``interests``;
    - a PDF or other document, often through mgConvert2PDF.aspx, recorded
      in ``documents`` and downloaded to the document store, with
      ``interests`` left empty.
    """

    class_tags = ["modgov"]

    def format_councillors_api_url(self):
        return f"{self.base_url.rstrip('/')}/mgWebService.asmx/GetCouncillorsByWard"

    def get_interests_registers(self):
        text = self.get_text(
            self.format_councillors_api_url(), extra_headers=self.extra_headers
        )
        soup = BeautifulSoup(text, features="xml")
        return soup.find_all("ward")

    def discover_rofi_link(self, user_url):
        """
        Find the Register of Interests link on a councillor's profile page
        (mgUserInfo.aspx). It may point at an HTML page or a document.
        """
        try:
            user_html = self.get_text(user_url, extra_headers=self.extra_headers)
        except Exception:
            return None

        soup = BeautifulSoup(user_html, "html.parser")
        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True).lower()
            href = a["href"].lower()
            # Declarations made at meetings are a different thing, and the
            # minutes scraper already collects them.
            if (
                "declarations at meetings" in text
                or "mglistdeclarationsofinterest" in href
            ):
                continue
            if (
                "register of interests" in text
                or "declarations of interest" in text
                or "register of member interests" in text
                or "mgrofi.aspx" in href
                or "mgconvert2pdf.aspx" in href
                or ("interest" in text and (".pdf" in href or "convert2pdf" in href))
            ):
                return a
        return None

    def on_base_url_origin(self, url):
        """
        ``url`` moved to the scheme and port of ``base_url``, if it is on the
        same host; otherwise ``url`` as it is.
        """
        base, link = urlsplit(self.base_url), urlsplit(url)
        if link.hostname and link.hostname == base.hostname:
            return link._replace(scheme=base.scheme, netloc=base.netloc).geturl()
        return url

    def get_register_page(self, url):
        """
        The text of a register page.

        mgRofI.aspx redirects to mgDeclarationSubmission.aspx, and some
        installs behind a proxy put the internal address in that redirect:
        Kent's points at http://democracy.kent.gov.uk:9071/, which answers
        400 because the port only speaks HTTPS. The same path on the
        council's public address works, so when a redirect has landed on
        the council's own host at a different scheme or port and failed,
        try it there.
        """
        response = self.get(
            url, extra_headers=self.extra_headers, raise_for_status=False
        )
        status = self.response_status(response)
        if status >= 400:
            landed = str(getattr(response, "url", "") or "")
            moved = self.on_base_url_origin(landed) if landed else landed
            if not moved or moved == landed:
                raise ValueError(f"HTTP {status} from {landed or url}")
            response = self.get(moved, extra_headers=self.extra_headers)
        text = response.text
        return text() if callable(text) else text

    @staticmethod
    def is_document_link(href):
        href = href.lower()
        return (
            href.split("?")[0].endswith((".pdf", ".docx", ".doc"))
            or "mgconvert2pdf" in href
        )

    def parse_interest_tables(self, soup):
        """
        One entry per category table, each row a dict keyed by the column
        headers, e.g. {"You": "Retired", "Spouse/partner": "None"}.
        """
        categories = []
        for table in soup.select("table.mgInterestsTable"):
            caption_elem = table.find("caption")
            caption = (
                caption_elem.get_text(" ", strip=True)
                if caption_elem
                else table.get("summary", "Interest Category")
            )
            caption = re.sub(r"\s+", " ", caption)
            headers = [th.get_text(" ", strip=True) for th in table.find_all("th")]
            rows = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not cells:
                    continue
                if len(headers) == len(cells):
                    rows.append(dict(zip(headers, cells)))
                else:
                    # Header count doesn't match cells; keep the cells
                    # rather than guess which column is which.
                    rows.append(cells)
            categories.append({"category": caption, "rows": rows})
        return categories

    def get_single_interests_register(self, ward, councillor_xml):
        councillor_id = councillor_xml.find("councillorid").text
        councillor_name = councillor_xml.find("fullusername").text
        division = getattr(ward.find("wardtitle"), "text", None)
        base = self.base_url.rstrip("/") + "/"
        councillor_url = urljoin(base, f"mgUserInfo.aspx?UID={councillor_id}")

        rofi_link = self.discover_rofi_link(councillor_url)

        if rofi_link is not None and self.is_document_link(rofi_link["href"]):
            rofi_url = urljoin(base, rofi_link["href"])
            link_text = rofi_link.get_text(" ", strip=True)
            record = self.add_interests_register(
                url=rofi_url,
                identifier=councillor_id,
                councillor_name=councillor_name,
                councillor_id=councillor_id,
                councillor_url=councillor_url,
                division=division,
            )
            record.documents = [
                {"title": link_text or "Register of interests", "url": rofi_url}
            ]
            raw = (
                f"<!-- Register of interests is a document -->\n"
                f"URL: {rofi_url}\nTitle: {link_text}\n"
            )
            return record, raw

        if rofi_link is not None:
            rofi_url = urljoin(base, rofi_link["href"])
        else:
            # No link on the profile page: try ModernGov's usual address.
            rofi_url = urljoin(base, f"mgRofI.aspx?UID={councillor_id}")

        try:
            raw_html = self.get_register_page(rofi_url)
        except Exception as e:
            self.console.log(
                f"[yellow]Couldn't fetch the register for {councillor_name} "
                f"({rofi_url}): {e}[/yellow]"
            )
            raise SkipInterestsException()

        soup = BeautifulSoup(raw_html, "html.parser")
        categories = self.parse_interest_tables(soup)

        documents = []
        for a in soup.find_all("a", href=True):
            if self.is_document_link(a["href"]):
                documents.append(
                    {
                        "title": a.get_text(" ", strip=True) or "Declaration Document",
                        "url": urljoin(rofi_url, a["href"]),
                    }
                )

        if not categories and not documents:
            # Not a register: a councillor with nothing published, or an
            # error page served with a 200. Storing it would record an
            # empty register as though the councillor had declared nothing.
            raise SkipInterestsException()

        record = self.add_interests_register(
            url=rofi_url,
            identifier=councillor_id,
            councillor_name=councillor_name,
            councillor_id=councillor_id,
            councillor_url=councillor_url,
            division=division,
        )
        record.interests = categories
        record.published_date = parse_published_date(soup.get_text(" "))
        record.documents = documents
        return record, raw_html

    def exclude_councillor_hook(self, ward, councillor_xml):
        """
        Return True to leave a councillor out. For a ModernGov install
        shared with another council, where the web service lists both
        councils' members.
        """
        return False

    def run(self, run_log: RunLog):
        for ward in self.get_interests_registers():
            for councillor_xml in ward.find_all("councillor"):
                if self.exclude_councillor_hook(ward, councillor_xml):
                    continue
                try:
                    record, raw = self.get_single_interests_register(
                        ward, councillor_xml
                    )
                except SkipInterestsException:
                    self.registers_skipped += 1
                    continue
                self.process_interests_register(record, raw)

        self.save_index()
        self.finalize_storage(run_log)
        self.report()
