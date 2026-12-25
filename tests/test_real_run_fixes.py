"""Regression tests for the false failures found in the real-service run of 2026-12-25 (issues 1-14 of that report).

One mock API reproduces each case: optimistic-concurrency versions, coded fields, values only the examples file knows,
uuid Idempotency-Keys, a file download, a deprecated operation, cookies set by earlier answers, a header added at the
edge, one-time codes and a token that must be renewed.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

import gen_common
import gen_pytest
import parse_openapi
from suite_runner import failed, run_suite

S = lambda **kw: {"type": "string", **kw}  # noqa: E731
OBJ = lambda props, req=None: {"type": "object", "properties": props, **({"required": req} if req else {})}  # noqa: E731
JSON = lambda schema: {"application/json": {"schema": schema}}  # noqa: E731
OK = lambda schema=None: {"description": "ok", **({"content": JSON(schema)} if schema else {})}  # noqa: E731
GUEST = OBJ({"id": S(), "name": S(minLength=1, maxLength=40), "version": {"type": "integer", "minimum": 1}})

SPEC = {
    "openapi": "3.0.3", "info": {"title": "events", "version": "1"}, "servers": [{"url": "http://127.0.0.1:1"}],
    "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"},
                                       "serviceKey": {"type": "apiKey", "in": "header", "name": "X-Service-Key"}}},
    "paths": {
        "/events/{eventId}/guests/{guestId}": {
            "parameters": [{"name": "eventId", "in": "path", "required": True, "schema": S()},
                           {"name": "guestId", "in": "path", "required": True, "schema": S()}],
            "get": {"operationId": "getGuest", "responses": {"200": OK(GUEST), "404": OK()}},
            "patch": {"operationId": "patchGuest",
                      "requestBody": {"required": True, "content": JSON(OBJ(
                          {"name": S(minLength=1, maxLength=40, example="Ada Lovelace"),
                           "version": {"type": "integer", "minimum": 1, "example": 1}}, ["name", "version"]))},
                      "responses": {"200": OK(GUEST), "409": OK(), "400": OK()}}},
        "/events": {"post": {
            "operationId": "createEvent",
            "requestBody": {"required": True, "content": JSON(OBJ(
                {"title": S(minLength=1, maxLength=30, example="Spring party"), "ownerId": S(minLength=1),
                 "country": S(minLength=2, maxLength=2, example="US"), "timezone": S(minLength=1, maxLength=64, example="Europe/London")},
                ["title", "ownerId", "country", "timezone"]))},
            "responses": {"201": OK(OBJ({"id": S()})), "400": OK()}}},
        "/payments/search": {"get": {
            "operationId": "searchPayments",
            "parameters": [{"name": "q", "in": "query", "schema": S()},
                           {"name": "amountMin", "in": "query", "schema": {"type": "integer"}}],
            "responses": {"200": OK(OBJ({"items": {"type": "array", "items": OBJ({})}})), "400": OK()}}},
        "/drafts/{draftId}": {"get": {
            "operationId": "getDraft",
            "parameters": [{"name": "draftId", "in": "path", "required": True, "schema": S()},
                           {"name": "X-Edit-Token", "in": "header", "schema": S()}],
            "responses": {"200": OK(OBJ({"id": S()})), "404": OK()}}},
        "/orders": {"post": {
            "operationId": "createOrder",
            "parameters": [{"name": "Idempotency-Key", "in": "header", "required": True, "schema": S(format="uuid")}],
            "requestBody": {"required": True, "content": JSON(OBJ({"sku": S(example="SKU-1"), "name": S(example="Blue mug")}, ["sku"]))},
            "responses": {"201": OK(OBJ({"id": S()})), "400": OK(), "422": OK()}}},
        "/reports/export": {"get": {
            "operationId": "exportReport",
            "responses": {"200": {"description": "file", "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {"schema": S(format="binary")}}}}}},
        "/legacy/stats": {"get": {"operationId": "legacyStats", "deprecated": True,
                                  "responses": {"200": OK(OBJ({})), "410": OK()}}},
        "/me": {"get": {"operationId": "getMe", "security": [{"bearerAuth": []}],
                        "responses": {"200": OK(OBJ({"email": S(), "phone": S()})), "401": OK()}}},
        "/settings": {"get": {"operationId": "getSettings", "responses": {"200": OK(OBJ({"passwordMin": {"type": "integer"}}))}}},
        "/slugs/{slug}/availability": {"get": {
            "operationId": "slugAvailability", "security": [{"bearerAuth": []}],
            "parameters": [{"name": "slug", "in": "path", "required": True, "schema": S()}],
            "responses": {"200": OK(OBJ({"available": {"type": "boolean"}}))}}},
        "/internal/users/{userId}": {"get": {
            "operationId": "serviceReadUser", "security": [{"serviceKey": []}],
            "parameters": [{"name": "userId", "in": "path", "required": True, "schema": S()}],
            "responses": {"200": OK(OBJ({"id": S()})), "404": OK()}}},
        "/prefs": {"put": {
            "operationId": "putPrefs",
            "requestBody": {"required": True, "content": JSON(OBJ({"theme": S(example="dark"), "digest": {"type": "boolean"}}))},
            "responses": {"200": OK(OBJ({}))}}},
        "/items": {"get": {
            "operationId": "listItems",
            "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 0, "exclusiveMinimum": True, "maximum": 50}}],
            "responses": {"200": OK(OBJ({"items": {"type": "array", "items": OBJ({})}})), "400": OK()}}},
        "/signup": {"post": {
            "operationId": "startSignup",
            "requestBody": {"required": True, "content": JSON(OBJ({"email": S(format="email")}, ["email"]))},
            "responses": {"201": OK(OBJ({"verification": OBJ({"code": S()})}))}}},
        "/signup/verify": {"post": {
            "operationId": "verifySignup",
            "requestBody": {"required": True, "content": JSON(OBJ({"code": S(minLength=6, maxLength=6, example="000000")}, ["code"]))},
            "responses": {"200": OK(OBJ({})), "400": OK()}}},
        "/me/email/confirm": {"post": {
            "operationId": "postMeEmailConfirm", "security": [{"bearerAuth": []}],
            "responses": {"204": {"description": "done"}}}},
    },
}

STATE: dict = {}


def reset_state():
    STATE.clear()
    STATE.update(version=1, keys={}, codes=set(), bodies_seen=[])


class H(BaseHTTPRequestHandler):
    server_version, sys_version = "mock", ""

    def log_message(self, *a):
        pass

    def _send(self, code, body=None, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Set-Cookie", "refresh=live-session; Path=/")   # every answer sets a cookie that authenticates
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        try:
            return json.loads(raw or b"null")
        except ValueError:
            return "__invalid__"

    def _authed(self):
        tok = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        return tok == STATE.get("token", "tokA") or "refresh=live-session" in (self.headers.get("Cookie") or "")

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        p = u.path
        if p == "/events/e1/guests/g1":
            return self._send(200, {"id": "g1", "name": "Ada", "version": STATE["version"]})
        if p == "/payments/search":
            return self._send(200 if ("q" in q or "amountMin" in q) else 400, {"items": []})
        if p.startswith("/drafts/"):
            ok = self.headers.get("X-Edit-Token") == "edit-1" and p == "/drafts/d1"
            return self._send(200 if ok else 404, {"id": "d1"} if ok else {"error": "not found"})
        if p == "/reports/export":
            return self._send(200, b"PK\x03\x04binary", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if p == "/legacy/stats":
            return self._send(410, {"error": "gone"})
        if p == "/me":
            return self._send(200, {"email": "ada@example.com", "phone": "+15555550100"}) if self._authed() else self._send(401, {"error": "auth"})
        if p == "/settings":
            return self._send(200, {"passwordMin": 8})
        if p.startswith("/slugs/"):
            return self._send(200, {"available": True}) if self._authed() else self._send(401, {})
        if p == "/items":
            lim = q.get("limit", ["10"])[0]
            return self._send(200 if lim.isdigit() and 0 < int(lim) <= 50 else 400, {"items": []})
        return self._send(404, {"error": "no route"})

    def do_PATCH(self):
        b = self._body()
        if not re.fullmatch(r"/events/e1/guests/g1", urlsplit(self.path).path):
            return self._send(404, {"error": "no such guest"})
        if not isinstance(b, dict) or not isinstance(b.get("version"), int) or not isinstance(b.get("name"), str) \
                or not 1 <= len(b["name"]) <= 40:
            return self._send(400, {"error": "bad"})
        if b["version"] != STATE["version"]:
            return self._send(409, {"error": "stale_version"})
        STATE["version"] += 1
        return self._send(200, {"id": "g1", "name": b["name"], "version": STATE["version"]})

    def do_PUT(self):
        b = self._body()
        return self._send(200 if isinstance(b, dict) or b is None else 400, {})

    def do_POST(self):
        p = urlsplit(self.path).path
        b = self._body()
        if p == "/events":
            if not isinstance(b, dict) or b.get("ownerId") != "owner-1" or not 1 <= len(str(b.get("title") or "")) <= 30:
                return self._send(400, {"error": "unknown owner"})
            if b.get("country") not in ("US", "GB", "DE") or "/" not in str(b.get("timezone")):
                return self._send(400, {"error": "bad country or timezone"})
            return self._send(201, {"id": "e1"})
        if p == "/orders":
            key = self.headers.get("Idempotency-Key", "")
            try:
                uuid.UUID(key)
            except ValueError:
                return self._send(400, {"error": "Idempotency-Key must be a uuid"})
            if key in STATE["keys"] and STATE["keys"][key] != b:
                return self._send(422, {"error": "idempotency_key_reused"})
            STATE["keys"][key] = b
            return self._send(201, {"id": "o-" + key[:8]})
        if p == "/signup":
            code = f"{len(STATE['codes']) + 100000}"
            STATE["codes"].add(code)
            return self._send(201, {"verification": {"code": code}})
        if p == "/signup/verify":
            code = b.get("code") if isinstance(b, dict) else None
            if code in STATE["codes"]:
                STATE["codes"].discard(code)
                return self._send(200, {})
            return self._send(400, {"error": "bad code"})
        if p == "/me/email/confirm":
            return self._send(204)
        return self._send(404, {})


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    d = tmp_path_factory.mktemp("realrun")
    (d / "spec.json").write_text(json.dumps(SPEC))
    doc = parse_openapi.build(str(d / "spec.json"))
    gen_pytest.generate(doc, d / "suite", ["all"])
    (d / "examples.json").write_text(json.dumps({
        "createEvent.ownerId": "owner-1", "searchPayments.q": "rent", "getDraft.X-Edit-Token": "edit-1"}))
    (d / "carry.json").write_text(json.dumps({"verifySignup.body.code": {"from": "startSignup", "take": "body.verification.code"}}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield d, doc, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def base_env(d, **extra):
    return {"APITEST_BEARERAUTH_TOKEN": "tokA", "APITEST_PATH_EVENTID": "e1", "APITEST_PATH_GUESTID": "g1",
            "APITEST_PATH_DRAFTID": "d1", "APITEST_EXAMPLES_FILE": str(d / "examples.json"),
            "APITEST_CARRY_FILE": str(d / "carry.json"), **extra}


def src(d, name):
    return (d / "suite" / name).read_text()


def outcome(results, fragment):
    hits = [v for k, v in results.items() if fragment in k]
    assert hits, f"no test matching {fragment!r}: {sorted(results)}"
    return hits


def load_runtime(d):
    spec = importlib.util.spec_from_file_location("rt_realrun", d / "suite" / "apitest_runtime.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- issues 1 and 2: versions and edge values
def test_patch_with_a_version_reads_the_current_version_first(env):
    d, _, url = env
    reset_state()
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "patchGuest"])
    for name in ("patchGuest_valid_request", "patchGuest_edge[name_max_length]", "patchGuest_edge[name_unicode]"):
        assert outcome(res, name)[0][0] == "passed", res
    assert STATE["version"] > 3   # several writes in a row, none refused as stale


def test_a_version_under_test_only_has_to_avoid_a_crash(env):
    d, _, _ = env
    edge = src(d, "test_edge.py")
    assert "('version_min_boundary', {'body': {'name': 'Ada Lovelace', 'version': 1}}, 'no_crash')" in edge


def test_coded_fields_are_not_expected_to_accept_a_run_of_a(env):
    d, _, url = env
    edge = src(d, "test_edge.py")
    for field in ("country", "timezone"):
        assert re.search(rf"'{field}_(min|max)_length'.*'no_crash'\)", edge), field
    assert re.search(r"'title_max_length'.*'success'\)", edge)
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "createEvent_edge"])
    assert not failed(res), failed(res)


def test_an_edge_case_keeps_the_examples_file_values_for_the_other_fields(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "createEvent_edge and title_max_length"])
    assert outcome(res, "title_max_length")[0][0] == "passed", res


# ---------------------------------------------------------------- issue 3: optional parameters from the examples file
def test_optional_query_and_header_values_from_the_examples_file_are_sent(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "searchPayments_valid_request or getDraft_valid_request or test_smoke_getDraft"])
    assert not failed(res) and len(res) >= 3, res


# ---------------------------------------------------------------- issue 4: Idempotency-Key
def test_idempotency_keys_are_fresh_uuids_and_the_dedupe_test_repeats_one_body(env):
    d, _, url = env
    reset_state()
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "createOrder"])
    assert outcome(res, "createOrder_valid_request")[0][0] == "passed"
    assert outcome(res, "createOrder_idempotency_key_dedupes")[0][0] == "passed", res
    assert not any("must be a uuid" in m or "reused" in m for _, m in res.values())


# ---------------------------------------------------------------- issue 5: downloads and deprecated operations
def test_a_file_download_is_checked_by_status_and_content_type_only(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "exportReport"])
    assert not failed(res), res


def test_a_deprecated_operation_may_answer_with_a_documented_status(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "legacyStats"])
    assert outcome(res, "test_smoke_legacyStats")[0][0] == "passed", res


def test_a_deprecated_operation_still_fails_on_a_documented_500(env):
    d, _, _ = env
    rt = load_runtime(d)

    import datetime
    import requests
    resp = requests.Response()
    resp.status_code, resp._content, resp.elapsed = 500, b"boom", datetime.timedelta(0)
    resp.request = requests.Request("GET", "http://127.0.0.1/legacy").prepare()
    ep = rt.Endpoint(id="old", method="GET", path="/legacy", ok=(200,), responses={"200": {}, "500": {}}, deprecated=True)
    with pytest.raises(pytest.fail.Exception):
        rt.expect_ok(resp, ep)


# ---------------------------------------------------------------- issue 6: checks that ignore what the API says
def test_settings_numbers_and_own_contact_details_are_not_data_exposure(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "no_sensitive_fields"])
    assert not failed(res), res
    rt = load_runtime(d)
    assert rt.sensitive_fields({"passwordMin": 8, "password_policy": "required", "card_number": "**** 4242",
                                "token_expires_at": "2026-12-31T00:00:00Z", "hasPassword": True, "email": "ada@example.com"}) == []
    assert rt.sensitive_fields({"password_hash": "$2b$12$abcdefgh", "refresh_token": "eyJhbGciOi.x.y"}) == ["$.password_hash", "$.refresh_token"]
    leaked = {"card_number": "4111 1111 1111 1111", "ssn": "123-45-6789", "cvv": "123", "cardNumber": 4111111111111111,
              "pin": 1234, "password": "abcd", "pwd": "hunter2", "secret": "12345678"}
    assert rt.sensitive_fields(leaked) == [f"$.{k}" for k in leaked]


def test_no_bola_probe_for_service_only_operations_or_lookups(env):
    d, doc, _ = env
    sec = src(d, "test_security.py")
    assert "test_api1_bola_serviceReadUser" not in sec and "test_api1_bola_slugAvailability" not in sec
    assert gen_common.service_only(next(e for e in doc["endpoints"] if e["id"] == "serviceReadUser"), doc["security_schemes"])


@pytest.mark.parametrize("name,expected", [
    ("serviceAuth", True), ("service_key", True), ("internalApiKey", True), ("m2mToken", True), ("systemUser", True),
    ("ecosystemAuth", False), ("filesystemKey", False), ("customerServiceAuth", False), ("bearerAuth", False),
])
def test_service_scheme_names_are_matched_as_whole_leading_words(name, expected):
    assert gen_common.is_service_scheme(name, {"type": "http", "scheme": "bearer"}) is expected
    assert gen_common.is_service_scheme("key", {"type": "apiKey", "name": "X-Service-Key"})


def test_an_empty_body_is_only_expected_to_fail_when_a_field_is_required(env):
    d, _, _ = env
    neg = src(d, "test_negative.py")
    table = re.search(r"MALFORMED_putPrefs = \[(.*?)\n\]", neg, re.S).group(1)
    assert "empty_body" not in table
    assert "empty_body" in re.search(r"MALFORMED_createEvent = \[(.*?)\n\]", neg, re.S).group(1)


# ---------------------------------------------------------------- issue 7: lookups are not resource ids
def test_unknown_value_checks_skip_lookups(env):
    d, _, _ = env
    assert "slugAvailability_unknown_id" not in src(d, "test_negative.py")
    assert "getDraft_unknown_id_not_found" in src(d, "test_negative.py")


def test_vendor_flag_overrides_the_guess():
    ep = {"path": "/slugs/{slug}/availability", "responses": {"200": {}}}
    assert gen_common.is_id_param({"name": "slug", "resource_id": True}, ep)
    assert not gen_common.is_id_param({"name": "userId", "resource_id": False}, {"path": "/u/{userId}", "responses": {}})


# ---------------------------------------------------------------- issue 8: exclusive bounds
def test_exclusive_minimum_moves_the_integer_boundary(env):
    d, _, url = env
    edge = src(d, "test_edge.py")
    assert "('query_limit_min_boundary', {'query': {'limit': 1}}, 'success')" in edge
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "listItems"])
    assert not failed(res), failed(res)


@pytest.mark.parametrize("schema,kind,expected", [
    ({"minimum": 0, "exclusiveMinimum": True}, "integer", (1, None)),
    ({"maximum": 10, "exclusiveMaximum": True}, "integer", (None, 9)),
    ({"exclusiveMinimum": 0, "exclusiveMaximum": 5}, "integer", (1, 4)),        # OpenAPI 3.1 spelling
    ({"minimum": 0, "exclusiveMinimum": True, "maximum": 1}, "number", (0.5, 1)),
    ({"minimum": 2, "maximum": 3}, "integer", (2, 3)),
])
def test_num_bounds(schema, kind, expected):
    assert gen_common.num_bounds(schema, kind) == expected
    assert gen_common.sample({"type": kind, **schema}) == (expected[0] if expected[0] is not None else min(1, expected[1]))


# ---------------------------------------------------------------- issue 9: cookies from earlier answers
def test_calls_without_credentials_do_not_carry_cookies_from_earlier_answers(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "getMe"])
    assert outcome(res, "getMe_valid_request")[0][0] == "passed"
    assert outcome(res, "getMe_rejects_missing_credentials")[0][0] == "passed", res
    assert outcome(res, "invalid_credentials_rejected_getMe")[0][0] == "passed", res


# ---------------------------------------------------------------- issue 10: headers added at the edge
def test_headers_added_at_the_edge_are_not_reported_missing(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "security_headers"])
    assert failed(res)
    res, _ = run_suite(d / "suite", url, base_env(d, APITEST_EDGE_HEADERS="X-Content-Type-Options"), ["-k", "security_headers"])
    assert not failed(res), res


# ---------------------------------------------------------------- issue 11: the bad-signature variant really changes it
def test_bad_signature_changes_the_decoded_bytes(env):
    d, _, _ = env
    rt = load_runtime(d)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()  # noqa: E731
    for last in (0x00, 0x01, 0x0f, 0xff):
        sig = bytes(range(63)) + bytes([last])            # 64 bytes, as an ES256 signature
        token = f"{b64(b'{}')}.{b64(b'{}')}.{b64(sig)}"
        bad = rt.jwt_variants(token)["bad_signature"].split(".")[2]
        assert base64.urlsafe_b64decode(bad + "=" * (-len(bad) % 4)) != sig


# ---------------------------------------------------------------- issue 12: choose operations
def test_operations_can_be_left_out_chosen_or_run_last(env):
    d, _, url = env
    res, _ = run_suite(d / "suite", url, base_env(d), ["--apitest-only-ops", "getDraft,search*"])
    # the header and CORS checks send their probe to searchPayments, so they are kept too
    assert res and all("getDraft" in k or "searchPayments" in k or "api8_" in k for k in res), sorted(res)
    assert any("getDraft" in k for k in res) and not any("createEvent" in k for k in res)
    res, _ = run_suite(d / "suite", url, base_env(d, APITEST_SKIP_OPS="postMe*Confirm"), ["-k", "getMe or Confirm"])
    assert res and not any("Confirm" in k for k in res)
    assert "@pytest.mark.session_end" in src(d, "test_positive.py")   # confirming an email change ends sessions: run last


def test_run_last_moves_matching_tests_to_the_end(env):
    d, _, url = env
    _, proc = run_suite(d / "suite", url, base_env(d, APITEST_LAST_OPS="getSettings"), ["-k", "getSettings or getDraft", "--collect-only"])
    order = [ln for ln in proc.stdout.splitlines() if "::" in ln]
    assert any("getDraft" in ln for ln in order), proc.stdout
    first_settings = next(i for i, ln in enumerate(order) if "getSettings" in ln)
    assert all("getSettings" in ln for ln in order[first_settings:]), order


# ---------------------------------------------------------------- issue 13: token renewal
def test_a_token_command_that_prints_the_same_token_is_named_in_the_failure(env, tmp_path):
    d, _, url = env
    STATE["token"] = "fresh-token"
    try:
        same = f"{sys.executable} -c \"print('tokA')\""
        res, _ = run_suite(d / "suite", url, base_env(d, APITEST_TOKEN_CMD=same), ["-k", "getMe_valid_request"])
        status, msg = outcome(res, "getMe_valid_request")[0]
        assert status == "failed" and "printed the same token" in msg and "APITEST_TOKEN_REJECTED" in msg
        mint = f"{sys.executable} -c \"import os; print('fresh-token' if os.environ.get('APITEST_TOKEN_REJECTED') == 'yes' else 'tokA')\""
        res, _ = run_suite(d / "suite", url, base_env(d, APITEST_TOKEN_CMD=mint), ["-k", "getMe_valid_request"])
        assert outcome(res, "getMe_valid_request")[0][0] == "passed", res
    finally:
        STATE.pop("token", None)


def test_role_token_command(env, monkeypatch):
    d, _, _ = env
    rt = load_runtime(d)
    monkeypatch.setenv("APITEST_ROLE_TOKEN_CMD_OWNER", f"{sys.executable} -c \"print('owner-token')\"")
    assert rt.run_token_cmd("APITEST_ROLE_TOKEN_CMD_OWNER") == "owner-token"
    assert rt.run_token_cmd("APITEST_ROLE_TOKEN_CMD_NOBODY") == ""


# ---------------------------------------------------------------- issue 14: carry a value into the next request
def test_a_one_time_code_is_carried_from_one_answer_into_the_next_request(env):
    d, _, url = env
    reset_state()
    res, _ = run_suite(d / "suite", url, base_env(d), ["-k", "verifySignup_valid_request"])
    assert outcome(res, "verifySignup_valid_request")[0][0] == "passed", res
    res, _ = run_suite(d / "suite", url, {k: v for k, v in base_env(d).items() if k != "APITEST_CARRY_FILE"},
                       ["-k", "verifySignup_valid_request"])
    assert outcome(res, "verifySignup_valid_request")[0][0] == "failed"


def test_carried_codes_never_reach_the_report(env):
    d, _, url = env
    reset_state()
    res, proc = run_suite(d / "suite", url, base_env(d), ["-k", "verifySignup_valid_request"])
    junit = (d / "suite-junit.xml").read_text()
    assert "100000" not in junit and "100001" not in junit


@pytest.mark.parametrize("content", [
    '{"verifySignup.code": {"from": "startSignup", "take": "body.code"}}',            # no body/query/header/path part
    '{"verifySignup.body.code": {"from": "startSignup", "take": "cookie.x"}}',        # take must be body.* or header.*
    '{"verifySignup.body.code": "startSignup"}',                                       # rule is not an object
    '["not", "an", "object"]',
])
def test_a_malformed_carry_file_stops_the_run_with_a_clear_message(env, content):
    d, _, url = env
    bad = d / "bad-carry.json"
    bad.write_text(content)
    res, proc = run_suite(d / "suite", url, base_env(d, APITEST_CARRY_FILE=str(bad)), ["-k", "verifySignup_valid_request"])
    assert "APITEST_CARRY_FILE" in proc.stdout + proc.stderr
    assert not any(s == "passed" for s, _ in res.values())
