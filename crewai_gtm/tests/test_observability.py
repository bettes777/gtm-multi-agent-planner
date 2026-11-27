import pytest

from gtm_planner.observability import RunTracker, retry_with_backoff, usage_from_output, BudgetExceeded


def test_retry_with_backoff_exponential():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("llm timeout")
        return "done"

    assert retry_with_backoff(flaky, attempts=3, sleep=sleeps.append) == ("done", 2)
    assert sleeps == [2.0, 4.0]


def test_retry_gives_up_and_never_retries_budget():
    with pytest.raises(ValueError):
        retry_with_backoff(lambda: (_ for _ in ()).throw(ValueError("x")), attempts=2, sleep=lambda s: None)
    calls = []

    def over():
        calls.append(1)
        raise BudgetExceeded("cap")

    with pytest.raises(BudgetExceeded):
        retry_with_backoff(over, attempts=3, sleep=lambda s: None)
    assert len(calls) == 1


class FakeUsage:
    def model_dump(self):
        return {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}


class FakeOutput:
    token_usage = FakeUsage()


def test_usage_from_output_object_and_dict():
    assert usage_from_output(FakeOutput())["total_tokens"] == 1500
    class D: token_usage = {"prompt_tokens": 3}
    assert usage_from_output(D()) == {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 0}


def test_tracker_cost_latency_and_budget_flag():
    t = RunTracker(run_id="t", budget_usd=0.001, usd_per_1k_input=0.001, usd_per_1k_output=0.002)
    with t.stage("research") as rec:
        rec["usage"] = {"prompt_tokens": 1000, "completion_tokens": 500}
    s = t.summary()
    assert s["stages"][0]["cost_usd"] == 0.002
    assert t.over_budget and not s["within_budget"]
    with pytest.raises(BudgetExceeded):
        t.check_budget()


def test_tracker_records_errors():
    t = RunTracker(run_id="t")
    with pytest.raises(RuntimeError):
        with t.stage("analyst"):
            raise RuntimeError("boom")
    assert t.stages[0]["status"].startswith("error")
