param([Parameter(ValueFromRemainingArguments=$true)][string[]]$IdeArguments)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$tools=Join-Path $root 'tools'
$downloads=Join-Path $root 'downloads'
$offlineBundle=Test-Path -LiteralPath (Join-Path $root 'OFFLINE_BUNDLE') -PathType Leaf
New-Item -ItemType Directory -Path $tools -Force | Out-Null
if(!$offlineBundle){New-Item -ItemType Directory -Path $downloads -Force | Out-Null}

if(-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -eq 'ARM64'){
 throw 'Esta version admite Windows x64 sobre procesadores Intel/AMD.'
}

$suiteVersion='2026-10-28'
$suiteArchive="oss-cad-suite-windows-x64-20261028.tgz"
$suiteUrl="https://github.com/YosysHQ/oss-cad-suite-build/releases/download/$suiteVersion/$suiteArchive"
$suiteSha='EB97AF9E5D0B195E570C6A7EE3D29C005BCC60E343D48CB713EF414E4A39E766'
$suiteLocal=Join-Path $tools 'oss-cad-suite'
$suite=$suiteLocal

function Test-Suite([string]$Path){
 try {
  return @('yosys','nextpnr-ice40','icepack','iceprog','iverilog','vvp') | ForEach-Object {
   Test-Path -LiteralPath (Join-Path $Path "bin\$_.exe") -PathType Leaf -ErrorAction Stop
  } | Where-Object {!$_} | Measure-Object | Select-Object -ExpandProperty Count | ForEach-Object {$_ -eq 0}
 } catch {return $false}
}
function Download-Checked([string]$Url,[string]$Destination,[string]$Sha256){
 if(Test-Path -LiteralPath $Destination -PathType Leaf){
  if((Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash -eq $Sha256){return}
  $firstLine=@(Get-Content -LiteralPath $Destination -TotalCount 1 -ErrorAction SilentlyContinue)
  if($firstLine -match '^version https://git-lfs.github.com/spec/'){
   Write-Host "El archivo $(Split-Path $Destination -Leaf) es solo un puntero de Git LFS. Se descargara el paquete real." -ForegroundColor Yellow
  } else {
   Write-Host "El archivo $(Split-Path $Destination -Leaf) no supera la verificacion SHA-256. Se descargara nuevamente." -ForegroundColor Yellow
  }
  Move-Item -LiteralPath $Destination -Destination ($Destination+'.hash_incorrecto_'+(Get-Date -Format yyyyMMdd_HHmmssfff))
 }
 Write-Host "Descargando $(Split-Path $Destination -Leaf)..." -ForegroundColor Cyan
 $curl=Get-Command curl.exe -ErrorAction SilentlyContinue
 if($curl){& $curl.Source -L --fail --retry 3 --output $Destination $Url; if($LASTEXITCODE -ne 0){throw 'La descarga fallo.'}}
 else {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Destination}
 if((Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash -ne $Sha256){throw "SHA-256 incorrecto: $Destination"}
}
function Test-Ghdl([string]$Path){
 if(!(Test-Path -LiteralPath $Path -PathType Leaf)){return $false}
 try {
  $stream=[IO.File]::OpenRead($Path)
  try {$first=$stream.ReadByte();$second=$stream.ReadByte()} finally {$stream.Dispose()}
  if($first -ne 0x4D -or $second -ne 0x5A){return $false}
  & $Path --version *> $null
  return $LASTEXITCODE -eq 0
 } catch {return $false}
}

if(!(Test-Suite $suiteLocal)){
 if($offlineBundle){throw 'El paquete offline esta incompleto: falta tools\oss-cad-suite o sus ejecutables.'}
 $apioSuite=Join-Path $env:USERPROFILE '.apio\packages\oss-cad-suite'
 if(Test-Suite $apioSuite){
  $suite=$apioSuite
  Write-Host "Se reutilizara OSS CAD Suite de Apio: $suite" -ForegroundColor Green
 } else {
  $archive=Join-Path $downloads $suiteArchive
  Download-Checked $suiteUrl $archive $suiteSha
  $stage=Join-Path $tools ('extraer_oss_'+[guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $stage | Out-Null
  Write-Host 'Extrayendo OSS CAD Suite. Puede tardar varios minutos...' -ForegroundColor Cyan
  & tar.exe -xzf $archive -C $stage
  if($LASTEXITCODE -ne 0){throw 'No se pudo extraer OSS CAD Suite.'}
  $found=@(Get-ChildItem -LiteralPath $stage -Directory -Recurse -Filter 'oss-cad-suite' | Where-Object {Test-Suite $_.FullName} | Select-Object -First 1)
  if(!$found.Count){throw 'El archivo descargado no contiene una OSS CAD Suite valida.'}
  if(Test-Path -LiteralPath $suiteLocal){Move-Item -LiteralPath $suiteLocal -Destination ($suiteLocal+'.anterior_'+(Get-Date -Format yyyyMMdd_HHmmssfff))}
  Move-Item -LiteralPath $found[0].FullName -Destination $suiteLocal
  $suite=$suiteLocal
 }
}

$ghdlVersion='6.0.0'
$ghdlDir=Join-Path $tools "ghdl-$ghdlVersion"
$ghdlExe=Join-Path $ghdlDir 'bin\ghdl.exe'
if(!(Test-Ghdl $ghdlExe)){
 if($offlineBundle){throw 'El paquete offline esta incompleto: falta tools\ghdl-6.0.0\bin\ghdl.exe.'}
 if(Test-Path -LiteralPath $ghdlDir){
  Write-Host 'La copia local de GHDL no es un ejecutable valido. Se reparara automaticamente.' -ForegroundColor Yellow
  Move-Item -LiteralPath $ghdlDir -Destination ($ghdlDir+'.invalido_'+(Get-Date -Format yyyyMMdd_HHmmssfff))
 }
 $name="ghdl-mcode-$ghdlVersion-mingw64.zip"
 $archive=Join-Path $downloads $name
 Download-Checked "https://github.com/ghdl/ghdl/releases/download/v$ghdlVersion/$name" $archive 'C1562B2A4767E34D33159B536B5E36A8A38EBDB6E7672AA9969A4F4AC2CADFFE'
 $stage=Join-Path $tools ('extraer_ghdl_'+[guid]::NewGuid().ToString('N'))
 Expand-Archive -LiteralPath $archive -DestinationPath $stage
 if(!(Test-Ghdl (Join-Path $stage 'bin\ghdl.exe'))){throw 'El paquete de GHDL no contiene un ejecutable valido para Windows x64.'}
 Move-Item -LiteralPath $stage -Destination $ghdlDir
}

$temporaryDrive=$null
# Unidad temporal si la ruta tiene espacios (Icarus Verilog) o caracteres no ASCII
# (Yosys no encuentra su carpeta share/ bajo una ruta con tildes o enies).
if($suite -match '\s' -or $suite -match '[^\x00-\x7F]'){
 foreach($letter in @('Z','Y','X','W','V','U','T','S','R')){
  if(!(Test-Path "$letter`:")){
   & "$env:SystemRoot\System32\subst.exe" "$letter`:" $suite
   if($LASTEXITCODE -eq 0){$temporaryDrive="$letter`:";$suite="$temporaryDrive\";break}
  }
 }
 if(!$temporaryDrive){throw 'La ruta contiene espacios, tildes o enies y las herramientas necesitan una letra de unidad temporal, pero no hay ninguna disponible entre R: y Z:.'}
 Write-Host "Compatibilidad con rutas con espacios o tildes: $temporaryDrive apunta temporalmente a OSS CAD Suite." -ForegroundColor DarkGray
}

$env:PATH=(Join-Path $suite 'bin')+';'+(Join-Path $suite 'lib')+';'+(Join-Path $ghdlDir 'bin')+';'+$env:PATH
$env:CIAA_TOOLCHAIN=$suite
$env:PYTHONUTF8='1'
# El Python de OSS CAD Suite (MinGW) decodifica mal los argumentos con tildes o enies;
# con esta variable los lee en la pagina de codigos de Windows.
$env:PYTHONLEGACYWINDOWSFSENCODING='1'
$env:PYTHONIOENCODING='utf-8'
$python=$null
$bundledPython=@(Get-ChildItem -LiteralPath $suite -Recurse -File -Filter 'python3.exe' -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName)
if($offlineBundle -and $bundledPython.Count){$python=$bundledPython[0]}
if(!$python){
 foreach($name in @('py.exe','python.exe','python3.exe')){
  $cmd=Get-Command $name -ErrorAction SilentlyContinue
  if($cmd){
   try {& $cmd.Source --version *> $null; if($LASTEXITCODE -eq 0){$python=$cmd.Source;break}} catch {}
  }
 }
}
if(!$python){
 if($bundledPython.Count){$python=$bundledPython[0]}
}
if(!$python){throw 'No se encontro Python y la suite descargada tampoco lo contiene.'}

if($offlineBundle){Write-Host 'Modo offline: se usan exclusivamente las herramientas incluidas.' -ForegroundColor Green}
Write-Host "Herramientas listas: $suite" -ForegroundColor Green
try {
 if(!$IdeArguments.Count){
  # Bucle del asistente: la ventana devuelve una accion, se ejecuta con la
  # salida a la vista en esta consola y la ventana vuelve con el resultado.
  $assistant=Join-Path $PSScriptRoot 'seleccionar_diseno.ps1'
  $ide=Join-Path $root 'src\ciaa_fpga.py'
  $titles=@{simulate='Simular';build='Compilar';program='Programar';draw='Dibujar entradas';testbench='Pasar a testbench';vwf='Importar VWF'}
  $lastAction=''
  $lastCode=-1
  while($true){
   $output=@(& $assistant -Root $root -LastAction $lastAction -LastExitCode $lastCode)
   $selection=@($output | Where-Object {$_ -and $_.PSObject.Properties['Action']} | Select-Object -Last 1)
   if(!$selection.Count -or !$titles.ContainsKey([string]$selection[0].Action)){break}
   $action=[string]$selection[0].Action
   $arguments=switch($action){
    'simulate' {@('simulate',$selection[0].RunProject,'--view')}
    'build'    {@('build',$selection[0].ProjectFile,'--no-simulate','--no-view')}
    'program'  {@('program',$selection[0].Bitstream)}
    'draw'     {@('draw',$selection[0].ProjectFile)}
    'testbench' {@('testbench',$selection[0].ProjectFile,'--out',$selection[0].Testbench)}
    'vwf'      {@('vwf',$selection[0].ProjectFile,$selection[0].VwfFile,'--out',$selection[0].Testbench)}
   }
   Write-Host "`n=== $($titles[$action]) ===" -ForegroundColor Cyan
   Write-Host 'La ventana del asistente vuelve a abrirse al terminar.' -ForegroundColor DarkGray
   & $python $ide @arguments
   $lastCode=$LASTEXITCODE
   $lastAction=$action
  }
  $resultCode=0
 } else {
  & $python (Join-Path $root 'src\ciaa_fpga.py') @IdeArguments
  $resultCode=$LASTEXITCODE
 }
} finally {
 if($temporaryDrive){& "$env:SystemRoot\System32\subst.exe" $temporaryDrive /d | Out-Null}
}
exit $resultCode
