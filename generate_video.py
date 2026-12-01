import argparse
import asyncio
import csv
import json
import os
import random
import subprocess
import tempfile
import textwrap
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import edge_tts

BASE_DIR = Path(__file__).resolve().parent
ASSETS_BG_DIR = BASE_DIR / "assets" / "backgrounds"
ASSETS_MUSIC_DIR = BASE_DIR / "assets" / "music"
OUTPUT_DIR = BASE_DIR / "output"
SCRIPTS_FILE = BASE_DIR / "scripts_bank.json"
LOG_FILE = BASE_DIR / "channels_log.csv"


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


def build_ass_subtitles(
    words: list[dict],
    ass_path: Path,
    is_ru: bool = False,
    total_dur: float = 25.0,
    hook_banner: str = "",
) -> None:
    """Build centered 9:16 ASS subtitles + top hook banner + bottom CTA banner."""
    font_name = "DejaVu Sans" if os.name != "nt" else "Arial"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},56,&H00FFFFFF,&H0000FFFF,&H00000000,&H99000000,-1,0,0,0,100,100,0,0,1,6,3,5,110,110,120,1
Style: HookBanner,{font_name},48,&H00FFFFFF,&H00FFFFFF,&H001414D8,&H001414D8,-1,0,0,0,100,100,0,0,3,16,0,8,90,90,230,1
Style: CtaBanner,{font_name},40,&H00000000,&H00000000,&H0000FFFF,&H0000FFFF,-1,0,0,0,100,100,0,0,3,14,0,2,90,90,340,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]

    if hook_banner:
        wrapped_hook = r"\N".join(textwrap.wrap(hook_banner.upper(), width=24))
        lines.append(
            f"Dialogue: 2,{format_ass_time(0.0)},{format_ass_time(min(3.8, total_dur))},HookBanner,,0,0,0,,{wrapped_hook}\n"
        )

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

    cta_start = max(0.0, total_dur - 4.8)
    cta_text = ">>> ССЫЛКА В ПРОФИЛЕ И ЗАКРЕПЕ <<<" if is_ru else ">>> LINK IN BIO & PINNED COMMENT <<<"
    lines.append(
        f"Dialogue: 2,{format_ass_time(cta_start)},{format_ass_time(total_dur)},CtaBanner,,0,0,0,,{cta_text}\n"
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


async def _run_tts(text: str, voice: str, mp3_path: Path, boundary: str, rate: str = "+0%") -> list[dict]:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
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
    """Generate TTS audio via Edge-TTS and return word timestamps (fast fallback)."""
    clean_text = (
        text.replace(" — ", ", ")
        .replace(" – ", ", ")
        .replace(" - ", ", ")
        .replace("—", ", ")
    )
    fallback_voice = "en-US-AvaMultilingualNeural" if "Svetlana" in voice or "Ava" in voice or "Emma" in voice else "en-US-AndrewMultilingualNeural"

    if voice.startswith("ru-"):
        try:
            words = await _run_tts(clean_text, voice, mp3_path, boundary="SentenceBoundary", rate="+0%")
            if words:
                return words
        except edge_tts.exceptions.NoAudioReceived:
            pass

    for candidate_voice in (voice, fallback_voice):
        if candidate_voice == voice and voice.startswith("ru-"):
            continue
        for boundary in ("WordBoundary", "SentenceBoundary"):
            try:
                words = await _run_tts(clean_text, candidate_voice, mp3_path, boundary=boundary, rate="+0%")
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


def _build_montage_from_urls(urls: list[str], tmp_dir: Path, needed_duration: float, prefix: str) -> Path | None:
    clip_len = 2.2
    num_needed = max(1, int(needed_duration / clip_len) + 2)
    max_downloads = 5
    segment_paths = []
    downloaded = 0

    for idx, dl_url in enumerate(urls):
        if downloaded >= max_downloads or len(segment_paths) >= num_needed:
            break
        raw_clip = tmp_dir / f"{prefix}_raw_{idx}.mp4"
        try:
            dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(dl_req, timeout=20) as r_vid:
                raw_clip.write_bytes(r_vid.read())
            downloaded += 1

            dur = get_audio_duration(raw_clip)
            offsets = [0.0]
            if dur > 5.0:
                offsets.append(min(3.0, dur - clip_len - 0.2))

            for sub_i, start_ss in enumerate(offsets):
                seg_clip = tmp_dir / f"{prefix}_seg_{idx}_{sub_i}.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-ss", f"{max(0.0, start_ss):.2f}", "-i", str(raw_clip),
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
        except Exception:
            continue

    if not segment_paths:
        return None

    random.shuffle(segment_paths)
    concat_list = tmp_dir / f"concat_{prefix}.txt"
    while len(segment_paths) < num_needed:
        segment_paths.append(segment_paths[len(segment_paths) % len(segment_paths)])

    concat_list.write_text("".join(f"file '{p.name}'\n" for p in segment_paths), encoding="utf-8")
    montage_path = tmp_dir / f"montage_{prefix}.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(montage_path)],
        cwd=str(tmp_dir),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return montage_path


def fetch_pexels_montage(query: str, tmp_dir: Path, needed_duration: float) -> Path | None:
    api_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        q = urllib.parse.quote(query)
        url = f"https://api.pexels.com/videos/search?query={q}&orientation=portrait&per_page=15"
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        videos = data.get("videos", [])
        random.shuffle(videos)
        urls = []
        for vid in videos:
            files = sorted(
                [vf for vf in vid.get("video_files", []) if vf.get("file_type") == "video/mp4"],
                key=lambda x: abs((x.get("height") or 0) - 1280),
            )
            if files:
                urls.append(files[0]["link"])
        return _build_montage_from_urls(urls, tmp_dir, needed_duration, "pexels")
    except Exception as exc:
        print(f"[WARN] Pexels fetch failed: {exc}")
        return None


def fetch_pixabay_montage(query: str, tmp_dir: Path, needed_duration: float) -> Path | None:
    api_key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        q = urllib.parse.quote(query)
        url = f"https://pixabay.com/api/videos/?key={api_key}&q={q}&per_page=15"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        hits = data.get("hits", [])
        if not hits:
            return None
        # Prefer vertical clips first, then shuffle within groups
        portrait = [h for h in hits if (h.get("videos", {}).get("medium", {}).get("height", 0) >= h.get("videos", {}).get("medium", {}).get("width", 1))]
        other = [h for h in hits if h not in portrait]
        random.shuffle(portrait)
        random.shuffle(other)
        ordered = portrait + other

        urls = []
        for hit in ordered:
            videos = hit.get("videos", {})
            v_info = videos.get("small") or videos.get("medium") or videos.get("tiny")
            if v_info and v_info.get("url"):
                urls.append(v_info["url"])
        return _build_montage_from_urls(urls, tmp_dir, needed_duration, "pixabay")
    except Exception as exc:
        print(f"[WARN] Pixabay fetch failed: {exc}")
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

        raw_duration = get_audio_duration(voice_mp3) + 0.4
        # Base 1.1x speed + micro-uniquification
        speed_factor = round(random.uniform(1.08, 1.13), 4)
        scaled_words = [
            {
                "text": w["text"],
                "start": w["start"] / speed_factor,
                "end": w["end"] / speed_factor,
            }
            for w in words
        ]
        total_out_dur = raw_duration / speed_factor

        build_ass_subtitles(
            scaled_words,
            subs_ass,
            is_ru=(script["track"] == "ru_rf"),
            total_dur=total_out_dur,
            hook_banner=script.get("hook_banner", ""),
        )

        brightness = round(random.uniform(-0.15, -0.09), 3)
        contrast = round(random.uniform(1.04, 1.12), 3)
        saturation = round(random.uniform(1.05, 1.15), 3)

        pexels_bg = fetch_pexels_montage(
            script.get("pexels_query", "technology abstract"),
            tmp_dir,
            total_out_dur,
        )
        pixabay_bg = None if pexels_bg else fetch_pixabay_montage(
            script.get("pexels_query", "technology"),
            tmp_dir,
            total_out_dur,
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
                f"color=c=black:s=270x480:r=30:d={total_out_dur:.2f},"
                f"geq=r='35+30*sin(2*PI*(X/270+T*0.18+{r_shift}))':"
                f"g='20+25*cos(2*PI*(Y/480-T*0.14+{g_shift}))':"
                f"b='70+50*sin(2*PI*((X+Y)/600+T*0.12+{b_shift}))',"
                f"scale=1080:1920:flags=bilinear"
            )
            inputs.extend(["-f", "lavfi", "-i", bg_src])
            v_in = "[0:v]"

        inputs.extend(["-i", str(voice_mp3)])

        v_filter = (
            f"{v_in}"
            f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation},"
            f"drawbox=x=0:y=1906:w='iw*min(1,t/{total_out_dur:.2f})':h=14:color=yellow@0.95:t=fill,"
            f"ass=subtitles.ass[vout]"
        )
        filter_parts.append(v_filter)

        fade_start = max(0.0, total_out_dur - 1.5)
        if music_clip:
            inputs.extend(["-stream_loop", "-1", "-i", str(music_clip)])
            a_filter = (
                f"[1:a]atempo={speed_factor},volume=1.40[voice];"
                f"[2:a]afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=1.5,volume=0.11[bgm];"
                f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
        else:
            a_filter = f"[1:a]atempo={speed_factor},volume=1.40[aout]"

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
            "-crf", "21",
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

    # Rotate through least-used scripts so consecutive runs don't repeat
    counts = Counter()
    if LOG_FILE.exists():
        try:
            with open(LOG_FILE, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    sid = row.get("script_id")
                    if sid:
                        counts[sid] += 1
        except Exception:
            pass

    min_count = min(counts[s["id"]] for s in scripts)
    least_used = [s for s in scripts if counts[s["id"]] == min_count]
    return random.choice(least_used)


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
