# Shorts Studio – handoff (naye account / nayi chat ke liye)

## User ko kya karna hai (sirf ye)
1. Naye account me nayi chat kholo, ye file attach karo, aur likho: **"Ye padh ke Shorts Studio pe kaam aage badhao. Section 9 se shuru karo."**
2. Laptop pe Blender khula rakho (Blender MCP add-on chalu). Claude desktop app me naye account se login ho, aur BlenderProjects folder connected ho.
3. AI se script chahiye to free Gemini key (aistudio.google.com/apikey) **khud** Blender > Edit > Preferences > Add-ons > Shorts Studio me daalo, AI = Gemini.
4. Key/token kabhi chat me paste mat karna. Dono accounts se ek saath app pe kaam mat karwana. Render sirf **SS_EDIT** scene se.


Is file ko nayi Claude chat me do aur bolo: **"Ye padh ke Shorts Studio pe kaam aage badhao."**
Isme poori kahani hai: app kya hai, kahan rakha hai, kaise install/test hota hai, abhi kya bacha hai.

---

## 1. Project kya hai
- **Shorts Studio**: free Blender add-on (Blender 5.3, Windows, Acer laptop).
- Kaam: title/topic do → research → script → har second ki shot-list → Blender me 3D animation (Zack D Films jaisa vertical YouTube Short, 1080x1920, 30 fps) → voiceover ka text.
- Code: is repo me `shorts_studio/__init__.py` (ek hi badi file) + `blender_manifest.toml`.
- Ready zip: `release/shorts_studio-<version>.zip` (Blender > Preferences > Get Extensions > ⌄ > Install from Disk).
- Abhi ka version: **2.24.0** (laptop ke Blender me install ho chuka hai).

## 2. User ke niyam (zaroor maano)
- Jawab **Hinglish** me.
- **Video kabhi render mat karo.** Bas banao, viewport me dekho, aur `SS_EDIT` scene active rakh ke save karo.
- Kaam beech me chhod ke report mat karo, poora khatam karo.
- Sirf **free tools**.
- **API key / token / password user ke liye kabhi type mat karo.** User khud daalega (Sketchfab token, Gemini key).
- Scripts original likho, Zack ki copy nahi.
- Voiceover user khud record karta hai. App sirf timing ke saath text deta hai (`SS_VOICEOVER`).
- Galti ho to seedha maano aur theek karo. Options gina ke ruko mat.

