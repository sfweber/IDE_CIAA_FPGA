param(
 [Parameter(Mandatory=$true)][string]$Root,
 [string]$Python,
 [string]$ProjectFile,
 [string]$LastAction,
 [int]$LastExitCode=-1,
 [switch]$ValidateOnly
)

# Asistente de ventana unica. Muestra todos los datos del proyecto, lo guarda
# junto al archivo del top-level y devuelve la accion elegida:
#   [pscustomobject]@{Action='simulate'|'build'|'program'|'draw'|'testbench'|'vwf'|'exit'; ProjectFile; RunProject; Bitstream; Testbench; VwfFile}
# 'draw' abre el editor de entradas dibujadas (pagina local en el navegador).
# 'testbench' escribe en Testbench el testbench VHDL equivalente al dibujo.
# 'vwf' escribe en Testbench el testbench VHDL equivalente al archivo VwfFile de Quartus.
# RunProject es el proyecto a ejecutar: el guardado, salvo en la simulacion Verilog
# de un testbench sin $dumpfile, donde es uno derivado dentro de build\.
# No ejecuta las herramientas: eso lo hace bootstrap.ps1, con la salida a la vista.
#
# Este archivo se mantiene en ASCII: Windows PowerShell 5.1 lee los .ps1 sin BOM
# como ANSI. Los textos con tildes estan en asistente.xaml (Window.Resources).

$ErrorActionPreference='Stop'
if([Threading.Thread]::CurrentThread.GetApartmentState() -ne [Threading.ApartmentState]::STA){
 throw 'El asistente necesita PowerShell en modo STA. Ejecute powershell.exe con la opcion -STA.'
}
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

$namePattern='^[A-Za-z_][A-Za-z0-9_]*$'
$timePattern='^\d+(\.\d+)?(fs|ps|ns|us|ms|sec|min|hr)$'

# ---------------------------------------------------------------- deteccion de top

function Get-UnitPattern([string]$Language){
 if($Language -eq 'vhdl'){return '(?im)^\s*entity\s+([a-z][a-z0-9_]*)\s+is\b'}
 return '(?im)^\s*module\s+([a-z_][a-z0-9_$]*)\b'
}

function Get-UnitNames([string[]]$Files,[string]$Language){
 $names=New-Object System.Collections.Generic.List[string]
 $pattern=Get-UnitPattern $Language
 foreach($file in $Files){
  foreach($match in [regex]::Matches([IO.File]::ReadAllText($file),$pattern)){
   $name=$match.Groups[1].Value
   if(!($names | Where-Object {$_ -ieq $name})){[void]$names.Add($name)}
  }
 }
 return $names.ToArray()
}

function Find-Top([string[]]$Files,[string]$Preferred,[string]$Language){
 $names=New-Object System.Collections.Generic.List[string]
 $referenced=New-Object System.Collections.Generic.List[string]
 $pattern=Get-UnitPattern $Language
 foreach($file in $Files){
  $text=[IO.File]::ReadAllText($file)
  foreach($match in [regex]::Matches($text,$pattern)){
   [void]$names.Add($match.Groups[1].Value)
  }
  if($Language -eq 'vhdl'){
   foreach($match in [regex]::Matches($text,'(?im)\bentity\s+work\.([a-z][a-z0-9_]*)\b')){
    [void]$referenced.Add($match.Groups[1].Value)
   }
  }
 }
 if($Language -eq 'vhdl'){
  $topCandidates=@($names | Where-Object {$name=$_;!($referenced | Where-Object {$_ -ieq $name})})
  $preferredCandidate=@($topCandidates | Where-Object {$_ -ieq $Preferred} | Select-Object -First 1)
  if($preferredCandidate.Count){return $preferredCandidate[0]}
  if($topCandidates.Count -eq 1){return $topCandidates[0]}
  if($topCandidates.Count){return $topCandidates[$topCandidates.Count-1]}
 }
 $same=@($names | Where-Object {$_ -ieq $Preferred} | Select-Object -First 1)
 if($same.Count){return $same[0]}
 if($names.Count){return $names[$names.Count-1]}
 return $Preferred
}

function Find-TopSource([string[]]$Files,[string]$Top,[string]$Language){
 $escaped=[regex]::Escape($Top)
 $pattern=if($Language -eq 'vhdl'){"(?im)^\s*entity\s+$escaped\s+is\b"}else{"(?im)^\s*module\s+(?:automatic\s+)?$escaped\b"}
 foreach($file in $Files){
  if([regex]::IsMatch([IO.File]::ReadAllText($file),$pattern)){return $file}
 }
 return $Files[0]
}

