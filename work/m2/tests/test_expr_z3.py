"""Unit tests for M2 v1 Expression AST -> Z3 translator."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import z3

_M2_DIR = Path(__file__).resolve().parents[1]
if str(_M2_DIR) not in sys.path:
    sys.path.insert(0, str(_M2_DIR))

from solver.expr_z3 import Z3ContextEnv


class TestExprZ3(unittest.TestCase):
    def test_bv32_signed_overflow_semantics(self) -> None:
        env = Z3ContextEnv()
        env.declare_symbol("x", "BV32", role="INPUT")
        # In Java 32-bit signed int: Integer.MAX_VALUE + 1 == Integer.MIN_VALUE (< 0)
        ast = {
            "op": "and",
            "args": [
                {"op": "eq", "left": {"op": "var", "name": "x"}, "right": {"op": "const", "sort": "BV32", "value": 2147483647}},
                {
                    "op": "slt",
                    "left": {
                        "op": "bvadd",
                        "left": {"op": "var", "name": "x"},
                        "right": {"op": "const", "sort": "BV32", "value": 1},
                    },
                    "right": {"op": "const", "sort": "BV32", "value": 0},
                },
            ],
        }
        tr = env.translate_expr(ast, {"x": "x"})
        self.assertFalse(tr.has_unknown)
        s = z3.Solver()
        s.add(tr.expr)
        self.assertEqual(s.check(), z3.sat)

    def test_bv64_bitwise_and_arithmetic(self) -> None:
        env = Z3ContextEnv()
        env.declare_symbol("a", "BV64", role="INPUT")
        ast = {
            "op": "eq",
            "left": {
                "op": "bvand",
                "left": {
                    "op": "bvsub",
                    "left": {"op": "var", "name": "a"},
                    "right": {"op": "const", "sort": "BV64", "value": 1},
                },
                "right": {"op": "const", "sort": "BV64", "value": 255},
            },
            "right": {"op": "const", "sort": "BV64", "value": 9},
        }
        tr = env.translate_expr(ast, {"a": "a"})
        s = z3.Solver()
        s.add(tr.expr)
        self.assertEqual(s.check(), z3.sat)
        val = env.decode_model_value(s.model(), env.get_symbol("a"))
        self.assertEqual((val - 1) & 255, 9)

    def test_exception_subtype_instanceof(self) -> None:
        env = Z3ContextEnv()
        ex_entry = env.declare_symbol("ex", "REF_NULLABLE", role="FAULT_OUTCOME")
        ste_id = env.types.register("java.net.SocketTimeoutException")

        s = z3.Solver()
        s.add(ex_entry.z3_var != z3.BitVecVal(0, 32))
        s.add(ex_entry.type_var == z3.IntVal(ste_id))

        tr_interrupted = env.translate_expr(
            {"op": "instanceof", "arg": {"op": "var", "name": "ex"}, "type_name": "java.io.InterruptedIOException"},
            {"ex": "ex"},
        )
        tr_eof = env.translate_expr(
            {"op": "instanceof", "arg": {"op": "var", "name": "ex"}, "type_name": "java.io.EOFException"},
            {"ex": "ex"},
        )
        s.push()
        s.add(tr_interrupted.expr)
        self.assertEqual(s.check(), z3.sat)
        s.pop()

        s.push()
        s.add(tr_eof.expr)
        self.assertEqual(s.check(), z3.unsat)
        s.pop()

    def test_is_null_and_logical_ops(self) -> None:
        env = Z3ContextEnv()
        env.declare_symbol("ref", "REF_NULLABLE")
        env.declare_symbol("flag", "BOOL")
        ast = {
            "op": "implies",
            "args": [
                {"op": "var", "name": "flag"},
                {"op": "not", "args": [{"op": "is_null", "arg": {"op": "var", "name": "ref"}}]},
            ],
        }
        tr = env.translate_expr(ast, {"ref": "ref", "flag": "flag"})
        s = z3.Solver()
        s.add(tr.expr)
        s.add(env.get_symbol("flag").z3_var == z3.BoolVal(True))
        s.add(env.get_symbol("ref").z3_var == z3.BitVecVal(0, 32))
        self.assertEqual(s.check(), z3.unsat)

    def test_unknown_node_flagged_conservatively(self) -> None:
        env = Z3ContextEnv()
        ast = {"op": "unknown", "reason": "REFLECTION", "site": "Foo#bar"}
        tr = env.translate_expr(ast, {})
        self.assertTrue(tr.has_unknown)
        self.assertEqual(len(tr.unknown_nodes), 1)
        self.assertEqual(tr.unknown_nodes[0]["reason"], "REFLECTION")


if __name__ == "__main__":
    unittest.main()
