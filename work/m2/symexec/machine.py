"""Bounded interpreter for TypedJimple. Explore each root once, preserving call context."""
from collections import Counter
from dataclasses import dataclass, field, replace
from hashlib import sha256

from .hooks import hook_error
from .terms import (PARENT, WIDTH, binary, boolean, check, const, instance, neg,
                    sort_of, subtype, typ)


def term_size(term):
    stack = [term]
    count = 0
    while stack and count <= 1024:
        node = stack.pop()
        count += 1
        stack.extend(v for v in node.values() if isinstance(v, dict))
        stack.extend(node.get("args", ()))
    return count


@dataclass
class State:
    method: str
    pc: int = 0
    locals: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    stack: tuple = ()
    heap: dict = field(default_factory=dict)
    symbols: dict = field(default_factory=dict)
    conditions: tuple = ()
    effects: tuple = ()
    hooks: tuple = ()
    limits: tuple = ()
    issues: tuple = ()
    fault_updates: tuple = ()
    trace: tuple = ()
    visits: dict = field(default_factory=dict)
    hits: frozenset = frozenset()
    caught: dict | None = None
    sends: int = 0
    last_attempt: int = 0
    status_read: tuple | None = None
    invalidated: bool = False
    consumed: frozenset = frozenset()

    def fork(self):
        return replace(self, locals=self.locals.copy(), heap=self.heap.copy(),
                       symbols=self.symbols.copy(), visits=self.visits.copy())

    def constrain(self, expr):
        if expr.get("op") in ("object", "cmp") or expr.get("sort") == "ARRAY":
            raise ValueError("unsupported condition")
        if expr != boolean(True) and expr not in self.conditions:
            self.conditions += (expr,)

    def mark(self, code):
        if code not in self.limits:
            self.limits += (code,)

    def symbol(self, name, role, sort, origin):
        entry = dict(name=name, role=role, sort=sort, origin=origin)
        if name in self.symbols and self.symbols[name] != entry:
            raise ValueError("symbol collision: " + name)
        self.symbols[name] = entry
        return dict(op="var", name=name)