# ---------------------------------------------------------------- rutas

function Get-RelativePath([string]$BaseDir,[string]$Path){
 $base=$BaseDir.TrimEnd('\')
 $target=$Path.TrimEnd('\')
 if($base -ieq $target){return '.'}
 $b=@($base.Split('\'))
 $p=@($target.Split('\'))
 if($b[0] -ine $p[0]){return $Path}
 $i=0
 while($i -lt $b.Count -and $i -lt ($p.Count-1) -and $b[$i] -ieq $p[$i]){$i++}
 $parts=New-Object System.Collections.Generic.List[string]
 for($k=$i;$k -lt $b.Count;$k++){[void]$parts.Add('..')}
 for($k=$i;$k -lt $p.Count;$k++){[void]$parts.Add($p[$k])}
 return ($parts -join '/')
}

function Resolve-ProjectPath([string]$BaseDir,[string]$Value){
 return [IO.Path]::GetFullPath([IO.Path]::Combine($BaseDir,$Value))
}

function Test-File([string]$Path){
 return [bool]($Path -and (Test-Path -LiteralPath $Path -PathType Leaf))
}

# Nombre del archivo de ondas que el propio testbench Verilog declara, si lo hace.
function Get-DumpFile([string[]]$Files){
 foreach($file in $Files){
  if(Test-File $file){
   $match=[regex]::Match([IO.File]::ReadAllText($file),'\$dumpfile\s*\(\s*"([^"]+)"')
   if($match.Success){return $match.Groups[1].Value}
  }
 }
 return $null
}

# ---------------------------------------------------------------- ventana

$xamlFile=Join-Path $PSScriptRoot 'asistente.xaml'
if(!(Test-File $xamlFile)){throw "La carpeta esta incompleta. Falta $xamlFile"}
$window=[Windows.Markup.XamlReader]::Parse([IO.File]::ReadAllText($xamlFile,[Text.Encoding]::UTF8))

$ui=@{Window=$window}
$controlNames=@(
 'LanguageVhdl','LanguageVerilog','SourcesList','AddSource','RemoveSource','TopLabel','TopCombo',
 'TestList','AddTest','RemoveTest','ImportVwf','TbTopLabel','TbTopCombo','StopTime','StimulusText','DrawInputs','ToTestbench',
 'PcfPath','BrowsePcf','ClearPcf',
 'OpenProject','NewProject','ExitMenu','Simulate','Build','Program',
 'StatusText','HintText','ProjectPathText'
)
foreach($controlName in $controlNames){
 $control=$window.FindName($controlName)
 if(!$control){throw "asistente.xaml no define el control $controlName."}
 $ui[$controlName]=$control
}

$defaultDevice=[ordered]@{nextpnr_device='hx8k';package='tq144:4k';frequency_mhz=12}
$defaultProgrammer=[ordered]@{vid='0403';pid='6010';index=0;interface='A'}
$state=@{
 Loading=$false
 ForceStimulus=$false
 LastDir=$null
 Device=$defaultDevice
 Programmer=$defaultProgrammer
 VwfFile=$null
 Result=[pscustomobject]@{Action='exit';ProjectFile=$null;RunProject=$null;Bitstream=$null;Testbench=$null;VwfFile=$null}
}
$pointerFile=Join-Path $Root 'ultimo_proyecto.txt'
$utf8=New-Object System.Text.UTF8Encoding($false)

function T([string]$Key){return [string]$ui.Window.FindResource($Key)}

function Set-Status([string]$Text,[string]$Kind){
 $ui.StatusText.Text=$Text
 $ui.StatusText.Visibility=if($Text){'Visible'}else{'Collapsed'}
 $ui.StatusText.Foreground=switch($Kind){
  'error' {[Windows.Media.Brushes]::Firebrick}
  'ok'    {[Windows.Media.Brushes]::DarkGreen}
  default {[Windows.Media.Brushes]::Black}
 }
}

function Get-Language{
 if($ui.LanguageVerilog.IsChecked){return 'verilog'}
 return 'vhdl'
}

function Get-ListPaths($List){
 return @($List.Items | ForEach-Object {[string]$_})
}

function Update-TopCombo($Combo,[string[]]$Files,[string]$Language){
 $existing=@($Files | Where-Object {Test-File $_})
 $names=@()
 if($existing.Count){$names=@(Get-UnitNames $existing $Language)}
 $current=([string]$Combo.Text).Trim()
 $Combo.Items.Clear()
 foreach($name in $names){[void]$Combo.Items.Add($name)}
 if(!$Files.Count){
  $current=''
 } elseif($existing.Count -and (!$current -or !($names | Where-Object {$_ -ieq $current}))){
  $current=Find-Top $existing ([IO.Path]::GetFileNameWithoutExtension($existing[0])) $Language
 }
 $Combo.Text=$current
}

function Update-Tops{
 $language=Get-Language
 Update-TopCombo $ui.TopCombo (Get-ListPaths $ui.SourcesList) $language
 Update-TopCombo $ui.TbTopCombo (Get-ListPaths $ui.TestList) $language
}

function Update-LanguageLabels{
 $vhdl=(Get-Language) -eq 'vhdl'
 $ui.TopLabel.Text=if($vhdl){T 'LblTopVhdl'}else{T 'LblTopVerilog'}
 $ui.TbTopLabel.Text=if($vhdl){T 'LblTbTopVhdl'}else{T 'LblTbTopVerilog'}
 $ui.StopTime.IsEnabled=$vhdl
 $ui.DrawInputs.IsEnabled=$vhdl
 $ui.ToTestbench.IsEnabled=$vhdl
 $ui.ImportVwf.IsEnabled=$vhdl
}

# Arma el contenido del proyecto a partir de lo que muestra la ventana.
# Devuelve $null si todavia no se puede saber donde guardarlo.
function Get-Model{
 $language=Get-Language
 $sources=@(Get-ListPaths $ui.SourcesList)
 $top=([string]$ui.TopCombo.Text).Trim()
 if(!$sources.Count -or $top -notmatch $namePattern){return $null}
 $existing=@($sources | Where-Object {Test-File $_})
 if(!$existing.Count){return $null}
 $dir=Split-Path -Parent (Find-TopSource $existing $top $language)
 $tests=@(Get-ListPaths $ui.TestList)
 $tbTop=([string]$ui.TbTopCombo.Text).Trim()
 $pcf=([string]$ui.PcfPath.Text).Trim()
 $stopTime=([string]$ui.StopTime.Text).Trim()
 $waveFile=$null
 if($language -eq 'verilog'){$waveFile=Get-DumpFile $tests}
 # Entradas dibujadas: un archivo junto al fuente del top. El proyecto solo lo
 # nombra para abrir el editor o pasar el dibujo a testbench (ForceStimulus).
 # Simular usa siempre el testbench cargado.
 $stimulusName=$top+'.estimulos.json'
 $stimulusFile=Join-Path $dir $stimulusName
 $drawnTop=$top+'_tb_dibujado'
 $drawnTestbench=Join-Path $dir ($drawnTop+'.vhd')
 $vwfTop=$top+'_tb_vwf'
 $vwfTestbench=Join-Path $dir ($vwfTop+'.vhd')
 $useStimulus=($language -eq 'vhdl') -and $state.ForceStimulus

 $project=[ordered]@{
  name=$top
  language=$language
  top=$top
  sources=@($sources | ForEach-Object {Get-RelativePath $dir $_})
  include_dirs=@($sources | ForEach-Object {Get-RelativePath $dir (Split-Path -Parent $_)} | Select-Object -Unique)
 }
 if($pcf){$project['pcf']=Get-RelativePath $dir $pcf}
 $project['results_dir']='.'
 $project['results_overwrite']=$true
 $project['show_synthesis_report']=$true
 $project['ask_program_after_synthesis']=$false
 $project['device']=$state.Device
 $project['programmer']=$state.Programmer
 $project['simulation']=[ordered]@{
  enabled=[bool]$tests.Count
  sources=@($tests | ForEach-Object {Get-RelativePath $dir $_})
  top=if($tbTop){$tbTop}else{$null}
  stop_time=$stopTime
  wave_file=$waveFile
  open_viewer=$true
 }
 if($useStimulus){$project['simulation']['stimulus']=$stimulusName}
 return [pscustomobject]@{
  StimulusFile=$stimulusFile
  DrawnTop=$drawnTop
  DrawnTestbench=$drawnTestbench
  VwfTop=$vwfTop
  VwfTestbench=$vwfTestbench
  Language=$language
  Top=$top
  Tests=$tests
  TbTop=$tbTop
  WaveFile=$waveFile
  Dir=$dir
  File=Join-Path $dir ($top+'.proyecto.json')
  Bitstream=Join-Path $dir ($top+'.bin')
  Json=($project | ConvertTo-Json -Depth 8)
  Sources=$sources
  Pcf=$pcf
 }
}

function Test-Dirty($Model){
 if(!(Test-File $Model.File)){return $true}
 return [IO.File]::ReadAllText($Model.File,$utf8) -cne $Model.Json
}

function Save-Pointer([string]$File){
 try {[IO.File]::WriteAllText($pointerFile,$File,$utf8)} catch {}
}

function Save-Model($Model){
 if(Test-Dirty $Model){[IO.File]::WriteAllText($Model.File,$Model.Json,$utf8)}
 Save-Pointer $Model.File
}

# Lo que define al bitstream: lenguaje, top, fuentes, PCF y dispositivo. El
# testbench, la duracion de la simulacion y el dibujo no entran.
function Get-BuildKey([string]$Json){
 $data=$Json | ConvertFrom-Json
 return ($data | Select-Object language,top,sources,include_dirs,pcf,device | ConvertTo-Json -Depth 8 -Compress)
}

# Registro de con que datos se compilo cada proyecto. Vive en build\ del programa,
# no en la carpeta del alumno.
function Get-BuildKeyFile($Model){
 $sha=[Security.Cryptography.SHA256]::Create()
 try {
  $bytes=$sha.ComputeHash($utf8.GetBytes($Model.File.ToLowerInvariant()))
 } finally {
  $sha.Dispose()
 }
 $name=([BitConverter]::ToString($bytes)).Replace('-','').Substring(0,16)
 return Join-Path $Root ('build\asistente\compilado_'+$name+'.txt')
}

function Save-BuildKey($Model){
 try {
  $file=Get-BuildKeyFile $Model
  New-Item -ItemType Directory -Path (Split-Path -Parent $file) -Force | Out-Null
  [IO.File]::WriteAllText($file,(Get-BuildKey $Model.Json),$utf8)
 } catch {}
}

# El bitstream esta al dia si es mas nuevo que los fuentes y el PCF y se compilo
# con los mismos datos de compilacion que muestra la ventana. Cambiar el
# testbench, la duracion o el dibujo no lo desactualiza. Si no hay registro de
# la compilacion (bitstream hecho por consola o con una version anterior), vale
# la regla anterior: mas nuevo que el archivo de proyecto y sin cambios sin guardar.
function Test-BitstreamFresh($Model){
 if(!$Model -or !$Model.Pcf -or !(Test-File $Model.Bitstream)){return $false}
 $stamp=(Get-Item -LiteralPath $Model.Bitstream).LastWriteTimeUtc
 $dependencies=@($Model.Sources)+@($Model.Pcf)
 $keyFile=Get-BuildKeyFile $Model
 if(Test-File $keyFile){
  if([IO.File]::ReadAllText($keyFile,$utf8) -cne (Get-BuildKey $Model.Json)){return $false}
 } else {
  if(Test-Dirty $Model){return $false}
  $dependencies+=@($Model.File)
 }
 foreach($dependency in $dependencies){
  if(!(Test-File $dependency)){return $false}
  if((Get-Item -LiteralPath $dependency).LastWriteTimeUtc -gt $stamp){return $false}
 }
 return $true
}

function Get-Sha256([string]$File){
 $sha=[Security.Cryptography.SHA256]::Create()
 try {
  $bytes=$sha.ComputeHash([IO.File]::ReadAllBytes($File))
 } finally {
  $sha.Dispose()
 }
 return ([BitConverter]::ToString($bytes)).Replace('-','').ToLowerInvariant()
}

# Valor de una linea "-- clave: valor" del encabezado del testbench generado.
function Get-TestbenchMark([string]$File,[string]$Key){
 $prefix='-- '+$Key+': '
 foreach($line in @([IO.File]::ReadAllLines($File) | Select-Object -First 10)){
  if($line.StartsWith($prefix)){return $line.Substring($prefix.Length).Trim()}
 }
 return ''
}

# Relacion entre el dibujo y su testbench: texto y color para la ventana.
function Get-StimulusNote($Model){
 $gray=New-Object Windows.Media.SolidColorBrush ([Windows.Media.Color]::FromRgb(96,96,96))
 if($Model.Language -ne 'vhdl'){return @((T 'StimulusVerilog'),$gray)}
 if(!(Test-File $Model.StimulusFile)){return @((T 'StimulusNone'),$gray)}
 $stimulusLeaf=Split-Path -Leaf $Model.StimulusFile
 $testbenchLeaf=Split-Path -Leaf $Model.DrawnTestbench
 if(!(Test-File $Model.DrawnTestbench)){return @(((T 'StimulusPending') -f $stimulusLeaf),[Windows.Media.Brushes]::Firebrick)}
 $mark=Get-TestbenchMark $Model.DrawnTestbench 'dibujo'
 if($mark -ne (Get-Sha256 $Model.StimulusFile)){return @(((T 'StimulusStale') -f $stimulusLeaf,$testbenchLeaf),[Windows.Media.Brushes]::Firebrick)}
 $loaded=@($Model.Tests | Where-Object {$_ -ieq $Model.DrawnTestbench})
 # Verde solo si ademas la entidad elegida es la del testbench generado.
 if($loaded.Count -and $Model.TbTop -ieq $Model.DrawnTop){return @(((T 'StimulusCurrent') -f $stimulusLeaf,$testbenchLeaf),[Windows.Media.Brushes]::DarkGreen)}
 # Con el testbench de un VWF elegido, que el dibujo no sea el cargado no es un problema.
 $otherColor=if($Model.TbTop -ieq $Model.VwfTop){$gray}else{[Windows.Media.Brushes]::Firebrick}
 return @(((T 'StimulusOther') -f $stimulusLeaf,$testbenchLeaf),$otherColor)
}

# Carga en la seccion 2 un testbench generado (a partir del dibujo o de un VWF)
# y lo deja elegido, con su duracion.
function Use-GeneratedTestbench([string]$File,[string]$Entity){
 if(!(Test-File $File)){return}
 $state.Loading=$true
 try {
  # Se agrega a la lista sin quitar lo que el alumno ya habia cargado.
  if(!(@(Get-ListPaths $ui.TestList) | Where-Object {$_ -ieq $File})){
   [void]$ui.TestList.Items.Add($File)
  }
  Update-Tops
  $ui.TbTopCombo.Text=$Entity
  $duration=Get-TestbenchMark $File 'duracion'
  if($duration -match $timePattern){$ui.StopTime.Text=$duration}
 } finally {
  $state.Loading=$false
 }
 $model=Get-Model
 if($model){Save-Model $model}
}

function Update-State{
 try {
  $model=Get-Model
  if(!$model){
   $ui.ProjectPathText.Text=T 'ProjectNone'
   $ui.Program.IsEnabled=$false
   $ui.HintText.Text=T 'HintStart'
   $ui.StimulusText.Text=if((Get-Language) -eq 'vhdl'){T 'StimulusNone'}else{T 'StimulusVerilog'}
   return
  }
  $note=@(Get-StimulusNote $model)
  $ui.StimulusText.Text=[string]$note[0]
  $ui.StimulusText.Foreground=$note[1]
  $ui.ProjectPathText.Text=if(Test-Dirty $model){(T 'ProjectPending') -f $model.File}else{(T 'ProjectSaved') -f $model.File}
  $fresh=Test-BitstreamFresh $model
  $ui.Program.IsEnabled=$fresh
  $ui.HintText.Text=if($fresh){T 'HintProgramReady'}elseif($model.Pcf){T 'HintProgramStale'}else{T 'HintReady'}
 } catch {
  $ui.Program.IsEnabled=$false
 }
}

function Clear-Form{
 $ui.LanguageVhdl.IsChecked=$true
 $ui.SourcesList.Items.Clear()
 $ui.TestList.Items.Clear()
 $ui.TopCombo.Items.Clear();$ui.TopCombo.Text=''
 $ui.TbTopCombo.Items.Clear();$ui.TbTopCombo.Text=''
 $ui.StopTime.Text='10ms'
 $ui.PcfPath.Text=''
 $state.Device=$defaultDevice
 $state.Programmer=$defaultProgrammer
}

function Import-Project([string]$File){
 $full=[IO.Path]::GetFullPath($File)
 $data=[IO.File]::ReadAllText($full) | ConvertFrom-Json
 $dir=Split-Path -Parent $full
 $state.Loading=$true
 try {
  Clear-Form
  if([string]$data.language -eq 'verilog'){$ui.LanguageVerilog.IsChecked=$true}
  foreach($value in @($data.sources)){
   if($value){[void]$ui.SourcesList.Items.Add((Resolve-ProjectPath $dir ([string]$value)))}
  }
  if($data.pcf){$ui.PcfPath.Text=Resolve-ProjectPath $dir ([string]$data.pcf)}
  if($data.device){$state.Device=$data.device}
  if($data.programmer){$state.Programmer=$data.programmer}
  $simulation=$data.simulation
  if($simulation){
   foreach($value in @($simulation.sources)){
    if($value){[void]$ui.TestList.Items.Add((Resolve-ProjectPath $dir ([string]$value)))}
   }
   if($simulation.stop_time){$ui.StopTime.Text=[string]$simulation.stop_time}
  }
  Update-LanguageLabels
  Update-Tops
  if($data.top){$ui.TopCombo.Text=[string]$data.top}
  if($simulation -and $simulation.top){$ui.TbTopCombo.Text=[string]$simulation.top}
  $state.LastDir=$dir
 } finally {
  $state.Loading=$false
 }
 Save-Pointer $full
}

function Add-Files($List,[string]$Filter,[string]$Title){
 $dialog=New-Object Microsoft.Win32.OpenFileDialog
 $dialog.Filter=$Filter
 $dialog.Title=$Title
 $dialog.Multiselect=$true
 if($state.LastDir -and (Test-Path -LiteralPath $state.LastDir -PathType Container)){$dialog.InitialDirectory=$state.LastDir}
 if($dialog.ShowDialog($ui.Window) -ne $true){return}
 $present=@(Get-ListPaths $List)
 foreach($file in $dialog.FileNames){
  if(!($present | Where-Object {$_ -ieq $file})){[void]$List.Items.Add([string]$file)}
 }
 $state.LastDir=Split-Path -Parent $dialog.FileNames[0]
}

function Remove-Selected($List){
 foreach($item in @($List.SelectedItems)){$List.Items.Remove($item)}
}

function Get-SourceFilter{
 if((Get-Language) -eq 'vhdl'){return T 'FilterVhdl'}
 return T 'FilterVerilog'
}

# Devuelve el primer dato que falta para la accion, o $null si esta todo.
function Get-ValidationError([string]$Action){
 $sources=@(Get-ListPaths $ui.SourcesList)
 if(!$sources.Count){return T 'ErrNoSources'}
 foreach($file in $sources){if(!(Test-File $file)){return (T 'ErrMissingFile') -f $file}}
 if(([string]$ui.TopCombo.Text).Trim() -notmatch $namePattern){return T 'ErrTop'}
 if($Action -eq 'draw' -or $Action -eq 'testbench'){
  if((Get-Language) -ne 'vhdl'){return T 'ErrDrawVhdl'}
  if($Action -eq 'testbench'){
   $drawn=Get-Model
   if(!$drawn -or !(Test-File $drawn.StimulusFile)){return T 'ErrNoDrawing'}
  }
  return $null
 }
 if($Action -eq 'vwf'){
  if((Get-Language) -ne 'vhdl'){return T 'ErrVwfVhdl'}
  return $null
 }
 if($Action -eq 'simulate'){
  $tests=@(Get-ListPaths $ui.TestList)
  if(!$tests.Count){return T 'ErrNoTest'}
  foreach($file in $tests){if(!(Test-File $file)){return (T 'ErrMissingFile') -f $file}}
  if(([string]$ui.TbTopCombo.Text).Trim() -notmatch $namePattern){return T 'ErrTbTop'}
  if((Get-Language) -eq 'vhdl' -and ([string]$ui.StopTime.Text).Trim() -notmatch $timePattern){return T 'ErrStopTime'}
 } else {
  $pcf=([string]$ui.PcfPath.Text).Trim()
  if(!$pcf){return T 'ErrNoPcf'}
  if(!(Test-File $pcf)){return (T 'ErrMissingFile') -f $pcf}
 }
 return $null
}

# Un testbench Verilog sin $dumpfile no genera ondas. Para ese caso se arma, dentro
# de build\, un proyecto derivado con un modulo envoltorio que las vuelca. Nada de
# esto se escribe en la carpeta del alumno.
function New-VerilogRunProject($Model){
 $runDir=Join-Path $Root 'build\asistente'
 New-Item -ItemType Directory -Path $runDir -Force | Out-Null
 $wrapper=Join-Path $runDir 'ciaa_testbench_automatico.sv'
 $wrapperText="module ciaa_testbench_automatico;`r`n  $($Model.TbTop) testbench();`r`n  initial begin`r`n    `$dumpfile(`"simulacion.vcd`");`r`n    `$dumpvars(0, testbench);`r`n  end`r`nendmodule`r`n"
 [IO.File]::WriteAllText($wrapper,$wrapperText,$utf8)
 $project=[ordered]@{
  name=($Model.Top+'_simulacion')
  language='verilog'
  top=$Model.Top
  sources=@($Model.Sources)
  include_dirs=@($Model.Sources | ForEach-Object {Split-Path -Parent $_} | Select-Object -Unique)
  simulation=[ordered]@{
   enabled=$true
   sources=@($Model.Tests)+@($wrapper)
   top='ciaa_testbench_automatico'
   wave_file='simulacion.vcd'
   open_viewer=$true
  }
 }
 $file=Join-Path $runDir 'project_simulation.json'
 [IO.File]::WriteAllText($file,($project | ConvertTo-Json -Depth 8),$utf8)
 return $file
}

function Start-Action([string]$Action){
 $problem=Get-ValidationError $Action
 if($problem){Set-Status $problem 'error';return}
 $state.ForceStimulus=($Action -eq 'draw' -or $Action -eq 'testbench')
 try {
  $model=Get-Model
  if(!$model){Set-Status (T 'ErrTop') 'error';return}
  Save-Model $model
 } finally {
  $state.ForceStimulus=$false
 }
 if($Action -eq 'program' -and !(Test-BitstreamFresh $model)){
  Update-State
  Set-Status (T 'HintProgramStale') 'error'
  return
 }
 $runProject=$model.File
 if($Action -eq 'simulate' -and $model.Language -eq 'verilog' -and !$model.WaveFile){
  $runProject=New-VerilogRunProject $model
 }
 $testbench=if($Action -eq 'vwf'){$model.VwfTestbench}else{$model.DrawnTestbench}
 $state.Result=[pscustomobject]@{Action=$Action;ProjectFile=$model.File;RunProject=$runProject;Bitstream=$model.Bitstream;Testbench=$testbench;VwfFile=$state.VwfFile}
 $ui.Window.Close()
}

# Un error dentro de un manejador de eventos no debe cerrar la ventana.
function Invoke-Handler([scriptblock]$Body){
 try {& $Body} catch {Set-Status ((T 'ErrGeneric') -f $_.Exception.Message) 'error'}
}

function Update-AfterEdit{
 if($state.Loading){return}
 Update-Tops
 Update-State
}

# ---------------------------------------------------------------- eventos

$languageChanged={Invoke-Handler {if(!$state.Loading){Update-LanguageLabels;Update-Tops;Update-State}}}
$ui.LanguageVhdl.Add_Checked($languageChanged)
$ui.LanguageVerilog.Add_Checked($languageChanged)

$ui.AddSource.Add_Click({Invoke-Handler {Add-Files $ui.SourcesList (Get-SourceFilter) (T 'DlgSources');Update-AfterEdit}})
$ui.RemoveSource.Add_Click({Invoke-Handler {Remove-Selected $ui.SourcesList;Update-AfterEdit}})
$ui.AddTest.Add_Click({Invoke-Handler {Add-Files $ui.TestList (Get-SourceFilter) (T 'DlgTest');Update-AfterEdit}})
$ui.RemoveTest.Add_Click({Invoke-Handler {Remove-Selected $ui.TestList;Update-AfterEdit}})

$ui.BrowsePcf.Add_Click({Invoke-Handler {
 $dialog=New-Object Microsoft.Win32.OpenFileDialog
 $dialog.Filter=T 'FilterPcf'
 $dialog.Title=T 'DlgPcf'
 if($state.LastDir -and (Test-Path -LiteralPath $state.LastDir -PathType Container)){$dialog.InitialDirectory=$state.LastDir}
 if($dialog.ShowDialog($ui.Window) -eq $true){
  $ui.PcfPath.Text=$dialog.FileName
  Update-State
 }
}})
$ui.ClearPcf.Add_Click({Invoke-Handler {$ui.PcfPath.Text='';Update-State}})

$fieldEdited={Invoke-Handler {if(!$state.Loading){Update-State}}}
$ui.TopCombo.Add_LostFocus($fieldEdited)
$ui.TopCombo.Add_SelectionChanged($fieldEdited)
$ui.TbTopCombo.Add_LostFocus($fieldEdited)
$ui.TbTopCombo.Add_SelectionChanged($fieldEdited)
$ui.StopTime.Add_LostFocus($fieldEdited)

$ui.OpenProject.Add_Click({Invoke-Handler {
 $dialog=New-Object Microsoft.Win32.OpenFileDialog
 $dialog.Filter=T 'FilterProject'
 $dialog.Title=T 'DlgProject'
 if($state.LastDir -and (Test-Path -LiteralPath $state.LastDir -PathType Container)){$dialog.InitialDirectory=$state.LastDir}
 if($dialog.ShowDialog($ui.Window) -eq $true){
  try {
   Import-Project $dialog.FileName
   Set-Status '' 'info'
  } catch {
   Set-Status ((T 'ErrLoad') -f $dialog.FileName,$_.Exception.Message) 'error'
  }
  Update-State
 }
}})
$ui.NewProject.Add_Click({Invoke-Handler {
 $state.Loading=$true
 try {Clear-Form;Update-LanguageLabels} finally {$state.Loading=$false}
 Set-Status '' 'info'
 Update-State
}})

$ui.ExitMenu.Add_Click({$ui.Window.Close()})

$ui.Simulate.Add_Click({Invoke-Handler {Start-Action 'simulate'}})
$ui.DrawInputs.Add_Click({Invoke-Handler {Start-Action 'draw'}})
$ui.ToTestbench.Add_Click({Invoke-Handler {Start-Action 'testbench'}})
$ui.ImportVwf.Add_Click({Invoke-Handler {
 $problem=Get-ValidationError 'vwf'
 if($problem){Set-Status $problem 'error';return}
 $dialog=New-Object Microsoft.Win32.OpenFileDialog
 $dialog.Filter=T 'FilterVwf'
 $dialog.Title=T 'DlgVwf'
 if($state.LastDir -and (Test-Path -LiteralPath $state.LastDir -PathType Container)){$dialog.InitialDirectory=$state.LastDir}
 if($dialog.ShowDialog($ui.Window) -ne $true){return}
 $state.VwfFile=$dialog.FileName
 Start-Action 'vwf'
}})
$ui.Build.Add_Click({Invoke-Handler {Start-Action 'build'}})
$ui.Program.Add_Click({Invoke-Handler {Start-Action 'program'}})

# Al volver del editor, un fuente modificado deja el bitstream desactualizado.
$window.Add_Activated({Invoke-Handler {if(!$state.Loading){Update-State}}})
$window.Add_Loaded({
 $window.Topmost=$true
 [void]$window.Activate()
 $window.Topmost=$false
})
$window.MaxHeight=[Windows.SystemParameters]::WorkArea.Height

# ---------------------------------------------------------------- estado inicial

Set-Status '' 'info'
Update-LanguageLabels

$initial=$ProjectFile
if(!$initial -and (Test-File $pointerFile)){
 $initial=([IO.File]::ReadAllText($pointerFile,$utf8)).Trim()
}
if($initial -and (Test-File $initial)){
 try {
  Import-Project $initial
 } catch {
  Set-Status ((T 'ErrLoad') -f $initial,$_.Exception.Message) 'error'
 }
}

if(($LastAction -eq 'testbench' -or $LastAction -eq 'vwf') -and $LastExitCode -eq 0){
 try {
  $generated=Get-Model
  if($generated){
   if($LastAction -eq 'vwf'){Use-GeneratedTestbench $generated.VwfTestbench $generated.VwfTop}
   else{Use-GeneratedTestbench $generated.DrawnTestbench $generated.DrawnTop}
  }
 } catch {}
}
# Compilacion exitosa: se anota con que datos se hizo el bitstream.
if($LastAction -eq 'build' -and $LastExitCode -eq 0){
 try {
  $built=Get-Model
  if($built){Save-BuildKey $built}
 } catch {}
}
if($LastAction -and $LastExitCode -ge 0){
 $suffix=switch($LastAction){'simulate'{'Simulate'}'build'{'Build'}'program'{'Program'}'draw'{'Draw'}'testbench'{'Testbench'}'vwf'{'Vwf'}default{$null}}
 if($suffix){
  if($LastExitCode -eq 0){Set-Status (T ('Ok'+$suffix)) 'ok'}
  else{Set-Status ((T ('Fail'+$suffix)) -f $LastExitCode) 'error'}
 }
}
Update-State

if($ValidateOnly){
 Write-Output 'VALIDATION_OK'
 return
}

Write-Host (T 'ConsoleOpen') -ForegroundColor Cyan
[void]$window.ShowDialog()
$state.Result
