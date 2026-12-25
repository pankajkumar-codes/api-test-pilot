"""Generators for smoke, positive, negative and edge pytest modules (see references/functional.md)."""
from __future__ import annotations

import re

from gen_common import (
    admin_line, BODY_METHODS, SAFE_METHODS, Expr, Module, case_table, error_codes, has_json_body, is_id_param, num_bounds, optional_query,
    params_in, path_params, py, sample_body, supported_body, writable_props,
)

# Field names that imply a structure. A run of "a" is not a valid value for these, so a length edge case there only checks
# that the answer is a clean 4xx or success (no 5xx, no hang) instead of demanding success.
STRUCTURED_NAME_RE = re.compile(
    r"(^|[_\-.])(e?-?mail|password|passwd|pwd|pass|code|otp|pin|token|secret|url|uri|link|date|time|phone|mobile|dob|"
    r"file_?name|filename|extension|ext|iban|gstin|pan|zip|postal|pincode|uuid|guid|ip|host|domain|api_?key)($|[_\-.])", re.I)
CAMEL_STRUCTURED_RE = re.compile(   # case matters here: userEmail, emailAddress, phoneNumber, but not codename or company
    r"(Email|Password|Code|Otp|Token|Url|Uri|Date|Phone|Mobile|FileName|Filename|ApiKey)$|^(email|phone|mobile|password|token|url|date|code)[A-Z]")


# Codes and references: a short run of "a" is inside the length limits but is not a country, a time zone or a version.
CODED_NAME_RE = re.compile(
    r"(^|_)(country|timezone|time_zone|tz|locale|currency|language|lang|region|iso|version|revision|etag|slug|sku|ref|"
    r"reference|key|color|colour|unit|status|type|kind|state|id|ids|uuid|guid)($|_)")
REFERENCE_NAME_RE = re.compile(r"(^|_)(id|ids|uuid|guid|ref|reference|version|revision|etag|lock_version|row_version|key)$")
FREE_TEXT_EXAMPLE_RE = re.compile(r"[A-Za-z][A-Za-z .,'!?&()-]*")


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).replace("-", "_").lower()


def _structured(name: str) -> bool:
    return bool(STRUCTURED_NAME_RE.search(name) or CAMEL_STRUCTURED_RE.search(name))


def _refers_to_record(name: str) -> bool:
    """A field that names a stored record or a record version (guest_id, version, etag): any value the server has not
    issued is rightly refused, so an in-range value is not proof of a valid one."""
    return bool(REFERENCE_NAME_RE.search(_snake(name)))


def _free_text(name: str, sch: dict) -> bool:
    """Whether a run of "a" of a valid length should be accepted: the field is free text (a name, a title, a note), not a
    code or a reference. Judged from the name, then from the spec's example when there is one: "US", "Europe/London"
    and "INV-001" say the value has a shape the length limits do not describe."""
    if _structured(name) or CODED_NAME_RE.search(_snake(name)):
        return False
    ex = sch.get("example")
    if isinstance(ex, str) and ex:
        return bool(FREE_TEXT_EXAMPLE_RE.fullmatch(ex)) and any(c.islower() for c in ex) and (" " in ex or len(ex) > 3)
    return True


SPECIAL = "!@#$%^&*()_+-={}[]|\\:;\"'<>,.?/~`"


def _ref(ep: dict) -> str:
    return f"EP[{ep['id']!r}]"


def _missing_ids(ep: dict, only_ids: bool = False) -> str:
    """Path override with a value that cannot exist. only_ids: leave parameters that are not resource ids (`n` in
    /redirect/{n}) at their normal value, so the test varies exactly one thing."""
    items = ", ".join(
        f'{py(p["name"])}: api.missing_id({py((p.get("schema") or {}).get("type") or "string")}, '
        f'{py((p.get("schema") or {}).get("format"))})'
        for p in path_params(ep) if not only_ids or is_id_param(p, ep))
    return "{" + items + "}"


def _plain_string(sch: dict) -> bool:
    return sch.get("type") == "string" and not sch.get("enum") and not sch.get("format") and not sch.get("pattern")


def smoke(doc: dict, mod: Module) -> None:
    for ep in doc["endpoints"]:
        if ep["method"] in SAFE_METHODS and ep["method"] != "OPTIONS":
            name = mod.unique(f"test_smoke_{ep['id']}")
            mod.add(f'@pytest.mark.smoke\ndef {name}(api):\n{admin_line(ep)}    resp = api.send({_ref(ep)})\n'
                    f'    rt.expect_ok(resp, {_ref(ep)}, "smoke")\n')


