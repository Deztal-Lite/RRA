# SPDX-License-Identifier: GPL-3.0-or-later
# Run as a separate PowerShell process. Use a fresh destination on a fixed disk.
param(
    [Parameter(Mandatory)][string]$Blender,
    [Parameter(Mandatory)][string]$PreviousZip,
    [Parameter(Mandatory)][string]$CurrentZip,
    [Parameter(Mandatory)][string]$Destination
)
$ErrorActionPreference='Stop'
$program=(Resolve-Path -LiteralPath $Blender).Path
$archives=@{old=(Resolve-Path -LiteralPath $PreviousZip).Path;dev=(Resolve-Path -LiteralPath $CurrentZip).Path}
if(-not [IO.Path]::IsPathFullyQualified($Destination)){throw '请选择新的绝对目录'}
$base=(New-Item -ItemType Directory -Path $Destination).FullName
$motion=(Resolve-Path "$PSScriptRoot\..\examples\Motion.blend").Path
$env:RRA_TEST_WARP='0'
$env:PYTHONUTF8='1'
function Invoke-RraTemporalCheck([string]$Profile,[string]$CaseName,[string[]]$Options) {
    $folder=Join-Path $base $Profile
    $env:BLENDER_USER_RESOURCES="$folder\profile"
    $env:BLENDER_USER_CONFIG="$folder\profile\config"
    $env:BLENDER_USER_EXTENSIONS="$folder\profile\extensions"
    $env:TEMP="$folder\tmp"
    $env:TMP=$env:TEMP
    if($CaseName -eq 'install'){
        New-Item -ItemType Directory -Path $env:BLENDER_USER_CONFIG,$env:BLENDER_USER_EXTENSIONS,$env:TEMP | Out-Null
    }
    $log="$folder\$CaseName.log"
    if(Test-Path -LiteralPath $log){throw "已有记录 $log"}
    Write-Output "$Profile $CaseName"
    & $program -b --disable-autoexec @Options *> $log
    if($LASTEXITCODE){Get-Content -LiteralPath $log -Tail 15;throw $CaseName}
}
foreach($profile in 'old','dev'){
    Invoke-RraTemporalCheck $profile 'install' @('--factory-startup','--command','extension','install-file','-r','user_default','-e',$archives[$profile])
}
foreach($samples in 32,8){
    $modes=if($samples -eq 32){'FSR41','FSR31','NATIVE','FSR1','AUTO'}else{'AUTO','FSR1','NATIVE','FSR31','FSR41'}
    $runs="$base\runs-$samples"
    foreach($mode in $modes){
        Invoke-RraTemporalCheck dev "$mode-$samples" @($motion,'--python-exit-code','1','-P',"$PSScriptRoot\temporal_dx12.py",'--',"$runs\$mode",$mode,'1920','16',"$samples")
    }
}
foreach($name in 'resource_policy','temporal_input_test','panel_status','temporal_resume','temporal_modes'){
    Invoke-RraTemporalCheck dev $name @('--python-exit-code','1','-P',"$PSScriptRoot\$name.py",'--',"$base\$name")
}
Invoke-RraTemporalCheck old 'legacy' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--','start',"$base\legacy")
Invoke-RraTemporalCheck dev 'recover' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--','recover',"$base\legacy")
python -B "$PSScriptRoot\dx12_backend.py"
if($LASTEXITCODE){throw 'DX12 验证失败'}
foreach($samples in 32,8){
    python -B "$PSScriptRoot\report_058.py" "$base\runs-$samples" "$base\report-$samples"
    if($LASTEXITCODE){throw '报告生成失败'}
}
