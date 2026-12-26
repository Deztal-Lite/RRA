# RRA 渲染加速 · 0.3.0

[English](README.en.md) · [下载 v0.3.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.3.0) · [v0.2.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.2.0) · [v0.1.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.1.0)

Windows x64 · Blender 5.1 · 在 Blender 5.1.1 与 Radeon RX 7700 XT 上测试。支持单引擎和双引擎混合渲染。混合模式只在临时副本中处理材质。

## 安装与第一次出图

1. 在 Blender 的「编辑 → 偏好设置 → 获取扩展」中打开右上角菜单，选择「从磁盘安装」，直接选 `rra_render-0.3.0.zip`，保持启用。无需解压，也无需安装 Python 依赖。
2. 打开工程，在 3D 视图中按 N 选择 **RRA**，或到渲染属性下方展开「RRA · 渲染加速」。确认相机、当前引擎、工程的输出分辨率与百分比。
3. 初次先选「原生」，点「当前帧」。未保存的工程请选择绝对输出目录。默认 `//RRA/` 位于已保存工程旁边。任务完成后点「打开本次输出目录」检查 PNG。普通 F12 仍由 Blender 处理，不应用 RRA 设置。
4. 试动画时可先设置一小段预览范围。启用预览范围时按它渲染，否则按工程起止帧渲染。两者均使用工程帧步长。「停止任务」仅终止这个渲染子进程，保留已经写完的图。建议等任务结束或主动停止后再退出 Blender。

## 0.3 混合渲染

[详细指南和实测数据](P1.5.md) · [可运行的 72 帧工程](examples/Motion.blend) · [播放动画](examples/Motion.mp4)

打开 Motion.blend 后，进入 RRA 的「混合渲染」。主体已设为 **01 · Pilot**。点击「检查分层」，再点击「混合单帧」或「混合动画」。自己的工程可以使用集合或当前选择的骨架。透明遮挡物可指定为原生前景。两种引擎的采样选项在「采样与光照」。所有模式都使用场景副本。

![混合动画示例](examples/Motion.png)

## 单引擎画质工具

[早期单帧试验记录](P1.md) · [原始摄影棚](examples/Studio.blend)

- **动画防闪烁**　可用于原生和 FSR 动画，默认关闭。建议先试 0.4，比较静止暗部、转头和运动边缘。需要连续帧和 sRGB 显示。每帧处理比例与重置原因在 quality.csv。
- **轮廓保护**　FSR 模式默认开启。在高反差线条附近减少 RCAS 锐化和过冲。对已消失的纹理没有恢复作用。
- **主体区域原生补渲**　使用 FSR 时勾选，再选一个尽量紧凑的集合。按每一帧的投影边界补渲一块原生分辨率画面，包含区域内的环境物体，边缘羽化。该区域在防闪烁之后覆盖，未应用历史平滑。会增加时间，暂不支持合成节点和全景相机。
- **试算并推荐**　生成高采样原生参考图与最多四张候选图。检查 quality.csv 或 quality.json 和 PNG 后再点「采用建议参数」。只更新 RRA 采样与输出方式。相机、内容或材质变更后应重新试算。选择主体集合会同时检查该区域，集合投影在画外则只检查整图。

## 选择起始参数

- **EEVEE**　默认 16 采样，保留原工程的光照设置。勾选「调整光追与快速全局光照」会在副本中启用屏幕空间光追、光追降噪和快速全局光照。两项分辨率可独立选全分辨率、1/2 或 1/4。若原工程关闭了光追，开启后有可能更慢。先试 1/2，检查反射边缘和运镜时的稳定性。
- **Cycles**　默认 HIP、16 采样上限、阈值 0.04、自适应采样和 OpenImageDenoise。降噪采用颜色、反照率及法线，使用 HIP 时申请 GPU 降噪。关闭 HIP 选项会选择 CPU。未发现 HIP 设备会报告错误。副本使用所有可用 HIP 显卡。保留原有反弹次数，清除采样子集、每层采样上限和渲染时间限制。启用动画数据复用时会额外占用内存，显存吃紧时可关闭。
- **风格化画面**　先对比原生 8、16 采样和 FSR 质量档。优先观察头发细线、眼睛高光、描边及移动的地面倒影。过锐时降低锐化强度，缺失的细线应优先提高内部分辨率。使用仅限 EEVEE 的 Shader to RGB 材质时请保留原引擎。
- **FSR 1**　先用较小尺寸渲染，再用 Direct3D 11 执行 AMD EASU 边缘放大与 RCAS 自适应锐化。质量、均衡、预览档分别约按目标宽高的 77%、67%、50% 渲染。强度 0 只做放大，1 为最大锐化。FSR 1 每帧独立运行。可选的防闪烁在放大后处理，不生成中间帧。

## 单引擎数据和限制

每个任务都创建唯一目录。插件将当前工程另存临时副本，重映射相对路径，调用本机 Blender 后台渲染。普通完成和面板取消会清理副本。关闭编辑器、强制结束进程或磁盘故障可能留下 `_temp` 文件夹。后台进程需要额外内存、显存和临时空间，短任务的启动开销可能高于节省的时间。

