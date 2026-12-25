"""Stills at the moments that matter, on one sheet, to look at before encoding. The stills are also kept one by one."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

take = Path(sys.argv[1])
d = json.loads((take / "frames.json").read_text()); F, S = d["frames"], d["stills"]
def frame_at(t): return max((f for f in F if f["t"] <= t), key=lambda f: f["t"])["file"]
picks = {s["name"]: frame_at(s["t"] - 0.15) for s in S}
(take / "picks.json").write_text(json.dumps(picks, indent=1))
stills = take / "stills"; shutil.rmtree(stills, ignore_errors=True); stills.mkdir()
ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
for number, (name, file) in enumerate(picks.items(), 1):
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(take / "frames" / file), "-vf", "crop=1920:1080:0:0", str(stills / f"{number:02d} {name}.png")], check=True)
listing = take / "picks.txt"
listing.write_text("ffconcat version 1.0\n" + "".join(f"file '{(take / 'frames' / file).resolve()}'\nduration 1\n" for file in picks.values()))
cols = 4; rows = -(-len(picks) // cols)
subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf", f"fps=1,crop=1920:1080:0:0,scale=640:360,tile={cols}x{rows}:padding=2:color=white",
                "-frames:v", "1", "-q:v", "3", str(take / "sheet.jpg")], check=True)
print(len(picks), "stills; waits:", [round(m["to"] - m["from"], 1) for m in d["marks"]])
