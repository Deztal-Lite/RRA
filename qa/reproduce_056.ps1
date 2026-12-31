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
function Invoke-RraCompositeCase([string]$Profile,[string]$CaseName,[string[]]$Options) {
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
    Invoke-RraCompositeCase $profile 'install' @('--factory-startup','--command','extension','install-file','-r','user_default','-e',$archives[$profile])
}
foreach($round in 1,2,3,4){
    $order=if($round -in 1,4){'old','dev'}else{'dev','old'}
    $groups=if($round%2){'nodes-1920-10','film-1920-10','both-2560-8'}else{'both-2560-8','film-1920-10','nodes-1920-10'}
    foreach($group in $groups){
        $kind,$width,$length=$group.Split('-')
        foreach($profile in $order){
            $case="cb-$group-r$round"
            Invoke-RraCompositeCase $profile $case @($motion,'--python-exit-code','1','-P',"$PSScriptRoot\compose_bench.py",'--',$kind,$width,$length,"$base\$profile\bench\$case")
        }
    }
}
foreach($kind in 'nodes','both'){
    $width=if($kind -eq 'nodes'){'1920'}else{'2560'}
    $length=if($kind -eq 'nodes'){'10'}else{'8'}
    Invoke-RraCompositeCase 'dev' "replay-$kind" @($motion,'--python-exit-code','1','-P',"$PSScriptRoot\compose_bench.py",'--','--replay',$kind,$width,$length,"$base\dev\replay-$kind")
}
Invoke-RraCompositeCase 'dev' 'exr_transfer' @('--python-exit-code','1','-P',"$PSScriptRoot\exr_transfer.py")
Invoke-RraCompositeCase 'old' 'start' @('--python-exit-code','1','-P',"$PSScriptRoot\exr_resume.py",'--','start',"$base\cross")
Invoke-RraCompositeCase 'dev' 'recover' @('--python-exit-code','1','-P',"$PSScriptRoot\exr_resume.py",'--','recover',"$base\cross")
python -B "$PSScriptRoot\report_056.py" "$base\old\bench" "$base\dev\bench" "$base\report"
if($LASTEXITCODE){throw '报告生成失败'}
