# Audio capture/playback layer: PDM/DMIC recording, streaming WAV writes,
# differential stereo playback.
#
# This module **does not import lvgl**, so it can run headless on the board over
# the remote runner to verify the signal path before wiring up the UI (the Audio
# app's step() advances it one pump() at a time).
#
# ---------------------------------------------------------------------------
# Measured on board (RockBase / K230 CanMV v1.21, 2026-10)
#
# [How to open]
#   input_device_index=1 is mandatory. dev=0 raises
#   kd_mpi_ai_set_pub_attr failed:-1.
#   channels may be 2/4/6/8 and the group count is channels // 2.
#   channels=4 is chosen: only 2 groups, half the read cost of channels=8 (4
#   groups), and group 1 happens to be PDM_IN1 = the microphone.
#
# [Which group / which lane is the microphone]
#   GPIO28 = PDM_IN1 -> group 1. The microphone's L/R pin is tied high -> right
#   channel (lane 1).
#   Measured per-group peaks on board (s16 domain):
#       group0 = 32749 (floating saturated noise, PDM_IN0 unconnected)
#       group1 =  2063  <- the real microphone, about 6.3% of full scale
#       group2 = 32749 (floating)
#       group3 = 32749 (floating)
#   So **only group 1 lane 1 may be kept**; everything else is read and dropped.
#
# [All groups must be read]
#   The PDM hardware produces data for every group at once, and unread groups
#   pile up in the lower buffer until the whole capture pipeline jams. Hence
#   pump() calls read() for every group.
#
# [Data format]
#   paInt32, left aligned: the **high 16 bits** of a 32-bit sample are the s16
#   value.
#   Take lane1 of each frame (2 lanes x 4 bytes) = offsets 4..7, whose high 16
#   bits are byte[6],[7]. No shift and no multiply/divide is needed; two bytes
#   are taken directly (truncation error <= 1 LSB, about -67 dBFS after x28).
#
# [Timing]
#   frames_per_buffer=320 -> each read() blocks 20.0ms (hardware pace, not CPU)
#   frames_per_buffer=640 -> 40.0ms
#   320 is used: the main loop still runs at ~45fps while recording.
#   Conversion (per-frame Python loop plus peak scan) takes about 1ms for 320
#   frames, the WAV write about 1.1ms.
#
# [WAV]
#   media.wave's close() backfills the RIFF header correctly (measured:
#   set_frames to a large value, write only 1000 frames, and after close
#   data_size equals the real byte count). So recording can stream straight to
#   disk: an early STOP does not leave a file whose duration is the maximum, and
#   no manual header patch is needed.
#
# [PDM handle leak = power cycle required]
#   If an abnormal exit skips close/terminate, the next open raises
#   "kd_mpi_ai_set_pdm_clk failed:-1"; a soft reset (Ctrl-D) cannot reclaim that
#   native handle; mpp.ai.kd_mpi_ai_disable(dev) rescues it once and locks the
#   channel for good if called again.
#   Therefore every path must close the stream through try/finally -- see stop()
#   and abort().
# ---------------------------------------------------------------------------

import gc
import os
import time

# ---- PDM capture parameters (measured on board; measure again before changing) ----
PDM_CLK_PIN = 26
PDM_DATA_PIN = 28
AUDIO_DEV_INDEX = 1
CAPTURE_GROUP = 1
PDM_CHANNELS = 4
SAMPLE_RATE = 16000
CHUNK_FRAMES = 320            # 20ms
WARMUP_READS = 10             # discard PDM startup transients (including gain-switch glitches)

# ---- Capture high-pass ----
# Raw PDM carries a DC offset that drifts from about -1500 to -400 LSB, and the
# normalisation gain (up to MAX_GAIN) multiplies it into the audible range: at a
# measured gain of 8.9 the -372 LSB offset alone became 10 %FS of DC in the WAV.
# Two cascaded one-pole stages, R = 3968/4096 = 0.969 (~80 Hz at 16 kHz). Q12 keeps
# r * y inside the small-int range.
HPF_R_Q12 = 3968

# ---- Passthrough switch (debugging) ----
# True = fully transparent chain: finalising skips compression/normalisation and the
#        noise gate (PCM is copied into the WAV verbatim), to compare against the raw
#        hardware level. False = normal chain (all processing below).
PASSTHROUGH = False

