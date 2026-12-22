"""Validate saved review output and read usage from engine event logs."""
import json
from pathlib import PurePosixPath


def validate_review(value, manifest):
    if not isinstance(value, dict) or not isinstance(value.get("summary"), str):
        raise ValueError("Expected a review object with summary")
    if not isinstance(value.get("limitations"), list) or not all(isinstance(v, str) for v in value["limitations"]):
        raise ValueError("limitations must be a list of strings")
    if not isinstance(value.get("findings"), list) or len(value["findings"]) > 100:
        raise ValueError("findings must be a list of at most 100 items")
    ids, cited, uncited = set(), [], []
    for finding in value["findings"]:
        if not isinstance(finding, dict):
            raise ValueError("Invalid finding")
        for key in ("id", "file", "title", "root_cause", "evidence"):
            if not isinstance(finding.get(key), str) or not finding[key].strip():
                raise ValueError(f"Missing finding field: {key}")
        if finding["id"] in ids:
            raise ValueError("Duplicate finding IDs")
        ids.add(finding["id"])
        if finding.get("severity") not in ("critical", "high", "medium", "low"):
            raise ValueError("Invalid severity")
        if finding.get("confidence") not in ("high", "medium"):
            raise ValueError("Invalid confidence")
        if finding.get("side") not in ("head", "base"):
            raise ValueError("side must be head or base")
        # One wrong citation sets that finding aside; it does not discard the
        # rest of a completed review.
        path = PurePosixPath(finding["file"])
        files = manifest["files" if finding["side"] == "head" else "before_files"]
        metadata = files.get(finding["file"])
        problem = None
        if path.is_absolute() or ".." in path.parts:
            problem = "Finding path must be relative"
        elif not metadata or type(finding.get("line")) is not int or type(finding.get("end_line")) is not int:
            problem = "Unknown path or invalid line range"
        elif not 1 <= finding["line"] <= finding["end_line"] <= metadata["lines"]:
            problem = "Finding line range is outside the cited file"
        if problem:
            uncited.append({**finding, "citation_problem": problem})
        else:
            cited.append(finding)
    value["findings"], value["uncited_findings"] = cited, uncited
    return value


def parse_events(text):
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # CLI installation/status messages are not provider events.
        if isinstance(event, dict):
            events.append(event)
    return events


def final_review(events, manifest):
    results = [e for e in events if e.get("type") == "result"]
    texts = ([results[-1].get("result", "")] if results else
             [e.get("part", {}).get("text", "") for e in events if e.get("type") == "text"])
    if not texts:
        raise ValueError("No final text response")
    # Do not silently fish an early valid answer out of a later failed response.
    return review_from_text(texts[-1], manifest)


def review_from_text(text, manifest):
    text = text.strip()
    # Ignore complete, unrelated objects in the preamble (e.g. Go Type{}).
    # Never fish a review out of a nested envelope, an earlier message, or a
    # truncated object. The first object with review fields must be complete
    # and final, and must satisfy the full schema and location checks.
    cursor = 0
    while True:
        start = text.find('{', cursor)
        if start < 0:
            raise ValueError('No review JSON object in final response')
        literal = False
        candidate = text[start:]
        fenced = text[:start].rstrip().endswith('```json')
        if fenced:
            if not text.endswith('```') or text.count('```') != 2:
                raise ValueError('Ambiguous or incomplete review fence')
            candidate = candidate[:-3].rstrip()
        try:
            value, end = json.JSONDecoder().raw_decode(candidate)
        except json.JSONDecodeError:
            import ast
            try:
                value = ast.literal_eval(candidate)
                value = json.loads(json.dumps(value, allow_nan=False))
                end = len(candidate)
            except (ValueError, SyntaxError, TypeError, RecursionError):
                raise ValueError('Final response is not a complete JSON object or literal dictionary') from None
            literal = True
        if not isinstance(value, dict) or not any(k in value for k in ('summary', 'limitations', 'findings')):
            cursor = start + end
            continue
        if candidate[end:].strip():
            raise ValueError('Unexpected text after final review object')
        review = validate_review(value, manifest)
        review['output_format'] = (('literal_dictionary' if literal else 'json')
                                  + ('_with_preamble' if start else '')
                                  + ('_fence' if fenced else ''))
        return review


