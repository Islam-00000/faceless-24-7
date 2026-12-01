import argparse
import asyncio
import json
import os
import random
import subprocess
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import edge_tts

BASE_DIR = Path(__file__).resolve().parent
ASSETS_BG_DIR = BASE_DIR / "assets" / "backgrounds"
ASSETS_MUSIC_DIR = BASE_DIR / "assets" / "music"
OUTPUT_DIR = BASE_DIR / "output"
SCRIPTS_FILE = BASE_DIR / "scripts_bank.json"


def format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    centis = int(round((seconds - int(seconds)) * 100))
    if centis >= 100:
        secs += 1
        centis -= 100
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def build_ass_subtitles(words: list[dict], ass_path: Path, is_ru: bool = False, total_dur: float = 25.0) -> None:
    """Build centered 9:16 ASS subtitles with active word highlight and safe mobile margins."""
    font_name = "DejaVu Sans" if os.name != "nt" else "Arial"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},58,&H00FFFFFF,&H0000FFFF,&H00000000,&H99000000,-1,0,0,0,100,100,0,0,1,6,3,5,110,110,120,1
Style: CtaBanner,{font_name},44,&H0000FFFF,&H0000FFFF,&H00000000,&HCC000000,-1,0,0,0,100,100,0,0,3,12,0,2,80,80,320,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    chunk_size = 2
    chunks = [words[i : i + chunk_size] for i in range(0, len(words), chunk_size)]

    for c_idx, chunk in enumerate(chunks):
        next_chunk_start = chunks[c_idx + 1][0]["start"] if c_idx + 1 < len(chunks) else None
        for w_idx, w in enumerate(chunk):
            w_start = w["start"]
            if w_idx + 1 < len(chunk):
                w_end = chunk[w_idx + 1]["start"]
            elif next_chunk_start is not None:
                w_end = min(w["end"] + 0.15, next_chunk_start)
            else:
                w_end = w["end"] + 0.25

            if w_end <= w_start:
                w_end = w_start + 0.08

            styled_parts = []
            for j, item in enumerate(chunk):
                clean_word = item["text"].replace("{", "").replace("}", "").upper()
                if j == w_idx:
                    styled_parts.append(r"{\c&H00FFFF&\fscx108\fscy108}" + clean_word + r"{\c&HFFFFFF&\fscx100\fscy100}")
                else:
                    styled_parts.append(clean_word)

            text_line = " ".join(styled_parts)
            lines.append(
                f"Dialogue: 0,{format_ass_time(w_start)},{format_ass_time(w_end)},Default,,0,0,0,,{text_line}\n"
            )

    cta_start = max(0.0, total_dur - 4.5)
    cta_text = "ССЫЛКА В ПРОФИЛЕ И ЗАКРЕПЕ" if is_ru else "LINK IN BIO & PINNED COMMENT"
    lines.append(
        f"Dialogue: 1,{format_ass_time(cta_start)},{format_ass_time(total_dur)},CtaBanner,,0,0,0,,{cta_text}\n"
    )

    ass_path.write_text("".join(lines), encoding="utf-8")


def split_sentence_to_words(text: str, start_sec: float, dur_sec: float) -> list[dict]:
    raw_words = [w for w in text.strip().split() if w]
    if not raw_words:
        return []
    total_chars = sum(max(1, len(w)) for w in raw_words)
    result = []
    cursor = start_sec
    for w in raw_words:
        w_dur = dur_sec * (max(1, len(w)) / total_chars)
        result.append({"text": w, "start": cursor, "end": cursor + w_dur})
        cursor += w_dur
    return result


async def _run_tts(text: str, voice: str, mp3_path: Path, boundary: str) -> list[dict]:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate="+10%",
        boundary=boundary,
    )
    words = []
    with open(mp3_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_sec = chunk["offset"] / 10_000_000.0
                dur_sec = chunk["duration"] / 10_000_000.0
                words.append({
                    "text": chunk["text"],
                    "start": start_sec,
                    "end": start_sec + dur_sec,
                })
            elif chunk["type"] == "SentenceBoundary":
                start_sec = chunk["offset"] / 10_000_000.0
                dur_sec = chunk["duration"] / 10_000_000.0
                words.extend(split_sentence_to_words(chunk["text"], start_sec, dur_sec))
    return words


async def synthesize_voice(text: str, voice: str, mp3_path: Path) -> list[dict]:
    """Generate 1.1x speed TTS audio via Edge-TTS and return word timestamps."""
    clean_text = (
        text.replace(" — ", ", ")
        .replace(" – ", ", ")
        .replace(" - ", ", ")
        .replace("—", ", ")
    )
    for candidate_voice in (voice, "en-US-AndrewMultilingualNeural"):
        for boundary in ("WordBoundary", "SentenceBoundary"):
            try:
                words = await _run_tts(clean_text, candidate_voice, mp3_path, boundary=boundary)
                if words:
                    return words
            except edge_tts.exceptions.NoAudioReceived:
                continue
    raise RuntimeError("Edge-TTS failed for all voice/boundary fallbacks.")


def get_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


def pick_random_file(directory: Path, extensions: tuple[str, ...]) -> Path | None:
    if not directory.exists():
        return None
    files = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in extensions]
    return random.choice(files) if files else None


