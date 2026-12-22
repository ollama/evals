import hashlib
import json
import math
import re
import urllib.request
from html.parser import HTMLParser

from .common import now


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ollama-review-evals/0.1"})
    with urllib.request.urlopen(request, timeout=25) as response:
        return response.read(12_000_000).decode()


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def ollama_rates(html):
    parser = TableParser()
    parser.feed(html)
    rates = {}
    for row in parser.rows:
        if len(row) != 4 or "off-peak" in row[0].lower():
            continue
        if not all(re.fullmatch(r"\$[\d.]+", row[i]) for i in (1, 3)):
            continue
        rates[row[0]] = {"input": float(row[1][1:]), "output": float(row[3][1:])}
    if not rates:
        raise ValueError("Could not parse Ollama pricing; no fallback prices were substituted")
    return rates


def refresh(models, loader=fetch):
    """Snapshot live prices. No hardcoded rate fallback; custom endpoints need their own prices."""
    snapshot = {"fetched_at": now(), "basis": "uncached_list_price_estimate", "models": {}}
    official = catalog = None
    for model in models:
        provider = model["provider"]
        expected = {"ollama": "https://ollama.com/v1", "anthropic": "https://api.anthropic.com/v1",
                    "openai": "https://api.openai.com/v1"}[provider]
        if model["base_url"].rstrip("/") != expected:
            snapshot["models"][model["id"]] = {"status": "unavailable", "reason": "Custom/local endpoint requires explicit cost inputs"}
            continue
        try:
            if provider == "ollama":
                if official is None:
                    raw = loader("https://ollama.com/pricing")
                    official = (ollama_rates(raw), hashlib.sha256(raw.encode()).hexdigest())
                key = model["model"].removesuffix(":cloud").removesuffix("-cloud")
                rate = official[0].get(key) or official[0].get(key.split(":")[0])
                source = "https://ollama.com/pricing"
                source_hash = official[1]
                note = "Official standard/peak rate; excludes off-peak and cache discounts"
            else:
                if catalog is None:
                    raw = loader("https://models.dev/api.json")
                    catalog = (json.loads(raw), hashlib.sha256(raw.encode()).hexdigest())
                rate = catalog[0].get(provider, {}).get("models", {}).get(model["model"], {}).get("cost")
                source, source_hash = "https://models.dev/api.json", catalog[1]
                note = "Third-party live catalog estimate; verify against your provider contract"
            if not rate or not all(isinstance(rate.get(k), (float, int)) and math.isfinite(rate[k]) and rate[k] >= 0 for k in ("input", "output")):
                raise ValueError("Rate missing")
            snapshot["models"][model["id"]] = {"status": "available", "input_per_million": rate["input"],
                "output_per_million": rate["output"], "source": source, "source_sha256": source_hash,
                "note": note, "provider": provider, "model": model["model"], "base_url": model["base_url"],
                "context_tiers": rate.get("tiers", [])}
        except (OSError, ValueError, KeyError) as exc:
            snapshot["models"][model["id"]] = {"status": "unavailable", "reason": type(exc).__name__}
    return snapshot


def estimate(usage, rate):
    if not rate or rate.get("status") != "available" or usage is None:
        return None
    values = [usage.get("input_tokens"), usage.get("output_tokens")]
    if any(type(v) is not int or v < 0 for v in values):
        return None
    return (values[0] * rate["input_per_million"] + values[1] * rate["output_per_million"]) / 1_000_000


def reservation(limits, rate):
    # Reserve for both possible writing requests after exploration. This is a
    # conservative scheduling allowance, not an API-side hard billing cap.
    from .writing import MAX_REQUESTS
    if rate.get("context_tiers") and any(t.get("tier", {}).get("size", 0) <= limits["context_tokens"] for t in rate["context_tiers"]):
        raise ValueError("Configured context crosses a price tier; lower it or add tier-aware accounting")
    return estimate({"input_tokens": (limits["steps"] + MAX_REQUESTS) * limits["context_tokens"],
                     "output_tokens": (limits["steps"] + MAX_REQUESTS) * limits["output_tokens"]}, rate)
