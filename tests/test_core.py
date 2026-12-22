import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_evals.catalog import initial_config, validate_config, review_limits
from review_evals.cases import prepare, check_case, excluded, git, read_blobs
from review_evals.common import write_json
from review_evals.contract import validate_review, final_review, usage_from_events, completed, check_reads
from review_evals.engine import make_smoke_case, build_task, job_config, validate_job, agent_config
from review_evals.pricing import ollama_rates, estimate, refresh
from review_evals.report import render
from review_evals.sampling import samples


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_model_output_allowance_is_explicit_validated_and_planned(self):
        from review_evals.experiment import plan
        from review_evals.common import now
        config = initial_config(['deepseek-v4.1-flash', 'glm-5.3-flash'], 10)
        validate_config(config)
        deepseek, glm = config['models']
        self.assertEqual(review_limits(deepseek, config['limits'])['output_tokens'], 64000)
        self.assertEqual(review_limits(glm, config['limits'])['output_tokens'], 16000)
        shared = {k:v for k,v in deepseek.items() if k != 'output_tokens'}
        self.assertEqual(review_limits(shared, config['limits'])['output_tokens'], 16000)
        rates = {m['id']:{'status':'available','input_per_million':.3,'output_per_million':1.2,
                          **{k:m[k] for k in ('provider','model','base_url')}} for m in config['models']}
        write_json(self.root/'prices.json', {'fetched_at':now(), 'models':rates})
        with patch('review_evals.review.selected_cases', return_value=[(self.root, {'id':'fixture'})]):
            items = plan(self.root, config)['items']
        self.assertEqual(items[0]['limits']['output_tokens'], 64000)
        self.assertGreater(items[0]['per_attempt_allowance_usd'], items[1]['per_attempt_allowance_usd'])
        for invalid in (True, 0, 64001, '64000'):
            deepseek['output_tokens'] = invalid
            with self.assertRaises(ValueError):
                validate_config(config)

    def test_live_pricing_parser_uses_standard_not_off_peak(self):
        markup = '<table><tr><td>model</td><td>$0.30</td><td>$0.01</td><td>$1.20</td></tr><tr><td>model (Off-Peak)</td><td>$0.15</td><td>$0.005</td><td>$0.60</td></tr></table>'
        self.assertEqual(ollama_rates(markup), {"model": {"input": .3, "output": 1.2}})

    def test_reservation_covers_exploration_and_both_writing_requests(self):
        from review_evals.pricing import reservation
        rate = {'status': 'available', 'input_per_million': 1, 'output_per_million': 2}
        self.assertAlmostEqual(reservation({'steps': 3, 'context_tokens': 100, 'output_tokens': 50}, rate), .001)

    def test_missing_price_or_usage_is_not_free(self):
        self.assertIsNone(estimate({"input_tokens": 100, "output_tokens": 50}, {}))
        self.assertIsNone(estimate(None, {"status": "available", "input_per_million": 1, "output_per_million": 1}))
        self.assertIsNone(usage_from_events([]))

    def test_pricing_failure_does_not_substitute_rates(self):
        model = initial_config(["glm-5.3-flash"], 5)["models"]
        result = refresh(model, loader=lambda _: "bad markup")
        self.assertEqual(result["models"]["glm-5.3-flash"]["status"], "unavailable")

    def test_custom_endpoint_does_not_inherit_cloud_price(self):
        model = initial_config(["glm-5.3-flash"], 5)["models"]
        model[0]["base_url"] = "http://localhost:11434/v1"
        result = refresh(model, loader=lambda _: self.fail("should not fetch"))
        self.assertEqual(result["models"]["glm-5.3-flash"]["status"], "unavailable")

    def test_usage_adds_reasoning_and_cache_exactly_once(self):
        event = {"type": "step_finish", "part": {"id": "x", "reason": "stop", "tokens": {
            "input": 100, "output": 20, "reasoning": 80, "cache": {"read": 50, "write": 30}}}}
        usage = usage_from_events([event, event])
        self.assertEqual(usage["input_tokens"], 180)
        self.assertEqual(usage["output_tokens"], 100)
        self.assertEqual(usage["calls"], 1)
        self.assertTrue(completed([event]))
        event["part"]["reason"] = "length"
        self.assertFalse(completed([event]))

    def test_partial_or_normalized_zero_usage_remains_unknown(self):
        self.assertIsNone(usage_from_events([{"type": "step_finish", "part": {"tokens": {"input": 10}}}]))
        self.assertIsNone(usage_from_events([{"type": "step_finish", "part": {"tokens": {
            "input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}}}]))

    def test_claude_aggregate_usage_is_not_added_to_messages(self):
        result = {"type": "result", "subtype": "success", "is_error": False,
                  "usage": {"input_tokens": 100, "output_tokens": 200,
                            "cache_read_input_tokens": 30, "cache_creation_input_tokens": 40}}
        usage = usage_from_events([{"type": "assistant", "message": {"id": "a", "usage": result["usage"]}}, result])
        self.assertEqual(usage["input_tokens"], 170)
        self.assertEqual(usage["output_tokens"], 200)
        self.assertIsNone(usage["reasoning_tokens"])
        self.assertTrue(completed([result]))
        result["subtype"] = "error_max_turns"
        self.assertFalse(completed([result]))

    def test_unreadable_source_cannot_pass_smoke(self):
        with self.assertRaises(ValueError):
            check_reads([])
        events = [{"type": "tool_use", "part": {"tool": "read", "state": {
            "status": "completed", "input": {"filePath": path}}}}
                  for path in ["/workspace/change.diff", "/workspace/source/a.py"]]
        self.assertEqual(len(check_reads(events)), 2)

    def test_output_location_does_not_become_quality_score(self):
        case = {"files": {"a.py": {"lines": 5}}, "before_files": {}}
        finding = {"id": "F1", "file": "a.py", "line": 2, "end_line": 3, "side": "head",
                   "severity": "high", "confidence": "high", "title": "Claim", "root_cause": "Claim", "evidence": "Claim"}
        review = {"summary": "Claim", "limitations": [], "findings": [finding]}
        self.assertNotIn("score", validate_review(review, case))
        wrong = {**finding, "id": "F2", "line": 0}
        review["findings"] = [finding, wrong]
        checked = validate_review(review, case)
        self.assertEqual(checked["findings"], [finding])
        self.assertEqual(checked["uncited_findings"], [{**wrong, "citation_problem": "Finding line range is outside the cited file"}])
        review["findings"] = [{**finding, "severity": "urgent"}]
        with self.assertRaises(ValueError):
            validate_review(review, case)

    def test_never_recover_early_valid_answer_after_bad_final(self):
        events = [{"type": "text", "part": {"text": '{"summary":"ok","limitations":[],"findings":[]}'}},
                  {"type": "text", "part": {"text": "truncated"}}]
        with self.assertRaises(ValueError):
            final_review(events, {"files": {}, "before_files": {}})

    def test_incidental_code_object_in_preamble_is_not_the_review(self):
        valid = '{"summary":"ok","limitations":[],"findings":[]}'
        manifest = {"files": {}, "before_files": {}}
        prefix = 'Checked errors.As(err, &api.GraphQLError{}).\n'
        for text in (prefix + valid, prefix + '```json\n' + valid + '\n```'):
            review = final_review([{'type': 'result', 'result': text}], manifest)
            self.assertEqual(review['summary'], 'ok')
            self.assertEqual(review['findings'], [])
        for text in (prefix + valid + ' more text', prefix + valid + valid,
                     prefix + valid[:-1], '{"envelope":' + valid + '}',
                     '{"summary":"incomplete"} ' + valid):
            with self.subTest(text=text), self.assertRaises(ValueError):
                final_review([{'type': 'result', 'result': text}], manifest)

    def test_only_complete_final_json_with_preamble_is_normalized(self):
        valid = '{"summary":"ok","limitations":[],"findings":[]}'
        events = [{"type": "result", "result": "Explanation.\n" + valid}]
        self.assertEqual(final_review(events, {"files": {}, "before_files": {}})["output_format"], "json_with_preamble")
        wrapped = "Explanation.\n\n```json\n" + valid + "\n```"
        self.assertEqual(final_review([{"type": "result", "result": wrapped}],
                                     {"files": {}, "before_files": {}})["output_format"], "json_with_preamble_fence")
        for invalid in [wrapped + '\nmore text', wrapped + wrapped, 'Earlier ' + valid + '\n' + wrapped]:
            with self.assertRaises(ValueError):
                final_review([{"type": "result", "result": invalid}], {"files": {}, "before_files": {}})
        for invalid in [valid + 'unfinished', valid + valid, valid[:-1]]:
            with self.assertRaises(ValueError):
                final_review([{"type": "result", "result": invalid}], {"files": {}, "before_files": {}})

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root / "repo"), *args]).decode().strip()

    def make_repo(self):
        repo = self.root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (repo / "a.py").write_text("value = 1\n")
        (repo / ".env").write_text("DUMMY=fixture\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        (repo / "a.py").write_text("value = 2\n")
        self.git("commit", "-qam", "head")
        return repo, base

    def test_snapshot_is_pinned_excludes_secrets_and_detects_tampering(self):
        repo, base = self.make_repo()
        case = prepare(self.root / "state", repo, base, "HEAD", "test")
        self.assertFalse((case / "source/.env").exists())
        self.assertEqual(check_case(case)["changed_files"], ["a.py"])
        (case / "source/a.py").write_text("tampered")
        with self.assertRaises(ValueError):
            check_case(case)

    def test_changed_secret_fails_instead_of_partial_review(self):
        repo, base = self.make_repo()
        (repo / ".env").write_text("DUMMY=changed-fixture\n")
        self.git("commit", "-qam", "secret change")
        with self.assertRaises(ValueError):
            prepare(self.root / "state", repo, base, "HEAD", "test")

    def test_secret_paths_are_case_insensitive_and_keep_source_files(self):
        for name in ("credentials.json", "config/CREDENTIALS.JSON", "Secrets.prod.yml",
                     "dir/.env.local", "dir/.AWS/credentials", ".ssh/config", "x/.kube/config",
                     "dir/.docker/config.json", "application_default_credentials.json",
                     "serviceAccountKey.json", "api/service-account.json", "client_secret_123.json",
                     "project-firebase-adminsdk-123.json", "config/master.key", "k/id_ecdsa",
                     "keys/AuthKey_123.p8", "terraform.tfstate.backup", "secrets.yaml.enc",
                     "dir/.git-credentials", "auth.json", "Tokens.json", "x/.NPMRC"):
            with self.subTest(name=name):
                self.assertTrue(excluded(name))
        for name in ("src/credentials.py", "secrets.ts", "docs/secrets.md", "config.json",
                     "tests/test_credentials.py", "service-account.go", "src/secrets/index.js"):
            with self.subTest(name=name):
                self.assertFalse(excluded(name))

    def test_credential_files_never_enter_review_workspaces(self):
        repo, _ = self.make_repo()
        (repo / "config").mkdir()
        secret = "config/Credentials.json"
        (repo / secret).write_text("private fixture marker")
        self.git("add", "-f", secret)
        self.git("commit", "-qm", "add fixture")
        base = self.git("rev-parse", "HEAD")
        (repo / "a.py").write_text("value = 3\n")
        self.git("commit", "-qam", "ordinary change")
        case = prepare(self.root / "state", repo, base, "HEAD", "test", max_file_mb=5)
        self.assertIn(secret, check_case(case)["excluded_unchanged_files"])
        task = build_task(case, self.root / "task")
        for path in (case, task / "environment"):
            for folder in ("before", "source"):
                self.assertFalse((path / folder / secret).exists())
            self.assertNotIn("private fixture marker", (path / "change.diff").read_text())

        # A saved case from before this exclusion must also be rejected on resume.
        with patch("review_evals.cases.excluded", side_effect=lambda name: name != secret and excluded(name)):
            legacy = prepare(self.root / "legacy", repo, base, "HEAD", "test")
        self.assertTrue((legacy / "source" / secret).is_file())
        with self.assertRaisesRegex(ValueError, "invalid or missing"):
            check_case(legacy)

    def test_changed_credentials_block_discovery_and_preparation(self):
        repo, _ = self.make_repo()
        for change in ("add", "edit", "delete"):
            base = self.git("rev-parse", "HEAD")
            path = repo / "credentials.json"
            if change == "delete":
                path.unlink()
            else:
                path.write_text(change)
            (repo / "a.py").write_text(f"value = '{change}'\n")
            self.git("add", "-f", "a.py", "credentials.json")
            self.git("commit", "-qm", change)
            with self.subTest(change=change):
                self.assertFalse(samples(repo, history_limit=1)["suggestions"])
                with self.assertRaisesRegex(ValueError, "cannot be safely included"):
                    prepare(self.root / "state", repo, base, "HEAD", change, kind="security")
                self.assertFalse((self.root / "state/cases" / change).exists())

    def test_explicit_snapshot_allowance_preserves_all_files(self):
        repo, base = self.make_repo()
        for name in ('large-a.txt', 'large-b.txt'):
            (repo / name).write_text('x' * 600_000)
        self.git('add', '.')
        self.git('commit', '-qm', 'larger source')
        base = self.git('rev-parse', 'HEAD')
        (repo / 'a.py').write_text('value = 3\n')
        self.git('commit', '-qam', 'small change in larger repository')
        with self.assertRaisesRegex(ValueError, '--max-source-mb'):
            prepare(self.root / 'state', repo, base, 'HEAD', 'too-small', max_source_mb=1)
        path = prepare(self.root / 'state', repo, base, 'HEAD', 'fits', max_source_mb=251)
        case = check_case(path)
        self.assertEqual(case['snapshot_limits']['max_source_mb'], 251)
        self.assertIn('large-a.txt', case['files'])
        self.assertIn('large-b.txt', case['files'])
        for key in ('max_source_mb', 'max_file_mb'):
            for value in (0, -1, True, 1.5):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    prepare(self.root / 'state', repo, base, 'HEAD', 'invalid', **{key: value})

    def test_large_snapshots_warn_and_keep_all_files(self):
        repo, _ = self.make_repo()
        # Many paths can refer to one object. Both size and file count are logical.
        oid = self.git('hash-object', '-w', 'a.py')
        subprocess.run(['git', '-C', str(repo), 'update-index', '--index-info'],
                       input=''.join(f'100644 {oid}\tf{i}.py\n' for i in range(5001)), text=True, check=True)
        for i in range(31):
            (repo / f'large{i}').write_bytes(b'x' * 990_000)
        self.git('add', '--', *(f'large{i}' for i in range(31)))
        self.git('commit', '-qm', 'large tree')
        base = self.git('rev-parse', 'HEAD')
        (repo / 'a.py').write_text('value = 3\n')
        self.git('add', 'a.py')
        self.git('commit', '-qm', 'tiny patch')
        with patch('sys.stderr', new_callable=io.StringIO) as stderr, patch('review_evals.cases.git', wraps=git) as calls:
            path = prepare(self.root / 'state', repo, base, 'HEAD', 'large')
        self.assertEqual(stderr.getvalue().count('exceeds 30 MB'), 1)
        case = check_case(path)
        self.assertEqual(len(case['files']), 5033)
        self.assertEqual(len(case['before_files']), 5033)
        self.assertIsNone(case['snapshot_limits']['max_source_mb'])
        self.assertNotIn('max_files', case['snapshot_limits'])
        reads = [call for call in calls.call_args_list if call.args[1] == 'cat-file']
        self.assertTrue(all(call.args[2] == '--batch' for call in reads))
        requested = [oid for call in reads for oid in call.kwargs['stdin'].splitlines()]
        self.assertEqual(len(requested), 3)
        self.assertEqual(len(set(requested)), 3)

    def test_per_file_override_and_diff_limit(self):
        from review_evals.cli import main
        repo, _ = self.make_repo()
        large = repo / 'large.txt'
        large.write_text('line\n' * 210_000)
        self.git('add', 'large.txt')
        self.git('commit', '-qm', 'large text')
        base = self.git('rev-parse', 'HEAD')
        with large.open('a') as file:
            file.write('new line\n')
        self.git('commit', '-qam', 'small change')
        state = self.root / 'state'
        with self.assertRaisesRegex(ValueError, '--max-file-mb'):
            prepare(state, repo, base, 'HEAD', 'sample')
        result = main(['--state', str(state), 'prepare', '--repo', str(repo), '--base', base,
                       '--head', 'HEAD', '--case', 'sample', '--max-file-mb', '2'])
        self.assertEqual(result, 0)
        case = check_case(state / 'cases/sample')
        self.assertEqual(case['snapshot_limits']['max_file_bytes'], 2_000_000)
        self.assertEqual(case['files']['large.txt']['lines'], 210_001)
        self.assertEqual(case['before_files']['large.txt']['lines'], 210_000)
        with self.assertRaisesRegex(ValueError, '250 KB'):
            prepare(state, repo, base + '^', 'HEAD', 'too-big', max_file_mb=2)

    def test_batch_reuse_exclusions_and_workspace_isolation(self):
        repo, _ = self.make_repo()
        for name, data in [('empty', b''), ('binary', b'a\0b'), ('bad', b'\xff'),
                           ('shared', b'no newline'), ('sub copy', b'no newline')]:
            (repo / name).write_bytes(data)
        self.git('add', '.')
        self.git('commit', '-qm', 'mixed files')
        base = self.git('rev-parse', 'HEAD')
        (repo / 'a.py').write_text('value = 4\n')
        self.git('commit', '-qam', 'small change')
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                state = self.root / str(fallback)
                if fallback:
                    with patch.object(Path, 'hardlink_to', side_effect=OSError):
                        path = prepare(state, repo, base, 'HEAD', 'sample')
                else:
                    path = prepare(state, repo, base, 'HEAD', 'sample')
                case = check_case(path)
                self.assertEqual(case['excluded_unchanged_files'], ['.env', 'bad', 'binary'])
                self.assertEqual(case['files']['empty']['lines'], 0)
                self.assertEqual((path / 'source/shared').read_bytes(), b'no newline')
                task = build_task(path, state / 'task')
                (task / 'environment/source/shared').write_text('different')
                self.assertEqual((task / 'environment/before/shared').read_bytes(), b'no newline')
                check_case(path)

    def test_batch_rejects_missing_or_truncated_objects(self):
        for output in (b'abc missing\n', b'xyz blob 3\nabc\n', b'abc blob 3\na\n'):
            with patch('review_evals.cases.git', return_value=output), self.assertRaises(ValueError):
                list(read_blobs(self.root, {b'abc': 3}))

    def test_harbor_task_and_job_validate_against_pinned_package(self):
        try:
            import harbor
        except ImportError:
            self.skipTest("Install runner extra for Harbor contract test")
        case = make_smoke_case(self.root)
        task = build_task(case, self.root / "task")
        config = initial_config(["glm-5.3-flash"], 5)
        job = job_config(task, config["models"][0], config["limits"], self.root / "attempt")
        validate_job(job, task)
        self.assertEqual(job["environment"]["type"], "docker")
        self.assertNotIn("reference_status", (task / "instruction.md").read_text())
        config["models"][0]["engine"] = "claude-code"
        self.assertEqual(agent_config(config["models"][0], config["limits"])["model_name"], "glm-5.3-flash")
        claude_task = build_task(case, self.root / "claude-task", "claude-code")
        validate_job(job_config(claude_task, config["models"][0], config["limits"], self.root / "claude-attempt"), claude_task)

    def test_config_rejects_embedded_credentials_and_invalid_budget(self):
        for budget in [float("nan"), -1, 0]:
            with self.assertRaises(ValueError):
                validate_config(initial_config(["glm-5.3-flash"], budget))
        config = initial_config(["glm-5.3-flash"], 5)
        config["models"][0]["base_url"] = "https://user:secret@host/v1"
        with self.assertRaises(ValueError):
            validate_config(config)

    def test_report_escapes_model_output_and_keeps_unknown_cost(self):
        row = {"case_id": "<script>bad</script>", "model_id": "model", "mode": "live",
               "status": "failed", "error": "<img src=x onerror=bad>", "quality": "not_assessed", "findings": []}
        report = render(self.root, [row]).read_text()
        self.assertNotIn("<script>bad</script>", report)
        self.assertIn("&lt;script&gt;", report)
        self.assertIn("No usage receipt", report)
        self.assertIn("Incomplete accounting", report)
        self.assertIn('id="attempt-history"', report)
        self.assertNotIn("+ unknown", report)

    def test_completed_cost_excludes_but_preserves_failed_spend(self):
        good = {"case_id": "case", "model_id": "model", "engine": "opencode", "mode": "historical",
                "status": "format_valid", "findings": [], "cost_estimate_usd": .2, "cost_complete": True,
                "usage": {"input_tokens": 10, "output_tokens": 20, "reasoning_tokens": None, "calls": 2}}
        bad = {**good, "status": "failed", "cost_estimate_usd": .1, "cost_complete": False}
        report = render(self.root, [bad, good]).read_text()
        self.assertIn('Completed-review estimate<strong>$0.2000', report)
        self.assertIn('all attempts: <strong>$0.3000', report)
        self.assertIn('Not reported separately; total output is recorded.', report)
        self.assertNotIn('<th>Reasoning subset</th>', report)


if __name__ == "__main__":
    unittest.main()
