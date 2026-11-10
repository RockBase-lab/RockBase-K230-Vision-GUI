# Board probes

One-shot scripts that run **on the board** over USB serial and exit. They exist
so a measurement recorded in `docs/` can be reproduced instead of trusted.

## Running one

```powershell
python tools/_run_remote.py tools/probes/_probe_sensor_release.py
python tools/_run_remote.py --lvgl tools/probes/_probe_chart_perf.py
python tools/_run_remote.py COM9 115200 tools/probes/_probe_tz_hash.py
```

Always add `--lvgl` when the script creates any `lv` object or calls
`lv.task_handler()`; the flag injects the same display initialisation the GUI
uses. Without it the first widget creation hangs the board.

Never pipe a probe through a line filter. `Select-Object -Last N`, `grep` and
`Select-String` buffer until the process exits, so a probe that legitimately
never returns (anything that ends in `launcher.run()`) prints nothing at all and
looks identical to a wedged board.

Every probe terminates on its own. `canmv_driver.py run` keeps the port open
after the script ends and is not suitable for this purpose.

## Rules that keep the board alive

1. Soft reset (Ctrl-D) after deploying a `.py`, and delete the module from
   `sys.modules` inside a probe that re-imports changed code. Bytecode caches
   survive soft resets in practice. A stale cached module shows the **old
   constants**, so a deployed one-line fix looks like it did nothing: purge
   `apps.app_<name>`, `apps`, `apps.error`, `ui.beep`, `launcher` and
   `camera_fov` before importing anything under `factory/gui`.
   **`del sys.modules["apps.app_settings"]` is not enough.** `from apps import
   app_settings` then returns the stale module object, which keeps its own
   `config` (or any other) binding, so the probe and the app read two different
   instances and the numbers look plausible but come from the wrong object.
   Also `delattr(apps, "app_settings")`, or `del sys.modules["apps"]` as well,
   and assert `app_module.config is config` before trusting a reading.
2. Wrap audio and camera teardown in `try`/`finally`. A leaked PDM or AO handle
   cannot be cleared by any reset short of a power cycle. See
   `docs/reset-matrix.md`.
3. Proxy `stop()`/`deinit()` to the real sensor when substituting a stub, or the
   capture device stays claimed.
4. Never delete the LVGL active screen.
5. Run one command at a time. Chaining commands with `;` in a single shell line
   makes the serial guard's process cleanup match the parent shell.
6. A host-side disconnect does not stop the on-board script; the port then
   opens but returns nothing.
7. Never call `kpu.get_output_tensor()` before `kpu.run()`. It blocks in the
   native layer with no exception and no output, and the serial link dies with
   `ClearCommError`; only a power cycle recovers it. To learn a model's output
   layout, run it once on a synthetic frame first.

Two frame-synthesis traps, both hit while building the scan probe:

- Integer colours passed to `draw_rectangle` on a GRAYSCALE image are
  interpreted as RGB, so `255` draws blue with luminance 29. White is
  `0xFFFFFF`.
- On the host side, `qrcode.get_matrix()` returns `True` for **dark** modules.
  Inverting the polarity makes `find_qrcodes` fail to see the code.

See `docs/pitfalls.md` for the full trap index.

## Index

