"""Steam transport egress (2026-11-11): calls leave from the server's own
IP; a 429 moves the thread to the gateway exit (config.STEAM_FALLBACK_EXIT),
and only a 429 there to the residential exit
(config.STEAM_FALLBACK_PROXY_COUNTRY). Market prices of another country
ride that country's gateway exit (config.STEAM_COUNTRY_EXIT), residential
behind it. Offline, no network.

    python -m pytest steam/test_fetch.py -q
"""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from steam import fetch as F  # noqa: E402
from scraper_utils.testing import hosted_only

RESI = "http://resi-us:1"
RESI_DE = "http://resi-de:1"
RESI_PL = "http://resi-pl:1"


class Resp:
    def __init__(self, status, text):
        self.status_code, self.text, self.url = status, text, "https://store.steampowered.com/x"


class Session:
    """What egress.new_session() hands out, answering per exit from `plan`
    (exit -> a status, a list of them, or an exception to raise)."""

    def __init__(self, exit, plan, seen):
        self.exit, self.plan, self.seen, self.headers = exit, plan, seen, {}

    def request(self, method, url, **kwargs):
        self.seen.append(self.exit)
        answer = self.plan[self.exit]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return Resp(answer, '{"data": {"eCurrency": 3}, "ok": true}' if answer == 200 else "null")

    def close(self):
        pass


@pytest.fixture
def ladder(monkeypatch):
    """(plan, seen): the exits' answers and the exit of every request sent."""
    plan, seen = {}, []
    monkeypatch.setattr(F, "_fallback_until", {})
    monkeypatch.setattr(F, "_fallback_step", {})
    monkeypatch.setattr(F._local, "sessions", {}, raising=False)
    monkeypatch.setattr(F._local, "proxies", {}, raising=False)
    monkeypatch.setattr(F.egress, "new_session", lambda exit=None, impersonate=None: Session(exit, plan, seen))
    monkeypatch.setattr(F.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "residential_proxy", lambda c, states=None: f"http://resi-{c}:1")
    monkeypatch.setattr(config, "STEAM_PROXY_COUNTRY", None)
    monkeypatch.setattr(config, "STEAM_FALLBACK_EXIT", "gateway")
    monkeypatch.setattr(config, "STEAM_FALLBACK_PROXY_COUNTRY", "us")
    monkeypatch.setattr(config, "STEAM_COUNTRY_EXIT", "gateway")
    monkeypatch.setattr(config, "STEAM_EGRESS_COUNTRY", "US")
    return plan, seen


def search():
    return F.store_json("api/storesearch", {"term": "portal"})["ok"]


def step():
    return F._fallback_step_now()


@hosted_only
def test_default_is_own_ip_then_the_gateway_then_residential():
    assert config.STEAM_PROXY_COUNTRY is None
    assert config.STEAM_FALLBACK_EXIT == "gateway"
    assert config.STEAM_FALLBACK_PROXY_COUNTRY == "us"
    assert config.STEAM_COUNTRY_EXIT == "gateway"


@hosted_only
def test_fallback_steps(ladder, monkeypatch):
    assert config.steam_proxy() is None
    assert [config.steam_fallback_proxy(s) for s in (1, 2, 3)] == ["gateway", RESI, None]
    monkeypatch.setattr(config, "STEAM_FALLBACK_EXIT", None)           # the ladder before the gateway
    assert [config.steam_fallback_proxy(s) for s in (1, 2)] == [RESI, None]
    assert config.steam_fallback_proxy() == RESI
    monkeypatch.setattr(config, "STEAM_FALLBACK_PROXY_COUNTRY", None)
    assert config.steam_fallback_proxy() is None and config.steam_fallback_exits() == []
    monkeypatch.setattr(config, "STEAM_PROXY_COUNTRY", "gateway")           # the main knob takes the gateway too
    assert config.steam_proxy() == "gateway"
    monkeypatch.setattr(config, "STEAM_PROXY_COUNTRY", "DE")
    assert config.steam_proxy() == RESI_DE


@hosted_only
def test_a_429_on_the_own_ip_costs_gateway_requests_not_residential(ladder):
    plan, seen = ladder
    plan.update({None: 429, "gateway": 200})
    assert search() is True
    assert seen == [None, "gateway"]
    assert search() is True and F.webapi("ISteamNews", "GetNewsForApp", 2)["ok"] is True
    assert seen == [None, "gateway", "gateway", "gateway"] and step() == 1         # every host of the thread, for the cooldown
    F._fallback_until[threading.get_ident()] = time.time() - 1         # cooldown over: the own IP again
    plan[None] = 200
    search()
    assert seen[-1] is None and step() == 0


