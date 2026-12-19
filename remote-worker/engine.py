"""One explicitly configured media file. No request supplies a path."""
import subprocess
from pathlib import Path


def source(root, relative):
    base = Path(root).resolve(strict=True)
    path = (base / relative).resolve(strict=True)
    if Path(relative).is_absolute() or not path.is_relative_to(base) or not path.is_file():
        raise ValueError("invalid media entry")
    return path


def remux(path, browser, start=0):
    seek = ["-ss", str(start)] if start > 0 else []
    mux = (["-movflags", "empty_moov+default_base_moof+frag_keyframe",
            "-frag_duration", "1000000", "-f", "mp4"] if browser
           else ["-f", "mpegts"])
    return subprocess.Popen(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-re", *seek, "-i", str(path),
         "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", *mux, "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


def reap(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def duration(path):
    import math
    seconds = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], timeout=8, stderr=subprocess.DEVNULL))
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("invalid duration")
    return seconds
