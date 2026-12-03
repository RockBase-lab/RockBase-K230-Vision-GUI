# Pitfall index

A cross-cutting list of the traps that cost the most time on this board. Each
entry is one line: what you see, why it happens, what to do instead.

This file exists because the traps span the framework, the silicon and the
workflow, so no single source file can own them. Detail lives in the topic
documents; this is the checklist you scan before writing code.

- `docs/board-ai-runtime.md` — ai2d, KPU, post-processing
- `docs/lvgl-binding.md` — the LVGL binding, layout, touch
- `docs/board-hardware.md` — sensors, audio, camera, video
- `docs/performance-budget.md` — costs and the 20 ms budget
- `docs/reset-matrix.md` — which reset clears which failure

---

## A. Traps that hang the board

Recovery for every entry here is a power cycle. Programmatic resets do not help.

| Symptom | Cause | Do instead |
|---|---|---|
| An app shows the "camera unavailable" panel although the camera works | A `NameError` inside the app's second half is caught by its own `except BaseException` and converted to `AppUnavailable` | Run `python -m pyflakes` on the file; `py_compile` passes such a file |
| Deploy hangs forever after printing the file count | Stock `enter_raw_repl()` relies on pyserial 2.x `interCharTimeout`, which 3.x ignores, so `serial.timeout` stays None on a silent board | Use `_serial_guard.open_board()`, which carries timeouts on every step |
| Deploy aborts with `OSError: [Errno 1] EPERM` at a random file | Transient FAT error on `open('wb')`, **not** a lock: the same call succeeds on retry, and the file is not held | Retry the snippet with a short backoff; do not remove the file first |
| A file on the board is 0 bytes after an interrupted push | `open('wb')` truncates before the first chunk is written, so an aborted transfer leaves the file empty | Retry per file and re-verify sizes; `launcher.py` truncated leaves the GUI dead until it is re-pushed |
| A cancelled push makes the next run soft reset the board | It left the board in the raw REPL, where Ctrl-C produces no echo, so the guard reads silence as "GUI owns the board" | Send Ctrl-B (leave raw REPL) before handing the port to the guard |
| Long transfer drops at a random percentage | `%r` encoding escapes non-ASCII source up to 4x, stretching the transfer | Send base64 chunks (1.33x, stays printable) |
| No serial echo, no REPL response | Declared the ai2d input as packed (`RGB_packed`) while passing `[1, 3, H, W]` | Use `RGBP888` with the matching declaration |
| No serial echo after binding a video layer | Stream resolution is not 800x480 | Validate `w == 800 and h == 480` before creating the decoder |
| Hard hang, nothing responds | Called `close()` on an audio stream without `stop_stream()` first | Always `stop_stream()` then `close()` |
| Board is dead after a render | A variable TTF produced by `fontTools instantiateVariableFont` | Use an official static build |
| Board is dead, no Python exception | Allocated a large RGB565 canvas | Draw with `lv.line` and `lv.obj`; ARGB8888 canvas for large areas is also too slow |
| `kd_mpi_ai_set_pdm_clk failed:-1` | PDM input handle leaked | Close streams in `finally`; only a power cycle clears it |
| `kd_mpi_ao_enable_chn failed:-1` | Audio output handle leaked, or the Vision app left mpp resources | Same; power cycle |
| `kd_mpi_vdec_attach_vb_pool failed`, pool id reaching -1 | Decoder destroy raised before the VB pool was released | Repair the pool manually when channel destruction fails |
| `OSError: sensor(N) is already inited` while no probe of yours is running, and the serial log still shows the app's own output (for example `[Vision] mouse 0.70`) before the REPL prompt | The GUI is sitting on a camera app and owns the singleton; nothing in your session created it | `python tools/probes/_reset_hard.py` (`machine.reset()`), then run the probe. Ctrl-D and `stop()/deinit()` do not release it. Deploying also leaves the GUI on a camera app when the last thing you did was open one |
| `OSError: sensor(N) is already inited` | A second `Sensor()` in the same VM, or an earlier probe died before `destroy()` and left the first one claimed | `machine.reset()`, not Ctrl-D; and wrap probe bodies in `try/finally` so the camera is always released |
| Touch completely dead | Deleted the LVGL active screen | Load another screen first |
| Serial drops with `ClearCommError` / `OSError 995` | A KPU runtime tensor was never released | Release every tensor after `to_numpy()` |
| Probe stops right after `load_kmodel`, then the serial link dies with `ClearCommError` / `PermissionError(13)` | Called `get_output_tensor()` before `kpu.run()`; the native call blocks with no exception and the board never returns | Call `get_output_tensor()` only after `run()`; to inspect a model, run it on a synthetic frame first |
| Board wedges inside `aidemo.licence_det_postprocess` with no exception | Passed the raw `to_numpy()` array; the function wants the `AIBase` results **list** (`[ndarray]`), and a bare ndarray hangs the native layer | Pass `results` as a one-element list, or use `yolo_license_plate_det_postprocess` with the `yolo_license_plate_det` model |
| Board unresponsive mid-probe | Created an `lv` widget without display initialisation | Run the probe with the `--lvgl` flag |
| Board wedges while loading the 9th kmodel, no exception, serial dies with `PermissionError(13)` | Reported once with the three Detect alternates loaded out of registry order; **did not reproduce**: all 16 GUI kmodels now load resident and each still infers (measured: heap within 1 KB across the whole set, every inference 27-109 ms, `tools/probes/_probe_pool16.py` / `_probe_pool16_infer.py`). Seventeen resident is also safe when reached in production order — Sensor built at sixteen, then the app loads its extra model (`_probe_17_resident.py`: Gesture with handkp_det as the 17th ran 71 frames, 0 errors) | Load models in registry order through `model_pool`; construct the Sensor before loading an app's on-demand model; if a wedge ever returns, bisect the load order before blaming the count |
| Board wedges inside `ai2d.run()` with no exception, serial dies | Fed a non-contiguous slice of `img.to_numpy_ref()` (e.g. `[100:500, 200:600]`) straight into ai2d; the reference is not contiguous and the native layer hangs | Run ai2d on the whole frame, or copy the crop to a contiguous array first; apps feed full `snapshot()` frames, which is why only a hand-rolled probe hits this |

