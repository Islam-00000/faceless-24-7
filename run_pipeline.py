import argparse
import csv
import os
from datetime import datetime, timezone
from pathlib import Path

from generate_video import OUTPUT_DIR, render_video, select_script
from notify_ntfy import send_ntfy_notification
from upload_vk import upload_to_vk_clips
from upload_youtube import upload_to_youtube

BASE_DIR = Path(__file__).resolve().parent
LOG_FILE = BASE_DIR / "channels_log.csv"


def append_log(row: dict) -> None:
    file_exists = LOG_FILE.exists() and LOG_FILE.stat().st_size > 0
    fieldnames = ["date", "track", "script_id", "platform", "title", "offer_url", "status", "video_file"]
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def run_for_track(track: str, skip_upload: bool = False) -> dict:
    script = select_script(track=track)
    meta = render_video(script, OUTPUT_DIR)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

    # Save TikTok ready-to-copy text file alongside video
    tt_txt = Path(meta["video_path"]).with_suffix(".tiktok.txt")
    tt_txt.write_text(
        f"TITLE:\n{meta['title']}\n\nDESCRIPTION:\n{meta['description']}\n\nHASHTAGS:\n{meta['hashtags']}\n\nOFFER LINK:\n{meta['offer_url']}\n",
        encoding="utf-8",
    )

    if skip_upload:
        append_log({
            "date": now_str,
            "track": track,
            "script_id": meta["script_id"],
            "platform": "local_test",
            "title": meta["title"],
            "offer_url": meta["offer_url"],
            "status": "rendered",
            "video_file": Path(meta["video_path"]).name,
        })
        return meta

    yt_res = upload_to_youtube(meta["video_path"], meta["title"], meta["description"])
    append_log({
        "date": now_str,
        "track": track,
        "script_id": meta["script_id"],
        "platform": "youtube_shorts",
        "title": meta["title"],
        "offer_url": meta["offer_url"],
        "status": yt_res.get("status", "unknown"),
        "video_file": Path(meta["video_path"]).name,
    })

    if track == "ru_rf":
        vk_res = upload_to_vk_clips(meta["video_path"], meta["description"])
        append_log({
            "date": now_str,
            "track": track,
            "script_id": meta["script_id"],
            "platform": "vk_clips",
            "title": meta["title"],
            "offer_url": meta["offer_url"],
            "status": vk_res.get("status", "unknown"),
            "video_file": Path(meta["video_path"]).name,
        })

    append_log({
        "date": now_str,
        "track": track,
        "script_id": meta["script_id"],
        "platform": "tiktok_artifact",
        "title": meta["title"],
        "offer_url": meta["offer_url"],
        "status": "ready_for_manual_post",
        "video_file": Path(meta["video_path"]).name,
    })

    return meta


def main():
    parser = argparse.ArgumentParser(description="Run full 24/7 faceless pipeline.")
    parser.add_argument("--tracks", nargs="+", default=["en_ai", "ru_rf"], choices=["en_ai", "ru_rf"])
    parser.add_argument("--skip-upload", action="store_true", help="Only render videos, skip API uploads")
    args = parser.parse_args()

    results = []
    for t in args.tracks:
        results.append(run_for_track(t, skip_upload=args.skip_upload))

    if not args.skip_upload:
        run_url = os.environ.get("GITHUB_RUN_URL", "")
        summary_lines = [f"- {r['track']}: {r['title']}" for r in results]
        send_ntfy_notification(
            title=f"Готовы {len(results)} ролика для TikTok / Shorts",
            message="Скачай ролики из артефактов GitHub и залей в TikTok за 1 минуту:\n" + "\n".join(summary_lines),
            click_url=run_url,
        )


if __name__ == "__main__":
    main()
