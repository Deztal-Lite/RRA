# RRA Render Accelerator · 0.5.9

[English](README.en.md) · [下载安装](https://github.com/Deztal-Lite/RRA/releases/latest) · [详细使用指南](GUIDE.md)

RRA 是 Blender 渲染加速扩展。它可以调整 EEVEE 和 Cycles 的渲染设置，使用 AMD FSR 超分辨率，并支持原生主体与环境的双引擎混合渲染。渲染在后台的临时场景副本中进行，不改变工程原始材质或普通 F12 渲染。

**环境：** Windows x64、Blender 5.1+。在 Blender 5.1.1 + AMD Radeon RX 7700 XT 上测试。最新修复版为 v0.5.9，旧版不再提供安装包。

## 安装与使用

1. 从 [Release](https://github.com/Deztal-Lite/RRA/releases/latest) 下载 `rra_render-0.5.9.zip`。打开 Blender → 编辑 → 偏好设置 → 获取扩展 → 从磁盘安装，选中 ZIP，无需解压。
2. 已安装旧版时，请先停止 RRA 任务、安装新版并重启 Blender，避免使用旧 DLL。
3. 打开场景，按 N 进入 RRA，或在渲染属性中找到 RRA 面板。先以原生模式测试当前帧，再尝试一小段动画。未保存工程时使用绝对输出目录。

## 主要功能

- 单引擎 EEVEE / Cycles：采样、光追、降噪等设置，可选 FSR 1 空间超分、轮廓保护和画质试算。
- 混合渲染：保持 EEVEE 主体原生分辨率，环境由 Cycles 渲染，可选环境超分、静止环境复用和分层 EXR。
- EEVEE 时序超分预览：DirectX 12 AMD FSR 4.1 / 3.1，按可用硬件和 SDK 选择；不生成中间帧。
- 支持透明胶片及符合条件的 EEVEE 合成前超分、动画防闪烁、取消与保留副本续渲。

[72 帧混合动画示例](examples/Motion.mp4) · [示例工程](examples/Motion.blend)

![混合渲染示例](examples/Motion.png)

## v0.5.9 修复

- 渲染、动画、试算、混合和续渲按钮明确设置操作类型，避免复用上一次操作状态。
- 切换模式、引擎或相机后阻止应用过期试算建议；检查分层时提示不可渲染对象。
- 修正 EEVEE 合成前超分对静音节点旁路和静音连接的处理。
- 修正续渲参数兼容、最近任务查找，以及中断时已写入帧的计数和校验。

**注意：** 曾受旧版合成静音问题影响的任务建议重新渲染整段，而不是沿用旧帧续渲。

[修复详情与回归记录](qa/RELEASE-0.5.9.md) · [测试 CSV](qa/regression-0.5.9.csv)

本次发布已重新核对原始安装包与源码，Blender 扩展验证、隔离安装和 38 项回归案例（含旧任务跨版本恢复）均通过。

## 使用范围

- FSR 不保证所有场景提速；低采样或轻型场景可能原生更快。建议同一镜头比较画质与耗时。
- 时序超分预览仅用于符合要求的单引擎 EEVEE 动画；透明、景深、运动模糊、自定义合成器或混合渲染请选择适用的原生 / FSR 1 路径。详情见[指南](GUIDE.md#058--amd-fsr-41-时序超分预览)。
- Cycles HIP 需要可用 AMD HIP 设备，也可以选择 CPU。复杂合成器、动画依赖、其他显卡及驱动未经全面验证。输出为图像序列，不含视频编码。

## 构建与许可

源码包含 Python 扩展、C++ / HLSL、FSR 1 与 SDK 接口头文件、预编译辅助程序及测试。安装 Visual Studio Build Tools (C++ x64) 和 Windows SDK 后，运行 `build.cmd` 与 `build_dx12.cmd`。完整构建、回归步骤及各阶段性能记录见 [详细指南](GUIDE.md)。

插件代码采用 [GPL-3.0-or-later](LICENSE)，独立 DX12 辅助程序源码采用 MIT。AMD FSR 1 头文件保留[原许可](addon/AMD-NOTICE.txt)。随附 AMD SDK 二进制按[其独立二进制许可](addon/dx12/license.md)再分发，保留[第三方声明](addon/dx12/3rdpartynotice.md)。RRA 是独立开发的 Blender 扩展，并非 AMD 或 Blender 官方产品。
