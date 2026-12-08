#!/usr/bin/env python3
"""YouTube Live Desk. Run:  python app.py   then open http://localhost:8000
Python 3.8+ only, nothing to install. The Live tab needs a YouTube Data API key in
key.txt (next to this file) or in the YOUTUBE_API_KEY environment variable."""
import json, os, re, statistics, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE / "tools"
sys.path.insert(0, str(TOOLS))
import hookscore, retention, title as titles  # noqa: E402

PORT = int(os.environ.get("PORT", "8000"))
API = os.environ.get("YT_API_BASE", "https://www.googleapis.com/youtube/v3")  # overridden by tests
REFRESH = 60          # seconds between real calls to YouTube, shared by every open tab
MAX_BODY = 5_000_000


class UserError(Exception):
    """A problem the person can fix; the message is shown as is."""


# ---------- instant tools ----------
def api_hook(d):
    parts, verdict, formula, _ = hookscore.score(d.get("text", ""))
    low = min(parts, key=parts.get)
    return {"parts": parts, "verdict": verdict, "band": hookscore.band(verdict),
            "formula": formula, "weakest": low, "fix": hookscore.FIX[low]}


def api_title(d):
    return titles.check(d.get("title", ""), d.get("thumb") or None)


def run_tool(name, *args):
    r = subprocess.run([sys.executable, str(TOOLS / name), *map(str, args), "--json"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60,
                       env={**os.environ, "PYTHONUTF8": "1"})
    try:
        return json.loads(r.stdout)
    except ValueError:
        msg = r.stdout.strip().splitlines()
        raise UserError(msg[0] if len(msg) == 1 else "That file could not be read. Check its format.")


def temp(folder, name, text):
    p = Path(folder) / name
    p.write_text(text, encoding="utf-8")
    return p


def api_transcript(d):
    text = d.get("text", "")
    if not text.strip():
        raise UserError("Add a transcript first.")
    ext = ".json" if text.lstrip()[:1] in "{[" else ".srt"
    with tempfile.TemporaryDirectory() as t:
        p = temp(t, "transcript" + ext, text)
        out = {"edit": run_tool("deadair.py", p)}
        try:
            out["chapters"] = run_tool("chapters.py", p)
        except UserError as e:
            out["chapters_error"] = str(e)
    return out


def api_retention(d):
    with tempfile.TemporaryDirectory() as t:
        p = temp(t, "retention.csv", d.get("csv", ""))
        args = [p]
        if d.get("duration"):
            args += ["--duration", float(d["duration"])]
        if d.get("transcript", "").strip():
            args += ["--transcript", temp(t, "t.srt", d["transcript"])]
        out = run_tool("retention.py", *args)
        rows = retention.load_csv(str(p))
    sx = 100 if max(r[0] for r in rows) <= 1.5 else 1
    sy = 100 if max(r[1] for r in rows) <= 3 else 1
    out["curve"] = [[x * sx, y * sy] for x, y in rows]
    return out


# ---------- live channel ----------
def api_key():
    k = os.environ.get("YOUTUBE_API_KEY", "").strip()
    f = HERE / "key.txt"
    if not k and f.exists():
        k = f.read_text(encoding="utf-8-sig").strip()
    return k


def yt(resource, **params):
    req = urllib.request.Request(f"{API}/{resource}?{urllib.parse.urlencode(params)}",
                                 headers={"X-Goog-Api-Key": api_key()})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e)["error"]
            reason = (err.get("errors") or [{}])[0].get("reason", "")
            message = err.get("message", "")
        except Exception:
            reason, message = "", ""
        if reason == "commentsDisabled":
            return {"items": []}
        if reason in ("quotaExceeded", "dailyLimitExceeded"):
            raise UserError("Today's free YouTube quota is used up. It resets at midnight Pacific time.")
        raise UserError("YouTube refused the request: " + (re.sub(r"<[^>]+>", "", message) or f"error {e.code}"))
    except (urllib.error.URLError, TimeoutError):
        raise UserError("Could not reach YouTube. Check your internet connection.")