def fetch_pixabay_montage(query: str, tmp_dir: Path, needed_duration: float) -> Path | None:
    """Download stock clips from Pixabay and build a dynamic 3.5s-cut montage."""
    api_key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        q = urllib.parse.quote(query)
        url = f"https://pixabay.com/api/videos/?key={api_key}&q={q}&per_page=10"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        hits = data.get("hits", [])
        if not hits:
            return None

        random.shuffle(hits)
        clip_len = 3.5
        num_needed = max(1, int(needed_duration / clip_len) + 1)
        segment_paths = []

        for idx, hit in enumerate(hits):
            if len(segment_paths) >= num_needed:
                break
            videos = hit.get("videos", {})
            v_info = videos.get("medium") or videos.get("small") or videos.get("large")
            if not v_info or not v_info.get("url"):
                continue

            raw_clip = tmp_dir / f"pixabay_raw_{idx}.mp4"
            seg_clip = tmp_dir / f"pixabay_seg_{idx}.mp4"

            dl_req = urllib.request.Request(v_info["url"], headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(dl_req, timeout=30) as r_vid:
                raw_clip.write_bytes(r_vid.read())

            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", str(raw_clip),
                    "-t", f"{clip_len}",
                    "-vf", "scale=1088:1934:force_original_aspect_ratio=increase,crop=1088:1934,setsar=1,fps=30",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    str(seg_clip),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            segment_paths.append(seg_clip)

        if not segment_paths:
            return None

        concat_list = tmp_dir / "concat_pb.txt"
        while len(segment_paths) < num_needed:
            segment_paths.append(segment_paths[len(segment_paths) % len(segment_paths)])

        concat_list.write_text(
            "".join(f"file '{p.name}'\n" for p in segment_paths),
            encoding="utf-8",
        )
        montage_path = tmp_dir / "montage_pb.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(montage_path)],
            cwd=str(tmp_dir),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return montage_path
    except Exception as exc:
        print(f"[WARN] Pixabay fetch failed: {exc}")
        return None


def fetch_pexels_montage(query: str, tmp_dir: Path, needed_duration: float) -> Path | None:
    """Download portrait stock clips from Pexels and build a dynamic 3.5s-cut montage."""
    api_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        q = urllib.parse.quote(query)
        url = f"https://api.pexels.com/videos/search?query={q}&orientation=portrait&per_page=10"
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        videos = data.get("videos", [])
        if not videos:
            return None

        random.shuffle(videos)
        clip_len = 3.5
        num_needed = max(1, int(needed_duration / clip_len) + 1)
        segment_paths = []

        for idx, vid in enumerate(videos):
            if len(segment_paths) >= num_needed:
                break
            files = sorted(
                [vf for vf in vid.get("video_files", []) if vf.get("file_type") == "video/mp4"],
                key=lambda x: abs((x.get("height") or 0) - 1280),
            )
            if not files:
                continue
            dl_url = files[0]["link"]
            raw_clip = tmp_dir / f"pexels_raw_{idx}.mp4"
            seg_clip = tmp_dir / f"pexels_seg_{idx}.mp4"

            dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(dl_req, timeout=30) as r_vid:
                raw_clip.write_bytes(r_vid.read())

            # Cut 3.5s segment normalized to 1088x1934 30fps
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", str(raw_clip),
                    "-t", f"{clip_len}",
                    "-vf", "scale=1088:1934:force_original_aspect_ratio=increase,crop=1088:1934,setsar=1,fps=30",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    str(seg_clip),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            segment_paths.append(seg_clip)

        if not segment_paths:
            return None

        concat_list = tmp_dir / "concat.txt"
        # Repeat segments if fewer than needed
        while len(segment_paths) < num_needed:
            segment_paths.append(segment_paths[len(segment_paths) % len(segment_paths)])

        concat_list.write_text(
            "".join(f"file '{p.name}'\n" for p in segment_paths),
            encoding="utf-8",
        )
        montage_path = tmp_dir / "montage.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(montage_path)],
            cwd=str(tmp_dir),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return montage_path
    except Exception as exc:
        print(f"[WARN] Pexels fetch failed, using fallback background: {exc}")
        return None


def render_video(script: dict, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    full_text = f"{script['hook']} {script['body']} {script['cta']}"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_name = f"{script['id']}_{timestamp}"
    final_mp4 = output_dir / f"{base_name}.mp4"
    meta_json = output_dir / f"{base_name}.json"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        voice_mp3 = tmp_dir / "voice.mp3"
        subs_ass = tmp_dir / "subtitles.ass"

        words = asyncio.run(synthesize_voice(full_text, script["voice"], voice_mp3))
        if not words:
            raise RuntimeError("Edge-TTS returned no word boundaries.")

        duration = get_audio_duration(voice_mp3) + 0.4
        build_ass_subtitles(words, subs_ass, is_ru=(script["track"] == "ru_rf"), total_dur=duration)

        # Uniquification parameters
        speed_factor = round(random.uniform(0.985, 1.015), 4)
        brightness = round(random.uniform(-0.12, -0.06), 3)  # Slight darken for crisp subtitles
        contrast = round(random.uniform(1.02, 1.08), 3)
        saturation = round(random.uniform(1.02, 1.12), 3)

        pexels_bg = fetch_pexels_montage(
            script.get("pexels_query", "technology abstract"),
            tmp_dir,
            duration,
        )
        pixabay_bg = None if pexels_bg else fetch_pixabay_montage(
            script.get("pexels_query", "technology"),
            tmp_dir,
            duration,
        )
        local_bg = None if (pexels_bg or pixabay_bg) else pick_random_file(ASSETS_BG_DIR, (".mp4", ".mov", ".webm"))
        bg_clip = pexels_bg or pixabay_bg or local_bg
        music_clip = pick_random_file(ASSETS_MUSIC_DIR, (".mp3", ".wav", ".m4a"))

        inputs = []
        filter_parts = []

        if bg_clip:
            inputs.extend(["-stream_loop", "-1", "-i", str(bg_clip)])
            v_in = (
                f"[0:v]scale=1088:1934:force_original_aspect_ratio=increase,"
                f"crop=1080:1920,setsar=1,fps=30,"
            )
        else:
            r_shift = random.randint(0, 100)
            g_shift = random.randint(0, 100)
            b_shift = random.randint(0, 100)
            bg_src = (
                f"color=c=black:s=270x480:r=30:d={duration:.2f},"
                f"geq=r='40+35*sin(2*PI*(X/270+T*0.18+{r_shift}))':"
                f"g='25+30*cos(2*PI*(Y/480-T*0.14+{g_shift}))':"
                f"b='75+55*sin(2*PI*((X+Y)/600+T*0.12+{b_shift}))',"
                f"scale=1080:1920:flags=bilinear"
            )
            inputs.extend(["-f", "lavfi", "-i", bg_src])
            v_in = "[0:v]"

        # Voice input is index 1
        inputs.extend(["-i", str(voice_mp3)])

        total_out_dur = duration / speed_factor
        # Video filter: uniquification + retention progress bar at bottom + ASS subtitles
        v_filter = (
            f"{v_in}"
            f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation},"
            f"setpts=PTS/{speed_factor},"
            f"drawbox=x=0:y=1906:w='iw*min(1,t/{total_out_dur:.2f})':h=14:color=yellow@0.9:t=fill,"
            f"ass=subtitles.ass[vout]"
        )
        filter_parts.append(v_filter)

        # Audio filter: clean voice + optional real music track (NO synthetic hum!)
        if music_clip:
            inputs.extend(["-stream_loop", "-1", "-i", str(music_clip)])
            a_filter = (
                f"[1:a]atempo={speed_factor},volume=1.35[voice];"
                f"[2:a]volume=0.12[bgm];"
                f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
        else:
            a_filter = f"[1:a]atempo={speed_factor},volume=1.35[aout]"

        filter_parts.append(a_filter)

        cmd = [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]",
            "-map", "[aout]",
            "-t", f"{total_out_dur:.2f}",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "22",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            "-map_metadata", "-1",
            str(final_mp4),
        ]

        subprocess.run(cmd, cwd=str(tmp_dir), check=True)

    offer_url = os.environ.get(script.get("offer_env", ""), "").strip() or "https://example.com/your-affiliate-link"
    description = script["description"].replace("LINK_PLACEHOLDER", offer_url)

    metadata = {
        "script_id": script["id"],
        "track": script["track"],
        "title": script["title"],
        "description": description,
        "hashtags": script["hashtags"],
        "offer_url": offer_url,
        "video_path": str(final_mp4),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_json.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def select_script(track: str | None = None, script_id: str | None = None) -> dict:
    scripts = json.loads(SCRIPTS_FILE.read_text(encoding="utf-8"))
    if script_id:
        for s in scripts:
            if s["id"] == script_id:
                return s
        raise ValueError(f"Script ID '{script_id}' not found.")
    if track:
        scripts = [s for s in scripts if s["track"] == track]
    if not scripts:
        raise ValueError(f"No scripts available for track '{track}'.")
    return random.choice(scripts)


def main():
    parser = argparse.ArgumentParser(description="Generate 9:16 faceless short video.")
    parser.add_argument("--track", choices=["en_ai", "ru_rf"], default=None, help="Content track")
    parser.add_argument("--script-id", default=None, help="Specific script ID")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR), help="Output directory")
    args = parser.parse_args()

    script = select_script(track=args.track, script_id=args.script_id)
    result = render_video(script, Path(args.output_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
