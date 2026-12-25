"""M2 v1 expressions and per-path feasibility, independent of the A solver."""
from functools import lru_cache
import json
import z3

WIDTH = {"BV32": 32, "BV64": 64}
OPS = {"==": "eq", "!=": "ne", "<": "slt", "<=": "sle", ">": "sgt", ">=": "sge",
       "+": "bvadd", "-": "bvsub", "*": "bvmul", "&": "bvand", "|": "bvor", "^": "bvxor"}
PARENT = {
    "java.lang.Throwable": "java.lang.Object", "java.lang.Exception": "java.lang.Throwable",
    "java.lang.RuntimeException": "java.lang.Exception",
    "java.lang.NullPointerException": "java.lang.RuntimeException",
    "java.lang.IllegalStateException": "java.lang.RuntimeException",
    "java.io.IOException": "java.lang.Exception", "java.io.InterruptedIOException": "java.io.IOException",
    "java.net.SocketTimeoutException": "java.io.InterruptedIOException",
    "java.net.SocketException": "java.io.IOException", "java.io.EOFException": "java.io.IOException",
    "java.net.ConnectException": "java.net.SocketException", "java.net.ProtocolException": "java.io.IOException",
    "java.net.UnknownHostException": "java.io.IOException",
    "java.net.NoRouteToHostException": "java.net.SocketException",
    "javax.net.ssl.SSLException": "java.io.IOException",
    "javax.net.ssl.SSLHandshakeException": "javax.net.ssl.SSLException",
    "javax.net.ssl.SSLPeerUnverifiedException": "javax.net.ssl.SSLException",
    "java.security.GeneralSecurityException": "java.lang.Exception",
    "java.security.cert.CertificateException": "java.security.GeneralSecurityException",
    "org.apache.hc.core5.http.HttpException": "java.lang.Exception",
    "org.apache.hc.core5.http.StreamClosedException": "java.io.IOException",
    "org.apache.hc.client5.http.impl.TunnelRefusedException": "org.apache.hc.core5.http.HttpException",
}


def subtype(child, target):
    while child:
        if child == target:
            return True
        child = PARENT.get(child)
    return False


def sort_of(t):
    if t == "boolean":
        return "BOOL"
    if t in ("int", "byte", "short", "char"):
        return "BV32"
    if t == "long":
        return "BV64"
    if t == "java.lang.String":
        return "FINITE_STRING"
    if t in ("float", "double", "void"):
        return None
    return "REF_NULLABLE"


def const(value, sort="BV32"):
    return dict(op="const", sort=sort, value=value)


def boolean(value):
    return const(bool(value), "BOOL")


def neg(x):
    if x["op"] == "const" and x["sort"] == "BOOL":
        return boolean(not x["value"])
    if x["op"] == "not":
        return x["args"][0]
    return dict(op="not", args=[x])


def typ(x, symbols):
    op = x["op"]
    if op == "var":
        return symbols[x["name"]]["sort"]
    if op == "null":
        return "REF_NULLABLE"
    if op in ("const", "cmp") or op.startswith("bv"):
        return x.get("sort")
    return "BOOL"


def binary(op, a, b, symbols):
    if op not in OPS:
        raise ValueError("unsupported arithmetic")
    if b["op"] == "null" or a["op"] == "null":
        if op not in ("==", "!="):
            raise ValueError("null ordering")
        ref = b if a["op"] == "null" else a
        if ref["op"] in ("const", "null"):
            check = boolean(ref["op"] == "null")
        else:
            if typ(ref, symbols) != "REF_NULLABLE":
                raise ValueError("nullable value outside model")
            check = dict(op="is_null", arg=ref)
        return check if op == "==" else neg(check)
    # Jimple emits lcmp followed by an integer comparison against zero.
    if a["op"] == "cmp" and b == const(0) and op in ("==", "!=", "<", "<=", ">", ">="):
        return binary(op, a["left"], a["right"], symbols)
    if any(x["op"] in ("object", "cmp") or x.get("sort") == "ARRAY" for x in (a, b)):
        raise ValueError("internal value cannot be exported in a v1 expression")
    sa, sb = typ(a, symbols), typ(b, symbols)
    if sa == "BOOL" and b in (const(0), const(1)):
        b, sb = boolean(b["value"]), "BOOL"
    if sb == "BOOL" and a in (const(0), const(1)):
        a, sa = boolean(a["value"]), "BOOL"
    if sa != sb:
        raise ValueError("incompatible sorts")
    if sa == "BOOL" and op in ("&", "|", "^"):
        if op == "^":
            return binary("!=", a, b, symbols)
        return dict(op="and" if op == "&" else "or", args=[a, b])
    if sa not in WIDTH and op not in ("==", "!="):
        raise ValueError("non-numeric arithmetic")
    if sa == "BOOL" and op in ("==", "!=") and b["op"] == "const":
        return a if b["value"] == (op == "==") else neg(a)
    if a["op"] == b["op"] == "const" and op in ("==", "!="):
        return boolean((a == b) == (op == "=="))
    return dict(op=OPS[op], sort=sa, left=a, right=b)