@hosted_only
def test_a_429_on_the_gateway_steps_on_to_residential_and_rotates_there(ladder):
    plan, seen = ladder
    plan.update({None: 429, "gateway": 429, RESI: [429, 200, 200]})
    assert search() is True
    assert seen == [None, "gateway", RESI, RESI] and step() == 2            # the second residential exit is a fresh one
    search()
    assert seen[-1] == RESI
    plan[RESI] = 429
    del seen[:]
    with pytest.raises(F.SteamBlocked):
        search()
    assert seen == [RESI] * 4                               # first try + 3 fresh exits, as before the gateway
    F._fallback_until.clear()
    del seen[:]
    with pytest.raises(F.SteamBlocked):                     # from the own IP: the gateway, then 3 residential exits as before
        search()
    assert seen == [None, "gateway"] + [RESI] * 3


@hosted_only
def test_last_transport_retry_of_a_call_the_gateway_keeps_failing_rides_residential(ladder):
    plan, seen = ladder
    plan.update({None: 429, "gateway": 200, RESI: 200})
    search()                                                # the thread is on the gateway step now
    del seen[:]
    plan["gateway"] = [RuntimeError("GatewayError: gateway 504"), 502, 200]
    assert search() is True
    assert seen == ["gateway", "gateway", RESI]
    assert search() is True                                 # for that call only: no cooldown on the paid exit
    assert seen == ["gateway", "gateway", RESI, "gateway"] and step() == 1


@hosted_only
def test_without_the_gateway_step_a_429_goes_straight_to_residential(ladder, monkeypatch):
    plan, seen = ladder
    monkeypatch.setattr(config, "STEAM_FALLBACK_EXIT", None)
    plan.update({None: 429, RESI: [RuntimeError("reset"), 200]})
    assert search() is True
    assert seen == [None, RESI, RESI] and step() == 1       # the ladder it always had
    monkeypatch.setattr(config, "STEAM_FALLBACK_PROXY_COUNTRY", None)
    F._fallback_until.clear()
    with pytest.raises(F.SteamBlocked):                     # no fallback at all: the 429 stands
        search()


@hosted_only
def test_market_prices_of_another_country_ride_its_own_gateway(ladder):
    plan, seen = ladder
    plan.update({None: 200, "gateway:de": 200, RESI_PL: 200})
    assert config.steam_country_proxy("DE") == "gateway:de" and config.steam_country_proxy("DE", residential=True) == RESI_DE
    assert config.steam_country_proxy("PL") == RESI_PL                  # no gateway in Poland: residential as before
    assert F.market_action("orderbook", "Load", 730, "Glove Case", country="DE") == {"eCurrency": 3}
    F.market_action("orderbook", "Load", 730, "Glove Case", country="PL")
    F.market_action("orderbook", "Load", 730, "Glove Case", country="US")   # the pod's own country: no pin
    assert seen == ["gateway:de", RESI_PL, None]


@hosted_only
def test_a_country_gateway_that_fails_falls_to_a_residential_exit_there(ladder):
    plan, seen = ladder
    plan.update({"gateway:de": 429, RESI_DE: 200})
    assert F.market_action("orderbook", "Load", 730, "Glove Case", country="DE") == {"eCurrency": 3}
    assert seen == ["gateway:de", RESI_DE]
    F.market_action("orderbook", "Load", 730, "Glove Case", country="DE")
    assert seen == ["gateway:de", RESI_DE, RESI_DE]                         # kept for the cooldown
    F._proxies()["market-DE~until"] = time.time() - 1                   # then the gateway serves again
    plan["gateway:de"] = [RuntimeError("GatewayError: gateway 504")] * 3 + [200]
    del seen[:]
    F.market_action("orderbook", "Load", 730, "Glove Case", country="DE")
    assert seen == ["gateway:de"] * 3 + [RESI_DE]                           # its own errors: this call on residential


@hosted_only
def test_without_the_country_knob_a_pinned_country_is_residential(ladder, monkeypatch):
    plan, seen = ladder
    monkeypatch.setattr(config, "STEAM_COUNTRY_EXIT", None)
    plan.update({RESI_DE: [429, 200]})
    F.market_action("orderbook", "Load", 730, "Glove Case", country="DE")
    assert seen == [RESI_DE, RESI_DE]
