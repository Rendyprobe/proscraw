import hashlib
import string
from pathlib import Path
from threading import Event
from typing import Optional, Set, List, Dict, Any
from urllib.parse import urlparse, urljoin
import shutil
import subprocess

import requests

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from .config import DEFAULT_START_URL, DOWNLOAD_DIR
from .config import RECOMMENDATION_SELECTORS


def sanitize_filename(name: str) -> str:
    allowed = "-_.() %s%s" % (string.ascii_letters, string.digits)
    safe = "".join(ch if ch in allowed else "_" for ch in name)
    return safe or "video"


VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mov", ".avi", ".mkv")
MIN_BYTES_VALID_VIDEO = 1_000_000  # 1MB guard to avoid tiny/blocked downloads


def is_audio_only_m3u8(url: str) -> bool:
    lower = url.lower()
    return "index-v1-a1" in lower or "audio" in lower

AGE_CONFIRM_SELECTORS = [
    "button:has-text('Yes')",
    "button:has-text('I am over 18')",
    "button:has-text('I understand and wish to proceed')",
    "button:has-text('Saya')",
    "button:has-text('Sudah cukup umur')",
    "button:has-text('I am 18 or older')",
    "button:has-text('I am 18 or older - Enter')",
    "tp-yt-paper-button:has-text('Yes')",
    "tp-yt-paper-button:has-text('Sudah cukup umur')",
]


def ensure_video_playing(page: Page) -> None:
    selectors = [
        "button.ytp-large-play-button",
        "button[aria-label*='Play']",
        "button[aria-label*='play']",
        ".vjs-big-play-button",
        ".jw-icon-playback",
        "button:has-text('Play')",
    ]

    def is_playing() -> bool:
        try:
            return bool(
                page.evaluate(
                    """
() => {
  const v = document.querySelector('video');
  if (!v) return false;
  return !v.paused && !v.ended;
}
"""
                )
            )
        except Exception:
            return False

    for _ in range(5):
        # klik tombol play jika ada
        for selector in selectors:
            try:
                el = page.query_selector(selector)
                if el:
                    el.click(force=True)
                    page.wait_for_timeout(300)
                    if is_playing():
                        return
            except Exception:
                continue

        # klik area tengah video
        try:
            vid = page.query_selector("video")
            if vid:
                box = vid.bounding_box()
                if box:
                    cx = box["x"] + box["width"] / 2
                    cy = box["y"] + box["height"] / 2
                    page.mouse.click(cx, cy)
                    page.wait_for_timeout(300)
                    if is_playing():
                        return
        except Exception:
            pass

        # fallback play()
        try:
            page.evaluate(
                """
() => { const v = document.querySelector('video'); if (!v) return false; v.muted = true; v.play && v.play(); return true; }
"""
            )
            page.wait_for_timeout(200)
            if is_playing():
                return
        except Exception:
            pass


def wait_until_playing(page: Page, attempts: int = 5, timeout_ms: int = 4000) -> None:
    """
    Pastikan video benar-benar playing dengan beberapa percobaan dan wait_for_function.
    """
    for _ in range(attempts):
        ensure_video_playing(page)
        try:
            page.wait_for_function(
                "() => { const v = document.querySelector('video'); return v && !v.paused && !v.ended; }",
                timeout=timeout_ms,
            )
            return
        except Exception:
            try:
                page.evaluate(
                    """
() => {
  const v = document.querySelector('video');
  if (!v) return false;
  v.muted = true;
  v.play && v.play();
  return true;
}
"""
                )
            except Exception:
                pass
            page.wait_for_timeout(300)