# =====================================================================
# [Hardware chain calibration -- oscilloscope measurements, 2026-10-27. Read this
# before touching any loudness parameter]
# Chain: digital samples --(vol=95 codec analog gain)--> codec differential out
#        --(power amp x12 BTL)--> speaker
#   . BTL differential = 2x single-ended; codec output = power amp input.
#   . 1kHz sweep measurement (vol=95):
#       50%FS  -> 360mV single-ended (linear region)
#                    => slope ~720mV differential/FS = 360mV single-ended/FS
#       100%FS -> 390mV single-ended with hard clipping
#                    => the codec's analog stage saturates at ~390mV
#                       (the first clipping point in the whole chain)
#   . User red line: the speaker does not saturate while the codec stays at
#     <=350mV single-ended (x12 amp, ~4.2V single-ended swing ceiling).
#   . Calibration: 350mV / 720mV/FS ~ 48.6% -> TARGET_PEAK_PCT=48 (with margin).
#       A digital peak of 48%FS gives ~346mV single-ended, ~692mV differential and
#       ~8.3V at the speaker, linear through both codec and amp.
#   . Key lesson: the old TARGET_PEAK_PCT=98 put 100%FS well past the codec's
#     ~390mV saturation point, so the codec was clipping the whole time (only on
#     peaks, so it sounded subtle). The digital peak is the only free variable for
#     loudness; setting it to the %FS that matches the red line is the "loud but
#     not clipped" solution, and playback must not add gain.
#   . On-board regression (real WavFinalizer): out peak=48.0%FS, clipped=0, RMS
#     +19.7dB versus raw.
# =====================================================================

# ---- Normalisation (lift each clip's peak to TARGET_PEAK_PCT%FS) ----
TARGET_PEAK_PCT = 48          # see the calibration above = the %FS matching the 350mV red line.
                              # Raising it clips the codec.
MAX_GAIN = 40.0               # normalisation gain ceiling (raw microphone peaks are
                              # often only ~5%FS and need large gain). At 40 the s16
                              # truncation error is ~-63dBFS, still well below the
                              # microphone noise floor.

# ---- Capture-side dynamic compression (raises speech average loudness, stays
# under the red line) ----
# Speech peak/RMS is about 2.9~3.4: peaks hit the ceiling while the average level
# is low, so it sounds "quiet". Finalising pulls loud blocks down and then
# normalises everything to TARGET_PEAK_PCT -- scale only, never reshape, so zero
# harmonics (no "hiss") and zero clipping.
#   The reference is the 95th percentile of ACTIVE block peaks, not the maximum.
#   Measured: one knock on the board reached 30143 LSB against 740 LSB of music
#   and drove the normalisation gain to 1.04 instead of ~21. A block counts as
#   active above 4x the clip's own floor, so a sparse take (a few words in a long
#   recording) still takes its reference from speech, not from silence.
COMP_ENABLED = True
COMP_BLOCK = 160              # 10ms
COMP_REF_PCTL = 95            # percentile over ACTIVE block peaks
COMP_TARGET_FRAC = 0.50       # block peak target line = reference peak x 0.50
COMP_RELEASE = 64             # max gain rise per block (fixed point 256=1.0, ~40ms recovery)
REC_COMP_MIN_GAIN = 1         # recording limiter floor 1/256: contains an outlier knock
COMP_MIN_GAIN = 64            # TTS compressor floor 1/4 (left alone, see tts.py)

# Pause attenuation, per 10 ms block and relative to this clip's own floor.
# A fixed %FS threshold cannot work here: measured floor 29-64 LSB RMS, but after
# normalisation the floor peaks at 7.7 %FS, so a 2 %FS gate never closed on noise
# while it did chop quiet signal (67.4 % of blocks, longest run 15 s).
EXP_ENABLED = True
EXP_NOISE_PCTL = 20           # percentile of block mean level taken as the floor
EXP_OPEN_NUM = 16             # open above floor x 16/10 = 1.6x
EXP_OPEN_DEN = 10
EXP_FLOOR = 64                # closed gain 64/256 = -12 dB
EXP_HOLD_BLOCKS = 25          # 250 ms hold after the signal stops
EXP_RELEASE = 8               # max fall per block (~300 ms to the floor)
# A take with no pauses has no usable floor: on a continuous tone the 20th
# percentile IS the signal, so the threshold sits above everything and the whole
# clip came out 12 dB down (measured: peak 12 %FS instead of 48 %FS). When the
# floor reaches this fraction of the reference peak, the expander is skipped.
EXP_FLOOR_SKIP_DIV = 4        # floor > ref/4 (about 12 dB) means "no pauses"

# ---- Playback parameters ----
PA_CTRL_PIN = 71              # NS4150B enable (GPIO71; measured active high)
PLAY_VOLUME = 95              # codec analog gain 0..100 -> -43..+7 dB. **Calibration
                              # reference, do not change**: the mV/FS slope above was
                              # measured at vol=95, so changing it requires recalibration.
PLAY_GAIN = 1.0               # playback software gain. **Must stay 1.0**: finalising
                              # already calibrated the peak to 48%FS (= the 350mV red
                              # line), so anything >1.0 here pushes the signal past the
                              # codec's ~390mV saturation point -> clipped distortion
                              # (on-board A/B). Above 1.0 _to_diff_stereo enables the
                              # dynamic limiter as a safety net, but raising it is still
                              # not advised.
PLAY_CHUNK_FRAMES = 320
PREBUFFER_BLOCKS = 3          # prefill before start, prevents an underrun pop on the first block

