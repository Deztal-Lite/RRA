# RRA Render Accelerator · 0.3.0

[简体中文](README.md) · [Download v0.3.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.3.0) · [v0.2.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.2.0) · [v0.1.0](https://github.com/Deztal-Lite/RRA/releases/tag/v0.1.0)

RRA is a Blender extension that tunes EEVEE and Cycles rendering, with optional AMD FidelityFX Super Resolution 1 (FSR 1) spatial upscaling through Direct3D 11. Hybrid rendering combines native-resolution EEVEE subjects with Cycles lighting and environments, processing materials only in a temporary scene copy. Normal F12 rendering remains unchanged.

**Requirements:** Windows x64, Blender 5.1 or newer. Tested with Blender 5.1.1 and Radeon RX 7700 XT. The interface is in Simplified Chinese. Cycles HIP mode requires a compatible AMD HIP device; CPU mode is also available.

![RRA panels](panels.png)

## Install and use

1. Download `rra_render-0.3.0.zip` from Releases. In Blender, go to Edit → Preferences → Get Extensions → Install from Disk and select the ZIP without extracting it.
2. Open a scene and select RRA in the 3D View sidebar (N) or Render Properties. Start with Native (原生) and Current Frame (当前帧). Use an absolute output path for an unsaved scene.
3. For hybrid rendering, open the Hybrid Render (混合渲染) panel. Choose a subject collection or the current selection/armature, check the layer assignment, and render a hybrid single frame first. Test a short moving range before rendering an animation.

## What's new in 0.3.0

- **Hybrid animation:** render native-resolution EEVEE subjects and Cycles environments across a frame range, with synchronized camera and poses. Optional EXR layer exports are available.
- **Flexible subject selection:** select a collection or an armature/objects; optionally follow bound meshes and children. A foreground collection can preserve transparent occluders.
- **Environment FSR:** optional FSR 1 on the Cycles environment in scene-linear color, keeping the subject at native resolution. The contact-area enhancement is optional and may increase render time.
- **Environment reuse:** conservatively reuse a verified static environment inside a job; motion, cuts, frame gaps, deforming geometry and dynamic dependencies can invalidate or disable reuse.
- Retains the previous edge protection, optional final-PNG deflicker, native subject-region patch (single-engine FSR) and single-frame quality probe.

Open [Motion.blend](examples/Motion.blend), where 01 · Pilot is selected. Check the layers, render a hybrid single frame, then try Hybrid Animation. See the [detailed guide and benchmark data (Chinese)](P1.5.md) or [watch the 72-frame sample](examples/Motion.mp4).

![Hybrid animation example](examples/Motion.png)

![Hybrid render panel](hybrid_panel.png)

## Performance and limitations

Original 1280 × 720 tests on the RX 7700 XT: eight moving frames took 14.35 s with a native environment and 12.97 s with Balanced FSR; eight frozen frames took 12.36 s without reuse and 6.01 s with reuse (seven hits). The full 72-frame moving shot took 93.79 s with no environment reuse. These are one-machine, one-run comparisons, not a promise of equivalent quality or speed in other scenes. See [benchmark CSV](qa/hybrid_bench.csv) and [motion frame CSV](qa/motion_frames.csv).

Single-engine Native mode outputs RGBA PNG. Single-engine FSR accepts opaque sRGB and produces RGB PNG; Quality/Balanced/Preview use approximately 77%/67%/50% of target width and height. FSR 1 is spatial upscaling, not frame generation. Hybrid mode requires an opaque environment, composites in scene-linear space and bypasses the original compositor, Freestyle, video sequencer and multiview. Complex transparency, refraction, hair, volumes, simulations and external dependencies need scene-specific testing. The environment cache may need to be disabled for custom dependencies; a moving subject can change reflections and shadows. Hybrid animation outputs PNG sequences, optionally separate EXR layers; no built-in video encoding or automatic resume. A temporary background scene may require extra system/GPU memory and disk space.

## Build and test

The matching source includes Python, C++/HLSL, AMD FSR 1 headers, a prebuilt Windows x64 DLL, original examples and QA scripts. Install Visual Studio Build Tools (C++ x64) and a Windows SDK with fxc, then run `build.cmd`. Use Blender's extension CLI to validate and package `addon/`. See the Chinese README for commands and test setup.

For this release, the original ZIP was validated and installed in an isolated Blender 5.1.1 profile. All ten QA scripts passed on the RX 7700 XT, including the full 72-frame hybrid animation and four environment benchmark cases (seven cache hits for the eight frozen frames). Other GPUs and scenes have not been independently verified.

## License

RRA's own code: [GPL-3.0-or-later](LICENSE). AMD FSR 1 headers retain the original MIT notices; see [AMD-NOTICE.txt](addon/AMD-NOTICE.txt). This is an independent Blender extension, not an official AMD or Blender product.
