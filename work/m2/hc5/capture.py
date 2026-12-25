"""Translate a separate 403 calibration exchange into runtime_states and a bounded CONNECT model."""
from collections import defaultdict

from extract_paths import load
from hc5.live import BODY, M2
from solver.contracts import validate_runtime_states

FIXTURE = M2/"fixtures/httpclient5_connect_model.json"
ROOT = "org.apache.hc.client5.http.impl.classic.ConnectExec"
STREAM = "org.apache.hc.core5.http.impl.io.IncomingHttpEntity"
ARGS = ("exchangeId", "route", "request", "execRuntime", "context")
FIELDS = ("authenticator", "proxyAuthStrategy", "reuseStrategy", "proxyHttpProcessor")
RESULTS = {"requestConfig": "getRequestConfig", "targetHost": "getTargetHost", "proxyHost": "getProxyHost",
           "proxyAuthExchange": "getAuthExchange", "tunnelResponse": "execute", "responseEntity": "getEntity",
           "keepAlive": "keepAlive", "requestConfig.authenticationEnabled": "isAuthenticationEnabled"}
LOG = "<"+ROOT+": org.slf4j.Logger LOG>"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def site():
    root, = load(FIXTURE)["parameters"]
    return dict(class_name=ROOT, method_name="createTunnelToTarget", descriptor=root[root.index("("):])


def capture(run, side):
    event, = run["server_events"]
    require(event["status"] == 403 and event["keep_alive"], "Expected an independent 403 seed")
    by_name = defaultdict(list)
    for row in run["agent_events"]:
        require((row["run"], row["logical"], row["attempt"]) == (run["run"], "L1", 1), "mixed trace")
        by_name[row["ev"]].append(row)
    require([r["value"] for r in by_name["getCode"]] == [403, 403], "wrong seed response")
    require(len(by_name["tunnelResponse"]) == len(by_name["this"]) == 1, "ambiguous CONNECT")
    bindings, diagnostics = [], []
    point = dict(side=side.upper(), logical="L1", attempt=1, stage="CONNECT", capture_location=site())

    def add(field, event, origin, owner):
        hits = by_name[event]
        if not hits:
            diagnostics.append(dict(**point, field_name=field, origin=origin,
                                    code="STATE_LOCATION_UNOBSERVED", message="No call to "+event))
            return
        require(len({(e.get("id"), e.get("value"), e.get("type")) for e in hits}) == 1,
                "Ambiguous state: "+field)
        e = hits[0]
        binding = dict(field_name=field, origin=origin, owner_class=owner,
                       jvm_type=e.get("descriptor", "Z"), source_event=event)
        if type(e.get("value")) is bool:
            binding.update(value_kind="BOOL", value=e["value"])
        elif event == "exchangeId":
            binding.update(value_kind="STRING_CONST", value=e["value"])
        else:
            require(e.get("id") and e.get("type"), "Missing reference: "+field)
            binding.update(value_kind="NON_NULL_REF", value=e["type"], object_id=e["id"])
        bindings.append(binding)

    for pos, name in enumerate(ARGS):
        add("@parameter"+str(pos), name, "ARG_FIELD", ROOT)
    for name in FIELDS:
        add(name, "field."+name, "THIS_FIELD", ROOT)
    add(LOG, "field.LOG", "STATIC_FIELD", ROOT)
    for field in sorted(k for k in by_name if k.startswith("<") and k != LOG):
        add(field, field, "STATIC_FIELD", field[1:].split(":")[0])
    calls = load(FIXTURE)["calls"]
    for field, method in RESULTS.items():
        owner, = [sig.split("#")[0] for sig in calls if "#"+method+"(" in sig]
        add(field, method if field in ("keepAlive", "requestConfig.authenticationEnabled") else field,
            "METHOD_RETURN", owner)
    require(all(d["field_name"] == "keepAlive" for d in diagnostics), diagnostics)
    require(all(e["type"] == STREAM for e in by_name["responseEntity"]), "expected streaming response")
    return dict(**point, bindings=bindings, run=run["run"]), diagnostics


def inputs(analysis, seeds):
    doc = dict(schema_version=1, source="AGENT_CAPTURE", seed_test_id="hc5:CONNECT:403:no-credentials",
               states=[], diagnostics=[])
    model = load(FIXTURE)
    origins = {}
    for side, run in seeds.items():
        row, diags = capture(run, side)
        doc[side+"_version"] = {k: analysis[side+"_version"][k] for k in ("commit_sha", "jar_sha256")}
        doc["states"].append(row)
        doc["diagnostics"].extend(diags)
        for b in row["bindings"]:
            key = b["field_name"]
            require(origins.setdefault(key, b["origin"]) == b["origin"], key)
    require(not validate_runtime_states(doc), "Invalid capture")
    model["context"].update(capture_location=site(), origins=origins)
    params, = model["parameters"].values()
    for pos in params:
        params[pos] = dict(role="STATE", origin="@parameter"+pos, owner_class=ROOT)
    for sig, cfg in model["calls"].items():
        if "#isChallenged(" in sig:
            # Proxy challenge for this Basic header matrix only. No credentials or retry.
            cfg.clear()
            cfg.update(status_equals=407, response_arg=2)
        elif "#execute(" in sig:
            cfg["single_attempt"] = True
        elif "#getEntity(" in sig or "#getCode(" in sig:
            cfg["receiver_state"] = "tunnelResponse"
        elif "EntityUtils#consume(" in sig:
            cfg.update(stream_op="consume", stream_class=STREAM)
        elif "EntityUtils#toString(" in sig:
            cfg.clear()
            cfg.update(stream_op="read", stream_class=STREAM, body=BODY.decode(),
                       closed_exception="org.apache.hc.core5.http.StreamClosedException")
        elif "StringBuilder#append(" in sig:
            cfg.clear()
            cfg["returns_receiver"] = True
        if cfg.get("effect", {}).get("kind") == "RESOURCE_OP":
            cfg["effect"]["instrumented"] = True
    return doc, model
