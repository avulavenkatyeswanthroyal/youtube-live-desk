# YouTube Live Desk

A small app that runs on your own computer.

## Start it

1. Install Python 3.8 or newer from python.org.
2. Open a terminal in this folder and run `python app.py` (on Mac or Linux, `python3 app.py`).
3. Open http://localhost:8000

There is nothing else to install. If port 8000 is busy, set the `PORT` environment variable to another number.

## Turn on the Live channel tab

1. Go to https://console.cloud.google.com and create a project.
2. Open APIs & Services, then Library, find **YouTube Data API v3** and enable it.
3. Open APIs & Services, then Credentials, and create an **API key**. Restrict it to YouTube Data API v3.
4. Save the key, and nothing else, as `key.txt` in this folder. Then press Watch in the app.

Keep `key.txt` private. `.gitignore` already stops git from uploading it.

## What is live

| Tab | Updates |
| --- | --- |
| Hook and title | As you type |
| Live channel | Every 60 seconds: recent video views, newest comments |
| Transcript | When you load or edit the transcript |
| Retention | When you load a file; YouTube does not offer this live through an API key |

YouTube can itself be slow to update public view counts. "New" counts from when you pressed Watch.
"Per hour" is the average since the video was published.

## How it is built

`static/index.html` is the page. It calls `app.py`, which runs the scripts in `tools/` and asks YouTube
for channel data. Results are cached for a minute, so extra browser tabs use no extra quota.

The scripts in `tools/` are modified from https://github.com/Jakeschincariol/youtube-agent-skill
(MIT licence, see LICENSE).
