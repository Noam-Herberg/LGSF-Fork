from lgsf.interests.scrapers import ModGovInterestsScraper
from lgsf.scrapers import ScraperBase


class Scraper(ModGovInterestsScraper):
    verify_requests = False
    # The site's firewall turns away the odd request with a 403 partway
    # through a run; the same request a few seconds later goes through.
    retries = 4
    RETRY_STATUSES = ScraperBase.RETRY_STATUSES | {403}
