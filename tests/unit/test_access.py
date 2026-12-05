"""Authentication and per-client limits: pure logic, fake clock."""

import pytest

from sandbox_runner.access import ApiKeys, ClientLimiter, Rejection

KEY_A = "a" * 32
KEY_B = "b" * 32


# ------------------------------------------------------------- API keys


def test_empty_spec_means_auth_disabled() -> None:
    assert ApiKeys.parse("").enabled is False


def test_valid_key_identifies_its_client() -> None:
    keys = ApiKeys.parse(f"alice:{KEY_A}, bob:{KEY_B}")
    assert keys.enabled
    assert keys.client_for(KEY_A) == "alice"
    assert keys.client_for(KEY_B) == "bob"


@pytest.mark.parametrize("presented", ["", "wrong", KEY_A[:-1], KEY_A + "x", KEY_A.upper()])
def test_unknown_key_is_rejected(presented: str) -> None:
    assert ApiKeys.parse(f"alice:{KEY_A}").client_for(presented) is None


def test_raw_keys_are_not_kept_in_memory() -> None:
    keys = ApiKeys.parse(f"alice:{KEY_A}")
    assert KEY_A not in repr(keys) and KEY_A not in str(vars(keys))


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("alice", "client_id:key"),
        (f":{KEY_A}", "client_id"),
        ("alice:short", "at least 24"),
        (f"alice:{KEY_A},alice:{KEY_B}", "duplicate client"),
        (f"alice:{KEY_A},bob:{KEY_A}", "duplicate key"),
    ],
)
def test_malformed_spec_fails_fast(spec: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ApiKeys.parse(spec)


# ------------------------------------------------------------- per-client limits


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def limiter(
    clock: FakeClock, concurrency: int = 2, per_minute: int = 60, burst: int = 10
) -> ClientLimiter:
    return ClientLimiter(concurrency=concurrency, per_minute=per_minute, burst=burst, clock=clock)


def test_client_may_run_up_to_its_concurrency_share(clock: FakeClock) -> None:
    lim = limiter(clock)
    assert lim.try_acquire("alice") is None
    assert lim.try_acquire("alice") is None
    rejection = lim.try_acquire("alice")
    assert rejection == Rejection("client concurrency limit reached", retry_after_s=1)


def test_releasing_frees_the_clients_share(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=1)
    assert lim.try_acquire("alice") is None
    lim.release("alice")
    assert lim.try_acquire("alice") is None


def test_one_client_at_its_limit_does_not_block_another(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=1)
    assert lim.try_acquire("attacker") is None
    assert lim.try_acquire("attacker") is not None
    assert lim.try_acquire("victim") is None


def test_burst_then_rate_limited(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=100, per_minute=60, burst=3)
    for _ in range(3):
        assert lim.try_acquire("alice") is None
        lim.release("alice")
    rejection = lim.try_acquire("alice")
    assert rejection is not None and rejection.reason == "client rate limit exceeded"
    assert rejection.retry_after_s == 1  # 60/min refills one token per second


def test_tokens_refill_over_time(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=100, per_minute=60, burst=1)
    assert lim.try_acquire("alice") is None
    lim.release("alice")
    assert lim.try_acquire("alice") is not None
    clock.now += 1.0
    assert lim.try_acquire("alice") is None


def test_retry_after_reflects_refill_time(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=100, per_minute=6, burst=1)  # one token per 10 s
    lim.try_acquire("alice")
    lim.release("alice")
    clock.now += 4.0
    rejection = lim.try_acquire("alice")
    assert rejection is not None and rejection.retry_after_s == 6


def test_rejected_by_concurrency_does_not_spend_a_token(clock: FakeClock) -> None:
    lim = limiter(clock, concurrency=1, per_minute=60, burst=2)
    lim.try_acquire("alice")
    assert lim.try_acquire("alice") is not None  # concurrency rejection
    lim.release("alice")
    assert lim.try_acquire("alice") is None  # second token still there


def test_idle_clients_are_forgotten(clock: FakeClock) -> None:
    lim = limiter(clock, per_minute=60, burst=10)
    for i in range(1000):
        lim.try_acquire(f"ip:{i}")
        lim.release(f"ip:{i}")
    clock.now += 3600
    lim.try_acquire("alice")
    assert lim.tracked_clients() <= 1


def test_release_without_acquire_is_an_error(clock: FakeClock) -> None:
    with pytest.raises(RuntimeError):
        limiter(clock).release("ghost")
