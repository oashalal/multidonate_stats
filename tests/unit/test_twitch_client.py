from __future__ import annotations

import time
import unittest

import httpx

from app.core.config import Settings
from app.core.twitch_client import TwitchApiClient, TwitchApiError

SECRET = "twitch-client-secret-value"
TOKEN = "app-token-abc123"


def make_settings(**overrides) -> Settings:
    values = dict(
        game_lsid="x", game_channel="c",
        twitch_client_id="client-id-1", twitch_client_secret=SECRET,
        twitch_request_gap_seconds=0.1,
    )
    values.update(overrides)
    return Settings(**values)


class Recorder:
    """MockTransport handler that records requests and serves scripted Helix responses."""

    def __init__(self, helix=None, token_status=200, expires_in=3600):
        self.requests: list[httpx.Request] = []
        self.helix = helix or (lambda request: httpx.Response(200, json={"data": []}))
        self.token_status = token_status
        self.expires_in = expires_in
        self.token_counter = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "id.twitch.tv":
            self.token_counter += 1
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"message": f"bad secret {SECRET}"})
            return httpx.Response(200, json={
                "access_token": f"{TOKEN}-{self.token_counter}",
                "expires_in": self.expires_in, "token_type": "bearer",
            })
        return self.helix(request)

    def token_requests(self):
        return [r for r in self.requests if r.url.host == "id.twitch.tv"]

    def helix_requests(self):
        return [r for r in self.requests if r.url.host == "api.twitch.tv"]