## B. Traps that fail silently

No exception, wrong result. These are more expensive than crashes because
nothing points at the cause.

### AI and imaging pipeline

| Symptom | Cause | Do instead |
|---|---|---|
| The photo contains much more scene than the viewfinder showed | `crop=True` picks the largest integer downscale window, keeping 1600x960 of a 1920x1080 sensor for an 800x480 output | Set an explicit window at the output aspect (`camera_fov.set_preview`) |
| An object is visible in the preview but never detected or scanned | The AI/detect channel has a different output aspect, so `crop=True` gives it a different window; the strips only one channel sees are dead | Give both channels the same aspect and the same explicit window |
| Scores collapse to about 0.006 while the same image scores 0.95 on a PC; per-channel statistics still look correct | The AI channel was `RGB888` (packed) while ai2d declared `NCHW_FMT` | Use `RGBP888` on the AI channel |
| Boxes all over the screen | Applied sigmoid before `aidemo`; the scores are raw values that include negatives | Threshold the raw value at 0.3-0.35; apply sigmoid only for display |
| Every detection shifted down by a constant | The post-process does not subtract the letterbox top pad | Subtract `pad_top / scale` (160 for 800x480 into 320) |
| `to_numpy()` fails intermittently after some frames | lvgl image sources and sensor frames form reference cycles | `gc.collect()` every 8 frames |
| Large faces on the right half are invisible | Passed `rgb888p_size` as `[H, W]`, which is used as a clip rectangle | Pass `[W, H + y_off]` = `[800, 640]` for an 800x480 preview |
| Face boxes have no score | RetinaFace post-processing returns four columns only | Do not index a fifth column |
| The first image looks washed out or shifted | Image buffer handed to a widget without holding a reference | Keep the `Image` alive for as long as the widget shows it |
| Plate boxes land ~160 px too low | The plate post-process leaves the letterbox top pad in y | Subtract `pad_top * preview_w / model_w` (160 for 800x480 into 640) |
| Passing a different `display_size` to the plate post-process changes nothing | The argument is ignored by that routine; only its `rgb` argument has an effect, and changing that breaks x | Compensate in Python, do not look for the right display argument |
| A wide plate loses its last character | The detector under-reads the box width by up to 21% at full-frame plate size | Accept it; do not force the box to the plate aspect, which breaks the province character far more often than it helps |
| A clearly readable plate is not detected at all, and moving closer fixes it | A minimum box height or area floor rejected it; a plate at reading distance is only about 20 px tall | Filter on the post-process detection score instead, which measured 0.885 for that plate |
| A size floor does not remove background clutter | The clutter boxes measured 144x48 and 151x61, i.e. taller than a distant real plate | Rank by detection score and validate the decoded string's format; geometry alone cannot separate them |
| The province character decodes as a different province while every digit is right | Single-frame reading, often from a crop that shifted by a pixel or two | Smooth the detector box per plate before cropping; a 1 px box shift was enough to change a character |
| The plate box is a rotated quad and the crop looks squeezed | The quad was collapsed to an axis-aligned rectangle | Pass the four detected corners through; `ocr_rec_preprocess` rectifies them |
| `ocr_rec_preprocess` raises `expected ndarray` | Passed a Python list of lists | Pass a list of float ndarrays |
| `ocr_rec_preprocess` raises `expected list` | Passed a single ndarray | Wrap the quads in a list |
| `ocr_rec_preprocess` raises `invalid ndarray dtype or layout` | Passed an int16 or uint16 array | Use plain float arrays |
| The crop contains the wrong part of the frame | The frame was passed as `(H, W, 3)` | Pass CHW `(3, H, W)`; `RGBP888` already gives that |
| Recognition returns one unrelated character | The crop was built from a mis-scaled quad, not from the real plate | Compare the quad against a colour scan of a test photo before tuning the model |
| A confidence threshold on the plate recogniser does nothing useful | Its output is logits, not probabilities, and a wrong character can score higher than a right one | Vote over several readings; a threshold cannot separate them |
| Two enrolled people are both recognized as the same name | The multi-angle enrollment session appends whatever is in view, so a different person captured as "angle 2" is stored under that identity and then matches it forever | Refuse a sample that does not resemble the identity's own samples; measured on this database: same person across angles scores at least 0.7655, different people at most 0.7242 |