def get_page_video_duration_seconds(page: Page) -> Optional[float]:
    """Coba baca durasi video dari meta atau elemen video (detik)."""
    try:
        dur = page.evaluate(
            """
() => {
  // meta duration (ISO 8601)
  const meta = document.querySelector('meta[itemprop="duration"]');
  if (meta && meta.content) {
    const c = meta.content;
    const match = /PT(?:(\\d+)H)?(?:(\\d+)M)?(?:(\\d+(?:\\.\\d+)?)S)?/.exec(c);
    if (match) {
      const h = Number(match[1] || 0);
      const m = Number(match[2] || 0);
      const s = Number(match[3] || 0);
      return h * 3600 + m * 60 + s;
    }
  }
  const v = document.querySelector('video');
  if (v && v.duration && isFinite(v.duration)) return Number(v.duration);
  return null;
}
"""
        )
        if dur is None:
            return None
        try:
            return float(dur)
        except Exception:
            return None
    except Exception:
        return None


def handle_age_gate(page: Page) -> None:
    """Klik popup umur kalau muncul (main frame + iframe)."""
    labels = [
        "I am 18 or older - Enter",
        "I am 18 or older",
        "I am over 18",
        "Sudah cukup umur",
        "I understand and wish to proceed",
        "Yes",
    ]

    def try_in_frame(frame: Page) -> bool:
        for selector in AGE_CONFIRM_SELECTORS:
            try:
                btn = frame.query_selector(selector)
                if btn:
                    btn.click(force=True)
                    frame.wait_for_timeout(400)
                    print(f"[age] klik verifikasi umur (selector: {selector})")
                    return True
            except Exception:
                continue
        for text in labels:
            try:
                btn = frame.get_by_text(text, exact=False)
                btn.click(timeout=600)
                frame.wait_for_timeout(400)
                print(f"[age] klik verifikasi umur (text: {text})")
                return True
            except Exception:
                continue
        try:
            clicked = frame.evaluate(
                """
() => {
  const labels = ['I am 18 or older - Enter', 'I am 18 or older', 'I am over 18', 'Sudah cukup umur', 'I understand and wish to proceed', 'Yes'];
  const nodes = Array.from(document.querySelectorAll('button, a, tp-yt-paper-button, yt-button-shape, div, span'));
  for (const node of nodes) {
    const text = (node.innerText || '').replace(/\\s+/g, ' ').trim();
    if (!text) continue;
    if (labels.some(lbl => text.includes(lbl))) {
      node.click();
      return true;
    }
  }
  return false;
}
"""
            )
            if clicked:
                frame.wait_for_timeout(400)
                print("[age] klik verifikasi umur (eval)")
                return True
        except Exception:
            pass
        return False

    for _ in range(2):
        if try_in_frame(page):
            return
        for frame in page.frames:
            if frame is page:
                continue
            if try_in_frame(frame):
                return


def download_via_video_anchor(page: Page) -> bool:
    """Ambil currentSrc/src video, unduh via requests langsung (tanpa event download)."""
    try:
        info = page.evaluate(
            """
() => {
  const v = document.querySelector('video');
  if (!v) return null;
  const src = v.currentSrc || v.src;
  const dur = Number(v.duration) || 0;
  return { src, dur };
}
"""
        )
    except Exception:
        info = None

    if not info or not info.get("src"):
        print("[sniff] tidak ada video src, mungkin belum play")
        return False

    if info.get("src", "").startswith("blob:"):
        print("[sniff] src adalah blob, butuh URL asli (m3u8/mp4) dari network")
        return False

    if info.get("dur", 0) <= 0:
        print("[sniff] durasi tidak terdeteksi >0, coba play ulang lalu ulangi")
        return False

    return fetch_and_save(info["src"], sanitize_filename(page.title()))


