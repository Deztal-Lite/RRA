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
function Invoke-RraRgbaCheck([string]$Profile,[string]$CaseName,[string[]]$Options) {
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
    Invoke-RraRgbaCheck $profile 'install' @('--factory-startup','--command','extension','install-file','-r','user_default','-e',$archives[$profile])
}
foreach($round in 1,2,3,4){
    $order=if($round -in 1,4){'old','dev'}else{'dev','old'}
    $groups='nodes-1920-12-serial','film-1920-12-serial','both-2560-10-serial','both-2560-10-par'
    if($round%2 -eq 0){[array]::Reverse($groups)}
    foreach($group in $groups){
        $kind,$width,$length,$mode=$group.Split('-')
        foreach($profile in $order){
            $case="cb-$group-r$round"
            $opts=@($motion,'--python-exit-code','1','-P',"$PSScriptRoot\compose_bench.py",'--')
            if($mode -eq 'par'){$opts+='--parallel'}
            $opts+=@($kind,$width,$length,"$base\$profile\bench\$case")
            Invoke-RraRgbaCheck $profile $case $opts
        }
    }
}
Invoke-RraRgbaCheck 'dev' 'rgba_replay' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_replay.py",'--',"$base\old\bench","$base\dev\encoder-0.5.7.csv")
foreach($kind in 'nodes','both','film'){
    $width=if($kind -eq 'both'){'2560'}else{'1920'}
    Invoke-RraRgbaCheck 'dev' "replay-$kind" @($motion,'--python-exit-code','1','-P',"$PSScriptRoot\compose_bench.py",'--','--replay','--save-replay',$kind,$width,'12',"$base\dev\replay-$kind")
}
foreach($test in 'rgba_codec','rgba_roundtrip'){
    Invoke-RraRgbaCheck 'dev' $test @('--python-exit-code','1','-P',"$PSScriptRoot\$test.py")
}
Invoke-RraRgbaCheck 'old' 'start' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--','start',"$base\cross")
Invoke-RraRgbaCheck 'dev' 'recover' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--','recover',"$base\cross")
Invoke-RraRgbaCheck 'dev' 'cancel' @('--python-exit-code','1','-P',"$PSScriptRoot\rgba_resume.py",'--','cancel',"$base\cancel")
python -B "$PSScriptRoot\report_057.py" "$base\old\bench" "$base\dev\bench" "$base\report"
if($LASTEXITCODE){throw '报告生成失败'}
