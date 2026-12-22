"""Separate an unusable review from failures that must stop scheduling."""
import math

from .common import read_json
from .contract import completed, parse_events, usage_from_events


def accounted(result):
    amount = result.get('cost_estimate_usd')
    return (result.get('cost_complete') is True and bool(result.get('usage'))
            and type(amount) in (int, float) and math.isfinite(amount) and amount >= 0)


def blocks_run(result):
    if not accounted(result):
        return True
    if result.get('workload') == 'bot' and result.get('failure_scope') == 'case' and result.get('mode') != 'smoke':
        return False
    if result.get('status') == 'format_valid':
        return False
    return (result.get('mode') == 'smoke' or result.get('failure_kind') not in
            ('invalid_review', 'review_limit') or result.get('failure_scope') != 'review')


def opencode_length_receipt(events):
    """Require a terminal usage receipt for every started model round."""
    if not events or events[-1].get('type') != 'step_finish':
        return False
    if events[-1].get('part', {}).get('reason') != 'length':
        return False
    return opencode_round_receipts(events)


def opencode_round_receipts(events):
    """Every started request must have its own valid, matching usage receipt."""
    active, seen, sessions = None, set(), set()
    for event in events:
        kind, part = event.get('type'), event.get('part', {})
        if kind not in ('step_start', 'step_finish'):
            continue
        message, session = part.get('messageID'), part.get('sessionID')
        if not message or not session:
            return False
        sessions.add(session)
        if kind == 'step_start':
            if active or message in seen:
                return False
            active = (message, session)
            seen.add(message)
        else:
            if active != (message, session) or part.get('reason') not in ('tool-calls', 'stop', 'length'):
                return False
            # Validate each receipt separately, not just a plausible subtotal.
            if usage_from_events([event]) is None:
                return False
            active = None
    usage = usage_from_events(events)
    return bool(seen) and active is None and len(sessions) == 1 and usage is not None and usage['calls'] == len(seen)


def opencode_guard_stop(events, attempt, exceptions, exit_code):
    """Recognize only our pre-request round guard, never a generic runtime error."""
    message = 'Review round limit reached without a final answer; no further model request permitted'
    if exit_code not in (0, 1) or len(events) < 2:
        return False
    error = events[-1]
    if (error.get('type') != 'error' or error.get('error', {}).get('name') != 'UnknownError'
            or error.get('error', {}).get('data', {}).get('message') != message
            or events[-2].get('type') != 'step_finish'
            or events[-2].get('part', {}).get('reason') != 'tool-calls'):
        return False
    if any(e.get('type') == 'error' for e in events[:-1]):
        return False
    for exception in exceptions:
        kind = exception.get('exception_type')
        detail = exception.get('exception_message', '')
        # Harbor labels command exits by searching all stdout, including
        # quoted source. Auth, network and other keywords can therefore relabel
        # this guard. Recognize the command-exit wrapper, not its inferred label;
        # the exact terminal event, absence of earlier errors and complete round
        # receipts below independently prove that no request was left open.
        command_exit = (kind == 'NonZeroAgentExitCodeError' or
                        (detail.startswith('Command failed (exit 1):') and '\nstdout: ' in detail))
        if not command_exit or message not in detail:
            return False
    if not opencode_round_receipts(events[:-1]):
        return False
    try:
        receipt = read_json(attempt / 'receipt.json')
        job = read_json(attempt / 'job.json')
        guard = job['agents'][0]['kwargs']['opencode_config']['plugin'][0][1]
        limit = receipt['limits']['steps']
        return (type(limit) is int and guard['maxRounds'] == limit
                and usage_from_events(events)['calls'] == limit)
    except (OSError, KeyError, ValueError, IndexError, TypeError):
        return False


def classify(result, attempt, model, exit_code):
    """Use structured engine events, never keywords in model-written reviews.

    A usage subtotal alone cannot prove a timed-out request was fully accounted.
    Only explicit terminal limit results can establish accounting independently
    of successful review completion. Transport/auth/runner errors stay blocking.
    """
    result['engine_exit_code'] = exit_code
    engine = model.get('engine', 'opencode')
    logs = list((attempt / 'jobs').glob('**/agent/' + engine + '.txt'))
    events = parse_events(logs[0].read_text()) if len(logs) == 1 else []
    exceptions = [d for p in (attempt / 'jobs').glob('**/result.json') if (d := read_json(p).get('exception_info'))]
    event_error = any(e.get('type') == 'error' or
                      (e.get('type') == 'assistant' and e.get('error')) for e in events)
    final = next((e for e in reversed(events) if e.get('type') == 'result'), {})
    # With a writing request, total usage also holds its receipts.
    explored = result.get('explore_usage', result.get('usage'))
    terminal_limit = (engine == 'claude-code' and final.get('subtype') == 'error_max_turns'
                      and final.get('is_error') is True and exit_code in (0, 1)
                      and not event_error and not exceptions
                      and usage_from_events(events) == explored)
    terminal_limit = terminal_limit or (
        engine == 'opencode' and exit_code == 0 and not event_error and not exceptions
        and opencode_length_receipt(events) and usage_from_events(events) == explored)
    terminal_limit = terminal_limit or (
        engine == 'opencode' and opencode_guard_stop(events, attempt, exceptions, exit_code)
        and usage_from_events(events) == explored)
    stopped_cleanly = not exit_code and not exceptions and not event_error and completed(events)
    if result.get('writing'):
        # Exploration ended at a known point and the harness asked for the review.
        if (terminal_limit or stopped_cleanly) and result['writing']['complete'] and result.get('cost_estimate_usd') is not None:
            result['cost_complete'] = True
            if result['status'] != 'format_valid':
                result.update(failure_kind='invalid_review', failure_scope='review')
        else:
            result.update(status='failed', findings=[], failure_kind='runtime_or_provider', failure_scope='run',
                          cost_complete=False,
                          error='Provider or runner stopped; inspect the saved log (no automatic retry or API fallback).')
    elif terminal_limit and result.get('usage') and result.get('cost_estimate_usd') is not None:
        result.update(status='failed', findings=[], cost_complete=True,
                      failure_kind='review_limit', failure_scope='review',
                      error='Review reached its token or turn limit. Terminal usage was recorded; this attempt will not be retried automatically.')
    elif exit_code or exceptions or event_error or (final and final.get('subtype') != 'success'):
        result.update(status='failed', findings=[], failure_kind='runtime_or_provider', failure_scope='run',
                      cost_complete=False,
                      error='Provider or runner stopped; inspect the saved log (no automatic retry or API fallback).')
    elif result.get('status') != 'format_valid':
        result.update(failure_kind='invalid_review', failure_scope='review')
    if not accounted(result):
        result['failure_scope'] = 'run'
    result['continuation'] = 'stop' if blocks_run(result) else (
        'continue_other_reviews' if result.get('status') != 'format_valid' else 'completed')
    return result