def fetch_and_save(url: str, title: str, headers: Optional[Dict[str, str]] = None) -> bool:
    """Unduh URL langsung via requests stream, simpan dengan nama judul."""
    if not url.lower().startswith(("http://", "https://")):
        print(f"[sniff] lewati URL non-http/https: {url}")
        return False
    try:
        resp = requests.get(url, stream=True, timeout=30, headers=headers or {})
        resp.raise_for_status()
        path = Path(urlparse(url).path)
        ext = path.suffix or ".mp4"
        if ext.lower() not in (".mp4", ".m4v", ".webm", ".mov", ".avi", ".mkv"):
            print(f"[sniff] lewati URL non-video utama: {url}")
            return False
        target = DOWNLOAD_DIR / f"{title}{ext}"
        total = 0
        with target.open("wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    total += len(chunk)
                    f.write(chunk)
        if total < MIN_BYTES_VALID_VIDEO:
            try:
                target.unlink(missing_ok=True)
            except Exception:
                pass
            print(f"[sniff] gagal download: ukuran terlalu kecil ({total} bytes)")
            return False
        print(f"[sniff] download -> {target}")
        return True
    except Exception as err:
        print(f"[sniff] gagal download: {err}")
        return False


def direct_download_url(page: Page, url: str, title: str) -> bool:
    """Unduh URL tertentu dengan nama judul (tanpa event download)."""
    headers = build_headers(page)
    return fetch_and_save(url, title, headers=headers)


def build_headers(page: Page) -> Dict[str, str]:
    headers: Dict[str, str] = {
        "Referer": page.url,
    }
    try:
        ua = page.evaluate("() => navigator.userAgent")
        if ua:
            headers["User-Agent"] = ua
    except Exception:
        pass
    try:
        cookies = page.context.cookies()
        if cookies:
            headers["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    except Exception:
        pass
    return headers


def download_m3u8(url: str, title: str, headers: Optional[Dict[str, str]] = None) -> bool:
    """
    Unduh m3u8 via ffmpeg (harus terinstal di PATH). Sertakan header UA/Referer/Cookie bila perlu.
    """
    target = DOWNLOAD_DIR / f"{title}.mp4"
    if is_audio_only_m3u8(url):
        print(f"[sniff] skip m3u8 audio-only: {url}")
        return False
    if target.exists() and target.stat().st_size > MIN_BYTES_VALID_VIDEO:
        print(f"[sniff] skip m3u8, sudah ada: {target}")
        return True
    cmd = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-allowed_extensions",
        "ALL",
        "-protocol_whitelist",
        "file,http,https,tcp,tls,crypto",
        "-y",
    ]
    ua = None
    ref = None
    cookie = None
    if headers:
        header_lines = []
        for k, v in headers.items():
            if k.lower() == "user-agent":
                ua = v
            elif k.lower() == "referer":
                ref = v
            elif k.lower() == "cookie":
                cookie = v
            header_lines.append(f"{k}: {v}")
        if header_lines:
            cmd += ["-headers", "\r\n".join(header_lines)]
    if ua:
        cmd += ["-user_agent", ua]
    if ref:
        cmd += ["-referer", ref]
    if cookie:
        cmd += ["-cookies", cookie]
    cmd += ["-i", url, "-c", "copy", str(target)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if result.returncode == 0:
            try:
                size = target.stat().st_size
            except Exception:
                size = 0
            if size >= MIN_BYTES_VALID_VIDEO:
                print(f"[sniff] download m3u8 -> {target}")
                return True
            try:
                target.unlink(missing_ok=True)
            except Exception:
                pass
            print(f"[sniff] ffmpeg output terlalu kecil ({size} bytes)")
            return False
        err_snippet = result.stderr.strip().splitlines()
        err_msg = err_snippet[0] if err_snippet else result.stderr[:200]
        print(f"[sniff] ffmpeg gagal: {err_msg}")
    except FileNotFoundError:
        print("[sniff] ffmpeg tidak ditemukan di PATH, install ffmpeg untuk unduh m3u8.")
    except subprocess.TimeoutExpired:
        print("[sniff] ffmpeg timeout untuk m3u8")
    return False


def wait_for_long_video_src(page: Page, min_duration: float = 60.0, retries: int = 20, delay_ms: int = 1000) -> Optional[str]:
    """
    Polling untuk mendapatkan video.currentSrc dengan durasi minimal (detik).
    Menghindari m3u8; hanya kembalikan URL bila durasi memenuhi.
    """
    for _ in range(retries):
        try:
            info = page.evaluate(
                """
() => {
  const v = document.querySelector('video');
  if (!v) return null;
  const src = v.currentSrc || v.src;
  const dur = Number(v.duration) || 0;
  return { src, dur };
}
"""
            )
            if info and info.get("src") and info.get("dur", 0) >= min_duration:
                if "m3u8" in info["src"]:
                    return None
                return info["src"]
            if info and info.get("src") and info.get("dur", 0) > 0:
                print("[sniff] src ada tapi durasi < target, tunggu lagi...")
        except Exception:
            pass
        page.wait_for_timeout(delay_ms)
    return None


def extract_pornhub_sources(page: Page) -> List[Dict[str, Any]]:
    """
    Coba ambil mediaDefinitions dari flashvars Pornhub.
    """
    try:
        data = page.evaluate(
            """
() => {
  const candidates = [];
  const fv = window.flashvars || window.flashvars_ || window["flashvars"] || null;
  if (fv && Array.isArray(fv.mediaDefinitions)) candidates.push(fv);
  // kadang ada flashvars_xxxx
  Object.keys(window).forEach(k => {
    if (k.startsWith('flashvars_') && window[k] && Array.isArray(window[k].mediaDefinitions)) {
      candidates.push(window[k]);
    }
  });
  const urls = [];
  for (const item of candidates) {
    if (item.mediaDefinitions) {
      item.mediaDefinitions.forEach(md => {
        if (md.videoUrl) urls.push({url: md.videoUrl, quality: md.quality || md.defaultQuality || null});
      });
    }
  }
  return urls;
}
"""
        )
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict) and d.get("url")]
    except Exception:
        pass
    return []