def channel_query(raw):
    raw = raw.strip()
    m = re.search(r"(UC[\w-]{22})", raw)
    if m:
        return {"id": m.group(1)}
    m = re.search(r"@([^/?\s]+)", raw)
    handle = urllib.parse.unquote(m.group(1)) if m else raw
    if not handle or "/" in handle or " " in handle:
        raise UserError("Enter a channel handle such as @name, or a youtube.com/@name link.")
    return {"forHandle": "@" + handle}


CACHE, LOCK = {}, threading.Lock()


def fetch_live(raw):
    q = channel_query(raw)
    found = yt("channels", part="snippet,statistics,contentDetails", **q).get("items")
    if not found:
        raise UserError("No channel found with that handle.")
    ch = found[0]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    ids = []
    if int(ch["statistics"].get("videoCount", 0)):
        items = yt("playlistItems", part="contentDetails", playlistId=uploads, maxResults=25).get("items", [])
        ids = [i["contentDetails"]["videoId"] for i in items]
    vids = yt("videos", part="snippet,statistics", id=",".join(ids)).get("items", []) if ids else []
    now, rows = datetime.now(timezone.utc), []
    for v in vids:
        s, st = v["snippet"], v.get("statistics", {})
        age = (now - datetime.fromisoformat(s["publishedAt"].replace("Z", "+00:00"))).total_seconds() / 3600
        views = int(st.get("viewCount", 0))
        rows.append({"id": v["id"], "title": s["title"], "published": s["publishedAt"], "views": views,
                     "likes": int(st["likeCount"]) if "likeCount" in st else None,
                     "comments": int(st["commentCount"]) if "commentCount" in st else None,
                     "per_hour": round(views / max(age, 1), 1)})
    med = statistics.median([r["views"] for r in rows]) if len(rows) >= 4 else 0
    for r in rows:
        r["multiple"] = round(r["views"] / med, 2) if med else None
    comments = []
    try:
        for c in yt("commentThreads", part="snippet", allThreadsRelatedToChannelId=ch["id"], order="time",
                    maxResults=15, textFormat="plainText").get("items", []):
            s = c["snippet"]["topLevelComment"]["snippet"]
            comments.append({"id": c["id"], "video": c["snippet"].get("videoId"), "published": s["publishedAt"],
                             "author": s.get("authorDisplayName", ""), "text": s.get("textDisplay", "")})
    except UserError:
        pass  # the numbers are still worth showing without comments
    st = ch["statistics"]
    return {"channel": ch["snippet"]["title"], "total_views": int(st.get("viewCount", 0)),
            "subs": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)),
            "median": med, "videos": rows, "comments": comments, "fetched": time.time(), "refresh": REFRESH}


def api_live(d):
    if not api_key():
        raise UserError("NO_KEY")
    key = d.get("channel", "").strip().lower()
    with LOCK:  # one fetch at a time, so several tabs cannot multiply quota use
        hit = CACHE.get(key)
        if not hit or time.time() - hit["fetched"] >= REFRESH - 1:
            CACHE[key] = hit = fetch_live(d.get("channel", ""))
        return hit


ROUTES = {"/api/hook": api_hook, "/api/title": api_title, "/api/transcript": api_transcript,
          "/api/retention": api_retention, "/api/live": api_live}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def local(self):  # refuse other websites that try to reach this server through the browser
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in ("localhost", "127.0.0.1")
        if not ok:
            self.reply(403, {"error": "Open this app at http://localhost"})
        return ok

    def do_GET(self):
        if not self.local():
            return
        if self.path.split("?")[0] == "/":
            return self.reply(200, (HERE / "static" / "index.html").read_bytes(), "text/html")
        self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.local():
            return
        fn = ROUTES.get(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        if not fn or n > MAX_BODY or "application/json" not in self.headers.get("Content-Type", ""):
            self.close_connection = True
            return self.reply(400, {"error": "That file is too large." if n > MAX_BODY else "Bad request"})
        try:
            self.reply(200, fn(json.loads(self.rfile.read(n))))
        except UserError as e:
            self.reply(422, {"error": str(e)})
        except Exception as e:
            print("error:", repr(e), file=sys.stderr)
            self.reply(500, {"error": "Something went wrong reading that. Details are in the terminal."})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"Open http://localhost:{PORT}   (Ctrl+C stops it)")
    print("YouTube key: " + ("found" if api_key() else "not set, so the Live channel tab is off"))
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
