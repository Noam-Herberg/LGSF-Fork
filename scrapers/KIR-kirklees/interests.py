from lgsf.interests.scrapers import ModGovInterestsScraper


class Scraper(ModGovInterestsScraper):
    # The server drops connections now and then (broken pipe, timeouts). A
    # run makes a request per committee, so one dropped request failed the
    # whole run in each of seven daily runs; retry it instead.
    retries = 2
