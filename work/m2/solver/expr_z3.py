"""M2 v1 Expression AST to Z3 translator.

Supports the finite Java subset defined in docs/m2/M2-CONTRACT.md §2:
- Sorts: BOOL, BV32, BV64, REF_NULLABLE, TYPE, FINITE_STRING
- Ops: const, var, null, and, or, not, implies, eq, ne, slt, sle, sgt, sge,
  bvadd, bvsub, bvmul, bvand, bvor, bvxor, is_null, instanceof, unknown
- Strict conservative handling of `unknown`: never treated as a freely satisfiable
  uninterpreted boolean to claim SAT.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import z3

# Built-in Java exception & common HTTP runtime type hierarchy (child -> parents).
BUILTIN_SUPERTYPES: dict[str, tuple[str, ...]] = {
    "java.lang.Throwable": ("java.lang.Object",),
    "java.lang.Exception": ("java.lang.Throwable",),
    "java.io.IOException": ("java.lang.Exception",),
    "java.io.InterruptedIOException": ("java.io.IOException",),
    "java.net.SocketTimeoutException": ("java.io.InterruptedIOException",),
    "java.io.EOFException": ("java.io.IOException",),
    "java.net.SocketException": ("java.io.IOException",),
    "java.net.ConnectException": ("java.net.SocketException",),
    "java.net.NoRouteToHostException": ("java.net.SocketException",),
    "java.net.ProtocolException": ("java.io.IOException",),
    "java.net.UnknownHostException": ("java.io.IOException",),
    "javax.net.ssl.SSLException": ("java.io.IOException",),
    "javax.net.ssl.SSLHandshakeException": ("javax.net.ssl.SSLException",),
    "javax.net.ssl.SSLPeerUnverifiedException": ("javax.net.ssl.SSLException",),
    "okhttp3.internal.http.RouteException": ("java.lang.Exception",),
    "com.squareup.okhttp.internal.http.RouteException": ("java.lang.Exception",),
    "okhttp3.internal.http.RequestException": ("java.lang.Exception",),
    "com.squareup.okhttp.internal.http.RequestException": ("java.lang.Exception",),
    "java.lang.RuntimeException": ("java.lang.Exception",),
    "java.lang.NullPointerException": ("java.lang.RuntimeException",),
    "java.lang.IllegalStateException": ("java.lang.RuntimeException",),
    "org.apache.hc.core5.http.HttpException": ("java.lang.Exception",),
    "org.apache.hc.core5.http.StreamClosedException": ("java.io.IOException",),
    "org.apache.hc.client5.http.impl.TunnelRefusedException": ("org.apache.hc.core5.http.HttpException",),
}


class DomainRegistry:
    """Deterministic finite mapping from string/type names to positive integer IDs (0 = null)."""

    def __init__(self, initial: list[str] | None = None) -> None:
        self._name_to_id: dict[str, int] = {}
        self._id_to_name: dict[int, str] = {}
        for item in initial or []:
            self.intern(item)

    def intern(self, name: str) -> int:
        if name not in self._name_to_id:
            idx = len(self._name_to_id) + 1
            self._name_to_id[name] = idx
            self._id_to_name[idx] = name
        return self._name_to_id[name]

    def lookup(self, idx: int) -> str | None:
        if idx == 0:
            return None
        return self._id_to_name.get(idx)

    def all_names(self) -> list[str]:
        return list(self._name_to_id.keys())


class TypeHierarchy:
    """Tracks registered Java runtime types and resolves subtype closure for instanceof."""

    def __init__(self) -> None:
        self.registry = DomainRegistry(sorted(BUILTIN_SUPERTYPES.keys()))
        self._supertypes: dict[str, set[str]] = {
            k: set(v) for k, v in BUILTIN_SUPERTYPES.items()
        }
        for parents in BUILTIN_SUPERTYPES.values():
            for p in parents:
                self.registry.intern(p)

    def register(self, type_name: str, supertypes: tuple[str, ...] = ()) -> int:
        tid = self.registry.intern(type_name)
        if supertypes:
            self._supertypes.setdefault(type_name, set()).update(supertypes)
            for p in supertypes:
                self.registry.intern(p)
        return tid

    def is_subtype(self, candidate: str, target: str) -> bool:
        if candidate == target:
            return True
        visited: set[str] = set()
        stack = [candidate]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            for parent in self._supertypes.get(cur, ()):
                if parent == target:
                    return True
                stack.append(parent)
        return False

    def matching_type_ids(self, target_type: str) -> list[int]:
        self.register(target_type)
        ids = []
        for name in self.registry.all_names():
            if self.is_subtype(name, target_type):
                ids.append(self.registry.intern(name))
        return ids


@dataclass
class SymbolEntry:
    name: str
    sort: str
    z3_var: z3.ExprRef
    type_var: z3.ArithRef | None = None  # For REF_NULLABLE runtime type tracking
    role: str = "INTERNAL"
    origin: str = ""
    side: str | None = None


@dataclass
class TranslationResult:
    expr: z3.ExprRef | None
    unknown_nodes: list[dict[str, Any]] = field(default_factory=list)
    unsupported_ops: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_unknown(self) -> bool:
        return bool(self.unknown_nodes or self.unsupported_ops)


class Z3ContextEnv:
    """Manages Z3 variables, sorts, string/type registries, and AST translation."""

    def __init__(self) -> None:
        self.types = TypeHierarchy()
        self.strings = DomainRegistry(
            ["GET", "POST", "PUT", "DELETE", "HEAD", "PATCH", "OPTIONS", "HTTP", "DIRECT"]
        )
        self.symbols: dict[str, SymbolEntry] = {}
        self._unknown_counter = 0

    def declare_symbol(
        self,
        z3_name: str,
        sort: str,
        *,
        role: str = "INTERNAL",
        origin: str = "",
        side: str | None = None,
    ) -> SymbolEntry:
        if z3_name in self.symbols:
            return self.symbols[z3_name]
        type_var: z3.ArithRef | None = None
        if sort == "BOOL":
            var: z3.ExprRef = z3.Bool(z3_name)
        elif sort == "BV32":
            var = z3.BitVec(z3_name, 32)
        elif sort == "BV64":
            var = z3.BitVec(z3_name, 64)
        elif sort == "REF_NULLABLE":
            var = z3.BitVec(z3_name, 32)
            type_var = z3.Int(f"{z3_name}__type")
        elif sort == "TYPE":
            var = z3.Int(z3_name)
        elif sort == "FINITE_STRING":
            var = z3.Int(z3_name)
        else:
            raise ValueError(f"Unsupported symbol sort: {sort}")
        entry = SymbolEntry(
            name=z3_name,
            sort=sort,
            z3_var=var,
            type_var=type_var,
            role=role,
            origin=origin,
            side=side,
        )
        self.symbols[z3_name] = entry
        return entry

    def get_symbol(self, z3_name: str) -> SymbolEntry:
        if z3_name not in self.symbols:
            raise KeyError(f"Undeclared symbol: {z3_name}")
        return self.symbols[z3_name]

    def decode_model_value(self, model: z3.ModelRef, entry: SymbolEntry) -> Any:
        val = model.evaluate(entry.z3_var, model_completion=True)
        if entry.sort == "BOOL":
            return bool(z3.is_true(val))
        if entry.sort in ("BV32", "BV64"):
            return val.as_signed_long()
        if entry.sort == "FINITE_STRING":
            idx = val.as_long()
            return self.strings.lookup(idx) if idx > 0 else (None if idx == 0 else f"STR_{idx}")
        if entry.sort == "TYPE":
            idx = val.as_long()
            return self.types.registry.lookup(idx) if idx > 0 else None
        if entry.sort == "REF_NULLABLE":
            ref_id = val.as_signed_long()
            if ref_id == 0:
                return None
            tname = None
            if entry.type_var is not None:
                tval = model.evaluate(entry.type_var, model_completion=True)
                tname = self.types.registry.lookup(tval.as_long())
            return {"non_null": True, "ref_id": ref_id, "type": tname}
        return str(val)

    def translate_expr(
        self,
        node: dict[str, Any],
        name_map: dict[str, str],
    ) -> TranslationResult:
        """Translate a single M2 v1 AST expression node into a Z3 expression."""
        unknown_nodes: list[dict[str, Any]] = []
        unsupported_ops: list[dict[str, Any]] = []
        expr = self._translate(node, name_map, unknown_nodes, unsupported_ops)
        return TranslationResult(
            expr=expr,
            unknown_nodes=unknown_nodes,
            unsupported_ops=unsupported_ops,
        )

    def _translate(
        self,
        node: dict[str, Any],
        name_map: dict[str, str],
        unknown_nodes: list[dict[str, Any]],
        unsupported_ops: list[dict[str, Any]],
    ) -> z3.ExprRef:
        if not isinstance(node, dict) or "op" not in node:
            unsupported_ops.append({"op": "<malformed>", "node": node})
            return self._fresh_unknown_bool()

        op = node["op"]

        if op == "unknown":
            unknown_nodes.append(
                {
                    "reason": node.get("reason", "UNKNOWN_EXPR"),
                    "site": node.get("site", ""),
                }
            )
            return self._fresh_unknown_bool()

        if op == "null":
            return z3.BitVecVal(0, 32)

        if op == "const":
            sort = node.get("sort", "BV32")
            val = node.get("value")
            if sort == "BOOL":
                return z3.BoolVal(bool(val))
            if sort == "BV32":
                return z3.BitVecVal(int(val), 32)
            if sort == "BV64":
                return z3.BitVecVal(int(val), 64)
            if sort == "FINITE_STRING":
                if val is None:
                    return z3.IntVal(0)
                return z3.IntVal(self.strings.intern(str(val)))
            if sort == "TYPE":
                if val is None:
                    return z3.IntVal(0)
                return z3.IntVal(self.types.register(str(val)))
            if sort == "REF_NULLABLE":
                return z3.BitVecVal(0 if val is None else int(val), 32)
            unsupported_ops.append({"op": "const", "sort": sort})
            return self._fresh_unknown_bool()

        if op == "var":
            raw_name = str(node["name"])
            z3_name = name_map.get(raw_name, raw_name)
            if z3_name not in self.symbols:
                # Auto-declare only if sort hint provided; otherwise fail conservatively.
                sort_hint = node.get("sort")
                if sort_hint in ("BOOL", "BV32", "BV64", "REF_NULLABLE", "TYPE", "FINITE_STRING"):
                    self.declare_symbol(z3_name, sort_hint)
                else:
                    unsupported_ops.append({"op": "var", "reason": "UNDECLARED_VAR", "name": raw_name})
                    return self._fresh_unknown_bool()
            return self.symbols[z3_name].z3_var

        if op in ("and", "or"):
            args = [
                self._translate(a, name_map, unknown_nodes, unsupported_ops)
                for a in node.get("args", [])
            ]
            if not args:
                return z3.BoolVal(op == "and")
            return z3.And(*args) if op == "and" else z3.Or(*args)

        if op == "not":
            args = node.get("args")
            target = args[0] if isinstance(args, list) and args else node.get("arg")
            return z3.Not(self._translate(target, name_map, unknown_nodes, unsupported_ops))

        if op == "implies":
            args = node.get("args", [])
            if len(args) == 2:
                lhs = self._translate(args[0], name_map, unknown_nodes, unsupported_ops)
                rhs = self._translate(args[1], name_map, unknown_nodes, unsupported_ops)
                return z3.Implies(lhs, rhs)
            lhs = self._translate(node["left"], name_map, unknown_nodes, unsupported_ops)
            rhs = self._translate(node["right"], name_map, unknown_nodes, unsupported_ops)
            return z3.Implies(lhs, rhs)

        if op == "is_null":
            arg_node = node.get("arg")
            arg_expr = self._translate(arg_node, name_map, unknown_nodes, unsupported_ops)
            if z3.is_bv(arg_expr):
                return arg_expr == z3.BitVecVal(0, arg_expr.size())
            if z3.is_int(arg_expr):
                return arg_expr == z3.IntVal(0)
            unsupported_ops.append({"op": "is_null", "sort": str(arg_expr.sort())})
            return self._fresh_unknown_bool()

        if op == "instanceof":
            arg_node = node.get("arg")
            type_name = str(node.get("type_name", "java.lang.Object"))
            matching_ids = self.types.matching_type_ids(type_name)
            if isinstance(arg_node, dict) and arg_node.get("op") == "var":
                raw_name = str(arg_node["name"])
                z3_name = name_map.get(raw_name, raw_name)
                if z3_name in self.symbols:
                    entry = self.symbols[z3_name]
                    if entry.sort == "TYPE":
                        return z3.Or(*[entry.z3_var == z3.IntVal(tid) for tid in matching_ids])
                    if entry.sort == "REF_NULLABLE" and entry.type_var is not None:
                        return z3.And(
                            entry.z3_var != z3.BitVecVal(0, 32),
                            z3.Or(*[entry.type_var == z3.IntVal(tid) for tid in matching_ids]),
                        )
            arg_expr = self._translate(arg_node, name_map, unknown_nodes, unsupported_ops)
            if z3.is_int(arg_expr):
                return z3.Or(*[arg_expr == z3.IntVal(tid) for tid in matching_ids])
            unsupported_ops.append({"op": "instanceof", "type_name": type_name})
            return self._fresh_unknown_bool()

        if op in (
            "eq",
            "ne",
            "slt",
            "sle",
            "sgt",
            "sge",
            "bvadd",
            "bvsub",
            "bvmul",
            "bvand",
            "bvor",
            "bvxor",
        ):
            lhs = self._translate(node["left"], name_map, unknown_nodes, unsupported_ops)
            rhs = self._translate(node["right"], name_map, unknown_nodes, unsupported_ops)
            lhs, rhs = self._coerce_pair(lhs, rhs)
            if op == "eq":
                return lhs == rhs
            if op == "ne":
                return lhs != rhs
            if op == "slt":
                return lhs < rhs
            if op == "sle":
                return lhs <= rhs
            if op == "sgt":
                return lhs > rhs
            if op == "sge":
                return lhs >= rhs
            if op == "bvadd":
                return lhs + rhs
            if op == "bvsub":
                return lhs - rhs
            if op == "bvmul":
                return lhs * rhs
            if op == "bvand":
                return lhs & rhs
            if op == "bvor":
                return lhs | rhs
            if op == "bvxor":
                return lhs ^ rhs

        unsupported_ops.append({"op": op, "node": node})
        return self._fresh_unknown_bool()

    def _coerce_pair(
        self, lhs: z3.ExprRef, rhs: z3.ExprRef
    ) -> tuple[z3.ExprRef, z3.ExprRef]:
        """Align BitVec widths (sign-extending 32 -> 64) or null BitVec(0) with Int(0)."""
        if z3.is_bv(lhs) and z3.is_bv(rhs) and lhs.size() != rhs.size():
            if lhs.size() < rhs.size():
                lhs = z3.SignExt(rhs.size() - lhs.size(), lhs)
            else:
                rhs = z3.SignExt(lhs.size() - rhs.size(), rhs)
        elif z3.is_int(lhs) and z3.is_bv(rhs) and z3.is_bv_value(rhs) and rhs.as_long() == 0:
            rhs = z3.IntVal(0)
        elif z3.is_int(rhs) and z3.is_bv(lhs) and z3.is_bv_value(lhs) and lhs.as_long() == 0:
            lhs = z3.IntVal(0)
        return lhs, rhs

    def _fresh_unknown_bool(self) -> z3.BoolRef:
        self._unknown_counter += 1
        return z3.Bool(f"__unknown_placeholder_{self._unknown_counter}")
