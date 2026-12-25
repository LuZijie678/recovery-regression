"""Map completed HC5 tunnel calls to resource_actions, retaining independent cleanup evidence."""


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def observe(run, point, plan):
    server, = run["server_events"]
    events = run["agent_events"]
    rid = run["run"]
    status = plan["status"]
    require(rid and point["logical"] == "L1" and type(point["attempt"]) is int and point["attempt"] == 1
            and all(e["run"] == rid and e["logical"] == point["logical"]
                    and type(e["attempt"]) is int and e["attempt"] == point["attempt"]
                    for e in [server, *events]), "mixed_run_or_coordinate")
    require(plan["fault_type"] == "reply_status" and plan["max_activations"] == 1
            and point["boundary"] in ("request_received", "after_request_body_read")
            and server["request_body_read"] is (point["boundary"] == "after_request_body_read")
            and server["method"] == "CONNECT" and server["boundary"] == point["boundary"]
            and server["status"] == status and server["headers"] == plan.get("headers", {})
            and server["plan_action"] == f"status({status})" and server["body_length"] == 0
            and server["response_bytes"] > 0 and server["peer_close"] in ("EOF", "RESET"), "proxy_evidence")
    names = [e["ev"] for e in events]

    def records(key):
        return [e for e in events if e["ev"] == key]

    def one(key):
        result, = records(key)
        return result

    def identity(*keys):
        ids = set()
        for key in keys:
            values = records(key)
            require(values and all(e.get("id") for e in values), "missing_identity:"+key)
            ids.update(e["id"] for e in values)
        require(len(ids) == 1, "identity_changed:"+keys[0])
        return ids.pop()

    require(names[-1] == "finished" and one("client") == run["client"], "unfinished_client")
    require(names.count("tunnelResponse") == 1 and len(records("getCode")) == 2
            and all(e["value"] == status for e in records("getCode")), "status_not_reobserved")
    require(all(e["type"] == "org.apache.hc.core5.http.impl.io.IncomingHttpEntity"
                for e in records("responseEntity")) and
            all(e["type"] == "org.apache.hc.core5.http.impl.io.ContentLengthInputStream"
                for e in records("content.stream")), "unsupported_entity_or_stream")
    response = identity("tunnelResponse", "before.getCode", "before.getEntity")
    entity = identity("responseEntity", "content.entity", "before.toString")
    stream = identity("content.stream", "stream.close")
    endpoint = identity("pool.release", "runtime.discardEndpoint")
    runtime = identity("execRuntime")
    require(len({response, entity, stream, endpoint, runtime}) == 5, "cross_object_alias")
    require(names.count("pool.release") == names.count("runtime.discardEndpoint") == 1 and
            names.index("pool.release") < names.index("runtime.discardEndpoint") < names.index("client"),
            "unverified_pool_release")
    require(one("isAuthenticationEnabled")["value"] is True, "authentication_config")
    checks = records("keepAlive")
    require(not checks or (len(checks) == 1 and checks[0]["value"] is server["keep_alive"]),
            "connection_policy_mismatch")
    challenged = one("isChallenged")["value"]
    require(challenged is (status == 407) and [r["value"] for r in records("updateAuthState")] ==
            ([False] if challenged else []), "unsupported_authentication_branch")

    # Require paired call sites. A failed toString is not a completed entity read.
    actions = []
    pending = None
    reads = 0
    for i, e in enumerate(events):
        key = e["ev"]
        if key in ("before.getCode", "before.getEntity"):
            expected = "getCode" if key == "before.getCode" else "responseEntity"
            require(names[i+1] == expected and i > names.index("tunnelResponse"), "unpaired_receiver")
        elif key in ("before.consume", "before.toString"):
            require(not pending and e["id"] == entity and i > names.index("responseEntity"), "wrong_entity")
            require(names[i+1:i+4] == ["content.entity", "content.stream", "stream.close"], "missing_stream")
            pending = key
            if key == "before.toString":
                reads += 1
        elif key == "after.consume":
            require(pending == "before.consume", "missing_consume")
            actions.append("consume_response_entity")
            pending = None
        elif key == "after.toString":
            require(pending == "before.toString", "missing_read")
            pending = None
        elif key == "before.disconnectEndpoint":
            require(not pending and e["id"] == runtime and names[i+1:i+4] == [
                "endpoint.close", "runtime.disconnectEndpoint", "after.disconnectEndpoint"], "disconnect_incomplete")
            require(events[i+1]["id"] == endpoint and events[i+2]["id"] == runtime, "wrong_endpoint")
            actions.append("disconnect_endpoint")
    for before, after in (("before.getCode", "getCode"), ("before.getEntity", "responseEntity"),
                          ("before.consume", "after.consume"), ("before.disconnectEndpoint", "after.disconnectEndpoint")):
        require(names.count(before) == names.count(after), "unpaired_call:"+before)
    require(reads == 1 and names.count("stream.close") == 1 + names.count("after.consume")
            and names.count("content.entity") == names.count("content.stream") == names.count("stream.close")
            and names.count("endpoint.close") == names.count("runtime.disconnectEndpoint")
            == actions.count("disconnect_endpoint")
            and names.index("before.toString") < names.index("pool.release")
            and all(i < names.index("pool.release") for i, n in enumerate(names) if n.startswith("after.")),
            "incomplete_read")
    require(pending is None or (pending == "before.toString" and
            run["client"]["reason"] == "org.apache.hc.core5.http.StreamClosedException"), "missing_read_outcome")
    return dict(resource_actions=actions, response_id=response, entity_id=entity, stream_id=stream,
                status_reads=[status, status], challenged=challenged, entity_read_completed=pending is None,
                endpoint_id=endpoint, pool_release_count=1, peer_close=server["peer_close"],
                client_exception=run["client"]["reason"])
