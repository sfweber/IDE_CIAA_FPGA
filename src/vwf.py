"""Lectura de archivos VWF (Vector Waveform File) de Quartus.

Un VWF es texto: un HEADER con la unidad de tiempo y la duración, un bloque
SIGNAL por señal y un TRANSITION_LIST por señal, que es un árbol de nodos
(NODE) con una cantidad de repeticiones y tramos "LEVEL valor FOR tiempo".

El resultado de leerlo conserva ese árbol, con los tiempos en femtosegundos
enteros: es el mismo modelo que necesita un editor de señales con cambios en
cualquier instante.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path


TIME_UNITS_FS = {"fs": 1, "ps": 10**3, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15}
MAX_NESTING = 64


class VwfError(ValueError):
    """El archivo no es un VWF que se pueda leer; el mensaje dice por qué."""


@dataclass
class Level:
    """Tramo de valor constante."""
    value: str
    duration_fs: int


@dataclass
class Node:
    """Secuencia de tramos y nodos que se repite `repeat` veces."""
    repeat: int = 1
    items: list = field(default_factory=list)

    def duration_fs(self) -> int:
        return self.repeat * sum(
            item.duration_fs() if isinstance(item, Node) else item.duration_fs for item in self.items
        )


@dataclass
class Signal:
    name: str
    direction: str = ""
    width: int = 1
    signal_type: str = ""
    value_type: str = ""
    parent: str = ""
    properties: dict = field(default_factory=dict)


@dataclass
class Vwf:
    time_unit_fs: int
    duration_fs: int
    header: dict
    signals: dict            # nombre -> Signal, en el orden del archivo
    transitions: dict        # nombre -> Node raíz (repeat = 1)
    groups: dict             # nombre -> propiedades del bloque GROUP


TOKEN = re.compile(r'''
    (?P<space>\s+)
  | (?P<comment>/\*.*?\*/)
  | (?P<string>"(?:[^"\\]|\\.)*")
  | (?P<punct>[{}();=,])
  | (?P<word>[^\s{}();=,"]+)
''', re.S | re.X)


def tokenize(text: str) -> list[tuple[str, str, int]]:
    """Lista de (clase, texto, número de línea), sin espacios ni comentarios."""
    tokens: list[tuple[str, str, int]] = []
    position, line = 0, 1
    while position < len(text):
        if text.startswith("/*", position) and text.find("*/", position + 2) < 0:
            raise VwfError(f"línea {line}: comentario sin cerrar.")
        match = TOKEN.match(text, position)
        if not match:
            raise VwfError(f"línea {line}: comilla sin cerrar.")
        kind = match.lastgroup
        if kind not in ("space", "comment"):
            value = match.group()
            if kind == "string":
                value = value[1:-1]
            tokens.append((kind, value, line))
        line += match.group().count("\n")
        position = match.end()
    return tokens


class Reader:
    def __init__(self, tokens: list[tuple[str, str, int]]):
        self.tokens = tokens
        self.index = 0

    def peek(self) -> tuple[str, str, int]:
        if self.index < len(self.tokens):
            return self.tokens[self.index]
        last_line = self.tokens[-1][2] if self.tokens else 1
        return ("end", "", last_line)

    def take(self) -> tuple[str, str, int]:
        token = self.peek()
        self.index += 1
        return token

    def expect(self, text: str) -> None:
        kind, value, line = self.take()
        if kind != "punct" or value != text:
            found = "el final del archivo" if kind == "end" else f"«{value}»"
            raise VwfError(f"línea {line}: se esperaba «{text}» y está {found}.")

    def at(self, text: str) -> bool:
        kind, value, _ = self.peek()
        return kind == "punct" and value == text


def to_fs(text: str, unit_fs: int, line: int) -> int:
    try:
        amount = Decimal(text) * unit_fs
    except InvalidOperation:
        raise VwfError(f"línea {line}: «{text}» no es un tiempo.") from None
    if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        raise VwfError(f"línea {line}: el tiempo «{text}» no se puede expresar en femtosegundos enteros.")
    return int(amount)


def read_properties(reader: Reader) -> dict:
    """Cuerpo de un bloque de propiedades: CLAVE = valor[, valor...]; hasta la llave de cierre."""
    reader.expect("{")
    properties: dict = {}
    while not reader.at("}"):
        kind, key, line = reader.take()
        if kind != "word":
            found = "el final del archivo" if kind == "end" else f"«{key}»"
            raise VwfError(f"línea {line}: se esperaba un nombre de propiedad y está {found}.")
        if reader.at("{"):
            # Bloque anidado, como COMMENT dentro de DISPLAY_LINE.
            properties[key.upper()] = read_properties(reader)
            continue
        reader.expect("=")
        values = []
        while True:
            kind, value, line = reader.take()
            if kind not in ("word", "string"):
                raise VwfError(f"línea {line}: falta el valor de {key}.")
            values.append(value)
            if not reader.at(","):
                break
            reader.take()
            if reader.at(";"):  # coma final, antes del punto y coma
                break
        reader.expect(";")
        properties[key.upper()] = values[0] if len(values) == 1 else values
    reader.expect("}")
    return properties


def read_node(reader: Reader, unit_fs: int, depth: int) -> Node:
    """Cuerpo de un NODE (o de un TRANSITION_LIST, que es un nodo sin REPEAT)."""
    if depth > MAX_NESTING:
        raise VwfError(f"línea {reader.peek()[2]}: demasiados NODE anidados.")
    reader.expect("{")
    node = Node()
    while not reader.at("}"):
        kind, word, line = reader.take()
        keyword = word.upper() if kind == "word" else ""
        if keyword == "NODE":
            node.items.append(read_node(reader, unit_fs, depth + 1))
        elif keyword == "REPEAT":
            reader.expect("=")
            _, count, line = reader.take()
            if not count.isdigit() or int(count) < 1:
                raise VwfError(f"línea {line}: REPEAT debe ser un entero mayor que cero y es «{count}».")
            node.repeat = int(count)
            reader.expect(";")
        elif keyword == "LEVEL":
            _, value, line = reader.take()
            _, connector, _ = reader.take()
            _, duration, _ = reader.take()
            if connector.upper() != "FOR":
                raise VwfError(f"línea {line}: se esperaba «LEVEL valor FOR tiempo».")
            node.items.append(Level(value, to_fs(duration, unit_fs, line)))
            reader.expect(";")
        else:
            found = "el final del archivo" if kind == "end" else f"«{word}»"
            raise VwfError(f"línea {line}: dentro de TRANSITION_LIST se esperaba NODE, REPEAT o LEVEL y está {found}.")
    reader.expect("}")
    return node


def read_name(reader: Reader, section: str) -> str:
    reader.expect("(")
    kind, name, line = reader.take()
    if kind != "string":
        raise VwfError(f"línea {line}: falta el nombre entre comillas de {section}.")
    reader.expect(")")
    return name


def parse_vwf_text(text: str) -> Vwf:
    try:
        return read_sections(text)
    except VwfError as error:
        if re.search(r"(?m)^\s*HEADER\b", text):
            raise
        raise VwfError(f"No parece un archivo VWF de Quartus ({str(error).rstrip('.')}).") from None


def read_sections(text: str) -> Vwf:
    reader = Reader(tokenize(text))
    header: dict | None = None
    signals: dict = {}
    transitions: dict = {}
    groups: dict = {}
    unit_fs = 0
    while True:
        kind, word, line = reader.take()
        if kind == "end":
            break
        if kind == "punct" and word == ";":
            continue
        if kind != "word":
            raise VwfError(f"línea {line}: se esperaba el nombre de una sección y está «{word}».")
        section = word.upper()
        if section == "HEADER":
            header = read_properties(reader)
            unit = str(header.get("TIME_UNIT", "")).lower()
            if unit not in TIME_UNITS_FS:
                raise VwfError(f"HEADER: unidad de tiempo desconocida «{header.get('TIME_UNIT', '')}».")
            unit_fs = TIME_UNITS_FS[unit]
        elif section == "SIGNAL":
            name = read_name(reader, section)
            properties = read_properties(reader)
            width = str(properties.get("WIDTH", "1"))
            if not width.isdigit() or int(width) < 1:
                raise VwfError(f"SIGNAL(\"{name}\"): WIDTH no es un entero mayor que cero.")
            signals[name] = Signal(
                name=name, direction=str(properties.get("DIRECTION", "")).upper(), width=int(width),
                signal_type=str(properties.get("SIGNAL_TYPE", "")).upper(),
                value_type=str(properties.get("VALUE_TYPE", "")).upper(),
                parent=str(properties.get("PARENT", "")), properties=properties,
            )
        elif section == "GROUP":
            name = read_name(reader, section)
            groups[name] = read_properties(reader)
        elif section == "TRANSITION_LIST":
            name = read_name(reader, section)
            if header is None:
                raise VwfError(f"línea {line}: TRANSITION_LIST aparece antes que HEADER.")
            transitions[name] = read_node(reader, unit_fs, 1)
        else:
            # DISPLAY_LINE, TIME_BAR y cualquier otra sección de presentación.
            if reader.at("("):
                read_name(reader, section)
            read_properties(reader)
    if header is None:
        raise VwfError("No es un archivo VWF: falta la sección HEADER.")
    if "DATA_DURATION" in header:
        duration_fs = to_fs(str(header["DATA_DURATION"]), unit_fs, 0)
    else:
        # Los VWF de versiones viejas de Quartus no traen DATA_DURATION: la
        # duración es la de la señal más larga.
        duration_fs = max((node.duration_fs() for node in transitions.values()), default=0)
    if duration_fs <= 0:
        raise VwfError("El archivo no tiene duración: falta DATA_DURATION y no hay señales con tramos.")
    return Vwf(unit_fs, duration_fs, header, signals, transitions, groups)


def parse_vwf(path: Path) -> Vwf:
    """Lee un archivo VWF. Lanza VwfError con la causa si no se puede."""
    try:
        data = Path(path).read_bytes()
    except OSError as error:
        raise VwfError(f"No se pudo leer {path}: {error}") from error
    if not data.strip():
        raise VwfError("El archivo está vacío.")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    # Los comentarios traen rutas de Windows en la página de códigos del
    # sistema; latin-1 acepta cualquier byte y no altera el resto, que es ASCII.
    return parse_vwf_text(data.decode("latin-1"))


def expand(node: Node, limit: int = 1_000_000) -> list[tuple[str, int]]:
    """Tramos (valor, duración en fs) con las repeticiones desplegadas y los iguales unidos."""
    segments: list[tuple[str, int]] = []
    steps = 0

    def walk(current: Node) -> None:
        nonlocal steps
        for _ in range(current.repeat):
            steps += 1
            if steps > limit:
                raise VwfError("El archivo tiene demasiadas repeticiones para desplegarlas.")
            for item in current.items:
                if isinstance(item, Node):
                    walk(item)
                elif item.duration_fs:
                    if segments and segments[-1][0] == item.value:
                        segments[-1] = (item.value, segments[-1][1] + item.duration_fs)
                    else:
                        segments.append((item.value, item.duration_fs))
                    if len(segments) > limit:
                        raise VwfError("El archivo tiene demasiados cambios para desplegarlos.")

    walk(node)
    return segments


# ---------------------------------------------------------------------------
# Del VWF al testbench VHDL: un proceso por entrada, con los mismos tramos y
# las mismas repeticiones que el archivo.

STD_LOGIC_LEVELS = "UX01ZWLH-"
MAX_LISTED = 8


def format_time(fs: int) -> str:
    """Tiempo VHDL en la unidad más grande que lo expresa sin decimales: 12500000 -> '12500 ps'."""
    for unit in ("ms", "us", "ns", "ps"):
        if fs and fs % TIME_UNITS_FS[unit] == 0:
            return f"{fs // TIME_UNITS_FS[unit]} {unit}"
    return f"{fs} fs"


def listed(names: list[str]) -> str:
    extra = len(names) - MAX_LISTED
    return ", ".join(names[:MAX_LISTED]) + (f" y {extra} más" if extra > 0 else "")


def first_level(node: Node) -> str | None:
    for item in node.items:
        if isinstance(item, Node):
            value = first_level(item)
            if value is not None:
                return value
        elif item.duration_fs:
            return item.value
    return None


def literal(value: str, signal: str, bit_only: bool) -> str:
    level = value.upper()
    allowed = "01" if bit_only else STD_LOGIC_LEVELS
    if len(level) != 1 or level not in allowed:
        raise VwfError(
            f"La señal {signal} tiene el nivel «{value}», que no se puede pasar a VHDL"
            + (" en un puerto de tipo bit." if bit_only else ".")
        )
    return f"'{level}'"


def port_bits(port: dict) -> list[tuple[str, str]]:
    """Bits de un puerto como (nombre en el VWF, destino VHDL): ("a[3]", "a(3)") o ("clk", "clk")."""
    name = port["name"]
    vector = re.fullmatch(r"\w+\((\d+) (?:downto|to) (\d+)\)", port["type"])
    if not vector:
        return [(name, name)]
    left, right = int(vector.group(1)), int(vector.group(2))
    step = -1 if left > right else 1
    return [(f"{name}[{index}]", f"{name}({index})") for index in range(left, right + step, step)]


def process_lines(node: Node, target: str, signal: str, bit_only: bool, used: set[str]) -> list[str]:
    """Sentencias de un proceso que reproduce el árbol de tramos de una señal."""
    lines: list[str] = []

    def walk(current: Node, depth: int) -> None:
        indent = "    " + "  " * depth
        for item in current.items:
            if isinstance(item, Node):
                if item.repeat > 1:
                    variable = f"repeticion{depth + 1}"
                    while variable in used:
                        variable += "x"
                    lines.append(f"{indent}for {variable} in 1 to {item.repeat} loop")
                    walk(item, depth + 1)
                    lines.append(f"{indent}end loop;")
                else:
                    walk(item, depth)
            elif item.duration_fs:
                lines.append(f"{indent}{target} <= {literal(item.value, signal, bit_only)};")
                lines.append(f"{indent}wait for {format_time(item.duration_fs)};")

    walk(node, 0)
    return lines


def generate_testbench(top: str, tb_top: str, ports: list[dict], vwf: Vwf) -> tuple[str, list[str]]:
    """Testbench VHDL que aplica a las entradas del diseño lo que el VWF les aplica.

    `ports` es la lista de puertos del diseño (nombre, direction, width, type).
    Devuelve el texto y los avisos. Las salidas del VWF no se usan.
    """
    names = {port["name"].lower() for port in ports}
    if tb_top.lower() in names:
        raise VwfError(f"El testbench generado se llama {tb_top}, que el diseño ya usa como nombre de puerto.")
    # VHDL no distingue mayúsculas; un VWF de un diseño Verilog puede traer "A"
    # (entrada) y "a" (salida). Si dos nombres coinciden, gana la entrada con tramos.
    by_name: dict = {}
    for name, signal in vwf.signals.items():
        usable = signal.direction == "INPUT" and name in vwf.transitions
        if name.lower() not in by_name or usable:
            by_name[name.lower()] = signal
    warnings: list[str] = []
    used: set[str] = set()
    declarations: list[str] = []
    processes: list[str] = []
    for port in ports:
        name = port["name"]
        if port["direction"] != "in":
            declarations.append(f"  signal {name} : {port['type']};")
            continue
        bit_only = port["type"].startswith("bit")
        bits = port_bits(port)
        initial: list[str] = []
        missing: list[str] = []
        for vwf_name, target in bits:
            signal = by_name.get(vwf_name.lower())
            node = vwf.transitions.get(signal.name) if signal else None
            if signal is None or node is None or signal.direction != "INPUT":
                missing.append(vwf_name)
                initial.append("0" if bit_only else "U")
                continue
            used.add(signal.name)
            body = process_lines(node, target, signal.name, bit_only, names)
            start = first_level(node)
            initial.append(literal(start, signal.name, bit_only)[1] if start is not None else ("0" if bit_only else "U"))
            processes += [f"  -- {signal.name}", "  process", "  begin", *body, "    wait;", "  end process;", ""]
        if missing:
            what = "la entrada" if len(bits) == 1 else "los bits"
            value = "0" if bit_only else "'U' (sin valor)"
            warnings.append(f"el VWF no trae {what} {listed(missing)} como entrada; queda en {value} toda la simulación.")
        value = f"'{initial[0]}'" if len(bits) == 1 else '"' + "".join(initial) + '"'
        declarations.append(f"  signal {name} : {port['type']} := {value};")
    unused = [
        signal.name for signal in vwf.signals.values()
        if signal.direction == "INPUT" and signal.name not in used and signal.name in vwf.transitions
    ]
    if unused:
        warnings.append(f"el VWF trae entradas que el diseño no tiene y se ignoran: {listed(unused)}.")
    if not used:
        raise VwfError(
            "Ninguna entrada del VWF coincide con una entrada del diseño. "
            "¿El archivo es de otro diseño? Entradas del VWF: " + (listed(unused) or "ninguna") + "."
        )
    lines = [
        "-- Testbench generado a partir de un archivo VWF de Quartus.",
        "-- Cada proceso aplica a una entrada los mismos tramos que el VWF.",
        "library ieee;",
        "use ieee.std_logic_1164.all;",
    ]
    if any(port["type"].startswith(("unsigned", "signed")) for port in ports):
        lines.append("use ieee.numeric_std.all;")
    lines += ["", f"entity {tb_top} is", "end entity;", "", f"architecture importado of {tb_top} is", *declarations, "begin", ""]
    lines += [f"  dut : entity work.{top}", "    port map ("]
    lines.append(",\n".join(f"      {port['name']} => {port['name']}" for port in ports))
    lines += ["    );", "", *processes, "end architecture;", ""]
    return "\n".join(lines), warnings
