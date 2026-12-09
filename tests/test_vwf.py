"""Pruebas de la lectura de VWF y del testbench generado, sin GHDL.

Correr desde la raíz del repositorio, sin dejar __pycache__:
    python -B -m unittest discover -s tests -v
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import vwf  # noqa: E402


def signal(name: str, direction: str = "INPUT", kind: str = "SINGLE_BIT", width: int = 1, parent: str = "") -> str:
    return (
        f'SIGNAL("{name}")\n{{\n\tVALUE_TYPE = NINE_LEVEL_BIT;\n\tSIGNAL_TYPE = {kind};\n\tWIDTH = {width};\n'
        f'\tLSB_INDEX = -1;\n\tDIRECTION = {direction};\n\tPARENT = "{parent}";\n}}\n'
    )


def transitions(name: str, body: str) -> str:
    return f'TRANSITION_LIST("{name}")\n{{\n\tNODE\n\t{{\n\t\tREPEAT = 1;\n{body}\t}}\n}}\n'


HEADER = "/* comentario con ruta C:/Dise\xf1o/x.vwf */\nHEADER\n{\n\tVERSION = 1;\n\tTIME_UNIT = ns;\n\tDATA_DURATION = 100.0;\n\tGRID_PERIOD = 10.0;\n}\n"
CLOCK = "\t\tNODE\n\t\t{\n\t\t\tREPEAT = 5;\n\t\t\tLEVEL 0 FOR 10.0;\n\t\t\tLEVEL 1 FOR 10.0;\n\t\t}\n"
BASIC = (
    HEADER + signal("clk") + signal("x") + signal("z", "OUTPUT")
    + transitions("clk", CLOCK)
    + transitions("x", "\t\tLEVEL 1 FOR 12.5;\n\t\tLEVEL 0 FOR 87.5;\n")
    + transitions("z", "\t\tLEVEL X FOR 100.0;\n")
    + 'DISPLAY_LINE\n{\n\tCHANNEL = "clk";\n\tCOMMENT\n\t{\n\t\tTIME = 5;\n\t}\n}\nTIME_BAR\n{\n\tTIME = 0;\n\tMASTER = TRUE;\n}\n;\n'
)
PORTS = [
    {"name": "clk", "direction": "in", "width": 1, "supported": True, "type": "std_logic"},
    {"name": "x", "direction": "in", "width": 1, "supported": True, "type": "std_logic"},
    {"name": "z", "direction": "out", "width": 1, "supported": True, "type": "std_logic"},
]


class Lectura(unittest.TestCase):
    def test_basico(self):
        v = vwf.parse_vwf_text(BASIC)
        self.assertEqual(v.duration_fs, 100_000_000)
        self.assertEqual(list(v.signals), ["clk", "x", "z"])
        self.assertEqual(v.signals["z"].direction, "OUTPUT")
        self.assertEqual(v.transitions["clk"].duration_fs(), 100_000_000)
        self.assertEqual(vwf.expand(v.transitions["x"]), [("1", 12_500_000), ("0", 87_500_000)])
        self.assertEqual(len(vwf.expand(v.transitions["clk"])), 10)

    def test_archivo_con_bytes_no_ascii_y_bom(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Waveform.vwf"
            path.write_bytes(b"\xef\xbb\xbf" + BASIC.replace("\n", "\r\n").encode("latin-1"))
            self.assertEqual(vwf.parse_vwf(path).duration_fs, 100_000_000)

    def test_formato_viejo_sin_data_duration_y_con_group(self):
        text = BASIC.replace("\tDATA_DURATION = 100.0;\n", "\tSIMULATION_TIME = 0.0;\n")
        text += 'GROUP("op1..0")\n{\n\tMEMBERS = "op1", "op0";\n}\n'
        v = vwf.parse_vwf_text(text)
        self.assertEqual(v.duration_fs, 100_000_000)
        self.assertEqual(v.groups["op1..0"]["MEMBERS"], ["op1", "op0"])

    def test_errores_con_causa(self):
        cases = {
            "": "HEADER",
            "esto no es un vwf": "se esperaba",
            BASIC[: len(BASIC) // 2]: "final del archivo",
            BASIC.replace("TIME_UNIT = ns", "TIME_UNIT = siglos"): "unidad de tiempo",
            BASIC.replace("LEVEL 1 FOR 12.5", "LEVEL 1 FOR doce"): "no es un tiempo",
            BASIC.replace("REPEAT = 5", "REPEAT = 0"): "REPEAT",
            BASIC + "/* sin cerrar": "comentario sin cerrar",
        }
        for text, expected in cases.items():
            with self.assertRaises(vwf.VwfError) as caught:
                vwf.parse_vwf_text(text)
            self.assertIn(expected, str(caught.exception), text[:30])

    def test_archivo_vacio(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "vacio.vwf"
            path.write_bytes(b"  \r\n")
            with self.assertRaises(vwf.VwfError):
                vwf.parse_vwf(path)

    def test_repeticiones_enormes_no_cuelgan(self):
        text = BASIC.replace("REPEAT = 5", "REPEAT = 999999999")
        v = vwf.parse_vwf_text(text)
        with self.assertRaises(vwf.VwfError):
            vwf.expand(v.transitions["clk"])


class Generador(unittest.TestCase):
    def test_basico(self):
        text, warnings = vwf.generate_testbench("moore", "moore_tb_vwf", PORTS, vwf.parse_vwf_text(BASIC))
        self.assertEqual(warnings, [])
        self.assertIn("entity moore_tb_vwf is", text)
        self.assertIn("signal clk : std_logic := '0';", text)
        self.assertIn("signal x : std_logic := '1';", text)
        self.assertIn("signal z : std_logic;", text)
        self.assertIn("for repeticion1 in 1 to 5 loop", text)
        self.assertIn("wait for 12500 ps;", text)
        self.assertIn("wait for 87500 ps;", text)
        self.assertNotIn("z <=", text)
        text.encode("ascii")

    def test_bus_por_bits_y_niveles(self):
        source = (
            HEADER + signal("d", kind="BUS", width=2) + signal("d[1]", parent="d") + signal("d[0]", parent="d")
            + transitions("d[1]", "\t\tLEVEL Z FOR 50.0;\n\t\tLEVEL 1 FOR 50.0;\n")
            + transitions("d[0]", "\t\tLEVEL X FOR 100.0;\n")
        )
        ports = [{"name": "d", "direction": "in", "width": 2, "supported": True, "type": "std_logic_vector(1 downto 0)"}]
        text, warnings = vwf.generate_testbench("top", "top_tb_vwf", ports, vwf.parse_vwf_text(source))
        self.assertEqual(warnings, [])
        self.assertIn('signal d : std_logic_vector(1 downto 0) := "ZX";', text)
        self.assertIn("d(1) <= 'Z';", text)
        self.assertIn("d(0) <= 'X';", text)

    def test_avisos(self):
        ports = PORTS + [{"name": "reset", "direction": "in", "width": 1, "supported": True, "type": "std_logic"}]
        source = BASIC + signal("vieja") + transitions("vieja", "\t\tLEVEL 0 FOR 100.0;\n")
        text, warnings = vwf.generate_testbench("moore", "moore_tb_vwf", ports, vwf.parse_vwf_text(source))
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("reset" in warning for warning in warnings))
        self.assertTrue(any("vieja" in warning for warning in warnings))
        self.assertIn("signal reset : std_logic := 'U';", text)

    def test_mayusculas_gana_la_entrada(self):
        source = (
            HEADER + signal("A") + signal("a", "OUTPUT")
            + transitions("A", "\t\tLEVEL 1 FOR 100.0;\n") + transitions("a", "\t\tLEVEL X FOR 100.0;\n")
        )
        ports = [{"name": "a", "direction": "in", "width": 1, "supported": True, "type": "std_logic"}]
        text, warnings = vwf.generate_testbench("top", "top_tb_vwf", ports, vwf.parse_vwf_text(source))
        self.assertIn("a <= '1';", text)
        self.assertEqual(warnings, [])

    def test_errores(self):
        other = [{"name": "nada", "direction": "in", "width": 1, "supported": True, "type": "std_logic"}]
        with self.assertRaises(vwf.VwfError) as caught:
            vwf.generate_testbench("top", "top_tb_vwf", other, vwf.parse_vwf_text(BASIC))
        self.assertIn("otro diseño", str(caught.exception))
        strange = BASIC.replace("LEVEL 1 FOR 12.5", "LEVEL Q FOR 12.5")
        with self.assertRaises(vwf.VwfError) as caught:
            vwf.generate_testbench("moore", "moore_tb_vwf", PORTS, vwf.parse_vwf_text(strange))
        self.assertIn("«Q»", str(caught.exception))


# Forma de los archivos de Quartus II 9.0 (la versión que usa la cátedra): encabezado
# con más campos, bits sueltos reunidos en un GROUP con otro nombre, bus con cuenta
# como repeticiones anidadas, tramos con decimales y niveles X y Z.
HEADER_9 = (
    "/*\nCopyright (C) 1991-2009\n*/\n\nHEADER\n{\n\tVERSION = 1;\n\tTIME_UNIT = ns;\n\tDATA_OFFSET = 0.0;\n"
    "\tDATA_DURATION = 40.0;\n\tSIMULATION_TIME = 0.0;\n\tGRID_PHASE = 0.0;\n\tGRID_PERIOD = 10.0;\n\tGRID_DUTY_CYCLE = 50;\n}\n"
)
COUNT_1 = "\t\tNODE\n\t\t{\n\t\t\tREPEAT = 1;\n\t\t\tLEVEL 0 FOR 20.0;\n\t\t\tLEVEL 1 FOR 20.0;\n\t\t}\n"
COUNT_0 = "\t\tNODE\n\t\t{\n\t\t\tREPEAT = 2;\n\t\t\tLEVEL 0 FOR 10.0;\n\t\t\tLEVEL 1 FOR 10.0;\n\t\t}\n"
QUARTUS_9 = (
    HEADER_9
    + signal("a[0]") + signal("a[1]")
    + signal("b", kind="BUS", width=2).replace("LSB_INDEX = -1", "LSB_INDEX = 0")
    + signal("b[1]", parent="b") + signal("b[0]", parent="b") + signal("hab")
    + 'GROUP("datos")\n{\n\tMEMBERS = "a[0]", "a[1]";\n}\n'
    + transitions("a[0]", "\t\tLEVEL 0 FOR 2.75;\n\t\tLEVEL 1 FOR 37.25;\n")
    + transitions("a[1]", "\t\tLEVEL 1 FOR 8.493;\n\t\tLEVEL 0 FOR 31.507;\n")
    + transitions("b[1]", COUNT_1) + transitions("b[0]", COUNT_0)
    + transitions("hab", "\t\tLEVEL 0 FOR 6.759;\n\t\tLEVEL X FOR 10.0;\n\t\tLEVEL Z FOR 23.241;\n")
    + 'DISPLAY_LINE\n{\n\tCHANNEL = "datos";\n\tEXPAND_STATUS = COLLAPSED;\n\tRADIX = Hexadecimal;\n\tTREE_INDEX = 0;\n'
    + '\tTREE_LEVEL = 0;\n\tCHILDREN = 1, 2;\n}\nTIME_BAR\n{\n\tTIME = 22675;\n\tMASTER = TRUE;\n}\n;\n'
)
PORTS_9 = [
    {"name": "a", "direction": "in", "width": 2, "supported": True, "type": "std_logic_vector(1 downto 0)"},
    {"name": "b", "direction": "in", "width": 2, "supported": True, "type": "std_logic_vector(1 downto 0)"},
    {"name": "hab", "direction": "in", "width": 1, "supported": True, "type": "std_logic"},
    {"name": "s", "direction": "out", "width": 3, "supported": True, "type": "std_logic_vector(2 downto 0)"},
]


class QuartusII9(unittest.TestCase):
    def test_lectura(self):
        v = vwf.parse_vwf_text(QUARTUS_9.replace("\n", "\r\n"))
        self.assertEqual(v.duration_fs, 40_000_000)
        self.assertIn("datos", v.groups)
        self.assertEqual(v.signals["b"].signal_type, "BUS")
        self.assertNotIn("b", v.transitions)
        self.assertEqual(vwf.expand(v.transitions["a[1]"]), [("1", 8_493_000), ("0", 31_507_000)])
        self.assertEqual(len(vwf.expand(v.transitions["b[0]"])), 4)
        for node in v.transitions.values():
            self.assertEqual(node.duration_fs(), v.duration_fs)

    def test_bits_sueltos_en_grupo_arman_el_bus(self):
        text, warnings = vwf.generate_testbench("sumador", "sumador_tb_vwf", PORTS_9, vwf.parse_vwf_text(QUARTUS_9))
        self.assertEqual(warnings, [])
        self.assertIn('signal a : std_logic_vector(1 downto 0) := "10";', text)
        self.assertIn("a(0) <= '1';", text)
        self.assertIn("wait for 2750 ps;", text)
        self.assertIn("a(1) <= '0';", text)
        self.assertIn("wait for 8493 ps;", text)
        self.assertNotIn("datos", text.split("\n", 1)[1])

    def test_cuenta_y_niveles_x_z(self):
        text, _ = vwf.generate_testbench("sumador", "sumador_tb_vwf", PORTS_9, vwf.parse_vwf_text(QUARTUS_9))
        self.assertIn("for repeticion1 in 1 to 2 loop", text)
        self.assertEqual(text.count(" loop\n"), 1)
        self.assertIn("signal hab : std_logic := '0';", text)
        self.assertIn("hab <= 'X';", text)
        self.assertIn("hab <= 'Z';", text)
        self.assertIn("wait for 6759 ps;", text)
        self.assertIn("wait for 23241 ps;", text)
        self.assertNotIn("s <=", text)
        self.assertNotIn("s(", text)
        text.encode("ascii")


if __name__ == "__main__":
    unittest.main()