class TwitchClientTests(unittest.IsolatedAsyncioTestCase):
    def client(self, recorder: Recorder, **settings_overrides) -> TwitchApiClient:
        return TwitchApiClient(make_settings(**settings_overrides), transport=httpx.MockTransport(recorder))

    def test_credentials_are_required_and_secret_is_not_in_settings_repr(self):
        with self.assertRaises(ValueError):
            TwitchApiClient(Settings(game_lsid="x", game_channel="c", twitch_client_id="id", twitch_client_secret=""))
        rendered = repr(make_settings())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("client-id-1", rendered)

    async def test_token_is_fetched_once_and_requests_carry_required_headers(self):
        recorder = Recorder()
        client = self.client(recorder)
        try:
            await client.get_json("/users", [("login", "alice"), ("login", "bob")])
            await client.get_json("/streams", [("user_login", "alice"), ("first", "100")])
        finally:
            await client.close()

        token_request = recorder.token_requests()[0]
        self.assertEqual(token_request.method, "POST")
        body = token_request.content.decode()
        self.assertIn("grant_type=client_credentials", body)
        self.assertIn("client_id=client-id-1", body)
        self.assertEqual(len(recorder.token_requests()), 1)

        users, streams = recorder.helix_requests()
        self.assertEqual(users.method, "GET")
        self.assertEqual(users.headers["client-id"], "client-id-1")
        self.assertEqual(users.headers["authorization"], f"Bearer {TOKEN}-1")
        self.assertEqual(users.url.params.get_list("login"), ["alice", "bob"])
        self.assertEqual(streams.url.params.get_list("user_login"), ["alice"])
        self.assertEqual(streams.url.path, "/helix/streams")
        # The secret is only ever sent to the token endpoint.
        self.assertTrue(all(SECRET not in str(r.url) and SECRET not in r.content.decode() for r in recorder.helix_requests()))

    async def test_static_app_token_is_used_without_secret_and_never_refreshed(self):
        recorder = Recorder(helix=lambda request: httpx.Response(401, json={"message": f"bad {TOKEN}"}))
        settings = make_settings(twitch_client_secret="", twitch_app_token="  oauth:manual-token  ")
        self.assertTrue(settings.twitch_configured)
        self.assertNotIn("manual-token", repr(settings))
        client = TwitchApiClient(settings, transport=httpx.MockTransport(recorder))
        try:
            with self.assertRaises(TwitchApiError) as caught:
                await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        self.assertEqual(recorder.token_requests(), [])
        self.assertEqual(len(recorder.helix_requests()), 1)
        self.assertEqual(recorder.helix_requests()[0].headers["authorization"], "Bearer manual-token")
        self.assertEqual(caught.exception.status_code, 401)
        self.assertIn("TWITCH_APP_TOKEN", str(caught.exception))
        self.assertNotIn("manual-token", str(caught.exception))

    async def test_secret_takes_priority_over_static_token(self):
        recorder = Recorder()
        client = TwitchApiClient(
            make_settings(twitch_app_token="manual-token"), transport=httpx.MockTransport(recorder),
        )
        try:
            await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        self.assertEqual(len(recorder.token_requests()), 1)
        self.assertEqual(recorder.helix_requests()[0].headers["authorization"], f"Bearer {TOKEN}-1")

    async def test_only_confirmed_read_endpoints_are_allowed(self):
        recorder = Recorder()
        client = self.client(recorder)
        try:
            for path in ("/users/follows", "/channels", "/helix/users", "https://evil.example/users", "/moderation/bans"):
                with self.assertRaises(ValueError):
                    await client.get_json(path)
        finally:
            await client.close()
        self.assertEqual(recorder.requests, [])

    async def test_expired_token_is_replaced_before_the_next_request(self):
        recorder = Recorder()
        client = self.client(recorder)
        try:
            await client.get_json("/users", [("login", "alice")])
            client._token_expires_at = time.monotonic() - 1
            await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        self.assertEqual(len(recorder.token_requests()), 2)
        self.assertEqual(recorder.helix_requests()[1].headers["authorization"], f"Bearer {TOKEN}-2")

    async def test_revoked_token_is_refreshed_once_then_error_is_reported(self):
        calls = {"n": 0}

        def helix(request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(401, json={"message": "Invalid OAuth token"})
            return httpx.Response(200, json={"data": [{"login": "alice"}]})

        recorder = Recorder(helix=helix)
        client = self.client(recorder)
        try:
            data = await client.get_json("/users", [("login", "alice")])
            self.assertEqual(data["data"][0]["login"], "alice")
            self.assertEqual(len(recorder.token_requests()), 2)

            always_401 = Recorder(helix=lambda request: httpx.Response(401, json={}))
            other = self.client(always_401)
            try:
                with self.assertRaises(TwitchApiError) as caught:
                    await other.get_json("/users", [("login", "alice")])
            finally:
                await other.close()
            self.assertEqual(caught.exception.status_code, 401)
            self.assertEqual(len(always_401.helix_requests()), 2)
        finally:
            await client.close()

    async def test_errors_never_contain_secret_token_logins_or_response_bodies(self):
        leaky = Recorder(helix=lambda request: httpx.Response(
            400, json={"message": f"Invalid login query parameter alice {TOKEN} {SECRET}"},
        ))
        client = self.client(leaky)
        try:
            with self.assertRaises(TwitchApiError) as caught:
                await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        text = str(caught.exception)
        self.assertEqual(text, "/users: HTTP 400")
        self.assertEqual(caught.exception.status_code, 400)
        for forbidden in ("alice", TOKEN, SECRET, "client-id-1", "login="):
            self.assertNotIn(forbidden, text)

        def broken_transport(request):
            raise httpx.ConnectError("boom https://api.twitch.tv/helix/users?login=alice", request=request)

        def route(request):
            if request.url.host == "id.twitch.tv":
                return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3600})
            return broken_transport(request)

        failing = TwitchApiClient(make_settings(), transport=httpx.MockTransport(route))
        try:
            with self.assertRaises(TwitchApiError) as caught_transport:
                await failing.get_json("/users", [("login", "alice")])
        finally:
            await failing.close()
        self.assertEqual(str(caught_transport.exception), "/users: ConnectError")
        self.assertNotIn("alice", str(caught_transport.exception))

    async def test_failed_token_exchange_does_not_leak_the_secret(self):
        recorder = Recorder(token_status=400)
        client = self.client(recorder)
        try:
            with self.assertRaises(TwitchApiError) as caught:
                await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        self.assertEqual(caught.exception.status_code, 400)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(recorder.helix_requests(), [])

    async def test_rate_limit_starts_a_shared_cooldown(self):
        recorder = Recorder(helix=lambda request: httpx.Response(429, headers={"retry-after": "42"}, json={}))
        client = self.client(recorder)
        try:
            before = time.monotonic()
            with self.assertRaises(TwitchApiError) as caught:
                await client.get_json("/streams", [("user_login", "alice")])
            self.assertEqual(caught.exception.status_code, 429)
            self.assertGreaterEqual(client._cooldown_until - before, 40)
            self.assertLessEqual(client._cooldown_until - before, 45)
        finally:
            await client.close()

    async def test_rate_limit_reset_header_is_used_when_retry_after_is_missing(self):
        reset = str(int(time.time()) + 20)
        recorder = Recorder(helix=lambda request: httpx.Response(429, headers={"ratelimit-reset": reset}, json={}))
        client = self.client(recorder)
        try:
            before = time.monotonic()
            with self.assertRaises(TwitchApiError):
                await client.get_json("/streams", [("user_login", "alice")])
            self.assertGreater(client._cooldown_until - before, 15)
            self.assertLessEqual(client._cooldown_until - before, 21)
        finally:
            await client.close()

    async def test_non_json_and_malformed_token_responses_are_rejected(self):
        client = self.client(Recorder(helix=lambda request: httpx.Response(200, text="<html>not json</html>")))
        try:
            with self.assertRaises(TwitchApiError) as caught:
                await client.get_json("/users", [("login", "alice")])
        finally:
            await client.close()
        self.assertIn("не является JSON", str(caught.exception))

        def bad_token(request):
            return httpx.Response(200, json={"token_type": "bearer"})

        broken = TwitchApiClient(make_settings(), transport=httpx.MockTransport(bad_token))
        try:
            with self.assertRaises(TwitchApiError):
                await broken.get_json("/users", [("login", "alice")])
        finally:
            await broken.close()


if __name__ == "__main__":
    unittest.main()
