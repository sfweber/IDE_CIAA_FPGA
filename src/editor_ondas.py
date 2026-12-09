"""Editor de formas de onda: una página local para dibujar las entradas.

`ciaa_fpga.py draw <proyecto>` levanta un servidor en 127.0.0.1, abre la página
en el navegador y atiende sus pedidos: leer los puertos del diseño, guardar el
archivo de estímulos y simular. La página dibuja; todo lo demás lo hace el
mismo código que usa el resto del programa.
"""

from __future__ import annotations

import json
import secrets
import shutil
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


WEB_FILES = {
    "/": ("editor_ondas.html", "text/html; charset=utf-8"),
    "/editor_ondas.js": ("editor_ondas.js", "text/javascript; charset=utf-8"),
}
CLOCK_NAMES = ("clk", "clock", "reloj", "ck")
CLOCK_PREFIXES = ("clk", "clock")


def looks_like_clock(name: str) -> bool:
    """Nombres que se proponen como reloj: clk, clock, reloj, ck, clk12, clock_50..."""
    name = name.lower()
    return name in CLOCK_NAMES or name.startswith(CLOCK_PREFIXES)
# La pestaña avisa cada pocos segundos que sigue abierta. Un navegador puede
# espaciar esos avisos a uno por minuto si la pestaña queda en segundo plano.
SILENCE_LIMIT_S = 150
CLOSE_GRACE_S = 3


def vcd_top_changes(wave: Path) -> dict[str, list[list]]:
    """Cambios de valor de las señales del nivel superior de un VCD: {nombre: [[fs, valor], ...]}."""
    units = {"fs": 1, "ps": 10**3, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15}
    scale, depth, now = 1, 0, 0
    names: dict[str, str] = {}
    changes: dict[str, list[list]] = {}
    in_timescale = False
    with wave.open("r", encoding="utf-8", errors="replace") as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("$timescale") or in_timescale:
                fields = line.replace("$timescale", "").replace("$end", "").split()
                text = "".join(fields)
                digits = "".join(ch for ch in text if ch.isdigit())
                unit = "".join(ch for ch in text if ch.isalpha())
                if digits and unit in units:
                    scale = int(digits) * units[unit]
                in_timescale = "$end" not in line
            elif line.startswith("$scope"):
                depth += 1
            elif line.startswith("$upscope"):
                depth -= 1
            elif line.startswith("$var"):
                fields = line.split()
                if depth == 1 and len(fields) >= 5:
                    names[fields[3]] = fields[4].split("[")[0].lower()
            elif line[0] == "#" and line[1:].isdigit():
                now = int(line[1:]) * scale
            elif line[0] in "bB":
                fields = line[1:].split()
                if len(fields) == 2 and fields[1] in names:
                    record(changes, names[fields[1]], now, fields[0].upper())
            elif line[1:] in names:
                record(changes, names[line[1:]], now, line[0].upper())
    return changes


def record(changes: dict[str, list[list]], name: str, when: int, value: str) -> None:
    sequence = changes.setdefault(name, [])
    if sequence and sequence[-1][0] == when:
        sequence[-1][1] = value
    elif not sequence or sequence[-1][1] != value:
        sequence.append([when, value])


