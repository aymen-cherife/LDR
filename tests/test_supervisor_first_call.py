"""Short recordings must retain the observed first-call timing."""
from types import SimpleNamespace
import threading

from ldr import supervisor


def test_first_call_is_observed_when_short_run_finishes_before_sampler(tmp_path, monkeypatch):
    state = supervisor.State(str(tmp_path))
    state.update(state='finished')
    run = SimpleNamespace(lock=threading.Lock(), counts={'worker': {'fingerprinted': 1}})
    sink = SimpleNamespace(main_run='run', runs={'run': run})
    monkeypatch.setattr(supervisor.time, 'time', lambda: 12.5)
    supervisor._first_call(state, sink, 10.0)
    assert state.fields['first_call_s'] == 2.5
    monkeypatch.setattr(supervisor.time, 'time', lambda: 13.0)
    supervisor._first_call(state, sink, 10.0)
    assert state.fields['first_call_s'] == 2.5


def test_no_first_call_time_is_invented_when_no_call_was_recorded(tmp_path):
    state = supervisor.State(str(tmp_path))
    state.update(state='finished')
    sink = SimpleNamespace(main_run=None, runs={})
    supervisor._first_call(state, sink, 10.0)
    assert 'first_call_s' not in state.fields
