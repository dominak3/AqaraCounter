"""Tests for Aqara Cloud client, signing, session storage, and auth helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import unittest

import _bootstrap  # noqa: F401
from custom_components.aqara_fp2_counter.aqara_cloud import (
    CODE_INVALID_SIGN,
    CODE_TOKEN_EXPIRED,
    RID_VIEW_HEARTBEAT,
    AqaraAuthError,
    AqaraCloud,
    AqaraError,
    AqaraRefused,
    SessionStore,
    did_from_serial,
    encrypt_password,
    jwt_exp,
    sign,
)
from custom_components.aqara_fp2_counter.auth import (
    SignInError,
    SignInFailed,
    has_session,
    parse_identities,
    session_on_old_server,
    sign_in,
    sign_out,
)
from custom_components.aqara_fp2_counter.regions import identity_for, region_for


def _make_jwt(exp: int | float) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    payload = (
        base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode())
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.sig"


class FakeTransport:
    """Queue-based fake HTTP transport recording every outgoing request."""

    def __init__(self, responses: list[tuple[int, dict | bytes]]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body.decode() if isinstance(body, bytes) else body,
            }
        )
        status, payload = self.responses.pop(0)
        raw = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode()
        )
        return status, raw


class TestAqaraCloud(unittest.TestCase):
    def test_did_from_serial(self) -> None:
        self.assertEqual(did_from_serial("54EF44A1B2C3"), "lumi1.54ef44a1b2c3")
        self.assertEqual(did_from_serial("  54ef44a1b2c3 "), "lumi1.54ef44a1b2c3")
        for bad in ("", "1234", "54EF44A1B2GZ", "lumi1.54ef44a1b2c3", None):
            with self.assertRaises(ValueError):
                did_from_serial(bad)

    def test_sign_matches_aqara_spec(self) -> None:
        s1 = sign("aid", "akey", "NONCE", "1700000000000", None, '{"a":1}')
        expected1 = hashlib.md5(
            b'Appid=aid&Nonce=NONCE&Time=1700000000000&{"a":1}&akey'
        ).hexdigest()
        self.assertEqual(s1, expected1)

        s2 = sign("aid", "akey", "nonce", "1700000000000", "tok", "deviceId=x")
        expected2 = hashlib.md5(
            b"Appid=aid&Nonce=nonce&Time=1700000000000&Token=tok&deviceId=x&akey"
        ).hexdigest()
        self.assertEqual(s2, expected2)

    def test_jwt_exp(self) -> None:
        self.assertEqual(jwt_exp(_make_jwt(1_800_000_000)), 1_800_000_000.0)
        self.assertEqual(jwt_exp(_make_jwt(1_800_000_000_000)), 1_800_000_000.0)
        self.assertIsNone(jwt_exp("not.a.jwt"))
        self.assertIsNone(jwt_exp(None))

    def test_encrypt_password_produces_1024bit_rsa_block(self) -> None:
        blob = encrypt_password("super-secret")
        raw = base64.b64decode(blob)
        self.assertEqual(len(raw), 128)

    def test_regions_cz_and_cn(self) -> None:
        self.assertEqual(region_for("cz"), ("CZ", "EU", "https://rpc-ger.aqara.com"))
        self.assertEqual(region_for("CN"), ("CN", "CN", "https://aiot-rpc.aqara.cn"))
        self.assertEqual(region_for("SG"), ("SG", "SEA", "https://rpc-au.aqara.com"))
        self.assertIsNotNone(identity_for("EU"))
        self.assertIsNotNone(identity_for("CN"))
        with self.assertRaises(ValueError):
            region_for("XX")

    def test_login_reuses_phone_id_and_logout_keeps_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            tok1 = _make_jwt(2_000_000_000)
            tok2 = _make_jwt(2_000_500_000)
            transport = FakeTransport(
                [
                    (200, {"code": 0, "result": {"userId": "u1", "token": tok1}}),
                    (200, {"code": 0, "result": {"userId": "u1", "token": tok2}}),
                ]
            )
            cloud = AqaraCloud(store, transport=transport, clock=lambda: 1000.0)

            res1 = cloud.login("user@example.com", "pw", "CZ")
            self.assertFalse(res1["phone_id_reused"])
            self.assertTrue(has_session(tmp))
            self.assertFalse(session_on_old_server(tmp))
            saved1 = store.load()
            assert saved1 is not None
            self.assertEqual(saved1["host"], "https://rpc-ger.aqara.com")
            self.assertEqual(saved1["area"], "EU")
            self.assertEqual(saved1["token"], tok1)

            sign_out(tmp)
            self.assertFalse(has_session(tmp))
            after_logout = store.load()
            assert after_logout is not None
            self.assertEqual(after_logout["phone_id"], saved1["phone_id"])
            self.assertNotIn("token", after_logout)

            res2 = cloud.login("user@example.com", "pw", "CZ")
            self.assertTrue(res2["phone_id_reused"])
            self.assertEqual(store.load()["phone_id"], saved1["phone_id"])

    def test_login_retries_custom_identity_on_code_106(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            tok = _make_jwt(2_000_000_000)
            transport = FakeTransport(
                [
                    (200, {"code": CODE_INVALID_SIGN, "message": "invalid sign"}),
                    (200, {"code": 0, "result": {"userId": "u1", "token": tok}}),
                ]
            )
            cloud = AqaraCloud(
                store,
                identities=[("custom_id", "custom_key")],
                transport=transport,
                clock=lambda: 1000.0,
            )
            cloud.login("user@example.com", "pw", "CN")
            self.assertEqual(len(transport.requests), 2)
            self.assertEqual(transport.requests[1]["headers"]["Appid"], "custom_id")
            self.assertEqual(store.load()["appid"], "custom_id")

    def test_token_expired_108_refreshes_once_saves_before_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            old_tok = _make_jwt(1_000_000)
            new_tok = _make_jwt(2_000_000)
            store.save(
                {
                    "phone_id": "P1",
                    "headers": {"Cuty": "CZ", "Area": "EU"},
                    "country": "CZ",
                    "area": "EU",
                    "host": "https://rpc-ger.aqara.com",
                    "user_id": "u1",
                    "token": old_tok,
                }
            )
            transport = FakeTransport(
                [
                    (200, {"code": CODE_TOKEN_EXPIRED, "message": "expired"}),
                    (200, {"code": 0, "result": {"token": new_tok}}),
                    (200, {"code": 0, "result": [{"rangeId": 1, "name": "Sofa"}]}),
                ]
            )
            cloud = AqaraCloud(store, transport=transport, clock=lambda: 1000.0)
            zones = cloud.list_zones("lumi1.54ef44a1b2c3")
            self.assertEqual(len(zones), 1)
            self.assertEqual(store.load()["token"], new_tok)
            self.assertEqual(transport.requests[0]["headers"]["Token"], old_tok)
            self.assertEqual(transport.requests[2]["headers"]["Token"], new_tok)

    def test_double_108_raises_auth_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            store.save(
                {
                    "phone_id": "P1",
                    "country": "CZ",
                    "area": "EU",
                    "host": "https://rpc-ger.aqara.com",
                    "user_id": "u1",
                    "token": _make_jwt(100),
                }
            )
            transport = FakeTransport(
                [
                    (200, {"code": CODE_TOKEN_EXPIRED, "message": "expired"}),
                    (200, {"code": CODE_TOKEN_EXPIRED, "message": "revoked"}),
                ]
            )
            cloud = AqaraCloud(store, transport=transport)
            with self.assertRaises(AqaraAuthError):
                cloud.list_zones("lumi1.54ef44a1b2c3")

    def test_push_socket_headers_eu_and_cn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            store.save(
                {
                    "phone_id": "P1",
                    "country": "CZ",
                    "area": "EU",
                    "host": "https://rpc-ger.aqara.com",
                    "user_id": "u1",
                    "token": "tok.a.b",
                    "appid": "aid",
                    "appkey": "akey",
                }
            )
            cloud = AqaraCloud(store, clock=lambda: 1700.0)
            url, headers = cloud.push_socket()
            self.assertEqual(
                url, "wss://rpc-ger.aqara.com/app/v1.0/lumi/push/ws/aqarahome"
            )
            self.assertNotIn("UserId", headers)
            self.assertNotIn("Content-Type", headers)
            expected_eu = sign(
                "aid", "akey", headers["Nonce"], headers["Time"], "tok.a.b", ""
            )
            self.assertEqual(headers["Sign"], expected_eu)

            # CN omits the empty payload part in Sign.
            s = store.load()
            s["area"] = "CN"
            s["host"] = "https://aiot-rpc.aqara.cn"
            store.save(s)
            url_cn, headers_cn = cloud.push_socket()
            self.assertEqual(
                url_cn, "wss://aiot-rpc.aqara.cn/app/v1.0/lumi/push/ws/aqarahome"
            )
            expected_cn = hashlib.md5(
                f"Appid=aid&Nonce={headers_cn['Nonce']}&Time={headers_cn['Time']}"
                f"&Token=tok.a.b&akey".encode()
            ).hexdigest()
            self.assertEqual(headers_cn["Sign"], expected_cn)

    def test_heartbeat_and_view_subscribe_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            store.save(
                {
                    "phone_id": "P1",
                    "country": "CZ",
                    "area": "EU",
                    "host": "https://rpc-ger.aqara.com",
                    "user_id": "u1",
                    "token": "tok.a.b",
                }
            )
            transport = FakeTransport(
                [
                    (200, {"code": 0, "result": {}}),
                    (200, {"code": 0, "result": {}}),
                ]
            )
            cloud = AqaraCloud(store, transport=transport)
            did = "lumi1.54ef44a1b2c3"
            cloud.view_subscribe(did, "client-xyz")
            cloud.view_heartbeat(did)

            sub_req, beat_req = transport.requests
            self.assertEqual(sub_req["headers"]["Clientid"], "client-xyz")
            self.assertEqual(
                json.loads(sub_req["body"]),
                {"subjectId": did, "viewId": "control", "version": "1.8"},
            )
            # Heartbeat MUST send integer 1 (not string "1").
            beat_body = json.loads(beat_req["body"])
            self.assertEqual(beat_body["subjectId"], did)
            self.assertIs(beat_body["data"][RID_VIEW_HEARTBEAT], 1)

    def test_parse_identities(self) -> None:
        self.assertEqual(
            parse_identities(["id1:key1", " bad ", " id2 : key2 "]),
            [["id1", "key1"], ["id2", "key2"]],
        )

    def test_session_on_old_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "session.json"))
            store.save(
                {
                    "country": "SG",
                    "host": "https://aiot-rpc-usa.aqara.com",
                    "user_id": "u1",
                    "token": "a.b.c",
                }
            )
            self.assertTrue(session_on_old_server(tmp))


if __name__ == "__main__":
    unittest.main()
