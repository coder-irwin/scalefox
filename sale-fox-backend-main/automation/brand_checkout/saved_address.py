"""27 Dec 2026 (edge-case review R4-F2): is a saved vivo / OPPO / Mi address the chosen one?

The three adapters used to compare the house line as a SUBSTRING of the store's text ("Flat 1" was found inside
"Flat 12") and "the same address in other words" by house numbers alone, in any order ("Flat 12, Sector 5" was taken for
"Plot 5, Sector 12"). Both picked ANOTHER flat saved on the same account. Now the house numbers are compared by
delivery_addresses.matches (whole store tokens, in house-line order, PINs / phones / prices / e-mails blanked) and the
other words of the address as whole words, never as a substring."""
from __future__ import annotations

import re
from typing import Any, Dict, List

import delivery_addresses as da

# words that carry no place information (stores add / drop / abbreviate them)
_FILLER = {"road", "rd", "the", "and", "near", "opp", "opposite", "no", "number", "street", "st", "lane", "ln", "marg"}


def pin_of(address: Dict[str, Any]) -> str:
    return re.sub(r"\D", "", str((address or {}).get("pincode") or ""))


def words(text: Any) -> List[str]:
    """Whole words of an address text (PINs / phones / prices / e-mails blanked; 'T-1' -> 't1'), filler left out."""
    found = [re.sub(r"[^a-z0-9]", "", w) for w in re.findall(r"[a-z0-9]+(?:[-/][a-z0-9]+)*",
                                                            da.address_text_without_noise(text))]
    return [w for w in found if w and w not in _FILLER]


def share(line: Any, store_text: Any) -> float:
    """The part of `line`'s words that are whole words of the store's text (1.0 when the line has none)."""
    want = words(line)
    if not want:
        return 1.0
    have = set(words(store_text))
    return sum(1 for w in want if w in have) / len(want)


def house_matches(address: Dict[str, Any], store_text: str) -> bool:
    """delivery_addresses.matches for this address: the same PIN and the same house numbers, whole and in order."""
    a = dict(address or {})
    pin = pin_of(a)
    if len(pin) != 6:
        return False
    return da.matches({"pincode": pin, "house": str(a.get("house") or a.get("line1") or "")}, str(store_text or ""))


def same_address(address: Dict[str, Any], store_text: str, need: float = 0.8) -> bool:
    """The saved text is the chosen address in the same words: house_matches, and at least `need` of the house + area
    words (at least 2 of them when the address has 2 or more) are whole words of it."""
    if not house_matches(address, store_text):
        return False
    a = dict(address or {})
    line = " ".join(str(a.get(k) or "") for k in ("house", "area", "address", "line1", "line2"))
    want = words(line)
    if not want:
        return False
    have = set(words(store_text))
    hit = sum(1 for w in want if w in have)
    return hit >= min(len(want), max(2, need * len(want) - 1e-9))


def same_place(address: Dict[str, Any], store_text: str) -> bool:
    """The chosen address saved in OTHER words ('1, T. Bldg, Testpur' for 'Flat 1, Test Building' + 'Test Road,
    Testpur'): the house line has a number, house_matches, and at least half of the area words are whole words of the
    saved text. A house line without any number never matches this way."""
    a = dict(address or {})
    if not da.house_numbers(a.get("house")):
        return False
    if not house_matches(a, store_text):
        return False
    return share(a.get("area") or a.get("line2") or "", store_text) >= 0.5
