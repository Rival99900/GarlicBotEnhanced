"""Canned support answers: priority, outdated API key, network setup, downloads.

Each answer is detected by a regular expression and sent as a card, so common
questions get the same clear reply without calling the AI.
"""
from __future__ import annotations

import re

from . import config
from .ui import SEP, Colors, Link, card, numbered

PPR_DELAY_RE = re.compile(
    r"(?=.*\b(?:ppr(?:_derive)?)\b)"
    r"(?=.*\b(?:delay(?:ed|s)?|stuck|slow|queue(?:d)?|wait(?:ing)?|taking forever|takes forever|not progressing)\b).*",
    re.I | re.S,
)
HELP_KEYWORDS_RE = re.compile(
    r"\b(help|issue|error|problem|bug|broken|not working|doesn.?t work|can.?t|crash|stuck|fix|how do i|how to)\b",
    re.I,
)
PRIORITY_ONLY_RE = re.compile(
    r"^(?:(?:hey|yo|bro|pls|plz|please)\s+)*"
    r"(?:(?:what(?:'s|s|\s+is)|explain|tell\s+me\s+about|info(?:\s+(?:on|about))?|"
    r"how\s+(?:do|can)\s+i\s+(?:get|buy)|where\s+(?:do|can)\s+i\s+(?:get|buy)|link\s+(?:for|to))\s+)?"
    r"(?:the\s+)?(?:garlic\s*saves\s+|garlic\s+)?prio(?:rity|rty)?(?:\s+queue)?"
    r"(?:\s+(?:link|plan|plans|info))?(?:\s+(?:pls|plz|please))?\s*[?!.]*$",
    re.I,
)
QUEUE_QUESTION_RE = re.compile(
    r"(?:(?:hey|yo|bro|pls|plz|please)\s+)*"
    r"(?:(?:what(?:'s|s|\s+is)|how(?:'s|s|\s+is)|how\s+(?:long|big|full|busy)\s+is|show(?:\s+me)?|check|see|"
    r"where(?:'s|s|\s+is)|is)\s+)?"
    r"(?:(?:the|current|live|free|garlic\s*saves)\s+)*"
    r"(?:queue|que|status|(?:server|queue|que)\s+(?:status|state|length|size|time|times)|wait(?:ing)?\s+times?)"
    r"(?:\s+(?:like|now|right\s+now|today|open|up|long|busy|full|at|looking|status|pls|plz|please))*\s*[?!.]*",
    re.I,
)
INVALID_API_RE = re.compile(r"\binvalid\s+api\b", re.I)
NETWORK_SETUP_RE = re.compile(
    r"private mode|network setup|network discovery|can.?t find (?:my |the )?ps5|ps5 not found|discovery failed", re.I)
LATEST_RELEASE_RE = re.compile(
    r"\b(?:latest|newest|current)\b[\w\s]{0,30}\b(?:version|release|garlictransfer|garlic transfer)\b"
    r"|\b(?:download|install|update|upgrade)\b[\w\s]{0,40}\b(?:garlictransfer|garlic transfer|installer|exe|dmg|appimage)\b"
    r"|\b(?:garlictransfer|garlic transfer)\b[\w\s]{0,40}\b(?:download|install|update|upgrade|latest|newest)\b",
    re.I,
)

NETWORK_SETUP_STEPS = [
    "**Settings > Network & internet > Wi-Fi**, select your network, and choose **Private network**.",
    "**Control Panel > Network and Sharing Center > Change advanced sharing settings**: under **Private**, "
    "enable **Network discovery** and **File and printer sharing**.",
    "**Windows Security > Firewall & network protection**: confirm the active network is Private, then use "
    "**Allow an app through firewall** and enable GarlicTransfer on **Private networks**. Do not disable the firewall.",
    "Connect the PC and PS5 to the same normal home router. Avoid guest Wi-Fi, VPNs, hotspots, and AP/client "
    "isolation. Ethernet for the PS5 is preferred.",
    "Run `ipconfig` on Windows to find your PC IPv4 address. On the PS5, use **Settings > Network > View Connection "
    "Status** to find its IP, then run `ping PS5_IP_ADDRESS` from Windows.",
    "In GarlicTransfer, use **Discover Consoles** or **Manual Connect** with the PS5 IPv4 address. Restart the app "
    "and router if discovery previously worked.",
]


MENTION_RE = re.compile(r"<@[!&]?\d+>")


def without_mentions(text: str) -> str:
    """The message text with user and role mentions removed."""
    return " ".join(MENTION_RE.sub(" ", text).split())


# Words that are common in English and do not exist in other big languages ("no", "me" or "was" do).
ENGLISH_WORDS = frozenset("""
the and but is are were been i'm you your my we it it's this that these those of for with from by if yes
do does did don't can can't could would should have has had what when where which who why how there here just
get got now then than some any out up down please thanks hey they them she he his her about into want need know
""".split())


