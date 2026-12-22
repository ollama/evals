import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from review_evals.catalog import initial_config
from review_evals.review import fingerprint

HOOK = Path(__file__).resolve().parents[1] / 'review_evals/rounds.mjs'


class RoundLimitTests(unittest.TestCase):
    def test_hook_counts_rounds_per_session_and_permits_none_beyond_the_limit(self):
        if not shutil.which('node'):
            self.skipTest('Node is needed for the OpenCode hook test')
        script = '''
import assert from 'node:assert/strict';
const module = await import(MODULE);
assert.ok(Object.values(module).every(entry => typeof entry === 'function'));
const {default: plugin} = module;
const STOP = 'Review round limit reached without a final answer; no further model request permitted';
await assert.rejects(() => plugin({}, {maxRounds: 0}));
const hooks = await plugin({}, {maxRounds: 3, outputTokens: 64000});
assert.deepEqual(Object.keys(hooks).sort(), ['chat.params', 'experimental.chat.system.transform']);
const round = async (sessionID) => {
  const out = {system: []};
  await hooks['experimental.chat.system.transform']({sessionID}, out);
  return out.system.join(' ');
};
await assert.rejects(() => round(undefined));
await assert.rejects(() => hooks['chat.params']({sessionID:'a'}, {}), /round state/);
const first = await round('a');
assert.match(first, /at most 3 rounds/);
const params = {};
await hooks['chat.params']({sessionID:'a'}, params);
assert.equal(params.maxOutputTokens, 64000);
assert.equal(await round('a'), first);  // identical text keeps the prompt prefix cacheable
assert.equal(await round('b'), first);
assert.match(await round('a'), /last of 3 rounds\\. Return the review JSON now/);
await assert.rejects(() => round('a'), new RegExp(STOP));
assert.equal(await round('b'), first);
'''.replace('MODULE', json.dumps(HOOK.as_uri()))
        subprocess.run(['node', '--input-type=module', '-e', script], check=True, capture_output=True)

    def test_stop_message_matches_the_one_accounting_recognizes(self):
        from review_evals import outcomes
        import inspect
        message = HOOK.read_text().split("const STOP = '")[1].split("';")[0]
        self.assertIn("message = '" + message + "'", inspect.getsource(outcomes.opencode_guard_stop))

    def test_reviewer_changes_invalidate_saved_reviewer_identity(self):
        config = initial_config(['glm-5.3-flash'], 5)
        model = config['models'][0]
        before = fingerprint(model, config['limits'])
        original = Path.read_bytes
        for name in ('rounds.mjs', 'writing.py'):
            def changed(path):
                return original(path) + (b'\n// changed' if path.name == name else b'')
            with patch.object(Path, 'read_bytes', changed):
                self.assertNotEqual(before, fingerprint(model, config['limits']))