def collect_perf_media_urls(page: Page) -> List[str]:
    """
    Ambil URL media dari performance entries (m3u8/ts) jika tidak tertangkap listener.
    """
    try:
        urls = page.evaluate(
            """
() => {
  if (!performance || !performance.getEntries) return [];
  return performance.getEntries().map(e => e.name).filter(Boolean);
}
"""
        )
        if not isinstance(urls, list):
            return []
        filtered = []
        for u in urls:
            if not isinstance(u, str):
                continue
            ul = u.lower()
            if ".m3u8" in ul or ul.endswith(".ts"):
                filtered.append(u)
        return filtered
    except Exception:
        return []


def normalize_link(href: str, base: str) -> str:
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urljoin(base, href)


def find_next_recommendation(page: Page, seen: Set[str]) -> Optional[str]:
    for sel in RECOMMENDATION_SELECTORS:
        try:
            elems = page.query_selector_all(sel)
        except Exception:
            elems = []
        for el in elems:
            href = el.get_attribute("href")
            if not href:
                continue
            url = normalize_link(href, page.url)
            if url not in seen:
                return url
    return None


def collect_list_video_links(page: Page) -> List[str]:
    """Ambil semua link video di sebuah halaman list (pakai RECOMMENDATION_SELECTORS)."""
    # scroll untuk memicu lazy-load
    try:
        page.evaluate(
            """
() => {
  const total = document.body.scrollHeight;
  window.scrollTo({top: total, behavior: 'smooth'});
}
"""
        )
        page.wait_for_timeout(800)
    except Exception:
        pass
    links: List[str] = []
    for sel in RECOMMENDATION_SELECTORS:
        try:
            elems = page.query_selector_all(sel)
        except Exception:
            elems = []
        for el in elems:
            href = el.get_attribute("href")
            if not href:
                continue
            if href not in links:
                links.append(href)
    # fallback JS untuk jaga-jaga
    try:
        extra = page.evaluate(
            """
() => {
  const sels = %s;
  const hrefs = [];
  sels.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => {
      const h = el.getAttribute('href');
      if (h && !hrefs.includes(h)) hrefs.push(h);
    });
  });
  return hrefs;
}
"""
            % repr(RECOMMENDATION_SELECTORS)
        )
        for h in extra or []:
            if h not in links:
                links.append(h)
    except Exception:
        pass
    return links


NEXT_PAGE_SELECTORS = [
    "a[rel='next']",
    "link[rel='next']",
    "a.next",
    "a.pagination-next",
    ".pagination a.next",
    ".pager a.next",
    "a:has-text('Next')",
    "a:has-text('Berikutnya')",
    "a:has-text('Older')",
    "a[aria-label*='Next']",
    "a[aria-label*='Berikut']",
]


