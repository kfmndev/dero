"""Telling robots from people, so that the visit counter is not skewed by link previews, crawlers and monitors.

The decision is made from the request itself and then forgotten: no user agent, address or other detail of a
request is stored, only which of two counters goes up.
"""

import re

# words in a user agent that robots use for themselves (lower case)
_ROBOT_WORDS = (
    "bot", "crawl", "spider", "slurp", "scan", "monitor", "uptime", "check", "probe", "archiver", "fetcher",
    "preview", "headless", "lighthouse", "pingdom", "prometheus", "nagios", "zabbix", "datadog",
    "curl", "wget", "httpie", "python-requests", "python-urllib", "aiohttp", "httpx", "go-http-client",
    "java/", "apache-httpclient", "libwww", "node-fetch", "axios", "undici", "postman", "insomnia",
    "facebookexternalhit", "facebot", "whatsapp/", "embedly", "pinterest", "vkshare", "w3c_validator", "mastodon",
    "cardyb",
)  # fmt: skip
# (Slackbot, Twitterbot, Discordbot, TelegramBot, LinkedInBot and SkypeUriPreview are caught by "bot" and "preview".
# The in-app browsers of those services are people and are not listed.)
_ROBOT = re.compile("|".join(re.escape(word) for word in _ROBOT_WORDS))


def is_robot(user_agent: str, method: str = "GET", headers: dict[str, str] | None = None) -> bool:
    """True if the request looks like a robot: no user agent, a known robot word in it, or a request that only asks
    for the headers. The decision uses nothing else, and nothing of the request is kept."""
    if method == "HEAD" or not user_agent.strip():
        return True
    headers = headers or {}

    if headers.get("Purpose", "").lower() == "prefetch" or headers.get("Sec-Purpose", "").lower().startswith(
        "prefetch"
    ):
        return True  # a browser warming a page up: nobody has looked at it yet

    return bool(_ROBOT.search(user_agent.lower()))
