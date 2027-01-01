"""Episode selection + Gemini script writing.

Output of generate_script() is a dict:
  title, description, tags, comment_question, attire, location, teaser,
  scenes: [{speaker, text, characters, image_prompt, motion, sfx}]   (last scene = closing card)
"""
import json
import os
import re
import time

import characters as cast
import config
import lang

MOTIONS = ["zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down", "shake", "punch"]
SFX = ["whoosh", "bell", "drum", "crash", "sparkle", "none"]

HOOKS = [
    "open with a startling QUESTION that makes people need the answer (a mystery about this moment)",
    "open with the MOST DRAMATIC moment of the episode first (in the middle of the crisis), then tell how it came to that",
    "open with a bold, surprising FACT or contrast that most people do not know about this moment",
    "open with an EMOTIONAL line spoken by a character at the peak of the crisis",
]
ENDINGS = [
    "ask viewers one simple question about the episode so they comment, then say the next episode is coming",
    "ask viewers to comment 'जय श्री राम' if they felt this moment in their heart, then tease the next episode",
    "give a one-line lesson (dharma) from the episode, then tease the next episode and ask viewers to follow",
]


# ============================================================ files / state
def load_episodes():
    if not os.path.exists(config.EPISODES_FILE):
        raise RuntimeError(f"{config.EPISODES_FILE} was not found.")
    with open(config.EPISODES_FILE, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("episodes", [])
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"{config.EPISODES_FILE} must contain a non-empty list.")
    return data


def _atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def save_episodes(episodes):
    _atomic_write(config.EPISODES_FILE, episodes)


def load_state():
    try:
        with open(config.STATE_FILE, encoding="utf-8") as f:
            return max(1, int(json.load(f).get("next_episode", 1)))
    except Exception:
        print("WARNING: episode_state.json missing/unreadable -> starting at episode 1")
        return 1


def save_state(next_episode):
    _atomic_write(config.STATE_FILE, {"next_episode": int(next_episode)})


def find_episode(episodes, number):
    for e in episodes:
        try:
            if int(e.get("episode")) == int(number):
                return e
        except (TypeError, ValueError):
            continue
    return None


# ============================================================ Gemini
def _client():
    if not config.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing.")
    from google import genai
    return genai.Client(api_key=config.GEMINI_API_KEY)


_DEAD = set()          # models that are out of quota / retired during THIS run: never asked again
_STATE = {"fallback": False}


class GeminiUnavailable(RuntimeError):
    """Every writer (all Gemini models + the Cloudflare fallback) failed. Retrying the whole script would only waste quota."""


_MODELS = {"list": None}
_SKIP = ("image", "tts", "audio", "live", "native", "embedding", "robotics", "computer", "vision", "aqa", "learnlm")


def _version_key(name):
    nums = re.findall(r"\d+(?:\.\d+)?", name)
    return float(nums[0]) if nums else 0.0


def _model_order(client):
    """Models to try, in order. Asks Google which text models exist RIGHT NOW, so a retired/renamed name can never
    break the run again: your configured models come first (only if they still exist), then any other newer or older
    Gemini flash text models that Google offers. If the list call fails, the configured list is used as-is."""
    if _MODELS["list"] is not None:
        return _MODELS["list"]
    configured = list(config.GEMINI_MODELS)
    order = configured
    try:
        found = []
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if not name.startswith("gemini-") or "flash" not in name or any(k in name for k in _SKIP):
                continue
            if actions and "generateContent" not in actions:
                continue
            found.append(name)
        if found:
            kept = [m for m in configured if m in found]
            extra = sorted((m for m in found if m not in kept), key=_version_key, reverse=True)
            order = kept + extra[:4]
            dropped = [m for m in configured if m not in found]
            if dropped:
                print("   Not offered by Google any more, skipped:", ", ".join(dropped))
            print("   Gemini models to try:", ", ".join(order))
    except Exception as e:  # noqa: BLE001
        print("   (could not list Gemini models, using the configured list):", str(e)[:120])
    _MODELS["list"] = order
    return order