# ---- Storage ----
AUDIO_DIR = "/data/audio"
WAV_NAME = "rec.wav"
PCM_NAME = "rec.pcm"          # capture intermediate (raw s16 stream, not normalised)


# =========================================================================
# Utilities
# =========================================================================
def ensure_dir(path):
    """CanMV has no os.path / os.makedirs, so mkdir level by level and ignore
    existing ones."""
    cur = ""
    for part in path.strip("/").split("/"):
        cur += "/" + part
        try:
            os.mkdir(cur)
        except OSError:
            pass


def wav_path():
    return AUDIO_DIR + "/" + WAV_NAME


def pcm_path():
    return AUDIO_DIR + "/" + PCM_NAME


def gain_for_peak(peak):
    """Normalise the peak to TARGET_PEAK_PCT of full scale, clamped to
    [1.0, MAX_GAIN]."""
    if peak <= 0:
        return 1.0
    gain = 32767.0 * TARGET_PEAK_PCT / 100.0 / peak
    if gain < 1.0:
        return 1.0
    if gain > MAX_GAIN:
        return MAX_GAIN
    return gain


def _percentile(values, pct, lo=0, shift=7):
    """Percentile of a block-level list, via a 256-bucket histogram so no sorted
    copy of a 12000-block take is allocated.

    shift is the bucket width as a power of two: 7 (128 LSB) suits s16 peaks,
    3 (8 LSB) suits a block mean level in the tens, which would otherwise all
    quantise into bucket 0.
    """
    hist = [0] * 256
    n = 0
    for v in values:
        if v < lo:
            continue
        b = v >> shift
        if b > 255:
            b = 255
        hist[b] += 1
        n += 1
    if not n:
        return 0
    want = (n - 1) * pct // 100
    acc = 0
    half = 1 << (shift - 1)
    for b in range(256):
        acc += hist[b]
        if acc > want:
            return (b << shift) + half
    return (255 << shift) + half


def _expander_track(env, floor):
    """Block gains (256 = 1.0): open above EXP_OPEN_K x the floor, hold
    EXP_HOLD_BLOCKS, then fall by EXP_RELEASE per block down to EXP_FLOOR."""
    from array import array
    thr = floor * EXP_OPEN_NUM // EXP_OPEN_DEN
    track = array("H")
    cur = EXP_FLOOR
    held = 0
    for e in env:
        if e > thr:
            held = EXP_HOLD_BLOCKS
            cur = 256
        elif held:
            held -= 1
        else:
            cur -= EXP_RELEASE
            if cur < EXP_FLOOR:
                cur = EXP_FLOOR
        track.append(cur)
    # Open one block early so the in-block ramp does not soften an onset.
    for i in range(len(track) - 1):
        if track[i + 1] > track[i]:
            track[i] = track[i + 1]
    return track