### Image display

| Symptom | Cause | Do instead |
|---|---|---|
| `ValueError: only support RGB565/RGB888 image` | A JPEG-decoded `Image` was passed to a widget | Convert to RGB888 after scaling |
| ARGB overlay cannot be shown at all | `as_lvgl_img_src` rejects ARGB8888 with "only support RGB565/RGB888" | Build `lv.img_dsc_t({"header": {"cf": lv.COLOR_FORMAT.ARGB8888, "w": W, "h": H}, "data_size": len(buf), "data": buf})` and pass it to `set_src` |
| `ValueError: Value 'ndarray' must be an integer!` | The dsc `data` field was given a ulab ndarray | Give it a `bytearray`; keep an `np.frombuffer` view of the same bytearray for whatever writes pixels into it |
| The overlay widget is visible but shows nothing | The pixels were written into a copy instead of the array the dsc points at, or the previous frame was never cleared | Keep one bytearray for the session and write through a `frombuffer` view (it shares memory on this build), then zero the view with `*= 0` each frame because the post-process leaves everything outside the mask untouched |
| Colours are off by a channel | `image` stores R, G, B but the LVGL format reads B, G, R | `swap_rb()` before use |
| Entire image hue occasionally flips (yellow to blue), next run is fine | Handing cached pixels to LVGL through the helper function; its colour-format handling is unreliable | Build an explicit `lv.img_dsc_t` with `cf = RGB888`; the desktop tiles take that path and never shifted |
| Image looks like a few wrapped bands | The pixel buffer was not the same size as the widget | Match the frame size to the widget, or resize with `copy(x_scale=, y_scale=)` |
| `crop` did nothing and reported no error | Passed the ROI as a positional tuple | Use the keyword form `crop(roi=(x, y, w, h))` |
| The rightmost image column is brighter by about 8 levels | 32 bpp rendering processes four pixels at a time | Make image width a multiple of 4 |
| Shapes drawn on a grayscale frame do not show | Integer colours are interpreted as RGB, so `255` is blue with luminance 29 | Use `0xFFFFFF` for white |
| Text renders as boxes | The font lacks those code points, often the LVGL private-use symbols | Use a font that carries them, or bake a bitmap |
| Everything looks stale after a rebuild | Module bytecode cache survived the soft reset | `del sys.modules[name]` in the probe |

### Layout and widget behaviour

