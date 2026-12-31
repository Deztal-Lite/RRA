# SPDX-License-Identifier: GPL-3.0-or-later
# Run with PowerShell 7 in a new process. The destination must not exist.
param(
    [Parameter(Mandatory=$true)][string]$Blender,
    [Parameter(Mandatory=$true)][string]$PreviousZip,
    [Parameter(Mandatory=$true)][string]$CurrentZip,
    [Parameter(Mandatory=$true)][string]$Destination
)
$ErrorActionPreference='Stop'
$source=Split-Path -Parent $PSScriptRoot
$exe=(Resolve-Path -LiteralPath $Blender).Path
$packages=@{old=(Resolve-Path -LiteralPath $PreviousZip).Path;final=(Resolve-Path -LiteralPath $CurrentZip).Path}
if ((Test-Path -LiteralPath $Destination) -or ![System.IO.Path]::IsPathFullyQualified($Destination)) {
    throw 'Choose a new absolute local destination'
}
$root=(New-Item -ItemType Directory -Path $Destination).FullName
$drive=[System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($root))
if($drive.DriveType -ne 'Fixed' -or $drive.AvailableFreeSpace -lt 12GB){throw 'Use a fixed disk with at least 12 GiB free'}
$log="$root\measure.csv"
"order,label,tag,size,mode,transfer,frames,start,available_mib,dedicated_mib" | Set-Content -LiteralPath $log -Encoding utf8
$script:rraOrder=0
$sizes='1920x1080','2560x1440','3840x2160'

function Set-RraEnvironment([string]$Name){
    $env:BLENDER_USER_RESOURCES="$root\$Name\profile"
    $env:BLENDER_USER_CONFIG="$root\$Name\profile\config"
    $env:BLENDER_USER_EXTENSIONS="$root\$Name\profile\extensions"
    $env:TEMP="$root\$Name\tmp"
    $env:TMP=$env:TEMP
    $env:PYTHONUTF8='1'
    $env:RRA_TEST_WARP='0'
    $env:RRA_BENCH_SHADOW='1'
    $env:RRA_BENCH_AUTO='1'
    $env:RRA_BENCH_TRANSFER='AUTO'
}
function Invoke-RraBenchmark([string]$Name,[string]$Tag,[string]$Size,[string]$Mode='parallel',[string]$Format='AUTO'){
    Set-RraEnvironment $Name
    $env:RRA_BENCH_SIZE=$Size
    $env:RRA_BENCH_TRANSFER=$Format
    if($Tag -eq 'fixture'){
        $frames=16
        $dest="$root\old\clean-$Size"
    }else{
        $script:rraOrder++
        $frames=24
        $dest="$root\$Name\measure-$Tag-$Size"
        $available=(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024
        $usage=(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory | Measure-Object DedicatedUsage -Maximum).Maximum/1MB
        $stamp=Get-Date -Format o
        "$script:rraOrder,$Name,$Tag,$Size,$Mode,$Format,$frames,$stamp,$([math]::Round($available)),$([math]::Round($usage))" | Add-Content -LiteralPath $log
    }
    if($drive.AvailableFreeSpace -lt 3GB){throw 'Low disk space'}
    Write-Output "Rendering $Name $Tag $Size $Mode $Format"
    & $exe -b --disable-autoexec "$source\examples\Motion.blend" --python-exit-code 1 -P "$PSScriptRoot\long_run.py" -- $dest $frames $Mode *> "$dest.log"
    if($LASTEXITCODE){throw "Check $dest.log"}
}
$saved=@{}
foreach ($key in 'BLENDER_USER_RESOURCES','BLENDER_USER_CONFIG','BLENDER_USER_EXTENSIONS','TEMP','TMP','PYTHONUTF8','RRA_TEST_WARP','RRA_BENCH_SHADOW','RRA_BENCH_AUTO','RRA_BENCH_TRANSFER','RRA_BENCH_SIZE'){
    $saved[$key]=[Environment]::GetEnvironmentVariable($key,'Process')
}
try {
    foreach($name in 'old','final'){
        Set-RraEnvironment $name
        New-Item -ItemType Directory -Path $env:BLENDER_USER_CONFIG,$env:BLENDER_USER_EXTENSIONS,$env:TEMP -Force | Out-Null
        & $exe -b --factory-startup --command extension install-file -r user_default -e $packages[$name] *> "$root\$name\install.log"
        if($LASTEXITCODE){throw "Check $root\$name\install.log"}
        $version=if($name -eq 'old'){'0.5.3'}else{'0.5.4'}
        $metadata="$env:BLENDER_USER_EXTENSIONS\user_default\rra_render\blender_manifest.toml"
        if(!(Select-String -LiteralPath $metadata -SimpleMatch ('version = "'+$version+'"'))){throw "Expected RRA $version"}
    }
    foreach($size in $sizes){Invoke-RraBenchmark old fixture $size}
    New-Item -ItemType Directory -Path "$root\checks" | Out-Null
    Set-RraEnvironment final
    & $exe -b --disable-autoexec --python-exit-code 1 -P "$PSScriptRoot\encoder_replay.py" -- "$root\old" "$root\checks\encoder-0.5.4.csv" *> "$root\checks\encoder_replay.log"
    if($LASTEXITCODE){throw 'Check encoder_replay.log'}
    & $exe -b --disable-autoexec "$source\examples\Motion.blend" --python-exit-code 1 -P "$PSScriptRoot\tiff_transfer.py" -- --timing *> "$root\checks\tiff_timing.log"
    if($LASTEXITCODE){throw 'Check tiff_timing.log'}
    foreach($size in $sizes){Invoke-RraBenchmark final native $size native}
    for($round=1;$round -le 4;$round++){
        for($i=0;$i -lt 3;$i++){
            $index=($i+$round-1)%3
            $order=if(($round+$index)%2 -eq 1){'old','final'}else{'final','old'}
            foreach($name in $order){Invoke-RraBenchmark $name "r$round" $sizes[$index]}
        }
    }
    foreach($size in $sizes[0..1]){
        foreach($format in 'PNG','AUTO','TGA'){Invoke-RraBenchmark final "path1-$format" $size parallel $format}
        foreach($format in 'TGA','AUTO','PNG'){Invoke-RraBenchmark final "path2-$format" $size parallel $format}
    }
} finally {
    foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}
}
