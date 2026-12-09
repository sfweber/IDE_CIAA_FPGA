"""Pruebas de la lógica de entradas dibujadas que no necesitan GHDL.

Correr desde la raíz del repositorio, sin dejar __pycache__:
    python -B -m unittest discover -s tests -v
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import ciaa_fpga as ide  # noqa: E402

PORTS = [
    {"name": "clk", "direction": "in", "width": 1, "supported": True, "type": "std_logic"},
    {"name": "reset", "direction": "in", "width": 1, "supported": True, "type": "std_logic"},
    {"name": "dato", "direction": "in", "width": 4, "supported": True, "type": "std_logic_vector(3 downto 0)"},
    {"name": "z", "direction": "out", "width": 1, "supported": True, "type": "std_logic"},
]


def stimulus_file(folder: str, text: str) -> Path:
    path = Path(folder) / "top.estimulos.json"
    path.write_text(text, encoding="utf-8")
    return path


class Tiempos(unittest.TestCase):
    def test_un_decimal_es_exacto(self):
        for unit in ("ps", "ns", "us", "ms"):
            for tenths in range(1, 2000):
                self.assertEqual(
                    ide.time_to_fs(f"{tenths / 10:.1f}{unit}"), tenths * ide.TIME_UNITS_FS[unit] // 10,
                    f"{tenths / 10:.1f}{unit}",
                )

    def test_casos(self):
        self.assertEqual(ide.time_to_fs("4.1ns"), 4_100_000)
        self.assertEqual(ide.time_to_fs("12.5 ns"), 12_500_000)
        self.assertIsNone(ide.time_to_fs("20"))
        self.assertIsNone(ide.time_to_fs("20 nanos"))

    def test_ida_y_vuelta(self):
        for fs in (1, 500, 12_500_000, 20_000_000, 10**12):
            self.assertEqual(ide.time_to_fs(ide.fs_to_time(fs)), fs)


class Estimulos(unittest.TestCase):
    def load(self, text: str):
        with tempfile.TemporaryDirectory() as folder:
            return ide.load_stimulus(stimulus_file(folder, text), PORTS)

    def test_normaliza(self):
        stimulus, warnings = self.load(
            '{"clock": "clk", "period": "20ns", "cycles": 4, "inputs": {"reset": "10", "dato": [3, "1111"]}}'
        )
        self.assertEqual(stimulus["period_fs"], 20_000_000)
        self.assertEqual(stimulus["inputs"]["reset"], ["1", "0", "0", "0"])
        self.assertEqual(stimulus["inputs"]["dato"], ["0011", "1111", "1111", "1111"])
        self.assertEqual(warnings, [])

    def test_entrada_sin_dibujar_vale_cero(self):
        stimulus, warnings = self.load('{"clock": "clk", "period": "20ns", "cycles": 2, "inputs": {}}')
        self.assertEqual(stimulus["inputs"]["reset"], ["0", "0"])
        self.assertEqual(len(warnings), 2)

    def test_entrada_que_ya_no_existe_se_ignora(self):
        _, warnings = self.load(
            '{"clock": null, "period": "10ns", "cycles": 1, "inputs": {"vieja": "1", "clk": "0", "reset": "0", "dato": [0]}}'
        )
        self.assertTrue(any("vieja" in warning for warning in warnings))

    def test_errores(self):
        cases = (
            '{"clock": "no_esta", "period": "20ns", "cycles": 2, "inputs": {}}',
            '{"clock": "clk", "period": "veinte", "cycles": 2, "inputs": {}}',
            '{"clock": "clk", "period": "20ns", "cycles": 0, "inputs": {}}',
            '{"clock": "clk", "period": "25fs", "cycles": 2, "inputs": {}}',
            '{"clock": "clk", "period": "20ns", "cycles": 2, "inputs": {"dato": [16]}}',
            '{"clock": "clk", "period": "20ns", "cycles": 2, "inputs": {"reset": ["0011"]}}',
            "esto no es JSON",
        )
        for text in cases:
            with self.assertRaises(ide.IdeError, msg=text):
                self.load(text)


class Testbench(unittest.TestCase):
    STIMULUS = {
        "clock": "clk", "period_fs": 20_000_000, "cycles": 3,
        "inputs": {"reset": ["1", "0", "0"], "dato": ["0000", "0000", "1010"]},
    }

    def test_texto(self):
        text = ide.generate_testbench("top", "top_tb_dibujado", PORTS, self.STIMULUS)
        self.assertIn("entity top_tb_dibujado is", text)
        self.assertIn("for ciclo in 1 to 3 loop", text)
        self.assertIn("wait for 10 ns;", text)
        self.assertIn('dato <= "1010";', text)
        self.assertEqual(text.count("reset <= "), 2)
        text.encode("ascii")

    def test_nombre_ocupado(self):
        ports = PORTS + [{"name": "dut", "direction": "in", "width": 1, "supported": True, "type": "std_logic"}]
        with self.assertRaises(ide.IdeError):
            ide.generate_testbench("top", "top_tb_dibujado", ports, self.STIMULUS)

    def test_firma_y_respaldo(self):
        text = ide.generate_testbench("top", "top_tb_dibujado", PORTS, self.STIMULUS)
        with tempfile.TemporaryDirectory() as folder:
            source = stimulus_file(folder, "{}")
            target = Path(folder) / "top_tb_dibujado.vhd"
            target.write_text(ide.sign_testbench(text, source, 60_000_000), encoding="ascii", newline="\n")
            self.assertFalse(ide.testbench_edited(target))
            target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
            self.assertFalse(ide.testbench_edited(target), "los finales de línea de Windows no cuentan como edición")
            target.write_text(target.read_text(encoding="ascii") + "-- tocado\n", encoding="ascii")
            self.assertTrue(ide.testbench_edited(target))
            first = ide.backup_path(target)
            self.assertEqual(first.name, "top_tb_dibujado.vhd.bak")
            first.write_text("x", encoding="ascii")
            self.assertEqual(ide.backup_path(target).name, "top_tb_dibujado.vhd.bak2")


if __name__ == "__main__":
    unittest.main()
