# Formato de `project.json`

## Campos obligatorios

| Campo | Descripción |
|---|---|
| `name` | Nombre usado para la carpeta de salida. |
| `language` | `verilog` o `vhdl`. |
| `top` | Módulo o entidad superior sintetizable. |
| `sources` | Lista de fuentes sintetizables. No incluir el testbench. |
| `pcf` | Archivo de asignación de pines. |

## Resultados de síntesis

```json
"results_dir": "src",
"show_synthesis_report": true,
"ask_program_after_synthesis": true
```

- `results_dir` es opcional. Copia allí el informe y el bitstream con fecha y hora, sin sobrescribir ejecuciones anteriores.
- `results_overwrite` es opcional y solo tiene efecto junto con `results_dir`. Con `true`, el informe y el bitstream se copian con nombre fijo (`<top>_informe_sintesis.txt` y `<top>.bin`) y cada compilación reemplaza a la anterior. El historial completo queda en `build/`.
- `show_synthesis_report` abre en Windows una ventana con el informe antes de programar la FPGA.
- `ask_program_after_synthesis` agrega a esa ventana las opciones `Programar FPGA` y `No programar`. La placa no se necesita para sintetizar, rutear ni generar el bitstream.
- El asistente interactivo configura automáticamente `results_dir` con la carpeta del archivo que contiene el top level.

## Dispositivo

Para EDU-CIAA-FPGA se utiliza:

```json
"device": {
  "nextpnr_device": "hx8k",
  "package": "tq144:4k",
  "frequency_mhz": 12
}
```

Aunque la FPGA física es HX4K, la base de datos de nextpnr la selecciona como variante `tq144:4k` dentro de `hx8k`.

## Simulación

```json
"simulation": {
  "enabled": true,
  "top": "top_tb",
  "sources": ["sim/top_tb.v"],
  "wave_file": "top.vcd",
  "open_viewer": true
}
```

- `enabled` define el comportamiento predeterminado; el usuario puede cambiarlo desde el menú o la consola.
- `top` es la entidad o módulo del testbench.
- `sources` puede contener varios archivos auxiliares.
- En VHDL, `stop_time` limita la duración y se genera un GHW automáticamente (incluye las señales de tipo enumerado, como el estado de una máquina de estados).
- En Verilog, `wave_file` debe coincidir con el nombre usado por `$dumpfile`.

## Entradas dibujadas (solo VHDL)

En lugar de un testbench escrito, `simulation.stimulus` nombra un archivo de estímulos. El programa lee los puertos del diseño, genera el testbench (`<top>_tb_dibujado`) dentro de la carpeta de salida y lo simula. Si `stimulus` está definido, se usa en lugar de `sources`, `top` y `stop_time`.

```json
"simulation": {
  "enabled": true,
  "stimulus": "contador.estimulos.json",
  "open_viewer": true
}
```

Archivo de estímulos:

```json
{
  "version": 1,
  "top": "contador",
  "clock": "clk",
  "period": "20ns",
  "cycles": 16,
  "inputs": {
    "reset": "10",
    "habilitar": "0111",
    "carga": [3, "1111", 0]
  }
}
```

- Cada posición es un ciclo de duración `period`. `cycles` es la cantidad de ciclos (hasta 1024).
- `clock` es la entrada de reloj, o `null` en un circuito combinacional. El reloj vale 0 al comienzo de cada ciclo, sube a la mitad y baja al final. Las demás entradas cambian al comienzo del ciclo, en el flanco de bajada.
- Una entrada de un bit se escribe como texto de ceros y unos. Un vector se escribe como lista, con cada valor en binario o como número entero.
- Una secuencia más corta que `cycles` mantiene su último valor. Una entrada que el archivo no nombra vale 0. Una entrada del archivo que ya no existe en el diseño se ignora, con un aviso.
- Se admiten puertos `std_logic`, `std_logic_vector`, `unsigned` y `signed`.

