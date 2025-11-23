from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
# Simpan hasil di luar repo, ke R:\.Z
DOWNLOAD_DIR = Path(r"R:\.Z")
STATE_FILE = BASE_DIR / "downloaded.json"

DEFAULT_MAX_VIDEOS = 5
DEFAULT_START_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

# Selector fallback untuk area rekomendasi YouTube
RECOMMENDATION_SELECTORS = [
    "ytd-compact-video-renderer a#thumbnail",
    "ytd-rich-item-renderer a#thumbnail",
    "a#thumbnail.yt-simple-endpoint",
    "a#video-title-link",
    "a#video-title",
    # Pornhub / generic video lists
    "a[href*='view_video.php?viewkey=']",
    "li.videoBox a[href*='viewkey']",
    "div.video-wrapper a[href*='viewkey']",
    ".recommendedVideos a[href*='viewkey']",
    # Kingbokep / generic view pages
    "a[href*='/view/']",
    ".video-thumb a",
    ".thumb a",
]