def usage_from_events(events):
    """OpenCode 1.19.6 stores output EXCLUDING reasoning and input EXCLUDING cache.

    See packages/opencode/src/session/session.ts:getUsage at v1.19.6. Harbor's
    ATIF summary currently omits reasoning and cache-write totals; use raw events.
    Missing/zero-normalized receipts cannot establish a free model invocation.
    """
    results = [e for e in events if e.get("type") == "result"]
    if results:
        # Claude Code's result usage is session-wide. Never add its per-message
        # usage again. Anthropic-format output includes thinking; no subset
        # count is exposed, so it remains unavailable.
        usage = results[-1].get("usage", {})
        names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        values = [usage.get(k) for k in names]
        if any(type(v) is not int or v < 0 for v in values) or not values[1] or not sum(values[::2]):
            return None
        raw_input, output, read, write = values
        return {"input_tokens": raw_input + read + write, "output_tokens": output,
                "reasoning_tokens": None, "cache_read_tokens": read, "cache_write_tokens": write,
                "calls": len({e.get('message', {}).get('id') for e in events if e.get('type') == 'assistant'})}
    totals = {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
              "cache_read_tokens": 0, "cache_write_tokens": 0, "calls": 0}
    seen = set()
    for event in events:
        if event.get("type") != "step_finish":
            continue
        part = event.get("part", {})
        identity = part.get("id")
        if identity and identity in seen:
            continue
        if identity:
            seen.add(identity)
        tokens = part.get("tokens", {})
        cache = tokens.get("cache", {})
        values = [tokens.get("input"), tokens.get("output"), tokens.get("reasoning"), cache.get("read"), cache.get("write")]
        if any(type(v) is not int or v < 0 for v in values):
            return None
        raw_input, raw_output, reasoning, read, write = values
        totals["input_tokens"] += raw_input + read + write
        totals["output_tokens"] += raw_output + reasoning
        totals["reasoning_tokens"] += reasoning
        totals["cache_read_tokens"] += read
        totals["cache_write_tokens"] += write
        totals["calls"] += 1
    if not totals["calls"] or not totals["input_tokens"] or not totals["output_tokens"]:
        return None
    if totals["reasoning_tokens"] == 0 and any(e.get("type") == "reasoning" for e in events):
        # A zero-normalized SDK field is not evidence that thinking was free.
        # Its unsplit completion count remains in total output.
        totals["reasoning_tokens"] = None
    return totals


def completed(events):
    results = [e for e in events if e.get("type") == "result"]
    if results:
        return results[-1].get("subtype") == "success" and results[-1].get("is_error") is False
    finishes = [e.get("part", {}) for e in events if e.get("type") == "step_finish"]
    return bool(finishes) and finishes[-1].get("reason") == "stop" and not any(e.get("type") == "error" for e in events)


def check_reads(events, workspace='/workspace'):
    """A valid empty JSON answer is not a smoke pass if the code was unreadable."""
    paths, calls = set(), {}
    for event in events:
        part = event.get("part", {})
        if event.get("type") == "tool_use" and part.get("tool") == "read":
            state = part.get("state", {})
            if state.get("status") == "completed":
                paths.add(state.get("input", {}).get("filePath", ""))
        message = event.get("message", {})
        content = message.get("content", [])
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block.get("name") == "Read":
                calls[block.get("id")] = block.get("input", {}).get("file_path", "")
            if block.get("type") == "tool_result" and not block.get("is_error"):
                path = calls.get(block.get("tool_use_id"))
                if path:
                    paths.add(path)
    if workspace + "/change.diff" not in paths or not any(p.startswith(workspace + "/source/") or p.startswith(workspace + "/before/") for p in paths):
        raise ValueError("Review must successfully read the diff and at least one source file")
    return sorted(paths)