Para dibujar: `draw <proyecto>` abre en el navegador una página local (solo en `127.0.0.1`) con una fila por puerto. Las entradas se dibujan con el mouse, las salidas aparecen al simular, y la página guarda el archivo de estímulos junto al proyecto y anota `simulation.stimulus` en él. La consola tiene que quedar abierta mientras se dibuja.

Por consola: `ports <proyecto>` lista los puertos del diseño (`--json <archivo>` los guarda) y `testbench <proyecto> --out <archivo.vhd>` escribe el testbench sin simular.

En el asistente de Windows, «Simular» usa siempre el testbench cargado. El dibujo se convierte en testbench con el botón «Pasar a testbench», que escribe `<top>_tb_dibujado.vhd` junto al fuente (con el comando `testbench`) y lo carga en la sección 2. El encabezado de ese archivo guarda el SHA-256 del archivo de estímulos (`-- dibujo:`), la duración (`-- duracion:`) y una firma del resto del texto (`-- firma:`). Con el primero, la ventana avisa si el dibujo cambió después de convertirlo. Con la firma, si el archivo se modificó a mano, antes de reemplazarlo se guarda una copia con extensión `.bak` (`.bak2`, `.bak3`… si ya hay una). La ventana muestra el dibujo como al día solo si ese archivo está cargado y la entidad elegida es `<top>_tb_dibujado`.

Si el archivo de estímulos ya no corresponde al diseño (por ejemplo, se renombró el reloj o cambió el ancho de una entrada), el editor lo aparta con extensión `.bak` y abre un dibujo nuevo, con un aviso.

Pruebas de esta lógica: `python -B -m unittest discover -s tests -v` y `node tests/test_grilla.js`, desde la raíz del repositorio.

## Importar VWF de Quartus (solo VHDL)

Un archivo VWF (Vector Waveform File) de Quartus se convierte en un testbench VHDL con los mismos tiempos:

```
vwf <proyecto> <archivo.vwf> --out <archivo.vhd>
```

En el asistente de Windows, el botón «Importar VWF…» de la sección 2 pide el archivo, escribe `<top>_tb_vwf.vhd` junto al fuente y lo carga como testbench, con la duración del VWF. El archivo VWF no se modifica ni se copia.

- El testbench tiene un proceso por entrada, con los mismos tramos y las mismas repeticiones que el VWF, sin redondear a ciclos. Un bus se maneja bit por bit, como lo guarda Quartus (`dato[3]`, `dato[2]`…).
- Las entradas se emparejan por nombre con los puertos de entrada del diseño, sin distinguir mayúsculas. Una entrada del VWF que el diseño no tiene se ignora, con un aviso. Una entrada del diseño que el VWF no trae queda sin valor (`'U'`), con un aviso. Si ninguna coincide, la conversión se cancela.
- Se admiten los niveles de `std_logic` (`0`, `1`, `X`, `Z`, `U`, `W`, `L`, `H`, `-`). Las salidas del VWF no se usan.
- El encabezado guarda el SHA-256 del VWF (`-- vwf:`), la duración (`-- duracion:`) y la firma (`-- firma:`), con el mismo uso que en el testbench del dibujo.
- Diferencia con Quartus: Quartus simula el circuito ya sintetizado, donde los registros arrancan en 0; GHDL simula el fuente VHDL, donde una señal sin valor inicial arranca en `'U'`. Las entradas quedan iguales; una salida puede verse en `U` hasta el primer reset.

## Varias fuentes e inclusiones

```json
"sources": [
  "src/top.v",
  "src/uart.v",
  "src/control.v"
],
"include_dirs": ["src", "include"]
```

En VHDL, GHDL calcula el orden de análisis mediante importación y elaboración. En Verilog, todas las fuentes se entregan juntas a Icarus Verilog y Yosys.

## Programador

La configuración predeterminada corresponde al canal A del FT2232H integrado:

```json
"programmer": {
  "vid": "0403",
  "pid": "6010",
  "index": 0,
  "interface": "A"
}
```

No cambie estos valores salvo que esté usando otro programador y haya comprobado su identificación.
