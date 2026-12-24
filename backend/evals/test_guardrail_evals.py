from evals.run_guardrail_evals import run_offline


def test_offline_guardrail_evals_all_pass():
    results = run_offline()
    failures = [row for row in results if not row["ok"]]
    assert not failures, failures
