"""Central settings. Everything can be overridden with GitHub Actions *Variables* (not secrets)."""
import os


def env(name, default=""):
    """os.environ.get, but an EMPTY value (what GitHub passes for an unset variable) also falls back to the default."""
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


# ---------------------------------------------------------------- secrets (GitHub repo secrets)
GEMINI_API_KEY = env("GEMINI_API_KEY")
CF_ACCOUNT_ID = env("CF_ACCOUNT_ID")          # Cloudflare Workers AI -> FLUX.1 schnell images (free)
CF_API_TOKEN = env("CF_API_TOKEN")
YOUTUBE_CLIENT_ID = env("YOUTUBE_CLIENT_ID")
YOUTUBE_CLIENT_SECRET = env("YOUTUBE_CLIENT_SECRET")
YOUTUBE_REFRESH_TOKEN = env("YOUTUBE_REFRESH_TOKEN")

# ---------------------------------------------------------------- language
LANGUAGE = env("LANGUAGE", "hi").lower()            # "hi" = Hindi (default, biggest audience)  |  "mr" = Marathi
if LANGUAGE not in ("hi", "mr"):
    LANGUAGE = "hi"

# ---------------------------------------------------------------- files
EPISODES_FILE = "ramayana_episodes.json"
STATE_FILE = "episode_state.json"
LOG_FILE = "upload_log.json"
OUT_DIR = "out"
PORTRAIT = os.path.join("assets", "shree-ram.png")   # used for the closing card + emergency fallback
MUSIC_DIR = os.path.join("assets", "music")          # optional: drop one licensed .mp3 here to replace the built-in drone

# ---------------------------------------------------------------- Gemini
# Each model has its OWN daily quota, so more models = more free requests. Unknown/retired names are skipped instantly.
GEMINI_MODELS = [m.strip() for m in env(
    "GEMINI_MODELS",
    "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash,gemini-3.5-flash-lite,gemini-2.5-flash").split(",") if m.strip()]
# Last-resort writer if every Gemini model is out of quota / down (uses the same Cloudflare token as the images)
CF_TEXT_MODEL = env("CF_TEXT_MODEL", "@cf/google/gemma-3-12b-it")
# When Google answers 503 "high demand", wait and ask every model again (rounds x wait seconds) before giving up
OVERLOAD_ROUNDS = int(env("OVERLOAD_ROUNDS", "4"))
OVERLOAD_WAIT = int(env("OVERLOAD_WAIT", "90"))
DIRECTOR_PASS = env("DIRECTOR_PASS", "true").lower() == "true"   # 2nd Gemini call that polishes the script (set false to save quota)

# ---------------------------------------------------------------- video
WIDTH, HEIGHT, FPS = 1080, 1920, 30
NUM_SCENES = int(env("NUM_SCENES", "14"))             # 13 picture scenes + 1 closing card  (~85-95 s: the FULL story of the episode)
IMAGE_STEPS = int(env("IMAGE_STEPS", "4"))             # FLUX schnell is built for 4 steps; 8 would double the Cloudflare cost per picture
SCENE_PAD = 0.12                                       # tiny pause after each scene -> snappy cuts
MAX_EPISODES = int(env("MAX_EPISODES", "1000000000"))         # after this the series restarts from episode 1
FOREGROUND_H = 1210                                    # height of the picture inside the 9:16 frame
FOREGROUND_TOP = 235                                   # y position of the picture
CAPTION_FONT = env("CAPTION_FONT", "Noto Sans Devanagari")
MUSIC_VOLUME = float(env("MUSIC_VOLUME", "0.11"))

# ---------------------------------------------------------------- upload
PRIVACY = env("UPLOAD_PRIVACY", "public")
MADE_FOR_KIDS = env("MADE_FOR_KIDS", "false").lower() == "true"
CATEGORY_ID = "24"                                     # Entertainment
CHANNEL_HASHTAGS = "#रामायण #Ramayana #JaiShreeRam #श्रीराम #मराठी #Shorts"

# ---- sound (kept natural: the synthesized effects and the pitch shifting both sounded "cartoon")
SFX_ENABLED = env("SFX_ENABLED", "false").lower() == "true"                   # whoosh / sparkle / crash / drum / bell effects
VOICE_PITCH_SHIFT = env("VOICE_PITCH_SHIFT", "false").lower() == "true"       # tiny per-character pitch shift in FFmpeg

FIRST_COMMENT = env("FIRST_COMMENT", "true").lower() == "true"   # channel posts the episode question as the first comment
DRY_RUN = env("DRY_RUN", "false").lower() == "true"    # build the video, do NOT upload, do NOT advance the episode
EPISODE_OVERRIDE = env("EPISODE_OVERRIDE")             # build one specific episode (never changes the saved state)
