"""{{token}} personalisation — verbatim port of PersonalizationService.php.

Safe substitution only: never evaluates content, missing variables
render as empty string. Tokens: {{first_name}} {{last_name}} {{email}}
plus any custom-data key from the contact ({{variable1}}..{{variable10}}
from old files, or any user-defined name such as {{email_body}}).
"""
from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


def render(content: str | None, variables: dict) -> str:
    if not content:
        return ""
    return _TOKEN_RE.sub(lambda m: str(variables.get(m.group(1), "") or ""), content)


def variables_for_contact(contact: dict) -> dict:
    """Build the token map for one contact row (incl. custom_data JSON)."""
    import json

    vars_: dict = {
        "first_name": contact.get("first_name") or "",
        "last_name": contact.get("last_name") or "",
        "email": contact.get("email") or "",
    }
    raw = contact.get("custom_data")
    if raw:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(data, dict):
                for k, v in data.items():
                    vars_[str(k)] = "" if v is None else str(v)
        except Exception:
            pass
    # also accept a snapshot dict stored on a recipient row
    for key in ("custom_data_snapshot",):
        raw = contact.get(key)
        if raw:
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(data, dict):
                    for k, v in data.items():
                        vars_[str(k)] = "" if v is None else str(v)
            except Exception:
                pass
    name = f"{vars_['first_name']} {vars_['last_name']}".strip()
    vars_["name"] = name
    return vars_