GREETING_RE = re.compile(
    r"(?:hey+|hi+|hello+|yo+|sup|hiya|heya|howdy|what'?s up|good (?:morning|afternoon|evening))"
    r"(?:[\s,]+(?:there|again|garlic|garlic ?bot|bot|buddy|man|bro|dude|mate|friend|my|all|everyone))*[\s!.?~)(:,👋🧄😄🙂😊]*", re.I)


def greeting(text: str) -> bool:
    """Nothing but an English hello. In another language the AI says hello back."""
    return bool(GREETING_RE.fullmatch(without_mentions(text)))


def maybe_not_english(text: str) -> bool:
    """A sentence without a single everyday English word, in any language or script."""
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", without_mentions(text).lower().replace("’", "'"))
    letters = sum(len(word) for word in words)
    # Chinese, Japanese and Thai write a whole sentence as one word.
    return (len(words) >= 3 or letters >= 5 and not text.isascii()) and not ENGLISH_WORDS.intersection(words)


def help_wanted(text: str) -> bool:
    """Keywords only exist in English, so other languages always count as a help question."""
    return bool(HELP_KEYWORDS_RE.search(text)) or maybe_not_english(text)


def priority_question(text: str) -> bool:
    """A short message that only asks about Priority ("priority", "what is priority queue?")."""
    return bool(PRIORITY_ONLY_RE.match(without_mentions(text)))


def queue_question(text: str) -> bool:
    """A short message that only asks for the queue ("queue", "how long is the queue?")."""
    return bool(QUEUE_QUESTION_RE.fullmatch(without_mentions(text)))


def what_do_you_need(has_priority: bool) -> str:
    """For a hello, or a mention that does not say what the member wants."""
    hello = "Hey, you've got Priority 👑" if has_priority else "Hey! 🧄"
    return (f"{hello} What can I do for you? If something isn't working, tell me what you were doing and add the "
            "error code or a screenshot.")


def priority_role_question(text: str) -> bool:
    value = without_mentions(text).strip()
    return bool(re.fullmatch(
        r"(?:(?:hey|yo|please|pls)\s+)*(?:(?:how (?:do |can )?i (?:get|claim|receive)|"
        r"how to (?:get|claim|receive)|where (?:do|can) i (?:get|claim)|"
        r"why (?:don't|dont|can't|cant) i have|missing)\s+(?:my |the )?)?"
        r"(?:priority|prio) (?:discord )?role[?!.\s]*", value, re.I))


def priority_role_card(already_assigned=False):
    return card(
        "⭐ Priority Discord Role",
        "Your Priority role is already assigned." if already_assigned else
        "1. Go to **Account** on GarlicSaves.\n"
        "2. Select **Link Discord** and link your Discord account.\n"
        "3. Your Priority role should appear if you have active Priority.",
        color=Colors.INFO, links=[Link("Account", "https://garlicsaves.com/account#:~:text=Discord")],
    )


def latest_release_requested(text: str) -> bool:
    if re.search(r"\bfirmware\b", text, re.I) and not re.search(r"garlictransfer|garlic transfer", text, re.I):
        return False
    if (re.search(r"\bsaves?\b", text, re.I) and re.search(r"\bdownload\b", text, re.I)
            and not re.search(r"\b(?:latest|newest|current)\b", text, re.I)):
        return False
    return bool(LATEST_RELEASE_RE.search(text))


def priority_card():
    from .autoresponse import load

    settings = load()
    details = settings["priority_details"]
    return card(
        settings["priority_title"], settings["priority_message"],
        *([SEP, details, SEP] if details else []),
        color=int(settings["priority_color"][1:], 16),
        links=[Link(settings["priority_button"], settings["priority_url"], "👑")],
    )


def invalid_api_card():
    return card(
        "GarlicTransfer authorization",
        "Update GarlicTransfer, then open **Settings** and authorize this installation with your GarlicSaves account. "
        "If all 10 personal slots are in use, choose one to replace. Never post your API key in chat.",
        color=Colors.ERROR,
        links=[Link("Latest release", config.RELEASES_URL, "⬇️")],
    )


def network_setup_card():
    return card(
        "Windows network setup for GarlicTransfer",
        numbered(NETWORK_SETUP_STEPS),
        SEP,
        "Still stuck? Mention me with the exact error code and your GarlicTransfer version.",
        color=Colors.INFO,
    )


def latest_release_card():
    return card(
        "Download GarlicTransfer",
        "Get the latest release for Windows, macOS, Linux, Android or iOS/iPadOS from GitHub.",
        color=Colors.BRAND,
        links=[Link("Latest release", config.RELEASES_URL, "⬇️")],
    )
