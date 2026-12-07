import bpy
import os
import sys
import time
import argparse

# sample usage:
# Perspective cameras -> EEVEE
# Fisheye / panoramic cameras -> Cycles

# blender -b three_people.blend --python render_cameras.py -- ./images/three_people 

def parse_args():
    # Retrieve arguments after '--'
    argv = sys.argv
    args = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument('output_dir', nargs='?', default='./images/temp')
    parser.add_argument('legacy_engine', nargs='?')
    parser.add_argument('--camera-index', type=int)
    parser.add_argument('--canonical', action='store_true')
    parser.add_argument('--frame-start', type=int)
    parser.add_argument('--frame-end', type=int)
    parser.add_argument('--strict-gpu', action='store_true')
    options = parser.parse_args(args)
    if (options.frame_start is None) != (options.frame_end is None):
        parser.error('frame-start and frame-end must be specified together')
    if options.frame_start is not None and options.frame_end < options.frame_start:
        parser.error('frame-end precedes frame-start')
    output_dir = options.output_dir
    output_dir = os.path.abspath(output_dir)
    print(f"[*] Output directory: {output_dir}")
    return output_dir, options

def configure_engine(scene, engine):
    """Configure the selected engine for each camera."""
    if engine == "CYCLES":
        scene.render.engine = 'CYCLES'
        active_device_type = 'CPU'

        # Configure Cycles GPU acceleration for this camera.
        try:
            cprefs = bpy.context.preferences.addons['cycles'].preferences
            cprefs.get_devices()
            gpu_configured = False

            for device_type in ('OPTIX', 'CUDA', 'METAL', 'OPENCL'):
                try:
                    cprefs.compute_device_type = device_type
                    cprefs.get_devices()
                    gpu_devices = [
                        device for device in cprefs.devices
                        if device.type == device_type and device.type != 'CPU'
                    ]
                    if gpu_devices:
                        for device in cprefs.devices:
                            device.use = device in gpu_devices
                        print(f"[*] Cycles compute device set to: {device_type}")
                        print(f"[*] Activated GPUs: {', '.join(device.name for device in gpu_devices)}")
                        gpu_configured = True
                        active_device_type = device_type
                        break
                except Exception:
                    continue

            if not gpu_configured:
                raise RuntimeError("No compatible GPU devices found or activated.")
            scene.cycles.device = 'GPU'
        except Exception as exc:
            print(f"[WARN] Failed to configure GPU for Cycles, falling back: {exc}")
            scene.cycles.device = 'CPU'
            print("[*] Proceeding with CPU rendering...")

        # Keep the existing Cycles settings unchanged.
        # for faster rendering
        scene.render.use_persistent_data = True
        scene.cycles.use_auto_tile = True
        scene.cycles.tile_size = 2048

        scene.cycles.use_adaptive_sampling = True
        scene.cycles.samples = 10
        scene.cycles.adaptive_min_samples = 4
        scene.cycles.adaptive_threshold = 0.08

        scene.cycles.use_denoising = True
        if active_device_type == 'OPTIX':
            scene.cycles.denoiser = 'OPTIX'
        scene.cycles.preview_samples = 8
        
        scene.cycles.max_bounces = 4
        scene.cycles.diffuse_bounces = 2
        scene.cycles.glossy_bounces = 1
        scene.cycles.transmission_bounces = 2
        scene.cycles.transparent_max_bounces = 4
        scene.cycles.volume_bounces = 0
        scene.cycles.caustics_reflective = False
        scene.cycles.caustics_refractive = False

        print("[*] Cycles sampling and bounce optimization parameters applied.")
    else:
        try:
            scene.render.engine = 'BLENDER_EEVEE_NEXT'
        except Exception:
            scene.render.engine = 'BLENDER_EEVEE'
        print("[*] Render engine set to EEVEE (Real-time GPU Rasterization).")

def get_engine_for_camera(cam):
    # Perspective cameras use EEVEE.
    if cam.data.type == 'PERSP':
        return "EEVEE"

    # Blender fisheye cameras are panoramic cameras and require Cycles.
    if cam.data.type == 'PANO':
        return "CYCLES"

    # Use EEVEE for other camera types unless explicitly changed.
    return "EEVEE"

def main():
    output_base_dir, options = parse_args()
    scene = bpy.context.scene
    if options.frame_start is not None:
        if options.frame_start < scene.frame_start or options.frame_end > scene.frame_end:
            raise ValueError('requested frames exceed the working scene range')
        scene.frame_start, scene.frame_end = options.frame_start, options.frame_end
    
    # Output image format settings
    scene.render.image_settings.file_format = 'PNG'
    scene.render.image_settings.color_mode = 'RGB'
    scene.render.image_settings.color_depth = '8'
    scene.render.image_settings.compression = 15    # faster disk write
    
    # Detect and sort all camera objects
    cameras = sorted(
        [
            obj for obj in scene.objects if obj.type == 'CAMERA' and not obj.hide_render
        ], 
        key=lambda x: x.name
    )
    
    if not cameras:
        print("[ERROR] No camera objects found in the scene!")
        sys.exit(1)
    if options.camera_index is not None and not 0 <= options.camera_index < len(cameras):
        raise ValueError('camera index is outside the complete sorted camera inventory')
        
    print(f"[*] Found {len(cameras)} cameras: {[cam.name for cam in cameras]}")
    print(f"[*] Target frame range: {scene.frame_start} ~ {scene.frame_end}")
    
    # Render sequence for each camera
    for cam_idx, cam in enumerate(cameras):
        if options.camera_index is not None and cam_idx != options.camera_index:
            continue
        # Setup engine configurations
        engine = get_engine_for_camera(cam)
        configure_engine(scene, engine)
        if options.strict_gpu and engine == 'CYCLES' and scene.cycles.device != 'GPU':
            raise RuntimeError('benchmark requires Cycles GPU; CPU fallback is disabled')

        # Format folder name: Cam_0, Cam_1, etc.
        cam_tag = f"Cam_{cam_idx}"
        cam_output_folder = os.path.join(output_base_dir, cam_tag)
        if options.canonical:
            cam_output_folder = os.path.join(output_base_dir, f'C{cam_idx + 1:03d}', 'rgb')
        os.makedirs(cam_output_folder, exist_ok=True)
        
        # Switch active camera (inherits camera rotation, location, and FOV)
        scene.camera = cam
        
        # Set file prefix: images/Cam_0/0001.png
        scene.render.filepath = os.path.join(cam_output_folder, "")
        
        print(f"\n==========================================")
        print(f"[*] Rendering camera [{cam_idx + 1}/{len(cameras)}]: '{cam.name}' -> {cam_output_folder}")
        print(f"[*] Camera type: {cam.data.type} | Render engine: {engine}")
        print(f"==========================================")
        
        # Render the full animation sequence
        t0 = time.time()
        bpy.ops.render.render(animation=True)
        dt = time.time() - t0
        print(f"[+] Done in {dt:.2f}s ({dt / (scene.frame_end - scene.frame_start + 1):.3f} s/frame)")
        
    print(f"\n[SUCCESS] All {len(cameras)} camera sequences rendered to '{output_base_dir}'.")

if __name__ == "__main__":
    main()
