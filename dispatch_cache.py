"""Read an optional immutable set of national dispatch extracts."""
import hashlib
import json
import lzma
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().with_name("dispatch.json.xz")


@lru_cache(maxsize=1)
def load_bundle():
    if not DATA.exists():
        return {}
    with lzma.open(DATA, "rt", encoding="utf-8") as source:
        return json.load(source)


def hourly_csv(name, hashes):
    """Return the checked CSV text only for a matching workbook, solver and scenario."""
    entry = load_bundle().get(name)
    if not entry or any(entry["metadata"].get(k) != v for k, v in hashes.items()):
        return None
    content = entry["csv"]
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != entry["metadata"]["extract"]:
        raise ValueError(f"Damaged dispatch extract for {name}. Use --refresh to solve again.")
    return content