def _retry_seconds(msg, default=30):
    m = re.search(r"retry in ([\d.]+)\s*s", msg, re.I) or re.search(r"retryDelay\W+(\d+)", msg)
    return min(float(m.group(1)) + 2, 60) if m else default


def _extract_json(text):
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        m = re.search(r"\{.*\}", text, re.S)           # model wrapped the JSON in chatter
        if not m:
            raise
        return json.loads(m.group(0))


def _ask_cloudflare(prompt, temperature):
    """Fallback writer: Cloudflare Workers AI text model (same token as the pictures)."""
    import requests
    if not (config.CF_ACCOUNT_ID and config.CF_API_TOKEN):
        raise RuntimeError("no Cloudflare credentials")
    print(f"   Fallback writer: Cloudflare {config.CF_TEXT_MODEL}")
    r = requests.post(
        f"https://api.cloudflare.com/client/v4/accounts/{config.CF_ACCOUNT_ID}/ai/run/{config.CF_TEXT_MODEL}",
        headers={"Authorization": f"Bearer {config.CF_API_TOKEN}"},
        json={"messages": [{"role": "system", "content": "You are a careful writer. Reply with ONE valid JSON object only, no other text."},
                           {"role": "user", "content": prompt}],
              "max_tokens": 4096, "temperature": min(temperature, 0.8)}, timeout=240)
    if r.status_code != 200:
        raise RuntimeError(f"Cloudflare text HTTP {r.status_code}: {r.text[:200]}")
    res = r.json().get("result") or {}
    text = res.get("response")
    if not text and res.get("choices"):
        text = res["choices"][0].get("message", {}).get("content")
    if not text:
        raise RuntimeError(f"Cloudflare text: empty result {str(res)[:150]}")
    return _extract_json(text)


