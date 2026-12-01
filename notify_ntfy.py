import os
import requests


def send_ntfy_notification(title: str, message: str, click_url: str = "") -> dict:
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return {"status": "skipped", "reason": "NTFY_TOPIC not configured"}

    headers = {
        "Title": title.encode("utf-8"),
        "Priority": "default",
        "Tags": "clapper,rocket",
    }
    if click_url:
        headers["Click"] = click_url

    resp = requests.post(
        f"https://ntfy.sh/{topic}",
        data=message.encode("utf-8"),
        headers=headers,
        timeout=15,
    )
    return {"status": "sent" if resp.ok else "error", "code": resp.status_code}
