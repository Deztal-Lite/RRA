# RRA Render Accelerator · 0.2.0

[简体中文](README.md) · [Download v0.2.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.2.0) · [v0.1.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.1.0)

RRA is a Blender extension for tuning EEVEE and Cycles renders, with optional AMD FidelityFX Super Resolution 1 (FSR 1) spatial upscaling through Direct3D 11. It preserves the selected render engine and materials for ordinary rendering, runs a separate background Blender process, and keeps regular F12 renders unchanged.

**Requirements:** Windows x64, Blender 5.1 or newer (tested with 5.1.1 and Radeon RX 7700 XT). The interface is in Simplified Chinese. Cycles HIP mode requires an available AMD HIP device; CPU mode is also available.

![RRA panels](panels.png)

## Install and use

1. Download rra_render-0.2.0.zip from Releases. In Blender, go to Edit → Preferences → Get Extensions → Install from Disk and select the ZIP without extracting it.
2. Open a scene and select RRA in the 3D View sidebar (N) or Render Properties. Use an absolute output path if the scene is unsaved.
3. Start with Native (原生) and render the current frame (当前帧). Check the output PNG. Test a short range before rendering an animation.

## What's new in 0.2.0

- **Animation deflicker:** optional post-processing for consecutive sRGB frames, preserving strong edges and transparent pixels. It is off by default; resets on cuts, camera changes or frame gaps. This is not motion-vector reconstruction or frame generation.
- **Edge protection:** enabled by default in FSR mode; reduces sharpening and overshoot near high-contrast outlines.
- **Native subject-region patch:** choose a collection to re-render its projected region at native resolution, then feather the patch over the upscaled image. Adds render cost; does not support compositing nodes or panoramic cameras.
- **Quality probe and recommendation:** compare a high-sample native reference with up to four candidate single frames. Review output and measurements before applying the recommended RRA settings.
- **Experimental hybrid render:** render a native-resolution single frame with a Cycles environment and an EEVEE subject, producing two half-float EXRs and a composited PNG. Requires an opaque environment and separate subject collection; bypasses the original compositor/Freestyle and does not use FSR, deflicker or region patch.

Try the original [Studio.blend](examples/Studio.blend) example, with the 01 · Pilot collection already selected. Expand the quality/hybrid controls and start the experimental hybrid render.

![Hybrid rendering example](examples/Hybrid.png)

[Pure EEVEE comparison](examples/EEVEE.png) · [Detail comparison](examples/Detail.png) · [Experiment notes (Chinese)](P1.md)

## Rendering and limitations

Native mode outputs RGBA PNG; FSR mode only accepts opaque sRGB images and produces RGB PNG. FSR quality/balanced/preview modes use approximately 77%/67%/50% of target width and height. Short jobs may be slower because of background process startup. Single-frame probes do not measure temporal stability; the hybrid path adds rendering cost and is not a universal accelerator. Complex transparent foregrounds, motion blur, volumes and other complex scenes are not fully verified. No video encoding, multilayer EXR output for normal jobs, automatic resume, material conversion, multiview or active video sequencer support. Test your own scenes first.

## Build and test

The source includes the Python extension, C++ and HLSL, AMD FSR 1 headers with original notices, a prebuilt Windows x64 DLL, example scene, images and QA scripts. Install Visual Studio Build Tools (C++ x64) and a Windows SDK with fxc, then run build.cmd. Blender's extension CLI can validate and package the addon directory. See the Chinese README for exact commands and benchmark details.

For this release the original ZIP was validated and installed in an isolated Blender 5.1.1 profile. Five QA scripts passed on a Radeon RX 7700 XT (smoke.py, assets.py, p1.py, temporal.py, studio.py), including native/FSR rendering, animation, cancellation, alpha and relative assets, hybrid occlusion, region patching, probe recommendations and temporal resets. Other GPUs and scenes are not independently verified.

## License

RRA's own code: [GPL-3.0-or-later](LICENSE). AMD FSR 1 headers retain their original MIT notices; see [AMD-NOTICE.txt](addon/AMD-NOTICE.txt). This is an independent Blender extension, not an official AMD or Blender product.
