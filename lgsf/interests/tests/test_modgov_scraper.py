"""
The ModernGov register of interests scraper: reading registers, storing the
documents they link to, and refusing a run that found too few.

No network: HTTP calls are answered from fixtures or fakes.
"""

import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from lgsf.conf import settings
from lgsf.interests.exceptions import SkipInterestsException
from lgsf.interests.scrapers import (
    BaseInterestsScraper,
    ModGovInterestsScraper,
    parse_published_date,
)
from lgsf.storage.documents.local import LocalDocumentStorage

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, content=b"", status=200, headers=None, url=None):
        self.content = content
        self.status_code = status
        self.headers = headers or {}
        self.url = url

    @property
    def text(self):
        return self.content.decode("utf-8")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(f"HTTP {self.status_code}")


class FakeStorageSession:
    def __init__(self, files=None):
        self.files = dict(files or {})

    def write(self, filename, content):
        self.files[str(filename)] = content

    def open(self, filename, mode="r"):
        try:
            return self.files[str(filename)]
        except KeyError:
            raise FileNotFoundError(str(filename))


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR_NAME", str(tmp_path))
    return tmp_path


@pytest.fixture
def scraper():
    """A ModGov interests scraper with HTTP and storage faked out."""
    scraper = ModGovInterestsScraper.__new__(ModGovInterestsScraper)
    scraper.base_url = "https://example.gov.uk"
    scraper.council_id = "ABC"
    scraper.options = {"council": "ABC"}
    scraper.interests_registers = set()
    scraper.registers_skipped = 0
    scraper.new_data = True
    scraper.extra_headers = {}
    scraper.console = MagicMock()
    scraper.storage_session = FakeStorageSession()
    scraper.document_storage = LocalDocumentStorage(council_code="ABC")
    #: URL fragment -> page text, or a FakeResponse to answer with.
    scraper.pages = {}
    scraper.requested = []

    def fake_get(url, extra_headers=None, raise_for_status=True):
        scraper.requested.append(url)
        for fragment, page in scraper.pages.items():
            if fragment in url:
                if isinstance(page, FakeResponse):
                    return page
                return FakeResponse(content=page.encode("utf-8"), url=url)
        if url.endswith(".pdf") or "Convert2PDF" in url:
            return FakeResponse(content=b"%PDF-1.4 register", url=url)
        return FakeResponse(content=b"", url=url)

    scraper.get = fake_get
    return scraper


def first_councillor(scraper):
    scraper.pages["GetCouncillorsByWard"] = fixture("modgov_councillors.xml")
    ward = scraper.get_interests_registers()[0]
    return ward, ward.find("councillor")


def test_an_html_register_is_parsed_into_categories(scraper):
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)

    record, raw = scraper.get_single_interests_register(ward, councillor_xml)

    assert record.identifier == "100"
    assert record.councillor_name == "Cllr Sample Member"
    assert record.division == "Central"
    assert record.published_date == "2026-03-10"
    assert record.interests == [
        {"category": "1. Employment", "rows": [{"Me": "Accountant", "Partner": "None"}]}
    ]
    assert record.documents == [
        {
            "title": "Download PDF Declaration",
            "url": "https://example.gov.uk/forms/declaration.pdf",
        }
    ]
    assert raw == fixture("modgov_rofi_html.html")


def test_a_declaration_submission_page_as_kent_publishes_it(scraper):
    """
    Kent's profile pages link to mgRofI.aspx, which redirects to
    mgDeclarationSubmission.aspx. Captions are split over several elements,
    and the date has an ordinal day and a time.
    """
    scraper.pages["mgUserInfo.aspx"] = (
        '<a href="mgRofI.aspx?UID=100&amp;FID=-1">Register of interests</a>'
    )
    scraper.pages["mgRofI.aspx"] = fixture("modgov_declaration_submission.html")
    ward, councillor_xml = first_councillor(scraper)

    record, _ = scraper.get_single_interests_register(ward, councillor_xml)

    assert record.url == "https://example.gov.uk/mgRofI.aspx?UID=100&FID=-1"
    assert record.published_date == "2025-06-27"
    assert [c["category"] for c in record.interests] == [
        "1. Part A: Employment - 1. Any employment, office, trade, profession "
        "or vocation carried on for profit or gain",
        "2. Part B: Sponsorship - Any payment or provision of any other "
        "financial benefit",
        "4. Part D: Land",
    ]
    spouse = (
        "Husband/wife/civil partner or a person with whom you are living as "
        "husband or wife or as if you were civil partners"
    )
    assert record.interests[1]["rows"] == [
        {"You": "Example Party: some campaign support.", spouse: "-"}
    ]
    assert record.documents == []


def test_a_redirect_to_an_internal_port_is_retried_on_the_public_address(scraper):
    """
    Kent's mgRofI.aspx redirects to http://democracy.kent.gov.uk:9071/...,
    which answers 400; the same path on https://democracy.kent.gov.uk/ works.
    """
    scraper.pages["mgRofI.aspx"] = FakeResponse(
        status=400,
        url="http://example.gov.uk:9071/mgDeclarationSubmission.aspx?UID=100&HID=7",
    )
    scraper.pages["https://example.gov.uk/mgDeclarationSubmission.aspx"] = fixture(
        "modgov_declaration_submission.html"
    )
    ward, councillor_xml = first_councillor(scraper)

    record, _ = scraper.get_single_interests_register(ward, councillor_xml)

    assert scraper.requested[-1] == (
        "https://example.gov.uk/mgDeclarationSubmission.aspx?UID=100&HID=7"
    )
    assert record.published_date == "2025-06-27"