- 原生输出为 8 位 RGBA PNG，可保留透明度。FSR 只接收不透明、sRGB 显示的图像，输出 8 位 RGB PNG。检测到透明胶片或实际透明像素会停止并提示。请用原生模式保留透明边缘。宽高上限 8192，实际受显存限制。
- 自动使用场景色彩管理。普通出图时，即使工程设置了视频或多层 EXR，本版也只生成 PNG。副本里关闭合成器的独立文件输出节点，保留主合成输出。合成结果须符合指定尺寸。暂不支持区域渲染、多视图和启用剪辑的序列编辑器。没有多层 EXR、视频编码、自动断点续渲或材质转换。
- 后台使用出厂环境并关闭工程脚本自动执行。先保存外部纹理，烘焙动力学、缓存和依赖脚本的驱动动画。临时副本的路径不同，按原文件名查找的缓存、依赖第三方插件的绑定和自定义色彩管理可能不能复现。长序列先试一段有运动的镜头。
- 每帧文件名形如 `frame_000001.png`。参数在 `job.json`，后台记录在 `render.log`，逐帧计时在 `frames.csv`，最终状态在 `result.json`。其中 wall 包含副本保存、进程启动和退出检测，seconds 只记录后台脚本运行时间。render_seconds 含中间图写盘，post_seconds 含超分与最终保存。导出目录与日志可能含本机路径。

## 0.1 基线测试记录

1080p，同一台 RX 7700 XT，收音机静物与移动相机，连续 8 帧。每组运行一次，含启动及写盘，未启用 Cycles 自适应采样。对比时两种引擎使用同一组通用材质。详见 [逐帧记录](qa/timings.csv)。

| 方案 | 8 帧总耗时 |
|---|---:|
| EEVEE 原生 32 采样，光追与快速 GI 各 1/2 | 5.81 秒 |
| EEVEE 原生 16 采样，同一光照设置 | 4.86 秒 |
| Cycles 原生 32 采样，数据复用 | 12.70 秒 |
| Cycles 原生 8 采样，数据复用 | 6.43 秒 |
| Cycles 8 采样，数据复用，720p → 1080p FSR 均衡 | 4.54 秒 |

本次 Cycles 从原生 32 采样到原生 8 采样节省约 49%，在 8 采样基础上降低内部分辨率并超分又节省约 29%。缩短耗时伴随画质取舍，测试没有覆盖人物变形、复杂舞台、运动模糊或完整长片。不能将整段提速都归功于超分。

## 从源码构建

`addon/` 是扩展目录，含预编译的 Windows x64 DLL。`native/` 包含 C++、HLSL 及 AMD 官方 FSR 1 头文件。安装 Visual Studio Build Tools 的 C++ x64 工具与带 fxc 的 Windows SDK，在项目目录中执行以下 PowerShell 命令。若要重新打包，输出 ZIP 会位于这个目录。

```powershell
.\build.cmd
$blender = 'D:\Blender Foundation\Blender 5.1\blender.exe'
& $blender -b --factory-startup --command extension validate addon
& $blender -b --factory-startup --command extension build --source-dir addon --output-dir .
& $blender -b --factory-startup --command extension validate rra_render-0.3.0.zip
```

测试脚本在独立的 Blender 出厂配置下运行，要求已将 ZIP 安装并启用在 user_default 仓库。以下示例在当前 PowerShell 会话中设置临时配置目录，建议在新窗口执行。下面的脚本在新建测试场景或示例副本中运行。最后两项为较长的完整动画与对照测试。

```powershell
$qa = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$env:BLENDER_USER_RESOURCES = $qa
$env:BLENDER_USER_CONFIG = Join-Path $qa config
$env:BLENDER_USER_EXTENSIONS = Join-Path $qa extensions
New-Item -ItemType Directory -Path $env:BLENDER_USER_CONFIG,$env:BLENDER_USER_EXTENSIONS -Force
& $blender -b --factory-startup --command extension install-file -r user_default -e "$pwd\rra_render-0.3.0.zip"
& $blender -b --python-exit-code 1 -P qa\smoke.py -- $qa
& $blender -b --python-exit-code 1 -P qa\assets.py -- $qa
& $blender -b --python-exit-code 1 -P qa\p1.py -- $qa
& $blender -b --python-exit-code 1 -P qa\temporal.py
& $blender -b --python-exit-code 1 -P qa\linear.py
& $blender -b --python-exit-code 1 -P qa\hybrid.py -- $qa
& $blender -b --python-exit-code 1 -P qa\rig.py -- $qa
& $blender -b --python-exit-code 1 -P qa\studio.py -- $qa
& $blender -b --disable-autoexec "$qa\Studio.blend" --python-exit-code 1 -P qa\motion.py -- $qa
& $blender -b --disable-autoexec "$qa\Motion.blend" --python-exit-code 1 -P qa\hybrid_bench.py -- $qa
```

## 许可与资料

自有代码按 [GPL-3.0-or-later](addon/LICENSE.txt) 提供。[AMD FSR 1](https://github.com/GPUOpen-Effects/FidelityFX-FSR) 的原始头文件保留上游声明，扩展随附 [第三方许可](addon/AMD-NOTICE.txt)。本项目由独立开发者制作。
