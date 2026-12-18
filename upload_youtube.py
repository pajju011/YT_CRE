
#!/usr/bin/env python3
"""
upload_youtube.py — Parameterized, validated YouTube Shorts uploader.
Requires explicit video path, title, description, privacy setting, and user confirmation.
"""

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.pipeline_utils import configure_utf8_io, redact_secrets, validate_media_file

configure_utf8_io()

TOKEN = ROOT / "token.json"
ALLOWED_PRIVACY = ("private", "unlisted", "public")


def upload_video(
    video_path: Path,
    title: str,
    description: str = "",
    privacy: str = "private",
    tags: Optional[List[str]] = None,
    confirmed: bool = False,
    dry_run: bool = False,
    token_path: Optional[Path] = None,
    service_factory: Optional[Callable[[Any], Any]] = None,
) -> Dict[str, Any]:
    """Validate selected video and metadata, then upload to YouTube."""
    if not confirmed:
        return {"ok": False, "stage": "confirmation_required", "error": "Explicit user confirmation is required before publishing to YouTube."}

    title_clean = (title or "").strip()
    if not title_clean:
        return {"ok": False, "stage": "input_validation", "error": "Video title is required for YouTube upload."}

    if privacy not in ALLOWED_PRIVACY:
        return {"ok": False, "stage": "input_validation", "error": f"Invalid privacy setting '{privacy}'. Choose one of: {', '.join(ALLOWED_PRIVACY)}."}

    vpath = Path(video_path).resolve()
    vcheck = validate_media_file(vpath, require_video=True, require_audio=False, min_duration=0.2, min_bytes=1024, check_decode=True)
    if not vcheck.get("ok"):
        return {"ok": False, "stage": "media_validation", "error": f"Cannot upload invalid video: {vcheck.get('error')}"}

    tag_list = [t.strip() for t in (tags or ["Shorts", "VideoAI"]) if t.strip()]
    body = {
        "snippet": {
            "title": title_clean[:100],
            "description": (description or "").strip(),
            "tags": tag_list,
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "video": str(vpath),
            "body": body,
            "message": f"Dry-run validated {vpath.name} ({vcheck['duration']:.2f}s) for {privacy} upload.",
        }

    tok = Path(token_path) if token_path else TOKEN
    if service_factory is None and not tok.exists():
        return {"ok": False, "stage": "auth_missing", "error": f"YouTube credentials token not found at {tok}. Run auth_login.py first."}

    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload

        if service_factory is not None:
            youtube = service_factory(tok)
        else:
            credentials = Credentials.from_authorized_user_file(
                str(tok),
                scopes=[
                    "https://www.googleapis.com/auth/youtube.upload",
                    "https://www.googleapis.com/auth/youtube",
                ],
            )
            youtube = build("youtube", "v3", credentials=credentials)

        media = MediaFileUpload(str(vpath), mimetype="video/mp4", resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = request.execute()
        vid_id = response["id"]
        studio_url = f"https://studio.youtube.com/video/{vid_id}/edit"
        return {
            "ok": True,
            "video_id": vid_id,
            "video": str(vpath),
            "title": body["snippet"]["title"],
            "privacy": privacy,
            "studio_url": studio_url,
            "output": f"Uploaded '{body['snippet']['title']}' ({privacy}) — Video ID: {vid_id}\nYouTube Studio: {studio_url}",
        }
    except Exception as e:
        return {"ok": False, "stage": "youtube_upload", "error": redact_secrets(str(e))}


def main():
    parser = argparse.ArgumentParser(description="Upload a validated MP4 short to YouTube.")
    parser.add_argument("--video", required=True, help="Explicit path to the MP4 file to upload")
    parser.add_argument("--title", required=True, help="YouTube video title")
    parser.add_argument("--description", default="", help="YouTube video description")
    parser.add_argument("--privacy", choices=list(ALLOWED_PRIVACY), default="private", help="Privacy status")
    parser.add_argument("--tags", default="Shorts,VideoAI", help="Comma-separated video tags")
    parser.add_argument("--confirm", action="store_true", help="Confirm publication to YouTube")
    parser.add_argument("--dry-run", action="store_true", help="Validate video & payload without calling YouTube API")
    args = parser.parse_args()

    res = upload_video(
        video_path=Path(args.video),
        title=args.title,
        description=args.description,
        privacy=args.privacy,
        tags=args.tags.split(","),
        confirmed=args.confirm,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, indent=2))
    if not res.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