| Symptom | Cause | Do instead |
|---|---|---|
| Content bunched to one side; a row is wider than designed | A default `lv.obj` carries about 20 px of padding | `set_style_pad_all(0, 0)` on every self-built container |
| A bar or fill inside a bordered frame sits off-centre (7 px above, 1 px below) | Child coordinates are inset by the border width as well as the padding, so positioning by padding alone ignores the border and the height overflows it | Put the child at `(0, 0)` with `set_style_pad_all(pad)` on the parent, and size it from `w - 2 * (border + pad)` |
| A thin light line on the panel's right edge | Default `FLAG.SCROLLABLE` produced a scrollbar | `clear_flag(lv.obj.FLAG.SCROLLABLE)` |
| A widget jumped somewhere unexpected and no error was raised | Passed `TEXT_ALIGN.*` to `set_align()`, whose values collide with `ALIGN.*` | Use `set_style_text_align()` for text alignment |
| Tapping an icon body does nothing, its blank edge works | An `lv.obj` child is CLICKABLE by default and swallows the hit without bubbling | `clear_flag(lv.obj.FLAG.CLICKABLE)` on decorative children |
| A single-page scroll container loses clicks | Touch jitter is read as a scroll, which cancels `CLICKED` | `clear_flag(SCROLLABLE)` when there is only one page |
| Landmark dots linger on screen while the next face loses its own | A shared widget pool was hidden by a trailing "visible count" prefix, so one skipped slot shifted every later slice | Clear each slot's own slice when you visit it and index by the item, never by a visible counter |
| Each page is offset by 11 px more than the last | flex `pad_column` defaults to 11 px and `pad_all(0)` does not clear it | `set_style_pad_column(0)` |
| A snappy animation becomes a mid-animation position | A release does not guarantee `SCROLL_END` once momentum is off | Poll the pressed state instead of waiting for the event |
| Text position is off by 4 px between two labels | Mixed proportional and monospace fonts share no baseline | Use the same font family for the whole row |
| Numbers visibly jitter | Right alignment plus a proportional font | Left align, fixed sign, monospace font |
| Short text still draws a wide black bar | Fixed width instead of content sizing | `set_style_max_width` and let the size follow content |
| A font loaded from SD returns `None` and nothing errors | Missing the `A:` drive prefix | `lv.font_load("A:/sdcard/...")` |
| The keyboard shows a tofu box in its last row, and tapping it does nothing | `LV_USE_ARABIC_PERSIAN_CHARS = 1` in the firmware's binding config adds an `أب` key. This project's baked fonts carry no Arabic glyphs, so the label is a box, and `_mode_guard` only bounces the mode back, which leaves the key visible | Build the firmware with a board-specific `lv_conf` that sets the flag to 0 (see `docs/firmware.md`); the Python layer cannot remove the label |
| A font path resolves to nothing | The asset name itself contains `fonts/`, producing `fonts/fonts/` | Keep the directory in the path only once |
| A bin font file is 0 bytes | Inline `open().write()` was never closed | Close the handle explicitly |

### API surface differences

