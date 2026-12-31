# RRA Render Accelerator · 0.5.9

[简体中文](README.md) · [Download](https://github.com/Deztal-Lite/RRA/releases/latest) · [Detailed guide (Chinese)](GUIDE.md)

RRA is a Blender rendering extension with EEVEE/Cycles tuning, optional AMD FSR upscaling and hybrid rendering. Rendering runs in a separate background Blender process using a temporary scene copy, leaving the original materials and normal F12 rendering unchanged.

**Requirements:** Windows x64, Blender 5.1+. Tested on Blender 5.1.1 with Radeon RX 7700 XT. The latest bug-fix release is v0.5.9; older installers are no longer distributed.

## Install and use

1. Download `rra_render-0.5.9.zip` from [Releases](https://github.com/Deztal-Lite/RRA/releases/latest). In Blender, go to Edit → Preferences → Get Extensions → Install from Disk and select the ZIP without extracting it.
2. If upgrading, stop any active RRA task and restart Blender after installing to avoid retaining old DLLs.
3. Open a scene; press N in the 3D View or open Render Properties to find the RRA panel. Test a native-resolution single frame first, then a short animation range. Use an absolute output directory for an unsaved scene.

## Features

- Single-engine EEVEE/Cycles: sampling, ray tracing, denoising, optional FSR 1 spatial upscaling, edge protection and quality probes.
- Hybrid rendering: native-resolution EEVEE subjects with Cycles environments, optional environment upscaling, static environment reuse and EXR layers.
- EEVEE temporal upscaling preview: DirectX 12 AMD FSR 4.1 / 3.1, subject to hardware and SDK availability; no interpolated frames.
- Transparent-film support and compatible EEVEE pre-compositor upscaling, animation deflicker, cancellation and resume using retained scene snapshots.

[72-frame hybrid sample](examples/Motion.mp4) · [Example scene](examples/Motion.blend)

![Hybrid rendering example](examples/Motion.png)

## What's fixed in v0.5.9

- Explicit operation settings for single-frame, animation, probe, hybrid and resume buttons prevent stale operator state from carrying over.
- Rejects outdated probe recommendations after mode, engine or camera changes; layer checks flag non-renderable members.
- Preserves muted-node bypasses and muted links in supported EEVEE pre-compositor upscaling workflows.
- Fixes resume setting compatibility, recent task lookup and validation/counting of frames already written when a task is interrupted.

**Important:** For jobs affected by the old muted-compositor bug, re-render the entire sequence rather than resuming with potentially incorrect older frames.

[Fix and regression details (Chinese)](qa/RELEASE-0.5.9.md) · [Regression CSV](qa/regression-0.5.9.csv)

Release validation: original package/source byte match, Blender extension validation, isolated installation and all 38 regression cases (including cross-version task recovery) passed on the tested configuration.

## Limits and compatibility

FSR is not a universal speedup. Low-sample or light scenes may render faster natively. Compare quality and time using the same shot. Temporal upscaling is an EEVEE single-engine animation preview with specific scene restrictions; use a compatible Native/FSR 1 path for transparent film, depth of field, motion blur, custom compositors and hybrid workflows. Cycles HIP requires an available AMD HIP device; CPU mode is available. Complex scenes, other GPUs and drivers have not been exhaustively tested. Outputs are image sequences, not encoded video.

## Build and license

The source includes Python, C++/HLSL, AMD FSR 1 and SDK interface headers, prebuilt helpers and tests. Install Visual Studio Build Tools (C++ x64) and Windows SDK with fxc, then run `build.cmd` and `build_dx12.cmd`. See the [detailed Chinese guide](GUIDE.md) for extension packaging, regression commands, and historical benchmark records.

RRA extension code: [GPL-3.0-or-later](LICENSE). The independent DX12 helper source is MIT-licensed. AMD FSR 1 headers retain [original notices](addon/AMD-NOTICE.txt). Bundled AMD SDK binaries are redistributed under the [separate AMD binary license](addon/dx12/license.md); retain [third-party notices](addon/dx12/3rdpartynotice.md). RRA is an independent extension, not an official AMD or Blender product.
