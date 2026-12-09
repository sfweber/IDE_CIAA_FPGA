#!/usr/bin/env python3
"""Flujo reproducible para simular, sintetizar y programar EDU-CIAA-FPGA."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD_ROOT = ROOT / "build"
TOOLS = ("yosys", "nextpnr-ice40", "icepack", "iceprog", "iverilog", "vvp", "ghdl")
PROGRESS_LINE = re.compile(r"addr 0x[0-9A-Fa-f]+\s+(\d+)%")


class IdeError(RuntimeError):
    pass


def exe(name: str, required: bool = True) -> str | None:
    path = shutil.which(name)
    if not path and required:
        raise IdeError(f"No se encontró la herramienta '{name}'. Ejecute nuevamente el iniciador del sistema operativo.")
    return path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def project_path(base: Path, value: str) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


class Runner:
    def __init__(self, log_file: Path):
        log_file.parent.mkdir(parents=True, exist_ok=True)
        self.log = log_file.open("w", encoding="utf-8", errors="replace")
        self.sim_end_fs: int | None = None

    def close(self) -> None:
        self.log.close()

    def write(self, text: str) -> None:
        print(text)
        self.log.write(text + "\n")
        self.log.flush()

    def run(self, args: list[str], cwd: Path | None = None, description: str | None = None, announce: bool = True) -> str:
        if description and announce:
            self.write(f"\n== {description} ==")
        self.write("$ " + subprocess.list2cmdline([str(x) for x in args]))
        process = subprocess.Popen(
            [str(x) for x in args], cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        assert process.stdout is not None
        captured: list[str] = []
        # iceprog informa el avance con una línea por bloque de 256 bytes
        # ("addr 0x000100   0%"): miles de líneas por operación. Se muestran
        # como un único porcentaje que se actualiza en el lugar y no se
        # guardan en el registro.
        in_progress = False
        last_percent = ""
        for line in process.stdout:
            line = line.rstrip("\r\n")
            progress = PROGRESS_LINE.fullmatch(line.strip())
            if progress:
                if progress.group(1) != last_percent:
                    last_percent = progress.group(1)
                    print(f"\r  avance: {last_percent:>3}%", end="", flush=True)
                in_progress = True
                continue
            if in_progress:
                if not line.strip():
                    continue
                print()
                in_progress = False
                last_percent = ""
            captured.append(line)
            print(line)
            self.log.write(line + "\n")
        if in_progress:
            print()
        code = process.wait()
        self.log.flush()
        if code != 0:
            raise IdeError(f"{description or args[0]} falló (código {code}).")
        return "\n".join(captured)


def synthesis_report(pnr_output: str, bitstream: Path, requested_mhz: str) -> str:
    labels = {
        "ICESTORM_LC": "Celdas lógicas",
        "ICESTORM_RAM": "Bloques de RAM",
        "SB_IO": "Entradas/salidas",
        "SB_GB": "Buffers globales",
        "ICESTORM_PLL": "PLL",
        "SB_WARMBOOT": "Warmboot",
    }
    utilization: dict[str, tuple[int, int, int]] = {}
    for match in re.finditer(r"(?m)^Info:\s+([A-Z0-9_]+):\s+(\d+)/\s*(\d+)\s+(\d+)%", pnr_output):
        utilization[match.group(1)] = tuple(int(match.group(i)) for i in range(2, 5))

    clocks: dict[str, tuple[float, str, float]] = {}
    frequency_pattern = r"Max frequency for clock '([^']+)':\s+([0-9.]+) MHz \((PASS|FAIL) at ([0-9.]+) MHz\)"
    for match in re.finditer(frequency_pattern, pnr_output):
        clocks[match.group(1)] = (float(match.group(2)), match.group(3), float(match.group(4)))

    lines = [
        "INFORME DE SÍNTESIS, RUTEO Y TEMPORIZACIÓN",
        "=" * 46,
        f"Bitstream: {bitstream.name}",
        f"Tamaño del bitstream: {bitstream.stat().st_size} bytes",
        f"SHA-256: {sha256(bitstream)}",
        "",
        "UTILIZACIÓN DEL FPGA",
    ]
    for key, label in labels.items():
        if key in utilization:
            used, total, percent = utilization[key]
            lines.append(f"{label}: {used} / {total} ({percent}%)")
    if not utilization:
        lines.append("No se pudo extraer la utilización del registro de nextpnr.")

    lines.extend(("", "TEMPORIZACIÓN", f"Frecuencia solicitada: {requested_mhz} MHz"))
    if clocks:
        for clock, (maximum, result, target) in clocks.items():
            status = "CUMPLE" if result == "PASS" else "NO CUMPLE"
            lines.append(f"Reloj {clock}: máxima {maximum:.2f} MHz; objetivo {target:.2f} MHz; {status}")
    else:
        lines.append("No se encontró un reloj con restricción temporal en el diseño.")
    return "\n".join(lines) + "\n"


def load_project(filename: str) -> tuple[dict, Path]:
    path = Path(filename).expanduser().resolve()
    if not path.is_file():
        raise IdeError(f"No existe el proyecto: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise IdeError(f"No se pudo leer {path}: {error}") from error
    required = ("name", "language", "top", "sources")
    missing = [key for key in required if not data.get(key)]
    if missing:
        raise IdeError("Faltan campos del proyecto: " + ", ".join(missing))
    language = str(data["language"]).lower()
    if language not in ("verilog", "vhdl"):
        raise IdeError("language debe ser 'verilog' o 'vhdl'.")
    data["language"] = language
    return data, path.parent


def resolve_sources(base: Path, values: list[str], label: str) -> list[Path]:
    result = [project_path(base, value) for value in values]
    absent = [str(path) for path in result if not path.is_file()]
    if absent:
        raise IdeError(f"Faltan archivos de {label}:\n  " + "\n  ".join(absent))
    return result


def quote_yosys(path: Path) -> str:
    return '"' + path.as_posix().replace('"', '\\"') + '"'


TIME_UNITS_FS = {
    "fs": 1, "ps": 10**3, "ns": 10**6, "us": 10**9, "ms": 10**12,
    "sec": 10**15, "min": 60 * 10**15, "hr": 3600 * 10**15,
}


def time_to_fs(text: str) -> int | None:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(fs|ps|ns|us|ms|sec|min|hr)\s*", text)
    if not match:
        return None
    # Decimal y no float: con float, 4.1 ns da 4099999 fs.
    return int(Decimal(match.group(1)) * TIME_UNITS_FS[match.group(2)])


def ghdl_end_time_fs(sim_output: str) -> int | None:
    """Instante final informado por GHDL ("simulation stopped @140ns")."""
    found = re.findall(r"simulation (?:stopped|finished)[^@\n]*@\s*(\d+(?:\.\d+)?\s*[a-z]+)", sim_output)
    return time_to_fs(found[-1]) if found else None


def simulate_vhdl(runner: Runner, config: dict, base: Path, output: Path) -> Path:
    simulation = config["simulation"]
    sources = resolve_sources(base, config["sources"], "diseño")
    test_sources = resolve_sources(base, simulation["sources"], "testbench")
    tb_top = simulation.get("top")
    if not tb_top:
        raise IdeError("La simulación VHDL necesita simulation.top.")
    stop_time = simulation.get("stop_time", "10ms")
    if not re.fullmatch(r"\d+(?:\.\d+)?(?:fs|ps|ns|us|ms|sec|min|hr)", stop_time):
        raise IdeError(f"Tiempo de simulación inválido: {stop_time}")
    work = output / "ghdl_work"
    work.mkdir()
    all_sources = [str(path) for path in sources + test_sources]
    # GHDL se ejecuta dentro de la carpeta de salida y recibe nombres
    # relativos: en Windows, la simulación no puede crear la forma de onda
    # si su ruta absoluta tiene tildes o eñes.
    workdir = f"--workdir={work.name}"
    runner.run([exe("ghdl"), "-i", "--std=08", workdir, *all_sources], cwd=output, description="Importar VHDL")
    runner.run([exe("ghdl"), "-m", "--std=08", workdir, tb_top], cwd=output, description="Elaborar testbench VHDL")
    # GHW y no VCD: el VCD de GHDL omite las señales de tipo enumerado
    # (por ejemplo, el estado de una máquina de estados).
    wave = output / f"{tb_top}.ghw"
    extra = []
    # El editor de formas de onda pide además un VCD, que es texto: de ahí
    # lee los valores de los puertos para dibujarlos en la página.
    if simulation.get("vcd_file"):
        extra.append(f"--vcd={Path(str(simulation['vcd_file'])).name}")
    sim_output = runner.run([
        exe("ghdl"), "-r", "--std=08", workdir, tb_top,
        "--assert-level=error", f"--stop-time={stop_time}", f"--wave={wave.name}", *extra,
    ], cwd=output, description="Simular VHDL")
    runner.sim_end_fs = ghdl_end_time_fs(sim_output) or time_to_fs(stop_time)
    return wave


def simulate_verilog(runner: Runner, config: dict, base: Path, output: Path) -> Path | None:
    simulation = config["simulation"]
    sources = resolve_sources(base, config["sources"], "diseño")
    test_sources = resolve_sources(base, simulation["sources"], "testbench")
    tb_top = simulation.get("top")
    if not tb_top:
        raise IdeError("La simulación Verilog necesita simulation.top.")
    image = output / "simulation.vvp"
    include_flags: list[str] = []
    for directory in config.get("include_dirs", []):
        include_flags.extend(("-I", str(project_path(base, directory))))
    runner.run([
        exe("iverilog"), "-g2012", "-s", tb_top, "-o", str(image),
        *include_flags, *[str(path) for path in sources + test_sources],
    ], description="Compilar simulación Verilog")
    runner.run([exe("vvp"), str(image)], cwd=output, description="Simular Verilog")
    wave_name = simulation.get("wave_file")
    if not wave_name:
        return None
    wave = output / wave_name
    if not wave.is_file():
        raise IdeError(f"El testbench no generó la forma de onda esperada: {wave}")
    return wave


def vcd_signals(wave: Path) -> list[tuple[str, int]]:
    scopes: list[str] = []
    signals: list[tuple[str, int]] = []
    with wave.open("r", encoding="utf-8", errors="replace") as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if line.startswith("$scope "):
                fields = line.split()
                if len(fields) >= 4:
                    scopes.append(fields[2])
            elif line.startswith("$upscope"):
                if scopes:
                    scopes.pop()
            elif line.startswith("$var "):
                fields = line.split()
                if len(fields) < 6:
                    continue
                try:
                    width = int(fields[2])
                except ValueError:
                    width = 1
                reference = fields[4]
                if len(fields) >= 7 and fields[5].startswith("["):
                    reference += fields[5]
                signals.append((".".join([*scopes, reference]), width))
            elif line.startswith("$enddefinitions"):
                break
    return signals


def vcd_end_time(wave: Path) -> int | None:
    """Última marca de tiempo del VCD, en las unidades del propio archivo."""
    last = None
    with wave.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith("#") and line[1:].strip().isdigit():
                last = int(line[1:])
    return last


def ghw_entries(wave: Path) -> list[tuple[tuple[str, ...], str, str, str]]:
    """Señales y puertos de un GHW como (instancias, clase, nombre, tipo).

    Usa `ghwdump -h`, que se distribuye junto con GHDL. La clase es "signal"
    o "port-in", "port-out", etc. Devuelve una lista vacía si no se puede leer.
    """
    ghwdump = exe("ghwdump", required=False)
    if not ghwdump:
        return []
    try:
        result = subprocess.run(
            [ghwdump, "-h", str(wave)], capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=False,
        )
    except OSError:
        return []
    if result.returncode != 0:
        return []
    entries: list[tuple[tuple[str, ...], str, str, str]] = []
    scopes: list[tuple[int, str]] = []
    for raw_line in result.stdout.splitlines():
        depth = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        while scopes and scopes[-1][0] >= depth:
            scopes.pop()
        match = re.fullmatch(r"(instance|generate-for|generate-if|block)\s+(\S+?):\s*", line)
        if match:
            scopes.append((depth, match.group(2)))
            continue
        match = re.fullmatch(r"(signal|port-\w+)\s+(\S+?):\s*(.*?):\s*#\d+(?:-#\d+)?", line)
        if not match or not scopes:
            continue
        kind, name, type_name = match.groups()
        entries.append((tuple(scope for _, scope in scopes), kind, name, type_name))
    return entries


def ghw_signals(wave: Path) -> list[tuple[str, str, str]]:
    """Señales de un GHW como (instancia, nombre para GTKWave, tipo).

    De la instancia superior se toman puertos y señales; de las internas solo
    las señales, porque sus puertos repiten las señales de la instancia que
    las contiene.
    """
    signals: list[tuple[str, str, str]] = []
    for scopes, kind, name, type_name in ghw_entries(wave):
        if kind != "signal" and len(scopes) > 1:
            continue
        vector = re.search(r"\((\d+)\s+(?:downto|to)\s+(\d+)\)\s*$", type_name)
        if vector:
            name += f"[{vector.group(1)}:{vector.group(2)}]"
        instance = ".".join(scopes)
        signals.append((instance, f"top.{instance}.{name}", type_name))
    return signals


def gtkwave_zoom(duration: int | None, width_px: int = 900) -> str | None:
    """Línea de zoom para que todo el intervalo entre en la ventana.

    Misma cuenta que "Zoom Best Fit" de GTKWave: zoom = -log2(duración / ancho * 200),
    con la duración en las unidades de tiempo del archivo.
    """
    if not duration or duration <= 0:
        return None
    zoom = min(0.0, -math.log2(duration / width_px * 200.0))
    return f"*{zoom:.6f} -1"


def gtkwave_save_file(wave: Path, end_fs: int | None = None) -> Path | None:
    suffix = wave.suffix.lower()
    lines = ["[*]", "[timestart] 0"]
    if suffix == ".vcd":
        signals = vcd_signals(wave)
        if not signals:
            return None
        zoom = gtkwave_zoom(vcd_end_time(wave))
        if zoom:
            lines.append(zoom)
        lines.append("[sst_expanded] 1")
        for name, width in signals:
            lines.extend(("@22" if width > 1 else "@28", name))
    elif suffix == ".ghw":
        ghw = ghw_signals(wave)
        if not ghw:
            return None
        zoom = gtkwave_zoom(end_fs)
        if zoom:
            lines.append(zoom)
        lines.append("[sst_expanded] 1")
        previous = None
        for instance, name, type_name in ghw:
            if instance != previous:
                lines.extend(("@200", f"-{instance}"))
                previous = instance
            if name.endswith("]"):
                flag = "@22"
            elif type_name.startswith(("integer", "natural", "positive")):
                flag = "@24"
            else:
                flag = "@28"
            lines.extend((flag, name))
    else:
        return None
    save_file = wave.parent / "mostrar_senales.gtkw"
    save_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return save_file


def open_wave(runner: Runner, wave: Path, tb_top: str | None) -> None:
    surfer = exe("surfer", required=False)
    gtkwave = exe("gtkwave", required=False)
    if surfer:
        command_file = wave.parent / "mostrar_senales.sucl"
        commands = []
        if tb_top:
            commands.append(f"scope_add_as_group_recursive {tb_top}")
            commands.append("group_unfold_all")
        commands.append("zoom_fit")
        command_file.write_text("\n".join(commands) + "\n", encoding="utf-8")
        runner.write("Cierre Surfer para continuar.")
        runner.run([surfer, "--command-file", str(command_file), str(wave)], description="Abrir diagrama temporal")
    elif gtkwave:
        save_file = gtkwave_save_file(wave, runner.sim_end_fs)
        command = [gtkwave, str(wave)]
        if save_file:
            command.append(str(save_file))
        runner.write("Cierre GTKWave para continuar.")
        runner.run(command, description="Abrir diagrama temporal")
    else:
        runner.write(f"No hay visor instalado. Forma de onda guardada en: {wave}")


# ---------------------------------------------------------------------------
# Entradas dibujadas: el archivo de estímulos se convierte en un testbench VHDL
# y se simula con el mismo mecanismo que un testbench escrito a mano.

BIT_TYPES = {"std_logic": "std_logic", "std_ulogic": "std_logic", "bit": "bit"}
# Con --std=08, ghwdump nombra los vectores por su tipo base.
VECTOR_TYPES = {
    "std_logic_vector": "std_logic_vector", "std_ulogic_vector": "std_logic_vector",
    "unsigned": "unsigned", "unresolved_unsigned": "unsigned",
    "signed": "signed", "unresolved_signed": "signed",
    "bit_vector": "bit_vector",
}
MAX_STIMULUS_CYCLES = 1024
TESTBENCH_LABELS = ("dut", "reloj", "estimulos", "ciclo")


def fs_to_time(fs: int, separator: str = "") -> str:
    """Tiempo en la unidad más grande que lo expresa sin decimales: 20000000 -> '20ns'."""
    for unit in ("ms", "us", "ns", "ps"):
        if fs and fs % TIME_UNITS_FS[unit] == 0:
            return f"{fs // TIME_UNITS_FS[unit]}{separator}{unit}"
    return f"{fs}{separator}fs"


def port_from_ghw(kind: str, name: str, type_name: str) -> dict:
    direction = kind[len("port-"):]
    text = type_name.strip()
    vector = re.fullmatch(r"(\w+)\s*\((\d+)\s+(downto|to)\s+(\d+)\)", text)
    if vector and vector.group(1) in VECTOR_TYPES:
        left, right = int(vector.group(2)), int(vector.group(4))
        return {
            "name": name, "direction": direction, "width": abs(left - right) + 1, "supported": True,
            "type": f"{VECTOR_TYPES[vector.group(1)]}({left} {vector.group(3)} {right})",
        }
    if text in BIT_TYPES:
        return {"name": name, "direction": direction, "width": 1, "supported": True, "type": BIT_TYPES[text]}
    return {"name": name, "direction": direction, "width": 0, "supported": False, "type": text}


def design_ports(runner: Runner, config: dict, base: Path, output: Path) -> list[dict]:
    """Puertos de la entidad superior, leídos por GHDL.

    Se elabora el diseño como si fuera el nivel superior de una simulación de
    duración cero y se leen los puertos del GHW: así los interpreta el mismo
    analizador que después simula, y un error de VHDL aparece acá.
    """
    if config["language"] != "vhdl":
        raise IdeError("Las entradas dibujadas solo están disponibles para VHDL.")
    top = config["top"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", top):
        raise IdeError(f"Entidad superior inválida: {top}")
    sources = resolve_sources(base, config["sources"], "diseño")
    work = output / "ghdl_puertos"
    work.mkdir()
    workdir = f"--workdir={work.name}"
    runner.run([exe("ghdl"), "-i", "--std=08", workdir, *[str(path) for path in sources]], cwd=output, description="Importar el diseño")
    runner.run([exe("ghdl"), "-m", "--std=08", workdir, top], cwd=output, description="Elaborar el diseño")
    wave = output / "puertos.ghw"
    runner.run([
        exe("ghdl"), "-r", "--std=08", workdir, top, "--stop-time=0ns", f"--wave={wave.name}",
    ], cwd=output, description="Leer los puertos del diseño")
    ports = [
        port_from_ghw(kind, name, type_name)
        for scopes, kind, name, type_name in ghw_entries(wave)
        if len(scopes) == 1 and kind.startswith("port-")
    ]
    if not ports:
        raise IdeError(f"No se encontraron puertos en la entidad {top} (o falta ghwdump, que se instala con GHDL).")
    return ports


def stimulus_cell(value: object, width: int, port: str, cycle: int) -> str:
    """Valor de una entrada en un ciclo, como texto binario del ancho del puerto."""
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, int):
        if value < 0 or value >= 2 ** width:
            raise IdeError(f"Estímulos: el valor {value} de '{port}' en el ciclo {cycle} no entra en {width} bit(s).")
        return format(value, f"0{width}b")
    text = str(value).strip()
    if not re.fullmatch(r"[01]+", text) or len(text) > width:
        raise IdeError(f"Estímulos: el valor '{text}' de '{port}' en el ciclo {cycle} no es un binario de hasta {width} bit(s).")
    return text.rjust(width, "0")


def load_stimulus(path: Path, ports: list[dict]) -> tuple[dict, list[str]]:
    """Lee el archivo de estímulos y lo ajusta a los puertos actuales del diseño.

    Devuelve los estímulos normalizados y los avisos. Una entrada del archivo
    que ya no existe en el diseño se descarta; una entrada del diseño que el
    archivo no nombra vale 0; una secuencia más corta que la cantidad de
    ciclos mantiene su último valor.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise IdeError(f"No se pudo leer el archivo de estímulos {path}: {error}") from error
    if not isinstance(data, dict):
        raise IdeError(f"El archivo de estímulos {path} no tiene el formato esperado.")
    period_fs = time_to_fs(str(data.get("period", "")))
    if not period_fs:
        raise IdeError("Estímulos: 'period' debe ser un tiempo como 20ns o 1us.")
    cycles = data.get("cycles")
    if not isinstance(cycles, int) or isinstance(cycles, bool) or not 1 <= cycles <= MAX_STIMULUS_CYCLES:
        raise IdeError(f"Estímulos: 'cycles' debe ser un entero entre 1 y {MAX_STIMULUS_CYCLES}.")
    inputs = {port["name"].lower(): port for port in ports if port["direction"] == "in"}
    clock = data.get("clock") or None
    if clock is not None:
        clock = str(clock).lower()
        if clock not in inputs:
            raise IdeError(f"Estímulos: el reloj '{clock}' no es una entrada del diseño.")
        if inputs[clock]["width"] != 1:
            raise IdeError(f"Estímulos: el reloj '{clock}' debe ser una entrada de un bit.")
        if period_fs % 2:
            raise IdeError("Estímulos: el período del reloj debe poder dividirse en dos mitades iguales.")
    given = {str(key).lower(): value for key, value in (data.get("inputs") or {}).items()}
    warnings = [
        f"la entrada '{name}' del archivo de estímulos ya no existe en el diseño; se ignora."
        for name in given if name not in inputs
    ]
    if clock and clock in given:
        warnings.append(f"'{clock}' está marcada como reloj; se ignoran sus valores dibujados.")
    values: dict[str, list[str]] = {}
    for name, port in inputs.items():
        if name == clock:
            continue
        raw = given.get(name, [])
        if isinstance(raw, str):
            raw = list(raw.strip()) if port["width"] == 1 else [raw]
        if not isinstance(raw, list):
            raise IdeError(f"Estímulos: los valores de '{name}' deben ser una lista.")
        if name not in given:
            warnings.append(f"la entrada '{name}' no tiene valores dibujados; vale 0 en toda la simulación.")
        cells = [stimulus_cell(value, port["width"], name, index) for index, value in enumerate(raw[:cycles])]
        last = cells[-1] if cells else "0" * port["width"]
        values[name] = cells + [last] * (cycles - len(cells))
    return {"clock": clock, "period_fs": period_fs, "cycles": cycles, "inputs": values}, warnings


