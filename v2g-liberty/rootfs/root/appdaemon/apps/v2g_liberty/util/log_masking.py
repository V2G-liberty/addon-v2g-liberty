"""Keep credentials out of the log.

Logs are shared for support, so neither a password nor a URL with a username
and password in it may end up there, at any level.
"""

import re

# The user info of a URL (https://user:password@host/dav): everything from
# "://" up to the last "@" before the path, so a password with an "@" in it
# goes as a whole.
_URL_USER_INFO = re.compile(r"(?<=://)[^/\s]*@")

# Never logged, whatever Home Assistant says about the entity: when it does
# not know the entity (recovery mode, a broken configuration), there is no
# "password" mode to go on, and that is the kind of start after which a user
# sends the log.
SECRET_SETTINGS = frozenset(
    {
        "input_text.calendar_account_password",
        "input_text.fm_account_password",
    }
)

MASK = "********"


def without_credentials(text) -> str:
    """The text with the user info of any URL in it replaced by ***.

    A user may type the URL with the username and password in it, and an
    error message may repeat the URL."""
    return _URL_USER_INFO.sub("***@", str(text))


# An error from a server can carry the whole page the server sent: a CalDAV
# server under maintenance answered with a 2.8 MB HTML page, which pushed
# every earlier line out of the rotating log. What matters is in the start.
ERROR_LENGTH_IN_THE_LOG = 300


def error_for_the_log(error, limit: int = ERROR_LENGTH_IN_THE_LOG) -> str:
    """An error message as the log may show it: without credentials, on one
    line and at most about limit characters long.

    The credentials go first, so a cut can never leave half a URL that the
    mask no longer recognises."""
    text = " ".join(without_credentials(error).split())
    if len(text) <= limit:
        return text
    return f"{text[:limit]}… ({len(text) - limit} more characters)"


def setting_for_the_log(entity_id: str, value) -> str:
    """A setting's value as the log may show it."""
    return MASK if entity_id in SECRET_SETTINGS else without_credentials(value)


def settings_for_the_log(settings: dict) -> dict:
    """All settings as the log may show them; objects are left as they are.

    No stored object holds credentials; mask them here if one ever does."""
    return {
        key: (
            setting_for_the_log(key, value)
            if isinstance(value, str) or key in SECRET_SETTINGS
            else value
        )
        for key, value in settings.items()
    }