def positive(doc: dict, mod: Module) -> None:
    for ep in doc["endpoints"]:
        if not supported_body(ep):
            continue
        keys = _echo_keys(ep)
        lines = [f"def {mod.unique('test_' + ep['id'] + '_valid_request')}(api):", f"    ep = {_ref(ep)}"]
        if admin_line(ep):
            lines.append(admin_line(ep).rstrip("\n"))
        if ep["method"] == "DELETE":
            lines.append("    rt.require_destructive()")
        lines += ["    resp = api.send(ep)", "    rt.expect_ok(resp, ep)", "    rt.expect_json(resp, ep)"]
        if keys and ep["method"] in BODY_METHODS:
            lines.append(f"    rt.expect_echo(resp, rt.sent_body(resp, ep), {py(keys)})")
        mod.add("\n".join(lines) + "\n")
        opt = optional_query(ep)
        if opt and ep["method"] in SAFE_METHODS:
            name = mod.unique(f"test_{ep['id']}_with_optional_params")
            mod.add(f"def {name}(api):\n    ep = {_ref(ep)}\n{admin_line(ep)}"
                    f"    resp = api.send(ep, query={{**ep.query, **{py(opt)}}})\n    rt.expect_ok(resp, ep)\n")


def _echo_keys(ep: dict) -> list[str]:
    req = writable_props(ep.get("request_body", {}).get("schema") if ep.get("request_body") else None)
    resp_schema = None
    for code in sorted(c for c in ep.get("responses", {}) if str(c).startswith("2")):
        resp_schema = ep["responses"][code].get("schema")
        if resp_schema:
            break
    rprops = (resp_schema or {}).get("properties") or {}
    return [k for k, v in req.items()
            if k in rprops and v.get("type") in ("string", "integer", "number", "boolean")
            and not v.get("writeOnly") and "password" not in k.lower()]


def negative(doc: dict, mod: Module) -> None:
    for ep in doc["endpoints"]:
        if not supported_body(ep):
            continue
        ref, eid = _ref(ep), ep["id"]
        if ep.get("auth_required"):
            if path_params(ep):
                mod.add(f"def {mod.unique('test_' + eid + '_rejects_missing_credentials')}(api):\n    ep = {ref}\n"
                        f"    path, invented = api.probe_path(ep{'' if ep['method'] in SAFE_METHODS else ', use_real=False'})\n"
                        '    resp = api.send(ep, auth="none", path=path)\n'
                        "    rt.expect_unauthenticated(resp, invented)\n")
            else:
                mod.add(f"def {mod.unique('test_' + eid + '_rejects_missing_credentials')}(api):\n    ep = {ref}\n"
                        '    resp = api.send(ep, auth="none")\n'
                        "    rt.expect_unauthenticated(resp)\n")
        if any(is_id_param(p, ep) for p in path_params(ep)) and ep["method"] in ("GET", "PUT", "PATCH", "DELETE"):
            codes = error_codes(ep)
            if ep["method"] in ("GET", "PATCH"):
                check = ('    rt.expect_status(resp, (404,), "unknown id")' if 404 in codes
                         else "    rt.expect_rejected(resp, ep, \"unknown id\")")
            else:  # DELETE/PUT may be idempotent or upsert: 404 only when the spec says so
                check = ('    rt.expect_status(resp, (404,), "unknown id")' if 404 in codes
                         else '    rt.expect_no_crash(resp, "unknown id")')
            pre = admin_line(ep) + ("    rt.require_destructive()\n" if ep["method"] == "DELETE" else "")
            mod.add(f"def {mod.unique('test_' + eid + '_unknown_id_not_found')}(api):\n    ep = {ref}\n{pre}"
                    f"    resp = api.send(ep, path={_missing_ids(ep, only_ids=True)})\n{check}\n")
        if ep["method"] in BODY_METHODS and has_json_body(ep):
            cases = [("malformed_json", {"raw": '{"broken": ', "content_type": "application/json"}),
                     ("wrong_content_type", {"raw": "name=x", "content_type": "text/plain"})]
            if ep["request_body"].get("required") and (ep["request_body"].get("schema") or {}).get("required"):
                # many frameworks read an empty JSON body as {}; that is only invalid when the schema requires a field
                cases.append(("empty_body", {"raw": "", "content_type": "application/json"}))
            table = mod.unique("MALFORMED_" + eid)
            mod.add(case_table(table, cases), is_test=False)
            mod.add(f'@pytest.mark.parametrize("label,kw", {table}, ids=[c[0] for c in {table}])\n'
                    f"def {mod.unique('test_' + eid + '_malformed_requests')}(api, label, kw):\n"
                    f"    ep = {ref}\n    resp = api.send(ep, **kw)\n    rt.expect_rejected(resp, ep, label)\n")