def _extract_page_number(url: str) -> int:
    """
    Ambil nomor halaman dari path (/page/2) atau query (?page=2).
    Jika tidak ada, default 1.
    """
    parsed = urlparse(url)
    # path: .../page/2
    parts = [p for p in parsed.path.split("/") if p]
    for i, part in enumerate(parts):
        if part == "page" and i + 1 < len(parts):
            try:
                return int(parts[i + 1])
            except Exception:
                continue
    # query: page=2 atau p=2
    qs = parsed.query
    for key in ["page", "p"]:
        for segment in qs.split("&"):
            if "=" in segment:
                k, v = segment.split("=", 1)
                if k == key:
                    try:
                        return int(v)
                    except Exception:
                        continue
    return 1


def find_next_list_page(page: Page, current_url: str) -> Optional[str]:
    """Cari link halaman berikutnya pada halaman list."""
    current_page_num = _extract_page_number(current_url)
    candidates: List[str] = []
    # kandidat dari selector "next"
    for sel in NEXT_PAGE_SELECTORS:
        try:
            for el in page.query_selector_all(sel):
                href = el.get_attribute("href")
                if href:
                    candidates.append(normalize_link(href, current_url))
        except Exception:
            continue
    # fallback: semua anchor, cari page num > current
    try:
        hrefs = page.evaluate(
            """
() => Array.from(document.querySelectorAll('a'))
  .map(a => a.getAttribute('href'))
  .filter(Boolean);
"""
        )
        if isinstance(hrefs, list):
            for h in hrefs:
                try:
                    candidates.append(normalize_link(h, current_url))
                except Exception:
                    continue
    except Exception:
        pass

    best_url = None
    best_page = None
    for cand in candidates:
        try:
            num = _extract_page_number(cand)
        except Exception:
            continue
        if num <= current_page_num:
            continue
        if best_page is None or num < best_page:
            best_page = num
            best_url = cand
    if best_url:
        return best_url

    # fallback: konstruksi URL page berikutnya
    next_num = current_page_num + 1
    parsed = urlparse(current_url)
    qs_items = []
    if parsed.query:
        qs_items = [p.split("=", 1) if "=" in p else [p, ""] for p in parsed.query.split("&") if p]
    replaced = False
    for item in qs_items:
        if item[0] in ("page", "p"):
            item[1] = str(next_num)
            replaced = True
    if not replaced:
        qs_items.append(["page", str(next_num)])
    new_query = "&".join(f"{k}={v}" if v else k for k, v in qs_items)
    if "/page/" in parsed.path:
        parts = [p for p in parsed.path.split("/") if p]
        new_parts = []
        skip_next = False
        for idx, part in enumerate(parts):
            if skip_next:
                skip_next = False
                continue
            if part == "page":
                new_parts.append("page")
                new_parts.append(str(next_num))
                skip_next = True
            else:
                new_parts.append(part)
        if not skip_next and "page" not in new_parts:
            new_parts.extend(["page", str(next_num)])
        new_path = "/" + "/".join(new_parts)
    else:
        new_path = parsed.path
    bumped = parsed._replace(path=new_path, query=new_query)
    return bumped.geturl()

    # fallback terakhir: teks "next" dll
    try:
        anchors = page.query_selector_all("a")
    except Exception:
        anchors = []
    for a in anchors:
        try:
            txt = (a.inner_text() or "").strip().lower()
        except Exception:
            txt = ""
        if not txt:
            continue
        if "next" in txt or "berikut" in txt or txt in {">", ">>"}:
            href = a.get_attribute("href")
            if href:
                return normalize_link(href, current_url)
    return None


