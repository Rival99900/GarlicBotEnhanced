"""Who is staff, who is a regular member."""
from __future__ import annotations

import re
import unicodedata

import discord

from . import config


def is_staff(user: object) -> bool:
    permissions = getattr(user, "guild_permissions", None)
    return bool(isinstance(user, discord.Member) and permissions
                and (permissions.administrator or permissions.manage_messages))


def has_roles(user: object) -> bool:
    """Any role above @everyone. Such members are trusted and not moderated."""
    return isinstance(user, discord.Member) and len(user.roles) > 1


# A word of its own: "Modded Outfits" is not a moderator.
STAFF_ROLE_RE = re.compile(r"(?<![^\W\d_])(?:mod(?:s|erators?)?|admin(?:s|istrators?)?)(?![^\W\d_])")


def may_show_guides(user: object) -> bool:
    """Who can show a /wiki guide to others: administrators and roles with Admin, Mod, Helper, Developer or Tester in the name."""
    if getattr(getattr(user, "guild_permissions", None), "administrator", False) is True:
        return True
    for role in getattr(user, "roles", None) or ():
        name = unicodedata.normalize("NFKC", str(getattr(role, "name", ""))).casefold()  # also in fancy fonts
        if str(getattr(role, "id", "")) in config.HELPER_ROLES or any(part in name for part in config.HELPER_ROLES):
            return True
        if STAFF_ROLE_RE.search(name):
            return True
    return False


PRIORITY_QUEUE_ROLE_ID = 1577883808445894696


def has_priority(user: object) -> bool:
    return any(getattr(role, "id", None) == PRIORITY_QUEUE_ROLE_ID
               for role in (getattr(user, "roles", None) or ()))
