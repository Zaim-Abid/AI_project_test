"""Unit tests for the pure-Python Verilog parser, elaborator, and simulator."""

import unittest

from backend.verilog_engine import elaborate_project, simulate_project
from backend.workspace_manager import STARTER_TEMPLATES


class TestVerilogEngine(unittest.TestCase):
    def test_counter_simulation_and_elaboration(self):
        files = STARTER_TEMPLATES["counter_4bit"]
        sim = simulate_project(files, top_module="counter_tb", max_time=500)
        self.assertTrue(sim["success"])
        self.assertGreater(sim["end_time"], 0)
        self.assertTrue(any("Final count" in line for line in sim["logs"]))
        count_sig = next(s for s in sim["signals"] if s["path"].endswith("uut.count"))
        values = [c[1] for c in count_sig["changes"]]
        self.assertIn(0, values)
        self.assertIn(15, values)

        elab = elaborate_project(files, top_module="counter")
        self.assertTrue(elab["success"])
        self.assertEqual(elab["module"], "counter")
        self.assertGreaterEqual(elab["stats"]["flip_flops"], 1)
        self.assertEqual(elab["stats"]["inputs"], 3)
        self.assertEqual(elab["stats"]["outputs"], 2)

    def test_alu_combinational_simulation(self):
        files = STARTER_TEMPLATES["alu_4bit"]
        sim = simulate_project(files, top_module="alu_tb", max_time=200)
        self.assertTrue(sim["success"])
        logs = "\n".join(sim["logs"])
        self.assertIn("ADD: 6 + 3 = 9", logs)
        self.assertIn("SUB: 6 - 3 = 3", logs)
        self.assertIn("ZERO TEST: 5 - 5 = 0 (zero=1)", logs)

        elab = elaborate_project(files, top_module="alu")
        self.assertTrue(elab["success"])
        self.assertGreaterEqual(elab["stats"]["comb_blocks"], 2)
        self.assertEqual(elab["stats"]["flip_flops"], 0)

    def test_syntax_error_reported_cleanly(self):
        bad_files = {"bad.v": "module broken(input a; endmodule"}
        sim = simulate_project(bad_files)
        self.assertFalse(sim["success"])
        self.assertGreater(len(sim["errors"]), 0)


if __name__ == "__main__":
    unittest.main()