| Script | What it measures |
| --- | --- |
| `_probe_sensor_release.py` | Sensor singleton state and whether stop/deinit frees it |
| `_probe_vision_exit.py` | Vision exit path without a snapshot |
| `_cap_vision_full.py` | Immersive screen has no status bar; content is full screen |
| `_probe_cam_unavailable.py` | Missing-camera panel through the real launcher |
| `_probe_cam_apps_all.py` | Camera apps under constructor failure and runtime drop |
| `_probe_scan_app.py` | QR detection with a synthetic frame |
| `_gen_qr_matrix.py` | Host-side QR matrix generation for the scan probe |
| `_cap_faces_num.py` | Face app detection count and layout |
| `_probe_face_name.py` | Face group display name in the on-board source |
| `_probe_face_dots.py` | Face app landmark slices stay in sync with their boxes |
| `_probe_face_conf_sweep.py` | Box count against confidence threshold on one captured frame |
| `_probe_face_points_cost.py` | `lv.line` mesh cost and landmark model chain timings |
| `_probe_face_points_app.py` | Points app through the real launcher: frame rate, views, points |
| `_probe_face_mesh.py` | Triangulated mesh draw cost on real face geometry |
| `_cap_face_points.py` | Points app screen capture for host-side viewing |
| `_probe_landmark_assets.py` | Landmark model files and the aidemo symbols that exist |
| `_probe_landmark_dump.py` | Dumps the 106 landmark screen coordinates of one face |
| `_probe_plate_assets.py` | Plate model files on board and the aidemo symbols that exist |
| `_probe_plate_contract.py` | Plate model output dims, post-process layout, crop layout |
| `_probe_plate_crop_args.py` | Quad argument form for `ocr_rec_preprocess` (list of float ndarrays) |
| `_probe_plate_crop_layout.py` | Input layout the crop pre-process expects (CHW) |
| `_probe_plate_rec_chain.py` | Crop channel count and the recognition kpu on a crop |
| `_probe_plate_rec_input.py` | Colour vs grey crop: which reaches the right plate text |
| `_probe_plate_channel_order.py` | Channel order of `to_numpy_ref()` on an RGB888 image |
| `_probe_plate_det_domain.py` | Whether the plate post-process honours `display_size` (it does not) |
| `_probe_plate_det_sig.py` | Argument semantics of both plate post-processes (LPD_640 hangs) |
| `_probe_plate_geometry.py` | Colour-scan ground truth vs the detected quad, crop export |
| `_probe_plate_app.py` | Plate app in the real launcher: known photos, vote logic, camera loop, teardown (needs `--lvgl`) |
| `_probe_plate_stability.py` | Crop strategies per character confidence on degraded frames |
| `_probe_plate_widen.py` | Symmetric widening vs the raw quad, on four plate sizes |
| `_probe_plate_right_widen.py` | Right-edge-only widening; scores each strategy out of seven frames |
| `_probe_plate_stability_run.py` | 20 s live run: raw reading distribution vs displayed label |
| `_probe_plate_live_diag.py` | Live frame: every raw box with its score, gate verdict, and decode |
| `_probe_plate_scores.py` | What each post-process return element holds (quads, rects, scores) |
| `_probe_plate_frametime.py` | Per-segment cost of one plate iteration inside the real loop |
| `_probe_plate_loopvar.py` | Preview rate for three loop structures (detect every frame / every 2nd / none) |
| `_probe_plate_sensor_order.py` | Whether the RGBP888 plane order matches the RGB888 packed order |
| `_probe_plate_font.py` | Baked CJK plate font loads and renders (needs `--lvgl`) |
| `_probe_plate_caption_style.py` | Caption font size and ink colour (needs `--lvgl`) |
| `_cap_plate.py` | Captures the caption region to a PNG for visual checks (needs `--lvgl`) |
| `_cap_vision_folder.py` | Captures the Vision flyout, where member icons are actually drawn |
| `_probe_imu_tear.py` | Read tearing signature at exactly 256 LSB |
| `_probe_imu_lock.py` | Locking sequence effect on peak-to-peak and outliers |
| `_probe_imu_accuracy.py` | Noise, offset and magnitude for a static board |
| `_probe_imu_pages.py` | Three-page paging, wrap-around, small-drag rejection |
| `_probe_real_launcher.py` | App inside the real launcher: touch, errors, frame rate |
| `_probe_dash_dir.py` | Dashboard direction from geometry, no screenshot |
| `_probe_dash_cost.py` | Dashboard geometry and flush cost per frame |
| `_probe_motion_rate.py` | I2C read cost and step interval |
| `_probe_motion_render.py` | Text width and repaint cost |
| `_probe_motion_50hz.py` | Live-row cost: 7 labels against 70 |
| `_probe_motion_50hz_verify.py` | Five-second frame-rate statistics |
| `_probe_motion_slowframe.py` | History-row fill under a slow loop |
| `_probe_acc_cal.py` | Six-face calibration maths and file round-trip |
| `_probe_battery_adc.py` | ADC5 divider: read method agreement, pair-read corruption, enable-pin effect |
| `_cap_acc_cal.py` | Calibration dialog states, snapshotted |
| `_probe_chart_perf.py` | Chart cost against point count |
| `_probe_chart_dir.py` | Chart method and constant inventory |
| `_probe_kb_layer.py` | Keyboard layer construct, poll, mode guard |
| `_cap_kbnum.py` | Keyboard snapshot on the symbol page |
| `_cap_kbtxt.py` | Keyboard snapshot on the text page |
| `_probe_beep_race.py` | Click-sound off-time under a blocking C call |
| `_probe_tz_hash.py` | Sha256 of the timezone wheel bitmaps |
| `_probe_sensor_crop.py` | Crop rectangle the firmware keeps for an 800x480 preview |
| `_probe_sensor_fov.py` | Explicit crop window: stored attributes, snapshot cost, saved frames |
| `_probe_fov_channels.py` | Shared window on both channels, per-format snapshot cost |
| `_probe_scan_detect_cost.py` | `find_qrcodes` at 640x480 against 800x480 |
| `_probe_vision_fps.py` | Vision app in the real launcher: frame rate and box count |
| `_probe_pose_kp.py` | Pose models on board, post-process layout, keypoint offset, skeleton draw cost |
| `_probe_pose_app.py` | Pose app in the real launcher: frame rate, views, person filter |
| `_cap_pose.py` | Pose app screen capture for host-side viewing |
| `_probe_recognize_assets.py` | Recognition models, the feature database directory, aidemo symbols |
| `_probe_storage_persist.py` | Free space on `/sdcard` vs `/data` and whether a marker survives a reset |
| `_probe_storage_api.py` | `os.rename`/`remove`/nested `mkdir`, json, float32 round-trip |
| `_probe_ulab_feature.py` | Vectorised vs Python-loop normalise and dot on 512 floats |
| `_probe_recognize_model.py` | Verification chain: memory, shape, timing, same-subject scores |
| `_probe_recognize_app.py` | Recognize app end to end: enroll, reload, match, delete, fps |
| `_probe_rec_photo.py` | Photo enrollment: PHOTO switch, src tagging, match filter, persistence |
| `_probe_tts_measure.py` | TTS pipeline: model load, synthesis cost, ASCII names, heap |
| `_probe_tts_leak.py` | Three load/release cycles plus the `ttszh` frontend, to prove no leak |
| `_probe_tts_level.py` | Greeting peak/RMS and envelope, to see whether a name is voiced at all |
| `_probe_tts_pinyin.py` | Which text forms the frontend speaks: Latin, plain pinyin, tone marks, Han |
| `_probe_tts_names.py` | Rebuild all greetings and assert every name segment carries audio |
| `_probe_loudness.py` | Peak/RMS/crest of the recorded audio against the greetings |
| `_probe_no_voice.py` | Greeting files vs enrolled identities, plus the persisted switches |
| `_probe_voice_restore.py` | Turn the greeting switch back on and verify every WAV is readable |
| `_probe_tts_frac.py` | Compression threshold sweep: which value actually raises the RMS |
| `_probe_tts_floor.py` | Gain-floor sweep, to show the compressor has plateaued |
| `_probe_greet.py` | Greeting trigger matrix, playback completion, stream cleanup |
| `_probe_greet_switch.py` | Identity switches A->B, A->B->A, busy player, frozen frames, cooldown expiry |
| `_probe_greet_bench.py` | Per-block cost split: stereo conversion, WAV read, blocking write |
| `_probe_pa_pin.py` | Amp enable (GPIO71) ownership: reuses the live GUI module, so one resident Pin survives gc and enable/disable |
| `_probe_pa_hiss.py` | A/B for the idle hiss: floating enable vs driven low, operator listens per phase |
| `_cap_face_recognize.py` | Screen capture of the Recognize app with a match |
| `_cap_recognize_empty.py` | Screen capture of the empty-database panel |
| `_probe_back_out.py` | Layered CANCEL ladder on the real launcher, incl. page restore |
| `_probe_liveness_model.py` | Liveness output index, and both crop modes on the same frame |
| `_probe_liveness_app.py` | Liveness app end to end: verdict, presets, freeze, fps |
| `_probe_ocr_app.py` | OCR app in the real launcher: open cost incl. font, scan time, lines, teardown (needs `--lvgl`) |
| `_probe_ocr_poem.py` | Dictionary character inventory and a multi-line scan in reading order (needs `--lvgl`, camera on text) |
| `_probe_ocr_boxes.py` | Raw `ocr_post_process` box count vs the app's size filter and cap |
| `_probe_ocr_charset.py` | Prints, as base64, the dict characters outside the GB2312 level-1 range |
| `_probe_ocr_vocab.py` | Prints the whole recognition vocabulary, to diff against the baked font |
| `_probe_ocr_font_full.py` | Load cost of the full-vocabulary font and a glyph-advance sanity check |
| `_probe_ocr_glyphs.py` | Advance of previously-boxed characters against a control string |
| `_probe_pool_lifecycle.py` | Pooled kpu count across open/close of every app (needs `--lvgl`) |
| `_probe_ocr_stall.py` | Per-frame cost after opening an app through the real launcher (needs `--lvgl`) |
| `_cap_ocr_result.py` | Result view geometry (12 labels, reading order, no overlap) plus a band capture (needs `--lvgl`) |
| `_probe_preload_budget.py` | Whether every GUI kmodel can stay resident at once, and the heap cost |
| `_probe_preload_run.py` | Inference still works with all ten GUI models resident |
| `_probe_boot_budget.py` | Per-item boot cost for fonts, the OCR dictionary and thirteen kmodels (needs `--lvgl`) |
| `_probe_boot_preload.py` | Whole boot preload plus app open cost with everything resident (needs `--lvgl`) |
| `_probe_boot_anim.py` | Progress-bar percentage trace: intermediate frames per step and the motion cost (needs `--lvgl`) |
| `_cap_boot_bar.py` | Captures the progress bar at two percentages, to verify it renders (needs `--lvgl`) |
| `_probe_splash_version.py` | Splash alone with geometry and a full-screen dump, for the version label (needs `--lvgl`) |
| `_probe_net_boot_vs_app.py` | Boot connect path against the Wi-Fi app path, in one process |
| `_start_launcher_cold.py` | Start the GUI with every factory module purged, as a power-on would |
| `_cap_run.py` | Run a display probe as a subprocess, capture raw output |
| `_start_launcher.py` | Start the on-board GUI with a single exec |
| `_probe_settings_app.py` | Settings app: row counts, toggle/stepper behaviour, scroll extent (needs `--lvgl`) |
| `_probe_settings_shot.py` | Settings app screen capture for layout review (needs `--lvgl`) |
| `_probe_memory_view.py` | What memory Python can report: GC heap size, and the absence of any system/MMZ query |
| `_probe_heap_growth.py` | Whether the GC arena grows on demand, and how large a contiguous block still fits |
| `_probe_desktop_pages.py` | Desktop page 1, page 2 and a folder flyout in one run, with member icons checked on disk (needs `--lvgl`) |
| `_probe_page_swap.py` | Page assignment after an APPS reorder, plus a capture of both pages (needs `--lvgl`) |
| `_probe_lv_fonts.py` | Which built-in fonts this firmware actually exposes, with line heights |
| `_probe_stepper_size.py` | Settings stepper geometry (row, buttons, value) and a capture (needs `--lvgl`) |
| `_probe_stepper_extremes.py` | Stepper at 100% and 20%: value never overlaps the minus button (needs `--lvgl`) |
| `_probe_pool16.py` | Sixteen kmodels loaded in registry order, with the heap after each |
| `_probe_pool16_infer.py` | One inference per resident model: latency and heap stability |
| `_probe_boot_gui.py` | Full boot path (tiles, fonts, dict, 16 models) then the home screen (needs `--lvgl`) |
| `_probe_all_apps.py` | Opens every vision/face app once: fps, detections, errors, heap (needs `--lvgl`) |
| `_probe_anchor_apps.py` | Person/Fall/Hand anchor-based decode: shapes, scores, coordinates |
| `_probe_person_scores.py` | Where the confidences actually live in the yolov5 output |
| `_probe_seg_orient_apps.py` | Segment and Orient through the real launcher, with the mask buffer state |
| `_probe_seg_sig.py` | Segment output tensor signature, for the "list is too short" failure |
| `_probe_seg_clear.py` | Whether `segment_postprocess` clears the buffer it is given |
| `_probe_segment_shot.py` | Segment mask alignment: separate mask RLE and same-crop preview JPEG (needs `--lvgl`) |
| `_probe_argb_dsc.py` | ARGB overlay paths: what `as_lvgl_img_src` and `img_dsc_t` accept |
| `_probe_face_parse.py` | face_parse contract: output shape, A/B coordinate conventions, cost |
| `_probe_face_parse_write.py` | Whether `face_parse_post_process` writes pixels and clears the buffer |
| `_probe_mask_app.py` | Mask app end to end: fps, parsed faces, and non-zero alpha in the mask |
| `_probe_hand_kp.py` | handkp_det contract: load cost, (1,42) output, crop/decode, angle-rule gesture |
| `_probe_gesture_app.py` | Gesture app end to end through the launcher: fps, gestures seen, skeleton visibility |
| `_probe_17_resident.py` | Gesture opened on top of the 16 preloaded boot models: handkp_det as a 17th resident kpu |
| `_reset_hard.py` | `machine.reset()`, the only reset that releases a Sensor the GUI still owns |
| `_probe_firmware_id.py` | `os.uname()` identity, used to confirm which board defconfig the image was built from |
| `_probe_capture_caps.py` | Which transfer encodings the firmware supports for a screen capture (RLE, zlib, JPEG) |
| `_probe_capture_jpeg.py` | Full-screen capture through the JPEG encoder instead of RLE |
| `_probe_i18n_desktop.py` | Desktop in en and zh: tile cache hits per language, folder flyout labels, and one capture of each (needs `--lvgl`) |
| `_probe_i18n_apps.py` | Load cost of the two UI CJK faces and captures of Settings/Battery/Audio/Network/Gallery/Touch in zh (needs `--lvgl`) |
| `_probe_i18n_cjk_box.py` | The 22 px dialog face: IMU calibration prompt and the Face Recognize status bar in zh, both previously boxed (needs `--lvgl`) |
| `_probe_i18n_gesture_bar.py` | Gesture status field: a label built from `--` that later gets a Chinese token, through the real `_update_stat` (needs `--lvgl`) |
| `_probe_i18n_charset.py` | Renders every zh character in `NAMES` + `STRINGS` with the 16 px face in one grid, so a missing glyph shows as a box (needs `--lvgl`) |
| `_cap_readme_ui.py` | README screenshots: desktop pages, both folder flyouts, Settings/Audio/IMU/Gallery/Network |
| `_cap_readme_ui2.py` | README screenshots: Battery (after a real reading) and Touch |
| `_cap_readme_i18n.py` | README screenshots: desktop and Settings in both languages, language set in memory only (needs `--lvgl`) |
| `_cap_readme_splash.py` | README screenshot: boot progress bar at a realistic mid-boot state |
| `_cap_readme_vision.py` | README screenshots: Faces, Detect, Pose, OCR, Plate in one run |
| `_cap_readme_ocr.py` | OCR with a completed scan (freezes, runs detect plus recognise, snaps the result) |
| `_cap_readme_detect.py` | Detect app after the pipeline settles, with the detected class printed |
| `_cap_readme_plate.py` | Plate app after the streak vote produces a caption |
| `_cap_readme_pose.py` | Pose app once the skeleton is drawn, with the person count printed |
| `_cap_readme_face_points.py` | Points app once a face is locked, in the Mesh view |
| `_cap_readme_gesture.py` | Gesture app snapped the moment the expected label is held (`EXPECT` at the top) |
| `_cap_readme_imu.py` | IMU app, all three pages in one run, with the attitude printed per page |
| `_cap_readme_swipe.py` | Desktop swipe: 14 stills at known pager offsets for the README GIF |

Snapshot probes print a run-length encoded frame plus base64 blocks. Pipe that
output through a file, then decode it with
`python tools/decode_lv_snapshot.py <capture.txt> "tmp/shot_%s.png"`. Redirect
with Python rather than a shell `>` operator, which may re-encode the file.