| Symptom | Cause | Do instead |
|---|---|---|
| `TypeError: takes 3 positional arguments` | Style setters require the selector argument | `set_style_max_width(w, 0)` |
| AttributeError on a font object | Some built-in fonts exist in C but are not exported | Try candidates in a loop with try/except |
| Segfault when setting a keyboard map | `set_map` treats the argument as a C pointer | Not callable from Python |
| Charts never update the axis | The method is `set_range`, not `set_axis_range` | `set_range(axis, min, max)` |
| `AttributeError` on `os.path` | Not available in this build | Build paths manually, per-level `mkdir` with `OSError` caught |
| `NameError: __file__` | Code is executed through `exec()` | try/except and fall back to the known directory |
| `pin.value()` reads 0 immediately after `value(1)` on an output pad | An output pad does not read back the level it drives on this build (measured on GPIO71) | Verify an output through the peripheral's effect (light, sound, meter), never by asserting a readback level |
| `AttributeError` on `image.resize` | Declared in stubs but absent at runtime | `copy(x_scale=, y_scale=)` or `mean_pool` |
| `can't convert 'tuple' to str` on `endswith` | Tuple argument unsupported | Test suffix strings individually |
| Array reversal does nothing useful | `flip` and negative-stride slicing are a cyclic shift | Copy into a new buffer |
| Audio doubles in size | `np.clip` promotes int16 to int32 | Clamp with integers without promotion |
| Probe reports 9-24 fps for an app that runs at 50 | Sparse `step()` calls are throttled by the cadence gate | Measure through a real launcher loop |
| A widget reports width 0 | Layout has not resolved yet | Read the context or the snapshot instead |
| `lv.snapshot_take(..., ARGB8888)` raises `MemoryError` in Segment, or wedges after its mask buffer is detached | The 800x480 Segment mask already owns 1.5 MB; a second full-screen ARGB buffer needs another 1.5 MB, and this binding returns `None` for RGB565 snapshots | Dump the mask buffer separately and encode the same-crop preview frame as JPEG; do not detach the mask and retry `snapshot_take` |
| Keypoint arrays are silently skipped as if they were scalars | `hasattr(arr, "__len__")` is **False** for ulab ndarrays, though `len(arr)` works | Test with `try: len(x)`, never `hasattr` |
| A probe reading and the app behave differently, and values look plausible but belong to an earlier run | `del sys.modules["apps.app_<name>"]` alone does not evict the submodule: `from apps import app_<name>` hands back the stale object, which keeps its own `config` / `beep` binding, so the probe and the app hold two instances | Also `delattr(apps, "app_<name>")` (or `del sys.modules["apps"]`), then assert the app module's binding is the one you configured |
| "The 1 GB board has only 4 MB of RAM" or "free memory is nearly exhausted, it cannot take any more" | `gc.mem_alloc() + gc.mem_free()` is the **current** GC arena, and `gc.mem_free()` counts free space only in arenas that already exist. Both start small and under-report: measured, the arena began at 3.95 MB, grew to 6.96 MB while a 3 MB block was held, and returned to 3.95 MB after freeing | Treat a low `gc.mem_free()` as fragmentation risk, not as a ceiling; measure with a large contiguous `bytearray` before concluding memory is short |

### Audio

| Symptom | Cause | Do instead |
|---|---|---|
| A faint hiss comes from the speaker although nothing is playing; it appears at random, often right after power-on | The amp enable pad (GPIO71) was not held at a defined level. Nothing drives it before the first playback, and `_pa_disable` dropped its `Pin` object afterwards; a dropped Pin stops driving its pad on this build, so the NS4150B SHDN floats and the amp can enable itself on the codec's idle noise | Keep one resident `machine.Pin` for the enable and call `audio.device.amp_off()` at boot and after every playback; never let the object go out of scope |
| One take records almost inaudibly although nothing in the code changed, while the next take is fine | The normalisation gain came from the global peak. Measured: a knock reached 30143 LSB against 740 LSB of music, so the gain fell to 1.04 instead of ~21 and the whole take landed at 0.14 % FS | Take the reference from a percentile of active block peaks, not the maximum; a transient above the line must be limited, not allowed to set the gain |
| Playback of quiet material drops in and out, or whole stretches are silent in the WAV | A fixed %FS noise gate. Measured floor 29-64 LSB RMS against a 2 % FS (655 LSB) threshold: the gate never closed on noise after normalisation, but 67.4 % of blocks sat below it, so quiet content was chopped (longest run 15.2 s) | Threshold pauses relative to the clip's own floor and attenuate per block (expander), never per sample against a %FS constant |

### ADC and battery

| Symptom | Cause | Do instead |
|---|---|---|
| The battery span reads about 2.4 V of noise and the raw code alternates between two values (3837 / 3297) | The ADC was sampled while another app owned the camera or KPU; the pattern did not reproduce on an idle board | Confirm the board is idle before diagnosing the sampling code; an idle board holds the peak-to-peak span under 25 mV |
| The battery span jumps by 150-250 mV although the reading is steady before and after | The batch window straddled a real level step, typically the 218 mV change when the USB cable is plugged in or pulled while the app samples | Compare `min`/`max` instead of trusting `span`: a step between two stable levels is not ripple, so judge instability by the distribution, not by peak-to-peak |
| Toggling the divider enable pin changes nothing | On this board GPIO69 does not gate the ADC5 divider, and `Pin.value(1)` reads back 0 | Do not rely on it to save power; the divider is permanently powered |
| The board wedges and the serial link drops while probing ADC channels | `ADC(4)` hangs this board | Never open channel 4; channels 0-3 and 5 are safe |

### Assets and deployment