def instance(arg, target):
    return dict(op="instanceof", arg=arg, type_name=target)


def smt(x, variables):
    op = x["op"]
    if op == "var":
        return variables[x["name"]]
    if op == "null":
        return z3.IntVal(0)
    if op == "const":
        sort, v = x["sort"], x["value"]
        if sort in WIDTH:
            return z3.BitVecVal(v, WIDTH[sort])
        if sort == "BOOL":
            return z3.BoolVal(v)
        if sort == "FINITE_STRING":
            return z3.StringVal(v)
        raise ValueError(sort)
    if op in ("not", "and", "or"):
        return {"not": z3.Not, "and": z3.And, "or": z3.Or}[op](
            *(smt(a, variables) for a in x["args"]))
    if op == "is_null":
        return smt(x["arg"], variables) == 0
    if op == "instanceof":
        name = x["arg"]["name"]
        target = x["type_name"]
        if target not in PARENT and target != "java.lang.Object":
            raise ValueError("unknown class")
        return z3.And(variables[name] != 0, z3.Or(*[
            variables[name + ":type"] == i for i, t in enumerate(PARENT, 1) if subtype(t, target)]))
    a, b = smt(x["left"], variables), smt(x["right"], variables)
    return {
        "eq": lambda: a == b, "ne": lambda: a != b, "slt": lambda: a < b,
        "sle": lambda: a <= b, "sgt": lambda: a > b, "sge": lambda: a >= b,
        "bvadd": lambda: a+b, "bvsub": lambda: a-b, "bvmul": lambda: a*b,
        "bvand": lambda: a&b, "bvor": lambda: a|b, "bvxor": lambda: a^b,
    }[op]()


@lru_cache(maxsize=8192)
def _check(encoded, timeout):
    pc, types = json.loads(encoded)
    solver = z3.Solver()
    solver.set(timeout=timeout)
    var = {}
    for name, sort in types:
        if sort in WIDTH:
            var[name] = z3.BitVec(name, WIDTH[sort])
        elif sort == "BOOL":
            var[name] = z3.Bool(name)
        elif sort == "FINITE_STRING":
            var[name] = z3.String(name)
        elif sort == "REF_NULLABLE":
            var[name] = z3.Int(name)
            var[name + ":type"] = z3.Int(name + ":type")
        else:
            return "UNKNOWN"
    try:
        for expr in pc:
            solver.add(smt(expr, var))
        result = solver.check()
    except (ValueError, KeyError, z3.Z3Exception):
        return "UNKNOWN"
    if result == z3.sat:
        return "FEASIBLE"
    if result == z3.unsat:
        return "INFEASIBLE"
    return "TIMEOUT" if "timeout" in solver.reason_unknown() else "UNKNOWN"


def check(pc, symbols, timeout):
    unknown = any(x["op"] == "unknown" for x in pc)
    if boolean(False) in pc:
        return "INFEASIBLE"
    terms = [x for x in pc if x != boolean(True) and x["op"] != "unknown"]
    if not terms:
        return "UNKNOWN" if unknown else "FEASIBLE"
    types = sorted((k, v["sort"]) for k, v in symbols.items())
    status = _check(json.dumps([terms, types], separators=(",", ":")), timeout)
    return "UNKNOWN" if unknown and status == "FEASIBLE" else status
