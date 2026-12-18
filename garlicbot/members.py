"""Who is staff, who is a regular member."""
from __future__ import annotations

import discord


def is_staff(user: object) -> bool:
    permissions = getattr(user, "guild_permissions", None)
    return bool(isinstance(user, discord.Member) and permissions
                and (permissions.administrator or permissions.manage_messages))


def has_roles(user: object) -> bool:
    """Any role above @everyone. Such members are trusted and not moderated."""
    return isinstance(user, discord.Member) and len(user.roles) > 1


PRIORITY_QUEUE_ROLE_ID = 1577883808445894696


def has_priority(user: object) -> bool:
    return any(getattr(role, "id", None) == PRIORITY_QUEUE_ROLE_ID
               for role in (getattr(user, "roles", None) or ()))
