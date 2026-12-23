# Shorts Studio v2 - Blender add-on
# AUTO mode (no AI): your script -> template shots, free assets, FX blocks, Zack-style polish, auto check + fix.
# Topic -> AI plan (titles, hook, script, shots, assets) -> free asset download
# -> cinematic 9:16 scene from tested building blocks -> AI custom code with auto-fix.
# Never renders. You render yourself (Ctrl+F12).

import bpy, os, json, re, math, random, threading, traceback, time, wave, zipfile, io, webbrowser, glob, hashlib, uuid
import urllib.request, urllib.parse, urllib.error
from bpy.props import (StringProperty, EnumProperty, IntProperty, FloatProperty,
                       BoolProperty, CollectionProperty, PointerProperty)

ADDON_ID = __package__ or __name__
UA = "ShortsStudio-Blender/2.0"

# --------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------

def prefs():
    return bpy.context.preferences.addons[ADDON_ID].preferences

def S():
    sc = bpy.context.scene
    if sc.name == "SS_EDIT":                 # the edit scene is only for the final render; settings live in the 3D scene
        st = next((x.strips if hasattr(x, "strips") else x.sequences for x in [sc.sequence_editor] if x), [])
        main = next((getattr(t, "scene", None) for t in st if getattr(t, "scene", None)), None)
        if main is not None: return main.ss
    return sc.ss

def text_block(name, content=None):
    t = bpy.data.texts.get(name) or bpy.data.texts.new(name)
    if content is not None:
        t.clear(); t.write(content)
    return t

def slug(s):
    s = s or "Short"
    if re.search(r"[^A-Za-z0-9]", s): s = s.title()
    s = re.sub(r"[^A-Za-z0-9]+", "", s)
    return s[:60] or "Short"

def project_dir():
    p = S()
    root = os.path.expanduser(prefs().project_root)
    d = os.path.join(root, slug(p.project_name or p.topic))
    os.makedirs(d, exist_ok=True)
    return d

def http(url, data=None, headers=None, timeout=180):
    h = {"User-Agent": UA}
    if headers: h.update(headers)
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode("utf-8"); h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def http_json(url, data=None, headers=None, timeout=180):
    return json.loads(http(url, data, headers, timeout).decode("utf-8"))

def download(url, path, headers=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    raw = http(url, headers=headers, timeout=600)
    with open(path, "wb") as f: f.write(raw)
    return path

def extract_json(txt):
    txt = (txt or "").strip()
    txt = re.sub(r"^```(?:json)?", "", txt).strip(); txt = re.sub(r"```$", "", txt).strip()
    try:
        return json.loads(txt)
    except Exception:
        a, b = txt.find("{"), txt.rfind("}")
        if a >= 0 and b > a:
            return json.loads(txt[a:b + 1])
        raise

def extract_code(txt):
    m = re.search(r"```(?:python)?\s*(.*?)```", txt or "", re.S)
    return (m.group(1) if m else txt or "").strip()

# --------------------------------------------------------------------------------------
# async runner (network work off the UI thread, results applied on the main thread)
# --------------------------------------------------------------------------------------

_JOBS = []

def set_status(msg):
    try:
        S().status = msg[:240]
        for w in bpy.context.window_manager.windows:
            for a in w.screen.areas:
                if a.type == "VIEW_3D": a.tag_redraw()
    except Exception:
        pass

def run_async(label, work, done):
    box = {"res": None, "err": None, "fin": False}
    def runner():
        try: box["res"] = work()
        except Exception as e: box["err"] = "%s: %s" % (type(e).__name__, e); box["tb"] = traceback.format_exc()
        box["fin"] = True
    S().busy = True; set_status(label + " ...")
    threading.Thread(target=runner, daemon=True).start()
    def poll():
        if not box["fin"]: return 0.5
        try:
            S().busy = False
            if box["err"]:
                set_status("Error: " + box["err"]); print(box.get("tb", ""))
            else:
                done(box["res"])
        except Exception as e:
            set_status("Error: %s" % e); traceback.print_exc()
        return None
    bpy.app.timers.register(poll, first_interval=0.5)

# --------------------------------------------------------------------------------------
# AI providers (local Ollama or Gemini free tier)
# --------------------------------------------------------------------------------------

def ai_cfg():
    pr = prefs()
    return {"provider": pr.ai_provider, "ollama_url": pr.ollama_url, "ollama_model": pr.ollama_model,
            "gemini_key": pr.gemini_key, "gemini_model": pr.gemini_model,
            "sketchfab_token": pr.sketchfab_token, "tex_res": pr.tex_res}

def ai_chat(system, user, want_json=False, cfg=None):
    pr = type("C", (), cfg or ai_cfg())
    pr.ai_provider = pr.provider
    if pr.ai_provider == "OLLAMA":
        url = pr.ollama_url.rstrip("/") + "/api/chat"
        body = {"model": pr.ollama_model, "stream": False,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "options": {"temperature": 0.7, "num_ctx": 16384}}
        if want_json: body["format"] = "json"
        r = http_json(url, body, timeout=900)
        return r["message"]["content"]
    else:
        if not pr.gemini_key: raise RuntimeError("Preferences mein Gemini API key daalo")
        url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
               % (pr.gemini_model, urllib.parse.quote(pr.gemini_key)))
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": 0.7}}
        if want_json: body["generationConfig"]["responseMimeType"] = "application/json"
        r = http_json(url, body, timeout=300)
        return "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"])

# --------------------------------------------------------------------------------------
# 1) PLAN: titles, hooks, voiceover script, shots, assets, YouTube package
# --------------------------------------------------------------------------------------

CAM_TYPES = ["macro_push", "macro_orbit", "side_track", "low_track", "focus_pull", "pull_back", "top_down", "whip_in"]
ENVS = ["forest_floor", "dark_studio", "city_night", "desert", "indoor_room", "underwater", "blood_vessel", "skin_section", "sunny_street", "valley", "space"]

PLAN_SYSTEM = """You are a YouTube Shorts producer who copies the Zack D Films formula exactly.
Rules:
- Vertical 9:16, 25-35 seconds. Retention first: frame 1 must already show something strange, risky or surprising, ideally with a reacting face.
- Narration starts with "If you..." or "When you..." or "What happens if...". About 2.8 words per second, no pauses longer than 0.4 s.
- Fast cuts: every shot 1.5-3 seconds. Mix macro close-ups, tracking shots and a cutaway / X-ray / cross-section explanation in the middle.
- No on-screen text in the animation. Facts must be scientifically correct and not exaggerated.
- Titles: short, curiosity gap, max 60 characters, no clickbait lies.
Return ONLY valid JSON."""

PLAN_SCHEMA = """{
 "project_name": "CamelCaseNameForFolder",
 "titles": ["5 title options, best first"],
 "hooks": ["3 alternative first-2-second openings"],
 "environment": "one of %s",
 "subjects": [{"name": "snake", "search": "realistic snake", "kind": "model", "size_m": 1.3, "role": "hero"}],
 "assets": [{"search": "forest ground leaves", "kind": "texture"}, {"search": "forest", "kind": "hdri"}],
 "shots": [{"start": 0.0, "end": 2.5, "camera": "one of %s", "subject": "snake", "action": "what happens", "narration": "words spoken in this shot", "fx": ["zero or more of xray sparks smoke mist drops flash shake glow slither shed punch"]}],
 "voiceover": "full narration text, matched to shots",
 "description": "YouTube description, 2-3 lines",
 "hashtags": ["#shorts", "..."],
 "tags": ["..."],
 "sound": ["sound effect ideas per shot"],
 "facts_to_verify": ["claims the creator should double-check"]
}""" % (ENVS, CAM_TYPES)

class SS_OT_plan(bpy.types.Operator):
    bl_idname = "ss.plan"; bl_label = "1. Script + Title banao"
    bl_description = "AI se titles, hook, voiceover, shot list, assets aur YouTube package banwao"
    def execute(self, ctx):
        p = S()
        if not p.topic.strip():
            self.report({"ERROR"}, "Pehle topic likho"); return {"CANCELLED"}
        topic, dur, lang = p.topic, p.duration, p.language
        cfg = ai_cfg()
        def work():
            user = ("Topic: %s\nDuration: %d seconds\nNarration language: %s\nJSON schema:\n%s"
                    % (topic, dur, lang, PLAN_SCHEMA))
            raw = ai_chat(PLAN_SYSTEM, user, want_json=True, cfg=cfg)
            return extract_json(raw)
        def done(plan):
            text_block("SS_PLAN", json.dumps(plan, indent=2, ensure_ascii=False))
            p.project_name = plan.get("project_name") or slug(topic)
            titles = plan.get("titles") or []
            p.title = titles[0] if titles else topic
            write_package(plan)
            set_status("Plan ready: %d shots, %d assets. Text editor mein SS_PACKAGE dekho."
                       % (len(plan.get("shots", [])), len(plan.get("assets", [])) + len(plan.get("subjects", []))))
        run_async("AI script likh raha hai", work, done)
        return {"FINISHED"}

def write_package(plan):
    L = []
    L.append("TITLE OPTIONS:"); L += ["  %d. %s" % (i + 1, t) for i, t in enumerate(plan.get("titles", []))]
    L.append("\nHOOK OPTIONS (pehle 2 second):"); L += ["  - " + h for h in plan.get("hooks", [])]
    L.append("\nVOICEOVER SCRIPT:\n" + plan.get("voiceover", ""))
    L.append("\nSHOT LIST:")
    for i, sh in enumerate(plan.get("shots", [])):
        L.append("  %02d  %4.1f-%4.1fs  [%s]  %s\n        VO: %s" % (i + 1, sh.get("start", 0), sh.get("end", 0),
                 sh.get("camera", ""), sh.get("action", ""), sh.get("narration", "")))
    L.append("\nDESCRIPTION:\n" + plan.get("description", ""))
    L.append("\nHASHTAGS: " + " ".join(plan.get("hashtags", [])))
    L.append("TAGS: " + ", ".join(plan.get("tags", [])))
    L.append("\nSOUND IDEAS:"); L += ["  - " + s for s in plan.get("sound", [])]
    L.append("\nFACTS TO VERIFY:"); L += ["  - " + s for s in plan.get("facts_to_verify", [])]
    cr = bpy.data.texts.get("SS_CREDITS")
    if cr and cr.as_string().strip():
        L.append("\nCREDITS (description mein paste karo):\n" + cr.as_string())
    txt = "\n".join(L)
    text_block("SS_PACKAGE", txt)
    try:
        with open(os.path.join(project_dir(), "youtube_package.txt"), "w", encoding="utf-8") as f: f.write(txt)
    except Exception:
        pass

# --------------------------------------------------------------------------------------
# 2) ASSETS: Poly Haven (CC0, no login), Sketchfab (token), Mixamo (semi-auto)
# --------------------------------------------------------------------------------------

_PH_CACHE = {}

def ph_index(kind):
    t = {"model": "models", "hdri": "hdris", "texture": "textures"}[kind]
    if t not in _PH_CACHE:
        _PH_CACHE[t] = http_json("https://api.polyhaven.com/assets?t=" + t)
    return _PH_CACHE[t]

def score(words, name, extra):
    hay = (name + " " + " ".join(extra)).lower()
    return sum(3 if w in name.lower() else (1 if w in hay else 0) for w in words)

def search_polyhaven(query, kind, n=6):
    stop = {"realistic", "model", "the", "and", "with", "old", "new", "high", "low", "poly", "detailed", "photoreal", "scan"}
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2 and w not in stop]
    out = []
    for aid, a in ph_index(kind).items():
        sc = score(words, a.get("name", aid), a.get("tags", []) + a.get("categories", []))
        if sc > 0:
            out.append({"source": "polyhaven", "uid": aid, "name": a.get("name", aid), "score": sc,
                        "faces": int(a.get("polycount", 0) or 0), "license": "CC0",
                        "author": ", ".join(a.get("authors", {}).keys()),
                        "thumb": "https://cdn.polyhaven.com/asset_img/thumbs/%s.png?height=256" % aid,
                        "kind": kind, "url": "https://polyhaven.com/a/" + aid})
    out.sort(key=lambda x: (-x["score"], x["faces"]))
    return out[:n]

def search_sketchfab(query, n=6, max_faces=300000):
    q = urllib.parse.urlencode({"type": "models", "downloadable": "true", "q": query, "count": 24,
                                "sort_by": "-likeCount", "max_face_count": max_faces})
    r = http_json("https://api.sketchfab.com/v3/search?" + q)
    out = []
    ql = query.lower()
    stop = {"realistic", "model", "the", "and", "with", "high", "low", "poly", "detailed", "photoreal", "scan", "old", "new"}
    words = [w for w in re.findall(r"[a-z]+", ql) if len(w) > 2 and w not in stop]
    junk = ["plant", "pot", "sword", "katana", "logo", "keychain", "toy", "pendant", "ring", "statue", "emoji", "icon", "cartoon",
            "stylized", "stylised", "toon", "lowpoly", "low poly", "chibi", "anime", "alien", "game ready lowpoly"]
    ranked = []
    for m in r.get("results", []):
        nm = (m.get("name") or "").lower(); tags = [t.get("name", "") for t in (m.get("tags") or [])]
        sc = score(words, nm, tags) if words else 1
        if words and not any(w in nm or w in " ".join(tags).lower() for w in words[:1]): continue
        sc -= sum(4 for j in junk if j in nm and j not in ql)
        ranked.append((sc, m.get("likeCount", 0), m))
    ranked.sort(key=lambda x: (-x[0], -x[1]))
    for sc, _, m in ranked:
        if sc <= 0: continue
        lic = (m.get("license") or {}).get("label", "")
        if "NonCommercial" in lic or "NoDerivs" in lic:   # monetised channel -> skip NC/ND
            continue
        th = sorted((m.get("thumbnails") or {}).get("images", []), key=lambda i: abs(i.get("width", 0) - 256))
        out.append({"source": "sketchfab", "uid": m["uid"], "name": m.get("name", ""), "score": m.get("likeCount", 0),
                    "faces": m.get("faceCount", 0), "license": lic, "author": (m.get("user") or {}).get("username", ""),
                    "thumb": th[0]["url"] if th else "", "kind": "model",
                    "url": "https://sketchfab.com/3d-models/" + m["uid"]})
        if len(out) >= n: break
    return out

def fetch_polyhaven(c, folder, cfg):
    files = http_json("https://api.polyhaven.com/files/" + c["uid"])
    res = cfg["tex_res"]
    if c["kind"] == "hdri":
        f = files["hdri"].get(res) or files["hdri"]["1k"]
        info = f.get("hdr") or f.get("exr")
        return {"hdri": download(info["url"], os.path.join(folder, os.path.basename(info["url"])))}
    if c["kind"] == "texture":
        maps = {}
        for key, names in (("diff", ["Diffuse", "diff_png"]), ("nor", ["nor_gl"]), ("rough", ["Rough", "rough"])):
            for nm in names:
                if nm in files:
                    blk = files[nm].get(res) or files[nm].get("1k")
                    info = blk.get("jpg") or blk.get("png") or blk.get("exr")
                    maps[key] = download(info["url"], os.path.join(folder, os.path.basename(info["url"]))); break
        return maps
    blk = files["blend"].get(res) or files["blend"].get("1k")
    info = blk["blend"]
    path = download(info["url"], os.path.join(folder, os.path.basename(info["url"])))
    for rel, inc in (info.get("include") or {}).items():
        download(inc["url"], os.path.join(folder, rel))
    return {"blend": path}

def fetch_sketchfab(c, folder, cfg):
    tok = cfg["sketchfab_token"].strip()
    if not tok: raise RuntimeError("Preferences mein Sketchfab API token daalo (sketchfab.com/settings/password)")
    r = http_json("https://api.sketchfab.com/v3/models/%s/download" % c["uid"], headers={"Authorization": "Token " + tok})
    fmt = "glb" if "glb" in r else "gltf"
    raw = http(r[fmt]["url"], timeout=900)
    d = os.path.join(folder, slug(c["name"]))
    os.makedirs(d, exist_ok=True)
    if raw[:2] == b"PK":
        zipfile.ZipFile(io.BytesIO(raw)).extractall(d)
    else:
        with open(os.path.join(d, "model.glb"), "wb") as f: f.write(raw)
    hits = glob.glob(os.path.join(d, "**", "*.glb"), recursive=True) + glob.glob(os.path.join(d, "**", "*.gltf"), recursive=True)
    return {"gltf": hits[0] if hits else None}

BK_API = "https://www.blenderkit.com/api/v1/"
def search_blenderkit(query, n=4, max_faces=800000, people=False):
    """BlenderKit free models (no login needed for free assets). Realistic ones first: low-poly/toy/stylised pushed down."""
    stop = {"realistic", "model", "the", "and", "with", "high", "low", "poly", "detailed", "photoreal", "scan", "old", "new"}
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2 and w not in stop]
    q = " ".join(words or [query]) + " asset_type:model is_free:true"
    r = http_json(BK_API + "search/?" + urllib.parse.urlencode({"query": q, "dict_parameters": 1, "page_size": 24}),
                  headers={"User-Agent": "ShortsStudio"})
    junk = ["low poly", "lowpoly", "stylized", "stylised", "toy", "cartoon", "chibi", "toon", "lego", "voxel", "plant", "tree", "flower", "schefflera"]
    ranked = []
    for m in r.get("results", []):
        if not m.get("isFree") or m.get("isPrivate"): continue
        nm = (m.get("name") or "").lower(); tags = [str(x) for x in (m.get("tags") or [])]
        faces = int(((m.get("dictParameters") or {}).get("faceCount")) or 0)
        if faces and faces > max_faces: continue
        sc = score(words, nm, tags) if words else 1
        if words and not any(w in nm or w in " ".join(tags).lower() for w in words[:1]): continue
        sc -= sum(4 for j in junk if j in nm and j not in query.lower())
        if 0 < faces < 1500: sc -= 3                                  # too crude for close-ups
        ra = m.get("ratingsAverage") or 0
        if isinstance(ra, dict): ra = ra.get("quality") or 0
        try: ra = float(ra)
        except Exception: ra = 0.0
        ranked.append((sc, ra, m, faces))
    ranked.sort(key=lambda x: (-x[0], -x[1]))
    out = []
    for sc, _, m, faces in ranked:
        if sc <= 0: continue
        lic = {"cc_zero": "CC0", "royalty_free": "BlenderKit Royalty Free"}.get(m.get("license") or "", m.get("license") or "")
        out.append({"source": "blenderkit", "uid": m["assetBaseId"], "name": m.get("displayName") or m.get("name", ""),
                    "score": sc, "faces": faces, "license": lic, "author": (m.get("author") or {}).get("fullName", "BlenderKit"),
                    "thumb": m.get("thumbnailSmallUrl") or "", "kind": "model",
                    "url": "https://www.blenderkit.com/asset-gallery-detail/%s/" % m.get("id", "")})
        if len(out) >= n: break
    return out

def fetch_blenderkit(c, folder, cfg=None):
    """Free BlenderKit asset -> its .blend in the project assets folder (same import path as Poly Haven)."""
    r = http_json(BK_API + "search/?" + urllib.parse.urlencode({"query": "asset_base_id:%s" % c["uid"]}), headers={"User-Agent": "ShortsStudio"})
    m = (r.get("results") or [None])[0]
    if not m: raise RuntimeError("BlenderKit asset nahi mila")
    f = next((x for x in m.get("files", []) if x.get("fileType") == "blend"), None)
    if not f: raise RuntimeError("BlenderKit asset me .blend nahi")
    link = http_json(f["downloadUrl"] + "?" + urllib.parse.urlencode({"scene_uuid": str(uuid.uuid4())}), headers={"User-Agent": "ShortsStudio"})
    d = os.path.join(folder, "blenderkit_" + slug(c["name"])); os.makedirs(d, exist_ok=True)
    path = download(link["filePath"], os.path.join(d, slug(c["name"]) + ".blend"))
    return {"blend": path}

def add_credit(c):
    if c["license"] == "CC0": return
    t = text_block("SS_CREDITS"); cur = t.as_string()
    line = '"%s" by %s (%s) - %s' % (c["name"], c["author"], c["url"], c["license"])
    if line not in cur: t.write(("" if cur.endswith("\n") or not cur else "\n") + line + "\n")

class SS_Candidate(bpy.types.PropertyGroup):
    need: StringProperty(); kind: StringProperty(); role: StringProperty(); size_m: FloatProperty(default=1.0)
    source: StringProperty(); uid: StringProperty(); title: StringProperty(); faces: IntProperty()
    license: StringProperty(); author: StringProperty(); url: StringProperty(); thumb: StringProperty()
    use: BoolProperty(default=False, name="Use"); local: StringProperty()

_PREVIEWS = None

def thumb_icon(c):
    global _PREVIEWS
    if not c.thumb or _PREVIEWS is None: return 0
    key = c.source + c.uid
    if key in _PREVIEWS: return _PREVIEWS[key].icon_id
    return 0

def plan_needs(plan):
    needs = [dict(s, kind=s.get("kind", "model"), role=s.get("role", "prop")) for s in plan.get("subjects", [])
             if not procedural_kind(s.get("search") or s.get("name"))]          # app builds these itself
    needs += [dict(a, role="env") for a in plan.get("assets", [])]
    return needs

def start_find(plan, then=None):
    """Search every need. Best option is auto-ticked: hero -> Sketchfab first (if token), props -> Poly Haven first."""
    needs = plan_needs(plan)
    folder = os.path.join(project_dir(), "assets", "_thumbs")
    has_tok = bool(ai_cfg()["sketchfab_token"].strip())
    def work():
        rows = []
        for nd in needs:
            q, kind, role = nd.get("search") or nd.get("name", ""), nd.get("kind", "model"), nd.get("role", "prop")
            cands = []
            try:
                if kind in ("hdri", "texture"):
                    cands = search_polyhaven(q, kind, 4)
                else:
                    ph = search_polyhaven(q, "model", 2)
                    sf = []; bk = []
                    try: sf = search_sketchfab(q, 5)
                    except Exception as e: print("sketchfab search failed", e)
                    try: bk = search_blenderkit(q, 4)
                    except Exception as e: print("blenderkit search failed", e)
                    if role in ("hero", "inside"): cands = (sf + bk + ph) if has_tok else (bk + ph + sf)
                    else: cands = ph + bk + sf
                    if role == "actor": cands = sf + bk             # Poly Haven has no people
            except Exception as e:
                print("search failed", q, e)
            pick = None
            for i, c in enumerate(cands):
                if pick is None and (c["source"] in ("polyhaven", "blenderkit") or has_tok): pick = i
            for i, c in enumerate(cands):
                tp = ""
                if c["thumb"]:
                    try: tp = download(c["thumb"], os.path.join(folder, "%s_%s.img" % (c["source"], c["uid"])))
                    except Exception: tp = ""
                rows.append(dict(c, need=q, role=role, size_m=float(nd.get("size_m", 1.0) or 1.0),
                                 thumb_local=tp, first=(i == pick)))
        return rows
    def done(rows):
        global _PREVIEWS
        p = S(); p.candidates.clear()
        for r in rows:
            c = p.candidates.add()
            c.need, c.kind, c.role, c.size_m = r["need"], r["kind"], r["role"], r["size_m"]
            c.source, c.uid, c.title, c.faces = r["source"], r["uid"], r["name"], int(r["faces"])
            c.license, c.author, c.url, c.thumb = r["license"], r["author"], r["url"], r["thumb_local"]
            c.use = r["first"]
            if _PREVIEWS is not None and r["thumb_local"] and (c.source + c.uid) not in _PREVIEWS:
                try: _PREVIEWS.load(c.source + c.uid, r["thumb_local"], "IMAGE")
                except Exception: pass
        set_status("%d options mile. Har need ka best pehle se tick hai." % len(rows))
        if then: then()
    run_async("Assets search ho rahe hain", work, done)

def start_download(then=None):
    picks = [dict(source=c.source, uid=c.uid, name=c.title, kind=c.kind, license=c.license, author=c.author,
                  url=c.url, idx=i) for i, c in enumerate(S().candidates) if c.use and not c.local]
    folder = os.path.join(project_dir(), "assets"); cfg = ai_cfg()
    def work():
        out = []
        for c in picks:
            try:
                if c["source"] == "polyhaven": got = fetch_polyhaven(c, os.path.join(folder, c["uid"]), cfg)
                elif c["source"] == "blenderkit": got = fetch_blenderkit(c, folder, cfg)
                else: got = fetch_sketchfab(c, folder, cfg)
                out.append((c, got, None))
            except Exception as e:
                out.append((c, None, str(e)))
        return out
    def done(out):
        ok = 0; fails = []
        for c, got, err in out:
            cand = S().candidates[c["idx"]]
            if err: print("download failed", c["name"], err); fails.append(c["name"]); continue
            cand.local = json.dumps(got); add_credit(c); ok += 1
        for cand in S().candidates:                     # assets that were already on disk still need their credit line
            if cand.use and cand.local:
                add_credit(dict(name=cand.title, author=cand.author, url=cand.url, license=cand.license))
        t = bpy.data.texts.get("SS_PLAN")
        if t: write_package(json.loads(t.as_string()))
        set_status("%d/%d assets download ho gaye.%s" % (ok, len(out), (" Fail: " + ", ".join(fails)[:80]) if fails else ""))
        if then: then(ok)
    run_async("Assets download ho rahe hain", work, done)

def current_plan():
    t = bpy.data.texts.get("SS_PLAN")
    return json.loads(t.as_string()) if t and t.as_string().strip() else None

class SS_OT_find_assets(bpy.types.Operator):
    bl_idname = "ss.find_assets"; bl_label = "2. Assets dhoondo"
    bl_description = "Plan ke hisaab se Poly Haven aur Sketchfab par free assets dhoondho (thumbnails ke saath)"
    def execute(self, ctx):
        plan = current_plan()
        if not plan: self.report({"ERROR"}, "Pehle script padhwao (step 1)"); return {"CANCELLED"}
        start_find(plan); return {"FINISHED"}

class SS_OT_download_assets(bpy.types.Operator):
    bl_idname = "ss.download_assets"; bl_label = "3. Tick wale download karo"
    bl_description = "Tick kiye assets download karke project ke assets folder mein rakho, credits likho"
    def execute(self, ctx):
        if not any(c.use for c in S().candidates): self.report({"ERROR"}, "Kuch tick nahi hai"); return {"CANCELLED"}
        start_download(); return {"FINISHED"}

# ---------------- FREE ADD-ON PACK (v2.29) ----------------
# Installed from extensions.blender.org (official, free, GPL) and used automatically by the build:
ADDON_PACK = [("camera_shakify", "Camera Shakify", "asli camera se record kiya hua hilna (Ian Hubert / Nathan Vegdahl, GPL-3)")]
SHAKE_FOR_FX = {   # Camera Shakify's captured shakes, picked by what the shot is doing
    "THE_CLOSEUP": ("face", "hand", "eye", "rfall", "cair", "rstand", "macro", "zoomin", "touch", "ouch", "pain"),
    "HANDYCAM_RUN": ("shake", "punch", "rfast", "cthrow", "cwobble", "rjump", "cjump", "burst", "lightning", "drive", "debris", "fire"),
    "OUT_CAR_WINDOW": ("cride", "cspeed"),
}

def addon_pack_missing():
    import addon_utils
    have = {m.__name__.split(".")[-1] for m in addon_utils.modules() if addon_utils.check(m.__name__)[1]}
    return [a for a in ADDON_PACK if a[0] not in have]

def ensure_addon_pack():
    """Enable (or install from the official Blender extensions site) the free add-ons, and SAVE the preferences so they
    stay on - a new scene reloads the preferences, and a shake whose add-on is off disappears in the render."""
    import addon_utils
    changed = False
    on_disk = {m.__name__.split(".")[-1]: m.__name__ for m in addon_utils.modules()}
    for pid, nm, _ in addon_pack_missing():
        if pid in on_disk:
            try: addon_utils.enable(on_disk[pid], default_set=True); changed = True
            except Exception as e: print("enable failed", pid, e)
    miss = addon_pack_missing()
    if miss and bpy.app.online_access:
        reps = list(bpy.context.preferences.extensions.repos)
        idx = next((i for i, r in enumerate(reps) if (r.remote_url or "").startswith("https://extensions.blender.org")), None)
        if idx is not None:
            try: bpy.ops.extensions.repo_sync(repo_index=idx)
            except Exception as e: print("repo sync", e)
            for pid, nm, _ in miss:
                try: bpy.ops.extensions.package_install(repo_index=idx, pkg_id=pid, enable_on_install=True); changed = True
                except Exception as e: print("install failed", pid, e)
    elif miss:
        print("Blender online access band hai: Preferences > System > Allow Online Access")
    if changed:
        try: bpy.ops.wm.save_userpref()
        except Exception as e: print("save prefs", e)
    return addon_pack_missing()

def shakify_ready():
    return hasattr(bpy.types.Object, "camera_shakes")

def shakify_camera(cam, fx, strength=1.0):
    """Layer a real captured handheld shake onto a camera (works on top of our Track-To constraints)."""
    if not shakify_ready() or cam.get("ss_shakify"): return False
    kind = next((k for k, keys in SHAKE_FOR_FX.items() if any(x in keys for x in fx)), "INVESTIGATION")
    try:
        with bpy.context.temp_override(active_object=cam, object=cam, selected_objects=[cam], selected_editable_objects=[cam]):
            bpy.ops.object.camera_shake_add()
        sh = cam.camera_shakes[len(cam.camera_shakes) - 1]
        sh.shake_type = kind
        sh.influence = {"THE_CLOSEUP": 0.7, "HANDYCAM_RUN": 0.55, "OUT_CAR_WINDOW": 0.6}.get(kind, 0.5) * strength
        sh.offset = hash(cam.name) % 400                                  # every camera shakes differently
        cam["ss_shakify"] = kind
        return True
    except Exception as e:
        print("shakify", cam.name, e); return False

class SS_OT_addon_pack(bpy.types.Operator):
    bl_idname = "ss.addon_pack"; bl_label = "Free add-ons install karo"
    bl_description = "Camera Shakify (asli camera shake) extensions.blender.org se install karta hai. BlenderKit free assets bina login search hote hain"
    def execute(self, ctx):
        miss = ensure_addon_pack()
        if miss: self.report({"WARNING"}, "Install nahi hua: %s (Preferences > System > Allow Online Access on karo)" % ", ".join(m[1] for m in miss))
        else: self.report({"INFO"}, "Free add-ons ready: " + ", ".join(a[1] for a in ADDON_PACK))
        return {"FINISHED"}

class SS_OT_mixamo_pack(bpy.types.Operator):
    bl_idname = "ss.mixamo_pack"; bl_label = "Mixamo library check"
    bl_description = "Mixamo folder banata hai (characters/ + moves/), batata hai kaunsi movements abhi nahi hain, aur folder kholta hai"
    def execute(self, ctx):
        root = mixamo_dir()
        for sub in ("characters", "moves"): os.makedirs(os.path.join(root, sub), exist_ok=True)
        have = {n for n, _ in mixamo_moves()}; chars = [n for n, _ in _mx_files("characters")]
        miss = [m for m in MIXAMO_PACK if m.lower() not in have]
        txt = ("MIXAMO LIBRARY: %s\n\nCharacters (FBX Binary, With Skin, T-pose) -> characters/:\n%s\n\n"
               "Moves hain (%d):\n%s\n\nAbhi missing (FBX Binary, Without Skin, 30 fps; jo 'In Place' de use tick karo) -> moves/:\n%s\n\n"
               "Script me: ACTOR: mixamo <naam> | 1.78   (ya MakeHuman rakho - moves dono pe lagte hain)\n"
               % (root, "\n".join("- " + c for c in chars) or "- koi nahi", len(have), "\n".join("- " + h for h in sorted(have)) or "- koi nahi",
                  "\n".join("- " + m for m in miss) or "- kuch nahi, poora pack hai"))
        text_block("SS_MIXAMO", txt)
        try: os.startfile(root)
        except Exception: pass
        self.report({"INFO"}, "Mixamo: %d character, %d moves, %d missing (SS_MIXAMO text dekho)" % (len(chars), len(have), len(miss)))
        return {"FINISHED"}

class SS_OT_mixamo(bpy.types.Operator):
    bl_idname = "ss.mixamo"; bl_label = "Mixamo search kholo"
    bl_description = "Mixamo par animation search kholta hai (aapke logged-in browser mein). Download ke baad 'Import latest FBX' dabao"
    query: StringProperty(default="walking")
    def execute(self, ctx):
        webbrowser.open("https://www.mixamo.com/#/?page=1&query=%s&type=Motion%%2CMotionPack" % urllib.parse.quote(self.query))
        return {"FINISHED"}

class SS_OT_import_latest_fbx(bpy.types.Operator):
    bl_idname = "ss.import_latest_fbx"; bl_label = "Downloads se latest FBX import"
    def execute(self, ctx):
        files = sorted(glob.glob(os.path.join(os.path.expanduser("~"), "Downloads", "*.fbx")), key=os.path.getmtime)
        if not files: self.report({"ERROR"}, "Downloads mein FBX nahi mila"); return {"CANCELLED"}
        bpy.ops.wm.save_mainfile() if bpy.data.filepath else None
        bpy.ops.import_scene.fbx(filepath=files[-1], automatic_bone_orientation=True)
        self.report({"INFO"}, "Imported " + os.path.basename(files[-1])); return {"FINISHED"}

# --------------------------------------------------------------------------------------
# 3) BUILDING BLOCKS (tested in real Shorts): render setup, world, lights, ground,
#    scatter, dust, cameras, markers, compositor, sound
# --------------------------------------------------------------------------------------

class _DataProxy:
    def __getattr__(self, k): return getattr(bpy.data, k)
D = _DataProxy()

def coll(name, parent=None):
    c = D.collections.get(name) or D.collections.new(name)
    par = parent or bpy.context.scene.collection
    if c.name not in [x.name for x in par.children]: par.children.link(c)
    return c

def fcurves(idb):
    ad = getattr(idb, "animation_data", None)
    if not ad or not ad.action: return []
    try:
        return [fc for l in ad.action.layers for st in l.strips for cb in st.channelbags for fc in cb.fcurves]
    except Exception:
        return list(getattr(ad.action, "fcurves", []))

def set_interp(idb, mode):
    for fc in fcurves(idb):
        for kp in fc.keyframe_points: kp.interpolation = mode

def block_render_setup(frames, fps=30):
    s = bpy.context.scene; r = s.render
    s.frame_start, s.frame_end = 1, frames
    r.fps, r.fps_base = fps, 1
    r.resolution_x, r.resolution_y, r.resolution_percentage = 1080, 1920, 100  # final Shorts size, 9:16
    r.engine = "BLENDER_EEVEE"
    s.eevee.taa_render_samples = 32
    try: s.eevee.use_raytracing = True
    except Exception: pass
    r.use_motion_blur = True; r.motion_blur_shutter = 0.4
    s.view_settings.view_transform = "AgX"
    try: s.view_settings.look = "AgX - Medium High Contrast"
    except Exception: pass
    try: r.image_settings.media_type = "VIDEO"
    except Exception: pass
    r.image_settings.file_format = "FFMPEG"
    r.ffmpeg.format, r.ffmpeg.codec, r.ffmpeg.constant_rate_factor = "MPEG4", "H264", "HIGH"
    r.ffmpeg.audio_codec, r.ffmpeg.audio_channels, r.ffmpeg.audio_bitrate = "AAC", "STEREO", 192
    r.filepath = "//render/%s_" % slug(S().project_name)
    r.use_sequencer = False

ENV_LOOK = {  # sun energy, sun colour, world strength, sun elevation deg
    "forest_floor": (4.2, (1.0, 0.86, 0.68), 0.55, 52), "desert": (6.0, (1.0, 0.9, 0.75), 0.8, 60),
    "city_night": (0.0, (1, 1, 1), 0.25, 30), "dark_studio": (0.0, (1, 1, 1), 0.05, 45), "sunny_street": (4.5, (1.0, 0.92, 0.8), 0.8, 48), "valley": (0.0, (1.0, 0.8, 0.6), 0.75, 12),
    "indoor_room": (2.0, (1.0, 0.92, 0.8), 0.6, 35), "underwater": (2.5, (0.6, 0.85, 1.0), 0.4, 70),
    "blood_vessel": (0.0, (1, 1, 1), 0.35, 30), "skin_section": (2.6, (1.0, 0.95, 0.88), 1.0, 48), "space": (0.0, (1, 1, 1), 0.2, 30)}

def block_world(env, hdri_path=None):
    s = bpy.context.scene
    w = s.world or D.worlds.new("World"); s.world = w; w.use_nodes = True
    nt = w.node_tree; nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld"); bg = nt.nodes.new("ShaderNodeBackground")
    sun_e, sun_c, strength, elev = ENV_LOOK.get(env, ENV_LOOK["forest_floor"])
    bg.inputs["Strength"].default_value = strength
    if hdri_path:
        et = nt.nodes.new("ShaderNodeTexEnvironment"); et.image = D.images.load(hdri_path, check_existing=True)
        nt.links.new(et.outputs[0], bg.inputs["Color"])
    else:
        col = {"city_night": (0.01, 0.012, 0.025), "dark_studio": (0.003, 0.003, 0.004),
               "underwater": (0.01, 0.06, 0.09), "blood_vessel": (0.08, 0.004, 0.006),
               "skin_section": (0.02, 0.22, 1.0)}.get(env, (0.35, 0.45, 0.6))
        bg.inputs["Color"].default_value = (*col, 1)
    nt.links.new(bg.outputs[0], out.inputs["Surface"])
    if env == "skin_section" and not hdri_path:       # Zack-blue backdrop for the camera, neutral warm fill for the lighting
        lp = nt.nodes.new("ShaderNodeLightPath"); b2 = nt.nodes.new("ShaderNodeBackground"); mx_ = nt.nodes.new("ShaderNodeMixShader")
        b2.inputs["Color"].default_value = (1.0, 0.92, 0.85, 1); b2.inputs["Strength"].default_value = 0.35
        nt.links.new(lp.outputs["Is Camera Ray"], mx_.inputs[0]); nt.links.new(b2.outputs[0], mx_.inputs[1]); nt.links.new(bg.outputs[0], mx_.inputs[2])
        nt.links.new(mx_.outputs[0], out.inputs["Surface"])
    L = coll("SS_LIGHTS")
    if sun_e > 0:
        ld = D.lights.get("SS_SUN") or D.lights.new("SS_SUN", "SUN"); ld.energy = sun_e; ld.color = sun_c; ld.angle = math.radians(1.2)
        o = D.objects.get("SS_SUN") or D.objects.new("SS_SUN", ld)
        if o.name not in L.objects: L.objects.link(o)
        o.rotation_euler = (math.radians(90 - elev), 0, math.radians(-35))
    if env in ("forest_floor", "underwater"):
        block_canopy(L)
    if env == "blood_vessel":
        for nm, loc, e, c in (("SS_KEY", (1.5, -2.5, 2.0), 900, (1.0, 0.55, 0.45)), ("SS_RIM", (-2.0, 2.5, 1.5), 600, (1.0, 0.3, 0.35))):
            ld = D.lights.get(nm) or D.lights.new(nm, "POINT"); ld.energy = e; ld.color = c
            try: ld.shadow_soft_size = 1.0
            except Exception: pass
            o = D.objects.get(nm) or D.objects.new(nm, ld)
            if o.name not in L.objects: L.objects.link(o)
            o.location = loc
    if env in ("dark_studio", "city_night"):
        for nm, loc, e, c in (("SS_KEY", (1.2, -1.5, 1.6), 120, (1, 0.92, 0.82)), ("SS_RIM", (-1.4, 1.2, 1.4), 90, (0.6, 0.75, 1.0))):
            ld = D.lights.get(nm) or D.lights.new(nm, "AREA"); ld.energy = e; ld.color = c; ld.size = 1.0
            o = D.objects.get(nm) or D.objects.new(nm, ld)
            if o.name not in L.objects: L.objects.link(o)
            o.location = loc; o.rotation_euler = (0, 0, 0)
            tr = o.constraints.get("aim") or o.constraints.new("TRACK_TO"); tr.name = "aim"; tr.target = hero_empty(); tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"

def block_canopy(L):
    gm = D.materials.get("SS_Canopy") or D.materials.new("SS_Canopy"); gm.use_nodes = True
    gt = gm.node_tree; gt.nodes.clear(); lk = gt.links.new
    go = gt.nodes.new("ShaderNodeOutputMaterial"); tr = gt.nodes.new("ShaderNodeBsdfTransparent")
    df = gt.nodes.new("ShaderNodeBsdfDiffuse"); df.inputs["Color"].default_value = (0.02, 0.04, 0.01, 1)
    mx = gt.nodes.new("ShaderNodeMixShader"); vn = gt.nodes.new("ShaderNodeTexVoronoi"); vn.inputs["Scale"].default_value = 7.0
    nz = gt.nodes.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 3.0; tc = gt.nodes.new("ShaderNodeTexCoord")
    lk(tc.outputs["Object"], vn.inputs["Vector"]); lk(tc.outputs["Object"], nz.inputs["Vector"])
    ad = gt.nodes.new("ShaderNodeMath"); ad.operation = "ADD"; lk(vn.outputs["Distance"], ad.inputs[0]); lk(nz.outputs["Fac"], ad.inputs[1])
    th = gt.nodes.new("ShaderNodeMath"); th.operation = "GREATER_THAN"; th.inputs[1].default_value = 0.78; lk(ad.outputs[0], th.inputs[0])
    lk(th.outputs[0], mx.inputs[0]); lk(df.outputs[0], mx.inputs[1]); lk(tr.outputs[0], mx.inputs[2]); lk(mx.outputs[0], go.inputs[0])
    gm.surface_render_method = "DITHERED"
    cp = D.objects.get("SS_CANOPY")
    if cp is None:
        me = D.meshes.new("SS_CANOPY"); me.from_pydata([(-5, -5, 0), (5, -5, 0), (5, 5, 0), (-5, 5, 0)], [], [(0, 1, 2, 3)])
        me.materials.append(gm); cp = D.objects.new("SS_CANOPY", me); L.objects.link(cp)
    cp.location = (0, 0, 2.4); cp.visible_camera = False; cp.visible_glossy = False
    cp.animation_data_clear()
    cp.keyframe_insert("location", frame=1); cp.location = (0.06, 0.03, 2.4)
    cp.keyframe_insert("location", frame=bpy.context.scene.frame_end); set_interp(cp, "LINEAR")

def pbr_material(name, maps, scale=1.0):
    m = D.materials.get(name) or D.materials.new(name); m.use_nodes = True
    nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    o = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], o.inputs[0])
    tc = nt.nodes.new("ShaderNodeTexCoord"); mp = nt.nodes.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (scale,) * 3
    lk(tc.outputs["Object"], mp.inputs["Vector"])
    for key, sock, cs in (("diff", "Base Color", "sRGB"), ("rough", "Roughness", "Non-Color"), ("nor", None, "Non-Color")):
        if key not in maps: continue
        ti = nt.nodes.new("ShaderNodeTexImage"); ti.image = D.images.load(maps[key], check_existing=True)
        try: ti.image.colorspace_settings.name = cs
        except Exception: pass
        lk(mp.outputs[0], ti.inputs[0])
        if sock: lk(ti.outputs[0], b.inputs[sock])
        else:
            nm = nt.nodes.new("ShaderNodeNormalMap"); lk(ti.outputs[0], nm.inputs["Color"]); lk(nm.outputs[0], b.inputs["Normal"])
    if "rough" not in maps: b.inputs["Roughness"].default_value = 0.8
    return m

def block_ground(maps=None, env="forest_floor", size=8.0, tex_scale=1.6, wet=False):
    E = coll("SS_ENV")
    g = D.objects.get("SS_GROUND")
    if g is None:
        import bmesh
        bm = bmesh.new(); bmesh.ops.create_grid(bm, x_segments=120, y_segments=120, size=size / 2)
        for v in bm.verts: v.co.z = 0.01 * math.sin(v.co.x * 3.1) * math.cos(v.co.y * 2.3)
        me = D.meshes.new("SS_GROUND"); bm.to_mesh(me); bm.free(); me.shade_smooth()
        g = D.objects.new("SS_GROUND", me); E.objects.link(g)
    if maps:
        m = pbr_material("SS_GroundMat", maps, tex_scale)
        if wet:                                    # wet night street: shiny reflections (rough * 0.3)
            nt = m.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
            ln = [l for l in nt.links if l.to_socket == b.inputs["Roughness"]]
            mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.inputs[1].default_value = 0.3
            if ln: nt.links.new(ln[0].from_socket, mul.inputs[0]); nt.links.remove(ln[0])
            else: mul.inputs[0].default_value = 0.8
            nt.links.new(mul.outputs[0], b.inputs["Roughness"])
    else:
        m = D.materials.get("SS_GroundMat") or D.materials.new("SS_GroundMat"); m.use_nodes = True
        col = {"desert": (0.6, 0.45, 0.28), "city_night": (0.04, 0.04, 0.045), "dark_studio": (0.02, 0.02, 0.022),
               "indoor_room": (0.35, 0.25, 0.17), "underwater": (0.5, 0.45, 0.32)}.get(env, (0.18, 0.12, 0.07))
        m.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (*col, 1)
    g.data.materials.clear(); g.data.materials.append(m)
    return g

def block_dust(count=600, box=((-1.5, -1.2, 0.02), (1.5, 1.2, 0.6))):
    name = "SS_Dust"
    if name in D.node_groups: D.node_groups.remove(D.node_groups[name])
    ng = D.node_groups.new(name, "GeometryNodeTree"); I = ng.interface
    I.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry"); I.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N = ng.nodes; lk = ng.links.new; go = N.new("NodeGroupOutput")
    pts = N.new("GeometryNodePoints"); pts.inputs["Count"].default_value = count
    rv = N.new("FunctionNodeRandomValue"); rv.data_type = "FLOAT_VECTOR"; rv.inputs["Min"].default_value = box[0]; rv.inputs["Max"].default_value = box[1]
    lk(rv.outputs[0], pts.inputs["Position"])
    st = N.new("GeometryNodeInputSceneTime"); pos = N.new("GeometryNodeInputPosition")
    mt = N.new("ShaderNodeMath"); mt.operation = "MULTIPLY"; mt.inputs[1].default_value = 0.0025; lk(st.outputs["Frame"], mt.inputs[0])
    cmb = N.new("ShaderNodeCombineXYZ"); lk(mt.outputs[0], cmb.inputs[0]); lk(mt.outputs[0], cmb.inputs[2])
    va = N.new("ShaderNodeVectorMath"); va.operation = "ADD"; lk(pos.outputs[0], va.inputs[0]); lk(cmb.outputs[0], va.inputs[1])
    nz = N.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 1.5; lk(va.outputs[0], nz.inputs["Vector"])
    sb = N.new("ShaderNodeVectorMath"); sb.operation = "SUBTRACT"; lk(nz.outputs["Color"], sb.inputs[0]); sb.inputs[1].default_value = (0.5, 0.5, 0.5)
    sc = N.new("ShaderNodeVectorMath"); sc.operation = "SCALE"; lk(sb.outputs[0], sc.inputs[0]); sc.inputs["Scale"].default_value = 0.12
    dr = N.new("ShaderNodeVectorMath"); dr.operation = "ADD"; lk(sc.outputs[0], dr.inputs[0]); lk(cmb.outputs[0], dr.inputs[1])
    sp = N.new("GeometryNodeSetPosition"); lk(pts.outputs[0], sp.inputs["Geometry"]); lk(dr.outputs[0], sp.inputs["Offset"])
    ico = N.new("GeometryNodeMeshIcoSphere"); ico.inputs["Radius"].default_value = 0.0008; ico.inputs["Subdivisions"].default_value = 1
    iop = N.new("GeometryNodeInstanceOnPoints"); lk(sp.outputs[0], iop.inputs["Points"]); lk(ico.outputs[0], iop.inputs["Instance"])
    mat = D.materials.get("SS_Dust") or D.materials.new("SS_Dust"); mat.use_nodes = True
    b = mat.node_tree.nodes["Principled BSDF"]; b.inputs["Emission Color"].default_value = (1, 0.82, 0.55, 1); b.inputs["Emission Strength"].default_value = 2.0; b.inputs["Alpha"].default_value = 0.55
    mat.surface_render_method = "BLENDED"
    sm = N.new("GeometryNodeSetMaterial"); sm.inputs["Material"].default_value = mat; lk(iop.outputs[0], sm.inputs["Geometry"]); lk(sm.outputs[0], go.inputs[0])
    me = D.meshes.get("SS_DUST") or D.meshes.new("SS_DUST")
    o = D.objects.get("SS_DUST") or D.objects.new("SS_DUST", me)
    if o.name not in coll("SS_ENV").objects: coll("SS_ENV").objects.link(o)
    for m in list(o.modifiers): o.modifiers.remove(m)
    o.modifiers.new("Dust", "NODES").node_group = ng

def hero_empty():
    o = D.objects.get("SS_HERO")
    if o is None:
        o = D.objects.new("SS_HERO", None); coll("SS_CAMERAS").objects.link(o); o.empty_display_size = 0.05
    return o

def import_model(path_info, size_m, name):
    """Import a downloaded model, scale its longest side to size_m, rest it on the ground at the origin."""
    if bpy.data.filepath: bpy.ops.wm.save_mainfile()     # crash safety before heavy imports
    before = set(D.objects)
    if path_info.get("blend"):
        with D.libraries.load(path_info["blend"], link=False) as (src, dst):
            dst.objects = [n for n in src.objects]
        for o in dst.objects:
            if o and o.type in ("MESH", "EMPTY", "ARMATURE", "CURVE"): bpy.context.scene.collection.objects.link(o)
    elif path_info.get("gltf"):
        bpy.ops.import_scene.gltf(filepath=path_info["gltf"])
    new = [o for o in D.objects if o not in before]
    if not new: return None
    C = coll("SS_ASSETS")
    root = D.objects.new("ROOT_" + slug(name), None); C.objects.link(root)
    for o in new:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
        if o.parent is None: o.parent = root
    bpy.context.view_layer.update()
    from mathutils import Vector
    pts = [o.matrix_world @ Vector(c) for o in new if o.type == "MESH" for c in o.bound_box]
    if pts:
        mn = Vector([min(p[i] for p in pts) for i in range(3)]); mx = Vector([max(p[i] for p in pts) for i in range(3)])
        longest = max(mx - mn) or 1.0
        k = size_m / longest
        root.scale = (k, k, k); bpy.context.view_layer.update()
        ctr = (mn + mx) / 2
        root.location = (-ctr.x * k, -ctr.y * k, -mn.z * k)
    return root

# ---- cameras (Copy Location to subject + Track To, horizon always level) ----

CAM_PRESETS = {  # lens, fstop, start offset, end offset  (offsets in subject-size units)
    "macro_push":  (100, 4.0, (0.9, -1.6, 0.35), (0.6, -1.1, 0.25)),
    "macro_orbit": (100, 4.0, None, None),
    "side_track":  (60, 4.0, (-0.2, -2.6, 0.45), (0.2, -2.4, 0.4)),
    "low_track":   (40, 4.0, (0.6, -2.2, -0.05), (0.3, -2.0, -0.04)),
    "focus_pull":  (50, 2.0, (-1.5, -1.2, 0.2), (-1.4, -1.15, 0.22)),
    "pull_back":   (35, 5.6, (0.4, -1.0, 0.3), (1.2, -4.5, 1.6)),
    "top_down":    (50, 5.6, (0.0, -0.3, 3.0), (0.0, -0.25, 2.4)),
    "whip_in":     (35, 4.0, (2.5, -3.0, 0.8), (0.8, -1.4, 0.3)),
}

def make_camera(name, kind, f0, f1, subject, size):
    cd = D.cameras.get(name) or D.cameras.new(name)
    o = D.objects.get(name)
    if o is None: o = D.objects.new(name, cd); coll("SS_CAMERAS").objects.link(o)
    o.animation_data_clear(); o.constraints.clear()
    lens, fstop, a, b = CAM_PRESETS.get(kind, CAM_PRESETS["side_track"])
    cd.lens = lens; cd.sensor_width = 36; cd.sensor_fit = "AUTO"; cd.clip_start = 0.002; cd.clip_end = 200
    cd.dof.use_dof = True; cd.dof.aperture_fstop = fstop; cd.dof.focus_object = subject
    cl = o.constraints.new("COPY_LOCATION"); cl.target = subject; cl.use_offset = True
    sz = max(size, 0.05)
    if kind == "macro_orbit":
        for i in range(9):
            t = i / 8; f = int(f0 + (f1 - f0) * t)
            az = math.radians(-150 + 110 * t); el = math.radians(8 + 14 * t); r = 1.7 * sz
            o.location = (r * math.cos(az) * math.cos(el), r * math.sin(az) * math.cos(el), r * math.sin(el))
            o.keyframe_insert("location", frame=f)
        set_interp(o, "LINEAR")
    else:
        for f, v in ((f0, a), (f1, b)):
            o.location = tuple(x * sz for x in v); o.keyframe_insert("location", frame=f)
        set_interp(o, "BEZIER")
    tr = o.constraints.new("TRACK_TO"); tr.target = subject; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
    if kind == "focus_pull":
        cd.dof.focus_object = None
        cd.dof.focus_distance = 0.6 * sz; cd.dof.keyframe_insert("focus_distance", frame=f0 + 2)
        cd.dof.focus_distance = 2.0 * sz; cd.dof.keyframe_insert("focus_distance", frame=int((f0 + f1) / 2))
    return o

def block_compositor():
    s = bpy.context.scene
    try:
        ng = D.node_groups.get("SS_Comp") or D.node_groups.new("SS_Comp", "CompositorNodeTree")
        s.compositing_node_group = ng
    except Exception:
        s.use_nodes = True; ng = s.node_tree
    N = ng.nodes; N.clear(); lk = ng.links.new
    if hasattr(ng, "interface") and not any(getattr(i, "in_out", None) == "OUTPUT" for i in ng.interface.items_tree):
        ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    rl = N.new("CompositorNodeRLayers")
    try: out = N.new("NodeGroupOutput")
    except Exception: out = N.new("CompositorNodeComposite")
    gl = N.new("CompositorNodeGlare")
    for k, v in (("Threshold", 1.5), ("Strength", 0.22)):          # glow only on real highlights (no milky haze)
        try: gl.inputs[k].default_value = v
        except Exception: pass
    lk(rl.outputs["Image"], gl.inputs["Image"])
    cb = N.new("CompositorNodeColorBalance")
    rg = [i for i in cb.inputs if i.type == "RGBA" and i.name in ("Lift", "Gain")]
    if len(rg) >= 2: rg[0].default_value = (1.0, 0.975, 1.01, 1); rg[1].default_value = (1.05, 1.01, 0.93, 1)
    hs = N.new("CompositorNodeHueSat")
    try: hs.inputs["Saturation"].default_value = 1.1
    except Exception: pass
    lk(gl.outputs[0], cb.inputs["Image"]); lk(cb.outputs[0], hs.inputs["Image"]); lk(hs.outputs[0], out.inputs[0])
    s.render.use_compositing = True

def sfx_track(frames, events, fps=30, SR=48000):
    """Procedural SFX per FX event: (frame, kind, length_frames)."""
    import numpy as np
    N = int(SR * frames / fps); buf = np.zeros(N); rng = np.random.default_rng(11)
    def sm(x, k): k = max(1, int(k)); return np.convolve(x, np.ones(k) / k, mode="same")
    def add(i0, sig, g):
        i0 = max(0, i0); e = min(N, i0 + len(sig))
        if e > i0: buf[i0:e] += sig[:e - i0] * g
    for f, kind, ln in events:
        i0 = int((f - 1) / fps * SR); n = int(max(ln, 6) / fps * SR); tt = np.arange(n) / SR
        env_ = np.clip(tt / 0.02, 0, 1) * np.clip((n / SR - tt) / 0.15, 0, 1)
        if kind == "sparks":
            x = np.zeros(n)
            for _ in range(int(40 * n / SR) + 8):
                k = int(rng.uniform(0, n - 200)); x[k:k + 120] += rng.standard_normal(120) * np.exp(-np.arange(120) / 25)
            add(i0, x * env_, 0.5)
        elif kind == "flash":
            b = int(1.6 * SR); bt = np.arange(b) / SR
            boom = np.sin(2 * np.pi * (60 - 25 * bt) * bt) * np.exp(-bt / 0.5) + sm(rng.standard_normal(b), 6) * np.exp(-bt / 0.12)
            add(i0, boom, 0.9)
        elif kind in ("smoke", "mist"):
            hp = rng.standard_normal(n) - sm(rng.standard_normal(n), 3 if kind == "mist" else 12)
            add(i0, hp * env_, 0.18 if kind == "mist" else 0.12)
        elif kind == "drops":
            for _ in range(int(6 * n / SR) + 3):
                k = int(rng.uniform(0, max(1, n - 4000))); d = np.arange(4000) / SR; fr = rng.uniform(900, 1800)
                add(i0 + k, np.sin(2 * np.pi * fr * (1 + 2 * d) * d) * np.exp(-d / 0.03), 0.25)
        elif kind == "shake":
            add(i0, sm(rng.standard_normal(n), 60) * np.exp(-tt / 0.4) * 3.0, 0.6)
        elif kind in ("slither", "shed"):
            add(i0, sm(rng.standard_normal(n), 8) * (0.5 + 0.5 * np.sin(2 * np.pi * 1.3 * tt)) ** 2 * env_, 0.22)
        elif kind == "lightning":
            b = int(2.2 * SR); bt = np.arange(b) / SR
            crack = sm(rng.standard_normal(b), 2) * np.exp(-bt / 0.05)
            roll = sm(rng.standard_normal(b), 90) * np.exp(-bt / 0.8) * 6.0 + np.sin(2 * np.pi * (45 - 15 * bt) * bt) * np.exp(-bt / 0.7)
            add(i0, crack * 1.2 + roll, 1.0)
        elif kind == "rain":
            add(i0, (rng.standard_normal(n) - sm(rng.standard_normal(n), 4)) * env_, 0.08)
        elif kind == "sleep":                       # quiet room: soft clock tick
            for k in range(0, n, int(SR * 0.5)):
                d = np.arange(600) / SR; add(i0 + k, rng.standard_normal(600) * np.exp(-d / 0.002), 0.12)
        elif kind in ("pain", "ouch"):                        # heavy heartbeat thump-thump + low hit
            for k0 in (0, int(0.28 * SR), int(0.9 * SR), int(1.18 * SR)):
                b = int(0.35 * SR); bt = np.arange(b) / SR
                add(i0 + k0, np.sin(2 * np.pi * (55 - 20 * bt) * bt) * np.exp(-bt / 0.09), 1.0)
        elif kind == "zoomin":                      # rising whoosh into the body
            w = sm(rng.standard_normal(n), 40) * 4.0; ramp = (tt / max(tt[-1], 1e-6)) ** 2
            add(i0, w * ramp * env_, 0.5)
        elif kind == "burst":                       # wet little pops
            for k0 in range(10):
                j0 = int(rng.uniform(0, max(1, n - 3000))); bl_ = np.arange(2400) / SR
                add(i0 + j0, rng.standard_normal(2400) * np.exp(-bl_ / 0.012) * np.sin(2 * np.pi * 180 * bl_), 0.35)
        elif kind == "glow":
            add(i0, np.sin(2 * np.pi * 110 * tt) * 0.3 * env_ + sm(rng.standard_normal(n), 30) * env_ * 0.3, 0.3)
        elif kind == "xray":
            sw = np.sin(2 * np.pi * (300 + 900 * tt / max(tt[-1], 1e-3)) * tt) * np.exp(-tt / 0.5)
            add(i0, sw, 0.12)
    return buf

def block_sound(frames, cuts, env, fps=30, events=None, scene=None):
    """Ambience + whoosh at every cut + rising tension bed + final hit + FX sfx. Writes WAVs and adds them to the sequencer."""
    import numpy as np
    SR = 48000; N = int(SR * frames / fps); t = np.arange(N) / SR; rng = np.random.default_rng(7)
    def sm(x, k): k = max(1, int(k)); return np.convolve(x, np.ones(k) / k, mode="same")
    def at(f): return int((f - 1) / fps * SR)
    def add(buf, i0, sig, g):
        i0 = max(0, i0); e = min(len(buf), i0 + len(sig)); buf[i0:e] += sig[:e - i0] * g
    amb = sm(rng.standard_normal(N), 400) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.07 * t))
    if env == "forest_floor":
        for _ in range(8):
            n = int(0.3 * SR); tt = np.arange(n) / SR; f0 = rng.uniform(2600, 4200)
            add(amb, int(rng.uniform(0.5, frames / fps - 1) * SR), np.sin(2 * np.pi * (f0 + 1500 * np.sin(2 * np.pi * 9 * tt)) * tt) * np.exp(-tt / 0.12), 0.06)
    if env == "city_night": amb += sm(rng.standard_normal(N), 40) * 0.15
    mus = np.zeros(N); tens = np.clip(t / (frames / fps * 0.75), 0, 1)
    mus += (np.sin(2 * np.pi * 55 * t) + 0.5 * np.sin(2 * np.pi * 82.4 * t)) * (0.3 + 0.5 * tens) * 0.5
    mus += np.sin(2 * np.pi * 48 * t) * np.exp(-((t * 1.6) % 1.0) * 7) * np.clip((t - 3) / 3, 0, 1) * 0.5
    for f in cuts[1:]:
        n = int(0.45 * SR); w = sm(rng.standard_normal(n), 30) * np.linspace(0, 1, n) ** 2
        add(mus, at(f) - n + int(0.05 * SR), w, 0.35)
    n = int(1.0 * SR); ht = np.arange(n) / SR
    add(mus, at(frames - 4), np.sin(2 * np.pi * 65 * ht) * np.exp(-ht / 0.35) + sm(rng.standard_normal(n), 8) * np.exp(-ht / 0.06) * 0.6, 0.9)
    d = os.path.join(project_dir(), "audio"); os.makedirs(d, exist_ok=True)
    s = scene or bpy.context.scene; sed = s.sequence_editor_create()
    strips = sed.strips if hasattr(sed, "strips") else sed.sequences
    for st in list(strips):
        if st.name.startswith("SS_"): strips.remove(st)
    tracks = [("SS_ambience", amb, 0.35, 0.6), ("SS_music", mus, 0.7, 0.8)]
    if events:
        tracks.append(("SS_sfx", sfx_track(frames, events, fps, SR), 0.8, 0.9))
    for ch, (nm, x, peak, vol) in enumerate(tracks, start=1):
        if not np.any(x): continue
        x = x / (np.max(np.abs(x)) + 1e-9) * peak; p = os.path.join(d, nm + ".wav")
        with wave.open(p, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((x * 32767).astype(np.int16).tobytes())
        st = strips.new_sound(nm, p, ch, 1); st.volume = vol

# ---------------- VOICEOVER: free offline neural TTS (Piper, MIT) -> one clip per sentence, fitted to its shots ----------------
PIPER_ZIP = "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip"
PIPER_VOICE = ("https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/high/", "en_US-ryan-high")

def tts_dir():
    # a plain user folder: the Store build of Blender virtualises AppData, and Windows can't load piper's DLLs from there
    d = os.path.join(os.path.expanduser("~"), "ShortsStudio", "tts"); os.makedirs(d, exist_ok=True); return d

def ensure_piper():
    d = tts_dir(); exe = os.path.join(d, "piper", "piper.exe"); model = os.path.join(d, PIPER_VOICE[1] + ".onnx")
    def get(u):
        req = urllib.request.Request(u, headers={"User-Agent": "ShortsStudio"})
        with urllib.request.urlopen(req, timeout=180) as r: return r.read()
    if not os.path.exists(exe):
        zipfile.ZipFile(io.BytesIO(get(PIPER_ZIP))).extractall(d)
    for ext in (".onnx", ".onnx.json"):
        p = os.path.join(d, PIPER_VOICE[1] + ext)
        if not os.path.exists(p) or os.path.getsize(p) < 1000: open(p, "wb").write(get(PIPER_VOICE[0] + PIPER_VOICE[1] + ext))
    return exe, model

def tts_say(text, path, length_scale=0.92):
    import subprocess
    exe, model = ensure_piper()
    r = subprocess.run([exe, "--model", model, "--output_file", path, "--length_scale", "%.3f" % length_scale, "--sentence_silence", "0.05"],
                       input=text.encode("utf-8"), capture_output=True, timeout=120, cwd=os.path.dirname(exe),
                       creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0x08000000))
    if r.returncode != 0 or not os.path.exists(path): raise RuntimeError("piper failed %s %s" % (r.returncode, r.stderr[-200:]))
    with wave.open(path) as w: return w.getnframes() / float(w.getframerate())

VO_SCENE = {"wheelie": "rider pops a wheelie past camera", "ride": "rides slowly along the park path", "crouch": "crouches over the handlebars",
            "pull": "blue arrows: push pedal + pull bars", "lift": "close-up: front wheel lifts", "balance": "green balance line + yellow weight dot",
            "xbalance": "wide: holding the balance point", "hold": "from behind, pedaling on one wheel", "danger": "dot slides back, line turns RED, bike tips",
            "brake": "close-up: brake lever glows red", "land": "front wheel comes down", "sleep": "he is asleep in bed", "pain": "his face: sudden pain",
            "grab": "hand grabs the spot", "zoomin": "camera dives into the body", "touch": "hand slides along", "ouch": "he pulls his hand back",
            "transfuse": "foreign cells pour in", "antibodies": "Y-shaped antibodies latch on", "clump": "cells glue into a clump", "burst": "cells burst"}

def _vo_lines(shots, sf, fps):
    lines = []                                                       # [text, f0, f_next, fx]
    for i, sh in enumerate(shots):
        txt = TAG_RE.sub("", sh.get("narration") or "").strip()
        if not txt: continue
        if lines and txt[:1].islower(): lines[-1][0] += " " + txt; continue
        lines.append([txt, sf[i][0], None, sf[i][2]])
    for k, ln in enumerate(lines): ln[2] = lines[k + 1][1] if k + 1 < len(lines) else sf[-1][1] + 1
    return lines

def write_voiceover_text(shots, sf, fps):
    """voiceover.txt (project folder) + SS_VOICEOVER text block: each line with its exact start/end time, length,
    a words-per-second pace hint and what is on screen, so a recorded voice lands on the animation."""
    lines = _vo_lines(shots, sf, fps)
    out = ["VOICEOVER - %s" % (S().project_name or "Short"), "Har line apne time pe shuru karo. (sec = video ka time)", ""]
    for k, (txt, f0, f1, fx) in enumerate(lines):
        a, b = (f0 - 1) / fps, (f1 - 1) / fps; w = len(txt.split())
        scene_ = next((VO_SCENE[x] for x in fx if x in VO_SCENE), "")
        out.append("%2d) %5.1fs - %5.1fs  (%.1fs, %d words)%s" % (k + 1, a, b, b - a, w, "   [" + scene_ + "]" if scene_ else ""))
        out.append("    " + txt); out.append("")
    out.append("Poora text ek saath:"); out.append(" ".join(l[0] for l in lines))
    body = "\n".join(out)
    with open(os.path.join(project_dir(), "voiceover.txt"), "w", encoding="utf-8") as f: f.write(body)
    text_block("SS_VOICEOVER", body)
    return body

def block_voiceover(shots, sf, fps, scenes):
    """Speak every sentence and drop it on the timeline where its shot starts. A line that is longer than its shots
    is re-spoken a bit faster so voice and animation stay in sync. Music ducks under the voice."""
    lines = []                                                       # (text, f0, f_next)
    for i, sh in enumerate(shots):
        txt = TAG_RE.sub("", sh.get("narration") or "").strip()
        if not txt: continue
        cont = lines and txt[:1].islower()                           # continuation chunk of the same sentence
        if cont: lines[-1][0] += " " + txt
        else: lines.append([txt, sf[i][0], None])
    for k, ln in enumerate(lines): ln[2] = lines[k + 1][1] if k + 1 < len(lines) else sf[-1][1] + 1
    d = os.path.join(project_dir(), "audio", "voiceover"); os.makedirs(d, exist_ok=True)
    clips = []
    for k, (txt, f0, f1) in enumerate(lines):
        p = os.path.join(d, "vo_%02d.wav" % k); win = (f1 - f0 - 4) / fps
        ls = 0.92; dur = tts_say(txt, p, ls)
        if dur > win * 0.96:
            ls = max(0.68, ls * win * 0.94 / dur); dur = tts_say(txt, p, ls)
        clips.append((p, f0 + 2, dur))
    for sc in scenes:
        sed = sc.sequence_editor_create(); strips = sed.strips if hasattr(sed, "strips") else sed.sequences
        for st in list(strips):
            if st.name.startswith("SS_vo_"): strips.remove(st)
        for k, (p, f, dur) in enumerate(clips):
            st = strips.new_sound("SS_vo_%02d" % k, p, 12 + (k % 2), f); st.volume = 1.0
        mu = strips.get("SS_music") if hasattr(strips, "get") else None
        if mu: mu.volume = 0.32                                      # music sits under the voice
        am = strips.get("SS_ambience") if hasattr(strips, "get") else None
        if am: am.volume = 0.3
    txtp = os.path.join(project_dir(), "voiceover.txt")
    with open(txtp, "w", encoding="utf-8") as f:
        for k, (txt, f0, f1) in enumerate(lines): f.write("%5.1fs  %s\n" % ((f0 - 1) / fps, txt))
    return len(clips)

# --------------------------------------------------------------------------------------
# 4) NO-AI TEMPLATES: your script -> shot plan (cameras, timing, FX) automatically
# --------------------------------------------------------------------------------------

TEMPLATES = {
    "how_it_works":    dict(label="How does X work (snake style)", env="forest_floor", hook="macro_push",
                            cams=["side_track", "focus_pull", "macro_push", "low_track", "macro_orbit", "top_down"],
                            end="pull_back", xray_mid=False),
    "what_happens_if": dict(label="What happens if (diesel style)", env="indoor_room", hook="whip_in",
                            cams=["macro_push", "side_track", "low_track", "macro_orbit", "top_down", "focus_pull"],
                            end="pull_back", xray_mid=True),
    "animal_life":     dict(label="Animal / nature", env="forest_floor", hook="low_track",
                            cams=["side_track", "macro_push", "low_track", "focus_pull", "macro_orbit"],
                            end="pull_back", xray_mid=False),
    "inside_body":     dict(label="Inside the body / object (X-ray heavy)", env="dark_studio", hook="macro_push",
                            cams=["macro_orbit", "focus_pull", "side_track", "macro_push"],
                            end="pull_back", xray_mid=True),
    "machine":         dict(label="Machine / engine close-up", env="dark_studio", hook="whip_in",
                            cams=["macro_orbit", "macro_push", "side_track", "top_down", "low_track"],
                            end="pull_back", xray_mid=True),
}

ENV_ASSETS = {  # (hdri search, ground texture search) on Poly Haven, CC0
    "forest_floor": ("forest", "forest leaves ground"), "desert": ("desert", "sand"),
    "city_night": ("night street", "asphalt"), "dark_studio": ("studio", "concrete floor"), "blood_vessel": ("", ""), "skin_section": ("", ""),
    "indoor_room": ("garage", "concrete floor"), "underwater": ("lake", "sand"), "sunny_street": ("partly cloudy", "asphalt"), "valley": ("mountain sunset", "grass"), "space": ("", ""),
}

FX_LIST = ["xray", "sparks", "smoke", "mist", "drops", "flash", "shake", "glow", "slither", "shed", "punch", "lightning", "rain",
           "drive", "stop", "cut", "squeeze", "platelets", "fibrin", "trap", "breakoff", "sleep", "pain", "grab", "zoomin",
           "touch", "ouch", "splinter_in", "tweezers", "germs", "immune", "swell", "pus", "push", "popout", "heal",
           "transfuse", "antibodies", "clump", "burst"]
HOOK_FX = ("sleep", "pain", "grab", "zoomin", "touch", "ouch")
PROCEDURAL = {"red blood cell": "rbc", "blood cell": "rbc", "erythrocyte": "rbc", "rbc": "rbc", "platelet": "platelet",
              "mpfb": "human", "makehuman": "human", "splinter": "splinter", "mixamo": "mixamo"}

def procedural_kind(search):
    s = (search or "").lower()
    for k, v in PROCEDURAL.items():
        if k in s: return v
    return None
FX_WORDS = {
    "xray":    ["inside", "x-ray", "xray", "internal", "beneath", "under the skin", "cross section", "cross-section",
                "cylinder", "chamber", "organ", "andar"],
    "sparks":  ["spark", "ignit", "electric", "short circuit", "weld", "chingari"],
    "smoke":   ["smoke", "burn", "exhaust", "soot", "dhuan", "dhuaan"],
    "mist":    ["spray", "mist", "vapor", "vapour", "steam", "fog", "inject", "atomi"],
    "drops":   ["drip", "drop", "pour", "liquid", "leak", "fuel", "water", "oil", "blood"],
    "flash":   ["explod", "explosion", "bang", "blast", "boom", "dhamaka", "fire"],
    "shake":   ["shake", "shaking", "knock", "crash", "vibrat", "rattl", "impact", "slam", "jolt"],
    "glow":    ["glow", "heat", "hot", "red-hot", "light up"],
    "slither": ["slither", "crawl", "glide", "wriggl", "rub", "rubs", "rubbing", "slide"],
    "shed":    ["shed", "peel", "old skin", "molt", "moult", "ecdysis"],
    "lightning": ["lightning", "thunderbolt", "bolt", "struck", "zap", "bijli"],
    "rain":    ["rain", "storm", "downpour", "baarish"],
    "cut":     ["cut", "wound", "torn", "tear", "injur", "bleed"],
    "squeeze": ["squeez", "constrict", "tighten", "narrow", "clamp"],
    "platelets": ["platelet"],
    "fibrin":  ["fibrin", "thread", "mesh", "net", "web", "strand"],
    "trap":    ["trap", "caught", "stuck", "tangle"],
    "breakoff": ["breaks off", "break off", "broke off", "piece of", "a piece", "embol"],
    "drive":   ["driving", "drives", "drive", "speeding", "cruising", "on the highway", "chal rahi"],
    "stop":    ["stops", "stopped", "stall", "stalls", "brake", "brakes", "halt", "pull over", "ruk"],
}

SCRIPT_HELP = """# SHORTS STUDIO SCRIPT  (# wali lines ignore hoti hain)
# Upar ki lines setting hain, neeche apni voiceover script likho. Har sentence = ek shot.
TOPIC: How does a snake shed its skin?
TEMPLATE: how_it_works
HERO: realistic snake | 1.3
PROP: fallen tree log | 1.6
# INSIDE: snake skeleton | 1.3        <- sirf X-ray shot mein dikhega
# ENV: forest_floor                   <- khali chhodo toh template wala (blood_vessel = body ke andar)
# HOOK: sleep_pain | leg              <- insaan wala hook: so raha -> dard -> haath rakhta -> camera body ke andar
# ACTOR: mpfb man | 1.78              <- free MakeHuman insaan (woman / old man / indian man bhi likh sakte ho)
#   real human motion (free CMU mocap, auto-download) on a hook shot: {fx:mocap_scared} mocap_crying mocap_fall mocap_hurt_stomach mocap_limp ...
#   hook fx: {fx:sleep} {fx:pain} {fx:grab} {fx:zoomin}   body fx: {fx:cut} {fx:squeeze} {fx:platelets} {fx:fibrin} {fx:trap}
# Tags (optional, sentence mein kahin bhi):  {cam:low_track}  {fx:sparks,shake}  {t:2.5}
#   cameras: macro_push macro_orbit side_track low_track focus_pull pull_back top_down whip_in
#   fx: xray sparks smoke mist drops flash shake glow slither shed punch
# FX khud bhi pakde jaate hain words se (spray->mist, explode->flash, inside->xray, shed->shed ...)
# NAYA (2.25):  STYLE: long_take | cuts     MOOD: night | warm | science | day
#   CROWD: 8 | cheer      SET: living_room | kitchen | classroom | hospital | stadium | trench      SPACE: earth | moon | mars | sun | reentry
#   fx: fire pour debris confetti glowdots arrows   haath: hand_point hand_grab hand_pinch hand_hold hand_fist hand_write
#   do log saath: shake_hands pull_up pass_object pull_arm      {take:new} = yahan hard cut (long take me)

When a snake's skin gets too tight, it doesn't tear it off. It rubs its nose on something rough.
The old skin splits right at the lips. Then the snake slowly crawls forward.
Inside, a thin layer of fluid separates the old skin from the new one.
The skin peels back inside out, like pulling off a sock.
Even the clear scale over its eyes comes off.
And the snake leaves behind a perfect ghost of itself.
"""

TAG_RE = re.compile(r"\{([^}]*)\}")

def _num(v, default):
    try: return float(v)
    except Exception: return default

def parse_script(text, p):
    meta = {"topic": p.topic, "template": p.template, "env": "", "hero": None, "props": [], "inside": [], "title": "",
            "hook": None, "actor": None, "style": "", "mood": "", "crowd": None, "set": "", "space": ""}
    body = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"): continue
        m = re.match(r"^(TOPIC|TEMPLATE|ENV|HERO|PROP|INSIDE|TITLE|HOOK|ACTOR|STYLE|MOOD|CROWD|SET|SPACE)\s*:\s*(.*)$", line, re.I)
        if m:
            k, v = m.group(1).upper(), m.group(2).strip()
            if k == "TOPIC": meta["topic"] = v
            elif k == "STYLE": meta["style"] = "long_take" if re.search(r"long|take|lambi", v, re.I) else ("cuts" if v else "")
            elif k == "MOOD": meta["mood"] = v.lower() if v.lower() in MOODS else ""
            elif k == "CROWD":
                parts = [x.strip() for x in v.split("|")]
                meta["crowd"] = {"n": int(_num(parts[0], 6)) if parts and parts[0] else 6, "action": parts[1] if len(parts) > 1 else "cheer"}
            elif k == "SET": meta["set"] = v.lower() if v.lower() in SETS else ""
            elif k == "SPACE": meta["space"] = v.lower() if v.lower() in SPACE_KINDS else ""
            elif k == "TEMPLATE": meta["template"] = v if v in TEMPLATES else meta["template"]
            elif k == "ENV": meta["env"] = v if v in ENVS else ""
            elif k == "TITLE": meta["title"] = v
            elif k == "HOOK" and v:
                parts = [x.strip().lower() for x in v.split("|")]
                meta["hook"] = {"type": parts[0] or "sleep_pain", "part": parts[1] if len(parts) > 1 and parts[1] else "leg"}
            elif k == "ACTOR" and v:
                parts = [x.strip() for x in v.split("|")]
                meta["actor"] = {"search": parts[0], "size": _num(parts[1], 1.8) if len(parts) > 1 else 1.8}
            elif v:
                parts = [x.strip() for x in v.split("|")]
                item = {"search": parts[0], "size": _num(parts[1], 1.0) if len(parts) > 1 else 1.0}
                if k == "HERO": meta["hero"] = item
                elif k == "PROP": meta["props"].append(item)
                else: meta["inside"].append(item)
            continue
        body.append(line)
    return meta, body

def _words(s): return len(TAG_RE.sub("", s).split())

SHOT_WORDS = 6     # Zack pacing: a new shot every ~1.5-2.2 s of narration
WEAK_END = {"a", "an", "the", "its", "of", "from", "to", "over", "in", "on", "at", "and", "his", "her", "their",
            "your", "my", "with", "into", "like", "by", "for", "that", "this", "is", "was", "it"}

def _split_long(s, maxw=SHOT_WORDS):
    if _words(s) <= maxw + 1: return [s]
    tags = TAG_RE.findall(s)
    if tags:                       # a sentence's tags fire at its FIRST chunk; other chunks get no auto-FX
        parts = _split_long(re.sub(r"\s+", " ", TAG_RE.sub("", s)).strip(), maxw)
        has_fx = any(t.strip().lower().startswith("fx") or ":" not in t for t in tags)
        parts[0] = parts[0] + " " + " ".join("{%s}" % t for t in tags)
        return [parts[0]] + [q + (" {fx:}" if has_fx else "") for q in parts[1:]]
    out, buf = [], ""
    for c in re.split(r"(?<=[,;:])\s+", s):
        if buf and _words(buf) >= 3 and _words(buf + " " + c) > maxw: out.append(buf); buf = c
        else: buf = (buf + " " + c).strip()
    if buf: out.append(buf)
    res = []
    for b in out:
        w = b.split()
        while sum(1 for x in w if not x.startswith("{")) > maxw + 1:
            k = maxw if len(w) - maxw >= 3 else max(3, len(w) - 3)
            while k > 3 and w[k - 1].lower().strip(",.") in WEAK_END: k -= 1     # never cut after "a / the / its ..."
            res.append(" ".join(w[:k])); w = w[k:]
        res.append(" ".join(w))
    if len(res) > 1 and _words(res[-1]) < 3:
        last = res.pop(); res[-1] = res[-1] + " " + last
    return res

def split_sentences(lines):
    """Per line: sentence ends at . ! ?  A {tag} right after a sentence belongs to that sentence;
    a {tag} at the very start of a line belongs to the first sentence of that line."""
    if isinstance(lines, str): lines = [lines]
    out = []
    for line in lines:
        frags = [f.strip() for f in re.split(r"(?<=[.!?\u2026])\s+(?=\S)", line) if f.strip()]
        sents = []
        for j, f in enumerate(frags):
            lead = re.match(r"^((?:\{[^}]*\}\s*)+)(.*)$", f)
            if lead and j > 0 and sents:
                sents[-1] = sents[-1] + " " + lead.group(1).strip(); f = lead.group(2).strip()
            if not f: continue
            if _words(f) == 0 and sents: sents[-1] += " " + f; continue
            sents.append(f)
        for s in sents:
            if _words(s) == 0:
                if out: out[-1] += " " + s
                continue
            out += _split_long(s)
    return out

def detect_fx(text):
    low = text.lower()
    def hit(w):   # short words must match whole ("rub" != "rubber"), long ones may be prefixes ("explod" -> exploded)
        return re.search(r"\b" + re.escape(w) + (r"\b" if len(w) <= 4 else ""), low)
    return [fx for fx, words in FX_WORDS.items() if any(hit(w) for w in words)]

def make_titles(topic, given=""):
    t = re.sub(r"\s+", " ", topic or "").strip().rstrip("?.! ")
    if not t: t = "This"
    T = t[:1].upper() + t[1:]; lc = t[:1].lower() + t[1:]
    ever = ["Ever Wondered " + lc + "?"] if lc.startswith(("what happens", "what if")) else []
    opts = ([given] if given else []) + [T + "?"] + ever + ["Watch This: " + T + "?",
                                          T + "? \U0001F92F", "Nobody Tells You This: " + T + "?"]
    out = []
    for o in opts:
        o = o.strip()
        if len(o) > 60: continue
        if o and o not in out: out.append(o)
    return (out or [T[:59] + "?"])[:5]

def plan_from_script(text, p):
    meta, body = parse_script(text, p)
    tpl = TEMPLATES.get(meta["template"]) or TEMPLATES["how_it_works"]
    sents = split_sentences(body)
    if not sents: raise RuntimeError("Script khali hai - SS_SCRIPT mein voiceover likho")
    hero = meta["hero"] or ({"search": p.hero_search.strip(), "size": p.hero_size} if p.hero_search.strip() else None)
    shots, t, prev, cyc = [], 0.0, None, 0
    for i, s in enumerate(sents):
        tags = {}
        for tg in TAG_RE.findall(s):
            for part in tg.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1); tags[k.strip().lower()] = v.strip()
                elif part.strip():
                    tags["fx"] = (tags.get("fx", "") + "," + part.strip()).strip(",")
        clean = TAG_RE.sub("", s).strip()
        dur = _num(tags.get("t"), None) or max(1.2, len(clean.split()) / 2.8)
        fx = [x.strip().lower() for x in tags["fx"].split(",")] if "fx" in tags else detect_fx(clean)
        fx = [x for x in fx if x in FX_LIST]
        cam = tags.get("cam"); move = cam if cam in CAM_MOVES else None
        if cam not in CAM_PRESETS:
            if i == 0: cam = tpl["hook"]
            elif i == len(sents) - 1 and len(sents) > 2: cam = tpl["end"]
            elif "xray" in fx: cam = "macro_orbit" if prev != "macro_orbit" else "focus_pull"
            else:
                cam = tpl["cams"][cyc % len(tpl["cams"])]; cyc += 1
                if cam == prev: cam = tpl["cams"][cyc % len(tpl["cams"])]; cyc += 1
        if shots and any(x in HOOK_FX for x in shots[-1]["fx"]) and not fx and clean[:1].islower():
            shots[-1]["end"] = round(t + dur, 2); shots[-1]["narration"] += " " + clean; shots[-1]["action"] = shots[-1]["narration"]
            t += dur; continue                       # keep the rest of a hook sentence on the same (human) shot
        shots.append({"start": round(t, 2), "end": round(t + dur, 2), "camera": cam,
                      "subject": hero["search"] if hero else "", "action": clean, "narration": clean, "fx": fx,
                      "newtake": str(tags.get("take", "")).lower() in ("new", "cut", "naya"), "move": move})
        t += dur; prev = cam
    if tpl.get("xray_mid") and len(shots) >= 4 and not any("xray" in sh["fx"] for sh in shots):
        mid = shots[len(shots) // 2]; mid["fx"].append("xray"); mid["camera"] = "macro_orbit"
    hook = meta.get("hook")
    if hook:                                     # human hook: sleep -> pain -> grab -> zoom into the body
        if not any(x in HOOK_FX for sh in shots for x in sh["fx"]):
            seq = ("touch", "ouch", "zoomin") if hook.get("type") == "touch_pain" else ("sleep", "pain", "grab", "zoomin")
            for j, x in enumerate(seq):
                if j < len(shots) - 2: shots[j]["fx"] = [x]
        for sh in shots:
            if "pain" in sh["fx"] or "ouch" in sh["fx"]:
                for x in ("shake", "punch"):
                    if x not in sh["fx"]: sh["fx"].append(x)
            if any(x in HOOK_FX for x in sh["fx"]): sh["camera"] = "hook"
    elif "punch" not in shots[0]["fx"]: shots[0]["fx"].append("punch")          # Zack-style snap zoom on the hook
    env = "space" if meta.get("space") else (meta["env"] or ("indoor_room" if meta.get("set") in ("living_room", "kitchen", "classroom", "hospital") else tpl["env"]))
    hq, tq = ENV_ASSETS.get(env, ENV_ASSETS["forest_floor"])
    subjects = []
    if hero: subjects.append({"name": hero["search"], "search": hero["search"], "kind": "model", "size_m": hero["size"], "role": "hero"})
    for it in meta["props"]: subjects.append({"name": it["search"], "search": it["search"], "kind": "model", "size_m": it["size"], "role": "prop"})
    for it in meta["inside"]: subjects.append({"name": it["search"], "search": it["search"], "kind": "model", "size_m": it["size"], "role": "inside"})
    if hook:
        act = meta.get("actor") or {"search": "mpfb man", "size": 1.78}
        subjects.append({"name": act["search"], "search": act["search"], "kind": "model", "size_m": act["size"], "role": "actor"})
    topic = meta["topic"] or sents[0][:60]
    stop = {"what", "happens", "does", "with", "your", "this", "that", "into", "when", "how", "why", "from"}
    words = [w for w in re.findall(r"[a-z]+", topic.lower()) if len(w) > 3 and w not in stop]
    used = sorted({f for sh in shots for f in sh["fx"]})
    style = meta["style"]
    long_take_on = style == "long_take" or (style == "" and (env in ("skin_section", "blood_vessel") or meta["template"] == "inside_body"))
    return {"long_take": long_take_on, "mood": meta["mood"], "crowd": meta["crowd"], "set": meta["set"], "space": meta["space"],
        "project_name": slug(topic), "template": meta["template"], "titles": make_titles(topic, meta["title"]),
        "hooks": [TAG_RE.sub("", sents[0]).strip(), "Open on an extreme macro of the %s" % (hero["search"] if hero else "subject"),
                  "Start mid-action with fast camera push-in"],
        "environment": env, "subjects": subjects, "hook": hook,
        "assets": [a for a in ({"search": hq, "kind": "hdri"}, {"search": tq, "kind": "texture"}) if a["search"]],
        "shots": shots, "voiceover": " ".join(TAG_RE.sub("", s).strip() for s in sents),
        "description": "%s? Watch till the end. 3D animation explained. #shorts" % topic.rstrip("?"),
        "hashtags": ["#shorts", "#3danimation", "#science"] + ["#" + w for w in words[:4]],
        "tags": words + ["3d animation", "explained", "shorts"],
        "sound": ["FX sound auto: " + ", ".join(used)] if used else [],
        "facts_to_verify": ["Har fact ek baar Google par confirm kar lo before upload"],
    }

class SS_OT_new_script(bpy.types.Operator):
    bl_idname = "ss.new_script"; bl_label = "Script likho / kholo"
    bl_description = "SS_SCRIPT text kholta hai (pehli baar example ke saath). Apni voiceover yahan paste karo"
    def execute(self, ctx):
        if not bpy.data.texts.get("SS_SCRIPT"): text_block("SS_SCRIPT", SCRIPT_HELP)
        return bpy.ops.ss.open_text(name="SS_SCRIPT")

def read_script_to_plan():
    t = bpy.data.texts.get("SS_SCRIPT")
    if not t: raise RuntimeError("Pehle 'Script likho / kholo' dabao aur script paste karo")
    plan = plan_from_script(t.as_string(), S())
    p = S(); p.project_name = plan["project_name"]; p.title = plan["titles"][0] if plan["titles"] else ""
    text_block("SS_PLAN", json.dumps(plan, indent=2, ensure_ascii=False)); write_package(plan)
    return plan

class SS_OT_read_script(bpy.types.Operator):
    bl_idname = "ss.read_script"; bl_label = "1. Script padho (bina AI)"
    bl_description = "Aapki script se shots, timing, cameras, FX, titles, hashtags banata hai - AI ke bina"
    def execute(self, ctx):
        try: plan = read_script_to_plan()
        except Exception as e: self.report({"ERROR"}, str(e)); return {"CANCELLED"}
        fx = sorted({f for sh in plan["shots"] for f in sh["fx"]})
        set_status("Plan ready: %d shots, %.1fs, FX: %s" % (len(plan["shots"]), plan["shots"][-1]["end"], ", ".join(fx) or "none"))
        return {"FINISHED"}

# --------------------------------------------------------------------------------------
# 5) FX BLOCKS (x-ray, particles, lights, camera shake, slither along a path, skin shed)
# --------------------------------------------------------------------------------------

def body_meshes(root):
    if not root: return []
    return [o for o in root.children_recursive if o.type == "MESH" and not o.name.startswith(("XR_", "OLD_"))
            and not o.get("ss_inside") and not o.get("ss_glow")]      # glow shells (plasma, atmosphere) don't count as the subject's size

def inside_objects(root):
    return [o for o in root.children_recursive if o.get("ss_inside")] if root else []

def bbox_world(objs, evaluated=False):
    from mathutils import Vector
    dg = bpy.context.evaluated_depsgraph_get() if evaluated else None
    pts = []
    for o in objs:
        oe = o.evaluated_get(dg) if dg else o
        mw = oe.matrix_world
        pts += [mw @ Vector(c) for c in oe.bound_box]
    if not pts: return None, None
    return (Vector([min(q[i] for q in pts) for i in range(3)]), Vector([max(q[i] for q in pts) for i in range(3)]))

def _sock(node, names, val):
    for n in names:
        if n in node.inputs:
            try: node.inputs[n].default_value = val; return True
            except Exception: pass
    return False

def principled_mat(name, col, rough=0.5, alpha=1.0, emit=None, emit_strength=0.0, transmission=0.0, ior=1.45):
    m = D.materials.get(name) or D.materials.new(name)
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear()
    o = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], o.inputs["Surface"])
    b.inputs["Base Color"].default_value = (*col, 1); b.inputs["Roughness"].default_value = rough
    b.inputs["Alpha"].default_value = alpha
    _sock(b, ["IOR"], ior)
    if transmission: _sock(b, ["Transmission Weight", "Transmission"], transmission)
    if emit:
        _sock(b, ["Emission Color", "Emission"], (*emit, 1)); _sock(b, ["Emission Strength"], emit_strength)
    if alpha < 1 or transmission:
        try: m.surface_render_method = "BLENDED"
        except Exception:
            try: m.blend_method = "BLEND"
            except Exception: pass
    return m

def _cyl_obj(name, C, radius, depth, verts=16):
    import bmesh
    bm = bmesh.new(); bmesh.ops.create_cone(bm, cap_ends=True, segments=verts, radius1=radius, radius2=radius, depth=depth)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    o = D.objects.new(name, me); C.objects.link(o); return o

def _icosphere_mesh(name, subdiv=2):
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=subdiv, radius=1.0)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    for f in me.polygons: f.use_smooth = True
    return me

def particle_fx(name, loc, radius, f0, f_emit_end, count, speed, rand, gravity, life, mat, inst_r,
                size_rand=0.5, brownian=0.0, drag=0.0, up=0.0):
    lib = coll("SS_LIB"); F = coll("SS_FX")
    src = D.objects.get(name + "_SRC")
    if src is None:
        src = D.objects.new(name + "_SRC", _icosphere_mesh("SS_FX_ico", 2)); lib.objects.link(src)
    src.data = src.data if src.data.name == name + "_SRCME" else src.data.copy()
    src.data.name = name + "_SRCME"; src.data.materials.clear(); src.data.materials.append(mat)
    src.location = (0, 0, -60)                       # source lives far under the ground, only instances are seen
    em = D.objects.get(name)
    if em is None:
        em = D.objects.new(name, _icosphere_mesh("SS_FX_emitter", 1)); F.objects.link(em)
    em.location = loc; em.scale = (radius,) * 3
    for md in list(em.modifiers): em.modifiers.remove(md)
    pmd = em.modifiers.new("P", "PARTICLE_SYSTEM")
    st = D.particles.new(name + "_PS"); pmd.particle_system.settings = st
    st.count = int(count)
    st.frame_end = float(max(f_emit_end, f0 + 1)); st.frame_start = float(f0)
    st.lifetime = life; st.lifetime_random = 0.4
    st.emit_from = "FACE"; st.normal_factor = speed; st.factor_random = rand
    if up: st.object_align_factor = (0, 0, up)
    st.effector_weights.gravity = gravity
    st.brownian_factor = brownian; st.drag_factor = drag
    st.render_type = "OBJECT"; st.instance_object = src
    st.particle_size = inst_r; st.size_random = size_rand
    try: st.use_render_emitter = False
    except Exception: pass
    for a in ("show_instancer_for_render", "show_instancer_for_viewport"):
        try: setattr(em, a, False)
        except Exception: pass
    try: st.display_percentage = 40
    except Exception: pass
    return em

def fx_sparks(f0, f1, c, s):
    m = principled_mat("SS_Spark", (1.0, 0.5, 0.1), emit=(1.0, 0.55, 0.15), emit_strength=60.0)
    particle_fx("SS_FX_Sparks_%d" % f0, c, 0.03 * s, f0, min(f1, f0 + 12), 260, 1.6 * s, 1.2 * s, 1.0, 14, m, 0.0035 * s, 0.6, drag=0.1)

def fx_smoke(f0, f1, c, s):
    m = principled_mat("SS_Smoke", (0.08, 0.08, 0.08), rough=1.0, alpha=0.12)
    particle_fx("SS_FX_Smoke_%d" % f0, c, 0.05 * s, f0, f1, 160, 0.1 * s, 0.1 * s, -0.03, 55, m, 0.07 * s, 0.7,
                brownian=0.15 * s, drag=0.3, up=0.25 * s)

def fx_mist(f0, f1, c, s):
    m = principled_mat("SS_Mist", (0.9, 0.92, 0.95), rough=1.0, alpha=0.07)
    particle_fx("SS_FX_Mist_%d" % f0, c, 0.03 * s, f0, f1, 220, 0.6 * s, 0.4 * s, 0.05, 35, m, 0.025 * s, 0.7,
                brownian=0.05 * s, drag=0.6)

def fx_drops(f0, f1, c, s):
    m = principled_mat("SS_Liquid", (0.85, 0.9, 1.0), rough=0.05, transmission=1.0, ior=1.33)
    top = (c[0], c[1], c[2] + 0.25 * s)
    particle_fx("SS_FX_Drops_%d" % f0, top, 0.04 * s, f0, f1, max(20, int((f1 - f0) * 0.9)), 0.05 * s, 0.05 * s, 1.0, 30, m, 0.008 * s, 0.3)

def _light(name, kind, loc, color, soft):
    ld = D.lights.get(name) or D.lights.new(name, kind); ld.color = color
    try: ld.shadow_soft_size = soft
    except Exception: pass
    o = D.objects.get(name) or D.objects.new(name, ld)
    if o.name not in coll("SS_FX").objects: coll("SS_FX").objects.link(o)
    o.location = loc
    return ld, o

def fx_flash(f0, f1, c, s):
    ld, o = _light("SS_FX_Flash_%d" % f0, "POINT", c, (1.0, 0.6, 0.25), 0.2 * s)
    ld.animation_data_clear(); peak = 3000.0 * max(s, 0.1) ** 2
    for fr, e in ((1, 0), (max(1, f0 - 1), 0), (f0, peak), (f0 + 3, peak * 0.5), (f0 + 12, 0)):
        ld.energy = e; ld.keyframe_insert("energy", frame=fr)
    fx_sparks(f0, f1, c, s); fx_smoke(f0 + 2, min(f1, f0 + 40), c, s)

def fx_lightning(f0, f1, c, s):
    """Jagged emissive bolt (main + branches) from the sky to point c, 3-frame strike + re-strike flicker, flash, sparks, smoke."""
    from mathutils import Vector
    rnd = random.Random(f0 * 7 + 1)
    end = Vector(c); H = 14.0 * s
    start = end + Vector((rnd.uniform(-0.25, 0.25) * H, rnd.uniform(-0.1, 0.25) * H, H))
    name = "SS_FX_Bolt_%d" % f0
    cu = D.curves.get(name) or D.curves.new(name, "CURVE"); cu.splines.clear(); cu.dimensions = "3D"
    cu.bevel_depth = 0.015 * s + 0.004; cu.bevel_resolution = 1
    def bolt(a, b, segs, jit, taper=1.0):
        sp = cu.splines.new("POLY"); sp.points.add(segs); pts = []
        for i in range(segs + 1):
            t = i / segs; off = 0 if i in (0, segs) else jit * (1.0 - 0.6 * t)
            p = a.lerp(b, t) + Vector((rnd.uniform(-1, 1) * off, rnd.uniform(-1, 1) * off, rnd.uniform(-0.3, 0.3) * off))
            sp.points[i].co = (p.x, p.y, p.z, 1.0); sp.points[i].radius = taper * (1.0 - 0.5 * t); pts.append(p)
        return pts
    main = bolt(start, end, 46, 0.035 * H)
    for _ in range(4):
        k = rnd.randint(6, 30); a = main[k]
        b = a + Vector((rnd.uniform(-0.25, 0.25) * H, rnd.uniform(-0.25, 0.25) * H, -rnd.uniform(0.1, 0.3) * H))
        bolt(a, b, 14, 0.02 * H, 0.45)
    o = D.objects.get(name) or D.objects.new(name, cu)
    if o.name not in coll("SS_FX").objects: coll("SS_FX").objects.link(o)
    m = principled_mat("SS_Bolt", (0.75, 0.85, 1.0), emit=(0.75, 0.85, 1.0), emit_strength=120.0)
    cu.materials.clear(); cu.materials.append(m)
    o.animation_data_clear()
    def vis(f, v):
        o.hide_render = not v; o.hide_viewport = not v
        o.keyframe_insert("hide_render", frame=f); o.keyframe_insert("hide_viewport", frame=f)
    vis(1, False); vis(f0, True); vis(f0 + 3, False); vis(f0 + 5, True); vis(f0 + 7, False)
    ld, lo = _light(name + "_L", "POINT", tuple(end + Vector((0, 0, 0.6 * s))), (0.75, 0.85, 1.0), 0.5 * s)
    ld.animation_data_clear(); peak = 9000.0 * max(s, 0.1) ** 2
    for fr, e in ((1, 0), (max(1, f0 - 1), 0), (f0, peak), (f0 + 3, 0), (f0 + 5, peak * 0.7), (f0 + 7, 0)):
        ld.energy = e; ld.keyframe_insert("energy", frame=fr)
    fx_sparks(f0, f1, c, s * 0.6); fx_smoke(f0 + 2, min(f1, f0 + 45), c, s * 0.5)

def fx_rain(frames, c, s):
    """Whole-shot rain: thin stretched drops falling over the subject."""
    m = principled_mat("SS_Rain", (0.85, 0.9, 1.0), rough=0.1, alpha=0.25)
    src = D.objects.get("SS_FX_RainDrop")
    if src is None:
        src = D.objects.new("SS_FX_RainDrop", _icosphere_mesh("SS_FX_ico", 2)); coll("SS_LIB").objects.link(src)
        src.data = src.data.copy(); src.data.materials.clear(); src.data.materials.append(m)
    src.location = (0, 0, -60); src.scale = (1, 1, 14)
    em = particle_fx("SS_FX_Rain", (c[0], c[1], c[2] + 4.0 * s), 1.0, 1, frames, int(900 * frames / 30), 0.0, 0.0, 1.0, 40, m, 0.0012 * s + 0.0008, 0.3, up=-7.0 * s)
    em.scale = (3.0 * s, 3.0 * s, 0.01)
    ps = em.particle_systems[0].settings; ps.instance_object = src
    try: ps.use_rotations = True; ps.rotation_mode = "VEL"
    except Exception: pass

DRIVE_SPEED = 8.0          # m/s (~29 km/h): fast enough to read as driving, slow enough for close shots

def _front_sign(root):
    """+1 if the subject faces +X, -1 if it faces -X (looks for 'front'/'head' vs 'rear'/'tail'/'boot' parts)."""
    fr, rr = [], []
    for o in body_meshes(root):
        n = o.name.lower()
        c = sum((o.matrix_world @ __import__("mathutils").Vector(b) for b in o.bound_box), __import__("mathutils").Vector()) / 8
        if "front" in n or "head" in n or "bonnet" in n or "hood" in n: fr.append(c.x)
        elif "rear" in n or "tail" in n or "boot" in n or "trunk" in n: rr.append(c.x)
    if fr and rr: return 1.0 if sum(fr) / len(fr) > sum(rr) / len(rr) else -1.0
    return 1.0

def _wheels(root):
    """Wheel pivots: objects/empties named wheel/tire/tyre whose children (or itself) are meshes; not body panels."""
    out = []
    for o in [root] + list(root.children_recursive):
        n = o.name.lower()
        if o.name.startswith(("XR_", "OLD_")) or "dummy" in n: continue
        if re.match(r"^(wheel|tire|tyre)(\b|[._ ]|_?(lf|rf|lr|rr|fl|fr|rl|bl|br)|\d)", n):
            if o.type == "EMPTY" and not any(c.type == "MESH" for c in o.children_recursive): continue
            par, chain = o.parent, []
            while par is not None: chain.append(par); par = par.parent
            if any(p in out for p in chain): continue
            out.append(o)
    return out

def _spin_axis_and_radius(w):
    """Local axis index with the smallest extent (the axle) and the wheel radius, measured in the pivot's own space."""
    from mathutils import Vector
    inv = w.matrix_world.inverted(); pts = []
    for m in [w] + list(w.children_recursive):
        if m.type != "MESH" or m.name.startswith("XR_"): continue
        M = inv @ m.matrix_world
        pts += [M @ Vector(b) for b in m.bound_box]
    if not pts: return None, 0
    ext = [max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3)]
    ax = ext.index(min(ext)); r = max(ext) / 2
    sc = w.matrix_world.to_scale()
    return ax, r * max(abs(sc[0]), abs(sc[1]), abs(sc[2]))

def fx_drive(root, hero, f_go, f_stop, frames, fps=30, speed=DRIVE_SPEED):
    """Hero drives along its facing direction from f_go, brakes smoothly at f_stop. Wheels spin to match the road speed."""
    sgn = _front_sign(root); brake = int(1.2 * fps)
    def x_at(f):
        if f <= f_go: return 0.0
        t = (min(f, f_stop) - f_go) / fps if f_stop else (f - f_go) / fps
        x = speed * t
        if f_stop and f > f_stop:
            tau = min(f - f_stop, brake) / fps; T = brake / fps
            x += speed * tau - speed * tau * tau / (2 * T)
        return x
    total = x_at(frames + 1)
    base = root.location.copy(); hb = hero.location.copy()
    for f in list(range(1, frames + 1, 3)) + [frames]:
        d = sgn * x_at(f)
        root.location.x = base.x + d; root.keyframe_insert("location", index=0, frame=f)
        hero.location.x = hb.x + d; hero.keyframe_insert("location", index=0, frame=f)
    root.location = base; hero.location = hb
    for ob in (root, hero):
        for fc in fcurves(ob):
            if fc.data_path == "location":
                for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    spun = 0
    for w in _wheels(root):
        ax, r = _spin_axis_and_radius(w)
        if ax is None or r <= 0: continue
        mode = {0: "XYZ", 1: "YXZ", 2: "ZXY"}[ax]               # make the axle the innermost (local) rotation
        mat = w.matrix_basis.to_3x3(); w.rotation_mode = mode; w.rotation_euler = mat.to_euler(mode)
        a0 = w.rotation_euler[ax]
        from mathutils import Vector
        e = Vector((0, 0, 0)); e[ax] = 1.0
        ay = (w.matrix_world.to_3x3() @ e).normalized().y      # rolling toward +X = positive turn about world +Y
        turn = 1.0 if ay >= 0 else -1.0
        for f in list(range(1, frames + 1, 3)) + [frames]:
            w.rotation_euler[ax] = a0 + turn * sgn * x_at(f) / r; w.keyframe_insert("rotation_euler", index=ax, frame=f)
        w.rotation_euler[ax] = a0
        for fc in fcurves(w):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
        spun += 1
    return total, spun

def stick_to(root, objs):
    """Things that belong to the moving hero (focus points, FX emitters, bolts, lights) travel with it."""
    sc = bpy.context.scene; keep = sc.frame_current; sc.frame_set(1); bpy.context.view_layer.update()
    inv = root.matrix_world.inverted()
    for o in objs:
        if o is None or o.parent is not None: continue
        o.parent = root; o.matrix_parent_inverse = inv
    sc.frame_set(keep)

def _box(name, loc, dims, mat, coll_):
    import bmesh
    me = D.meshes.new(name); bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=dims, verts=bm.verts)          # real metres in the mesh -> textures keep their size
    bm.to_mesh(me); bm.free()
    o = D.objects.new(name, me); coll_.objects.link(o); o.location = loc
    me.materials.append(mat); return o

def city_materials():
    road = D.materials.get("SS_GroundMat")
    side = principled_mat("SS_Sidewalk", (0.09, 0.09, 0.095), rough=0.55)
    line = principled_mat("SS_RoadLine", (0.8, 0.78, 0.7), rough=0.4)
    pole = principled_mat("SS_Pole", (0.03, 0.03, 0.035), rough=0.4)
    lamp = principled_mat("SS_Lamp", (1.0, 0.75, 0.45), emit=(1.0, 0.72, 0.42), emit_strength=25.0)
    m = D.materials.get("SS_Facade") or D.materials.new("SS_Facade")
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    b.inputs["Base Color"].default_value = (0.035, 0.035, 0.04, 1); b.inputs["Roughness"].default_value = 0.7
    tc = nt.nodes.new("ShaderNodeNewGeometry"); br = nt.nodes.new("ShaderNodeTexBrick")
    for k, v in (("Scale", 1.0), ("Mortar Size", 0.75), ("Brick Width", 2.4), ("Row Height", 3.2), ("Mortar Smooth", 0.0)):
        if k in br.inputs: br.inputs[k].default_value = v
    br.inputs["Color1"].default_value = (1, 1, 1, 1); br.inputs["Color2"].default_value = (1, 1, 1, 1)
    br.inputs["Mortar"].default_value = (0, 0, 0, 1)
    try: br.offset = 0.0; br.squash = 1.0
    except Exception: pass
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); lk(tc.outputs["Position"], sep.inputs[0])
    uu = nt.nodes.new("ShaderNodeMath"); uu.operation = "ADD"; lk(sep.outputs[0], uu.inputs[0]); lk(sep.outputs[1], uu.inputs[1])
    cmb = nt.nodes.new("ShaderNodeCombineXYZ"); lk(uu.outputs[0], cmb.inputs[0]); lk(sep.outputs[2], cmb.inputs[1])
    lk(cmb.outputs[0], br.inputs["Vector"])          # facades are vertical: windows run along (x+y, z), not (x, y)
    nz = nt.nodes.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 0.09; lk(tc.outputs["Position"], nz.inputs["Vector"])
    gt = nt.nodes.new("ShaderNodeMath"); gt.operation = "GREATER_THAN"; gt.inputs[1].default_value = 0.52; lk(nz.outputs["Fac"], gt.inputs[0])
    mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; lk(br.outputs["Color"], mul.inputs[0]); lk(gt.outputs[0], mul.inputs[1])
    mul2 = nt.nodes.new("ShaderNodeMath"); mul2.operation = "MULTIPLY"; mul2.inputs[1].default_value = 6.0; lk(mul.outputs[0], mul2.inputs[0])
    lk(mul2.outputs[0], b.inputs["Emission Strength"])
    try: b.inputs["Emission Color"].default_value = (1.0, 0.78, 0.5, 1)
    except Exception: pass
    lk(b.outputs[0], out.inputs["Surface"])
    return road, side, line, pole, lamp, m

def block_city(x0, x1, half_road=4.5, seed=7):
    """Night street along X from x0 to x1: sidewalks + curbs, dashed centre line, lamp posts with warm lights,
    and rows of buildings with randomly lit windows on both sides. Real-world metres."""
    C = coll("SS_CITY"); rnd = random.Random(seed)
    for o in list(C.objects): D.objects.remove(o, do_unlink=True)
    road, side, line, pole, lamp, fac = city_materials()
    L = x1 - x0; cx = (x0 + x1) / 2
    for sgn in (-1, 1):
        _box("SS_Sidewalk_%d" % sgn, (cx, sgn * (half_road + 1.75), 0.075), (L, 3.5, 0.15), side, C)
    x = x0
    while x < x1:
        _box("SS_Line_%d" % int(x * 10), (x + 1.5, 0, 0.004), (3.0, 0.15, 0.005), line, C); x += 9.0
    x = x0 + 4; k = 0
    while x < x1:
        for sgn in (-1, 1):
            y = sgn * (half_road + 0.6)
            _box("SS_Pole_%d_%d" % (k, sgn), (x, y, 3.0), (0.14, 0.14, 6.0), pole, C)
            _box("SS_Arm_%d_%d" % (k, sgn), (x, y - sgn * 0.8, 6.0), (0.1, 1.6, 0.1), pole, C)
            _box("SS_LampHead_%d_%d" % (k, sgn), (x, y - sgn * 1.5, 5.92), (0.5, 0.3, 0.12), lamp, C)
        x += 22.0; k += 1
    for sgn in (-1, 1):
        x = x0
        while x < x1:
            w = rnd.uniform(8, 15); h = rnd.uniform(9, 32); d = rnd.uniform(9, 14)
            yb = sgn * (half_road + 3.5 + d / 2 + rnd.uniform(0, 1.5))
            _box("SS_Bldg_%d_%d" % (sgn, int(x)), (x + w / 2, yb, h / 2), (w - rnd.uniform(0.3, 1.2), d, h), fac, C)
            x += w
    return C

def city_lights(xs, half_road=4.5):
    """Warm street-light spots, only near where the hero actually is (keeps EEVEE light count low)."""
    C = coll("SS_CITY")
    for i, x in enumerate(xs):
        for sgn in (-1, 1):
            ld = D.lights.new("SS_Street_%d_%d" % (i, sgn), "SPOT"); ld.energy = 2500; ld.color = (1.0, 0.72, 0.42)
            ld.spot_size = 1.9; ld.spot_blend = 0.6
            try: ld.shadow_soft_size = 0.3
            except Exception: pass
            o = D.objects.new(ld.name, ld); C.objects.link(o)
            o.location = (x, sgn * (half_road + 0.6) - sgn * 1.5, 5.8)

# ---------------- HOOK KIT: a person in a bedroom -> sudden pain -> grabs the spot -> camera dives into the body ----------------
HOOK = {}
HOOK_AT = (150.0, 0.0, 0.0)                     # the bedroom lives far away from the "inside the body" world

def _bone_map(arm):
    """Find arm/leg/head/chest bones by name for Mixamo, UE, Rigify, Renderpeople, CC rigs."""
    found = {}
    bad = ("twist", "roll", "ik", "pole", "target", "end", "top", "thumb", "index", "middle", "ring", "pinky", "finger", "toe", "ball",
           "eye", "jaw", "tongue", "teeth", "brow", "nose", "cheek", "metacarpal", "share", "fk", "mch", "def-", "org-")
    for pb in arm.pose.bones:
        n = pb.name.lower().replace("mixamorig:", "").replace("mixamorig_", "")
        if any(b in n for b in bad): continue
        side = "l" if ("left" in n or re.search(r"(^|[^a-z])l([^a-z]|$)", n)) else ("r" if ("right" in n or re.search(r"(^|[^a-z])r([^a-z]|$)", n)) else "")
        core = re.sub(r"left|right|(^|[^a-z])[lr]([^a-z]|$)", " ", n)
        if "forearm" in core or "lowerarm" in core or "lower_arm" in core or "elbow" in core: t = "forearm"
        elif "upperarm" in core or "upper_arm" in core or re.search(r"(^|[^a-z])arm([^a-z]|$)", core) or core.strip(" _.") == "arm": t = "upperarm"
        elif "hand" in core: t = "hand"
        elif "thigh" in core or "upleg" in core or "upperleg" in core or "upper_leg" in core: t = "thigh"
        elif "calf" in core or "shin" in core or "lowerleg" in core or "lower_leg" in core or "knee" in core or re.search(r"(^|[^a-z])leg([^a-z]|$)", core): t = "shin"
        elif "foot" in core or "ankle" in core: t = "foot"
        elif "head" in core: t, side = "head", ""
        elif "neck" in core: t, side = "neck", ""
        elif "chest" in core or "spine" in core: t, side = "spine", ""
        elif "hip" in core or "pelvis" in core: t, side = "pelvis", ""
        else: continue
        if t in ("forearm", "upperarm", "hand", "thigh", "shin", "foot") and not side: continue
        key = t + side
        if t == "spine": found.setdefault("spines", []).append(pb.name)
        old = found.get(key)
        if old is None or len(pb.name) < len(old): found[key] = pb.name
    return found

def _wpos(arm, bname, tail=False):
    b = arm.data.bones[bname]; return arm.matrix_world @ (b.tail_local if tail else b.head_local)

def _hook_mat(name, col, rough=0.8, noise=0.0):
    m = principled_mat(name, col, rough=rough)
    if noise:
        nt = m.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        nz = nt.nodes.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 60.0
        bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = noise
        nt.links.new(nz.outputs["Fac"], bp.inputs["Height"]); nt.links.new(bp.outputs[0], b.inputs["Normal"])
    return m

def _box(name, C, loc, dims, mat, bevel=0.0, sub=0):
    import bmesh
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    o = D.objects.new(name, me); C.objects.link(o); o.location = loc; o.scale = dims
    me.materials.append(mat)
    if bevel:
        bv = o.modifiers.new("Bevel", "BEVEL"); bv.width = bevel; bv.segments = 3; bv.affect = "EDGES"
        try: bv.use_clamp_overlap = True
        except Exception: pass
    if sub:
        sd = o.modifiers.new("Sub", "SUBSURF"); sd.levels = sub; sd.render_levels = sub
    for p in me.polygons: p.use_smooth = bool(bevel or sub)
    return o

def _grid(name, C, x0, x1, y0, y1, nx, ny, zf, mat):
    vs, fs = [], []
    for j in range(ny + 1):
        for i in range(nx + 1):
            x = x0 + (x1 - x0) * i / nx; y = y0 + (y1 - y0) * j / ny; vs.append((x, y, zf(x, y)))
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i; fs.append((a, a + 1, a + nx + 2, a + nx + 1))
    me = D.meshes.new(name); me.from_pydata(vs, [], fs); me.update()
    for p in me.polygons: p.use_smooth = True
    if mat: me.materials.append(mat)
    o = D.objects.new(name, me); C.objects.link(o); return o

def block_hook(hook, actor_root, actor_h, sf, frames):
    """Bedroom at night + sleeping actor. Animates: eyes closed + breathing, sudden pain (knee jerks up, face winces),
    hand grabs the spot, then the camera dives into it. Works with any rigged human (IK on arm + leg)."""
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK")
    for o in list(C.objects): D.objects.remove(o, do_unlink=True)
    if (hook or {}).get("type") == "touch_pain": return block_hook_touch(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "wheelie": return block_hook_wheelie(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "hair_lift": return block_hook_hair(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "quake": return block_hook_quake(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "lion_attack": return block_hook_lion(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "roof_jump": return block_hook_roof(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "car_skate": return block_hook_carskate(hook, actor_root, actor_h, sf, frames)
    if (hook or {}).get("type") == "mud_escape": return block_hook_mud(hook, actor_root, actor_h, sf, frames)
    O = Vector(HOOK_AT); H = actor_h or 1.8
    def fr(name):                                       # first shot with that hook fx -> (f0, f1)
        for f0, f1, fx in sf:
            if name in fx: return f0, f1
        return None
    f_pain = (fr("pain") or fr("grab") or (60, 90))[0]
    g = fr("grab"); f_grab = g[0] if g else f_pain + 20
    hook_end = max([f1 for f0, f1, fx in sf if any(k in fx for k in ("sleep", "pain", "grab", "zoomin", "touch", "ouch"))] or [frames])
    # ---- room
    bedL, bedW, top = H + 0.5, 1.55, 0.58
    wood = _hook_mat("SS_H_Wood", (0.12, 0.065, 0.035), 0.45)
    wall = _hook_mat("SS_H_Wall", (0.3, 0.38, 0.36) if hook.get("type") == "transfusion" else (0.16, 0.19, 0.25), 0.9)
    floor = _hook_mat("SS_H_Floor", (0.2, 0.13, 0.08), 0.45, 0.05); sheet = _hook_mat("SS_H_Sheet", (0.78, 0.8, 0.84), 0.85, 0.02)
    blanket_m = _hook_mat("SS_H_Blanket", (0.055, 0.075, 0.14), 0.95, 0.35)
    _sock(next(n for n in blanket_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Sheen Weight", "Sheen"], 0.8)
    rx0, rx1, ry0, ry1, rz = -3.2, 3.2, -4.2, bedL / 2 + 0.12, 2.9
    _box("SS_H_Floor", C, O + Vector((0, (ry0 + ry1) / 2, -0.05)), (rx1 - rx0, ry1 - ry0, 0.1), floor)
    _box("SS_H_Ceil", C, O + Vector((0, (ry0 + ry1) / 2, rz + 0.05)), (rx1 - rx0, ry1 - ry0, 0.1), wall)
    _box("SS_H_WallBack", C, O + Vector((0, ry1 + 0.05, rz / 2)), (rx1 - rx0, 0.1, rz), wall)
    _box("SS_H_WallFront", C, O + Vector((0, ry0 - 0.05, rz / 2)), (rx1 - rx0, 0.1, rz), wall)
    _box("SS_H_WallL", C, O + Vector((rx0 - 0.05, (ry0 + ry1) / 2, rz / 2)), (0.1, ry1 - ry0, rz), wall)
    _box("SS_H_WallR", C, O + Vector((rx1 + 0.05, (ry0 + ry1) / 2, rz / 2)), (0.1, ry1 - ry0, rz), wall)
    win = principled_mat("SS_H_Window", (0.05, 0.08, 0.15), rough=0.3, emit=(0.35, 0.5, 0.9), emit_strength=6.0)
    _box("SS_H_Window", C, O + Vector((rx1 - 0.01, 0.2, 1.6)), (0.04, 1.3, 1.1), win)
    _box("SS_H_BedFrame", C, O + Vector((0, 0, 0.17)), (bedW + 0.1, bedL + 0.1, 0.34), wood, bevel=0.02)
    _box("SS_H_Headboard", C, O + Vector((0, bedL / 2 + 0.06, 0.65)), (bedW + 0.1, 0.08, 1.0), wood, bevel=0.02)
    _box("SS_H_Mattress", C, O + Vector((0, 0, (0.34 + top) / 2)), (bedW, bedL, top - 0.34), sheet, bevel=0.06)
    _box("SS_H_Pillow", C, O + Vector((0, bedL / 2 - 0.3, top + 0.07)), (0.75, 0.42, 0.14), sheet, sub=2)
    _box("SS_H_Nightstand", C, O + Vector((bedW / 2 + 0.45, bedL / 2 - 0.3, 0.3)), (0.5, 0.45, 0.6), wood, bevel=0.015)
    lamp = principled_mat("SS_H_Lamp", (1.0, 0.8, 0.55), rough=0.6, emit=(1.0, 0.75, 0.45), emit_strength=6.0)
    _box("SS_H_LampShade", C, O + Vector((bedW / 2 + 0.45, bedL / 2 - 0.3, 0.75)), (0.22, 0.22, 0.25), lamp, sub=1)
    for nm, typ, loc, e, col, size in (("SS_H_Moon", "AREA", (2.6, 0.2, 2.1), 420, (0.45, 0.6, 1.0), 1.2),
                                      ("SS_H_LampLight", "POINT", (bedW / 2 + 0.45, bedL / 2 - 0.3, 0.95), 45, (1.0, 0.62, 0.3), 0.12),
                                      ("SS_H_Fill", "AREA", (-1.8, -2.5, 2.3), 18, (0.5, 0.55, 0.8), 2.5)):
        ld = D.lights.new(nm, typ); ld.energy = e; ld.color = col
        if typ == "AREA": ld.size = size
        else: ld.shadow_soft_size = size
        lo = D.objects.new(nm, ld); C.objects.link(lo); lo.location = O + Vector(loc)
        if typ == "AREA":
            tr = lo.constraints.new("TRACK_TO"); tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
            tg = D.objects.new(nm + "_aim", None); C.objects.link(tg); tg.location = O + Vector((0, 0.1, top)); tr.target = tg
    T = {}
    def tgt(name, loc):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc; T[name] = e; return e
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[])
    arm = None
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None)
        meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        def bbox():
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            return Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)])
        mn, mx = bbox(); k = H / max(mx.z - mn.z, 1e-6)                  # scale by HEIGHT (T-pose arms would lie)
        actor_root.scale = tuple(v * k for v in actor_root.scale); bpy.context.view_layer.update()
        R = Matrix(((1, 0, 0), (0, 0, 1), (0, -1, 0)))                   # default: stand along +Z, face -Y -> lie face up
        bm = _bone_map(arm) if arm else {}
        if arm and "head" in bm and "upperarml" in bm and "upperarmr" in bm:
            up = (_wpos(arm, bm["head"]) - (_wpos(arm, bm["thighl"]) + _wpos(arm, bm["thighr"])) / 2 if "thighl" in bm and "thighr" in bm
                  else _wpos(arm, bm["head"]) - actor_root.matrix_world.translation).normalized()
            left = _wpos(arm, bm["upperarml"]) - _wpos(arm, bm["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            front = left.cross(up)
            src = Matrix((left, up, front)).transposed(); R = src.inverted()          # left->X, up->Y, front->Z
        actor_root.matrix_world = R.to_4x4() @ actor_root.matrix_world; bpy.context.view_layer.update()
        mn, mx = bbox()
        actor_root.location += Vector((O.x - (mn.x + mx.x) / 2, O.y + bedL / 2 - 0.12 - mx.y, O.z + top + 0.03 - mn.z))
        bpy.context.view_layer.update()
        HOOK["bm"] = bm; HOOK["arm"] = arm
        if arm and all(x in bm for x in ("upperarml", "forearml", "upperarmr", "forearmr", "thighl", "shinl", "thighr", "shinr")):
            _hook_rig(arm, bm, top, f_pain, f_grab, frames, hook.get("part", "leg"), O)
            if hook.get("type") == "transfusion":
                try: _hook_iv(arm, bm, O, top, bedW, bedL)
                except Exception as e: print("iv failed", e); traceback.print_exc()
            try: _hook_perform(arm, bm, f_pain, f_grab, hook_end)
            except Exception as e: print("perform failed", e); traceback.print_exc()
            _hook_mocap(arm, bm, sf, lying=True)
        _hook_face(meshes, f_pain, frames, f_grab=f_grab, end=hook_end)
        mn, mx = bbox()
    else:                                              # no actor model: a sleeping shape under the blanket + a head
        skin = _hook_mat("SS_H_Skin", (0.62, 0.42, 0.33), 0.55)
        hd = D.objects.new("SS_H_Head", _icosphere_mesh("SS_H_head", 3)); C.objects.link(hd); hd.data.materials.append(skin)
        hd.scale = (0.1, 0.12, 0.1); hd.location = O + Vector((0, bedL / 2 - 0.32, top + 0.2))
        bd = _box("SS_H_Body", C, O + Vector((0, -0.2, top + 0.1)), (0.5, H - 0.35, 0.2), skin, sub=3)
        mn, mx = Vector((O.x - 0.3, O.y - bedL / 2 + 0.2, O.z + top)), Vector((O.x + 0.3, O.y + bedL / 2 - 0.1, O.z + top + 0.3))
        for o in (hd, bd):
            o.keyframe_insert("location", frame=f_pain - 1); o.location.z += 0.04; o.keyframe_insert("location", frame=f_pain + 3)
            o.location.z -= 0.04; o.keyframe_insert("location", frame=f_pain + 10)
    # ---- blanket: drapes over the legs (shrinkwraps onto the posed body, so it moves when the knee jerks up)
    hip_y = HOOK.get("hip_y", (mn.y + mx.y) / 2 - 0.05)
    by1 = min(hip_y - 0.22, O.y + bedL / 2 - 0.6)
    # height field: highest body/clothes point under each blanket vertex, softened like heavy fabric, never below the body
    import numpy as np
    x0b, x1b, y0b, y1b, NX, NY = O.x - bedW / 2 - 0.22, O.x + bedW / 2 + 0.22, O.y - bedL / 2 - 0.25, by1, 90, 110
    cand = [o for o in C.objects if o.type == "MESH" and (o.parent is not None or o.name == "SS_H_Body")]
    srcs = [o for o in cand if not re.search(r"eye|teeth|tongue|brow|lash|hair", o.name.lower())] or cand
    HOOK["bk"] = dict(x0b=x0b, x1b=x1b, y0b=y0b, y1b=y1b, NX=NX, NY=NY, Ox=O.x, Oy=O.y, Oz=O.z, top=top, bedW=bedW, bedL=bedL,
                      srcs=[o.name for o in srcs], frames=[1, f_pain + 20])
    Hf = _blanket_heights(HOOK["bk"])
    bl = _grid("SS_H_Blanket", C, x0b, x1b, y0b, y1b, NX, NY, lambda x, y: O.z + top, blanket_m)
    zs = Hf.ravel()
    for v, z in zip(bl.data.vertices, zs): v.co.z = float(z)
    wt = D.textures.get("SS_BlanketFolds") or D.textures.new("SS_BlanketFolds", "CLOUDS")
    wt.noise_scale = 0.4; wt.noise_depth = 1
    dp = bl.modifiers.new("Folds", "DISPLACE"); dp.texture = wt; dp.strength = 0.03; dp.mid_level = 0.5; dp.direction = "Z"
    so = bl.modifiers.new("Thick", "SOLIDIFY"); so.thickness = 0.025
    sd = bl.modifiers.new("Sub", "SUBSURF"); sd.levels = 1; sd.render_levels = 2
    # ---- camera targets
    T0 = HOOK.get("pts", {})
    tgt("face", T0.get("face", Vector((O.x, mx.y - 0.12, mx.z - 0.05))))
    tgt("chest", T0.get("chest", Vector((O.x, mx.y - 0.45, top + O.z + 0.15))))
    tgt("hip", T0.get("hip", Vector((O.x, hip_y, top + O.z + 0.12))))
    gs = D.objects.get("SS_H_GrabSpot")
    e = tgt("grab", gs.matrix_world.translation.copy() if gs else Vector((O.x + 0.12, hip_y - 0.3, top + O.z + 0.15)))
    if gs:                                             # follow the thigh while the knee jerks up
        cl = e.constraints.new("COPY_LOCATION"); cl.target = gs
    if HOOK.get("iv") is not None:
        tgt("iv", HOOK["iv"]); tgt("ivwide", HOOK["iv"].lerp(HOOK["bag"], 0.5)); tgt("ivtrack", HOOK.get("label", HOOK["bag"]))

def _blanket_heights(p):
    """Highest body/clothes point under each blanket vertex (frame 1 pose), dilated + blurred like heavy fabric, never below the body."""
    import numpy as np
    x0b, x1b, y0b, y1b, NX, NY = p["x0b"], p["x1b"], p["y0b"], p["y1b"], p["NX"], p["NY"]
    Hraw = np.full((NY + 1, NX + 1), -1e9)
    sc0 = bpy.context.scene; fcur = sc0.frame_current
    for fr_ in p.get("frames", [1]):                         # every pose the legs take (asleep + after the pain jerk)
        sc0.frame_set(fr_); bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get(); dg.update()
        for nm in p["srcs"]:
            o = D.objects.get(nm)
            if o is None: continue
            ev = o.evaluated_get(dg); me_ = ev.to_mesh()
            co = np.empty(len(me_.vertices) * 3); me_.vertices.foreach_get("co", co); co = co.reshape(-1, 3)
            M = np.array(ev.matrix_world); co = co @ M[:3, :3].T + M[:3, 3]; ev.to_mesh_clear()
            ix = np.round((co[:, 0] - x0b) / (x1b - x0b) * NX).astype(int); iy = np.round((co[:, 1] - y0b) / (y1b - y0b) * NY).astype(int)
            ok = (ix >= 0) & (ix <= NX) & (iy >= 0) & (iy <= NY)
            np.maximum.at(Hraw, (iy[ok], ix[ok]), co[ok, 2])
    sc0.frame_set(fcur)
    xs = np.linspace(x0b, x1b, NX + 1); ys = np.linspace(y0b, y1b, NY + 1)
    base = p["Oz"] + p["top"] + 0.012 - np.clip(np.abs(xs - p["Ox"]) - p["bedW"] / 2, 0, None)[None, :] * 2.6 \
        - np.clip((p["Oy"] - p["bedL"] / 2) - ys, 0, None)[:, None] * 2.6
    Hd = Hraw.copy()                                         # dilate ~6 cm so the cloth bridges the gap between the legs
    for _ in range(3):
        P_ = np.pad(Hd, 1, constant_values=-1e9)
        Hd = np.max([P_[1:-1, 1:-1], P_[:-2, 1:-1], P_[2:, 1:-1], P_[1:-1, :-2], P_[1:-1, 2:]], axis=0)
    Hs = np.maximum(Hd + 0.045, base)
    k = np.exp(-0.5 * (np.arange(-6, 7) / 2.6) ** 2); k /= k.sum()   # heavy-fabric blur
    for ax in (0, 1):
        Hs = np.apply_along_axis(lambda r: np.convolve(np.pad(r, 6, mode="edge"), k, mode="valid"), ax, Hs)
    return np.maximum(Hs, np.maximum(Hraw + 0.035, base))

def hook_blanket_refit():
    """Re-drape the blanket once the whole rig is evaluated (end of the build)."""
    bl = D.objects.get("SS_H_Blanket"); p = HOOK.get("bk")
    if not bl or not p: return
    Hf = _blanket_heights(p).ravel()
    for v, z in zip(bl.data.vertices, Hf): v.co.z = float(z)
    bl.data.update()

def _hook_rig(arm, bm, top, f_pain, f_grab, frames, part, O):
    from mathutils import Vector
    C = coll("SS_HOOK")
    sl = "l" if _wpos(arm, bm["upperarml"]).x > _wpos(arm, bm["upperarmr"]).x else "r"     # the side the camera sees (+X)
    other0 = "r" if sl == "l" else "l"; grab_side = other0 if part == "chest" else sl; HOOK["sl"] = sl; HOOK["grab_side"] = grab_side
    zt = O.z + top
    hip_m = (_wpos(arm, bm["thighl"]) + _wpos(arm, bm["thighr"])) / 2
    head = _wpos(arm, bm["head"]) if "head" in bm else hip_m + Vector((0, 0.8, 0))
    up = (head - hip_m).normalized()
    HOOK["hip_y"] = hip_m.y
    def empty(name, loc):
        e = D.objects.new(name, None); C.objects.link(e); e.location = loc; e.empty_display_size = 0.05; return e
    def ik(bone, target, pole, chain=2, pole_angle=-90.0):
        pb = arm.pose.bones[bone]
        c = pb.constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = chain
        c.pole_angle = math.radians(pole_angle); return c
    # arms down along the body, hands resting on the mattress
    for s_ in ("l", "r"):
        sh = _wpos(arm, bm["upperarm" + s_]); el = _wpos(arm, bm["forearm" + s_]); wr = _wpos(arm, bm["forearm" + s_], True)
        L = (el - sh).length + (wr - el).length; out = Vector((1 if sh.x > hip_m.x else -1, 0, 0))
        rest = sh - up * L * 0.85 + out * 0.08; rest.z = zt + 0.07
        t = empty("SS_IK_Hand_" + s_, rest)
        pole = empty("SS_IK_ElbowPole_" + s_, sh - up * L * 0.45 + out * 0.6 + Vector((0, 0, -0.15)))
        ik(bm["forearm" + s_], t, pole)
        t.keyframe_insert("location", frame=1)
        if s_ == grab_side:                             # this hand grabs the painful spot
            HOOK["hand_t"] = t
    # knee jerks up on the pain side
    hp = _wpos(arm, bm["thigh" + sl]); kn = _wpos(arm, bm["shin" + sl]); an = _wpos(arm, bm["shin" + sl], True)
    an.z = zt + 0.075                                  # heels rest ON the mattress (standing rest poses lift the feet)
    LL = (kn - hp).length + (an - kn).length
    ft = empty("SS_IK_Foot_" + sl, an.copy()); kp = empty("SS_IK_KneePole_" + sl, kn + Vector((0, 0, 1.0)))
    ik(bm["shin" + sl], ft, kp)
    ft.keyframe_insert("location", frame=1); ft.keyframe_insert("location", frame=f_pain)
    ft.location = an + up * LL * 0.05 + Vector((0, 0, 0.01)); ft.keyframe_insert("location", frame=f_pain + 5)   # small leg twitch
    other = "r" if sl == "l" else "l"                  # keep the other leg straight and planted
    an2 = _wpos(arm, bm["shin" + other], True); kn2 = _wpos(arm, bm["shin" + other]); an2.z = zt + 0.075
    ik(bm["shin" + other], empty("SS_IK_Foot_" + other, an2), empty("SS_IK_KneePole_" + other, kn2 + Vector((0, 0, 1.0))))
    # grab spot rides on the thigh bone (or the chest)
    gp = hp + (kn - hp) * 0.45 + Vector((0, 0, 0.09)); gbone = bm["thigh" + sl]
    if part == "chest" and bm.get("spines"):
        gbone = bm["spines"][-1]; gp = hip_m + up * 0.3 + Vector((0, 0, 0.13)) + Vector((1 if _wpos(arm, bm["upperarm" + sl]).x > hip_m.x else -1, 0, 0)) * 0.04
    gs = D.objects.new("SS_H_GrabSpot", None); C.objects.link(gs)
    gs.parent = arm; gs.parent_type = "BONE"; gs.parent_bone = gbone
    bpy.context.view_layer.update(); gs.matrix_world = __import__("mathutils").Matrix.Translation(gp)
    t = HOOK["hand_t"]; cl = t.constraints.new("COPY_LOCATION"); cl.target = gs
    cl.influence = 0.0; cl.keyframe_insert("influence", frame=f_grab)
    cl.influence = 1.0; cl.keyframe_insert("influence", frame=f_grab + 12)
    # breathing while asleep, then a jolt
    sp = bm.get("spines") or []
    if sp:
        pb = arm.pose.bones[sp[len(sp) // 2]]
        for f in range(1, max(2, f_pain), 45):
            pb.scale = (1.0, 1.0, 1.0) if (f // 45) % 2 == 0 else (1.02, 1.0, 1.03); pb.keyframe_insert("scale", frame=f)
        pb.scale = (1, 1, 1); pb.keyframe_insert("scale", frame=f_pain)
    root = arm.parent or arm
    while root.parent: root = root.parent
    root.keyframe_insert("location", frame=f_pain - 1)
    root.location.z += 0.035; root.keyframe_insert("location", frame=f_pain + 3)
    root.location.z -= 0.035; root.keyframe_insert("location", frame=f_pain + 12)
    HOOK["pts"] = {"face": head + up * 0.05 + Vector((0, 0, 0.08)), "chest": hip_m + up * 0.45 + Vector((0, 0, 0.12)),
                   "hip": hip_m + Vector((0, 0, 0.1))}

def _face_perform(meshes, f_pain, f_grab, end, sleep=True):
    """ARKit face acting: asleep -> eyes snap open + gasp -> squeezed wince that keeps working (never a frozen mask)."""
    POSES = [  # (frame offset from pain, {key: value})
        (-1, dict(eyeBlink=1.0 if sleep else 0.0)),
        (3, dict(eyeBlink=0.0, eyeWide=0.7, browInnerUp=0.9, jawOpen=0.42, mouthFunnel=0.25)),
        (12, dict(eyeBlink=0.85, eyeSquint=1.0, browDown=0.9, browInnerUp=0.5, cheekSquint=0.6, noseSneer=0.6,
                  mouthStretch=0.5, mouthFrown=0.5, jawOpen=0.16, mouthUpperUp=0.35, eyeWide=0.0, mouthFunnel=0.0))]
    found = 0
    for o in meshes:
        sk = o.data.shape_keys
        if not sk: continue
        kbs = {kb.name: kb for kb in sk.key_blocks[1:]}
        def keys_for(base): return [kb for n, kb in kbs.items() if n == base or n in (base + "Left", base + "Right")]
        if not keys_for("eyeBlink"): continue
        found += 1; used = set(k for _, p in POSES for k in p)
        for base in used:
            for kb in keys_for(base):
                kb.value = 0.0; kb.keyframe_insert("value", frame=1)
                cur = 0.0
                for off, p in POSES:
                    if base in p: cur = p[base]
                    kb.value = cur; kb.keyframe_insert("value", frame=max(2, f_pain + off))
                if f_grab and f_grab > f_pain + 14 and base in ("jawOpen", "eyeWide", "browInnerUp"):   # second gasp on the grab
                    kb.keyframe_insert("value", frame=f_grab)
                    kb.value = {"jawOpen": 0.38, "eyeWide": 0.35, "browInnerUp": 0.85}[base]; kb.keyframe_insert("value", frame=f_grab + 3)
                    kb.value = cur; kb.keyframe_insert("value", frame=f_grab + 14)
                kb.value = cur; kb.keyframe_insert("value", frame=end + 1)
                amp = {"jawOpen": 0.12, "browDown": 0.12, "eyeSquint": 0.1, "mouthStretch": 0.15, "noseSneer": 0.15}.get(base)
                if amp:                                    # pain keeps pulsing through the face
                    fc = next((c for c in fcurves(sk) if c.data_path == 'key_blocks["%s"].value' % kb.name), None)
                    if fc:
                        md = fc.modifiers.new("NOISE"); md.strength = amp * 2; md.scale = 7 + (hash(kb.name) % 5); md.phase = hash(kb.name) % 50
                        md.use_restricted_range = True; md.frame_start = f_pain + 12; md.frame_end = end; md.blend_in = 4; md.blend_out = 4
    return found

def _hook_perform(arm, bm, f_pain, f_grab, end):
    """Acting layer on top of the IK pose (all in bone-local axes of a humanoid rig: +X curls/bends forward, Y twists):
    head tosses in pain, chest heaves, fever shivers run through the spine + shoulders, the grabbing hand claws in,
    the free hand clenches the sheet. Shivers are F-curve noise, so they never loop or look baked."""
    R = math.radians; rnd = random.Random(f_pain)
    def pb(n):
        b = arm.pose.bones.get(n) if n else None
        if b is not None and b.rotation_mode != "XYZ": b.rotation_mode = "XYZ"
        return b
    def key(b, frames_vals):
        if b is None: return
        for f, v in frames_vals:
            b.rotation_euler = tuple(R(a) for a in v); b.keyframe_insert("rotation_euler", frame=max(1, int(f)))
    def noise(b, idx, deg, period, f0, f1):
        if b is None: return
        fc = next((c for c in fcurves(arm) if c.data_path == 'pose.bones["%s"].rotation_euler' % b.name and c.array_index == idx), None)
        if fc is None:
            b.keyframe_insert("rotation_euler", index=idx, frame=1)
            fc = next((c for c in fcurves(arm) if c.data_path == 'pose.bones["%s"].rotation_euler' % b.name and c.array_index == idx), None)
        if fc is None: return
        md = fc.modifiers.new("NOISE"); md.strength = R(deg) * 2; md.scale = period; md.phase = rnd.uniform(0, 100)
        md.use_restricted_range = True; md.frame_start = f0; md.frame_end = f1; md.blend_in = 3; md.blend_out = 5
    head, neck = pb(bm.get("head")), pb(bm.get("neck"))
    sp = [pb(n) for n in (bm.get("spines") or [])]
    turn = 18                                                     # face stays turned to the camera side (the face IS the shot)
    hv = [(1, (0, turn, 0)), (f_pain - 1, (0, turn, 0)), (f_pain + 4, (-8, turn + 12, 0))]
    f, sgn, amp = f_pain + 16, -1, 12                              # head tosses in pain, slowing down, never turning away
    while f < end - 6:
        hv.append((f, (rnd.uniform(-6, 2), turn + 4 + sgn * amp, rnd.uniform(-6, 6)))); sgn = -sgn; amp = max(6, amp * 0.85)
        f += rnd.randint(16, 24)
    key(head, hv); key(neck, [(fr, (x * 0.45, y * 0.4, z * 0.4)) for fr, (x, y, z) in hv])
    if sp:                                                        # chest jolts forward on the pain, then heaves
        key(sp[-1], [(1, (0, 0, 0)), (f_pain - 1, (0, 0, 0)), (f_pain + 4, (9, 0, 2)), (f_pain + 14, (4, 0, -1)),
                     (f_grab + 2, (7, 0, 1)), (f_grab + 16, (4, 0, 0)), (end, (3, 0, 0))])
        mid = sp[len(sp) // 2]
        for fr in range(f_pain, end, 14):                          # fast, shallow breathing
            mid.scale = (1.0, 1.0, 1.0) if ((fr - f_pain) // 14) % 2 == 0 else (1.03, 1.0, 1.04); mid.keyframe_insert("scale", frame=fr)
    for b in [*sp[1:], neck]:                                     # fever shivers
        for idx in (0, 2): noise(b, idx, 1.3, 2.6, f_pain + 2, end)
    noise(head, 0, 1.6, 3.0, f_pain + 2, end); noise(head, 1, 1.4, 3.4, f_pain + 2, end)
    for s_ in ("l", "r"):
        noise(pb("clavicle_" + s_) or pb(bm.get("clavicle" + s_)), 2, 2.0, 2.8, f_pain + 2, end)
    gs = HOOK.get("grab_side", "r"); fs = "l" if gs == "r" else "r"
    def fingers(side, f0, curl, tremble=True):
        for fn in ("index", "middle", "ring", "pinky"):
            for j, k_ in ((1, 1.0), (2, 1.25), (3, 0.9)):
                b = pb("%s_0%d_%s" % (fn, j, side))
                if b is None: continue
                key(b, [(1, (4, 0, 0)), (f0, (4, 0, 0)), (f0 + 6, (curl * k_, 0, 0)), (end, (curl * k_ * 0.95, 0, 0))])
                if tremble and j == 1: noise(b, 0, 2.5, 2.2, f0 + 6, end)
    fingers(gs, f_grab + 4, 42)                                   # claws into the chest
    fingers(fs, f_pain + 2, 30)                                   # the free hand clenches the sheet
    for s_ in ("l", "r"):
        noise(pb(bm.get("hand" + s_)), 0, 2.5, 2.4, f_pain + 2, end)

def _hook_face(meshes, f_pain, frames, sleep=True, f_grab=None, end=None):
    """Shape keys if the model has them (ARKit-style names): eyes shut while asleep, wince on the pain."""
    try:
        if _face_perform(meshes, f_pain, f_grab, end or frames, sleep): return
    except Exception as e: print("face perform failed", e); traceback.print_exc()
    want_sleep = {"blink": 1.0, "eyesclosed": 1.0, "eye_close": 1.0, "eyeclose": 1.0}
    want_pain = {"blink": 0.75, "squint": 1.0, "browdown": 1.0, "brow_down": 1.0, "browinnerup": 0.6, "frown": 0.8, "stretch": 0.6,
                 "sneer": 0.7, "jawopen": 0.25, "jaw_open": 0.25, "mouthpress": 0.5, "upperup": 0.5}
    for o in meshes:
        sk = o.data.shape_keys
        if not sk: continue
        for kb in sk.key_blocks[1:]:
            n = kb.name.lower().replace(" ", "")
            a = max([v for k, v in want_sleep.items() if k in n] or [0.0]) if sleep else 0.0
            b = max([v for k, v in want_pain.items() if k in n] or [0.0])
            if not (a or b): continue
            kb.value = a; kb.keyframe_insert("value", frame=1); kb.keyframe_insert("value", frame=f_pain)
            kb.value = b; kb.keyframe_insert("value", frame=f_pain + 4); kb.keyframe_insert("value", frame=frames)

def hook_camera(i, fx, f0, f1):
    T = HOOK["T"]
    if HOOK.get("type") == "car_skate":
        prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in CS_FX]
        cur = next((x for x in fx if x in CS_FX), None)
        if cur is None: return cs_camera(i, prev[-1:] or ["cride"], f0, f1, alt=True)
        return cs_camera(i, fx, f0, f1, alt=bool(prev) and prev[-1] == cur)
    if HOOK.get("type") == "mud_escape":
        prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in MUD_FX]
        cur = next((x for x in fx if x in MUD_FX), None)
        if cur is None: return mud_camera(i, prev[-1:] or ["mstep"], f0, f1, alt=True)
        return mud_camera(i, fx, f0, f1, alt=bool(prev) and prev[-1] == cur)
    if HOOK.get("type") == "roof_jump":
        if not any(x in RJ_FX for x in fx):
            prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in RJ_FX]
            return roof_camera(i, prev[-1:] or ["rstand"], f0, f1, alt=True)
        prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in RJ_FX]
        cur = next(x for x in fx if x in RJ_FX)
        return roof_camera(i, fx, f0, f1, alt=bool(prev) and prev[-1] == cur)
    if HOOK.get("type") == "lion_attack":
        if not any(x in LION_FX for x in fx):
            prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in LION_FX]
            return lion_camera(i, prev[-1:] or ["lsit"], f0, f1, alt=True)
        return lion_camera(i, fx, f0, f1)
    if HOOK.get("type") == "quake":
        if not any(x in QUAKE_FX for x in fx):
            prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in QUAKE_FX]
            return quake_camera(i, prev[-1:] or ["qcalm"], f0, f1, alt=True)
        return quake_camera(i, fx, f0, f1)
    if HOOK.get("type") == "hair_lift":
        if not any(x in HAIR_FX for x in fx):
            prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in HAIR_FX]
            return hair_camera(i, prev[-1:] or ["hairlift"], f0, f1, alt=True)
        return hair_camera(i, fx, f0, f1)
    if HOOK.get("type") == "wheelie":
        if not any(x in WHEELIE_FX for x in fx):                       # continuation chunk of the previous line
            prev = [x for f0_, f1_, fx_ in HOOK.get("sf", []) if f1_ < f0 for x in fx_ if x in WHEELIE_FX]
            return wheelie_camera(i, prev[-1:] or ["ride"], f0, f1, alt=True)
        return wheelie_camera(i, fx, f0, f1)
    if HOOK.get("type") == "touch_pain":
        if "touch" in fx: t, lens, a, b = T["hand"], 50, (0.32, -0.5, 0.14), (0.24, -0.38, 0.1)
        elif "ouch" in fx: t, lens, a, b = T["face"], 40, (0.42, -0.95, -0.12), (0.34, -0.78, -0.1)
        else: t, lens, a, b = T["grab"], 50, (0.16, -0.3, 0.1), (0.13, -0.25, 0.08)
        cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, t, 0.4)
        cam.data.lens = lens
        for f, v in ((f0, a), (f1, b)):
            cam.location = v; cam.keyframe_insert("location", frame=f)
        if "zoomin" in fx:
            cd = cam.data; cd.lens = 50; cd.keyframe_insert("lens", frame=f0); cd.lens = 240; cd.keyframe_insert("lens", frame=f1)
            HOOK["flash"].append(f1 + 1)
        return cam
    if "iv" in T:                                       # transfusion: bag + tube -> his face -> hand on chest -> dive into the IV vein
        if "sleep" in fx: t, lens, a, b = T["ivwide"], 24, (0.55, -1.65, 0.3), (0.45, -1.4, 0.25)   # from the foot side: pole at the frame edge
        elif "pain" in fx: t, lens, a, b = T["face"], 40, (0.6, -0.45, 0.7), (0.3, -0.22, 0.36)      # slow push down into his face
        elif "grab" in fx: t, lens, a, b = T["grab"], 38, (0.62, -0.5, 0.42), (0.48, -0.38, 0.33)
        elif "zoomin" in fx and "ivtrack" in T:                 # read the bag label (TYPE A) -> follow the blood down the tube -> into the vein
            t, lens, a, b = T["ivtrack"], 50, (0.12, -0.3, 0.03), (0.1, -0.2, 0.1)
            e = T["ivtrack"]; lb = HOOK.get("label", HOOK["bag"])
            pts = [(f0, lb), (int(f0 + (f1 - f0) * 0.4), lb), (int(f0 + (f1 - f0) * 0.6), HOOK.get("tube_mid1", lb)),
                   (int(f0 + (f1 - f0) * 0.8), HOOK.get("tube_mid", HOOK["iv"])), (f1, HOOK["iv"])]
            for f_, p_ in pts: e.location = p_; e.keyframe_insert("location", frame=f_)
        else: t, lens, a, b = T["iv"], 50, (0.3, -0.22, 0.24), (0.26, -0.19, 0.21)
        cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, t, 0.4)
        cam.data.lens = lens
        for f, v in ((f0, a), (f1, b)):
            cam.location = v; cam.keyframe_insert("location", frame=f)
        if "zoomin" in fx:
            cd = cam.data; cd.lens = 50; cd.keyframe_insert("lens", frame=f0); cd.keyframe_insert("lens", frame=max(f0 + 1, f1 - 10))
            cd.lens = 140 if "ivtrack" in T else 240; cd.keyframe_insert("lens", frame=f1)
            HOOK["flash"].append(f1 + 1)
        return cam
    # (preset, target, size, lens, start offset, end offset) - offsets in metres, +X = the side the actor's grabbing hand is on
    if "sleep" in fx: kind, t, sz, lens, a, b = "top_down", T["chest"], 0.42, 50, (0.1, -0.25, 1.35), (0.04, -0.12, 1.0)
    elif "pain" in fx: kind, t, sz, lens, a, b = "side_track", T["hip"], 0.8, 28, (0.85, -1.75, 1.15), (0.65, -1.4, 0.95)
    elif "grab" in fx: kind, t, sz, lens, a, b = "macro_push", T["grab"], 0.45, 40, (0.75, -0.45, 0.45), (0.55, -0.35, 0.32)
    else: kind, t, sz, lens, a, b = "macro_push", T["grab"], 0.38, 50, (0.5, -0.3, 0.32), (0.42, -0.25, 0.27)
    cam = make_camera("SS_CAM_%02d" % (i + 1), kind, f0, f1, t, sz)
    cam.data.lens = lens
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    if "zoomin" in fx:                                 # dive into the skin: lens rushes in, white flash into the body
        cd = cam.data; cd.lens = 50; cd.keyframe_insert("lens", frame=f0)
        cd.lens = 220; cd.keyframe_insert("lens", frame=f1)
        cd.dof.aperture_fstop = 2.8
        HOOK["flash"].append(f1 + 1)
    return cam

# ---------------- WHEELIE HOOK: procedural mountain bike + MPFB rider + park path + explainer overlays ----------------
WHEELIE_FX = ("wheelie", "ride", "crouch", "pull", "lift", "balance", "xbalance", "hold", "danger", "brake", "land")
FX_LIST += [x for x in WHEELIE_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in WHEELIE_FX if x not in HOOK_FX)
# per fx: (wheelie angle start, end [deg], speed m/s, rider lean [deg, + = forward over the bars], wobble)
WHEELIE_STATE = {
    "wheelie": (30, 31, 3.4, 34, 1.5), "ride": (0, 0, 3.8, 50, 0), "crouch": (0, 0, 3.2, 68, 0),
    "pull": (0, 12, 3.2, 26, 0), "lift": (12, 30, 3.0, 28, 0), "balance": (29, 31, 2.9, 33, 1.2),
    "xbalance": (30, 30, 1.4, 33, 0.6), "hold": (30, 31, 2.9, 33, 1.6), "danger": (32, 74, 2.6, 12, 0),
    "brake": (40, 16, 2.6, 36, 0), "land": (16, 0, 2.8, 48, 0)}

def _bm_tube(bm, p0, p1, r, mi, seg=12, r1=None):
    import bmesh
    from mathutils import Vector, Matrix
    p0, p1 = Vector(p0), Vector(p1); d = p1 - p0; L = d.length
    if L < 1e-6: return
    q = Vector((0, 0, 1)).rotation_difference(d.normalized())
    M = Matrix.Translation((p0 + p1) / 2) @ q.to_matrix().to_4x4()
    res = bmesh.ops.create_cone(bm, cap_ends=True, segments=seg, radius1=r, radius2=r1 if r1 is not None else r, depth=L, matrix=M)
    for f in {f for v in res["verts"] for f in v.link_faces}: f.material_index = mi; f.smooth = True

def _bm_torus(bm, c, R, r, mi, nu=48, nv=10, axis="Y", scale_r=(1.0, 1.0)):
    """Ring in the plane perpendicular to `axis` (wheels: axle along Y)."""
    from mathutils import Vector
    c = Vector(c); rows = []
    for i in range(nu):
        u = 2 * math.pi * i / nu; ring = []
        for j in range(nv):
            v = 2 * math.pi * j / nv
            rr = R + r * scale_r[0] * math.cos(v); h = r * scale_r[1] * math.sin(v)
            if axis == "Y": p = Vector((rr * math.cos(u), h, rr * math.sin(u)))
            else: p = Vector((rr * math.cos(u), rr * math.sin(u), h))
            ring.append(bm.verts.new(c + p))
        rows.append(ring)
    for i in range(nu):
        for j in range(nv):
            a, b = rows[i][j], rows[(i + 1) % nu][j]; c_, d = rows[(i + 1) % nu][(j + 1) % nv], rows[i][(j + 1) % nv]
            f = bm.faces.new((a, b, c_, d)); f.material_index = mi; f.smooth = True

def _bm_box(bm, c, dims, mi, rot=None):
    import bmesh
    from mathutils import Matrix
    M = Matrix.Translation(c) @ (rot.to_4x4() if rot is not None else Matrix.Identity(4)) @ Matrix.Diagonal((*dims, 1.0))
    res = bmesh.ops.create_cube(bm, size=1.0, matrix=M)
    for f in {f for v in res["verts"] for f in v.link_faces}: f.material_index = mi

def _bm_obj(name, C, bm, mats):
    me = D.meshes.new(name); bm.normal_update(); bm.to_mesh(me); bm.free()
    for m_ in mats: me.materials.append(m_)
    o = D.objects.new(name, me); C.objects.link(o); return o

def bike_build(C, paint=(0.75, 0.08, 0.04)):
    """Mountain bike in bike space: X forward, Z up, origin = rear tyre contact. Returns parts dict."""
    import bmesh
    from mathutils import Vector
    rW = 0.34; WB = 1.08
    paint_m = principled_mat("SS_W_Paint", paint, rough=0.25); _sock(next(n for n in paint_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Coat Weight", "Clearcoat"], 0.8)
    rubber = principled_mat("SS_W_Rubber", (0.025, 0.025, 0.027), rough=0.85)
    alu = principled_mat("SS_W_Alu", (0.62, 0.63, 0.66), rough=0.3); _sock(next(n for n in alu.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    dark = principled_mat("SS_W_Dark", (0.04, 0.04, 0.045), rough=0.45)
    seat_m = principled_mat("SS_W_Seat", (0.03, 0.03, 0.03), rough=0.6)
    R, F = Vector((0, 0, rW)), Vector((WB, 0, rW)); BB = Vector((0.43, 0, 0.30))
    sdir = Vector((-0.292, 0, 0.956)); ST = BB + sdir * 0.48; S = BB + sdir * 0.70
    H1, H2 = Vector((0.90, 0, 0.84)), Vector((0.945, 0, 0.71))      # real MTB reach (~0.47 m), hands reach the grips
    P = {}
    bm = bmesh.new()                                                   # frame (one mesh, one material set)
    for a, b, r in ((ST, H1, 0.021), (BB, H2, 0.026), (BB, ST, 0.02), (H1 + Vector((0.0, 0, 0.05)), H2 + Vector((0, 0, -0.03)), 0.024)):
        _bm_tube(bm, a, b, r, 0)
    for s_ in (-1, 1):                                                 # chain + seat stays, fork legs
        _bm_tube(bm, BB + Vector((0, s_ * 0.03, 0)), R + Vector((0, s_ * 0.06, 0)), 0.011, 0)
        _bm_tube(bm, ST + Vector((0, s_ * 0.015, 0)), R + Vector((0, s_ * 0.06, 0)), 0.01, 0)
        _bm_tube(bm, H2 + Vector((0, s_ * 0.03, 0)), F + Vector((0, s_ * 0.055, 0)), 0.016, 2, r1=0.012)
    _bm_tube(bm, ST, S + Vector((0, 0, -0.03)), 0.0135, 2)            # seatpost
    stem0 = H1 + Vector((-0.012, 0, 0.07)); stem1 = stem0 + Vector((0.05, 0, 0.015))
    _bm_tube(bm, H1, stem0, 0.016, 3); _bm_tube(bm, stem0, stem1, 0.017, 3)
    bar = [stem1 + Vector((0.0, y, 0.01 + abs(y) * 0.05)) for y in (-0.36, 0, 0.36)]
    _bm_tube(bm, bar[0], bar[2], 0.0115, 3, seg=10)
    for s_ in (-1, 1):                                                 # grips
        g0 = stem1 + Vector((0, s_ * 0.24, 0.022)); g1 = stem1 + Vector((0, s_ * 0.36, 0.028))
        _bm_tube(bm, g0, g1, 0.017, 4)
    _bm_tube(bm, R + Vector((0, -0.08, 0)), R + Vector((0, 0.08, 0)), 0.006, 2)     # axles
    _bm_tube(bm, F + Vector((0, -0.065, 0)), F + Vector((0, 0.065, 0)), 0.006, 2)
    sad = S + Vector((0.02, 0, 0.015))                                 # saddle: tapered, slightly domed
    res = bmesh.ops.create_uvsphere(bm, u_segments=20, v_segments=10, radius=1.0)
    for v in res["verts"]:
        x, y, z = v.co; w = 0.075 if x < 0 else 0.075 - 0.05 * x
        v.co = sad + Vector((x * 0.14 + 0.02, y * max(0.025, w), z * 0.025))
    for f in {f for v in res["verts"] for f in v.link_faces}: f.material_index = 1; f.smooth = True
    _bm_box(bm, Vector((0.08, 0.0, 0.47)), (0.05, 0.012, 0.012), 2)  # rear brake caliper mount
    frame = _bm_obj("SS_W_Frame", C, bm, [paint_m, seat_m, alu, dark, rubber])
    for p_ in frame.data.polygons: p_.use_smooth = True
    def wheel(name, c):
        bm = bmesh.new(); z0 = Vector((0, 0, 0))
        _bm_torus(bm, z0, rW - 0.028, 0.028, 0, nu=64, nv=12)                       # tyre
        _bm_torus(bm, z0, rW - 0.06, 0.011, 1, nu=64, nv=8, scale_r=(1.4, 0.8))     # rim
        _bm_tube(bm, Vector((0, -0.045, 0)), Vector((0, 0.045, 0)), 0.02, 1)        # hub
        for k in range(28):                                                         # spokes, laced from both flanges
            a = 2 * math.pi * k / 28; sd = 1 if k % 2 else -1
            _bm_tube(bm, Vector((0.018 * math.cos(a + 0.4 * sd), sd * 0.035, 0.018 * math.sin(a + 0.4 * sd))),
                     Vector(((rW - 0.065) * math.cos(a), 0.0, (rW - 0.065) * math.sin(a))), 0.0013, 1, seg=4)
        for k in range(44):                                                         # knobby tread blocks
            a = 2 * math.pi * k / 44
            for y_ in ((-0.016, 0.016) if k % 2 else (0.0,)):
                c_ = Vector(((rW - 0.002) * math.cos(a), y_, (rW - 0.002) * math.sin(a)))
                from mathutils import Matrix
                _bm_box(bm, c_, (0.014, 0.012, 0.008), 0, rot=Matrix.Rotation(-a + math.pi / 2, 3, "Y"))
        o = _bm_obj(name, C, bm, [rubber, alu]); o.location = c
        for p_ in o.data.polygons: p_.use_smooth = True
        return o
    P["wr"] = wheel("SS_W_WheelR", R); P["wf"] = wheel("SS_W_WheelF", F)
    bm = bmesh.new()                                                   # crankset: arms + chainring (drive side = rider's right = -Y)
    _bm_torus(bm, Vector((0, -0.07, 0)), 0.095, 0.006, 0, nu=48, nv=6)
    for k in range(5): a = 2 * math.pi * k / 5; _bm_tube(bm, Vector((0, -0.07, 0)), Vector((0.09 * math.cos(a), -0.07, 0.09 * math.sin(a))), 0.006, 0)
    _bm_tube(bm, Vector((0, -0.08, 0)), Vector((0, 0.08, 0)), 0.012, 0)
    _bm_tube(bm, Vector((0, -0.08, 0)), Vector((0.17, -0.08, 0)), 0.011, 1)
    _bm_tube(bm, Vector((0, 0.08, 0)), Vector((-0.17, 0.08, 0)), 0.011, 1)
    crank = _bm_obj("SS_W_Crank", C, bm, [alu, dark]); crank.location = BB
    pedals = []
    for nm, x, y in (("SS_W_PedalR", 0.17, -0.13), ("SS_W_PedalL", -0.17, 0.13)):
        bm = bmesh.new(); _bm_box(bm, Vector((0, 0, 0)), (0.1, 0.095, 0.022), 0)
        pd = _bm_obj(nm, C, bm, [dark]); pd.parent = crank; pd.location = (x, y, 0); pedals.append(pd)
    bm = bmesh.new()                                                   # chain (stretched loop) + rear cassette
    _bm_torus(bm, Vector((0, -0.07, 0)), 0.045, 0.012, 0, nu=24, nv=6)
    cas = _bm_obj("SS_W_Cassette", C, bm, [alu]); cas.parent = P["wr"]; cas.location = (0, 0, 0)
    chain = D.curves.new("SS_W_Chain", "CURVE"); chain.dimensions = "3D"; chain.bevel_depth = 0.004
    sp = chain.splines.new("POLY"); pts = [BB + Vector((0.0, -0.07, 0.095)), R + Vector((0, -0.07, 0.048)), R + Vector((0, -0.07, -0.048)), BB + Vector((0.0, -0.07, -0.095))]
    sp.points.add(len(pts) - 1)
    for p_, c in zip(sp.points, pts): p_.co = (*c, 1)
    sp.use_cyclic_u = True; chain.materials.append(dark); ch = D.objects.new("SS_W_Chain", chain); C.objects.link(ch)
    glow = principled_mat("SS_W_BrakeGlow", (0.2, 0.02, 0.02), rough=0.4, emit=(1.0, 0.15, 0.05), emit_strength=0.0)
    bm = bmesh.new(); _bm_torus(bm, Vector((0, 0.07, 0)), 0.075, 0.004, 0, nu=40, nv=4)   # rear disc rotor (+Y side)
    rotor = _bm_obj("SS_W_Rotor", C, bm, [alu]); rotor.parent = P["wr"]
    bm = bmesh.new(); _bm_box(bm, Vector((0, 0, 0)), (0.05, 0.02, 0.03), 0)
    cal = _bm_obj("SS_W_Caliper", C, bm, [glow]); cal.location = R + Vector((-0.03, 0.075, 0.07))
    lever = None
    bm = bmesh.new(); _bm_tube(bm, Vector((0, 0, 0)), Vector((0.06, 0.07, -0.012)), 0.005, 0)   # brake lever on the left grip
    lever = _bm_obj("SS_W_Lever", C, bm, [glow]); lever.location = stem1 + Vector((0.005, 0.2, 0.02))
    P.update(frame=frame, crank=crank, pedals=pedals, chain=ch, caliper=cal, lever=lever, glow=glow,
             R=R, F=F, BB=BB, S=S, sad=sad, rW=rW, grips=[stem1 + Vector((0.0, s_ * 0.30, 0.025)) for s_ in (-1, 1)], stem=stem1)
    return P

def _tree_meshes(C):
    """Two low-cost park trees + a bush (shared meshes, linked duplicates are cheap)."""
    import bmesh
    from mathutils import Vector, noise
    bark = principled_mat("SS_W_Bark", (0.16, 0.1, 0.06), rough=0.9)
    leaf = principled_mat("SS_W_Leaf", (0.09, 0.2, 0.05), rough=0.7)
    _sock(next(n for n in leaf.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Subsurface Weight", "Subsurface"], 0.15)
    out = []
    for k, (h, rr) in enumerate(((3.6, 1.5), (2.8, 1.2), (0.0, 0.7))):
        bm = bmesh.new()
        if h: _bm_tube(bm, (0, 0, 0), (0, 0, h), 0.11, 0, seg=10, r1=0.07)
        for j in range(4 if h else 3):
            c = Vector((math.cos(j * 2.1) * rr * 0.35, math.sin(j * 2.1) * rr * 0.35, (h if h else rr * 0.6) + (j % 2) * rr * 0.3))
            res = bmesh.ops.create_icosphere(bm, subdivisions=3, radius=rr * (0.75 if j else 0.95))
            for v in res["verts"]:
                n_ = noise.noise(v.co * 1.7 + Vector((k * 3.1, j, 0)))
                v.co = c + v.co * (1 + 0.22 * n_)
            for f in {f for v in res["verts"] for f in v.link_faces}: f.material_index = 1; f.smooth = True
        o = _bm_obj("SS_W_TreeSrc%d" % k, C, bm, [bark, leaf]); o.hide_render = o.hide_viewport = True; out.append(o)
    return out

def block_hook_wheelie(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.76; rnd = random.Random(7)
    # ---- park: grass, a path along X, trees + bushes, sun
    grass = _hook_mat("SS_W_Grass", (0.11, 0.24, 0.06), 0.95, 0.4)
    path = _hook_mat("SS_W_Path", (0.32, 0.31, 0.3), 0.85, 0.25)
    curb = _hook_mat("SS_W_Curb", (0.55, 0.54, 0.52), 0.8, 0.1)
    L0, L1 = -15.0, 75.0
    _box("SS_W_Grass", C, O + Vector(((L0 + L1) / 2, 0, -0.06)), (L1 - L0 + 60, 70, 0.1), grass)
    _box("SS_W_Path", C, O + Vector(((L0 + L1) / 2, 0, -0.005)), (L1 - L0 + 60, 2.6, 0.02), path)
    for s_ in (-1, 1): _box("SS_W_Curb%d" % (s_ + 1), C, O + Vector(((L0 + L1) / 2, s_ * 1.35, 0.01)), (L1 - L0 + 60, 0.12, 0.05), curb)
    srcs = []
    x = L1 + 999                                                       # (procedural trees off: the photo HDRI is the backdrop)
    while x < L1 + 25:
        for s_ in (-1, 1):
            if rnd.random() < 0.8:
                src = srcs[rnd.randrange(3)]
                t = D.objects.new("SS_W_Tree", src.data); C.objects.link(t)
                t.location = O + Vector((x + rnd.uniform(-2, 2), s_ * rnd.uniform(4.0, 14.0), 0)); t.rotation_euler.z = rnd.uniform(0, 6.3)
                sc = rnd.uniform(0.8, 1.3); t.scale = (sc, sc, sc)
        x += rnd.uniform(4.5, 8.0)
    sun = D.lights.new("SS_W_Sun", "SUN"); sun.energy = 3.2; sun.angle = math.radians(2.5); sun.color = (1.0, 0.95, 0.86)
    so = D.objects.new("SS_W_Sun", sun); C.objects.link(so); so.rotation_euler = (math.radians(50), math.radians(10), math.radians(-35))
    # ---- bike rig: ROOT (rides along X) -> PIVOT at the rear contact (wheelie angle) -> bike + rider
    root = D.objects.new("SS_W_Root", None); C.objects.link(root); root.location = O
    axle = D.objects.new("SS_W_Pivot", None); C.objects.link(axle); axle.parent = root; axle.rotation_mode = "XYZ"
    axle.location = (0, 0, 0.34)                                      # a wheelie turns about the REAR AXLE (tyre stays on the ground)
    piv = D.objects.new("SS_W_Body", None); C.objects.link(piv); piv.parent = axle; piv.location = (0, 0, -0.34)
    P = bike_build(C)
    for o in [P["frame"], P["wr"], P["wf"], P["crank"], P["chain"], P["caliper"], P["lever"]]:
        o.parent = piv
    T = {}
    def tgt(name, loc, parent):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.parent = parent; e.location = loc; T[name] = e; return e
    tgt("rider", Vector((0.3, 0, 1.2)), piv); tgt("bike", Vector((0.55, 0, 0.65)), piv); tgt("hands", P["grips"][0], piv)
    tgt("front", P["F"] + Vector((0, 0, -0.2)), piv); tgt("hub", Vector((P["F"].x - 0.25, 0, 0.45)), root); tgt("lever", P["grips"][1] + Vector((0.03, -0.02, 0)), piv)
    tgt("mid", Vector((0.35, 0, 0.85)), root); tgt("rear", Vector((0, 0, 0.3)), root); tgt("back", Vector((-0.3, 0, 1.0)), root)
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="wheelie", P=P, root=root, piv=axle)
    # ---- rider
    arm = None
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        hz = max(p.z for p in pts) - min(p.z for p in pts); k = H / max(hz, 1e-6)
        actor_root.scale = tuple(v * k for v in actor_root.scale); bpy.context.view_layer.update()
        bm = _bone_map(arm) if arm else {}
        if arm and all(x in bm for x in ("head", "upperarml", "upperarmr", "thighl", "thighr", "forearml", "forearmr", "shinl", "shinr")):
            up = (_wpos(arm, bm["head"]) - (_wpos(arm, bm["thighl"]) + _wpos(arm, bm["thighr"])) / 2).normalized()
            left = _wpos(arm, bm["upperarml"]) - _wpos(arm, bm["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()          # actor -> (left X, up Y, front Z)
            Tm = Matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0)))                          # -> left +Y, up +Z, front +X
            actor_root.matrix_world = (Tm @ Rm).to_4x4() @ actor_root.matrix_world; bpy.context.view_layer.update()
            pel = (_wpos(arm, bm["thighl"]) + _wpos(arm, bm["thighr"])) / 2
            seat_w = piv.matrix_world @ (P["sad"] + Vector((-0.03, 0, 0.085)))
            actor_root.location += seat_w - pel; bpy.context.view_layer.update()
            Mw = actor_root.matrix_world.copy(); actor_root.parent = piv; actor_root.matrix_world = Mw
            bpy.context.view_layer.update()
            _wheelie_rider_rig(arm, bm, P, piv, C)
            _wheelie_helmet(arm, bm, C)
    # ---- animation per segment (continuation chunks extend their parent fx)
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in WHEELIE_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "ride", f0, f1])
    HOOK["segs"] = segs
    _wheelie_animate(segs, P, root, axle, arm, frames, rnd)
    if arm:
        try: _wheelie_reach(arm, segs)
        except Exception as e: print("reach solve failed", e); traceback.print_exc()
        _wheelie_face(actor_root, segs, frames)
    _wheelie_overlays(segs, P, root, piv, C, frames)

def _wheelie_rider_rig(arm, bm, P, piv, C):
    from mathutils import Vector
    def empty(name, loc, parent):
        e = D.objects.new(name, None); C.objects.link(e); e.parent = parent; e.location = loc; e.empty_display_size = 0.04; return e
    def ik(bone, target, pole, pole_angle=-90.0):
        c = arm.pose.bones[bone].constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = 2
        c.pole_angle = math.radians(pole_angle); return c
    side_of = lambda s_: -1 if s_ == "r" else 1                          # rider faces +X: his left = +Y
    for s_ in ("l", "r"):
        g = P["grips"][0 if s_ == "r" else 1]
        wrist = empty("SS_W_IK_Hand_" + s_, g + Vector((-0.045, -side_of(s_) * 0.02, 0.025)), piv)
        elbow = empty("SS_W_IK_Elbow_" + s_, Vector((P["S"].x + 0.05, side_of(s_) * 0.55, 1.05)), piv)
        ik(bm["forearm" + s_], wrist, elbow)
        hb = bm.get("hand" + s_)
        if hb:                                                          # hand wraps the grip
            dt = arm.pose.bones[hb].constraints.new("DAMPED_TRACK"); dt.target = empty("SS_W_HandAim_" + s_, g + Vector((0.03, side_of(s_) * 0.05, -0.02)), piv); dt.track_axis = "TRACK_Y"
        for fn in ("index", "middle", "ring", "pinky", "thumb"):
            for j in (1, 2, 3):
                pb = arm.pose.bones.get("%s_0%d_%s" % (fn, j, s_))
                if pb: pb.rotation_mode = "XYZ"; pb.rotation_euler = (math.radians(55 if fn != "thumb" else 20), 0, 0)
        pedal = P["pedals"][0 if s_ == "r" else 1]
        ank = empty("SS_W_IK_Foot_" + s_, Vector((-0.1, 0, 0.075)), pedal)            # ball of the foot on the pedal
        knee = empty("SS_W_IK_Knee_" + s_, Vector((P["BB"].x + 0.7, side_of(s_) * 0.2, 0.95)), piv)
        ik(bm["shin" + s_], ank, knee)
        fb = bm.get("foot" + s_)
        if fb:
            dt = arm.pose.bones[fb].constraints.new("DAMPED_TRACK"); dt.target = empty("SS_W_FootAim_" + s_, Vector((0.12, 0, 0.0)), pedal); dt.track_axis = "TRACK_Y"
    HOOK["arm"] = arm; HOOK["bm"] = bm

def _wheelie_helmet(arm, bm, C):
    import bmesh
    from mathutils import Vector, Matrix
    if "head" not in bm: return
    pb = arm.pose.bones[bm["head"]]; bpy.context.view_layer.update()
    hw = arm.matrix_world @ pb.head; ht = arm.matrix_world @ pb.tail; up = (ht - hw).normalized(); L = (ht - hw).length
    bmh = bmesh.new(); bmesh.ops.create_uvsphere(bmh, u_segments=28, v_segments=16, radius=1.0)
    bmesh.ops.bisect_plane(bmh, geom=bmh.verts[:] + bmh.edges[:] + bmh.faces[:], plane_co=(0, 0, -0.15), plane_no=(0, 0, 1), clear_inner=True)
    for v in bmh.verts: v.co = Vector((v.co.x * 0.125, v.co.y * 0.105, v.co.z * 0.115))
    shell = principled_mat("SS_W_Helmet", (0.05, 0.25, 0.75), rough=0.3)
    _sock(next(n for n in shell.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Coat Weight", "Clearcoat"], 1.0)
    o = _bm_obj("SS_W_Helmet", C, bmh, [shell]); sd = o.modifiers.new("Thick", "SOLIDIFY"); sd.thickness = 0.012
    for p_ in o.data.polygons: p_.use_smooth = True
    q = Vector((0, 0, 1)).rotation_difference(up); M = q.to_matrix().to_4x4(); M.translation = hw + up * L * 0.62
    o.parent = arm; o.parent_type = "BONE"; o.parent_bone = bm["head"]; bpy.context.view_layer.update(); o.matrix_world = M

def _wheelie_animate(segs, P, root, piv, arm, frames, rnd):
    from mathutils import Vector
    O = Vector(HOOK["O"]); rW = P["rW"]; circ = 2 * math.pi * rW; gear = 2.1
    wr, wf, crank, pedals = P["wr"], P["wf"], P["crank"], P["pedals"]
    for o in (wr, wf, crank) + tuple(pedals): o.rotation_mode = "XYZ"
    sp = [arm.pose.bones.get(n) for n in (HOOK.get("bm") or {}).get("spines", [])] if arm else []
    head = arm.pose.bones.get(HOOK["bm"].get("head")) if arm else None
    for b in sp + [head]:
        if b is not None: b.rotation_mode = "XYZ"
    ease = lambda t: t * t * (3 - 2 * t)
    for si, (fx, f0, f1) in enumerate(segs):
        a0, a1, v, lean, wob = WHEELIE_STATE.get(fx, WHEELIE_STATE["ride"])
        x0 = rnd.uniform(0, 30); dist = 0.0; n = max(1, f1 - f0)
        for f in range(f0, f1 + 1):
            t = (f - f0) / n
            if fx == "pull": th = 0 if t < 0.55 else a1 * ease((t - 0.55) / 0.45)
            elif fx == "danger": th = a0 + (a1 - a0) * t ** 2.2
            elif fx == "land":
                th = a0 * (1 - ease(min(1, t / 0.7)))
            else: th = a0 + (a1 - a0) * ease(t)
            th += wob * math.sin(f * 0.21 + si) * (1 if fx not in ("pull", "lift", "land", "danger") else 0)
            dist += v / 30.0
            root.location = O + Vector((x0 + dist, 0, 0)); root.keyframe_insert("location", frame=f)
            piv.rotation_euler = (0, -math.radians(th), 0); piv.keyframe_insert("rotation_euler", index=1, frame=f)
            wr.rotation_euler.y = dist / rW; wr.keyframe_insert("rotation_euler", index=1, frame=f)
            wf.rotation_euler.y = dist / rW; wf.keyframe_insert("rotation_euler", index=1, frame=f)
            ca = dist / circ * 2 * math.pi / gear
            if fx == "pull" and t > 0.45: ca += math.radians(80) * ease(min(1, (t - 0.45) / 0.25))   # the power stroke
            crank.rotation_euler.y = ca; crank.keyframe_insert("rotation_euler", index=1, frame=f)
            for pd in pedals: pd.rotation_euler.y = -ca; pd.keyframe_insert("rotation_euler", index=1, frame=f)
        for b_i, b in enumerate(sp):                                    # body lean (seat is tilted with the bike: lean back = smaller curl)
            for f, ln in ((f0, lean if fx != "pull" else 68), (f0 + int(n * 0.55) if fx == "pull" else f0 + n // 2, lean), (f1, lean)):
                b.rotation_euler = (math.radians(ln / max(1, len(sp))), 0, 0); b.keyframe_insert("rotation_euler", frame=f)
        if head is not None:                                            # eyes stay on the path ahead
            for f in (f0, f1):
                th_ = WHEELIE_STATE.get(fx, WHEELIE_STATE["ride"])[0 if f == f0 else 1]
                head.rotation_euler = (math.radians(-0.6 * lean + 0.7 * th_ + 4), 0, 0); head.keyframe_insert("rotation_euler", frame=f)
    for o in (root, piv, wr, wf, crank) + tuple(pedals):
        for fc in fcurves(o):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"

def _wheelie_reach(arm, segs):
    """Hands must really hold the grips: at every spine key, bend the back forward until both wrists are within arm's
    reach of their grip targets (any rider height / any bike size)."""
    bm = HOOK["bm"]; sp = [arm.pose.bones[n] for n in bm.get("spines", []) if n in arm.pose.bones]
    if not sp: return
    sc = bpy.context.scene; S = arm.matrix_world.to_scale()[0]
    reach = min((arm.pose.bones[bm["upperarm" + s_]].length + arm.pose.bones[bm["forearm" + s_]].length) * S for s_ in ("l", "r")) * 0.97
    tg = {s_: D.objects["SS_W_IK_Hand_" + s_] for s_ in ("l", "r")}
    fcs = {b.name: next((c for c in fcurves(arm) if c.data_path == 'pose.bones["%s"].rotation_euler' % b.name and c.array_index == 0), None) for b in sp}
    keys = sorted({int(round(k.co.x)) for c in fcs.values() if c for k in c.keyframe_points})
    for f in keys:
        for it in range(14):
            sc.frame_set(f)
            d = max((tg[s_].matrix_world.translation - arm.matrix_world @ arm.pose.bones[bm["upperarm" + s_]].head).length for s_ in ("l", "r"))
            if d <= reach: break
            step = math.radians(min(6.0, max(1.5, (d - reach) * 40)))
            for c in fcs.values():
                if c is None: continue
                for k in c.keyframe_points:
                    if int(round(k.co.x)) == f: k.co.y += step; k.handle_left.y += step; k.handle_right.y += step
            for c in fcs.values():
                if c: c.update()

def _wheelie_face(actor_root, segs, frames):
    meshes = [o for o in [actor_root] + list(actor_root.children_recursive) if o.type == "MESH" and o.data.shape_keys]
    for o in meshes:
        kbs = {kb.name: kb for kb in o.data.shape_keys.key_blocks[1:]}
        def setk(base, f, v):
            for nm in (base, base + "Left", base + "Right"):
                if nm in kbs: kbs[nm].value = v; kbs[nm].keyframe_insert("value", frame=f)
        if "browDownLeft" not in kbs: continue
        for fx, f0, f1 in segs:
            focus = dict(browDown=0.35, mouthPress=0.35, eyeSquint=0.25, eyeWide=0.0, jawOpen=0.0, browInnerUp=0.0)
            if fx in ("pull", "lift"): focus.update(browDown=0.7, mouthPress=0.6, eyeSquint=0.5, jawOpen=0.1)
            if fx == "danger": focus.update(browDown=0.0, eyeWide=0.85, browInnerUp=0.9, jawOpen=0.35, mouthPress=0.0, eyeSquint=0.0)
            if fx in ("wheelie", "land"): focus.update(browDown=0.15, mouthPress=0.0)
            for k_, v_ in focus.items(): setk(k_, f0, v_); setk(k_, f1, v_)

def _arrow_mesh(name, C, mat):
    import bmesh
    from mathutils import Vector
    bm = bmesh.new(); _bm_tube(bm, (0, 0, 0), (0, 0, 0.22), 0.018, 0); _bm_tube(bm, (0, 0, 0.22), (0, 0, 0.32), 0.045, 0, r1=0.0)
    return _bm_obj(name, C, bm, [mat])

def _wheelie_overlays(segs, P, root, piv, C, frames):
    """Explainer graphics: centre-of-mass dot + balance line over the rear contact, effort arrows, brake glow."""
    from mathutils import Vector
    yel = principled_mat("SS_W_CoM", (1.0, 0.85, 0.2), rough=0.4, emit=(1.0, 0.8, 0.15), emit_strength=6.0)
    line_m = principled_mat("SS_W_Line", (0.2, 1.0, 0.3), rough=0.5, emit=(0.2, 1.0, 0.35), emit_strength=4.0)
    cyan = principled_mat("SS_W_Arrow", (0.2, 0.9, 1.0), rough=0.4, emit=(0.2, 0.85, 1.0), emit_strength=5.0)
    dot = D.objects.new("SS_W_CoMDot", D.meshes.get("SS_W_dot") or _icosphere_mesh("SS_W_dot", 3)); C.objects.link(dot)
    if not dot.data.materials: dot.data.materials.append(yel)
    dot.parent = root; dot.scale = (0.055, 0.055, 0.055)
    import bmesh
    bm = bmesh.new()
    for k in range(16):                                                 # dashed vertical line from the rear contact
        _bm_tube(bm, (0, 0, 0.1 * k), (0, 0, 0.1 * k + 0.06), 0.008, 0, seg=8)
    ln = _bm_obj("SS_W_BalanceLine", C, bm, [line_m]); ln.parent = root; ln.location = (0, 0.0, 0.0)
    bm = bmesh.new(); _bm_torus(bm, Vector((0, 0, 0)), 0.12, 0.008, 0, nu=32, nv=6, axis="Z")
    ring = _bm_obj("SS_W_ContactRing", C, bm, [line_m]); ring.parent = root; ring.location = (0, 0, 0.01)
    pv = next((n for n in line_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    ec = next((s_ for s_ in pv.inputs if s_.name in ("Emission Color", "Emission")), None) if pv else None
    pull = _arrow_mesh("SS_W_ArrowPull", C, cyan); pull.parent = piv
    pull.location = P["grips"][0] + Vector((0.08, -0.12, 0.05)); pull.rotation_euler = (0, math.radians(-65), 0)
    push = _arrow_mesh("SS_W_ArrowPush", C, cyan); push.parent = piv
    push.location = P["BB"] + Vector((0.2, -0.2, 0.35)); push.rotation_euler = (0, math.radians(180), 0)
    shows = {"dot": [], "line": [], "pull": []}
    for fx, f0, f1 in segs:
        if fx in ("balance", "xbalance", "hold", "danger", "wheelie"): shows["dot"].append((f0, f1 + 1))
        if fx in ("balance", "xbalance", "danger"): shows["line"].append((f0, f1 + 1))
        if fx == "pull": shows["pull"].append((f0, f1 + 1))
        # dot rides above the rear contact when balanced, slides behind it in the danger shot
        if fx == "danger":
            for f, x in ((f0, 0.0), (f1, -0.45)): dot.location = (x, 0, 1.05); dot.keyframe_insert("location", frame=f)
            if ec:
                ec.default_value = (0.2, 1.0, 0.35, 1); ec.keyframe_insert("default_value", frame=f0)
                ec.default_value = (1.0, 0.1, 0.05, 1); ec.keyframe_insert("default_value", frame=f0 + int((f1 - f0) * 0.4))
                ec.default_value = (1.0, 0.1, 0.05, 1); ec.keyframe_insert("default_value", frame=f1)
                ec.default_value = (0.2, 1.0, 0.35, 1); ec.keyframe_insert("default_value", frame=f1 + 1)
        else:
            dot.location = (0.0 if fx != "lift" else 0.25, 0, 1.05); dot.keyframe_insert("location", frame=f0); dot.keyframe_insert("location", frame=f1)
        if fx == "brake":                                               # rear brake glows while he squeezes it
            for nm, val in ((f0, 0.0), (f0 + 8, 9.0), (f1 - 4, 9.0), (f1, 0.0)):
                b_ = next(n for n in P["glow"].node_tree.nodes if n.type == "BSDF_PRINCIPLED")
                s_ = next((x for x in b_.inputs if x.name == "Emission Strength"), None)
                if s_: s_.default_value = val; s_.keyframe_insert("default_value", frame=nm)
            P["lever"].rotation_mode = "XYZ"
            for f, a in ((f0, 0), (f0 + 8, -14), (f1 - 4, -14), (f1, 0)):
                P["lever"].rotation_euler = (0, 0, math.radians(a)); P["lever"].keyframe_insert("rotation_euler", frame=f)
    for o, key in ((dot, "dot"), (ln, "line"), (ring, "line")):
        key_visibility(o, shows[key], True) if shows[key] else key_visibility(o, [], True)
    for o in (pull, push):
        if shows["pull"]:
            key_visibility(o, shows["pull"], True)
            for f0, f1 in shows["pull"]:
                o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=f0); o.scale = (1.3, 1.3, 1.3); o.keyframe_insert("scale", frame=f0 + 6)
                o.scale = (1, 1, 1); o.keyframe_insert("scale", frame=f0 + 10); o.keyframe_insert("scale", frame=f1 - 1)
        else: key_visibility(o, [], True)

def wheelie_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in WHEELIE_FX), "ride")
    # (target, lens, start offset, end offset)
    tab = {"wheelie": ("mid", 32, (-1.5, -2.7, -0.4), (0.9, -2.5, -0.35)), "ride": ("rider", 35, (3.0, -2.5, -0.1), (2.4, -2.0, -0.15)),
           "crouch": ("rider", 40, (0.8, -2.0, -0.1), (0.4, -1.6, -0.12)), "pull": ("rider", 30, (0.6, -2.6, -0.25), (0.35, -2.2, -0.3)),
           "lift": ("front", 30, (0.9, -1.5, -0.12), (0.5, -1.2, -0.08)), "balance": ("mid", 32, (0.3, -3.4, -0.1), (0.1, -2.9, -0.1)),
           "xbalance": ("mid", 34, (-0.6, -3.2, 0.25), (0.6, -3.0, 0.1)), "hold": ("rider", 35, (-2.7, -2.1, 0.1), (-2.2, -1.7, 0.05)),
           "danger": ("back", 35, (0.2, -3.3, -0.15), (0.1, -2.9, -0.15)), "brake": ("lever", 45, (0.35, 0.9, 0.12), (0.26, 0.7, 0.08)),
           "land": ("hub", 30, (0.9, -1.5, 0.15), (0.6, -1.2, 0.12))}
    tn, lens, a, b = tab.get(x_, tab["ride"])
    if alt:                                                             # a continuation chunk: cut to a wide side angle
        tn, lens, a, b = "mid", 30, (0.8, -4.0, -0.1), (-0.4, -3.7, -0.1)
    t = T[tn]
    if x_ == "wheelie" and not alt:                                     # pass-by: camera holds still, the bike rides through
        root = HOOK["root"]; fc = {f.array_index: f for f in fcurves(root) if f.data_path == "location"}
        xm = fc[0].evaluate((f0 + f1) / 2) if 0 in fc else root.location.x
        st = D.objects.new("SS_FOCUS_HOOK_pass%02d" % i, None); coll("SS_CAMERAS").objects.link(st)
        st.location = Vector_((xm + 0.35, 0, 0.85)); t_cam = st
    else: t_cam = t
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, t_cam, 0.4)
    cam.data.lens = lens
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    tr = next((c for c in cam.constraints if c.type == "TRACK_TO"), None)
    if tr and t_cam is not t: tr.target = T["rider"]; cam.data.dof.focus_object = T["rider"]
    cam.data.dof.aperture_fstop = 2.8
    return cam

def Vector_(v):
    from mathutils import Vector
    return Vector(v)

# ---------------- HAIR KIT: woman lifts a crate by her ponytail + magnified hair sets (one strand, keratin, 100 hairs, 12 t, root) ----------------
HAIR_FX = ("hairlift", "hairrise", "onehair", "onehair2", "keratin", "hundred", "wholehead", "wholehead2", "root", "root2", "hairshare", "hairend")
FX_LIST += [x for x in HAIR_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in HAIR_FX if x not in HOOK_FX)

def _label(name, C, body, size, loc, rot, col, emit=0.0):
    cu = D.curves.new(name, "FONT"); cu.body = body; cu.size = size; cu.align_x = "CENTER"; cu.align_y = "CENTER"; cu.extrude = size * 0.04
    fnt = next((f for f in CAPTION_FONTS if os.path.exists(f)), None)
    if fnt:
        try: cu.font = D.fonts.load(fnt, check_existing=True)
        except Exception: pass
    cu.materials.append(principled_mat(name + "_m", col, rough=0.5, emit=col if emit else None, emit_strength=emit))
    t = D.objects.new(name, cu); C.objects.link(t); t.location = loc; t.rotation_euler = rot; return t

def _set_light(C, name, loc, aim, energy, size=1.5, col=(1, 1, 1)):
    from mathutils import Vector
    ld = D.lights.new(name, "AREA"); ld.energy = energy; ld.size = size; ld.color = col
    lo = D.objects.new(name, ld); C.objects.link(lo); lo.location = loc
    lo.rotation_euler = (Vector(aim) - Vector(loc)).to_track_quat("-Z", "Y").to_euler(); return lo

def _cuticle_strand(name, C, r, L, mat, caps=True):
    """Hair shaft seen under a microscope: overlapping shingle rings (cuticle scales), axis along Z from 0 to -L."""
    import bmesh
    from mathutils import Vector, Matrix
    bm = bmesh.new(); step = r * 0.9; n = int(L / step); rnd = random.Random(len(name))
    for k in range(n):
        z0 = -k * step; tilt = Matrix.Rotation(rnd.uniform(-0.05, 0.05), 3, "X") @ Matrix.Rotation(rnd.uniform(-0.05, 0.05), 3, "Y")
        M = Matrix.Translation((0, 0, z0 - step * 0.6)) @ tilt.to_4x4()
        res = bmesh.ops.create_cone(bm, cap_ends=False, segments=24, radius1=r * 1.0, radius2=r * 1.07, depth=step * 1.25, matrix=M)
        for f in {f for v in res["verts"] for f in v.link_faces}: f.smooth = True
    res = bmesh.ops.create_cone(bm, cap_ends=caps, segments=24, radius1=r * 0.97, radius2=r * 0.97, depth=L, matrix=Matrix.Translation((0, 0, -L / 2)))
    o = _bm_obj(name, C, bm, [mat])
    for p in o.data.polygons: p.use_smooth = True
    return o

def block_hook_hair(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.65; T = {}
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None:
            e.parent = parent; e.matrix_parent_inverse = parent.matrix_world.inverted()
        T[name] = e; return e
    floor_m = principled_mat("SS_HR_Floor", (0.035, 0.035, 0.04), rough=0.28)
    back_m = principled_mat("SS_HR_Back", (0.07, 0.075, 0.09), rough=0.8)
    steel = principled_mat("SS_HR_Steel", (0.6, 0.62, 0.65), rough=0.3); _sock(next(n for n in steel.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    wood = _hook_mat("SS_HR_Wood", (0.33, 0.2, 0.09), 0.7, 0.3)
    rope_m = principled_mat("SS_HR_Rope", (0.55, 0.45, 0.3), rough=0.85)
    hair_m = principled_mat("SS_HR_Hair", (0.06, 0.035, 0.02), rough=0.35)
    _sock(next(n for n in hair_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Coat Weight", "Clearcoat"], 0.6)
    # ================= STAGE: dark studio, steel gantry, pulley, crate =================
    _box("SS_HR_Floor", C, O + Vector((0, 0, -0.05)), (14, 14, 0.1), floor_m)
    _box("SS_HR_Back", C, O + Vector((0, 4.5, 3)), (14, 0.1, 6), back_m)
    gx = -0.75
    for y in (-0.95, 0.95): _box("SS_HR_Post%d" % (y > 0), C, O + Vector((gx, y, 1.45)), (0.08, 0.08, 2.9), steel, bevel=0.01)
    _box("SS_HR_Beam", C, O + Vector((gx, 0, 2.92)), (0.12, 2.1, 0.1), steel, bevel=0.01)
    for y in (-0.95, 0.95): _box("SS_HR_Foot%d" % (y > 0), C, O + Vector((gx, y, 0.03)), (0.7, 0.18, 0.06), steel, bevel=0.01)
    pul = O + Vector((gx + 0.06, 0, 2.62))
    import bmesh
    bm = bmesh.new(); _bm_torus(bm, Vector((0, 0, 0)), 0.09, 0.025, 0, nu=40, nv=10)
    _bm_tube(bm, Vector((0, -0.03, 0)), Vector((0, 0.03, 0)), 0.02, 0); _bm_tube(bm, Vector((0, 0, 0)), Vector((0, 0, 0.28)), 0.012, 0)
    wheel = _bm_obj("SS_HR_Pulley", C, bm, [steel]); wheel.location = pul; wheel.rotation_mode = "XYZ"
    crate = _box("SS_HR_Crate", C, O + Vector((gx - 0.42, 0, 0.3)), (0.55, 0.55, 0.6), wood, bevel=0.02)
    for k, z in enumerate((0.06, 0.54)):
        st = _box("SS_HR_Band%d" % k, C, Vector((0, 0, z - 0.3)), (0.57, 0.57, 0.05), steel); st.parent = crate
    lab = _label("SS_HR_CrateLabel", C, "60 KG", 0.13, Vector((0, -0.285, 0.0)), (math.radians(90), 0, 0), (0.95, 0.9, 0.8)); lab.parent = crate
    hk = _box("SS_HR_CrateHook", C, Vector((0, 0, 0.34)), (0.04, 0.04, 0.08), steel); hk.parent = crate
    _set_light(C, "SS_HR_Key", O + Vector((2.2, -2.4, 3.2)), O + Vector((0, 0, 1.2)), 900, 2.0, (1.0, 0.93, 0.85))
    _set_light(C, "SS_HR_Rim", O + Vector((-2.5, 2.5, 2.8)), O + Vector((0, 0, 1.4)), 700, 1.2, (0.6, 0.75, 1.0))
    _set_light(C, "SS_HR_Fill", O + Vector((1.5, -4.0, 1.4)), O + Vector((0, 0, 1.0)), 120, 3.0)
    # ================= the woman =================
    arm = None; att = None; head_w = O + Vector((0, 0, H * 0.93))
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        hz = max(p.z for p in pts) - min(p.z for p in pts); k = H / max(hz, 1e-6)
        actor_root.scale = tuple(v * k for v in actor_root.scale); bpy.context.view_layer.update()
        bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            Tm = Matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0)))                          # face +X, left = +Y
            actor_root.matrix_world = (Tm @ Rm).to_4x4() @ actor_root.matrix_world; bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((O.x + 0.35 - pel.x, O.y - pel.y, O.z - min(p.z for p in pts)))
            bpy.context.view_layer.update()
            HOOK["arm"] = arm; HOOK["bm"] = bm_
            hb = arm.pose.bones[bm_["head"]]; head_w = arm.matrix_world @ hb.head
            hlen = (arm.matrix_world @ hb.tail - head_w).length
            att = D.objects.new("SS_HR_Attach", None); C.objects.link(att); att.empty_display_size = 0.03
            att.parent = arm; att.parent_type = "BONE"; att.parent_bone = bm_["head"]; bpy.context.view_layer.update()
            att.matrix_world = Matrix.Translation(head_w + Vector((-0.13, 0, hlen * 0.45)))         # the ponytail at the back of the head
            def empty(nm, loc):
                e = D.objects.new(nm, None); C.objects.link(e); e.location = loc; e.empty_display_size = 0.04; return e
            def ik(bone, target, pole):
                c = arm.pose.bones[bone].constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = 2; c.pole_angle = math.radians(-90)
            for s_, y in (("l", 1), ("r", -1)):                                         # feet planted, hands on the hips
                if "shin" + s_ in bm_:
                    an = _wpos(arm, bm_["shin" + s_], True)
                    ik(bm_["shin" + s_], empty("SS_HR_Foot_" + s_, an), empty("SS_HR_Knee_" + s_, an + Vector((0.8, 0, 0.5))))
                if "forearm" + s_ in bm_:
                    hip = pel + Vector((0.02, y * 0.2, 0.06))
                    ik(bm_["forearm" + s_], empty("SS_HR_Hand_" + s_, hip), empty("SS_HR_Elbow_" + s_, hip + Vector((-0.35, y * 0.5, 0.25))))
    if att is None:
        att = D.objects.new("SS_HR_Attach", None); C.objects.link(att); att.location = head_w + Vector((-0.13, 0, 0.08))
    bm = bmesh.new(); _bm_torus(bm, Vector((0, 0, 0)), 0.03, 0.009, 0, nu=24, nv=8, axis="Z")
    tie = _bm_obj("SS_HR_HairTie", C, bm, [principled_mat("SS_HR_Tie", (0.75, 0.05, 0.08), rough=0.4)])
    tie.parent = att; tie.location = (0, 0, 0); tie.rotation_euler = (0, math.radians(70), 0)
    # rope: ponytail -> over the pulley -> crate hook (both ends hooked, so it follows her head and the crate)
    cu = D.curves.new("SS_HR_Rope", "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.011; cu.bevel_resolution = 3
    sp = cu.splines.new("POLY"); P = [att.matrix_world.translation, pul + Vector((0.07, 0, 0.05)), pul + Vector((0, 0, 0.1)),
                                      pul + Vector((-0.07, 0, 0.05)), crate.location + Vector((0, 0, 0.38))]
    sp.points.add(len(P) - 1)
    for p_, c in zip(sp.points, P): p_.co = (*c, 1)
    cu.materials.append(rope_m); rope = D.objects.new("SS_HR_Rope", cu); C.objects.link(rope)
    for idx, ob in ((0, att), (len(P) - 1, crate)):
        m_ = rope.modifiers.new("SS_RopeEnd%d" % idx, "HOOK"); m_.object = ob; m_.vertex_indices_set([idx])
        bpy.context.view_layer.update(); m_.matrix_inverse = ob.matrix_world.inverted()
    tgt("face", head_w + Vector((0.06, 0, 0.0)))
    if arm and "head" in HOOK.get("bm", {}):
        T["face"].parent = att; T["face"].matrix_parent_inverse = att.matrix_world.inverted()
    tgt("stage", O + Vector((-0.2, 0, 1.15))); tgt("crate", crate.location.copy(), crate); tgt("tie", att.matrix_world.translation.copy(), att)
    # ================= MACRO: one strand holding a 100 g weight (everything x1000) =================
    M0 = O + Vector((40, 0, 0))
    _box("SS_HR_MBack", C, M0 + Vector((0, 3, 1.5)), (8, 0.1, 6), principled_mat("SS_HR_MBackM", (0.02, 0.025, 0.04), rough=0.9))
    _box("SS_HR_Clamp", C, M0 + Vector((0, 0, 3.05)), (0.35, 0.25, 0.18), steel, bevel=0.02)
    strand = _cuticle_strand("SS_HR_Strand", C, 0.035, 2.2, hair_m); strand.location = M0 + Vector((0, 0, 2.96))
    wgt = _cyl_obj("SS_HR_Weight", C, 0.16, 0.26, 40); wgt.data.materials.append(principled_mat("SS_HR_Brass", (0.8, 0.6, 0.25), rough=0.25))
    _sock(next(n for n in wgt.data.materials[0].node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    wgt.location = M0 + Vector((0, 0, 0.62)); wgt.rotation_mode = "XYZ"
    hk2 = _bm_obj("SS_HR_WHook", C, (lambda b: (_bm_torus(b, Vector((0, 0, 0)), 0.05, 0.01, 0, nu=24, nv=6), b)[1])(bmesh.new()), [steel])
    hk2.parent = wgt; hk2.location = (0, 0, 0.18); hk2.rotation_euler = (math.radians(90), 0, 0)
    l1 = _label("SS_HR_100g", C, "100 g", 0.085, Vector((0, -0.162, 0.0)), (math.radians(90), 0, 0), (0.15, 0.08, 0.02)); l1.parent = wgt
    _set_light(C, "SS_HR_MKey", M0 + Vector((1.6, -2.2, 2.6)), M0 + Vector((0, 0, 1.6)), 600, 1.5, (1.0, 0.9, 0.8))
    _set_light(C, "SS_HR_MRim", M0 + Vector((-1.4, 1.6, 2.4)), M0 + Vector((0, 0, 1.6)), 500, 1.0, (0.55, 0.7, 1.0))
    tgt("strand", M0 + Vector((0, 0, 1.9))); tgt("weight", M0 + Vector((0, 0, 0.7)), wgt)
    # ================= KERATIN: the cut end of a hair (x20,000), fibres twisted like rope =================
    K0 = O + Vector((60, 0, 0)); Rk = 0.6
    shell = _cuticle_strand("SS_HR_KShell", C, Rk, 3.2, hair_m, caps=False)
    shell.location = K0; shell.rotation_euler = (0, math.radians(90), 0)                         # axis along -X, cut face at K0
    cortex_m = principled_mat("SS_HR_Cortex", (0.45, 0.24, 0.1), rough=0.45)
    _sock(next(n for n in cortex_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Subsurface Weight", "Subsurface"], 0.3)
    fib = D.objects.new("SS_HR_Fibres", None); C.objects.link(fib); fib.location = K0; fib.rotation_mode = "XYZ"
    rnd = random.Random(5)
    for ring, (rr, nfib) in enumerate(((0.15, 6), (0.28, 11), (0.41, 16), (0.52, 20))):
        for j in range(nfib):
            a0 = 2 * math.pi * j / nfib + ring * 0.3
            c2 = D.curves.new("SS_HR_Fib", "CURVE"); c2.dimensions = "3D"; c2.bevel_depth = 0.042 + rnd.uniform(-0.006, 0.006); c2.bevel_resolution = 2
            s2 = c2.splines.new("POLY"); npt = 40; s2.points.add(npt - 1)
            for q in range(npt):
                x = -3.0 * q / (npt - 1); a = a0 + x * 1.6
                s2.points[q].co = (x, rr * math.cos(a), rr * math.sin(a), 1)
            c2.use_fill_caps = True; c2.materials.append(cortex_m)
            fo = D.objects.new("SS_HR_Fib", c2); C.objects.link(fo); fo.parent = fib
    med = _cyl_obj("SS_HR_Medulla", C, 0.07, 3.0, 16); med.data.materials.append(principled_mat("SS_HR_MedM", (0.9, 0.85, 0.7), rough=0.6))
    med.location = K0 + Vector((-1.5, 0, 0)); med.rotation_euler = (0, math.radians(90), 0)
    _set_light(C, "SS_HR_KKey", K0 + Vector((2.0, -1.5, 1.5)), K0, 500, 1.5, (1.0, 0.9, 0.75))
    _set_light(C, "SS_HR_KRim", K0 + Vector((-1.0, 2.0, 1.8)), K0 + Vector((-1, 0, 0)), 400, 1.0, (0.5, 0.7, 1.0))
    tgt("cut", K0 + Vector((0.0, 0, 0)))
    # ================= 100 HAIRS + 10 kg kettlebell (x5) =================
    B0 = O + Vector((80, 0, 0))
    _box("SS_HR_BFloor", C, B0 + Vector((0, 0, -0.05)), (6, 6, 0.1), floor_m)
    _box("SS_HR_BBack", C, B0 + Vector((0, 2.2, 1.5)), (6, 0.1, 4), back_m)
    _box("SS_HR_BClamp", C, B0 + Vector((0, 0, 2.3)), (0.3, 0.2, 0.12), steel, bevel=0.015)
    kb = bmesh.new()
    res = bmesh.ops.create_uvsphere(kb, u_segments=32, v_segments=16, radius=0.17); _bm_torus(kb, Vector((0, 0, 0.22)), 0.1, 0.025, 0, nu=32, nv=10, axis="Y")
    bell = _bm_obj("SS_HR_Kettle", C, kb, [principled_mat("SS_HR_Iron", (0.05, 0.05, 0.055), rough=0.4)])
    for p in bell.data.polygons: p.use_smooth = True
    bell.location = B0 + Vector((0, 0, 0.17))
    l2 = _label("SS_HR_10kg", C, "10 kg", 0.08, Vector((0, -0.172, 0.0)), (math.radians(90), 0, 0), (0.95, 0.85, 0.3)); l2.parent = bell
    cub = D.curves.new("SS_HR_Bundle", "CURVE"); cub.dimensions = "3D"; cub.bevel_depth = 0.0016; cub.bevel_resolution = 1
    for j in range(100):
        a = rnd.uniform(0, 6.3); r0 = 0.05 * math.sqrt(rnd.random())
        s3 = cub.splines.new("BEZIER"); s3.bezier_points.add(1)
        p0 = Vector((r0 * math.cos(a), r0 * 0.6 * math.sin(a), 2.24)); p1 = Vector((rnd.uniform(-0.012, 0.012), rnd.uniform(-0.012, 0.012), 0.47))
        for bp, c in zip(s3.bezier_points, (p0, p1)): bp.co = c; bp.handle_left_type = bp.handle_right_type = "AUTO"
    cub.materials.append(hair_m); bun = D.objects.new("SS_HR_Bundle", cub); C.objects.link(bun); bun.location = B0
    _set_light(C, "SS_HR_BKey", B0 + Vector((1.5, -2.0, 2.4)), B0 + Vector((0, 0, 1.0)), 500, 1.5, (1.0, 0.92, 0.8))
    _set_light(C, "SS_HR_BRim", B0 + Vector((-1.5, 1.5, 2.2)), B0 + Vector((0, 0, 1.2)), 350, 1.0, (0.55, 0.7, 1.0))
    tgt("bundle", B0 + Vector((0, 0, 1.0)))
    # ================= WHOLE HEAD: a braided hair cable holding two 6 t blocks =================
    W0 = O + Vector((100, 0, 0))
    _box("SS_HR_WFloor", C, W0 + Vector((0, 0, -0.05)), (40, 40, 0.1), floor_m)
    _box("SS_HR_WBack", C, W0 + Vector((0, 12, 8)), (40, 0.1, 16), back_m)
    conc = _hook_mat("SS_HR_Concrete", (0.42, 0.41, 0.39), 0.85, 0.35)
    rig = D.objects.new("SS_HR_Load", None); C.objects.link(rig); rig.location = W0
    for k, x in enumerate((-1.6, 1.6)):
        b_ = _box("SS_HR_Block%d" % k, C, Vector((x, 0, 1.25)), (2.6, 2.6, 2.5), conc, bevel=0.04); b_.parent = rig
        lb = _label("SS_HR_6t%d" % k, C, "6 t", 0.8, Vector((x, -1.31, 1.3)), (math.radians(90), 0, 0), (0.95, 0.75, 0.1)); lb.parent = rig
    bar = _box("SS_HR_Spreader", C, Vector((0, 0, 3.0)), (5.6, 0.25, 0.25), steel); bar.parent = rig
    for x in (-1.6, 1.6):
        ch = _box("SS_HR_Chain", C, Vector((x, 0, 2.75)), (0.06, 0.06, 0.5), steel); ch.parent = rig
    braid = bmesh.new()
    for j in range(3):
        pts_ = [Vector((0.16 * math.cos(z * 2.2 + j * 2.094), 0.16 * math.sin(z * 2.2 + j * 2.094), z)) for z in [3.1 + 0.25 * q for q in range(60)]]
        for a_, b2 in zip(pts_[:-1], pts_[1:]): _bm_tube(braid, a_, b2, 0.13, 0, seg=10)
    cable = _bm_obj("SS_HR_Cable", C, braid, [hair_m]); cable.parent = rig
    cnt = _label("SS_HR_Count", C, "x 100,000", 1.1, W0 + Vector((-4.2, -1.0, 10.0)), (math.radians(90), 0, 0), (1, 1, 1), emit=2.5)
    _set_light(C, "SS_HR_WKey", W0 + Vector((10, -12, 14)), W0 + Vector((0, 0, 4)), 9000, 6, (1.0, 0.92, 0.82))
    _set_light(C, "SS_HR_WRim", W0 + Vector((-9, 8, 12)), W0 + Vector((0, 0, 5)), 7000, 4, (0.55, 0.7, 1.0))
    tgt("cable", W0 + Vector((0, 0, 9.0))); tgt("load", W0 + Vector((0, 0, 3.5)), rig)
    # ================= ROOT: skin cut open (x200), hair pulled until the root rips out =================
    R0 = O + Vector((120, 0, 0))
    epi = principled_mat("SS_HR_Epi", (0.85, 0.6, 0.5), rough=0.5); der = principled_mat("SS_HR_Der", (0.75, 0.35, 0.35), rough=0.6)
    fat = principled_mat("SS_HR_Fat", (0.95, 0.8, 0.35), rough=0.5)
    for m_ in (epi, der, fat): _sock(next(n for n in m_.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Subsurface Weight", "Subsurface"], 0.4)
    _box("SS_HR_Epi", C, R0 + Vector((0, 0, -0.1)), (4, 2, 0.2), epi, bevel=0.02)
    _box("SS_HR_Der", C, R0 + Vector((0, 0, -0.75)), (4, 2, 1.1), der)
    _box("SS_HR_FatL", C, R0 + Vector((0, 0, -1.6)), (4, 2, 0.6), fat)
    fol = _cyl_obj("SS_HR_Follicle", C, 0.11, 1.15, 20); fol.data.materials.append(principled_mat("SS_HR_FolM", (0.55, 0.2, 0.2), rough=0.5))
    fol.location = R0 + Vector((0, -0.9, -0.58))
    bulb = D.objects.new("SS_HR_Bulb", D.meshes.get("SS_HR_bulb") or _icosphere_mesh("SS_HR_bulb", 3)); C.objects.link(bulb)
    if not bulb.data.materials: bulb.data.materials.append(principled_mat("SS_HR_BulbM", (0.35, 0.18, 0.1), rough=0.4))
    bulb.scale = (0.13, 0.13, 0.17); bulb.location = R0 + Vector((0, -0.9, -1.15))
    rs = _cyl_obj("SS_HR_RootHair", C, 0.06, 3.0, 16); rs.data.materials.append(hair_m)
    rs.location = bulb.location + Vector((0, 0, 1.5)); bpy.context.view_layer.update()
    rs.parent = bulb; rs.matrix_parent_inverse = bulb.matrix_world.inverted()
    tent = _cyl_obj("SS_HR_Tent", C, 0.25, 0.12, 24); tent.data.materials.append(epi); tent.location = R0 + Vector((0, -0.9, 0.0))
    me_t = tent.data
    for v in me_t.vertices:
        if v.co.z > 0: v.co.x *= 0.3; v.co.y *= 0.3
    _set_light(C, "SS_HR_RKey", R0 + Vector((1.5, -3.0, 1.5)), R0 + Vector((0, -0.9, -0.5)), 600, 2.0, (1.0, 0.92, 0.85))
    _set_light(C, "SS_HR_RRim", R0 + Vector((-2.0, 1.0, 2.0)), R0 + Vector((0, 0, 0)), 300, 1.5, (0.55, 0.7, 1.0))
    tgt("exit", R0 + Vector((0, -0.9, 0.1))); tgt("bulb", bulb.location.copy(), bulb)
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="hair_lift",
                parts=dict(crate=crate, wheel=wheel, strand=strand, wgt=wgt, fib=fib, bell=bell, bun=bun, rig=rig, cnt=cnt, bulb=bulb, tent=tent, att=att))
    # ---- animation by segment
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in HAIR_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "hairlift", f0, f1])
    HOOK["segs"] = segs
    _hair_animate(segs, frames, arm)

def _hair_animate(segs, frames, arm):
    from mathutils import Vector
    P = HOOK["parts"]; ease = lambda t: t * t * (3 - 2 * t)
    crate, wheel = P["crate"], P["wheel"]; cz0 = crate.location.z
    def seg(name): return next(((a, b) for x, a, b in segs if x == name), None)
    # crate: still -> lifts -> higher at the end
    keys = [(1, 0.0)]
    s = seg("hairlift"); r_ = seg("hairrise"); sh = seg("hairshare"); en = seg("hairend")
    if s: keys += [(s[1] - 8, 0.0), (s[1], 0.015)]
    if r_: keys += [(r_[0] + 6, 0.02), (r_[1], 0.45)]
    if sh: keys += [(sh[0], 0.45), (sh[1], 0.7)]
    if en: keys += [(en[1], 0.72)]
    for f, dz in keys:
        crate.location.z = cz0 + dz; crate.keyframe_insert("location", index=2, frame=f)
        wheel.rotation_euler.y = -dz / 0.09; wheel.keyframe_insert("rotation_euler", index=1, frame=f)
    crate.location.z = cz0
    # her body: braced, then leans forward into the pull (spine + head), effort face
    if arm:
        bm = HOOK["bm"]; sp = [arm.pose.bones[n] for n in bm.get("spines", []) if n in arm.pose.bones]
        hd = arm.pose.bones.get(bm.get("head")); nk = arm.pose.bones.get(bm.get("neck"))
        for b in sp + [hd, nk]:
            if b is not None: b.rotation_mode = "XYZ"
        lean = [(1, 0), ((s or (30, 60))[1] - 10, 4), ((r_ or (60, 120))[0] + 10, 14), ((r_ or (60, 120))[1], 22),
                ((sh or (200, 260))[0], 22), ((sh or (200, 260))[1], 28), (frames, 28)]
        for f, ln in lean:
            for b in sp:
                b.rotation_euler = (math.radians(ln / max(1, len(sp))), 0, 0); b.keyframe_insert("rotation_euler", frame=f)
            if hd is not None: hd.rotation_euler = (math.radians(-ln * 0.6), 0, 0); hd.keyframe_insert("rotation_euler", frame=f)
        for b in sp[1:] + [nk]:                                          # strain tremble
            if b is None: continue
            fc = next((c for c in fcurves(arm) if c.data_path == 'pose.bones["%s"].rotation_euler' % b.name and c.array_index == 2), None)
            if fc is None: b.keyframe_insert("rotation_euler", index=2, frame=1); fc = next((c for c in fcurves(arm) if c.data_path == 'pose.bones["%s"].rotation_euler' % b.name and c.array_index == 2), None)
            if fc:
                md = fc.modifiers.new("NOISE"); md.strength = math.radians(1.6); md.scale = 2.5; md.phase = len(b.name)
                md.use_restricted_range = True; md.frame_start = (r_ or (60, 0))[0]; md.frame_end = frames
        body = next((c for c in arm.children_recursive if c.type == "MESH" and c.data.shape_keys and "browDownLeft" in c.data.shape_keys.key_blocks), None)
        if body:
            kbs = body.data.shape_keys.key_blocks
            def setk(base, f, v):
                for n in (base, base + "Left", base + "Right"):
                    if n in kbs: kbs[n].value = v; kbs[n].keyframe_insert("value", frame=int(f))
            f_on = (s or (1, 30))[0] + 10
            for k_, v_ in (("browDown", 0.75), ("eyeSquint", 0.6), ("mouthPress", 0.7), ("noseSneer", 0.35), ("cheekSquint", 0.4)):
                setk(k_, 1, 0.0); setk(k_, f_on, v_ * 0.6); setk(k_, (r_ or (60, 90))[0] + 5, v_); setk(k_, frames, v_)
    # macro strand: stretches 3 %, the weight sinks + sways
    st, w = P["strand"], P["wgt"]; o1 = seg("onehair"); o2 = seg("onehair2")
    if o1:
        a, b = o1[0], (o2 or o1)[1]; w0 = w.location.z
        for f, k in ((a, 0.0), (a + 18, 1.0), (b, 1.0)):
            st.scale.z = 1 + 0.03 * k; st.keyframe_insert("scale", index=2, frame=f)
            w.location.z = w0 - 2.2 * 0.03 * k; w.keyframe_insert("location", index=2, frame=f)
        for f in range(a, b + 1, 6):
            w.rotation_euler.x = math.radians(2.5) * math.sin(f * 0.35) * math.exp(-(f - a) / 40); w.keyframe_insert("rotation_euler", index=0, frame=f)
        st.scale.z = 1; w.location.z = w0
    # keratin: the fibres slowly twist while we dive in
    k_ = seg("keratin")
    if k_:
        P["fib"].rotation_euler.x = 0; P["fib"].keyframe_insert("rotation_euler", index=0, frame=k_[0])
        P["fib"].rotation_euler.x = math.radians(25); P["fib"].keyframe_insert("rotation_euler", index=0, frame=k_[1])
    # 100 hairs lift the kettlebell
    hu = seg("hundred")
    if hu:
        b_ = P["bell"]; z0 = b_.location.z; bun = P["bun"]
        for f, dz in ((hu[0], 0.0), (hu[0] + 15, 0.0), (hu[1] - 10, 0.25), (hu[1], 0.25)):
            b_.location.z = z0 + dz; b_.keyframe_insert("location", index=2, frame=f)
        clamp = D.objects.get("SS_HR_BClamp"); cz = clamp.location.z
        for f, dz in ((hu[0] + 15, 0.0), (hu[1] - 10, 0.25), (hu[1], 0.25)):
            clamp.location.z = cz + dz; clamp.keyframe_insert("location", index=2, frame=f)
            bun.location.z = HOOK["O"].z + dz; bun.keyframe_insert("location", index=2, frame=f)
        b_.location.z = z0; clamp.location.z = cz
    # whole head: counter pops in, then the 12 t load leaves the floor
    w1 = seg("wholehead"); w2 = seg("wholehead2"); cnt = P["cnt"]; rig = P["rig"]
    if w1:
        for f, s_ in ((w1[0], 0.0), (w1[0] + 8, 1.15), (w1[0] + 12, 1.0)):
            cnt.scale = (s_, s_, s_); cnt.keyframe_insert("scale", frame=f)
    if w2:
        z0 = rig.location.z
        for f, dz in ((w2[0], 0.0), (w2[0] + 12, 0.0), (w2[1] - 6, 1.3), (w2[1], 1.3)):
            rig.location.z = z0 + dz; rig.keyframe_insert("location", index=2, frame=f)
        rig.location.z = z0
    # root: hair is yanked, skin tents up, the root slides out and rips free
    q1 = seg("root"); q2 = seg("root2"); bulb, tent = P["bulb"], P["tent"]
    if q1:
        bz = bulb.location.z
        for f, dz in ((q1[0], 0.0), (q1[1], 0.12)):
            bulb.location.z = bz + dz; bulb.keyframe_insert("location", index=2, frame=f)
        for f, sz in ((q1[0], 1.0), (q1[1], 2.2)):
            tent.scale.z = sz; tent.keyframe_insert("scale", index=2, frame=f)
        if q2:
            for f, dz in ((q2[0] + 4, 0.2), (q2[0] + 16, 1.6), (q2[1], 2.4)):
                bulb.location.z = bz + dz; bulb.keyframe_insert("location", index=2, frame=f)
            for f, sz in ((q2[0] + 10, 2.6), (q2[0] + 16, 0.6), (q2[1], 0.8)):
                tent.scale.z = sz; tent.keyframe_insert("scale", index=2, frame=f)
            try:
                drop = principled_mat("SS_HR_Blood", (0.35, 0.0, 0.01), rough=0.2)
                particle_fx("SS_FX_RootDrops", tuple(tent.location + Vector((0, 0, 0.05))), 0.05, q2[0] + 14, q2[0] + 20, 25, 0.6, 0.4, -4.0, 40, drop, 0.03, 0.5)
            except Exception as e: print("drops", e)
        bulb.location.z = bz; tent.scale.z = 1.0

def hair_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in HAIR_FX), "hairlift")
    tab = {"hairlift": ("face", 38, (1.3, -1.25, -0.05), (1.0, -0.95, -0.08)), "hairrise": ("stage", 26, (2.4, -3.6, 0.2), (2.0, -3.0, 0.15)),
           "onehair": ("strand", 40, (0.6, -2.4, 0.2), (0.4, -1.9, 0.0)), "onehair2": ("weight", 50, (0.35, -1.0, 0.0), (0.28, -0.8, 0.05)),
           "keratin": ("cut", 30, (2.4, -1.6, 0.6), (0.9, -0.5, 0.15)), "hundred": ("bundle", 35, (1.1, -2.6, 0.3), (0.8, -2.1, 0.2)),
           "wholehead": ("cable", 30, (3.5, -9.0, 0.5), (2.8, -8.0, 0.3)), "wholehead2": ("load", 22, (7.0, -15.0, -2.4), (5.0, -12.5, -2.0)),
           "root": ("exit", 32, (0.9, -3.4, 0.6), (0.6, -2.8, 0.45)), "root2": ("exit", 32, (0.6, -3.0, 0.8), (0.5, -2.6, 0.9)),
           "hairshare": ("tie", 45, (-0.7, -0.9, 0.15), (-0.55, -0.7, 0.1)), "hairend": ("stage", 28, (2.8, -4.4, 0.4), (3.6, -5.8, 0.9))}
    tn, lens, a, b = tab.get(x_, tab["hairlift"])
    if alt: a, b = tuple(v * 1.25 for v in b), tuple(v * 1.4 for v in b)
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8 if x_ not in ("wholehead", "wholehead2", "hairrise", "hairend") else 5.6
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    return cam

# ---------------- QUAKE KIT: town street + man, Earth with plates, fault blocks (stuck -> stress -> slip), seismic waves ----------------
QUAKE_FX = ("qcalm", "qplates", "qplates2", "qstuck", "qstress", "qslip", "qwaves", "qsurface", "qshake", "qfall", "qcover", "qend")
FX_LIST += [x for x in QUAKE_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in QUAKE_FX if x not in HOOK_FX)

def _gable_house(name, C, c, w, d, h, wall, roof, glass, door_m, face):
    """Simple suburban house: box + gable roof + windows + door. `face` = +1/-1: front faces +Y/-Y."""
    import bmesh
    from mathutils import Vector
    root = D.objects.new(name, None); C.objects.link(root); root.location = c
    _box(name + "_Walls", C, Vector((0, 0, h / 2)), (w, d, h), wall, bevel=0.03).parent = root
    bm = bmesh.new(); rh = min(w, d) * 0.38
    v = [bm.verts.new(p) for p in ((-w / 2 - 0.2, -d / 2 - 0.25, h), (w / 2 + 0.2, -d / 2 - 0.25, h), (w / 2 + 0.2, 0, h + rh), (-w / 2 - 0.2, 0, h + rh),
                                    (-w / 2 - 0.2, d / 2 + 0.25, h), (w / 2 + 0.2, d / 2 + 0.25, h))]
    for f_ in ((v[0], v[1], v[2], v[3]), (v[3], v[2], v[5], v[4]), (v[0], v[3], v[4]), (v[1], v[5], v[2]), (v[0], v[4], v[5], v[1])): bm.faces.new(f_)
    r = _bm_obj(name + "_Roof", C, bm, [roof]); r.parent = root
    sd = r.modifiers.new("T", "SOLIDIFY"); sd.thickness = 0.12
    fy = face * (d / 2 + 0.02)
    for k in range(int(w // 1.6)):
        x = -w / 2 + 0.9 + k * 1.6
        if x > w / 2 - 0.6: break
        for z in ((h * 0.62,) if h < 4.5 else (h * 0.35, h * 0.72)):
            if abs(x) < 0.6 and z < h * 0.5: continue
            _box(name + "_Win", C, Vector((x, fy, z)), (0.8, 0.05, 0.9), glass).parent = root
    _box(name + "_Door", C, Vector((0, fy, 1.05)), (0.95, 0.06, 2.1), door_m).parent = root
    return root

def _globe_mat():
    m = D.materials.get("SS_Q_Globe")
    if m: return m
    m = D.materials.new("SS_Q_Globe"); m.use_nodes = True; nt = m.node_tree; N = nt.nodes; L = nt.links
    b = next(n for n in N if n.type == "BSDF_PRINCIPLED")
    tc = N.new("ShaderNodeTexCoord"); mp = N.new("ShaderNodeMapping"); L.new(tc.outputs["Object"], mp.inputs["Vector"])
    nz = N.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 1.4; nz.inputs["Detail"].default_value = 8; L.new(mp.outputs[0], nz.inputs["Vector"])
    cr = N.new("ShaderNodeValToRGB"); L.new(nz.outputs["Fac"], cr.inputs["Fac"])
    cr.color_ramp.elements[0].position = 0.5; cr.color_ramp.elements[0].color = (0.006, 0.03, 0.12, 1)
    cr.color_ramp.elements[1].position = 0.53; cr.color_ramp.elements[1].color = (0.16, 0.32, 0.08, 1)
    e2 = cr.color_ramp.elements.new(0.62); e2.color = (0.45, 0.38, 0.22, 1)
    vo = N.new("ShaderNodeTexVoronoi"); vo.feature = "DISTANCE_TO_EDGE"; vo.inputs["Scale"].default_value = 1.15
    L.new(mp.outputs[0], vo.inputs["Vector"])
    edge = N.new("ShaderNodeMapRange"); edge.inputs["From Min"].default_value = 0.0; edge.inputs["From Max"].default_value = 0.009
    edge.inputs["To Min"].default_value = 1.0; edge.inputs["To Max"].default_value = 0.0; edge.clamp = True
    L.new(vo.outputs["Distance"], edge.inputs["Value"])
    mix = N.new("ShaderNodeMixRGB"); mix.blend_type = "MIX"; mix.inputs["Color2"].default_value = (1.0, 0.35, 0.05, 1)
    L.new(edge.outputs[0], mix.inputs["Fac"]); L.new(cr.outputs["Color"], mix.inputs["Color1"]); L.new(mix.outputs[0], b.inputs["Base Color"])
    es = next((s for s in b.inputs if s.name in ("Emission Color", "Emission")), None)
    ems = next((s for s in b.inputs if s.name == "Emission Strength"), None)
    if es is not None and ems is not None:
        em_col = N.new("ShaderNodeMixRGB"); em_col.inputs["Color1"].default_value = (0, 0, 0, 1); em_col.inputs["Color2"].default_value = (1.0, 0.35, 0.05, 1)
        L.new(edge.outputs[0], em_col.inputs["Fac"]); L.new(em_col.outputs[0], es); ems.default_value = 4.0
    b.inputs["Roughness"].default_value = 0.75
    for nm_ in ("Specular IOR Level", "Specular"):
        if nm_ in b.inputs: b.inputs[nm_].default_value = 0.15
    m["mapping"] = mp.name
    return m

def _strata_mat():
    m = D.materials.get("SS_Q_Strata")
    if m: return m
    m = D.materials.new("SS_Q_Strata"); m.use_nodes = True; nt = m.node_tree; N = nt.nodes; L = nt.links
    b = next(n for n in N if n.type == "BSDF_PRINCIPLED")
    tc = N.new("ShaderNodeTexCoord"); wv = N.new("ShaderNodeTexWave"); wv.bands_direction = "Z"; wv.inputs["Scale"].default_value = 1.2
    wv.inputs["Distortion"].default_value = 3.0; wv.inputs["Detail"].default_value = 3.0; L.new(tc.outputs["Object"], wv.inputs["Vector"])
    cr = N.new("ShaderNodeValToRGB"); L.new(wv.outputs["Fac"], cr.inputs["Fac"])
    cols = [(0.0, (0.18, 0.1, 0.06)), (0.3, (0.42, 0.26, 0.14)), (0.55, (0.28, 0.18, 0.11)), (0.8, (0.55, 0.4, 0.25)), (1.0, (0.35, 0.25, 0.17))]
    cr.color_ramp.elements[0].position, cr.color_ramp.elements[0].color = cols[0][0], (*cols[0][1], 1)
    cr.color_ramp.elements[1].position, cr.color_ramp.elements[1].color = cols[-1][0], (*cols[-1][1], 1)
    for p, c in cols[1:-1]: e = cr.color_ramp.elements.new(p); e.color = (*c, 1)
    L.new(cr.outputs["Color"], b.inputs["Base Color"]); b.inputs["Roughness"].default_value = 0.9
    nz = N.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 18; bp = N.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.35
    L.new(tc.outputs["Object"], nz.inputs["Vector"]); L.new(nz.outputs["Fac"], bp.inputs["Height"]); L.new(bp.outputs[0], b.inputs["Normal"])
    return m

def block_hook_quake(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    import bmesh
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.76; T = {}; rnd = random.Random(11)
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None: e.parent = parent; e.matrix_parent_inverse = parent.matrix_world.inverted()
        T[name] = e; return e
    # ================= TOWN =================
    asph = _hook_mat("SS_Q_Asphalt", (0.07, 0.07, 0.075), 0.85, 0.25); walk = _hook_mat("SS_Q_Walk", (0.5, 0.49, 0.47), 0.8, 0.2)
    grass = _hook_mat("SS_Q_Grass", (0.12, 0.25, 0.07), 0.95, 0.3); line_m = principled_mat("SS_Q_Line", (0.9, 0.85, 0.6), rough=0.6)
    _box("SS_Q_Road", C, O + Vector((0, 0, -0.02)), (80, 7, 0.04), asph)
    for s_ in (-1, 1):
        _box("SS_Q_Walk%d" % (s_ > 0), C, O + Vector((0, s_ * 4.5, 0.06)), (80, 2, 0.12), walk)
        _box("SS_Q_Lawn%d" % (s_ > 0), C, O + Vector((0, s_ * 14, -0.03)), (80, 17, 0.06), grass)
    for x in range(-38, 40, 4): _box("SS_Q_Dash", C, O + Vector((x, 0, 0.005)), (2.0, 0.15, 0.01), line_m)
    walls = [(0.85, 0.78, 0.65), (0.75, 0.55, 0.45), (0.62, 0.7, 0.75), (0.9, 0.88, 0.82), (0.7, 0.75, 0.6)]
    roofm = [_hook_mat("SS_Q_Roof%d" % k, c, 0.75, 0.2) for k, c in enumerate(((0.35, 0.12, 0.08), (0.2, 0.2, 0.22), (0.3, 0.22, 0.15)))]
    glass = principled_mat("SS_Q_Glass", (0.15, 0.2, 0.25), rough=0.05); door_m = principled_mat("SS_Q_Door", (0.3, 0.15, 0.07), rough=0.5)
    houses = []
    for k, x in enumerate(range(-24, 26, 8)):
        for s_ in (-1, 1):
            w, d, h = rnd.uniform(5.5, 7), rnd.uniform(5, 6.5), rnd.choice((3.4, 3.6, 6.2))
            hm = _hook_mat("SS_Q_Wall%d" % ((k + (s_ > 0)) % 5), walls[(k + (s_ > 0)) % 5], 0.85, 0.15)
            hs = _gable_house("SS_Q_House", C, O + Vector((x + rnd.uniform(-0.6, 0.6), s_ * (9 + d / 2), 0)), w, d, h, hm, roofm[(k * 2 + (s_ > 0)) % 3], glass, door_m, -s_)
            houses.append(hs)
    lamps = []
    pole_m = principled_mat("SS_Q_Pole", (0.15, 0.16, 0.17), rough=0.4)
    for x in range(-28, 30, 10):
        for s_ in (-1, 1):
            lp = D.objects.new("SS_Q_Lamp", None); C.objects.link(lp); lp.location = O + Vector((x + 5 * (s_ > 0), s_ * 3.75, 0.12))
            p = _cyl_obj("SS_Q_LampPole", C, 0.06, 4.2, 12); p.data.materials.append(pole_m); p.parent = lp; p.location = (0, 0, 2.1)
            hd = _box("SS_Q_LampHead", C, Vector((0, -s_ * 0.4, 4.2)), (0.25, 0.9, 0.12), pole_m); hd.parent = lp
            lamps.append(lp)
    # fissure that rips open along the road
    fis = _box("SS_Q_Crack", C, O + Vector((1.5, 0.6, 0.01)), (14, 0.02, 0.06), principled_mat("SS_Q_CrackM", (0.0, 0.0, 0.0), rough=1.0))
    fis.rotation_euler.z = math.radians(8); fis.scale = (0.0, 0.0, 0.06)                     # (_box keeps its size in the scale)
    # ================= the man =================
    arm = None; bm_ = {}; head_w = O + Vector((0, 0, H * 0.93))
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        hz = max(p.z for p in pts) - min(p.z for p in pts); k_ = H / max(hz, 1e-6)
        actor_root.scale = tuple(v * k_ for v in actor_root.scale); bpy.context.view_layer.update()
        bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            # face -Y (towards the camera side of the street): left = +X, up = +Z, front = -Y
            Tm = Matrix(((1, 0, 0), (0, 0, -1), (0, 1, 0)))
            actor_root.matrix_world = (Tm @ Rm).to_4x4() @ actor_root.matrix_world; bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((O.x - pel.x, O.y - 1.2 - pel.y, O.z + 0.0 - min(p.z for p in pts)))
            bpy.context.view_layer.update()
            HOOK["arm"] = arm; HOOK["bm"] = bm_
            head_w = arm.matrix_world @ arm.pose.bones[bm_["head"]].head
            def empty(nm, loc):
                e = D.objects.new(nm, None); C.objects.link(e); e.location = loc; e.empty_display_size = 0.04; return e
            def ik(bone, target, pole):
                c = arm.pose.bones[bone].constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = 2; c.pole_angle = math.radians(-90)
            hands = {}
            for s_, xs in (("l", 1), ("r", -1)):
                if "shin" + s_ in bm_:
                    an = _wpos(arm, bm_["shin" + s_], True)
                    ik(bm_["shin" + s_], empty("SS_Q_Foot_" + s_, an + Vector((-xs * 0.04, 0, 0))), empty("SS_Q_Knee_" + s_, an + Vector((xs * 0.05, -0.8, 0.5))))
                if "forearm" + s_ in bm_:
                    pel_ = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
                    hp = pel_ + Vector((xs * 0.22, 0.03, 0.06))                   # hand hanging beside the hip (within reach)
                    he = empty("SS_Q_Hand_" + s_, hp); ik(bm_["forearm" + s_], he, empty("SS_Q_Elbow_" + s_, hp + Vector((xs * 0.25, 0.5, 0.25))))
                    hands[s_] = (he, hp.copy(), xs)
            HOOK["hands"] = hands
    tgt("man", head_w + Vector((0, 0, -0.25))); tgt("street", O + Vector((0, 0, 2.0))); tgt("feet", O + Vector((0, -1.2, 0.4)))
    # ================= EARTH =================
    E0 = O + Vector((-250, 0, 0))                                                 # behind every street camera
    gm = _globe_mat()
    me = D.meshes.get("SS_Q_globe") or _icosphere_mesh("SS_Q_globe", 6)
    globe = D.objects.new("SS_Q_Globe", me); C.objects.link(globe); globe.location = E0 + Vector((0, 0, 3.2)); globe.scale = (3, 3, 3)
    if not me.materials: me.materials.append(gm)
    for p in me.polygons: p.use_smooth = True
    globe.rotation_mode = "XYZ"
    space = principled_mat("SS_Q_Space", (0.002, 0.002, 0.004), rough=1.0)
    _box("SS_Q_SpaceBack", C, E0 + Vector((0, 30, 3)), (140, 0.2, 90), space)
    star_m = principled_mat("SS_Q_Star", (1, 1, 1), rough=1.0, emit=(1, 1, 1), emit_strength=6)
    for k in range(160):
        st_ = D.objects.new("SS_Q_Star", D.meshes.get("SS_Q_st") or _icosphere_mesh("SS_Q_st", 1)); C.objects.link(st_)
        if not st_.data.materials: st_.data.materials.append(star_m)
        st_.location = E0 + Vector((rnd.uniform(-60, 60), 29.7, rnd.uniform(-35, 40))); sc_ = rnd.uniform(0.03, 0.09); st_.scale = (sc_, sc_, sc_)
    _set_light(C, "SS_Q_ESun", E0 + Vector((8, -6, 8)), globe.location, 1400, 6, (1.0, 0.95, 0.88))
    # quake flashes along the plate edges (for the ending)
    fl_m = principled_mat("SS_Q_Flash", (1, 0.6, 0.2), rough=0.4, emit=(1.0, 0.55, 0.15), emit_strength=25)
    flashes = []
    for k in range(40):
        u, v = rnd.uniform(0, 6.28), math.acos(rnd.uniform(-0.9, 0.9))
        n = Vector((math.sin(v) * math.cos(u), math.sin(v) * math.sin(u), math.cos(v)))
        f_ = D.objects.new("SS_Q_QFlash", D.meshes.get("SS_Q_fl") or _icosphere_mesh("SS_Q_fl", 2)); C.objects.link(f_)
        if not f_.data.materials: f_.data.materials.append(fl_m)
        f_.location = globe.location + n * 3.03; f_.scale = (0.0, 0.0, 0.0); flashes.append(f_)
    tgt("globe", globe.location.copy())
    # ================= FAULT: two crust blocks under the ground =================
    F0 = O + Vector((-500, 0, 0))
    strata = _strata_mat(); topg = _hook_mat("SS_Q_Top", (0.14, 0.28, 0.08), 0.9, 0.3)
    stud = principled_mat("SS_Q_Studio", (0.02, 0.022, 0.028), rough=0.9)            # cut-away diagram: neutral dark studio, no street
    _box("SS_Q_FFloor", C, F0 + Vector((0, 0, -3.1)), (140, 140, 0.1), stud)
    _box("SS_Q_FBack", C, F0 + Vector((0, 40, 10)), (140, 0.2, 50), stud)
    _box("SS_Q_FBack2", C, F0 + Vector((-40, 0, 10)), (0.2, 140, 50), stud)
    blocks = []
    for k, y in enumerate((-1.6, 1.6)):
        r_ = D.objects.new("SS_Q_BlockRoot%d" % k, None); C.objects.link(r_); r_.location = F0 + Vector((0, y, 0))
        bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts: v.co = Vector((v.co.x * 6, v.co.y * 3.1, v.co.z * 3 - 1.5))
        bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=12, use_grid_fill=True)
        for v in bm.verts:                                                        # jagged fault face (the rough edges that get stuck)
            if abs(v.co.y - (-1.55 if k else 1.55)) < 1e-3: v.co.y += 0.12 * math.sin(v.co.x * 3.1 + v.co.z * 2.0) * (1 if k else -1)
        blk = _bm_obj("SS_Q_Block%d" % k, C, bm, [strata]); blk.parent = r_
        sb = blk.modifiers.new("Bend", "SIMPLE_DEFORM"); sb.deform_method = "BEND"; sb.deform_axis = "Z"; sb.angle = 0.0
        top = _box("SS_Q_Grass%d" % k, C, Vector((0, 0, 0.06)), (6, 3.1, 0.12), topg); top.parent = r_
        bend2 = top.modifiers.new("Bend", "SIMPLE_DEFORM"); bend2.deform_method = "BEND"; bend2.deform_axis = "Z"
        blocks.append((r_, blk, top))
    glow = principled_mat("SS_Q_Stress", (0.5, 0.05, 0.02), rough=0.5, emit=(1.0, 0.15, 0.02), emit_strength=0.0)
    seam = _box("SS_Q_Seam", C, F0 + Vector((0, 0, -1.5)), (6.0, 0.06, 2.9), glow)
    focus = D.objects.new("SS_Q_Focus", D.meshes.get("SS_Q_fl") or _icosphere_mesh("SS_Q_fl", 2)); C.objects.link(focus)
    focus.location = F0 + Vector((3.02, 0, -2.2)); focus.scale = (0.0, 0.0, 0.0)          # on the cut face, so it can be seen
    wave_m = principled_mat("SS_Q_Wave", (1.0, 0.85, 0.4), rough=0.3, emit=(1.0, 0.65, 0.15), emit_strength=8.0)
    rings = []                                                                     # thin glowing ripples on the cut face
    for k in range(5):
        bm = bmesh.new(); _bm_torus(bm, Vector((0, 0, 0)), 1.0, 0.018, 0, nu=64, nv=6, axis="Z")
        rg = _bm_obj("SS_Q_Ring%d" % k, C, bm, [wave_m]); rg.location = focus.location + Vector((0.03, 0, 0))
        rg.rotation_euler = (0, math.radians(90), 0); rg.scale = (0, 0, 0)
        rings.append(rg)
    arrows = []
    am_ = principled_mat("SS_Q_Push", (0.2, 0.85, 1.0), rough=0.4, emit=(0.2, 0.8, 1.0), emit_strength=5)
    for k, (y, dirx) in enumerate(((-1.6, 1), (1.6, -1))):
        a_ = _arrow_mesh("SS_Q_Arrow%d" % k, C, am_); a_.location = F0 + Vector((-dirx * 4.4, y, 0.9)); a_.rotation_euler = (0, math.radians(90 * dirx), 0)
        a_.scale = (0, 0, 0); arrows.append(a_)
    _set_light(C, "SS_Q_FKey", F0 + Vector((6, -8, 6)), F0 + Vector((0, 0, -1)), 3000, 4, (1.0, 0.93, 0.85))
    _set_light(C, "SS_Q_FRim", F0 + Vector((-6, 6, 5)), F0 + Vector((0, 0, -1)), 2000, 3, (0.55, 0.7, 1.0))
    tgt("fault", F0 + Vector((0, 0, -0.6))); tgt("seam", F0 + Vector((3.0, 0, -0.9))); tgt("focus", focus.location.copy())
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="quake",
                parts=dict(houses=houses, lamps=lamps, fis=fis, globe=globe, gm=gm, flashes=flashes, blocks=blocks, seam=seam,
                           focus=focus, rings=rings, arrows=arrows, glow=glow, actor_root=actor_root))
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in QUAKE_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "qcalm", f0, f1])
    HOOK["segs"] = segs
    _quake_animate(segs, frames, arm)

def _noise_on(o, path, idx, strength, scale, f0, f1, phase=0.0):
    fc = next((c for c in fcurves(o) if c.data_path == path and c.array_index == idx), None)
    if fc is None:
        o.keyframe_insert(path, index=idx, frame=1); fc = next((c for c in fcurves(o) if c.data_path == path and c.array_index == idx), None)
    if fc is None: return
    md = fc.modifiers.new("NOISE"); md.strength = strength; md.scale = scale; md.phase = phase
    md.use_restricted_range = True; md.frame_start = f0; md.frame_end = f1; md.blend_in = 6; md.blend_out = 6

def lean_bones(arm, names, degs, keys, sign=1, axis=0):
    """Bend bones on top of whatever animates them (mocap, IK, quaternion or euler): a COPY_ROTATION from an empty
    holding the angle, mixed AFTER in local space; `keys` = [(frame, 0..1 influence)]."""
    from mathutils import Euler
    for n, d in zip(names, degs):
        pb = arm.pose.bones.get(n)
        if pb is None: continue
        e = D.objects.new("SS_Lean_" + n, None); coll("SS_HOOK").objects.link(e); e.empty_display_size = 0.01
        r = [0.0, 0.0, 0.0]; r[axis] = math.radians(d) * sign; e.rotation_euler = Euler(r)
        c = pb.constraints.new("COPY_ROTATION"); c.name = "SS_lean"; c.target = e
        c.target_space = "LOCAL"; c.owner_space = "LOCAL"; c.mix_mode = "AFTER"
        for f, v in keys: c.influence = v; c.keyframe_insert("influence", frame=int(f))

def _quake_animate(segs, frames, arm):
    from mathutils import Vector
    P = HOOK["parts"]
    def seg(name): return next(((a, b) for x, a, b in segs if x == name), None)
    sh = seg("qshake"); fa = seg("qfall"); en = seg("qend"); cv = seg("qcover")
    s0 = sh[0] if sh else frames - 60; s1 = (cv or fa or sh or (0, frames))[1]
    rnd = random.Random(3)
    for k, hs in enumerate(P["houses"]):                                          # buildings rock, lamps whip
        hs.rotation_mode = "XYZ"
        _noise_on(hs, "rotation_euler", 0, math.radians(2.2), 3 + k % 3, s0, s1, k * 7.0)
        _noise_on(hs, "rotation_euler", 1, math.radians(1.6), 3.5, s0, s1, k * 3.0)
    for k, lp in enumerate(P["lamps"]):
        lp.rotation_mode = "XYZ"; _noise_on(lp, "rotation_euler", 0, math.radians(6), 2.5, s0, s1, k * 5.0); _noise_on(lp, "rotation_euler", 1, math.radians(5), 2.8, s0, s1, k * 2.0)
    fis = P["fis"]
    for f, sx, sy in ((1, 0.0, 0.0), (s0 + 15, 0.0, 0.0), (s0 + 22, 4.0, 0.1), (s0 + 40, 14.0, 0.45), (s1, 16.0, 0.7)):
        fis.scale.x = sx; fis.scale.y = sy; fis.keyframe_insert("scale", index=0, frame=f); fis.keyframe_insert("scale", index=1, frame=f)
    if sh:
        try:
            dust = principled_mat("SS_Q_Dust", (0.6, 0.55, 0.48), rough=1.0, alpha=0.35)
            particle_fx("SS_FX_QDust", tuple(fis.location + Vector((0, 0, 0.1))), 3.0, s0 + 20, s1, 220, 1.2, 0.8, -0.3, 60, dust, 0.06, 0.6, brownian=0.6, drag=0.5, up=0.8)
        except Exception as e: print("dust", e)
    # the man: calm idle -> knees bend, arms out for balance, torso sways
    if arm:
        bm = HOOK["bm"]; ar = P["actor_root"]
        sp = [arm.pose.bones[n] for n in bm.get("spines", []) if n in arm.pose.bones]
        for b in sp: b.rotation_mode = "XYZ"
        for b in sp[:2]:                                                          # idle breathing before
            _noise_on(arm, 'pose.bones["%s"].rotation_euler' % b.name, 0, math.radians(0.6), 30, 1, s0)
            _noise_on(arm, 'pose.bones["%s"].rotation_euler' % b.name, 2, math.radians(4.0), 4, s0, s1)
            _noise_on(arm, 'pose.bones["%s"].rotation_euler' % b.name, 1, math.radians(3.0), 5, s0, s1)
        z0 = ar.location.z
        rise = (s1 + 8, s1 + 45) if cv and s1 + 45 < frames else None          # shaking over -> he slowly stands up
        zk = [(1, 0), (s0 + 10, 0), (s0 + 22, -0.14)]
        if cv: zk += [(cv[0], -0.18), (cv[0] + 12, -0.62), (s1, -0.6)] + ([(rise[0], -0.6), (rise[1], 0.0)] if rise else [])
        else: zk += [((fa or sh or (0, frames))[0] + 5, -0.2), (s1, -0.18)]
        for f, dz in zk:
            ar.location.z = z0 + dz; ar.keyframe_insert("location", index=2, frame=f)
        _noise_on(ar, "location", 0, 0.04, 3, s0 + 10, s1); _noise_on(ar, "location", 1, 0.03, 3.5, s0 + 10, s1)
        for s_, (he, hp, xs) in HOOK.get("hands", {}).items():
            hk = [(1, Vector((0, 0, 0))), (s0 + 8, Vector((0, 0, 0))), (s0 + 22, Vector((xs * 0.32, -0.12, 0.38)))]
            if cv:                                                                # DROP, COVER: both hands over the back of the head
                hh = HOOK["T"]["man"].location + Vector((xs * 0.09, -0.02, -0.24)) - hp
                hk += [(cv[0], Vector((xs * 0.34, -0.1, 0.34))), (cv[0] + 12, hh), (s1, hh)]
                if rise: hk += [(rise[0], hh), (rise[1], Vector((0, 0, 0)))]
            else: hk += [(s1, Vector((xs * 0.34, -0.1, 0.34)))]
            for f, off in hk:
                he.location = hp + off; he.keyframe_insert("location", frame=f)
            _noise_on(he, "location", 2, 0.06, 3, s0 + 22, (cv or (s1, s1))[0], xs * 10)
        if cv and sp:                                                            # torso folds forward over the knees
            keys = ((cv[0], 0.0), (cv[0] + 12, 1.0), (s1, 1.0)) + (((rise[0], 1.0), (rise[1], 0.0)) if rise else ())
            lean_bones(arm, [b.name for b in sp[:3]], (22, 16, 10), keys, HOOK.get("q_lean_sign", 1))
        body = next((c for c in arm.children_recursive if c.type == "MESH" and c.data.shape_keys and "eyeWideLeft" in c.data.shape_keys.key_blocks), None)
        if body:
            kbs = body.data.shape_keys.key_blocks
            def setk(base, f, v):
                for n in (base, base + "Left", base + "Right"):
                    if n in kbs: kbs[n].value = v; kbs[n].keyframe_insert("value", frame=int(f))
            for k_, v_ in (("eyeWide", 0.8), ("browInnerUp", 0.85), ("jawOpen", 0.3), ("mouthStretch", 0.4)):
                setk(k_, 1, 0); setk(k_, s0 + 6, 0); setk(k_, s0 + 14, v_); setk(k_, s1, v_ * 0.9)
            for fb in range(20, s0, 95):                                          # calm blinks
                for n in ("eyeBlinkLeft", "eyeBlinkRight"):
                    if n in kbs: kbs[n].value = 0; kbs[n].keyframe_insert("value", frame=fb); kbs[n].value = 1; kbs[n].keyframe_insert("value", frame=fb + 3); kbs[n].value = 0; kbs[n].keyframe_insert("value", frame=fb + 6)
    # Earth: slow spin, plate cracks drift
    g = P["globe"]; p1 = seg("qplates"); p2 = seg("qplates2")
    a, b = (p1 or (1, 60))[0], (p2 or p1 or (1, 60))[1]
    g.rotation_euler.z = 0; g.keyframe_insert("rotation_euler", index=2, frame=a); g.rotation_euler.z = math.radians(35); g.keyframe_insert("rotation_euler", index=2, frame=b)
    mp = P["gm"].node_tree.nodes.get(P["gm"].get("mapping", ""))
    if mp and p2:
        mp.inputs["Location"].default_value = (0, 0, 0); mp.inputs["Location"].keyframe_insert("default_value", frame=p2[0])
        mp.inputs["Location"].default_value = (0.04, 0.02, 0); mp.inputs["Location"].keyframe_insert("default_value", frame=p2[1])
    if en:
        g.keyframe_insert("rotation_euler", index=2, frame=en[0]); g.rotation_euler.z = math.radians(70); g.keyframe_insert("rotation_euler", index=2, frame=en[1])
        for k, f_ in enumerate(P["flashes"]):
            t0 = en[0] + rnd.randint(0, max(1, en[1] - en[0] - 12))
            for f, s_ in ((t0, 0.0), (t0 + 3, 0.07), (t0 + 12, 0.0)):
                f_.scale = (s_, s_, s_); f_.keyframe_insert("scale", frame=f)
    # fault: arrows push -> stuck (nothing moves) -> bend + red glow grows -> SNAP: blocks jump, bend gone, waves
    st = seg("qstuck"); ss = seg("qstress"); sl = seg("qslip"); wv = seg("qwaves"); su = seg("qsurface")
    for a_ in P["arrows"]:
        if st:
            for f, s_ in ((st[0], 0), (st[0] + 8, 3.6), (st[0] + 12, 3.0), ((sl or st)[0], 3.0), ((sl or st)[0] + 6, 0.0)):
                a_.scale = (s_, s_, s_); a_.keyframe_insert("scale", frame=f)
    es = next((s for s in next(n for n in P["glow"].node_tree.nodes if n.type == "BSDF_PRINCIPLED").inputs if s.name == "Emission Strength"), None)
    if ss and sl:
        for k, (r_, blk, top) in enumerate(P["blocks"]):
            sgn = 1 if k == 0 else -1
            for ob in (blk, top):
                md = ob.modifiers.get("Bend")
                for f, ang in ((ss[0], 0.0), (sl[0], math.radians(9) * sgn), (sl[0] + 3, -math.radians(2) * sgn), (sl[0] + 8, 0.0)):
                    md.angle = ang; ob.keyframe_insert('modifiers["Bend"].angle', frame=f)
            x0 = r_.location.x
            for f, dx in ((sl[0], 0.0), (sl[0] + 3, 0.45 * sgn), (sl[0] + 6, 0.4 * sgn)):
                r_.location.x = x0 + dx; r_.keyframe_insert("location", index=0, frame=f)
            _noise_on(r_, "location", 2, 0.05, 1.5, sl[0], sl[0] + 30)
        if es:
            for f, v in ((ss[0], 0.0), (sl[0], 18.0), (sl[0] + 4, 40.0), (sl[0] + 14, 0.0)):
                es.default_value = v; es.keyframe_insert("default_value", frame=f)
        HOOK["flash"].append(sl[0] + 2)
    fo = P["focus"]
    if sl:
        for f, s_ in ((sl[0] + 1, 0.0), (sl[0] + 4, 0.35), (sl[0] + 10, 0.18), ((su or wv or sl)[1], 0.18)):
            fo.scale = (s_, s_, s_); fo.keyframe_insert("scale", frame=f)
    if wv:
        w0, w1 = wv[0], (su or wv)[1]
        for k, rg in enumerate(P["rings"]):
            a_ = w0 + k * 9
            for f, s_ in ((a_, 0.0), (a_ + 2, 0.2), (min(w1, a_ + 45), 3.4)):
                rg.scale = (s_, s_, s_); rg.keyframe_insert("scale", frame=f)
            key_visibility(rg, [(a_, min(w1, a_ + 45) + 1)], True)
    if su:
        for k, (r_, blk, top) in enumerate(P["blocks"]):
            _noise_on(top, "location", 2, 0.06, 1.2, su[0] + 10, su[1], k * 4.0)

def quake_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in QUAKE_FX), "qcalm")
    tab = {"qcalm": ("man", 32, (1.0, -3.4, 0.25), (0.7, -2.5, 0.15)), "qplates": ("globe", 35, (3.5, -12.5, 2.0), (2.8, -10.5, 1.5)),
           "qplates2": ("globe", 50, (2.0, -13.0, 1.2), (1.2, -11.5, 1.8)), "qstuck": ("fault", 26, (10.0, -5.0, 3.6), (9.0, -4.4, 3.1)),
           "qstress": ("seam", 30, (6.5, -2.6, 1.4), (5.4, -2.1, 1.1)), "qslip": ("seam", 32, (4.8, -1.9, 1.0), (4.6, -1.8, 0.95)),
           "qwaves": ("focus", 26, (7.0, -3.5, 1.8), (8.0, -4.0, 2.4)), "qsurface": ("fault", 24, (11.0, -6.0, 3.0), (12.0, -6.5, 4.5)),
           "qshake": ("street", 28, (-7.5, -2.2, -0.6), (-6.5, -2.0, -0.7)), "qfall": ("man", 30, (1.6, -3.4, 0.2), (1.3, -2.9, 0.1)), "qcover": ("man", 28, (2.2, -3.6, -0.1), (1.8, -3.1, -0.25)),
           "qend": ("globe", 32, (4.0, -15.0, 2.0), (6.0, -19.0, 3.0))}
    tn, lens, a, b = tab.get(x_, tab["qcalm"])
    if alt: a, b = b, tuple(v * 1.15 for v in b)
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8 if x_ in ("qcalm", "qfall", "qcover") else 8.0
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    if x_ in ("qshake", "qfall", "qcover", "qslip"):                                         # the camera operator gets shaken too
        for idx in range(3): _noise_on(cam, "location", idx, 0.06 if x_ != "qslip" else 0.12, 2.0, f0, f1, idx * 9.0 + i)
    return cam

# ---------------- ANIMAL KIT: real rigged animals from Sketchfab (CC-BY) + LION ATTACK hook (valley edge, stalk, leap, dodge, relief) ----------------
LION_FX = ("lsit", "lwatch", "lstalk", "lturn", "lcharge", "lleap", "ldodge", "lmiss", "lstand", "lback", "lrelief")
FX_LIST += [x for x in LION_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in LION_FX if x not in HOOK_FX)
ANIMALS = {  # name -> (Sketchfab uid, title, author, actions we use, real length m)
    "lion": ("e5adb6265b944c5990031a9aa93ee316", "Lion", "planeta-elefante", ("Idle", "Walk", "Runing", "Runing Fast", "Jumping", "Roarning", "Walk Back", "Attack Right Paw"), 2.9)}

def animal_import(kind, C):
    """Download once (cached in ~/ShortsStudio/library), import, and wrap in a controller empty:
    controller origin = the animal's feet on the ground, local +X = the way it faces. Returns (ctrl, arm, actions)."""
    from mathutils import Vector, Matrix
    uid, title, author, acts_wanted, L = ANIMALS[kind]
    folder = os.path.join(os.path.expanduser("~"), "ShortsStudio", "library", "%s_%s" % (kind, uid[:8])); os.makedirs(folder, exist_ok=True)
    hits = glob.glob(os.path.join(folder, "**", "*.glb"), recursive=True)
    if not hits:
        tok = (prefs().sketchfab_token or "").strip()
        if not tok: raise RuntimeError("Sher ke liye Sketchfab token chahiye: Preferences > Shorts Studio > Sketchfab token")
        r = fetch_sketchfab({"uid": uid, "name": title}, folder, {"sketchfab_token": tok}); hits = [r["gltf"]]
    add_credit({"name": title, "author": author, "url": "https://sketchfab.com/3d-models/" + uid, "license": "CC BY 4.0"})
    before = set(D.objects); acts0 = set(D.actions)
    w = bpy.context.window_manager.windows[0]; area = next((a for a in w.screen.areas if a.type == "VIEW_3D"), None)
    kw = dict(window=w, scene=bpy.context.scene, view_layer=bpy.context.view_layer)
    if area: kw.update(area=area, region=[r for r in area.regions if r.type == "WINDOW"][0])
    with bpy.context.temp_override(**kw): bpy.ops.import_scene.gltf(filepath=hits[0])
    new = [o for o in D.objects if o not in before]
    for o in new:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
        if o.type == "MESH" and len(o.data.vertices) < 60 and not o.vertex_groups: o.hide_render = o.hide_viewport = True   # helper spheres
    arm = next(o for o in new if o.type == "ARMATURE")
    acts = {a.name: a for a in D.actions if a not in acts0}
    if not arm.animation_data: arm.animation_data_create()
    for t_ in arm.animation_data.nla_tracks: t_.mute = True                # importer stash: never let it decide the pose
    ref = acts.get("Walk") or acts.get("Idle") or next(iter(acts.values()))   # the way it WALKS is forward (Idle faces ~170 deg off)
    _set_action(arm, ref)
    bpy.context.scene.frame_set(int(sum(ref.frame_range) / 2)); bpy.context.view_layer.update()
    pb = arm.pose.bones
    ground = arm.matrix_world @ next((b for b in pb if "rootmotion" in b.name.lower()), pb[0]).head
    hip = arm.matrix_world @ next(b for b in pb if b.name.endswith("ROOTSHJnt_01") or "pelvis" in b.name.lower() or "hip" in b.name.lower()).head
    head = arm.matrix_world @ next(b for b in pb if "head" in b.name.lower()).head
    fwd = head - hip; fwd.z = 0; fwd.normalize()
    Mc = Matrix.Translation(Vector((hip.x, hip.y, ground.z))) @ Matrix.Rotation(math.atan2(fwd.y, fwd.x), 4, "Z")
    ctrl = D.objects.new("SS_A_%s" % kind, None); C.objects.link(ctrl); ctrl.matrix_world = Mc; ctrl.rotation_mode = "XYZ"
    for o in [o for o in new if o.parent is None]:
        o.parent = ctrl; o.matrix_parent_inverse = Mc.inverted()
    ctrl.matrix_world = Matrix.Identity(4)
    me = next(o for o in new if o.type == "MESH" and not o.hide_render)
    for sl in me.material_slots:                                          # fur reads softer: rougher, a touch of sheen
        m_ = sl.material
        if m_ and m_.node_tree:
            b_ = next((n for n in m_.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if b_:
                b_.inputs["Roughness"].default_value = 0.85
                _sock(b_, ["Sheen Weight", "Sheen"], 0.4)
    arm.animation_data.action = None
    return ctrl, arm, acts, me

def _set_action(ob, a):
    ad = ob.animation_data or ob.animation_data_create(); ad.action = a
    try:
        if a is not None and hasattr(ad, "action_slot") and getattr(a, "slots", None) and ad.action_slot is None: ad.action_slot = a.slots[0]
    except Exception as e: print("action slot", e)

def animal_clip(arm, acts, name, f0, f1, speed=1.0, track=0, blend=5):
    """Play an imported action between f0 and f1 (looped), on NLA tracks that alternate so clips cross-fade."""
    a = acts.get(name)
    if a is None: return None
    ad = arm.animation_data or arm.animation_data_create()
    nm_ = ("SS_CLIP_A", "SS_CLIP_B")[track % 2]          # own tracks: the glTF importer fills the stack with muted stash tracks
    tr = ad.nla_tracks.get(nm_)
    if tr is None: tr = ad.nla_tracks.new(); tr.name = nm_
    tr.mute = False
    st = tr.strips.new("%s_%d" % (name, f0), int(f0), a)
    st.scale = 1.0 / max(0.05, speed); clip = (a.frame_range[1] - a.frame_range[0]) * st.scale
    st.repeat = max(0.1, (f1 - f0 + blend) / max(1.0, clip))      # a slow clip may need less than one loop
    st.blend_in = st.blend_out = min(blend, (st.frame_end - st.frame_start) / 3)
    for at_ in ("extrapolation", "extend_mode"):          # renamed in Blender 5.x
        if hasattr(st, at_):
            try: setattr(st, at_, "NOTHING"); break
            except Exception: pass
    return st

def block_hook_lion(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    import bmesh
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.76; T = {}; rnd = random.Random(21)
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None: e.parent = parent; e.matrix_parent_inverse = parent.matrix_world.inverted()
        T[name] = e; return e
    # ================= the valley edge =================
    rock = _hook_mat("SS_L_Rock", (0.16, 0.13, 0.11), 0.9, 1.2); grass_m = _hook_mat("SS_L_Grass", (0.1, 0.16, 0.035), 0.95, 0.4)
    def lumpy(o, amt=0.35):
        tx = D.textures.get("SS_L_RockTex") or D.textures.new("SS_L_RockTex", "CLOUDS")
        tx.noise_scale = 0.35
        sd = o.modifiers.new("Sub", "SUBSURF"); sd.levels = sd.render_levels = 2
        dp = o.modifiers.new("Lumps", "DISPLACE"); dp.texture = tx; dp.strength = amt; dp.mid_level = 0.5; dp.texture_coords = "GLOBAL"
    _box("SS_L_Cliff", C, O + Vector((-28, 0, -30.1)), (60, 60, 60), rock)
    top = _grid("SS_L_Top", C, -58, 2.0, -30, 30, 120, 120, lambda x, y: 0.1 * math.sin(x * 0.35) * math.cos(y * 0.3) * min(1.0, abs(x) / 4.0), grass_m)
    top.location = O
    for k in range(9):                                                   # broken edge stones
        st = D.objects.new("SS_L_Stone", D.meshes.get("SS_L_st") or _icosphere_mesh("SS_L_st", 2)); C.objects.link(st)
        if not st.data.materials: st.data.materials.append(rock)
        st.location = O + Vector((2.0 + rnd.uniform(-0.6, 0.2), -9 + k * 2.2 + rnd.uniform(-0.6, 0.6), rnd.uniform(-0.4, 0.0)))
        st.scale = (rnd.uniform(0.4, 0.9), rnd.uniform(0.5, 1.1), rnd.uniform(0.3, 0.6)); st.rotation_euler = (rnd.uniform(0, 3), rnd.uniform(0, 3), rnd.uniform(0, 3)); lumpy(st)
    seat = D.objects.new("SS_L_Seat", D.meshes.get("SS_L_seatm") or _icosphere_mesh("SS_L_seatm", 3)); C.objects.link(seat)
    if not seat.data.materials: seat.data.materials.append(rock)
    seat.location = O + Vector((0.45, 0, 0.18)); seat.scale = (0.45, 0.55, 0.3); lumpy(seat, 0.12)
    blade = bmesh.new()                                                  # grass: instanced blades on the plateau
    for j in range(5):
        a = j * 1.25; v0 = blade.verts.new((0.012 * math.cos(a), 0.012 * math.sin(a), 0)); v1 = blade.verts.new((-0.012 * math.cos(a), -0.012 * math.sin(a), 0))
        v0.co = (0, 0.012 * math.cos(a), 0.012 * math.sin(a)); v1.co = (0, -0.012 * math.cos(a), -0.012 * math.sin(a))
        v2 = blade.verts.new((0.26 + 0.06 * (j % 3), 0.06 * math.cos(a + 0.4), 0.06 * math.sin(a + 0.4)))
        blade.faces.new((v0, v1, v2))
    bo = _bm_obj("SS_L_Blade", C, blade, [principled_mat("SS_L_BladeM", (0.18, 0.24, 0.06), rough=0.7)]); bo.hide_render = bo.hide_viewport = False
    bo.location = O + Vector((0, 0, -50))
    def field(name, center, dims, count, size, mat_col, length_rand=0.5):
        gp = _box(name, C, O + center, dims, grass_m)
        ob_ = bo if mat_col is None else D.objects.new(name + "_Blade", bo.data.copy())
        if mat_col is not None:
            C.objects.link(ob_); ob_.location = O + Vector((0, 0, -50)); ob_.data.materials.clear()
            ob_.data.materials.append(principled_mat(name + "_M", mat_col, rough=0.75))
        ps = gp.modifiers.new("Grass", "PARTICLE_SYSTEM").particle_system.settings
        ps.type = "HAIR"; ps.count = count; ps.hair_length = 1.0; ps.render_type = "OBJECT"; ps.instance_object = ob_
        ps.particle_size = size; ps.size_random = length_rand; ps.use_rotations = True; ps.rotation_mode = "NOR"
        ps.phase_factor_random = 2.0; ps.rotation_factor_random = 0.12
        gp.show_instancer_for_render = False; gp.show_instancer_for_viewport = False
        try: ps.display_percentage = 20
        except Exception: pass
        return gp
    field("SS_L_GrassField", Vector((-9, 0, 0.02)), (22, 20, 0.01), 45000, 0.8, None)
    field("SS_L_TallGrass", Vector((-13.5, 1.5, 0.02)), (7, 12, 0.01), 9000, 3.4, (0.42, 0.33, 0.12), 0.35)   # dry savanna grass: the lion's cover
    sun = D.lights.new("SS_L_Sun", "SUN"); sun.energy = 3.0; sun.color = (1.0, 0.72, 0.45); sun.angle = math.radians(3)
    so = D.objects.new("SS_L_Sun", sun); C.objects.link(so); so.rotation_euler = (math.radians(78), 0, math.radians(95))   # low sun over the valley
    _set_light(C, "SS_L_Fill", O + Vector((-4, -6, 3)), O + Vector((0, 0, 1)), 250, 4, (0.6, 0.7, 1.0))
    # ================= the man =================
    arm = None; bm_ = {}; man = D.objects.new("SS_L_Man", None); C.objects.link(man); man.location = O + Vector((0.3, 0, 0)); man.rotation_mode = "XYZ"
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        k_ = H / max(1e-6, max(p.z for p in pts) - min(p.z for p in pts)); actor_root.scale = tuple(v * k_ for v in actor_root.scale)
        bpy.context.view_layer.update(); bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr", "shinl", "shinr", "forearml", "forearmr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            actor_root.matrix_world = (Matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0))) @ Rm).to_4x4() @ actor_root.matrix_world
            bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((man.location.x - pel.x, man.location.y - pel.y, man.location.z - min(p.z for p in pts)))
            bpy.context.view_layer.update()
            Mw = actor_root.matrix_world.copy(); actor_root.parent = man; actor_root.matrix_parent_inverse = man.matrix_world.inverted(); actor_root.matrix_world = Mw
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            HOOK.update(arm=arm, bm=bm_, pel_h=pel.z - O.z, actor=actor_root,
                        ank={s_: man.matrix_world.inverted() @ _wpos(arm, bm_["shin" + s_], True) for s_ in "lr"})
            def empty(nm):
                e = D.objects.new(nm, None); C.objects.link(e); e.parent = man; e.empty_display_size = 0.05; return e
            def ik(bone, target, pole):
                c = arm.pose.bones[bone].constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = 2; c.pole_angle = math.radians(-90)
            E = {}
            for s_ in "lr":
                E["foot" + s_] = empty("SS_L_Foot_" + s_); E["knee" + s_] = empty("SS_L_Knee_" + s_)
                E["hand" + s_] = empty("SS_L_Hand_" + s_); E["elb" + s_] = empty("SS_L_Elbow_" + s_)
                ik(bm_["shin" + s_], E["foot" + s_], E["knee" + s_]); ik(bm_["forearm" + s_], E["hand" + s_], E["elb" + s_])
            HOOK["E"] = E
    tgt("man", O + Vector((0.3, 0, 0.9)), man); tgt("face", O + Vector((0.35, 0, H * 0.62)), man)
    if arm and "head" in bm_:                                             # camera targets ride on his bones (always on his face / chest)
        for tn, bn, off in (("face", bm_["head"], Vector((0.07, 0, 0.06))), ("man", (bm_.get("spines") or [bm_["head"]])[-1], Vector((0, 0, 0)))):
            e = T[tn]; p = arm.matrix_world @ arm.pose.bones[bn].head + off
            e.parent = arm; e.parent_type = "BONE"; e.parent_bone = bn; bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(p)
    tgt("duel", O + Vector((0.4, -1.45, 1.0)))
    # ================= the lion =================
    try:
        lion, larm, lacts, lmesh = animal_import("lion", C)
        HOOK.update(lion=lion, larm=larm, lacts=lacts)
        tgt("lion", O + Vector((0.4, 0, 0.9))); T["lion"].parent = lion; T["lion"].location = (0.4, 0, 0.9)
        tgt("lionhead", O); T["lionhead"].parent = lion; T["lionhead"].location = (1.85, 0, 1.0)
    except Exception as e:
        print("lion import failed", e); traceback.print_exc(); HOOK["lion"] = None
        set_status("Sher download nahi hua: %s" % e)
    tgt("edge", O + Vector((1.2, -0.6, 0.6))); tgt("mid", O + Vector((-0.8, 0.0, 0.9)))
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="lion_attack", man=man)
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in LION_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "lsit", f0, f1])
    HOOK["segs"] = segs
    if HOOK.get("lion"):
        try: HOOK["stride"] = animal_strides(HOOK["lion"], HOOK["larm"], HOOK["lacts"])
        except Exception as e: print("stride measure failed", e); HOOK["stride"] = {}
    try: _lion_animate(segs, frames)
    except Exception as e: print("lion animate failed", e); traceback.print_exc()
    try: n_ = keep_apart(HOOK.get("lion"), _man_points, frames); print("lion clearance: %d frames pushed" % n_)
    except Exception as e: print("clearance failed", e); traceback.print_exc()

def _lion_animate(segs, frames):
    from mathutils import Vector
    O = HOOK["O"]; man = HOOK["man"]; E = HOOK.get("E"); arm = HOOK.get("arm"); bm = HOOK.get("bm", {})
    def seg(name): return next(((a, b) for x, a, b in segs if x == name), None)
    def S(name, default):
        return seg(name) or default
    end = frames
    # ---------- man: poses (local to SS_L_Man: +X = valley, +Y = his left) ----------
    if E and arm:
        ph = HOOK["pel_h"]; ank = HOOK["ank"]; act = HOOK["actor"]
        sit_drop = ph - 0.5                                               # pelvis comes down onto the rock
        POSE = {
            "sit": dict(drop=sit_drop, foot=lambda s_: Vector((0.55, (0.16 if s_ == "l" else -0.16), 0.08)),
                        knee=lambda s_: Vector((1.5, (0.3 if s_ == "l" else -0.3), 1.2)),
                        hand=lambda s_: Vector((0.48, (0.19 if s_ == "l" else -0.19), 0.66)), elb=lambda s_: Vector((0.0, (0.7 if s_ == "l" else -0.7), 0.8))),
            "crouch": dict(drop=0.35, foot=lambda s_: Vector((0.05, (0.25 if s_ == "l" else -0.25), 0.08)),
                           knee=lambda s_: Vector((1.5, (0.4 if s_ == "l" else -0.4), 0.9)),
                           hand=lambda s_: Vector((0.35, (0.45 if s_ == "l" else -0.45), 0.85)), elb=lambda s_: Vector((0.0, (0.9 if s_ == "l" else -0.9), 0.9))),
            "big": dict(drop=0.0, foot=lambda s_: Vector((ank[s_].x, ank[s_].y * 1.6, ank[s_].z)),
                        knee=lambda s_: Vector((1.5, (0.3 if s_ == "l" else -0.3), 0.6)),
                        hand=lambda s_: Vector((0.08, (0.45 if s_ == "l" else -0.45), ph + 0.82)), elb=lambda s_: Vector((-0.3, (1.0 if s_ == "l" else -1.0), ph + 0.6))),
            "relief": dict(drop=0.06, foot=lambda s_: Vector((ank[s_].x, ank[s_].y * 1.3, ank[s_].z)),
                           knee=lambda s_: Vector((1.5, (0.2 if s_ == "l" else -0.2), 0.6)),
                           hand=lambda s_: (Vector((0.2, 0.05, ph + 0.42)) if s_ == "l" else Vector((0.12, -0.28, ph - 0.1))),
                           elb=lambda s_: Vector((0.2, (0.8 if s_ == "l" else -0.8), ph))),
        }
        def put(pose, f):
            P = POSE[pose]
            for s_ in "lr":
                for key, fn in (("foot", "foot"), ("knee", "knee"), ("hand", "hand"), ("elb", "elb")):
                    e = E[key + s_]; p = P[fn](s_) + Vector((0, 0, P["drop"]))     # pose heights are world heights; the body root is lowered by drop
                    e.location = p; e.keyframe_insert("location", frame=int(f))
        a_sit = 1; t = S("lturn", (90, 150)); c = S("lcharge", (150, 180)); lp = S("lleap", (180, 230)); dg = S("ldodge", (230, 270))
        ms = S("lmiss", (270, 310)); stn = S("lstand", (310, 350)); bk = S("lback", (350, 400)); rl = S("lrelief", (400, end))
        key_ = []
        key_.append((1, "sit", Vector((0.3, 0, 0)), 0.0, 0.0))
        key_.append((dg[0] + 1, "sit", Vector((0.3, 0, 0)), 0.0, 0.0))
        HOOK["dive_side"] = "r"
        key_.append((dg[0] + 7, "crouch", Vector((0.25, -1.0, 0)), math.radians(50), math.radians(-20)))    # throws himself to his right
        key_.append((dg[0] + 14, "crouch", Vector((0.1, -1.9, 0)), math.radians(80), math.radians(-35)))
        key_.append((ms[1] - 6, "crouch", Vector((-0.1, -2.2, 0)), math.radians(70), math.radians(-30)))
        key_.append((stn[0] + 10, "big", Vector((-0.3, -2.3, 0)), 0.0, math.radians(50)))                  # up on his feet, facing the lion
        key_.append((bk[1], "big", Vector((-0.3, -2.3, 0)), 0.0, math.radians(50)))
        key_.append((rl[0] + 12, "relief", Vector((-0.3, -2.3, 0)), 0.0, math.radians(100)))              # watches it go, breathes out
        key_.append((end, "relief", Vector((-0.3, -2.3, 0)), 0.0, math.radians(100)))
        for f, pose, off, roll, yaw in key_:
            put(pose, f)
            man.location = O + off + Vector((0, 0, -POSE[pose]["drop"] + (0.25 if abs(roll) > 0.5 else 0.0)))
            man.rotation_euler = (roll, 0, yaw); man.keyframe_insert("location", frame=f); man.keyframe_insert("rotation_euler", frame=f)
        sp = [arm.pose.bones[n] for n in bm.get("spines", []) if n in arm.pose.bones]
        hd = arm.pose.bones.get(bm.get("head")); nk = arm.pose.bones.get(bm.get("neck"))
        for b in sp + [hd, nk]:
            if b is not None: b.rotation_mode = "XYZ"
        def look(f, yaw_deg, pitch=0.0):                                      # twist the head (and a bit of spine) to look around
            for b, k in ((hd, 0.55), (nk, 0.3)):
                if b is not None: b.rotation_euler = (math.radians(pitch * k), math.radians(yaw_deg * k), 0); b.keyframe_insert("rotation_euler", frame=int(f))
            if sp: sp[-1].rotation_euler = (math.radians(6 if f < t[0] else 0), math.radians(yaw_deg * 0.15), 0); sp[-1].keyframe_insert("rotation_euler", frame=int(f))
        look(1, 0, -5); look(t[0] - 4, 0, -5); look(t[0] + 6, 85, 5); look(c[1], 90, 5); look(dg[0] + 4, 30, 0); look(stn[0] + 10, 0, 8)
        look(bk[1], 0, 8); look(rl[0] + 12, 0, -18); look(end, 0, -12)
        for b in sp[:2] + [nk]:                                               # breathing: calm -> tense -> heaving -> slow relief
            if b is None: continue
            fc = next((cc for cc in fcurves(arm) if cc.data_path == 'pose.bones["%s"].rotation_euler' % b.name and cc.array_index == 0), None)
            if fc:
                for (fa, fb, st_, sc_) in ((1, t[0], 0.4, 40), (stn[0], bk[1], 1.2, 6), (rl[0], end, 2.0, 18)):
                    md = fc.modifiers.new("NOISE"); md.strength = math.radians(st_); md.scale = sc_; md.use_restricted_range = True
                    md.frame_start = fa; md.frame_end = fb; md.blend_in = md.blend_out = 6
        body = next((cc for cc in arm.children_recursive if cc.type == "MESH" and cc.data.shape_keys and "eyeWideLeft" in cc.data.shape_keys.key_blocks), None)
        if body:
            kbs = body.data.shape_keys.key_blocks
            def face(f, **kv):
                for base, v in kv.items():
                    for n in (base, base + "Left", base + "Right"):
                        if n in kbs: kbs[n].value = v; kbs[n].keyframe_insert("value", frame=int(f))
            calm = dict(eyeWide=0, browInnerUp=0, jawOpen=0, mouthStretch=0, mouthFunnel=0, eyeBlink=0, mouthSmile=0.15, browDown=0, eyeSquint=0)
            face(1, **calm); face(t[0], **calm)
            face(t[0] + 5, eyeWide=0.9, browInnerUp=1.0, jawOpen=0.25, mouthStretch=0.3, mouthSmile=0)
            face(dg[0] + 6, eyeWide=0.4, browDown=0.6, eyeSquint=0.6, jawOpen=0.45, mouthStretch=0.7, browInnerUp=0.3)
            face(stn[0] + 8, eyeWide=0.5, browDown=0.8, jawOpen=0.75, mouthStretch=0.6, browInnerUp=0.0, eyeSquint=0.2)      # shouting
            face(bk[1], eyeWide=0.5, browDown=0.7, jawOpen=0.55, mouthStretch=0.5)
            face(rl[0] + 10, eyeWide=0, browDown=0, jawOpen=0.2, mouthStretch=0, mouthFunnel=0.6, eyeBlink=0.85, browInnerUp=0.6, eyeSquint=0)   # long exhale
            face(rl[0] + 40, mouthFunnel=0.1, jawOpen=0.05, eyeBlink=0.0, browInnerUp=0.3, mouthSmile=0.35)
            face(end, mouthSmile=0.4, browInnerUp=0.2)
            for fb in list(range(20, t[0] - 6, 70)) + list(range(rl[0] + 50, end - 6, 80)):
                for n in ("eyeBlinkLeft", "eyeBlinkRight"):
                    if n in kbs:
                        v0 = kbs[n].value; kbs[n].keyframe_insert("value", frame=fb); kbs[n].value = 1; kbs[n].keyframe_insert("value", frame=fb + 3)
                        kbs[n].value = v0; kbs[n].keyframe_insert("value", frame=fb + 6)
    # ---------- lion: hidden -> stalk -> charge -> leap -> lands at the edge -> roar -> backs off -> runs ----------
    lion = HOOK.get("lion"); la = HOOK.get("larm"); A = HOOK.get("lacts") or {}
    if lion is None: return
    w_ = S("lwatch", (40, 90)); st_ = S("lstalk", (90, 140)); t = S("lturn", (140, 170)); c = S("lcharge", (170, 200)); lp = S("lleap", (200, 250))
    dg = S("ldodge", (250, 280)); ms = S("lmiss", (280, 320)); stn = S("lstand", (320, 360)); bk = S("lback", (360, 410)); rl = S("lrelief", (410, end))
    path = [(1, (-12.5, 1.6, 0), 0), (st_[0], (-12.5, 1.6, 0), 0), (st_[1], (-8.0, 1.2, 0), 0), (t[1], (-6.6, 1.1, 0), 0),
            (c[1] - 2, (-2.6, 0.5, 0), -8), (lp[1], (-1.4, 0.32, 0.15), -8), (dg[0] + 10, (0.2, 0.05, 0.2), -8), (dg[1] - 4, (1.2, -0.1, 0), -8),
            (ms[0] + 10, (1.45, -0.15, 0), -40), (ms[1], (1.3, -0.4, 0), -110), (stn[1], (1.1, -0.6, 0), -130),
            (bk[1], (1.6, 0.4, 0), -130), (rl[0] + 15, (0.2, 1.8, 0), 160), (end, (-7.0, 4.5, 0), 150)]
    for f, (x, y, z), yaw in path:
        lion.location = O + Vector((x, y, z)); lion.rotation_euler = (0, 0, math.radians(yaw))
        lion.keyframe_insert("location", frame=int(f)); lion.keyframe_insert("rotation_euler", frame=int(f))
    for fc in fcurves(lion):
        if fc.data_path == "location" and fc.array_index == 2:
            for kp in fc.keyframe_points: kp.interpolation = "BEZIER"
    k = 0
    def clip(n, a, b, sp=1.0):
        nonlocal k
        if b > a:
            try:
                n2, sp2 = gait_speed(lion, HOOK.get("stride", {}), n, a, b, sp)     # feet match the ground speed: no sliding
                animal_clip(la, A, n2, a, b, sp2, k)
            except Exception as e: print("lion clip", n, a, b, e)
            k += 1
    base = la.animation_data.nla_tracks.get("SS_CLIP_BASE")                  # bottom layer: a near-still walk under everything,
    if base is None and A.get("Walk"):                                       # so no frame is ever left without a pose
        base = la.animation_data.nla_tracks.new(); base.name = "SS_CLIP_BASE"; base.mute = False
        st0 = base.strips.new("base", 1, A["Walk"]); st0.scale = 12.0; st0.repeat = max(1.0, (end + 10) / ((A["Walk"].frame_range[1] - A["Walk"].frame_range[0]) * 12.0))
    clip("Walk", 1, st_[0], 0.08); clip("Walk", st_[0], t[1], 0.55)        # hidden, barely moving -> slow, careful stalk
    clip("Runing Fast", t[1], c[1]); clip("Jumping", c[1], dg[1], 21.0 / max(8, dg[1] - c[1]))      # the leap in slow motion
    clip("Attack Right Paw", dg[1], ms[0] + 12); clip("Roarning", ms[0] + 12, stn[1])
    clip("Walk Back", stn[1], bk[1]); clip("Runing", bk[1], end)
    HOOK["slowmo"] = (lp[0], dg[1])

LOCOMOTION = {"Walk": "Runing", "Runing": "Runing Fast", "Walk Back": None, "Runing Fast": None}

def animal_strides(ctrl, arm, acts):
    """Measure how far each walk/run clip carries the body per cycle (foot travel relative to the hips, in the animal's
    own forward axis). Used so the legs move exactly as fast as the animal travels."""
    from mathutils import Vector
    s = bpy.context.scene; keep = s.frame_current; ad = arm.animation_data or arm.animation_data_create(); old = ad.action
    pb = arm.pose.bones
    feet = [b for b in pb if re.search(r"foot|paw|toe|ankle|hoof", b.name, re.I) and not b.children] or \
           sorted([b for b in pb if not b.children], key=lambda b: (arm.matrix_world @ b.bone.head_local).z)[:4]
    hip = next((b for b in pb if b.name.endswith("ROOTSHJnt_01") or "pelvis" in b.name.lower() or "hip" in b.name.lower()), pb[0])
    out = {}
    inv = ctrl.matrix_world.inverted()
    for name in LOCOMOTION:
        a = acts.get(name)
        if a is None: continue
        ad.action = a
        f0, f1 = int(a.frame_range[0]), int(a.frame_range[1]); rng = []
        for b in feet[:4]:
            xs = []
            for f in range(f0, f1 + 1, max(1, (f1 - f0) // 24)):
                s.frame_set(f); M = inv @ arm.matrix_world
                xs.append((M @ b.head).x - (M @ hip.head).x)
            if xs: rng.append(max(xs) - min(xs))
        rng.sort()
        if rng: out[name] = (max(0.05, rng[len(rng) // 2]), max(1, f1 - f0))
    ad.action = old; s.frame_set(keep)
    print("strides:", out)
    return out

def _path_len(obj, a, b):
    from mathutils import Vector
    fc = {c.array_index: c for c in fcurves(obj) if c.data_path == "location"}
    if 0 not in fc or 1 not in fc: return 0.0
    d = 0.0; px, py = fc[0].evaluate(a), fc[1].evaluate(a)
    for f in range(int(a) + 1, int(b) + 1):
        x, y = fc[0].evaluate(f), fc[1].evaluate(f); d += math.hypot(x - px, y - py); px, py = x, y
    return d

def gait_speed(obj, strides, name, a, b, default):
    """Playback speed so one stride of the clip covers one stride of ground. Too fast for a walk -> switch to a run."""
    if name not in strides or b <= a: return name, default
    dist = _path_len(obj, a, b)
    if dist < 0.05: return name, default
    while True:
        st, cyc = strides[name]
        sp = dist * cyc / (st * (b - a))
        up = LOCOMOTION.get(name)
        if sp > 1.8 and up and up in strides: name = up; continue
        return name, max(0.25, min(2.5, sp))

def _man_points():
    """World points along the man's body (posed bones), for keep_apart."""
    from mathutils import Vector
    arm = HOOK.get("arm"); bm = HOOK.get("bm", {}); man = HOOK.get("man")
    if arm and bm:
        pts = []
        for k in ("head", "thighl", "thighr", "shinl", "shinr", "upperarml", "upperarmr", "forearml", "forearmr"):
            if k in bm and bm[k] in arm.pose.bones: pts.append(arm.matrix_world @ arm.pose.bones[bm[k]].head)
        for n in bm.get("spines", [])[-1:]:
            pts.append(arm.matrix_world @ arm.pose.bones[n].head)
        if pts: return pts
    if man: return [man.matrix_world.translation + Vector((0, 0, z)) for z in (0.3, 0.9, 1.5)]
    return []

def keep_apart(obj, other_points, frames, clear=0.85, body=((-1.0, 0.85), (-0.4, 0.9), (0.3, 0.95), (0.9, 1.0), (1.5, 1.05), (1.85, 1.0))):
    """Zack rule - characters never touch: wherever the animal's body comes closer than `clear` to the person, slide the
    animal away sideways (smoothly, over a few frames either side). Returns how many frames needed a push."""
    from mathutils import Vector
    if obj is None: return 0
    s = bpy.context.scene; keep = s.frame_current
    fc = {c.array_index: c for c in fcurves(obj) if c.data_path == "location"}
    if not all(i in fc for i in range(3)): return 0
    LP = [Vector((x, 0, z)) for x, z in body]; total = 0
    for it in range(3):
        push = {}
        for f in range(1, frames + 1, 2):
            s.frame_set(f); M = obj.matrix_world; mp = other_points(); best = Vector((0, 0, 0))
            for lp in LP:
                w = M @ lp
                for q in mp:
                    d = w - q; dist = d.length
                    if dist < clear:
                        h = Vector((d.x, d.y, 0)); h = h.normalized() if h.length > 1e-4 else Vector((-1, 0, 0))
                        cand = h * (clear - dist + 0.05)
                        if cand.length > best.length: best = cand
            if best.length > 1e-4: push[f] = best
        if not push: break
        total += len(push)
        lo, hi = max(1, min(push) - 12), min(frames, max(push) + 12)
        base = {f: Vector([fc[i].evaluate(f) for i in range(3)]) for f in range(lo, hi + 1)}
        def off(f):                                                  # smooth envelope of the pushes around f
            acc = Vector((0, 0, 0)); best_w = 0.0
            for g, v in push.items():
                w_ = max(0.0, 1.0 - abs(g - f) / 12.0)
                if w_ > 0 and v.length * w_ > acc.length: acc = v * w_
            return acc
        for f in range(lo, hi + 1, 2):
            v = base[f] + off(f)
            for i in range(3): fc[i].keyframe_points.insert(f, v[i])
        for i in range(3): fc[i].update()
    s.frame_set(keep)
    return total

def lion_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in LION_FX), "lsit")
    tab = {"lsit": ("man", 30, (-3.4, -2.4, 0.5), (-2.8, -2.0, 0.35)), "lwatch": ("lionhead", 85, (3.0, -0.8, -0.05), (2.6, -0.7, -0.05)),
           "lstalk": ("lion", 40, (1.0, -4.2, -0.5), (0.6, -3.8, -0.5)), "lturn": ("face", 55, (1.1, 1.3, 0.05), (0.9, 1.05, 0.05)),
           "lcharge": ("lion", 32, (5.0, -1.6, -0.45), (3.2, -1.2, -0.4)), "lleap": ("mid", 28, (0.4, -6.0, 0.3), (0.0, -5.6, 0.3)),
           "ldodge": ("man", 32, (2.8, -3.0, 0.1), (2.4, -2.6, 0.0)), "lmiss": ("lion", 30, (3.4, -1.3, -0.15), (2.9, -1.0, -0.2)),   # over the drop, looking back at its face
           "lstand": ("duel", 28, (2.6, -2.6, -0.25), (2.3, -2.3, -0.3)), "lback": ("duel", 30, (2.9, -2.9, 0.0), (3.3, -3.3, 0.1)),  # side two-shot: man and lion both clear
           "lrelief": ("face", 50, (0.5, 1.6, 0.05), (0.3, 0.95, 0.02))}
    tn, lens, a, b = tab.get(x_, tab["lsit"])
    if tn not in T: tn = "man"
    if alt: a, b = b, tuple(v * 1.12 for v in b)
    lion = HOOK.get("lion")
    if lion is not None and tn in ("lion", "lionhead"):          # offsets are written for a lion facing +X: turn them with the lion
        fc = next((c for c in fcurves(lion) if c.data_path == "rotation_euler" and c.array_index == 2), None)
        yaw = fc.evaluate((f0 + f1) / 2) if fc else 0.0; cy, sy = math.cos(yaw), math.sin(yaw)
        a = (a[0] * cy - a[1] * sy, a[0] * sy + a[1] * cy, a[2]); b = (b[0] * cy - b[1] * sy, b[0] * sy + b[1] * cy, b[2])
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.0 if x_ in ("lwatch", "lturn", "lrelief") else 4.0
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    if x_ in ("lcharge", "ldodge", "lmiss", "lstand"):
        for idx in range(3): _noise_on(cam, "location", idx, 0.035, 2.0, f0, f1, idx * 7.0 + i)
    return cam

ZACK_POST = []      # kits add callouts/overlays that need the final cameras (gauge, speed lines, labels)

# ---------------- ROOF JUMP KIT (v2.25): a man jumps off a 10-storey roof holding an umbrella ----------------
# Facts used by the example script: big rain umbrella ~1.7 m wide; it would need >= 4 m (and never flip) for a safe
# 5 m/s landing (Univ. of Leicester, Physics Special Topics 2023); MythBusters: umbrellas slowed the fall, landing still deadly.
RJ_FX = ("rstand", "rlook", "rjump", "rfall", "rsize", "rflip", "rfast", "rfreeze", "rgiant")
FX_LIST += [x for x in RJ_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in RJ_FX if x not in HOOK_FX)

def _day_facade():
    m = D.materials.get("SS_RJ_Facade")
    if m: return m
    m = D.materials.new("SS_RJ_Facade"); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    tc = nt.nodes.new("ShaderNodeNewGeometry"); sep = nt.nodes.new("ShaderNodeSeparateXYZ"); lk(tc.outputs["Position"], sep.inputs[0])   # metres, not the box's unit coords
    uu = nt.nodes.new("ShaderNodeMath"); uu.operation = "ADD"; lk(sep.outputs[0], uu.inputs[0]); lk(sep.outputs[1], uu.inputs[1])
    cmb = nt.nodes.new("ShaderNodeCombineXYZ"); lk(uu.outputs[0], cmb.inputs[0]); lk(sep.outputs[2], cmb.inputs[1])
    br = nt.nodes.new("ShaderNodeTexBrick")
    for k, v in (("Scale", 1.0), ("Mortar Size", 0.55), ("Brick Width", 1.6), ("Row Height", 3.0), ("Mortar Smooth", 0.0)):
        if k in br.inputs: br.inputs[k].default_value = v
    try: br.offset = 0.0; br.squash = 1.0
    except Exception: pass
    br.inputs["Color1"].default_value = (0.05, 0.08, 0.12, 1); br.inputs["Color2"].default_value = (0.07, 0.1, 0.14, 1)
    br.inputs["Mortar"].default_value = (0.62, 0.58, 0.52, 1); lk(cmb.outputs[0], br.inputs["Vector"])
    lk(br.outputs["Color"], b.inputs["Base Color"])
    _sock(b, ["Specular IOR Level", "Specular"], 0.25)                 # no hot sun blob on the wall
    rr = nt.nodes.new("ShaderNodeMapRange"); rr.inputs["To Min"].default_value = 0.85; rr.inputs["To Max"].default_value = 0.24
    lk(br.outputs["Fac"], rr.inputs["Value"]); lk(rr.outputs[0], b.inputs["Roughness"])          # glass windows shiny, concrete matte
    return m

def _umbrella(name, C, R=0.85, col=(0.75, 0.04, 0.05)):
    """Procedural umbrella, handle bottom at the origin, shaft up +Z. Canopy has a shape key 'Inside' (flipped by wind)."""
    import bmesh
    from mathutils import Vector
    root = D.objects.new(name, None); C.objects.link(root)
    met = principled_mat("SS_RJ_Metal", (0.2, 0.2, 0.22), rough=0.3); _sock(next(n for n in met.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    sh = _cyl_obj(name + "_Shaft", C, 0.009, 0.95, 10); sh.location = (0, 0, 0.475); sh.parent = root; sh.data.materials.append(met)
    hd = principled_mat("SS_RJ_Handle", (0.08, 0.05, 0.03), rough=0.5)
    cu = D.curves.new(name + "_Hook", "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.016; cu.bevel_resolution = 3
    sp = cu.splines.new("BEZIER"); sp.bezier_points.add(2)
    for bp, co in zip(sp.bezier_points, ((0, 0, 0.12), (0, 0, -0.02), (0.08, 0, -0.03))):
        bp.co = co; bp.handle_left_type = bp.handle_right_type = "AUTO"
    cu.materials.append(hd); hk = D.objects.new(name + "_Hook", cu); C.objects.link(hk); hk.parent = root
    fab = D.materials.get("SS_RJ_Fabric")
    if fab is None:
        fab = principled_mat("SS_RJ_Fabric", col, rough=0.55); nt = fab.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        _sock(b, ["Sheen Weight", "Sheen"], 0.5)
        try: fab.use_backface_culling = False
        except Exception: pass
    nr, ns = 14, 64; h = 0.32 * R / 0.85; top = 0.98
    bm = bmesh.new(); rows = []
    tip = bm.verts.new((0, 0, top + 0.01))
    for i in range(1, nr + 1):
        t = i / nr; row = []
        for j in range(ns):
            a = 2 * math.pi * j / ns; scal = 1.0 - 0.07 * t ** 3 * abs(math.sin(4 * a)) ** 0.5     # scalloped edge between the 8 ribs
            r = R * t * scal; z = top - h * t * t + 0.02 * t ** 3 * (1 - abs(math.cos(4 * a)))
            row.append(bm.verts.new((r * math.cos(a), r * math.sin(a), z)))
        rows.append(row)
    for j in range(ns): bm.faces.new((tip, rows[0][j], rows[0][(j + 1) % ns]))
    for i in range(nr - 1):
        for j in range(ns):
            k = (j + 1) % ns; bm.faces.new((rows[i][j], rows[i + 1][j], rows[i + 1][k], rows[i][k]))
    me = D.meshes.new(name + "_Canopy"); bm.to_mesh(me); bm.free(); me.materials.append(fab)
    for p in me.polygons: p.use_smooth = True
    can = D.objects.new(name + "_Canopy", me); C.objects.link(can); can.parent = root
    so = can.modifiers.new("Thick", "SOLIDIFY"); so.thickness = 0.004
    can.shape_key_add(name="Basis", from_mix=False); kb = can.shape_key_add(name="Inside", from_mix=False); kb.value = 0.0   # 5.x starts new keys at 1
    for v, pv in zip(kb.data, me.vertices):                         # wind pushes the rim up past the top: a bowl, ribs bent
        x, y, z = pv.co; r = math.hypot(x, y); t = r / R
        if r > 1e-5:
            k_ = 0.82 + 0.05 * math.sin(7 * math.atan2(y, x)); v.co = (x * k_, y * k_, top + 0.55 * t ** 1.5 * (R / 0.85) + 0.04 * math.sin(5 * math.atan2(y, x)) * t)
    for k in range(8):                                               # ribs (dark lines from the top to the rim)
        a = 2 * math.pi * k / 8
        rb = _cyl_obj(name + "_Rib%d" % k, C, 0.004, R * 1.02, 6); rb.data.materials.append(met); rb.parent = can
        rb.location = (0.5 * R * math.cos(a), 0.5 * R * math.sin(a), top - 0.45 * h); rb.rotation_euler = (0, math.radians(90) - 0.36 * (0.85 / R) * 0.8, a)
        rb.hide_render = rb.hide_viewport = True                     # (kept off: they cannot follow the flip shape key)
    root["ss_canopy"] = can.name
    return root, can

def _measure_bar(name, C, width, label, parent, z):
    """White dimension line with end ticks and a big label - the Zack-style size callout."""
    m = principled_mat("SS_RJ_Measure", (1, 1, 1), rough=0.4, emit=(1, 1, 1), emit_strength=2.5)
    root = D.objects.new(name, None); C.objects.link(root); root.parent = parent; root.location = (0, 0, z)
    bar = _box(name + "_Bar", C, (0, 0, 0), (width, 0.012, 0.012), m); bar.parent = root
    for sx in (-1, 1):
        tk = _box(name + "_Tick", C, (sx * width / 2, 0, 0), (0.012, 0.012, 0.12), m); tk.parent = root
    cu = D.curves.new(name + "_Txt", "FONT"); cu.body = label; cu.size = 0.22 * max(1.0, width / 1.7) ** 0.5; cu.align_x = "CENTER"
    cu.extrude = 0.004; tx = D.objects.new(name + "_Txt", cu); C.objects.link(tx); tx.parent = root; tx.location = (0, 0, 0.1)
    tx.rotation_euler = (math.radians(90), 0, math.radians(180)); cu.materials.append(m)
    return root

def _rj_fall_curve(z0, z1, f_a, f_flip, f_b, R=0.85):
    """Physical fall (gravity + drag of body + umbrella; less drag once it flips), time-stretched to fit the shots.
    Returns {frame: (z, speed m/s)}."""
    g, m = 9.81, 78.0; rho = 1.2
    k_open = 0.5 * rho * (1.42 * math.pi * R * R + 1.0 * 0.7)        # umbrella (Cd 1.42, from the Leicester paper) + body
    k_flip = 0.5 * rho * (0.45 * math.pi * (0.8 * R) ** 2 + 1.0 * 0.7)
    dt = 0.005; t = 0.0; z = z0; v = 0.0; samples = [(0.0, z, 0.0)]; t_flip = None
    frac_flip = (f_flip - f_a) / max(1, f_b - f_a)
    while z > z1:
        prog = (z0 - z) / max(1e-6, z0 - z1); k = k_open if prog < frac_flip else k_flip
        if prog >= frac_flip and t_flip is None: t_flip = t
        a = g - k * v * v / m; v += a * dt; z -= v * dt; t += dt; samples.append((t, z, v))
    T = samples[-1][0]; out = {}
    for f in range(f_a, f_b + 1):
        tt = T * (f - f_a) / max(1, f_b - f_a)
        s = min(samples, key=lambda q: abs(q[0] - tt)); out[f] = (max(z1, s[1]), s[2])
    return out

def block_hook_roof(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.78; T = {}
    BH = 30.0                                                          # 10 storeys
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None: e.parent = parent; e.matrix_parent_inverse = parent.matrix_world.inverted()
        T[name] = e; return e
    # ---------------- the street and the buildings ----------------
    fac = _day_facade(); conc = _set_mat("SS_RJ_Concrete", (0.5, 0.48, 0.45), 0.85, 0.25, 3)
    asph = _set_mat("SS_RJ_Asphalt", (0.16, 0.16, 0.165), 0.7, 0.3, 18); side = _set_mat("SS_RJ_Side", (0.36, 0.35, 0.34), 0.8, 0.2, 10)
    line = principled_mat("SS_RJ_Line", (0.85, 0.82, 0.7), rough=0.5)
    _box("SS_RJ_Road", C, O + Vector((0, -16, -0.05)), (160, 10, 0.1), asph)
    _box("SS_RJ_SideNear", C, O + Vector((0, -9, 0.06)), (160, 4, 0.12), side)
    _box("SS_RJ_SideFar", C, O + Vector((0, -23, 0.06)), (160, 4, 0.12), side)
    for x in range(-70, 71, 9): _box("SS_RJ_Dash", C, O + Vector((x, -16, 0.004)), (3, 0.14, 0.01), line)
    _box("SS_RJ_Main", C, O + Vector((0, 0, BH / 2)), (14, 14, BH), fac)
    _box("SS_RJ_Roof", C, O + Vector((0, 0, BH + 0.05)), (14, 14, 0.1), conc)
    for nm, loc, dims in (("PF", (0, -6.85, BH + 0.35), (14, 0.3, 0.6)), ("PL", (-6.85, 0, BH + 0.35), (0.3, 14, 0.6)), ("PR", (6.85, 0, BH + 0.35), (0.3, 14, 0.6))):
        _box("SS_RJ_Parapet" + nm, C, O + Vector(loc), dims, conc)
    rnd = random.Random(12)
    for k, x in enumerate((-22, -36, 21, 36, -52, 52)):                  # neighbours on our side
        h = rnd.uniform(18, 42); _box("SS_RJ_Nb%d" % k, C, O + Vector((x, rnd.uniform(-1, 2), h / 2)), (rnd.uniform(11, 15), 14, h), fac)
    for k, x in enumerate(range(-60, 61, 15)):                           # the other side of the street
        h = rnd.uniform(15, 45); _box("SS_RJ_Op%d" % k, C, O + Vector((x, -32 - rnd.uniform(0, 2), h / 2)), (rnd.uniform(12, 14.5), 14, h), fac)
    _box("SS_RJ_Ground", C, O + Vector((0, 0, -0.12)), (400, 400, 0.1), _set_mat("SS_RJ_Dirt", (0.25, 0.24, 0.22), 0.9, 0.2, 2))
    sun = D.lights.new("SS_RJ_Sun", "SUN"); sun.energy = 4.0; sun.color = (1.0, 0.93, 0.82); sun.angle = math.radians(4.0)
    so = D.objects.new("SS_RJ_Sun", sun); C.objects.link(so); so.rotation_euler = (math.radians(50), 0, math.radians(-25))
    # ---------------- the man (faces the street = -Y) ----------------
    man = D.objects.new("SS_RJ_Man", None); C.objects.link(man); man.rotation_mode = "XYZ"
    edge = O + Vector((0, -6.85, BH + 0.65)); man.location = edge; man.rotation_euler.z = -math.pi / 2
    arm = None; bm_ = {}
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        k_ = H / max(1e-6, max(p.z for p in pts) - min(p.z for p in pts)); actor_root.scale = tuple(v * k_ for v in actor_root.scale)
        bpy.context.view_layer.update(); bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr", "forearml", "forearmr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            actor_root.matrix_world = (Matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0))) @ Rm).to_4x4() @ actor_root.matrix_world   # faces +X
            bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((-pel.x, -pel.y, -min(p.z for p in pts)))
            bpy.context.view_layer.update()
            Mw = actor_root.matrix_world.copy(); actor_root.parent = man; actor_root.matrix_parent_inverse = Matrix.Identity(4)
            actor_root.matrix_world = man.matrix_world @ Mw
    # umbrella held over the head with both hands (man-local: +X forward, +Y left)
    umb, can = _umbrella("SS_RJ_Umbrella", C)
    umb.parent = man; umb.location = (0.1, 0.0, H - 0.11)            # hands just above the head (within arm reach), face clear
    big, bcan = _umbrella("SS_RJ_BigUmbrella", C, R=2.0)
    big.parent = man; big.location = (0.1, 0.0, H - 0.29); big.scale = (0, 0, 0)
    tgt("umb", O, can); T["umb"].parent = can; T["umb"].matrix_parent_inverse = Matrix.Identity(4); T["umb"].location = (0, 0, 0.8)
    if arm and bm_:
        def empty(nm, loc, par):
            e = D.objects.new(nm, None); C.objects.link(e); e.parent = par; e.location = loc; e.empty_display_size = 0.04; return e
        for s_, z_, el in (("r", 0.0, -0.7), ("l", 0.08, 0.7)):
            hand_t = empty("SS_RJ_Hand_" + s_, (0, 0, z_ + 0.06), umb); pole = empty("SS_RJ_Elbow_" + s_, (0.0, el, H - 0.25), man)
            c = arm.pose.bones[bm_["forearm" + s_]].constraints.new("IK"); c.target = hand_t; c.pole_target = pole; c.chain_count = 2
            c.pole_angle = math.radians(-90)
        try:
            fg = {s_: _finger_bones(arm, s_) for s_ in "lr"}
            for s_ in "lr":
                hp = arm.pose.bones.get(bm_.get("hand" + s_) or "")
                if hp: hand_pose_keys(arm, s_, "fist", 1, _curl_axes(arm, fg[s_], hp, s_), fg[s_])
        except Exception as e: print("umbrella grip fingers", e)
        tgt("face", O); e = T["face"]; e.parent = arm; e.parent_type = "BONE"; e.parent_bone = bm_["head"]
        bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(arm.matrix_world @ arm.pose.bones[bm_["head"]].head + Vector((0, -0.07, 0.07)))
        tgt("man", O); e = T["man"]; e.parent = arm; e.parent_type = "BONE"; e.parent_bone = (bm_.get("spines") or [bm_["head"]])[-1]
        bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(arm.matrix_world @ arm.pose.bones[(bm_.get("spines") or [bm_["head"]])[-1]].head)
    else:
        tgt("face", edge + Vector((0, 0, H * 0.92)), man); tgt("man", edge + Vector((0, 0, H * 0.55)), man)
    tgt("street", O + Vector((0, -10, 0.3)))
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="roof_jump", man=man, arm=arm, bm=bm_, umb=umb, can=can, big=big, BH=BH, edge=edge)
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in RJ_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "rstand", f0, f1])
    HOOK["segs"] = segs
    try: _roof_animate(segs, frames)
    except Exception as e: print("roof animate failed", e); traceback.print_exc()

def _roof_animate(segs, frames):
    from mathutils import Vector
    H_ = HOOK; man = H_["man"]; O = H_["O"]; edge = H_["edge"]; BH = H_["BH"]; arm = H_.get("arm"); bm = H_.get("bm", {})
    def S(n, d): return next(((a, b) for x, a, b in segs if x == n), d)
    jp = S("rjump", (90, 130)); fl = S("rfall", (jp[1] + 1, jp[1] + 60)); fp = S("rflip", (fl[1] + 40, fl[1] + 80)); fs_ = S("rfast", (fp[1] + 1, fp[1] + 50))
    fz = S("rfreeze", (fs_[1] + 1, fs_[1] + 60)); gi = S("rgiant", (fz[1] + 1, frames))
    t_off = jp[0] + 12                                                 # feet leave the edge
    def key(f, p):
        man.location = p; man.keyframe_insert("location", frame=int(f))
    key(1, edge); key(jp[0] + 4, edge)
    key(jp[0] + 8, edge + Vector((0, 0, -0.12)))                         # crouch
    key(t_off, edge + Vector((0, -0.6, 0.35)))                           # push off, up and out
    z0 = edge.z + 0.35; z_end = O.z + 2.4
    curve = _rj_fall_curve(z0, z_end, t_off, fp[0] + 4, fz[0])
    for f in range(t_off, fz[0] + 1, 2):
        z, v = curve[f]; drift = -0.6 - 2.2 * (1 - math.exp(-(f - t_off) / 40.0))
        key(f, Vector((edge.x, edge.y + drift, z)))
    key(fz[1], man.location.copy())                                      # FREEZE: hangs in the air, camera orbits
    H_["speed"] = max(v for z, v in curve.values()); H_["curve"] = curve
    for fc in fcurves(man):                                              # linear through the dense physics keys, hold on freeze
        if fc.data_path == "location":
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    # the "safe" version: a 4 m umbrella, slow and gentle all the way down (~5 m/s, slowed for the story)
    g0 = gi[0]; pz = O.z + 14.0
    man.location = Vector((edge.x, edge.y - 3.2, pz)); man.keyframe_insert("location", frame=g0)
    man.location = Vector((edge.x, edge.y - 3.2, O.z + 0.12)); man.keyframe_insert("location", frame=max(g0 + 10, gi[1] - 8))
    for fc in fcurves(man):
        if fc.data_path == "location":
            for kp in fc.keyframe_points:
                if kp.co.x >= g0 - 1: kp.interpolation = "BEZIER"
            for kp in fc.keyframe_points:
                if abs(kp.co.x - fz[1]) < 0.5: kp.interpolation = "CONSTANT"
    umb, big, can = H_["umb"], H_["big"], H_["can"]
    z_hold = umb.location.z                                              # hanging: the body drops below the hands, so the grip comes down
    for f, dz in ((jp[0] - 2, 0.0), (t_off + 4, -0.18)):
        umb.location.z = z_hold + dz; umb.keyframe_insert("location", index=2, frame=f)
    for f, s in ((g0 - 1, 1.0), (g0, 0.0)): umb.scale = (s, s, s); umb.keyframe_insert("scale", frame=f)
    for f, s in ((g0 - 1, 0.0), (g0, 1.0)): big.scale = (s, s, s); big.keyframe_insert("scale", frame=f)
    for o in (umb, big):
        for fc in fcurves(o):
            if fc.data_path == "scale":
                for kp in fc.keyframe_points: kp.interpolation = "CONSTANT"
    kb = can.data.shape_keys.key_blocks["Inside"]                       # the flip: a gust bends it inside out in ~6 frames
    for f, v in ((1, 0.0), (fp[0] + 2, 0.0), (fp[0] + 5, 0.55), (fp[0] + 8, 1.05), (fp[0] + 11, 0.95)):
        kb.value = v; kb.keyframe_insert("value", frame=f)
    for i_ in range(2):                                                  # canopy flutters in the wind while falling
        _noise_on(can, "rotation_euler", i_, math.radians(5 if i_ == 0 else 4), 3.0, t_off, fz[0], 3.0 + i_ * 9)
        _noise_on(H_["big"], "rotation_euler", i_, math.radians(2), 9.0, g0, frames, 7.0 + i_ * 5)
    # face fill under the giant canopy (Zack never leaves the hero's face in a black shadow)
    C = coll("SS_HOOK")
    fl = D.lights.new("SS_RJ_Fill", "AREA"); fl.size = 1.5; fl.color = (1.0, 0.92, 0.84)
    fo = D.objects.new("SS_RJ_Fill", fl); C.objects.link(fo)
    cl_ = fo.constraints.new("COPY_LOCATION"); cl_.target = man; cl_.use_offset = True; fo.location = (1.2, -2.2, 1.0)
    tk_ = fo.constraints.new("TRACK_TO"); tk_.target = H_["T"].get("face") or man; tk_.track_axis = "TRACK_NEGATIVE_Z"; tk_.up_axis = "UP_Y"
    for f, e_ in ((1, 0.0), (fp[0], 0.0), (fp[0] + 1, 120.0), (g0 - 1, 120.0), (g0, 450.0)):
        fl.energy = e_; fl.keyframe_insert("energy", frame=f)
    for fc in fcurves(fl):
        for kp in fc.keyframe_points: kp.interpolation = "CONSTANT"
    # size callouts
    ms = S("rsize", None)
    if ms:                                                               # clean Zack callout across the rim, label under it
        bar = zack_measure("SS_RJ_Size", C, 1.7, "1.7 m", umb, (0, 0, 0.64), label_size=0.24, below=True)
        for o in [bar] + list(bar.children_recursive): key_visibility(o, [(ms[0], ms[1] + 1)], True)
    bar2 = zack_measure("SS_RJ_Size4", C, 4.0, "4 m", big, (0, 0, 0.2), label_size=0.5, below=True, label_x=0.85)   # beside him, not behind him
    for o in [bar2] + list(bar2.children_recursive): key_visibility(o, [(g0 + 6, frames + 1)], True)
    # body: real mocap on the legs / back (arms stay on the umbrella through IK)
    if arm and bm:
        def clip(words, a, b, start_name, parts=("spine", "head", "legs"), speed=1.0):
            for trial, desc in pick_mocap(words, n=4):
                src = bvh_source(trial)
                if src is None: continue
                try:
                    if mocap_apply_src(arm, bm, src, a, b, parts=parts, root_motion=False, src_start=_best_start(src, start_name), speed=speed, step=2):
                        H_.setdefault("mocap", []).append("%s %d-%d" % (src["name"], a, b)); return True
                except Exception as e: print("roof mocap", e)
            return False
        clip(["relaxed", "stand"], 1, jp[0] - 1, "relief")
        clip(["jump forward", "jump"], jp[0], t_off + 8, "jump")
        clip(["fall", "falling", "flail"], t_off + 9, fz[0], "fall", speed=0.5)
        clip(["hanging", "swing", "dangle", "relaxed"], g0, frames, "relief", parts=("legs", "spine"), speed=0.6)
        body = next((cc for cc in arm.children_recursive if cc.type == "MESH" and cc.data.shape_keys and "eyeWideLeft" in cc.data.shape_keys.key_blocks), None)
        if body:
            kbs = body.data.shape_keys.key_blocks
            def face(f, **kv):
                for base, v in kv.items():
                    for n in (base, base + "Left", base + "Right"):
                        if n in kbs: kbs[n].value = v; kbs[n].keyframe_insert("value", frame=int(f))
            calm = dict(eyeWide=0, browInnerUp=0, jawOpen=0, mouthStretch=0, mouthSmile=0, browDown=0, eyeSquint=0, mouthFunnel=0)
            face(1, **dict(calm, mouthSmile=0.55, eyeSquint=0.2))                                     # confident
            face(jp[0] - 6, **dict(calm, mouthSmile=0.4, browDown=0.3))
            for kb_ in kbs[1:]:
                if re.match(r"(eyeWide|browInnerUp|jawOpen|mouthStretch|mouthFunnel|browOuterUp)", kb_.name): kb_.slider_max = 1.6   # Zack pushes faces past "real"
            face(t_off + 4, **dict(calm, eyeWide=1.3, browInnerUp=1.3, jawOpen=0.6, mouthFunnel=0.5, browOuterUp=1.0))   # WHOA
            face(fp[0] + 6, **dict(calm, eyeWide=1.45, browInnerUp=1.4, jawOpen=1.25, mouthStretch=1.1, browOuterUp=1.2))  # screaming
            face(fz[0] - 2, **dict(calm, eyeWide=1.5, browInnerUp=1.4, jawOpen=1.35, mouthStretch=1.2, browOuterUp=1.3))
            for n_ in ("jawOpen", "mouthStretchLeft", "mouthStretchRight", "mouthStretch"):     # the scream wobbles in the wind
                fc = next((c for c in fcurves(body.data.shape_keys) if c.data_path == 'key_blocks["%s"].value' % n_), None)
                if fc:
                    md = fc.modifiers.new("NOISE"); md.strength = 0.25; md.scale = 4; md.phase = hash(n_) % 40
                    md.use_restricted_range = True; md.frame_start = t_off + 8; md.frame_end = fz[0]; md.blend_in = 4; md.blend_out = 4
            face(g0 + 4, **dict(calm, browInnerUp=0.4, mouthSmile=0.5))                                # calm under the big one

def roof_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in RJ_FX), "rstand")
    tab = {"rstand": ("face", 18, (0.55, -1.05, -0.8), (0.45, -0.85, -0.62)),     # low wide hero: him + umbrella against the sky
           "rlook":  ("street", 16, None, None),                                    # POV: his shoes on the edge, 10 floors of drop
           "rjump":  ("man", 20, (3.2, -2.0, -0.4), (2.4, -3.6, -1.8)),
           "rfall":  ("face", 16, (0.32, -0.9, -0.55), (0.28, -0.78, -0.48)),       # face-cam falling with him, screaming
           "rsize":  ("man", 20, (1.5, -3.3, -1.3), (1.3, -2.9, -1.1)),             # whole man + umbrella + the 1.7 m line
           "rflip":  ("umb", 26, (1.5, -1.7, 1.1), (1.25, -1.45, 0.9)),             # above-side: the canopy turns into a bowl
           "rfast":  ("man", 18, (1.15, -1.05, 0.95), (0.95, -0.9, 0.8)),           # beside his head, looking down him at the street rushing up
           "rfreeze": ("man", 24, None, None),
           "rgiant": ("man", 22, (5.5, -9.0, -1.2), (4.2, -7.0, -1.6))}
    if alt and x_ == "rgiant": tab["rgiant"] = ("man", 18, (1.7, -3.0, -0.9), (1.35, -2.5, -0.7))   # low, under him as he touches down
    tn, lens, a, b = tab.get(x_, tab["rstand"])
    if tn not in T: tn = "man"
    if alt and a is not None and x_ != "rgiant": a, b = b, tuple(v * 1.1 for v in b)
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8 if x_ in ("rstand", "rflip", "rsize") else 5.6
    if x_ == "rlook":
        cam.animation_data_clear(); cam.constraints.clear()
        ed = HOOK["edge"]; H_ = HOOK.get("H", 1.78)
        for f, off in ((f0, (0.05, -0.62, H_ * 1.05)), (f1, (0.07, -0.82, H_ * 1.0))):   # his own eyes, leaning out over the edge
            cam.location = ed + __import__("mathutils").Vector(off); cam.keyframe_insert("location", frame=f)
        tr = cam.constraints.new("TRACK_TO"); tr.target = T["street"]; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
        cam.data.dof.use_dof = False; cam["ss_pov"] = True
    elif x_ == "rfreeze":
        cam.animation_data_clear()
        for k in range(9):
            t = k / 8; f = int(f0 + (f1 - f0) * t); az = math.radians(-120 + 100 * t); r = 3.2
            cam.location = (r * math.cos(az), r * math.sin(az), 0.4 + 0.6 * t); cam.keyframe_insert("location", frame=f)
        set_interp(cam, "BEZIER")
    else:
        for f, v in ((f0, a), (f1, b)):
            cam.location = v; cam.keyframe_insert("location", frame=f)
    if x_ in ("rfall", "rflip", "rfast"):
        for idx in range(3): _noise_on(cam, "location", idx, 0.05, 2.5, f0, f1, idx * 5.0 + i)
    if x_ in ("rfall", "rfast", "rflip", "rlook"): cam.data.dof.use_dof = False
    cam["ss_rj"] = x_
    return cam

def _roof_zack_post(s, plan, sf, cams, grp):
    """Speed streaks on the fast shots, a speed dial when it is falling fastest."""
    if HOOK.get("type") != "roof_jump": return
    curve = HOOK.get("curve") or {}
    for i, cam in enumerate(cams):
        x_ = cam.get("ss_rj") if cam else None
        if not x_: continue
        f0, f1, _ = sf[i]
        if x_ in ("rfall", "rflip"): fx_speedlines(cam, f0, f1, travel=(0, 1), n=18, seed=i)
        elif x_ == "rfast":
            fx_speedlines(cam, f0, f1, travel=(0, 1), n=22, seed=i)
            fr = sorted(curve)
            if fr:
                vals = {}
                for f in range(f0, f1 + 1, 2):
                    q = min(fr, key=lambda g: abs(g - f)); vals[f] = curve[q][1] * 3.6
                vals[f0] = 0.6 * vals[f0]                                # needle swings up as the shot starts
                fx_gauge(cam, f0, f1, vals, 100, "km/h", corner=(-1, 1), ticks=[0, 25, 50, 75, 100])
ZACK_POST.append(_roof_zack_post)
ZACK_POST.append(lambda *a: _mud_zack_post(*a))

# ---------------- CAR SKATE KIT (v2.28): a man jumps off a moving pickup onto a skateboard ----------------
# Facts used by the example script: you keep the car's speed when you leave it (inertia); street boards start to wobble
# around 30-40 km/h; a small pebble can lock a 52 mm wheel; hitting the road at 60 km/h = falling ~14 m (v^2 / 2g),
# about 5 floors; record standing skateboard speed 151.83 km/h (Diego Poncelet, Les Eboulements, 22 Sept 2026, GWR).
CS_FX = ("cride", "cspeed", "cjump", "cair", "cland", "cwobble", "cpebble", "cthrow", "cfreeze", "cbuild")
FX_LIST += [x for x in CS_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in CS_FX if x not in HOOK_FX)
CS_TRUCK = ("e1654a399b9d448a9a7ce200410ac91d", "Carry Pickup | Suzuki | Game ready", "Sketchfab (CC BY)")   # uid, title, author
CS_V = 0.3                                                             # story speed, m per frame (60 km/h shown ~1.9x slowed)

def _asphalt_mat():
    m = D.materials.get("SS_CS_Asphalt")
    if m: return m
    m = D.materials.new("SS_CS_Asphalt"); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    geo = nt.nodes.new("ShaderNodeNewGeometry")                         # metres: grain streams past at the real speed
    n1 = nt.nodes.new("ShaderNodeTexNoise"); n1.inputs["Scale"].default_value = 9.0; n1.inputs["Detail"].default_value = 12
    n2 = nt.nodes.new("ShaderNodeTexNoise"); n2.inputs["Scale"].default_value = 0.35; n2.inputs["Detail"].default_value = 3
    lk(geo.outputs["Position"], n1.inputs["Vector"]); lk(geo.outputs["Position"], n2.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB"); ramp.color_ramp.elements[0].position = 0.35; ramp.color_ramp.elements[0].color = (0.07, 0.07, 0.075, 1)
    ramp.color_ramp.elements[1].position = 0.75; ramp.color_ramp.elements[1].color = (0.24, 0.235, 0.23, 1); lk(n1.outputs["Fac"], ramp.inputs[0])
    mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.blend_type = "MULTIPLY"; mx.inputs["Factor"].default_value = 0.45
    lk(ramp.outputs["Color"], mx.inputs[6]); lk(n2.outputs["Color"], mx.inputs[7]); lk(mx.outputs[2], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.85
    bmp = nt.nodes.new("ShaderNodeBump"); bmp.inputs["Strength"].default_value = 0.35; lk(n1.outputs["Fac"], bmp.inputs["Height"]); lk(bmp.outputs[0], b.inputs["Normal"])
    return m

def _skateboard(name, C):
    """Street skateboard (~80 x 20 cm deck, 52 mm wheels), origin on the road under its centre, length along +X."""
    import bmesh
    root = D.objects.new(name, None); C.objects.link(root)
    grip = principled_mat("SS_CS_Grip", (0.02, 0.02, 0.022), rough=0.95)
    art = _set_mat("SS_CS_DeckArt", (0.9, 0.35, 0.05), 0.5, 0.4, 3.0)
    wood = principled_mat("SS_CS_Wood", (0.78, 0.6, 0.38), rough=0.6)
    metal = principled_mat("SS_CS_Truck", (0.62, 0.63, 0.66), rough=0.3); _sock(next(n for n in metal.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    urethane = principled_mat("SS_CS_Wheel", (0.95, 0.93, 0.85), rough=0.45)
    bm = bmesh.new(); L, W, T_ = 0.8, 0.205, 0.012; nx, ny = 24, 6
    rows = []
    for i in range(nx + 1):
        u = -L / 2 + L * i / nx; row = []
        for j in range(ny + 1):
            v = -W / 2 + W * j / ny
            end = max(0.0, (abs(u) - (L / 2 - 0.13)) / 0.13)              # rounded nose / tail
            v *= math.sqrt(max(0.0, 1 - end ** 2)) if end > 0 else 1.0
            z = 0.045 * end ** 1.6 + 0.004 * (abs(v) / (W / 2)) ** 2      # kicktails + concave
            row.append(bm.verts.new((u, v, z)))
        rows.append(row)
    for i in range(nx):
        for j in range(ny): bm.faces.new((rows[i][j], rows[i + 1][j], rows[i + 1][j + 1], rows[i][j + 1]))
    me = D.meshes.new(name + "_Deck"); bm.to_mesh(me); bm.free()
    me.materials.append(grip); me.materials.append(art)
    deck = D.objects.new(name + "_Deck", me); C.objects.link(deck); deck.parent = root; deck.location = (0, 0, 0.095)
    so = deck.modifiers.new("Ply", "SOLIDIFY"); so.thickness = T_; so.material_offset = 1; so.offset = -1
    deck.modifiers.new("Smooth", "SUBSURF").levels = 1
    for p in me.polygons: p.use_smooth = True
    wheels = []
    for sx in (-1, 1):
        tr = _box(name + "_Truck", C, (sx * 0.27, 0, 0.065), (0.05, 0.16, 0.035), metal, bevel=0.008); tr.parent = root
        ax = _cyl_obj(name + "_Axle", C, 0.006, 0.2, 8); ax.parent = root; ax.location = (sx * 0.27, 0, 0.026); ax.rotation_euler = (math.pi / 2, 0, 0); ax.data.materials.append(metal)
        for sy in (-1, 1):
            w = _cyl_obj(name + "_Wheel", C, 0.026, 0.032, 20); w.data.materials.append(urethane)
            piv = D.objects.new(name + "_WheelPivot", None); C.objects.link(piv); piv.parent = root; piv.location = (sx * 0.27, sy * 0.09, 0.026)
            w.parent = piv; w.rotation_euler = (math.pi / 2, 0, 0); wheels.append(piv)
            bev = w.modifiers.new("Round", "BEVEL"); bev.width = 0.006; bev.segments = 3
    root["ss_wheels"] = [p.name for p in wheels]
    return root, deck, wheels

def _pebble(name, C, size=0.012):
    import bmesh
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=size)
    rnd = random.Random(7)
    for v in bm.verts: v.co *= 1.0 + rnd.uniform(-0.18, 0.18); v.co.z *= 0.7
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    me.materials.append(_set_mat("SS_CS_Stone", (0.42, 0.38, 0.33), 0.8, 0.5, 300.0))
    for p in me.polygons: p.use_smooth = True
    o = D.objects.new(name, me); C.objects.link(o); return o

def _cs_truck(C, O):
    """The Sketchfab Suzuki Carry, scaled to a real 0.6 m tyre, facing +X, wheels on pivots so they can roll."""
    from mathutils import Vector, Matrix
    uid, title, author = CS_TRUCK
    tok = (prefs().sketchfab_token or "").strip()
    folder = os.path.join(os.path.expanduser(prefs().project_root), "_assets", "sketchfab_carry")
    hits = [os.path.join(dp, f) for dp, _, fs in os.walk(folder) for f in fs if f.lower().endswith((".glb", ".gltf"))] if os.path.isdir(folder) else []
    if not hits:
        if not tok: raise RuntimeError("Truck ke liye Sketchfab token chahiye: Preferences > Shorts Studio > Sketchfab token")
        os.makedirs(folder, exist_ok=True); hits = [fetch_sketchfab({"uid": uid, "name": title}, folder, {"sketchfab_token": tok})["gltf"]]
    add_credit({"name": title, "author": author, "url": "https://sketchfab.com/3d-models/" + uid, "license": "CC BY 4.0"})
    before = set(D.objects); bpy.ops.import_scene.gltf(filepath=hits[0]); new = [o for o in D.objects if o not in before]
    for o in new:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
    tops = [o for o in new if o.parent is None]
    root = D.objects.new("SS_CS_Truck", None); C.objects.link(root)
    for o in tops: o.parent = root
    bpy.context.view_layer.update()
    meshes = [o for o in new if o.type == "MESH"]
    def bb(o):
        ps = [o.matrix_world @ Vector(c) for c in o.bound_box]
        return ps, Vector([max(p[i] for p in ps) - min(p[i] for p in ps) for i in range(3)]), sum(ps, Vector()) / 8
    tyres = []
    for o in meshes:
        ps, d, c = bb(o)
        if c.z < 1.6 and d.z > 1.4 and abs(d.y - d.z) < 0.3 and d.x < 0.8: tyres.append(o)
    k = 0.6 / max(1e-6, (bb(tyres[0])[1].z if tyres else 1.75))      # tyre 0.6 m
    root.scale = (k, k, k); root.rotation_euler = (0, 0, -math.pi / 2)      # model front +Y -> world +X
    bpy.context.view_layer.update()
    pts = [p for o in meshes for p in bb(o)[0]]
    ctr = Vector(((max(p.x for p in pts) + min(p.x for p in pts)) / 2, (max(p.y for p in pts) + min(p.y for p in pts)) / 2, min(p.z for p in pts)))
    root.location += Vector((O.x, O.y, O.z)) - ctr; bpy.context.view_layer.update()
    rims = []
    for o in meshes:
        ps, d, c = bb(o)
        if o in tyres: continue
        if any((c - bb(t)[2]).length < 0.12 and d.z < bb(t)[1].z * 1.01 for t in tyres): rims.append(o)
    pivots = []
    for t in tyres:
        c = bb(t)[2]; piv = D.objects.new("SS_CS_TruckWheel", None); C.objects.link(piv)
        piv.parent = root; piv.matrix_world = Matrix.Translation(c) @ Matrix.Rotation(-math.pi / 2, 4, "Z")
        for o in [t] + [r for r in rims if (bb(r)[2] - c).length < 0.12]:
            mw = o.matrix_world.copy(); o.parent = piv; o.matrix_world = mw
        pivots.append(piv)
    length = max(p.x for p in pts) - min(p.x for p in pts)
    return root, pivots, length

def block_hook_carskate(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.78; T = {}
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None: e.parent = parent; e.matrix_parent_inverse = Matrix.Identity(4); e.location = loc
        T[name] = e; return e
    jp0 = next((f0 for f0, f1, fx in sf if "cjump" in fx), int(frames * 0.15))
    X0 = O.x + CS_V * (1 - jp0) - 30; X1 = O.x + CS_V * (frames - jp0) + 30      # the whole trip, with city on both sides
    Lr = X1 - X0 + 80; Xc = (X0 + X1) / 2
    # ---------------- road and city ----------------
    fac = _day_facade(); side = _set_mat("SS_CS_Side", (0.42, 0.41, 0.4), 0.8, 0.2, 10)
    line = principled_mat("SS_CS_Line", (0.9, 0.88, 0.8), rough=0.5); kerb = principled_mat("SS_CS_Kerb", (0.6, 0.58, 0.55), rough=0.7)
    _box("SS_CS_Road", C, Vector((Xc, O.y, O.z - 0.05)), (Lr, 13, 0.1), _asphalt_mat())
    for sy in (-1, 1):
        _box("SS_CS_Walk%d" % sy, C, Vector((Xc, O.y + sy * 8.5, O.z + 0.07)), (Lr, 4, 0.14), side)
        _box("SS_CS_Kerb%d" % sy, C, Vector((Xc, O.y + sy * 6.5, O.z + 0.07)), (Lr, 0.2, 0.15), kerb)
        _box("SS_CS_Edge%d" % sy, C, Vector((Xc, O.y + sy * 5.9, O.z + 0.003)), (Lr, 0.15, 0.008), line)
    x = X0 - 30
    while x < X1 + 30:
        _box("SS_CS_Dash", C, Vector((x, O.y, O.z + 0.003)), (3, 0.15, 0.008), line); x += 9
    rnd = random.Random(21); pole = principled_mat("SS_CS_Pole", (0.25, 0.26, 0.27), rough=0.4)
    for sy in (-1, 1):                                                   # blocks of buildings, a gap now and then
        x = X0 - 40
        while x < X1 + 40:
            w = rnd.uniform(10, 17); h = rnd.uniform(4.5, 9.5) if sy < 0 else rnd.uniform(17, 40)
            _box("SS_CS_Bld", C, Vector((x + w / 2, O.y + sy * (10.6 + 7), O.z + h / 2)), (w - 0.6, 14, h), fac); x += w + rnd.choice((0.4, 0.4, 0.4, 3.5))
        x = X0 - 20
        while x < X1 + 20:                                               # street lamps: something to whip past the lens
            p_ = _cyl_obj("SS_CS_Lamp", C, 0.07, 6.0, 10); p_.location = (x, O.y + sy * 7.0, O.z + 3.0); p_.data.materials.append(pole)
            arm_ = _box("SS_CS_LampArm", C, Vector((x, O.y + sy * 6.3, O.z + 5.9)), (0.12, 1.4, 0.1), pole); x += 24
    _box("SS_CS_Ground", C, Vector((Xc, O.y, O.z - 0.12)), (Lr + 200, 200, 0.1), _set_mat("SS_CS_Dirt", (0.25, 0.24, 0.22), 0.9, 0.2, 2))
    sun = D.lights.new("SS_CS_Sun", "SUN"); sun.energy = 4.2; sun.color = (1.0, 0.94, 0.84); sun.angle = math.radians(4.0)
    so = D.objects.new("SS_CS_Sun", sun); C.objects.link(so); so.rotation_euler = (math.radians(30), 0, math.radians(-30))   # high sun: short shadows, road in the light
    # ---------------- truck ----------------
    lane = O.y + 1.6; land_y = O.y - 1.2
    truck, pivots, _ = _cs_truck(C, Vector((O.x, lane, O.z)))
    bpy.context.view_layer.update()
    tpts = [o.matrix_world @ Vector(c) for o in truck.children_recursive if o.type == "MESH" for c in o.bound_box]
    txa, txb = min(p.x for p in tpts), max(p.x for p in tpts); tcx = (txa + txb) / 2; tlen = txb - txa
    bed_x = txa + 0.28 * tlen; bed_z = O.z + 0.78                         # standing spot in the open bed, behind the cab
    dg = bpy.context.evaluated_depsgraph_get()
    for dy in (0.0, 0.15, -0.15):
        hit = bpy.context.scene.ray_cast(dg, Vector((bed_x, lane + dy, O.z + 3.5)), Vector((0, 0, -1)))
        if hit[0] and O.z + 0.4 < hit[1].z < O.z + 1.3: bed_z = hit[1].z; break
    bed_dx = bed_x - tcx; H_tc = tcx - O.x
    # ---------------- skateboard, pebble ----------------
    board, deck, bwheels = _skateboard("SS_CS_Board", C)
    peb = _pebble("SS_CS_Pebble", C)
    # ---------------- the man (faces the kerb = -Y, skater stance on a board rolling along +X) ----------------
    man = D.objects.new("SS_CS_Man", None); C.objects.link(man); man.rotation_mode = "XYZ"; man.rotation_euler = (0, 0, -math.pi / 2)
    man.location = Vector((O.x + bed_dx, lane, bed_z))
    arm = None; bm_ = {}
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        k_ = H / max(1e-6, max(p.z for p in pts) - min(p.z for p in pts)); actor_root.scale = tuple(v * k_ for v in actor_root.scale)
        bpy.context.view_layer.update(); bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr", "forearml", "forearmr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            actor_root.matrix_world = (Matrix(((0, 0, 1), (1, 0, 0), (0, 1, 0))) @ Rm).to_4x4() @ actor_root.matrix_world
            bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((-pel.x, -pel.y, -min(p.z for p in pts)))
            bpy.context.view_layer.update()
            Mw = actor_root.matrix_world.copy(); actor_root.parent = man; actor_root.matrix_parent_inverse = Matrix.Identity(4)
            actor_root.matrix_world = man.matrix_world @ Mw
    if arm and bm_:
        tgt("face", O); e = T["face"]; e.parent = arm; e.parent_type = "BONE"; e.parent_bone = bm_["head"]
        bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(arm.matrix_world @ arm.pose.bones[bm_["head"]].head + Vector((0, -0.08, 0.06)))
        sp = (bm_.get("spines") or [bm_["head"]])[-1]
        tgt("man", O); e = T["man"]; e.parent = arm; e.parent_type = "BONE"; e.parent_bone = sp
        bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(arm.matrix_world @ arm.pose.bones[sp].head)
    else:
        tgt("face", Vector((0, 0, H * 0.92)), man); tgt("man", Vector((0, 0, H * 0.55)), man)
    tgt("truck", truck.matrix_world.inverted() @ Vector((tcx, lane, O.z + 0.9)), truck)
    tgt("wheel", Vector((0, 0, 0)), board); T["wheel"].location = (0.27, -0.09, 0.03)
    tgt("board", Vector((0, 0, 0)), board); T["board"].location = (0, 0, 0.12)
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="car_skate", man=man, arm=arm, bm=bm_, truck=truck, tpiv=pivots,
                board=board, bwheels=bwheels, peb=peb, lane=lane, land_y=land_y, bed_z=bed_z, bed_dx=bed_dx, X0=X0, tc=H_tc)
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in CS_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        segs.append([x_ or "cride", f0, f1])
    HOOK["segs"] = segs
    try: _cs_animate(segs, frames)
    except Exception as e: print("car skate animate failed", e); traceback.print_exc()

def _cs_animate(segs, frames):
    from mathutils import Vector, Matrix
    H_ = HOOK; man = H_["man"]; O = H_["O"]; arm = H_.get("arm"); bm = H_.get("bm", {}); V = CS_V
    truck, board, peb = H_["truck"], H_["board"], H_["peb"]
    lane, land_y, bed_z, bed_dx = H_["lane"], H_["land_y"], H_["bed_z"], H_["bed_dx"]
    def S(n, d): return next(((a, b) for x, a, b in segs if x == n), d)
    jp = S("cjump", (120, 150)); ar = S("cair", (jp[1] + 1, jp[1] + 40)); ld = S("cland", (ar[1] + 1, ar[1] + 50))
    wb = S("cwobble", (ld[1] + 1, ld[1] + 60)); pb = S("cpebble", (wb[1] + 1, wb[1] + 45)); th = S("cthrow", (pb[1] + 1, pb[1] + 50))
    fz = S("cfreeze", (th[1] + 1, th[1] + 60)); bd = S("cbuild", (fz[1] + 1, frames))
    # timing: the board drops, he crouches and leaves inside the jump shot, lands as "he lands it" starts
    drop = jp[0] + 10; crouch = jp[0] + 20; t_off = min(jp[1] - 2, jp[0] + 34); t_land = ld[0] + 3
    p_hit = min(pb[1] - 20, pb[0] + 30)                                   # the board rolls into the macro shot, then the pebble
    # BULLET TIME: the whole world (truck, board, him) slows while he is in the air and while he flies; freeze = time stops
    AIR, FLY = 36.0, 30.0                                                 # story frames those moments really take
    r_air = AIR / max(1, t_land - t_off); r_fly = FLY / max(1, fz[0] - p_hit)
    brk = [(1, 1.0), (t_off, r_air), (t_land, 1.0), (p_hit, r_fly), (fz[0], 0.0)]
    def tau(f):
        s_ = 0.0
        for k, (fa, r) in enumerate(brk):
            fb = brk[k + 1][0] if k + 1 < len(brk) else 10 ** 6
            if f <= fa: break
            s_ += r * (min(f, fb) - fa)
        return s_
    tau0 = tau(jp[0])
    def X(f): return O.x + H_.get("tc", 0.0) + V * (tau(f) - tau0)      # x of the moving world (truck centre)
    H_.update(r_air=r_air, r_fly=r_fly)
    # truck: constant speed (in story time), wheels rolling
    tx0 = truck.location.x - O.x - H_.get("tc", 0.0); kf = sorted({1, frames} | {b for b, _ in brk})
    for f in kf:
        truck.location.x = X(f) + tx0; truck.keyframe_insert("location", index=0, frame=f)
    for piv in H_["tpiv"]:
        for f in kf:
            piv.rotation_euler = (-(X(f) - X(1)) / 0.3, 0, 0); piv.keyframe_insert("rotation_euler", index=0, frame=f)
    for o in [truck] + H_["tpiv"]:
        for fc in fcurves(o):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    def mkey(f, x, y, z, pitch=0.0, roll=0.0):
        man.location = (x, y, z); man.keyframe_insert("location", frame=int(f))
        man.rotation_euler = (roll - pitch, 0, -math.pi / 2); man.keyframe_insert("rotation_euler", frame=int(f))
    bx = bed_dx
    mkey(1, X(1) + bx, lane, bed_z); mkey(crouch - 2, X(crouch - 2) + bx, lane, bed_z)
    mkey(crouch + 3, X(crouch + 3) + bx, lane, bed_z - 0.1)                       # crouch
    for k in range(0, 11):                                               # leap: sideways off the bed, still at the truck's speed
        t = k / 10; f = t_off + (t_land - t_off) * t
        y = lane + (land_y - lane) * (1 - (1 - t) ** 1.6); z = bed_z * (1 - t) + 0.11 * t + 0.55 * math.sin(math.pi * t) * (1 - 0.3 * t)
        mkey(f, X(f) + bx + 0.08 * t, y, z)
    bx2 = bx + 0.08
    mkey(t_land + 3, X(t_land + 3) + bx2, land_y, 0.09); mkey(t_land + 6, X(t_land + 6) + bx2, land_y, 0.11)   # knees absorb it
    for f in range(t_land + 8, p_hit + 1, 6):                            # riding; then the wobble shakes his whole body
        w = max(0.0, (f - wb[0]) / max(1, p_hit - wb[0])); sway = math.radians(9) * w * math.sin(f * 1.05)
        mkey(f, X(f) + bx2, land_y + 0.03 * w * math.sin(f * 1.05), 0.11, roll=sway)
    # thrown: the board stops, he keeps going (ballistic, tipping forward)
    fly_end = fz[0]; z_fz = 0.55
    for k in range(1, 13):
        t = k / 12; f = p_hit + (fly_end - p_hit) * t
        x = X(p_hit) + bx2 + (X(f) - X(p_hit)) * (1 - 0.15 * t)
        z = 0.11 + 0.9 * math.sin(math.pi * min(1, t * 0.8)) * (1 - t) + (z_fz - 0.11) * t
        mkey(f, x, land_y - 0.25 * t, z, pitch=math.radians(78) * t ** 0.8)
    mkey(bd[1] if bd else frames, man.location.x, man.location.y, man.location.z, pitch=math.radians(78))   # FREEZE till the end
    H_["x_freeze"] = man.location.x
    for fc in fcurves(man):
        for kp in fc.keyframe_points:
            along = fc.data_path == "location" and fc.array_index == 0       # travel along the road: never eased (would lag the truck)
            kp.interpolation = "BEZIER" if kp.co.x <= t_land + 7 and not along else "LINEAR"
            if abs(kp.co.x - fly_end) < 0.5: kp.interpolation = "CONSTANT"
    # board: hangs from his right hand, tossed onto the road at the truck's speed, rolls, wobbles, hits the pebble
    def bkey(f, x, y, z, rx=0.0, ry=0.0, rz=0.0):
        board.location = (x, y, z); board.keyframe_insert("location", frame=int(f))
        board.rotation_euler = (rx, ry, rz); board.keyframe_insert("rotation_euler", frame=int(f))
    hold = Vector((-0.42, -0.05, 0.42))                                   # man-local (+X = his -Y side... world): right side, hanging
    bkey(1, X(1) + bx - 0.42, lane - 0.05, bed_z + 0.42, 0, math.radians(-85)); bkey(drop, X(drop) + bx - 0.42, lane - 0.05, bed_z + 0.42, 0, math.radians(-85))
    t_road = drop + 9
    bkey(drop + 4, X(drop + 4) + bx2, (lane + land_y) / 2, bed_z * 0.6, 0, math.radians(-30))
    bkey(t_road, X(t_road) + bx2, land_y, 0.0, 0, 0)
    bkey(t_road + 2, X(t_road + 2) + bx2, land_y, 0.012, 0, 0); bkey(t_road + 4, X(t_road + 4) + bx2, land_y, 0.0, 0, 0)
    for f in sorted(set(list(range(t_road + 6, p_hit + 1, 3)) + [t_off, t_land, p_hit])):
        if f < t_road + 6: continue
        w = max(0.0, (f - wb[0]) / max(1, p_hit - wb[0])); roll = math.radians(11) * w ** 1.3 * math.sin(f * 1.05)
        yaw = math.radians(5) * w ** 1.3 * math.sin(f * 1.05 + 1.2)
        bkey(f, X(f) + bx2, land_y, 0.0, roll, 0, yaw)
    xs = X(p_hit) + bx2; peb.location = (xs + 0.27 + 0.026 + 0.01, land_y - 0.09, O.z + 0.006)
    for k, (df, dx, pitch) in enumerate(((2, 0.06, 6), (4, 0.09, 14), (7, 0.1, 8), (11, 0.1, 0))):   # front wheel stops dead, tail kicks up
        bkey(p_hit + df, xs + dx, land_y, 0.0 + 0.02 * (pitch > 0), 0, math.radians(pitch))
    for fc in fcurves(board):
        along = fc.data_path == "location" and fc.array_index == 0
        for kp in fc.keyframe_points: kp.interpolation = "LINEAR" if kp.co.x >= t_road + 6 or along else "BEZIER"
    for piv in H_["bwheels"]:                                            # skate wheels roll with the board, lock at the pebble
        for f, d in ((t_road, 0.0), (t_off, X(t_off) - X(t_road)), (t_land, X(t_land) - X(t_road)), (p_hit, X(p_hit) - X(t_road)), (frames, X(p_hit) - X(t_road) + 0.1)):
            piv.rotation_euler = (0, d / 0.026, 0); piv.keyframe_insert("rotation_euler", index=1, frame=f)
        for fc in fcurves(piv):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    H_.update(t_land=t_land, p_hit=p_hit, t_road=t_road, drop=drop, t_off=t_off)
    C = coll("SS_HOOK")
    # callouts: the pebble, and the 14 m drop that 60 km/h equals
    lab = zack_label("SS_CS_PebLbl", C, "1 cm", 0.03, parent=None, loc=(peb.location.x + 0.02, peb.location.y - 0.06, 0.06), plate=True)
    for o in [lab] + list(lab.children_recursive): key_visibility(o, [(pb[0], p_hit - 6)], True)
    if bd:
        bar = zack_measure("SS_CS_14m", C, 14.0, "14 m", None, (H_["x_freeze"] + 2.0, O.y + 8.4, O.z + 7.0), vertical=True, label_size=2.2, col=(1.0, 0.82, 0.08), plate=True)
        for o in [bar] + list(bar.children_recursive): key_visibility(o, [(bd[0] + 6, frames + 1)], True)
        tgt_e = D.objects.new("SS_FOCUS_HOOK_bar", None); coll("SS_CAMERAS").objects.link(tgt_e); tgt_e.location = (H_["x_freeze"] + 1.0, O.y + 2.0, O.z + 4.6)
        H_["T"]["bar"] = tgt_e
    # body: real mocap
    if arm and bm:
        def clip(words, a, b, start_name, parts=("spine", "head", "legs"), speed=1.0):
            for trial, desc in pick_mocap(words, n=4):
                src = bvh_source(trial)
                if src is None: continue
                try:
                    if mocap_apply_src(arm, bm, src, a, b, parts=parts, root_motion=False, src_start=_best_start(src, start_name), speed=speed, step=2):
                        H_.setdefault("mocap", []).append("%s %d-%d" % (src["name"], a, b)); return True
                except Exception as e: print("car skate mocap", e)
            return False
        clip(["relaxed", "stand"], 1, crouch - 2, "relief", parts=("spine", "head", "legs", "arms"))
        clip(["jump forward", "jump"], crouch - 1, t_land + 6, "jump", parts=("spine", "head", "legs", "arms"),
             speed=(t_off - crouch + AIR + 7) / max(1, t_land + 7 - crouch))
        clip(["balance", "balancing", "wobble"], t_land + 7, p_hit, "relief", parts=("spine", "head", "arms", "legs"), speed=0.8)
        clip(["fall", "falling", "flail"], p_hit + 1, fz[0], "fall", parts=("spine", "head", "arms", "legs"), speed=max(0.2, r_fly * 1.2))
        # IK AFTER the mocap (mocap replaces the armature action, which also holds constraint influence keys)
        def ik(bone, target, pole, keys, name):
            c = arm.pose.bones[bone].constraints.new("IK"); c.name = name; c.target = target; c.pole_target = pole
            c.chain_count = 2; c.pole_angle = math.radians(-90)
            for f, v in keys: c.influence = v; c.keyframe_insert("influence", frame=int(f))
            return c
        def emp(nm, par, loc):
            e = D.objects.new(nm, None); C.objects.link(e); e.parent = par; e.location = loc; e.empty_display_size = 0.05; return e
        def moving(e, keys):
            for f, loc in keys: e.location = loc; e.keyframe_insert("location", frame=int(f))
        a_in, a_out = t_off - 2, t_land - 3
        # right hand on the board until he lets go; then both arms: spread in the air, out for balance on the board
        hb = emp("SS_CS_Hand_board", board, (0.36, -0.03, 0.1)); eb = emp("SS_CS_Elbow_board", man, (-0.3, -0.6, 1.0))
        ik(bm["forearmr"], hb, eb, ((1, 1.0), (drop, 1.0), (drop + 3, 0.0)), "SS_IK_board")
        for s_, sy in (("l", 1), ("r", -1)):
            ht = emp("SS_CS_HandT_" + s_, man, (0.1, sy * 0.72, 1.45)); el = emp("SS_CS_ElbowT_" + s_, man, (-0.45, sy * 0.7, 1.1))
            moving(ht, ((a_in, (0.25, sy * 0.55, 1.25)), (a_in + 8, (0.1, sy * 0.78, 1.55)), (a_out, (0.15, sy * 0.74, 1.45)),
                        (t_land + 6, (0.2, sy * 0.7, 1.15)), (p_hit, (0.15, sy * 0.72, 1.3)), (p_hit + 6, (0.35, sy * 0.6, 1.7))))
            for k_ in range(t_land + 10, p_hit, 5):                        # arms windmill as the wobble grows
                w = max(0.0, (k_ - wb[0]) / max(1, p_hit - wb[0]))
                ht.location = (0.15 + 0.25 * w * math.sin(k_ * 0.9 + sy), sy * 0.72, 1.2 + 0.35 * w * math.cos(k_ * 0.9 + sy)); ht.keyframe_insert("location", frame=k_)
            ik(bm["forearm" + s_], ht, el, ((1, 0.0), (drop + 2, 0.0), (drop + 8, 0.85), (p_hit + 4, 0.85), (p_hit + 10, 0.0)), "SS_IK_arm")
        # legs: knees tucked in the air, then feet glued to the deck from the landing to the pebble
        for s_, sy, dx in (("l", 1, 0.19), ("r", -1, -0.19)):
            fa = emp("SS_CS_FootAir_" + s_, man, (0.18 if s_ == "l" else 0.02, sy * 0.13, 0.62 if s_ == "l" else 0.5))
            ka = emp("SS_CS_KneeAir_" + s_, man, (0.9, sy * 0.15, 0.75))
            ik(bm["shin" + s_], fa, ka, ((1, 0.0), (a_in, 0.0), (a_in + 6, 1.0), (a_out, 1.0), (t_land, 0.0)), "SS_IK_air")
            ft = emp("SS_CS_Foot_" + s_, board, (dx, 0.0, 0.17)); kp_ = emp("SS_CS_Knee_" + s_, board, (dx * 1.3, -0.7, 0.55))
            ik(bm["shin" + s_], ft, kp_, ((1, 0.0), (t_land - 1, 0.0), (t_land + 2, 1.0), (p_hit, 1.0), (p_hit + 2, 0.0)), "SS_IK_deck")
        body = next((cc for cc in arm.children_recursive if cc.type == "MESH" and cc.data.shape_keys and "eyeWideLeft" in cc.data.shape_keys.key_blocks), None)
        if body:
            kbs = body.data.shape_keys.key_blocks
            for kb_ in kbs[1:]:
                if re.match(r"(eyeWide|browInnerUp|jawOpen|mouthStretch|mouthFunnel|browOuterUp)", kb_.name): kb_.slider_max = 1.6
            def face(f, **kv):
                for base, v in kv.items():
                    for n in (base, base + "Left", base + "Right"):
                        if n in kbs: kbs[n].value = v; kbs[n].keyframe_insert("value", frame=int(f))
            calm = dict(eyeWide=0, browInnerUp=0, jawOpen=0, mouthStretch=0, mouthSmile=0, browDown=0, eyeSquint=0, mouthFunnel=0, browOuterUp=0)
            face(1, **dict(calm, mouthSmile=0.7, eyeSquint=0.25))                                          # cocky
            face(crouch, **dict(calm, mouthSmile=0.35, browDown=0.5, eyeSquint=0.3))                       # focus
            face(t_land + 4, **dict(calm, mouthSmile=0.8, eyeWide=0.3))                                     # he made it!
            face(wb[0] + 10, **dict(calm, eyeWide=1.1, browInnerUp=1.0, jawOpen=0.35, mouthStretch=0.5))    # uh oh
            face(p_hit + 3, **dict(calm, eyeWide=1.5, browInnerUp=1.4, jawOpen=1.3, mouthStretch=1.2, browOuterUp=1.3))   # AAAH
            face(fz[0], **dict(calm, eyeWide=1.55, browInnerUp=1.45, jawOpen=1.4, mouthStretch=1.25, browOuterUp=1.35))

def cs_camera(i, fx, f0, f1, alt=False):
    from mathutils import Vector
    T = HOOK["T"]; x_ = next((x for x in fx if x in CS_FX), "cride")
    tab = {"cride":  ("truck", 20, (-2.6, -4.8, -0.2), (-1.9, -4.1, 0.0)),        # low wide: the pickup, him standing in the back
           "cspeed": ("truck", 18, (2.2, -3.2, -0.55), (1.6, -2.7, -0.6)),          # low by the front wheel, road screaming past
           "cjump":  ("man", 18, (2.2, -2.9, -0.6), (1.4, -3.4, -0.8)),
           "cair":   ("face", 16, (0.35, -1.05, -0.15), (0.3, -0.9, -0.2)),         # face-cam in the air beside the truck
           "cland":  ("board", 16, (1.1, -0.9, 0.02), (0.9, -0.75, 0.04)),          # road level: the wheels slap down
           "cwobble": ("board", 20, (1.6, -0.55, 0.12), (1.25, -0.45, 0.1)),        # from the front, board and legs shaking
           "cpebble": ("pebble", 55, None, None),
           "cthrow": ("man", 20, (1.5, -6.0, 0.2), (2.4, -5.0, 0.3)),
           "cfreeze": ("man", 24, None, None),
           "cbuild": ("bar", 18, None, None)}
    if alt: tab["cride"] = ("face", 22, (0.9, -1.3, -0.35), (0.75, -1.1, -0.3))
    tn, lens, a, b = tab.get(x_, tab["cride"])
    if tn == "pebble":
        e = T.get("pebble") or D.objects.new("SS_FOCUS_HOOK_pebble", None)
        if "pebble" not in T: coll("SS_CAMERAS").objects.link(e); T["pebble"] = e
        e.location = HOOK["peb"].location + Vector((-0.05, 0, 0.02))
    if tn not in T: tn = "man"
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8 if x_ in ("cride", "cspeed", "cpebble") else 5.6
    if x_ == "cpebble":                                                  # macro, locked off on the road: the board arrives and stops dead
        cam.animation_data_clear(); cam.constraints.clear(); p = HOOK["peb"].location
        for f, off in ((f0, (-0.42, -0.62, 0.05)), (f1, (-0.36, -0.55, 0.06))):
            cam.location = p + Vector(off); cam.keyframe_insert("location", frame=f)
        tr = cam.constraints.new("TRACK_TO"); tr.target = T["pebble"]; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
        cam.data.dof.use_dof = True; cam.data.dof.focus_object = T["pebble"]; cam.data.dof.aperture_fstop = 2.0
        cam.data.clip_start = 0.005; cam["ss_pov"] = True
    elif x_ == "cfreeze":
        cam.animation_data_clear()
        for k in range(9):
            t = k / 8; f = int(f0 + (f1 - f0) * t); az = math.radians(-150 + 110 * t); r = 2.8
            cam.location = (r * math.cos(az), r * math.sin(az), 0.1 + 0.5 * t); cam.keyframe_insert("location", frame=f)
        set_interp(cam, "BEZIER")
    elif x_ == "cbuild":                                                 # crane up the 14 m line beside the frozen man
        cam.animation_data_clear(); cam.constraints.clear(); xf = HOOK["x_freeze"]; O = HOOK["O"]
        for f, p in ((f0, (xf - 2.4, O.y - 3.8, O.z + 0.45)), (f1, (xf - 3.4, O.y - 5.4, O.z + 1.8))):   # close behind-left, rising: big frozen man + the 14 m wall
            cam.location = p; cam.keyframe_insert("location", frame=f)
        tr = cam.constraints.new("TRACK_TO"); tr.target = T["bar"]; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
        cam.data.dof.use_dof = False; cam["ss_pov"] = True; cam.data.lens = 14
    else:
        for f, v in ((f0, a), (f1, b)):
            cam.location = v; cam.keyframe_insert("location", frame=f)
    if x_ in ("cair", "cwobble", "cthrow", "cspeed", "cland"):
        for idx in range(3): _noise_on(cam, "location", idx, 0.03 if x_ != "cwobble" else 0.05, 2.5, f0, f1, idx * 5.0 + i)
    if x_ in ("cair", "cthrow", "cland", "cwobble"): cam.data.dof.use_dof = False
    cam["ss_cs"] = x_
    return cam

def _cs_zack_post(s, plan, sf, cams, grp):
    """Wind streaks past the lens on the fast shots, the 60 km/h dial."""
    if HOOK.get("type") != "car_skate": return
    for i, cam in enumerate(cams):
        x_ = cam.get("ss_cs") if cam else None
        if not x_: continue
        f0, f1, _ = sf[i]
        if x_ in ("cair", "cthrow", "cwobble", "cspeed"): fx_speedlines(cam, f0, f1, travel=(-1, 0), n=18, seed=i)
        if x_ in ("cspeed", "cair", "cfreeze"):
            vals = {f: 60.0 for f in range(f0, f1 + 1, 4)}; vals[f0] = 0.0; vals[f0 + 6] = 62.0; vals[f0 + 10] = 60.0
            if x_ != "cspeed": vals[f0] = 60.0
            fx_gauge(cam, f0, f1, vals, 100, "km/h", corner=(-1, 1), ticks=[0, 25, 50, 75, 100])
ZACK_POST.append(_cs_zack_post)

# ---------------- MUD KIT (v2.33): a man sinks into deep mud, struggles, leans back, floats, wiggles his legs free ----------------
# Facts used by the example script: pulling a trapped foot straight out fast needs roughly the force to lift a medium car (Bonn, Univ. of
# Amsterdam); a body floats in quicksand; leaning back + small leg wiggles let water back in (Coastguard / rescue advice).
MUD_FX = ("mstep", "mpull", "msink", "mgrip", "mpullfoot", "mface", "mlean", "mfloat", "mwiggle", "mwater", "mleg", "mslide", "mfree")
MUD_UNDER = ("mgrip", "mpullfoot", "mwiggle", "mwater")          # shots under the surface, looking at his trapped legs
FX_LIST += [x for x in MUD_FX if x not in FX_LIST]
HOOK_FX = tuple(HOOK_FX) + tuple(x for x in MUD_FX if x not in HOOK_FX)

def ph_plants(uid, C):
    """Meshes of a Poly Haven model (CC0), downloaded once into ~/ShortsStudio/library; [] when offline."""
    try:
        d = _lib_dir("ph_" + uid); bl = glob.glob(os.path.join(d, "*.blend"))
        if not bl or not os.path.exists(os.path.join(d, "done")):
            bl = [fetch_polyhaven({"kind": "model", "uid": uid}, d, {"tex_res": "1k"})["blend"]]; open(os.path.join(d, "done"), "w").close()
        with D.libraries.load(bl[0]) as (a, b): b.objects = [n for n in a.objects if not re.search(r"lod[1-9]", n.lower())]
        out = []
        for o in b.objects:
            if o and o.type == "MESH" and len(o.data.vertices) > 20:
                me = o.data; me.transform(o.matrix_basis.to_3x3().to_4x4()); lo = min(v.co.z for v in me.vertices)
                cx = sum(v.co.x for v in me.vertices) / len(me.vertices); cy = sum(v.co.y for v in me.vertices) / len(me.vertices)
                me.transform(__import__("mathutils").Matrix.Translation((-cx, -cy, -lo))); out.append(me)
        return out
    except Exception as e:
        print("plants", uid, e); return []

def _wet_mud(name, col=(0.062, 0.043, 0.025), glow=False):
    """Dark, glossy, lumpy mud: puddle-smooth patches between rough clods."""
    m = principled_mat(name, col, rough=0.3); nt = m.node_tree; N = nt.nodes; L = nt.links.new
    b = next(n for n in N if n.type == "BSDF_PRINCIPLED"); g = N.new("ShaderNodeNewGeometry")
    n1 = N.new("ShaderNodeTexNoise"); n1.inputs["Scale"].default_value = 1.6; n1.inputs["Detail"].default_value = 6; L(g.outputs["Position"], n1.inputs["Vector"])
    n2 = N.new("ShaderNodeTexNoise"); n2.inputs["Scale"].default_value = 22; n2.inputs["Detail"].default_value = 5; L(g.outputs["Position"], n2.inputs["Vector"])
    cr = N.new("ShaderNodeValToRGB"); L(n1.outputs["Fac"], cr.inputs["Fac"]); e = cr.color_ramp.elements
    e[0].position = 0.36; e[0].color = (*[c * 0.55 for c in col], 1); e[1].position = 0.66; e[1].color = (*[c * 1.7 for c in col], 1)
    L(cr.outputs["Color"], b.inputs["Base Color"])
    mr = N.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = 0.38; mr.inputs["From Max"].default_value = 0.62
    mr.inputs["To Min"].default_value = 0.06; mr.inputs["To Max"].default_value = 0.42; L(n1.outputs["Fac"], mr.inputs["Value"]); L(mr.outputs[0], b.inputs["Roughness"])
    bp = N.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.35; bp.inputs["Distance"].default_value = 0.03
    L(n2.outputs["Fac"], bp.inputs["Height"]); L(bp.outputs[0], b.inputs["Normal"])
    if glow:                                                                # red pressure glow, only right around the trapped feet
        _sock(b, ["Emission Strength"], 0.0); O_ = HOOK_AT; ds = N.new("ShaderNodeVectorMath"); ds.operation = "DISTANCE"; ds.inputs[1].default_value = (O_[0], O_[1] - 0.05, O_[2] - 0.62)
        L(g.outputs["Position"], ds.inputs[0]); gm = N.new("ShaderNodeMapRange"); gm.interpolation_type = "SMOOTHERSTEP"
        gm.inputs["From Min"].default_value = 0.2; gm.inputs["From Max"].default_value = 0.62; gm.inputs["To Min"].default_value = 1; gm.inputs["To Max"].default_value = 0; L(ds.outputs["Value"], gm.inputs["Value"])
        cg = N.new("ShaderNodeMix"); cg.data_type = "RGBA"; cg.inputs[6].default_value = (0, 0, 0, 1); cg.inputs[7].default_value = (0.6, 0.17, 0.02, 1); mr.inputs["To Min"].default_value = 0.38; mr.inputs["To Max"].default_value = 0.8; L(gm.outputs[0], cg.inputs[0])
        ek = next(q for q in b.inputs if q.name in ("Emission Color", "Emission")); L(cg.outputs[2], ek)
    m["ss_real"] = "kit"                                                    # keep the wet look, no dry scanned texture on top
    return m

def _muddy_clothes(meshes, z_line, key_f):
    """Everything below z_line (rest pose, world) turns muddy at frame key_f and stays muddy."""
    from mathutils import Vector
    for o in meshes:
        inv = o.matrix_world.inverted(); up = (inv.to_3x3() @ Vector((0, 0, 1))); ax = max(range(3), key=lambda i: abs(up[i])); sg = 1 if up[ax] > 0 else -1
        lo = [min(c[i] for c in o.bound_box) for i in range(3)]; hi = [max(c[i] for c in o.bound_box) for i in range(3)]
        t = ((inv @ Vector((o.matrix_world.translation.x, o.matrix_world.translation.y, z_line)))[ax] - lo[ax]) / max(1e-6, hi[ax] - lo[ax])
        if (sg > 0 and t <= 0) or (sg < 0 and t >= 1): continue
        for sl in o.material_slots:
            if not sl.material or not sl.material.use_nodes: continue
            m = sl.material.copy(); sl.material = m; nt = m.node_tree; N = nt.nodes; L = nt.links.new
            b = next((n for n in N if n.type == "BSDF_PRINCIPLED"), None)
            if b is None: continue
            tc = N.new("ShaderNodeTexCoord"); sp = N.new("ShaderNodeSeparateXYZ"); L(tc.outputs["Generated"], sp.inputs[0])
            nz = N.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 9; nz.inputs["Detail"].default_value = 6; L(tc.outputs["Generated"], nz.inputs["Vector"])
            jit = N.new("ShaderNodeMath"); jit.operation = "MULTIPLY_ADD"; jit.inputs[1].default_value = 0.16; jit.inputs[2].default_value = -0.08; L(nz.outputs["Fac"], jit.inputs[0])
            ad = N.new("ShaderNodeMath"); ad.operation = "ADD"; L(sp.outputs[ax], ad.inputs[0]); L(jit.outputs[0], ad.inputs[1])
            mr = N.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = t - 0.03 * sg; mr.inputs["From Max"].default_value = t + 0.03 * sg
            mr.inputs["To Min"].default_value = 1.0; mr.inputs["To Max"].default_value = 0.0; L(ad.outputs[0], mr.inputs["Value"])
            am = N.new("ShaderNodeMath"); am.operation = "MULTIPLY"; L(mr.outputs[0], am.inputs[0]); am.name = "SS_MudAmount"
            for f, v in ((key_f, 0.0), (key_f + 1, 0.96)):
                am.inputs[1].default_value = v; am.inputs[1].keyframe_insert("default_value", frame=f)
            for sock, val in (("Base Color", (0.085, 0.062, 0.045, 1)), ("Roughness", 0.5)):
                s_ = b.inputs[sock]; mx = N.new("ShaderNodeMix"); mx.data_type = "RGBA" if sock == "Base Color" else "FLOAT"
                ia, ib, io = (6, 7, 2) if sock == "Base Color" else (2, 3, 0)
                mx.inputs[ia].default_value = s_.default_value if sock == "Roughness" else tuple(s_.default_value); mx.inputs[ib].default_value = val
                if s_.is_linked: L(s_.links[0].from_socket, mx.inputs[ia])
                L(am.outputs[0], mx.inputs[0]); L(mx.outputs[io], s_)

def block_hook_mud(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix, noise
    import bmesh
    C = coll("SS_HOOK"); O = Vector(HOOK_AT); H = actor_h or 1.76; T = {}; rnd = random.Random(33)
    def tgt(name, loc, parent=None):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc
        if parent is not None: e.parent = parent; e.matrix_parent_inverse = parent.matrix_world.inverted()
        T[name] = e; return e
    # ================= the marsh: a mud pool in a grass clearing =================
    def pool(x, y):                                                       # < 1 inside the mud, > 1 on firm ground
        a = math.atan2(y + 0.95, x); wob = 1 + 0.07 * math.sin(3 * a + 0.7) + 0.05 * math.sin(5 * a)
        return math.hypot(x / 4.6, (y + 0.95) / 3.5) / wob
    def ground(x, y):
        k = max(0.0, min(1.0, (pool(x, y) - 0.96) / 0.16)); k = k * k * (3 - 2 * k)
        far = max(0.0, math.hypot(x, y) - 12) * 0.02
        return -0.07 + k * (0.17 + 0.05 * noise.noise(Vector((x * 0.6, y * 0.6, 0)))) + far * (1 + 0.6 * noise.noise(Vector((x * 0.13, y * 0.13, 4))))
    grass_m = _hook_mat("SS_M_LeafFloor", (0.17, 0.125, 0.075), 0.95, 0.3)
    try:                                                                  # scanned forest floor with fallen leaves (Poly Haven, CC0)
        d_ = _lib_dir("ph_forest_leaves_03"); mj = os.path.join(d_, "maps.json")
        maps = json.load(open(mj)) if os.path.exists(mj) else fetch_polyhaven({"kind": "texture", "uid": "forest_leaves_03"}, d_, {"tex_res": "1k"})
        json.dump(maps, open(mj, "w")); real_surface(grass_m, maps, 2.2, (0.17, 0.125, 0.075))
    except Exception as e: print("leaf floor", e)
    gr = _grid("SS_M_Ground", C, -32, 32, -32, 32, 190, 190, ground, grass_m); gr.location = O
    mud_m = _wet_mud("SS_M_WetMud"); gr.data.materials.append(mud_m)
    for f_ in gr.data.polygons:                                           # the bed of the pool (seen from below in the cut-away) and its rim are mud
        if pool(f_.center.x, f_.center.y) < 0.97: f_.material_index = 1
    ms = _grid("SS_M_MudSurface", C, -5.6, 5.6, -5.2, 3.4, 150, 120,
               lambda x, y: 0.022 * noise.noise(Vector((x * 1.3, y * 1.3, 1))) + 0.012 * noise.noise(Vector((x * 5, y * 5, 2)))
               + 0.035 * math.exp(-((math.hypot(x, y) - 0.36) / 0.1) ** 2), mud_m); ms.location = O
    # tufts + reeds + trees (linked copies)
    def tuft(name, n, h, w, spread, col):
        bm = bmesh.new()
        for j in range(n):
            a = rnd.uniform(0, 6.28); r = spread * rnd.random() ** 0.5; bx, by = r * math.cos(a), r * math.sin(a); d = rnd.uniform(0, 6.28); hh = h * rnd.uniform(0.6, 1.0); ln = hh * rnd.uniform(0.1, 0.4)
            p = []
            for k in range(4):
                t = k / 3; c = Vector((bx + math.cos(d) * ln * t * t, by + math.sin(d) * ln * t * t, hh * t)); s_ = w * (1 - t) + 0.0006
                p.append((bm.verts.new(c + Vector((-math.sin(d) * s_, math.cos(d) * s_, 0))), bm.verts.new(c - Vector((-math.sin(d) * s_, math.cos(d) * s_, 0)))))
            for k in range(3): bm.faces.new((p[k][0], p[k][1], p[k + 1][1], p[k + 1][0]))
        me = D.meshes.new(name); bm.to_mesh(me); bm.free(); me.materials.append(principled_mat(name + "_M", col, rough=0.65))
        return me
    short = [tuft("SS_M_Tuft%d" % k, 26, 0.24, 0.005, 0.2, c) for k, c in enumerate(((0.1, 0.19, 0.035), (0.15, 0.2, 0.05), (0.24, 0.21, 0.08)))]
    reed = [tuft("SS_M_Reed%d" % k, 15, 1.25, 0.008, 0.16, c) for k, c in enumerate(((0.13, 0.2, 0.05), (0.3, 0.25, 0.1)))]
    def put(me, x, y, s_):
        o = D.objects.new(me.name, me); C.objects.link(o); o.location = O + Vector((x, y, ground(x, y) - 0.02)); o.rotation_euler.z = rnd.uniform(0, 6.28); o.scale = (s_, s_, s_ * rnd.uniform(0.8, 1.2)); return o
    k = 0
    while k < 900:
        r = 3 + 11 * rnd.random() ** 0.8; a = rnd.uniform(0, 6.28); x, y = r * math.cos(a), r * math.sin(a) - 0.6
        if pool(x, y) < 1.05 or (abs(x) < 0.9 and 2.4 < y < 4.6): continue        # keep his exit clear
        put(rnd.choice(short), x, y, rnd.uniform(0.7, 1.3)); k += 1
    for k in range(150):                                                  # reeds in clumps on the edge, leaving the exit (+Y) and the camera side open
        a = rnd.choice((0.15, 0.5, 2.6, 3.05, 3.6, 5.9)) + rnd.gauss(0, 0.11); r = rnd.uniform(1.0, 1.25)
        x, y = 4.6 * r * math.cos(a), 3.5 * r * math.sin(a) - 0.95
        if abs(x) < 2.4: continue
        put(rnd.choice(reed), x, y, rnd.uniform(0.7, 1.15))
    # real scanned plants (Poly Haven, CC0): ferns + nettles in the clearing, a fallen dead tree behind the pool
    ferns = ph_plants("fern_02", C) + ph_plants("nettle_plant", C); logs = ph_plants("dead_tree_trunk", C)
    k = 0
    while ferns and k < 170:
        a = rnd.uniform(0, 6.28); r = 4 + 12 * rnd.random(); x, y = r * math.cos(a), r * math.sin(a) - 0.6
        if pool(x, y) < 1.1 or (abs(x) < 1.0 and 2.2 < y < 5): continue
        o = put(rnd.choice(ferns), x, y, rnd.uniform(0.9, 1.7)); o.name = "SS_M_Fern"; k += 1
    if logs:
        me = max(logs, key=lambda q: len(q.vertices)); o = D.objects.new("SS_M_Log", me); C.objects.link(o)
        d_ = [max(v.co[i] for v in me.vertices) - min(v.co[i] for v in me.vertices) for i in range(3)]; s_ = 4.2 / max(d_)
        o.scale = (s_, s_, s_); o.rotation_euler.z = math.radians(18); o.location = O + Vector((-2.6, 5.4, ground(-2.6, 5.4) - 0.03))
    # ================= under the surface: a cut-away chamber around his legs =================
    deep = _wet_mud("SS_M_DeepMud", (0.11, 0.08, 0.058))
    for nm, loc, dims in (("Back", (0, 1.15, -1.1), (6, 0.1, 2.0)), ("Floor", (0, -1.5, -2.05), (6, 5.6, 0.1)), ("L", (-3, -1.5, -1.1), (0.1, 5.6, 2.0)), ("R", (3, -1.5, -1.1), (0.1, 5.6, 2.0)), ("Front", (0, -4.2, -1.1), (6, 0.1, 2.0))):
        _box("SS_M_Under" + nm, C, O + Vector(loc), dims, deep)
    pack_m = _wet_mud("SS_M_PackedMud", (0.12, 0.078, 0.046), glow=True)
    bm = bmesh.new()                                                       # packed clay wall wrapped around the back of the legs, open to the camera
    for j in range(1100):
        if j < 520:
            a = rnd.uniform(-0.3, math.pi + 0.3); r = rnd.uniform(0.25, 0.5); z = rnd.uniform(-1.15, -0.06); s_ = rnd.uniform(0.045, 0.1); c = Vector((r * math.cos(a) * 1.2, r * math.sin(a) * 0.85, z))
        else: s_ = rnd.uniform(0.09, 0.2); c = Vector((rnd.uniform(-1.9, 1.9), 0, rnd.uniform(-1.95, 0.0))); c.y = 0.34 - 0.16 * abs(c.x) + rnd.uniform(0, 0.25) - 0.35 * max(0.0, -c.z - 1.1)
        res = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=s_)
        for v in res["verts"]: v.co = c + v.co * (1 + 0.6 * noise.noise(v.co * 14 + c * 9))
    pack = _bm_obj("SS_M_Pack", C, bm, [pack_m]); pack.location = O
    rm = pack.modifiers.new("Fuse", "REMESH"); rm.mode = "VOXEL"; rm.voxel_size = 0.024; rm.use_smooth_shade = True
    tx = D.textures.get("SS_M_Clay") or D.textures.new("SS_M_Clay", "CLOUDS"); tx.noise_scale = 0.09; tx.noise_depth = 4
    dp = pack.modifiers.new("Grain", "DISPLACE"); dp.texture = tx; dp.strength = 0.055; dp.mid_level = 0.5; dp.texture_coords = "GLOBAL"
    bpy.context.view_layer.update(); me_ = D.meshes.new_from_object(pack.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    pack.modifiers.clear(); pack.data = me_
    if not me_.materials: me_.materials.append(pack_m)
    for v in me_.vertices: v.co.z = min(v.co.z, -0.05)                      # never pokes out of the surface
    for f_ in me_.polygons: f_.use_smooth = True
    _set_light(C, "SS_M_UKey", O + Vector((-1.4, -2.6, -0.5)), O + Vector((0, 0, -0.6)), 62, 1.0, (1.0, 0.86, 0.7))
    _set_light(C, "SS_M_UTop", O + Vector((0.6, -2.4, -1.7)), O + Vector((0, 0, 0)), 16, 1.0, (0.75, 0.85, 1.0))
    _set_light(C, "SS_M_URim", O + Vector((1.5, -0.6, -0.3)), O + Vector((0, 0, -0.6)), 45, 0.5, (0.5, 0.75, 1.0))
    arr_m = principled_mat("SS_M_Force", (1.0, 0.1, 0.04), rough=0.4, emit=(1.0, 0.12, 0.03), emit_strength=6)
    arrow = _arrow_mesh("SS_M_Arrow", C, arr_m); arrow.scale = (0, 0, 0)
    _set_light(C, "SS_M_Fill", O + Vector((-2.5, -5, 2.6)), O + Vector((0, 0, 0.8)), 420, 3, (1.0, 0.95, 0.88))
    # ================= the man (faces -Y, his controller sits at the hips) =================
    arm = None; E = {}; man = D.objects.new("SS_M_Man", None); C.objects.link(man); man.rotation_mode = "XYZ"; hip = H * 0.53; meshes = []
    man.location = O + Vector((0, 0, hip))
    if actor_root:
        kids = [actor_root] + list(actor_root.children_recursive)
        for o in kids:
            for c in list(o.users_collection): c.objects.unlink(o)
            C.objects.link(o)
        arm = next((o for o in kids if o.type == "ARMATURE"), None); meshes = [o for o in kids if o.type == "MESH"]
        bpy.context.view_layer.update()
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        k_ = H / max(1e-6, max(p.z for p in pts) - min(p.z for p in pts)); actor_root.scale = tuple(v * k_ for v in actor_root.scale)
        bpy.context.view_layer.update(); bm_ = _bone_map(arm) if arm else {}
        if arm and all(x in bm_ for x in ("head", "upperarml", "upperarmr", "thighl", "thighr", "shinl", "shinr", "forearml", "forearmr")):
            up = (_wpos(arm, bm_["head"]) - (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2).normalized()
            left = _wpos(arm, bm_["upperarml"]) - _wpos(arm, bm_["upperarmr"]); left = (left - up * left.dot(up)).normalized()
            Rm = Matrix((left, up, left.cross(up))).transposed().inverted()
            actor_root.matrix_world = (Matrix(((1, 0, 0), (0, 0, -1), (0, 1, 0))) @ Rm).to_4x4() @ actor_root.matrix_world
            bpy.context.view_layer.update()
            pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2
            actor_root.location += Vector((O.x - pel.x, O.y - pel.y, O.z - min(p.z for p in pts))); bpy.context.view_layer.update()
            pel = (_wpos(arm, bm_["thighl"]) + _wpos(arm, bm_["thighr"])) / 2; hip = pel.z - O.z
            man.location = pel; bpy.context.view_layer.update()
            Mw = actor_root.matrix_world.copy(); actor_root.parent = man; actor_root.matrix_parent_inverse = man.matrix_world.inverted(); actor_root.matrix_world = Mw
            bpy.context.view_layer.update()
            inv = man.matrix_world.inverted()
            HOOK.update(arm=arm, bm=bm_, sh={s_: inv @ _wpos(arm, bm_["upperarm" + s_]) for s_ in "lr"},
                        reach=arm.pose.bones[bm_["upperarml"]].length * arm.matrix_world.to_scale()[0] + arm.pose.bones[bm_["forearml"]].length * arm.matrix_world.to_scale()[0],
                        ank_h=_wpos(arm, bm_["shinl"], True).z - O.z)
            def empty(nm):
                e = D.objects.new(nm, None); C.objects.link(e); e.empty_display_size = 0.05; return e
            for s_ in "lr":
                for part, bone in (("foot", "shin"), ("hand", "forearm")):
                    E[part + s_] = empty("SS_M_%s_%s" % (part, s_)); E[part + "p" + s_] = empty("SS_M_%sPole_%s" % (part, s_))
                    c = arm.pose.bones[bm_[bone + s_]].constraints.new("IK"); c.target = E[part + s_]; c.pole_target = E[part + "p" + s_]; c.chain_count = 2; c.pole_angle = math.radians(-90)
    tgt("man", man.location + Vector((0, 0, 0.32)), man); tgt("face", man.location + Vector((0, -0.05, H * 0.385)), man)
    if arm and E:
        for tn, bn, off in (("face", bm_["head"], Vector((0, -0.07, 0.06))),):
            e = T[tn]; p = arm.matrix_world @ arm.pose.bones[bn].head + off
            e.parent = arm; e.parent_type = "BONE"; e.parent_bone = bn; bpy.context.view_layer.update(); e.matrix_world = Matrix.Translation(p)
    tgt("feet", O + Vector((0, 0, -0.55))); tgt("legs", O + Vector((0, -0.35, 0.05))); tgt("wide", O + Vector((0, 1.0, 0.6)))
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="mud_escape", man=man, E=E, hip=hip, pack=pack, pack_m=pack_m, arrow=arrow)
    segs = []
    for f0, f1, fx in sf:
        x_ = next((x for x in fx if x in MUD_FX), None)
        if x_ is None and segs: segs[-1][2] = f1; continue
        if segs and segs[-1][0] == x_: segs[-1][2] = f1; continue
        segs.append([x_ or "mstep", f0, f1])
    HOOK["segs"] = segs
    if E:
        ms_ = next((s_ for s_ in segs if s_[0] == "mstep"), segs[0])
        HOOK["mud_from"] = (O.z + 0.80, ms_[1] + (ms_[2] - ms_[1]) * 0.6)
        _mud_animate(segs, frames, bm_)

def _mud_animate(segs, frames, bm_):
    from mathutils import Vector, Matrix
    O, E, man, arm, hip = HOOK["O"], HOOK["E"], HOOK["man"], HOOK["arm"], HOOK["hip"]; SH = HOOK["sh"]; AH = HOOK["ank_h"]; R = HOOK["reach"] * 0.97
    def S(n): return next(((a, b) for x, a, b in segs if x == n), None)
    rnd = random.Random(5); DEEP = 0.70; BACK = math.radians(-78)
    pel = {}                                                                # frame -> (location, rot x, rot z)
    def body(f, y, z, rx=0.0, rz=0.0):
        f = int(f); man.location = O + Vector((0, y, z)); man.rotation_euler = (rx, 0, rz)
        man.keyframe_insert("location", frame=f); man.keyframe_insert("rotation_euler", frame=f); pel[f] = (man.location.copy(), rx, rz)
    def key(n, f, v): E[n].location = v; E[n].keyframe_insert("location", frame=int(f))
    def world(f, off):                                                      # a point in the man's local space at a keyed frame
        l, rx, rz = pel[int(f)]; return l + (Matrix.Rotation(rz, 3, "Z") @ Matrix.Rotation(rx, 3, "X")) @ Vector(off)
    def hand(s_, f, off):                                                   # offset from his shoulder (world axes, +x = outwards), always inside his reach
        xs = 1 if s_ == "l" else -1; sh = world(f, SH[s_]); d = Vector((off[0] * xs, off[1], off[2]))
        if d.length > R: d *= R / d.length
        key("hand" + s_, f, sh + d); lie = pel[int(f)][1] < math.radians(-40)
        key("handp" + s_, f, sh + (Vector((0.7 * xs, 0.3, -0.6)) if lie else Vector((0.45 * xs, 0.8, -0.35))))
    HANG = (0.10, -0.03, -0.46); FLAIL = ((0.30, -0.24, 0.16), (0.22, -0.30, -0.18), (0.26, -0.05, 0.34), (0.16, -0.34, 0.04)); SPREAD = (0.40, 0.12, 0.08)
    def foot(s_, f, y, z, x=0.12):
        xs = 1 if s_ == "l" else -1; key("foot" + s_, f, O + Vector((x * xs, y, z)))
    def knee(s_, f, y, z, x=0.2): key("footp" + s_, f, O + Vector((x * (1 if s_ == "l" else -1), y, z)))
    def both(fn, *a):
        for s_ in "lr": fn(s_, *a)
    st = S("mstep") or (1, 60)
    lean = S("mlean"); free = S("mfree"); slide = S("mslide"); leg = S("mleg")
    a, b = st; n = b - a; f1, f2 = a + int(n * 0.3), a + int(n * 0.62)        # calm -> drop -> stuck
    for f, z in ((a, 0.0), (f1, 0.0), (f2, 0.44), (b, 0.48)):
        body(f, 0, hip - z); both(foot, f, 0.0, AH - z); both(knee, f, -1.0, 0.45 - z); both(hand, f, HANG if f <= f1 else FLAIL[0 if f == f2 else 1])
    z = 0.48; end_struggle = (lean or free or (frames, frames))[0]
    for x, a, b in segs:                                                     # struggle: heaves up, sinks lower every time
        if x in ("mpull", "msink"):
            goal = 0.58 if x == "mpull" else DEEP; f = a; i = 0
            while f < b - 4:
                t = (f - a) / max(1, b - a); zz = z + (goal - z) * t; up = 0.07 if i % 2 else 0.0
                body(f, 0.0, hip - zz + up, math.radians(9 if i % 2 else -4), math.radians(rnd.uniform(-9, 9)))
                both(foot, f, 0.0, AH - zz); both(knee, f, -1.0, 0.45 - zz)
                for s_ in "lr": hand(s_, f, FLAIL[(i + (s_ == "r") * 2) % 4])
                f += 9 if x == "mpull" else 12; i += 1
            z = goal; body(b, 0.0, hip - z, math.radians(3)); both(foot, b, 0.0, AH - z); both(knee, b, -1.0, 0.45 - z); both(hand, b, FLAIL[1])
    z = DEEP; up_leg = max(0.02, hip - z)
    pf = S("mpullfoot")
    if pf:                                                                   # one foot strains upwards and gets nowhere
        for f in range(pf[0], pf[1], 5): foot("l", f, 0.0, AH - z + (0.045 if (f // 5) % 2 else 0.02))
        foot("l", pf[1], 0.0, AH - z)
        ar = HOOK["arrow"]; ar.location = O + Vector((0.29, -0.26, AH - z - 0.02))
        for f, s_ in ((pf[0], 0.0), (pf[0] + 8, 1.5), (pf[0] + 16, 1.25), (pf[1] - 4, 1.7), (pf[1], 0.0)):
            ar.scale = (s_, s_, s_); ar.keyframe_insert("scale", frame=f)
    if lean:
        a, b = lean; m = a + int((b - a) * 0.85)
        body(a, 0.0, up_leg); both(hand, a, (0.2, -0.1, -0.42)); both(foot, a, 0.0, AH - z); both(knee, a, -1.0, 0.45 - z)
        body((a + m) // 2, 0.06, up_leg * 0.6 + 0.02, BACK * 0.5); both(hand, (a + m) // 2, (0.42, 0.1, 0.05))
        body(m, 0.16, -0.045, BACK); both(hand, m, SPREAD); both(foot, m, 0.0, AH - z); both(knee, m, -0.9, 0.5)
    base = (lean or (0, end_struggle))[1]; last = (free[0] - 1) if free else frames
    f = base
    while f < (slide[0] if slide else last):                                 # floating: a slow breath on the surface
        k = ((f - base) // 25) % 2; body(f, 0.16, -0.045 + 0.012 * k, BACK); both(hand, f, (0.44, 0.02 + 0.05 * k, 0.06)); f += 25
    w = S("mwiggle"); wt = S("mwater")
    if w or wt:                                                              # tiny circles with one trapped foot
        a, b = (w or wt)[0], (wt or w)[1]
        for f in range(a, b + 1, 4):
            t = (f - a) / 4 * math.radians(50); r = 0.035 + 0.05 * (f - a) / max(1, b - a)
            key("footl", f, O + Vector((0.12 + r * math.cos(t), -0.05 + r * math.sin(t), AH - z)))
    if leg:
        a, b = leg; h = (a + b) // 2
        for s_, p, q in (("l", a, h - 2), ("r", h - 4, b - 6)):
            foot(s_, p, 0.0, AH - z); knee(s_, p, -0.9, 0.5); foot(s_, (p + q) // 2, -0.42, 0.02); knee(s_, (p + q) // 2, -0.6, 1.0); foot(s_, q, -0.66, 0.09, 0.15); knee(s_, q, -0.4, 1.2)
    if slide:
        a, b = slide; N = max(2, (b - a) // 14); D_ = 2.15
        for k in range(N + 1):                                               # backstroke: pull, glide
            f = a + (b - a) * k / N; t = k / N; y = 0.16 + D_ * t; body(f, y, -0.045 + 0.20 * max(0, t - 0.6) / 0.4, BACK, math.radians(3 if k % 2 else -3))
            both(hand, f, (0.40, 0.22, 0.06) if k % 2 == 0 else (0.30, -0.32, 0.03))
            for s_ in "lr":
                foot(s_, f, y - 0.82 + 0.05 * (1 if (k + (s_ == "r")) % 2 else 0), 0.09, 0.15); knee(s_, f, y - 0.5, 1.2)
    if free:                                                                 # hard cut: standing on firm ground, out of breath
        a, b = free; gy = 3.35; gz = 0.10
        if a - 1 not in pel: body(a - 1, 0.16 + (2.15 if slide else 0), 0.12, BACK)
        f = a; k = 0
        while f <= b + 14:
            body(f, gy, hip + gz - 0.02 + 0.008 * (k % 2), math.radians(4)); both(hand, f, (0.13, -0.05, -0.45)); both(foot, f, gy, AH + gz); both(knee, f, gy - 1.0, 0.5); f += 14; k += 1
    # packed mud: squeezes (red) while he pulls, lets go when he wiggles
    pk = HOOK["pack"]; es = next(s for s in next(n for n in HOOK["pack_m"].node_tree.nodes if n.type == "BSDF_PRINCIPLED").inputs if s.name == "Emission Strength")
    gk = [(1, 0.0, 1.0)]; g = S("mgrip")
    if g: gk += [(g[0], 0.0, 1.22), (g[0] + (g[1] - g[0]) // 2, 0.35, 1.0), (g[1], 0.25, 1.0)]
    if pf: gk += [(pf[0], 0.35, 1.0), (pf[0] + 14, 0.75, 0.93), (pf[1], 0.75, 0.93)]
    if w or wt:
        a, b = (w or wt)[0], (wt or w)[1]; gk += [(a, 0.5, 1.0), ((w or wt)[1], 0.2, 1.06), (b, 0.0, 1.3)]
    for f, v, s_ in gk:
        es.default_value = v; es.keyframe_insert("default_value", frame=int(f)); pk.scale = (s_, s_, 1.0); pk.keyframe_insert("scale", frame=int(f))
    if wt:                                                                   # water runs back in along his legs
        wm = principled_mat("SS_M_Water", (0.25, 0.65, 0.95), rough=0.05, emit=(0.1, 0.5, 0.95), emit_strength=1.6)
        for xs in (1, -1):
            particle_fx("SS_FX_MWater%d" % (xs > 0), tuple(O + Vector((0.14 * xs, -0.13, -0.1))), 0.09, wt[0] - 12, wt[1], 420, 0.05, 0.12, 0.05, 45, wm, 0.013, 0.6, brownian=0.35, drag=0.4)
    try:                                                                     # splats when he drops in and struggles
        sm = D.materials["SS_M_WetMud"]
        particle_fx("SS_FX_MSplash", tuple(O + Vector((0, 0, 0.0))), 0.3, st[0] + int((st[1] - st[0]) * 0.32), st[0] + int((st[1] - st[0]) * 0.55), 90, 0.9, 0.7, 1.0, 22, sm, 0.022, 0.7, up=1.6)
        pl = S("mpull")
        if pl: particle_fx("SS_FX_MSplash2", tuple(O + Vector((0, 0, 0.0))), 0.3, pl[0], pl[1] - 10, 150, 0.8, 0.7, 1.0, 20, sm, 0.02, 0.7, up=1.4)
    except Exception as e: print("mud splash", e)
    # ================= face: one clear emotion per beat =================
    kb = next((c for c in arm.children_recursive if c.type == "MESH" and c.data.shape_keys and "eyeWideLeft" in c.data.shape_keys.key_blocks), None)
    if kb:
        kbs = kb.data.shape_keys.key_blocks
        FEAR = dict(eyeWide=0.9, browInnerUp=0.9, jawOpen=0.42, mouthStretch=0.5); PAIN = dict(eyeSquint=0.85, browDown=0.95, mouthStretch=0.75, jawOpen=0.2, noseSneer=0.6)
        THINK = dict(browDown=0.35, mouthPress=0.6, eyeSquint=0.25); CALM = dict(mouthPress=0.15); EFFORT = dict(browDown=0.6, eyeSquint=0.5, mouthPress=0.7); HAPPY = dict(mouthSmile=1.0, cheekSquint=0.7, browInnerUp=0.4, jawOpen=0.16)
        names = sorted({k for d in (FEAR, PAIN, THINK, CALM, EFFORT, HAPPY) for k in d})
        def face(f, d):
            for base_ in names:
                for n_ in (base_, base_ + "Left", base_ + "Right"):
                    if n_ in kbs: kbs[n_].value = d.get(base_, 0.0); kbs[n_].keyframe_insert("value", frame=int(f))
        def beat(name, d, d2=None):
            g_ = S(name)
            if g_: face(g_[0] + 1, d); face(g_[0] + (g_[1] - g_[0]) * 0.55, d2 or d); face(g_[1], d2 or d)
        face(st[0], {}); face(st[0] + (st[1] - st[0]) * 0.33, {}); face(st[0] + (st[1] - st[0]) * 0.42, FEAR); face(st[1], FEAR)
        beat("mpull", PAIN, FEAR); beat("msink", FEAR, PAIN); beat("mface", FEAR, THINK); beat("mlean", THINK, CALM); beat("mfloat", CALM); beat("mleg", EFFORT, CALM); beat("mslide", EFFORT); beat("mfree", HAPPY)

def mud_camera(i, fx, f0, f1, alt=False):
    T = HOOK["T"]; x_ = next((x for x in fx if x in MUD_FX), "mstep")
    tab = {"mstep": ("man", 24, (1.0, -3.3, 0.2), (0.6, -2.1, -0.1)), "mpull": ("face", 26, (0.75, -1.35, -0.32), (0.5, -1.05, -0.25)),
           "msink": ("man", 20, (1.2, -1.45, -0.36), (0.95, -1.15, -0.34)), "mgrip": ("feet", 24, (0.6, -1.9, 0.2), (0.3, -1.3, 0.06)),
           "mpullfoot": ("feet", 25, (-0.6, -1.6, 0.12), (-0.4, -1.25, 0.02)), "mface": ("face", 42, (0.28, -1.35, 0.03), (0.16, -0.95, 0.0)),
           "mlean": ("man", 22, (2.0, -1.0, 0.45), (1.7, -0.6, 0.4)), "mfloat": ("man", 24, (0.3, -0.75, 2.9), (0.08, -0.45, 2.2)),
           "mwiggle": ("feet", 32, (0.75, -1.4, 0.05), (0.5, -1.1, -0.02)), "mwater": ("feet", 26, (-0.8, -1.6, 0.22), (-0.5, -1.25, 0.1)),
           "mleg": ("legs", 22, (1.0, -1.65, 0.5), (0.75, -1.4, 0.38)), "mslide": ("man", 20, (1.5, -1.6, 0.9), (1.25, -1.9, 1.15)),
           "mfree": ("face", 30, (0.25, -1.0, 0.02), (0.6, -2.1, -0.1))}
    tn, lens, a, b = tab[x_]
    if alt: a, b = tuple((-v if k == 0 else v * 0.8) for k, v in enumerate(b)), tuple((-v if k == 0 else v * 0.9) for k, v in enumerate(a))
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, T[tn], 0.4)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8 if x_ in ("mpull", "mface") else 8.0; cam.data.clip_start = 0.02
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    if x_ in ("mpull", "msink", "mpullfoot"):
        for idx in range(3): _noise_on(cam, "location", idx, 0.035, 2.5, f0, f1, idx * 7.0 + i)
    if x_ in MUD_UNDER: cam["ss_under"] = True                               # the ground guard must leave this camera under the surface
    cam["ss_mud"] = x_
    return cam

def _mud_zack_post(s, plan, sf, cams, grp):
    """After every other material pass: his trousers and shoes carry the mud. A shaded forest needs a brighter exposure."""
    if HOOK.get("type") != "mud_escape" or not HOOK.get("arm"): return
    s.view_settings.exposure = 1.15; s.frame_set(1)
    z, f = HOOK["mud_from"]
    for o in [c for c in HOOK["arm"].children_recursive if c.type == "MESH"]:
        if any("SS_MudAmount" in sl.material.node_tree.nodes for sl in o.material_slots if sl.material and sl.material.use_nodes): continue
        try: _muddy_clothes([o], z, f)
        except Exception as e: print("muddy clothes", o.name, e)

# ---------------- TOUCH HOOK: actor standing at an old wooden fence, slides his hand, gets stabbed, pulls back ----------------
def block_hook_touch(hook, actor_root, actor_h, sf, frames):
    from mathutils import Vector, Matrix
    C = coll("SS_HOOK")
    O = Vector(HOOK_AT); H = actor_h or 1.78
    def fr(name):
        for f0, f1, fx in sf:
            if name in fx: return f0, f1
        return None
    t_ = fr("touch") or (1, 60); f_ouch = (fr("ouch") or (t_[1] + 1, t_[1] + 40))[0]
    # ground + old fence
    grass = _hook_mat("SS_H_Grass", (0.1, 0.2, 0.05), 0.9, 0.3)
    _box("SS_H_Ground", C, O + Vector((0, 0, -0.05)), (30, 30, 0.1), grass)
    wood = D.materials.get("SS_OldWood")
    if wood is None:
        wood = principled_mat("SS_OldWood", (0.36, 0.29, 0.21), rough=0.85)
        nt = wood.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"); lk = nt.links.new
        tc = nt.nodes.new("ShaderNodeTexCoord"); mp = nt.nodes.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (0.25, 3.0, 3.0)
        lk(tc.outputs["Object"], mp.inputs["Vector"])
        wv = nt.nodes.new("ShaderNodeTexWave"); wv.inputs["Scale"].default_value = 1.6; wv.inputs["Distortion"].default_value = 4.0
        wv.inputs["Detail"].default_value = 3.0; lk(mp.outputs[0], wv.inputs["Vector"])
        rp = nt.nodes.new("ShaderNodeValToRGB"); lk(wv.outputs["Fac"], rp.inputs[0])
        rp.color_ramp.elements[0].color = (0.25, 0.19, 0.13, 1); rp.color_ramp.elements[1].color = (0.42, 0.34, 0.25, 1)
        lk(rp.outputs[0], b.inputs["Base Color"])
        bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.6; lk(wv.outputs["Fac"], bp.inputs["Height"]); lk(bp.outputs[0], b.inputs["Normal"])
    rail_y, rail_top = O.y - 0.36, O.z + 1.02
    _box("SS_H_RailTop", C, O + Vector((0, rail_y - O.y, 0.96)), (3.0, 0.09, 0.12), wood, bevel=0.01)
    _box("SS_H_RailLow", C, O + Vector((0, rail_y - O.y, 0.48)), (3.0, 0.08, 0.1), wood, bevel=0.01)
    for px in (-1.35, -0.55, 1.35):                     # posts kept away from where the hand slides (x ~ 0.1..0.45)
        _box("SS_H_Post%d" % int(px * 10), C, O + Vector((px, rail_y - O.y - 0.01, 0.55)), (0.11, 0.11, 1.1), wood, bevel=0.01)
    kl = D.lights.new("SS_H_Key", "AREA"); kl.energy = 140; kl.color = (1.0, 0.9, 0.8); kl.size = 1.2
    ko = D.objects.new("SS_H_Key", kl); C.objects.link(ko); ko.location = O + Vector((1.0, -1.6, 2.0))
    tk = ko.constraints.new("TRACK_TO"); tk.track_axis = "TRACK_NEGATIVE_Z"; tk.up_axis = "UP_Y"
    ka = D.objects.new("SS_H_Key_aim", None); C.objects.link(ka); ka.location = O + Vector((0.1, -0.2, 1.3)); tk.target = ka
    T = {}
    def tgt(name, loc):
        e = D.objects.new("SS_FOCUS_HOOK_" + name, None); coll("SS_CAMERAS").objects.link(e); e.location = loc; T[name] = e; return e
    HOOK.update(ready=True, T=T, O=O, H=H, flash=[], type="touch_pain")
    if not actor_root:
        tgt("hand", O + Vector((0.2, rail_y - O.y, 1.05))); tgt("face", O + Vector((0, 0, 1.6))); tgt("grab", O + Vector((0.2, rail_y - O.y, 1.04)))
        return
    kids = [actor_root] + list(actor_root.children_recursive)
    for o in kids:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
    arm = next((o for o in kids if o.type == "ARMATURE"), None)
    meshes = [o for o in kids if o.type == "MESH"]
    bpy.context.view_layer.update()
    def bbox():
        pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
        return Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)])
    mn, mx = bbox(); k = H / max(mx.z - mn.z, 1e-6)
    actor_root.scale = tuple(v * k for v in actor_root.scale); bpy.context.view_layer.update()
    bm = _bone_map(arm) if arm else {}
    if arm and "upperarml" in bm and "upperarmr" in bm and "head" in bm:
        left = _wpos(arm, bm["upperarml"]) - _wpos(arm, bm["upperarmr"]); up = Vector((0, 0, 1))
        front = left.cross(up)
        if front.y > 0: actor_root.rotation_euler.z += math.pi; bpy.context.view_layer.update()
    mn, mx = bbox()
    actor_root.location += Vector((O.x - (mn.x + mx.x) / 2, O.y - (mn.y + mx.y) / 2, O.z - mn.z)); bpy.context.view_layer.update()
    if not (arm and all(x in bm for x in ("upperarml", "forearml", "upperarmr", "forearmr", "head"))):
        tgt("hand", O + Vector((0.2, rail_y - O.y, 1.05))); tgt("face", O + Vector((0, 0, 1.6))); tgt("grab", O + Vector((0.2, rail_y - O.y, 1.04)))
        _hook_face(meshes, f_ouch, frames, sleep=False); return
    sl = "l" if _wpos(arm, bm["upperarml"]).x > _wpos(arm, bm["upperarmr"]).x else "r"
    other = "r" if sl == "l" else "l"
    def empty(name, loc):
        e = D.objects.new(name, None); C.objects.link(e); e.location = loc; e.empty_display_size = 0.04; return e
    def ik(bone, target, pole):
        pb = arm.pose.bones[bone]; c = pb.constraints.new("IK"); c.target = target; c.pole_target = pole; c.chain_count = 2
        c.pole_angle = math.radians(-90); return c
    sh = _wpos(arm, bm["upperarm" + sl]); sh2 = _wpos(arm, bm["upperarm" + other])
    out = Vector((1 if sh.x > O.x else -1, 0, 0))
    hand = empty("SS_IK_Hand_" + sl, Vector((sh.x - 0.06, rail_y + 0.07, rail_top + 0.07)))
    ik(bm["forearm" + sl], hand, empty("SS_IK_ElbowPole_" + sl, sh + out * 0.45 + Vector((0, 0.25, -0.45))))
    f_a, f_b = t_[0], max(t_[0] + 10, f_ouch - 2)
    hand.keyframe_insert("location", frame=1); hand.keyframe_insert("location", frame=f_a)
    hand.location.x += 0.26; hand.keyframe_insert("location", frame=f_b)                          # slides along the rail
    hand.location.x += 0.012; hand.keyframe_insert("location", frame=f_ouch)
    hand.location = Vector((sh.x - 0.1, O.y - 0.2, sh.z - 0.18)); hand.keyframe_insert("location", frame=f_ouch + 6)   # yanks it back
    hand.location += Vector((-0.02, 0.01, 0.015)); hand.keyframe_insert("location", frame=frames)
    out2 = Vector((1 if sh2.x > O.x else -1, 0, 0))
    h2 = empty("SS_IK_Hand_" + other, Vector((sh2.x + out2.x * 0.05, O.y + 0.02, O.z + 0.88)))
    ik(bm["forearm" + other], h2, empty("SS_IK_ElbowPole_" + other, sh2 + out2 * 0.4 + Vector((0, 0.3, -0.3))))
    tip_b = next((b for b in ("middle_03_" + sl, "index_03_" + sl) if b in arm.pose.bones), bm.get("hand" + sl))
    if "hand" + sl in bm and tip_b:                       # tilt the hand so the fingers rest ON the rail, not through it
        pb = arm.pose.bones[bm["hand" + sl]]; pb.rotation_mode = "XYZ"; base_r = pb.rotation_euler.copy()
        sc_ = bpy.context.scene; sc_.frame_set(f_a + 2); best = None
        for ax_ in (0, 2):
            for k in range(-6, 7):
                r = base_r.copy(); r[ax_] += k * 0.15; pb.rotation_euler = r; bpy.context.view_layer.update()
                tz = (arm.matrix_world @ arm.pose.bones[tip_b].tail).z
                err = abs(tz - (rail_top + 0.025)) + (0.5 if tz < rail_top + 0.01 else 0)
                if best is None or err < best[0]: best = (err, r.copy())
        pb.rotation_euler = best[1]; pb.keyframe_insert("rotation_euler", frame=1); pb.keyframe_insert("rotation_euler", frame=f_ouch)
        pb.rotation_euler = base_r; pb.keyframe_insert("rotation_euler", frame=f_ouch + 6)
    bpy.context.scene.frame_set(1); bpy.context.view_layer.update()
    gs = D.objects.new("SS_H_GrabSpot", None); C.objects.link(gs)
    if tip_b:
        pb = arm.pose.bones[tip_b]
        gs.parent = arm; gs.parent_type = "BONE"; gs.parent_bone = tip_b
        bpy.context.view_layer.update(); gs.matrix_world = Matrix.Translation(arm.matrix_world @ (pb.head * 0.4 + pb.tail * 0.6))
    head = _wpos(arm, bm["head"])
    tgt("hand", hand.location.copy()); T["hand"].constraints.new("COPY_LOCATION").target = hand
    tgt("face", head + Vector((0, -0.02, 0.06)))
    g_ = tgt("grab", gs.matrix_world.translation.copy()); g_.constraints.new("COPY_LOCATION").target = gs
    sp_ = D.objects.new("SS_H_FingerSplinter", splinter_mesh()); C.objects.link(sp_)   # the sliver now sticking out of his fingertip
    sp_.parent = gs; sp_.matrix_parent_inverse.identity(); sp_.location = (0, 0, 0); sp_.scale = (0.022, 0.022, 0.022)
    sp_.rotation_euler = (0.6, 0.3, 0)
    key_visibility(sp_, [(f_ouch, frames + 2)], True)
    T["face"].location.z -= 0.14                          # frame face + the hand he pulled back
    _hook_mocap(arm, bm, sf, lying=False)
    _hook_face(meshes, f_ouch, frames, sleep=False)

# ---------------- SKIN KIT: cut-away skin block (epidermis/dermis/fat, hairs, vessels) + splinter story FX ----------------
SKIN = {}

def splinter_mesh(name="SS_Splinter_mesh"):
    """Wood sliver along Z, length 1, sharp tip at -Z, ragged broken end at +Z."""
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    rnd = random.Random(7); bm = bmesh.new(); rings = []; n = 8
    for i in range(15):
        z = -0.5 + i / 14; t = min(1.0, (z + 0.5) / 0.3); w = t * t * (3 - 2 * t)
        ring = []
        for j in range(n):
            a = 2 * math.pi * j / n
            r = 0.022 * w * (1 + 0.12 * rnd.uniform(-1, 1)); zz = z + (0.03 * rnd.uniform(-1, 1) if i == 14 else 0)
            ring.append(bm.verts.new((r * math.cos(a) * 1.0, r * math.sin(a) * 0.5, zz)))
        rings.append(ring)
    for i in range(14):
        for j in range(n):
            k = (j + 1) % n; bm.faces.new((rings[i][j], rings[i][k], rings[i + 1][k], rings[i + 1][j]))
    bm.faces.new(list(reversed(rings[-1])))
    me = D.meshes.new(name); bm.normal_update(); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    m = D.materials.get("SS_SplinterWood")
    if m is None:
        m = principled_mat("SS_SplinterWood", (0.6, 0.42, 0.22), rough=0.7)
        nt = m.node_tree; b = next(x for x in nt.nodes if x.type == "BSDF_PRINCIPLED"); lk = nt.links.new
        tc = nt.nodes.new("ShaderNodeTexCoord"); mp = nt.nodes.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (40, 40, 1.5)
        lk(tc.outputs["Object"], mp.inputs["Vector"]); wv = nt.nodes.new("ShaderNodeTexWave"); wv.wave_type = "BANDS"
        wv.inputs["Distortion"].default_value = 3.0; lk(mp.outputs[0], wv.inputs["Vector"])
        rp = nt.nodes.new("ShaderNodeValToRGB"); lk(wv.outputs["Fac"], rp.inputs[0])
        rp.color_ramp.elements[0].color = (0.18, 0.11, 0.05, 1); rp.color_ramp.elements[1].color = (0.45, 0.31, 0.16, 1)
        lk(rp.outputs[0], b.inputs["Base Color"])
    me.materials.append(m)
    return me

def _skin_mats(S):
    """SS_SkinTop (surface with skin creases) + SS_SkinCut (layered cross-section driven by the 'depth' attribute)."""
    def base(name):
        m = D.materials.get(name)
        if m: D.materials.remove(m)
        m = D.materials.new(name)
        try: m.use_nodes = True
        except Exception: pass
        nt = m.node_tree; nt.nodes.clear(); o = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(b.outputs[0], o.inputs["Surface"]); return m, nt, b, nt.links.new
    sx = SKIN["sx"]
    def redness(nt, lk):                                  # 0..1 around the splinter, times the animated 'Redness' value
        tc = nt.nodes.new("ShaderNodeTexCoord"); dv = nt.nodes.new("ShaderNodeVectorMath"); dv.operation = "DISTANCE"
        dv.inputs[1].default_value = (sx, 0.0, 0.0); lk(tc.outputs["Object"], dv.inputs[0])
        mr = nt.nodes.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = 0.2 * S; mr.inputs["From Max"].default_value = 2.2 * S
        mr.inputs["To Min"].default_value = 1.0; mr.inputs["To Max"].default_value = 0.0; lk(dv.outputs["Value"], mr.inputs["Value"])
        vv = nt.nodes.new("ShaderNodeValue"); vv.name = "Redness"; vv.outputs[0].default_value = 0.0
        mu = nt.nodes.new("ShaderNodeMath"); mu.operation = "MULTIPLY"; lk(mr.outputs[0], mu.inputs[0]); lk(vv.outputs[0], mu.inputs[1])
        return mu.outputs[0], tc
    # surface
    m, nt, b, lk = base("SS_SkinTop")
    rf, tc = redness(nt, lk)
    mp = nt.nodes.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (1.0, 1.7, 1.0); mp.inputs["Rotation"].default_value = (0, 0, 0.6)
    lk(tc.outputs["Object"], mp.inputs["Vector"])
    vo = nt.nodes.new("ShaderNodeTexVoronoi"); vo.feature = "DISTANCE_TO_EDGE"; vo.inputs["Scale"].default_value = 5.0 / S; lk(mp.outputs[0], vo.inputs["Vector"])
    cr = nt.nodes.new("ShaderNodeMath"); cr.operation = "LESS_THAN"; cr.inputs[1].default_value = 0.035; lk(vo.outputs["Distance"], cr.inputs[0])
    c1 = nt.nodes.new("ShaderNodeMix"); c1.data_type = "RGBA"; lk(cr.outputs[0], c1.inputs["Factor"])
    c1.inputs[6].default_value = (0.95, 0.46, 0.3, 1); c1.inputs[7].default_value = (0.7, 0.26, 0.16, 1)
    c2 = nt.nodes.new("ShaderNodeMix"); c2.data_type = "RGBA"; lk(rf, c2.inputs["Factor"]); lk(c1.outputs[2], c2.inputs[6])
    c2.inputs[7].default_value = (0.92, 0.16, 0.12, 1); lk(c2.outputs[2], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.68; _sock(b, ["Specular IOR Level", "Specular"], 0.25)
    _sock(b, ["Subsurface Weight", "Subsurface"], 0.25); _sock(b, ["Subsurface Radius"], (1.0, 0.35, 0.2))
    bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.35; bp.invert = True; lk(cr.outputs[0], bp.inputs["Height"]); lk(bp.outputs[0], b.inputs["Normal"])
    top = m
    # cross-section
    m, nt, b, lk = base("SS_SkinCut")
    rf, tc = redness(nt, lk)
    at = nt.nodes.new("ShaderNodeAttribute"); at.attribute_name = "depth"
    sc = nt.nodes.new("ShaderNodeMath"); sc.operation = "MULTIPLY"; sc.inputs[1].default_value = 0.5 / S; lk(at.outputs["Fac"], sc.inputs[0])
    rp = nt.nodes.new("ShaderNodeValToRGB"); lk(sc.outputs[0], rp.inputs[0]); E = rp.color_ramp.elements
    stops = [(0.0, (0.98, 0.66, 0.5)), (0.022, (0.95, 0.52, 0.4)), (0.07, (0.9, 0.38, 0.3)), (0.088, (0.5, 0.05, 0.05)),
             (0.105, (0.88, 0.17, 0.12)), (0.55, (0.75, 0.1, 0.08)), (0.575, (1.0, 0.68, 0.12)), (1.0, (0.98, 0.58, 0.08))]
    E[0].position, E[0].color = stops[0][0], (*stops[0][1], 1); E[1].position, E[1].color = stops[-1][0], (*stops[-1][1], 1)
    for pos, col in stops[1:-1]:
        e = E.new(pos); e.color = (*col, 1)
    vo = nt.nodes.new("ShaderNodeTexVoronoi"); vo.feature = "DISTANCE_TO_EDGE"; vo.inputs["Scale"].default_value = 4.5 / S; lk(tc.outputs["Object"], vo.inputs["Vector"])
    ed = nt.nodes.new("ShaderNodeMath"); ed.operation = "LESS_THAN"; ed.inputs[1].default_value = 0.05; lk(vo.outputs["Distance"], ed.inputs[0])
    fm = nt.nodes.new("ShaderNodeMath"); fm.operation = "GREATER_THAN"; fm.inputs[1].default_value = 0.575; lk(sc.outputs[0], fm.inputs[0])
    fe = nt.nodes.new("ShaderNodeMath"); fe.operation = "MULTIPLY"; lk(ed.outputs[0], fe.inputs[0]); lk(fm.outputs[0], fe.inputs[1])
    f1 = nt.nodes.new("ShaderNodeMix"); f1.data_type = "RGBA"; lk(fe.outputs[0], f1.inputs["Factor"]); lk(rp.outputs[0], f1.inputs[6])
    f1.inputs[7].default_value = (0.7, 0.3, 0.02, 1)
    wv = nt.nodes.new("ShaderNodeTexWave"); wv.inputs["Scale"].default_value = 2.5 / S; wv.inputs["Distortion"].default_value = 10; lk(tc.outputs["Object"], wv.inputs["Vector"])
    dm = nt.nodes.new("ShaderNodeMath"); dm.operation = "LESS_THAN"; dm.inputs[1].default_value = 0.56; lk(sc.outputs[0], dm.inputs[0])
    dm2 = nt.nodes.new("ShaderNodeMath"); dm2.operation = "MULTIPLY"; lk(dm.outputs[0], dm2.inputs[0]); lk(wv.outputs["Fac"], dm2.inputs[1])
    dm3 = nt.nodes.new("ShaderNodeMath"); dm3.operation = "MULTIPLY"; dm3.inputs[1].default_value = 0.25; lk(dm2.outputs[0], dm3.inputs[0])
    f2 = nt.nodes.new("ShaderNodeMix"); f2.data_type = "RGBA"; f2.blend_type = "MULTIPLY"; lk(dm3.outputs[0], f2.inputs["Factor"]); lk(f1.outputs[2], f2.inputs[6])
    f2.inputs[7].default_value = (0.6, 0.3, 0.3, 1)
    f3 = nt.nodes.new("ShaderNodeMix"); f3.data_type = "RGBA"; lk(rf, f3.inputs["Factor"]); lk(f2.outputs[2], f3.inputs[6]); f3.inputs[7].default_value = (0.9, 0.05, 0.05, 1)
    lk(f3.outputs[2], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.38; _sock(b, ["Subsurface Weight", "Subsurface"], 0.15); _sock(b, ["Coat Weight", "Clearcoat"], 0.35)
    v1 = nt.nodes.new("ShaderNodeTexVoronoi"); v1.feature = "SMOOTH_F1"; v1.inputs["Scale"].default_value = 4.5 / S; lk(tc.outputs["Object"], v1.inputs["Vector"])
    gh = nt.nodes.new("ShaderNodeMath"); gh.operation = "SUBTRACT"; gh.inputs[0].default_value = 1.0; lk(v1.outputs["Distance"], gh.inputs[1])
    gm = nt.nodes.new("ShaderNodeMath"); gm.operation = "MULTIPLY"; lk(gh.outputs[0], gm.inputs[0]); lk(fm.outputs[0], gm.inputs[1])
    bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.9; bp.inputs["Distance"].default_value = 0.2
    lk(gm.outputs[0], bp.inputs["Height"]); lk(bp.outputs[0], b.inputs["Normal"])
    return top, m

def block_skin(root, hero, frames):
    """Splinter centre at the origin; skin block with its cut face on the y=0 plane (the splinter sits half in front of it)."""
    import bmesh
    from mathutils import Vector
    S = 1.0; C = coll("SS_SKIN_ENV")
    for o in list(C.objects): D.objects.remove(o, do_unlink=True)
    tilt = math.radians(20); zt = 0.4 * S
    ax = Vector((math.sin(tilt), 0, math.cos(tilt)))
    sx = ax.x * (zt / ax.z)
    SKIN.clear(); SKIN.update(ready=True, S=S, zt=zt, ax=ax, sx=sx, root=root, frames=frames, hairs=[], pus=[], cells=[], bugs=[], shift=0.0)
    if root:
        root.location = (0, 0, 0); root.rotation_euler = (0, tilt, 0)
        for o in root.children: o.location = (0, 0, 0); o.rotation_euler = (0, 0, 0)
    hero.animation_data_clear(); hero.location = (0.05, 0, 0.05)
    top_m, cut_m = _skin_mats(S)
    X0, X1, Y1, DEP = -4.5 * S, 4.5 * S, 9.0 * S, 2.0 * S
    rows = [0, 0.03, 0.08, 0.14, 0.17, 0.2, 0.3, 0.45, 0.65, 0.85, 1.05, 1.12, 1.18, 1.35, 1.6, 2.0, 2.8, 4.0, 6.0]
    nx, ny = 120, 60
    xs = [X0 + (X1 - X0) * i / nx for i in range(nx + 1)]; ys = [Y1 * (j / ny) ** 1.6 for j in range(ny + 1)]
    bm = bmesh.new(); dl = bm.verts.layers.float.new("depth")
    G = [[None] * (nx + 1) for _ in range(ny + 1)]
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            v = bm.verts.new((x, y, zt)); v[dl] = 0.0; G[j][i] = v
    for j in range(ny):
        for i in range(nx):
            f = bm.faces.new((G[j][i], G[j][i + 1], G[j + 1][i + 1], G[j + 1][i])); f.material_index = 0; f.smooth = True
    F = [G[0]]                                            # front face rows (row 0 shared with the top)
    for d in rows[1:]:
        r = []
        for x in xs:
            v = bm.verts.new((x, 0.0, zt - d * S)); v[dl] = d * S; r.append(v)
        F.append(r)
    for k in range(len(F) - 1):
        for i in range(nx):
            f = bm.faces.new((F[k + 1][i], F[k + 1][i + 1], F[k][i + 1], F[k][i])); f.material_index = 1; f.smooth = True
    for side, ii in ((1, nx), (-1, 0)):                   # the two side walls (seen in wide shots)
        prev = [G[j][ii] for j in range(ny + 1)]
        for d in rows[1:]:
            cur = []
            for j, y in enumerate(ys):
                v = bm.verts.new((xs[ii], y, zt - d * S)); v[dl] = d * S; cur.append(v)
            for j in range(ny):
                q = (prev[j], prev[j + 1], cur[j + 1], cur[j]) if side > 0 else (cur[j], cur[j + 1], prev[j + 1], prev[j])
                f = bm.faces.new(q); f.material_index = 1
            prev = cur
    bm.normal_update()
    me = D.meshes.new("SS_SKIN"); bm.to_mesh(me); bm.free()
    me.materials.append(top_m); me.materials.append(cut_m)
    sk = D.objects.new("SS_SKIN", me); C.objects.link(sk)
    for p in me.polygons:                                # make every face look outward (toward camera side)
        pass
    sk.shape_key_add(name="Basis", from_mix=False); sw = sk.shape_key_add(name="Swell", from_mix=False)
    A, sg = 0.75 * S, 1.05 * S
    dep = me.attributes["depth"].data
    for kb_p, v, dd in zip(sw.data, me.vertices, dep):
        g = A * math.exp(-((v.co.x - sx) ** 2 + v.co.y ** 2) / sg ** 2) * math.exp(-dd.value / (0.8 * S))
        kb_p.co = (v.co.x, v.co.y, v.co.z + g)
    SKIN.update(skin=sk, A=A, sg=sg)
    # hairs
    hm = D.materials.get("SS_Hair") or principled_mat("SS_Hair", (0.025, 0.018, 0.014), rough=0.35)
    def hair_mesh(name, up, down):
        hb = bmesh.new()
        bmesh.ops.create_cone(hb, cap_ends=True, segments=8, radius1=0.014 * S, radius2=0.002 * S, depth=up)
        bmesh.ops.translate(hb, verts=hb.verts, vec=(0, 0, up / 2))
        if down:
            r2 = bmesh.ops.create_cone(hb, cap_ends=True, segments=8, radius1=0.022 * S, radius2=0.014 * S, depth=down)
            bmesh.ops.translate(hb, verts=r2["verts"], vec=(0, 0, -down / 2))
            r3 = bmesh.ops.create_uvsphere(hb, u_segments=10, v_segments=8, radius=0.045 * S)
            bmesh.ops.translate(hb, verts=r3["verts"], vec=(0, 0, -down))
        hme = D.meshes.new(name); hb.to_mesh(hme); hb.free(); hme.materials.append(hm)
        for p in hme.polygons: p.use_smooth = True
        return hme
    hmt = hair_mesh("SS_HairTop", 0.42 * S, 0); hmf = hair_mesh("SS_HairFront", 0.42 * S, 0.5 * S)
    rnd = random.Random(11)
    def add_hair(me_, x, y, nm):
        o = D.objects.new(nm, me_); C.objects.link(o); o.location = (x, y, zt - 0.01 * S)
        o.rotation_euler = (rnd.uniform(-0.35, 0.05), rnd.uniform(-0.3, 0.3), rnd.uniform(0, 6.3))
        g = A * math.exp(-((x - sx) ** 2 + y ** 2) / sg ** 2)
        SKIN["hairs"].append((o, g))
    for k in range(110):
        x = rnd.uniform(X0 + 0.3, X1 - 0.3); y = rnd.uniform(0.25, 7.0) ** 1.0
        if abs(x - sx) < 0.3 and y < 0.6: continue
        add_hair(hmt, x, y, "SS_HairT_%03d" % k)
    for k, x in enumerate((-2.6, -1.3, -0.55, 1.0, 1.9, 3.1)):
        add_hair(hmf, x, 0.0, "SS_HairF_%02d" % k)
    # vessels on the cut face
    vr = principled_mat("SS_Artery", (0.6, 0.03, 0.04), rough=0.3); vb = principled_mat("SS_Vein", (0.12, 0.17, 0.6), rough=0.3)
    for nm, d, m_, amp, ph in (("SS_Artery", 1.06, vr, 0.05, 0.0), ("SS_Vein", 1.11, vb, 0.06, 1.7)):
        cu = D.curves.new(nm, "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.032 * S; cu.bevel_resolution = 3
        sp = cu.splines.new("NURBS"); pts = [(X0 + (X1 - X0) * t / 24, -0.012 * S, zt - d * S + amp * math.sin(t * 1.3 + ph)) for t in range(25)]
        sp.points.add(len(pts) - 1)
        for p_, c_ in zip(sp.points, pts): p_.co = (*c_, 1)
        sp.use_endpoint_u = True; sp.order_u = 4; cu.materials.append(m_)
        o = D.objects.new(nm, cu); C.objects.link(o)
    for k, x in enumerate((-2.2, -0.9, 0.6, 2.4)):        # capillary loops rising into the dermis
        cu = D.curves.new("SS_Cap%d" % k, "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.012 * S
        sp = cu.splines.new("BEZIER"); sp.bezier_points.add(2)
        for bp_, c_ in zip(sp.bezier_points, ((x - 0.15, -0.01, zt - 1.06 * S), (x, -0.01, zt - 0.3 * S), (x + 0.15, -0.01, zt - 1.1 * S))):
            bp_.co = c_; bp_.handle_left_type = bp_.handle_right_type = "AUTO"
        cu.materials.append(vr if k % 2 == 0 else vb); o = D.objects.new(cu.name, cu); C.objects.link(o)
    # camera targets
    def tgt(name, loc):
        e = D.objects.get("SS_FOCUS_SKIN_" + name) or D.objects.new("SS_FOCUS_SKIN_" + name, None)
        if e.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(e)
        e.location = loc; return e
    if not D.objects.get("SS_RIM"):                      # rim from high behind (the default one would sit right on the skin)
        ld = D.lights.new("SS_RIM", "AREA"); ld.energy = 900.0; ld.color = (0.75, 0.85, 1.0); ld.size = 3.0
        ro = D.objects.new("SS_RIM", ld); coll("SS_LIGHTS").objects.link(ro); ro.location = (-3.0, 7.0, 6.0)
        tr = ro.constraints.new("TRACK_TO"); tr.target = hero; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
    SKIN["T"] = {"center": tgt("center", Vector((0.05, 0, -0.02))), "surface": tgt("surface", Vector((sx, 0.35, zt + 0.08))),
                 "tip": tgt("tip", Vector((-0.1, 0, -0.3)))}
    return S

def _skin_axis_pos(s):                                    # splinter root location after sliding s along its own axis
    return SKIN["ax"] * s

def skin_move_splinter(f_a, f_b, s_to, interp="BEZIER"):
    r = SKIN.get("root")
    if not r: return
    r.location = _skin_axis_pos(SKIN["shift"]); r.keyframe_insert("location", frame=f_a)
    SKIN["shift"] = s_to; r.location = _skin_axis_pos(s_to); r.keyframe_insert("location", frame=f_b)

def _swell_key(f, v):
    sk = SKIN["skin"]; kb = sk.data.shape_keys.key_blocks["Swell"]; kb.value = v; kb.keyframe_insert("value", frame=f)
    for m in (D.materials.get("SS_SkinTop"), D.materials.get("SS_SkinCut")):
        n = m.node_tree.nodes.get("Redness") if m else None
        if n: n.outputs[0].default_value = v; n.outputs[0].keyframe_insert("default_value", frame=f)
    for o, g in SKIN["hairs"]:
        if g > 0.01: o.location.z = SKIN["zt"] - 0.01 + g * v; o.keyframe_insert("location", index=2, frame=f)
    SKIN["swell"] = v

def _blob(name, r, mat, seed, lumpy=0.0):
    me = _icosphere_mesh("SS_ico3", 3).copy(); me.name = name
    if lumpy:
        rnd = random.Random(seed); ph = [rnd.uniform(0, 6) for _ in range(3)]
        for v in me.vertices:
            n = v.co.normalized(); v.co = n * (1 + lumpy * math.sin(3 * n.x + ph[0]) * math.sin(3 * n.y + ph[1]) * math.cos(2 * n.z + ph[2]))
    for p in me.polygons: p.use_smooth = True
    me.materials.clear(); me.materials.append(mat)
    o = D.objects.new(name, me); o.scale = (r, r, r); coll("SS_SKIN_ENV").objects.link(o); return o

def _around_splinter(rnd, spread, lo=-0.5, hi=0.4):
    from mathutils import Vector
    s = rnd.uniform(lo, hi); ax = SKIN["ax"]; c = ax * (s + SKIN["shift"])
    side = Vector((ax.z, 0, -ax.x)) * rnd.uniform(-spread, spread)
    p = c + side; p.y = -rnd.uniform(0.03, 0.09) * SKIN["S"]
    p.z = min(p.z, SKIN["zt"] - 0.06)
    return p

def sfx_splinter_in(f0, f1):
    r = SKIN.get("root")
    if not r: return
    r.location = _skin_axis_pos(1.4); r.keyframe_insert("location", frame=max(1, f0))
    r.location = _skin_axis_pos(1.4); r.keyframe_insert("location", frame=f0 + 4)
    r.location = _skin_axis_pos(0.0); r.keyframe_insert("location", frame=f0 + 9); SKIN["shift"] = 0.0

def sfx_tweezers(f0, f1):
    """Tweezers come down, pinch the sticking-out end, it snaps off - the rest sinks below the surface."""
    from mathutils import Vector
    S = SKIN["S"]; C = coll("SS_SKIN_ENV"); met = principled_mat("SS_Steel", (0.8, 0.82, 0.85), rough=0.18)
    _sock(next(n for n in met.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    tip = SKIN["ax"] * (0.5 + SKIN["shift"])
    piv = D.objects.new("SS_Tweezers", None); C.objects.link(piv)
    L = 2.4 * S
    for k, sg in enumerate((1, -1)):
        import bmesh
        bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=(0.06 * S, 0.03 * S, L), verts=bm.verts); bmesh.ops.translate(bm, vec=(0, 0, -L / 2), verts=bm.verts)
        for v in bm.verts:
            t = -v.co.z / L; v.co.x *= (1.0 - 0.6 * t)
        me = D.meshes.new("SS_TwzArm%d" % k); bm.to_mesh(me); bm.free(); me.materials.append(met)
        a = D.objects.new("SS_TwzArm%d" % k, me); C.objects.link(a); a.parent = piv
        bv = a.modifiers.new("Bevel", "BEVEL"); bv.width = 0.008 * S; bv.segments = 2
        a.rotation_euler.y = sg * 0.05; a.keyframe_insert("rotation_euler", index=1, frame=f0 + int((f1 - f0) * 0.35))
        a.rotation_euler.y = sg * 0.012; a.keyframe_insert("rotation_euler", index=1, frame=f0 + int((f1 - f0) * 0.42))
    top = tip + Vector((0, -0.03, L - 0.02))
    piv.location = top + Vector((0, 0, 2.0)); piv.keyframe_insert("location", frame=f0)
    piv.location = top; piv.keyframe_insert("location", frame=f0 + int((f1 - f0) * 0.32))
    piv.keyframe_insert("location", frame=f0 + int((f1 - f0) * 0.45))
    piv.location = top + Vector((0.05, 0, 0.9)); piv.keyframe_insert("location", frame=f0 + int((f1 - f0) * 0.62))
    piv.location = top + Vector((0.2, 0, 3.0)); piv.keyframe_insert("location", frame=f1)
    chip = D.objects.new("SS_SplinterChip", D.meshes.get("SS_Splinter_mesh")); C.objects.link(chip)   # the bit that snaps off
    chip.scale = (1, 1, 0.12); chip.parent = piv; chip.location = (0, 0.03, -L + 0.05); chip.rotation_euler = (0, SKIN["ax"].x, 0)
    key_visibility(chip, [(f0 + int((f1 - f0) * 0.45), f1 + 2)], True)
    t_snap = f0 + int((f1 - f0) * 0.45)
    skin_move_splinter(t_snap, t_snap + 4, SKIN["shift"] - 0.14)

def sfx_germs(f0, f1):
    m = principled_mat("SS_Germ", (0.3, 0.85, 0.15), rough=0.4, emit=(0.3, 0.9, 0.15), emit_strength=0.6)
    rnd = random.Random(f0)
    for k in range(46):
        p = _around_splinter(rnd, 0.16)
        o = _blob("SS_FX_Germ_%02d" % k, 0.022, m, k); o.scale = (0.028, 0.012, 0.012)
        o.location = p; o.rotation_euler = (0, rnd.uniform(0, 6.3), 0)
        t = int(f0 + (f1 - f0) * 0.85 * k / 46)
        o.scale = (0.0, 0.0, 0.0); o.keyframe_insert("scale", frame=max(1, t))
        o.scale = (0.028, 0.012, 0.012); o.keyframe_insert("scale", frame=t + 6)
        o.keyframe_insert("rotation_euler", frame=t); o.rotation_euler.y += rnd.uniform(-1.5, 1.5); o.keyframe_insert("rotation_euler", frame=SKIN["frames"])
        SKIN["bugs"].append(o)

def sfx_immune(f0, f1):
    from mathutils import Vector
    m = _mat_cell("SS_WBC", (0.95, 0.9, 0.85), rough=0.35, sss=0.4)
    rnd = random.Random(f0 + 3); zt = SKIN["zt"]
    for k in range(22):
        tgt = _around_splinter(rnd, 0.38)
        start = Vector((tgt.x + rnd.uniform(-1.6, 1.6), tgt.y, zt - rnd.uniform(1.0, 1.15)))
        o = _blob("SS_FX_WBC_%02d" % k, rnd.uniform(0.035, 0.045), m, k, lumpy=0.12)
        o.scale.y *= 0.6
        arrive = int(f0 + (f1 - f0) * (0.3 + 0.65 * k / 22))
        key_visibility(o, [(f0, SKIN["frames"] + 2)], True)
        o.location = start; o.keyframe_insert("location", frame=f0)
        o.location = tgt; o.keyframe_insert("location", frame=arrive)
        SKIN["cells"].append(o)
    for k, g in enumerate(SKIN["bugs"]):                   # the germs get eaten
        t = int(f0 + (f1 - f0) * (0.45 + 0.5 * k / max(1, len(SKIN["bugs"]))))
        g.keyframe_insert("scale", frame=t); g.scale = (0, 0, 0); g.keyframe_insert("scale", frame=t + 5)

def sfx_swell(f0, f1):
    _swell_key(f0, SKIN.get("swell", 0.0)); _swell_key(f1, 1.0)

def sfx_pus(f0, f1):
    m = principled_mat("SS_Pus", (0.95, 0.9, 0.2), rough=0.3, emit=(0.95, 0.95, 0.25), emit_strength=4.0)
    rnd = random.Random(f0 + 7)
    for k in range(170):
        p = _around_splinter(rnd, rnd.uniform(0.08, 0.32), -0.55, 0.2)
        o = _blob("SS_FX_Pus_%03d" % k, rnd.uniform(0.016, 0.034), m, k)
        o.location = p; r0 = o.scale[0]
        t = int(f0 + (f1 - f0) * 0.9 * k / 170)
        o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=max(1, t)); o.scale = (r0,) * 3; o.keyframe_insert("scale", frame=t + 5)
        SKIN["pus"].append(o)

def _arrow(name, mat):
    import bmesh
    bm = bmesh.new(); pts = [(-0.02, 0), (0.02, 0), (0.02, 0.22), (0.055, 0.22), (0, 0.32), (-0.055, 0.22), (-0.02, 0.22)]
    vs = [bm.verts.new((x, 0, z)) for x, z in pts]; bm.faces.new(vs)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free(); me.materials.append(mat)
    o = D.objects.new(name, me); coll("SS_SKIN_ENV").objects.link(o); return o

def sfx_push(f0, f1):
    """New tissue + pressure push the splinter (and the pus) up toward the surface; glowing arrows show the push."""
    from mathutils import Vector
    am = principled_mat("SS_Arrow", (0.85, 0.93, 1.0), rough=0.3, emit=(0.75, 0.88, 1.0), emit_strength=4.0)
    skin_move_splinter(f0, f1, SKIN["shift"] + 0.62)
    for o in SKIN["pus"]:
        o.keyframe_insert("location", frame=f0); o.location.z += 0.3; o.location.x += 0.1; o.keyframe_insert("location", frame=f1)
    for o in SKIN["cells"]:
        o.keyframe_insert("location", frame=f0); o.location.z += 0.18; o.keyframe_insert("location", frame=f1)
    ax = SKIN["ax"]
    for k, (side, s) in enumerate(((-1, -0.35), (1, -0.35), (-1, 0.0), (1, 0.0))):
        o = _arrow("SS_FX_Arrow%d" % k, am); S = SKIN["S"]
        base = ax * s + Vector((ax.z, 0, -ax.x)) * (0.42 * side); base.y = -0.1
        o.rotation_euler = (0, -side * 0.5 + ax.x * 0.0, 0)
        key_visibility(o, [(f0, f1 + 1)], True)
        for j in range(0, max(2, (f1 - f0) // 15) + 1):
            t = min(f1, f0 + j * 15)
            o.location = base + Vector((0, 0, 0.0)); o.keyframe_insert("location", frame=t)
            o.location = base + Vector((-side * 0.12, 0, 0.16)); o.keyframe_insert("location", frame=min(f1, t + 12))

def sfx_popout(f0, f1):
    from mathutils import Vector
    r = SKIN.get("root")
    if not r: return
    skin_move_splinter(f0, f0 + int((f1 - f0) * 0.55), SKIN["shift"] + 0.75)
    t = f0 + int((f1 - f0) * 0.55)
    r.keyframe_insert("rotation_euler", frame=t)
    r.location = _skin_axis_pos(SKIN["shift"]) + Vector((1.2, -0.3, 0.5)); r.rotation_euler.y += 1.4
    r.keyframe_insert("location", frame=f1); r.keyframe_insert("rotation_euler", frame=f1)
    for o in SKIN["pus"]:
        if o.location.z > SKIN["zt"] - 0.35:
            o.keyframe_insert("scale", frame=t); s0 = o.scale.copy(); o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=t + 8)
    _swell_key(f0, SKIN.get("swell", 1.0)); _swell_key(f1, 0.6)

def sfx_heal(f0, f1):
    _swell_key(f0, SKIN.get("swell", 0.6)); _swell_key(f1, 0.0)
    for k, o in enumerate(SKIN["pus"] + SKIN["cells"]):
        t = int(f0 + (f1 - f0) * 0.7 * (k % 40) / 40)
        o.keyframe_insert("scale", frame=t); o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=t + 10)

SKIN_FX = {"splinter_in": sfx_splinter_in, "tweezers": sfx_tweezers, "germs": sfx_germs, "immune": sfx_immune,
           "swell": sfx_swell, "pus": sfx_pus, "push": sfx_push, "popout": sfx_popout, "heal": sfx_heal}

def skin_camera(i, fx, f0, f1, alt=False):
    """Two looks, like the reference style: 'surface' (bump + cut edge, from above-front) and 'cutaway' (straight at the layers)."""
    T = SKIN["T"]
    surface = any(x in fx for x in ("tweezers", "swell", "popout", "heal", "splinter_in"))
    if surface and alt: t, lens, a, b = T["surface"], 50, (-0.9, -2.0, 1.1), (-0.65, -1.6, 0.85)
    elif surface: t, lens, a, b = T["surface"], 40, (1.0, -2.3, 1.55), (0.7, -1.8, 1.2)
    elif alt and any(x in fx for x in ("germs", "immune", "pus", "push")): t, lens, a, b = T["tip"], 55, (0.7, -2.0, -0.05), (0.45, -1.6, 0.0)
    elif any(x in fx for x in ("germs", "immune", "pus")): t, lens, a, b = T["center"], 45, (0.35, -2.9, 0.3), (0.15, -2.3, 0.22)
    elif "push" in fx: t, lens, a, b = T["center"], 40, (-0.3, -3.2, 0.5), (-0.1, -2.7, 0.65)
    elif i % 2: t, lens, a, b = T["tip"], 60, (0.6, -2.2, 0.0), (0.4, -1.8, 0.05)
    else: t, lens, a, b = T["center"], 35, (-0.8, -4.2, 0.9), (-0.4, -3.6, 0.6)
    cam = make_camera("SS_CAM_%02d" % (i + 1), "side_track", f0, f1, t, 1.0)
    cam.data.lens = lens; cam.data.dof.aperture_fstop = 2.8
    for f, v in ((f0, a), (f1, b)):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    return cam

# ---------------- TRANSFUSION KIT: IV drip in the hook + donor cells, antibodies, clumping, bursting ----------------
def _hook_iv(arm, bm, O, top, bedW, bedL):
    """IV pole + blood bag + tube running into the forearm on the camera side. Returns (arm point, bag point)."""
    from mathutils import Vector
    C = coll("SS_HOOK"); sl = HOOK.get("sl", "l")
    bpy.context.scene.frame_set(1); bpy.context.view_layer.update(); M = arm.matrix_world
    fb = arm.pose.bones[bm["forearm" + sl]]
    hb = arm.pose.bones[bm["hand" + sl]] if ("hand" + sl) in bm else fb
    fwd = (fb.tail - fb.head).normalized(); fwdw = (M.to_3x3() @ fwd).normalized()
    ivp = M @ (hb.head + fwd * 0.05)                                 # back of the hand, past the cuff: bare skin
    dg = bpy.context.evaluated_depsgraph_get(); nrm = Vector((0, 0, 1))
    body = next((o for o in arm.children if o.type == "MESH" and o.name.split(".")[0] in ("Human", "human")), None) or \
        next((o for o in arm.children if o.type == "MESH" and "suit" not in o.name.lower() and "cloth" not in o.name.lower()), None)
    if body:                                                         # cast against SKIN only (clothes would put the IV on the sleeve)
        mi = body.matrix_world.inverted()
        hit, loc_, nrm_, _i = body.ray_cast(mi @ (ivp + Vector((0, 0, 0.3))), (mi.to_3x3() @ Vector((0, 0, -1))).normalized(), depsgraph=dg)
        if hit:
            ivp = body.matrix_world @ loc_; nrm = (body.matrix_world.to_3x3().inverted().transposed() @ nrm_).normalized()
            if nrm.z < 0.2: nrm = Vector((0, 0, 1))
    else:
        hit, loc_, nrm_, *_ = bpy.context.scene.ray_cast(dg, ivp + Vector((0, 0, 0.4)), Vector((0, 0, -1)))
        if hit: ivp = loc_
    ivp = ivp + nrm * 0.004
    HOOK["ivn"] = nrm; HOOK["ivbone"] = hb.name
    side = 1 if ivp.x > O.x else -1
    px, py = O.x + side * (bedW / 2 + 0.28), O.y + bedL / 2 - 0.55
    steel = principled_mat("SS_H_Steel", (0.75, 0.77, 0.8), rough=0.25)
    _sock(next(n for n in steel.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
    _box("SS_H_IVPole", C, Vector((px, py, O.z + 0.95)), (0.025, 0.025, 1.9), steel, bevel=0.008)
    _box("SS_H_IVHook", C, Vector((px - side * 0.07, py, O.z + 1.88)), (0.16, 0.015, 0.015), steel)
    _box("SS_H_IVBase", C, Vector((px, py, O.z + 0.02)), (0.45, 0.45, 0.03), steel, bevel=0.01)
    bagm = principled_mat("SS_H_BloodBag", (0.32, 0.0, 0.015), rough=0.15)
    bb = next(n for n in bagm.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    _sock(bb, ["Coat Weight", "Clearcoat"], 1.0); _sock(bb, ["Subsurface Weight", "Subsurface"], 0.3)
    bag_c = Vector((px - side * 0.12, py, O.z + 1.66))
    _box("SS_H_Bag", C, bag_c, (0.16, 0.032, 0.25), bagm, bevel=0.014)
    clear_pl = principled_mat("SS_H_BagPlastic", (0.9, 0.92, 0.95), rough=0.2, alpha=0.6)
    _box("SS_H_BagTab", C, bag_c + Vector((0, 0, 0.14)), (0.06, 0.006, 0.04), clear_pl, bevel=0.004)
    _cyl_obj("SS_H_BagPort", C, 0.006, 0.04, 12).location = bag_c + Vector((0, 0, -0.145))
    D.objects["SS_H_BagPort"].data.materials.append(clear_pl)
    lab = principled_mat("SS_H_BagLabel", (0.92, 0.92, 0.88), rough=0.6)
    _box("SS_H_BagLabel", C, bag_c + Vector((0, -0.0175, 0.02)), (0.11, 0.003, 0.1), lab)
    def label_text(nm, body, size, dz, col):                     # the story detail: this bag is TYPE A
        cu_ = D.curves.new(nm, "FONT"); cu_.body = body; cu_.size = size; cu_.align_x = "CENTER"; cu_.align_y = "CENTER"
        cu_.extrude = 0.0008; cu_.materials.append(principled_mat(nm + "_m", col, rough=0.5))
        t_ = D.objects.new(nm, cu_); C.objects.link(t_); t_.rotation_euler = (math.radians(90), 0, 0)
        t_.location = bag_c + Vector((0, -0.0195, 0.02 + dz)); return t_
    label_text("SS_H_LabelA", "A+", 0.055, -0.008, (0.75, 0.02, 0.02))
    label_text("SS_H_LabelTop", "BLOOD  TYPE", 0.011, 0.031, (0.08, 0.08, 0.1))
    HOOK["label"] = bag_c + Vector((0, -0.02, 0.015))
    glass = principled_mat("SS_H_Chamber", (0.9, 0.95, 1.0), rough=0.05, alpha=0.35)   # drip chamber + falling drops
    ch = _cyl_obj("SS_H_DripChamber", C, 0.012, 0.07, 20); ch.location = bag_c + Vector((0, 0, -0.2)); ch.data.materials.append(glass)
    for k_ in range(2):
        dm = D.meshes.get("SS_H_drop") or _icosphere_mesh("SS_H_drop", 2)
        dr = D.objects.new("SS_H_Drop%d" % k_, dm); C.objects.link(dr); dr.scale = (0.0035, 0.0035, 0.0045)
        if not dm.materials: dm.materials.append(bagm)
        top_ = bag_c + Vector((0, 0, -0.17)); bot_ = bag_c + Vector((0, 0, -0.225))
        for f_, p_ in ((1 + k_ * 12, top_), (9 + k_ * 12, top_), (14 + k_ * 12, bot_), (24 + k_ * 12, bot_)):
            dr.location = p_; dr.keyframe_insert("location", frame=f_)
        for fc in fcurves(dr): fc.modifiers.new("CYCLES")
    tube_m = principled_mat("SS_H_Tube", (0.45, 0.01, 0.02), rough=0.1)
    _sock(next(n for n in tube_m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Coat Weight", "Clearcoat"], 1.0)
    a = bag_c + Vector((0, 0, -0.235)); b = ivp
    mid1 = a.lerp(b, 0.35) + Vector((side * 0.05, -0.05, -0.25)); mid2 = a.lerp(b, 0.75) + Vector((side * 0.06, -0.08, -0.12))
    HOOK["tube_mid"] = mid2.copy(); HOOK["tube_mid1"] = mid1.copy()     # points the tube really passes through
    cu = D.curves.new("SS_H_IVTube", "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.0045; cu.bevel_resolution = 3
    sp = cu.splines.new("BEZIER"); sp.bezier_points.add(3)
    for p, c in zip(sp.bezier_points, (a, mid1, mid2, b)): p.co = c; p.handle_left_type = p.handle_right_type = "AUTO"
    cu.materials.append(tube_m); to = D.objects.new("SS_H_IVTube", cu); C.objects.link(to)
    tape = principled_mat("SS_H_Tape", (0.95, 0.96, 0.98), rough=0.35, alpha=0.45)   # clear IV dressing, not a white brick
    tp = _box("SS_H_IVTape", C, Vector((0, 0, 0)), (0.05, 0.035, 0.006), tape, bevel=0.003)
    if tp is not None:                                               # tape hugs the skin and rides along with the hand bone
        from mathutils import Matrix
        zx = nrm; xx = (fwdw - zx * fwdw.dot(zx)); xx = xx.normalized() if xx.length > 1e-4 else Vector((1, 0, 0))
        yx = zx.cross(xx)
        mw = Matrix((xx, yx, zx)).transposed().to_4x4() @ Matrix.Diagonal((0.045, 0.034, 0.0015, 1.0))
        mw.translation = ivp - nrm * 0.001
        tp.parent = arm; tp.parent_type = "BONE"; tp.parent_bone = hb.name
        bpy.context.view_layer.update(); tp.matrix_world = mw; bpy.context.view_layer.update()
        hk = to.modifiers.new("SS_IVEnd", "HOOK"); hk.object = tp
        hk.vertex_indices_set([9, 10, 11]); hk.matrix_inverse = tp.matrix_world.inverted()
        tdir = (ivp - mid2).normalized()                         # cannula hub + pink cap where the tube meets the skin
        for nm, rad, ln, off, col in (("SS_H_IVHub", 0.0055, 0.026, 0.009, (0.92, 0.93, 0.95)), ("SS_H_IVCap", 0.0068, 0.012, -0.006, (0.95, 0.45, 0.6))):
            hb_ = _cyl_obj(nm, C, rad, ln, 16); hb_.data.materials.append(principled_mat(nm + "_m", col, rough=0.3))
            q_ = Vector((0, 0, 1)).rotation_difference(tdir); m_ = q_.to_matrix().to_4x4(); m_.translation = ivp + tdir * off + nrm * 0.004
            hb_.parent = arm; hb_.parent_type = "BONE"; hb_.parent_bone = hb.name
            bpy.context.view_layer.update(); hb_.matrix_world = m_
    HOOK["iv"] = ivp; HOOK["bag"] = bag_c
    return ivp, bag_c

def donor_mesh(name="SS_Donor_mesh"):
    """Red cell with foreign 'tags' (antigens): small glowing knobs all over its surface."""
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    base = rbc_mesh(); bm = bmesh.new(); bm.from_mesh(base)
    for f in bm.faces: f.material_index = 0
    bm.verts.ensure_lookup_table(); bm.normal_update()
    rnd = random.Random(21); vs = list(bm.verts)
    picks = [(v.co.copy(), v.normal.copy()) for v in (vs[rnd.randrange(len(vs))] for _ in range(18))]
    for co, n in picks:                                       # (copy first: adding geometry invalidates old vert refs)
        r = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.034)
        for nv in r["verts"]: nv.co += co + n * 0.024
        for f in {f for nv in r["verts"] for f in nv.link_faces}: f.material_index = 1; f.smooth = True
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    me.materials.append(_mat_cell("SS_DonorRBC", (0.62, 0.03, 0.06)))
    me.materials.append(principled_mat("SS_Antigen", (0.75, 1.0, 0.25), rough=0.3, emit=(0.7, 1.0, 0.2), emit_strength=1.4))
    return me

def antibody_mesh(name="SS_Antibody_mesh"):
    """Y-shaped antibody (stem + two arms), glowing pale blue."""
    import bmesh
    from mathutils import Matrix
    me = D.meshes.get(name)
    if me: return me
    bm = bmesh.new()
    for ang, L, off in ((0.0, 0.5, (0, 0, -0.25)), (0.6, 0.38, (0.1, 0, 0.14)), (-0.6, 0.38, (-0.1, 0, 0.14))):
        r = bmesh.ops.create_cone(bm, cap_ends=True, segments=10, radius1=0.045, radius2=0.045, depth=L)
        bmesh.ops.rotate(bm, verts=r["verts"], cent=(0, 0, 0), matrix=Matrix.Rotation(ang, 3, "Y"))
        bmesh.ops.translate(bm, verts=r["verts"], vec=off)
    for tip in ((0.21, 0, 0.3), (-0.21, 0, 0.3)):
        r = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.06)
        bmesh.ops.translate(bm, verts=r["verts"], vec=tip)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    me.materials.append(principled_mat("SS_Antibody", (0.55, 0.8, 1.0), rough=0.25, emit=(0.45, 0.75, 1.0), emit_strength=3.0))
    return me

def bfx_transfuse(f0, f1):
    """Foreign donor cells (with glowing tags) pour in with the flow and spread out around the focus point."""
    from mathutils import Vector
    cs = VES["cs"]; R = VES["R"]; dc = VES["dc"]; C = coll("SS_VESSEL_ENV"); me = donor_mesh()
    rnd = random.Random(f0 + 41); VES["donors"] = []
    for i in range(30):
        o = D.objects.new("SS_FX_Donor_%02d" % i, me); C.objects.link(o); o.scale = (cs * rnd.uniform(0.9, 1.05),) * 3
        d = Vector((rnd.uniform(-1, 1), rnd.uniform(-1, 1), rnd.uniform(-1, 1)))
        end = dc + Vector((d.x * 3.2, d.y * 2.2, d.z * 2.2)) * cs
        r0 = R * 0.6 * math.sqrt(rnd.random()); a0 = rnd.uniform(0, 6.3)
        start = Vector((dc.x - rnd.uniform(14, 22) * cs, r0 * math.cos(a0), r0 * math.sin(a0)))
        arrive = int(f0 + (f1 - f0) * (0.35 + 0.6 * i / 30))
        key_visibility(o, [(max(1, f0 - 2), VES["frames"] + 2)], True)
        o.rotation_euler = (rnd.uniform(0, 6), rnd.uniform(0, 6), rnd.uniform(0, 6))
        o.location = start; o.keyframe_insert("location", frame=max(1, f0 - 2)); o.keyframe_insert("rotation_euler", frame=max(1, f0 - 2))
        o.location = end; o.keyframe_insert("location", frame=arrive)
        o.rotation_euler.x += 2.5; o.keyframe_insert("rotation_euler", frame=arrive)
        drift = Vector((rnd.uniform(0.2, 0.5), rnd.uniform(-0.2, 0.2), rnd.uniform(-0.2, 0.2))) * cs
        VES["donors"].append({"o": o, "pos": end.copy(), "t": arrive, "drift": drift, "abs": []})

def bfx_antibodies(f0, f1):
    """Y-shaped antibodies swarm in and lock onto the donor cells' tags."""
    from mathutils import Vector
    cs = VES["cs"]; dc = VES["dc"]; C = coll("SS_VESSEL_ENV"); me = antibody_mesh()
    rnd = random.Random(f0 + 77); k = 0
    for di, d in enumerate(VES.get("donors", [])):
        for j in range(4):
            o = D.objects.new("SS_FX_Ab_%03d" % k, me); C.objects.link(o); k += 1
            o.scale = (cs * 0.45,) * 3
            n = Vector((rnd.uniform(-1, 1), rnd.uniform(-1, 1), rnd.uniform(-0.6, 0.6))).normalized()
            off = Vector((n.x * 0.5, n.y * 0.5, n.z * 0.22)) * cs + n * 0.12 * cs
            start = d["pos"] + n * rnd.uniform(3.5, 6.0) * cs + Vector((-rnd.uniform(1, 4) * cs, 0, 0))
            arrive = int(f0 + (f1 - f0) * (0.15 + 0.8 * rnd.random()))
            key_visibility(o, [(max(1, f0 - 2), VES["frames"] + 2)], True)
            o.rotation_mode = "QUATERNION"
            o.rotation_quaternion = (-n).to_track_quat("Z", "Y") if False else n.to_track_quat("-Z", "Y")
            o.location = start; o.keyframe_insert("location", frame=max(1, f0 - 2)); o.keyframe_insert("rotation_quaternion", frame=arrive)
            o.location = d["pos"] + off; o.keyframe_insert("location", frame=arrive)
            d["abs"].append((o, off))

def bfx_clump(f0, f1):
    """Antibody-coated cells get glued together into one tight clump (agglutination)."""
    from mathutils import Vector
    cs = VES["cs"]; dc = VES["dc"]; rnd = random.Random(f0 + 5)
    ds = VES.get("donors", [])
    t1 = int(f0 + (f1 - f0) * 0.75)
    for i, d in enumerate(ds):
        o = d["o"]; g = (i + 0.5) / max(1, len(ds))
        u = Vector((rnd.uniform(-1, 1), rnd.uniform(-1, 1), rnd.uniform(-1, 1)))
        if u.length > 1: u.normalize()
        new = dc + Vector((u.x * 1.5, u.y * 1.1, u.z * 1.1)) * cs
        o.location = d["pos"]; o.keyframe_insert("location", frame=f0)
        o.location = new; o.keyframe_insert("location", frame=t1)
        o.keyframe_insert("rotation_euler", frame=f0); o.rotation_euler.z += rnd.uniform(-1, 1); o.keyframe_insert("rotation_euler", frame=t1)
        for ab, off in d["abs"]:
            ab.location = d["pos"] + off; ab.keyframe_insert("location", frame=f0)
            ab.location = new + off * 0.85; ab.keyframe_insert("location", frame=t1)
        d["pos"] = new
    VES["clumped"] = True

def bfx_burst(f0, f1):
    """Cells swell, pop and spill their red contents into the blood (hemolysis); the blood around turns darker."""
    cs = VES["cs"]; rnd = random.Random(f0 + 9)
    ds = VES.get("donors", [])
    spill = principled_mat("SS_Hemoglobin", (0.25, 0.0, 0.01), rough=0.4, emit=(0.6, 0.02, 0.02), emit_strength=0.6)
    for i, d in enumerate(ds):
        o = d["o"]; t = int(f0 + (f1 - f0) * (0.1 + 0.75 * i / max(1, len(ds))))
        s0 = o.scale.copy()
        o.keyframe_insert("scale", frame=t)
        o.scale = s0 * 1.18; o.keyframe_insert("scale", frame=t + 3)
        o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=t + 6)
        for ab, off in d["abs"]:
            ab.keyframe_insert("location", frame=t + 3)
            ab.location = d["pos"] + off * 3.0; ab.keyframe_insert("location", frame=t + 30)
            ab.keyframe_insert("scale", frame=t + 12); ab.scale = (0, 0, 0); ab.keyframe_insert("scale", frame=t + 30)   # spent antibodies fade out (no floating clutter)
        if i % 3 == 0:
            try: particle_fx("SS_FX_Spill_%02d" % i, tuple(d["pos"]), 0.3 * cs, t + 3, t + 10, 40, 0.8 * cs, 0.5 * cs, 0.0, 70, spill,
                             0.09 * cs, 0.6, drag=0.6)
            except Exception as e: print("spill", e)
    hz = D.materials.get("SS_Haze")                        # the whole vessel gets murkier
    pv = next((n for n in hz.node_tree.nodes if n.type == "PRINCIPLED_VOLUME"), None) if hz else None
    if pv:
        c_ = pv.inputs["Color"]; d_ = pv.inputs["Density"]
        c_.keyframe_insert("default_value", frame=f0); d_.keyframe_insert("default_value", frame=f0)
        c_.default_value = (0.75, 0.06, 0.05, 1); d_.default_value = d_.default_value * 1.8
        c_.keyframe_insert("default_value", frame=f1); d_.keyframe_insert("default_value", frame=f1)

# ---------------- MOCAP KIT: free CMU motion capture (CMU Graphics Lab + B. Hahne BVH port, free for any use) ----------------
CMU_BVH_URL = "https://raw.githubusercontent.com/una-dinosauria/cmu-mocap/master/data/{subj:03d}/{trial}.bvh"
MOCAP_LIB = {                       # action word -> CMU trial
    "hurt_stomach": "91_26", "hurt_leg": "91_24", "limp": "77_19", "scared": "142_16", "crying": "79_72",
    "fall": "90_16", "lie_down": "111_12", "get_up": "140_08", "walk": "02_01", "run": "02_03",
    "shake_hands": "141_23", "comfort": "22_04", "wave": "143_19", "look_around": "86_01", "stretch": "42_01"}

FX_LIST += ["mocap_" + k for k in MOCAP_LIB if "mocap_" + k not in FX_LIST]   # script tag {fx:mocap_scared} etc.

def _hook_mocap(arm, bm, sf, lying):
    """{fx:mocap_<action>} on a hook shot -> real human motion from the free CMU library on the actor for that shot.
    Lying actors take it on the spine + head only (their arms are driven by the bed/grab IK)."""
    n = 0
    for f0, f1, fx in sf:
        for x in fx:
            if x.startswith("mocap_") and x[6:] in MOCAP_LIB:
                try: n += mocap_apply(arm, bm, MOCAP_LIB[x[6:]], f0, f1, parts=("spine", "head") if lying else ("spine", "head", "arms", "legs"),
                                      weight=0.6 if lying else 1.0)
                except Exception as e: print("mocap failed", x, e); traceback.print_exc()
    return n

def mocap_dir():
    d = os.path.join(bpy.utils.user_resource("DATAFILES"), "shorts_studio_mocap")
    os.makedirs(d, exist_ok=True); return d

def mocap_fetch(trial):
    """Download one CMU BVH (cached). Returns the local path or None."""
    p = os.path.join(mocap_dir(), trial + ".bvh")
    if os.path.exists(p) and os.path.getsize(p) > 1000: return p
    url = CMU_BVH_URL.format(subj=int(trial.split("_")[0]), trial=trial)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ShortsStudio"})
        with urllib.request.urlopen(req, timeout=40) as r: data = r.read()
        if len(data) < 1000 or not data.lstrip().startswith(b"HIERARCHY"): return None
        open(p, "wb").write(data); return p
    except Exception as e:
        print("mocap fetch failed", trial, e); return None

def bvh_parse(path):
    """Tiny BVH reader -> (joints, frame_time, frames). joints: list of dict(name, parent, offset, channels)."""
    tok = open(path, encoding="utf-8", errors="ignore").read().split()
    i = 0; joints = []; stack = []
    while i < len(tok):
        t = tok[i]
        if t in ("ROOT", "JOINT"):
            joints.append(dict(name=tok[i + 1], parent=stack[-1] if stack else -1, offset=(0, 0, 0), channels=[])); i += 2
        elif t == "End":
            joints.append(dict(name=joints[stack[-1]]["name"] + "_end", parent=stack[-1], offset=(0, 0, 0), channels=[], end=True)); i += 2
        elif t == "{": stack.append(len(joints) - 1); i += 1
        elif t == "}": stack.pop(); i += 1
        elif t == "OFFSET": joints[-1]["offset"] = tuple(float(x) for x in tok[i + 1:i + 4]); i += 4
        elif t == "CHANNELS":
            n = int(tok[i + 1]); joints[-1]["channels"] = tok[i + 2:i + 2 + n]; i += 2 + n
        elif t == "MOTION": break
        else: i += 1
    nf = int(tok[tok.index("Frames:", i) + 1]); ft = float(tok[tok.index("Time:", i) + 1])
    vals = [float(x) for x in tok[tok.index("Time:", i) + 2:]]
    nch = sum(len(j["channels"]) for j in joints); nf = min(nf, len(vals) // max(1, nch))
    frames = [vals[k * nch:(k + 1) * nch] for k in range(nf)]
    return joints, ft, frames

def bvh_positions(joints, frame):
    """World positions of every joint for one BVH frame (forward kinematics)."""
    from mathutils import Matrix, Vector
    out = []; mats = []; c = 0
    for j in joints:
        loc = Vector(j["offset"]); R = Matrix.Identity(3)
        for ch in j["channels"]:
            v = frame[c]; c += 1
            if ch == "Xposition": loc.x = v
            elif ch == "Yposition": loc.y = v
            elif ch == "Zposition": loc.z = v
            elif ch.endswith("rotation"): R = R @ Matrix.Rotation(math.radians(v), 3, ch[0])
        M = Matrix.Translation(loc) @ R.to_4x4()
        if j["parent"] >= 0: M = mats[j["parent"]] @ M
        mats.append(M); out.append(M.translation.copy())
    return out

# target bone -> (source joint, source child joint) for the usual CMU (cgspeed) names
MOCAP_MAP = {"spine1": ("LowerBack", "Spine"), "spine2": ("Spine", "Spine1"), "spine3": ("Spine1", "Neck1"),
             "neck": ("Neck1", "Head"), "head": ("Head", "Head_end"),
             "clavl": ("LeftShoulder", "LeftArm"), "upperarml": ("LeftArm", "LeftForeArm"), "forearml": ("LeftForeArm", "LeftHand"),
             "handl": ("LeftHand", "LeftFingerBase"),
             "clavr": ("RightShoulder", "RightArm"), "upperarmr": ("RightArm", "RightForeArm"), "forearmr": ("RightForeArm", "RightHand"),
             "handr": ("RightHand", "RightFingerBase"),
             "thighl": ("LeftUpLeg", "LeftLeg"), "shinl": ("LeftLeg", "LeftFoot"), "footl": ("LeftFoot", "LeftToeBase"),
             "thighr": ("RightUpLeg", "RightLeg"), "shinr": ("RightLeg", "RightFoot"), "footr": ("RightFoot", "RightToeBase")}

def _body_frame(up, left):
    from mathutils import Matrix
    up = up.normalized(); left = (left - up * left.dot(up)).normalized(); fwd = left.cross(up)
    return Matrix((left, up, fwd)).transposed()            # columns: left, up, forward

def mocap_apply(arm, bm, trial, f0, f1, parts=("spine", "arms", "head"), weight=1.0, src_start=0.0, speed=1.0,
                root_motion=False, step=2):
    """Retarget a CMU clip onto ANY humanoid rig by matching bone DIRECTIONS in a body-relative frame.
    Rest poses don't need to match (T-pose clip -> A-pose rig works). Keys rotation_quaternion on the chosen bones
    between f0 and f1. Returns the number of keyed bones (0 = failed, caller keeps its procedural animation)."""
    from mathutils import Quaternion, Vector
    p = mocap_fetch(trial)
    if not p: return 0
    joints, ft, frames = bvh_parse(p)
    idx = {j["name"]: k for k, j in enumerate(joints)}
    for a, b in (("LeftHand", "LeftFingerBase"), ("RightHand", "RightFingerBase")):     # some files end the hand earlier
        if b not in idx and a + "_end" in idx: idx[b] = idx[a + "_end"]
    if "Neck1" not in idx and "Neck" in idx: idx["Neck1"] = idx["Head"] if "Head" in idx else idx["Neck"]
    sel = []
    for key_, (sa, sb) in MOCAP_MAP.items():
        part = "spine" if key_.startswith("spine") else "head" if key_ in ("neck", "head") else "legs" if key_[:-1] in ("thigh", "shin", "foot") else "arms"
        if part not in parts: continue
        tb = (bm.get("spines") or [None] * 3)[int(key_[-1]) - 1] if key_.startswith("spine") and len(bm.get("spines") or []) >= int(key_[-1]) else \
            bm.get(key_) if not key_.startswith("clav") else next((n for n in ("clavicle_" + key_[-1], "shoulder_" + key_[-1]) if n in arm.pose.bones), None)
        if tb and tb in arm.pose.bones and sa in idx and sb in idx: sel.append((tb, idx[sa], idx[sb]))
    if not sel: return 0
    names = {n for n, _, _ in sel}
    order = [pb_ for pb_ in arm.pose.bones if pb_.name in names]          # pose.bones is parent-first
    ia = lambda n: idx.get(n)
    def src_frame(pos):
        up = pos[ia("Neck") if ia("Neck") is not None else ia("Spine1")] - pos[ia("Hips")]
        left = pos[ia("LeftUpLeg")] - pos[ia("RightUpLeg")]
        return _body_frame(up, left)
    Mw = arm.matrix_world; Mw3 = Mw.to_3x3()
    def tpos(n, tail=False):
        b_ = arm.pose.bones[n]; return Mw @ (b_.tail if tail else b_.head)
    bpy.context.scene.frame_set(f0); bpy.context.view_layer.update()
    hips_t = (tpos(bm["thighl"]) + tpos(bm["thighr"])) / 2
    B_t = _body_frame(tpos(bm["neck"]) - hips_t if "neck" in bm else tpos(bm["head"]) - hips_t, tpos(bm["thighl"]) - tpos(bm["thighr"]))
    fps = bpy.context.scene.render.fps
    for pb_ in order: pb_.rotation_mode = "QUATERNION"
    for f in list(range(f0, f1 + 1, step)) + ([f1] if (f1 - f0) % step else []):
        k = int(round((src_start + (f - f0) / fps * speed) / ft)) % max(1, len(frames))
        pos = bvh_positions(joints, frames[k]); B_s = src_frame(pos); conv = B_t @ B_s.transposed()
        world = {}                                                            # posed armature-space matrices we build
        for pb_ in order:
            tb = pb_.name; _, a, b = next(x for x in sel if x[0] == tb)
            v_ = pos[b] - pos[a]
            if v_.length < 1e-5: continue                                   # zero-length joint (CMU Neck/Shoulder sit on Spine1)
            d = (Mw3.inverted() @ (conv @ v_)).normalized()
            bone = pb_.bone; par = bone.parent
            if par is not None:
                Pw = world.get(par.name) or arm.pose.bones[par.name].matrix
                base = Pw @ (par.matrix_local.inverted() @ bone.matrix_local)
            else: base = bone.matrix_local.copy()
            y0 = base.to_3x3().col[1].normalized()
            q = y0.rotation_difference(d)
            R_new = (q.to_matrix() @ base.to_3x3()).to_4x4(); R_new.translation = base.translation
            world[tb] = R_new
            basis = (base.inverted() @ R_new).to_quaternion()
            if weight < 1.0: basis = Quaternion().slerp(basis, weight)
            pb_.rotation_quaternion = basis; pb_.keyframe_insert("rotation_quaternion", frame=f)
    return len(order)

# ---------------- BODY KIT: procedural cells + blood-vessel world + clotting FX ----------------
VES = {}

def _mat_cell(name, col, rough=0.35, sss=0.35, emit=0.0):
    m = principled_mat(name, col, rough=rough)
    b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    _sock(b, ["Subsurface Weight", "Subsurface"], sss); _sock(b, ["Subsurface Radius"], (1.0, 0.25, 0.15))
    _sock(b, ["Sheen Weight", "Sheen"], 0.3)
    if emit: _sock(b, ["Emission Color", "Emission"], (*col, 1)); _sock(b, ["Emission Strength"], emit)
    return m

def rbc_mesh(name="SS_RBC_mesh", diam=1.0, nr=18, nt=40):
    """Biconcave red-blood-cell disc (Evans-Fung profile), lying flat in XY, smooth."""
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    R = diam / 2
    def h(rr):
        x = min(rr / R, 1.0); return 0.5 * R * math.sqrt(max(0.0, 1 - x * x)) * (0.207 + 2.003 * x * x - 1.123 * x ** 4)
    bm = bmesh.new(); ct = bm.verts.new((0, 0, h(0))); cb = bm.verts.new((0, 0, -h(0))); T, B = [], []
    for i in range(1, nr + 1):
        rr = R * i / nr; rt, rb = [], []
        for j in range(nt):
            a = 2 * math.pi * j / nt; x, y = rr * math.cos(a), rr * math.sin(a)
            if i == nr: v = bm.verts.new((x, y, 0)); rt.append(v); rb.append(v)
            else: rt.append(bm.verts.new((x, y, h(rr)))); rb.append(bm.verts.new((x, y, -h(rr))))
        T.append(rt); B.append(rb)
    for j in range(nt):
        k = (j + 1) % nt
        bm.faces.new((ct, T[0][j], T[0][k])); bm.faces.new((cb, B[0][k], B[0][j]))
        for i in range(nr - 1):
            bm.faces.new((T[i][j], T[i + 1][j], T[i + 1][k], T[i][k]))
            if i < nr - 2: bm.faces.new((B[i][k], B[i + 1][k], B[i + 1][j], B[i][j]))
            else: bm.faces.new((B[i][k], T[i + 1][k], T[i + 1][j], B[i][j]))
    me = D.meshes.new(name); bm.normal_update(); bm.to_mesh(me); bm.free()
    for f in me.polygons: f.use_smooth = True
    me.materials.append(_mat_cell("SS_RBC", (0.55, 0.02, 0.03)))
    return me

def platelet_mesh(name="SS_Platelet_mesh"):
    me = D.meshes.get(name)
    if me: return me
    me = _icosphere_mesh("SS_PL_ico", 3).copy(); me.name = name
    me.materials.clear(); me.materials.append(_mat_cell("SS_Platelet", (0.85, 0.62, 0.42), rough=0.45, sss=0.2))
    return me

MPFB_MOD = "bl_ext.blender_org.mpfb"

def ensure_mpfb():
    """MPFB (MakeHuman for Blender, free, CC0 assets): install the extension + system assets + ARKit face units once."""
    import addon_utils, importlib, zipfile
    if not any(m.__name__ == MPFB_MOD for m in addon_utils.modules()):
        try: bpy.ops.extensions.repo_sync(repo_index=0)
        except Exception: pass
        bpy.ops.extensions.package_install(repo_index=0, pkg_id="mpfb")
    if MPFB_MOD not in bpy.context.preferences.addons: addon_utils.enable(MPFB_MOD, default_set=True)
    LS = importlib.import_module(MPFB_MOD + ".services.locationservice").LocationService
    data = LS.get_user_data()
    for url, probe, zname in (("https://files2.makehumancommunity.org/asset_packs/makehuman_system_assets/makehuman_system_assets_cc0.zip", "skins", "system_assets.zip"),
                              ("https://files2.makehumancommunity.org/functional/faceunits01.zip", os.path.join("targets", "faceunits"), "faceunits01.zip")):
        if os.path.isdir(os.path.join(data, probe)): continue
        set_status("MakeHuman assets download ho rahe hain (sirf pehli baar) ...")
        zp = os.path.join(os.path.dirname(data), zname)
        for u in (url, url.replace("files2.", "files.")):
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36"})
                with urllib.request.urlopen(req, timeout=120) as r, open(zp, "wb") as f:
                    while True:
                        b = r.read(1 << 20)
                        if not b: break
                        f.write(b)
                break
            except Exception as e: print("mpfb asset download", u, e)
        with zipfile.ZipFile(zp) as z: z.extractall(data)
    return data

def mpfb_actor(desc, root, face=True, clothes_name=None):
    """A real-looking clothed human with a game rig and ARKit face shape keys, built locally by MPFB."""
    import importlib
    d = (desc or "").lower()
    data = ensure_mpfb()
    P = MPFB_MOD + ".services."
    HS = importlib.import_module(P + "humanservice").HumanService; FS = importlib.import_module(P + "faceservice").FaceService
    TS = importlib.import_module(P + "targetservice").TargetService
    fem = bool(re.search(r"\b(woman|women|female|girl|lady|mother|wife|she)\b", d))
    age = 0.9 if re.search(r"\b(old|elderly|grand)", d) else (0.25 if re.search(r"\b(boy|girl|kid|child|teen)", d) else 0.55)
    race = "african" if re.search(r"\b(african|black)\b", d) else ("asian" if re.search(r"\b(asian|chinese|japanese|indian|desi)\b", d) else "caucasian")
    mac = TS.get_default_macro_info_dict(); mac.update(gender=0.0 if fem else 1.0, age=age, muscle=0.55, weight=0.5, height=0.5)
    mac["race"] = {"asian": 0.0, "caucasian": 0.0, "african": 0.0}; mac["race"][race] = 1.0
    if "indian" in d or "desi" in d: mac["race"] = {"asian": 0.45, "caucasian": 0.35, "african": 0.2}
    stage = "old" if age > 0.8 else ("young" if age < 0.6 else "middleage")
    skin = "%s_%s_%s" % (stage, race, "female" if fem else "male")
    if not os.path.isdir(os.path.join(data, "skins", skin)): skin = "young_caucasian_%s" % ("female" if fem else "male")
    hair = "bob02" if fem else "short02"
    for rx_, hn in ((r"ponytail", "ponytail01"), (r"braid", "braid01"), (r"long hair|long-hair", "long01"), (r"afro", "afro01")):
        if re.search(rx_, d) and os.path.isdir(os.path.join(data, "hair", hn)): hair = hn; break
    clothes = clothes_name or ("female_casualsuit01" if fem else "male_casualsuit01")   # plain, no logo
    shoes = None if re.search(r"\b(barefoot|bare feet)\b", d) else ("shoes06" if fem else "shoes01")     # people wear shoes unless told
    win = bpy.context.window_manager.windows[0]
    area = next((a for a in win.screen.areas if a.type == "VIEW_3D"), win.screen.areas[0])
    region = next((r for r in area.regions if r.type == "WINDOW"), area.regions[0])
    def mhclo(folder, name):
        p = os.path.join(data, folder, name)
        f = [x for x in os.listdir(p) if x.endswith(".mhclo")] if os.path.isdir(p) else []
        return os.path.join(p, f[0]) if f else None
    before = set(D.objects)
    with bpy.context.temp_override(window=win, area=area, region=region, scene=bpy.context.scene, view_layer=bpy.context.view_layer):
        bm = HS.create_human(macro_detail_dict=mac)
        HS.add_builtin_rig(bm, "game_engine")
        HS.set_character_skin(os.path.join(data, "skins", skin, skin + ".mhmat"), bm, skin_type="MAKESKIN")
        for folder, nm, typ in ((("eyes", "high-poly", "Eyes"), ("eyebrows", "eyebrow001", "Eyebrows"), ("eyelashes", "eyelashes01", "Eyelashes"),
                                 ("teeth", "teeth_base", "Teeth"), ("hair", hair, "Hair"), ("clothes", clothes, "Clothes"))
                                + ((("clothes", shoes, "Clothes"),) if shoes else ())):
            f = mhclo(folder, nm)
            if f:
                try: HS.add_mhclo_asset(f, bm, asset_type=typ)
                except Exception as e: print("mpfb asset", nm, e)
        if face:
            try:
                FS.load_targets(bm, load_microsoft_visemes=False, load_meta_visemes=False, load_arkit_faceunits=True)
                FS.interpolate_targets(bm)
            except Exception as e: print("mpfb face", e)
    C = coll("SS_ASSETS")
    for o in [o for o in D.objects if o not in before]:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
        if o.parent is None: o.parent = root
    return root

def procedural_model(kind, name):
    C = coll("SS_ASSETS"); root = D.objects.new("ROOT_" + slug(name), None); C.objects.link(root)
    if kind == "human":
        root.location = (0, 0, 0)
        return mpfb_actor(name, root)
    if kind == "mixamo":
        root.location = (0, 0, 0)
        if mixamo_actor(name, root): return root
        print("Mixamo character nahi mila (%s) - MakeHuman se bana raha hoon" % mixamo_dir()); return mpfb_actor("mpfb man shoes", root)
    if kind == "splinter":
        o = D.objects.new(slug(name), splinter_mesh()); C.objects.link(o); o.parent = root
        o.modifiers.new("Smooth", "SUBSURF").levels = 1
        return root
    me = rbc_mesh() if kind == "rbc" else platelet_mesh()
    o = D.objects.new(slug(name), me); C.objects.link(o); o.parent = root
    if kind == "platelet": o.scale = (0.3, 0.3, 0.22)
    sub = o.modifiers.new("Smooth", "SUBSURF"); sub.levels = 1; sub.render_levels = 2
    root.location = (0, 0, 0)
    return root

def block_vessel(cam_size, frames, hero_root):
    """Blood-vessel tunnel along X around the hero, fleshy wall, ~70 red cells flowing past, a wound spot on the +Y wall."""
    import bmesh
    C = coll("SS_VESSEL_ENV")
    for o in list(C.objects): D.objects.remove(o, do_unlink=True)
    Rv = 6.0 * cam_size; Lv = 70.0 * cam_size; nring, nseg = 140, 64
    bm = bmesh.new(); rings = []
    for i in range(nring + 1):
        x = -Lv / 2 + Lv * i / nring; ring = []
        for j in range(nseg):
            a = 2 * math.pi * j / nseg
            wob = 1.0 + 0.04 * math.sin(x * 0.7 / cam_size + a * 3) + 0.03 * math.cos(x * 0.31 / cam_size)
            ring.append(bm.verts.new((x, Rv * wob * math.cos(a), Rv * wob * math.sin(a))))
        rings.append(ring)
    for i in range(nring):
        for j in range(nseg):
            k = (j + 1) % nseg
            bm.faces.new((rings[i][j], rings[i][k], rings[i + 1][k], rings[i + 1][j]))    # normals point inward
    me = D.meshes.new("SS_VESSEL"); bm.normal_update(); bm.to_mesh(me); bm.free()
    for f in me.polygons: f.use_smooth = True
    wall = D.materials.get("SS_VesselWall") or D.materials.new("SS_VesselWall")
    try: wall.use_nodes = True
    except Exception: pass
    nt = wall.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    tc = nt.nodes.new("ShaderNodeTexCoord"); nz = nt.nodes.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 0.9 / cam_size
    nz.inputs["Detail"].default_value = 8.0; lk(tc.outputs["Object"], nz.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB"); lk(nz.outputs["Fac"], ramp.inputs[0])
    ramp.color_ramp.elements[0].color = (0.18, 0.005, 0.01, 1); ramp.color_ramp.elements[1].color = (0.6, 0.06, 0.07, 1)
    b.inputs["Roughness"].default_value = 0.32
    vor = nt.nodes.new("ShaderNodeTexVoronoi"); vor.feature = "DISTANCE_TO_EDGE"; vor.inputs["Scale"].default_value = 0.28 / cam_size
    wq = nt.nodes.new("ShaderNodeTexNoise"); wq.inputs["Scale"].default_value = 0.6 / cam_size; wq.inputs["Detail"].default_value = 4.0
    mixv = nt.nodes.new("ShaderNodeMix"); mixv.data_type = "VECTOR"; mixv.inputs["Factor"].default_value = 0.25
    lk(tc.outputs["Object"], mixv.inputs[4]); lk(wq.outputs["Color"], mixv.inputs[5]); lk(mixv.outputs[1], vor.inputs["Vector"])
    vr = nt.nodes.new("ShaderNodeValToRGB"); vr.color_ramp.elements[0].position = 0.0; vr.color_ramp.elements[1].position = 0.035
    vr.color_ramp.elements[0].color = (0.09, 0.0, 0.03, 1); vr.color_ramp.elements[1].color = (1, 1, 1, 1)
    lk(vor.outputs["Distance"], vr.inputs[0])
    mul = nt.nodes.new("ShaderNodeMix"); mul.data_type = "RGBA"; mul.blend_type = "MULTIPLY"; mul.inputs["Factor"].default_value = 1.0
    lk(ramp.outputs[0], mul.inputs[6]); lk(vr.outputs[0], mul.inputs[7]); lk(mul.outputs[2], b.inputs["Base Color"])
    ramp.color_ramp.elements[0].color = (0.22, 0.012, 0.02, 1); ramp.color_ramp.elements[1].color = (0.75, 0.1, 0.1, 1)
    _sock(b, ["Subsurface Weight", "Subsurface"], 0.5); _sock(b, ["Subsurface Radius"], (1.0, 0.2, 0.1))
    _sock(b, ["Coat Weight", "Clearcoat"], 0.8); _sock(b, ["Coat Roughness", "Clearcoat Roughness"], 0.06)
    bump = nt.nodes.new("ShaderNodeBump"); bump.inputs["Strength"].default_value = 0.35; lk(nz.outputs["Fac"], bump.inputs["Height"])
    bump2 = nt.nodes.new("ShaderNodeBump"); bump2.inputs["Strength"].default_value = 0.6; bump2.invert = True
    lk(vr.outputs[0], bump2.inputs["Height"]); lk(bump.outputs[0], bump2.inputs["Normal"]); lk(bump2.outputs[0], b.inputs["Normal"])
    me.materials.append(wall)
    tube = D.objects.new("SS_VESSEL", me); C.objects.link(tube)
    import bmesh as _bm                                   # red haze inside the vessel (volumetric, scales with the squeeze)
    vb = _bm.new(); _bm.ops.create_cone(vb, cap_ends=True, segments=32, radius1=Rv * 0.93, radius2=Rv * 0.93, depth=Lv)
    vme = D.meshes.new("SS_VESSEL_HAZE"); vb.to_mesh(vme); vb.free()
    hz = D.materials.get("SS_Haze") or D.materials.new("SS_Haze")
    try: hz.use_nodes = True
    except Exception: pass
    hn = hz.node_tree; hn.nodes.clear(); ho = hn.nodes.new("ShaderNodeOutputMaterial"); pv = hn.nodes.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (1.0, 0.35, 0.3, 1); pv.inputs["Density"].default_value = 0.016 / cam_size
    _sock(pv, ["Anisotropy"], 0.5); hn.links.new(pv.outputs[0], ho.inputs["Volume"]); vme.materials.append(hz)
    haze = D.objects.new("SS_VESSEL_HAZE", vme); C.objects.link(haze); haze.rotation_euler = (0, math.pi / 2, 0); haze.parent = tube
    sc_ = bpy.context.scene
    for a_, v_ in (("volumetric_end", 90.0 * cam_size), ("volumetric_samples", 64), ("volumetric_tile_size", "8")):
        try: setattr(sc_.eevee, a_, v_)
        except Exception: pass
    wob0 = 1.0 + 0.04 * math.sin(0.0) + 0.03 * math.cos(0.0)
    wound = __import__("mathutils").Vector((0.0, Rv * wob0 - 0.04 * cam_size, 0.0))
    VES.update(tube=tube, R=Rv, wound=wound, cs=cam_size, frames=frames, sq=[], dc=__import__("mathutils").Vector((5.0 * cam_size, -0.6 * cam_size, 0.0)), wob=lambda x, a: 1.0 + 0.04 * math.sin(x * 0.7 / cam_size + a * 3) + 0.03 * math.cos(x * 0.31 / cam_size))
    # flowing red cells (linked copies of the cell mesh), drifting along +X and tumbling
    rnd = random.Random(3); flow = coll("SS_VESSEL_ENV"); me_c = rbc_mesh()
    v = 1.3 * cam_size; T = frames / 30.0
    for i in range(70):
        o = D.objects.new("SS_FX_Flow_%02d" % i, me_c); flow.objects.link(o)
        r = Rv * 0.78 * math.sqrt(rnd.random()); a = rnd.uniform(0, 2 * math.pi)
        x0 = rnd.uniform(-Lv * 0.45, Lv * 0.2)
        if abs(x0) < 2.0 * cam_size and r < 2.0 * cam_size: x0 -= 4.0 * cam_size          # keep the hero cell readable
        o.location = (x0, r * math.cos(a), r * math.sin(a)); o.scale = (cam_size * rnd.uniform(0.85, 1.1),) * 3
        o.rotation_euler = (rnd.uniform(0, 6.3), rnd.uniform(0, 6.3), rnd.uniform(0, 6.3))
        o.keyframe_insert("location", frame=1); o.keyframe_insert("rotation_euler", frame=1)
        o.location.x += v * T * rnd.uniform(0.8, 1.2)
        o.rotation_euler = tuple(e + rnd.uniform(-3, 3) for e in o.rotation_euler)
        o.keyframe_insert("location", frame=frames); o.keyframe_insert("rotation_euler", frame=frames)
        for fc in fcurves(o):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    if hero_root:                                           # the hero cell itself floats gently
        hero_root.keyframe_insert("rotation_euler", frame=1)
        hero_root.rotation_euler.x += 0.6; hero_root.rotation_euler.z += 1.2
        hero_root.keyframe_insert("rotation_euler", frame=frames)
    return tube

def _wall_point(rnd, spread, inset=0.12):
    """Random point on the inner wall around the wound (respects the current squeeze)."""
    R = VES["R"] * VES.get("sqk", 1.0); cs = VES["cs"]
    x = VES["wound"].x + rnd.uniform(-spread, spread) * cs
    a = rnd.uniform(-spread, spread) * cs / R             # angle 0 = the +Y wall, where the wound is
    w_ = VES.get("wob")
    rr = (VES["R"] * (w_(x, a) if w_ else 0.97)) * VES.get("sqk", 1.0) - inset * cs     # ON the wall surface
    return __import__("mathutils").Vector((x, rr * math.cos(a), rr * math.sin(a)))

def wound_mesh(cs, R, wob):
    """Patch of vessel wall (world coords, same texture space as the tube) with a torn opening.
    Basis = closed slit; shape key 'Open' = torn lips curling in + dark depth."""
    import bmesh
    A, B = 1.9 * cs, 0.85 * cs                     # opening half-length (X) / half-height (around the wall)
    nx, nz = 64, 40; X0, Z0 = 2.4 * A, 2.4 * B
    bm = bmesh.new(); cols = {}; vs = []; keys = []; wc = []
    for j in range(nz + 1):
        row = []
        for i in range(nx + 1):
            x = -X0 + 2 * X0 * i / nx; zz = -Z0 + 2 * Z0 * j / nz
            a = zz / R; rw = R * wob(x, a) - 0.012 * cs
            u, w = x / A, zz / B; r = math.hypot(u, w)
            edge = 1.0 + 0.16 * math.sin(7.0 * u + 1.3) * math.cos(3.0 * w) + 0.09 * math.sin(17.0 * u + 4.0 * w)
            if r < 0.82 * edge:                         # dark inside of the tear
                t = r / (0.82 * edge); d = -0.55 * cs * math.sqrt(max(0.0, 1 - t * t)); kind = 0
            elif r < 1.3 * edge:                        # torn raw lips, curled inward
                t = (r - 0.82 * edge) / (0.48 * edge); d = 0.24 * cs * math.sin(math.pi * t) * (1.0 + 0.4 * math.sin(11 * u)); kind = 1
            else: d = 0.0; kind = 2
            sm_ = lambda e0, e1, x_: max(0.0, min(1.0, (x_ - e0) / (e1 - e0))) ** 2 * (3 - 2 * max(0.0, min(1.0, (x_ - e0) / (e1 - e0))))
            deep = 1.0 - sm_(0.68 * edge, 0.9 * edge, r); lipw = max(0.0, 1.0 - abs(r - 1.02 * edge) / (0.32 * edge)) * (1 - deep)
            wc.append((deep, lipw))
            ca, sa = math.cos(a), math.sin(a)
            open_p = (x, (rw + d) * ca, (rw + d) * sa)  # d<0 = into the wall, d>0 = into the vessel
            slit_a = (zz * (0.06 if kind < 2 else 1.0) if kind < 2 else zz) / R
            cb, sb = math.cos(slit_a), math.sin(slit_a); rb = R * wob(x, slit_a) - 0.012 * cs
            v = bm.verts.new((x, rb * cb, rb * sb)); row.append(v); keys.append(open_p); cols[v] = kind
        vs.append(row)
    for j in range(nz):
        for i in range(nx):
            f = bm.faces.new((vs[j][i], vs[j][i + 1], vs[j + 1][i + 1], vs[j + 1][i]))
            f.smooth = True
    me = D.meshes.new("SS_WOUND"); bm.normal_update(); bm.to_mesh(me); bm.free()
    ca_ = me.color_attributes.new("wcol", "FLOAT_COLOR", "POINT")
    for i_, (dp_, lp_) in enumerate(wc): ca_.data[i_].color = (dp_, lp_, 0.0, 1.0)
    old = D.materials.get("SS_WoundMat")
    if old: D.materials.remove(old)
    wm = D.materials["SS_VesselWall"].copy(); wm.name = "SS_WoundMat"     # same wall shader, blended to raw lips + dark depth
    nt = wm.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    src = b.inputs["Base Color"].links[0].from_socket
    at = nt.nodes.new("ShaderNodeVertexColor"); at.layer_name = "wcol"; sp_ = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(at.outputs["Color"], sp_.inputs[0])
    m1 = nt.nodes.new("ShaderNodeMix"); m1.data_type = "RGBA"; nt.links.new(sp_.outputs[1], m1.inputs["Factor"])
    nt.links.new(src, m1.inputs[6]); m1.inputs[7].default_value = (0.95, 0.38, 0.36, 1)
    m2 = nt.nodes.new("ShaderNodeMix"); m2.data_type = "RGBA"; nt.links.new(sp_.outputs[0], m2.inputs["Factor"])
    nt.links.new(m1.outputs[2], m2.inputs[6]); m2.inputs[7].default_value = (0.035, 0.0, 0.004, 1)
    nt.links.new(m2.outputs[2], b.inputs["Base Color"])
    me.materials.append(wm)
    o = D.objects.new("SS_FX_Gash", me)
    o.shape_key_add(name="Basis", from_mix=False); sk = o.shape_key_add(name="Open", from_mix=False)
    for p, co in zip(sk.data, keys): p.co = co
    return o

def bfx_cut(f0, f1):
    """The wall tears open (slit -> ragged hole with raw pink edges) + blood leaks out."""
    cs = VES["cs"]; C = coll("SS_VESSEL_ENV")
    old = D.objects.get("SS_FX_Gash")
    if old: D.objects.remove(old, do_unlink=True)
    g = wound_mesh(cs, VES["R"], VES["wob"]); C.objects.link(g); g.parent = VES["tube"]
    kb = g.data.shape_keys.key_blocks["Open"]
    kb.value = 0.0; kb.keyframe_insert("value", frame=f0)
    kb.value = 1.0; kb.keyframe_insert("value", frame=f0 + 9)
    key_visibility(g, [(f0, VES["frames"] + 1)], True)
    drops = principled_mat("SS_Blood", (0.35, 0.0, 0.01), rough=0.2)
    particle_fx("SS_FX_Bleed", tuple(VES["wound"]), 0.3 * cs, f0, f0 + 40, 60, 0.4 * cs, 0.3 * cs, 0.0, 50, drops, 0.06 * cs, 0.5, drag=0.4)

def vessel_clear_view(frames):
    from mathutils import Vector
    s = bpy.context.scene; cs = VES["cs"]
    bpy.context.view_layer.update()                       # focus targets were just moved: refresh matrix_world first
    mk = sorted([m for m in s.timeline_markers if m.camera], key=lambda m: m.frame)
    shots = [(m.frame, (mk[k + 1].frame - 1) if k + 1 < len(mk) else frames, m.camera) for k, m in enumerate(mk)]
    def path(o):
        fc = {f.array_index: f for f in fcurves(o) if f.data_path == "location"}
        return (lambda t: Vector([fc[a].evaluate(t) if a in fc else o.location[a] for a in range(3)])) if fc else (lambda t: o.location.copy())
    cam_pos = {}
    for f0, f1, cam in shots:
        if cam.name in cam_pos: continue
        cl = next((c for c in cam.constraints if c.type == "COPY_LOCATION" and c.target), None)
        p = path(cam)
        if cl is None or not (cam.name.startswith("SS_CAM_") and "HOOK" not in cl.target.name): cam_pos[cam.name] = None; continue
        base = cl.target.matrix_world.translation.copy()
        cam_pos[cam.name] = lambda t, p=p, base=base: base + p(t)
        cam_pos[cam.name + "#tgt"] = base
    for o in [o for o in D.objects if o.name.startswith("SS_FX_Flow_")]:
        p = path(o); hide = []
        for f0, f1, cam in shots:
            cp = cam_pos.get(cam.name)
            if cp is None: continue
            tg = cam_pos.get(cam.name + "#tgt")
            def blocks(t):
                c_, q = cp(t), p(t)
                if (q - c_).length < 1.7 * cs: return True
                if tg is None or q is None: return False
                seg = tg - c_; L2 = seg.length_squared
                if L2 < 1e-9: return False
                u = max(0.0, min(1.0, (q - c_).dot(seg) / L2))      # in the line of sight to what the shot is about
                return u < 0.92 and (c_ + seg * u - q).length < 0.9 * cs
            if any(blocks(t) for t in range(f0, f1 + 1, 3)): hide.append((f0, f1 + 1))
        if hide:
            vis, cur = [], 1
            for a, b in hide:
                if a > cur: vis.append((cur, a))
                cur = b
            vis.append((cur, frames + 2))
            key_visibility(o, vis, True)
    # story cells (donors + their antibodies) are the subject: hide one only while it sits right in front of the lens
    for d in VES.get("donors", []):
        o = d["o"]; p = path(o); hide = []
        for f0, f1, cam in shots:
            cp = cam_pos.get(cam.name)
            if cp is None: continue
            if any((p(t) - cp(t)).length < 2.3 * cs for t in range(f0, f1 + 1, 3)): hide.append((f0, f1 + 1))
        if not hide: continue
        for ob in [o] + [ab for ab, _off in d.get("abs", [])]:
            hfc = [fc for fc in fcurves(ob) if fc.data_path in ("hide_render", "hide_viewport")]
            st = next((t for t in range(1, frames + 3) if hfc and hfc[0].evaluate(t) < 0.5), 1)
            for fc in hfc:
                try: fc.keyframe_points.clear()
                except Exception: pass
            vis, cur = [], st
            for a_, b_ in hide:
                if b_ <= cur: continue
                if a_ > cur: vis.append((cur, a_))
                cur = b_
            vis.append((cur, frames + 2))
            key_visibility(ob, vis, True)

def bfx_squeeze(f0, f1):
    """Vessel constricts (vasoconstriction): the tube narrows to 85% over ~1 s and stays."""
    t = VES["tube"]; k = 0.85
    t.keyframe_insert("scale", frame=1); t.keyframe_insert("scale", frame=f0)
    t.scale = (1.0, k, k); t.keyframe_insert("scale", frame=f0 + 30); t.scale = (1, 1, 1)
    VES["sqk"] = k
    VES["wound"] = VES["wound"] * k                       # the wound patch is parented to the tube, it squeezes with it

def platelet_active_mesh(name, seed):
    """Own mesh per platelet: smooth lens-shaped disc; shape key 'Active' grows 7-10 pseudopod spikes."""
    from mathutils import Vector
    me = _icosphere_mesh("SS_PL_ico4", 4).copy(); me.name = name
    for v in me.vertices: v.co = Vector((v.co.x, v.co.y, v.co.z * 0.38))
    for p in me.polygons: p.use_smooth = True
    m = D.materials.get("SS_PlateletGlow")
    if m is None:
        m = _mat_cell("SS_PlateletGlow", (0.98, 0.8, 0.5), rough=0.3, sss=0.45)
        b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        _sock(b, ["Emission Color", "Emission"], (1.0, 0.78, 0.45, 1)); _sock(b, ["Emission Strength"], 0.35)
    me.materials.clear(); me.materials.append(m)
    o = D.objects.new(name, me)
    o.shape_key_add(name="Basis", from_mix=False); sk = o.shape_key_add(name="Active", from_mix=False)
    rnd = random.Random(seed); dirs = []
    for _ in range(rnd.randint(7, 10)):
        a = rnd.uniform(0, 2 * math.pi); dirs.append((Vector((math.cos(a), math.sin(a), rnd.uniform(-0.25, 0.25))).normalized(), rnd.uniform(0.55, 1.05)))
    for p, v in zip(sk.data, me.vertices):
        n = Vector((v.co.x, v.co.y, v.co.z / 0.38)).normalized(); co = v.co.copy() * 1.1
        for d, L in dirs:
            t = n.dot(d)
            if t > 0.95:                                    # thin, soft-tipped pseudopods (not shards)
                q = (t - 0.95) / 0.05; co += d * L * (q * q * (3 - 2 * q))
        p.co = co
    sub = o.modifiers.new("Smooth", "SUBSURF"); sub.levels = 1; sub.render_levels = 2
    return o

def bfx_platelets(f0, f1):
    """Platelets ride in with the blood flow, hit the torn wall, stick, then sprout spiky arms (activated)."""
    from mathutils import Vector
    cs = VES["cs"]; rnd = random.Random(f0); C = coll("SS_VESSEL_ENV")
    n0 = len([o for o in C.objects if o.name.startswith("SS_FX_Plt_")])
    N = 26
    for i in range(N):
        o = platelet_active_mesh("SS_FX_Plt_%02d" % (n0 + i), f0 + i); C.objects.link(o)
        s0 = 0.17 * cs * rnd.uniform(0.85, 1.15); o.scale = (s0,) * 3
        tgt = _wall_point(rnd, 1.25, 0.12)
        start = tgt + Vector((-rnd.uniform(5, 9) * cs, -rnd.uniform(1.2, 3.0) * cs, rnd.uniform(-1.5, 1.5) * cs))
        arrive = int(f0 + (f1 - f0) * (0.15 + 0.75 * i / N))
        key_visibility(o, [(max(1, f0 - 2), VES["frames"] + 1)], True)
        o.location = start; o.keyframe_insert("location", frame=max(1, f0 - 2))
        o.location = tgt; o.keyframe_insert("location", frame=arrive)
        o.rotation_euler = (rnd.uniform(0, 6), rnd.uniform(0, 6), 0); o.keyframe_insert("rotation_euler", frame=max(1, f0 - 2))
        o.rotation_euler.z += 3.0; o.keyframe_insert("rotation_euler", frame=arrive)
        kb = o.data.shape_keys.key_blocks["Active"]
        kb.value = 0.0; kb.keyframe_insert("value", frame=arrive)
        kb.value = 1.0; kb.keyframe_insert("value", frame=arrive + 16)

def bfx_fibrin(f0, f1):
    """Fibrin threads shoot across the wound one by one and weave a net (bevel grows 0 -> 1)."""
    from mathutils import Vector
    cs = VES["cs"]; rnd = random.Random(f0 + 5); C = coll("SS_VESSEL_ENV")
    m = principled_mat("SS_Fibrin", (0.98, 0.9, 0.72), rough=0.25, emit=(1.0, 0.85, 0.6), emit_strength=1.1)
    _sock(next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Sheen Weight", "Sheen"], 0.6)
    n0 = len([o for o in C.objects if o.name.startswith("SS_FX_Fib_")])
    NF = 44
    for i in range(NF):
        a = _wall_point(rnd, 1.7, 0.04); b = _wall_point(rnd, 1.7, 0.04)
        sag = -rnd.uniform(0.15, 0.55) * cs
        pts = [a.lerp(b, t) + Vector((rnd.uniform(-0.12, 0.12) * cs, sag * math.sin(math.pi * t), rnd.uniform(-0.12, 0.12) * cs))
               for t in (0.0, 0.33, 0.66, 1.0)]
        pts[0], pts[-1] = a, b
        cu = D.curves.new("SS_FX_Fib_%02d" % (n0 + i), "CURVE"); cu.dimensions = "3D"
        cu.bevel_depth = 0.011 * cs; cu.bevel_resolution = 3
        sp = cu.splines.new("BEZIER"); sp.bezier_points.add(len(pts) - 1)
        for bp, p in zip(sp.bezier_points, pts):
            bp.co = p; bp.handle_left_type = bp.handle_right_type = "AUTO"
        cu.materials.append(m)
        o = D.objects.new(cu.name, cu); C.objects.link(o)
        st = int(f0 + (f1 - f0) * 0.8 * i / NF)
        cu.bevel_factor_end = 0.0; cu.keyframe_insert("bevel_factor_end", frame=st)
        cu.bevel_factor_end = 1.0; cu.keyframe_insert("bevel_factor_end", frame=st + 14)

def bfx_trap(f0, f1):
    """A few red cells drift into the fibrin net at the wound and get stuck there."""
    from mathutils import Vector
    cs = VES["cs"]; rnd = random.Random(f0 + 9); C = coll("SS_VESSEL_ENV"); me = rbc_mesh()
    for i in range(8):
        o = D.objects.new("SS_FX_Trap_%02d" % i, me); C.objects.link(o); o.scale = (cs * 0.95,) * 3
        tgt = _wall_point(rnd, 1.8, rnd.uniform(0.4, 0.9))
        start = tgt + Vector((-rnd.uniform(4, 8) * cs, -rnd.uniform(1, 3) * cs, rnd.uniform(-1.5, 1.5) * cs))
        arrive = int(f0 + (f1 - f0) * (0.3 + 0.6 * i / 8))
        key_visibility(o, [(max(1, f0 - 2), VES["frames"] + 1)], True)
        o.location = start; o.keyframe_insert("location", frame=max(1, f0 - 2))
        o.location = tgt; o.keyframe_insert("location", frame=arrive)
        o.rotation_euler = (rnd.uniform(0, 6), rnd.uniform(0, 6), rnd.uniform(0, 6)); o.keyframe_insert("rotation_euler", frame=f0)
        o.rotation_euler.x += 1.5; o.keyframe_insert("rotation_euler", frame=arrive)

def vessel_clamp(cam, tgt, k=0.72):
    """Keep every camera key inside the vessel tube (radial distance from the X axis <= k * R)."""
    lim = VES["R"] * VES.get("sqk", 1.0) * k; base = tgt.location
    fcs = {fc.array_index: fc for fc in fcurves(cam) if fc.data_path == "location"}
    if len(fcs) < 3: return
    for n in range(len(fcs[0].keyframe_points)):
        off = [fcs[a].keyframe_points[n].co[1] for a in range(3)]
        y, z = base.y + off[1], base.z + off[2]; r = math.hypot(y, z)
        if r <= lim: continue
        sc = lim / r                                       # pull the camera radially back into the tube
        for a, new in ((1, y * sc - base.y), (2, z * sc - base.z)):
            kp = fcs[a].keyframe_points[n]; d = new - kp.co[1]
            kp.co[1] += d; kp.handle_left[1] += d; kp.handle_right[1] += d

def bfx_breakoff(f0, f1):
    """A chunk of the clot (downstream side) tears loose and is carried away by the blood flow (embolus)."""
    from mathutils import Vector
    cs = VES["cs"]; w = VES["wound"]
    parts = [o for o in D.objects if o.name.startswith(("SS_FX_Trap_", "SS_FX_Plt_"))]
    s = bpy.context.scene
    def pos(o, f):
        s.frame_set(f); return o.matrix_world.translation.copy()
    chunk = sorted(parts, key=lambda o: -(pos(o, f0).x - w.x))[:9]          # the downstream edge of the clot
    fib = [o for o in D.objects if o.name.startswith("SS_FX_Fib_")][:6]
    t0 = f0 + int((f1 - f0) * 0.25)
    drift = Vector((7.0 * cs, -2.2 * cs, 0.4 * cs))
    for o in chunk + fib:
        p0 = o.location.copy(); o.keyframe_insert("location", frame=t0)
        o.location = p0 + drift * 0.15; o.keyframe_insert("location", frame=t0 + 8)            # rips loose
        o.location = p0 + drift; o.keyframe_insert("location", frame=f1 + 20)                # swept away downstream
        o.rotation_euler.x += 1.2; o.keyframe_insert("rotation_euler", frame=f1 + 20)
    s.frame_set(1)

BODY_FX = {"cut": bfx_cut, "squeeze": bfx_squeeze, "platelets": bfx_platelets, "fibrin": bfx_fibrin, "trap": bfx_trap,
           "breakoff": bfx_breakoff, "transfuse": bfx_transfuse, "antibodies": bfx_antibodies, "clump": bfx_clump, "burst": bfx_burst}

def fx_glow(f0, f1, c, s):
    ld, o = _light("SS_FX_Glow_%d" % f0, "POINT", c, (1.0, 0.35, 0.08), 0.3 * s)
    ld.animation_data_clear(); peak = 400.0 * max(s, 0.1) ** 2
    ld.energy = 0; ld.keyframe_insert("energy", frame=1); ld.keyframe_insert("energy", frame=max(1, f0 - 1))
    k = 0
    for fr in range(f0, f1, 8):
        ld.energy = peak * (1.0 if k % 2 == 0 else 0.45); ld.keyframe_insert("energy", frame=fr); k += 1
    ld.energy = 0; ld.keyframe_insert("energy", frame=f1 + 2)

def cam_noise(cam, strength, scale, f0=None, f1=None, phase=None):
    for fc in fcurves(cam):
        if fc.data_path != "location": continue
        m = fc.modifiers.new("NOISE"); m.strength = strength; m.scale = scale
        m.phase = random.uniform(0, 100) if phase is None else phase + 13.0 * fc.array_index
        if f0 is not None and f1 > f0:
            m.use_restricted_range = True; m.frame_start = f0; m.frame_end = f1
            m.blend_in = min(2, (f1 - f0) / 2); m.blend_out = min(8, (f1 - f0) / 2)

def fx_shake(cam, f0, f1, s):
    cam_noise(cam, 0.03 * s, 1.5, f0, min(f1, f0 + 16))

def fx_punch(cam, f0):
    cd = cam.data; base = cd.lens
    cd.lens = base * 0.8; cd.keyframe_insert("lens", frame=f0)
    cd.lens = base; cd.keyframe_insert("lens", frame=f0 + 6)

def xray_mat():
    m = D.materials.get("SS_XRay") or D.materials.new("SS_XRay")
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); lw = nt.nodes.new("ShaderNodeLayerWeight")
    lw.inputs["Blend"].default_value = 0.2
    em = nt.nodes.new("ShaderNodeEmission"); em.inputs["Color"].default_value = (0.2, 0.55, 1.0, 1); em.inputs["Strength"].default_value = 1.4
    tr = nt.nodes.new("ShaderNodeBsdfTransparent"); mx = nt.nodes.new("ShaderNodeMixShader")
    pw = nt.nodes.new("ShaderNodeMath"); pw.operation = "POWER"; pw.inputs[1].default_value = 2.5     # see-through middle, glowing edges
    lk(lw.outputs["Facing"], pw.inputs[0]); lk(pw.outputs[0], mx.inputs[0]); lk(tr.outputs[0], mx.inputs[1]); lk(em.outputs[0], mx.inputs[2])
    lk(mx.outputs[0], out.inputs["Surface"])
    try: m.surface_render_method = "BLENDED"
    except Exception:
        try: m.blend_method = "BLEND"
        except Exception: pass
    m.use_backface_culling = False
    return m

def key_visibility(o, ranges, visible_in_ranges):
    def put(f, vis):
        o.hide_render = not vis; o.hide_viewport = not vis
        o.keyframe_insert("hide_render", frame=f); o.keyframe_insert("hide_viewport", frame=f)
    put(1, not visible_in_ranges)
    for a, b in ranges:
        put(a, visible_in_ranges); put(b, not visible_in_ranges)

def fx_xray(root, ranges):
    gm = xray_mat(); G = coll("SS_FX")
    for o in body_meshes(root):
        g = D.objects.get("XR_" + o.name)
        if g is None:
            g = o.copy(); g.name = "XR_" + o.name; G.objects.link(g); g.animation_data_clear()
        if len(g.material_slots) == 0: g.data.materials.append(None)
        for sl in g.material_slots: sl.link = "OBJECT"; sl.material = gm
        key_visibility(g, ranges, True); key_visibility(o, ranges, False)
    for o in inside_objects(root):
        key_visibility(o, ranges, True)

def _arc_table(fn, total, n=2000):
    xs = [total * i / n for i in range(n + 1)]; pts = [(x, fn(x)) for x in xs]; acc = [0.0]
    for i in range(1, len(pts)):
        acc.append(acc[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
    def at(s):
        s = max(0.0, min(s, acc[-1]))
        lo, hi = 0, len(acc) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if acc[mid] < s: lo = mid
            else: hi = mid
        t = 0 if acc[hi] == acc[lo] else (s - acc[lo]) / (acc[hi] - acc[lo])
        return (pts[lo][0] + (pts[hi][0] - pts[lo][0]) * t, pts[lo][1] + (pts[hi][1] - pts[lo][1]) * t)
    return at

def fx_slither(root, f0, f1, flip=False, travel_k=0.85):
    """Long body follows an S-shaped path (Curve modifier) while it moves forward. Returns info dict or None."""
    meshes = body_meshes(root)
    if not meshes: return None
    vl = bpy.context.view_layer; vl.update()
    mn, mx = bbox_world(meshes)
    if (mx.y - mn.y) > (mx.x - mn.x): root.rotation_euler.z += math.pi / 2
    if flip: root.rotation_euler.z += math.pi
    vl.update(); mn, mx = bbox_world(meshes)
    ctr = (mn + mx) / 2; root.location.x -= ctr.x; root.location.y -= ctr.y
    vl.update(); mn, mx = bbox_world(meshes)
    L = max(mx.x - mn.x, 0.05); travel = travel_k * L; A = 0.045 * L; lam = 0.55 * L; margin = 0.1 * L
    total = L + travel + 2 * margin; x0 = mn.x - margin
    def yfun(x): return A * min(1.0, x / (margin + 0.3 * L)) * math.sin(2 * math.pi * x / lam)
    cu = D.curves.get("SS_PATH") or D.curves.new("SS_PATH", "CURVE"); cu.dimensions = "3D"; cu.splines.clear()
    for a, v in (("twist_mode", "Z_UP"), ("use_path", True), ("use_stretch", False), ("use_deform_bounds", False)):
        try: setattr(cu, a, v)
        except Exception: pass
    n = 90; sp = cu.splines.new("BEZIER"); sp.bezier_points.add(n - 1)
    for i, bp in enumerate(sp.bezier_points):
        x = total * i / (n - 1); bp.co = (x, yfun(x), 0.0); bp.handle_left_type = bp.handle_right_type = "AUTO"
    path = D.objects.get("SS_PATH") or D.objects.new("SS_PATH", cu)
    if path.name not in coll("SS_FX").objects: coll("SS_FX").objects.link(path)
    path.location = (x0, 0, 0); path.hide_render = True
    try: path.hide_set(True)          # eye-hide only: the Curve modifier still needs it evaluated
    except Exception: pass
    targets = meshes + [o for o in inside_objects(root) if o.type == "MESH"]
    for o in targets:
        md = o.modifiers.get("SS_Slither") or o.modifiers.new("SS_Slither", "CURVE")
        md.object = path; md.deform_axis = "POS_X"
    base_x = root.location.x
    root.keyframe_insert("location", index=0, frame=f0)
    root.location.x = base_x + travel; root.keyframe_insert("location", index=0, frame=f1)
    root.location.x = base_x
    for fc in fcurves(root):
        if fc.data_path == "location":
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    # self-check: does the body really move along the path? if not, flip the bounds option and test again
    sc = bpy.context.scene; keep = sc.frame_current
    def moved():
        sc.frame_set(f0); a, _ = bbox_world(meshes, True); sc.frame_set(f1); b, _ = bbox_world(meshes, True)
        return (b.x - a.x) if a and b else 0.0
    ok = moved() > 0.4 * travel
    if not ok:
        try: cu.use_deform_bounds = not cu.use_deform_bounds; ok = moved() > 0.4 * travel
        except Exception: pass
    if not ok:                                         # fallback: plain forward glide, no path bending
        for o in targets:
            md = o.modifiers.get("SS_Slither")
            if md: o.modifiers.remove(md)
    sc.frame_set(keep)
    at = _arc_table(yfun, total) if ok else (lambda s_: (s_, 0.0))
    return {"path": path, "x0": x0, "L": L, "travel": travel, "margin": margin, "at": at, "ok": ok,
            "zmid": (mn.z + mx.z) / 2, "h": mx.z - mn.z, "f0": f0, "f1": f1}

def slither_point(info, t, along=0.97):
    """World point on the body (0 = tail, 1 = head) at progress t (0..1)."""
    s = info["margin"] + along * info["L"] + info["travel"] * t
    x, y = info["at"](s)
    return (info["x0"] + x, y, info["zmid"])

def place_prop_by_path(proot, info):
    """Put the first prop right beside the path where the head starts, so the body rubs along it."""
    bpy.context.view_layer.update()
    pm = [o for o in proot.children_recursive if o.type == "MESH"]
    if not pm: return
    mn, mx = bbox_world(pm)
    half_y = (mx.y - mn.y) / 2; ctr = (mn + mx) / 2
    s = info["margin"] + info["L"] * 1.02
    x, y = info["at"](s)
    thick = max(info["h"], 0.005)
    tx, ty = info["x0"] + x + (mx.x - mn.x) * 0.25, y + 0.045 * info["L"] + 0.6 * thick + half_y
    proot.location.x += tx - ctr.x; proot.location.y += ty - ctr.y; proot.location.z += -mn.z

def ghost_target(info):
    g = D.objects.get("SS_GHOST") or D.objects.new("SS_GHOST", None)
    if g.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(g)
    sx, sy = info["at"](info["margin"] + info["L"] * 0.5)
    g.location = (info["x0"] + sx, sy, info["zmid"])
    return g

def oldskin_mat():
    return principled_mat("SS_OldSkin", (0.8, 0.76, 0.64), rough=0.45, alpha=0.6, transmission=0.25)

def fx_shed(root, info):
    """Old skin = inflated, slightly open-fronted copy that stays where the snake started; the body crawls out of it."""
    import numpy as np
    sroot = D.objects.get("ROOT_OLDSKIN") or D.objects.new("ROOT_OLDSKIN", None)
    if sroot.name not in coll("SS_FX").objects: coll("SS_FX").objects.link(sroot)
    sc = bpy.context.scene; keep = sc.frame_current; sc.frame_set(1); bpy.context.view_layer.update()
    sroot.matrix_world = root.matrix_world.copy()
    gm = oldskin_mat(); thick = max(info["h"], 0.002)
    for o in body_meshes(root):
        nm = "OLD_" + o.name
        if nm in D.objects: continue
        sh = o.copy(); sh.data = o.data.copy(); sh.name = nm; sh.animation_data_clear()
        coll("SS_FX").objects.link(sh)
        sh.parent = sroot; sh.matrix_parent_inverse = o.matrix_parent_inverse.copy()
        for md in list(sh.modifiers): sh.modifiers.remove(md)
        nv = len(sh.data.vertices)
        if nv:
            co = np.empty(nv * 3, dtype=np.float32); sh.data.vertices.foreach_get("co", co); co = co.reshape(-1, 3)
            M = np.array(o.matrix_world); wx = co @ M[0, :3] + M[0, 3]
            cut = wx.max() - 0.04 * (wx.max() - wx.min())
            vg = sh.vertex_groups.new(name="keep"); vg.add([int(i) for i in np.nonzero(wx < cut)[0]], 1.0, "REPLACE")
            mk = sh.modifiers.new("Open", "MASK"); mk.vertex_group = "keep"
        dp = sh.modifiers.new("Inflate", "DISPLACE"); dp.strength = 0.07 * thick; dp.mid_level = 0.0
        if info.get("ok"):
            cv = sh.modifiers.new("Path", "CURVE"); cv.object = info["path"]; cv.deform_axis = "POS_X"
        if len(sh.material_slots) == 0: sh.data.materials.append(None)
        for sl in sh.material_slots: sl.link = "OBJECT"; sl.material = gm
    sc.frame_set(keep)

def polish(cams, cam_size, hero, punch_frames):
    """Zack-style finish: cool rim light behind the subject + subtle handheld drift + snap zoom on chosen cuts."""
    p = S()
    if not D.objects.get("SS_RIM"):
        ld = D.lights.new("SS_RIM", "AREA"); ld.energy = 120.0 * (cam_size + 0.3) ** 2; ld.color = (0.65, 0.78, 1.0); ld.size = 0.6 * cam_size + 0.2
        o = D.objects.new("SS_RIM", ld); coll("SS_LIGHTS").objects.link(o)
        o.location = (hero.location.x - 1.1 * cam_size, hero.location.y + 1.4 * cam_size, hero.location.z + 0.9 * cam_size)
        tr = o.constraints.new("TRACK_TO"); tr.target = hero; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
    if p.handheld:
        for c in cams:
            if "ss_lt" in c: cam_noise(c, 0.004 * cam_size, 28, phase=17.0 + 31.0 * int(c["ss_lt"]))   # same noise on every camera of a take = no seam
            else: cam_noise(c, 0.004 * cam_size, 28)
    for cam, f0 in punch_frames: fx_punch(cam, f0)

# ---------------- LONG TAKE (v2.25): Zack science style - one camera that never cuts, only 1-2 hard cuts per video ----------------
# Every shot keeps its own camera object (editor, checks and shot-list keep working), but all cameras of a "take" ride ONE
# smooth path: at the frame where shot k ends and shot k+1 begins, both cameras are in exactly the same place, looking at
# the same point with the same lens -> the cut is invisible. The path goes through each shot's own framing (its middle),
# so every sentence still gets its picture; the camera glides between them.
LT_SCIENCE_KITS = ("touch_pain", "sleep_pain", "transfusion")

def _lt_w(cam, f):
    """How much a per-shot edit may move this camera at frame f: 1 in the middle of the shot, 0 at a joint with the next
    / previous shot of the same take (so an edit never breaks the seamless joint)."""
    if "ss_lt" not in cam: return 1.0
    a, b = float(cam["ss_lt_f0"]), float(cam["ss_lt_f1"]); r = max(3.0, (b - a) * 0.22)
    wa = 1.0 if not cam.get("ss_lt_in") else (f - a) / r
    wb = 1.0 if not cam.get("ss_lt_out") else (b - f) / r
    return max(0.0, min(1.0, wa, wb))

def _cam_pose(s, cam, f):
    s.frame_set(f)
    M = cam.matrix_world; pos = M.translation.copy()
    tr = next((c.target for c in cam.constraints if c.type in ("TRACK_TO", "DAMPED_TRACK") and c.target and c.influence > 0.5), None)
    if tr is not None: aim = tr.matrix_world.translation.copy()
    else:
        from mathutils import Vector
        aim = pos + (M.to_3x3() @ Vector((0, 0, -1))) * max(0.3, cam.data.dof.focus_distance or 2.0)
    return pos, aim, float(cam.data.lens)

def _hermite(ts, ps, t):
    """Smooth curve through (ts[i], ps[i]) - floats or Vectors. Catmull-Rom tangents for uneven times."""
    n = len(ts)
    if n == 1 or t <= ts[0]: return ps[0]
    if t >= ts[-1]: return ps[-1]
    k = max(i for i in range(n - 1) if ts[i] <= t)
    def m(i):
        if i == 0: return (ps[1] - ps[0]) / (ts[1] - ts[0])
        if i == n - 1: return (ps[-1] - ps[-2]) / (ts[-1] - ts[-2])
        return (ps[i + 1] - ps[i - 1]) / (ts[i + 1] - ts[i - 1])
    h = ts[k + 1] - ts[k]; u = (t - ts[k]) / h; u2, u3 = u * u, u * u * u
    return (2 * u3 - 3 * u2 + 1) * ps[k] + (u3 - 2 * u2 + u) * h * m(k) + (-2 * u3 + 3 * u2) * ps[k + 1] + (u3 - u2) * h * m(k + 1)

def lt_segments(plan, shots, sf, grp):
    """Which shots ride one camera. A hard cut happens: at the first shot, when the kind of shot changes (person hook ->
    inside the skin), on {take:new}, at a ready story kit, and once in the middle of a take longer than ~16 s."""
    if not plan.get("long_take"): return []
    kit = (plan.get("hook") or {}).get("type", "")
    segs, cur = [], []
    for i in range(len(shots)):
        g = grp[i]
        ok = g in ("skin", "norm") or (g == "hook" and kit in LT_SCIENCE_KITS)
        new = (not cur) or g != grp[cur[-1]] or shots[i].get("newtake") or not ok
        if new and cur: segs.append(cur); cur = []
        if ok: cur.append(i)
        elif cur: segs.append(cur); cur = []
    if cur: segs.append(cur)
    out = []
    for sg in segs:
        dur = (sf[sg[-1]][1] - sf[sg[0]][0]) / 30.0
        if dur > 16.0 and len(sg) >= 6:                       # Zack: ~2 cuts in 30 s, so one extra cut in a long take
            mid_t = (sf[sg[0]][0] + sf[sg[-1]][1]) / 2.0
            j = min(range(2, len(sg) - 2), key=lambda q: abs(sf[sg[q]][0] - mid_t) - (12 if any(x in ("xray", "flash", "zoomin") for x in sf[sg[q]][2]) else 0))
            out += [sg[:j], sg[j:]]
        else: out.append(sg)
    return [sg for sg in out if len(sg) >= 2]

def lt_stitch(s, seg, sid, sf, cams, ends, dive=None):
    """Re-animate the cameras of one take along a single smooth path. ends[i] = last frame of shot i."""
    from mathutils import Vector
    anchors = []                                                 # (frame, pos, aim, lens)
    for n_, i in enumerate(seg):
        cam = cams[i]; f0, f1 = sf[i][0], ends[i]
        mid = (f0 + f1) // 2
        a0, am, a1 = _cam_pose(s, cam, f0), _cam_pose(s, cam, mid), _cam_pose(s, cam, f1)
        lens_moves = abs(a1[2] - a0[2]) > 0.25 * min(a0[2], a1[2])
        if n_ == 0:
            if dive is not None: anchors.append((f0, dive[0], dive[1], a0[2] * 0.8))
            else: anchors.append((f0, *a0))
        elif lens_moves: anchors.append((f0 + 1, *a0))
        if (f1 - f0) > 72 and not lens_moves:                    # long shot: keep its own slow move
            anchors.append((f0 + (f1 - f0) // 4, *_cam_pose(s, cam, f0 + (f1 - f0) // 4)))
            anchors.append((f1 - (f1 - f0) // 4, *_cam_pose(s, cam, f1 - (f1 - f0) // 4)))
        elif not (n_ == 0 and dive is None and (f1 - f0) < 24): anchors.append((mid, *am))
        if n_ == len(seg) - 1 or lens_moves: anchors.append((f1, *a1))
    anchors.sort(key=lambda a: a[0]); clean = []
    for a in anchors:
        if clean and a[0] - clean[-1][0] < 4: clean[-1] = a
        else: clean.append(a)
    ts = [float(a[0]) for a in clean]; P = [a[1] for a in clean]; A = [a[2] for a in clean]; Ls = [a[3] for a in clean]
    for k_, i in enumerate(seg):
        cam = cams[i]; f0, f1 = sf[i][0], ends[i]
        shakes = []                                              # keep "shake" FX that was on this camera
        for fc in fcurves(cam):
            if fc.data_path == "location":
                for md in fc.modifiers:
                    if md.type == "NOISE" and md.use_restricted_range:
                        shakes.append((fc.array_index, md.strength, md.scale, md.frame_start, md.frame_end, md.blend_in, md.blend_out))
        o_t = next((c.target for c in cam.constraints if c.type == "COPY_LOCATION" and c.target), None)
        cam["ss_lt_focus"] = bool(o_t is not None and o_t.name.startswith(("SS_FOCUS", "SS_GHOST")))
        cam.animation_data_clear(); cam.constraints.clear()
        if cam.data.animation_data: cam.data.animation_data_clear()
        aim = D.objects.get("SS_AIM_%02d" % (i + 1)) or D.objects.new("SS_AIM_%02d" % (i + 1), None)
        if aim.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(aim)
        aim.animation_data_clear(); aim.empty_display_size = 0.05
        cl = cam.constraints.new("COPY_LOCATION"); cl.target = aim; cl.use_offset = True
        tr = cam.constraints.new("TRACK_TO"); tr.target = aim; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
        cam.data.dof.use_dof = True; cam.data.dof.focus_object = aim
        frs = list(range(f0, f1 + 1, 2))
        if frs[-1] != f1: frs.append(f1)
        lo, hi = max(1, f0 - 2), f1 + 2                          # one key either side: the joint frames match exactly
        frs = sorted(set([lo] + frs + [hi]))
        for f in frs:
            p_, a_ = _hermite(ts, P, f), _hermite(ts, A, f)
            aim.location = a_; aim.keyframe_insert("location", frame=f)
            cam.location = p_ - a_; cam.keyframe_insert("location", frame=f)
            cam.data.lens = max(12.0, float(_hermite(ts, Ls, f))); cam.data.keyframe_insert("lens", frame=f)
        set_interp(cam, "LINEAR"); set_interp(aim, "LINEAR"); set_interp(cam.data, "LINEAR")
        for ax, st_, sc_, fa, fb, bi, bo in shakes:
            fc = next((c for c in fcurves(cam) if c.data_path == "location" and c.array_index == ax), None)
            if fc:
                md = fc.modifiers.new("NOISE"); md.strength, md.scale = st_, sc_
                md.use_restricted_range = True; md.frame_start, md.frame_end, md.blend_in, md.blend_out = fa, fb, bi, bo
        cam["ss_lt"] = sid; cam["ss_lt_f0"] = f0; cam["ss_lt_f1"] = f1
        cam["ss_lt_in"] = k_ > 0; cam["ss_lt_out"] = k_ < len(seg) - 1
    return len(clean)

def long_take(s, plan, shots, sf, cams, grp):
    """Returns the set of shot indices that start WITHOUT a visible cut (inside a take)."""
    segs = lt_segments(plan, shots, sf, grp)
    if not segs: return set(), []
    ends = [(sf[i + 1][0] - 1) if i + 1 < len(sf) else sf[i][1] for i in range(len(sf))]
    inner = set(); info = []
    for sid, seg in enumerate(segs):
        dive = None
        if grp[seg[0]] == "skin" and SKIN.get("ready") and seg[0] > 0 and grp[seg[0] - 1] == "hook":   # after the zoom into the finger: start on the skin surface, glide down into the cut
            from mathutils import Vector
            sx, zt = SKIN["sx"], SKIN["zt"]
            dive = (Vector((sx + 0.35, -0.55, zt + 2.6)), Vector((sx, 0.6, zt)))
        try:
            n = lt_stitch(s, seg, sid, sf, cams, ends, dive)
            inner.update(seg[1:]); info.append((seg[0] + 1, seg[-1] + 1, n))
        except Exception as e: print("long take failed", seg, e); traceback.print_exc()
    if SKIN.get("ready"):                                        # never let the path dip behind the cut face of the skin block
        for i in inner | {sg[0] for sg in segs}:
            if grp[i] != "skin": continue
            aim = D.objects.get("SS_AIM_%02d" % (i + 1)); cam = cams[i]
            fa = {c.array_index: c for c in fcurves(aim) if c.data_path == "location"}
            fc = {c.array_index: c for c in fcurves(cam) if c.data_path == "location"}
            if 1 in fa and 1 in fc and 2 in fa and 2 in fc:
                for kc, ka, kz, kaz in zip(fc[1].keyframe_points, fa[1].keyframe_points, fc[2].keyframe_points, fa[2].keyframe_points):
                    wy = kc.co[1] + ka.co[1]; wz = kz.co[1] + kaz.co[1]
                    if wy > -0.45 and wz < SKIN["zt"] + 0.35: kc.co[1] = -0.45 - ka.co[1]
                fc[1].update()
    return inner, info

# --------------------------------------------------------------------------------------
# 6) AUTO CHECK (bina AI "screenshot dekhna"): har shot ke 3 frame check + auto fix
# --------------------------------------------------------------------------------------

def _lt_group(cam):
    """All cameras riding the same long take (a fix on one must move all of them, or the path breaks)."""
    if cam is None or "ss_lt" not in cam: return [cam]
    return [o for o in D.objects if o.type == "CAMERA" and o.get("ss_lt") == cam["ss_lt"]]

def _scale_cam(cam, k, local=False):
    """Move the camera closer (k<1) / farther (k>1) from what it looks at. Long take: an automatic fix moves the whole take
    (the path stays smooth); a hand edit from the editor (local=True) moves only the middle of that one shot."""
    for c in ([cam] if local else _lt_group(cam)):
        for fc in fcurves(c):
            if fc.data_path != "location": continue
            for kp in fc.keyframe_points:
                kk = 1.0 + (k - 1.0) * (_lt_w(c, kp.co[0]) if local else 1.0)
                kp.co[1] *= kk; kp.handle_left[1] *= kk; kp.handle_right[1] *= kk

def _raise_cam(cam, dz, local=False):
    for c in ([cam] if local else _lt_group(cam)):
        for fc in fcurves(c):
            if fc.data_path == "location" and fc.array_index == 2:
                for kp in fc.keyframe_points:
                    d_ = dz * (_lt_w(c, kp.co[0]) if local else 1.0)
                    kp.co[1] += d_; kp.handle_left[1] += d_; kp.handle_right[1] += d_

def _visible_twins(objs):
    """During x-ray shots the real mesh is hidden and its XR_ copy is shown: measure whatever is visible."""
    out = []
    for o in objs:
        if o.hide_viewport:
            tw = D.objects.get("XR_" + o.name)
            if tw is not None and not tw.hide_viewport: out.append(tw)
        else:
            out.append(o)
    return out

def _sample_points(objs, n=500):
    import numpy as np
    dg = bpy.context.evaluated_depsgraph_get(); chunks = []
    for o in objs:
        oe = o.evaluated_get(dg); me = getattr(oe, "data", None)
        if me is None or not hasattr(me, "vertices") or len(me.vertices) == 0: continue
        nv = len(me.vertices); co = np.empty(nv * 3, dtype=np.float32); me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)[::max(1, nv // n)]
        M = np.array(oe.matrix_world, dtype=np.float64)
        chunks.append(co @ M[:3, :3].T + M[:3, 3])
    return np.concatenate(chunks) if chunks else None

def _blocked(scene, cp, pts, hero_objs):
    """Ray from camera to the hero: is something else (building, prop, wall) in the way? FX/ground are ignored."""
    import numpy as np
    from mathutils import Vector
    dg = bpy.context.evaluated_depsgraph_get()
    hero_names = {o.name for o in hero_objs} | {"XR_" + o.name for o in hero_objs}
    tgt = Vector(np.median(pts, axis=0).tolist()); orig = Vector(cp)
    d = tgt - orig; dist = d.length
    if dist < 1e-4: return False
    d.normalize(); travelled = 0.0
    for _ in range(12):
        hit, loc, nrm, idx, ob, mat = scene.ray_cast(dg, orig, d, distance=dist - travelled - 1e-3)
        if not hit or ob is None: return False
        n = ob.name
        if n in hero_names or n.startswith(("SS_FX", "SS_GROUND", "OLD_", "SS_FOG", "SS_SPACE_Atmo", "SS_SPACE_Corona")) or ob.get("ss_inside") or ob.get("ss_glow"):
            step = (loc - orig).length + 1e-3; orig = loc + d * 1e-3; travelled += step
            if n in hero_names: return False                  # reached the hero first: clear view
            continue
        return True
    return False

def auto_check(fix=True, passes=3):
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector
    s = bpy.context.scene; p = S()
    root = D.objects.get(p.hero_root) if p.hero_root else None
    objs = body_meshes(root) + [o for o in D.objects if o.name.startswith("OLD_") and o.type == "MESH"]
    ground = D.objects.get("SS_GROUND"); gz = ground.matrix_world.translation.z if ground else -1e9
    markers = sorted([m for m in s.timeline_markers], key=lambda m: m.frame)
    thin = max(p.cam_size / 6.0, 0.005)
    keep = s.frame_current; log = []; nfix = 0; issues = []
    for pas in range(passes):
        issues = []
        for i, m in enumerate(markers):
            cam = m.camera
            if cam is None: issues.append((m.name, "camera nahi laga", None, None)); continue
            f_end = markers[i + 1].frame - 1 if i + 1 < len(markers) else s.frame_end
            for fr in (m.frame + 2, (m.frame + f_end) // 2, max(m.frame, f_end - 1)):
                s.frame_set(fr)
                cp = cam.matrix_world.translation
                if cp.z < gz + 0.2 * thin and not cam.get("ss_under"):      # cut-away kits really film under the surface
                    issues.append((m.name, "f%d camera zameen ke neeche" % fr, cam, "low")); break
                ctgt = next((cn.target for cn in cam.constraints if cn.type == "COPY_LOCATION" and cn.target), None)
                if ctgt is not None and ctgt.name.startswith(("SS_FOCUS", "SS_GHOST")): continue
                if cam.get("ss_lt_focus") or cam.get("ss_pov"): continue     # POV = the camera IS his eyes
                vis = _visible_twins(objs)
                pts = _sample_points(vis) if vis else None
                if pts is None or not len(pts): continue
                import numpy as np
                dmin = float(np.min(np.linalg.norm(pts - np.array(cp), axis=1)))
                if _blocked(s, cp, pts, objs):
                    issues.append((m.name, "f%d hero ke aage deewar/building aa rahi hai" % fr, cam, "blocked")); break
                if dmin < 0.6 * thin:
                    issues.append((m.name, "f%d camera hero ke andar/bahut paas" % fr, cam, "inside")); break
                pr = [world_to_camera_view(s, cam, Vector(q)) for q in pts[::max(1, len(pts) // 300)]]
                front = [q for q in pr if q.z > 0]
                if not front:
                    issues.append((m.name, "f%d hero camera ke peeche" % fr, cam, "behind")); break
                inside = [q for q in front if 0 <= q.x <= 1 and 0 <= q.y <= 1]
                if not inside:
                    issues.append((m.name, "f%d hero frame se bahar" % fr, cam, "far")); break
                area = (max(q.x for q in inside) - min(q.x for q in inside)) * (max(q.y for q in inside) - min(q.y for q in inside))
                if area < 0.02 and len(inside) > 0.9 * len(front) and not any(c_.get("ss_wide_ok") for c_ in _lt_group(cam)):
                    issues.append((m.name, "f%d hero bahut chhota (%.0f%%)" % (fr, area * 100), cam, "far")); break
                if ground and float(pts[:, 2].min()) < gz - 0.3 * thin and "SS_Slither" not in objs[0].modifiers:
                    issues.append((m.name, "f%d hero zameen mein dhansa" % fr, None, "sunk")); break
        if pas == 0: log += ["- %s: %s" % (a, b) for a, b, c, d in issues]
        if not issues or not fix: break
        done = set()
        for name, msg, cam, kind in issues:
            if cam is not None and cam.name in done: continue
            if cam is not None: done.update(c_.name for c_ in _lt_group(cam))
            if kind == "far": _scale_cam(cam, 0.72); nfix += 1
            elif kind == "inside": _scale_cam(cam, 1.5); nfix += 1
            elif kind == "blocked": _scale_cam(cam, 0.65); nfix += 1
            elif kind == "behind": _scale_cam(cam, -1.0); nfix += 1
            elif kind == "low": _raise_cam(cam, 0.6 * thin); nfix += 1
            elif kind == "sunk" and root:
                pts = _sample_points(_visible_twins(objs)); root.location.z += (gz - float(pts[:, 2].min())); nfix += 1
    s.frame_set(keep)
    plan = current_plan() or {}
    for sh in plan.get("shots", []):
        d = float(sh.get("end", 0)) - float(sh.get("start", 0))
        if d < 0.9 or d > 3.5: log.append("- shot %.1fs: %.1fs lamba (Zack style ~1-3s)" % (float(sh.get("start", 0)), d))
    for im in D.images:
        if im.source == "FILE" and not im.packed_file and im.filepath and not os.path.exists(bpy.path.abspath(im.filepath)):
            log.append("- texture missing: " + im.filepath)
    left = ["- %s: %s" % (a, b) for a, b, c, d in issues] if fix else []
    txt = ("AUTO CHECK\nMile: %d  |  Auto-fix kiye: %d  |  Bache: %d\n\nMile the:\n%s\n\nAbhi bhi bache:\n%s\n"
           % (len(log), nfix, len(left), "\n".join(log) or "- kuch nahi, sab theek", "\n".join(left) or "- kuch nahi"))
    text_block("SS_CHECK", txt)
    return len(log), nfix, len(left)

# ---------------- DEEP CHECK: render every shot, look at the pixels, find weak frames and fix them ----------------
_SS_CHECKING = [False]

def _chk_render(s, fr, path, pct=25):
    """Small EEVEE still of one frame (final look: lights, compositor) -> numpy RGB (H, W, 3) in 0..1."""
    import numpy as np
    r = s.render; s.frame_set(fr)
    r.filepath = path
    bpy.ops.render.render(write_still=True, scene=s.name)
    im = bpy.data.images.load(path, check_existing=False)
    w, h = im.size; a = np.empty(w * h * 4, dtype=np.float32); im.pixels.foreach_get(a)
    D.images.remove(im)
    return a.reshape(h, w, 4)[::-1, :, :3]

def _chk_metrics(img):
    import numpy as np
    y = img[..., 0] * 0.2126 + img[..., 1] * 0.7152 + img[..., 2] * 0.0722
    h, w = y.shape
    lap = np.abs(4 * y[1:-1, 1:-1] - y[:-2, 1:-1] - y[2:, 1:-1] - y[1:-1, :-2] - y[1:-1, 2:])
    hh, ww = lap.shape; c = lap[hh // 4: 3 * hh // 4, ww // 4: 3 * ww // 4]
    edge = np.concatenate([lap[: hh // 6].ravel(), lap[-hh // 6:].ravel()])
    return dict(mean=float(y.mean()), std=float(y.std()), clip=float((y > 0.97).mean()), black=float((y < 0.02).mean()),
                sharp_c=float(c.mean()), sharp_e=float(edge.mean() + 1e-6), y=y)

def _chk_subject(cam):
    tr = next((c.target for c in cam.constraints if c.type in ("TRACK_TO", "DAMPED_TRACK") and c.target), None)
    return tr or cam.data.dof.focus_object

def _top(o):
    while o is not None and o.parent is not None: o = o.parent
    return o

def _chk_fill_light(cam, f0, f1, dist):
    nm = "SS_CHK_Fill_" + cam.name[-2:]
    lo = D.objects.get(nm)
    if lo is None:
        ld = D.lights.new(nm, "AREA"); ld.size = max(0.3, dist * 0.6); ld.color = (1.0, 0.95, 0.9)
        lo = D.objects.new(nm, ld); coll("SS_LIGHTS").objects.link(lo); lo.parent = cam; lo.location = (0.0, 0.15 * dist, 0.0)
    lo.data.energy = lo.data.energy * 1.8 if lo.data.energy > 1 else 35.0 * dist * dist
    key_visibility(lo, [(f0, f1 + 1)], True)
    return lo

def _chk_exposure(s, f0, f1, delta):
    vs = s.view_settings
    def val(f):
        fc = next((c for c in fcurves(s) if c.data_path == "view_settings.exposure"), None)
        return fc.evaluate(f) if fc else vs.exposure
    a, b = f0 + 6, max(f0 + 7, f1 - 1)
    pre, post = val(a - 1), val(b + 1)
    for f, v in ((a - 1, pre), (a, val(a) + delta), (b, val(b) + delta), (b + 1, post)):
        vs.exposure = v; s.keyframe_insert("view_settings.exposure", frame=f)

def _chk_push(cam, f0, f1, k=0.85):
    """Static shot: add a slow push-in over the shot (camera offset scales towards its target)."""
    fc = {c.array_index: c for c in fcurves(cam) if c.data_path == "location"}
    if not fc or "ss_lt" in cam: return              # a long take is never static
    for i in range(3):
        kps = [kp for kp in fc[i].keyframe_points if f0 - 1 <= kp.co.x <= f1 + 1] if i in fc else []
        if len(kps) >= 2: kps[-1].co.y *= k; kps[-1].handle_left.y *= k; kps[-1].handle_right.y *= k
        if i in fc: fc[i].update()

def _vision_review(path):
    """Optional: if a free local vision model runs in Ollama (llava / moondream / llama3.2-vision), ask it to grade the frame."""
    import base64
    try:
        tags = http_json("http://localhost:11434/api/tags")
        mdl = next((m["name"] for m in tags.get("models", []) if re.search(r"llava|moondream|vision|bakllava|minicpm-v|gemma3", m["name"])), None)
        if not mdl: return None
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        body = json.dumps({"model": mdl, "stream": False, "images": [b64], "prompt":
                           "You review frames of a 3D animated YouTube Short in the style of Zack D Films. Score this frame 1-10 and list "
                           "its 3 biggest visual problems in under 40 words (lighting, framing, clarity, character pose, background)."}).encode()
        req = urllib.request.Request("http://localhost:11434/api/generate", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as r: return json.loads(r.read().decode()).get("response", "").strip()
    except Exception:
        return None

def deep_check(fix=True, passes=2, pct=25):
    """Every shot: render 3 frames at low res and look at them. Finds black/dark/blown-out frames, wrong focus,
    flat empty frames, frozen shots, and things standing between the camera and the subject. Fixes them, re-checks,
    writes SS_CHECK_DEEP + a contact sheet of every shot in <project>/check/."""
    import numpy as np
    s = bpy.context.scene; r = s.render
    keep = dict(pct=r.resolution_percentage, path=r.filepath, mt=getattr(r.image_settings, "media_type", None),
                ff=r.image_settings.file_format, frame=s.frame_current, seq=r.use_sequencer)
    d = os.path.join(project_dir(), "check"); os.makedirs(d, exist_ok=True)
    mk = sorted([m for m in s.timeline_markers if m.camera], key=lambda m: m.frame)
    shots = [(m.frame, (mk[k + 1].frame - 1) if k + 1 < len(mk) else s.frame_end, m.camera) for k, m in enumerate(mk)]
    _SS_CHECKING[0] = True
    report = {}; fixes = 0; todo = list(range(len(shots))); thumbs = {}
    try:
        try: r.image_settings.media_type = "IMAGE"
        except Exception: pass
        r.image_settings.file_format = "PNG"; r.resolution_percentage = pct; r.use_sequencer = False
        for pas in range(passes):
            again = []; lt_done = set()
            for i in todo:
                f0, f1, cam = shots[i]; s.camera = cam; probs = []
                frs = [int(f0 + (f1 - f0) * t) for t in (0.15, 0.5, 0.85)]
                ms = []
                for j, fr in enumerate(frs):
                    p = os.path.join(d, "shot%02d_%d.png" % (i + 1, j)); ms.append(_chk_metrics(_chk_render(s, fr, p, pct)))
                    if j == 1: thumbs[i] = p
                mid = ms[1]
                sub = _chk_subject(cam); dist = 1.0
                if sub is not None:
                    s.frame_set(frs[1]); cp = cam.matrix_world.translation; tp = sub.matrix_world.translation
                    dist = max(0.05, (tp - cp).length)
                if min(m["mean"] for m in ms) < 0.06 or max(m["black"] for m in ms) > 0.6:
                    probs.append("kaala / bahut andhera frame")
                    if fix: _chk_fill_light(cam, f0, f1, dist); fixes += 1
                elif mid["mean"] < 0.14 and mid["std"] < 0.09:              # dark AND flat (a lit subject on black space is fine)
                    probs.append("andhera (%.0f%%)" % (mid["mean"] * 100))
                    if fix: _chk_fill_light(cam, f0, f1, dist); fixes += 1
                if mid["clip"] > 0.12:
                    probs.append("zyada roshni, white jal gaya (%.0f%%)" % (mid["clip"] * 100))
                    if fix: _chk_exposure(s, f0, f1, -0.6); fixes += 1
                if mid["std"] < 0.035:
                    probs.append("saada / khaali frame, kuch dikh nahi raha")
                    if fix and sub is not None and cam.get("ss_lt", -1) not in lt_done:
                        _scale_cam(cam, 0.75); fixes += 1
                        if "ss_lt" in cam: lt_done.add(cam["ss_lt"])
                fo_ = cam.data.dof.focus_object; fd_ = (fo_.matrix_world.translation - cam.matrix_world.translation).length if fo_ else cam.data.dof.focus_distance
                off_focus = sub is not None and abs(fd_ - dist) > 0.25 * dist
                if mid["sharp_c"] < 0.55 * mid["sharp_e"] and cam.data.dof.use_dof and off_focus:
                    probs.append("focus galat: beech dhundla, kinare sharp")
                    if fix:
                        if sub is not None and cam.data.dof.focus_object is not sub: cam.data.dof.focus_object = sub
                        else: cam.data.dof.aperture_fstop = min(16.0, cam.data.dof.aperture_fstop * 2)
                        fixes += 1
                motion = float(np.mean(np.abs(ms[0]["y"] - ms[2]["y"])))
                if motion < 0.006 and (f1 - f0) > 20:
                    probs.append("shot ruka hua hai, kuch hil nahi raha")
                    if fix: _chk_push(cam, f0, f1); fixes += 1
                if sub is not None:                                        # something standing in front of the subject?
                    s.frame_set(frs[1]); dg = bpy.context.evaluated_depsgraph_get()
                    cp = cam.matrix_world.translation; tp = sub.matrix_world.translation; v = tp - cp
                    hit, loc, nrm, idx, ob, mw = s.ray_cast(dg, cp, v.normalized(), distance=v.length)
                    def _see_through(o_):
                        for ms_ in o_.material_slots:
                            m_ = ms_.material
                            if m_ and m_.node_tree:
                                b_ = next((n for n in m_.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
                                if b_ and b_.inputs["Alpha"].default_value < 0.9: return True
                        return False
                    def _encloses(o_, p_):
                        bb_ = [o_.matrix_world @ __import__("mathutils").Vector(c) for c in o_.bound_box]
                        return all(min(q[i] for q in bb_) <= p_[i] <= max(q[i] for q in bb_) for i in range(3))
                    if hit and (loc - cp).length < 0.8 * v.length and _top(ob) is not _top(sub) and not ob.name.startswith(("SS_GROUND", "SS_VESSEL", "SS_SKIN", "SS_FOG", "SS_FX")) and not ob.get("ss_glow") \
                            and not _see_through(ob) and not _encloses(ob, tp):
                        sz = max(ob.dimensions) if ob.dimensions else 0
                        probs.append("'%s' subject ke aage aa raha hai" % ob.name)
                        if fix:
                            if sz < 1.5 and not ob.children: key_visibility(ob, [(1, f0), (f1 + 1, s.frame_end + 2)], True)
                            elif cam.get("ss_lt", -1) not in lt_done:
                                _raise_cam(cam, max(0.5, 0.45 * v.length))      # look over it (moving closer can end up inside it)
                                if "ss_lt" in cam: lt_done.add(cam["ss_lt"])
                            fixes += 1
                if (f1 - f0) / max(1, s.render.fps) > 3.6: probs.append("shot lamba hai (%.1fs) - Zack style 1-3s" % ((f1 - f0) / s.render.fps))
                vr = _vision_review(thumbs[i]) if pas == 0 else None
                score = max(1, 10 - 2 * len([x for x in probs if "lamba" not in x]))
                old = report.get(i)
                report[i] = dict(cam=cam.name, f0=f0, f1=f1, probs=old["probs"] if old else probs, left=probs, score=old["score"] if old else score,
                                 after=score, ai=vr or (old or {}).get("ai"), fixed=(old or {}).get("fixed", 0) + (1 if (fix and probs) else 0))
                if fix and [x for x in probs if "lamba" not in x]: again.append(i)
            todo = again
            if not todo or not fix: break
        try:                                                            # contact sheet: one frame per shot
            ims = [thumbs[i] for i in sorted(thumbs)]
            if ims:
                tiles = []
                for p in ims:
                    im = D.images.load(p, check_existing=False); w, h = im.size
                    a = np.empty(w * h * 4, dtype=np.float32); im.pixels.foreach_get(a); D.images.remove(im); tiles.append(a.reshape(h, w, 4))
                h, w = tiles[0].shape[:2]; cols = 6; rows = (len(tiles) + cols - 1) // cols
                sheet = np.zeros((rows * h, cols * w, 4), dtype=np.float32); sheet[..., 3] = 1
                for k, t in enumerate(tiles):
                    rr, cc = rows - 1 - k // cols, k % cols
                    if t.shape[:2] == (h, w): sheet[rr * h:(rr + 1) * h, cc * w:(cc + 1) * w] = t
                out = D.images.new("SS_CheckSheet", cols * w, rows * h, alpha=True); out.pixels.foreach_set(sheet.ravel())
                out.filepath_raw = os.path.join(d, "ALL_SHOTS.png"); out.file_format = "PNG"; out.save(); D.images.remove(out)
        except Exception as e: print("sheet failed", e)
    finally:
        _SS_CHECKING[0] = False
        if keep["mt"]:
            try: r.image_settings.media_type = keep["mt"]
            except Exception: pass
        r.image_settings.file_format = keep["ff"]; r.resolution_percentage = keep["pct"]; r.filepath = keep["path"]; r.use_sequencer = keep["seq"]
        s.frame_set(keep["frame"])
        try: s.camera = shots[0][2]
        except Exception: pass
    lines = ["DEEP CHECK - har shot render karke dekha (3 frame/shot)", "Fix kiye: %d" % fixes,
             "Saare shots ek saath: %s" % os.path.join(d, "ALL_SHOTS.png"), ""]
    weak = 0
    for i in sorted(report):
        R_ = report[i]; bad = [x for x in R_["left"] if "lamba" not in x]; weak += 1 if bad else 0
        lines.append("Shot %02d (%.1fs) %s  score %d/10%s" % (i + 1, (R_["f0"] - 1) / s.render.fps, R_["cam"], R_["score"],
                     ("  -> fix ke baad %d/10" % R_["after"]) if R_["fixed"] else ""))
        for x in R_["probs"]: lines.append("    - " + x + ("" if (x in R_["left"] or "lamba" in x) else "   [theek kiya]"))
        if R_.get("ai"): lines.append("    AI ki raay: " + R_["ai"].replace("\n", " ")[:300])
    text_block("SS_CHECK_DEEP", "\n".join(lines))
    return len(report), fixes, weak

# ---------------- CHARACTER CHECK: every frame -> face acting, hands, clothes; fixes what it can and says OK ----------------
EMO_RULES = [   # (words in the line / fx, emotion, shape keys that must be active, minimum value)
    (r"\b(pain|hurt|burn\w*|shak\w*|fever|grab\w*|ouch|sting\w*|ache|cramp|bleed\w*|stab\w*|wince)\b|pain|grab|ouch", "pain",
     ("browDown", "eyeSquint", "mouthStretch"), 0.35),
    (r"\b(flip\w*|danger\w*|scar\w*|fall\w*|crash\w*|shock\w*|panic\w*|wrong)\b|danger", "fear", ("eyeWide", "browInnerUp", "jawOpen"), 0.3),
    (r"\b(push\w*|pull\w*|hard|lift\w*|strain\w*|squeez\w*)\b|pull|lift", "effort", ("browDown", "mouthPress"), 0.3),
]

def _actor_parts():
    out = []
    for arm in [o for o in D.objects if o.type == "ARMATURE"]:
        kids = [c for c in arm.children_recursive if c.type == "MESH"]
        body = next((c for c in kids if c.data.shape_keys and any(k.name.startswith("eyeBlink") for k in c.data.shape_keys.key_blocks)), None)
        if body is None: continue
        clothes = [c for c in kids if c is not body and re.search(r"suit|shirt|cloth|pants|jeans|dress|shoe", c.name.lower())]
        out.append((arm, body, clothes))
    return out

def _visible(s, cam, p):
    from bpy_extras.object_utils import world_to_camera_view
    q = world_to_camera_view(s, cam, p)
    return q.z > 0 and 0.03 <= q.x <= 0.97 and 0.03 <= q.y <= 0.97

def _skey_fc(body, name):
    return next((c for c in fcurves(body.data.shape_keys) if c.data_path == 'key_blocks["%s"].value' % name), None)

def _skey_val(body, name, f):
    c = _skey_fc(body, name)
    if c is not None: return c.evaluate(f)
    kb = body.data.shape_keys.key_blocks.get(name); return kb.value if kb else 0.0

def _skey_pair(body, base):
    kb = body.data.shape_keys.key_blocks
    return [n for n in (base, base + "Left", base + "Right") if n in kb]

def _set_key(body, name, f, v):
    kb = body.data.shape_keys.key_blocks[name]; kb.value = v; kb.keyframe_insert("value", frame=int(f))

def _mask_covered_skin(body, clothes):
    """Hide the body skin that sits under clothes (MakeHuman 'delete group' idea), so skin can never poke through."""
    import numpy as np
    from mathutils.bvhtree import BVHTree
    if not clothes or body.modifiers.get("SS_UnderClothes"): return 0
    sc = bpy.context.scene; keep = sc.frame_current; sc.frame_set(1); dg = bpy.context.evaluated_depsgraph_get()
    trees = []
    for c in clothes:
        ev = c.evaluated_get(dg); me = ev.to_mesh()
        trees.append(BVHTree.FromPolygons([ev.matrix_world @ v.co for v in me.vertices], [tuple(p.vertices) for p in me.polygons]))
        ev.to_mesh_clear()
    evb = body.evaluated_get(dg); mb = evb.to_mesh(); Mw = evb.matrix_world
    covered = []
    keep_g = {g.index for g in body.vertex_groups if re.search(r"head|neck|jaw|eye|lip|tongue|teeth|nose|ear|cheek|brow|hand|finger|thumb|index|middle|ring|pinky", g.name.lower())}
    for v in mb.vertices:
        if any(g.group in keep_g and g.weight > 0.25 for g in body.data.vertices[v.index].groups if v.index < len(body.data.vertices)): continue   # never hide face / hands
        p = Mw @ v.co
        for t in trees:
            loc, nrm, idx, d = t.find_nearest(p, 0.035)
            if loc is not None and ((p - loc).dot(nrm) < 0 or d < 0.012): covered.append(v.index); break
    evb.to_mesh_clear(); sc.frame_set(keep)
    if len(covered) < 50: return 0
    vg = body.vertex_groups.get("SS_covered") or body.vertex_groups.new(name="SS_covered")
    vg.add(covered, 1.0, "REPLACE")
    md = body.modifiers.new("SS_UnderClothes", "MASK"); md.vertex_group = "SS_covered"; md.invert_vertex_group = True
    return len(covered)

def _rigid_bvh(o, cache):
    from mathutils.bvhtree import BVHTree
    if o.name in cache: return cache[o.name]
    me = o.data; t = BVHTree.FromPolygons([v.co for v in me.vertices], [tuple(p.vertices) for p in me.polygons]) if me.polygons else None
    cache[o.name] = t; return t

def character_check(fix=True, only=None):
    """Every frame of every shot where the character is on screen:
       FACE  - expression matches the line (pain / fear / effort), face never frozen, blinks at least every ~4 s
       HANDS - hands don't pass through props (bed, bike, rail...), IK hands really reach what they hold, free hands not frozen
       CLOTHES - skin under the clothes is masked so it can't poke through; clothes vs props checked per frame
    Fixes what it can, re-checks, and writes SS_CHECK_CHAR with OK / not OK per shot."""
    import numpy as np
    s = bpy.context.scene; fps = s.render.fps
    actors = _actor_parts()
    if not actors: text_block("SS_CHECK_CHAR", "CHARACTER CHECK\nKoi character nahi mila - check ki zaroorat nahi.\n\nRESULT: OK"); return 0, 0, 0
    mk = sorted([m for m in s.timeline_markers if m.camera], key=lambda m: m.frame)
    shots = [(m.frame, (mk[k + 1].frame - 1) if k + 1 < len(mk) else s.frame_end, m.camera, m.name) for k, m in enumerate(mk)]
    plan = current_plan() or {}; pshots = plan.get("shots", [])
    def line_for(f):
        for sh in pshots:
            if int(round(float(sh.get("start", 0)) * fps)) + 1 <= f < int(round(float(sh.get("end", 0)) * fps)) + 1:
                return TAG_RE.sub("", sh.get("narration") or "") + " " + " ".join(sh.get("fx") or [])
        return ""
    keep = s.frame_current; fixes = 0; rep = []; bad_total = 0; bad_shots = []
    for arm, body, clothes in actors:
        n_mask = _mask_covered_skin(body, clothes) if (fix and only is None) else 0
        if n_mask: fixes += 1; rep.append("Kapde: %d skin points kapdon ke neeche chhupaye (skin bahar nahi niklegi)" % n_mask)
        bm = _bone_map(arm); headb = bm.get("head")
        hand_vg = [g.index for g in body.vertex_groups if re.match(r"(hand|index|middle|ring|pinky|thumb)_", g.name)]
        hverts = [v.index for v in body.data.vertices if any(g.group in hand_vg and g.weight > 0.5 for g in v.groups)][::25]
        mine = set(arm.children_recursive)
        props = [o for o in D.objects if o.type == "MESH" and o not in mine and not o.name.startswith(("SS_FX", "SS_VESSEL", "SS_GROUND", "SS_W_Grass", "SS_W_Path", "SS_H_Floor", "SS_H_Wall", "SS_H_Ceil", "SS_W_CoM", "SS_W_Balance", "SS_W_Contact", "SS_W_Arrow", "SS_CHK"))
                 and o.data.polygons and len(o.data.vertices) < 60000 and max(o.dimensions) < 6]
        mask = body.modifiers.get("SS_UnderClothes")
        if mask: mask.show_viewport = False                          # keep vertex indices stable while we sample the hands
        bvh = {}
        ikh = {}
        for side in ("l", "r"):
            fb = bm.get("forearm" + side)
            c = next((c for c in arm.pose.bones[fb].constraints if c.type == "IK" and c.target), None) if fb else None
            if c: ikh[side] = c.target
        reach = {sd: (arm.pose.bones[bm["upperarm" + sd]].length + arm.pose.bones[bm["forearm" + sd]].length) * arm.matrix_world.to_scale()[0]
                 for sd in ("l", "r") if "upperarm" + sd in bm and "forearm" + sd in bm}
        for f0, f1, cam, nm in shots:
            if only is not None and nm not in only: continue
            if cam.hide_render: continue
            face_on = hands_on = 0; pen = {}; miss = 0; hpos = []
            for f in range(f0, f1 + 1):                                  # EVERY frame
                s.frame_set(f)
                hp = arm.matrix_world @ arm.pose.bones[headb].head if headb else None
                fv = hp is not None and _visible(s, cam, hp) and (cam.matrix_world.translation - hp).length < 6
                face_on += fv
                hb = [arm.matrix_world @ arm.pose.bones[bm["hand" + sd]].head for sd in ("l", "r") if "hand" + sd in bm]
                hv = any(_visible(s, cam, p) for p in hb) and min((cam.matrix_world.translation - p).length for p in hb) < 6
                hands_on += hv
                if not hv: continue
                hpos.append(np.array([list(p - (arm.matrix_world @ arm.pose.bones[bm["pelvis"]].head if "pelvis" in bm else hb[0])) for p in hb]).ravel())
                for sd, tgt in ikh.items():
                    if sd in reach and (tgt.matrix_world.translation - arm.matrix_world @ arm.pose.bones[bm["upperarm" + sd]].head).length > reach[sd] * 1.01: miss += 1
                if f % 2 and hverts and props and any(o.visible_get() for o in props):                          # hand vs props (every 2nd frame: the mesh eval is the slow part)
                    dg = bpy.context.evaluated_depsgraph_get(); ev = body.evaluated_get(dg); me = ev.to_mesh()
                    pts = [ev.matrix_world @ me.vertices[i].co for i in hverts if i < len(me.vertices)]; ev.to_mesh_clear()
                    lo = np.min(pts, axis=0) if pts else None; hi = np.max(pts, axis=0) if pts else None
                    for o in props:
                        if min(abs(v) for v in o.matrix_world.to_scale()) < 1e-4: continue     # hidden by scale 0 (e.g. the 4 m umbrella before its shot)
                        bb = [o.matrix_world @ __import__("mathutils").Vector(c) for c in o.bound_box]
                        bmn = np.min(bb, axis=0); bmx = np.max(bb, axis=0)
                        if np.any(hi < bmn - 0.02) or np.any(lo > bmx + 0.02): continue
                        t = _rigid_bvh(o, bvh)
                        if t is None: continue
                        inv = o.matrix_world.inverted_safe()
                        for p in pts:
                            loc, nrm, idx, d = t.find_nearest(inv @ p, 0.05)
                            if loc is not None and (inv @ p - loc).dot(nrm) < 0 and d > 0.006:
                                pen[o.name] = max(pen.get(o.name, 0), d * o.matrix_world.to_scale()[0])
            n = f1 - f0 + 1; probs = []
            # ---- FACE
            if face_on > 0.4 * n and body.data.shape_keys:
                txt = line_for(f0).lower()
                want = next(((emo, keys, mv) for rx, emo, keys, mv in EMO_RULES if re.search(rx, txt)), None)
                fr_ = list(range(f0, f1 + 1, 2))
                if want:
                    emo, keys, mv = want
                    have = max(max(_skey_val(body, k_, f) for k_ in sum((_skey_pair(body, k) for k in keys), [])) for f in fr_) if any(_skey_pair(body, k) for k in keys) else 1
                    if have < mv:
                        probs.append("chehra: '%s' expression chahiye tha, nahi hai" % emo)
                        if fix:
                            for k in keys:
                                for kn in _skey_pair(body, k):
                                    v0 = _skey_val(body, kn, f0)
                                    _set_key(body, kn, f0, v0); _set_key(body, kn, f0 + 5, mv + 0.25); _set_key(body, kn, f1 - 3, mv + 0.2); _set_key(body, kn, f1 + 1, v0)
                            fixes += 1
                exprs = [kb.name for kb in body.data.shape_keys.key_blocks[1:] if re.match(r"(brow|eye|mouth|jaw|cheek|nose)", kb.name)]
                var = sum(abs(_skey_val(body, k, fr_[j + 1]) - _skey_val(body, k, fr_[j])) for k in exprs for j in range(len(fr_) - 1))
                if var < 0.08 and n > 40:
                    probs.append("chehra: poore shot me jama hua (koi hal-chal nahi)")
                    if fix:
                        for k in ("browInnerUp", "mouthPress", "eyeSquint", "browDown"):
                            for kn in _skey_pair(body, k):
                                c = _skey_fc(body, kn)
                                if c is None: _set_key(body, kn, f0, _skey_val(body, kn, f0)); c = _skey_fc(body, kn)
                                md = c.modifiers.new("NOISE"); md.strength = 0.16; md.scale = 9 + len(kn) % 5; md.phase = (f0 + len(kn)) % 50
                                md.use_restricted_range = True; md.frame_start = f0; md.frame_end = f1; md.blend_in = 3; md.blend_out = 3
                        fixes += 1
                bl = _skey_pair(body, "eyeBlink")
                if bl and not re.search(r"sleep|asleep|eyes closed", txt + " " + line_for(f0)):
                    if n > 3 * fps and not any(_skey_val(body, bl[0], f) > 0.7 for f in range(f0, f1 + 1)):
                        probs.append("chehra: %0.1fs tak palak nahi jhapki" % (n / fps))
                        if fix:
                            for fb_ in range(f0 + 20, f1 - 6, int(3.2 * fps)):
                                for kn in bl:
                                    v = _skey_val(body, kn, fb_)
                                    _set_key(body, kn, fb_, v); _set_key(body, kn, fb_ + 3, 1.0); _set_key(body, kn, fb_ + 6, v)
                            fixes += 1
            # ---- HANDS
            if hands_on > 0.3 * n:
                for o_, d in pen.items():
                    probs.append("haath '%s' ke andar ghus raha (%.0f mm)" % (o_, d * 1000))
                    if fix:
                        for sd, tgt in ikh.items():                   # lift the IK hand off the surface
                            tgt.location.z += (d + 0.008) / max(1e-6, tgt.matrix_world.to_scale()[2]); fixes += 1
                if miss > 0.2 * n:
                    probs.append("haath pakadne wali cheez tak nahi pahunch raha")
                    if fix and HOOK.get("type") == "wheelie":
                        try: _wheelie_reach(arm, HOOK.get("segs", [])); fixes += 1
                        except Exception as e: print("reach", e)
                if len(hpos) > 30 and not ikh:
                    mv_ = float(np.max(np.ptp(np.array(hpos), axis=0)))
                    if mv_ < 0.01: probs.append("haath poore shot me bilkul ruke hue")
            # ---- CLOTHES
            if clothes and not body.modifiers.get("SS_UnderClothes"): probs.append("kapde: skin bahar nikal sakti hai (mask nahi laga)")
            if probs: bad_total += 1; bad_shots.append(nm)
            rep.append("%s (%.1fs-%.1fs): %s" % (nm, (f0 - 1) / fps, f1 / fps, "OK" if not probs else "; ".join(probs)))
        if mask: mask.show_viewport = True
    s.frame_set(keep)
    if fix and fixes and bad_shots:                                   # second look, only at the shots we touched
        n2, f2, left = character_check(fix=False, only=set(bad_shots))
        body_txt = bpy.data.texts.get("SS_CHECK_CHAR").as_string() if bpy.data.texts.get("SS_CHECK_CHAR") else ""
        txt = ("CHARACTER CHECK (har frame: chehra, haath, kapde)\nFix kiye: %d\n\nPehli baar mila:\n%s\n\nFix ke baad dobara check:\n%s"
               % (fixes, "\n".join("  " + r for r in rep), body_txt.split("\n", 2)[-1] if body_txt else ""))
        text_block("SS_CHECK_CHAR", txt + ("\n\nRESULT: OK - saare shots theek" if left == 0 else "\n\nRESULT: %d shot(s) me abhi bhi dikkat" % left))
        return len(shots), fixes, left
    text_block("SS_CHECK_CHAR", "CHARACTER CHECK (har frame)\n" + "\n".join("  " + r for r in rep) +
               ("\n\nRESULT: OK - saare shots theek" if bad_total == 0 else "\n\nRESULT: %d shot(s) me dikkat" % bad_total))
    return len(shots), fixes, bad_total

def full_check(fix=True):
    """Frames (light/focus/framing/motion) + character (face/hands/clothes, every frame). One verdict: OK or what's left."""
    dn, dfix, dweak = deep_check(fix=fix)
    try: cn, cfix, cleft = character_check(fix=fix)
    except Exception as e: print("character check failed", e); traceback.print_exc(); cn = cfix = 0; cleft = -1
    ok = dweak == 0 and cleft == 0
    a = bpy.data.texts.get("SS_CHECK_DEEP"); b = bpy.data.texts.get("SS_CHECK_CHAR")
    text_block("SS_CHECK_ALL", ("FINAL: OK - har shot aur har frame check ho gaya, sab theek\n\n" if ok else
                                "FINAL: NOT OK - %d shot(s) frames me, %s character me abhi bhi dikkat (neeche dekho)\n\n"
                                % (dweak, cleft if cleft >= 0 else "?")) + (a.as_string() if a else "") + "\n\n" + (b.as_string() if b else ""))
    return ok, dfix + cfix, dweak + max(0, cleft)

class SS_OT_deep_check(bpy.types.Operator):
    bl_idname = "ss.deep_check"; bl_label = "Poora check: har frame + har shot"
    bl_description = ("Har frame: chehre ka expression, palak, haath (ghusna/pahunchna/ruka), kapde se skin bahar. Har shot render: andhera, "
                      "jala hua, focus, khaali frame, ruka shot, aage aati cheez. Khud theek karke dobara check karta hai, phir OK / NOT OK batata hai")
    def execute(self, ctx):
        main = next((x for x in D.scenes if x.name != "SS_EDIT"), ctx.scene); w = ctx.window; prev = w.scene; w.scene = main
        try: ok, fx, weak = full_check(fix=True)
        finally: w.scene = prev
        if bpy.data.filepath: bpy.ops.wm.save_mainfile()
        bpy.ops.ss.open_text(name="SS_CHECK_ALL")
        set_status(("CHECK OK - sab theek (%d fix kiye)" % fx) if ok else ("CHECK: %d fix kiye, %d jagah abhi bhi dikkat - SS_CHECK_ALL dekho" % (fx, weak)))
        return {"FINISHED"}

class SS_OT_check(bpy.types.Operator):
    bl_idname = "ss.check"; bl_label = "Auto check + fix"
    bl_description = "Har shot ke 3 frame check: camera andar/zameen ke neeche/hero chhota/peeche - aur khud theek karta hai"
    def execute(self, ctx):
        found, fixed, left = auto_check(fix=S().auto_fix)
        if bpy.data.filepath: bpy.ops.wm.save_mainfile()
        set_status("Check: %d mile, %d fix, %d bache. SS_CHECK dekho." % (found, fixed, left)); return {"FINISHED"}

# --------------------------------------------------------------------------------------
# 7) BUILD SCENE from plan + downloaded assets (+ FX + polish + check)
# --------------------------------------------------------------------------------------

CAPTION_FONTS = [r"C:\Windows\Fonts\seguibl.ttf", r"C:\Windows\Fonts\arialbd.ttf",
                 "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf"]

def _caption_chunks(text, n=3):
    w = [x for x in TAG_RE.sub("", text).split() if x]
    out, i = [], 0
    while i < len(w):
        k = n if len(w) - i != n + 1 else 2           # never leave a single word alone
        out.append(" ".join(w[i:i + k])); i += k
    return out

def _new_text_strip(strips, name, ch, f0, n):
    try: return strips.new_effect(name=name, type="TEXT", channel=ch, frame_start=f0, length=n)
    except TypeError: return strips.new_effect(name=name, type="TEXT", channel=ch, frame_start=f0, frame_end=f0 + n)

def _set(o, names, val):
    for a in names:
        if hasattr(o, a):
            try: setattr(o, a, val); return True
            except Exception: pass
    return False

def block_captions(main, shots_frames, texts, frames):
    """Edit scene SS_EDIT = 3D scene + Zack-style word captions (2-3 words, white bold, dark shadow, lower third) + sound."""
    ed = D.scenes.get("SS_EDIT") or D.scenes.new("SS_EDIT")
    R, r = main.render, ed.render
    for a in ("resolution_x", "resolution_y", "resolution_percentage", "fps", "fps_base", "filepath"):
        setattr(r, a, getattr(R, a))
    try: r.image_settings.media_type = "VIDEO"
    except Exception: pass
    r.image_settings.file_format = "FFMPEG"
    for a in ("format", "codec", "constant_rate_factor", "audio_codec", "audio_channels", "audio_bitrate"):
        try: setattr(r.ffmpeg, a, getattr(R.ffmpeg, a))
        except Exception: pass
    ed.frame_start, ed.frame_end = 1, frames
    r.use_sequencer = True
    sed = ed.sequence_editor_create(); strips = sed.strips if hasattr(sed, "strips") else sed.sequences
    for st in list(strips): strips.remove(st)
    sc = strips.new_scene("SHOTS_3D", main, 4, 1)          # not "SS_": block_sound clears SS_ strips
    _set(sc, ["frame_final_duration"], frames)
    font = None
    for fp in CAPTION_FONTS:
        if os.path.exists(fp):
            try: font = D.fonts.load(fp, check_existing=True); break
            except Exception: pass
    k = 0
    for (f0, f1), txt in zip(shots_frames, texts):
        chunks = _caption_chunks(txt)
        if not chunks: continue
        wts = [len(c) + 2 for c in chunks]; tot = float(sum(wts)); cur = f0
        for j, (c, wv) in enumerate(zip(chunks, wts)):
            n = max(4, int(round((f1 - f0 + 1) * wv / tot))) if j < len(chunks) - 1 else max(4, f1 + 1 - cur)
            t = _new_text_strip(strips, "CAP_%03d" % k, 5, cur, n); k += 1; cur += n
            t.text = c
            _set(t, ["font_size"], 54)
            _set(t, ["color"], (1, 1, 1, 1))
            _set(t, ["use_bold"], True)
            _set(t, ["use_shadow"], True); _set(t, ["shadow_color"], (0, 0, 0, 0.85))
            _set(t, ["shadow_blur"], 0.6); _set(t, ["shadow_offset"], 0.03)
            _set(t, ["use_outline"], True); _set(t, ["outline_color"], (0, 0, 0, 0.9)); _set(t, ["outline_width"], 0.06)
            _set(t, ["location"], (0.5, 0.22))
            _set(t, ["anchor_x", "align_x"], "CENTER"); _set(t, ["anchor_y", "align_y"], "CENTER")
            _set(t, ["alignment_x"], "CENTER"); _set(t, ["wrap_width"], 0.9)
            if font: _set(t, ["font"], font)
    return ed

def flash_cut(scene, f, strength=2.2):
    """Zack white-flash transition: exposure spike on the cut frame."""
    vs = scene.view_settings
    if not any(fc.data_path == "view_settings.exposure" for fc in fcurves(scene)):
        vs.exposure = 0.0; scene.keyframe_insert("view_settings.exposure", frame=1)
    for fr, v in ((f - 1, 0.0), (f, strength), (f + 5, 0.0)):
        vs.exposure = v; scene.keyframe_insert("view_settings.exposure", frame=max(1, fr))
    vs.exposure = 0.0

def align_long_axis_x(root):
    """Turn the subject so its longest horizontal side runs along X, then centre it on the origin (keeps it on the ground)."""
    ms = body_meshes(root)
    if not ms: return
    bpy.context.view_layer.update(); mn, mx = bbox_world(ms)
    if (mx.y - mn.y) > (mx.x - mn.x) * 1.15:
        root.rotation_euler.z += math.pi / 2
        bpy.context.view_layer.update(); mn, mx = bbox_world(ms)
    root.location.x -= (mn.x + mx.x) / 2; root.location.y -= (mn.y + mx.y) / 2

def find_part(root, words):
    """World point of a named part (object or material name contains a word), on the camera side (-y)."""
    import numpy as np
    pts = []
    for o in body_meshes(root):
        me = o.data; nv = len(me.vertices)
        if not nv: continue
        co = np.empty(nv * 3, dtype=np.float32); me.vertices.foreach_get("co", co); co = co.reshape(-1, 3)
        if any(w in o.name.lower() for w in words):
            sel = co
        else:
            idx = [i for i, sl in enumerate(o.material_slots) if sl.material and any(w in sl.material.name.lower() for w in words)]
            if not idx or not len(me.polygons): continue
            mi = np.empty(len(me.polygons), dtype=np.int32); me.polygons.foreach_get("material_index", mi)
            ls = np.empty(len(me.polygons), dtype=np.int32); me.polygons.foreach_get("loop_start", ls)
            lt = np.empty(len(me.polygons), dtype=np.int32); me.polygons.foreach_get("loop_total", lt)
            lv = np.empty(len(me.loops), dtype=np.int32); me.loops.foreach_get("vertex_index", lv)
            keep = np.isin(mi, idx)
            if not keep.any(): continue
            vids = np.unique(np.concatenate([lv[s:s + t] for s, t in zip(ls[keep], lt[keep])]))
            sel = co[vids]
        M = np.array(o.matrix_world, dtype=np.float64); pts.append(sel @ M[:3, :3].T + M[:3, 3])
    if not pts: return None
    P = np.concatenate(pts); cx, cy = P[:, 0].mean(), P[:, 1].mean()
    side = P[(P[:, 1] < cy) & (P[:, 0] > cx)]
    if len(side) < 10: side = P[P[:, 1] < cy] if (P[:, 1] < cy).sum() >= 10 else P
    xs = side[:, 0]; h, e = np.histogram(xs, bins=24); k = int(h.argmax()); xc = (e[k] + e[k + 1]) / 2
    near = side[np.abs(xs - xc) < (xs.max() - xs.min()) * 0.12 + 1e-6]      # densest cluster = the actual wheel
    if len(near) < 10: near = side
    c = near.mean(axis=0)
    return (float(c[0]), float(np.percentile(near[:, 1], 10)), float(c[2]))

def view3d_override():
    wm = bpy.context.window_manager
    for w in wm.windows:
        for a in w.screen.areas:
            if a.type == "VIEW_3D":
                for r in a.regions:
                    if r.type == "WINDOW": return dict(window=w, screen=w.screen, area=a, region=r)
    if wm.windows: return dict(window=wm.windows[0], screen=wm.windows[0].screen)
    return {}

def run_ui(fn, *a):
    ov = view3d_override()
    if ov and hasattr(bpy.context, "temp_override"):
        with bpy.context.temp_override(**ov): return fn(*a)
    return fn(*a)

# ---------------- GLOW FX (v2.25): glowing particles (pus / germs / energy) + glowing arrows (pressure / force), any scene ----------------
GLOW_COLORS = {"pus": (1.0, 0.86, 0.18), "germ": (0.45, 1.0, 0.2), "bacteria": (0.45, 1.0, 0.2), "energy": (0.55, 0.8, 1.0),
               "electr": (0.55, 0.8, 1.0), "heat": (1.0, 0.45, 0.1), "oxygen": (0.4, 0.75, 1.0), "sugar": (1.0, 0.95, 0.7)}

def _glow_mat(name, col, strength):
    m = principled_mat(name, col, rough=0.4, emit=col, emit_strength=strength)
    return m

def _arrow3d_mesh(name="SS_Arrow3D"):
    """Fat arrow (shaft + head) in the XZ plane pointing +Z, 0.12 thick, rounded - reads from any angle."""
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    bm = bmesh.new()
    pts = [(-0.11, -0.5), (0.11, -0.5), (0.11, 0.12), (0.27, 0.12), (0.0, 0.5), (-0.27, 0.12), (-0.11, 0.12)]
    vs = [bm.verts.new((x, -0.06, z)) for x, z in pts]; f = bm.faces.new(vs)
    ex = bmesh.ops.extrude_face_region(bm, geom=[f]); vv = [e for e in ex["geom"] if isinstance(e, bmesh.types.BMVert)]
    bmesh.ops.translate(bm, verts=vv, vec=(0, 0.12, 0)); bm.normal_update()
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    return me

def _fx_words_color(text):
    low = (text or "").lower()
    return next((c for k, c in GLOW_COLORS.items() if k in low), (1.0, 0.9, 0.3))

def fx_glowdots(f0, f1, c, s, cam=None, text=""):
    """A cloud of small glowing blobs that pop in one after another, drift and pulse (pus, germs, energy, molecules)."""
    from mathutils import Vector
    col = _fx_words_color(text); m = _glow_mat("SS_GlowDot_%d" % f0, col, 2.6)      # low enough that the colour still reads
    F = coll("SS_FX"); rnd = random.Random(f0 * 7 + 3); n = 70; R = 0.45 * s
    me = _icosphere_mesh("SS_ico2", 2).copy(); me.name = "SS_GlowDotMe_%d" % f0; me.materials.clear(); me.materials.append(m)
    for p_ in me.polygons: p_.use_smooth = True
    for k in range(n):
        o = D.objects.new("SS_FX_GlowDot_%d_%02d" % (f0, k), me); F.objects.link(o)
        d = Vector((rnd.gauss(0, 1), rnd.gauss(0, 1), rnd.gauss(0, 1))).normalized() * (R * rnd.random() ** 0.5)
        base = Vector(c) + d; r = s * rnd.uniform(0.012, 0.03)
        t = int(f0 + (f1 - f0) * 0.6 * k / n)
        o.location = base; o.keyframe_insert("location", frame=f0)
        o.location = base + Vector((rnd.uniform(-1, 1), rnd.uniform(-1, 1), rnd.uniform(0, 1.2))) * 0.12 * s; o.keyframe_insert("location", frame=f1)
        o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=max(1, t))
        o.scale = (r * 1.35,) * 3; o.keyframe_insert("scale", frame=t + 4)
        for q in range(t + 10, f1, 14):
            o.scale = (r * (1.0 if (q // 14 + k) % 2 else 1.25),) * 3; o.keyframe_insert("scale", frame=q)
        o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=f1 + 6)
    ld, lo = _light("SS_FX_GlowDotLight_%d" % f0, "POINT", c, col, 0.3 * s)
    ld.energy = 0; ld.keyframe_insert("energy", frame=max(1, f0 - 1)); ld.energy = 60.0 * max(s, 0.1) ** 2
    ld.keyframe_insert("energy", frame=f0 + 10); ld.keyframe_insert("energy", frame=f1); ld.energy = 0; ld.keyframe_insert("energy", frame=f1 + 6)
    return n

def fx_arrows(f0, f1, c, s, cam=None, text=""):
    """Glowing 3D arrows around the point: pointing IN (pressure / squeeze / force), OUT (expand / swell / explode)
    or UP (rise / pushed out / to the surface). They face the camera of the shot and pump in and out."""
    from mathutils import Vector, Matrix
    low = (text or "").lower()
    mode = "up" if re.search(r"\b(up|upward|rises?|surface|out of|pushe?s? .*out|lift)", low) else \
           "out" if re.search(r"\b(expand|swell|explod|outward|spread|burst|grow)", low) else "in"
    m = _glow_mat("SS_GlowArrow", (0.8, 0.92, 1.0), 5.0); me = _arrow3d_mesh()
    if not me.materials: me.materials.append(m)
    C_ = Vector(c); F = coll("SS_FX")
    view = Vector((0, -1, 0)); up_w = Vector((0, 0, 1))
    if cam is not None:
        sc = bpy.context.scene; keep = sc.frame_current; sc.frame_set((f0 + f1) // 2)
        view = (C_ - cam.matrix_world.translation).normalized(); sc.frame_set(keep)
    side = view.cross(up_w)
    if side.length < 1e-3: side = Vector((1, 0, 0))
    side.normalize(); up = side.cross(view).normalized()
    n = 4 if mode != "up" else 3; L = 0.22 * s; ring = 0.7 * s
    for k in range(n):
        if mode == "up":
            off = side * ((k - (n - 1) / 2) * 0.45 * s) - up * 0.45 * s; dirv = up
        else:
            a = 2 * math.pi * k / n + math.pi / 4; radial = side * math.cos(a) + up * math.sin(a)
            off = radial * ring; dirv = -radial if mode == "in" else radial
        o = D.objects.new("SS_FX_Arrow_%d_%d" % (f0, k), me); F.objects.link(o)
        zx = dirv.normalized(); yx = view.normalized(); xx = yx.cross(zx).normalized(); yx = zx.cross(xx).normalized()
        o.matrix_world = Matrix.Translation(C_ + off) @ Matrix((xx, yx, zx)).transposed().to_4x4() @ Matrix.Scale(L, 4)
        rest = o.location.copy(); push = zx * 0.18 * s
        key_visibility(o, [(f0, f1 + 1)], True)
        for q in range(f0, f1 + 1, 16):
            o.location = rest - push * 0.5; o.keyframe_insert("location", frame=q)
            o.location = rest + push * 0.5; o.keyframe_insert("location", frame=min(f1, q + 11))
        sc_ = o.scale.copy(); o.scale = (0, 0, 0); o.keyframe_insert("scale", frame=f0); o.scale = sc_; o.keyframe_insert("scale", frame=f0 + 5)
    return n

GEN_FX = {"glowdots": fx_glowdots, "arrows": fx_arrows}
for _k, _w in (("glowdots", ["pus", "glowing particles", "particles", "molecul", "atoms", "germs", "bacteria", "energy"]),
               ("arrows", ["pressure", "force", "pushes", "pushing", "pulls", "pulled", "squeezes"])):
    FX_WORDS[_k] = _w
    if _k not in FX_LIST: FX_LIST.append(_k)

# ---------------- MOOD (v2.25): colour grade + fog + light tint actually put on the scene ----------------
MOODS = {   # lift, gamma, gain (RGB), saturation, vignette, fog (per camera distance), fog colour, sun scale, sun tint, world scale
    "night":   dict(lift=(0.96, 1.0, 1.05), gamma=(0.94, 1.02, 1.07), gain=(0.80, 0.97, 1.08), sat=0.9, vig=0.62, fog=0.55,
                    fog_col=(0.45, 0.68, 0.78), sun=0.25, sun_col=(0.55, 0.72, 1.0), world=0.35),
    "warm":    dict(lift=(1.02, 0.99, 0.96), gamma=(1.05, 1.0, 0.93), gain=(1.08, 1.0, 0.84), sat=1.06, vig=0.7, fog=0.16,
                    fog_col=(1.0, 0.82, 0.62), sun=1.0, sun_col=(1.0, 0.82, 0.6), world=0.8),
    "science": dict(lift=(0.98, 1.0, 1.03), gamma=(1.0, 1.0, 1.02), gain=(1.0, 1.01, 1.04), sat=1.12, vig=0.85, fog=0.0,
                    fog_col=(1, 1, 1), sun=1.0, sun_col=None, world=1.0),
    "day":     dict(lift=(0.97, 0.965, 0.99), gamma=(1.0, 1.0, 1.02), gain=(1.06, 1.02, 0.95), sat=1.38, vig=0.78, fog=0.0,
                    fog_col=(0.85, 0.9, 1.0), sun=1.0, sun_col=None, world=1.0),
}
NIGHT_RX = r"\b(night|midnight|moon|dark|darkness|fog|teal|torch|flashlight|creepy|ghost)\b"
WARM_RX = r"\b(warm|lamp|candle|indoor|bedroom|kitchen|living room|fireplace|cozy|evening light)\b"

def mood_for(plan, env):
    if plan.get("mood") in MOODS: return plan["mood"], "script"
    if env in ("skin_section", "blood_vessel", "dark_studio"): return "science", "env"
    if env == "city_night": return "night", "env"
    if env == "indoor_room": return "warm", "env"
    try: sp, _ = load_screenplay(plan)
    except Exception: sp = []
    txt = " ".join((d.get("light") or "") for d in sp) + " " + " ".join(sh.get("narration", "") for sh in plan.get("shots", []))
    n_ = len(re.findall(NIGHT_RX, txt, re.I)); w_ = len(re.findall(WARM_RX, txt, re.I))
    if n_ >= 2 and n_ >= w_: return "night", "shot-list"
    if w_ >= 2: return "warm", "shot-list"
    return "day", "default"

def _comp_grade(ng, M):
    N = ng.nodes; lk = ng.links.new
    cb = next((n for n in N if n.bl_idname == "CompositorNodeColorBalance"), None)
    hs = next((n for n in N if n.bl_idname == "CompositorNodeHueSat"), None)
    if cb is not None:
        for nm in ("lift", "gamma", "gain"):
            sk = next((i for i in cb.inputs if i.type == "RGBA" and i.name.lower() == nm), None)
            if sk is not None: sk.default_value = (*M[nm], 1)
    if hs is not None:
        try: hs.inputs["Saturation"].default_value = M["sat"]
        except Exception: pass
    out = next((n for n in N if n.bl_idname in ("NodeGroupOutput", "CompositorNodeComposite")), None)
    if hs is None or out is None or M["vig"] >= 0.99: return False
    for n in [n for n in N if n.name.startswith("SS_VIG")]: N.remove(n)
    em = N.new("CompositorNodeEllipseMask"); em.name = "SS_VIG_mask"
    try:
        em.inputs["Operation"].default_value = "Subtract"
        em.inputs["Mask"].default_value = 1.0; em.inputs["Value"].default_value = 1.0
        em.inputs["Size"].default_value = (0.92, 0.78)
    except Exception as e: print("vignette mask", e)
    bl = N.new("CompositorNodeBlur"); bl.name = "SS_VIG_blur"
    try: bl.inputs["Size"].default_value = (220, 220)
    except Exception: pass
    lk(em.outputs[0], bl.inputs["Image"])
    dk = N.new("CompositorNodeHueSat"); dk.name = "SS_VIG_dark"
    dk.inputs["Value"].default_value = M["vig"]; lk(bl.outputs[0], dk.inputs["Factor"])
    lk(hs.outputs[0], dk.inputs["Image"]); lk(dk.outputs[0], out.inputs[0])
    return True

def _fog_box(s, hero, cam_size, M):
    """Bounded fog volume around the action (EEVEE): density scaled to the camera distance so it reads the same at any size."""
    from mathutils import Vector
    old = D.objects.get("SS_FOG")
    if old: D.objects.remove(old, do_unlink=True)
    if M["fog"] <= 0: return None
    pts = [hero.matrix_world.translation.copy()]; dists = []
    keep = s.frame_current
    for m in s.timeline_markers:
        if m.camera:
            s.frame_set(m.frame + 3); cp = m.camera.matrix_world.translation.copy(); pts.append(cp)
            tr = next((c.target for c in m.camera.constraints if c.type == "TRACK_TO" and c.target), None)
            if tr: dists.append((tr.matrix_world.translation - cp).length)
    s.frame_set(keep)
    dists.sort(); dcam = dists[len(dists) // 2] if dists else 3.0 * cam_size
    mn = Vector([min(p[i] for p in pts) for i in range(3)]); mx = Vector([max(p[i] for p in pts) for i in range(3)])
    pad = max(6.0 * dcam, 4.0 * cam_size)
    ctr = (mn + mx) / 2; size = (mx - mn) + Vector((pad, pad, pad))
    size.z = max(size.z, 3.0 * dcam)
    import bmesh
    me = D.meshes.new("SS_FOG"); bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0); bm.to_mesh(me); bm.free()
    o = D.objects.new("SS_FOG", me); coll("SS_LIGHTS").objects.link(o)
    o.location = (ctr.x, ctr.y, ctr.z - 0.1 * size.z); o.scale = size; o.display_type = "BOUNDS"; o["ss_glow"] = True; o.hide_select = True
    o.visible_shadow = False
    m = D.materials.get("SS_FogMat") or D.materials.new("SS_FogMat")
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear(); out = nt.nodes.new("ShaderNodeOutputMaterial"); pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    pv.inputs["Density"].default_value = M["fog"] / max(dcam, 0.05)
    pv.inputs["Color"].default_value = (*M["fog_col"], 1)
    try: pv.inputs["Anisotropy"].default_value = 0.35
    except Exception: pass
    nt.links.new(pv.outputs[0], out.inputs["Volume"]); me.materials.append(m)
    e = s.eevee
    for a, v in (("volumetric_start", max(0.01, 0.05 * dcam)), ("volumetric_end", max(size) * 1.2), ("volumetric_tile_size", "4" if any(o.name.startswith("SS_FX_FireDomain") for o in D.objects) else "8"),
                 ("volumetric_samples", 48), ("use_volumetric_shadows", False)):
        try: setattr(e, a, v)
        except Exception: pass
    return o

def block_mood(s, plan, env, cam_size, hero):
    mood, why = mood_for(plan, env); M = MOODS[mood]
    s["ss_mood"] = mood; HOOK["mood"] = (mood, why)
    ng = getattr(s, "compositing_node_group", None) or getattr(s, "node_tree", None)
    vig = _comp_grade(ng, M) if ng else False
    if env not in ("skin_section", "blood_vessel", "underwater"): _fog_box(s, hero, cam_size, M)
    sun = D.objects.get("SS_SUN")
    if sun and sun.data:
        sun.data.energy *= M["sun"]
        if M["sun_col"]: sun.data.color = M["sun_col"]
    w = s.world
    if w and w.node_tree and M["world"] != 1.0:
        for n in w.node_tree.nodes:
            if n.type == "BACKGROUND": n.inputs["Strength"].default_value *= M["world"]
    if mood == "night" and not D.objects.get("SS_MOON"):          # cold rim from the sky so silhouettes still read in the dark
        ld = D.lights.new("SS_MOON", "SUN"); ld.energy = 1.2; ld.color = (0.5, 0.7, 1.0); ld.angle = math.radians(2)
        o = D.objects.new("SS_MOON", ld); coll("SS_LIGHTS").objects.link(o); o.rotation_euler = (math.radians(58), 0, math.radians(150))
    if mood == "warm" and not D.objects.get("SS_PRACTICAL"):    # a warm lamp just off frame
        ld = D.lights.new("SS_PRACTICAL", "POINT"); ld.energy = 180.0 * max(cam_size, 0.3) ** 2; ld.color = (1.0, 0.66, 0.36)
        ld.shadow_soft_size = 0.4 * max(cam_size, 0.3)
        o = D.objects.new("SS_PRACTICAL", ld); coll("SS_LIGHTS").objects.link(o)
        h = hero.matrix_world.translation; o.location = (h.x + 1.4 * cam_size, h.y - 0.6 * cam_size, h.z + 1.1 * cam_size)
    return mood, vig

# ---------------- ZACK PASS (v2.26): measured from 13 Zack D Films videos (12 min, every second looked at) ----------------
# Zack (frames at 10/s): mean brightness 0.39, deep blacks (p5 0.02), saturation 0.45, motion energy 14.5, median shot 3.5 s.
# Our 2.25 umbrella render: brightness 0.58, blacks 0.075, saturation 0.19, motion 5.1  -> washed out, grey and static.
# So: punchy AgX look + real saturation, no daytime haze, a camera that is never still (handheld + push-in + whip cuts),
# white speed streaks on fast shots, clean billboard callouts (white line + bold label + soft shadow) and a dial gauge.
ZACK = dict(sat=1.38, look="AgX - Punchy", handheld=0.012, push=1.10, whip=0.42, whip_frames=4, glare_threshold=3.0)

def _zack_font():
    f = D.fonts.get("SS_ZackFont")
    if f: return f
    for p in (r"C:\Windows\Fonts\ariblk.ttf", r"C:\Windows\Fonts\arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Black.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.exists(p):
            try: f = D.fonts.load(p, check_existing=True); f.name = "SS_ZackFont"; return f
            except Exception as e: print("font", p, e)
    return None

def _emit_mat(name, col, strength=2.0, alpha=1.0):
    m = D.materials.get(name)
    if m: return m
    m = D.materials.new(name); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial"); em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*col, 1); em.inputs["Strength"].default_value = strength
    if alpha < 1.0:
        tr = nt.nodes.new("ShaderNodeBsdfTransparent"); mx = nt.nodes.new("ShaderNodeMixShader"); mx.inputs[0].default_value = alpha
        nt.links.new(tr.outputs[0], mx.inputs[1]); nt.links.new(em.outputs[0], mx.inputs[2]); nt.links.new(mx.outputs[0], out.inputs["Surface"])
        for a, v in (("blend_method", "BLEND"), ("surface_render_method", "BLENDED")):
            try: setattr(m, a, v)
            except Exception: pass
    else: nt.links.new(em.outputs[0], out.inputs["Surface"])
    try: m.use_shadow = False
    except Exception: pass
    return m

def _no_shadow(o):
    for a in ("visible_shadow",):
        try: setattr(o, a, False)
        except Exception: pass

def _active_cam_proxy(s, rebuild=False):
    """An empty that IS the camera of the current shot (follows the markers) - callouts face it, overlays ride on it."""
    e = D.objects.get("SS_ACTIVE_CAM")
    if e and not rebuild: return e
    if e is None: e = D.objects.new("SS_ACTIVE_CAM", None); coll("SS_CAMERAS").objects.link(e); e.empty_display_size = 0.05
    e.animation_data_clear(); e.constraints.clear()
    ms = sorted([m for m in s.timeline_markers if m.camera], key=lambda m: m.frame)
    for k, m in enumerate(ms):
        c = e.constraints.new("COPY_TRANSFORMS"); c.target = m.camera; c.name = "SS_cam%02d" % k
        f0 = m.frame; f1 = ms[k + 1].frame if k + 1 < len(ms) else s.frame_end + 10
        pts = [(f0, 1.0), (f1, 0.0)]
        if f0 > 1: pts.insert(0, (1, 0.0))
        for f, v in pts: c.influence = v; c.keyframe_insert("influence", frame=f)
    set_interp(e, "CONSTANT")
    return e

def _face_cam(o, s, upright=True):
    """Text/plate always turned to the camera of the current shot, still upright (world +Z = its +Y)."""
    px = _active_cam_proxy(s)
    for c in [c for c in o.constraints if c.name.startswith("SS_face")]: o.constraints.remove(c)
    c = o.constraints.new("TRACK_TO"); c.name = "SS_face"; c.target = px; c.track_axis = "TRACK_Z"; c.up_axis = "UP_Y" if upright else "UP_X"

def zack_label(name, C, text, size, parent=None, loc=(0, 0, 0), col=(1, 1, 1), plate=False):
    """Bold white label with a soft dark shadow, always readable from the shot's camera."""
    s = bpy.context.scene; fnt = _zack_font()
    root = D.objects.new(name, None); C.objects.link(root)
    if parent is not None: root.parent = parent
    root.location = loc
    for k, (nm, c_, z, st) in enumerate((("_Txt", col, 0.0, 2.2), ("_Shadow", (0, 0, 0), -0.01, 0.0))):
        cu = D.curves.new(name + nm, "FONT"); cu.body = text; cu.size = size; cu.align_x = "CENTER"; cu.align_y = "CENTER"
        if fnt: cu.font = fnt
        cu.extrude = 0.0; o = D.objects.new(name + nm, cu); C.objects.link(o); o.parent = root
        if k == 0: cu.materials.append(_emit_mat("SS_ZackWhite" if c_ == (1, 1, 1) else "SS_ZackLbl_%d%d%d" % tuple(int(v * 9) for v in c_), c_, st))
        else:
            cu.materials.append(_emit_mat("SS_ZackShadow", (0, 0, 0), 0.0, alpha=0.55))
            cu.offset = size * 0.05; o.location = (size * 0.06, -size * 0.06, -0.004 * max(1.0, size / 0.2))
        _no_shadow(o)
    if plate:                                                            # dark rounded backing so white text reads on white walls / sky
        w_ = size * (0.62 * len(text) + 0.7); h_ = size * 1.45
        pl = _box(name + "_Plate", C, (0, 0, -0.02 * max(1.0, size / 0.2)), (w_, h_, 0.001), _emit_mat("SS_ZackPlate", (0.0, 0.0, 0.0), 0.0, alpha=0.5), bevel=min(w_, h_) * 0.3)
        pl.parent = root; _no_shadow(pl)
    _face_cam(root, s)
    return root

def zack_measure(name, C, length, label, parent, loc, vertical=False, label_size=None, below=False, label_x=0.0, col=(1, 1, 1), plate=False):
    """Zack size callout: thin white line with end ticks across the thing + big bold label. Line keeps facing the camera."""
    s = bpy.context.scene; m = _emit_mat("SS_ZackWhite" if col == (1, 1, 1) else "SS_ZackLine_%d%d%d" % tuple(int(v * 9) for v in col), col, 2.2)
    root = D.objects.new(name, None); C.objects.link(root); root.parent = parent; root.location = loc
    turn = D.objects.new(name + "_Turn", None); C.objects.link(turn); turn.parent = root
    th = max(0.008, (0.011 if vertical else 0.006) * length)
    if vertical:
        bar = _box(name + "_Bar", C, (0, 0, 0), (th, th, length), m); ticks = [(0, 0, sz * length / 2) for sz in (-1, 1)]; tdim = (0.07 * length, th, th)
    else:
        bar = _box(name + "_Bar", C, (0, 0, 0), (length, th, th), m); ticks = [(sz * length / 2, 0, 0) for sz in (-1, 1)]; tdim = (th, th, 0.07 * length)
    bar.parent = turn; _no_shadow(bar)
    for t_ in ticks:
        tk = _box(name + "_Tick", C, t_, tdim, m); tk.parent = turn; _no_shadow(tk)
    if not vertical:                                                    # spin about its own up axis so the full length faces the lens
        c = turn.constraints.new("LOCKED_TRACK"); c.name = "SS_face"; c.target = _active_cam_proxy(s)
        c.lock_axis = "LOCK_Z"; c.track_axis = "TRACK_NEGATIVE_Y"
    ls = label_size or max(0.16, 0.13 * length)
    lab = zack_label(name + "_Lbl", C, label, ls, parent=turn, loc=((label_x, 0, (-1.15 if below else 0.95) * ls) if not vertical else (ls * 1.6, 0, 0)), plate=plate)
    return root

def fx_speedlines(cam, f0, f1, travel=(0.0, 1.0), n=30, seed=0, depth=(1.2, 5.0), keep_center=0.38):
    """White streaks rushing past the lens (parented to the camera = screen space). travel: direction in the frame
    the streaks move (x, y): (0, 1) = up the frame (falling), (0, -1) = down (rising), (-1, 0) = to the left."""
    from mathutils import Vector
    C = coll("SS_FX"); rnd = random.Random(seed + f0)
    m = _emit_mat("SS_ZackStreak", (1, 1, 1), 2.5, alpha=0.32)
    me = D.meshes.get("SS_StreakMesh")
    if me is None:
        import bmesh
        me = D.meshes.new("SS_StreakMesh"); bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts: v.co.x *= 0.0035; v.co.z *= 0.0035
        bm.to_mesh(me); bm.free(); me.materials.append(m)
    lens = cam.data.lens; radial = travel is None
    d_ = Vector((0, 1, 0)) if radial else Vector((travel[0], travel[1], 0)).normalized(); ang = math.atan2(d_.y, d_.x) - math.pi / 2
    out = []
    for k in range(n):
        z = rnd.uniform(*depth); hh = z * 18.0 / lens; hw = hh * 9 / 16
        while True:
            x = rnd.uniform(-hw, hw)
            if abs(x) > keep_center * hw or rnd.random() < 0.15: break
        L = rnd.uniform(0.35, 1.0) * hh * 0.6; per = rnd.randint(5, 9); ph = rnd.randint(0, per)
        o = D.objects.new("SS_FX_Streak_%d_%02d" % (f0, k), me); C.objects.link(o); o.parent = cam; _no_shadow(o)
        if radial:                                                       # falling towards the ground: everything flies out of the centre
            th = rnd.uniform(0, 2 * math.pi); u = Vector((math.cos(th) * 9 / 16, math.sin(th), 0)).normalized()
            o.rotation_euler = (0, 0, math.atan2(u.y, u.x) - math.pi / 2); o.scale = (1, L * 0.8, 1)
            a = Vector((0, 0, -z)) + u * (0.3 * hh); b = Vector((0, 0, -z)) + u * (1.5 * hh)
        else:
            o.rotation_euler = (0, 0, ang); o.scale = (1, L, 1)
            a = Vector((x, 0, -z)) - d_ * (1.4 * hh); b = Vector((x, 0, -z)) + d_ * (1.4 * hh)
            if abs(d_.x) > 0.5: a.y = b.y = rnd.uniform(-hh, hh); a.x = -d_.x * 1.4 * hw; b.x = d_.x * 1.4 * hw
            else: a.y = -d_.y * 1.4 * hh; b.y = d_.y * 1.4 * hh
        for f, p in ((f0 - ph, a), (f0 - ph + per, b)):
            o.location = p; o.keyframe_insert("location", frame=f)
        for fc in fcurves(o):
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
            fc.modifiers.new("CYCLES")
        key_visibility(o, [(f0, f1 + 1)], True); out.append(o)
    return out

def fx_gauge(cam, f0, f1, values, vmax, unit, corner=(-1, 1), ticks=None, title=None):
    """Zack dial (the 'F' thermometer at 8:54): white face, red rim, numbers, red needle that swings with the story.
    values: {frame: value}. Lives on the camera, in a corner of the 9:16 frame."""
    from mathutils import Vector
    C = coll("SS_FX"); lens = cam.data.lens; d = 0.35; hh = d * 18.0 / lens; hw = hh * 9 / 16; R = 0.36 * hw
    root = D.objects.new("SS_FX_Gauge_%d" % f0, None); C.objects.link(root); root.parent = cam
    root.location = (corner[0] * (hw - R * 1.25), corner[1] * (hh - R * 1.45), -d)
    face = _emit_mat("SS_GaugeFace", (0.95, 0.95, 0.93), 1.6); red = _emit_mat("SS_GaugeRed", (0.85, 0.03, 0.03), 2.0)
    ink = _emit_mat("SS_GaugeInk", (0.02, 0.02, 0.03), 0.0); parts = [root]
    def cyl(nm, r, h, mat, z):
        o = _cyl_obj(nm, C, r, h, 48); o.parent = root; o.location = (0, 0, z); o.rotation_euler = (0, 0, 0); o.data.materials.append(mat)
        _no_shadow(o); parts.append(o); return o
    cyl("SS_FX_GaugeRim_%d" % f0, R * 1.12, 0.002, red, -0.002); cyl("SS_FX_GaugeFace_%d" % f0, R, 0.002, face, 0.0)
    a0, a1 = math.radians(225), math.radians(-45)                       # 270 degree sweep, like a car speedo
    def ang(v): return a0 + (a1 - a0) * max(0.0, min(1.0, v / vmax))
    tk = ticks or [round(vmax * i / 4) for i in range(5)]
    fnt = _zack_font()
    for i in range(21):
        a = a0 + (a1 - a0) * i / 20; big = i % 5 == 0; L = R * (0.16 if big else 0.08)
        o = _box("SS_FX_GaugeTick_%d" % f0, C, (0, 0, 0), (R * 0.025 if big else R * 0.012, L, 0.0005), ink); o.parent = root
        o.location = (math.cos(a) * (R * 0.9 - L / 2), math.sin(a) * (R * 0.9 - L / 2), 0.0016); o.rotation_euler = (0, 0, a - math.pi / 2)
        _no_shadow(o); parts.append(o)
    for v in tk:
        a = ang(v); cu = D.curves.new("SS_FX_GaugeNum", "FONT"); cu.body = str(v); cu.size = R * 0.17; cu.align_x = "CENTER"; cu.align_y = "CENTER"
        if fnt: cu.font = fnt
        cu.materials.append(ink); o = D.objects.new("SS_FX_GaugeNum_%d" % f0, cu); C.objects.link(o); o.parent = root
        o.location = (math.cos(a) * R * 0.6, math.sin(a) * R * 0.6, 0.0018); _no_shadow(o); parts.append(o)
    for txt, y, sz in ((unit, -0.42, 0.2), (title, 0.3, 0.14)):
        if not txt: continue
        cu = D.curves.new("SS_FX_GaugeTxt", "FONT"); cu.body = txt; cu.size = R * sz; cu.align_x = "CENTER"; cu.align_y = "CENTER"
        if fnt: cu.font = fnt
        cu.materials.append(red); o = D.objects.new("SS_FX_GaugeTxt_%d" % f0, cu); C.objects.link(o); o.parent = root
        o.location = (0, R * y, 0.0018); _no_shadow(o); parts.append(o)
    piv = D.objects.new("SS_FX_GaugePivot_%d" % f0, None); C.objects.link(piv); piv.parent = root; piv.location = (0, 0, 0.003); parts.append(piv)
    nd = _box("SS_FX_GaugeNeedle_%d" % f0, C, (0, R * 0.38, 0), (R * 0.05, R * 0.82, 0.0005), red); nd.parent = piv; _no_shadow(nd); parts.append(nd)
    hub = cyl("SS_FX_GaugeHub_%d" % f0, R * 0.09, 0.002, red, 0.0035)
    for f in sorted(values):
        piv.rotation_euler = (0, 0, ang(values[f]) - math.pi / 2); piv.keyframe_insert("rotation_euler", index=2, frame=f)
    sc0 = (0.0, 0.0, 0.0)                                               # pops in (overshoot) - never just appears
    for f, sv in ((f0, 0.0), (f0 + 4, 1.12), (f0 + 7, 1.0)):
        root.scale = (sv, sv, sv); root.keyframe_insert("scale", frame=f)
    for o in parts: key_visibility(o, [(f0, f1 + 1)], True)
    return root

def zack_camera_energy(s, cams, sf, grp, lt_inner=()):
    """The camera is never still: handheld micro-shake (lens shift, so it works under any Track-To), a push-in
    (lens creeps ~10 %) and a whip into every second cut (frame slides in fast; with motion blur = whip pan)."""
    done = 0
    for i, cam in enumerate(cams):
        if cam is None or cam.type != "CAMERA" or cam.get("ss_zack"): continue
        f0, f1, fx = sf[i]; cd = cam.data; n = f1 - f0
        if cd.animation_data is None or not any(fc.data_path == "lens" for fc in fcurves(cd)):
            L = cd.lens; k = ZACK["push"] if n > 20 else 1.0
            cd.lens = L; cd.keyframe_insert("lens", frame=f0); cd.lens = L * k; cd.keyframe_insert("lens", frame=f1)
            cd.lens = L
        shook = False
        if not cam.get("ss_pov") and not cam.get("ss_lt_focus"):
            shook = shakify_camera(cam, fx, 1.0)
        for idx, path in enumerate(("shift_x", "shift_y")):
            cd.keyframe_insert(path, frame=f0)
            fc = next((c for c in fcurves(cd) if c.data_path == path), None)
            if fc:
                md = fc.modifiers.new("NOISE"); md.strength = ZACK["handheld"] * (1.6 if any(x in fx for x in ("shake", "rfall", "rfast", "rflip")) else 1.0) * (0.25 if shook else 1.0)
                md.scale = 9 + idx * 4; md.phase = 13.0 * i + 7 * idx
                md.use_restricted_range = True; md.frame_start = f0; md.frame_end = f1 + 1; md.blend_in = 1; md.blend_out = 1
        if i > 0 and i not in lt_inner and i % 2 == 0 and n > 24 and (sf[i - 1][1] - sf[i - 1][0]) > 24:
            sg = 1 if (i // 2) % 2 else -1; w = ZACK["whip"]; wf = ZACK["whip_frames"]
            pc = cams[i - 1]; pd = pc.data if pc is not None else None
            for c_, pts in ((cd, ((f0, sg * w), (f0 + wf, 0.0))), (pd, ((sf[i - 1][1] - wf + 1, 0.0), (sf[i - 1][1] + 1, -sg * w)))):
                if c_ is None or c_ == cd and c_ is pd: continue
                fc = next((c for c in fcurves(c_) if c.data_path == "shift_x"), None)
                for f, v in pts:
                    c_.shift_x = v; c_.keyframe_insert("shift_x", frame=f)
                c_.shift_x = 0.0
            cam["ss_whip"] = True
        # never below the ground (a low angle that follows a falling subject can dig into the street)
        gz = (HOOK.get("O").z if HOOK.get("O") is not None else 0.0) + 0.12
        lows = []
        for f in range(f0, f1 + 1, 3):
            s.frame_set(f)
            if cam.matrix_world.translation.z < gz: lows.append(f)
        if lows and not cam.get("ss_under") and not any(k.name == "SS_ground_guard" for k in cam.constraints):
            lc = cam.constraints.new("LIMIT_LOCATION"); lc.name = "SS_ground_guard"; lc.use_min_z = True; lc.min_z = gz
            lc.owner_space = "WORLD"
            cam["ss_ground_guard"] = len(lows)
        cam["ss_zack"] = True; done += 1
    return done

def zack_look(s, mood):
    """Punchy contrast, deep blacks, real colour; glare only on true hot spots."""
    try: s.view_settings.look = ZACK["look"]
    except Exception:
        try: s.view_settings.look = "AgX - High Contrast"
        except Exception: pass
    ng = getattr(s, "compositing_node_group", None) or getattr(s, "node_tree", None)
    if ng:
        for n in ng.nodes:
            if n.bl_idname == "CompositorNodeGlare":
                try: n.inputs["Threshold"].default_value = ZACK["glare_threshold"]
                except Exception: pass
            if n.bl_idname == "CompositorNodeHueSat" and not n.name.startswith("SS_VIG"):
                try: n.inputs["Saturation"].default_value = max(n.inputs["Saturation"].default_value, ZACK["sat"] if mood != "night" else 1.1)
                except Exception: pass
    s["ss_zack_look"] = ZACK["look"]

# ---------------- CAMERA MOVE LIBRARY (v2.30) ----------------
# Every move works on ANY shot camera (kit cameras too): it keeps the camera's subject and distance, and re-animates
# position / lens / roll / pan / focus around it. Script tag: {cam:drone_reveal}  (or let the app pick by the sentence).
CAM_MOVES = {
    "static":        "locked off, no move",
    "dolly_in":      "camera physically pushes in towards the subject",
    "dolly_out":     "camera physically pulls back",
    "zoom_in":       "lens zooms in, camera stays",
    "zoom_out":      "lens zooms out, camera stays",
    "crash_zoom":    "very fast punch-in zoom in the first frames, then hold",
    "dolly_zoom":    "vertigo: camera pulls back while zooming in (subject same size, world stretches)",
    "crane_up":      "camera rises and looks down",
    "crane_down":    "camera descends to eye level",
    "truck_left":    "camera slides sideways to the left",
    "truck_right":   "camera slides sideways to the right",
    "pan_left":      "camera turns left on the spot",
    "pan_right":     "camera turns right on the spot",
    "tilt_up":       "camera tilts up from the ground to the subject",
    "tilt_down":     "camera tilts down onto the subject",
    "arc_left":      "camera circles 70 degrees to the left",
    "arc_right":     "camera circles 70 degrees to the right",
    "orbit":         "full orbit around the subject",
    "spiral":        "half orbit while rising and moving in",
    "drone_reveal":  "starts close and low, rises high and far: reveals the whole place",
    "drone_flyover": "flies over the subject from front to behind",
    "drone_orbit":   "high orbit looking down",
    "drone_descend": "drops from the sky down to the subject",
    "top_down_spin": "bird's-eye straight down, slowly spinning",
    "fpv_dive":      "FPV drone dives fast at the subject with a banking roll",
    "dutch_tilt":    "tilted horizon (tension)",
    "whip_pan":      "fast whip at the end of the shot (into the next cut)",
    "rack_focus":    "focus moves from foreground to subject",
    "handheld":      "documentary handheld shake",
    "follow":        "tracks the subject from behind at a fixed distance",
    "lead":          "moves ahead of the subject, facing it",
}
MOVE_AUTO = [  # (words in the sentence, move) - used when a line has no {cam:} tag and is not a hook shot
    (("city", "world", "earth", "whole", "everywhere", "entire", "country", "ocean", "mountain"), "drone_reveal"),
    (("tall", "height", "high", "floors", "storey", "story", "meters tall", "sky"), "crane_up"),
    (("huge", "giant", "massive", "big", "size", "wide"), "dolly_out"),
    (("inside", "tiny", "cell", "micro", "small", "close", "closer", "look"), "dolly_in"),
    (("suddenly", "boom", "but", "instantly", "explode", "crash", "hit"), "crash_zoom"),
    (("dizzy", "realize", "realise", "horror", "shock", "terrif"), "dolly_zoom"),
    (("around", "every side", "surround"), "orbit"),
    (("fall", "drop", "dive", "plunge"), "fpv_dive"),
    (("run", "chase", "rush", "speed", "fast"), "follow"),
]
MOVE_CYCLE = ["dolly_in", "arc_left", "crane_up", "truck_right", "zoom_in", "arc_right", "dolly_out", "spiral"]

def auto_move(text, i, n):
    t = " " + (text or "").lower() + " "
    if i == 0: return "crash_zoom"
    if i == n - 1: return "dolly_out"
    for words, mv in MOVE_AUTO:
        if any(" " + w in t for w in words): return mv
    return MOVE_CYCLE[i % len(MOVE_CYCLE)]

def _ease(t): return t * t * (3 - 2 * t)

def _cam_target(cam):
    cl = next((c for c in cam.constraints if c.type == "COPY_LOCATION" and c.target and not c.name.startswith("CameraShakify")), None)
    tr = next((c for c in cam.constraints if c.type in ("TRACK_TO", "DAMPED_TRACK") and c.target), None)
    return cl, (tr.target if tr else (cl.target if cl else None))

def _view_rig(cam, name):
    """An empty whose rotation is added AFTER the camera's Track-To (local space): gives roll / pan / tilt on any camera."""
    e = D.objects.get(name) or D.objects.new(name, None)
    if e.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(e)
    e.animation_data_clear(); e.rotation_mode = "XYZ"; e.rotation_euler = (0, 0, 0)
    c = next((k for k in cam.constraints if k.name == "SS_view_rig"), None)
    if c is None:
        c = cam.constraints.new("COPY_ROTATION"); c.name = "SS_view_rig"
        idx = next((i for i, k in enumerate(cam.constraints) if k.name.startswith("CameraShakify")), None)
        if idx is not None: cam.constraints.move(len(cam.constraints) - 1, idx)
    c.target = e; c.mix_mode = "AFTER"; c.owner_space = "LOCAL"; c.target_space = "WORLD"
    return e

def _face_aim(cam, tgt):
    """Zoom moves land on the FACE: an aim point on the head bone of the human nearest the camera's subject."""
    from mathutils import Vector, Matrix
    if tgt.name.startswith("SS_FOCUS_HOOK_face") or "face" in tgt.name.lower(): return tgt
    best = None; T = tgt.matrix_world.translation
    for a in D.objects:
        if a.type != "ARMATURE" or a.name.startswith("SS_CROWD"): continue
        hb = next((b for b in a.pose.bones if b.name.lower() in ("head", "mixamorig:head", "head.x")), None)
        if hb is None: continue
        hp = a.matrix_world @ hb.head
        dd = (Vector((hp.x, hp.y, 0)) - Vector((T.x, T.y, 0))).length
        if dd < 1.2 and (best is None or dd < best[0]): best = (dd, a, hb)
    if best is None: return tgt
    e = D.objects.get("SS_AIM_" + cam.name) or D.objects.new("SS_AIM_" + cam.name, None)
    if e.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(e)
    e.parent = best[1]; e.parent_type = "BONE"; e.parent_bone = best[2].name
    e.matrix_world = Matrix.Translation(best[1].matrix_world @ (best[2].head * 0.5 + best[2].tail * 0.5))
    return e

def cam_move(cam, move, f0, f1):
    """Re-animate one shot camera with a named move, keeping its subject and framing distance."""
    from mathutils import Vector, Matrix
    if move not in CAM_MOVES or cam is None: return False
    s = bpy.context.scene; cd = cam.data
    cl, tgt = _cam_target(cam)
    if tgt is None: return False
    s.frame_set(f0)
    anchor = cl.target if cl else tgt
    base = cam.matrix_world.translation - anchor.matrix_world.translation
    if base.length < 1e-3: base = Vector((0.0, -2.0, 0.4))
    world_keyed = cl is None
    if world_keyed:                                                      # world-keyed camera (POV etc): make it follow its target
        cl = cam.constraints.new("COPY_LOCATION"); cl.target = tgt; cl.use_offset = True
        cam.constraints.move(len(cam.constraints) - 1, 0)
    for fc in [fc for fc in fcurves(cam) if fc.data_path == "location"]:
        for kp in reversed(list(fc.keyframe_points)):
            if world_keyed or f0 - 1 <= kp.co.x <= f1 + 1: fc.keyframe_points.remove(kp)
    d = base.length; up = Vector((0, 0, 1))
    h = Vector((base.x, base.y, 0)); h = h.normalized() if h.length > 1e-4 else Vector((0, -1, 0))
    el = math.asin(max(-0.99, min(0.99, base.z / d)))
    keep_place = move in ("static", "zoom_in", "zoom_out", "crash_zoom", "rack_focus", "handheld", "dutch_tilt", "whip_pan",
                          "pan_left", "pan_right", "tilt_up", "tilt_down", "top_down_spin")
    if not keep_place: el = max(math.radians(-8), min(el, math.radians(30)))   # moves start from a normal eye-line, not from overhead
    right = (-h).cross(up).normalized()
    L0 = cd.lens
    def at(dist, az=0.0, elev=None, side=0.0, lift=0.0):
        e_ = el if elev is None else elev
        e_ = max(math.radians(-30), min(e_, math.radians(80)))               # never flips over the top
        hh = Matrix.Rotation(az, 3, "Z") @ h
        return hh * dist * math.cos(e_) + up * (dist * math.sin(e_) + lift) + right * side
    N = 12; keys = []; lens = None; roll = None; pan = None; tilt = None; focus = None
    for k in range(N + 1):
        u = k / N; e = _ease(u); f = int(round(f0 + (f1 - f0) * u))
        if move == "static": p = base
        elif move == "dolly_in": p = at(d * (1.2 - 0.55 * e))
        elif move == "dolly_out": p = at(d * (0.75 + 0.95 * e), lift=0.25 * d * e)
        elif move in ("zoom_in", "zoom_out", "crash_zoom", "rack_focus", "handheld", "dutch_tilt", "whip_pan", "pan_left", "pan_right", "tilt_up", "tilt_down"):
            p = at(d * (1.0 if move not in ("pan_left", "pan_right") else 1.05))
        elif move == "dolly_zoom": p = at(d * (0.6 + 0.9 * e))
        elif move == "crane_up": p = at(d * (1.0 + 0.35 * e), elev=el + math.radians(55) * e)
        elif move == "crane_down": p = at(d * (1.35 - 0.35 * e), elev=el + math.radians(55) * (1 - e))
        elif move == "truck_left": p = at(d, side=-0.9 * d * (e - 0.5))
        elif move == "truck_right": p = at(d, side=0.9 * d * (e - 0.5))
        elif move == "arc_left": p = at(d, az=math.radians(-35 + 70 * e))
        elif move == "arc_right": p = at(d, az=math.radians(35 - 70 * e))
        elif move == "orbit": p = at(d, az=math.radians(300) * u)
        elif move == "spiral": p = at(d * (1.25 - 0.45 * e), az=math.radians(180) * e, elev=el + math.radians(35) * e)
        elif move == "drone_reveal": p = at(d * (0.7 + 2.6 * e), elev=math.radians(5 + 50 * e))
        elif move == "drone_flyover":                                   # passes high over the subject, front -> behind
            x_ = d * 1.7 * (1 - 2 * e); p = h * x_ + right * (0.25 * d) + up * (d * 1.3)
        elif move == "drone_orbit": p = at(d * 2.4, az=math.radians(140) * u, elev=math.radians(48))
        elif move == "drone_descend": p = at(d * (3.0 - 2.0 * e), elev=math.radians(70 - 55 * e))
        elif move == "top_down_spin":
            a_ = math.radians(90) * u; p = Vector((0.03 * d * math.cos(a_), 0.03 * d * math.sin(a_), max(d, 2.0) * 1.4))
        elif move == "fpv_dive": p = at(d * (3.2 - 2.4 * (u ** 1.6)), elev=math.radians(55 - 40 * u), az=math.radians(-25 * u))
        elif move == "follow": p = at(d, az=math.radians(180) - 0.0) if k == 0 else keys[0][1]
        elif move == "lead": p = at(d * 0.95)
        else: p = base
        keys.append((f, p))
    if move == "follow": keys = [(f, at(d * 1.1, az=math.pi)) for f, _ in keys]
    cam.location = keys[0][1]
    for f, p in keys:
        cam.location = p; cam.keyframe_insert("location", frame=f)
    for fc in fcurves(cam):
        if fc.data_path == "location":
            for kp in fc.keyframe_points:
                if f0 <= kp.co.x <= f1: kp.interpolation = "LINEAR" if move in ("orbit", "drone_orbit", "top_down_spin") else "BEZIER"
    # lens
    def lens_keys(pairs):
        for fc in [fc for fc in fcurves(cd) if fc.data_path == "lens"]:
            for kp in reversed(list(fc.keyframe_points)):
                if f0 - 1 <= kp.co.x <= f1 + 1: fc.keyframe_points.remove(kp)
        for f, v in pairs: cd.lens = v; cd.keyframe_insert("lens", frame=int(f))
        cd.lens = pairs[0][1]
    span = max(2, f1 - f0)
    if move in ("zoom_in", "crash_zoom", "dolly_zoom"):
        aim = _face_aim(cam, tgt)
        if aim is not tgt:
            for k in cam.constraints:
                if k.type in ("TRACK_TO", "DAMPED_TRACK"): k.target = aim
            cd.dof.focus_object = aim
    if move == "zoom_in": lens_keys([(f0, L0), (f1, min(L0 * 1.8, 150.0))])
    elif move == "zoom_out": lens_keys([(f0, L0 * 1.8), (f1, L0)])
    elif move == "crash_zoom":
        Lz = min(L0 * (2.3 if L0 < 60 else 1.6), 135.0)
        lens_keys([(f0, L0 * 0.9), (f0 + min(7, span // 3), Lz), (f1, Lz * 1.05)])
    elif move == "dolly_zoom": lens_keys([(f0 + int(span * u), L0 * (0.6 + 0.9 * _ease(u)) / 1.0) for u in (0, 0.25, 0.5, 0.75, 1)])
    elif move in CAM_MOVES: lens_keys([(f0, L0), (f1, L0)])
    # roll / pan / tilt through the view rig (after Track-To)
    rig_moves = {"dutch_tilt": ((0, 0, 0.26), (0, 0, 0.3)), "pan_left": ((0, 0.0, 0), (0, 0.38, 0)), "pan_right": ((0, 0.0, 0), (0, -0.38, 0)),
                 "tilt_up": ((-0.55, 0, 0), (0, 0, 0)), "tilt_down": ((0.4, 0, 0), (0, 0, 0)), "fpv_dive": ((0, 0, -0.5), (0, 0, 0.35)),
                 "top_down_spin": ((0, 0, 0), (0, 0, 1.2))}
    if move in rig_moves or move == "whip_pan":
        e = _view_rig(cam, "SS_RIG_" + cam.name)
        if move == "whip_pan":
            for f, r in ((f0, (0, 0, 0)), (max(f0 + 1, f1 - 6), (0, 0, 0)), (f1, (0, -1.4, 0))):
                e.rotation_euler = r; e.keyframe_insert("rotation_euler", frame=f)
        else:
            a_, b_ = rig_moves[move]
            for f, r in ((f0, a_), (f1, b_)):
                e.rotation_euler = r; e.keyframe_insert("rotation_euler", frame=f)
        if move == "fpv_dive":
            e.rotation_euler = (0, 0, 0.1); e.keyframe_insert("rotation_euler", frame=int(f0 + span * 0.5))
    if move == "rack_focus":
        cd.dof.use_dof = True; cd.dof.focus_object = None; cd.dof.aperture_fstop = 1.8
        for f, v in ((f0, d * 0.35), (f0 + int(span * 0.35), d * 0.35), (f0 + int(span * 0.7), d)):
            cd.dof.focus_distance = v; cd.dof.keyframe_insert("focus_distance", frame=f)
    if move == "handheld": shakify_camera(cam, ["shake"], 1.4)
    if move in ("fpv_dive", "drone_flyover", "whip_pan", "crash_zoom"): cam["ss_fast_move"] = True
    cam["ss_move"] = move
    return True

def apply_moves(s, plan, sf, cams):
    """Explicit {cam:move} on any shot; automatic moves on the other non-hook shots (kit shots keep their tuned cameras)."""
    shots = plan.get("shots", []); n = len(cams); used = []
    for i, cam in enumerate(cams):
        if cam is None or i >= len(shots): continue
        sh = shots[i]; mv = sh.get("move")
        hooky = any(x in HOOK_FX for x in sh.get("fx", [])) or cam.get("ss_lt") or cam.get("ss_lt_focus")
        if not mv and not hooky and plan.get("auto_moves", True): mv = auto_move(sh.get("narration", ""), i, n)
        if mv and mv in CAM_MOVES:
            f0, f1, _ = sf[i]
            try:
                if cam_move(cam, mv, f0, f1): used.append("%d:%s" % (i + 1, mv))
            except Exception as e: print("cam move", mv, e); traceback.print_exc()
    s["ss_moves"] = ", ".join(used)
    return used

# ======================= REAL MATERIALS (v2.31): flat kit colours -> real scanned CC0 surfaces =======================
# ambientCG (2000+ CC0 photo-scanned PBR sets, no login, no key) is the source; Poly Haven textures are the fallback.
# Each kit material keeps the colour it was designed with (texture is re-tinted to that average colour),
# but gets real grain: cracks, pores, grass blades, wood grain, normal + roughness maps, mapped in world metres.
REAL_MATS = [   # (name words, ambientCG category, Poly Haven query, tile size m)
    (("asphalt", "road"), "Asphalt", "asphalt", 3.0),
    (("side", "walk", "curb", "kerb", "pave", "path"), "PavingStones", "paving", 1.6),
    (("roof",), "RoofingTiles", "roof tiles", 3.0),
    (("concrete", "top", "cement"), "Concrete", "concrete", 2.5),
    (("grass", "lawn", "pitch"), "Grass", "grass", 2.0),
    (("dirt", "mud", "soil", "ground", "sand"), "Ground", "dirt", 2.0),
    (("rock", "stone", "cliff"), "Rock", "rock", 2.5),
    (("plank", "deck"), "Planks", "planks", 1.5),
    (("floor",), "WoodFloor", "wood floor", 2.0),
    (("wood",), "Wood", "wood", 1.0),
    (("brick",), "Bricks", "brick", 2.0),
    (("wall", "plaster", "facade"), "PaintedPlaster", "plaster", 2.5),
    (("blanket", "sheet", "cloth", "bag"), "Fabric", "fabric", 0.8),
]
REAL_SKIP = ("skin", "glow", "emit", "fx_", "label", "art", "lamp", "glass", "water", "fog", "haze", "dust", "xray", "fire", "conf", "line")
_ACG_IDX = {}

def _lib_dir(tag):
    d = os.path.join(os.path.expanduser("~"), "ShortsStudio", "library", tag); os.makedirs(d, exist_ok=True); return d

def acg_pick(cat):
    """Most popular ambientCG material of a category, e.g. 'Asphalt' -> 'Asphalt026'."""
    if cat in _ACG_IDX: return _ACG_IDX[cat]
    q = urllib.parse.urlencode({"type": "Material", "q": cat, "sort": "Popular", "limit": 40})
    hits = [a["assetId"] for a in http_json("https://ambientcg.com/api/v2/full_json?" + q, timeout=40).get("foundAssets", [])
            if re.fullmatch(cat + r"\d+[A-Z]?", a["assetId"])]
    _ACG_IDX[cat] = hits[0] if hits else None
    return _ACG_IDX[cat]

def acg_maps(aid, res="1K"):
    d = _lib_dir("acg_" + aid)
    if not glob.glob(os.path.join(d, "*_Color.*")):
        raw = http("https://ambientcg.com/get?file=%s_%s-JPG.zip" % (aid, res), timeout=600)
        zipfile.ZipFile(io.BytesIO(raw)).extractall(d)
    pick = lambda k: (glob.glob(os.path.join(d, "*_%s.jpg" % k)) + glob.glob(os.path.join(d, "*_%s.png" % k)) or [None])[0]
    m = {"diff": pick("Color"), "rough": pick("Roughness"), "nor": pick("NormalGL"), "ao": pick("AmbientOcclusion")}
    return {k: v for k, v in m.items() if v}

def real_maps(cat, phq):
    """{'diff','rough','nor'} file paths for a surface kind; ambientCG first, Poly Haven second."""
    try:
        aid = acg_pick(cat)
        if aid:
            m = acg_maps(aid)
            if "diff" in m: return m, "ambientCG " + aid
    except Exception as e: print("ambientCG", cat, e)
    try:
        hit = search_polyhaven(phq, "texture", 1)
        if hit:
            m = fetch_polyhaven(hit[0], _lib_dir("ph_" + hit[0]["uid"]), {"tex_res": "1k"})
            if "diff" in m: return m, "Poly Haven " + hit[0]["uid"]
    except Exception as e: print("polyhaven tex", cat, e)
    return None, None

def _img_mean(img):
    import numpy as np
    w, h = img.size
    if not w: return (0.5, 0.5, 0.5)
    px = np.empty(w * h * img.channels, dtype=np.float32); img.pixels.foreach_get(px)
    px = px.reshape(-1, img.channels)[::7, :3]
    return tuple(float(v) for v in px.mean(0))

def real_surface(m, maps, tile, col):
    """Rewire one Principled material: real colour/roughness/normal maps, box-projected in world metres, tinted to `col`."""
    nt = m.node_tree; lk = nt.links.new
    b = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if b is None: return False
    br = next((l.from_node for l in nt.links if l.to_socket == b.inputs["Base Color"] and l.from_node.type == "TEX_BRICK"), None)
    if br is not None:                       # window/brick pattern: keep it, real surface goes into the wall (mortar) part only
        col = tuple(br.inputs["Mortar"].default_value[:3])
        for l in [l for l in nt.links if l.to_socket == b.inputs["Normal"]]: nt.links.remove(l)
    else:
        for sock in ("Base Color", "Roughness", "Normal"):
            for l in [l for l in nt.links if l.to_socket == b.inputs[sock]]: nt.links.remove(l)
    geo = nt.nodes.new("ShaderNodeNewGeometry"); sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
    sc.inputs["Scale"].default_value = 1.0 / tile; lk(geo.outputs["Position"], sc.inputs[0])
    def tex(path, cs):
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = D.images.load(path, check_existing=True)
        try: t.image.colorspace_settings.name = cs
        except Exception: pass
        t.projection = "BOX"; t.projection_blend = 0.3; lk(sc.outputs[0], t.inputs["Vector"]); return t
    td = tex(maps["diff"], "sRGB"); mean = _img_mean(td.image)
    tint = tuple(max(0.25, min(4.0, c / max(1e-3, mv))) for c, mv in zip(col, mean))
    mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.blend_type = "MULTIPLY"; mx.inputs["Factor"].default_value = 1.0
    lk(td.outputs["Color"], mx.inputs[6]); mx.inputs[7].default_value = (*tint, 1.0)
    if br is not None:
        lk(mx.outputs[2], br.inputs["Mortar"])
    elif "ao" in maps:
        ta = tex(maps["ao"], "Non-Color"); m2 = nt.nodes.new("ShaderNodeMix"); m2.data_type = "RGBA"; m2.blend_type = "MULTIPLY"
        m2.inputs["Factor"].default_value = 0.6; lk(mx.outputs[2], m2.inputs[6]); lk(ta.outputs["Color"], m2.inputs[7]); lk(m2.outputs[2], b.inputs["Base Color"])
    else: lk(mx.outputs[2], b.inputs["Base Color"])
    if "rough" in maps and br is None: lk(tex(maps["rough"], "Non-Color").outputs["Color"], b.inputs["Roughness"])
    if "nor" in maps:
        nm = nt.nodes.new("ShaderNodeNormalMap"); nm.inputs["Strength"].default_value = 0.8
        lk(tex(maps["nor"], "Non-Color").outputs["Color"], nm.inputs["Color"]); lk(nm.outputs[0], b.inputs["Normal"])
    m["ss_real"] = maps.get("diff", "")
    return True


FACADES_DAY = ("Facade018A", "Facade020A", "Facade019A")     # brick + concrete blocks with real windows (13 m tile)
REAL_NIGHT_FACADES = False                                    # flip on once the night city is QC'd
FACADES_NIGHT = ("Facade013", "Facade017", "Facade012")      # offices at night, lit windows (Emission map)

def real_facade(m, night=False, tile=12.0):
    """Whole-building upgrade: real photographed facades, a different one per building (Object Info random)."""
    sets = []
    for aid in (FACADES_NIGHT if night else FACADES_DAY):
        try:
            mp = acg_maps(aid, "1K"); d = os.path.dirname(mp["diff"])
            em = (glob.glob(os.path.join(d, "*_Emission.jpg")) or [None])[0]
            if em: mp["emit"] = em
            if "diff" in mp: sets.append(mp)
        except Exception as e: print("facade", aid, e)
    if not sets: return False
    nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    geo = nt.nodes.new("ShaderNodeNewGeometry"); sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
    sc.inputs["Scale"].default_value = 1.0 / tile; lk(geo.outputs["Position"], sc.inputs[0])
    oi = nt.nodes.new("ShaderNodeObjectInfo")
    def tex(path, cs):
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = D.images.load(path, check_existing=True)
        try: t.image.colorspace_settings.name = cs
        except Exception: pass
        t.projection = "BOX"; t.projection_blend = 0.05; lk(sc.outputs[0], t.inputs["Vector"]); return t
    def pick(key, cs, sock, typ="RGBA"):
        outs = [tex(st[key], cs).outputs["Color"] if key in st else None for st in sets]
        if not any(outs): return None
        cur = next(o for o in outs if o)
        for k, o in enumerate(outs[1:], 1):
            if o is None: continue
            gt = nt.nodes.new("ShaderNodeMath"); gt.operation = "GREATER_THAN"; gt.inputs[1].default_value = k / len(sets)
            lk(oi.outputs["Random"], gt.inputs[0])
            mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; lk(gt.outputs[0], mx.inputs["Factor"])
            lk(cur, mx.inputs[6]); lk(o, mx.inputs[7]); cur = mx.outputs[2]
        lk(cur, sock); return cur
    pick("diff", "sRGB", b.inputs["Base Color"])
    pick("rough", "Non-Color", b.inputs["Roughness"])
    nm = nt.nodes.new("ShaderNodeNormalMap"); nm.inputs["Strength"].default_value = 0.7
    if pick("nor", "Non-Color", nm.inputs["Color"]): lk(nm.outputs[0], b.inputs["Normal"])
    if night and pick("emit", "sRGB", b.inputs["Emission Color"]): b.inputs["Emission Strength"].default_value = 6.0
    m["ss_real"] = sets[0]["diff"]
    return True

def real_materials(s=None):
    """Every flat kit surface in the scene (SS_* asphalt, concrete, grass, wood, walls...) -> real scanned material."""
    done, used = [], {}
    for m in list(D.materials):
        nm = m.name.lower()
        if not nm.startswith("ss_") or m.get("ss_real") or not m.use_nodes or m.users == 0: continue
        if any(k in nm for k in REAL_SKIP): continue
        if any(n.type == "TEX_IMAGE" for n in m.node_tree.nodes): continue        # already has real maps (Poly Haven ground etc.)
        if "facade" in nm and any(n.type == "TEX_BRICK" for n in m.node_tree.nodes):   # window-pattern buildings -> real facades
            night = not m.name.startswith("SS_RJ")
            if night and not REAL_NIGHT_FACADES: continue     # lit-window night facades: not yet verified in the viewport
            try:
                if real_facade(m, night): done.append("%s <- ambientCG %s" % (m.name, "/".join(FACADES_NIGHT if night else FACADES_DAY)))
            except Exception as e: print("real facade", m.name, e)
            continue
        rule = next((r for r in REAL_MATS if any(w in nm[3:] for w in r[0])), None)
        if rule is None: continue
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b is None: continue
        src_n = next((l.from_node for l in m.node_tree.links if l.to_socket == b.inputs["Base Color"]), None)
        if src_n is not None and src_n.type not in ("MIX", "MIX_RGB", "VALTORGB", "TEX_BRICK"): continue   # unknown recipe: leave it
        col = tuple(b.inputs["Base Color"].default_value[:3])
        mx = next((n for n in m.node_tree.nodes if n.type == "MIX" and n.data_type == "RGBA"), None)
        if b.inputs["Base Color"].is_linked and mx is not None: col = tuple(mx.inputs[6].default_value[:3])
        if b.inputs["Base Color"].is_linked and mx is None:
            rp = next((n for n in m.node_tree.nodes if n.type == "VALTORGB"), None)
            if rp: col = tuple(sum(e.color[i] for e in rp.color_ramp.elements) / len(rp.color_ramp.elements) for i in range(3))
        if rule[1] not in used: used[rule[1]] = real_maps(rule[1], rule[2])
        maps, src = used[rule[1]]
        if not maps: continue
        try:
            if real_surface(m, maps, rule[3], col): done.append("%s <- %s" % (m.name, src))
        except Exception as e: print("real material", m.name, e)
    if s is not None: s["ss_real_mats"] = len(done)
    print("REAL MATERIALS:", len(done)); [print("  ", d) for d in done]
    return done

def zack_pass(s, plan, sf, cams, grp, lt_inner):
    mood = s.get("ss_mood", "day")
    try:
        if addon_pack_missing(): ensure_addon_pack()                      # free add-ons on first build
    except Exception as e: print("addon pack", e)
    try: zack_look(s, mood)
    except Exception as e: print("zack look", e)
    try: apply_moves(s, plan, sf, cams)
    except Exception as e: print("camera moves", e); traceback.print_exc()
    try: zack_camera_energy(s, cams, sf, grp, lt_inner)
    except Exception as e: print("zack camera", e); traceback.print_exc()
    try: _active_cam_proxy(s, rebuild=True)
    except Exception as e: print("cam proxy", e)
    for fn in ZACK_POST:
        try: fn(s, plan, sf, cams, grp)
        except Exception as e: print("zack post", e); traceback.print_exc()


def _ss_extras_before_cams(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events):
    """Hook for the section-11 kits (crowd, set, space ...). Runs after the per-shot cameras exist."""
    for name, fn in EXTRAS:
        try: fn(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events)
        except Exception as e: print("extra '%s' failed" % name, e); traceback.print_exc()

EXTRAS = []          # (name, function) - filled by the kits below
SETS = {}            # filled by the set kits
SPACE_KINDS = {}     # filled by the space kit

def _hero_point(hero):
    from mathutils import Vector
    if HOOK.get("ready") and HOOK.get("O") is not None and HOOK.get("type") not in ("touch_pain", "sleep_pain", "transfusion"):
        return Vector(HOOK["O"])
    p = hero.matrix_world.translation.copy(); p.z = 0.0
    return p

def _face_dir(s, cams, sf, center):
    """Horizontal direction from the action towards where the first camera is (so things are put where we look)."""
    from mathutils import Vector
    try:
        s.frame_set(sf[0][0] + 2); v = cams[0].matrix_world.translation - center; v.z = 0
        if v.length > 1e-3: return v.normalized()
    except Exception: pass
    return Vector((0, -1, 0))

def _reaim_cam(cam, target, offsets, f0, f1, lens=None):
    """Point an existing shot camera at a new target with offsets (start, end) in metres (world axes)."""
    cam.animation_data_clear(); cam.constraints.clear()
    cl = cam.constraints.new("COPY_LOCATION"); cl.target = target; cl.use_offset = True
    for f, v in ((f0, offsets[0]), (f1, offsets[1])):
        cam.location = v; cam.keyframe_insert("location", frame=f)
    set_interp(cam, "BEZIER")
    tr = cam.constraints.new("TRACK_TO"); tr.target = target; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
    cam.data.dof.use_dof = True; cam.data.dof.focus_object = target
    if lens: cam.data.lens = lens

def _focus_empty(name, loc=None, parent=None, bone=None):
    e = D.objects.get(name) or D.objects.new(name, None)
    if e.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(e)
    if parent is not None:
        e.parent = parent
        if bone: e.parent_type = "BONE"; e.parent_bone = bone
        bpy.context.view_layer.update()
        if loc is not None: e.matrix_world = __import__("mathutils").Matrix.Translation(loc)
    elif loc is not None: e.location = loc
    return e

def _human_parts(root):
    kids = [root] + list(root.children_recursive)
    arm = next((o for o in kids if o.type == "ARMATURE"), None)
    return arm, [o for o in kids if o.type == "MESH"]

def _turn_to(root, arm, bm, yaw_target):
    """Rotate a standing human (about Z, around its feet) so its body faces yaw_target (radians)."""
    from mathutils import Matrix, Vector
    bpy.context.view_layer.update()
    up = (_wpos(arm, bm["head"]) - (_wpos(arm, bm["thighl"]) + _wpos(arm, bm["thighr"])) / 2)
    left = _wpos(arm, bm["thighl"]) - _wpos(arm, bm["thighr"])
    fwd = _body_frame(up, left).col[2]; cur = math.atan2(fwd.y, fwd.x)
    piv = root.matrix_world.translation.copy()
    R = Matrix.Translation(piv) @ Matrix.Rotation(yaw_target - cur, 4, "Z") @ Matrix.Translation(-piv)
    root.matrix_world = R @ root.matrix_world; bpy.context.view_layer.update()

# ---------------- CROWD (v2.25): CROWD: 8 | cheer  -> 2-3 different MakeHuman people, copied cheaply, each with its own mocap ----------------
CROWD_ACTIONS = {"cheer": ["wave", "celebrate", "cheer", "clap"], "clap": ["clap", "applaud", "wave"], "wave": ["wave"],
                 "look": ["look around", "look", "searching"], "watch": ["look around", "look", "relaxed"], "scared": ["scared", "surprised"],
                 "walk": ["walk"], "run": ["run", "jog"], "talk": ["talk", "gesture", "conversation"], "stand": ["relaxed", "look around"]}
CROWD_LOOKS = [("mpfb man shoes", "male_casualsuit03"), ("mpfb woman shoes", "female_casualsuit01"), ("mpfb african man shoes", "male_casualsuit05"),
               ("mpfb asian woman shoes", "female_elegantsuit01"), ("mpfb old man shoes", "male_worksuit01"), ("mpfb indian man shoes", "male_casualsuit06")]
CROWD_RX = re.compile(r"\b(crowd|people|everyone|everybody|audience|fans|spectators|onlookers|they all|bheed|log)\b", re.I)

def _tint_clothes(objs, rnd):
    """Give each copied person their own clothes colour (object-linked material copies with a multiply tint)."""
    for o in objs:
        if not re.search(r"suit|shirt|cloth|pants|jeans|dress|shoe|work", o.name.lower()): continue
        for sl in o.material_slots:
            m = sl.material
            if not m or not m.node_tree: continue
            m2 = m.copy(); nt = m2.node_tree
            b = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if b is None: continue
            tint = [rnd.uniform(0.35, 1.0) for _ in range(3)]
            src = b.inputs["Base Color"].links[0].from_socket if b.inputs["Base Color"].links else None
            mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.blend_type = "MULTIPLY"; mx.inputs["Factor"].default_value = 1.0
            if src is not None: nt.links.new(src, mx.inputs[6])
            else: mx.inputs[6].default_value = b.inputs["Base Color"].default_value
            mx.inputs[7].default_value = (*tint, 1); nt.links.new(mx.outputs[2], b.inputs["Base Color"])
            sl.link = "OBJECT"; sl.material = m2

def kit_crowd(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events):
    from mathutils import Vector, Matrix
    cr = plan.get("crowd")
    if not cr: return
    n = max(2, min(16, int(cr.get("n", 6)))); act = (cr.get("action") or "cheer").lower().strip()
    words = CROWD_ACTIONS.get(act, [act]); walking = act in ("walk", "run")
    C = coll("SS_CROWD"); rnd = random.Random(5)
    center = _hero_point(hero); fwd = _face_dir(s, cams, sf, center); side = fwd.cross(Vector((0, 0, 1))).normalized()
    set_status("Bheed ban rahi hai (%d log) ..." % n)
    nb = min(3, n); bases = []
    for k in range(nb):
        desc, cl = CROWD_LOOKS[k % len(CROWD_LOOKS)]
        rt = D.objects.new("SS_CROWD_%02d" % k, None); C.objects.link(rt)
        try: mpfb_actor(desc, rt, face=False, clothes_name=cl)
        except Exception as e: print("crowd person failed", e); continue
        for o in rt.children_recursive:
            for c_ in list(o.users_collection): c_.objects.unlink(o)
            C.objects.link(o)
        bases.append(rt)
    if not bases: return
    people = list(bases)
    for i in range(nb, n):                                 # cheap copies: own armature (own pose), shared mesh data
        b = bases[i % nb]; arm, meshes = _human_parts(b)
        rt = D.objects.new("SS_CROWD_%02d" % i, None); C.objects.link(rt); rt.matrix_world = b.matrix_world.copy()
        a2 = arm.copy(); C.objects.link(a2); a2.parent = rt; a2.matrix_parent_inverse = arm.matrix_parent_inverse.copy()
        a2.animation_data_clear(); new_m = []
        for mo in meshes:
            m2 = mo.copy(); C.objects.link(m2); m2.parent = a2 if mo.parent == arm else rt
            m2.matrix_parent_inverse = mo.matrix_parent_inverse.copy()
            for md in m2.modifiers:
                if md.type == "ARMATURE": md.object = a2
            new_m.append(m2)
        _tint_clothes(new_m, rnd); people.append(rt)
    for b in bases[1:]: _tint_clothes(_human_parts(b)[1], rnd)
    # layout: two loose rows behind the hero, facing the camera side (spectators)
    per_row = max(2, (n + 1) // 2); gap = 0.85
    for i, rt in enumerate(people):
        row, col = divmod(i, per_row)
        x = (col - (per_row - 1) / 2) * gap + rnd.uniform(-0.15, 0.15) + (0.4 if row % 2 else 0)
        d = 2.6 + row * 0.95 + rnd.uniform(-0.15, 0.15)
        p = center - fwd * d + side * x; p.z = center.z
        rt.location = p; sc_ = rnd.uniform(0.94, 1.06); rt.scale = (sc_,) * 3
        arm, meshes = _human_parts(rt); bm = _bone_map(arm)
        if all(k in bm for k in ("head", "thighl", "thighr")):
            yaw = math.atan2(fwd.y, fwd.x) + rnd.uniform(-0.35, 0.35)
            look_at = (center - p); look_at.z = 0
            if not walking and look_at.length > 0.1: yaw = math.atan2(-look_at.y, -look_at.x) + math.pi + rnd.uniform(-0.25, 0.25)
            _turn_to(rt, arm, bm, yaw)
    if HOOK.get("type") == "roof_jump" and HOOK.get("edge") is not None:      # onlookers on the pavement, watching the landing spot
        ed = HOOK["edge"]; land = Vector((ed.x, ed.y - 3.2, HOOK["O"].z)); spots = []
        for i, rt in enumerate(people):
            for _try in range(40):
                a = rnd.uniform(math.radians(15), math.radians(165)); r = rnd.uniform(2.4, 5.5)   # between the landing spot and the building
                p = land + Vector((math.cos(a) * r * 1.3, math.sin(a) * r * 0.5, 0)); p.y = min(p.y, ed.y - 0.9)
                if all((p - q).length > 0.9 for q in spots): break
            spots.append(p); p.z = HOOK["O"].z + 0.12; rt.location = p
            arm, meshes = _human_parts(rt); bm = _bone_map(arm)
            if all(k in bm for k in ("head", "thighl", "thighr")):
                lv = land - p; _turn_to(rt, arm, bm, math.atan2(lv.y, lv.x) + rnd.uniform(-0.2, 0.2))
    # motion: a different clip per person, different start, a touch faster/slower
    clips = []
    for trial, desc in pick_mocap(words, n=8):
        src = bvh_source(trial)
        if src is not None: clips.append(src)
        if len(clips) >= 5: break
    done = 0
    for i, rt in enumerate(people):
        arm, meshes = _human_parts(rt); bm = _bone_map(arm)
        if not clips or not all(k in bm for k in ("thighl", "thighr", "shinl", "footl", "head")): continue
        src = clips[i % len(clips)]
        try:
            st = rnd.uniform(0, max(0.0, src["n"] * src["ft"] - frames / 30.0 - 0.5)) if src["n"] * src["ft"] > frames / 30.0 else 0.0
            done += 1 if mocap_apply_src(arm, bm, src, 1, frames, root_motion=walking, src_start=st, speed=rnd.uniform(0.9, 1.1), step=2) else 0
        except Exception as e: print("crowd mocap", i, e)
    # shots that talk about the crowd look at the crowd
    cc = sum((rt.location for rt in people), Vector()) / len(people); cc.z += 1.4
    tgt = _focus_empty("SS_FOCUS_CROWD", cc)
    width = max(2.5, per_row * gap)
    for i, sh in enumerate(shots):
        if grp[i] == "norm" and CROWD_RX.search(sh.get("narration", "")):
            a = fwd * (1.25 * width) + side * (0.25 * width) + Vector((0, 0, -0.55)); b = fwd * (1.05 * width) + side * (0.1 * width) + Vector((0, 0, -0.45))
            _reaim_cam(cams[i], tgt, (tuple(a), tuple(b)), sf[i][0], sf[i][1], lens=30)
    HOOK["crowd"] = (len(people), done, [c_["name"] for c_ in clips])
    set_status("Bheed: %d log, %d pe asli mocap" % (len(people), done))

EXTRAS.append(("crowd", kit_crowd))

# ---------------- HANDS (v2.25): finger poses + reach (IK) + a camera that stays on the hand ----------------
HAND_POSES = {   # degrees per joint (01, 02, 03), curled towards the palm
    "relaxed": dict(thumb=(8, 10, 6), index=(12, 15, 10), middle=(15, 18, 12), ring=(18, 20, 14), pinky=(20, 22, 15)),
    "open":    dict(thumb=(0, 0, 0), index=(0, 0, 0), middle=(0, 0, 0), ring=(0, 0, 0), pinky=(0, 0, 0)),
    "fist":    dict(thumb=(30, 40, 30), index=(80, 95, 70), middle=(82, 95, 70), ring=(85, 95, 70), pinky=(85, 95, 70)),
    "grab":    dict(thumb=(25, 25, 15), index=(45, 50, 30), middle=(50, 55, 35), ring=(55, 55, 35), pinky=(55, 55, 35)),
    "point":   dict(thumb=(30, 40, 25), index=(0, 0, 0), middle=(80, 95, 70), ring=(85, 95, 70), pinky=(85, 95, 70)),
    "pinch":   dict(thumb=(25, 30, 20), index=(40, 45, 30), middle=(60, 70, 50), ring=(70, 80, 60), pinky=(75, 85, 60)),
    "hold":    dict(thumb=(20, 30, 20), index=(30, 40, 25), middle=(45, 55, 35), ring=(75, 85, 60), pinky=(80, 90, 65)),
}
HAND_FX = {"hand_grab": "grab", "hand_point": "point", "hand_pinch": "pinch", "hand_hold": "hold", "hand_open": "open",
           "hand_fist": "fist", "hand_write": "hold"}
for _k, _w in (("hand_point", ["points at", "pointing at", "points to"]), ("hand_grab", ["picks up", "grabs the", "grabs a", "takes the"]),
               ("hand_pinch", ["pinches", "pinch it"]), ("hand_hold", ["holds the", "holding the", "holds a"]),
               ("hand_write", ["writes", "writing", "signs the"]), ("hand_fist", ["clenches", "makes a fist"]), ("hand_open", ["opens his hand", "opens her hand", "lets go"])):
    FX_WORDS[_k] = _w
    if _k not in FX_LIST: FX_LIST.append(_k)

def _finger_bones(arm, side):
    """{'index': [b1, b2, b3], ...} for one hand, any rig that names fingers thumb/index/middle/ring/pinky + 1..3 + l/r."""
    out = {}
    for pb in arm.pose.bones:
        n = pb.name.lower().replace("mixamorig:", "")
        m_ = re.search(r"(thumb|index|middle|ring|pinky)[_.]?0?([123])[_.]?(l|r|left|right)\b", n) or \
             re.search(r"(left|right)hand(thumb|index|middle|ring|pinky)([123])", n)
        if not m_: continue
        if m_.group(1) in ("left", "right"): sd, fg, j = m_.group(1)[0], m_.group(2), int(m_.group(3))
        else: fg, j, sd = m_.group(1), int(m_.group(2)), m_.group(3)[0]
        if sd != side: continue
        out.setdefault(fg, [None, None, None])[j - 1] = pb
    return {k: [b for b in v if b is not None] for k, v in out.items() if any(v)}

def _curl_axes(arm, fingers, hand_pb, side):
    """For every finger bone: the local axis + sign that bends it towards the palm (works for any rig orientation)."""
    from mathutils import Vector
    def h(pb): return pb.bone.head_local
    try:
        F = (h(fingers["middle"][0]) - hand_pb.bone.head_local).normalized()
        Lt = (h(fingers["index"][0]) - h(fingers["pinky"][0])).normalized()
    except Exception: return {}
    palm = F.cross(Lt) * (1 if side == "l" else -1)
    ax = {}
    for fg, bones in fingers.items():
        for pb in bones:
            M = pb.bone.matrix_local.to_3x3(); X, Z = M.col[0], M.col[2]
            if abs(palm.dot(Z)) >= abs(palm.dot(X)): ax[pb.name] = (0, 1 if palm.dot(Z) > 0 else -1)     # rot about X moves the tip to +Z
            else: ax[pb.name] = (2, 1 if palm.dot(X) < 0 else -1)                                       # rot about Z moves the tip to -X
    return ax

def hand_pose_keys(arm, side, pose, f, axes=None, fingers=None):
    from mathutils import Euler
    fingers = fingers or _finger_bones(arm, side); P = HAND_POSES.get(pose, HAND_POSES["relaxed"])
    if axes is None:
        bm = _bone_map(arm); hp = arm.pose.bones.get(bm.get("hand" + side)) if bm.get("hand" + side) else None
        if hp is None: return 0
        axes = _curl_axes(arm, fingers, hp, side)
    n = 0
    for fg, bones in fingers.items():
        for j, pb in enumerate(bones):
            if pb.name not in axes: continue
            i_, sg = axes[pb.name]; e = Euler((0, 0, 0)); e[i_] = math.radians(P.get(fg, (0, 0, 0))[min(j, 2)]) * sg
            pb.rotation_mode = "QUATERNION"; pb.rotation_quaternion = e.to_quaternion(); pb.keyframe_insert("rotation_quaternion", frame=int(f)); n += 1
    return n

def hand_shot(s, arm, i, fx_name, f0, f1, cam, prop=None, side="r"):
    """One hand shot: fingers go into the pose, the hand reaches (to the prop or in front of the chest), the camera
    holds on the hand from the side, close."""
    from mathutils import Vector
    bm = _bone_map(arm); hb = bm.get("hand" + side); fa = bm.get("forearm" + side)
    if not hb or not fa: return False
    fingers = _finger_bones(arm, side); hp = arm.pose.bones[hb]
    axes = _curl_axes(arm, fingers, hp, side)
    pose = HAND_FX.get(fx_name, "grab")
    s.frame_set(f0); Mw = arm.matrix_world
    chest = Mw @ arm.pose.bones[(bm.get("spines") or [bm["head"]])[-1]].head
    up = (Mw @ arm.pose.bones[bm["head"]].head - (Mw @ arm.pose.bones[bm["thighl"]].head + Mw @ arm.pose.bones[bm["thighr"]].head) / 2)
    left = Mw @ arm.pose.bones[bm["thighl"]].head - Mw @ arm.pose.bones[bm["thighr"]].head
    B = _body_frame(up, left); fwdv, leftv = B.col[2], B.col[0]
    sgn = 1 if side == "l" else -1
    if prop is not None: goal = prop.matrix_world.translation.copy() + Vector((0, 0, 0.04))
    elif pose == "point": goal = chest + fwdv * 0.55 + leftv * sgn * 0.25 + Vector((0, 0, 0.25))
    else: goal = chest + fwdv * 0.38 + leftv * sgn * 0.12 + Vector((0, 0, -0.12))
    tgt = D.objects.new("SS_HAND_TGT_%02d" % (i + 1), None); coll("SS_CAMERAS").objects.link(tgt); tgt.location = goal
    pole = D.objects.new("SS_HAND_POLE_%02d" % (i + 1), None); coll("SS_CAMERAS").objects.link(pole)
    pole.location = chest + leftv * sgn * 0.7 - fwdv * 0.4 + Vector((0, 0, -0.5))
    ik = arm.pose.bones[fa].constraints.new("IK"); ik.name = "SS_HandIK_%02d" % (i + 1)
    ik.target = tgt; ik.pole_target = pole; ik.chain_count = 2; ik.pole_angle = math.radians(-90)
    for f, v in ((max(1, f0 - 8), 0.0), (f0 + 6, 1.0), (f1, 1.0), (f1 + 8, 0.0)):
        ik.influence = v; ik.keyframe_insert("influence", frame=f)
    HAND_EVENTS.setdefault(arm.name + side, []).extend([(max(1, f0 - 2), "relaxed"), (f0 + 8, pose), (f1, pose), (f1 + 10, "relaxed")])
    if prop is not None and pose in ("grab", "hold", "pinch"):      # the object goes with the hand once it is held
        ch = prop.constraints.new("CHILD_OF"); ch.target = arm; ch.subtarget = hb
        s.frame_set(f0 + 10); bpy.context.view_layer.update()
        ch.inverse_matrix = (arm.matrix_world @ arm.pose.bones[hb].matrix).inverted()
        ch.influence = 0.0; ch.keyframe_insert("influence", frame=f0 + 9); ch.influence = 1.0; ch.keyframe_insert("influence", frame=f0 + 10)
    s.frame_set(f0 + 8); bpy.context.view_layer.update()
    hpos = arm.matrix_world @ arm.pose.bones[hb].tail
    foc = _focus_empty("SS_FOCUS_HAND_%02d" % (i + 1), hpos, arm, hb)
    a = fwdv * 0.42 + leftv * sgn * 0.32 + Vector((0, 0, 0.08)); b = fwdv * 0.3 + leftv * sgn * 0.24 + Vector((0, 0, 0.05))
    _reaim_cam(cam, foc, (tuple(a), tuple(b)), f0, f1, lens=60)
    cam.data.dof.aperture_fstop = 2.8
    return True

HAND_EVENTS = {}

def _flush_hand_events(arm):
    """Write all finger keys at once; a 'relaxed' key that falls inside / right next to another hand shot is dropped,
    so back-to-back hand shots go straight from one pose to the next."""
    for side in "lr":
        ev = sorted(HAND_EVENTS.pop(arm.name + side, []))
        if not ev: continue
        hard = [f for f, p in ev if p != "relaxed"]
        ev = [(f, p) for f, p in ev if p != "relaxed" or all(abs(f - h) > 14 for h in hard)]
        fingers = _finger_bones(arm, side); bm = _bone_map(arm); hp = arm.pose.bones.get(bm.get("hand" + side) or "")
        if hp is None: continue
        axes = _curl_axes(arm, fingers, hp, side)
        for f, p in ev: hand_pose_keys(arm, side, p, f, axes, fingers)

def kit_hands(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events):
    todo = [(i, x) for i, (f0, f1, fx) in enumerate(sf) for x in fx if x in HAND_FX and grp[i] == "norm"]
    if not todo: return
    HAND_EVENTS.clear()
    arm, bm = _actor_rig()
    if arm is None: print("hands: no human with a face rig"); return
    props = [o for o in D.objects if o.name.startswith("ROOT_") and o.get("ss_role") == "prop"]
    n = 0
    for i, x in todo:
        try: n += 1 if hand_shot(s, arm, i, x, sf[i][0], sf[i][1], cams[i], props[0] if props and x in ("hand_grab", "hand_hold", "hand_pinch") else None) else 0
        except Exception as e: print("hand shot", i, e); traceback.print_exc()
    _flush_hand_events(arm)
    HOOK["hands"] = n

EXTRAS.append(("hands", kit_hands))

# ---------------- TWO PEOPLE (v2.25): handshake / pull up / pass a drink - recorded TOGETHER (CMU pairs 18+19, 22+23) ----------------
PAIR_FX = {"shake_hands": ("18_01", "19_01"), "pull_up": ("22_01", "23_01"), "pass_object": ("22_13", "23_13"), "pull_arm": ("18_05", "19_05")}
for _k, _w in (("shake_hands", ["shakes his hand", "shakes her hand", "shake hands", "shakes hands", "handshake"]),
               ("pull_up", ["pulls him up", "pulls her up", "helps him up", "helps her up"]),
               ("pass_object", ["hands him", "hands her", "passes him", "passes her", "gives him", "gives her"]),
               ("pull_arm", ["pulls him by", "pulls her by", "drags him", "drags her"])):
    FX_WORDS[_k] = _w
    if _k not in FX_LIST: FX_LIST.append(_k)

def kit_pair(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events):
    from mathutils import Vector, Matrix
    todo = [(i, x) for i, (f0, f1, fx) in enumerate(sf) for x in fx if x in PAIR_FX]
    if not todo: return
    arm1, bm1 = _actor_rig()
    if arm1 is None: print("pair: no main human"); return
    r1 = arm1.parent if arm1.parent is not None else arm1
    while r1.parent is not None and not r1.name.startswith(("ROOT_", "SS_")): r1 = r1.parent
    # the second person
    rt2 = D.objects.new("SS_PERSON2", None); coll("SS_ASSETS").objects.link(rt2)
    who = (plan.get("actor2") or "mpfb woman")
    mpfb_actor(who, rt2, face=True, clothes_name=None)
    arm2, _ = _human_parts(rt2); bm2 = _bone_map(arm2)
    for i, x in todo[:3]:
        f0, f1 = sf[i][0], sf[i][1]
        j = i
        while j + 1 < len(shots) and not sf[j + 1][2] and (shots[j + 1].get("narration") or "")[:1].islower(): j += 1
        f1 = sf[j][1]
        ta, tb = PAIR_FX[x]; sa, sb = bvh_source(ta), bvh_source(tb)
        if sa is None or sb is None: print("pair clip missing", ta, tb); continue
        dur = (f1 - f0) / 30.0; st = max(0.0, sa["n"] * sa["ft"] - dur - 0.3)
        k0 = int(round(st / sa["ft"])); A0 = sa["pos"](k0); B0 = sb["pos"](int(round(st / sb["ft"])))
        ia, ib = sa["idx"], sb["idx"]
        ha = (A0[ia["LeftUpLeg"]] + A0[ia["RightUpLeg"]]) / 2; hb_ = (B0[ib["LeftUpLeg"]] + B0[ib["RightUpLeg"]]) / 2
        fa = _body_frame(A0[ia["Neck"]] - ha, A0[ia["LeftUpLeg"]] - A0[ia["RightUpLeg"]]).col[2]
        fb = _body_frame(B0[ib["Neck"]] - hb_, B0[ib["LeftUpLeg"]] - B0[ib["RightUpLeg"]]).col[2]
        # source is Y-up: horizontal plane = X/Z. Scene rotation R maps source horizontal -> scene XY, actor 1 keeps its facing.
        def h2(v): return Vector((v.x, -v.z))                                  # source (x, z) -> scene (x, y)
        s.frame_set(f0); bpy.context.view_layer.update()
        up1 = _wpos(arm1, bm1["head"]) - (_wpos(arm1, bm1["thighl"]) + _wpos(arm1, bm1["thighr"])) / 2
        f1w = _body_frame(up1, _wpos(arm1, bm1["thighl"]) - _wpos(arm1, bm1["thighr"])).col[2]
        yaw1 = math.atan2(f1w.y, f1w.x); ya = math.atan2(h2(fa).y, h2(fa).x); rot = yaw1 - ya
        R2 = Matrix.Rotation(rot, 2)
        leg_s = (A0[ia["LeftUpLeg"]] - A0[ia["LeftLeg"]]).length + (A0[ia["LeftLeg"]] - A0[ia["LeftFoot"]]).length
        leg_t = (_wpos(arm1, bm1["thighl"]) - _wpos(arm1, bm1["shinl"])).length + (_wpos(arm1, bm1["shinl"]) - _wpos(arm1, bm1["footl"])).length
        sc_ = leg_t / max(1e-6, leg_s)
        d = R2 @ (h2(hb_) - h2(ha)) * sc_
        p1 = r1.matrix_world.translation
        rt2.location = (p1.x + d.x, p1.y + d.y, p1.z); bpy.context.view_layer.update()
        yb = math.atan2(h2(fb).y, h2(fb).x) + rot
        _turn_to(rt2, arm2, bm2, yb)
        n1 = mocap_apply_src(arm1, bm1, sa, f0, f1, root_motion=True, src_start=st, step=1)
        n2 = mocap_apply_src(arm2, bm2, sb, f0, f1, root_motion=True, src_start=st, step=1)
        # camera: side-on to the line between them, at hand height
        s.frame_set(f1 - 10); bpy.context.view_layer.update()
        c1 = arm1.matrix_world @ arm1.pose.bones[bm1["handr"]].head if "handr" in bm1 else p1
        c2 = arm2.matrix_world @ arm2.pose.bones[bm2["handr"]].head if "handr" in bm2 else rt2.location
        mid = (c1 + c2) / 2; line = (c2 - c1); line.z = 0
        perp = Vector((-line.y, line.x, 0)).normalized() if line.length > 1e-3 else Vector((0, -1, 0))
        if perp.dot(_face_dir(s, cams, sf, mid)) < 0: perp = -perp
        foc = _focus_empty("SS_FOCUS_PAIR_%02d" % (i + 1), mid)                 # rides the midpoint between their two right hands
        foc.constraints.clear()
        for k_, (ar_, bm_) in enumerate(((arm1, bm1), (arm2, bm2))):
            cn = foc.constraints.new("COPY_LOCATION"); cn.target = ar_; cn.subtarget = bm_.get("handr") or bm_.get("head")
            cn.influence = 1.0 if k_ == 0 else 0.5
        for q in range(i, j + 1):
            k1 = (q - i) / max(1, j - i + 1); k2 = (q - i + 1) / max(1, j - i + 1)
            _reaim_cam(cams[q], foc, (tuple(perp * (2.5 - 0.7 * k1) + Vector((0, 0, 0.1))), tuple(perp * (2.5 - 0.7 * k2) + Vector((0, 0, 0.05)))),
                       sf[q][0], sf[q][1], lens=32)
        HOOK.setdefault("pair", []).append((i + 1, x, sa["name"], sb["name"], n1, n2))

EXTRAS.append(("pair", kit_pair))

# ======================= PRE-KITS: run before the cameras exist (they may give the scene its hero) =======================
EXTRAS_PRE = []

def _ph_model(uid, size, name):
    """Download (cached) a CC0 Poly Haven model and import it, longest side = size metres, standing on z=0 at the origin."""
    folder = os.path.join(os.path.expanduser("~"), "ShortsStudio", "library", "ph_" + uid); os.makedirs(folder, exist_ok=True)
    hit = glob.glob(os.path.join(folder, "*.blend"))
    info = {"blend": hit[0]} if hit else fetch_polyhaven({"uid": uid, "kind": "model", "name": name}, folder, {"tex_res": "1k"})
    return import_model(info, size, name)

def _set_mat(name, col, rough=0.8, noise=0.0, scale=4.0):
    m = principled_mat(name, col, rough=rough)
    if noise:
        nt = m.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"); lk = nt.links.new
        tx = nt.nodes.new("ShaderNodeTexNoise"); tx.inputs["Scale"].default_value = scale; tx.inputs["Detail"].default_value = 6
        mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.blend_type = "MULTIPLY"
        lk(tx.outputs["Fac"], mx.inputs["Factor"]); mx.inputs[6].default_value = (*col, 1); mx.inputs[7].default_value = tuple(c * (1 - noise) for c in col) + (1,)
        lk(mx.outputs[2], b.inputs["Base Color"])
        bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.25 * noise * 3; lk(tx.outputs["Fac"], bp.inputs["Height"]); lk(bp.outputs[0], b.inputs["Normal"])
    return m

# ---------------- SETS (v2.25): SET: living_room | kitchen | classroom | hospital | stadium | trench ----------------
# (Poly Haven model id, longest side m, x, y, yaw deg, sits-on-index or None)  - set space: -Y faces the camera, back wall at +Y
SETS.update({
    "living_room": dict(walls=(0.82, 0.76, 0.68), floor=(0.36, 0.22, 0.13), light="warm", items=[
        ("Sofa_01", 2.1, 0.0, 2.05, 0, None), ("CoffeeTable_01", 1.1, 0.0, 0.85, 0, None), ("ArmChair_01", 0.95, -1.9, 0.7, 55, None),
        ("wooden_bookshelf_worn", 1.9, 2.05, 2.25, 0, None), ("side_table_01", 0.55, -1.3, 2.15, 0, None), ("modern_ceiling_lamp_01", 0.55, 0.0, 0.9, 0, "ceiling")]),
    "kitchen": dict(walls=(0.86, 0.86, 0.8), floor=(0.55, 0.53, 0.5), light="warm", items=[
        ("electric_stove", 0.85, -1.6, 2.2, 0, None), ("modern_wooden_cabinet", 1.5, 0.15, 2.25, 0, None), ("steel_frame_shelves_01", 1.8, 1.85, 2.3, 0, None),
        ("dining_table", 1.6, 0.6, 0.25, 0, None), ("painted_wooden_chair_01", 0.95, -0.35, 0.25, 90, None), ("painted_wooden_chair_01", 0.95, 1.55, 0.25, -90, None),
        ("pot_enamel_01", 0.32, -1.6, 2.2, 0, 0), ("wooden_cutting_board", 0.4, 0.5, 0.25, 0, 3)]),
    "classroom": dict(walls=(0.78, 0.8, 0.7), floor=(0.4, 0.3, 0.2), light="day", board=True, items=[
        ("SchoolDesk_01", 1.0, -1.3, 0.6, 180, None), ("SchoolDesk_01", 1.0, 0.0, 0.6, 180, None), ("SchoolDesk_01", 1.0, 1.3, 0.6, 180, None),
        ("SchoolDesk_01", 1.0, -1.3, -0.7, 180, None), ("SchoolDesk_01", 1.0, 0.0, -0.7, 180, None), ("SchoolDesk_01", 1.0, 1.3, -0.7, 180, None)]),
    "hospital": dict(walls=(0.78, 0.88, 0.86), floor=(0.7, 0.72, 0.72), light="cold", iv=True, items=[
        ("vintage_day_bed", 2.0, 0.0, 1.4, 90, None), ("side_table_01", 0.55, 1.35, 1.9, 0, None)]),
    "stadium": dict(stadium=True, light="flood", items=[]),
    "trench": dict(trench=True, light="dusk", items=[]),
})
SET_WORDS = {"living_room": r"living room|sofa|couch|lounge", "kitchen": r"kitchen|stove|cooking|fridge", "classroom": r"classroom|class room|school|teacher",
             "hospital": r"hospital|ward|patient|doctor|nurse", "stadium": r"stadium|arena|football|soccer|cricket|match|crowd cheers", "trench": r"trench|world war|ww1|soldiers?|battlefield"}

def _room_shell(C, R, spec):
    """Floor + back wall + left wall (open on the camera side and on the right so every camera has room) + window light."""
    from mathutils import Vector
    fl = _set_mat("SS_SET_Floor", spec["floor"], 0.55, 0.35, 9.0); wl = _set_mat("SS_SET_Wall", spec["walls"], 0.85, 0.12, 2.0)
    out = []
    for nm, loc, dims, m in (("Floor", (0, -0.25, -0.023), (6.4, 6.0, 0.05), fl), ("WallBack", (0, 2.75, 1.4), (6.4, 0.12, 2.9), wl),
                             ("WallLeft", (-3.15, -0.2, 1.4), (0.12, 6.0, 2.9), wl), ("Skirting", (0, 2.68, 0.05), (6.4, 0.02, 0.1), principled_mat("SS_SET_Skirt", (0.9, 0.9, 0.88), rough=0.4))):
        o = _box("SS_SET_" + nm, C, R @ Vector(loc), dims, m); o.rotation_euler.z = R.to_euler().z; o.location = R @ Vector(loc); out.append(o)
    win = D.objects.new("SS_SET_WindowGlow", D.meshes.get("SS_SET_WinMe") or _plane_mesh("SS_SET_WinMe", 1.4, 1.2)); C.objects.link(win)
    win.data.materials.clear(); win.data.materials.append(principled_mat("SS_SET_WinM", (1, 1, 1), emit=(1.0, 0.95, 0.85), emit_strength=6.0))
    win.location = R @ Vector((-3.08, 0.6, 1.55)); win.rotation_euler = (math.radians(90), 0, R.to_euler().z + math.radians(90))
    ld = D.lights.new("SS_SET_WindowLight", "AREA"); ld.shape = "RECTANGLE"; ld.size, ld.size_y = 1.4, 1.2; ld.energy = 600; ld.color = (1.0, 0.94, 0.85)
    lo = D.objects.new("SS_SET_WindowLight", ld); C.objects.link(lo); lo.location = R @ Vector((-3.0, 0.6, 1.55))
    lo.rotation_euler = (0, math.radians(-90), R.to_euler().z)
    return out

def _plane_mesh(name, w, h):
    import bmesh
    me = D.meshes.get(name)
    if me: return me
    bm = bmesh.new(); vs = [bm.verts.new((x * w / 2, y * h / 2, 0)) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))]; bm.faces.new(vs)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free(); return me

def _stadium(C, R, O):
    from mathutils import Vector
    import bmesh
    grass = _set_mat("SS_SET_Pitch", (0.12, 0.32, 0.08), 0.8, 0.35, 0.8)
    pitch = _box("SS_SET_Pitch", C, O + Vector((0, 0, -0.03)), (70, 50, 0.06), grass)
    seatm = [principled_mat("SS_SET_Seat%d" % k, c, rough=0.5) for k, c in enumerate(((0.75, 0.08, 0.06), (0.06, 0.2, 0.6), (0.9, 0.9, 0.9)))]
    fan = D.meshes.get("SS_SET_FanMe") or _icosphere_mesh("SS_SET_FanMe", 1)
    rnd = random.Random(3); cols = [principled_mat("SS_SET_Fan%d" % k, (rnd.random(), rnd.random(), rnd.random()), rough=0.7) for k in range(6)]
    for side in (-1, 1):                                 # two long stands, stepped, full of tiny fans (far away = instancing is enough)
        for row in range(10):
            y = side * (27 + row * 0.9); z = 0.45 * row
            st = _box("SS_SET_Step_%d_%d" % (side, row), C, O + R @ Vector((0, y, z)), (66, 0.9, 0.45), seatm[row % 3])
            for k in range(30):
                f = D.objects.new("SS_SET_Fan", fan); C.objects.link(f)
                if not f.data.materials: f.data.materials.append(cols[0])
                f.material_slots[0].link = "OBJECT"; f.material_slots[0].material = cols[rnd.randrange(6)]
                f.location = O + R @ Vector((-32 + k * 2.2 + rnd.uniform(-0.4, 0.4), y, z + 0.75)); f.scale = (0.22, 0.22, 0.42)
    for k, (x, y) in enumerate(((-34, -30), (34, -30), (-34, 30), (34, 30))):
        try:
            fl = _ph_model("flood_lights", 4.0, "flood lights %d" % k)
            fl.location = O + R @ Vector((x, y, 16)); fl.rotation_euler.z = math.atan2(-y, -x) + R.to_euler().z
        except Exception as e: print("flood light model", e)
        ld = D.lights.new("SS_SET_Flood%d" % k, "SPOT"); ld.energy = 120000; ld.spot_size = math.radians(70); ld.color = (1.0, 0.97, 0.9)
        lo = D.objects.new("SS_SET_Flood%d" % k, ld); C.objects.link(lo); lo.location = O + R @ Vector((x, y, 18))
        tr = lo.constraints.new("TRACK_TO"); tg = _focus_empty("SS_SET_FloodAim", O); tr.target = tg; tr.track_axis = "TRACK_NEGATIVE_Z"; tr.up_axis = "UP_Y"
    for x in (-25, 0, 25):                               # white pitch lines
        _box("SS_SET_Line", C, O + R @ Vector((x, 0, 0.005)), (0.12, 48, 0.01), principled_mat("SS_SET_LineM", (0.95, 0.95, 0.95), rough=0.6))

def _trench(C, R, O):
    from mathutils import Vector
    dirt = _set_mat("SS_SET_Dirt", (0.22, 0.16, 0.1), 0.95, 0.5, 1.5)
    tx = D.textures.get("SS_SET_DirtTex") or D.textures.new("SS_SET_DirtTex", "CLOUDS"); tx.noise_scale = 0.6
    for side in (-1, 1):                                 # two earth walls along X, lumpy
        w = _box("SS_SET_TrenchWall%d" % side, C, O + R @ Vector((0, side * 1.15, 0.9)), (24, 0.8, 2.2), dirt)
        sd = w.modifiers.new("Sub", "SUBSURF"); sd.levels = sd.render_levels = 3
        dp = w.modifiers.new("Lumps", "DISPLACE"); dp.texture = tx; dp.strength = 0.25; dp.texture_coords = "GLOBAL"
    wood = _set_mat("SS_SET_Plank", (0.3, 0.2, 0.12), 0.85, 0.4, 12)
    for k in range(40):                                  # duckboards
        _box("SS_SET_Duck", C, O + R @ Vector((-11.8 + k * 0.6, 0, 0.04)), (0.12, 1.0, 0.05), wood)
    for k in range(9):                                   # revetment posts
        for side in (-1, 1):
            _box("SS_SET_Post", C, O + R @ Vector((-11 + k * 2.7, side * 0.72, 0.9)), (0.12, 0.12, 1.9), wood)
    bag = _set_mat("SS_SET_Bag", (0.45, 0.38, 0.26), 0.95, 0.4, 20)
    rnd = random.Random(9)
    for side in (-1, 1):                                 # sandbags on the rim
        for k in range(34):
            b = _box("SS_SET_Bag", C, O + R @ Vector((-11.5 + k * 0.7, side * 0.95, 2.05 + rnd.uniform(0, 0.08))), (0.6, 0.34, 0.2), bag, bevel=0.06)
            b.rotation_euler.z = R.to_euler().z + rnd.uniform(-0.15, 0.15)
    mud = _set_mat("SS_SET_Mud", (0.12, 0.09, 0.06), 0.35, 0.3, 3)
    _box("SS_SET_TrenchFloor", C, O + Vector((0, 0, -0.02)), (26, 2.6, 0.04), mud)
    _box("SS_SET_NoMansLand", C, O + Vector((0, 0, 2.0)), (60, 60, 0.02), dirt)

def _set_items(C, R, O, spec, rnd):
    from mathutils import Vector
    placed = []
    for uid, size, x, y, yaw, on in spec.get("items", []):
        try: r = _ph_model(uid, size, uid.replace("_", " "))
        except Exception as e: print("set item", uid, e); placed.append(None); continue
        if r is None: placed.append(None); continue
        for o in [r] + list(r.children_recursive):
            for c_ in list(o.users_collection): c_.objects.unlink(o)
            C.objects.link(o)
        z = 0.0
        if on == "ceiling": z = 2.75 - max(0.3, size * 0.8)
        elif isinstance(on, int) and on < len(placed) and placed[on] is not None:
            bpy.context.view_layer.update(); ms = [o for o in placed[on].children_recursive if o.type == "MESH"]
            if ms: z = bbox_world(ms)[1].z - O.z
        r.location = O + R @ Vector((x, y, 0)) + Vector((0, 0, z)); r.rotation_euler.z = R.to_euler().z + math.radians(yaw)
        placed.append(r)
    return placed

def pre_set(s, plan, env, heroes, frames):
    from mathutils import Vector, Matrix
    name = plan.get("set") or ""
    if not name:
        txt = " ".join(sh.get("narration", "") for sh in plan.get("shots", [])) + " " + (plan.get("titles") or [""])[0]
        name = next((k for k, rx in SET_WORDS.items() if re.search(rx, txt, re.I) and plan.get("auto_set")), "")
    if name not in SETS: return
    spec = SETS[name]; C = coll("SS_SET"); rnd = random.Random(4)
    O = Vector(HOOK_AT) if (plan.get("hook") or {}).get("type") in ("lion_attack",) else Vector((0, 0, 0))
    R = Matrix.Identity(3)                    # the camera presets look from -Y: the set's open side is already -Y
    set_status("Set ban raha hai: %s ..." % name)
    if spec.get("stadium"): _stadium(C, R, O)
    elif spec.get("trench"): _trench(C, R, O)
    else:
        _room_shell(C, R, spec)
        if spec.get("board"):
            _box("SS_SET_Board", C, O + Vector((0, 2.68, 1.5)), (2.6, 0.03, 1.1), principled_mat("SS_SET_BoardM", (0.05, 0.16, 0.1), rough=0.9))
        if spec.get("iv"):
            met = principled_mat("SS_SET_Steel", (0.8, 0.8, 0.82), rough=0.25); _sock(next(n for n in met.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 1.0)
            _cyl_obj("SS_SET_IVPole", C, 0.015, 1.9, 12).location = O + Vector((1.2, 0.9, 0.95))
            bagm = principled_mat("SS_SET_IVBag", (0.9, 0.92, 0.95), rough=0.2, alpha=0.6, transmission=0.6)
            _box("SS_SET_IVBag", C, O + Vector((1.2, 0.88, 1.7)), (0.14, 0.05, 0.22), bagm, bevel=0.02)
        _set_items(C, R, O, spec, rnd)
    if not (spec.get("stadium") or spec.get("trench")):         # rooms: the open sides show a calm wall colour, not the garage HDRI
        w = s.world
        if w and w.node_tree:
            for n_ in list(w.node_tree.nodes):
                if n_.type == "TEX_ENVIRONMENT": w.node_tree.nodes.remove(n_)
            for n_ in w.node_tree.nodes:
                if n_.type == "BACKGROUND": n_.inputs["Color"].default_value = (*[c * 0.55 for c in spec["walls"]], 1); n_.inputs["Strength"].default_value = 0.7
    look = spec.get("light")
    if look in ("warm", "day", "cold") and not plan.get("mood"): plan["mood"] = {"warm": "warm", "cold": "science", "day": "day"}[look]
    if look == "flood" and not plan.get("mood"): plan["mood"] = "night"
    if look == "dusk" and not plan.get("mood"): plan["mood"] = "warm"
    plan["set_floor"] = True; plan["set_name"] = name
    return name

EXTRAS_PRE.append(("set", pre_set))

# ---------------- SPACE (v2.25): SPACE: earth | sun | moon | mars | reentry ----------------
SSS_TEX = "https://www.solarsystemscope.com/textures/download/%s"     # Solar System Scope, CC BY 4.0
SPACE_KINDS.update({"earth": ("2k_earth_daymap.jpg", 6.371), "moon": ("2k_moon.jpg", 1.737), "mars": ("2k_mars.jpg", 3.39),
                    "sun": ("2k_sun.jpg", 8.0), "reentry": ("2k_earth_daymap.jpg", 6.371)})

def _space_tex(name):
    folder = os.path.join(os.path.expanduser("~"), "ShortsStudio", "library", "space"); os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    if not (os.path.exists(p) and os.path.getsize(p) > 10000):
        raw = http(SSS_TEX % name, headers={"User-Agent": "Mozilla/5.0"}, timeout=120); open(p, "wb").write(raw)
        add_credit({"name": "Planet textures", "author": "Solar System Scope", "url": "https://www.solarsystemscope.com/textures/", "license": "CC BY 4.0"})
    return D.images.load(p, check_existing=True)

def _sphere(name, C, r, seg=96):
    import bmesh
    bm = bmesh.new(); bm.loops.layers.uv.new("UVMap")             # the UV layer must exist before calc_uvs can fill it
    bmesh.ops.create_uvsphere(bm, u_segments=seg, v_segments=seg // 2, radius=r, calc_uvs=True)
    me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    o = D.objects.new(name, me); C.objects.link(o); return o

def _tex_mat(name, img, emit=0.0, rough=0.7, alpha_from=None):
    m = D.materials.new(name); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    t = nt.nodes.new("ShaderNodeTexImage"); t.image = img; lk(t.outputs["Color"], b.inputs["Base Color"]); b.inputs["Roughness"].default_value = rough
    if emit: lk(t.outputs["Color"], b.inputs["Emission Color"]); b.inputs["Emission Strength"].default_value = emit
    if alpha_from: lk(t.outputs["Color"], b.inputs["Alpha"]); m.surface_render_method = "BLENDED"
    return m

def _atmo_mat(name, col, strength=3.0):
    """Thin glowing rim (fresnel): the blue edge of the atmosphere seen from space."""
    m = D.materials.new(name); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); em = nt.nodes.new("ShaderNodeEmission"); tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    mx = nt.nodes.new("ShaderNodeMixShader"); lw = nt.nodes.new("ShaderNodeLayerWeight"); lw.inputs["Blend"].default_value = 0.35
    pw = nt.nodes.new("ShaderNodeMath"); pw.operation = "POWER"; pw.inputs[1].default_value = 2.2; lk(lw.outputs["Facing"], pw.inputs[0])
    em.inputs["Color"].default_value = (*col, 1); em.inputs["Strength"].default_value = strength
    lk(pw.outputs[0], mx.inputs[0]); lk(tr.outputs[0], mx.inputs[1]); lk(em.outputs[0], mx.inputs[2]); lk(mx.outputs[0], out.inputs["Surface"])
    m.surface_render_method = "BLENDED"; return m

def _earth_mat(name, day, clouds):
    """Earth: day texture with the clouds mixed in (one sphere, so nothing can turn the planet white)."""
    m = D.materials.new(name); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); b = nt.nodes.new("ShaderNodeBsdfPrincipled"); lk(b.outputs[0], out.inputs["Surface"])
    t = nt.nodes.new("ShaderNodeTexImage"); t.image = day
    mx = nt.nodes.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.inputs[7].default_value = (0.95, 0.95, 0.97, 1)
    lk(t.outputs["Color"], mx.inputs[6])
    if clouds is not None:
        tc = nt.nodes.new("ShaderNodeTexImage"); tc.image = clouds
        try: clouds.colorspace_settings.name = "Non-Color"
        except Exception: pass
        mr = nt.nodes.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = 0.15; mr.inputs["From Max"].default_value = 0.85
        mr.inputs["To Max"].default_value = 0.85; lk(tc.outputs["Color"], mr.inputs["Value"]); lk(mr.outputs[0], mx.inputs["Factor"])
    else: mx.inputs["Factor"].default_value = 0.0
    lk(mx.outputs[2], b.inputs["Base Color"]); b.inputs["Roughness"].default_value = 0.7
    _sock(b, ["Specular IOR Level", "Specular"], 0.3)
    return m

def pre_space(s, plan, env, heroes, frames):
    from mathutils import Vector
    kind = plan.get("space") or ""
    if kind not in SPACE_KINDS: return
    C = coll("SS_SPACE"); tex, R = SPACE_KINDS[kind]
    w = s.world or D.worlds.new("World"); s.world = w; w.use_nodes = True; nt = w.node_tree; nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld"); bg = nt.nodes.new("ShaderNodeBackground"); et = nt.nodes.new("ShaderNodeTexEnvironment")
    try: et.image = _space_tex("2k_stars_milky_way.jpg")
    except Exception as e: print("stars", e)
    nt.links.new(et.outputs[0], bg.inputs["Color"]); bg.inputs["Strength"].default_value = 0.25; nt.links.new(bg.outputs[0], out.inputs["Surface"])
    root = D.objects.new("ROOT_space_" + kind, None); C.objects.link(root)
    if kind == "reentry":                                  # the capsule stays put (cameras stay sane), the planet rolls and rises under it
        R = 60.0; h0, h1 = 14.0, 5.0
        planet = D.objects.new("SS_SPACE_EarthPivot", None); C.objects.link(planet)
        planet.location = (0, 0, -R - h0); planet.keyframe_insert("location", frame=1)
        planet.location = (0, 0, -R - h1); planet.keyframe_insert("location", frame=frames)
    else: planet = root
    body = _sphere("SS_SPACE_" + kind, C, R, 160 if kind == "reentry" else 128); body.parent = planet
    try: img = _space_tex(("8k_earth_daymap.jpg" if kind == "reentry" else tex))
    except Exception as e:
        print("planet tex", e)
        try: img = _space_tex(tex)
        except Exception: img = None
    if kind == "sun":
        m = _tex_mat("SS_SPACE_SunM", img, emit=18.0) if img else principled_mat("SS_SPACE_SunM", (1, 0.5, 0.1), emit=(1, 0.5, 0.1), emit_strength=18)
        body.data.materials.append(m)
        cor = _sphere("SS_SPACE_Corona", C, R * 1.18, 64); cor.parent = root; cor.data.materials.append(_atmo_mat("SS_SPACE_CoronaM", (1.0, 0.55, 0.15), 6.0)); cor["ss_glow"] = True
    else:
        if kind in ("earth", "reentry"):
            try: cl = _space_tex("2k_earth_clouds.jpg")
            except Exception: cl = None
            body.data.materials.append(_earth_mat("SS_SPACE_EarthM", img, cl) if img else principled_mat("SS_SPACE_EarthM", (0.1, 0.25, 0.6)))
            at = _sphere("SS_SPACE_Atmo", C, R * 1.02, 128); at.parent = planet; at.data.materials.append(_atmo_mat("SS_SPACE_AtmoM", (0.3, 0.6, 1.0), 3.0)); at["ss_glow"] = True
        else:
            body.data.materials.append(_tex_mat("SS_SPACE_%sM" % kind, img, rough=0.75) if img else principled_mat("SS_SPACE_%sM" % kind, (0.4, 0.4, 0.4)))
        sun = D.lights.new("SS_SPACE_Sun", "SUN"); sun.energy = 4.0; sun.angle = math.radians(0.6)
        so = D.objects.new("SS_SPACE_Sun", sun); C.objects.link(so); so.rotation_euler = (math.radians(55), 0, math.radians(-60))
    if kind == "reentry":                    # equator up (oceans + land under the capsule, not the polar ice), rolling past
        body.rotation_euler = (math.radians(90), 0, math.radians(200)); body.keyframe_insert("rotation_euler", index=0, frame=1)
        body.rotation_euler.x = math.radians(97); body.keyframe_insert("rotation_euler", index=0, frame=frames)
    else:
        body.rotation_euler.z = 0; body.keyframe_insert("rotation_euler", index=2, frame=1)
        body.rotation_euler.z = math.radians(8 if kind != "sun" else 3); body.keyframe_insert("rotation_euler", index=2, frame=frames)
    set_interp(body, "LINEAR")
    if kind == "reentry": _reentry_capsule(C, frames, heroes)
    else: heroes.append((kind, "hero", root, 2 * R))
    plan["space_kind"] = kind
    return kind

def _reentry_capsule(C, frames, heroes):
    """Capsule at the origin, heat shield down/forward, a thin glowing plasma sheath on the shield side + a faint trail."""
    from mathutils import Vector
    import bmesh
    root = D.objects.new("ROOT_capsule", None); C.objects.link(root)
    bm = bmesh.new(); bmesh.ops.create_cone(bm, cap_ends=True, segments=48, radius1=1.0, radius2=0.38, depth=1.4)
    me = D.meshes.new("SS_Capsule"); bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    cap = D.objects.new("SS_Capsule", me); C.objects.link(cap); cap.parent = root
    hull = principled_mat("SS_CapsuleHull", (0.62, 0.62, 0.66), rough=0.4); _sock(next(n for n in hull.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), ["Metallic"], 0.85)
    me.materials.append(hull)
    shield = _cyl_obj("SS_CapsuleShield", C, 1.02, 0.12, 48); shield.parent = cap; shield.location = (0, 0, -0.72)
    shield.data.materials.append(principled_mat("SS_CapsuleShieldM", (0.12, 0.08, 0.06), rough=0.8, emit=(1.0, 0.35, 0.08), emit_strength=3.0))
    sh = _sphere("SS_Plasma", C, 1.0, 48); sh.parent = cap; sh.scale = (1.25, 1.25, 0.75); sh.location = (0, 0, -0.95)
    sh.data.materials.append(_atmo_mat("SS_PlasmaM", (1.0, 0.42, 0.1), 5.0)); sh.visible_shadow = False; sh["ss_glow"] = True
    tr = _sphere("SS_PlasmaTrail", C, 1.0, 32); tr.parent = cap; tr.scale = (0.9, 0.9, 3.2); tr.location = (0, 0, 2.6)
    tr.data.materials.append(_atmo_mat("SS_TrailM", (1.0, 0.55, 0.2), 1.2)); tr.visible_shadow = False; tr["ss_glow"] = True
    cap.rotation_euler = (math.radians(-28), 0, 0)                # nose up, shield into the air flow
    for f, s_ in ((1, 0.35), (max(2, frames // 3), 1.0), (frames, 1.15)):
        sh.scale = (1.25 * s_, 1.25 * s_, 0.75 * s_); sh.keyframe_insert("scale", frame=f)
        tr.scale = (0.9 * s_, 0.9 * s_, 3.2 * s_); tr.keyframe_insert("scale", frame=f)
    for i_ in range(3): _noise_on(cap, "rotation_euler", i_, 0.025, 3.0, 1, frames, i_ * 11.0)
    gl = D.lights.new("SS_PlasmaGlow", "POINT"); gl.energy = 250; gl.color = (1.0, 0.45, 0.15); gl.shadow_soft_size = 1.0
    go = D.objects.new("SS_PlasmaGlow", gl); C.objects.link(go); go.parent = cap; go.location = (0, 0, -1.6)
    heroes.insert(0, ("capsule", "hero", root, 2.2))

EXTRAS_PRE.append(("space", pre_space))

def kit_space_cams(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events):
    """Reentry: every camera sits above the capsule looking down past it, so the curve of the Earth fills the background.
    The last shot pulls far back: tiny capsule, huge planet (the scale reveal)."""
    if plan.get("space_kind") != "reentry": return
    from mathutils import Vector
    n = len(shots)
    for i in range(n):
        if grp[i] != "norm": continue
        last = i == n - 1 and n > 2
        az = math.radians(-115 + 38 * i); el = math.radians(24 if last else 32 + 6 * (i % 2)); d = 15.0 if last else 5.2 + 1.3 * (i % 3)
        def off(dd, a): return (dd * math.cos(el) * math.cos(a), dd * math.cos(el) * math.sin(a), dd * math.sin(el))
        _reaim_cam(cams[i], hero, (off(d, az), off(d * (1.35 if last else 0.85), az + math.radians(12))), sf[i][0], sf[i][1], lens=28 if last else 38)
        cams[i].data.dof.aperture_fstop = 8.0
        if last: cams[i]["ss_wide_ok"] = True

EXTRAS.append(("space_cams", kit_space_cams))

# ---------------- VFX (v2.25): fire, water pour, debris, confetti ----------------
def _ctx_obj(o):
    w = bpy.context.window_manager.windows[0]; area = next((a for a in w.screen.areas if a.type == "VIEW_3D"), w.screen.areas[0])
    return dict(window=w, area=area, region=[r for r in area.regions if r.type == "WINDOW"][0], scene=bpy.context.scene,
                view_layer=bpy.context.view_layer, active_object=o, object=o, selected_objects=[o], selected_editable_objects=[o])

def _bake_fluid(dom):
    with bpy.context.temp_override(**_ctx_obj(dom)):
        try: bpy.ops.fluid.bake_all()
        except Exception as e: print("fluid bake", e)

def _fluid_domain(name, loc, scale, kind, res, cache, fa, fb):
    import bmesh
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=2.0); me = D.meshes.new(name); bm.to_mesh(me); bm.free()
    dom = D.objects.new(name, me); coll("SS_FX").objects.link(dom); dom.location = loc; dom.scale = scale
    md = dom.modifiers.new("Fluid", "FLUID"); md.fluid_type = "DOMAIN"; ds = md.domain_settings
    ds.domain_type = kind; ds.resolution_max = res; ds.cache_type = "ALL"; ds.cache_directory = cache
    ds.cache_frame_start = fa; ds.cache_frame_end = fb
    return dom, ds

def _fluid_flow(o, kind, behavior="INFLOW"):
    md = o.modifiers.new("Fluid", "FLUID"); md.fluid_type = "FLOW"; fs = md.flow_settings
    fs.flow_type = kind; fs.flow_behavior = behavior; return fs

def _fire_material():
    m = D.materials.get("SS_FireVolume")
    if m: return m
    m = D.materials.new("SS_FireVolume"); m.use_nodes = True; nt = m.node_tree; nt.nodes.clear(); lk = nt.links.new
    out = nt.nodes.new("ShaderNodeOutputMaterial"); pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (0.06, 0.06, 0.06, 1); pv.inputs["Density"].default_value = 2.5
    fl = nt.nodes.new("ShaderNodeAttribute"); fl.attribute_name = "flame"
    rp = nt.nodes.new("ShaderNodeValToRGB"); E = rp.color_ramp.elements      # even thin flame reads as fire: dark red -> orange -> yellow
    E[0].position, E[0].color = 0.0, (0, 0, 0, 1); E[1].position, E[1].color = 0.7, (1.0, 0.9, 0.5, 1)
    for pos, col in ((0.03, (0.35, 0.02, 0.0, 1)), (0.12, (1.0, 0.18, 0.0, 1)), (0.3, (1.0, 0.5, 0.05, 1))):
        e = E.new(pos); e.color = col
    lk(fl.outputs["Fac"], rp.inputs[0]); lk(rp.outputs[0], pv.inputs["Emission Color"])
    mu = nt.nodes.new("ShaderNodeMath"); mu.operation = "MULTIPLY"; mu.inputs[1].default_value = 70.0
    lk(fl.outputs["Fac"], mu.inputs[0]); lk(mu.outputs[0], pv.inputs["Emission Strength"])
    lk(pv.outputs[0], out.inputs["Volume"])
    return m

def fx_fire(f0, f1, c, s, cam=None, text=""):
    """Real fire + smoke (Mantaflow gas, small low-res domain, baked into the project's cache folder)."""
    from mathutils import Vector
    import bmesh
    if any(o.name.startswith("SS_FX_FireDomain") and abs(o.get("ss_f1", -999) - f0) < 4 for o in D.objects):
        o = next(o for o in D.objects if o.name.startswith("SS_FX_FireDomain") and abs(o.get("ss_f1", -999) - f0) < 4)
        o.modifiers["Fluid"].domain_settings.cache_frame_end = f1 + 10; o["ss_f1"] = f1        # next sentence: same fire keeps burning
        _bake_fluid(o); return 1
    F = coll("SS_FX"); s_ = max(0.25, s)
    bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.22 * s_); me = D.meshes.new("SS_FX_FireSrc"); bm.to_mesh(me); bm.free()
    em = D.objects.new("SS_FX_FireSrc_%d" % f0, me); F.objects.link(em); em.location = c; em.hide_render = True; em.display_type = "WIRE"
    fs = _fluid_flow(em, "BOTH"); fs.fuel_amount = 2.0; fs.temperature = 2.5
    try: fs.surface_distance = 0.8
    except Exception: pass
    dom, ds = _fluid_domain("SS_FX_FireDomain_%d" % f0, Vector(c) + Vector((0, 0, 0.95 * s_)), (0.8 * s_, 0.8 * s_, 1.3 * s_), "GAS", 64,
                            os.path.join(project_dir(), "cache", "fire_%d" % f0), max(1, f0 - 30), f1 + 10)
    for a, v in (("flame_vorticity", 0.8), ("burning_rate", 0.7), ("flame_smoke", 1.4), ("vorticity", 0.3), ("use_dissolve_smoke", True), ("dissolve_speed", 60)):
        try: setattr(ds, a, v)
        except Exception: pass
    dom.data.materials.append(_fire_material()); dom["ss_glow"] = True; dom["ss_f1"] = f1
    try: bpy.context.scene.eevee.volumetric_tile_size = "4"          # finer volume grid so the flames keep their shape
    except Exception: pass
    ld = D.lights.new("SS_FX_FireLight_%d" % f0, "POINT"); ld.color = (1.0, 0.45, 0.12); ld.shadow_soft_size = 0.3 * s_
    lo = D.objects.new("SS_FX_FireLight_%d" % f0, ld); F.objects.link(lo); lo.location = Vector(c) + Vector((0, 0, 0.4 * s_))
    ld.energy = 0; ld.keyframe_insert("energy", frame=max(1, f0 - 1))
    for k, fr in enumerate(range(f0 + 4, f1 + 600, 5)):
        ld.energy = 160.0 * s_ * s_ * (1.0 if k % 2 else 0.7); ld.keyframe_insert("energy", frame=fr)
        if fr > bpy.context.scene.frame_end: break
    _bake_fluid(dom)
    return 1

def fx_pour(f0, f1, c, s, cam=None, text=""):
    """Water poured from above, splashing on the ground (FLIP liquid, small domain, meshed)."""
    from mathutils import Vector
    F = coll("SS_FX"); s_ = max(0.3, s)
    em = _cyl_obj("SS_FX_PourSrc_%d" % f0, F, 0.05 * s_, 0.12 * s_); em.location = Vector(c) + Vector((0.15 * s_, 0, 0.95 * s_)); em.hide_render = True
    fs = _fluid_flow(em, "LIQUID"); fs.use_initial_velocity = True; fs.velocity_coord = (-0.4, 0, -1.2)
    em.modifiers["Fluid"].flow_settings.use_plane_init = False
    fs_ = em.modifiers["Fluid"].flow_settings
    for f, v in ((max(1, f0 - 1), False), (f0, True), (f1 - 12, True), (f1 - 11, False)):     # pour only during the shot
        fs_.use_inflow = v; fs_.keyframe_insert("use_inflow", frame=f)
    gz = Vector(c).z
    dom, ds = _fluid_domain("SS_FX_PourDomain_%d" % f0, (c[0], c[1], gz + 0.55 * s_), (0.6 * s_, 0.6 * s_, 0.55 * s_), "LIQUID", 56,
                            os.path.join(project_dir(), "cache", "pour_%d" % f0), max(1, f0 - 2), f1 + 15)
    ds.use_mesh = True
    try: ds.mesh_scale = 2
    except Exception: pass
    dom.data.materials.append(principled_mat("SS_Water", (0.85, 0.93, 1.0), rough=0.03, transmission=1.0, ior=1.33)); dom["ss_glow"] = True
    _bake_fluid(dom)
    return 1

def _fracture_mesh(dims, n_cuts, seed):
    """Split a box into chunks with random planes (closed pieces). Returns a list of bmesh-built meshes."""
    import bmesh
    from mathutils import Vector
    rnd = random.Random(seed)
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0); bmesh.ops.scale(bm, vec=dims, verts=bm.verts)
    pieces = [bm]
    for k in range(n_cuts):
        new = []
        for p in pieces:
            co = Vector([rnd.uniform(-d / 3, d / 3) for d in dims]); no = Vector((rnd.gauss(0, 1), rnd.gauss(0, 1), rnd.gauss(0, 1))).normalized()
            for keep_side in (True, False):
                b2 = p.copy(); geom = b2.verts[:] + b2.edges[:] + b2.faces[:]
                r = bmesh.ops.bisect_plane(b2, geom=geom, plane_co=co, plane_no=no, clear_inner=keep_side, clear_outer=not keep_side)
                edges = [e for e in r["geom_cut"] if isinstance(e, bmesh.types.BMEdge)]
                if edges:
                    try: bmesh.ops.holes_fill(b2, edges=edges, sides=0)
                    except Exception: pass
                if len(b2.verts) >= 4: new.append(b2)
                else: b2.free()
            p.free()
        pieces = new
    return pieces

def fx_debris(f0, f1, c, s, cam=None, text=""):
    """A wall/block breaks into real chunks that fly and fall (rigid bodies, baked)."""
    from mathutils import Vector
    import bmesh
    F = coll("SS_FX"); s_ = max(0.3, s); sc = bpy.context.scene
    if sc.rigidbody_world is None:
        with bpy.context.temp_override(**_ctx_obj(None)): bpy.ops.rigidbody.world_add()
    rw = sc.rigidbody_world; rw.point_cache.frame_start = 1; rw.point_cache.frame_end = sc.frame_end
    if rw.collection is None: rw.collection = D.collections.get("SS_RB") or D.collections.new("SS_RB")
    mat = _set_mat("SS_FX_Concrete", (0.55, 0.53, 0.5), 0.9, 0.35, 6)
    toward = Vector((0, -1, 0))                                     # the wall stands between the subject and the camera, faces it
    if cam is not None:
        sc.frame_set(f0); v_ = cam.matrix_world.translation - Vector(c); v_.z = 0
        if v_.length > 1e-3: toward = v_.normalized()
    gz = D.objects["SS_GROUND"].matrix_world.translation.z if D.objects.get("SS_GROUND") else 0.0
    dims = (1.2 * s_, 0.3 * s_, 1.0 * s_)
    base = Vector((c[0], c[1], gz)) + toward * (0.9 * s_) + Vector((0, 0, 0.5 * s_ + 0.01))
    yaw = math.atan2(toward.y, toward.x) + math.pi / 2
    chunks = []
    for k, bmk in enumerate(_fracture_mesh(dims, 4, f0)):
        ctr = sum((v.co for v in bmk.verts), Vector()) / len(bmk.verts)
        bmesh.ops.translate(bmk, verts=bmk.verts, vec=-ctr)
        me = D.meshes.new("SS_FX_Chunk"); bmk.to_mesh(me); bmk.free(); me.materials.append(mat)
        o = D.objects.new("SS_FX_Chunk_%d_%02d" % (f0, k), me); F.objects.link(o)
        from mathutils import Matrix as _M
        o.location = base + _M.Rotation(yaw, 3, "Z") @ ctr; o.rotation_euler.z = yaw
        rw.collection.objects.link(o)
        with bpy.context.temp_override(**_ctx_obj(o)): bpy.ops.rigidbody.object_add()
        rb = o.rigid_body; rb.collision_shape = "CONVEX_HULL"; rb.mass = 2.0; rb.friction = 0.7
        rb.kinematic = True; rb.keyframe_insert("kinematic", frame=max(1, f0 - 1))
        rb.kinematic = False; rb.keyframe_insert("kinematic", frame=f0)
        chunks.append(o)
    g = D.objects.get("SS_GROUND")
    if g is not None and g.rigid_body is None:
        rw.collection.objects.link(g)
        with bpy.context.temp_override(**_ctx_obj(g)): bpy.ops.rigidbody.object_add(type="PASSIVE")
    fld = D.objects.new("SS_FX_Blast_%d" % f0, None); F.objects.link(fld); fld.location = base - toward * (0.45 * s_)      # blast from behind: pieces fly at the camera
    with bpy.context.temp_override(**_ctx_obj(fld)): bpy.ops.object.forcefield_toggle()
    fld.field.type = "FORCE"; fld.field.flow = 0
    fld.field.strength = 0; fld.field.keyframe_insert("strength", frame=f0 - 1)
    fld.field.strength = 900.0 * s_; fld.field.keyframe_insert("strength", frame=f0); fld.field.keyframe_insert("strength", frame=f0 + 3)
    fld.field.strength = 0; fld.field.keyframe_insert("strength", frame=f0 + 5)
    try:
        with bpy.context.temp_override(**_ctx_obj(chunks[0])): bpy.ops.ptcache.bake_all(bake=True)
    except Exception as e: print("rigid bake", e)
    return len(chunks)

def fx_confetti(f0, f1, c, s, cam=None, text=""):
    from mathutils import Vector
    F = coll("SS_FX"); s_ = max(0.3, s)
    piece = D.objects.get("SS_FX_ConfettiPiece")
    if piece is None:
        piece = D.objects.new("SS_FX_ConfettiPiece", _plane_mesh("SS_FX_ConfMe", 0.02, 0.012)); coll("SS_LIB").objects.link(piece); piece.location = (0, 0, -60)
        m = D.materials.new("SS_FX_ConfM"); m.use_nodes = True; nt = m.node_tree; b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        oi = nt.nodes.new("ShaderNodeObjectInfo"); rp = nt.nodes.new("ShaderNodeValToRGB"); E = rp.color_ramp.elements; rp.color_ramp.interpolation = "CONSTANT"
        for pos, col in ((0.0, (1, 0.1, 0.1)), (0.2, (1, 0.8, 0.05)), (0.4, (0.1, 0.8, 0.2)), (0.6, (0.1, 0.4, 1)), (0.8, (0.9, 0.2, 0.9))):
            e = E.new(pos) if pos > 0 else E[0]; e.color = (*col, 1)
        nt.links.new(oi.outputs["Random"], rp.inputs[0]); nt.links.new(rp.outputs[0], b.inputs["Base Color"]); b.inputs["Roughness"].default_value = 0.4
        piece.data.materials.append(m)
    em = D.objects.new("SS_FX_Confetti_%d" % f0, _plane_mesh("SS_FX_ConfEm", 2.0 * s_, 2.0 * s_)); F.objects.link(em)
    em.location = Vector(c) + Vector((0, 0, 2.2 * s_)); em.hide_render = True
    ps = em.modifiers.new("Confetti", "PARTICLE_SYSTEM").particle_system.settings
    ps.count = 700; ps.frame_start = f0; ps.frame_end = f0 + 25; ps.lifetime = max(60, f1 - f0 + 40)
    ps.normal_factor = -0.4; ps.factor_random = 0.8; ps.render_type = "OBJECT"; ps.instance_object = piece; ps.particle_size = 1.0 * s_
    ps.use_rotations = True; ps.rotation_factor_random = 1.0; ps.angular_velocity_mode = "RAND"; ps.angular_velocity_factor = 6.0
    ps.effector_weights.gravity = 0.25; ps.drag_factor = 0.4; ps.brownian_factor = 0.3
    em.show_instancer_for_render = False
    return 700

def _fx_anchor(text, default, fx, size=None):
    """'the lamp on the table catches fire' -> the fire goes on the set's table, not on the hero's head.
    Returns (point, size of that object or the given size)."""
    stop = {"this", "that", "with", "from", "into", "suddenly", "then", "they", "there", "their", "slowly", "catches", "fire", "room", "smoke"}
    low = (text or "").lower()
    words = [(m_.start(), m_.group(0).rstrip("s")) for m_ in re.finditer(r"[a-z]+", low) if len(m_.group(0)) >= 4 and m_.group(0) not in stop]
    hits = []
    for o in D.objects:
        if not o.name.startswith("ROOT_") or o.get("ss_role") == "hero" or o.name.startswith("ROOT_Mpfb"): continue
        nm = o.name[5:].lower(); ms = [m for m in o.children_recursive if m.type == "MESH"]
        if not ms: continue
        for pos, w in words:
            if w in nm:
                mn, mx = bbox_world(ms); hits.append((mn.z > 1.6, pos, o, mn, mx)); break
    if not hits: return default, size
    hits.sort(key=lambda h: (h[0], h[1]))                  # things you can reach first, then the one named first
    _, _, o, mn, mx = hits[0]
    sz = max(0.3, min(1.2, 0.6 * max(mx.x - mn.x, mx.y - mn.y)))
    return ((mn.x + mx.x) / 2, (mn.y + mx.y) / 2, mx.z if fx in ("fire", "smoke", "confetti") else mn.z), sz

GEN_FX.update({"fire": fx_fire, "pour": fx_pour, "debris": fx_debris, "confetti": fx_confetti})
for _k, _w in (("fire", ["on fire", "catches fire", "flames", "burning", "ablaze", "aag"]), ("pour", ["pours", "pouring", "spills", "splash"]),
               ("debris", ["collapses", "crumbles", "shatters", "breaks apart", "explodes", "smashes", "malba"]),
               ("confetti", ["confetti", "celebrat", "party", "victory"])):
    FX_WORDS[_k] = _w
    if _k not in FX_LIST: FX_LIST.append(_k)

def build_scene(plan):
    p = S(); fps = 30
    shots = plan.get("shots") or [{"start": 0, "end": p.duration, "camera": "side_track"}]
    end_s = max(float(sh.get("end", 0)) for sh in shots) or p.duration
    frames = int(round(end_s * fps))
    env = plan.get("environment", "forest_floor"); env = env if env in ENVS else "forest_floor"
    p.project_name = p.project_name or plan.get("project_name") or "Short"
    path = os.path.join(project_dir(), slug(p.project_name) + "_WIP.blend")
    if not bpy.data.filepath: bpy.ops.wm.save_as_mainfile(filepath=path)
    block_render_setup(frames, fps)
    got = {"hdri": None, "texture": None}; heroes = []
    for c in p.candidates:
        if not (c.use and c.local): continue
        info = json.loads(c.local)
        if c.kind == "hdri" and not got["hdri"]: got["hdri"] = info.get("hdri")
        elif c.kind == "texture" and not got["texture"]: got["texture"] = info
        elif c.kind == "model":
            try:
                root = import_model(info, c.size_m, c.title)
                if root: heroes.append((c.need, c.role, root, c.size_m)); root["ss_role"] = c.role
            except Exception as e:
                print("import failed", c.title, e)
    block_world(env, got["hdri"])
    wet = env == "city_night" or any("rain" in (sh.get("fx") or []) for sh in shots)
    for nd in plan.get("subjects", []):                    # cells etc. the app models itself (no download needed)
        kind = procedural_kind(nd.get("search") or nd.get("name"))
        if kind and not any(h[1] == nd.get("role") for h in heroes):
            try: heroes.append((nd.get("search"), nd.get("role", "hero"), procedural_model(kind, nd.get("name") or kind), float(nd.get("size_m", 1.0) or 1.0)))
            except Exception as e: print("procedural failed", e); traceback.print_exc()
    for name_, fn_ in EXTRAS_PRE:                          # set / space kits (they may add the hero)
        try: fn_(bpy.context.scene, plan, env, heroes, frames)
        except Exception as e: print("pre kit '%s' failed" % name_, e); traceback.print_exc()
    big = max([h[3] for h in heroes if h[1] != "inside"] or [1.0])
    if env not in ("underwater", "blood_vessel", "skin_section", "space") and not plan.get("set_floor"): block_ground(got["texture"], env, max(8.0, 12.0 * big), 1.6 / max(1.0, big / 1.3), wet)
    if env in ("forest_floor", "desert", "underwater"): block_dust()
    if env == "space":
        for n_ in ("SS_GROUND", "SS_SUN"):
            o_ = D.objects.get(n_)
            if o_: D.objects.remove(o_, do_unlink=True)
    hero = hero_empty(); hero.animation_data_clear()
    main = [h for h in heroes if h[1] == "hero"] or [h for h in heroes if h[1] != "inside"]
    root = main[0][2] if main else None; size = main[0][3] if main else 1.0
    p.hero_root = root.name if root else ""
    for i, (nm, role, r, sz) in enumerate([h for h in heroes if h[1] == "prop" or (h in main[1:])]):
        ang = i * 2.4 + 0.6; r.location.x += math.cos(ang) * (size + sz) * 0.55; r.location.y += math.sin(ang) * (size + sz) * 0.55 + 0.35 * size
    for nm, role, r, sz in [h for h in heroes if h[1] == "inside"]:
        if root:
            bpy.context.view_layer.update()
            r.parent = root; r.matrix_parent_inverse = root.matrix_world.inverted()
            for o in [r] + list(r.children_recursive): o["ss_inside"] = True
    # ---- shot frames + FX list
    sf = []
    for i, sh in enumerate(shots):
        f0 = int(round(float(sh.get("start", 0)) * fps)) + 1
        f1 = max(f0 + 10, int(round(float(sh.get("end", 0)) * fps)))
        sf.append((f0, f1, [x for x in (sh.get("fx") or []) if x in FX_LIST]))
    if root and env != "skin_section" and not any(("slither" in fx or "shed" in fx) for _, _, fx in sf):
        try: align_long_axis_x(root)          # cameras are designed around a subject lying along X (side profile)
        except Exception as e: print("align failed", e)
    bpy.context.view_layer.update()
    _pm = body_meshes(root)
    pre = bbox_world(_pm) if _pm else (None, None)       # measure BEFORE any bending, so thin bodies stay thin
    sl = [f0 for f0, f1, fx in sf if ("slither" in fx or "shed" in fx)]
    info = None
    if root and sl:
        has_shed = any("shed" in fx for _, _, fx in sf)
        info = fx_slither(root, min(sl), frames, p.flip_heading, 1.15 if has_shed else 0.85)
        props = [h[2] for h in heroes if h[1] == "prop"]
        if info and props:
            try: place_prop_by_path(props[0], info)
            except Exception as e: print("prop placement failed", e)
        if info and any("shed" in fx for _, _, fx in sf): fx_shed(root, info)
    # ---- subject size + camera target
    bpy.context.view_layer.update()
    meshes = body_meshes(root)
    mn, mx = bbox_world(meshes) if meshes else (None, None)
    if mn is not None:
        dims = mx - mn; L = max(dims.x, dims.y, dims.z)
        pd = (pre[1] - pre[0]) if pre[0] is not None else dims
        thin = min(pd.x, pd.y, pd.z); Lp = max(pd.x, pd.y, pd.z)
        cam_size = max(0.05, min(Lp, max(thin * 6, Lp * 0.15)))
        ctr = (mn + mx) / 2
    else:
        cam_size, ctr = size, None
    p.cam_size = cam_size
    if info:
        step = 6
        for f in list(range(1, frames + 1, step)) + [frames]:
            t = min(1.0, max(0.0, (f - info["f0"]) / max(1, info["f1"] - info["f0"])))
            hero.location = slither_point(info, t); hero.keyframe_insert("location", frame=f)
    else:
        hero.location = (ctr.x, ctr.y, ctr.z) if ctr is not None else (0, 0, size * 0.15)
    def fx_point(f):
        if info:
            t = min(1.0, max(0.0, (f - info["f0"]) / max(1, info["f1"] - info["f0"])))
            return slither_point(info, t, 0.97)
        if mn is not None: return ((mn.x + mx.x) / 2, (mn.y + mx.y) / 2, mx.z)
        return tuple(hero.location)
    # ---- cameras + markers
    HOOK.clear(); HOOK["sf"] = sf
    if plan.get("hook"):
        act = [h for h in heroes if h[1] == "actor"]
        try: block_hook(plan["hook"], act[0][2] if act else None, act[0][3] if act else 1.8, sf, frames)
        except Exception as e: print("hook failed", e); traceback.print_exc()
    SKIN.clear()
    if env == "skin_section":
        try: cam_size = block_skin(root, hero, frames); p.cam_size = cam_size
        except Exception as e: print("skin failed", e); traceback.print_exc()
    VES.clear()
    if env == "blood_vessel":
        try: block_vessel(cam_size, frames, root)
        except Exception as e: print("vessel failed", e); traceback.print_exc()
    s = bpy.context.scene; s.timeline_markers.clear(); cuts = []; cams = []; punch = []; events = []; xr = []; grp = []
    for i, sh in enumerate(shots):
        f0, f1, fx = sf[i]
        if HOOK.get("ready") and (any(x in HOOK_FX for x in fx) or HOOK.get("type") in ("wheelie", "hair_lift", "quake", "lion_attack", "roof_jump", "car_skate", "mud_escape")):
            cam = hook_camera(i, fx, f0, f1); cams.append(cam); grp.append("hook")
            m = s.timeline_markers.new("%02d_hook" % (i + 1), frame=f0); m.camera = cam; cuts.append(f0)
            for x in fx:
                if x == "shake": fx_shake(cam, f0, f1, 0.35)
                elif x == "punch": punch.append((cam, f0))
                events.append((f0, x, f1 - f0))
            continue
        if SKIN.get("ready"):
            j = i                                          # FX run for the whole sentence, not just its first chunk
            while j + 1 < len(shots) and not sf[j + 1][2] and (shots[j + 1].get("narration") or "")[:1].islower(): j += 1
            h = i
            while h > 0 and not sf[h][2] and (shots[h].get("narration") or "")[:1].islower(): h -= 1
            cam = skin_camera(i, sf[h][2] if h != i else fx, f0, f1, alt=(h != i)); cams.append(cam); grp.append("skin")
            m = s.timeline_markers.new("%02d_skin" % (i + 1), frame=f0); m.camera = cam; cuts.append(f0)
            for x in fx:
                try:
                    if x in SKIN_FX: SKIN_FX[x](f0, sf[j][1])
                    elif x in GEN_FX: GEN_FX[x](f0, sf[j][1], tuple(SKIN["T"]["center"].location), 0.9, cam, sh.get("narration", ""))
                    elif x == "shake": fx_shake(cam, f0, f1, 0.4)
                    elif x == "punch": punch.append((cam, f0))
                    if x != "punch": events.append((f0, x, f1 - f0))
                except Exception as e: print("skin FX failed", x, e); traceback.print_exc()
            continue
        kind = sh.get("camera", "side_track"); kind = kind if kind in CAM_PRESETS else "side_track"
        c = fx_point(f0); focus = None
        low_txt = (sh.get("narration") or "").lower()
        dc_on = VES.get("tube") and any(x_ in ("transfuse", "antibodies", "clump", "burst") for _, _, fx_ in sf for x_ in fx_)
        if dc_on and re.search(r"\b(cells?|antibod\w*|tags?|clumps?|glue\w*|burst\w*|holes?|blood|type|contents|kidneys?|vessels?|attack\w*|latch\w*)", low_txt):
            focus = c = tuple(VES["dc"])
        elif VES.get("tube") and re.search(r"\b(cut|wound|hole|torn|tear|wall|platelets?|plug|fibrin|threads?|net|clot|trapped|stick|block\w*|piece|breaks?|travel\w*|lungs?)", low_txt):
            focus = c = tuple(VES["wound"])
        if mn is not None and not info and re.search(r"\b(tires?|tyres?|wheels?|ground|floor|bottom|underneath)\b", low_txt):
            wp = find_part(root, ("wheel", "tire", "tyre"))
            c = wp if wp else (mn.x + (mx.x - mn.x) * 0.2, mn.y + (mx.y - mn.y) * 0.12, mn.z + (mx.z - mn.z) * 0.12)
            c = (c[0], c[1], mn.z + (mx.z - mn.z) * 0.06)          # where the tyre touches the ground
            focus = c
        elif mn is not None and not info and re.search(r"\b(engine|bonnet|hood|antenna|roof)\b", low_txt):
            c = (mx.x - (mx.x - mn.x) * 0.35, (mn.y + mx.y) / 2, mx.z) if re.search(r"\b(antenna|roof)\b", low_txt) \
                else (mx.x - (mx.x - mn.x) * 0.15, (mn.y + mx.y) / 2, mn.z + (mx.z - mn.z) * 0.7)
            focus = c
        tgt, tsz = hero, cam_size
        fxs = cam_size * 0.35 if focus is not None else cam_size
        if focus is not None and VES.get("tube"):
            fxs = cam_size; vfocus = True
            if kind in ("top_down", "macro_orbit"): kind = "macro_push" if i % 2 else "side_track"
        else: vfocus = False
        if focus is not None:                                  # Zack: the camera goes to where the action is
            ft = D.objects.get("SS_FOCUS_%02d" % (i + 1)) or D.objects.new("SS_FOCUS_%02d" % (i + 1), None)
            if ft.name not in coll("SS_CAMERAS").objects: coll("SS_CAMERAS").objects.link(ft)
            ft.location = focus; tgt, tsz = ft, (cam_size * 3.4 if vfocus else cam_size * 0.35)
        if i == len(shots) - 1 and len(shots) > 2 and D.objects.get("ROOT_OLDSKIN") and info:
            tgt, tsz = ghost_target(info), max(cam_size, info["L"] * 0.3)     # final reveal: the shed skin left behind
        if VES.get("tube") and not vfocus and tgt is hero: tsz = cam_size * 1.9     # hero cell small in frame, flow around it
        cam = make_camera("SS_CAM_%02d" % (i + 1), kind, f0, f1, tgt, tsz); cams.append(cam); grp.append("norm")
        if VES.get("tube"):
            cam.data.lens = 35 if vfocus else 45
            vessel_clamp(cam, tgt)
        m = s.timeline_markers.new("%02d_%s" % (i + 1, kind), frame=f0); m.camera = cam; cuts.append(f0)
        for x in fx:
            try:
                if x == "sparks": fx_sparks(f0, f1, c, fxs)
                elif x == "smoke": fx_smoke(f0, f1, c, fxs)
                elif x == "mist": fx_mist(f0, f1, c, fxs)
                elif x == "drops": fx_drops(f0, f1, c, fxs)
                elif x == "flash": fx_flash(f0, f1, c, fxs)
                elif x == "glow": fx_glow(f0, f1, c, fxs)
                elif x == "lightning": fx_lightning(f0, f1, c, cam_size)
                elif x in GEN_FX:
                    j_ = i
                    while j_ + 1 < len(shots) and not sf[j_ + 1][2] and (shots[j_ + 1].get("narration") or "")[:1].islower(): j_ += 1
                    cx = tuple(tgt.matrix_world.translation) if x == "arrows" else c     # arrows sit around the middle of what the camera looks at
                    sz_ = fxs
                    if x in ("fire", "pour", "debris", "confetti", "smoke"):
                        h_ = i
                        while h_ > 0 and (shots[h_].get("narration") or "")[:1].islower(): h_ -= 1
                        sentence = " ".join(shots[q].get("narration", "") for q in range(h_, j_ + 1))
                        cx, sz_ = _fx_anchor(sentence, cx, x, fxs)
                    GEN_FX[x](f0, sf[j_][1], cx, sz_, cam, sh.get("narration", ""))
                elif x in BODY_FX and VES.get("tube"):
                    j_ = i                                 # body FX play over the whole sentence, not just its first chunk
                    while j_ + 1 < len(shots) and not sf[j_ + 1][2] and (shots[j_ + 1].get("narration") or "")[:1].islower(): j_ += 1
                    BODY_FX[x](f0, sf[j_][1])
                elif x == "shake": fx_shake(cam, f0, f1, cam_size)
                elif x == "punch": punch.append((cam, f0))
                elif x == "xray": xr.append((f0, f1 + 1))
                if x != "punch": events.append((f0, x, f1 - f0))
            except Exception as e:
                print("FX failed", x, e); traceback.print_exc()
    # ---- MOVEMENT: drive / stop (the hero and everything attached to it travels together)
    dv = [f0 for f0, f1, fx in sf if "drive" in fx]
    if root and dv and not info:
        f_go = 1 if dv[0] == sf[0][0] else dv[0]
        st = [f0 for f0, f1, fx in sf if "stop" in fx and f0 > f_go]
        try:
            dist, spun = fx_drive(root, hero, f_go, st[0] if st else None, frames, fps)
            if any("rain" in fx for _, _, fx in sf) and not D.objects.get("SS_FX_Rain"):
                try: fx_rain(frames, fx_point(1), cam_size)
                except Exception as e: print("rain failed", e)
            sticky = [o for o in D.objects if o.name.startswith(("SS_FOCUS_", "SS_FX_")) and not o.name.endswith("_SRC")
                      and o.name not in ("SS_FX_RainDrop",)]
            stick_to(root, sticky)
            ext = max(8.0, 12.0 * size)
            g = D.objects.get("SS_GROUND")
            sg = _front_sign(root)
            x_lo, x_hi = (-ext - 40, dist + 60) if sg > 0 else (-dist - 60, ext + 40)
            if g:
                g.scale.x = (x_hi - x_lo) / (g.dimensions.x / max(g.scale.x, 1e-6)); g.location.x = (x_lo + x_hi) / 2
            if env == "city_night":
                block_city(x_lo, x_hi)
                stop_x = sg * dist
                city_lights([round(v / 22.0) * 22.0 + 4 for v in sorted({0.0, stop_x * 0.5, stop_x})])
            set_status("Drive: %.0f m, %d wheels spinning" % (dist, spun))
        except Exception as e:
            print("drive failed", e); traceback.print_exc()
    elif env == "city_night" and root:
        try: block_city(-60, 60); city_lights([4.0])
        except Exception as e: print("city failed", e)
    if any("rain" in fx for _, _, fx in sf) and not D.objects.get("SS_FX_Rain"):
        try: fx_rain(frames, fx_point(1), cam_size)
        except Exception as e: print("rain failed", e); traceback.print_exc()
    if xr and root:
        try: fx_xray(root, xr)
        except Exception as e: print("xray failed", e); traceback.print_exc()
    try: _ss_extras_before_cams(s, plan, shots, sf, cams, grp, hero, cam_size, root, env, frames, events)
    except Exception as e: print("extras failed", e); traceback.print_exc()
    lt_inner, lt_info = set(), []
    try: lt_inner, lt_info = long_take(s, plan, shots, sf, cams, grp)
    except Exception as e: print("long take failed", e); traceback.print_exc()
    if lt_inner:                                   # inside a take there is no cut: no snap-zoom, no whoosh, no flash
        punch = [(c_, f_) for c_, f_ in punch if f_ not in {sf[i][0] for i in lt_inner}]
        cuts = [f_ for f_ in cuts if f_ not in {sf[i][0] for i in lt_inner}]
        for i in lt_inner: cams[i]["ss_lt_inner"] = True
    HOOK["lt"] = lt_info
    s.camera = D.objects.get("SS_CAM_01")
    polish(cams, cam_size, hero, punch)
    block_compositor()
    try: block_mood(s, plan, env, cam_size, hero)
    except Exception as e: print("mood failed", e); traceback.print_exc()
    try: zack_pass(s, plan, sf, cams, grp, lt_inner)
    except Exception as e: print("zack pass failed", e); traceback.print_exc()
    try: real_materials(s)
    except Exception as e: print("real materials failed", e); traceback.print_exc()
    for f in HOOK.get("flash", []):
        try: flash_cut(s, f, 3.0)
        except Exception as e: print("flash failed", e)
    for i, (f0, f1, fx) in enumerate(sf):
        if i in lt_inner and not any(x in fx for x in ("flash", "lightning", "xray")): continue
        if (i > 0 and ("xray" in fx or "flash" in fx)) or "lightning" in fx:
            try: flash_cut(s, f0)
            except Exception as e: print("flash failed", e)
    if VES.get("tube"):
        try: vessel_clear_view(frames)
        except Exception as e: print("clear view failed", e); traceback.print_exc()
    edit = None
    if p.captions:
        try: edit = block_captions(s, [(a, b) for a, b, _ in sf], [sh.get("narration", "") for sh in shots], frames)
        except Exception as e: print("captions failed", e); traceback.print_exc()
    if s.sequence_editor:
        st_ = s.sequence_editor.strips if hasattr(s.sequence_editor, "strips") else s.sequence_editor.sequences
        for st in list(st_):
            if st.name.startswith("SS_"): st_.remove(st)
    try: block_sound(frames, cuts, env, fps, events, scene=edit)
    except Exception as e: print("sound failed", e)
    if edit is not None:                     # sound also in the 3D scene, so even a "Scene" render has audio
        try: block_sound(frames, cuts, env, fps, events, scene=s); s.render.use_sequencer = True
        except Exception as e: print("scene sound failed", e)
    try: write_voiceover_text(shots, sf, fps)                # timed narration script for the user's own voice
    except Exception as e: print("voiceover text failed", e); traceback.print_exc()
    if getattr(p, "ai_voice", False):                          # optional: let the app speak it (off by default)
        try: block_voiceover(shots, sf, fps, [x for x in (edit, s) if x])
        except Exception as e: print("voiceover failed", e); traceback.print_exc()
    for sc_ in [x for x in (s, edit) if x]:  # lock the final-render settings on both scenes
        sc_.render.fps, sc_.render.fps_base = fps, 1
        sc_.render.resolution_x, sc_.render.resolution_y, sc_.render.resolution_percentage = 1080, 1920, 100
        sc_.frame_start, sc_.frame_end = 1, frames
    if edit is not None:                     # open SS_EDIT so "Render Animation" gives the captioned + sound video
        for w in bpy.context.window_manager.windows:
            try: w.scene = edit
            except Exception as e: print("scene switch", e)
    for scr in D.screens:
        for a in scr.areas:
            if a.type == "VIEW_3D":
                for spc in a.spaces:
                    if spc.type == "VIEW_3D": spc.shading.type = "SOLID"   # keep viewport light, avoids freezes
    if HOOK.get("bk"):
        try: hook_blanket_refit()
        except Exception as e: print("blanket refit failed", e)
    try: n_sp = apply_screenplay(s, plan); print("shot-list applied:", n_sp)
    except Exception as e: print("shot-list failed", e); traceback.print_exc()
    try: face_life(s)
    except Exception as e: print("face life failed", e); traceback.print_exc()
    if HOOK.get("lion"):                          # mocap may have moved his arms/legs: check the gap to the lion once more
        try: keep_apart(HOOK["lion"], _man_points, frames)
        except Exception as e: print("clearance 2 failed", e)
    s.frame_set(1)
    bpy.ops.wm.save_mainfile()
    for w in bpy.context.window_manager.windows: w.scene = s
    found, fixed, left = auto_check(fix=p.auto_fix)
    try: c_ok, dfix, dweak = full_check(fix=p.auto_fix)            # every frame (character) + every shot (render), fix, re-check
    except Exception as e: print("full check failed", e); traceback.print_exc(); c_ok, dfix, dweak = False, 0, -1
    if edit is not None:
        for w in bpy.context.window_manager.windows: w.scene = edit
    bpy.ops.wm.save_mainfile()
    warn = []
    if not root: warn.append("hero model nahi mila (Sketchfab token daalo ya HERO search badlo)")
    if info and not info["ok"]: warn.append("slither path par nahi chala - SS_CHECK dekho")
    if lt_info: warn_lt = "Long take: %d hard cut (%s). " % (len(cuts) - 1, ", ".join("shot %d-%d ek camera" % (a, b) for a, b, n in lt_info))
    else: warn_lt = ""
    return warn_lt + "Scene ready: %d shots, %d frames. %s %s%sRender NAHI kiya." % (
        len(shots), frames, ("CHECK OK - har frame theek (%d fix kiye)." % dfix) if c_ok else ("CHECK: %d fix, %s jagah dikkat - SS_CHECK_ALL dekho." % (dfix, dweak)), ("WARN: " + "; ".join(warn) + ". ") if warn else "",
        "SS_EDIT khula hai: seedha Render > Render Animation (30fps, 1080x1920, captions + sound). " if p.captions else "")

class SS_OT_build(bpy.types.Operator):
    bl_idname = "ss.build"; bl_label = "4. Scene + cameras + FX banao"
    bl_description = "Render settings, world, light, ground, assets, cameras, FX, polish, compositor, sound aur auto check"
    def execute(self, ctx):
        plan = current_plan()
        if not plan: self.report({"ERROR"}, "Pehle step 1"); return {"CANCELLED"}
        try: set_status(build_scene(plan))
        except Exception as e:
            traceback.print_exc(); self.report({"ERROR"}, str(e)); set_status("Build error: %s" % e); return {"CANCELLED"}
        return {"FINISHED"}

# --------------------------------------------------------------------------------------
# 9) TOPIC -> RESEARCH (Wikipedia, free) -> SCRIPT (free AI: Ollama local / Gemini free) -> AUTO build
# --------------------------------------------------------------------------------------

WIKI = "https://en.wikipedia.org/w/api.php?"

WIKI_UA = {"User-Agent": "ShortsStudio/2.3 (Blender add-on for personal educational Shorts; contact: local user) python-urllib",
           "Api-User-Agent": "ShortsStudio/2.3 (personal Blender add-on)"}

def wiki_get(url):
    """Polite Wikipedia call (Wikimedia UA policy): gap between requests, long back-off and retry on 429."""
    for i in range(6):
        time.sleep(0.6)
        try: return http_json(url + "&maxlag=5", headers=WIKI_UA)
        except Exception as e:
            if ("429" in str(e) or "503" in str(e)) and i < 5: time.sleep(3.0 * (i + 1)); continue
            raise

def research_topic(topic, max_chars=7000):
    """Free research: Wikipedia articles that really match the topic (most keywords covered), only the relevant paragraphs."""
    stop = {"what", "happens", "does", "with", "your", "this", "that", "into", "when", "how", "why", "from", "the", "you",
            "and", "would", "could", "there", "their", "have", "about", "they", "them", "were", "will"}
    def stem(w):
        if w.endswith("ss") or w in ("species", "series", "news", "physics", "lens"): return w
        if w.endswith("ies") and len(w) > 5: return w[:-3] + "y"
        if w.endswith("es") and len(w) >= 5 and w[-3] in "sxz": return w[:-2]
        return w[:-1] if w.endswith("s") and len(w) > 4 else w
    keys = [stem(w) for w in re.findall(r"[a-z]+", topic.lower()) if len(w) > 3 and w not in stop]
    titles = []
    for qq in (topic, " ".join(keys)):
        if not qq.strip(): continue
        q = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": qq, "format": "json", "srlimit": 5})
        for h in wiki_get(WIKI + q).get("query", {}).get("search", []):
            t = h["title"]
            if re.search(r"\((film|movie|character|song|album|band|tv series|novel|video game|book|comics?|musician|musical|play|opera|game|franchise|show)", t.lower()): continue
            if t not in titles and not t.lower().startswith(("list of", "lists of")) and "disambiguation" not in t.lower():
                titles.append(t)
    arts = []
    for title in titles[:5]:
        q = urllib.parse.urlencode({"action": "query", "prop": "extracts|description", "explaintext": 1, "titles": title,
                                    "format": "json", "redirects": 1})
        pages = wiki_get(WIKI + q).get("query", {}).get("pages", {})
        desc = " ".join(pg.get("description", "") for pg in pages.values()).lower()
        if re.search(r"\b(film|movie|album|song|director|actor|actress|singer|rapper|band|novel|book|video game|television|tv series|episode|character|footballer|politician)\b", desc):
            continue                                       # pop-culture page with the same words, not the science
        txt = " ".join(pg.get("extract", "") for pg in pages.values()); low = txt.lower()
        cover = sum(1 for k in set(keys) if k in low)
        paras = [p.strip() for p in txt.split("\n") if len(p.strip()) > 80]
        def ps(p): pl = p.lower(); return sum(1 for k in set(keys) if k in pl) * 10 + sum(pl.count(k) for k in keys)
        keep = [p for p in sorted(paras, key=lambda p: -ps(p)) if ps(p) >= 10][:6]
        if keep: arts.append((cover * 100 + sum(ps(p) for p in keep), cover, title, keep))
    need = min(2, len(set(keys))) if keys else 0
    ranked = sorted(arts, key=lambda a: -a[0])
    arts = [a for a in ranked if a[1] >= need][:3] or ranked[:2]
    if arts: arts = [a for a in arts if a[0] >= 0.35 * arts[0][0]]          # drop weak, off-topic extras
    chunks = ["[%s]\n%s" % (t, "\n".join(k)) for _, _, t, k in arts]
    sources = ["https://en.wikipedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_")) for _, _, t, _ in arts]
    text = "\n\n".join(chunks)[:max_chars]
    if not text.strip(): raise RuntimeError("Wikipedia par is topic ka kuch nahi mila - topic thoda badal ke likho")
    return text, sources

APP_CAN = """WHAT THE APP CAN BUILD (write ONLY things from this list - anything else will not appear on screen):
- ONE hero model from the free web libraries (HERO line), 0-2 props (PROP lines). A human hero: HERO: mpfb man | 1.78 (or woman / old man / indian man).
- real motion capture for a human: walk, run, fall, get up, sit down, look around, turn around, point, wave, clap, scared, relief, dive aside, crawl, climb, jump.
- hand close-ups (camera on the hand): {fx:hand_point} {fx:hand_grab} {fx:hand_pinch} {fx:hand_hold} {fx:hand_fist} {fx:hand_open} {fx:hand_write}
- two people recorded together: {fx:shake_hands} {fx:pull_up} {fx:pass_object} {fx:pull_arm}. NO hugs, kisses, fights, wrestling.
- a crowd behind the hero: CROWD: <4-12> | cheer / clap / wave / look / scared / walk
- big sets: SET: living_room | kitchen | classroom | hospital | stadium | trench
- space: SPACE: earth | moon | mars | sun | reentry   (no HERO line needed)
- effects: {fx:fire} (real flames + smoke) {fx:pour} (water) {fx:debris} (a wall breaks into pieces) {fx:confetti} {fx:sparks} {fx:smoke}
  {fx:lightning} {fx:rain} {fx:glowdots} (glowing particles: pus, germs, energy) {fx:arrows} (glowing force / pressure arrows) {fx:xray}
- look: MOOD: night | warm | science | day      camera: STYLE: long_take (science: one camera that glides, 1-2 cuts) | cuts (stories)
"""

SCRIPT_SYSTEM = """You write YouTube Shorts scripts in the exact style of Zack D Films, in a strict text format for a Blender add-on.
STYLE: 25-35 seconds, 70-100 words, 10-14 short lines. Line 1 is the hook and already shows the most shocking moment
("This is what happens when..." / "If you ... this happens."). Then a common belief or myth, the surprising truth,
how it works step by step, one X-ray/inside moment, the most dramatic consequence, and a short punchline ending.
Simple words a 12-year-old understands. Every line is something we can SHOW on screen.
FACTS: use ONLY facts found in RESEARCH. No numbers or claims that are not in RESEARCH. No exaggeration.
ZACK LOOK: for anything about the human body use ENV skin_section (clean Zack-blue studio) and show only the body part that
matters (a finger, a hand, a knee), not a whole person. Show the inside with an x-ray / cross-section line.
FORMAT (nothing else, no markdown, no explanations):
TOPIC: <the question>
TEMPLATE: <one of: TEMPLATES>
ENV: <one of: ENVS>
HERO: <search words for ONE free realistic 3D model, e.g. "realistic sedan car"> | <its real length in meters>
PROP: <optional second model> | <meters>          (0-2 PROP lines)
INSIDE: <optional model shown only in x-ray> | <meters>   (0-1 INSIDE line)
<blank line>
<script lines, one sentence per line, each may end with tags>
TAGS: {fx:a,b} with a,b from: FXLIST  ;  {cam:x} with x from: CAMS
Put {fx:...} on the lines where that effect is visible. Use xray on 1-2 lines that explain the inside. Use punch on the myth-busting line.
Use rain/lightning only if the topic is about storms or electricity."""

def script_prompt(topic, research):
    sysmsg = APP_CAN + "\n" + (SCRIPT_SYSTEM.replace("TEMPLATES", ", ".join(TEMPLATES)).replace("ENVS", ", ".join(ENVS))
              .replace("FXLIST", " ".join(FX_LIST)).replace("CAMS", " ".join(list(CAM_PRESETS) + list(CAM_MOVES))))
    user = "TOPIC: %s\n\nRESEARCH (only use these facts):\n%s\n\nWrite the script now." % (topic, research)
    return sysmsg, user

def clean_ai_script(raw):
    t = re.sub(r"^```[a-z]*\s*|\s*```$", "", raw.strip(), flags=re.M)
    lines = []
    for ln in t.splitlines():
        s = ln.replace("**", "").replace("__", "").strip().strip("*").strip()
        s = re.sub(r"^(\d+[.)]|[-*•])\s+", "", s)               # numbered / bulleted lines
        if re.match(r"^(TAGS|NOTE|SOURCES?)\s*:", s, re.I): continue
        lines.append(s)
    return "\n".join(lines).strip() + "\n"

def validate_script(text, p):
    plan = plan_from_script(text, p)
    hero = [x for x in plan["subjects"] if x["role"] == "hero"]
    if not hero and not plan.get("space"): raise RuntimeError("HERO line missing")
    if not (6 <= len(plan["shots"]) <= 30): raise RuntimeError("needs 10-14 script lines, got %d shots" % len(plan["shots"]))
    words = len(plan["voiceover"].split())
    if not (45 <= words <= 140): raise RuntimeError("needs 70-100 words, got %d" % words)
    return plan

def start_auto(plan_text=None):
    """The whole pipeline after a script exists: read -> find + download free assets -> build -> check -> save."""
    if plan_text is not None: text_block("SS_SCRIPT", plan_text)
    plan = read_script_to_plan()
    if not bpy.data.filepath:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.join(project_dir(), slug(S().project_name) + "_WIP.blend"))
    def after_dl(ok):
        try: set_status(run_ui(build_scene, plan))
        except Exception as e:
            traceback.print_exc(); set_status("Build error: %s" % e)
    def after_find():
        set_status("Download ho raha hai ..."); start_download(after_dl)
    start_find(plan, after_find)

class SS_OT_topic_auto(bpy.types.Operator):
    bl_idname = "ss.topic_auto"; bl_label = "TOPIC SE POORI VIDEO"
    bl_description = ("Sirf topic do: Wikipedia research -> free AI script (sirf research ke facts) -> assets download -> "
                      "scene, cameras, FX, captions, sound -> check -> save. Render nahi")
    def execute(self, ctx):
        p = S(); topic = p.topic.strip()
        if not topic: self.report({"ERROR"}, "Upar Topic likho"); return {"CANCELLED"}
        cfg = ai_cfg()
        if cfg["provider"] == "GEMINI" and not cfg["gemini_key"].strip():
            self.report({"ERROR"}, "Preferences mein Gemini key daalo, ya AI ko Ollama par set karo"); return {"CANCELLED"}
        if not cfg["sketchfab_token"].strip():
            self.report({"WARNING"}, "Sketchfab token nahi hai - hero model sirf Poly Haven se milega")
        holder = {}
        def work():
            info = classify_topic(topic, cfg)
            research, sources = research_deep(topic, info, cfg)
            sysmsg, user = script_prompt(topic, research) if info["kind"] == "real" else story_prompt(topic, research, info["kit"])
            last_err, text = None, ""
            for attempt in range(3):
                msg = user if not last_err else (user + "\n\nYour previous answer was rejected: %s\nPrevious answer:\n%s\nFix it." % (last_err, text))
                try: raw = ai_chat(sysmsg, msg, cfg=cfg)
                except Exception as e:
                    if attempt == 0: return None, research, sources          # no AI reachable -> skeleton for the user
                    raise
                text = clean_ai_script(raw)
                try:
                    validate_script(text, holder["p"]); last_err = None; break
                except Exception as e:
                    last_err = str(e)
            if last_err: raise RuntimeError("AI ki script 3 baar galat aayi: " + last_err)
            src = "\n".join("# SOURCE: " + s for s in sources)
            plan_ = validate_script(text, holder["p"])
            sp = make_screenplay(plan_, research, cfg)                  # director: every shot, every second
            return text + "\n" + src + "\n", research, sources, sp, info
        holder["p"] = type("P", (), {"topic": p.topic, "template": p.template, "hero_search": p.hero_search, "hero_size": p.hero_size})
        def done(res):
            if len(res) == 3: res = tuple(res) + (None, None)
            text, research, sources, sp, info = res
            text_block("SS_RESEARCH", "TOPIC: %s\nTYPE: %s\n\nSOURCES:\n%s\n\n%s" % (
                topic, ("asli topic (facts)" if (info or {}).get("kind") == "real" else "kahani (realistic details ke saath)") if info else "-",
                "\n".join(sources), research))
            if text is None:
                facts = "\n".join("# " + ln[:160] for ln in research.splitlines() if ln.strip())[:4000]
                text_block("SS_SCRIPT", "TOPIC: %s\nTEMPLATE: %s\nHERO: realistic ??? | 1.0\n\n# AI nahi mila (Ollama band / Gemini key nahi).\n"
                           "# Neeche research ke facts hain - inse 10-14 lines likho, phir 'SAB KHUD BANAO' dabao.\n%s\n"
                           % (topic, p.template, facts))
                set_status("AI nahi mila: research ho gayi, SS_SCRIPT mein facts rakh diye. Lines likh ke SAB KHUD BANAO dabao.")
                return
            try:
                text_block("SS_SCRIPT", text)
                if sp: store_screenplay(sp[0], sp[1])
                run_ui(start_auto, text)
            except Exception as e:
                traceback.print_exc(); set_status("Error: %s" % e)
        run_async("Research + script + shot-list likh raha hai (AI)", work, done)
        return {"FINISHED"}

class SS_OT_auto(bpy.types.Operator):
    bl_idname = "ss.auto"; bl_label = "SAB KHUD BANAO (meri script se)"
    bl_description = "Script padho -> best free assets dhoondo + download -> scene, cameras, FX, sound -> auto check + fix -> save. Render nahi"
    def execute(self, ctx):
        try: start_auto()
        except Exception as e: self.report({"ERROR"}, str(e)); return {"CANCELLED"}
        return {"FINISHED"}

# --------------------------------------------------------------------------------------
# 8) CUSTOM ANIMATION (optional AI): AI writes bpy code, add-on runs it, auto-fixes errors (3 tries)
# --------------------------------------------------------------------------------------

CODE_SYSTEM = """You write Blender %s Python (bpy) code that runs inside the open scene.
Context you can use:
- Hero subject empty: bpy.data.objects['SS_HERO']. Downloaded models are children of empties named ROOT_<Name> in collection 'SS_ASSETS'.
- Cameras SS_CAM_01.. already animated; timeline markers switch cameras. Scene is 30 fps, 9:16.
- Helpers already defined: coll(name), set_interp(idb, 'LINEAR'|'BEZIER'|'CONSTANT'), fcurves(idb).
Rules: realistic, smooth motion with easing; no teleporting, no clipping into the ground, no on-screen text;
never call render or export operators; keyframe everything you animate; keep it under 150 lines.
Return ONLY one python code block."""

def scene_summary():
    s = bpy.context.scene
    objs = ["%s(%s) loc=%s" % (o.name, o.type, tuple(round(v, 2) for v in o.matrix_world.translation))
            for o in s.objects if not o.name.startswith(("SS_CAM", "SS_DUST"))][:60]
    shots = ["%d:%s" % (m.frame, m.name) for m in sorted(s.timeline_markers, key=lambda m: m.frame)]
    return "Frames 1-%d. Objects:\n%s\nShots: %s" % (s.frame_end, "\n".join(objs), ", ".join(shots))

def run_code(code):
    if bpy.data.filepath: bpy.ops.wm.save_mainfile()        # always save before running AI code
    ns = {"bpy": bpy, "math": math, "random": random, "coll": coll, "set_interp": set_interp, "fcurves": fcurves}
    try:
        from mathutils import Vector, Euler, Matrix, Quaternion
        ns.update(Vector=Vector, Euler=Euler, Matrix=Matrix, Quaternion=Quaternion)
    except Exception: pass
    exec(compile(code, "SS_CODE", "exec"), ns)

FORBIDDEN = ("render.render", "render.opengl", "os.remove", "shutil.rmtree", "subprocess", "wm.quit", "os.system")

class SS_OT_ai_code(bpy.types.Operator):
    bl_idname = "ss.ai_code"; bl_label = "5. Ye animation code likho + chalao"
    bl_description = "AI bpy code likhta hai (Text editor: SS_CODE), file save karke chalata hai, error aaye toh khud theek karwata hai"
    def execute(self, ctx):
        p = S(); req = p.code_request.strip()
        if not req: self.report({"ERROR"}, "Kya animate karna hai likho"); return {"CANCELLED"}
        summary = scene_summary(); system = CODE_SYSTEM % bpy.app.version_string
        state = {"try": 0, "msg": "Task: %s\n\nScene:\n%s" % (req, summary)}
        cfg = ai_cfg()
        def ask():
            return extract_code(ai_chat(system, state["msg"], cfg=cfg))
        def done(code):
            state["try"] += 1
            text_block("SS_CODE", code)
            bad = [f for f in FORBIDDEN if f in code]
            if bad:
                set_status("Code mein mana kiya hua call mila (%s) - chalaya nahi. SS_CODE dekho." % bad[0]); return
            if not p.auto_run:
                set_status("Code SS_CODE mein ready hai. Dekh ke 'SS_CODE chalao' dabao."); return
            try:
                run_code(code); bpy.ops.wm.save_mainfile() if bpy.data.filepath else None
                set_status("Animation code chal gaya (try %d). Viewport mein timeline scrub karke dekho." % state["try"])
            except Exception:
                err = traceback.format_exc(limit=3)
                if state["try"] >= 3:
                    set_status("3 try ke baad bhi error. SS_CODE aur console dekho."); print(err); return
                state["msg"] = ("Task: %s\n\nScene:\n%s\n\nYour previous code:\n```python\n%s\n```\nIt failed with:\n%s\nFix it. Return the full corrected code."
                                % (req, summary, code, err))
                run_async("Error aaya, AI theek kar raha hai (try %d)" % (state["try"] + 1), ask, done)
        run_async("AI code likh raha hai", ask, done)
        return {"FINISHED"}

class SS_OT_run_code(bpy.types.Operator):
    bl_idname = "ss.run_code"; bl_label = "SS_CODE chalao"
    def execute(self, ctx):
        t = bpy.data.texts.get("SS_CODE")
        if not t: return {"CANCELLED"}
        try: run_code(t.as_string()); self.report({"INFO"}, "Chal gaya")
        except Exception as e: self.report({"ERROR"}, str(e)); traceback.print_exc()
        return {"FINISHED"}

class SS_OT_voiceover_text(bpy.types.Operator):
    bl_idname = "ss.voiceover_text"; bl_label = "5. Voiceover text (time ke saath)"
    bl_description = "Har line ka start-end time + screen pe kya hai: apni awaaz record karke animation pe fit karo. voiceover.txt bhi save hota hai"
    def execute(self, ctx):
        try:
            plan = read_script_to_plan(); fps = 30; shots = plan["shots"]; sf = []
            for sh in shots:
                f0 = int(round(float(sh.get("start", 0)) * fps)) + 1
                sf.append((f0, max(f0 + 10, int(round(float(sh.get("end", 0)) * fps))), [x for x in (sh.get("fx") or []) if x in FX_LIST]))
            write_voiceover_text(shots, sf, fps)
        except Exception as e:
            self.report({"ERROR"}, str(e)); return {"CANCELLED"}
        bpy.ops.ss.open_text(name="SS_VOICEOVER"); set_status("Voiceover text ready: SS_VOICEOVER + voiceover.txt (project folder)")
        return {"FINISHED"}

class SS_OT_open_text(bpy.types.Operator):
    bl_idname = "ss.open_text"; bl_label = "Text kholo"
    name: StringProperty()
    def execute(self, ctx):
        t = bpy.data.texts.get(self.name)
        if not t: return {"CANCELLED"}
        for a in ctx.screen.areas:
            if a.type == "TEXT_EDITOR": a.spaces.active.text = t; return {"FINISHED"}
        bpy.ops.screen.area_split(direction="VERTICAL", factor=0.6)
        a = ctx.screen.areas[-1]; a.type = "TEXT_EDITOR"; a.spaces.active.text = t
        return {"FINISHED"}

class SS_OT_test_ai(bpy.types.Operator):
    bl_idname = "ss.test_ai"; bl_label = "AI connection test"
    def execute(self, ctx):
        cfg = ai_cfg()
        run_async("AI test", lambda: ai_chat("Reply with exactly: OK", "ping", cfg=cfg)[:40], lambda r: set_status("AI se jawab: " + r))
        return {"FINISHED"}

# --------------------------------------------------------------------------------------
# UI + settings
# --------------------------------------------------------------------------------------

# ---------------- SHOT EDITOR: kuch pasand nahi? us shot ko yahin se badlo (camera, roshni, chehra, cheezein) ----------------
def _ed_main():
    return next((x for x in D.scenes if x.name != "SS_EDIT" and x.timeline_markers), bpy.context.scene)

def _ed_shots(s=None):
    s = s or _ed_main()
    mk = sorted([m for m in s.timeline_markers if m.camera], key=lambda m: m.frame)
    return [(k, m.frame, (mk[k + 1].frame - 1) if k + 1 < len(mk) else s.frame_end, m.camera, m.name) for k, m in enumerate(mk)]

_ED_ITEMS = []
def _ed_lines():
    t = D.texts.get("SS_VOICEOVER"); out = {}
    if t:
        L_ = t.as_string().splitlines()
        for i, ln in enumerate(L_):
            m_ = re.match(r"\s*(\d+)\)\s+[\d.]+s", ln)
            if m_ and i + 1 < len(L_): out[int(m_.group(1))] = L_[i + 1].strip()
    return out

def _ed_items(self, ctx):
    s = _ed_main(); fps = s.render.fps or 30; lines = _ed_lines()
    out = [(str(k), "Shot %02d  %.1f-%.1fs  %s" % (k + 1, (f0 - 1) / fps, f1 / fps, (lines.get(k + 1) or nm.split("_", 1)[-1])[:34]),
            lines.get(k + 1, "")) for k, f0, f1, cam, nm in _ed_shots(s)]
    _ED_ITEMS[:] = out                                   # Blender needs the strings kept alive
    return _ED_ITEMS if out else [("0", "(pehle video banao)", "")]

def _ed_cur():
    s = _ed_main(); sh = _ed_shots(s)
    if not sh: return s, None
    try: k = int(S().ed_shot)
    except Exception: k = 0
    return s, sh[max(0, min(k, len(sh) - 1))]

def _ed_view(s, f):
    w = bpy.context.window; w.scene = s; s.frame_set(f)
    for a in w.screen.areas:
        if a.type == "VIEW_3D":
            sp = a.spaces.active; sp.region_3d.view_perspective = "CAMERA"
            if sp.shading.type == "SOLID": sp.shading.type = "MATERIAL"
            try:
                with bpy.context.temp_override(window=w, area=a, region=[r for r in a.regions if r.type == "WINDOW"][0]):
                    bpy.ops.view3d.view_center_camera()
            except Exception: pass

def _ed_orbit(cam, deg):
    fx = next((c for c in fcurves(cam) if c.data_path == "location" and c.array_index == 0), None)
    fy = next((c for c in fcurves(cam) if c.data_path == "location" and c.array_index == 1), None)
    if not (fx and fy): return
    for kx, ky in zip(fx.keyframe_points, fy.keyframe_points):
        a = math.radians(deg) * _lt_w(cam, kx.co[0]); ca, sa = math.cos(a), math.sin(a)
        for attr in ("co", "handle_left", "handle_right"):
            px, py = getattr(kx, attr)[1], getattr(ky, attr)[1]
            getattr(kx, attr)[1] = px * ca - py * sa; getattr(ky, attr)[1] = px * sa + py * ca
    fx.update(); fy.update()

def _ed_hide(s, top, f0, f1):
    """Hide an object and everything under it for frames f0..f1 only, keeping any visibility animation it already had."""
    objs = [top] + list(top.children_recursive); n = 0
    for o in objs:
        for path in ("hide_render", "hide_viewport"):
            fc = next((c for c in fcurves(o) if c.data_path == path), None)
            val = lambda f: bool(fc.evaluate(f)) if fc else bool(getattr(o, path))
            b_, a_ = val(f0 - 1), val(f1 + 1)
            if fc:
                for kp in [kp for kp in fc.keyframe_points if f0 - 1 <= kp.co.x <= f1 + 1][::-1]: fc.keyframe_points.remove(kp)
            for f, v in ((f0 - 1, b_), (f0, True), (f1, True), (f1 + 1, a_)):
                if f < 0: continue
                setattr(o, path, v); o.keyframe_insert(path, frame=f)
            fc = next((c for c in fcurves(o) if c.data_path == path), None)
            if fc:
                for kp in fc.keyframe_points: kp.interpolation = "CONSTANT"
        n += 1
    s.frame_set(s.frame_current)
    return n

ED_FACES = {"dard": dict(browDown=0.8, eyeSquint=0.8, mouthStretch=0.6, noseSneer=0.5, jawOpen=0.15, cheekSquint=0.5),
            "darr": dict(eyeWide=0.9, browInnerUp=1.0, jawOpen=0.35, mouthStretch=0.4),
            "khushi": dict(mouthSmile=0.8, cheekSquint=0.5, eyeSquint=0.25, browInnerUp=0.2),
            "gussa": dict(browDown=1.0, noseSneer=0.6, mouthPress=0.6, eyeSquint=0.4),
            "hairani": dict(eyeWide=0.8, browInnerUp=0.9, browOuterUp=0.7, jawOpen=0.45, mouthFunnel=0.3),
            "rahat": dict(eyeBlink=0.7, browInnerUp=0.5, mouthFunnel=0.5, jawOpen=0.15),
            "normal": dict()}

def _ed_face(s, f0, f1, mood):
    want = ED_FACES[mood]; n = 0
    for arm, body, clothes in _actor_parts():
        kbs = body.data.shape_keys.key_blocks
        bases = set(want) | {b for d_ in ED_FACES.values() for b in d_}
        for base in bases:
            for nm in (base, base + "Left", base + "Right"):
                kb = kbs.get(nm)
                if kb is None: continue
                fc = next((c for c in fcurves(body.data.shape_keys) if c.data_path == 'key_blocks["%s"].value' % nm), None)
                before = fc.evaluate(f0 - 1) if fc else kb.value; after = fc.evaluate(f1 + 1) if fc else kb.value
                v = want.get(base, 0.0)
                if fc:                                                # clear this shot's old acting for that key
                    for kp in [kp for kp in fc.keyframe_points if f0 <= kp.co.x <= f1][::-1]: fc.keyframe_points.remove(kp)
                for f, val in ((f0, before), (f0 + 6, v), (f1 - 4, v), (f1, after)):
                    kb.value = val; kb.keyframe_insert("value", frame=int(f))
                n += 1
    return n

def shot_edit(action, val=None):
    """One place for every manual fix. Returns a short Hinglish message."""
    if action == "done":                              # back to the final edit scene and save, ready to render
        ed = D.scenes.get("SS_EDIT")
        if ed: bpy.context.window.scene = ed
        if D.filepath:
            bpy.ops.wm.save_mainfile(); return "Badlav save ho gaye. Ab render kar sakte ho (Ctrl+F12)."
        return "File abhi save nahi hui. Ctrl+S dabao."
    s, sh = _ed_cur()
    if sh is None: return "Pehle video banao, phir shot badlo."
    k, f0, f1, cam, nm = sh; mid = (f0 + f1) // 2
    if action == "go": _ed_view(s, f0 + min(15, (f1 - f0) // 3)); return "Shot %02d dikha raha hoon." % (k + 1)
    if action == "closer": _scale_cam(cam, 0.8, local=True); msg = "camera paas kiya"
    elif action == "farther": _scale_cam(cam, 1.25, local=True); msg = "camera door kiya"
    elif action == "up": _raise_cam(cam, 0.35, local=True); msg = "camera upar kiya"
    elif action == "down": _raise_cam(cam, -0.3, local=True); msg = "camera neeche kiya"
    elif action == "left": _ed_orbit(cam, 20); msg = "camera left ghumaya"
    elif action == "right": _ed_orbit(cam, -20); msg = "camera right ghumaya"
    elif action == "zoomin": cam.data.lens = min(200, cam.data.lens * 1.25); msg = "zoom in (%.0fmm)" % cam.data.lens
    elif action == "zoomout": cam.data.lens = max(14, cam.data.lens / 1.25); msg = "zoom out (%.0fmm)" % cam.data.lens
    elif action == "blur":
        cam.data.dof.use_dof = not cam.data.dof.use_dof; msg = "background blur %s" % ("on" if cam.data.dof.use_dof else "off")
    elif action == "bright": _chk_exposure(s, f0, f1, +0.5); msg = "shot me roshni badhayi"
    elif action == "dark": _chk_exposure(s, f0, f1, -0.5); msg = "shot me roshni kam ki"
    elif action == "face": n = _ed_face(s, f0, f1, val); msg = "chehra: %s (%d keys)" % (val, n) if n else "is shot me koi character ka chehra nahi mila"
    elif action in ("hide", "bigger", "smaller"):
        o = bpy.context.active_object
        if o is None or not o.select_get(): return "Pehle 3D view me us cheez pe click karke select karo."
        top = o
        while top.parent is not None and top.parent.type != "ARMATURE" and not top.parent.name.startswith("SS_A_"): top = top.parent
        if action == "hide": n = _ed_hide(s, top, f0, f1); msg = "'%s' is shot me chhupa diya (%d parts)" % (top.name, n)
        else:
            k_ = 1.2 if action == "bigger" else 1 / 1.2; top.scale = tuple(v * k_ for v in top.scale); msg = "'%s' %s kiya" % (top.name, "bada" if action == "bigger" else "chhota")
    else: return "Ye badlav samajh nahi aaya."
    _ed_view(s, mid)
    return "Shot %02d: %s. Pasand nahi aaya to Ctrl+Z." % (k + 1, msg)

ED_WORDS = [  # Hinglish / English words in the 'kya badalna hai' box -> action
    (r"\b(paas|close|closer|nazdeek|kareeb)\b", ("closer", None)), (r"\b(door|far|farther|wide|peeche)\b", ("farther", None)),
    (r"\b(upar|up|high|oopar)\b", ("up", None)), (r"\b(neeche|niche|low|down)\b", ("down", None)),
    (r"\b(left|baaye|baye)\b", ("left", None)), (r"\b(right|daaye|daye)\b", ("right", None)),
    (r"\bzoom ?in\b", ("zoomin", None)), (r"\bzoom ?out\b", ("zoomout", None)), (r"\b(blur|dhundla)\b", ("blur", None)),
    (r"(roshni (badha|zyada|aur)|zyada roshni|brighter|\bandhera\b|\bdark\b|\bkaala\b|\bkala\b)", ("bright", None)),
    (r"(roshni kam|kam roshni|darker|\bchamak|\bjala\b|\bwhite\b|zyada bright|bahut bright)", ("dark", None)),
    (r"\b(dard|pain)\b", ("face", "dard")), (r"\b(darr|dar|dara|scared|fear)\b", ("face", "darr")),
    (r"\b(khush|smile|happy|hasi)\b", ("face", "khushi")), (r"\b(gussa|angry)\b", ("face", "gussa")),
    (r"\b(hairan|shock|surprise)\b", ("face", "hairani")), (r"\b(rahat|relief)\b", ("face", "rahat")),
    (r"\b(hata|hatao|remove|chhupa)\b", ("hide", None)), (r"\b(bada|bigger)\b", ("bigger", None)), (r"\b(chhota|smaller)\b", ("smaller", None))]

class SS_OT_shot_edit(bpy.types.Operator):
    bl_idname = "ss.shot_edit"; bl_label = "Shot badlo"; bl_options = {"REGISTER", "UNDO"}
    bl_description = "Chune hue shot me ye badlav karo (Ctrl+Z se wapas)"
    action: StringProperty(); val: StringProperty()
    def execute(self, ctx):
        msg = shot_edit(self.action, self.val or None); set_status(msg); self.report({"INFO"}, msg); return {"FINISHED"}

class SS_OT_shot_say(bpy.types.Operator):
    bl_idname = "ss.shot_say"; bl_label = "Ye badlo"; bl_options = {"REGISTER", "UNDO"}
    bl_description = "Box me likho kya badalna hai, jaise: 'camera paas karo, thoda upar, chehra darr wala'"
    def execute(self, ctx):
        p = S(); txt = (p.ed_say or "").lower(); done = []
        m_ = re.search(r"shot\s*(\d+)", txt)
        if m_ and 0 < int(m_.group(1)) <= len(_ed_shots()): p.ed_shot = str(int(m_.group(1)) - 1)
        for rx, (act, val) in ED_WORDS:
            if re.search(rx, txt): done.append(shot_edit(act, val))
        msg = " | ".join(d.split(": ", 1)[-1].split(". Pasand")[0] for d in done) if done else \
            "Samajh nahi aaya. Aise likho: paas / door / upar / neeche / left / right / zoom in / andhera / dard / darr / khush / hatao"
        set_status(msg); self.report({"INFO"}, msg); return {"FINISHED"}

class SS_PT_edit(bpy.types.Panel):
    bl_label = "Kuch pasand nahi? Badlo"; bl_space_type = "VIEW_3D"; bl_region_type = "UI"; bl_category = "Shorts"; bl_order = 0
    @classmethod
    def poll(cls, ctx): return bool(_ed_shots())
    def draw_header(self, ctx): self.layout.label(text="", icon="MODIFIER")
    def draw(self, ctx): draw_shot_editor(self.layout, S())

def draw_shot_editor(L, p):
    col = L.column(align=True)
    r = col.row(align=True); r.prop(p, "ed_shot", text=""); r.operator("ss.shot_edit", text="", icon="HIDE_OFF").action = "go"
    r = col.row(align=True); r.prop(p, "ed_say", text=""); r.operator("ss.shot_say", text="", icon="PLAY")
    col.separator(); col.label(text="Camera")
    g = col.grid_flow(columns=4, align=True)
    for a, t in (("closer", "Paas"), ("farther", "Door"), ("up", "Upar"), ("down", "Neeche"), ("left", "Left"), ("right", "Right"), ("zoomin", "Zoom +"), ("zoomout", "Zoom -")):
        g.operator("ss.shot_edit", text=t).action = a
    r = col.row(align=True); r.operator("ss.shot_edit", text="Blur on/off").action = "blur"
    r.operator("ss.shot_edit", text="Roshni +").action = "bright"; r.operator("ss.shot_edit", text="Roshni -").action = "dark"
    col.separator(); col.label(text="Chehra (is shot me)")
    g = col.grid_flow(columns=4, align=True)
    for mood in ("dard", "darr", "khushi", "gussa", "hairani", "rahat", "normal"):
        op = g.operator("ss.shot_edit", text=mood.capitalize()); op.action = "face"; op.val = mood
    col.separator(); col.label(text="Character ki movement (asli mocap)")
    r = col.row(align=True)
    r.operator("ss.motion_shot", text="Box wala kaam", icon="ARMATURE_DATA")
    r.operator("ss.mixamo_apply", text="Mixamo FBX", icon="IMPORT")
    col.separator(); col.label(text="Chuni hui cheez (3D view me click karo)")
    r = col.row(align=True)
    r.operator("ss.shot_edit", text="Is shot me hatao").action = "hide"
    r.operator("ss.shot_edit", text="Bada").action = "bigger"; r.operator("ss.shot_edit", text="Chhota").action = "smaller"
    col.separator()
    col.operator("ss.shot_edit", text="Ho gaya: save karo", icon="CHECKMARK").action = "done"
    col.label(text="Galti ho to Ctrl+Z", icon="INFO")
    col.label(text="Kahani badalni ho to script badal ke dobara banao")

# ---------------- MOTION KIT: asli insaani movement (CMU mocap 2500+ clips, free, bina login) + Mixamo FBX ----------------
MOCAP_INDEX_URL = "https://huggingface.co/datasets/gbionics/cmu-fbx/resolve/main/metadata.csv"
MOCAP_AVOID = ("dance", "salsa", "playground", "basketball", "soccer", "golf", "boxing", "charleston", "lindyhop", "indian",
               "swordplay", "cartwheel", "acrobat", "monkey", "chicken", "duck walk", "zombie", "michael jackson", "breakdance")
# action -> (regex on the line, CMU description words to look for, root motion?, keep legs (sitting) allowed?)
ACTIONS = [
    ("dive", r"\b(dives?|diving|dodges?|dodging|throws? (him|her)self|leaps? (aside|away|sideways)|jumps? (aside|away|sideways)|rolls? (away|aside))\b",
     ["jump sideways", "ducking", "duck under", "dive", "roll"], True),
    ("fall", r"\b(falls?|fell|falling|trips?|collapses?|slips?)\b", ["fall on face", "fall", "trip", "collapse"], True),
    ("get_up", r"\b(gets? up|got up|stands? up(?! tall)|stood up(?! tall)|rises?|getting up)\b", ["get up", "stand up", "getting up"], True),
    ("sit_down", r"\b(sits? down|sat down)\b", ["sit down", "sit on"], True),
    ("lie_down", r"\b(lies? down|lay down|lying down)\b", ["lie down", "lying"], True),
    ("crawl", r"\b(crawls?|crawling)\b", ["crawl"], True),
    ("climb", r"\b(climbs?|climbing)\b", ["climb"], True),
    ("jump", r"\b(jumps?|jumping|leaps?)\b", ["jump"], True),
    ("run", r"\b(runs?|running|ran|sprints?|flees?|fled|races?)\b", ["run", "jog"], True),
    ("walk", r"\b(walks?|walking|walked|strolls?)\b", ["walk"], True),
    ("startled", r"\b(startled|flinch(es)?|jumps? back|freezes?|froze|panics?|terrified|scared|shocked|gasps?)\b",
     ["scared", "surprised", "ducking"], False),
    ("turn", r"\b(turns? (around|back|his head|her head)|spins? around|looks? (back|behind|around))\b",
     ["scared", "look around", "turn around"], False),
    ("look", r"\b(looks?|stares?|watches?|notices?|gazes?|peeks?)\b", ["look around", "look", "searching"], False),
    ("relief", r"\b(relief|relieved|breath(e|es|ing)?|sighs?|exhausted|tired|pants?|panting|catches? (his|her) breath)\b",
     ["relaxed", "relaxing"], False),
    ("pain", r"\b(clutch(es)?|grabs? (his|her) (leg|arm|chest|stomach|head)|in pain|hurts?|limps?)\b", ["hurt", "injured", "limp", "pain"], False),
    ("cry", r"\b(cries|crying|cried|sobs?|weeps?)\b", ["cry", "sad"], False),
    ("celebrate", r"\b(celebrat\w*|cheers?|cheering|wins?|won|victory)\b", ["celebrate", "cheer", "victory"], False),
    ("wave", r"\b(waves?|waving)\b", ["wave"], False),
    ("point", r"\b(points?|pointing)\b", ["point"], False),
    ("punch", r"\b(punch(es)?|hits?|strikes?)\b", ["punch", "box"], False),
    ("kick", r"\b(kicks?|kicking)\b", ["kick"], False),
    ("throw", r"\b(throws?|tosses?)\b", ["throw"], False),
    ("pick_up", r"\b(picks? up|lifts?|grabs?|reaches? for)\b", ["pick up", "lift", "reach"], False),
    ("push", r"\b(push(es)?|shoves?)\b", ["push"], False),
    ("drink", r"\b(drinks?|sips?)\b", ["drink"], False),
    ("eat", r"\b(eats?|bites? into|chews?)\b", ["eat"], False),
    ("phone", r"\b(phone|calls?|dials?|texts?)\b", ["phone", "telephone"], False),
    ("clap", r"\b(claps?|applau\w+)\b", ["clap", "applaud"], False),
    ("stretch", r"\b(stretch(es)?|yawns?)\b", ["stretch", "yawn"], False),
    ("sit", r"\b(sits?|sitting|seated)\b", ["sit", "sitting"], False),
]
HUMAN_SUBJ = re.compile(r"\b(he|she|you|i|we|they|his|her|him|man|woman|boy|girl|guy|person|kid|child|father|mother|hiker|driver|player|doctor|patient)\b", re.I)
ANIMAL_SUBJ = re.compile(r"\b(it|its|lion|tiger|bear|shark|dog|cat|snake|wolf|bird|eagle|horse|cow|animal|beast|predator|car|truck|ball|rock|wave|earth|ground)\b", re.I)
_MOCAP_IDX = []

def mocap_index():
    """CMU clip list with descriptions (downloaded once, then cached). Falls back to the small built-in list."""
    if _MOCAP_IDX: return _MOCAP_IDX
    p = os.path.join(mocap_dir(), "cmu_index.csv")
    if not (os.path.exists(p) and os.path.getsize(p) > 20000):
        try:
            raw = http(MOCAP_INDEX_URL, headers={"User-Agent": "ShortsStudio"}, timeout=60)
            if len(raw) > 20000: open(p, "wb").write(raw)
        except Exception as e: print("mocap index download failed:", e)
    if os.path.exists(p):
        import csv
        for row in csv.reader(open(p, encoding="utf-8", errors="ignore")):
            if len(row) >= 2 and re.match(r"^\d+_\d+\.(fbx|bvh)$", row[0].strip()):
                tr = row[0].split(".")[0].strip(); a, b = tr.split("_")
                _MOCAP_IDX.append(("%02d_%02d" % (int(a), int(b)) if int(a) < 100 else "%d_%02d" % (int(a), int(b)), row[1].strip().lower()))
    if not _MOCAP_IDX:
        _MOCAP_IDX.extend((t, k.replace("_", " ")) for k, t in MOCAP_LIB.items())
    return _MOCAP_IDX

def find_action(text):
    """First human action in a line -> (action, words, root) or None. Ignores verbs whose subject is an animal / thing."""
    low = " " + (text or "").lower() + " "
    best = None
    for name, rx, words, root in ACTIONS:
        for m_ in re.finditer(rx, low):
            before = low[max(0, m_.start() - 40):m_.start()]
            clause = re.split(r"[,.;!?]| and | but | as | while ", before)[-1]
            if ANIMAL_SUBJ.search(clause) and not HUMAN_SUBJ.search(clause): continue
            if not HUMAN_SUBJ.search(clause) and not HUMAN_SUBJ.search(low[:m_.start()]): continue
            if best is None or m_.start() < best[3]: best = (name, words, root, m_.start())
            break
    return best[:3] if best else None

def pick_mocap(words, n=4):
    def score(desc):
        sc = 0
        for i, w in enumerate(words):
            if re.search(r"\b" + re.escape(w), desc): sc += 30 - i * 3
        if sc == 0: return -1
        if any(a in desc for a in MOCAP_AVOID) and not any(a in " ".join(words) for a in MOCAP_AVOID): sc -= 25
        return sc - len(desc.split()) * 1.5 - desc.count(",") * 8
    ranked = sorted(((score(d), t, d) for t, d in mocap_index()), key=lambda x: -x[0])
    out = [(t, d) for sc, t, d in ranked if sc > 0][:n]
    try:
        mx = [(score(d) + 40, "mx:" + pth, d) for d, pth in mixamo_moves()]
        mx = sorted([m for m in mx if m[0] > 40], key=lambda x: -x[0])
        out = [(t, d) for sc, t, d in mx[:2]] + out                  # your own Mixamo clips win over CMU
    except Exception as e: print("mixamo library", e)
    return out[:n]

# ---- one source = any mocap: CMU BVH or a Mixamo / any FBX armature, as joint positions per frame (CMU joint names) ----
def bvh_source(trial):
    if trial.startswith("mx:"):                                       # a Mixamo FBX from the library folder
        pth = trial[3:]
        if pth not in _MX_CACHE: _MX_CACHE[pth] = fbx_source(pth)
        return _MX_CACHE[pth]
    p = mocap_fetch(trial)
    if not p: return None
    joints, ft, frames = bvh_parse(p)
    idx = {j["name"]: k for k, j in enumerate(joints)}
    for a, b in (("LeftHand", "LeftFingerBase"), ("RightHand", "RightFingerBase")):
        if b not in idx and a + "_end" in idx: idx[b] = idx[a + "_end"]
    if "Neck1" not in idx and "Neck" in idx: idx["Neck1"] = idx["Head"] if "Head" in idx else idx["Neck"]
    if "Head_end" not in idx and "Head" in idx: idx["Head_end"] = idx["Head"]
    cache = {}
    def pos(k):
        k = max(0, min(len(frames) - 1, k))
        if k not in cache: cache[k] = bvh_positions(joints, frames[k])
        return cache[k]
    return {"idx": idx, "ft": ft, "n": len(frames), "pos": pos, "name": "CMU " + trial}


# ---------------- MIXAMO LIBRARY (v2.27): your own Mixamo downloads, used automatically ----------------
# Folder (Preferences > Mixamo folder, default <Projects>/_mixamo):
#   characters/  Mixamo characters, "FBX Binary", "With Skin", T-pose      -> ACTOR: mixamo remy | 1.78
#   moves/       Mixamo animations, "FBX Binary", "Without Skin", 30 fps    -> picked by name for every shot ("Falling Idle.fbx")
# Same rig on both = movement goes on 1:1. The path through the scene (jump, fall, walk route) stays normal keyframes.
_MX_CACHE = {}
MIXAMO_PACK = [  # what the kits ask for (Mixamo search name = the file name Mixamo gives it)
    "Standing Idle", "Nervously Look Around", "Jump", "Falling Idle", "Falling", "Hanging Idle", "Terrified", "Screaming",
    "Hard Landing", "Walking", "Running", "Waving", "Clapping", "Cheering", "Talking", "Pointing", "Looking Around",
    "Shocked", "Surprised", "Sitting Idle", "Crouch To Stand", "Stumble Backwards", "Dodging", "Hit Reaction"]

def mixamo_dir():
    d = ""
    try: d = (getattr(prefs(), "mixamo_dir", "") or "").strip()
    except Exception: pass
    if not d:
        try: d = os.path.join(os.path.expanduser(prefs().project_root), "_mixamo")
        except Exception: d = os.path.expanduser("~/OneDrive/Documents/BlenderProjects/_mixamo")
    return os.path.expanduser(d)

def _mx_files(sub):
    root = mixamo_dir(); out = []
    for d in (os.path.join(root, sub), root):
        if not os.path.isdir(d): continue
        for fn in sorted(os.listdir(d)):
            if fn.lower().endswith(".fbx"):
                out.append((re.sub(r"[_\-]+", " ", os.path.splitext(fn)[0]).lower().strip(), os.path.join(d, fn)))
        if out: break
    return out

def mixamo_moves():
    root = mixamo_dir(); chars = {p for _, p in _mx_files("characters")} if os.path.isdir(os.path.join(root, "characters")) else set()
    return [(n, p) for n, p in _mx_files("moves") if p not in chars]

def mixamo_actor(desc, root):
    """ACTOR: mixamo <name> -> that character FBX (rest pose, no animation), parented to root. False if none."""
    chars = _mx_files("characters") if os.path.isdir(os.path.join(mixamo_dir(), "characters")) else []
    if not chars: return False
    want = [w for w in re.findall(r"[a-z]+", (desc or "").lower()) if w not in ("mixamo", "shoes", "man", "woman")]
    pick = max(chars, key=lambda np_: sum(w in np_[0] for w in want))[1]
    before = set(D.objects)
    bpy.ops.import_scene.fbx(filepath=pick, automatic_bone_orientation=True)
    new = [o for o in D.objects if o not in before]
    arm = next((o for o in new if o.type == "ARMATURE"), None)
    if arm is None:
        for o in new: D.objects.remove(o, do_unlink=True)
        return False
    if arm.animation_data: arm.animation_data.action = None
    for pb in arm.pose.bones: pb.location = (0, 0, 0); pb.rotation_quaternion = (1, 0, 0, 0); pb.rotation_euler = (0, 0, 0); pb.scale = (1, 1, 1)
    C = coll("SS_ASSETS")
    for o in new:
        for c in list(o.users_collection): c.objects.unlink(o)
        C.objects.link(o)
        if o.parent is None: o.parent = root
    root["ss_mixamo"] = os.path.basename(pick)
    add_credit({"name": os.path.basename(pick), "author": "Adobe Mixamo", "url": "https://www.mixamo.com", "license": "Mixamo (free to use in projects)"})
    return True

MIXAMO_TO_CMU = {"hips": "Hips", "spine": "LowerBack", "spine1": "Spine", "spine2": "Spine1", "neck": "Neck", "head": "Head",
                 "headtop_end": "Head_end", "leftshoulder": "LeftShoulder", "leftarm": "LeftArm", "leftforearm": "LeftForeArm",
                 "lefthand": "LeftHand", "lefthandmiddle1": "LeftFingerBase", "rightshoulder": "RightShoulder", "rightarm": "RightArm",
                 "rightforearm": "RightForeArm", "righthand": "RightHand", "righthandmiddle1": "RightFingerBase",
                 "leftupleg": "LeftUpLeg", "leftleg": "LeftLeg", "leftfoot": "LeftFoot", "lefttoebase": "LeftToeBase",
                 "rightupleg": "RightUpLeg", "rightleg": "RightLeg", "rightfoot": "RightFoot", "righttoebase": "RightToeBase"}

def fbx_source(path):
    """Import a Mixamo (or similar) FBX, read its bone positions for every frame, delete it again."""
    before = set(D.objects)
    bpy.ops.import_scene.fbx(filepath=path, automatic_bone_orientation=True)
    new = [o for o in D.objects if o not in before]
    arm = next((o for o in new if o.type == "ARMATURE"), None)
    try:
        if arm is None or not arm.animation_data or not arm.animation_data.action: return None
        act = arm.animation_data.action; fa, fb = [int(round(x)) for x in act.frame_range]
        names = {}
        for b in arm.pose.bones:
            k = re.sub(r"^.*?:", "", b.name).lower().replace("mixamorig", "").strip("_")
            if k in MIXAMO_TO_CMU: names[MIXAMO_TO_CMU[k]] = b.name
        if not all(x in names for x in ("Hips", "LeftUpLeg", "RightUpLeg", "LeftArm", "RightArm", "Head")): return None
        if "Neck1" not in names: names["Neck1"] = names.get("Neck", names["Head"])
        if "Head_end" not in names: names["Head_end"] = names["Head"]
        order = sorted(names); idx = {n: i for i, n in enumerate(order)}
        sc = bpy.context.scene; keep = sc.frame_current; frames = []
        for f in range(fa, fb + 1):
            sc.frame_set(f)
            frames.append([(arm.matrix_world @ (arm.pose.bones[names[n]].tail if n.endswith("_end") else arm.pose.bones[names[n]].head)).copy() for n in order])
        sc.frame_set(keep)
        fps_src = sc.render.fps or 30
        return {"idx": idx, "ft": 1.0 / fps_src, "n": len(frames), "pos": lambda k: frames[max(0, min(len(frames) - 1, k))],
                "name": "Mixamo " + os.path.basename(path)}
    finally:
        for o in new:
            try: D.objects.remove(o, do_unlink=True)
            except Exception: pass

def _src_mirror(src):
    """Left <-> right mirrored copy of a source (so a dive to the left can become a dive to the right)."""
    idx = dict(src["idx"]); sw = {}
    for n in idx:
        m = n.replace("Left", "#").replace("Right", "Left").replace("#", "Right")
        if m in idx: sw[n] = idx[m]
    idx2 = {n: sw.get(n, i) for n, i in idx.items()}
    def pos(k):
        P = src["pos"](k); hips = P[idx["Hips"]]
        left = (P[idx["LeftUpLeg"]] - P[idx["RightUpLeg"]]).normalized()
        return [p - 2 * (p - hips).dot(left) * left for p in P]
    return dict(src, idx=idx2, pos=pos, name=src["name"] + " (mirror)")

def _ik_mute(arm, bones, f0, f1):
    """Switch IK constraints on these bones off for f0..f1 only, so the mocap rotations show."""
    for bn in bones:
        pb = arm.pose.bones.get(bn)
        if pb is None: continue
        for c in pb.constraints:
            if c.type != "IK": continue
            path = 'pose.bones["%s"].constraints["%s"].influence' % (bn, c.name)
            fc = next((x for x in fcurves(arm) if x.data_path == path), None)
            before = fc.evaluate(f0 - 1) if fc else c.influence; after = fc.evaluate(f1 + 1) if fc else c.influence
            if fc:
                for kp in [kp for kp in fc.keyframe_points if f0 - 1 <= kp.co.x <= f1 + 1][::-1]: fc.keyframe_points.remove(kp)
            for f, v in ((f0 - 1, before), (f0, 0.0), (f1, 0.0), (f1 + 1, after)):
                c.influence = v; c.keyframe_insert("influence", frame=f)
            fc = next((x for x in fcurves(arm) if x.data_path == path), None)
            if fc:
                for kp in fc.keyframe_points: kp.interpolation = "CONSTANT"

def _clear_bone_keys(arm, bones, f0, f1, paths=("rotation_quaternion", "rotation_euler", "location")):
    for fc in fcurves(arm):
        m_ = re.match(r'pose\.bones\["(.+)"\]\.(\w+)', fc.data_path)
        if m_ and m_.group(1) in bones and m_.group(2) in paths:
            for kp in [kp for kp in fc.keyframe_points if f0 <= kp.co.x <= f1][::-1]: fc.keyframe_points.remove(kp)
            for md in list(fc.modifiers):
                if md.type == "NOISE" and md.use_restricted_range and md.frame_start < f1 and md.frame_end > f0: md.blend_out = md.blend_in = 3

def mocap_apply_src(arm, bm, src, f0, f1, parts=("spine", "head", "arms", "legs"), weight=1.0, src_start=0.0, speed=1.0,
                    root_motion=False, step=1):
    """Retarget any mocap source onto the actor between f0 and f1 (bone directions in a body frame, rest poses may differ).
    root_motion: also moves + turns the pelvis like the clip (falls, dives, getting up); otherwise the body stays where the
    scene put it and only the limbs/spine/head act. Old keys + IK on those bones are switched off for the shot."""
    from mathutils import Quaternion, Vector, Matrix
    idx = src["idx"]; ft = src["ft"]
    sel = []
    for key_, (sa, sb) in MOCAP_MAP.items():
        part = "spine" if key_.startswith("spine") else "head" if key_ in ("neck", "head") else "legs" if key_[:-1] in ("thigh", "shin", "foot") else "arms"
        if part not in parts: continue
        sp_ = bm.get("spines") or []
        if key_.startswith("spine"): tb = sp_[int(key_[-1]) - 1] if len(sp_) >= int(key_[-1]) else None
        elif key_.startswith("clav"): tb = next((n for n in ("clavicle_" + key_[-1], "shoulder_" + key_[-1], "shoulder01_" + key_[-1]) if n in arm.pose.bones), None)
        elif key_.startswith("hand"): tb = bm.get("hand" + key_[-1])
        else: tb = bm.get(key_)
        if tb and tb in arm.pose.bones and sa in idx and sb in idx: sel.append((tb, idx[sa], idx[sb]))
    if not sel: return 0
    pel = bm.get("pelvis") if root_motion and bm.get("pelvis") in arm.pose.bones else None
    names = {n for n, _, _ in sel} | ({pel} if pel else set())
    order = [pb_ for pb_ in arm.pose.bones if pb_.name in names]
    _clear_bone_keys(arm, names, f0, f1)
    ik_b = [bm.get(k) for k in (("forearml", "forearmr", "handl", "handr") if "arms" in parts else ()) + (("shinl", "shinr", "footl", "footr") if "legs" in parts else ())]
    _ik_mute(arm, [b for b in ik_b if b], f0, f1)
    for pb_ in order: pb_.rotation_mode = "QUATERNION"
    ia = lambda n: idx.get(n)
    def src_frame(P):
        up = P[ia("Neck") if ia("Neck") is not None else ia("Spine1")] - P[ia("Hips")]
        return _body_frame(up, P[ia("LeftUpLeg")] - P[ia("RightUpLeg")])
    Mw = arm.matrix_world; Rw = Mw.to_quaternion().to_matrix(); sw = Mw.to_scale()[0] or 1.0
    sc = bpy.context.scene; sc.frame_set(f0); bpy.context.view_layer.update()
    def tpos(n): return Mw @ arm.pose.bones[n].head
    hips_t = (tpos(bm["thighl"]) + tpos(bm["thighr"])) / 2
    B_t = _body_frame(tpos(bm["neck"] if "neck" in bm else bm["head"]) - hips_t, tpos(bm["thighl"]) - tpos(bm["thighr"]))
    fps = sc.render.fps or 30
    k0 = int(round(src_start / ft)); P0 = src["pos"](k0); B_s0 = src_frame(P0); conv0 = B_t @ B_s0.transposed()
    leg_s = (P0[ia("LeftUpLeg")] - P0[ia("LeftLeg")]).length + (P0[ia("LeftLeg")] - P0[ia("LeftFoot")]).length
    leg_t = (tpos(bm["thighl"]) - tpos(bm["shinl"])).length + (tpos(bm["shinl"]) - tpos(bm["footl"])).length
    scale = leg_t / leg_s if leg_s > 1e-6 else 1.0
    hip0_s = (P0[ia("LeftUpLeg")] + P0[ia("RightUpLeg")]) / 2
    pel_m0 = arm.pose.bones[pel].matrix.copy() if pel else None
    keyed = 0
    for f in list(range(f0, f1 + 1, step)) + ([f1] if (f1 - f0) % step else []):
        k = k0 + int(round((f - f0) / fps * speed / ft))
        k = min(k, src["n"] - 1)                                            # hold the last pose, no jump back to the start
        P = src["pos"](k); B_s = src_frame(P)
        conv = conv0 if pel else B_t @ B_s.transposed()
        world = {}
        for pb_ in order:
            bone = pb_.bone; par = bone.parent
            if par is not None:
                Pw = world.get(par.name) or arm.pose.bones[par.name].matrix
                base = Pw @ (par.matrix_local.inverted() @ bone.matrix_local)
            else: base = bone.matrix_local.copy()
            if pb_.name == pel:
                D_w = conv0 @ (B_s @ B_s0.transposed()) @ conv0.transposed()
                D_a = Rw.transposed() @ D_w @ Rw
                hip_s = (P[ia("LeftUpLeg")] + P[ia("RightUpLeg")]) / 2
                dlt = Rw.transposed() @ (conv0 @ ((hip_s - hip0_s) * scale)) / sw
                R_new = (D_a @ pel_m0.to_3x3()).to_4x4(); R_new.translation = pel_m0.translation + dlt
            else:
                _, a, b = next(x for x in sel if x[0] == pb_.name)
                v_ = P[b] - P[a]
                if v_.length < 1e-5: continue
                d = (Rw.transposed() @ (conv @ v_)).normalized()
                y0 = base.to_3x3().col[1].normalized()
                R_new = (y0.rotation_difference(d).to_matrix() @ base.to_3x3()).to_4x4(); R_new.translation = base.translation
            world[pb_.name] = R_new
            bas = base.inverted() @ R_new
            q = bas.to_quaternion()
            if weight < 1.0: q = Quaternion().slerp(q, weight)
            pb_.rotation_quaternion = q; pb_.keyframe_insert("rotation_quaternion", frame=f)
            if pb_.name == pel: pb_.location = bas.translation * weight; pb_.keyframe_insert("location", frame=f)
            keyed += 1
    return len(order) if keyed else 0

def _actor_rig():
    for arm, body, clothes in _actor_parts():
        bm = _bone_map(arm)
        if all(k in bm for k in ("thighl", "thighr", "shinl", "footl", "head")): return arm, bm
    return None, None

def _is_sitting(arm, bm, f):
    bpy.context.scene.frame_set(f); bpy.context.view_layer.update(); Mw = arm.matrix_world
    hip = (Mw @ arm.pose.bones[bm["thighl"]].head); foot = Mw @ arm.pose.bones[bm["footl"]].head; knee = Mw @ arm.pose.bones[bm["shinl"]].head
    leg = (hip - knee).length + (knee - foot).length
    return (hip.z - foot.z) < 0.7 * leg

NO_MOTION_KITS = {"sleep_pain", "touch_pain", "transfusion", "wheelie", "hair_lift", "roof_jump", "car_skate", "mud_escape"}   # bed / bike / rope contact: kit keeps control

def apply_actor_motion(s, plan, sp=None):
    """Every shot where the human DOES something (from the shot-list beats or the voiceover line) gets real motion capture
    instead of code poses. Returns {shot index: description} for the shot-list."""
    out = {}
    if (plan.get("hook") or {}).get("type") in NO_MOTION_KITS or not getattr(S(), "real_motion", True): return out
    arm, bm = _actor_rig()
    if arm is None: return out
    if not plan.get("hook"):                       # base layer: never a frozen A-pose - a calm, breathing standing idle under everything
        for trial, desc in pick_mocap(["relaxed", "stand", "idle", "look around"], n=4):
            src = bvh_source(trial)
            if src is None: continue
            try:
                if mocap_apply_src(arm, bm, src, 1, s.frame_end, root_motion=False, step=2, speed=0.8): out[-1] = "idle: %s" % src["name"]; break
            except Exception as e: print("idle mocap", e)
    for k, f0, f1, cam, nm in _ed_shots(s):
        d = sp[min(k, len(sp) - 1)] if sp else {}
        text = " ".join([plan["shots"][k]["narration"] if k < len(plan["shots"]) else ""] + [b.get("what", "") for b in d.get("beats", [])])
        act = find_action(text)
        if not act: continue
        name, words, root = act
        sitting = _is_sitting(arm, bm, f0)
        parts = ("spine", "head", "arms") if sitting and not root else ("spine", "head", "arms", "legs")
        kit = bool(plan.get("hook"))
        for trial, desc in pick_mocap(words):
            src = bvh_source(trial)
            if src is None: continue
            if name == "dive" and HOOK.get("dive_side") in ("l", "r"):          # the kit knows where the danger is: dive away
                P = src["pos"](src["n"] - 1); P0 = src["pos"](0); ia = src["idx"]
                left = (P0[ia["LeftUpLeg"]] - P0[ia["RightUpLeg"]]).normalized()
                went = (P[ia["Hips"]] - P0[ia["Hips"]]).dot(left)
                if (went > 0) != (HOOK["dive_side"] == "l"): src = _src_mirror(src)
            try:
                n = mocap_apply_src(arm, bm, src, f0, f1, parts=parts, root_motion=(root and not kit),
                                    src_start=_best_start(src, name), speed=1.0)
            except Exception as e:
                print("motion shot %d (%s):" % (k + 1, trial), e); traceback.print_exc(); n = 0
            if n:
                out[k] = "%s: %s '%s'%s" % (name, src["name"], desc[:50], "" if parts[-1] == "legs" else " (upper body, baitha hai)")
                break
    return out

def _best_start(src, name):
    """Skip the dull start of a clip: for big actions start a little before the fastest moment."""
    if name not in ("dive", "fall", "jump", "startled", "turn", "get_up"): return 0.0
    ia = src["idx"]; best, bk = 0.0, 0; step = max(1, int(0.1 / src["ft"]))
    prev = None
    for k in range(0, src["n"], step):
        h = src["pos"](k)[ia["Hips"]]
        if prev is not None:
            v = (h - prev).length
            if v > best: best, bk = v, k
        prev = h
    return max(0.0, bk * src["ft"] - 0.6)

class SS_OT_mixamo_apply(bpy.types.Operator):
    bl_idname = "ss.mixamo_apply"; bl_label = "Mixamo movement is shot pe lagao"; bl_options = {"REGISTER", "UNDO"}
    bl_description = "Downloads ki sabse nayi Mixamo FBX (Without Skin) ki movement chune hue shot me character pe lagao"
    def execute(self, ctx):
        files = sorted(glob.glob(os.path.join(os.path.expanduser("~"), "Downloads", "*.fbx")), key=os.path.getmtime)
        if not files: self.report({"ERROR"}, "Downloads me koi FBX nahi mila"); return {"CANCELLED"}
        s, sh = _ed_cur()
        if sh is None: self.report({"ERROR"}, "Pehle video banao"); return {"CANCELLED"}
        k, f0, f1, cam, nm = sh
        arm, bm = _actor_rig()
        if arm is None: self.report({"ERROR"}, "Is video me koi character nahi hai"); return {"CANCELLED"}
        ctx.window.scene = s
        src = fbx_source(files[-1])
        if src is None: self.report({"ERROR"}, "Ye FBX me insaani movement nahi mili (Mixamo se 'FBX, Without Skin' lo)"); return {"CANCELLED"}
        sitting = _is_sitting(arm, bm, f0)
        n = mocap_apply_src(arm, bm, src, f0, f1, parts=("spine", "head", "arms") if sitting else ("spine", "head", "arms", "legs"))
        msg = ("Shot %02d: %s laga diya (%d bones)." % (k + 1, src["name"], n)) if n else "Movement nahi lag payi"
        _ed_view(s, (f0 + f1) // 2); set_status(msg); self.report({"INFO"}, msg); return {"FINISHED"}

class SS_OT_motion_shot(bpy.types.Operator):
    bl_idname = "ss.motion_shot"; bl_label = "Asli movement (mocap) is shot pe"; bl_options = {"REGISTER", "UNDO"}
    bl_description = "Box me likha kaam (jaise 'dive', 'scared', 'get up') ki asli mocap movement chune hue shot pe lagao"
    def execute(self, ctx):
        s, sh = _ed_cur(); p = S()
        if sh is None: self.report({"ERROR"}, "Pehle video banao"); return {"CANCELLED"}
        k, f0, f1, cam, nm = sh
        arm, bm = _actor_rig()
        if arm is None: self.report({"ERROR"}, "Is video me koi character nahi hai"); return {"CANCELLED"}
        want = (p.ed_say or "").strip().lower()
        act = find_action("he " + want) if want else None
        words = act[1] if act else [w for w in re.findall(r"[a-z]+", want) if len(w) > 2][:3]
        if not words: self.report({"ERROR"}, "Box me likho kya karna hai: dive / scared / get up / run / fall ..."); return {"CANCELLED"}
        ctx.window.scene = s
        sitting = _is_sitting(arm, bm, f0)
        for trial, desc in pick_mocap(words):
            src = bvh_source(trial)
            if src is None: continue
            n = mocap_apply_src(arm, bm, src, f0, f1, parts=("spine", "head", "arms") if sitting and not (act and act[2]) else ("spine", "head", "arms", "legs"),
                                src_start=_best_start(src, act[0] if act else ""))
            if n:
                msg = "Shot %02d: asli movement '%s' (%s). Pasand nahi to Ctrl+Z." % (k + 1, desc[:40], src["name"])
                _ed_view(s, (f0 + f1) // 2); set_status(msg); self.report({"INFO"}, msg); return {"FINISHED"}
        self.report({"ERROR"}, "Is kaam ki movement library me nahi mili"); return {"CANCELLED"}

# ---------------- DIRECTOR: title -> asli ya kahani? -> research -> script -> har second ki shot-list -> build pe lagao ----------------
HOOK_KITS = {
    "sleep_pain": "a person asleep in bed suddenly feels pain in one body part (add | leg/arm/chest/head)",
    "touch_pain": "a person touches something and feels a sudden sharp pain",
    "transfusion": "a patient in a hospital bed gets a blood transfusion through an IV",
    "wheelie": "a person on a bicycle lifts the front wheel and rides a wheelie",
    "hair_lift": "how much weight human hair can hold, a person lifted by their hair",
    "quake": "how earthquakes happen: plates, fault, waves, a street shaking",
    "lion_attack": "a lion stalks a man sitting at a valley edge, charges, he dives aside, relief",
    "roof_jump": "a man jumps off a tall building roof holding an umbrella like a parachute; it flips; freeze before the ground",
    "car_skate": "a man jumps off a moving pickup truck onto a skateboard; he keeps the car's speed, wobble, a pebble stops the board, he flies",
}
HOOK_KITS["mud_escape"] = "a man sinks into deep mud / quicksand, struggles, leans back, floats, wiggles his legs free and escapes"
STORY_HINT = re.compile(r"\b(a|the|an)\s+(man|woman|boy|girl|kid|child|person|guy|lion|tiger|dog|cat|shark|bear|snake)\b.*\b("
                        r"attack|attacks|saves?|runs?|falls?|jumps?|chases?|fights?|escapes?|sits?|walks?|finds?|meets?|dodges?|bites?)",
                        re.I)

def classify_topic(topic, cfg=None):
    """'real' = a fact question to research; 'story' = a little scene to invent (still researched for realistic details)."""
    out = {"kind": "real", "queries": [], "kit": ""}
    t = topic.strip()
    if STORY_HINT.search(t) and "?" not in t and not re.match(r"^(how|what|why|does|do|can|is|are|when|which|where)\b", t, re.I):
        out["kind"] = "story"
    try:
        sysmsg = ("Classify a YouTube Shorts title. kind=real when it asks a factual / science / history question to be "
                  "explained with true facts; kind=story when it describes a little scene with characters to be acted out. "
                  "queries = 3-5 short English Wikipedia search phrases for the REAL facts the video needs (for a story: the real "
                  "behaviour of the animals, people, places, physics in it). kit = the ONE ready animation kit that clearly fits, "
                  "else \"\". Kits: " + json.dumps(HOOK_KITS) + '. Return ONLY JSON {"kind":"real|story","queries":[],"kit":""}')
        j = extract_json(ai_chat(sysmsg, "TITLE: " + t, want_json=True, cfg=cfg)) or {}
        if j.get("kind") in ("real", "story"): out["kind"] = j["kind"]
        out["queries"] = [str(q)[:80] for q in (j.get("queries") or []) if str(q).strip()][:5]
        out["kit"] = j.get("kit") if j.get("kit") in HOOK_KITS else ""
    except Exception as e:
        print("classify (AI) failed, using rules:", e)
    if not out["queries"]:
        out["queries"] = rule_queries(t, out["kind"])
    return out

PREDATORS = {"lion", "tiger", "shark", "bear", "wolf", "crocodile", "alligator", "leopard", "cheetah", "jaguar", "hyena", "snake",
             "python", "cobra", "eagle", "orca", "hippo", "elephant", "rhino", "buffalo", "gorilla", "octopus", "spider", "scorpion"}
PLACES = {"valley", "cliff", "ocean", "sea", "forest", "jungle", "desert", "mountain", "river", "cave", "volcano", "savanna",
          "beach", "lake", "glacier", "canyon", "swamp", "island", "space", "moon"}
Q_STOP = {"what", "happens", "happen", "does", "with", "your", "this", "that", "into", "when", "how", "why", "from", "the", "you",
          "and", "would", "could", "there", "their", "have", "about", "they", "them", "were", "will", "work", "works", "make",
          "much", "many", "really", "like", "near", "very", "some", "after", "before", "while", "then", "just", "him", "her",
          "his", "man", "woman", "person", "guy", "sitting", "watches", "watching", "attacks", "attack", "dodges", "survives", "saves"}

def rule_queries(t, kind):
    """No AI: Wikipedia search words from the title (main nouns first, plus the real behaviour of animals in a story)."""
    def sing(w):
        if w.endswith("ies") and len(w) > 5: return w[:-3] + "y"
        if w.endswith("es") and len(w) >= 5 and w[-3] in "sxz": return w[:-2]
        return w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 4 else w
    words = [sing(w) for w in re.findall(r"[a-z]+", t.lower()) if len(w) > 2]
    keys = [w for w in dict.fromkeys(words) if w not in Q_STOP and w not in ("can", "are", "for", "get", "did", "its", "our", "was")]
    q = []
    for w in keys:
        if w in PREDATORS: q += [w, w + " hunting behavior"]
    for w in keys:
        if w in PLACES: q.append(w)
    if kind == "real":
        q = [" ".join(keys[:4])] + keys[:3] + q
    return [x for x in dict.fromkeys(q) if x.strip()][:5] or [t]

def gemini_web_research(topic, queries, cfg):
    """Google Search through Gemini (free key): detailed facts + real web sources. Returns (text, sources) or None."""
    if cfg.get("provider") != "GEMINI" or not cfg.get("gemini_key", "").strip(): return None
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (cfg["gemini_model"], urllib.parse.quote(cfg["gemini_key"])))
    ask = ("Research this for a 30-second educational YouTube Short: %s\nAlso look up: %s\n"
           "Give 12-20 short, precise, checkable facts (numbers with units, how it looks, how it moves, what happens step by step, "
           "common myths and the truth). Only facts you found in the search results. Plain lines, no markdown."
           % (topic, "; ".join(queries)))
    body = {"contents": [{"role": "user", "parts": [{"text": ask}]}], "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2}}
    try:
        r = http_json(url, body, timeout=240)
        cand = r["candidates"][0]
        text = "".join(p.get("text", "") for p in cand["content"]["parts"]).strip()
        src = []
        for ch in (cand.get("groundingMetadata") or {}).get("groundingChunks", []):
            w = ch.get("web") or {}
            if w.get("uri"): src.append("%s  (%s)" % (w["uri"], w.get("title", "")))
        return (text, src) if len(text) > 200 else None
    except Exception as e:
        print("web research failed, Wikipedia only:", e); return None

def research_deep(topic, info, cfg):
    """Wikipedia (always free) + Google Search via Gemini when a key is set. A story never fails for lack of research."""
    texts, sources = [], []
    for q in [q for q in info["queries"] if q.lower() != topic.lower()] + [topic]:
        try:
            tx, src = research_topic(q, max_chars=3500)
            new = [s for s in src if s not in sources]
            if new: texts.append(tx); sources += new
        except Exception as e:
            print("wiki research '%s':" % q, e)
        if sum(len(x) for x in texts) > 9000: break
    web = gemini_web_research(topic, info["queries"], cfg)
    if web:
        texts.insert(0, "[Google search facts]\n" + web[0]); sources = web[1] + sources
    text = "\n\n".join(texts)[:12000]
    if not text.strip() and info["kind"] == "real":
        raise RuntimeError("Is topic par internet pe kuch pakka nahi mila - title thoda saaf likho")
    return text, sources

STORY_SYSTEM = """You write a short STORY Short in the exact style of Zack D Films, in a strict text format for a Blender add-on.
STYLE: 25-35 seconds, 70-100 words, 14-20 VERY short lines (3-7 words each = one 1-1.5 second shot), third person, present tense.
Line 1 is the hook: the danger or the strange moment, right away. Build tension line by line, one clear action per line,
the climax, then a short relief / punchline ending. Simple words. Every line must be something we can SHOW.
ZACK RULES: characters NEVER fight, wrestle, grab or touch each other or an animal - show danger with close-ups of eyes,
faces, hands and the threat, and with quick cuts. People only do simple actions: stand, walk, run, turn around, look, point,
pick up, fall, get up, sit, scream, breathe out. Strong reactions on faces (scream, wide eyes). One location, few objects.
REALISM: animals, people and physics behave exactly as in RESEARCH (how they move, hunt, react). No fantasy.
KIT: KITLINE
FORMAT (nothing else, no markdown, no explanations):
TOPIC: <the title>
TEMPLATE: <one of: TEMPLATES>
ENV: <one of: ENVS>
HOOKLINES
HERO: <search words for ONE free realistic 3D model> | <its real length in meters>
PROP: <optional second model> | <meters>          (0-2 PROP lines)
<blank line>
<script lines, one sentence per line, each may end with tags>
TAGS: {fx:a,b} with a,b from: FXLIST  ;  {cam:x} with x from: CAMS"""

def story_prompt(topic, research, kit):
    if kit:
        kl = ("this story uses the ready animation kit '%s' (%s). Keep the story to exactly what that kit shows." % (kit, HOOK_KITS[kit]))
        hl = "HOOK: %s\nACTOR: mpfb man shoes | 1.78" % kit
    else:
        kl = "no ready kit fits, so tell it with ONE hero model and camera moves; do not need humans acting."
        hl = ""
    sysmsg = APP_CAN + "\n" + (STORY_SYSTEM.replace("KITLINE", kl).replace("HOOKLINES", hl).replace("TEMPLATES", ", ".join(TEMPLATES))
              .replace("ENVS", ", ".join(ENVS)).replace("FXLIST", " ".join(FX_LIST)).replace("CAMS", " ".join(list(CAM_PRESETS) + list(CAM_MOVES))))
    user = "TITLE: %s\n\nRESEARCH (real-world details to keep it believable):\n%s\n\nWrite the script now." % (topic, research or "(none)")
    return sysmsg, user

# ---- the shot-list: every shot like a movie script, second by second ----
SP_FACES = list(ED_FACES)
SP_FRAMING = ["extreme_close", "close", "medium", "wide"]
SP_ANGLE = ["eye", "low", "high", "top"]
SP_MOVE = ["push_in", "pull_out", "orbit", "track", "handheld", "static", "whip"]
CAM_TO_FRAME = {"macro_push": ("extreme_close", "eye", "push_in"), "macro_orbit": ("extreme_close", "eye", "orbit"),
                "side_track": ("medium", "eye", "track"), "low_track": ("medium", "low", "track"),
                "focus_pull": ("close", "eye", "static"), "pull_back": ("wide", "high", "pull_out"),
                "top_down": ("wide", "top", "static"), "whip_in": ("close", "eye", "whip"), "hook": ("close", "eye", "handheld")}
MOOD_WORDS = [("dard", r"\b(pain|hurts?|ouch|agony|cramp|aches?|burns?)\b"),
              ("darr", r"\b(scared|fear|afraid|alone|creeps?|snaps?|danger|panic|terrif|stalk|watching|hunts?)\b"),
              ("hairani", r"\b(suddenly|shock|surpris|realizes?|what\b|wow|turns around)\b"),
              ("rahat", r"\b(relief|safe|breath|survives?|alive|calm|finally)\b"),
              ("khushi", r"\b(happy|smile|laughs?|enjoy|perfect|beautiful|loves?)\b"),
              ("gussa", r"\b(angry|furious|rage)\b")]
FX_SOUND = {"xray": "deep whoosh into the body", "sparks": "electric crackle", "smoke": "hiss", "mist": "soft spray", "drops": "drips",
            "flash": "camera-flash pop", "shake": "low rumble", "glow": "warm hum", "slither": "scales on ground", "punch": "snap-zoom whoosh",
            "lightning": "thunder crack", "rain": "rain", "pain": "sharp sting + gasp", "sleep": "slow breathing", "grab": "cloth rustle",
            "glowdots": "soft bubbling fizz", "arrows": "low pressure thump"}

SCREENPLAY_SYSTEM = """You are the director and storyboard artist of a Zack D Films style vertical 3D Short.
For EVERY shot write a precise movie-script description so an animator knows exactly what each second looks like.
Zack rules: camera almost always moving, something happens every second, faces show BIG exaggerated emotion
(mouth wide open screaming, eyes wide), close-ups of faces, hands and objects for feelings, wide only to show scale or danger,
low angles for threat, high angles for helplessness, slow motion on the key moment.
Characters never touch / fight each other: danger is shown by cutting between the threat and the reaction.
Light: night stories = deep blue-teal with fog, indoor = warm lamp light, science = clean bright studio blue.
Return ONLY JSON {"shots":[...]} with exactly N items, in order, each:
{"framing": one of FRAMING, "angle": one of ANGLES, "move": one of MOVES, "lens_mm": 18-135, "blur": true/false,
 "subject": "what is in frame", "beats": [{"t": seconds from the start of the shot, "what": "exact action at that moment"}],
 "face": one of FACES (the human's expression, "normal" if no human), "hands": "what the hands do",
 "light": "light and colour mood", "sound": ["sound effects"], "feel": "what the viewer must feel"}
Beats: 2-4 per shot, covering the whole shot length."""

def rule_screenplay(plan):
    out = []
    for sh in plan["shots"]:
        txt = sh.get("narration", ""); low = txt.lower(); d = max(0.5, sh["end"] - sh["start"])
        fr, an, mv = CAM_TO_FRAME.get(sh.get("camera"), ("medium", "eye", "push_in"))
        face = next((m for m, rx in MOOD_WORDS if re.search(rx, low)), "normal")
        if any(x in sh.get("fx", []) for x in ("pain", "ouch")): face = "dard"
        out.append({"framing": fr, "angle": an, "move": mv, "lens_mm": 85 if fr == "extreme_close" else 50 if fr == "close" else 35,
                    "blur": fr in ("extreme_close", "close"), "subject": sh.get("subject") or "hero",
                    "beats": [{"t": 0.0, "what": txt}, {"t": round(d * 0.6, 1), "what": "reaction / result of: " + txt[:60]}],
                    "face": face, "hands": "natural, following the action", "light": "",
                    "sound": [FX_SOUND[f] for f in sh.get("fx", []) if f in FX_SOUND] or ["ambience"], "feel": ""})
    return out

def _sp_clean(sp, plan):
    base = rule_screenplay(plan)
    if not isinstance(sp, list): return base
    out = []
    for i, b in enumerate(base):
        a = sp[i] if i < len(sp) and isinstance(sp[i], dict) else {}
        c = dict(b)
        for k in ("subject", "hands", "light", "feel"):
            if isinstance(a.get(k), str) and a[k].strip(): c[k] = a[k].strip()[:200]
        if a.get("framing") in SP_FRAMING: c["framing"] = a["framing"]
        if a.get("angle") in SP_ANGLE: c["angle"] = a["angle"]
        if a.get("move") in SP_MOVE: c["move"] = a["move"]
        if a.get("face") in SP_FACES: c["face"] = a["face"]
        if isinstance(a.get("blur"), bool): c["blur"] = a["blur"]
        try: c["lens_mm"] = max(14, min(200, int(a.get("lens_mm", c["lens_mm"]))))
        except Exception: pass
        if isinstance(a.get("beats"), list) and a["beats"]:
            c["beats"] = [{"t": round(float(x.get("t", 0)), 1), "what": str(x.get("what", ""))[:160]} for x in a["beats"][:5] if isinstance(x, dict)] or c["beats"]
        if isinstance(a.get("sound"), list) and a["sound"]: c["sound"] = [str(x)[:50] for x in a["sound"][:5]]
        out.append(c)
    return out

def make_screenplay(plan, research="", cfg=None):
    """AI director when an AI is set, otherwise rules from the script words. Always returns one entry per shot."""
    shots = plan["shots"]
    try:
        sysmsg = (SCREENPLAY_SYSTEM.replace("FRAMING", str(SP_FRAMING)).replace("ANGLES", str(SP_ANGLE))
                  .replace("MOVES", str(SP_MOVE)).replace("FACES", str(SP_FACES)).replace("exactly N", "exactly %d" % len(shots)))
        lst = "\n".join("%d) %.1fs-%.1fs (%.1fs) [%s] %s" % (i + 1, sh["start"], sh["end"], sh["end"] - sh["start"],
                        ",".join(sh.get("fx", [])), sh.get("narration", "")) for i, sh in enumerate(shots))
        user = ("TOPIC: %s\nSETTING: %s\nHUMAN ON SCREEN: %s\n\nSHOTS (voiceover line of each):\n%s\n\nFACTS:\n%s"
                % (plan.get("titles", [""])[0], plan.get("environment", ""), "yes" if plan.get("hook") else "no", lst, (research or "")[:4000]))
        j = extract_json(ai_chat(sysmsg, user, want_json=True, cfg=cfg)) or {}
        return _sp_clean(j.get("shots"), plan), "AI"
    except Exception as e:
        print("screenplay AI failed, using rules:", e)
        return rule_screenplay(plan), "rules"

def _script_md5():
    t = D.texts.get("SS_SCRIPT")
    return hashlib.md5((t.as_string() if t else "").encode("utf-8")).hexdigest()

def store_screenplay(sp, how):
    text_block("SS_SHOTLIST_DATA", json.dumps({"script_md5": _script_md5(), "how": how, "shots": sp}, indent=1))

def load_screenplay(plan):
    t = D.texts.get("SS_SHOTLIST_DATA")
    if t:
        try:
            j = json.loads(t.as_string())
            if j.get("script_md5") == _script_md5(): return _sp_clean(j.get("shots"), plan), j.get("how", "AI")
        except Exception as e: print("shot-list data:", e)
    return rule_screenplay(plan), "rules"

def write_shotlist_text(s, plan, sp, how, applied, motion=None):
    fps = s.render.fps or 30; shots = _ed_shots(s); lines = _ed_lines()
    out = ["SHOT-LIST (movie script) - %s" % (plan.get("titles", [""])[0]),
           "Har shot, har second: camera, kya ho raha hai, chehra, haath, roshni, awaaz. (%s se bana)" % ("AI director" if how == "AI" else "rules"),
           "* = ye cheez Blender scene pe khud lag gayi. Baaki likha hua guide hai.", ""]
    for k, (i, f0, f1, cam, nm) in enumerate(shots):
        d = sp[min(k, len(sp) - 1)] if sp else {}
        t0, t1 = (f0 - 1) / fps, f1 / fps
        a = applied.get(k, set())
        out += ["SHOT %02d   %.1fs - %.1fs   (%.1fs)   camera: %s" % (k + 1, t0, t1, t1 - t0, cam.name),
                "  VO      : %s" % (lines.get(k + 1) or (plan["shots"][k]["narration"] if k < len(plan["shots"]) else "")),
                "  CAMERA  : %s%s, %s angle%s, %s, %dmm, background blur %s%s" % (
                    d.get("framing", ""), "*" if "framing" in a else "", d.get("angle", ""), "*" if "angle" in a else "",
                    d.get("move", ""), d.get("lens_mm", 35), "on" if d.get("blur") else "off", "*" if "blur" in a else ""),
                "  FRAME   : %s" % d.get("subject", "")]
        for b in d.get("beats", []):
            out.append("  %5.1fs  : %s" % (t0 + float(b.get("t", 0)), b.get("what", "")))
        if motion and k in motion: out.append("  MOVEMENT: asli mocap* - %s" % motion[k])
        elif motion and -1 in motion: out.append("  MOVEMENT: %s (halki saans / khade rehna)" % motion[-1])
        out += ["  CHEHRA  : %s%s" % (d.get("face", "normal"), "*" if "face" in a else ""),
                "  HAATH   : %s" % d.get("hands", ""),
                "  ROSHNI  : %s" % (d.get("light") or "scene ki roshni"),
                "  AWAAZ   : %s" % ", ".join(d.get("sound", [])),
                "  FEEL    : %s" % (d.get("feel") or "-"), ""]
    text_block("SS_SHOTLIST", "\n".join(out))

def _shot_has_face_keys(f0, f1):
    names = {b + s_ for d_ in ED_FACES.values() for b in d_ for s_ in ("", "Left", "Right")}
    for arm, body, clothes in _actor_parts():
        for fc in fcurves(body.data.shape_keys):
            m_ = re.match(r'key_blocks\["(.+)"\]\.value', fc.data_path)
            if m_ and m_.group(1) in names and any(f0 <= kp.co.x <= f1 for kp in fc.keyframe_points): return True
    return False

def face_life(s):
    """Keep every face alive for the whole film, on top of whatever the kit / screenplay acted:
    blinks every 2-4.5 s (not while the eyes are already shut), saccade eye darts with holds,
    and small brow / cheek / mouth micro-motion. Never overwrites existing gaze or expression keys."""
    import random
    fps = s.render.fps; f_end = s.frame_end; n = 0
    for arm, body, clothes in _actor_parts():
        sk = body.data.shape_keys
        if not sk or "eyeBlinkLeft" not in sk.key_blocks: continue
        rnd = random.Random(len(body.name) * 31 + f_end)
        # 1) blinks
        f = int(rnd.uniform(0.6, 1.6) * fps)
        while f < f_end - 8:
            if max(_skey_val(body, k, f) for k in ("eyeBlinkLeft", "eyeBlinkRight")) < 0.45:
                for k in ("eyeBlinkLeft", "eyeBlinkRight"):
                    v0 = _skey_val(body, k, f - 1); v1 = _skey_val(body, k, f + 6)
                    _set_key(body, k, f - 1, v0); _set_key(body, k, f + 2, 1.0); _set_key(body, k, f + 6, v1)
                n += 1
            f += int(rnd.uniform(2.0, 4.5) * fps)
        # 2) eye darts (only where the kit did not animate the gaze)
        look = ["eyeLook%s%s" % (d, sd) for d in ("Out", "In", "Up", "Down") for sd in ("Left", "Right")]
        if all(k in sk.key_blocks for k in look) and not any(_skey_fc(body, k) for k in look):
            f = 1
            while f < f_end:
                h = rnd.uniform(-0.35, 0.35); v = rnd.uniform(-0.2, 0.25)
                vals = {"eyeLookOutLeft": max(0, h), "eyeLookInRight": max(0, h), "eyeLookInLeft": max(0, -h), "eyeLookOutRight": max(0, -h),
                        "eyeLookUpLeft": max(0, v), "eyeLookUpRight": max(0, v), "eyeLookDownLeft": max(0, -v), "eyeLookDownRight": max(0, -v)}
                for k, val in vals.items():
                    prev = _skey_val(body, k, f)
                    _set_key(body, k, f, prev); _set_key(body, k, f + 2, val)      # 2-frame saccade, then hold
                f += int(rnd.uniform(0.5, 1.4) * fps)
            n += 1
        # 3) micro-motion: brows, cheeks, mouth breathe a little all the time (added on top of acting keys)
        for k, st in (("browInnerUp", 0.10), ("browDownLeft", 0.06), ("browDownRight", 0.06), ("cheekSquintLeft", 0.05),
                      ("cheekSquintRight", 0.05), ("mouthPressLeft", 0.06), ("mouthPressRight", 0.06), ("jawOpen", 0.03)):
            if k not in sk.key_blocks: continue
            c = _skey_fc(body, k)
            if c is None: _set_key(body, k, 1, _skey_val(body, k, 1)); c = _skey_fc(body, k)
            if any(md.type == "NOISE" and md.name == "SS_life" for md in c.modifiers): continue
            md = c.modifiers.new("NOISE"); md.name = "SS_life"; md.strength = st; md.scale = rnd.uniform(14, 26); md.phase = rnd.uniform(0, 100)
            n += 1
    print("face life:", n)
    return n

def apply_screenplay(s, plan):
    """Put the director's choices on the built scene (before the final checks run): faces where the kit did not act,
    camera distance / height / blur on normal shots. Ready kits keep their hand-tuned cameras."""
    sp, how = load_screenplay(plan); applied = {}
    try: motion = apply_actor_motion(s, plan, sp)
    except Exception as e: print("actor motion failed", e); traceback.print_exc(); motion = {}
    for k_ in motion: applied.setdefault(k_, set()).add("motion")
    shots = _ed_shots(s); kit = bool(plan.get("hook")); actors = bool(_actor_parts())
    for k, f0, f1, cam, nm in shots:
        d = sp[min(k, len(sp) - 1)] if sp else {}; a = applied.setdefault(k, set())
        try:
            if actors and d.get("face", "normal") != "normal" and not _shot_has_face_keys(f0, f1):
                if _ed_face(s, f0, f1, d["face"]): a.add("face")
            if not kit and cam.animation_data and "ss_lt" not in cam:
                if d.get("framing") == "extreme_close": _scale_cam(cam, 0.85); a.add("framing")
                elif d.get("framing") == "wide": _scale_cam(cam, 1.2); a.add("framing")
                if d.get("angle") == "low": _raise_cam(cam, -0.25); a.add("angle")
                elif d.get("angle") == "high": _raise_cam(cam, 0.3); a.add("angle")
            if not kit and "blur" in d and cam.data.dof.use_dof != bool(d["blur"]):
                cam.data.dof.use_dof = bool(d["blur"]); a.add("blur")
        except Exception as e: print("screenplay shot %d:" % (k + 1), e)
    write_shotlist_text(s, plan, sp, how, applied, motion)
    return sum(len(v) for v in applied.values())

class SS_OT_screenplay(bpy.types.Operator):
    bl_idname = "ss.screenplay"; bl_label = "Shot-list banao (har second)"
    bl_description = "Script se movie jaisi shot-list: har shot ka camera, har second ka action, chehra, haath, roshni, awaaz (AI ho to AI director)"
    def execute(self, ctx):
        try: plan = read_script_to_plan()
        except Exception as e: self.report({"ERROR"}, str(e)); return {"CANCELLED"}
        cfg = ai_cfg(); research = (D.texts.get("SS_RESEARCH").as_string() if D.texts.get("SS_RESEARCH") else "")
        def work(): return make_screenplay(plan, research, cfg)
        def done(res):
            sp, how = res; store_screenplay(sp, how)
            s = _ed_main()
            if _ed_shots(s): write_shotlist_text(s, plan, sp, how, {})
            else:
                lines = ["SHOT-LIST (%s) - video banne ke baad asli time ke saath dobara likhi jayegi" % how, ""]
                for i, (sh, d) in enumerate(zip(plan["shots"], sp)):
                    lines += ["SHOT %02d  %.1fs-%.1fs  %s" % (i + 1, sh["start"], sh["end"], sh["narration"]),
                              "  CAMERA: %s, %s angle, %s | CHEHRA: %s" % (d["framing"], d["angle"], d["move"], d["face"])]
                    lines += ["  %5.1fs: %s" % (sh["start"] + b["t"], b["what"]) for b in d["beats"]]
                    lines.append("")
                text_block("SS_SHOTLIST", "\n".join(lines))
            set_status("Shot-list ready (%s). 'Shot-list' button se kholo." % how)
        run_async("Shot-list likh raha hai", work, done)
        return {"FINISHED"}

class SS_Props(bpy.types.PropertyGroup):
    ed_shot: EnumProperty(name="Shot", items=_ed_items, description="Kaunsa shot badalna hai")
    real_motion: BoolProperty(name="Asli movement (mocap)", default=True,
                              description="Character ke kaam (girna, koodna, mudna, darna...) asli motion capture se, code wale pose se nahi")
    ed_say: StringProperty(name="Kya badalna hai", description="Jaise: camera paas karo, thoda upar, chehra darr wala, shot 4")
    template: EnumProperty(name="Template", items=[(k, v["label"], "") for k, v in TEMPLATES.items()])
    topic: StringProperty(name="Topic", description="Jaise: How does a snake shed its skin?")
    hero_search: StringProperty(name="Hero", description="Script mein HERO line na ho toh ye use hoga. Jaise: realistic snake")
    hero_size: FloatProperty(name="Size m", default=1.0, min=0.005, max=100.0, description="Hero ki asli lambai (meter)")
    flip_heading: BoolProperty(name="Hero ulta chal raha hai? (flip)", default=False)
    auto_fix: BoolProperty(name="Auto fix", default=True)
    handheld: BoolProperty(name="Handheld camera feel", default=True)
    captions: BoolProperty(name="Captions (2-3 words, Zack style)", default=True)
    show_ai: BoolProperty(name="AI tools (optional)", default=False)
    duration: IntProperty(name="Seconds", default=30, min=10, max=60)
    language: EnumProperty(name="Voiceover", items=[("English", "English", ""), ("Hindi", "Hindi", ""), ("Hinglish", "Hinglish", "")])
    project_name: StringProperty(name="Project"); title: StringProperty(name="Title")
    hero_root: StringProperty(); cam_size: FloatProperty(default=1.0)
    status: StringProperty(default="Ready"); busy: BoolProperty(default=False)
    candidates: CollectionProperty(type=SS_Candidate)
    code_request: StringProperty(name="Animate", description="Jaise: make the snake slither forward along a gentle S curve for 3 seconds")
    auto_run: BoolProperty(name="Auto-run + auto-fix", default=True)
    mixamo_query: StringProperty(name="Mixamo", default="surprised")

class SS_PT_main(bpy.types.Panel):
    bl_label = "Shorts Studio"; bl_space_type = "VIEW_3D"; bl_region_type = "UI"; bl_category = "Shorts"; bl_order = 1
    def draw(self, ctx):
        p = S(); L = self.layout
        if bpy.data.scenes.get("SS_EDIT") and ctx.scene.name != "SS_EDIT":
            wb = L.box(); wb.alert = True
            wb.label(text="Render se pehle FINAL scene kholo!", icon="ERROR")
            wb.label(text="Is scene se render = bina awaaz, bina captions")
            wb.operator("ss.shot_edit", text="Final scene (SS_EDIT) + save", icon="RENDER_ANIMATION").action = "done"
        box = L.box(); box.label(text=p.status, icon="TIME" if p.busy else "INFO")
        # ---- AUTO (no AI)
        tb = L.box(); tb.label(text="1 CLICK: sirf topic do", icon="LIGHT")
        tb.prop(p, "topic", text="")
        r = tb.row(); r.scale_y = 1.8; r.enabled = not p.busy; r.operator("ss.topic_auto", icon="SHADERFX")
        r = tb.row(align=True)
        if bpy.data.texts.get("SS_RESEARCH"): r.operator("ss.open_text", text="Research", icon="WORLD").name = "SS_RESEARCH"
        if bpy.data.texts.get("SS_SHOTLIST"): r.operator("ss.open_text", text="Shot-list", icon="SEQUENCE").name = "SS_SHOTLIST"
        if bpy.data.texts.get("SS_VOICEOVER"): r.operator("ss.open_text", text="Voiceover", icon="SPEAKER").name = "SS_VOICEOVER"
        box = L.box(); box.label(text="Ya apni script se (bina AI)", icon="PLAY")
        col = box.column(align=True)
        col.prop(p, "template", text="")
        col.operator("ss.new_script", icon="TEXT")
        r = col.row(align=True); r.prop(p, "hero_search", text="Hero"); r.prop(p, "hero_size", text="m")
        col.prop(p, "flip_heading"); r = col.row(align=True); r.prop(p, "auto_fix"); r.prop(p, "handheld")
        r = col.row(align=True); r.prop(p, "captions"); r.prop(p, "real_motion")
        big = box.row(); big.scale_y = 1.8; big.enabled = not p.busy
        big.operator("ss.auto", icon="SHADERFX")
        # ---- manual steps
        col = L.column(align=True); col.label(text="Ya step-by-step:")
        col.operator("ss.read_script", icon="TEXT")
        if bpy.data.texts.get("SS_PACKAGE"):
            col.operator("ss.open_text", text="Titles / Description / Hashtags dekho", icon="FILE_TEXT").name = "SS_PACKAGE"
        col.operator("ss.find_assets", icon="VIEWZOOM")
        last = None
        for i, c in enumerate(p.candidates):
            if c.need != last:
                col.label(text="Need: %s (%s)" % (c.need, c.role), icon="OBJECT_DATA"); last = c.need
            row = col.row(align=True); row.prop(c, "use", text="")
            ic = thumb_icon(c)
            if ic: row.template_icon(icon_value=ic, scale=2.0)
            row.label(text="%s [%s] %s%s" % (c.title[:24], c.source[:2].upper(), ("%dk tris" % (c.faces // 1000)) if c.faces else "",
                                              " OK" if c.local else ""))
        if len(p.candidates): col.operator("ss.download_assets", icon="IMPORT")
        r = col.row(align=True); r.prop(p, "mixamo_query", text="")
        op = r.operator("ss.mixamo", text="", icon="URL"); op.query = p.mixamo_query
        col.operator("ss.mixamo_pack", text="Mixamo library check", icon="ARMATURE_DATA")
        col.operator("ss.addon_pack", text="Free add-ons install karo", icon="PLUGIN")
        r.operator("ss.import_latest_fbx", text="", icon="ARMATURE_DATA")
        col.operator("ss.build", icon="SCENE")
        r = col.row(align=True); r.operator("ss.check", icon="CHECKMARK")
        r.operator("ss.deep_check", text="Poora check", icon="RESTRICT_RENDER_OFF")
        if bpy.data.texts.get("SS_CHECK_ALL"): r.operator("ss.open_text", text="", icon="TEXT").name = "SS_CHECK_ALL"
        if bpy.data.texts.get("SS_CHECK"): r.operator("ss.open_text", text="Report").name = "SS_CHECK"
        col.operator("ss.voiceover_text", icon="SPEAKER")                       # timed voiceover text for your own recording
        col.operator("ss.screenplay", icon="SEQUENCE")
        if bpy.data.texts.get("SS_CREDITS"):
            L.operator("ss.open_text", text="Credits (description mein daalo)", icon="COPYRIGHT").name = "SS_CREDITS"
        # ---- optional AI
        L.prop(p, "show_ai", icon="TRIA_DOWN" if p.show_ai else "TRIA_RIGHT", emboss=False)
        if p.show_ai:
            col = L.box().column(align=True)
            r = col.row(align=True); r.prop(p, "duration"); r.prop(p, "language", text="")
            col.operator("ss.plan", text="AI se script + title", icon="TEXT")
            col.separator(); col.prop(p, "code_request", text=""); col.prop(p, "auto_run")
            col.operator("ss.ai_code", icon="SCRIPT")
            r = col.row(align=True); r.operator("ss.run_code", icon="PLAY")
            r.operator("ss.open_text", text="Code dekho").name = "SS_CODE"
        L.label(text="Render khud karo: Ctrl+F12", icon="RENDER_ANIMATION")

class SS_Prefs(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID
    ai_provider: EnumProperty(name="AI", items=[("OLLAMA", "Local (Ollama)", "Mac ya isi PC par Ollama"), ("GEMINI", "Gemini free API", "Google AI Studio key")])
    ollama_url: StringProperty(name="Ollama URL", default="http://localhost:11434", description="Mac par chal raha ho toh http://<mac-ip>:11434")
    ollama_model: StringProperty(name="Ollama model", default="qwen2.5-coder:14b")
    gemini_key: StringProperty(name="Gemini key", subtype="PASSWORD")
    gemini_model: StringProperty(name="Gemini model", default="gemini-flash-latest")
    sketchfab_token: StringProperty(name="Sketchfab token", subtype="PASSWORD")
    project_root: StringProperty(name="Projects folder", subtype="DIR_PATH", default="~/OneDrive/Documents/BlenderProjects")
    mixamo_dir: StringProperty(name="Mixamo folder", subtype="DIR_PATH", default="",
                               description="Isme characters/ (With Skin) aur moves/ (Without Skin) - khaali = Projects/_mixamo")
    tex_res: EnumProperty(name="Texture size", items=[("1k", "1K (fast)", ""), ("2k", "2K", ""), ("4k", "4K (heavy)", "")], default="2k")
    def draw(self, ctx):
        L = self.layout
        L.prop(self, "ai_provider")
        if self.ai_provider == "OLLAMA": L.prop(self, "ollama_url"); L.prop(self, "ollama_model")
        else: L.prop(self, "gemini_key"); L.prop(self, "gemini_model")
        L.operator("ss.test_ai")
        L.prop(self, "sketchfab_token"); L.prop(self, "project_root"); L.prop(self, "mixamo_dir"); L.prop(self, "tex_res")

CLASSES = (SS_Candidate, SS_Props, SS_Prefs, SS_OT_plan, SS_OT_new_script, SS_OT_read_script, SS_OT_find_assets,
           SS_OT_download_assets, SS_OT_mixamo, SS_OT_mixamo_pack, SS_OT_addon_pack, SS_OT_import_latest_fbx, SS_OT_build, SS_OT_check, SS_OT_deep_check, SS_OT_auto, SS_OT_topic_auto,
           SS_OT_ai_code, SS_OT_run_code, SS_OT_voiceover_text, SS_OT_shot_edit, SS_OT_shot_say, SS_OT_screenplay, SS_OT_motion_shot, SS_OT_mixamo_apply, SS_OT_open_text, SS_OT_test_ai, SS_PT_edit, SS_PT_main)

@bpy.app.handlers.persistent
def _ss_lock_output(only_if_ss=True):
    """Final-video settings on every Shorts Studio scene: 1080x1920 @100%, 30 fps, H.264 MP4 high quality + AAC sound."""
    if only_if_ss and not bpy.data.scenes.get("SS_EDIT"): return
    for sc in bpy.data.scenes:
        r = sc.render
        try:
            r.fps, r.fps_base = 30, 1.0
            r.resolution_x, r.resolution_y, r.resolution_percentage = 1080, 1920, 100
            try: r.image_settings.media_type = "VIDEO"
            except Exception: pass
            r.image_settings.file_format = "FFMPEG"
            r.ffmpeg.format = "MPEG4"; r.ffmpeg.codec = "H264"
            r.ffmpeg.constant_rate_factor = "HIGH"; r.ffmpeg.ffmpeg_preset = "GOOD"
            r.ffmpeg.audio_codec = "AAC"; r.ffmpeg.audio_bitrate = 192; r.ffmpeg.audio_channels = "STEREO"
            r.use_sequencer = True
        except Exception as e: print("Shorts Studio lock output:", e)

@bpy.app.handlers.persistent
def _ss_render_guard(scene, *a):
    if not bpy.data.scenes.get("SS_EDIT") or _SS_CHECKING[0]: return
    _ss_lock_output()
    try:                                     # free the GPU: a Material/Rendered viewport during the render drops black frames
        for scr in bpy.data.screens:
            for ar in scr.areas:
                if ar.type == "VIEW_3D":
                    for sp in ar.spaces:
                        if sp.type == "VIEW_3D" and sp.shading.type in ("MATERIAL", "RENDERED"): sp.shading.type = "SOLID"
    except Exception as e: print("Shorts Studio viewport:", e)
    if scene.name != "SS_EDIT":
        print("Shorts Studio: WARNING - rendering '%s'. Captions only come from the SS_EDIT scene." % scene.name)

@bpy.app.handlers.persistent
def _ss_on_load(*a):
    if not bpy.data.scenes.get("SS_EDIT"): return
    _ss_lock_output()
    for w in bpy.context.window_manager.windows:   # open straight on the captioned + sound edit
        try: w.scene = bpy.data.scenes["SS_EDIT"]
        except Exception: pass

@bpy.app.handlers.persistent
def _ss_on_save(*a):
    _ss_lock_output()

def register():
    global _PREVIEWS
    import bpy.utils.previews
    _PREVIEWS = bpy.utils.previews.new()
    for h, lst in ((_ss_render_guard, bpy.app.handlers.render_init), (_ss_render_guard, bpy.app.handlers.render_pre),
                   (_ss_on_load, bpy.app.handlers.load_post), (_ss_on_save, bpy.app.handlers.save_pre)):
        for old in [f for f in lst if getattr(f, "__name__", "") == h.__name__]: lst.remove(old)
        lst.append(h)
    for c in CLASSES: bpy.utils.register_class(c)
    bpy.types.Scene.ss = PointerProperty(type=SS_Props)

def unregister():
    global _PREVIEWS
    for lst in (bpy.app.handlers.render_init, bpy.app.handlers.render_pre, bpy.app.handlers.load_post, bpy.app.handlers.save_pre):
        for old in [f for f in lst if getattr(f, "__name__", "") in ("_ss_on_load", "_ss_on_save", "_ss_render_guard")]: lst.remove(old)
    del bpy.types.Scene.ss
    for c in reversed(CLASSES): bpy.utils.unregister_class(c)
    if _PREVIEWS is not None:
        bpy.utils.previews.remove(_PREVIEWS); _PREVIEWS = None