## 3. Laptop pe kahan kya hai
- Blender add-on install path: `C:\Users\joyaf\AppData\Roaming\Blender Foundation\Blender\5.3\extensions\user_default\shorts_studio\`
- Sync folder (yahan nayi file daal ke Blender me copy karte hain): `C:\Users\joyaf\BlenderProjects\_ss_sync\`
- Projects: `C:\Users\joyaf\OneDrive\Documents\BlenderProjects\<ProjectName>\<ProjectName>_WIP.blend`
- Mocap cache: Blender user DATAFILES `shorts_studio_mocap\` (CMU BVH + `cmu_index.csv`)
- Piper TTS (optional): `~/ShortsStudio/tts/`. Sher model cache: `~/ShortsStudio/library/lion_e5adb626/`.
- Blender me **Blender MCP** add-on chalta hai (port 9876). Claude usi se Blender me code chalata hai.

## 4. Naya code Blender me kaise daalein (Claude ke liye)
1. `__init__.py` ko laptop ke `_ss_sync` folder me likho.
2. Blender MCP se chalao:
```python
import addon_utils, sys, bpy, shutil
SYNC = r"C:\Users\joyaf\BlenderProjects\_ss_sync"
P = r"C:\Users\joyaf\AppData\Roaming\Blender Foundation\Blender\5.3\extensions\user_default\shorts_studio\__init__.py"
shutil.copyfile(SYNC + r"\__init__.py", P)
mod = "bl_ext.user_default.shorts_studio"
addon_utils.disable(mod)
for k in [k for k in sys.modules if k.startswith(mod)]: del sys.modules[k]
addon_utils.enable(mod, default_set=True); bpy.ops.wm.save_userpref()
```
3. Video banana (script se):
```python
m = sys.modules[mod]
bpy.ops.wm.read_homefile(use_empty=True)
m.text_block("SS_SCRIPT", open(SYNC + r"\script.txt").read())
plan = m.read_script_to_plan()
m.start_find(plan, lambda ok=True, *a: m.start_download(lambda ok=True, *a: m.set_status(m.run_ui(m.build_scene, plan))))
```
Build ~5 min + full check ~5 min. MCP call 140 s pe timeout ho jaata hai jab Blender busy ho, isliye beech me wait karo.
4. Shots dekhna: camera view me `get_screenshot_of_area_as_image("VIEW_3D")`.

## 5. App ke hisse (sab `__init__.py` me)
- **Topic → video** (`SS_OT_topic_auto`): `classify_topic` (asli topic ya kahani) → `research_deep` (Wikipedia + Gemini Google Search agar key ho) → `script_prompt` / `story_prompt` → `validate_script` → `make_screenplay` (AI director) → build.
- **Script format** (`SS_SCRIPT`): `TOPIC:`, `TEMPLATE:`, `ENV:`, `HOOK:` (ready kit), `ACTOR:`, `HERO:`, `PROP:` + har line ek sentence, tags `{fx:..}` `{cam:..}`.
- **Ready kits (HOOK)**: sleep_pain, touch_pain, transfusion, wheelie, hair_lift, quake, lion_attack.
- **Shot-list** (`SS_SHOTLIST`, data `SS_SHOTLIST_DATA`): har shot ka camera, har second ka action, chehra, haath, roshni, awaaz. `apply_screenplay` build ke end me chehre/camera lagata hai.
- **Asli movement** (`apply_actor_motion`, v2.23): line me insaan ka kaam dhoondta hai (`find_action`), CMU 2500+ mocap index me clip dhoondta hai (`pick_mocap`), character pe lagata hai (`mocap_apply_src`). Mixamo FBX bhi (`SS_OT_mixamo_apply`).
- **Editor** ("Kuch pasand nahi? Badlo" panel): shot chuno → camera paas/door/upar/neeche/left/right/zoom/blur, roshni ±, chehra (dard, darr, khushi, gussa, hairani, rahat), cheez chhupao/bada/chhota, Hinglish command box, "Ho gaya: save karo".
- **Checks**: `auto_check`, `deep_check`, `character_check`, `full_check` → `SS_CHECK_ALL`.
- **Render lock**: `_ss_lock_output` (1080x1920, 30 fps, H.264 MP4, AAC). Render hamesha `SS_EDIT` scene se (captions + sound wahi hain).

## 6. Abhi ki haalat (7 Dec 2026)
- **2.24.0 Blender me installed hai**, sab panels/buttons load hote hain.
- Editor (2.21): test ho gaya, theek.
- Title → research → shot-list (2.22): test ho gaya. Research chalta hai.
  **Laptop pe koi AI set nahi** (Ollama nahi, Gemini key nahi) → script/shot-list AI se nahi bante. User free Gemini key khud Preferences > Shorts Studio me daalega.
- Asli movement / mocap (2.23): **test ho gaya** sher wali file pe. CMU index (2548 clips) download hota hai, sahi clip chunta hai:
  mudna → `105_32 scaredwalk` (sirf upar ka body), dive → `127_23 run dive over roll run`, saans → `142_13 relaxed`. Dive me ab body roll karti dikhti hai.
  Kamzori: "stands up tall" wale shot me get-up clip ne haath-upar wala pose bigaad diya tha → ab "stands up tall" pe mocap nahi lagta. Clip ke shabd CMU ki vocabulary se milane padte hain (`ACTIONS` list).
- Render lock (2.24): **theek ho gaya.** Pehle render handler file kholte hi hat jaata tha (persistent nahi tha), isliye user ka render 720p/24fps aaya. Ab har file load ke baad bhi lagta hai, render_init + render_pre dono pe. Test: default 24fps/1920x1080 PNG scene → 30fps 1080x1920 MP4 AAC ban gaya.
  Panel me laal warning aati hai jab active scene SS_EDIT nahi hai, saath me "Final scene (SS_EDIT) + save" button.
- Zack rules (2.24): story script prompt me 3–7 shabd wali lines (1–1.5 s shots), characters kabhi ladte/chhoote nahi, simple mocap-wale kaam, bade expressions. Science prompt me body topics ke liye `ENV skin_section` (Zack-blue studio) + sirf body part. Shot-list prompt me low/high angles, bade expressions, night teal + fog / warm indoor light.
  **Ye AI prompts hain, AI key ke bina test nahi hue.**

## 7. Sher wali video ki galtiyan (theek karni hain)
- Sher aadmi ke andar se guzarta hai (attack/stand shots) → takraav rokna.
- Zameen ka kinara (bhoora khaali hissa) frame me dikhta hai.
- Kai shots me sirf sher ka peechha dikhta hai, aur sher chalne ki jagah slide karta hai.
- Aadmi ka dive bas let jaana tha. Ab mocap se theek karna hai.
- Chehra almost blank, aakhri shot me haath chhati pe ajeeb.

## 8. Zack D Films se seekh (reference videos user ne di thi)
**Science (How Splinters Get Unstuck):**
- Saaf neela gradient background. Sirf zaroori body part (ungli + chimta), poora insaan nahi.
- 30 s me sirf 2 hard cut. Baaki ek lambi chalti camera, jo skin ke andar cross-section me jaati hai.
- Glowing peele particles (pus), safed-neele glowing arrows (pressure), sujan ka phoolna.
**Kahani (Creepiest Fiction Stories):**
- 1–1.5 s ke shots, camera hamesha chalta, tez angles (low/high/tircha), hath/cheezon ke close-up.
- Chehre pe bahut bade expressions. Characters simple kaam karte hain (khade, chalna, phone uthana, mudna). Ladai/takraav nahi.
- Raat me neela-teal color grade + dhund, andar garam roshni, kahin-kahin dissolve.
- Captions: 2–3 shabd, safed bold, kaali shadow, neeche (app me ye pehle se same hai).

## 9. Agla kaam (is order me)
1. User se Gemini key Preferences me daalwao (khud mat daalo). Phir ek science topic chalao (jaise "How splinters come out by themselves") aur Zack ki splinter video ke saath side-by-side screenshots dikhao.
2. Science videos me **lambi chalti camera** (Zack: 30 s me sirf 2 cut): abhi app har sentence pe naya shot banata hai. `plan_from_script` / camera code me "long take" mode chahiye jahan camera surface se andar cross-section me jaaye.
3. Glowing particles + glowing arrows wale effects (pus / pressure jaisa) FX list me.
4. Mood color grade + dhund asli scene pe lagana (compositor / world): night teal, warm indoor, science bright blue. Abhi sirf shot-list me likha jaata hai.
5. Sher wali video: sher-aadmi overlap (stand/back shots), zameen ka kinara, sher ka peechha. Ya topic hi chhod do (Zack aise takraav nahi dikhata).
6. Har badlav ke baad version badhao, `release/` zip banao, GitHub pe push karo.

## 10. GitHub
- Repo: `iamdrjoyaf-create/shorts-videos`
- Naye account ko access: repo **Settings > Collaborators > Add people** me naye GitHub account ka naam daalo (ya repo public karo). Naye Claude account me GitHub connect karke ye repo jodo.

## 11. User ki maang: "jo bhi banvana chahun wo ban jaye" (13 Videos compilation dekh ke)
Zack ki compilation me jo cheezein hain aur app me abhi nahi hain, unka free tareeka (is order me banao, har ek Blender me test karke):
1. **Bheed / kai characters:** MPFB se 5-10 alag characters (kapde, baal, skin, height alag), har ek pe alag CMU mocap clip (cheer, clap, walk, look). Ek `CROWD:` script line.
2. **Haath ke close-up kaam** (likhna, pakadna, stuffing, lighter): haath ke pose library (open, grab, pinch, point, hold pen) + IK se cheez tak le jaana; ungliyon ke pose `_bone_map` se. Camera sirf haath pe.
3. **Characters ka aapas me milna** (handshake, hug, tackle): CMU me do-insaan clips hain (subject 18-23, 141 "shake hands", "hug"); dono characters pe ek hi clip ke do subjects lagao.
4. **Bade sets** (stadium, kitchen, trench, hospital, living room): Poly Haven + Sketchfab (user ka token) + BlenderKit free assets; script me `SET:` line, set kit me layout + roshni.
5. **VFX:** aag/dhuan/dhamaka (Mantaflow chhota domain, low res), paani daalna (fluid), malba (cell fracture + rigid body), confetti/particles. Laptop slow hai: chhote domain, bake cache.
6. **Space shots:** suraj (emission + noise), dharti (free NASA textures), atmosphere glow, re-entry aag.
7. Har nayi cheez ke liye script AI ko list do ki kya bana sakta hai, taaki wo wahi likhe jo app bana sake.
Sach: haath ka bahut detailed kaam aur bheed ki acting Zack jitni achhi nahi banegi, par ye sab "theek-thaak se achha" tak jaa sakta hai.
