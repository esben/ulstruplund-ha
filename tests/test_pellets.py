"""Tests for telling when the boiler's pellet magazine has run empty."""

from datetime import datetime, timedelta

from custom_components.ulstruplund.pellets import PelletMonitor

START = datetime(2027, 1, 2, 3, 0)
RUNNING = "Træpiller Drift"


def feed(monitor, minutes, state=RUNNING, pulse=0.4, oxygen=10.5, start=0):
    changes = []
    for minute in range(start, start + minutes):
        if monitor.update(START + timedelta(minutes=minute), state, pulse, oxygen):
            changes.append(minute)
    return changes


def test_normal_running():
    monitor = PelletMonitor()
    assert feed(monitor, 60) == []
    assert not monitor.empty


def test_long_pulses_with_high_oxygen():
    monitor = PelletMonitor()
    feed(monitor, 30)
    # Full output, long pulses, but the oxygen rises: it is burning out.
    changes = feed(monitor, 30, pulse=2.0, oxygen=16.0, start=30)
    assert changes == [38]
    assert monitor.empty
    assert monitor.reason == "burning_out"
    assert monitor.since == START + timedelta(minutes=38)


def test_short_spikes_do_not_count():
    monitor = PelletMonitor()
    for minute in range(120):
        spike = minute % 10 < 3
        monitor.update(
            START + timedelta(minutes=minute),
            RUNNING,
            1.4 if spike else 0.4,
            15.0 if spike else 10.5,
        )
    assert not monitor.empty


def test_long_pulses_alone_do_not_count():
    """High output with good combustion: the oxygen stays low."""
    monitor = PelletMonitor()
    assert feed(monitor, 60, pulse=1.6, oxygen=9.0) == []
    # High oxygen alone, as when idling, neither.
    assert feed(monitor, 60, pulse=0.0, oxygen=18.0, start=60) == []


def test_full_output_on_pellets():
    """Long pulses at full output, with the oxygen low, as it burns well."""
    monitor = PelletMonitor()
    assert feed(monitor, 120, pulse=1.6, oxygen=5.0) == []


def test_only_while_running():
    """Starting up after a refill may look like burning out."""
    monitor = PelletMonitor()
    assert feed(monitor, 60, state="Tænding", pulse=2.0, oxygen=18.0) == []
    assert feed(monitor, 60, state=None, pulse=2.0, oxygen=18.0, start=60) == []


def test_stopped():
    monitor = PelletMonitor()
    feed(monitor, 30)
    assert feed(monitor, 1, state="Min temp, Stop", pulse=0.0, oxygen=19.7, start=30)
    assert monitor.empty
    assert monitor.reason == "stopped"


def test_stays_on_while_values_cannot_be_read():
    monitor = PelletMonitor()
    feed(monitor, 30, pulse=2.0, oxygen=16.0)
    assert monitor.empty
    # The output and pulse are not shown while it burns out.
    assert feed(monitor, 120, pulse=None, oxygen=19.0, start=30) == []
    assert feed(monitor, 60, state=None, pulse=None, oxygen=None, start=150) == []
    assert monitor.empty


def test_off_when_running_normally_again():
    monitor = PelletMonitor()
    feed(monitor, 30, state="Min temp, Stop", pulse=0.0, oxygen=19.7)
    assert monitor.empty
    # Refilled and restarted.
    changes = feed(monitor, 30, start=30)
    assert changes
    assert not monitor.empty
    assert monitor.reason is None
    assert monitor.since is None


def test_pause_counts_as_running():
    monitor = PelletMonitor()
    feed(monitor, 30, state="Min temp, Stop", pulse=0.0, oxygen=19.7)
    assert monitor.empty
    # Refilled, and holding back at once as there is little demand.
    feed(monitor, 30, state="Træpiller Pause", pulse=0.0, oxygen=18.0, start=30)
    assert not monitor.empty