| Symptom | Cause | Do instead |
|---|---|---|
| The board still shows old bitmaps | Colour or size constants changed without re-baking | Re-run the matching generator and increment `BAKE_VER` |
| A widget asset silently disappears: the password field loses its eye icon and the keyboard drops to `montserrat_16` | The module resolved `assets/` from its own directory, so moving it one level deeper pointed the lookup at a directory with no `assets/`; `_load_png` turns `ENOENT` into `None` and `font_load` falls back, so nothing is logged | Build every asset path with `core.paths.asset_path()`; after moving a module, check `img.get_src()` and `load_kb_font()` on board |
| A re-baked asset is skipped as "already identical" | Incremental deploy compares size only above 256 KB | Deploy that file with `--force` |
| An icon or hint bitmap silently disappears after the assets tree is regrouped (no log line) | `ui/image.load_asset()` resolves the name under `assets/`, but the file now lives in a role group (`widgets/`, `glyphs/`, `status/`); the PNG loader turns ENOENT into `None` | `core/paths.asset_path()` falls back through `ASSET_GROUPS`; if a new group is added, extend that tuple, and verify on board with the app's own log line (`[Touch] hint image missing` must not appear) |
| A status-bar field draws boxes although its Chinese string exists in `i18n.STRINGS` | The label was created from an ASCII placeholder (`-`, `--`, `FPS -`), so it carries a Latin face; `set_text()` with a Chinese string does not re-pick the font | Call `i18n.fit_font(label, text)` after every runtime `set_text` that can produce CJK (fixed this way in Gesture and Face Recognize) |
| A static zh label draws boxes although the string exists and `fit_font` was called on it | The font calls ran in the wrong order: a `montserrat` face applied after the CJK fit overwrites it, because both write the same `text_font` style property | Apply the Latin face first, then `fit_font` / the CJK face last; the last writer wins |
| A dialog title or button draws boxes while the same wording renders elsewhere | The dialog passed `i18n.CJK_FONT` (the 28 px face, baked from `NAMES` only) for a `STRINGS` key | Use `i18n.CJK_FONT_DIALOG` (22 px, whole `STRINGS` table) for dialog-size text; each face must cover every string drawn with it |
| Switching the desktop language shows the old tile names | Tile bitmaps are baked text: each language is a separate cache file (`tile_<id>.bin` / `tile_<id>_zh.bin`). A missing localized cache falls back to an on-board bake, so the switch still lands, but a stale `BAKE_VER` serves the old artwork | Increment `BAKE_VER` and re-run `tools/gen_tile_cache.py` after changing tile constants, `i18n.NAMES`, or `TILE_FONT_SIZE` |
| The board boots an old UI while probes see new code | `launcher.py` was copied wholesale to `/sdcard/main.py` | Autostart must be the 112-byte three-line launcher stub |
| A new app never appears, although its module, icon and tile cache are all on the card | The card predates a package split: a package directory is missing or empty while the old flat modules sit at the GUI root. `deploy_board.py` only pushes and overwrites, so a card that was last written before `core/` and `hardware/` existed keeps the old layout and `launcher.py` fails on `from core import config` | Run `python tools/_doctor.py`: it lists every expected package and fails on a missing one. A plain `deploy_board.py --gui-only` does not delete the superseded files |
| Code changes have no effect | No soft reset after deploying a `.py` | Ctrl-D |
| `SyntaxError` on line 1 of an uploaded file | The file carries a UTF-8 BOM | Strip it before upload |
| Every later probe fails with an empty `UnicodeError` on line 2 | A crashed probe left the transfer temp file locked | Use unique temp names; only a power cycle clears an already-locked file |
| `OSError: [Errno 28]` or a deploy that suddenly cannot write | Runtime data was written to `/sdcard` and filled the 76 MB deploy partition | Every runtime file goes under `/data/<app>/`; `/sdcard` is written only by the deploy tools |
| A `/data` file that was just written reports `ENOENT` | **This firmware has no `os.sync()`**: a reset or power cut soon after the write can lose it. Measured: 4 of 8 freshly written WAVs were gone after a restart | Read the file back before reporting success, and treat generated assets as a rebuildable cache — the owner must be able to regenerate one on demand rather than retrying forever |

### Network

