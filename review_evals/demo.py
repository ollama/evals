"""Invented review results for exercising report navigation without model calls."""


def simulated_reviews():
    examples = [
        ('Currency conversion', 'Amount rounded before conversion', 'Rounding first drops fractional units.'),
        ('Session renewal', 'Expired sessions renewed', 'Renewal skips the expiry check.'),
        ('Queue processing', 'Dropped job after a timeout', 'Timeouts skip the retry branch.'),
    ]
    for model, successes, cost, seconds in [('Model A', (3, 2, 1), .024, 24),
                                            ('Model B', (3, 3, 3), .065, 38),
                                            ('Model C', (2, 3, 3), .042, 17)]:
        for i, (case, title, reason) in enumerate(examples):
            for run in range(1, 4):
                found = run <= successes[i]
                finding = dict(id='F1', title=title, file='example.py', line=12, severity='medium',
                               side='head', root_cause=reason, evidence='Simulated source evidence.')
                issue = dict(id='R1', outcome='found' if found else 'missed',
                             finding_ids=['F1'] if found else [], reason=reason)
                grade = dict(summary='Verified issue found.' if found else 'Verified issue missed.',
                             assessed_by='Simulated guide', known_issues=[issue],
                             references=dict(issues=[dict(id='R1', title=title, reason=reason, sources=[])]),
                             findings=[dict(id='F1', verdict='supported', reason=reason, citations=[])] if found else [])
                yield dict(case_id=case, model_id=model, mode='historical', repeat=run, status='format_valid',
                           engine='Simulated', findings=[finding] if found else [], guide_assessment=grade,
                           summary=reason if found else 'No findings reported.',
                           usage=dict(input_tokens=12000, output_tokens=2400, reasoning_tokens=1800, calls=4),
                           cost_estimate_usd=cost, cost_complete=True, elapsed_seconds=seconds + run - 2)
