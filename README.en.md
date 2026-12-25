# RRA Render Accelerator · 0.1.0

[简体中文](README.md) · [Download v0.1.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.1.0)

RRA is a Blender extension for tuning EEVEE and Cycles renders, with optional AMD FidelityFX Super Resolution 1 (FSR 1) spatial upscaling through Direct3D 11. It keeps the scene's selected render engine and materials and renders in a separate background Blender process.

**Requirements:** Windows x64, Blender 5.1 or newer (tested with 5.1.1 and Radeon RX 7700 XT). The v0.1.0 interface is in Simplified Chinese. Cycles HIP mode requires an available AMD HIP device; CPU mode is also available.

![RRA panels](panels.png)

## Install and use

1. Download the original extension ZIP from Releases. In Blender, go to Edit → Preferences → Get Extensions → Install from Disk and select the ZIP without extracting it.
2. Open a scene and select the RRA panel in the 3D View sidebar (N), or under Render Properties. Use an absolute output path if the scene hasn't been saved.
3. Start with Native (原生), then render the current frame (当前帧). Click the output-folder button when finished. Use the animation option for a short frame range first.

Regular F12 renders are unchanged. RRA creates a temporary scene copy and preserves completed frames when cancelling a task.

## Features

- EEVEE sampling, ray tracing and fast GI tuning.
- Cycles sampling, adaptive sampling, OpenImageDenoise, HIP or CPU, and optional reuse for animation.
- Native resolution or FSR 1 quality / balanced / preview modes (about 77% / 67% / 50% of target width and height), with adjustable sharpening.
- PNG frame outputs and per-job logs.

FSR 1 is spatial, not temporal. It does not perform frame generation or automatic deflickering. Native mode supports RGBA PNG; the FSR path only accepts opaque sRGB images and produces RGB PNG. No video encoding, multilayer EXR, automatic resume, material conversion, multiview, render regions, or active video sequencer support in this version. External dependencies on scenes may not reproduce in a factory-startup background process. Test your own scene first.

## Build and test

The matching source includes the Python extension, C++ and HLSL, AMD FSR 1 headers, a prebuilt Windows x64 DLL, and QA scripts. Install Visual Studio Build Tools (C++ x64) and a Windows SDK with fxc, then run build.cmd from the repository root. Blender's extension CLI can validate and package the addon directory. For full command examples and the original benchmark, see the Chinese README.

The original v0.1.0 ZIP was revalidated and installed into an isolated Blender 5.1.1 profile. Both smoke.py and assets.py passed on a Radeon RX 7700 XT: native and FSR renders, EEVEE and Cycles, animation, cancellation, transparency, and relative texture paths. This is one tested hardware/configuration combination, not a guarantee of broader compatibility or speedup.

## License

RRA's own code: [GPL-3.0-or-later](LICENSE). AMD FSR 1 headers retain their original MIT notices; see [AMD-NOTICE.txt](addon/AMD-NOTICE.txt). This is an independent Blender extension, not an official AMD or Blender product.