class SniffRunner:
    """
    Mode sniff: buka halaman dengan Chromium lokal, dengarkan response video dan simpan ke folder hasil.
    Tidak memakai DevTools Aloha.
    """

    def __init__(
        self,
        start_url: str = DEFAULT_START_URL,
        max_videos: Optional[int] = None,
        headless: bool = False,
        remote_ws_url: Optional[str] = None,
        stop_event: Optional[Event] = None,
    ):
        self.start_url = start_url
        self.max_videos = max_videos
        self.headless = headless
        self.remote_ws_url = remote_ws_url
        self.stop_event = stop_event
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        self.downloaded = 0
        self.tried_urls: Set[str] = set()
        self.ts_segments_map: Dict[str, List[Path]] = {}
        self.completed_titles: Set[str] = set()
        self.last_title: str = "video"
        self.m3u8_candidates: Set[str] = set()
        self.ts_candidates: Set[str] = set()

    def _limit_reached(self) -> bool:
        return self.max_videos is not None and self.downloaded >= self.max_videos

    def run(self) -> None:
        with sync_playwright() as p:
            browser, context = self._launch(p)
            page = context.new_page()
            try:
                page.set_default_navigation_timeout(120_000)
                page.set_default_timeout(120_000)
            except Exception:
                pass
            page.on("response", lambda resp: self._handle_response(resp, page))
            list_url = self.start_url
            seen_list: Set[str] = set()
            seen_videos: Set[str] = set()
            while list_url and not self._limit_reached():
                if self.stop_event and self.stop_event.is_set():
                    print("[sniff] diminta berhenti, keluar loop list")
                    break
                if list_url in seen_list:
                    print("[sniff] halaman list sudah dikunjungi, berhenti untuk hindari loop")
                    break
                seen_list.add(list_url)
                print(f"[sniff] buka halaman list: {list_url}")
                try:
                    page.goto(list_url, wait_until="domcontentloaded")
                except PlaywrightTimeoutError:
                    print("[sniff] timeout membuka halaman list, lanjutkan proses dengan halaman partial")
                except Exception as err:
                    print(f"[sniff] gagal buka halaman list: {err}")
                    break
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=3000)
                except Exception:
                    pass
                handle_age_gate(page)
                page.wait_for_timeout(800)
                raw_links = collect_list_video_links(page)
                video_links = [normalize_link(h, page.url) for h in raw_links]
                if not video_links:
                    print("[sniff] tidak menemukan link video di halaman list, coba treat sebagai video tunggal")
                    self._process_video_page(page)
                else:
                    for video_url in video_links:
                        if self._limit_reached():
                            break
                        if self.stop_event and self.stop_event.is_set():
                            print("[sniff] diminta berhenti, keluar loop video")
                            break
                        if video_url in seen_videos:
                            continue
                        seen_videos.add(video_url)
                        print(f"[sniff] buka video: {video_url}")
                        try:
                            page.goto(video_url, wait_until="domcontentloaded")
                        except PlaywrightTimeoutError:
                            print("[sniff] timeout membuka video, lanjutkan pakai halaman partial")
                        except Exception as err:
                            print(f"[sniff] gagal buka video: {err}")
                            continue
                        self._process_video_page(page)
                        if self._limit_reached() or (self.stop_event and self.stop_event.is_set()):
                            break
                        # kembali ke halaman list untuk lanjutkan video berikutnya
                        try:
                            page.goto(list_url, wait_until="domcontentloaded")
                        except Exception:
                            try:
                                page.goto(list_url)
                            except Exception:
                                pass
                        page.wait_for_timeout(600)
                if self._limit_reached() or (self.stop_event and self.stop_event.is_set()):
                    break
                if page.url != list_url:
                    try:
                        page.goto(list_url, wait_until="domcontentloaded")
                    except Exception:
                        pass
                next_url = find_next_list_page(page, list_url)
                if not next_url:
                    print("[sniff] tidak ada halaman next, selesai")
                    break
                list_url = next_url
            browser.close()
            self._merge_ts_segments()

    def _process_video_page(self, page: Page) -> None:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:
            pass
        try:
            page.wait_for_selector("video", timeout=15_000)
        except Exception:
            pass
        try:
            title = sanitize_filename(page.title())
        except Exception:
            title = "video"
        # Skip jika durasi >20 menit
        dur = get_page_video_duration_seconds(page)
        if dur and dur > 20 * 60:
            print(f"[sniff] skip video durasi >20 menit ({dur:.1f}s): {title}")
            self.downloaded += 1
            self.completed_titles.add(title)
            self._cleanup_segments_for_title(title)
            return
        handle_age_gate(page)
        ensure_video_playing(page)
        wait_until_playing(page, attempts=6, timeout_ms=5000)
        # Pornhub mediaDefinitions
        if "pornhub.com" in (urlparse(page.url).netloc or ""):
            sources = extract_pornhub_sources(page)
            if sources:
                mp4s = [s for s in sources if s["url"] and "m3u8" not in s["url"]]
                if mp4s:
                    best = mp4s[0]
                    for s in mp4s:
                        try:
                            q_best = int(best.get("quality") or 0)
                            q_new = int(s.get("quality") or 0)
                            if q_new > q_best:
                                best = s
                        except Exception:
                            continue
                    try:
                        title = sanitize_filename(page.title())
                    except Exception:
                        title = "video"
                    if direct_download_url(page, best["url"], title):
                        self.downloaded += 1
                        self.completed_titles.add(title)
                        self._cleanup_segments_for_title(title)
                        return
        # perf entries m3u8
        perf_urls = collect_perf_media_urls(page)
        for media_url in perf_urls:
            if media_url in self.tried_urls:
                continue
            self.tried_urls.add(media_url)
            if media_url.lower().endswith(".m3u8"):
                if is_audio_only_m3u8(media_url):
                    continue
                try:
                    title = sanitize_filename(page.title())
                except Exception:
                    title = "video"
                headers = build_headers(page)
                if download_m3u8(media_url, title, headers=headers):
                    self.downloaded += 1
                    self.completed_titles.add(title)
                    self._cleanup_segments_for_title(title)
                    if self._limit_reached():
                        return
        if self._limit_reached():
            return
        # currentSrc durasi panjang
        long_src = wait_for_long_video_src(page, min_duration=60.0, retries=15, delay_ms=500)
        if long_src:
            try:
                title = sanitize_filename(page.title())
            except Exception:
                title = "video"
            self.last_title = title
            if direct_download_url(page, long_src, title):
                self.downloaded += 1
                self.completed_titles.add(title)
                self._cleanup_segments_for_title(title)
                if self._limit_reached():
                    return
        # fallback anchor
        if (not self._limit_reached()) and download_via_video_anchor(page):
            try:
                title = sanitize_filename(page.title())
            except Exception:
                title = "video"
            self.downloaded += 1
            self.completed_titles.add(title)
            self._cleanup_segments_for_title(title)
            if self._limit_reached():
                return
        # coba tunggu respon m3u8/mp4 selama sedikit waktu untuk listener response
        for _ in range(10):
            if self.stop_event and self.stop_event.is_set():
                break
            if self._limit_reached():
                break
            page.wait_for_timeout(500)

    def _launch(self, p) -> tuple[Browser, BrowserContext]:
        if self.remote_ws_url:
            resolved = self.remote_ws_url.strip()
            if resolved.startswith("localhost"):
                resolved = resolved.replace("localhost", "127.0.0.1")
            if resolved.startswith("ws://") or resolved.startswith("wss://"):
                ws_url = resolved
            else:
                # assume http(s) host:port
                ws_url = resolved if resolved.startswith("http") else f"http://{resolved}"
            print(f"[sniff] hubungkan ke DevTools: {ws_url}")
            browser = p.chromium.connect_over_cdp(ws_url)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
        else:
            browser = p.chromium.launch(headless=self.headless)
            context = browser.new_context(accept_downloads=True)
        return browser, context

    def _download_ts(self, page: Page, url: str, title: str) -> Optional[Path]:
        path = Path(urlparse(url).path)
        existing = self.ts_segments_map.get(title) or []
        name = path.name or f"seg_{len(existing)}.ts"
        target = DOWNLOAD_DIR / f"{title}_{name}"
        try:
            headers = build_headers(page)
            resp = requests.get(url, stream=True, timeout=30, headers=headers)
            resp.raise_for_status()
            with target.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
            return target
        except Exception as err:
            print(f"[sniff] gagal unduh ts {url}: {err}")
            return None

    def _cleanup_segments_for_title(self, title: str) -> None:
        segments = self.ts_segments_map.pop(title, [])
        for seg in segments:
            try:
                seg.unlink(missing_ok=True)
            except Exception:
                pass
        list_file = DOWNLOAD_DIR / f"{title}_segments.txt"
        try:
            list_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _merge_ts_segments(self) -> None:
        if not self.ts_segments_map:
            return
        if shutil.which("ffmpeg") is None:
            print("[sniff] ffmpeg tidak ditemukan, tidak bisa merge segmen ts.")
            return
        for title, segments in list(self.ts_segments_map.items()):
            if not segments:
                continue
            output = DOWNLOAD_DIR / f"{title}.mp4"
            list_file = None
            if len(segments) == 1:
                cmd = ["ffmpeg", "-y", "-i", str(segments[0]), "-c", "copy", str(output)]
            else:
                list_file = DOWNLOAD_DIR / f"{title}_segments.txt"
                with list_file.open("w", encoding="utf-8") as f:
                    for seg in segments:
                        f.write(f"file '{seg.as_posix()}'\n")
                cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(output)]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                if result.returncode == 0:
                    print(f"[sniff] merge ts -> {output}")
                    for seg in segments:
                        try:
                            seg.unlink(missing_ok=True)
                        except Exception:
                            pass
                    if list_file:
                        try:
                            list_file.unlink(missing_ok=True)
                        except Exception:
                            pass
                    self.ts_segments_map.pop(title, None)
                    self.completed_titles.add(title)
                else:
                    print(f"[sniff] ffmpeg merge gagal: {result.stderr[:400]}")
            except Exception as err:
                print(f"[sniff] ffmpeg merge error: {err}")

    def _handle_response(self, response, page: Page) -> None:
        if self.stop_event and self.stop_event.is_set():
            return
        if self._limit_reached():
            return
        url = response.url
        if url.startswith("blob:"):
            return
        ct = response.headers.get("content-type", "").lower()
        is_m3u8 = "m3u8" in url.lower() or "m3u8" in ct
        path_lower = urlparse(url).path.lower()
        if path_lower.endswith(".webmanifest") or "manifest" in ct:
            return
        is_ts = path_lower.endswith(".ts")
        if not (is_m3u8 or is_ts or any(ext in path_lower for ext in VIDEO_EXTS) or "video" in ct or "octet-stream" in ct):
            return
        if url in self.tried_urls:
            return
        if is_ts and ("phncdn.com" in url or "phncdn.net" in url):
            return
        if is_m3u8 and is_audio_only_m3u8(url):
            return
        # skip preview kecil untuk mp4; m3u8/ts sering memang kecil jadi jangan disaring
        try:
            cl = int(response.headers.get("content-length", "0"))
            if cl and cl < 5_000_000 and not (is_m3u8 or is_ts):
                return
        except Exception:
            pass
        self.tried_urls.add(url)
        title = self.last_title or "video"
        try:
            title = sanitize_filename(page.title())
            self.last_title = title
        except Exception:
            pass
        if title in self.completed_titles:
            return
        try:
            headers = build_headers(page)
            if is_m3u8:
                if download_m3u8(url, title, headers=headers):
                    self.downloaded += 1
                    self.completed_titles.add(title)
                    self._cleanup_segments_for_title(title)
                    print(f"[sniff] download via m3u8 -> {url}")
                    return
            elif is_ts:
                seg_path = self._download_ts(page, url, title)
                if seg_path:
                    self.ts_segments_map.setdefault(title, []).append(seg_path)
                    print(f"[sniff] simpan segmen ts -> {seg_path.name}")
            else:
                if direct_download_url(page, url, title):
                    self.downloaded += 1
                    self.completed_titles.add(title)
                    self._cleanup_segments_for_title(title)
                    print(f"[sniff] download via response url -> {url}")
                    return
        except Exception as err:
            print(f"[sniff] gagal direct download dari response: {err}")