def fmt_time(seconds):
    """Seconds -> M:SS (still M:SS beyond 10 minutes)."""
    s = int(seconds)
    if s < 0:
        s = 0
    return "{}:{:02d}".format(s // 60, s % 60)


def _init_pdm_pins():
    from machine import FPIOA
    fpioa = FPIOA()
    fpioa.set_function(PDM_CLK_PIN, FPIOA.PDM_CLK, oe=0x1, ie=0x0)
    fpioa.set_function(PDM_DATA_PIN, FPIOA.PDM_IN1, oe=0x0, ie=0x1)


# ---- Shared PyAudio instance (critical: avoid per-op create/terminate) ----
# The whole GUI session keeps **one** PyAudio instance and only opens/closes
# streams per operation. Previously every record/play/tone call did PyAudio() +
# terminate(), repeatedly enabling/disabling the mpp audio channel; on K230 that
# exhausts the AO channel into kd_mpi_ao_enable_chn failed:-1 with only a power
# cycle to recover. Sharing one instance per GUI session and only opening or
# closing streams avoids it.
_shared_pa = None


def _get_pa():
    global _shared_pa
    if _shared_pa is None:
        from media.pyaudio import PyAudio
        _shared_pa = PyAudio()
    return _shared_pa


# Playback dynamic limiting (per-block limiter).
#
# Why not a static curve: a recording at peak/RMS ~ 3.4 needs the peak pushed
# above the red line (the equivalent of 150%FS) to gain +6dB of RMS -- no static
# mapping escapes that, and it inevitably shapes loud passages into harmonics
# (measured: hard clipping = distortion, tanh = muffled, a compression curve with
# a knee = "hiss" as soon as the voice gets loud).
#
# Dynamic limiting scales per block without reshaping the waveform -> zero
# harmonic distortion:
#   each 20ms block finds its peak and the peak position,
#   g = min(gain, HEADROOM*CEIL/peak); within the block the previous gain ramps
#   down to g before the peak position (so the peak is never clipped), and gain
#   rises rate-limited between blocks (release); the final hard clamp is only a
#   safety net (a tiny overshoot during fast attacks).
LIMIT_HEADROOM = 0.97         # ceiling for peak x gain, leaving codec/PA margin
LIMIT_RELEASE = 0.25          # max gain rise per block (~80ms recovery, avoids pumping)


def _new_limiter(gain):
    return {"g": gain}


def _to_diff_stereo(pcm, gain, limiter=None):
    """Mono s16 -> differential stereo (L=+v, R=-v, required by a BTL bridged
    amp).

    The NS4150B on this board is wired BTL across HP_OUTL/HP_OUTR; in-phase
    channels cancel each other out (almost silent). So inverting the right channel
    is mandatory, not a sound-effect tweak.

    With gain > 1 and a limiter passed in, dynamic limiting applies (see above);
    otherwise it is purely linear.
    """
    n = len(pcm) // 2
    out = bytearray(n * 4)
    j = 0
    dyn = limiter is not None and gain > 1.0

    g_to = gain
    g_prev = gain
    peak_at = 0
    ramping = False
    dg = 0.0
    if dyn:
        # Pass 1: find the peak and its position
        peak = 0
        idx = 0
        for i in range(0, len(pcm) - 1, 2):
            v = pcm[i] | (pcm[i + 1] << 8)
            if v >= 32768:
                v -= 65536
            a = -v if v < 0 else v
            if a > peak:
                peak = a
                peak_at = idx
            idx += 1
        g_prev = limiter["g"]
        if peak > 0:
            maxg = 32767.0 * LIMIT_HEADROOM / peak
            if maxg < g_to:
                g_to = maxg
        if g_to > g_prev:                       # release: rate-limited rise
            g_to = g_prev + LIMIT_RELEASE
            if g_to > gain:
                g_to = gain
        limiter["g"] = g_to
        ramping = g_to < g_prev and peak_at > 0
        dg = (g_to - g_prev) / float(peak_at) if ramping else 0.0

    s = 0
    for i in range(0, len(pcm) - 1, 2):
        v = pcm[i] | (pcm[i + 1] << 8)
        if v >= 32768:
            v -= 65536
        if dyn:
            if ramping and s < peak_at:
                v = int(v * (g_prev + dg * s))
            else:
                v = int(v * g_to)
        else:
            v = int(v * gain)
        if v > 32767:                           # safety clamp (should rarely fire)
            v = 32767
        elif v < -32768:
            v = -32768
        r = -v
        if r > 32767:          # -v overflows s16 when v=-32768
            r = 32767
        out[j] = v & 0xFF
        out[j + 1] = (v >> 8) & 0xFF
        out[j + 2] = r & 0xFF
        out[j + 3] = (r >> 8) & 0xFF
        j += 4
        s += 1
    return out


def wav_info(path):
    """Read the WAV header, returning {"rate", "channels", "width", "frames"};
    None on failure.

    Note: CanMV's media.wave method names differ from the standard library -- it
    is `get_frames()`, not `get_nframes()` (measured on board).
    """
    import media.wave as wave
    wf = None
    try:
        wf = wave.open(path, "rb")
        rate = wf.get_framerate()
        channels = wf.get_channels()
        width = wf.get_sampwidth()
        frames = 0
        getter = getattr(wf, "get_frames", None)
        if getter is not None:
            try:
                frames = getter()
            except BaseException:
                frames = 0
        if not frames or frames < 0:
            # Fallback: read the internal field directly
            frames = getattr(wf, "_nframes", 0) or 0
        if not frames or frames < 0:
            # Last resort: derive from the file size
            try:
                frames = (os.stat(path)[6] - 44) // max(1, width * channels)
            except OSError:
                frames = 0
        return {"rate": rate, "channels": channels, "width": width,
                "frames": frames}
    except BaseException as error:
        print("[audio] wav_info failed: {}".format(error))
        return None
    finally:
        if wf is not None:
            try:
                wf.close()
            except BaseException:
                pass


def wav_seconds(path=None):
    """Read the WAV header for the duration without opening a stream."""
    info = wav_info(path or wav_path())
    if not info:
        return 0.0
    rate = info["rate"]
    if not rate or rate <= 0:
        return 0.0
    return info["frames"] / float(rate)


# =========================================================================
# Recording
# =========================================================================
class DmicRecorder:
    """Block-wise recording: each pump() reads 20ms of audio, high-passes it and
    writes s16 into a temporary PCM file that WavFinalizer turns into the WAV.

    The high-pass runs during capture so the recorded peak is the audio peak and
    the drifting DC offset cannot be amplified by the normalisation gain.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._pa = None
        self._stream = None
        self._wf = None
        self._groups = 0
        self.frames = 0
        self.peak = 0
        self.last_peak = 0        # level of the previous block (s16 domain), for the UI meter
        self.seconds = 0.0
        self.path = None
        self.active = False
        self._hp_x1 = None        # high-pass state, carried across blocks
        self._hp_y1 = 0
        self._hp_y2 = 0

    # ---------- Lifecycle ----------
    def start(self):
        """Open PDM and create the temporary PCM. Failure leaves no half-open
        state."""
        self.reset()
        ensure_dir(AUDIO_DIR)
        path = pcm_path()
        # Delete stale files first, otherwise a failed recording passes the
        # previous take off as this one
        for p in (path, wav_path()):
            try:
                os.remove(p)
            except OSError:
                pass

        _init_pdm_pins()

        from media.pyaudio import paInt32

        pa = _get_pa()
        try:
            stream = pa.open(format=paInt32, channels=PDM_CHANNELS,
                             rate=SAMPLE_RATE, input=True,
                             frames_per_buffer=CHUNK_FRAMES,
                             input_device_index=AUDIO_DEV_INDEX)
        except BaseException:
            # Do not terminate the shared instance; a failed open has no stream to
            # close, keep PyAudio for reuse.
            raise

        self._pa = pa
        self._stream = stream
        self._groups = max(1, PDM_CHANNELS // 2)

        # 3A noise suppression stays off: measured, enable_audio3a(ANS) turns the
        # PDM signal into strong tonal noise/hum (peak up ~7x, crest 27) that buries
        # the voice; raw PDM data is the cleanest.

        # File handle: must be closed even on later failure (otherwise one handle
        # leaks)
        wf = None
        try:
            wf = open(path, "wb")
        except BaseException:
            self._release_stream()
            raise

        self._wf = wf
        self.path = path

        # Drop the startup transients; read every group as well so nothing piles up.
        # This can raise too (device fault) and must release as well.
        try:
            for _ in range(WARMUP_READS):
                for g in range(self._groups):
                    stream.read(chn=g)
        except BaseException:
            self.abort()
            raise

        self.active = True

    def pump(self):
        """Read one block of audio (blocks ~20ms), extract s16 and write it,
        returning the block's frame count."""
        if not self.active:
            return 0
        got = 0
        for g in range(self._groups):
            data = self._stream.read(chn=g)     # every group must be read
            if g != CAPTURE_GROUP or not data:
                continue
            pcm, peak = self._extract(data)
            self._wf.write(pcm)
            n = len(pcm) // 2
            self.frames += n
            self.last_peak = peak
            if peak > self.peak:
                self.peak = peak
            got = n
        if got:
            self.seconds = self.frames / float(SAMPLE_RATE)
        return got

    def _extract(self, data):
        """Take lane1's high 16 bits (bytes 6 and 7 of each 8-byte frame), run the
        two-stage high-pass and return (s16 bytes, this block's peak).
        """
        out = bytearray((len(data) // 8) * 2)
        peak = 0
        j = 0
        r = HPF_R_Q12
        x1 = self._hp_x1
        y1 = self._hp_y1
        y2 = self._hp_y2
        if x1 is None:
            if len(data) < 8:
                return out, 0
            x1 = (data[7] << 8) | data[6]
            if x1 >= 32768:
                x1 -= 65536
        for i in range(4, len(data) - 3, 8):
            v = (data[i + 3] << 8) | data[i + 2]
            if v >= 32768:
                v -= 65536
            a = v - x1 + ((r * y1 + 2048) >> 12)
            b = a - y1 + ((r * y2 + 2048) >> 12)
            x1 = v
            y1 = a
            y2 = b
            if b > 32767:
                b = 32767
            elif b < -32768:
                b = -32768
            m = -b if b < 0 else b
            if m > peak:
                peak = m
            out[j] = b & 0xFF
            out[j + 1] = (b >> 8) & 0xFF
            j += 2
        self._hp_x1 = x1
        self._hp_y1 = y1
        self._hp_y2 = y2
        return out, peak

    def stop(self):
        """Normal finish: close the stream and the temporary PCM.

        Returns {"frames", "seconds", "peak", "path"}; the caller then uses
        WavFinalizer to normalise the temporary PCM into the final WAV.
        """
        info = {
            "frames": self.frames,
            "seconds": self.seconds,
            "peak": self.peak,
            "path": self.path,
        }
        self.active = False
        error = None
        if self._wf is not None:
            try:
                self._wf.close()
            except BaseException as err:
                error = err
            self._wf = None
        self._release_stream()
        gc.collect()
        if error is not None:
            raise error
        return info

    def abort(self):
        """Failure path: close the temporary file (keeping what was recorded)
        and never leak the stream."""
        self.active = False
        if self._wf is not None:
            try:
                self._wf.close()
            except BaseException:
                pass
            self._wf = None
        self._release_stream()
        gc.collect()

    def _release_stream(self):
        # Close only this operation's stream (stop_stream then close, each
        # guarded), and **never terminate the shared PyAudio**. Per-op terminate is
        # one of the causes of repeated enable_chn failures on the AO/AI channels.
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop_stream()
            except BaseException:
                pass
            try:
                stream.close()
            except BaseException:
                pass
        self._pa = None          # shared instance: dropping the reference is enough


# =========================================================================
# Compression + normalisation + pause attenuation (runs in blocks after recording)
# =========================================================================
class WavFinalizer:
    """Turn the recorded s16 stream into the final WAV: compression track x gain x
    expander track, per sample, then clamp. Streams in blocks, so the heap stays
    flat even for 120s, and each step() spends at most budget_ms.
    """

    def __init__(self, gain=None):
        self.src = None
        self.dst = None
        self.total = 0
        self.done = 0
        self.gain = 1.0           # normalisation gain
        self.finished = False
        self.error = None
        self._gain_arg = gain
        self._cg = None           # compression track (array('H'), 256 = 1.0)
        self._eg = None           # expander track, same block grid and fixed point
        self._off = 0             # sample offset inside the current COMP_BLOCK
        self._bidx = 0            # index of the next block
        self._cg_prev = 256
        self._cg_cur = 256
        self._eg_prev = 256
        self._eg_cur = 256

    def start(self):
        """Open the source PCM and the destination WAV."""
        import media.wave as wave

        ensure_dir(AUDIO_DIR)
        src = pcm_path()
        try:
            self.total = os.stat(src)[6]
        except OSError:
            self.total = 0
        if self.total < 2:
            raise ValueError("no recorded audio")

        if PASSTHROUGH:
            self._cg = None
            self._eg = None
            self.gain = 1.0
        else:
            use_comp = COMP_ENABLED and self._gain_arg is None
            self._cg, self._eg, ref = self._scan_blocks(use_comp, EXP_ENABLED)
            norm_peak = ref
            if use_comp:
                norm_peak = int(ref * COMP_TARGET_FRAC)
                if norm_peak < 1:
                    norm_peak = 1
            self.gain = self._gain_arg if self._gain_arg is not None \
                else gain_for_peak(norm_peak)
            if self._eg:
                self._eg_cur = self._eg[0]

        self.src = open(src, "rb")
        wf = wave.open(wav_path(), "wb")
        try:
            wf.set_channels(1)
            wf.set_sampwidth(2)
            wf.set_framerate(SAMPLE_RATE)
        except BaseException:
            try:
                wf.close()
            except BaseException:
                pass
            raise
        self.dst = wf
        self.done = 0
        return self

    def _scan_blocks(self, comp, expand):
        """Pass 1 over COMP_BLOCK blocks -> (compression track, envelope track,
        reference peak). Tracks use 256 = 1.0 and are None when disabled.

        Stores the per-block peak and mean so the reference and the floor can be
        taken from the whole take without reading the file twice.
        """
        from array import array
        peaks = array("H")
        env = array("H") if expand else None
        f = open(pcm_path(), "rb")
        buf = bytearray(COMP_BLOCK * 2)
        try:
            while True:
                n = f.readinto(buf)
                if not n:
                    break
                pk = 0
                sa = 0
                for i in range(0, n - 1, 2):
                    v = buf[i] | (buf[i + 1] << 8)
                    if v >= 32768:
                        v -= 65536
                    a = -v if v < 0 else v
                    sa += a
                    if a > pk:
                        pk = a
                peaks.append(pk)
                if env is not None:
                    # Mean |v| as the envelope: a sum of squares overflows small ints.
                    env.append(sa // ((n // 2) or 1))
        finally:
            f.close()
        if not peaks:
            return None, None, 1
        floor = _percentile(env, EXP_NOISE_PCTL, shift=3) if env is not None else 0
        ref = _percentile(peaks, COMP_REF_PCTL, floor * 4)
        if ref <= 0:
            ref = _percentile(peaks, 100)
        if ref <= 0:
            ref = 1
        # No pause to attenuate when the floor is already near the signal level.
        has_pauses = env is not None and floor * EXP_FLOOR_SKIP_DIV < ref
        gains = None
        if comp:
            gains = array("H")
            target = ref * COMP_TARGET_FRAC
            g_prev = 256
            for pk in peaks:
                if pk > target and pk > 0:
                    required = int(target * 256.0 / pk)
                    if required < REC_COMP_MIN_GAIN:
                        required = REC_COMP_MIN_GAIN
                else:
                    required = 256
                g = required
                if g > g_prev:                    # release: rate-limited rise, never above what this block needs
                    g = g_prev + COMP_RELEASE
                    if g > 256:
                        g = 256
                    if g > required:
                        g = required
                gains.append(g)
                g_prev = g
        return gains, (_expander_track(env, floor) if has_pauses else None), ref
    def progress(self):
        if not self.total:
            return 1.0
        p = self.done * 1.0 / self.total
        return 1.0 if p > 1.0 else p

    # Per-sample processing; smaller chunks make step() more granular (about
    # 2048 samples per block ~ 4ms of work) so no single frame stalls too long.
    _CHUNK = 4096

    def step(self, budget_ms=20):
        """Process a slice (compression x expander x gain, then clamp). Returns
        True when all done."""
        if self.finished:
            return True
        if self.src is None:
            raise ValueError("finalizer not started")

        t0 = time.ticks_ms()
        buf = bytearray(self._CHUNK)
        gain = self.gain
        cg = self._cg
        eg = self._eg
        track = cg is not None or eg is not None
        blk = COMP_BLOCK
        bidx = self._bidx
        off = self._off
        cg_prev = self._cg_prev
        cg_cur = self._cg_cur
        eg_prev = self._eg_prev
        eg_cur = self._eg_cur
        while True:
            n = self.src.readinto(buf)
            if not n:
                self._close(out_ok=True)
                return True
            if n & 1:                       # s16 alignment: drop a trailing odd byte
                n -= 1
            out = bytearray(n)
            for i in range(0, n, 2):
                v = buf[i] | (buf[i + 1] << 8)
                if v >= 32768:
                    v -= 65536
                if track:
                    if off == 0:
                        if cg is not None:
                            cg_prev = cg_cur
                            if bidx < len(cg):
                                cg_cur = cg[bidx]
                        if eg is not None:
                            eg_prev = eg_cur
                            if bidx < len(eg):
                                eg_cur = eg[bidx]
                        bidx += 1
                    gfix = 256
                    if cg is not None:
                        # Release ramps across the block (no click); attack is
                        # immediate so a loud onset never clips.
                        if cg_cur > cg_prev:
                            gfix = cg_prev + (cg_cur - cg_prev) * off // blk
                        else:
                            gfix = cg_cur
                    if eg is not None:
                        gfix = (gfix * (eg_prev + (eg_cur - eg_prev) * off // blk)) >> 8
                    off += 1
                    if off >= blk:
                        off = 0
                    v = int(v * gain * (gfix / 256.0))
                else:
                    v = int(v * gain)
                if v > 32767:
                    v = 32767
                elif v < -32768:
                    v = -32768
                out[i] = v & 0xFF
                out[i + 1] = (v >> 8) & 0xFF
            self.dst.write_frames_raw(out)
            self.done += n
            if time.ticks_diff(time.ticks_ms(), t0) >= budget_ms:
                break
        self._bidx = bidx
        self._off = off
        self._cg_prev = cg_prev
        self._cg_cur = cg_cur
        self._eg_prev = eg_prev
        self._eg_cur = eg_cur
        return False

    def run_all(self, budget_ms=100000):
        """Run to completion synchronously (headless tests / final fallback)."""
        while not self.step(budget_ms):
            pass
        return self

    def _close(self, out_ok):
        if not self.finished:
            self.finished = True
        wf = self.dst
        self.dst = None
        if wf is not None:
            try:
                wf.close()          # media.wave backfills the RIFF length
            except BaseException as error:
                self.error = error
        f = self.src
        self.src = None
        if f is not None:
            try:
                f.close()
            except BaseException:
                pass
        if out_ok:
            try:
                os.remove(pcm_path())
            except OSError:
                pass
        gc.collect()
        return out_ok

    def abort(self):
        """Clean up on error: close the handles and delete the half-written WAV."""
        self.finished = True
        self._close(out_ok=False)
        try:
            os.remove(wav_path())
        except OSError:
            pass


def finalize_sync(gain=None):
    """One-call convenience entry point (for headless scripts)."""
    return WavFinalizer(gain).start().run_all()


# =========================================================================
# Playback
# =========================================================================
class WavPlayer:
    """Stream rec.wav: each pump() writes one block (the blocking write naturally
    follows the hardware pace).

    Recording already calibrated the WAV to TARGET_PEAK_PCT%FS (= the 350mV red
    line, see the calibration block at the top), so gain here must stay 1.0.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._pa = None
        self._stream = None
        self._wf = None
        self._pa_pin = None
        self.frames = 0
        self.total = 0
        self.gain = 1.0
        self.muted = False
        self.active = False

    def start(self, gain=1.0, muted=True, path=None):
        """Open the WAV and the output stream.

        muted=True: prefill silence only, then call unmute() when playback really
        starts. The switch exists for a future "pause" (keep writing silent blocks
        to hold the codec clock).

        path: WAV to play. Defaults to the Audio app's recording, so callers
        that speak a different file (TTS greetings) do not have to copy it over
        the recording first.
        """
        self.reset()
        import media.wave as wave
        src = path or wav_path()

        # Try already during header reading: any failure in get_framerate etc. must
        # still close the handle
        wf = None
        try:
            wf = wave.open(src, "rb")
            rate = wf.get_framerate()
            width = wf.get_sampwidth()
            channels = wf.get_channels()
            # CanMV's media.wave has get_frames(), not get_nframes()
            total = 0
            getter = getattr(wf, "get_frames", None)
            if getter is not None:
                try:
                    total = getter()
                except BaseException:
                    total = 0
            if not total or total < 0:
                total = getattr(wf, "_nframes", 0) or 0
            if not total or total < 0:
                try:
                    total = (os.stat(src)[6] - 44) // max(1, width * channels)
                except OSError:
                    total = 0
        except BaseException:
            if wf is not None:
                try:
                    wf.close()
                except BaseException:
                    pass
            raise
        self._wf = wf
        self.total = total
        self.gain = gain
        self.muted = muted
        self._limiter = _new_limiter(gain)

        stream, pin = None, None
        try:
            pin = _pa_enable()
            if pin is not None:
                time.sleep_ms(50)      # let the amp power up, prevents a startup "pop"
            from media.pyaudio import paInt16
            pa = _get_pa()             # shared PyAudio instance, never terminated per op
            stream = pa.open(format=paInt16, channels=2, rate=rate, output=True,
                             frames_per_buffer=PLAY_CHUNK_FRAMES)
            try:
                stream.volume(vol=PLAY_VOLUME)
            except BaseException:
                pass
            # Prefill silence to reduce the chance of a first-block underrun
            silence = b"\x00\x00\x00\x00" * PLAY_CHUNK_FRAMES
            for _ in range(PREBUFFER_BLOCKS):
                stream.write(silence)
        except BaseException:
            if stream is not None:
                try:
                    stream.close()
                except BaseException:
                    pass
            _pa_disable(pin)
            try:
                wf.close()
            except BaseException:
                pass
            self.reset()
            raise

        self._pa = pa
        self._stream = stream
        self._pa_pin = pin
        self.active = True

    def unmute(self):
        self.muted = False

    def pump(self):
        """Write one block, returning its frame count; 0 means finished (or
        inactive)."""
        if not self.active:
            return 0
        if self.muted:
            return 1        # pretend there is data: paused means no progress and no end
        pcm = self._wf.read_frames(PLAY_CHUNK_FRAMES)
        if not pcm:
            return 0
        n = len(pcm) // 2
        self._stream.write(_to_diff_stereo(pcm, self.gain, self._limiter))
        self.frames += n
        return n

    def stop(self):
        """Append 2 silence blocks before closing to avoid a shutdown pop."""
        self.active = False
        stream = self._stream
        if stream is not None:
            try:
                silence = b"\x00\x00\x00\x00" * PLAY_CHUNK_FRAMES
                for _ in range(2):
                    stream.write(silence)
            except BaseException:
                pass
            try:
                stream.stop_stream()
            except BaseException:
                pass
            try:
                stream.close()
            except BaseException:
                pass
        self._stream = None
        self._pa = None          # shared PyAudio: never terminate, just drop the reference
        pin = self._pa_pin
        self._pa_pin = None
        _pa_disable(pin)
        wf = self._wf
        self._wf = None
        if wf is not None:
            try:
                wf.close()
            except BaseException:
                pass
        gc.collect()

    def seconds(self):
        return self.frames / float(SAMPLE_RATE)

    def total_seconds(self):
        return self.total / float(SAMPLE_RATE)


# ---- Amplifier enable ownership ----
# A Pin that nothing references stops driving its pad on this build (the same
# trap is documented for the backlight pin in shell/display_init.py). The amp
# enable therefore has to stay referenced for the whole session: one resident Pin,
# driven low at boot and high only around playback. A released pad leaves the
# NS4150B SHDN floating, and the amplifier can then enable itself and amplify the
# codec's idle noise, which is heard as a faint hiss with no playback running.
_pa_pin = None


def _pa_claim():
    """Return the resident amp-enable Pin, muxing GPIO71 on first use."""
    global _pa_pin
    pin = _pa_pin
    if pin is not None:
        return pin
    from machine import FPIOA, Pin
    try:
        name = "GPIO{}".format(PA_CTRL_PIN)
        func = getattr(FPIOA, name, None)
        if func is None:
            func = FPIOA.GPIO0 + PA_CTRL_PIN
        FPIOA().set_function(PA_CTRL_PIN, func)
    except BaseException as error:
        print("[audio] PA mux failed: {}".format(error))
    pin = Pin(PA_CTRL_PIN, Pin.OUT, pull=Pin.PULL_NONE, drive=7)
    _pa_pin = pin          # resident: dropping it releases the pad (see above)
    return pin


def amp_off():
    """Drive the amplifier enable low. Call once at boot so the amp is muted
    before the first sound, and after every playback."""
    try:
        _pa_claim().value(0)
    except BaseException as error:
        print("[audio] PA disable failed: {}".format(error))


def _pa_enable():
    """Raise the amp enable pin. Returns the resident Pin or None (an
    unavailable Pin does not break audio itself)."""
    try:
        pin = _pa_claim()
        pin.value(1)
        return pin
    except BaseException as error:
        print("[audio] PA enable failed: {}".format(error))
        return None


def _pa_disable(pin):
    """Lower the amp enable. The Pin stays resident: releasing it would stop
    driving the pad and leave the amplifier enable floating."""
    amp_off()