class Machine:
    """The entry is the containing method of an anchor. Only configured inputs are controllable."""
    def __init__(self, methods, bounds, model, captures, stages):
        self.methods, self.bounds, self.model = methods, bounds, model
        self.captures, self.stages = captures, stages
        self.diag = Counter()
        self.results = []
        self.truncated = set()

    def problem(self, state, code, detail=""):
        self.diag[code, state.method, state.pc, detail] += 1
        state.mark(code)
        # Immutable per-path provenance survives forks and exceptional unwinding.
        issue = (code, state.method, state.pc, detail)
        if issue not in state.issues:
            state.issues += (issue,)

    def unknown(self, s, why, t, origin=None):
        self.problem(s, why, origin or t)
        origin = origin or f"{s.method}@{s.pc}"
        return s.symbol("tmp_" + str(len(s.symbols)), "INTERNAL", sort_of(t) or "BV32", origin)

    def state_field(self, s, origin, t, owner=None):
        if origin in s.heap:
            if (s.fault_updates and any(u["field_path"] == origin for u in s.fault_updates)
                    and typ(s.heap[origin], s.symbols) != sort_of(t)):
                return self.unknown(s, "INVALID_FAULT_UPDATE", t, origin)
            return s.heap[origin]
        sort = sort_of(t)
        if not sort:
            return self.unknown(s, "UNSUPPORTED_EXPR", t)
        name = "s_" + sha256(origin.encode()).hexdigest()[:16]
        hits = [b for b in self.captures if b["field_name"] == origin
                and (not owner or b.get("owner_class") == owner)]
        # Ground at this coordinate. A bare field name would be grounded again
        # by consumers that search every attempt on this side (including L0).
        source = origin + "@" + hits[0]["coordinate"] if len(hits) == 1 else origin
        sym = s.symbol(name, "STATE", sort, source)
        s.symbols[name]["field_path"] = origin
        if s.invalidated:
            self.problem(s, "STATE_AFTER_UNKNOWN_CALL", origin)
        elif len(hits) != 1:
            self.problem(s, "STATE_AMBIGUOUS" if hits else "STATE_MISSING", origin)
        else:
            b = hits[0]
            if b.get("capture_location"):
                s.symbols[name]["capture_location"] = b["capture_location"]
                s.symbols[name]["owner_class"] = b.get("owner_class")
                s.symbols[name]["binding_origin"] = b.get("origin")
            kind, v = b["value_kind"], b.get("value")
            if b.get("observation_only") or (origin == "userResponse.code"
                                             and b["coordinate"].endswith("/FOLLOWUP")):
                self.problem(s, "STATE_OBSERVATION_ONLY", origin)
            elif kind == "NULL" and sort == "REF_NULLABLE":
                s.constrain(dict(op="is_null", arg=sym))
            elif kind in ("NON_NULL_REF", "RUNTIME_TYPE") and sort == "REF_NULLABLE":
                if b.get("capture_location") and v:
                    s.symbols[name]["runtime_class"] = v
                s.constrain(neg(dict(op="is_null", arg=sym)))
                if kind == "RUNTIME_TYPE" and v in PARENT:
                    s.constrain(instance(sym, v))
            elif ((kind, sort) == ("BOOL", "BOOL") and type(v) is bool or
                  (kind, sort) in {("INT", "BV32"), ("LONG", "BV64")} and type(v) is int or
                  (kind, sort) == ("STRING_CONST", "FINITE_STRING") and isinstance(v, str)):
                s.constrain(binary("==", sym, const(v, sort), s.symbols))
            else:
                self.problem(s, "STATE_UNKNOWN", origin)
        s.heap[origin] = sym
        return sym

    def parameter(self, s, node):
        i, t = node["index"], node["type"]
        if i in s.params:
            return s.params[i]
        spec = self.model.get("parameters", {}).get(s.method, {}).get(str(i), {})
        role = spec.get("role", "INTERNAL")
        origin = spec.get("origin", f"{s.method}@parameter{i}")
        if not spec and i == 0 and "RECOVER_EXCEPTION" in self.stages.get(s.method, ()):
            role, origin = "FAULT_OUTCOME", "recover.arg0"
        if role == "STATE" and origin.startswith("@parameter") and not self.captures:
            # An unvisited method (e.g. sameConnection on 200) has no argument evidence.
            role, origin = "INTERNAL", s.method + origin
        if role == "STATE":
            return self.state_field(s, origin, t, spec.get("owner_class"))
        if role not in ("INPUT", "INTERNAL", "FAULT_OUTCOME") or not sort_of(t):
            return self.unknown(s, "UNSUPPORTED_EXPR", t)
        if "value" in spec:
            if spec["value"] is None and sort_of(t) == "REF_NULLABLE":
                return dict(op="null")
            return const(spec["value"], "ARRAY" if t.endswith("[]") else sort_of(t))
        sym = s.symbol(spec.get("name", "p"+str(i)), role, sort_of(t), origin)
        if role == "INTERNAL":
            self.problem(s, "UNBOUND_PARAMETER", origin)
        if role == "FAULT_OUTCOME":
            if "hook" in spec:
                kind = {"REF_NULLABLE": "exception", "BV32": "status"}.get(sort_of(t))
                if s.hooks:
                    self.problem(s, "MULTIPLE_FAULT_SITES")
                    s.hooks = ()
                elif self.check_hook(s, spec["hook"], kind):
                    s.hooks += ({**spec["hook"], "fault_outcome_symbol": sym["name"]},)
            if t in PARENT:
                s.constrain(instance(sym, t))
            elif sort_of(t) == "REF_NULLABLE":
                self.problem(s, "UNMODELED_FAULT_TYPE", t)
        if sort_of(t) == "FINITE_STRING":
            values = spec.get("values", [])
            if not values:
                self.problem(s, "STRING_DOMAIN_MISSING", origin)
            else:
                s.constrain(dict(op="or", args=[
                    binary("==", sym, const(v, "FINITE_STRING"), s.symbols) for v in values]))
        return sym

    def location(self, s, node):
        if "base" not in node:
            return node["signature"]
        base = self.read(s, node["base"])
        if base.get("op") == "var":
            declared = s.symbols[base["name"]]
            source = declared.get("field_path", declared["origin"])
            if source != "this":
                self.require_non_null(s, base)
            return ("" if source == "this" else source + ".") + node["name"]
        self.problem(s, "UNSUPPORTED_RECEIVER")
        return node["signature"]

    def require_non_null(self, s, ref):
        if ref.get("op") == "var" and typ(ref, s.symbols) == "REF_NULLABLE":
            if s.symbols[ref["name"]]["origin"] != "this":
                s.constrain(neg(dict(op="is_null", arg=ref)))
                self.diag["IMPLICIT_EXCEPTION_UNMODELED", s.method, s.pc, "null receiver"] += 1
        elif ref["op"] == "null":
            s.constrain(boolean(False))

    def read(self, s, x):
        k, t = x["k"], x["type"]
        if k == "local":
            if x["name"] in s.locals:
                return s.locals[x["name"]]
        elif k == "param":
            return self.parameter(s, x)
        elif k == "this":
            if -1 in s.params:
                return s.params[-1]
            ref = s.symbol("this_ref", "INTERNAL", "REF_NULLABLE", "this")
            s.constrain(neg(dict(op="is_null", arg=ref)))
            return ref
        elif k == "caught" and s.caught:
            return s.caught
        elif k == "null":
            return dict(op="null")
        elif k == "new":
            return dict(op="object", type_name=x["class"], site=len(s.trace))
        elif k == "const":
            return const(x["value"], sort_of(t))
        elif k == "field":
            return self.state_field(s, self.location(s, x), t, x["owner"])
        elif k == "bin":
            a, b = self.read(s, x["a"]), self.read(s, x["b"])
            # Keep repeated x=x+x from expanding an exponential JSON tree.
            if term_size(a) + term_size(b) > 1024:
                return self.unknown(s, "EXPRESSION_LIMIT", t)
            if x["op"] == "cmp" and typ(a, s.symbols) == typ(b, s.symbols) == "BV64":
                return dict(op="cmp", left=a, right=b, sort="BV32")
            if x["op"] in ("==", "!=") and x["a"]["type"] == "java.lang.String" and b["op"] != "null":
                return self.unknown(s, "UNSUPPORTED_STRING_IDENTITY", t)
            try:
                return binary(x["op"], a, b, s.symbols)
            except ValueError:
                pass
        elif k in ("instanceof", "cast", "neg", "length"):
            a = self.read(s, x["arg"])
            if k == "instanceof":
                if a["op"] == "null":
                    return boolean(False)
                if x["target"] in PARENT:
                    if a["op"] == "object" and a["type_name"] in PARENT:
                        return boolean(subtype(a["type_name"], x["target"]))
                    if a["op"] == "var" and typ(a, s.symbols) == "REF_NULLABLE":
                        return instance(a, x["target"])
            elif k == "neg" and typ(a, s.symbols) in WIDTH:
                return binary("-", const(0, typ(a, s.symbols)), a, s.symbols)
            elif k == "cast" and (a["op"] == "null" or t == x["arg"]["type"] or subtype(x["arg"]["type"], t)
                                  or (t == "int" and x["arg"]["type"] in ("byte", "short", "char"))):
                return a
            elif k == "length" and a.get("sort") == "ARRAY":
                return const(len(a["value"]))
        elif k == "array":
            a, i = self.read(s, x["base"]), self.read(s, x["index"])
            if a.get("sort") == "ARRAY" and i["op"] == "const" and 0 <= i["value"] < len(a["value"]):
                return const(a["value"][i["value"]], sort_of(t))
        return self.unknown(s, "UNSUPPORTED_EXPR", t, k + ":" + t)

    def write(self, s, lhs, value):
        if not lhs:
            return
        if lhs["k"] == "local":
            s.locals[lhs["name"]] = value
        elif lhs["k"] == "field":
            s.heap[self.location(s, lhs)] = value
        else:
            self.problem(s, "UNSUPPORTED_STORE")

    def context(self, s):
        root = s.stack[0][0] if s.stack else s.method
        return self.model.get("contexts", {}).get(root, self.model.get("context"))

    def check_hook(self, s, hook, kind):
        last = next((e for e in reversed(s.effects) if e["kind"] == "SEND_REQUEST"), None)
        context = self.context(s)
        # Without a snapshot the entry attempt of a recovery root comes from
        # its argument model. Never silently rebind an actual capture.
        if context and not self.captures and not last and isinstance(hook, dict):
            context = dict(context, attempt=hook.get("attempt"))
        error = hook_error(hook, kind, self.bounds["max_sends"], context=context, last_send=last)
        if error:
            self.problem(s, "INVALID_INJECTION_HOOK", error)
        return not error

    def effect(self, s, eff):
        eff = dict(eff)
        if eff["kind"] == "SEND_REQUEST":
            logical = (self.context(s) or {}).get("logical")
            if logical:
                eff.setdefault("logical", logical)
            # A recovery root can begin after one or more sends by its caller.
            # Keep the number of local effects separate from the logical attempt.
            attempt = eff.get("attempt", s.last_attempt + 1)
            if type(attempt) is not int or attempt <= s.last_attempt:
                self.cut(s, "INVALID_SEND_ATTEMPT")
                return False
            if attempt > self.bounds["max_sends"]:
                self.cut(s, "SEND_LIMIT")
                return False
            s.sends += 1
            s.last_attempt = eff["attempt"] = attempt
        s.effects += (eff,)
        return True

    def retry_on_return(self, s, value):
        """Predict the caller's retry only for a modeled recovery root returning a new engine."""
        spec = self.model.get("retry_on_return", {}).get(s.method)
        if not spec or not value or value["op"] == "null" or s.sends:
            return True
        if (value["op"] != "object" or value.get("type_name") != spec["type_name"]
                or "site" not in value or len(s.hooks) != 1):
            self.problem(s, "UNRESOLVED_RETRY")
            return True
        hook = s.hooks[0]
        attempt = hook.get("attempt")
        if not hook.get("logical") or type(attempt) is not int or attempt < 1:
            self.problem(s, "UNRESOLVED_RETRY")
            return True
        return self.effect(s, dict(kind="SEND_REQUEST", method=spec["method"],
                                   logical=hook["logical"], attempt=attempt + 1))

    @staticmethod
    def status_source(s, target, cfg, receiver):
        """Identify one response read within this path only. None forbids reuse."""
        if s.invalidated or not receiver:
            return None
        if receiver["op"] == "object" and "site" in receiver:
            # 'site' is the dynamic trace index of new, including loop iterations.
            identity = ("new", receiver["type_name"], receiver["site"])
        elif receiver["op"] == "var" and typ(receiver, s.symbols) == "REF_NULLABLE":
            symbol = s.symbols[receiver["name"]]
            if symbol["role"] == "INTERNAL" and symbol["origin"] != "this":
                return None
            identity = ("ref", receiver["name"])
        else:
            return None
        hook = cfg["hook"]
        return (identity, target, cfg["name"], cfg["origin"], s.last_attempt,
                hook["logical"], hook["attempt"], hook["stage"],
                frozenset(hook["boundary_candidates"]))

    def cut(self, s, reason):
        self.problem(s, reason)
        self.truncated.add(reason)
        self.results.append(s)

    def escape(self, s, value):
        """First compatible handler in table order; unwind to the exact invoking unit."""
        if value["op"] == "null":
            value = dict(op="object", type_name="java.lang.NullPointerException")
        exc = value.get("type_name")
        if exc not in PARENT:
            self.cut(s, "UNKNOWN_EXCEPTION_TYPE")
            return []
        while True:
            for trap in self.methods[s.method]["traps"]:
                if trap["begin"] <= s.pc < trap["end"]:
                    if trap["type"] not in PARENT:
                        self.cut(s, "UNKNOWN_HANDLER_TYPE")
                        return []
                    if subtype(exc, trap["type"]):
                        s.pc, s.caught = trap["handler"], value
                        return [s]
            if not s.stack:
                s.hits |= {"exception_exit"}
                self.effect(s, dict(kind="THROW_ESCAPE", exception=exc))
                self.results.append(s)
                return []
            self.unwind(s)

    @staticmethod
    def unwind(s):
        s.method, s.pc, locals_, s.params, s.caught, lhs = s.stack[-1]
        s.locals, s.stack = locals_.copy(), s.stack[:-1]
        return lhs

    def apply_fault_updates(self, s, cfg, exc):
        """Apply explicit, typed scalar writes to the exceptional branch only."""
        table = cfg.get("exception_updates", {})
        if not isinstance(table, dict) or not table.keys() <= set(cfg["exceptions"]):
            return False
        writes = table.get(exc, {})
        if not isinstance(writes, dict):
            return False
        pending = {}
        for field_path, spec in writes.items():
            if not field_path or not isinstance(spec, dict):
                return False
            sort, value = spec.get("sort"), spec.get("value")
            if sort == "BOOL":
                if type(value) is not bool:
                    return False
            elif sort in WIDTH:
                half = 1 << (WIDTH[sort] - 1)
                if type(value) is not int or not -half <= value < half:
                    return False
            else:
                return False
            if field_path in s.heap and typ(s.heap[field_path], s.symbols) != sort:
                return False
            pending[field_path] = const(value, sort)
        # Preserve pre-fault symbols and predicates, but direct future reads to
        # the new values. The heap is shared across frames, not across forks.
        for field_path, value in pending.items():
            s.heap[field_path] = value
            s.fault_updates += (dict(exception=exc, field_path=field_path, value=value),)
        return True

    def read_only_call(self, s, target, t, model, receiver, lhs):
        """Model a zero-argument read. Split a nullable receiver before any heap read."""
        if receiver["op"] == "null":
            return self.escape(s, dict(op="object", type_name="java.lang.NullPointerException"))
        if receiver["op"] != "var" or typ(receiver, s.symbols) != "REF_NULLABLE":
            return None
        entry = s.symbols[receiver["name"]]
        if "receiver_field" in model:
            # The field belongs to this receiver, not a global response/URL.
            if not (entry["role"] == "STATE" or entry["origin"] == "this"
                    or "@parameter" in entry["origin"] and entry["name"].startswith("p")):
                return None
            base = entry.get("field_path", entry["origin"])
            field = ("" if base == "this" else base + ".") + model["receiver_field"]
            owner = target.split("#")[0]
            if "requires_receiver" in model:
                # Interface getter verified for exactly one concrete implementation.
                owner = model["requires_receiver"]
                if (s.invalidated or entry.get("runtime_class") != owner
                        or s.heap.get(base) != receiver):
                    return None
        elif (target == "java.io.IOException#getCause()Ljava/lang/Throwable;"
              and model.get("summary") == "ssl_handshake_cause" and not s.invalidated
              and entry["role"] == "FAULT_OUTCOME"
              and instance(receiver, "javax.net.ssl.SSLHandshakeException") in s.conditions):
            # In the finite exception hierarchy this receiver inherits Throwable.getCause.
            # Never bind its cause to a driver input or assume a certificate error.
            value = s.symbol("cause_" + entry["name"], "INTERNAL", "REF_NULLABLE",
                             entry["origin"] + ".cause")
            self.write(s, lhs, value)
            s.pc += 1
            return [s]
        else:
            return None
        null = dict(op="is_null", arg=receiver)
        branches = []
        if neg(null) not in s.conditions:
            child = s.fork()
            child.constrain(null)
            branches = self.escape(child, dict(op="object", type_name="java.lang.NullPointerException"))
            s.constrain(neg(null))
        self.write(s, lhs, self.state_field(s, field, t, owner))
        s.pc += 1
        return [s] + branches

    def invoke(self, s, x, lhs):
        target, t = x["method"], x["type"]
        args = {i: self.read(s, a) for i, a in enumerate(x["args"])}
        model = self.model.get("calls", {}).get(target, {})
        if "base" in x:
            args[-1] = self.read(s, x["base"])
            if not x["args"] and ("receiver_field" in model or "summary" in model):
                result = self.read_only_call(s, target, t, model, args[-1], lhs)
                if result is not None:
                    return result
            self.require_non_null(s, args[-1])
        # Validate the receiver before either a first fault read or a repeated
        # status read. The fault branch below returns without calling a getter.
        if "receiver_state" in model and (s.invalidated or not args.get(-1)
                                         or s.heap.get(model["receiver_state"]) != args[-1]):
            self.cut(s, "UNRESOLVED_RESPONSE_IDENTITY")
            return []
        effect = model.get("effect")
        if not effect and "SEND_REQ" in self.stages.get(target, ()):
            effect = dict(kind="SEND_REQUEST")
        if effect and not self.effect(s, effect):
            return []
        body = self.methods.get(target)
        if "fault" in model:
            # A configured I/O primitive has a normal continuation and finite abnormal outcomes.
            cfg = model["fault"]
            status = cfg["kind"] == "status"
            if not s.hooks and not self.check_hook(s, cfg.get("hook"), cfg["kind"]):
                self.cut(s, "INVALID_INJECTION_HOOK")
                return []
            source = self.status_source(s, target, cfg, args.get(-1)) if status else None
            if s.hooks:
                if source is not None and source == s.status_read and len(s.hooks) == 1:
                    self.write(s, lhs, dict(op="var", name=s.hooks[0]["fault_outcome_symbol"]))
                    s.pc += 1
                    return [s]
                self.cut(s, "MULTIPLE_FAULT_SITES")
                return []
            name = cfg["name"] + "_" + str(len(s.hooks))
            z = s.symbol(name, "FAULT_OUTCOME", "BV32" if status else "REF_NULLABLE", cfg["origin"])
            hook = {**cfg["hook"], "fault_outcome_symbol": name}
            if status:
                s.status_read = source
                s.hooks += (hook,)
                self.write(s, lhs, z)
                s.pc += 1
                return [s]
            branches = []
            for exc in cfg["exceptions"]:
                b = s.fork()
                b.hooks += (hook,)
                if exc not in PARENT or not subtype(exc, "java.lang.Throwable"):
                    self.cut(b, "UNKNOWN_EXCEPTION_TYPE")
                    continue
                b.constrain(instance(z, exc))
                # The handler below dispatches a concrete exception, so a base
                # class branch must not also admit its subclasses in the PC.
                for child, parent in PARENT.items():
                    if parent == exc:
                        b.constrain(neg(instance(z, child)))
                if not self.apply_fault_updates(b, cfg, exc):
                    self.cut(b, "INVALID_FAULT_UPDATE")
                    continue
                branches.extend(self.escape(b, dict(op="object", type_name=exc)))
            s.constrain(dict(op="is_null", arg=z))
            if lhs:
                self.write(s, lhs, self.unknown(s, "UNMODELED_IO_RETURN", t))
            s.pc += 1
            return [s] + branches
        if model.get("single_attempt") and s.sends != 1:
            self.cut(s, "UNOBSERVED_RESPONSE_ATTEMPT")
            return []
        if "status_equals" in model:
            # A challenge must refer to the exact response that supplied this status.
            response = args.get(model["response_arg"], {})
            if (s.invalidated or len(s.hooks) != 1 or not s.status_read
                    or response.get("op") != "var" or s.status_read[0] != ("ref", response["name"])
                    or s.last_attempt != s.hooks[0]["attempt"]):
                self.cut(s, "UNRESOLVED_RESPONSE_IDENTITY")
                return []
            z = dict(op="var", name=s.hooks[0]["fault_outcome_symbol"])
            value = binary("==", z, const(model["status_equals"]), s.symbols)
        elif "stream_op" in model:
            entity = args.get(0, {})
            if (s.invalidated or entity.get("op") != "var"
                    or s.symbols[entity["name"]].get("runtime_class") != model["stream_class"]):
                self.cut(s, "UNRESOLVED_STREAM_IDENTITY")
                return []
            if model["stream_op"] == "consume":
                s.consumed |= {entity["name"]}
                value = None
            elif model["stream_op"] == "read":
                if entity["name"] in s.consumed:
                    return self.escape(s, dict(op="object", type_name=model["closed_exception"]))
                value = const(model["body"], "FINITE_STRING")
            else:
                self.cut(s, "UNSUPPORTED_STREAM_OP")
                return []
        elif model.get("returns_receiver"):
            value = args[-1]
        elif "state" in model:
            value = self.state_field(s, model["state"], t, model.get("owner_class"))
        elif "constant" in model:
            value = const(model["constant"], sort_of(t))
        elif model.get("event_only") and t == "void":
            value = None
        elif target == "java.lang.String#equals(Ljava/lang/Object;)Z" and all(
                typ(args[i], s.symbols) == "FINITE_STRING" for i in (-1, 0)):
            value = binary("==", args[-1], args[0], s.symbols)
        elif target == "java.lang.String#length()I" and args[-1]["op"] == "const":
            value = const(len(args[-1]["value"].encode("utf-16-le")) // 2)
        elif target.endswith("#<init>()V") and target.split("#")[0] in PARENT:
            value = None
        elif body and "units" in body and (x["direct"] or body["closed"]):
            if len(s.stack) >= self.bounds["max_call_depth"]:
                self.cut(s, "CALL_DEPTH_LIMIT")
                return []
            s.stack += ((s.method, s.pc, s.locals, s.params, s.caught, lhs),)
            s.method, s.pc, s.locals, s.params, s.caught = target, 0, {}, args, None
            return [s]
        else:
            self.problem(s, "UNKNOWN_CALL", target)
            s.heap.clear()
            s.invalidated = True
            value = self.unknown(s, "UNINTERPRETED_CALL", t, target) if lhs else None
        self.write(s, lhs, value)
        s.pc += 1
        return [s]

    def step(self, s, unit):
        op = unit["op"]
        if op in ("assign", "invoke"):
            rhs, lhs = unit["rhs"], unit.get("lhs")
            if rhs["k"] == "invoke":
                return self.invoke(s, rhs, lhs)
            self.write(s, lhs, self.read(s, rhs))
        elif op == "if":
            test = self.read(s, unit["arg"])
            if typ(test, s.symbols) != "BOOL":
                self.cut(s, "UNSUPPORTED_CONDITION")
                return []
            other = s.fork()
            other.constrain(neg(test))
            other.pc += 1
            s.constrain(test)
            s.pc = unit["target"]
            return [s, other]
        elif op == "switch":
            key = self.read(s, unit["arg"])
            branches = []
            for label, dest in unit["cases"].items():
                test = binary("==", key, const(int(label)), s.symbols)
                child = s.fork()
                child.pc = dest
                child.constrain(test)
                branches.append(child)
            for label in unit["cases"]:
                s.constrain(binary("!=", key, const(int(label)), s.symbols))
            s.pc = unit["default"]
            return branches + [s]
        elif op == "goto":
            s.pc = unit["target"]
            return [s]
        elif op == "throw":
            return self.escape(s, self.read(s, unit["arg"]))
        elif op == "return":
            value = self.read(s, unit["arg"]) if "arg" in unit else None
            if self.methods[s.method]["result"] == "boolean" and value in (const(0), const(1)):
                value = boolean(value["value"])
            if not s.stack:
                if not self.retry_on_return(s, value):
                    return []
                # Emit a concrete effect per result, never compare variable names as behavior.
                if (value and value["op"] != "const" and self.methods[s.method]["result"] == "boolean"
                        and typ(value, s.symbols) == "BOOL"):
                    for result, predicate in ((True, value), (False, neg(value))):
                        branch = s.fork()
                        branch.constrain(predicate)
                        self.effect(branch, dict(kind="RETURN_VALUE", value=boolean(result)))
                        self.results.append(branch)
                    return []
                if value is not None:
                    if value["op"] in ("const", "null") and value.get("sort") != "ARRAY":
                        self.effect(s, dict(kind="RETURN_VALUE", value=value))
                    elif value["op"] == "object" and value.get("type_name"):
                        self.effect(s, dict(kind="RETURN_VALUE",
                                            value=dict(op="object", type_name=value["type_name"])))
                    else:
                        self.problem(s, "SYMBOLIC_RETURN")
                self.results.append(s)
                return []
            lhs = self.unwind(s)
            self.write(s, lhs, value)
        elif op != "nop":
            self.cut(s, "UNSUPPORTED_INSTRUCTION")
            return []
        s.pc += 1
        return [s]

    def run(self, root):
        todo = [State(root)]
        budget = self.bounds["max_steps_per_method"]
        while todo and budget > 0 and len(self.results) < self.bounds["max_terminal_paths"]:
            s = todo.pop()
            budget -= 1
            loc = (s.method, s.pc)
            visit = s.visits.get(loc, 0) + 1
            if visit > self.bounds["max_visits"]:
                self.cut(s, "LOOP_UNROLL_LIMIT")
                continue
            s.visits[loc] = visit
            s.trace += (loc,)
            if not s.stack:
                s.hits |= {s.pc}
            unit = self.methods[s.method]["units"][s.pc]
            if len(s.trace) > self.bounds["max_path_steps"]:
                self.cut(s, "PATH_STEP_LIMIT")
                continue
            try:
                children = self.step(s, unit)
            except (ValueError, KeyError, TypeError, IndexError) as ex:
                self.problem(s, "UNSUPPORTED_EXPR", type(ex).__name__)
                self.cut(s, "UNSUPPORTED_INSTRUCTION")
                continue
            for child in reversed(children):
                if len(children) > 1 and child.conditions:
                    result = check(child.conditions, child.symbols, self.bounds["smt_timeout_ms"])
                    if result == "INFEASIBLE":
                        self.diag["UNSAT_PRUNED", loc[0], loc[1], ""] += 1
                        continue
                    if result in ("TIMEOUT", "UNKNOWN"):
                        self.problem(child, "SMT_" + result)
                todo.append(child)
        if todo:
            self.truncated.add("METHOD_STEP_LIMIT" if budget <= 0 else "TERMINAL_PATH_LIMIT")
        return self.results
