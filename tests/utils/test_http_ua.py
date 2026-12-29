from polyfetch_scrape.utils.http_ua import STABLE_USER_AGENT


def test_stable_user_agent_looks_like_a_desktop_browser() -> None:
    assert STABLE_USER_AGENT.startswith("Mozilla/5.0")
