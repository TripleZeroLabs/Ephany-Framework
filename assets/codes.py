"""
Suggesting a manufacturer's ID from its name, and changing it in Type IDs.

A suggestion is 3 or 4 characters and never one the workspace already uses. It
reads like the name where it can: "Aurora Systems" is AURO, or AURS once that
is taken.

Migration 0032 has its own copy of the suggesting, which must not follow changes made here.
"""

import re
import unicodedata
from itertools import combinations, product
from string import ascii_uppercase

# Words that say what kind of company it is rather than which one.
GENERIC_WORDS = {
    "THE", "AND", "OF", "INC", "LLC", "LTD", "LIMITED", "CO", "CORP",
    "CORPORATION", "COMPANY", "GMBH", "PLC", "AG", "SA", "BV", "PTY",
}


def _candidates(name):
    """Every possible code, best first. Never runs out in practice: 26^4 at the end."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().upper()
    # "O'Neil" and "A.B.C." are one word each.
    words = re.findall(r"[A-Z0-9]+", re.sub(r"['.]", "", plain))
    words = [word for word in words if word not in GENERIC_WORDS] or words
    letters = "".join(words)[:12]

    if len(words) >= 3:
        yield "".join(word[0] for word in words[:4])
    if words and len(words[0]) >= 3:
        yield words[0][:4]
        if len(words) > 1:
            yield words[0][:3] + words[1][0]
        yield words[0][:3]
    if len(letters) >= 3:
        yield letters[:4]
        # The first letter and any others, in order.
        for size in (3, 2):
            for rest in combinations(letters[1:], size):
                yield letters[0] + "".join(rest)
    # The name is used up, too short, or not in Latin letters: pad it.
    for kept in range(min(len(letters), 3), -1, -1):
        for size in range(max(3 - kept, 1), 5 - kept):
            for rest in product(ascii_uppercase, repeat=size):
                yield letters[:kept] + "".join(rest)


def suggest_code(name, taken):
    """The best code for `name` that is not in `taken`, ignoring case."""
    taken = {code.upper() for code in taken}
    return next(code for code in _candidates(name) if code not in taken)


def replace_prefix(type_id, old, new):
    """
    `type_id` with its leading manufacturer ID changed, or None if it has none.

    The ID has to end where the prefix does: AUR is not the prefix of
    "AURO-0001", but it is of "AUR-0001", "aur 1" and "AUR0001".
    """
    if not old or not type_id.lower().startswith(old.lower()):
        return None
    rest = type_id[len(old):]
    if rest and ((old[-1].isalpha() and rest[0].isalpha()) or (old[-1].isdigit() and rest[0].isdigit())):
        return None
    return new + rest


def type_id_changes(manufacturer, new_code):
    """
    What giving `manufacturer` a new ID would do to its assets' Type IDs.

    Returns (changes, unchanged_count). Each change is {asset, new_type_id,
    conflict}; `conflict` means the new Type ID is too long or another asset in
    the workspace has it.
    """
    from .models import Asset

    assets = list(manufacturer.assets.order_by("type_id", "id"))
    renamed = [
        (asset, new_type_id)
        for asset in assets
        if (new_type_id := replace_prefix(asset.type_id, manufacturer.code, new_code)) is not None
    ]
    owners = {}
    if renamed:
        in_use = Asset.objects.filter(
            workspace_id=manufacturer.workspace_id, type_id__istartswith=new_code
        )
        owners = {type_id.lower(): pk for pk, type_id in in_use.values_list("pk", "type_id")}
    max_length = Asset._meta.get_field("type_id").max_length
    changes = [
        {
            "asset": asset,
            "new_type_id": new_type_id,
            "conflict": len(new_type_id) > max_length
            or owners.get(new_type_id.lower(), asset.pk) != asset.pk,
        }
        for asset, new_type_id in renamed
        if new_type_id != asset.type_id
    ]
    return changes, len(assets) - len(changes)