def vhdl_literal(bits: str) -> str:
    return f"'{bits}'" if len(bits) == 1 else f'"{bits}"'


def generate_testbench(top: str, tb_top: str, ports: list[dict], stimulus: dict) -> str:
    """Testbench VHDL equivalente a las entradas dibujadas.

    Tiempos: cada columna dibujada es un ciclo. Con reloj, el reloj vale 0 al
    comienzo del ciclo, sube a la mitad y baja al final; las entradas cambian
    al comienzo del ciclo, es decir en el flanco de bajada, lejos del flanco
    de subida. Sin reloj, cada columna dura un período.
    """
    names = {port["name"].lower() for port in ports}
    clash = sorted(names & {*TESTBENCH_LABELS, tb_top.lower()})
    if clash:
        raise IdeError("El testbench generado usa estos nombres, que el diseño ya ocupa en sus puertos: " + ", ".join(clash))
    clock, period, cycles, values = stimulus["clock"], stimulus["period_fs"], stimulus["cycles"], stimulus["inputs"]
    lines = [
        "-- Testbench generado a partir de las entradas dibujadas. No editar:",
        "-- se vuelve a generar en cada simulacion.",
        "library ieee;",
        "use ieee.std_logic_1164.all;",
    ]
    if any(port["type"].startswith(("unsigned", "signed")) for port in ports):
        lines.append("use ieee.numeric_std.all;")
    lines += ["", f"entity {tb_top} is", "end entity;", "", f"architecture dibujado of {tb_top} is"]
    for port in ports:
        name = port["name"]
        if name.lower() == clock:
            initial = " := '0'"
        elif name.lower() in values:
            initial = f" := {vhdl_literal(values[name.lower()][0])}"
        else:
            initial = ""
        lines.append(f"  signal {name} : {port['type']}{initial};")
    lines += ["begin", "", f"  dut : entity work.{top}", "    port map ("]
    lines.append(",\n".join(f"      {port['name']} => {port['name']}" for port in ports))
    lines += ["    );", ""]
    if clock:
        half = fs_to_time(period // 2, " ")
        lines += [
            f"  -- Reloj: periodo de {fs_to_time(period, ' ')}, flanco de subida a la mitad de cada ciclo.",
            "  reloj : process",
            "  begin",
            f"    for ciclo in 1 to {cycles} loop",
            f"      {clock} <= '0';",
            f"      wait for {half};",
            f"      {clock} <= '1';",
            f"      wait for {half};",
            "    end loop;",
            f"    {clock} <= '0';",
            "    wait;",
            "  end process;",
            "",
        ]
    lines += [
        "  -- Entradas: cambian al comienzo de cada ciclo" + (" (flanco de bajada del reloj)." if clock else "."),
        "  estimulos : process",
        "  begin",
    ]
    step = fs_to_time(period, " ")
    for cycle in range(cycles):
        lines.append(f"    -- ciclo {cycle} (t = {fs_to_time(cycle * period, ' ') if cycle else '0'})")
        for name, cells in values.items():
            if cycle == 0 or cells[cycle] != cells[cycle - 1]:
                lines.append(f"    {name} <= {vhdl_literal(cells[cycle])};")
        lines.append(f"    wait for {step};")
    lines += ["    wait;", "  end process;", "", "end architecture;", ""]
    return "\n".join(lines)


def check_drawable_ports(ports: list[dict]) -> None:
    """Los testbench generados (del dibujo o de un VWF) solo saben manejar estos puertos."""
    unsupported = [f"{port['name']} ({port['type']})" for port in ports if not port["supported"]]
    if unsupported:
        raise IdeError(
            "El testbench generado admite puertos std_logic, std_logic_vector, unsigned y signed. "
            "No se admiten: " + ", ".join(unsupported)
        )
    odd = [port["name"] for port in ports if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", port["name"])]
    if odd:
        raise IdeError(
            "El testbench generado solo admite nombres de puerto con letras sin tilde, dígitos y guion bajo. "
            "No se admiten: " + ", ".join(odd)
        )


def drawn_testbench(runner: Runner, config: dict, base: Path, output: Path) -> tuple[str, str, int]:
    """Genera el testbench de simulation.stimulus. Devuelve (texto, entidad, duración en fs)."""
    stimulus_file = project_path(base, str(config.get("simulation", {}).get("stimulus", "")))
    if not stimulus_file.is_file():
        raise IdeError(f"No existe el archivo de estímulos: {stimulus_file}")
    ports = design_ports(runner, config, base, output)
    check_drawable_ports(ports)
    stimulus, warnings = load_stimulus(stimulus_file, ports)
    for warning in warnings:
        runner.write("AVISO: " + warning)
    tb_top = f"{config['top']}_tb_dibujado"
    text = generate_testbench(config["top"], tb_top, ports, stimulus)
    return text, tb_top, stimulus["period_fs"] * stimulus["cycles"]


def with_drawn_simulation(runner: Runner, config: dict, base: Path, output: Path) -> dict:
    """Si el proyecto define simulation.stimulus, devuelve el proyecto con el testbench generado."""
    simulation = config.get("simulation", {})
    if not simulation.get("stimulus"):
        return config
    text, tb_top, duration_fs = drawn_testbench(runner, config, base, output)
    tb_file = output / f"{tb_top}.vhd"
    tb_file.write_text(text, encoding="ascii")
    runner.write(f"Testbench generado a partir de las entradas dibujadas: {tb_file}")
    result = dict(config)
    result["simulation"] = {**simulation, "sources": [str(tb_file)], "top": tb_top, "stop_time": fs_to_time(duration_fs)}
    return result


def synthesize(runner: Runner, config: dict, base: Path, output: Path) -> Path:
    sources = resolve_sources(base, config["sources"], "diseño")
    top = config["top"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", top):
        raise IdeError(f"Entidad o módulo superior inválido: {top}")
    if config["language"] == "vhdl":
        netlist = output / f"{top}_from_vhdl.v"
        runner.run([
            exe("ghdl"), "--synth", "--std=08", "--out=verilog", f"-o={netlist.name}",
            *[str(path) for path in sources], "-e", top,
        ], cwd=output, description="Sintetizar VHDL a netlist Verilog")
        read_lines = [f"read_verilog -sv {quote_yosys(Path(netlist.name))}"]
    else:
        include_options = " ".join(f"-I{quote_yosys(project_path(base, item))}" for item in config.get("include_dirs", []))
        files = " ".join(quote_yosys(path) for path in sources)
        read_lines = [f"read_verilog -sv {include_options} {files}".strip()]

    # Yosys, nextpnr e icepack se ejecutan dentro de la carpeta de salida y
    # reciben nombres relativos: en Windows, nextpnr no abre un archivo cuya
    # ruta absoluta tenga tildes o eñes.
    json_file = output / f"{top}.json"
    ys_file = output / "synthesis.ys"
    # En Verilog el guion nombra los fuentes por su ruta absoluta. En Windows,
    # Yosys abre los archivos con la página de códigos ANSI del sistema, así
    # que el guion se escribe en esa misma codificación.
    ys_text = "\n".join(read_lines + [f"synth_ice40 -top {top} -json {quote_yosys(Path(json_file.name))}", "check -assert", ""])
    try:
        ys_file.write_bytes(ys_text.encode("mbcs" if os.name == "nt" else "utf-8", errors="strict"))
    except UnicodeEncodeError as error:
        raise IdeError(
            "La ruta de los fuentes tiene caracteres que Windows no puede pasarle a Yosys. "
            "Mueva el proyecto a una carpeta con nombre más simple."
        ) from error
    runner.run([exe("yosys"), "-Q", "-q", "-s", ys_file.name], cwd=output, description="Síntesis Yosys")

    if not config.get("pcf"):
        raise IdeError("La síntesis necesita un archivo PCF.")
    pcf = project_path(base, config["pcf"])
    if not pcf.is_file():
        raise IdeError(f"No existe el archivo PCF: {pcf}")
    device = config.get("device", {})
    family = device.get("nextpnr_device", "hx8k")
    package = device.get("package", "tq144:4k")
    frequency = str(device.get("frequency_mhz", 12))
    asc_file = output / f"{top}.asc"
    pcf_copy = output / "pines.pcf"
    shutil.copyfile(pcf, pcf_copy)
    pnr_stage = "Asignación de pines, ruteo y temporización"
    runner.write(f"\n== {pnr_stage} ==")
    runner.write(f"PCF: {pcf} (copiado a {pcf_copy.name})")
    pnr_output = runner.run([
        exe("nextpnr-ice40"), f"--{family}", "--package", package,
        "--json", json_file.name, "--pcf", pcf_copy.name, "--asc", asc_file.name,
        "--freq", frequency,
    ], cwd=output, description=pnr_stage, announce=False)
    bitstream = output / f"{top}.bin"
    runner.run([exe("icepack"), asc_file.name, bitstream.name], cwd=output, description="Generar bitstream")
    report = synthesis_report(pnr_output, bitstream, frequency)
    report_file = output / "informe_sintesis.txt"
    report_file.write_text(report, encoding="utf-8")
    runner.write("\n== INFORME FINAL ==")
    for line in report.rstrip().splitlines():
        runner.write(line)
    runner.write(f"Informe guardado en: {report_file}")
    return bitstream


def system_powershell() -> str | None:
    """Ruta de PowerShell. La completa primero: la consola puede no tener System32 en el PATH."""
    candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("powershell.exe") or shutil.which("powershell")


USB_GENERIC_DRIVERS = ("WINUSB", "LIBUSBK", "LIBUSB0")


def programmer_usb_state(vid: str, pid: str, interface: str) -> tuple[str | None, str]:
    """Por qué iceprog no pudo abrir el programador, según lo que ve el sistema.

    Devuelve ("absent", "") si no hay ningún dispositivo USB con ese VID:PID,
    ("driver", nombre) si está pero la interfaz no tiene un controlador que
    iceprog pueda usar, ("ready", nombre) si lo tiene, y (None, "") si no se
    pudo averiguar.
    """
    if not (re.fullmatch(r"[0-9A-Fa-f]{4}", vid) and re.fullmatch(r"[0-9A-Fa-f]{4}", pid)):
        return None, ""
    vid, pid = vid.upper(), pid.upper()
    if platform.system() == "Windows":
        powershell = system_powershell()
        if not powershell:
            return None, ""
        query = (
            "Get-PnpDevice -PresentOnly | "
            f"Where-Object {{ $_.InstanceId -like 'USB\\VID_{vid}&PID_{pid}*' }} | "
            "ForEach-Object { $_.InstanceId + '|' + $_.Service + '|' + $_.Class }"
        )
        try:
            result = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive", "-Command", query],
                capture_output=True, text=True, errors="replace", timeout=30, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None, ""
        if result.returncode != 0:
            return None, ""
        return classify_usb_devices(result.stdout, interface)
    devices = Path("/sys/bus/usb/devices")
    if not devices.is_dir():
        return None, ""
    for entry in devices.iterdir():
        try:
            if (entry / "idVendor").read_text().strip().upper() == vid and (entry / "idProduct").read_text().strip().upper() == pid:
                return "ready", ""
        except OSError:
            continue
    return "absent", ""


def classify_usb_devices(listing: str, interface: str) -> tuple[str | None, str]:
    """Interpreta las líneas "InstanceId|Service|Class" de Get-PnpDevice."""
    rows = [line.strip().split("|") for line in listing.splitlines() if line.strip().upper().startswith("USB\\VID_")]
    rows = [row for row in rows if len(row) == 3]
    if not rows:
        return "absent", ""
    number = ord(interface.upper()[:1] or "A") - ord("A")
    marker = f"&MI_{number:02d}"
    for instance, service, device_class in rows:
        if marker not in instance.upper():
            continue
        if service.upper() in USB_GENERIC_DRIVERS or (not service and device_class.upper() == "USBDEVICE"):
            return "ready", service or device_class
        return "driver", service or "ninguno"
    # El dispositivo está, pero Windows no muestra esa interfaz por separado.
    return None, ""


def program_flash(runner: Runner, bitstream: Path, programmer: dict | None = None) -> None:
    programmer = programmer or {}
    vid = programmer.get("vid", "0403")
    pid = programmer.get("pid", "6010")
    index = str(programmer.get("index", 0))
    interface = programmer.get("interface", "A")
    explicit_device = f"i:0x{vid}:0x{pid}:{index}"
    generic_device = f"i:0x{vid}:0x{pid}"
    candidates = [
        (generic_device, ["-d", generic_device, "-I", interface]),
        ("selector automatico", ["-I", interface]),
        (explicit_device, ["-d", explicit_device, "-I", interface]),
    ]
    selected_args: list[str] | None = None
    attempted: set[tuple[str, ...]] = set()
    for label, candidate_args in candidates:
        key = tuple(candidate_args)
        if key in attempted:
            continue
        attempted.add(key)
        try:
            runner.run([exe("iceprog"), *candidate_args, "-t"], description=f"Identificar Flash ({label})")
            selected_args = candidate_args
            break
        except IdeError:
            runner.write(f"No se pudo acceder con {label}; se probara el siguiente selector.")
    if selected_args is None:
        state, detail = programmer_usb_state(vid, pid, interface)
        windows = platform.system() == "Windows"
        zadig = (
            "Abra Zadig, active Options > List All Devices, seleccione solamente "
            "Dual RS232-HS (Interface 0) o USB Serial Converter A, compruebe USB ID "
            f"{vid} {pid} e interfaz 00, elija WinUSB y pulse Replace Driver. "
            "No cambie Interface 1, porque corresponde al puerto serie. Después "
            "desenchufe y vuelva a enchufar la placa y repita la operación."
        )
        if state == "absent":
            message = (
                f"La PC no detecta la placa: no hay ningún dispositivo USB {vid}:{pid}. "
                "Verifique que esté enchufada y que el cable micro-USB sea de datos: "
                "con un cable que solo carga, la placa enciende pero la PC no la ve. "
                "Pruebe con otro cable o con otro puerto USB."
            )
        elif state == "driver":
            message = (
                "La placa está conectada, pero el programador no tiene el controlador WinUSB "
                f"(controlador actual: {detail}). Esto se hace una sola vez en cada PC. " + zadig
            )
        elif state == "ready" and windows:
            message = (
                "La placa está conectada y tiene el controlador correcto, pero no se pudo abrir. "
                "Cierre otros programas que puedan estar usándola (otro programador u otra "
                "ventana de este entorno), desenchufe y vuelva a enchufar la placa y repita la operación."
            )
        elif windows:
            message = (
                "No se pudo abrir el programador FT2232H de la EDU-CIAA-FPGA. "
                "Verifique que la placa esté enchufada con un cable micro-USB de datos. "
                "Si lo está, falta el controlador WinUSB: " + zadig
            )
        else:
            message = (
                "No se pudo abrir el programador FT2232H de la EDU-CIAA-FPGA. "
                "Compruebe el cable, cierre otros programadores y ejecute "
                "scripts/linux/install_udev_rules.sh para instalar los permisos USB."
            )
        raise IdeError(message)
    backup_dir = ROOT / "backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"flash_{datetime.now().strftime('%Y%m%d_%H%M%S')}.bin"
    runner.run([exe("iceprog"), *selected_args, "-R", "512k", str(backup)], description="Respaldar Flash")
    if backup.stat().st_size != 524288:
        raise IdeError("El respaldo de Flash no tiene 524288 bytes. Se canceló la escritura.")
    runner.write(f"Respaldo: {backup} | SHA-256: {sha256(backup)}")
    runner.run([exe("iceprog"), *selected_args, str(bitstream)], description="Programar Flash")
    verify = bitstream.parent / "flash_verification.bin"
    # La lectura de comparación es un archivo de trabajo: no se deja en la
    # carpeta del bitstream, que en el asistente es la de los fuentes.
    try:
        runner.run([exe("iceprog"), *selected_args, "-R", str(bitstream.stat().st_size), str(verify)], description="Leer Flash para comparar")
        matches = verify.read_bytes() == bitstream.read_bytes()
    finally:
        verify.unlink(missing_ok=True)
    if not matches:
        raise IdeError("La comparación posterior de la Flash falló.")
    runner.write("PROGRAMACIÓN Y COMPARACIÓN APROBADAS.")


def publish_synthesis_results(runner: Runner, config: dict, base: Path, output: Path, bitstream: Path) -> tuple[Path, Path]:
    report = output / "informe_sintesis.txt"
    if not report.is_file():
        raise IdeError(f"No se encontró el informe de síntesis: {report}")
    value = config.get("results_dir")
    if not value:
        return report, bitstream
    destination = project_path(base, value)
    destination.mkdir(parents=True, exist_ok=True)
    stamp = output.name
    top = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(config["top"]))
    if config.get("results_overwrite", False):
        # Nombre fijo: quedan solo los resultados de la última compilación.
        # El historial completo sigue en la carpeta de salida (build/).
        published_report = destination / f"{top}_informe_sintesis.txt"
        published_bitstream = destination / f"{top}.bin"
    else:
        published_report = destination / f"{top}_informe_sintesis_{stamp}.txt"
        published_bitstream = destination / f"{top}_{stamp}.bin"
    shutil.copy2(report, published_report)
    shutil.copy2(bitstream, published_bitstream)
    runner.write(f"Informe copiado junto al top level: {published_report}")
    runner.write(f"Bitstream copiado junto al top level: {published_bitstream}")
    return published_report, published_bitstream


def show_synthesis_report(report: Path, bitstream: Path, will_program: bool, ask_program: bool = False) -> bool | None:
    if platform.system() != "Windows":
        return None
    powershell = system_powershell()
    script = ROOT / "scripts" / "windows" / "mostrar_informe_sintesis.ps1"
    if not powershell or not script.is_file():
        raise IdeError("No se pudo abrir la ventana con los resultados de síntesis.")
    command = [
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
        "-ReportFile", str(report), "-BitstreamFile", str(bitstream),
    ]
    if will_program:
        command.append("-WillProgram")
    if ask_program:
        command.append("-AskProgram")
    result = subprocess.run(command, check=False)
    if ask_program and result.returncode in (0, 10):
        return result.returncode == 10
    if result.returncode != 0:
        raise IdeError(f"La ventana del informe de síntesis falló (código {result.returncode}).")
    return None


def create_output(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output = BUILD_ROOT / safe / stamp
    attempt = 1
    # Dos ejecuciones en el mismo segundo no comparten carpeta.
    while output.exists():
        attempt += 1
        output = BUILD_ROOT / safe / f"{stamp}_{attempt}"
    output.mkdir(parents=True)
    return output


def scratch_output(name: str) -> Path:
    """Carpeta de trabajo fija, que se vacía en cada uso: no suma una carpeta a build/ por corrida."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
    output = BUILD_ROOT / safe / "ultima"
    try:
        if output.exists():
            shutil.rmtree(output)
        output.mkdir(parents=True)
        return output
    except OSError:
        # Otro programa puede tener abierto un archivo de la corrida anterior.
        return create_output(name)


def backup_path(target: Path) -> Path:
    """Primer nombre libre para una copia de respaldo: archivo.bak, archivo.bak2, archivo.bak3..."""
    candidate = target.with_name(target.name + ".bak")
    number = 1
    while candidate.exists():
        number += 1
        candidate = target.with_name(f"{target.name}.bak{number}")
    return candidate


def build_project(project: str, simulate: bool | None, view: bool | None, program: bool) -> Path:
    config, base = load_project(project)
    simulation = config.get("simulation", {})
    do_simulate = bool(simulation.get("enabled", False)) if simulate is None else simulate
    do_view = bool(simulation.get("open_viewer", True)) if view is None else view
    if do_simulate and not (simulation.get("sources") or simulation.get("stimulus")):
        raise IdeError("Se pidió simular, pero el proyecto no define simulation.sources ni simulation.stimulus.")
    output = create_output(config["name"])
    runner = Runner(output / "execution.log")
    try:
        runner.write(f"Proyecto: {config['name']}")
        runner.write(f"Salida: {output}")
        wave = None
        if do_simulate:
            config = with_drawn_simulation(runner, config, base, output)
            simulation = config.get("simulation", {})
            if config["language"] == "vhdl":
                wave = simulate_vhdl(runner, config, base, output)
            else:
                wave = simulate_verilog(runner, config, base, output)
            runner.write("SIMULACIÓN APROBADA.")
            if wave and do_view:
                open_wave(runner, wave, simulation.get("top"))
        else:
            runner.write("SIMULACIÓN OMITIDA.")
        bitstream = synthesize(runner, config, base, output)
        published_report, published_bitstream = publish_synthesis_results(runner, config, base, output, bitstream)
        program_after_report = program
        ask_program = bool(config.get("ask_program_after_synthesis", False)) and not program
        if config.get("show_synthesis_report", False):
            decision = show_synthesis_report(published_report, published_bitstream, program, ask_program)
            if decision is not None:
                program_after_report = decision
        elif ask_program:
            raise IdeError("ask_program_after_synthesis requiere show_synthesis_report en Windows.")
        if program_after_report:
            program_flash(runner, bitstream, config.get("programmer"))
        else:
            runner.write("No se programó la placa.")
        return bitstream
    finally:
        runner.close()


def simulate_only(project: str, view: bool) -> Path | None:
    config, base = load_project(project)
    simulation = config.get("simulation", {})
    if not (simulation.get("sources") or simulation.get("stimulus")):
        raise IdeError("El proyecto no define testbench ni entradas dibujadas.")
    output = create_output(config["name"] + "_simulation")
    runner = Runner(output / "execution.log")
    try:
        config = with_drawn_simulation(runner, config, base, output)
        simulation = config.get("simulation", {})
        wave = simulate_vhdl(runner, config, base, output) if config["language"] == "vhdl" else simulate_verilog(runner, config, base, output)
        runner.write("SIMULACIÓN APROBADA.")
        if wave and view:
            open_wave(runner, wave, simulation.get("top"))
        return wave
    finally:
        runner.close()


def list_ports(project: str, json_file: str | None) -> list[dict]:
    """Muestra los puertos del diseño; con json_file, además los guarda para la interfaz."""
    config, base = load_project(project)
    output = scratch_output(config["name"] + "_puertos")
    runner = Runner(output / "execution.log")
    try:
        ports = design_ports(runner, config, base, output)
        runner.write("\n== Puertos ==")
        for port in ports:
            note = "" if port["supported"] else "  (tipo no admitido para dibujar)"
            runner.write(f"{port['direction']:7} {port['name']:20} {port['type']}{note}")
        if json_file:
            Path(json_file).write_text(json.dumps({"top": config["top"], "ports": ports}, indent=1), encoding="utf-8")
        return ports
    finally:
        runner.close()


GENERATED_HEADER_LINES = 2
DRAWING_MARK = "-- dibujo: "
VWF_MARK = "-- vwf: "
DURATION_MARK = "-- duracion: "
SIGNATURE_MARK = "-- firma: "


def sign_testbench(text: str, stimulus_file: Path, duration_fs: int, vwf: bool = False) -> str:
    """Cambia el encabezado del testbench generado por el de un archivo que queda junto al fuente.

    "dibujo" (o "vwf") es el SHA-256 del archivo de origen: permite saber si
    cambió después de generar el testbench. "firma" es el SHA-256 del resto del
    texto: permite saber si el testbench se modificó a mano.
    """
    body = "\n".join(text.split("\n")[GENERATED_HEADER_LINES:])
    origin, action = ("un archivo VWF de Quartus", "Importar VWF") if vwf else ("las entradas dibujadas", "Pasar a testbench")
    header = [
        f"-- Testbench generado a partir de {origin} ({stimulus_file.name}).",
        f'-- Se reemplaza cada vez que se usa "{action}". Para modificarlo a',
        "-- mano, guardelo antes con otro nombre.",
        (VWF_MARK if vwf else DRAWING_MARK) + hashlib.sha256(stimulus_file.read_bytes()).hexdigest(),
        DURATION_MARK + fs_to_time(duration_fs),
        SIGNATURE_MARK + hashlib.sha256(body.encode("ascii")).hexdigest(),
    ]
    return "\n".join(header) + "\n" + body


def testbench_edited(path: Path) -> bool:
    """Indica si el archivo no es un testbench generado intacto."""
    try:
        text = path.read_bytes().decode("ascii").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return True
    lines = text.split("\n")
    for index, line in enumerate(lines[:10]):
        if line.startswith(SIGNATURE_MARK):
            body = "\n".join(lines[index + 1:])
            return hashlib.sha256(body.encode("ascii")).hexdigest() != line[len(SIGNATURE_MARK):].strip()
    return True


def write_testbench(project: str, destination: str) -> Path:
    """Escribe el testbench de las entradas dibujadas, sin simular."""
    config, base = load_project(project)
    if not config.get("simulation", {}).get("stimulus"):
        raise IdeError("El proyecto no define simulation.stimulus.")
    output = scratch_output(config["name"] + "_testbench")
    runner = Runner(output / "execution.log")
    try:
        text, _, duration_fs = drawn_testbench(runner, config, base, output)
        stimulus_file = project_path(base, str(config["simulation"]["stimulus"]))
        text = sign_testbench(text, stimulus_file, duration_fs)
        return publish_testbench(runner, text, destination)
    finally:
        runner.close()


def publish_testbench(runner: Runner, text: str, destination: str) -> Path:
    """Escribe un testbench generado; si el anterior estaba modificado a mano, antes lo respalda."""
    target = Path(destination).expanduser().resolve()
    if target.is_file() and testbench_edited(target):
        backup = backup_path(target)
        shutil.copyfile(target, backup)
        runner.write(f"AVISO: el testbench anterior estaba modificado a mano. Se guardó una copia en: {backup}")
    target.write_text(text, encoding="ascii", newline="\n")
    runner.write(f"Testbench escrito en: {target}")
    return target


def write_vwf_testbench(project: str, vwf_file: str, destination: str) -> Path:
    """Convierte un archivo VWF de Quartus en un testbench VHDL con los mismos tiempos."""
    import vwf

    config, base = load_project(project)
    source = Path(vwf_file).expanduser().resolve()
    if not source.is_file():
        raise IdeError(f"No existe el archivo VWF: {source}")
    output = scratch_output(config["name"] + "_vwf")
    runner = Runner(output / "execution.log")
    try:
        ports = design_ports(runner, config, base, output)
        check_drawable_ports(ports)
        try:
            waveform = vwf.parse_vwf(source)
            tb_top = f"{config['top']}_tb_vwf"
            text, warnings = vwf.generate_testbench(config["top"], tb_top, ports, waveform)
        except vwf.VwfError as error:
            raise IdeError(f"{source.name}: {error}") from error
        for warning in warnings:
            runner.write("AVISO: " + warning)
        runner.write(f"Duración del VWF: {fs_to_time(waveform.duration_fs, ' ')}")
        text = sign_testbench(text, source, waveform.duration_fs, vwf=True)
        return publish_testbench(runner, text, destination)
    finally:
        runner.close()


def doctor() -> bool:
    print(f"Sistema: {platform.platform()}")
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    ok = True
    for name in TOOLS:
        path = exe(name, required=False)
        print(f"{name:16} {'OK  ' + path if path else 'FALTA'}")
        ok &= path is not None
    viewer = exe("surfer", required=False) or exe("gtkwave", required=False)
    print(f"{'visor':16} {'OK  ' + viewer if viewer else 'FALTA (opcional)'}")
    if platform.system() == "Windows":
        print("Driver Windows: MI_00 debe usar WinUSB; MI_01 debe conservar FTDI si se usa UART.")
    else:
        print("Permisos Linux: si iceprog no abre el FT2232H, ejecute scripts/linux/install_udev_rules.sh.")
    return ok


def yes_no(question: str, default: bool) -> bool:
    suffix = "[S/n]" if default else "[s/N]"
    answer = input(f"{question} {suffix}: ").strip().lower()
    if not answer:
        return default
    return answer in ("s", "si", "sí", "y", "yes")


def interactive() -> None:
    examples = sorted((ROOT / "examples").glob("*/project.json"))
    print("\nIDE CIAA FPGA")
    print("1. Diagnóstico")
    print("2. Compilar proyecto")
    print("3. Simular solamente")
    print("4. Programar un bitstream existente")
    option = input("Opción [2]: ").strip() or "2"
    if option == "1":
        if not doctor():
            raise IdeError("Faltan herramientas obligatorias.")
        return
    if option == "4":
        filename = input("Archivo .bin: ").strip().strip('"')
        bitstream = Path(filename).expanduser().resolve()
        if not bitstream.is_file():
            raise IdeError(f"No existe: {bitstream}")
        output = create_output("programacion")
        runner = Runner(output / "execution.log")
        try:
            program_flash(runner, bitstream)
        finally:
            runner.close()
        return
    if examples:
        print("Proyectos incluidos:")
        for index, item in enumerate(examples, 1):
            print(f"  {index}. {item.parent.name}")
        selected = input("Número o ruta de project.json [1]: ").strip() or "1"
        project = str(examples[int(selected) - 1]) if selected.isdigit() and 1 <= int(selected) <= len(examples) else selected.strip('"')
    else:
        project = input("Ruta de project.json: ").strip().strip('"')
    if option == "3":
        simulate_only(project, yes_no("¿Abrir el diagrama temporal?", True))
        return
    do_sim = yes_no("¿Simular antes de sintetizar?", True)
    do_view = yes_no("¿Abrir el diagrama temporal?", True) if do_sim else False
    do_program = yes_no("¿Programar la FPGA después de compilar?", False)
    build_project(project, do_sim, do_view, do_program)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Simulación, síntesis y programación de EDU-CIAA-FPGA")
    commands = result.add_subparsers(dest="command")
    commands.add_parser("doctor", help="verificar herramientas")
    build = commands.add_parser("build", help="simular y sintetizar un proyecto")
    build.add_argument("project")
    sim_group = build.add_mutually_exclusive_group()
    sim_group.add_argument("--simulate", action="store_true", dest="simulate")
    sim_group.add_argument("--no-simulate", action="store_false", dest="simulate")
    build.set_defaults(simulate=None)
    view_group = build.add_mutually_exclusive_group()
    view_group.add_argument("--view", action="store_true", dest="view")
    view_group.add_argument("--no-view", action="store_false", dest="view")
    build.set_defaults(view=None)
    build.add_argument("--program", action="store_true")
    sim = commands.add_parser("simulate", help="ejecutar solo el testbench")
    sim.add_argument("project")
    sim.add_argument("--view", action="store_true")
    prog = commands.add_parser("program", help="programar un .bin existente")
    prog.add_argument("bitstream")
    ports = commands.add_parser("ports", help="listar los puertos del diseño VHDL")
    ports.add_argument("project")
    ports.add_argument("--json", dest="json_file", help="guardar los puertos en este archivo JSON")
    testbench = commands.add_parser("testbench", help="escribir el testbench de las entradas dibujadas, sin simular")
    testbench.add_argument("project")
    testbench.add_argument("--out", required=True, help="archivo .vhd de destino")
    from_vwf = commands.add_parser("vwf", help="convertir un archivo VWF de Quartus en testbench VHDL")
    from_vwf.add_argument("project")
    from_vwf.add_argument("vwf_file")
    from_vwf.add_argument("--out", required=True, help="archivo .vhd de destino")
    draw = commands.add_parser("draw", help="dibujar las entradas en el navegador y simular")
    draw.add_argument("project")
    draw.add_argument("--no-browser", action="store_true", help="no abrir el navegador; solo mostrar la dirección")
    draw.add_argument("--port", type=int, default=0, help="puerto local (por defecto, uno libre)")
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        if not args.command:
            interactive()
        elif args.command == "doctor":
            return 0 if doctor() else 1
        elif args.command == "build":
            build_project(args.project, args.simulate, args.view, args.program)
        elif args.command == "simulate":
            simulate_only(args.project, args.view)
        elif args.command == "ports":
            list_ports(args.project, args.json_file)
        elif args.command == "testbench":
            write_testbench(args.project, args.out)
        elif args.command == "vwf":
            sys.dont_write_bytecode = True  # sin __pycache__ en la carpeta del programa
            write_vwf_testbench(args.project, args.vwf_file, args.out)
        elif args.command == "draw":
            sys.dont_write_bytecode = True  # sin __pycache__ en la carpeta del programa
            import editor_ondas
            editor_ondas.serve(sys.modules[__name__], args.project, not args.no_browser, args.port)
        elif args.command == "program":
            bitstream = Path(args.bitstream).expanduser().resolve()
            if not bitstream.is_file():
                raise IdeError(f"No existe: {bitstream}")
            output = create_output("programacion")
            runner = Runner(output / "execution.log")
            try:
                program_flash(runner, bitstream)
            finally:
                runner.close()
        return 0
    except (IdeError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"\nERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
