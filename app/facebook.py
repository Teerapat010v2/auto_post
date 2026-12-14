import os
import httpx

def publish_photo(image_path, caption):
    # shortcut: pinned Graph version; check Meta docs for current version/permissions before going live.
    page, token = os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]
    with open(image_path, "rb") as f:
        r = httpx.post(f"https://graph.facebook.com/v21.0/{page}/photos", timeout=120,
                       data={"message": caption, "access_token": token}, files={"source": f})
    r.raise_for_status()
    return r.json()["id"]
