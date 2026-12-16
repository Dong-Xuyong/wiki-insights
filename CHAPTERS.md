# Topic chapters

Every video page in Study · Insights shows a **⏱️ Chapters** list: a timestamp plus a 2–7 word title naming the topic of that part. Tapping one seeks the embedded player (YouTube IFrame API or the Bilibili video), or opens the watch URL at that second when there is no player.

## Data

- `data/chapters/<video_id>.json`:

  ```json
  { "video_id": "hgLI491ajG0", "chapters_source": "youtube",
    "chapters": [ { "start_seconds": 0, "title": "Intro" }, { "start_seconds": 130, "title": "..." } ] }
  ```

  `chapters_source` is `youtube` (the video's own chapters, from description timestamps or YouTube's chapter data) or `generated` (split by topic from the timestamped transcript).
- `data/chapters/index.json`: `{ "<video_id>": "youtube" | "generated" }`. The app reads it first so it never requests a missing file. `tools/chapters.py` rewrites it on every write; run `python3 tools/chapters.py reindex` after hand edits.

Chapters live in their own folder, so rewriting `data/insights/<slug>.json` or `data/catalog.json` never drops them.

## Rules

- The first chapter starts at 0; every other start is a real transcript timestamp (never estimated).
- Titles are 2–7 words and name the topic. Split on topic changes, not fixed minutes: about 3–5 chapters under 6 min, 4–7 under 15 min, 6–10 under 40 min, 8–12 under 90 min, 10–16 above.
- YouTube chapters are used when the video has at least 3 with real titles. Generic ones ("Part 1", "Tool 2", "Step 3", bare numbers) are replaced by generated chapters.

## Daily ingest (what the harvest runs)

After the harvest writes the new insight packs, for each new video id:

```bash
python3 tools/chapters.py fetch <id> [<id> ...]
```

- Good YouTube chapters are written directly (`<id>: youtube chapters (N)`).
- Otherwise the timestamped transcript and a ready prompt are saved to `.chapters-work/<id>.prompt.txt` (git-ignored) and it prints `needs generated chapters`. The harvesting agent reads that prompt, answers with `{"chapters": [{"start_seconds": 0, "title": "..."}, ...]}`, saves it as a file, and runs:

```bash
python3 tools/chapters.py apply <id> result.json   # validates timestamps + title length, then writes
```

- `skipped` ids (private video, no captions, or YouTube rate limiting with HTTP 429 / IpBlocked) can be retried later; `python3 tools/chapters.py missing` lists every catalog video without chapters.
- Commit `data/chapters/` in the same commit as the insight packs. Only metadata and captions are read (yt-dlp `-J`, youtube-transcript-api, yt-dlp `--write-auto-subs` fallback); no media is downloaded.
