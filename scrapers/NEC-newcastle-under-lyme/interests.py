from lgsf.interests.scrapers import ModGovInterestsScraper


class Scraper(ModGovInterestsScraper):
    # The site drops connections from AWS, from every region tried (Oct 2026).
    run_on_aws = False
