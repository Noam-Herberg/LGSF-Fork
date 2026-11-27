from lgsf.interests.scrapers import ModGovInterestsScraper


class Scraper(ModGovInterestsScraper):
    # The site rate-limits with 429s partway through a run; retrying
    # honours its Retry-After.
    retries = 4
