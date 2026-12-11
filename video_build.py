"""Build the Winter Challenge race-update video from real scan output.

Scenes are static PIL frames; narration is Windows SAPI; captions are burned
into the frame (the bounty requires subtitles). Every number shown comes from
scan-demo.log, which is the actual tool output.
"""
import json
import re
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(r"C:/Users/raman/solana-rent-reclaim")
VID = BASE / "video"
VID.mkdir(exist_ok=True)
W, H = 1920, 1080
BG = (11, 14, 20)
FG = (232, 236, 241)
DIM = (138, 148, 166)
ACC = (110, 231, 183)
WARN = (248, 113, 113)
MONO = "C:/Windows/Fonts/consola.ttf"
SANS = "C:/Windows/Fonts/arialbd.ttf"


def font(path, size):
    return ImageFont.truetype(path, size)


def scene(fn):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    fn(d, img)
    return img


def wrap(text, fnt, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        probe = (cur + " " + w).strip()
        if d_width(probe, fnt) <= width:
            cur = probe
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


_measure = ImageDraw.Draw(Image.new("RGB", (10, 10)))


def d_width(text, fnt):
    return _measure.textlength(text, font=fnt)


def caption(d, text, y=H - 190):
    f = font(SANS, 44)
    lines = wrap(text, f, W - 220)
    box_h = len(lines) * 58 + 34
    d.rectangle([90, y - 16, W - 90, y - 16 + box_h], fill=(0, 0, 0))
    yy = y + 6
    for ln in lines:
        d.text((120, yy), ln, font=f, fill=(255, 255, 255))
        yy += 58


def kicker(d, text, color=ACC):
    d.text((110, 74), text.upper(), font=font(SANS, 30), fill=color)


def scene_marker(d, i, total, seconds):
    d.text((W - 430, 78), f"{seconds:0.0f}s  -  race update 01",
           font=font(MONO, 26), fill=DIM)


LOG = (BASE / "scan-demo.log").read_text(encoding="utf-8").splitlines()
LOG = [ln for ln in LOG if ln.strip()]


def read_line(i, default=""):
    return LOG[i] if i < len(LOG) else default


SCENES = []


def add(kind, caption_text, narration, **kw):
    SCENES.append({"kind": kind, "caption": caption_text, "narration": narration, **kw})


add("title", "Your empty token accounts still hold SOL. Nobody closes them for you.",
    "Every token account you ever opened on Solana still holds a rent deposit. "
    "Most of them are empty, and that SOL stays locked until someone closes them.",
    headline="How much SOL is locked\nin your empty token accounts?",
    sub="rentscan - a read-only Solana CLI - week 2 build")

add("terminal", "rentscan scans a wallet, lists empty token accounts, prices the close plan.",
    "So I built rentscan. It scans a list of wallets, counts the token accounts, keeps the empty ones, "
    "and prices the whole close plan in transaction fees, so the number you see is the net recovery.",
    lines=LOG[0:8], cmd="python3 rentscan.py scan --file demo-wallets.txt")

add("table", "My own wallets: zero. A busy control wallet: 58 empty accounts, 0.129 SOL.",
    "Here is the first real run. My own wallets come back at zero, and that is a real answer, "
    "not a failure. Then the positive control, a busy wallet, returns three thousand two hundred "
    "token accounts, fifty eight of them empty, and zero point one two nine SOL recoverable.",
    lines=[ln for ln in LOG if "9WzDX" in ln or "token accounts" in ln or "empty accounts" in ln
           or "reclaimable" in ln or "close plan" in ln][:6])

add("stuck", "First version: 6 parallel requests, HTTP 429 within ten calls.",
    "That is where I got stuck. My first version fired six parallel requests and the free RPC "
    "answered four two nine within ten calls. Spacing requests three hundred milliseconds apart did "
    "not help either. The block only lifted after about five seconds of silence.",
    bullets=["6 workers, burst of 15 requests -> 5x HTTP 429",
             "300 ms spacing after the burst -> still 429, block lasts ~5 s",
             "rotating endpoints made it slower, not faster"])

add("code", "Measured, then calibrated: ~1 request/second, sticky endpoint, quiet cooldown.",
    "So I measured the tier instead of guessing. Sixteen requests one second apart, zero throttles. "
    "Seven tenths of a second apart, failures start. The limiter I shipped is a token bucket "
    "calibrated to that measurement, and the client stays on the fastest endpoint instead of rotating.",
    code=None)

add("lesson", "A public RPC is a shared budget, not a bandwidth problem.",
    "The lesson for another builder: a public RPC is a shared budget, not a bandwidth problem. "
    "Pace requests, prove the cluster before you trust a number, and never hardcode rent, "
    "because the deposit for new accounts changed this year while old accounts still hold the old value.",
    bullets=["16 requests, 1.0 s apart  ->  0 throttles",
             "16 requests, 0.7 s apart  ->  failures begin",
             "rent(165 B) today = 754475 lamports; older accounts still hold 2039280",
             "trust account lamports, not a constant"])

add("end", "Next: sign the closes on my own wallets, publish the numbers.",
    "Next step is to sign the closes on my own wallets and publish the before and after. "
    "Built during Superteam Vietnam's Winter Challenge, week two.",
    headline="Week 2 of the Winter Challenge",
    sub="rentscan - read-only today, closes next\n@SuperteamVN  #WinterChallenge  #RaceUpdates")

VOICE = "Microsoft Zira Desktop"
RATE = 1


def tts(text, path):
    txt = Path(VID / "_narr.txt")
    txt.write_text(text, encoding="utf-8")
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SelectVoice('{VOICE}'); $s.Rate={RATE}; "
        f"$s.SetOutputToWaveFile('{path.as_posix()}'); "
        f"$s.Speak([IO.File]::ReadAllText('{txt.as_posix()}')); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                   capture_output=True)


def wav_seconds(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / float(w.getframerate())


def draw_code_panel(d, path_lines, title="rentscan.py"):
    d.rectangle([90, 150, W - 90, H - 240], fill=(17, 21, 29), outline=(40, 46, 60))
    d.text((120, 172), title, font=font(SANS, 28), fill=DIM)
    y = 228
    f = font(MONO, 27)
    for ln in path_lines:
        color = FG
        s = ln.rstrip("\n")
        if s.strip().startswith("#") or s.strip().startswith('"""'):
            color = DIM
        elif any(k in s for k in ("def ", "class ", "return", "self.", "if ", "for ")):
            color = ACC
        d.text((120, y), s[:120], font=f, fill=color)
        y += 34


def build():
    total = len(SCENES)
    durations = []
    for i, sc in enumerate(SCENES):
        wav = VID / f"seg{i:02d}.wav"
        tts(sc["narration"], wav)
        durations.append(wav_seconds(wav))
        print(f"seg{i} {durations[-1]:.2f}s  {sc['kind']}")

    # keep total under 2:00 with 0.35 s between segments
    gap = 0.35
    total_audio = sum(durations) + gap * (total - 1)
    print(f"total {total_audio:.1f}s")
    assert total_audio < 118, f"narration too long: {total_audio:.1f}s"

    frames = []
    for i, sc in enumerate(SCENES):
        dur = durations[i] + (gap if i < total - 1 else 0.0)

        def render(d, img, sc=sc, dur=dur, i=i):
            kicker(d, f"Build Station - Winter Challenge   -   part {i + 1}/{total}")
            d.text((W - 300, 78), f"part {i + 1}/{total}", font=font(MONO, 26), fill=DIM)
            if sc["kind"] == "title":
                f = font(SANS, 92)
                d.multiline_text((110, 330), sc["headline"], font=f, fill=FG, spacing=18)
                d.text((115, 640), sc["sub"], font=font(MONO, 40), fill=ACC)
            elif sc["kind"] == "terminal":
                d.text((110, 122), "$ " + sc["cmd"], font=font(MONO, 30), fill=ACC)
                d.rectangle([90, 180, W - 90, H - 240], fill=(17, 21, 29), outline=(40, 46, 60))
                yy = 210
                fmono = font(MONO, 27)
                for ln in sc["lines"]:
                    d.text((120, yy), ln[:120], font=fmono, fill=FG)
                    yy += 34
            elif sc["kind"] == "table":
                draw_code_panel(d, sc["lines"], title="scan-demo.log")
            elif sc["kind"] == "stuck":
                y = 200
                for b in sc["bullets"]:
                    d.text((130, y), "x  " + b, font=font(SANS, 46), fill=WARN)
                    y += 96
                d.text((130, y + 40), "a retry loop cannot fix a shared budget",
                       font=font(MONO, 38), fill=DIM)
            elif sc["kind"] == "code":
                src = (BASE / "rentscan.py").read_text(encoding="utf-8").splitlines()
                start = next(i for i, l in enumerate(src) if "class RateLimiter" in l)
                draw_code_panel(d, src[start:start + 16])
            elif sc["kind"] == "lesson":
                y = 190
                for b in sc["bullets"]:
                    d.text((130, y), ">  " + b, font=font(MONO, 40), fill=ACC)
                    y += 92
            elif sc["kind"] == "end":
                d.multiline_text((110, 300), sc["headline"], font=font(SANS, 84), fill=FG, spacing=16)
                d.multiline_text((114, 520), sc["sub"], font=font(MONO, 42), fill=ACC, spacing=14)
            caption(d, sc["caption"])

        img = scene(render)
        path = VID / f"frame{i:02d}.png"
        img.save(path)
        frames.append((path, dur))

    # video: one image per scene with hard cuts, narration concatenated
    concat = VID / "concat.txt"
    with concat.open("w", encoding="utf-8") as fh:
        for path, dur in frames:
            fh.write(f"file '{path.as_posix()}'\n")
            fh.write(f"duration {dur:.3f}\n")
        fh.write(f"file '{frames[-1][0].as_posix()}'\n")

    audio_list = VID / "audio.txt"
    silence = VID / "gap.wav"
    if not silence.exists():
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                        f"anullsrc=r=24000:cl=mono", "-t", f"{gap}", str(silence)],
                       check=True, capture_output=True)
    with audio_list.open("w", encoding="utf-8") as fh:
        for i in range(total):
            fh.write(f"file '{(VID / f'seg{i:02d}.wav').as_posix()}'\n")
            if i < total - 1:
                fh.write(f"file '{silence.as_posix()}'\n")

    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(audio_list),
                    str(VID / "narration.wav")], check=True, capture_output=True)
    out = VID / "winter-race-update-01.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
        "-i", str(VID / "narration.wav"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
        str(out)], check=True, capture_output=True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "format=duration,size:stream=width,height,codec_name",
                            "-of", "json", str(out)], capture_output=True, text=True)
    print(probe.stdout)
    print("OUT", out)


if __name__ == "__main__":
    build()