| Symptom | Cause | Do instead |
|---|---|---|
| `wlan.scan()` returns zero entries | The radio is locked to the current channel after about 3 s connected | Disconnect, wait 600 ms, scan, reconnect |
| Reported signal is about 14 dB too good | `wlan.status('rssi')` is optimistic | Use the scan cache; this is only a cold-start fallback |
| `connect()` returns without raising but never connects | Association failure is reported only by the C layer | Check `isconnected()` and record the failure |
| `connect()` returns quickly and `isconnected()` is still False, then the link comes up on its own; a single check reports a false failure | Measured: `connect()` returned after 3.0-3.3 s with the association still pending, and `isconnected()` became True only after another 0.8 s of polling. Everything else about the attempt was identical | Poll `isconnected()` until it flips or a deadline expires. Never sample it once: the boot sequence reported "cannot connect" on every power-on while the same credentials connected in about 1.5 s from the app, which polls |
| `AttributeError` on scan results | Entries are objects, not dicts | Attribute access; ssid is bytes |
| The radio cannot be reset | `active(False)` is refused by RT-Smart | Power cycle, and restart the access point |

## C. Traps that repeat every session

These do not corrupt anything, they just cost time on every run. Keep them in
muscle memory.

1. **Soft reset before believing a change.** Module bytecode is cached and
   `--reset` does not reliably clear it. In a probe, deleting the name from
   `sys.modules` is only half the job: a package submodule must also be cleared
   off its parent (`delattr(apps, "app_<name>")`), otherwise `from apps import
   app_<name>` returns the stale object with its own module bindings.
   Purge **every** submodule of the package rather than listing them by hand
   (`for n in list(sys.modules): if n.split(".")[0] in ("core", "apps", "ui",
   "shell", "launcher"): del sys.modules[n]`). A hand-written list misses the
   submodule added last week, and the stale copy keeps the bindings it was
   imported against: a probe that switched the language to `zh` still rendered
   the English tiles because the surviving `shell.tile_cache` held the previous
   `core.i18n` object.
2. **Measure repaint cost with invalidate plus refresh now.** Measuring through
   `task_handler()` under-reports because the 30 ms refresh period often means
   no repaint happens at all.
3. **Match the audio write block size to `frames_per_buffer`.** Mismatched sizes
   stutter; a silent standalone probe cannot prove continuity because it never
   sees the 28-80 ms frame jitter of a real GUI.
4. **Run probes one command at a time.** Chaining with `;` makes the serial
   guard's cleanup match the parent shell and the output disappears.
5. **Add `--lvgl` whenever a probe touches a widget.**
6. **`Sensor()` is a one-shot per VM.** Between two sensor probes, reset the
   machine.
7. **Never judge `wlan.connect()` success by the absence of an exception.**
8. **Do not trust a stat whose condition you did not verify.** Several earlier
   conclusions were wrong because the measuring loop never triggered the work.

## D. Diagnosis recipes

### Is it the WiFi password or the association

Run two connects: one with the stored password, one with a deliberately wrong
password. If both behave identically — same `run connect failed.` from the C
layer, the same roughly 15.5 s block, `isconnected()` false throughout — the
failure happens before password validation, so it is not a password problem.

Before concluding either way, compare the two **code paths** that are supposed to
do the same thing. A boot attempt that failed on every power-on while the Wi-Fi
app succeeded with the same credentials came down to one difference: the boot
path sampled `isconnected()` once after `connect()` returned, the app polled it.
`_probe_net_boot_vs_app.py` runs both in one process and prints the outcome and
timing of each, which separates "the radio cannot connect" from "the caller
misread the result".

Then check whether the AP appears in a scan, cross-check with the official
network manager, and as a last step power cycle the board **and restart the
access point**, which may have wedged its association table for a client that
keeps failing.

### Which reset do I need

Start at the cheapest level and escalate. Anything native needs a power cycle.

1. Delete the module from `sys.modules` for a stale bytecode symptom.
2. Ctrl-D for most Python-level state.
3. `machine.reset()` for the sensor singleton.
4. Power cycle for handle leaks, VB pools, a wedged supplicant, locked files and
   a deleted active screen.

The full table is in `docs/reset-matrix.md`.

### Is this number real

Before recording a measurement, confirm the loop actually did the work:

- Did the widget get dirty, or was the refresh throttled away?
- Did the probe call `step()` often enough to hit the cadence?
- Was the sensor's first frame discarded?
- Did the module come from the current source, or from cache?

If any answer is uncertain, the number is not ready to be written down.
