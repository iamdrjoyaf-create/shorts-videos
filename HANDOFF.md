# Shorts Studio – handoff (naye account / nayi chat ke liye)

Is file ko nayi Claude chat me do aur bolo: **"Ye padh ke Shorts Studio pe kaam aage badhao."**
Isme poori kahani hai: app kya hai, kahan rakha hai, kaise install/test hota hai, abhi kya bacha hai.

---

## 1. Project kya hai
- **Shorts Studio**: free Blender add-on (Blender 5.3, Windows, Acer laptop).
- Kaam: title/topic do → research → script → har second ki shot-list → Blender me 3D animation (Zack D Films jaisa vertical YouTube Short, 1080x1920, 30 fps) → voiceover ka text.
- Code: is repo me `shorts_studio/__init__.py` (ek hi badi file) + `blender_manifest.toml`.
- Ready zip: `release/shorts_studio-<version>.zip` (Blender > Preferences > Get Extensions > ⌄ > Install from Disk).
- Abhi ka version: **2.23.0**.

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

## 6. Abhi ki haalat
- 2.21 editor: Blender me test ho gaya, theek chala.
- 2.22 title→research→shot-list: test ho gaya. Research chalta hai. **Laptop pe koi AI set nahi hai** (Ollama install nahi, Gemini key nahi). Isliye script/shot-list AI se nahi bante. User ko free Gemini key (aistudio.google.com/apikey) khud Preferences > Shorts Studio me daalni hai.
- 2.23 asli movement (mocap): **code GitHub pe hai, Blender me abhi TEST NAHI hua** (laptop offline tha). Sabse pehle isko test karo.
- User ka render (3c48f710-0001-0944.mkv) galat scene "Scene.001" se hua: 720p, 24 fps, na awaaz na captions. Render lock ne us scene pe kaam nahi kiya. Isko theek karna hai (har scene / render ke waqt lock pakka lage).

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
1. Blender khulwa ke 2.23 install + test. Mocap sher video pe dekho (mudna, dive, uthna, saans).
2. Render lock theek karo (koi bhi scene render ho to settings sahi hon, ya SS_EDIT pe hi render ho).
3. Zack style app me daalo:
   - science topics: studio blue background, sirf body part, lambi camera + cross-section, glow particles + arrows.
   - kahani topics: 1–1.5 s shots, tez angles, color grade + dhund, bade expressions, simple mocap actions.
   - script AI ko niyam: characters ladte/takraate nahi.
4. Ek science topic banao (splinter jaisa) aur Zack ki video ke saath side-by-side dikhao.
5. Har badlav ke baad version badhao, `release/` zip banao, GitHub pe push karo.

## 10. GitHub
- Repo: `iamdrjoyaf-create/shorts-videos`
- Naye account ko access: repo **Settings > Collaborators > Add people** me naye GitHub account ka naam daalo (ya repo public karo). Naye Claude account me GitHub connect karke ye repo jodo.
