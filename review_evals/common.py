import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HARBOR_VERSION = "0.27.0"
OPENCODE_VERSION = "1.19.6"
CLAUDE_CODE_VERSION = "2.1.334"


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def review_key(result):
    """Identity of a saved review; report-time annotations are not part of it."""
    return digest({k: v for k, v in result.items() if k != 'guide_assessment'})


def slug(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", value):
        raise ValueError("Use a short name containing letters, numbers, dots, underscores or hyphens.")
    return value
