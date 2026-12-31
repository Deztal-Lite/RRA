# RRA 0.5.5 · 续渲时恢复防闪烁历史

2026-12-25 · Windows x64 · Blender 5.1.1 · Radeon RX 7700 XT · 驱动 32.0.23017.1001

本版针对动画补帧接缝。普通渲染流程、默认采样和阴影参数保持原样。安装方法见 [README](../README.md)。安装 ZIP 内包含原有原生 DLL，本次修改在 Python 调度、校验、时序和界面中完成。

## 使用条件

- 在动画开工时已开启「动画防闪烁」和「保留动画副本以便续渲」，帧步长为 1。补帧前可选择「补帧时恢复防闪烁历史」。选项默认关闭，仅在校验通过后写入本次重试目录的 job.json。原任务的设置和副本不变。
- 原任务首帧、切镜标记所在帧、帧步长大于 1，以及没有可用前帧时沿用重置规则。检查到运动矢量不可靠、全局光照突变等情况，滤波器仍可拒绝历史。参考图在扫描后发生变化，会在解码前停止。
- 轻量模式读取上一张已校验 PNG。运动矢量模式使用同一张 PNG 作为颜色历史，并在副本中重建上一帧的运动与深度通道。混合模式会合并环境与主体的辅助信息。当上一帧同时要补一层 EXR 时，重用该次计算。
- 单引擎 FSR 的区域补渲在时序滤波之后叠加。直接沿用这张成图会把补渲细节带进下一帧，因此最多临时重算前两帧，预热时跳过区域覆盖。预热帧不会替换完好输出，不单独增加发布进度，也不进入正式逐帧表。

## 对照结果

对同一份连续渲染基准，分别模拟缺图和坏图，再在两个独立副本中关闭、开启恢复。主要比较第 19、23 帧。每项只跑一次，误差按 8 位 RGB 通道绝对差平均，每张目标图等权。时间取整次成功续渲的 wall，含启动、扫描、临时计算和发布。关闭恢复时也使用 0.5.5 执行补帧。

| 测试条件 | 平均误差，关闭 → 开启 | 最大单通道差，关闭 → 开启 | 额外渲染帧数 | 总用时，关闭 → 开启 |
|---|---:|---:|---:|---:|
| 1080p EEVEE 均衡 | 0.5791 → 0 | 5 → 0 | 2 | 3.31 → 4.24 秒 |
| 0.5.4 留存任务，640 × 360 | 0.4325 → 0 | 5 → 0 | 2 | 2.89 → 3.39 秒 |
| 轻量稳定，320 × 180 | 0.4601 → 0 | 5 → 0 | 0 | 2.84 → 3.06 秒 |
| 透明合成，320 × 180 | 0.4422 → 0 | 5 → 0 | 0 | 2.81 → 2.75 秒 |
| 混合运动矢量，320 × 180 | 0.4780 → 0 | 5 → 0 | 1 | 7.12 → 8.00 秒 |
| Cycles HIP，320 × 180 | 0.9599 → 0 | 9 → 0 | 2 | 2.95 → 4.69 秒 |
| 区域补渲，运动矢量 | 0.3464 → 0.0412 | 5 → 1 | 4 | 2.71 → 3.05 秒 |
| 区域补渲，轻量稳定 | 0.3535 → 0.0382 | 5 → 2 | 4 | 2.71 → 3.19 秒 |

**13 组共 28 个补图样本**，关闭时 4 个与连续渲染逐像素相同，开启时 24 个相同。4 个无需恢复的边界样本包括首帧、相机标记帧和两张步长为 2 的帧。其余 24 个样本中，20 个恢复后完全相同，4 个区域补渲样本仍有差异，最大单通道差 2。测试中的 Alpha 最大差为 0。[逐帧数据](history-0.5.5.csv)中相同帧号会在不同测试条件下重复。wall 和 warmups 按任务记录，同一任务中请勿逐行累加。

