import pytest

from dossier_agent import fetcher, net


def test_inline_tags_do_not_break_sentences():
    html = "<div><p>We have <b>200</b> staff<span>.</span></p><p>Next</p><script>x()</script></div>"
    assert net.html_to_text(html) == "We have 200 staff.\nNext"


@pytest.mark.parametrize("url,site", [
    ("https://www.blog.acme.com/x", "acme.com"), ("acme.co.uk", "acme.co.uk"), ("https://shop.acme.com.au", "acme.com.au"),
    ("https://t.co/x", "t.co")])
def test_site_of(url, site):
    assert net.site_of(url) == site


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://localhost:11434/api", "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.5/", "file:///etc/passwd", "ftp://example.com/x", "http://[::1]/"])
def test_private_addresses_are_never_fetched(url):
    assert not net.is_public_url(url)


def test_navigation_stays_on_the_company_site(web):
    web["https://acme.com"] = """
        <a href="https://facebook.com/about">About</a> <a href="/company/team/about-our-long-story">About us</a>
        <a href="/about">About</a> <a href="/planset">Planset</a> <a href="/new items/product launch">New product</a>
        <a href="/products">Products</a>"""
    web["https://acme.com/about"] = web["https://acme.com/products"] = "<p>page</p>"
    pages = fetcher.discover_and_fetch("https://acme.com")
    assert pages["about"]["url"] == "https://acme.com/about"
    assert pages["product_page"]["url"] == "https://acme.com/products"
    assert "pricing" not in pages


@pytest.mark.parametrize("url,kind,expected", [
    ("https://acme.com/blog/x", "blog", ("blog", 1)),
    ("https://news.com/x", "website", ("news", 3)),        # a hint cannot raise trust
    ("https://www.sec.gov/Archives/x.htm", "news", ("filing", 2)),
    ("https://jobs.lever.co/acme", "news", ("careers", 1)),
    ("https://prnewswire.com/x", "press_release", ("press_release", 3)),
    ("https://investors.acme.com/q3", "website", ("website", 1)),
    ("https://jane.acme.com/p/my-predictions", "blog", ("news", 3)),   # a user's page on the company's platform
    ("https://acme.com/@jane", "website", ("news", 3)),
])
def test_tier_comes_from_the_url(url, kind, expected):
    assert fetcher.classify(url, "acme.com", kind) == expected


def test_another_companys_job_board_is_not_used(conn, account, web):
    web["https://api.lever.co/v0/postings/zenith?mode=json"] = '[{"text": "Chef", "categories": {}}]'
    assert fetcher.fetch_proposed(conn, account, "Acme", "acme.com", [{"url": "https://jobs.lever.co/zenith"}]) == 0