class Editor:
    """Estado de una sesión de dibujo sobre un proyecto."""

    def __init__(self, ide, project: str):
        self.ide = ide
        self.project = Path(project).expanduser().resolve()
        self.lock = threading.Lock()
        self.ports: list[dict] = []
        self.last_wave: Path | None = None
        self.last_end_fs: int | None = None
        self.last_tb_top: str | None = None

    # -- carpetas y archivos

    def scratch(self, name: str, purpose: str) -> Path:
        """Carpeta de trabajo fija, que se vacía en cada uso: dibujar no llena build/ de carpetas."""
        safe = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in name)
        folder = self.ide.BUILD_ROOT / f"{safe}_dibujo" / purpose
        try:
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
            return folder
        except OSError:
            # Un visor puede tener abierto un archivo de la corrida anterior.
            return self.ide.create_output(f"{name}_dibujo")

    def stimulus_file(self, config: dict, base: Path) -> Path:
        value = config.get("simulation", {}).get("stimulus")
        if value:
            return self.ide.project_path(base, str(value))
        return base / f"{config['top']}.estimulos.json"

    def link_project(self, config: dict, base: Path, stimulus: Path) -> None:
        """Deja anotado en el proyecto cuál es su archivo de estímulos."""
        if config.get("simulation", {}).get("stimulus"):
            return
        data = json.loads(self.project.read_text(encoding="utf-8-sig"))
        simulation = data.get("simulation")
        if not isinstance(simulation, dict):
            simulation = data["simulation"] = {}
        simulation["stimulus"] = stimulus.name if stimulus.parent == base else str(stimulus)
        simulation.setdefault("enabled", True)
        simulation.setdefault("open_viewer", True)
        self.project.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")

    @staticmethod
    def read_log(folder: Path) -> str:
        try:
            return (folder / "execution.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    # -- operaciones que pide la página

    def state(self) -> dict:
        ide = self.ide
        config, base = ide.load_project(str(self.project))
        output = self.scratch(config["name"], "puertos")
        runner = ide.Runner(output / "execution.log")
        try:
            ports = ide.design_ports(runner, config, base, output)
        except ide.IdeError as error:
            runner.close()
            return {"ok": False, "top": config["top"], "error": str(error), "log": self.read_log(output)}
        finally:
            runner.close()
        self.ports = ports
        stimulus_file = self.stimulus_file(config, base)
        warnings: list[str] = []
        inputs = [port for port in ports if port["direction"] == "in" and port["supported"]]
        loaded = None
        if stimulus_file.is_file():
            try:
                loaded, warnings = ide.load_stimulus(stimulus_file, [port for port in ports if port["supported"]])
            except ide.IdeError as error:
                # El dibujo guardado ya no corresponde al diseño (por ejemplo, se
                # renombró el reloj). Se aparta y se empieza uno nuevo: si no,
                # la página no abre y no hay forma de volver a dibujar.
                backup = ide.backup_path(stimulus_file)
                stimulus_file.replace(backup)
                warnings = [
                    f"El dibujo guardado no corresponde al diseño actual ({str(error).rstrip('.')}). "
                    f"Se abrió un dibujo nuevo; el anterior quedó en {backup.name}."
                ]
        if loaded:
            stimulus = {
                "clock": loaded["clock"], "period": ide.fs_to_time(loaded["period_fs"]),
                "cycles": loaded["cycles"], "inputs": loaded["inputs"],
            }
        else:
            clock = next((port["name"] for port in inputs if port["width"] == 1 and looks_like_clock(port["name"])), None)
            cycles = 16
            stimulus = {
                "clock": clock, "period": "20ns", "cycles": cycles,
                "inputs": {port["name"]: ["0" * port["width"]] * cycles for port in inputs if port["name"] != clock},
            }
        return {
            "ok": True, "top": config["top"], "project": str(self.project), "ports": ports,
            "stimulus": stimulus, "stimulus_file": str(stimulus_file),
            "stimulus_exists": stimulus_file.is_file(), "warnings": warnings,
        }

    def stimulus_text(self, config: dict, stimulus: dict) -> str:
        """Contenido del archivo de estímulos para lo que mandó la página."""
        widths = {port["name"].lower(): port["width"] for port in self.ports}
        inputs = {}
        for name, cells in (stimulus.get("inputs") or {}).items():
            cells = [str(cell) for cell in cells]
            inputs[name] = "".join(cells) if widths.get(str(name).lower()) == 1 else cells
        data = {
            "version": 1, "top": config["top"], "clock": stimulus.get("clock") or None,
            "period": str(stimulus.get("period", "")).replace(" ", ""), "cycles": stimulus.get("cycles"),
            "inputs": inputs,
        }
        return json.dumps(data, indent=1, ensure_ascii=False) + "\n"

    def save(self, stimulus: dict) -> Path:
        """Valida los estímulos contra los puertos conocidos y los guarda junto al proyecto."""
        ide = self.ide
        config, base = ide.load_project(str(self.project))
        text = self.stimulus_text(config, stimulus)
        target = self.stimulus_file(config, base)
        draft = target.with_name(target.name + ".tmp")
        draft.write_text(text, encoding="utf-8")
        try:
            if self.ports:
                ide.load_stimulus(draft, [port for port in self.ports if port["supported"]])
            draft.replace(target)
        finally:
            draft.unlink(missing_ok=True)
        self.link_project(config, base, target)
        return target

    def simulate(self, stimulus: dict, persist: bool = True) -> dict:
        """Simula lo dibujado. Con persist lo guarda antes junto al proyecto.

        Sin persist (la simulación automática al abrir un dibujo que todavía no
        existe) los estímulos van a la carpeta de trabajo: abrir el editor y
        cerrarlo sin dibujar no deja un archivo en la carpeta del alumno.
        """
        ide = self.ide
        if persist:
            self.save(stimulus)
        config, base = ide.load_project(str(self.project))
        output = self.scratch(config["name"], "simulacion")
        if not persist:
            draft = output / "sin_guardar.estimulos.json"
            draft.write_text(self.stimulus_text(config, stimulus), encoding="utf-8")
            config["simulation"] = {**config.get("simulation", {}), "stimulus": str(draft)}
        runner = ide.Runner(output / "execution.log")
        try:
            drawn = ide.with_drawn_simulation(runner, config, base, output)
            simulation = drawn["simulation"]
            simulation["vcd_file"] = "ondas.vcd"
            wave = ide.simulate_vhdl(runner, drawn, base, output)
            runner.write("SIMULACIÓN APROBADA.")
            tb_file = Path(simulation["sources"][0])
            end_fs = ide.time_to_fs(simulation["stop_time"])
        except ide.IdeError as error:
            runner.close()
            return {"ok": False, "error": str(error), "log": self.read_log(output)}
        finally:
            runner.close()
        self.last_wave, self.last_end_fs, self.last_tb_top = wave, end_fs, simulation["top"]
        return {
            "ok": True, "end_fs": end_fs, "waves": vcd_top_changes(output / "ondas.vcd"),
            "testbench": tb_file.read_text(encoding="ascii", errors="replace"),
            "log": self.read_log(output),
        }

    def view(self) -> dict:
        """Abre la última simulación en el visor externo, con las señales internas."""
        ide = self.ide
        if not self.last_wave or not self.last_wave.is_file():
            return {"ok": False, "error": "Todavía no hay una simulación para abrir."}
        if not (ide.exe("surfer", required=False) or ide.exe("gtkwave", required=False)):
            return {"ok": False, "error": f"No hay un visor instalado. La forma de onda está en: {self.last_wave}"}
        wave, end_fs, tb_top = self.last_wave, self.last_end_fs, self.last_tb_top

        def run() -> None:
            runner = ide.Runner(wave.parent / "visor.log")
            runner.sim_end_fs = end_fs
            try:
                ide.open_wave(runner, wave, tb_top)
            except (ide.IdeError, OSError) as error:
                print(f"No se pudo abrir el visor: {error}")
            finally:
                runner.close()

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}


