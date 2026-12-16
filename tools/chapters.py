#!/usr/bin/env python3
"""Topic chapters for Wiki Insights videos.

Writes data/chapters/<video_id>.json and keeps data/chapters/index.json in sync.
See CHAPTERS.md for how the daily harvest calls this.

  python3 tools/chapters.py fetch <id> [<id> ...]   # YouTube chapters, else save transcript + prompt
  python3 tools/chapters.py apply <id> <result.json> # validate + write generated chapters
  python3 tools/chapters.py missing                  # catalog videos without chapters
  python3 tools/chapters.py reindex                  # rebuild index.json from the files

fetch never downloads media: it reads metadata with yt-dlp -J and captions with
youtube-transcript-api (fallback: yt-dlp auto-subs json3).
"""
import json, os, re, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CH_DIR = os.path.join(DATA, "chapters")
WORK = os.environ.get("CHAPTERS_WORK", os.path.join(ROOT, ".chapters-work"))
MIN_YT_CHAPTERS = 3
MIN_TITLE_WORDS, MAX_TITLE_WORDS = 2, 7
BLOCK_SEC = 30  # transcript lines in the prompt are merged into ~30 s blocks


def target_count(duration):
    """Typical number of generated chapters for a video of this length (seconds)."""
    m = (duration or 0) / 60
    if m < 6: return (3, 5)
    if m < 15: return (4, 7)
    if m < 40: return (6, 10)
    if m < 90: return (8, 12)
    return (10, 16)


def write_chapters(video_id, chapters, source, extra=None):
    os.makedirs(CH_DIR, exist_ok=True)
    doc = {"video_id": video_id, "chapters_source": source,
           "chapters": [{"start_seconds": int(c["start_seconds"]), "title": c["title"].strip()} for c in chapters]}
    if extra: doc.update(extra)
    with open(os.path.join(CH_DIR, f"{video_id}.json"), "w") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1); f.write("\n")
    reindex()


def reindex():
    idx = {}
    if os.path.isdir(CH_DIR):
        for name in sorted(os.listdir(CH_DIR)):
            if name.endswith(".json") and name != "index.json":
                try:
                    d = json.load(open(os.path.join(CH_DIR, name)))
                    if d.get("chapters"): idx[d["video_id"]] = d.get("chapters_source", "generated")
                except Exception:
                    pass
    with open(os.path.join(CH_DIR, "index.json"), "w") as f:
        json.dump(idx, f, ensure_ascii=False, sort_keys=True, separators=(",", ":")); f.write("\n")
    return idx


def ytdlp_meta(video_id):
    url = (f"https://www.bilibili.com/video/{video_id}/" if video_id.startswith("BV")
           else f"https://www.youtube.com/watch?v={video_id}")
    out = subprocess.run(["yt-dlp", "--no-update", "--no-warnings", "--skip-download", "-J", url],
                         capture_output=True, text=True, timeout=180)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "yt-dlp failed")
    return json.loads(out.stdout)


def good_youtube_chapters(meta):
    ch = meta.get("chapters") or []
    if len(ch) < MIN_YT_CHAPTERS: return None
    rows, seen = [], set()
    for c in ch:
        t = int(round(c.get("start_time") or 0)); title = (c.get("title") or "").strip()
        title = re.sub(r"^\W*\d{1,2}:\d{2}(:\d{2})?\W*", "", title).strip() or title
        if not title or t in seen: continue
        seen.add(t); rows.append({"start_seconds": t, "title": title})
    rows.sort(key=lambda r: r["start_seconds"])
    if len(rows) < MIN_YT_CHAPTERS: return None
    rows[0]["start_seconds"] = 0
    return rows


def fetch_transcript(video_id, meta=None):
    """[[start_seconds, text], ...] from real caption timestamps, or None."""
    try:
        import youtube_transcript_api as yta
        api = yta.YouTubeTranscriptApi(); tl = api.list(video_id)
        ml = ((meta or {}).get("language") or "").split("-")[0]
        L = list(tl)
        # manual English (English videos) > YouTube ASR (original audio language) > manual original language
        tr = (next((t for t in L if not t.is_generated and t.language_code.startswith("en") and ml in ("", "en")), None)
              or next((t for t in L if t.is_generated and t.language_code.split("-")[0] == (ml or "en")), None)
              or next((t for t in L if t.is_generated), None)
              or next((t for t in L if ml and t.language_code.split("-")[0] == ml), None)
              or (L[0] if L else None))
        if tr is not None:
            f = tr.fetch()
            return [[round(s.start, 2), s.text] for s in f.snippets]
    except Exception as e:
        print(f"  transcript api: {type(e).__name__}", file=sys.stderr)
    # fallback: yt-dlp json3 auto-subs (subtitles only, no media)
    os.makedirs(WORK, exist_ok=True)
    lang = ((meta or {}).get("language") or "en").split("-")[0]
    subprocess.run(["yt-dlp", "--no-update", "--no-warnings", "--skip-download", "--write-subs",
                    "--write-auto-subs", "--sub-langs", f"{lang},{lang}-orig,en", "--sub-format", "json3",
                    "-o", os.path.join(WORK, "%(id)s.%(ext)s"), f"https://www.youtube.com/watch?v={video_id}"],
                   capture_output=True, text=True, timeout=180)
    for name in sorted(os.listdir(WORK)):
        if name.startswith(video_id + ".") and name.endswith(".json3"):
            d = json.load(open(os.path.join(WORK, name)))
            cues = []
            for ev in d.get("events", []):
                txt = "".join(s.get("utf8", "") for s in ev.get("segs", []) or []).strip()
                if txt: cues.append([round(ev.get("tStartMs", 0) / 1000, 2), txt])
            if cues: return cues
    return None