def _gemini_round(prompt, temperature=0.9):
    """One pass over all Gemini models. Returns the parsed JSON, or None if every model failed.
       Gemini with sensible quota handling:
       - daily quota used up (429 PerDay)      -> skip that model at once (no pointless retries)
       - per-minute limit (429)                -> wait the time Google asks, retry once
       - 503/500 overload                      -> short back-off, up to 3 tries
       - 404 / retired model                   -> next model
       (the caller adds extra rounds for overload, then the Cloudflare text model)."""
    from google.genai import types
    client = _client()
    last = None
    _STATE["overloaded"] = False
    for model in _model_order(client):
        if model in _DEAD:
            continue
        tries = 0
        while tries < 3:
            tries += 1
            try:
                print(f"   Gemini {model} (try {tries}/3)")
                resp = client.models.generate_content(
                    model=model, contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json", temperature=temperature))
                text = (getattr(resp, "text", None) or "").strip()
                if not text:
                    raise ValueError("empty response")
                return _extract_json(text)
            except Exception as e:  # noqa: BLE001
                last, msg = e, str(e)
                print(f"   -> {type(e).__name__}: {msg[:260]}")
                low = msg.lower()
                if "429" in msg or "resource_exhausted" in low:
                    if "perday" in low.replace(" ", "").replace("_", "") or "per day" in low or "daily" in low:
                        print("   -> daily quota of this model is used up, trying the next model")
                        _DEAD.add(model)
                        break
                    if tries >= 2:
                        break
                    wait = _retry_seconds(msg)
                    print(f"   -> per-minute limit, waiting {wait:.0f}s")
                    time.sleep(wait)
                elif any(k in msg for k in ("503", "500", "502", "504", "UNAVAILABLE", "INTERNAL", "DEADLINE")) or "timed out" in low:
                    _STATE["overloaded"] = True          # Google-side spike: worth another round later
                    time.sleep(5 * 2 ** (tries - 1))
                elif isinstance(e, (ValueError, json.JSONDecodeError)):
                    time.sleep(2)                        # bad/empty JSON: one more go, same model
                else:
                    _DEAD.add(model)
                    break                                # 404 retired model, 400, 403 ... -> next model
    _STATE["last"] = last
    return None


def _ask_json(prompt, temperature=0.9, rounds=None):
    """Gemini rounds (with a long pause between rounds while Google is overloaded) -> Cloudflare text model -> GeminiUnavailable."""
    rounds = int(rounds or getattr(config, "OVERLOAD_ROUNDS", 4))      # getattr: works even with an older config.py
    wait = int(getattr(config, "OVERLOAD_WAIT", 90))
    for rnd in range(1, rounds + 1):
        out = _gemini_round(prompt, temperature)
        if out is not None:
            return out
        if not _STATE.get("overloaded") or rnd == rounds:
            break                                        # quota/retired models: waiting will not help
        print(f"   Gemini is overloaded (round {rnd}/{rounds}) -> waiting {wait}s, then asking again")
        time.sleep(wait)
    last = _STATE.get("last")
    print("   All Gemini models unavailable -> trying the Cloudflare text model")
    try:
        out = _ask_cloudflare(prompt, temperature)
        _STATE["fallback"] = True
        return out
    except Exception as e:  # noqa: BLE001
        raise GeminiUnavailable(
            "No writer is available right now. Gemini: quota used up or overloaded (daily quota resets at about 12:30 PM IST); "
            f"Cloudflare fallback: {str(e)[:160]}. Last Gemini error: {str(last)[:200]}") from e


# ============================================================ prompts
def _script_prompt(ep, prev_title, next_title, notes="", prev_story="", next_story=""):
    n = config.NUM_SCENES
    secs = int(round(n * 6.4))                 # spoken Hindi/Marathi runs ~2.4 words/second
    sc_lo, sc_hi = 12, 22                      # words per normal scene
    tot_lo, tot_hi = n * 13, n * 18            # words in the whole script
    direct = max(5, n // 3)                    # scenes spoken by the characters themselves
    hook = HOOKS[int(ep["episode"]) % len(HOOKS)]
    ending = ENDINGS[int(ep["episode"]) % len(ENDINGS)]
    keys = ", ".join(cast.CAST_KEYS)
    teaser = f'Next episode: "{next_title}".' if next_title else "This is the latest episode; just say the story continues soon."
    pk = lang.pack()
    L_NAME, L_UPPER, L_AUDIENCE, L_NAMES, L_TODAY = pk["name"], pk["upper"], pk["audience"], pk["names"], pk["today"]
    first_episode = not prev_title
    prev_s = (prev_story or prev_title or "").rstrip(". ")
    next_s = (next_story or next_title or "").rstrip(". ")
    if next_title:
        next_line = f'Next episode "{next_title}" - what happens: {next_s}. Tease it in ONE line in the closing scene WITHOUT revealing its outcome.'
    else:
        next_line = "This is the latest episode; just say the story continues soon."
    if first_episode:
        continuity = "CONTINUITY: this is the FIRST episode of the series.\n" + next_line
        recap_rule = ""
    else:
        continuity = (
            "CONTINUITY (viewers watch this series daily and in order, so this episode must feel like the NEXT CHAPTER of ONE story, not a separate video):\n"
            f'- The previous episode "{prev_title}" covered: {prev_s}.\n'
            "- That video ended by promising THIS episode, so pay that promise off immediately.\n"
            "- Keep names, places, relationships and who-knows-what consistent with the previous episode.\n"
            "- " + next_line)
        recap_rule = ('- Scene 2 = RECAP: ONE short sentence, 7-12 words, starting with "@RECAP@", saying how the previous episode ended, so a new viewer is not lost. '
                      "Then continue the story straight from there. The recap is spoken by the narrator and its picture shows the key moment of the previous episode.\n")
    recap_rule = recap_rule.replace("@RECAP@", pk["recap"])
    story_from = 3 if recap_rule else 2
    flow = "" if first_episode else " that flows naturally out of the previous episode"
    return f"""You are the head writer of a hugely popular {L_UPPER} YouTube Shorts channel that retells the Valmiki Ramayana as a gripping, emotional, cinematic daily series. Viewers swipe away in 2 seconds unless the first line grabs them, so every second must earn attention.

EPISODE {ep['episode']}: {ep['title']}
FACTS (source of truth, do not contradict): {ep['story']}
{continuity}

Write ONE script of EXACTLY {n} scenes (about {secs} seconds when spoken). The viewer must get the COMPLETE story of this episode: it has to feel like a full, satisfying chapter, never a rushed summary.

STRUCTURE
- Scene 1 = HOOK, 6-12 words, speaker "narrator" or a lively character (never a king or sage). {hook}. Never start with a greeting, a title or "{L_TODAY}".
{recap_rule}- Scenes {story_from} to {n-1}: the story as a chain of vivid moments{flow}. Each scene = one new picture and ONE idea, told in one or two short sentences. Build it like a real story: a quick setup, rising tension, one clear turning point or climax, then an emotional payoff. Hold a surprise for the second half.
- At least {direct} scenes must be DIRECT SPEECH in a character's own words (first person, short and powerful), spoken by at least 2 DIFFERENT characters, and by a woman wherever the story has one (Sita, Kaikeyi, Kaushalya, Mandodari ...). Every line must really be said by the character in the "speaker" field, so the right man or woman voice is used. The rest are the narrator.
- COMPLETENESS: cover EVERY event listed in the FACTS, in the order they happen and with cause and effect, so a viewer who sees only this video understands the whole episode. Add feelings, small human details and short powerful dialogue; vary the rhythm; no filler and no repeated phrases. Stop where the FACTS stop: do NOT narrate events of the NEXT episode, end on the moment that leads into it.
- Scene {n} = CLOSING CARD, 14-22 words: {ending}. It must mention the next episode. Its speaker is "narrator". Do not describe any picture for it.

LANGUAGE RULES for the spoken "text"
- Only {L_NAME} in Devanagari. Natural, simple, spoken {L_NAME} that {L_AUDIENCE} loves, warm and dramatic, not stiff or bookish.
- No English words, no digits (write numbers in words), no emoji, no brackets, no quotation marks. Use only these punctuation marks: , . ? ! (they create natural pauses for the voice).
- Spell names exactly: {L_NAMES}.
- Each normal scene: {sc_lo}-{sc_hi} words. Total for all scenes: {tot_lo}-{tot_hi} words (the voice speaks about 2.4 words per second, so stay inside this range).

CONTENT RULES
- ACCURACY IS CRITICAL. Use the FACTS above. Add a detail from your own memory ONLY if you are 100% sure it is in the Valmiki Ramayana; otherwise leave it out. Never invent who appears, who says what, numbers, places or names. Never make a god appear personally unless the FACTS say so. Do not insult any person, community or religion. Tone: reverent, emotional, heroic.
- Never mention AI, Gemini, prompts, scripts or "episode summary".

PICTURES: for every scene except the last, give "image_prompt" in ENGLISH: ONE clear visual moment (action, emotion, camera angle such as close-up or wide shot, lighting). Do NOT describe faces or clothes of known characters, the computer adds that. No blood, gore, nudity or cruelty: show battles with glowing arrows, dust, fire and light. No text in the picture. Keep "location" the same visual world through the episode.
"characters": list of 1-2 keys from this list that are visible in that picture (the first one is the main subject): {keys}.
"speaker": "narrator" or exactly one key from the same list (the one who speaks the line).
"attire": for Rama, Sita and Lakshmana choose the outfit that fits THIS episode: "palace" (Ayodhya / Mithila / coronation), "forest" (exile, Panchavati, Kishkindha, Lanka captivity) or "war" (battle of Lanka).
"motion": one of {', '.join(MOTIONS)} (shake for crashes and fights, punch for shocks and the hook, pans for journeys, zoom_in for emotion).
"sfx": one of {', '.join(SFX)} (use none on about half of the scenes; bell for divine moments, drum for tension, crash for fights, whoosh for flying, sparkle for miracles).

TITLE: {L_NAME}, 30-55 characters, curiosity hook first, ends with exactly one fitting emoji. Do not put the words episode or भाग in it.
{notes}
Return ONLY valid JSON of exactly this shape:
{{
  "title": "...",
  "description": "2-3 {L_NAME} sentences for the YouTube description, naturally including the words Ramayan and Shri Ram",
  "tags": ["10 to 12 short search tags people really search for, mixing {L_NAME} and English, e.g. Ramayan, रामायण, Lord Rama"],
  "comment_question": "one simple {L_NAME} question for viewers, max 12 words",
  "teaser": "5-8 {L_NAME} words hinting what the NEXT episode is about, without spoilers (empty if there is no next episode)",
  "attire": "palace | forest | war",
  "location": "ENGLISH: one concrete visual setting that stays consistent through the episode",
  "scenes": [{{"speaker": "...", "text": "...", "characters": ["..."], "image_prompt": "...", "motion": "...", "sfx": "..."}}]
}}"""


def _director_prompt(ep, script):
    pk = lang.pack()
    L_NAME = pk["name"]
    L_RECAP = pk["recap"]
    return f"""You are the director and final editor of a {L_NAME} YouTube Shorts series on the Valmiki Ramayana. Improve the script below WITHOUT changing the number or order of scenes.

FACTS (source of truth): {ep['story']}

SCRIPT:
{json.dumps(script, ensure_ascii=False)}

Do all of this:
1. Scene 1 must be an irresistible hook within 2 seconds of speech. If it is weak, rewrite it.
2. Fix any factual mistake against the FACTS and the Valmiki Ramayana (remove any detail you are not sure about; no god may appear personally unless the FACTS say so); fix contradictions; make every scene follow from the previous one.
3. Make the {L_NAME} natural, spoken, emotional and grammatically perfect. Keep speech lines short and punchy. Only {L_NAME} in Devanagari, no digits, no English, no emoji, only , . ? ! punctuation.
4. Each "image_prompt" (ENGLISH) must show EXACTLY what that line says at that moment, with the right "characters" visible. Keep it non-violent (no blood or gore). Do not describe faces or clothes of known characters.
5. Keep "speaker", "characters", "motion", "sfx" valid and unchanged unless a fix needs it. Title: 30-55 characters, hook first, one emoji at the end.
6. The last scene stays the closing card (14-20 words, mentions the next episode). If scene 2 is a recap ("{L_RECAP} ..."), keep it. The episode must flow as the next chapter of one continuous story.
7. Keep the script FULL: every event of the FACTS is told in order, each normal scene is one or two short sentences of about 12-22 words, and nothing from the NEXT episode is narrated. Never shorten the script.

Return ONLY valid JSON with the same shape as the SCRIPT (title, description, tags, comment_question, teaser, attire, location, scenes)."""


# ============================================================ validation / cleanup
_DEV = re.compile(r"[\u0900-\u097F]")
_LAT = re.compile(r"[A-Za-z]")
_BAD = re.compile(r"\b(AI|Gemini|prompt|script)\b", re.I)


def _clean_text(text):
    text = str(text or "")
    text = re.sub(r"[\"“”‘’'`()\[\]{}*_#<>]", "", text)
    text = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF]", "", text)        # emoji
    text = text.replace("…", ".").replace("।", ".").replace("॥", ".")
    text = re.sub(r"\.{2,}", ".", text)
    return " ".join(text.split())


def normalize_script(script):
    """Fix small things instead of failing: aliases, invalid motion/sfx, speaker always visible."""
    attire = str(script.get("attire", "forest")).lower().strip()
    script["attire"] = attire if attire in ("palace", "forest", "war") else "forest"
    for i, sc in enumerate(script["scenes"]):
        sc["text"] = _clean_text(sc.get("text"))
        speaker = cast.normalize(sc.get("speaker"))
        sc["speaker"] = speaker or "narrator"
        chars = []
        for c in sc.get("characters") or []:
            k = cast.normalize(c)
            if k and k != "narrator" and k not in chars:
                chars.append(k)
        if sc["speaker"] != "narrator" and sc["speaker"] not in chars:
            chars.insert(0, sc["speaker"])
        sc["characters"] = chars[:2]
        sc["image_prompt"] = " ".join(str(sc.get("image_prompt") or "").split())
        sc["motion"] = sc.get("motion") if sc.get("motion") in MOTIONS else ["zoom_in", "pan_right", "zoom_out", "pan_left"][i % 4]
        sc["sfx"] = sc.get("sfx") if sc.get("sfx") in SFX else "none"
    first = script["scenes"][0]
    if cast.voice_profile(first["speaker"])[0] in ("elder", "villain"):
        first["speaker"] = "narrator"                      # slow/growly voices make a weak opening
    first["sfx"] = "none"                                  # clean start: voice only, no effect over the first word
    last = script["scenes"][-1]
    last["speaker"], last["characters"], last["motion"] = "narrator", [], "zoom_in"
    script["tags"] = [str(t).strip().lstrip("#") for t in (script.get("tags") or []) if str(t).strip()][:15]
    script["title"] = " ".join(str(script.get("title", "")).split())
    script["description"] = " ".join(str(script.get("description", "")).split())
    script["comment_question"] = " ".join(str(script.get("comment_question", "")).split())
    script["location"] = " ".join(str(script.get("location", "")).split())
    script["teaser"] = " ".join(str(script.get("teaser", "") or "").split())
    return script


def validate_script(script):
    """Returns a list of problems (empty = good)."""
    problems = []
    scenes = script.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != config.NUM_SCENES:
        return [f"need exactly {config.NUM_SCENES} scenes, got {len(scenes) if isinstance(scenes, list) else 'none'}"]
    if not _DEV.search(script.get("title", "")):
        problems.append(f"title must be {lang.pack()['name']} (Devanagari)")
    total = 0
    for i, sc in enumerate(scenes, 1):
        t = sc.get("text", "")
        words = len(t.split())
        total += words
        letters_dev, letters_lat = len(_DEV.findall(t)), len(_LAT.findall(t))
        if words < 3:
            problems.append(f"scene {i}: text too short")
        if words > 34:
            problems.append(f"scene {i}: text too long ({words} words)")
        if letters_dev < 5 or letters_lat > 0.05 * max(letters_dev, 1):
            problems.append(f"scene {i}: must be {lang.pack()['name']} in Devanagari only")
        if _BAD.search(t):
            problems.append(f"scene {i}: mentions AI/prompt/script")
        if i < len(scenes) and len(sc.get("image_prompt", "")) < 15:
            problems.append(f"scene {i}: image_prompt missing")
    n_sc = config.NUM_SCENES
    if not n_sc * 10 <= total <= n_sc * 26:
        problems.append(f"total spoken words {total} (need about {n_sc * 13}-{n_sc * 18})")
    return problems


# ============================================================ public API
def generate_script(episode, previous, following):
    """Write + polish the script for one episode. Retries until it passes validation."""
    prev_title = previous.get("title") if previous else ""
    next_title = following.get("title") if following else ""
    prev_story = previous.get("story", "") if previous else ""
    next_story = following.get("story", "") if following else ""
    notes, best, best_problems = "", None, None
    for attempt in range(1, 4):
        print(f"\nWriting script (attempt {attempt}/3) ...")
        try:
            script = _ask_json(_script_prompt(episode, prev_title, next_title, notes, prev_story, next_story), 0.9)
            if not isinstance(script, dict) or "scenes" not in script:
                raise RuntimeError("Gemini JSON has no scenes")
            script = normalize_script(script)
            problems = validate_script(script)
            if not problems:
                try:
                    if not config.DIRECTOR_PASS:
                        raise RuntimeError("DIRECTOR_PASS=false")
                    if _STATE["fallback"]:
                        raise RuntimeError("fallback writer was used; not spending more requests")
                    print("Director pass (hook, facts, language, picture match) ...")
                    fixed = normalize_script(_ask_json(_director_prompt(episode, script), 0.6, rounds=1))   # optional polish: never wait for it
                    if not validate_script(fixed):
                        script = fixed
                    else:
                        print("   director output failed validation -> keeping first draft")
                except Exception as e:  # noqa: BLE001
                    print("   director pass skipped:", str(e)[:150])   # the first draft is already valid
                script["teaser"] = script.get("teaser") or ""
                return script
            print("   problems:", "; ".join(problems))
            if best is None or len(problems) < len(best_problems):
                best, best_problems = script, problems
            notes = "\nFIX THESE PROBLEMS FROM YOUR LAST ATTEMPT: " + "; ".join(problems) + "\n"
        except GeminiUnavailable:
            raise                                          # quota/outage: retrying only burns more requests
        except Exception as e:  # noqa: BLE001
            print("   attempt failed:", str(e)[:200])
    # accept a near-miss only if the structure is sound (right scene count, Marathi title)
    if best is not None and not any(("exactly" in p or "title" in p or "Devanagari" in p or "AI/prompt" in p)
                                    for p in best_problems):
        print("Using best near-miss script. Remaining issues:", best_problems)
        best["teaser"] = best.get("teaser") or ""
        return best
    raise RuntimeError("Could not produce a valid script after 3 attempts.")


def _generate_new_episode(number, episodes):
    """Called only if the JSON runs out (after the coronation): continue with the next chronological event."""
    context = "\n".join(f"Episode {e['episode']}: {e['title']} - {e['story']}" for e in episodes[-5:])
    titles = "; ".join(e["title"] for e in episodes)
    prompt = f"""You are an expert on the Valmiki Ramayana. We are making a chronological daily series.
All titles already covered (never repeat any of these events):
{titles}

Latest episodes:
{context}

Give Episode {number}: the NEXT event in the Ramayana. If the main story has ended, tell a story from the Valmiki Ramayana that is not in the titles above (for example a backstory from the Uttara Kanda about Ravana or Hanuman), and say in the summary that it happened earlier. It must be a real story from the epic, not an invented one.
Return ONLY JSON: {{"title": "English title", "story": "English summary, 2-3 sentences"}}"""
    data = _ask_json(prompt, 0.4)
    ep = {"episode": number, "title": str(data["title"]).strip(), "story": str(data["story"]).strip()}
    episodes.append(ep)
    save_episodes(episodes)
    print(f"New episode {number} added to {config.EPISODES_FILE}: {ep['title']}")
    return ep


def get_next_episode():
    """Returns (episode, previous, following, number). Does NOT change the saved state."""
    episodes = load_episodes()
    if config.EPISODE_OVERRIDE:
        number = int(config.EPISODE_OVERRIDE)
        print(f"EPISODE_OVERRIDE -> episode {number} (state will not change)")
    else:
        number = load_state()
        if number > config.MAX_EPISODES:
            print(f"Series finished ({config.MAX_EPISODES} episodes) -> starting again from episode 1")
            number = 1
    episode = find_episode(episodes, number)
    if episode is None:
        if config.EPISODE_OVERRIDE:
            raise RuntimeError(f"Episode {number} does not exist.")
        print(f"Episode {number} not in {config.EPISODES_FILE} -> asking Gemini for the next event")
        episode = _generate_new_episode(number, episodes)
    return episode, find_episode(episodes, number - 1), find_episode(episodes, number + 1), number