def serve(ide, project: str, open_browser: bool = True, port: int = 0) -> None:
    web_root = ide.ROOT / "web"
    for filename, _ in WEB_FILES.values():
        if not (web_root / filename).is_file():
            raise ide.IdeError(f"La carpeta está incompleta. Falta web/{filename}")
    editor = Editor(ide, project)
    ide.load_project(str(editor.project))
    token = secrets.token_urlsafe(16)
    life = {"last_ping": time.monotonic(), "closing_since": None, "stop": False}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args) -> None:
            pass

        def reply(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def reply_json(self, data: dict, status: int = 200) -> None:
            self.reply(json.dumps(data).encode("utf-8"), "application/json; charset=utf-8", status)

        def authorized(self, query: dict) -> bool:
            given = self.headers.get("X-Token") or (query.get("token") or [""])[0]
            return secrets.compare_digest(given, token)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path in WEB_FILES:
                filename, content_type = WEB_FILES[url.path]
                self.reply((web_root / filename).read_bytes(), content_type)
            elif url.path == "/api/state":
                if not self.authorized(query):
                    self.reply_json({"ok": False, "error": "Sesión no válida."}, 403)
                    return
                self.run(editor.state)
            else:
                self.reply(b"No encontrado", "text/plain; charset=utf-8", 404)

        def do_POST(self) -> None:
            url = urlsplit(self.path)
            if not self.authorized(parse_qs(url.query)):
                self.reply_json({"ok": False, "error": "Sesión no válida."}, 403)
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except (ValueError, UnicodeDecodeError):
                body = {}
            if not isinstance(body, dict):
                body = {}
            if url.path == "/api/ping":
                life["last_ping"], life["closing_since"] = time.monotonic(), None
                self.reply_json({"ok": True})
            elif url.path == "/api/bye":
                life["closing_since"] = time.monotonic()
                self.reply_json({"ok": True})
            elif url.path == "/api/close":
                life["stop"] = True
                self.reply_json({"ok": True})
            elif url.path == "/api/save":
                self.run(lambda: {"ok": True, "file": str(editor.save(body.get("stimulus") or {}))})
            elif url.path == "/api/simulate":
                self.run(lambda: editor.simulate(body.get("stimulus") or {}, body.get("persist") is not False))
            elif url.path == "/api/view":
                self.run(editor.view)
            else:
                self.reply_json({"ok": False, "error": "Pedido desconocido."}, 404)

        def run(self, action) -> None:
            # Un pedido nuevo desarma el cierre: al recargar la página (F5) el
            # aviso de salida llega antes que el pedido de la página nueva.
            life["last_ping"], life["closing_since"] = time.monotonic(), None
            try:
                with editor.lock:
                    result = action()
            except (ide.IdeError, OSError, ValueError) as error:
                result = {"ok": False, "error": str(error)}
            life["last_ping"] = time.monotonic()
            self.reply_json(result)

    class Server(ThreadingHTTPServer):
        def shutdown_request(self, request) -> None:
            # El Python de OSS CAD Suite para Windows trae sockets sin el
            # método shutdown: sin esto, cada pedido termina con un error en
            # la consola y la conexión queda sin cerrar.
            try:
                request.shutdown(socket.SHUT_WR)
            except (OSError, AttributeError):
                pass
            self.close_request(request)

    server = Server(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    print("\n== Dibujar entradas ==")
    print(f"Página del editor: {url}")
    print("Dibuje las entradas en el navegador. Al terminar, use «Guardar y cerrar» en la página.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if open_browser:
        try:
            if not webbrowser.open(url):
                print("No se pudo abrir el navegador: copie la dirección de arriba y péguela en el navegador.")
        except (OSError, webbrowser.Error):
            print("No se pudo abrir el navegador: copie la dirección de arriba y péguela en el navegador.")
    try:
        while not life["stop"]:
            time.sleep(0.25)
            now = time.monotonic()
            if life["closing_since"] is not None and now - life["closing_since"] > CLOSE_GRACE_S:
                print("La página se cerró.")
                break
            if now - life["last_ping"] > SILENCE_LIMIT_S:
                print("La página dejó de responder; se cierra el editor.")
                break
    except KeyboardInterrupt:
        print("\nEditor interrumpido.")
    finally:
        with editor.lock:
            server.shutdown()
            server.server_close()
    print("Editor cerrado.")
