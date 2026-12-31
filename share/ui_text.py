"""Match bin/messages.cjs using the environment of each service at startup."""
import os
import re


def chinese(env):
    if env.get("THINKBOARD_ZH_BETA") != "1":
        return False
    for key in ("THINKBOARD_LANG", "LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        value = env.get(key, "").strip()
        if value:
            primary = value.split(":", 1)[0].strip()
            return bool(re.match(r"^zh(?:$|[-_.@])", primary, re.I))
    return False


CHINESE = chinese(os.environ)
