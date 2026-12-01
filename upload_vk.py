import os
import requests


def upload_to_vk_clips(video_path: str, description: str) -> dict:
    access_token = os.environ.get("VK_ACCESS_TOKEN", "").strip()
    if not access_token:
        return {"status": "skipped", "reason": "VK_ACCESS_TOKEN not configured"}

    file_size = os.path.getsize(video_path)
    resp = requests.post(
        "https://api.vk.com/method/shortVideo.create",
        data={
            "v": "5.199",
            "access_token": access_token,
            "file_size": file_size,
            "description": description[:2000],
            "wallpost": 1,
        },
        timeout=30,
    ).json()

    if "error" in resp:
        return {"status": "error", "error": resp["error"]}

    upload_url = resp["response"]["upload_url"]
    with open(video_path, "rb") as f:
        up_resp = requests.post(upload_url, files={"file": f}, timeout=120).json()

    return {"status": "uploaded", "response": up_resp}