def edge(doc: dict, mod: Module) -> None:
    for ep in doc["endpoints"]:
        if not supported_body(ep):
            continue
        cases: list[tuple] = []
        base = sample_body(ep) if ep["method"] in BODY_METHODS else None
        if isinstance(base, dict):
            cases += _body_edges(ep, base)
        cases += _query_edges(ep)
        if not cases:
            continue
        table = mod.unique("EDGE_" + ep["id"])
        mod.add(case_table(table, cases), is_test=False)
        mod.add(f'@pytest.mark.parametrize("label,kw,expect", {table}, ids=[c[0] for c in {table}])\n'
                f"def {mod.unique('test_' + ep['id'] + '_edge')}(api, label, kw, expect):\n"
                f"    ep = {_ref(ep)}\n    resp = api.send(ep, **kw)\n"
                '    rt.check(resp, ep, expect, kw.get("body"), label)\n')


def _body_edges(ep: dict, base: dict) -> list[tuple]:
    schema = ep["request_body"].get("schema") or {}
    props = writable_props(schema)
    out: list[tuple] = []
    big_done = False
    if props and not schema.get("required") and base:
        # The baseline body already carries only the required properties. When none are required it carries the first few
        # optional ones, so also send an empty object: catches servers that break on a record whose optional fields are all empty.
        out.append(("no_optional_fields", {"body": {}}, "no_crash"))
    for k, sch in list(props.items())[:6]:
        def b(v, key=k):
            return {"body": {**base, key: v}}
        t = sch.get("type")
        if _plain_string(sch):
            lo, hi = sch.get("minLength"), sch.get("maxLength")
            if hi is None or hi >= 12:
                out.append((f"{k}_unicode", b("Zoë 🐶 日本語"), "echo"))
            out.append((f"{k}_special_chars", b(SPECIAL[: hi] if hi else SPECIAL), "no_crash"))
            out.append((f"{k}_empty_string", b(""), "reject" if (lo or 0) >= 1 else "no_crash"))
            inside = "success" if _free_text(k, sch) else "no_crash"
            if (lo or 0) >= 1:
                out.append((f"{k}_min_length", b(Expr(f'"a" * {lo}')), inside))
            if hi:
                out.append((f"{k}_max_length", b(Expr(f'"a" * {hi}')), inside))
            elif not big_done:
                out.append((f"{k}_100k_chars", b(Expr('"a" * 100_000')), "no_crash"))
                big_done = True
        elif t in ("integer", "number") and not sch.get("enum"):
            lo, hi = num_bounds(sch, t)
            inside = "no_crash" if _refers_to_record(k) else "success"
            if lo is not None:
                out.append((f"{k}_min_boundary", b(lo), inside))
            if hi is not None and hi != lo:
                out.append((f"{k}_max_boundary", b(hi), inside))
            if t == "integer":
                out.append((f"{k}_int64_overflow", b(9223372036854775808), "no_crash"))
        if not sch.get("nullable") and k in (schema.get("required") or []):
            out.append((f"{k}_null", b(None), "no_crash"))
    return out


def _query_edges(ep: dict) -> list[tuple]:
    out: list[tuple] = []
    base = {p["name"]: v for p in params_in(ep, "query") if (p.get("required") or p.get("recorded"))
            and (v := _qv(p)) is not None}
    for p in params_in(ep, "query")[:6]:
        sch, n = p.get("schema") or {}, p["name"]

        def q(v, name=n):
            return {"query": {**base, name: v}}
        if _plain_string(sch):
            out.append((f"query_{n}_unicode", q("Zoë 🐶 日本語"), "no_crash"))
            out.append((f"query_{n}_special_chars", q(SPECIAL), "no_crash"))
            out.append((f"query_{n}_empty", q(""), "no_crash"))
        elif sch.get("type") in ("integer", "number") and not sch.get("enum"):
            lo, hi = num_bounds(sch, sch.get("type"))
            inside = "no_crash" if _refers_to_record(n) else "success"
            if lo is not None:
                out.append((f"query_{n}_min_boundary", q(lo), inside))
            if hi is not None and hi != lo:
                out.append((f"query_{n}_max_boundary", q(hi), inside))
    return out


def _qv(p: dict):
    from gen_common import param_value
    return param_value(p)


GENERATORS = {"smoke": smoke, "positive": positive, "negative": negative, "edge": edge}
