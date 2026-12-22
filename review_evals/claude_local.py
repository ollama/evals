"""Fresh, read-only Claude Code sessions using the customer's native login.

No credential files are read, copied, mounted or exported by this adapter.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import now, read_json, write_json
from .prompts import prompt


def subscription(model):
    return model.get('auth') == 'claude-code-subscription'


def native_env():
    # Keep native login discovery, not the guiding agent's API keys, endpoint,
    # session identifiers or provider switches. Auth remains owned by Claude.
    allowed = {'PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL',
               'CLAUDE_CONFIG_DIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR'}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    env.update(DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
               DISABLE_PROMPT_CACHING='1')
    return env


def inspect_cli():
    """Only return nonsecret, allowlisted status; never relay raw auth output."""
    binary = shutil.which('claude')
    if not binary:
        raise ValueError('Install Claude Code and sign in using claude auth login')
    with tempfile.TemporaryDirectory(prefix='review-eval-auth-') as cwd:
        def call(args):
            return subprocess.run([binary, *args], cwd=cwd, env=native_env(),
                                  capture_output=True, text=True, timeout=15)
        version = call(['--version'])
        import re
        match = re.fullmatch(r'(\d+\.\d+\.\d+) \(Claude Code\)\s*', version.stdout)
        if version.returncode or not match:
            raise ValueError('Could not identify the installed Claude Code version')
        help_result = call(['--help'])
        required = ('--restricted', '--safe-mode', '--strict-mcp-config', '--no-session-persistence')
        if help_result.returncode or not all(flag in help_result.stdout for flag in required):
            raise ValueError('Update Claude Code: this runner requires restricted and safe modes')
        status = call(['--safe-mode', 'auth', 'status', '--json'])
        try:
            auth = json.loads(status.stdout)
        except ValueError:
            auth = {}
        return {'version': match[1], 'authenticated': status.returncode == 0
                and auth.get('loggedIn') is True and auth.get('authMethod') == 'claude.ai'
                and auth.get('apiProvider') == 'firstParty'}


def checks(model):
    conflicts = [k for k in os.environ if os.environ[k] and
                 (k.startswith('ANTHROPIC_') or k.startswith('CLAUDE_CODE_USE_')
                  or k in ('CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_API_KEY'))]
    result = [{'name': model['id'] + ' subscription authentication configuration',
               'ok': not conflicts,
               'detail': 'Unset conflicting API/token/provider variables before using native login'
                         if conflicts else 'Native Claude Code login; no exported token'}]
    try:
        info = inspect_cli()
        result += [{'name': model['id'] + ' Claude Code version',
                    'ok': info['version'] == model['claude_code_version'],
                    'detail': 'Installed ' + info['version'] + '; configured ' + model['claude_code_version']},
                   {'name': model['id'] + ' subscription login', 'ok': info['authenticated'],
                    'detail': 'Signed in; smoke still required' if info['authenticated'] else
                              'Run claude auth login yourself and choose your Claude subscription'}]
    except (ValueError, OSError, subprocess.TimeoutExpired):
        result.append({'name': model['id'] + ' native Claude Code', 'ok': False,
                       'detail': 'Install/update Claude Code and sign in; no credentials were displayed'})
    return result


def doctor(config=None):
    from .engine import doctor as api_doctor
    models = (config or {}).get('models', [])
    result = api_doctor({**(config or {}), 'models': [m for m in models if not subscription(m)]})
    for model in models:
        if subscription(model):
            result.extend(checks(model))
    return result


def prepare_native(case_path, area, model, limits):
    # Review source is copied later into a fresh OS temp directory, outside the
    # eval checkout, answer keys, previous sessions and customer working tree.
    write_json(area / 'job.json', {'engine': 'claude-code', 'auth': model['auth'],
               'claude_code_version': model['claude_code_version'],
               'model': model['model'], 'case_path': str(case_path), 'limits': limits})


def run_native(config_file):
    job = read_json(config_file)
    area = config_file.parent
    receipt = read_json(area / 'receipt.json')
    failed = [c for c in checks(receipt['model']) if not c['ok']]
    if failed:
        raise ValueError('Native Claude Code preflight failed; run doctor before retrying')
    output = area / 'jobs/native/agent/claude-code.txt'
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='review-eval-claude-') as tmp:
        workspace = Path(tmp).resolve()
        source = Path(job['case_path'])
        for folder in ('source', 'before'):
            shutil.copytree(source / folder, workspace / folder)
        shutil.copyfile(source / 'change.diff', workspace / 'change.diff')
        write_json(area / 'native-workspace.json', {'path': str(workspace)})
        limits = job['limits']
        command = [shutil.which('claude'), '--print', '--verbose', '--output-format', 'stream-json',
                   '--model', job['model'], '--effort', receipt['model']['effort'],
                   '--max-turns', str(limits['steps']), '--restricted', '--safe-mode',
                   '--tools', 'Read,Grep,Glob', '--allowedTools', 'Read,Grep,Glob',
                   '--permission-mode', 'dontAsk', '--strict-mcp-config',
                   '--mcp-config', '{"mcpServers":{}}', '--setting-sources', '',
                   '--settings', '{"disableAllHooks":true,"autoMemoryEnabled":false}',
                   '--disable-slash-commands', '--no-session-persistence', '--no-chrome']
        env = native_env()
        env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] = str(limits['output_tokens'])
        instruction = prompt(receipt['case']['kind']).replace('/workspace', str(workspace))
        with output.open('w') as log, (area / 'native-stderr.log').open('w') as errors:
            try:
                proc = subprocess.run(command, input=instruction, cwd=workspace, env=env,
                                      text=True, stdout=log, stderr=errors,
                                      timeout=limits['timeout_sec'])
                return proc.returncode
            except subprocess.TimeoutExpired:
                return 124  # Preserve partial events; never retry or switch auth.


def collect_native(attempt, case, model, rate):
    from .contract import completed, final_review, parse_events, usage_from_events, check_reads
    from .pricing import estimate
    log = attempt / 'jobs/native/agent/claude-code.txt'
    events = parse_events(log.read_text()) if log.exists() else []
    usage = usage_from_events(events)
    result = {'model_id': model['id'], 'engine': 'claude-code', 'auth': model['auth'],
              'claude_code_version': model['claude_code_version'], 'case_id': case['id'],
              'mode': case['mode'], 'status': 'failed', 'quality': 'not_assessed',
              'findings': [], 'recorded_at': now(), 'usage': usage, 'pricing': rate,
              'error': None, 'cost_estimate_usd': estimate(usage, rate),
              'cost_basis': 'api_equivalent_estimate', 'billed_cost_usd': None,
              'billing_note': 'Claude subscription usage; billed cost unavailable. API-equivalent estimate is not an invoice or subscription savings.'}
    final = next((e for e in reversed(events) if e.get('type') == 'result'), {})
    actual = final.get('modelUsage')
    # Refuse to price a silent fallback or unreported auxiliary model as the
    # requested baseline. Claude's own dollar field is never a billed receipt.
    if not isinstance(actual, dict) or set(actual) != {model['model']}:
        result['cost_estimate_usd'] = None
        result['pricing_error'] = 'Actual model usage missing or differs from configured model; API-equivalent estimate unavailable'
    result['cost_complete'] = completed(events) and result['cost_estimate_usd'] is not None
    try:
        review = final_review(events, case)
        if not completed(events):
            raise ValueError('Review did not finish successfully; inspect the saved trial')
        workspace = read_json(attempt / 'native-workspace.json')['path']
        result['read_paths'] = check_reads(events, workspace)
        result.update(review)
        result['status'] = 'format_valid'
    except (ValueError, KeyError, TypeError, OSError) as exc:
        result['error'] = str(exc)
    return result