def blocks(cues, size=BLOCK_SEC):
    out, cur, start = [], [], None
    for t, txt in cues:
        if start is None: start = t
        if t - start >= size and cur:
            out.append((int(start), " ".join(cur))); cur, start = [], t
        cur.append(re.sub(r"\s+", " ", txt))
    if cur: out.append((int(start), " ".join(cur)))
    return out


PROMPT = """Split this YouTube video into topic chapters.
Video: {title} ({video_id}), {minutes} min.
Rules:
- {lo}-{hi} chapters, split where the TOPIC changes (not fixed minutes).
- The first chapter starts at 0. Every other start_seconds MUST be one of the [seconds] marks below.
- Each title is {mn}-{mx} words naming what that part is about (no "Intro"/"Part 2" filler unless it is an intro).
- Answer with JSON only: {{"chapters": [{{"start_seconds": 0, "title": "..."}}, ...]}}

Transcript ([seconds] text):
{body}
"""


def make_prompt(video_id, title, duration, cues):
    lo, hi = target_count(duration)
    body = "\n".join(f"[{s}] {t}" for s, t in blocks(cues))
    return PROMPT.format(title=title, video_id=video_id, minutes=round((duration or 0) / 60),
                         lo=lo, hi=hi, mn=MIN_TITLE_WORDS, mx=MAX_TITLE_WORDS, body=body)


def validate(chapters, marks, duration=None):
    errs, rows = [], []
    for c in chapters:
        t = int(c["start_seconds"]); title = c["title"].strip()
        n = len(title.split()) if re.search(r"[A-Za-z]", title) else max(1, len(title) // 3)
        if not (MIN_TITLE_WORDS <= n <= MAX_TITLE_WORDS): errs.append(f"title length {n}: {title}")
        if t != 0 and marks and t not in marks: errs.append(f"{t}s is not a transcript timestamp")
        if duration and t >= duration: errs.append(f"{t}s is past the end")
        rows.append({"start_seconds": t, "title": title})
    rows.sort(key=lambda r: r["start_seconds"])
    if not rows or rows[0]["start_seconds"] != 0: errs.append("first chapter must start at 0")
    return rows, errs


def cmd_fetch(ids):
    os.makedirs(WORK, exist_ok=True)
    report = {"youtube": [], "prompt": [], "skipped": []}
    for vid in ids:
        try:
            meta = ytdlp_meta(vid)
        except Exception as e:
            report["skipped"].append([vid, f"metadata: {e}"]); continue
        yt = good_youtube_chapters(meta)
        if yt:
            write_chapters(vid, yt, "youtube"); report["youtube"].append(vid)
            print(f"{vid}: youtube chapters ({len(yt)})"); continue
        cues = fetch_transcript(vid, meta)
        if not cues:
            report["skipped"].append([vid, "no transcript"]); print(f"{vid}: SKIP no transcript"); continue
        json.dump({"duration": meta.get("duration"), "title": meta.get("title"), "cues": cues},
                  open(os.path.join(WORK, f"{vid}.transcript.json"), "w"), ensure_ascii=False)
        p = os.path.join(WORK, f"{vid}.prompt.txt")
        open(p, "w").write(make_prompt(vid, meta.get("title", ""), meta.get("duration"), cues))
        report["prompt"].append(vid); print(f"{vid}: needs generated chapters -> {p}")
        time.sleep(1)
    print(json.dumps(report, ensure_ascii=False))


def cmd_apply(vid, result_path):
    res = json.load(open(result_path))
    chapters = res["chapters"] if isinstance(res, dict) else res
    tpath = os.path.join(WORK, f"{vid}.transcript.json")
    marks, duration = set(), None
    if os.path.exists(tpath):
        tj = json.load(open(tpath)); duration = tj.get("duration")
        marks = {s for s, _ in blocks(tj["cues"])} | {int(c[0]) for c in tj["cues"]}
    rows, errs = validate(chapters, marks, duration)
    if errs:
        print("\n".join(errs), file=sys.stderr); sys.exit(1)
    write_chapters(vid, rows, "generated"); print(f"{vid}: wrote {len(rows)} generated chapters")


def cmd_missing():
    cat = json.load(open(os.path.join(DATA, "catalog.json")))
    have = reindex()
    for v in cat.get("videos", []):
        if v.get("video_id") and v["video_id"] not in have: print(v["video_id"], v.get("platform", ""), v["slug"])


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(2)
    if a[0] == "fetch": cmd_fetch(a[1:])
    elif a[0] == "apply" and len(a) == 3: cmd_apply(a[1], a[2])
    elif a[0] == "missing": cmd_missing()
    elif a[0] == "reindex": print(len(reindex()), "videos with chapters")
    else: print(__doc__); sys.exit(2)