所有样本来自随附的 Motion 镜头，第 16 至 23 帧。跨版本与取消组用 640 × 360、EEVEE 32 采样。1080p 组用 EEVEE 8 采样。其余用 320 × 180、EEVEE 8 采样与 Cycles 3 采样，稳定强度均为 0.4。混合运动组补第 19、20、23 帧及第 22 帧的主体 EXR。取消组在恢复第 18 帧时主动停止，再验证原有文件和重新续渲。切镜用绑定相机的时间线标记测试。

本次测试检验补帧相对连续渲染的差异，不能由此推断整个动画更快或所有镜头都会一致。额外渲染会增加单帧修复的时间，尤其是 Cycles 和密集分散的缺帧。外部资产、模拟、独立重渲波动及未标记的转场仍可能造成差异。本版未重跑 3600 帧耐久、近满显存、慢盘或网络卷测试。

## 日志与验证

重试目录的 result.json 中，resume_history 的取值为 off、reset、png、png_guides 或 replay。后三项分别表示读取前帧、读取前帧并重建辅助通道、重算未覆盖的时序历史。history_segments 为恢复的段数，warmup_frames 为实际额外渲染帧数，未触发时可缺省。滤波实际是否混合以 quality.csv、temporal.csv 或混合 frames.csv 的逐帧事件为准。

[回归清单](regression-0.5.5.csv)记录原有 28 项回归、1 项历史规划检查、旧版建任务与 13 组续渲对照。history_plan.py 检查 1792 种缺帧、相机标记与处理方式的组合，并测试跳步、图层单独修复和扫描后文件变化。history_resume.py 验证保留帧、校验文件、快照及时间戳，校验全部完好时不重复渲染。另验证改变采样仍会被拒绝。

## 复测

先按 README 的方法建立隔离配置。使用 PowerShell 7，从源码根目录执行。下列脚本需要两个空白配置和两个版本的安装 ZIP，均使用本地固定盘。不要把原任务或用户输出传给测试脚本。安装测试会写入各自的临时配置。报告分析使用安装有 NumPy 和 OpenCV 的系统 Python。

```powershell
$blender = 'D:\Blender Foundation\Blender 5.1\blender.exe'
$base = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$env:RRA_TEST_WARP = '0'
foreach ($v in '0.5.4','0.5.5') {
    $env:BLENDER_USER_RESOURCES = "$base\$v"
    $env:BLENDER_USER_CONFIG = "$base\$v\config"
    $env:BLENDER_USER_EXTENSIONS = "$base\$v\extensions"
    $env:TEMP = "$base\$v\tmp"
    $env:TMP = $env:TEMP
    New-Item -ItemType Directory -Path $env:BLENDER_USER_CONFIG,$env:BLENDER_USER_EXTENSIONS,$env:TEMP
    $zip = (Resolve-Path "..\rra_render-$v.zip").Path
    & $blender -b --factory-startup --command extension install-file -r user_default -e $zip
    if ($LASTEXITCODE) { throw '安装失败' }
    $cases = if ($v -eq '0.5.4') { 'legacy' } else {
        'upgrade','light','hybrid','patch','alpha','cancel','camera','step','patch_light','hybrid_light','native','cycles','hd'
    }
    foreach ($case in $cases) {
        $dir = if ($case -in 'legacy','upgrade') { "$base\cross" } else { "$base\history_$case" }
        & $blender -b --disable-autoexec examples\Motion.blend --python-exit-code 1 -P qa\history_resume.py -- $case $dir
        if ($LASTEXITCODE) { throw $case }
    }
}
python -B qa\history_plan.py
if ($LASTEXITCODE) { throw '规划检查失败' }
python -B qa\report_055.py $base "$base\cross" "$base\report"
if ($LASTEXITCODE) { throw '生成报告失败' }
```

报告模板标注本次日期、设备和环境。更换硬件或测试条件时请同步修改模板。报告只嵌入示例画面和测量值。
