# SPDX-License-Identifier: GPL-3.0-or-later
# Use PowerShell 7, Blender 5.1.1 and a fresh, local fixed-disk destination.
param(
    [Parameter(Mandatory)][string]$Blender,
    [Parameter(Mandatory)][string]$PreviousZip,
    [Parameter(Mandatory)][string]$CurrentZip,
    [Parameter(Mandatory)][string]$Destination
)
$ErrorActionPreference = 'Stop'
$program = (Resolve-Path -LiteralPath $Blender).Path
$old = (Resolve-Path -LiteralPath $PreviousZip).Path
$current = (Resolve-Path -LiteralPath $CurrentZip).Path
if (-not [IO.Path]::IsPathFullyQualified($Destination)) { throw '请指定新的绝对路径' }
$base = (New-Item -ItemType Directory -Path $Destination).FullName
$motion = (Resolve-Path -LiteralPath "$PSScriptRoot\..\examples\Motion.blend").Path
$env:RRA_TEST_WARP = '0'
$env:PYTHONUTF8 = '1'
function Invoke-RraOperationCase([string]$Name,[string[]]$Options) {
    $log = "$folder\$Name.log"
    if (Test-Path -LiteralPath $log) { throw "已有记录 $log" }
    $start = Get-Date
    & $program -b --disable-autoexec @Options *> $log
    $rc = $LASTEXITCODE
    $elapsed = [math]::Round(((Get-Date) - $start).TotalSeconds,2)
    Write-Output "$profileName $Name $rc $elapsed"
    if ($rc) { Get-Content -LiteralPath $log -Tail 18; throw $Name }
}
foreach ($profileName in 'previous','ship') {
    $folder = Join-Path $base $profileName
    $jobs = "$folder\jobs"
    $env:BLENDER_USER_RESOURCES = "$folder\profile"
    $env:BLENDER_USER_CONFIG = "$folder\profile\config"
    $env:BLENDER_USER_EXTENSIONS = "$folder\profile\extensions"
    $env:TEMP = "$folder\tmp"
    $env:TMP = $env:TEMP
    New-Item -ItemType Directory -Path $env:BLENDER_USER_CONFIG,$env:BLENDER_USER_EXTENSIONS,$env:TEMP,$jobs | Out-Null
    $pkg = if ($profileName -eq 'previous') { $old } else { $current }
    Invoke-RraOperationCase validate @('--factory-startup','--command','extension','validate',$pkg)
    Invoke-RraOperationCase install @('--factory-startup','--command','extension','install-file','-r','user_default','-e',$pkg)
    $stage = if ($profileName -eq 'previous') { 'start' } else { 'recover' }
    Invoke-RraOperationCase "rgba_$stage" @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--',$stage,"$base\legacy")
}
foreach ($name in 'operation_flow','muted_composite','retry_progress','temporal_resume','temporal_modes') {
    Invoke-RraOperationCase $name @('--python-exit-code','1','-P',"$PSScriptRoot\$name.py",'--',"$folder\$name")
}
foreach ($stage in 'hybrid','cancel') {
    Invoke-RraOperationCase "history_$stage" @($motion,'--python-exit-code','1','-P',"$PSScriptRoot\history_resume.py",'--',$stage,"$folder\history_$stage")
}
foreach ($stage in 'start','recover','hybrid','alpha') {
    $sub = if ($stage -in 'start','recover') { 'cancel' } else { $stage }
    Invoke-RraOperationCase "resume_$stage" @('--python-exit-code','1','-P',"$PSScriptRoot\resume.py",'--',$stage,"$jobs\$sub")
}
foreach ($name in 'panel_status','effective_settings','p1','rig','alpha','smoke','hybrid','boundaries',
    'diagnostics','streaming','history_plan','resource_policy','scheduling','temporal_input_test',
    'reprojection','temporal','linear','tiff_transfer','transport','exr_transfer','rgba_roundtrip',
    'rgba_codec','deflate','fixed_input','mapped_resume') {
    Invoke-RraOperationCase $name @('--python-exit-code','1','-P',"$PSScriptRoot\$name.py",'--','--hardware',$jobs)
}