def test_a_failure_somewhere_else_is_not_retried(scraper):
    scraper.pages["mgRofI.aspx"] = FakeResponse(
        status=500, url="https://example.gov.uk/mgRofI.aspx?UID=100"
    )
    ward, councillor_xml = first_councillor(scraper)

    with pytest.raises(SkipInterestsException):
        scraper.get_single_interests_register(ward, councillor_xml)
    assert scraper.requested[-1] == "https://example.gov.uk/mgRofI.aspx?UID=100"


def test_a_register_that_is_a_document(scraper):
    scraper.pages["mgUserInfo.aspx"] = fixture("modgov_userinfo_pdf.html")
    ward, councillor_xml = first_councillor(scraper)

    record, raw = scraper.get_single_interests_register(ward, councillor_xml)

    assert record.interests == []
    assert record.published_date is None
    assert len(record.documents) == 1
    assert (
        record.documents[0]["url"]
        == "https://example.gov.uk/mgConvert2PDF.aspx?ID=100&T=6"
    )
    assert "mgConvert2PDF" in record.url
    assert "Register of interests is a document" in raw


def test_declarations_at_meetings_are_not_taken_for_the_register(scraper):
    scraper.pages["mgUserInfo.aspx"] = (
        '<a href="mgListDeclarationsOfInterest.aspx?UID=100">'
        "Declarations at meetings</a>"
        '<a href="mgRofI.aspx?UID=100">Register of interests</a>'
    )
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)

    record, _ = scraper.get_single_interests_register(ward, councillor_xml)

    assert record.url == "https://example.gov.uk/mgRofI.aspx?UID=100"


def test_a_page_with_no_register_on_it_is_skipped(scraper):
    """An empty or error page must not be stored as an empty register."""
    scraper.pages["mgRofI.aspx"] = "<html><body>Object moved</body></html>"
    ward, councillor_xml = first_councillor(scraper)

    with pytest.raises(SkipInterestsException):
        scraper.get_single_interests_register(ward, councillor_xml)
    assert scraper.interests_registers == set()


def test_a_base_url_with_a_trailing_slash(scraper):
    scraper.base_url = "https://example.gov.uk/"
    assert (
        scraper.format_councillors_api_url()
        == "https://example.gov.uk/mgWebService.asmx/GetCouncillorsByWard"
    )


def test_documents_are_stored_by_content_and_recorded_in_the_index(scraper):
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)
    record, raw = scraper.get_single_interests_register(ward, councillor_xml)

    scraper.process_interests_register(record, raw)
    scraper.save_index()

    key = hashlib.sha256(b"%PDF-1.4 register").hexdigest() + ".pdf"
    assert record.documents[0]["storage_key"] == key
    assert scraper.document_storage.exists(key)
    index = json.loads(
        scraper.storage_session.files[str(scraper._file_name("_index.json"))]
    )
    assert (
        index["documents"]["https://example.gov.uk/forms/declaration.pdf"][
            "storage_key"
        ]
        == key
    )
    saved = json.loads(
        scraper.storage_session.files[str(Path("json") / "100-cllr-sample-member.json")]
    )
    assert saved["documents"][0]["storage_key"] == key


def test_a_document_already_stored_is_not_downloaded_again(scraper):
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)
    record, raw = scraper.get_single_interests_register(ward, councillor_xml)
    scraper.process_interests_register(record, raw)
    downloads = [u for u in scraper.requested if u.endswith(".pdf")]

    second, raw = scraper.get_single_interests_register(ward, councillor_xml)
    scraper.process_interests_register(second, raw)

    assert [u for u in scraper.requested if u.endswith(".pdf")] == downloads
    assert second.documents[0]["storage_key"] == record.documents[0]["storage_key"]


def test_skip_documents_records_but_does_not_download(scraper):
    scraper.options["skip_documents"] = True
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)
    record, raw = scraper.get_single_interests_register(ward, councillor_xml)

    scraper.process_interests_register(record, raw)

    assert not any(u.endswith(".pdf") for u in scraper.requested)
    assert "storage_key" not in record.documents[0]
    assert scraper.documents_linked == 1


def test_a_run_with_too_few_registers_is_not_committed(scraper):
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    ward, councillor_xml = first_councillor(scraper)
    scraper.get_single_interests_register(ward, councillor_xml)

    with pytest.raises(ValueError, match="Not many registers"):
        scraper.check_before_commit()


def test_the_exclude_hook_leaves_councillors_out(scraper, monkeypatch):
    scraper.pages["GetCouncillorsByWard"] = fixture("modgov_councillors.xml")
    scraper.pages["mgRofI.aspx"] = fixture("modgov_rofi_html.html")
    monkeypatch.setattr(scraper, "exclude_councillor_hook", lambda ward, c: True)
    monkeypatch.setattr(scraper, "finalize_storage", lambda run_log: None)

    scraper.run(MagicMock())

    assert scraper.interests_registers == set()
    assert not any("mgRofI" in u for u in scraper.requested)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("was published on Tuesday, 10 March 2026, 11.00 a.m..", "2026-03-10"),
        ("was published on Friday, 27th June, 2025, 5.05 pm.", "2025-06-27"),
        ("was published on 03/04/2026.", "2026-04-03"),
        ("Register of interests", None),
        ("was published on a day nobody wrote down.", None),
    ],
)
def test_parse_published_date(text, expected):
    assert parse_published_date(text) == expected


def test_the_base_class_is_registered_as_interests():
    assert BaseInterestsScraper.scraper_object_type == "Interests"
    assert BaseInterestsScraper.service_name == "interests"
