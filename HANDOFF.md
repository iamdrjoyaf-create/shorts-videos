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
- Abhi ka version: **2.26.0** (laptop ke Blender me install ho chuka hai).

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
- **2.25.0 Blender me installed hai** (neeche section 12 me poora haal).
- 2.24.0 tak ki baatein:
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

## 9. Agla kaam (2.24 ke waqt ki list - 2.25 me kya hua wo section 12 me)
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

## 12. 2.25.0 me kya hua (7 Dec 2026) - sab Blender me test kiya
- **Long take** (`STYLE: long_take`, skin_section / blood_vessel / inside_body me apne-aap): har shot ka camera alag object rehta
  hai (editor/check chalte hain) par sab ek smooth path pe; joint pe dono camera same jagah (<1 mm). Splinter test: 20 shots, 2 cut.
  Auto-fix poore take pe ek saath lagte hain; editor ke manual edit shot ke beech me (`_lt_w`, `_lt_group`).
- **Glow FX**: `glowdots`, `arrows`. **Mood**: `MOOD:` line ya env/shot-list se; compositor grade + vignette + fog box + moon/lamp.
- **Sher kit**: asli bug - glTF stash tracks ki wajah se clips lagte hi nahi the + Blender 5.3 me `extend_mode` -> `extrapolation`.
  Ab: forward Walk clip se, base pose track, stride-matched gait (`gait_speed`), `keep_apart` (sher-aadmi >= 0.8 m), lmiss/lstand/lback camera.
- **Bheed** `CROWD:` (3 MakeHuman base + sasti copies, alag kapde rang, har ek pe alag CMU clip), **haath** (`hand_*` fx, finger curl
  axis rig se khud nikalta hai), **do log** (`shake_hands` 18/19, `pull_up` 22/23, `pass_object`, `pull_arm`).
- **Sets** `SET:` (Poly Haven models), **Space** `SPACE:` (reentry: capsule sthir, Earth neeche ghoomti; UV bug fix), **VFX** fire/pour/
  debris/confetti (fluid domain + flow khud banta hai, quick_* operator override me kaam nahi karte), FX set ki cheez pe lagta hai (`_fx_anchor`).
- MakeHuman logon ko default joote; insaan hero pe "relaxed" idle mocap (A-pose nahi).
- Naya kit **`roof_jump`** + `scripts/umbrella_jump_script.txt`. Video bani: `BlenderProjects\WhatIfYouJumpOffARoofWithAnUmbrella\` (SS_EDIT pe save,
  deep check 10/10, character check sab OK, render nahi kiya).
- AI prompt me `APP_CAN` list: AI ko pata hai app kya bana sakta hai.

### Sach (Zack level tak kya nahi)
- Chehre/acting MakeHuman jitne hi - Zack se kam. Aag (Mantaflow res 64, EEVEE) chamakti dhundh jaisi, asli lapat nahi.
- Paani (`pour`) abhi dabbe jaisa dikhta hai - theek karna baaki. Malba ke tukde bade/kam hain (5 cut chahiye + dhool).
- Bheed 6-10 log tak. Hug/ladai ke CMU clips nahi. Handshake camera ka last fix dobara test nahi hua.
- Gemini key abhi bhi nahi daali -> topic se auto script/shot-list test nahi hua.

### Test ka tareeka (Claude ke liye)
- Code `dev` branch pe push karke Blender seedha GitHub raw (commit SHA) se uthata hai: `_ss_sync\ss_helpers.py` me
  `ss_install(sha)`, `ss_build(script)`, `snapfile(...)` (viewport offscreen draw, render nahi). `world=True` bhaari scene pe crash kar sakta hai.
- MCP 140 s pe timeout: lambe kaam `bpy.app.timers` se chalao aur baad me result padho.

## 13. 2.26.0 (7 Dec 2026) - Zack pass, user ne 2.25 umbrella video ko 0/10 diya
- User ne 12 min ki Zack compilation di. Har second dekha (25 contact sheets) + 10 fps pe naapa:
  Zack: brightness 0.39, p5 kaala 0.024, saturation 0.45, motion 14.5, median shot 3.5 s.
  Hamari 2.25 render: 0.58 / 0.075 / 0.19 / 5.1 -> fiki, haze, static. Cut speed lagbhag barabar thi (3.1 s).
- Zack grammar jo dikha: wide-angle (16-20mm) close-ups, low angle hero, POV (haath/joote), top-down, macro, whip pan + motion blur,
  gehra neela aasmaan, white measure lines + bold label, dial/gauge, red circle, x-ray cutaway, chehre "real se zyada" (eyes/jaw).
- Code: `ZACK` dict, `zack_pass` (block_mood ke baad), `zack_look`, `zack_camera_energy` (shift_x/y noise, lens push, whip),
  `_active_cam_proxy` (SS_ACTIVE_CAM markers follow karta hai), `zack_label`, `zack_measure`, `fx_speedlines`, `fx_gauge`, `ZACK_POST` list.
- auto_check `ss_pov` cameras ko skip karta hai (pehle POV camera ko 33 m door phenk deta tha).
- Roof kit: naya camera table, fill light, matte facade, onlookers (`CROWD: 6 | watch`), face shape keys slider_max 1.6.
- Umbrella video dobara bani, 10/10 shot viewport (world on) me dekhe, SS_EDIT pe save. Render nahi kiya.
- Abhi bhi Zack tak nahi: MakeHuman chehre (Zack ke custom sculpt nahi), buildings procedural boxes (Zack ke detailed sets nahi),
  bheed ke log ek jaise, x-ray/cutaway aur red-circle callout is video me nahi lage.

## 14. 2.27.0 (7 Dec 2026) - Mixamo library (install + folder logic Blender me chala; asli Mixamo FBX abhi folder me nahi)
- User: "Mixamo me sab hai, Sketchfab use kar, baaki movement normal control". Mixamo ka koi public download API nahi (Adobe login),
  isliye library folder: `<Projects>/_mixamo/characters` (With Skin) + `moves` (Without Skin, 30 fps). Preferences me `Mixamo folder`.
- `ACTOR: mixamo remy | 1.78` -> `mixamo_actor` (nahi mila to MakeHuman). `pick_mocap` pehle library ke moves deta hai (+40 score,
  trial "mx:<path>"), `bvh_source` "mx:" ko `fbx_source` se padhta hai (cache) -> har kit me apne-aap. Path/fall/jump keyframes waise hi.
- Button "Mixamo library check" (`ss.mixamo_pack`): folder banata hai, `SS_MIXAMO` text me missing list (`MIXAMO_PACK`).
- Pending test: Mixamo character pe roof kit (IK grip, _bone_map), FBX moves ka retarget, Mixamo chehre pe shape keys nahi (expression nahi).

## 15. 2.28.0 (8 Dec 2026) - car_skate kit: "What if you jump out of a moving car onto a skateboard?"
- `HOOK: car_skate`, fx: cride cspeed cjump cair cland cwobble cpebble cthrow cfreeze cbuild. Script: scripts/car_skate_script.txt.
- Truck: Sketchfab "Carry Pickup | Suzuki" (CC BY, token se, cache `_assets/sketchfab_carry`), tyre 0.6 m pe scale, pahiye pivots pe ghoomte hain.
  Skateboard (`_skateboard`), pebble, asphalt (Geometry Position noise) procedural.
- BULLET TIME: `tau(f)` - hawa me aur udte waqt poori duniya slow, freeze pe time ruk jaata hai (truck bhi). Travel (x) keys hamesha LINEAR.
- IK mocap ke BAAD lagao (mocap action badal deta hai, constraint influence keys mit jaati hain): board grip, haath faile, hawa me ghutne,
  deck pe pair. Labels: `zack_label(plate=True)`, `zack_measure(col=, plate=)`.
- Facts: inertia; wobble ~30-40 km/h (street boards); 60 km/h -> v^2/2g = 14.2 m (~5 manzil); record 151.83 km/h (Poncelet, 22 Sep 2026).
- Video bani, 10/10 shot viewport (world on) me dekhe, SS_EDIT pe save, render nahi.

## 16. 2.29.0 (14 Dec 2026) - free add-ons + real assets
- Camera Shakify (extensions.blender.org, GPL-3, Ian Hubert/Nathan Vegdahl): `ADDON_PACK`, `ensure_addon_pack()` (enable from disk or
  install, then SAVE prefs - read_homefile reloads prefs and turned it off), `shakify_camera(cam, fx)`; `SHAKE_FOR_FX` picks
  THE_CLOSEUP / HANDYCAM_RUN / OUT_CAR_WINDOW / INVESTIGATION. Our lens-shift noise drops to 25% where Shakify is on. POV skipped.
  Render needs the add-on ON (drivers read camera_shakes).
- BlenderKit free models without login: `search_blenderkit` (realistic first, plants/low-poly pushed down), `fetch_blenderkit`
  (.blend via downloads API + scene_uuid) -> same import_model path as Poly Haven. start_find order: props PH > BK > SF;
  hero/inside BK first when there is no Sketchfab token.
- Camera ground guard in zack_camera_energy: Limit Location min z if a camera dips under the ground in its shot.
- Button: "Free add-ons install karo" (ss.addon_pack).

## 17. 2.30.0 (14 Dec 2026) - camera move library
- `CAM_MOVES` (31): static, dolly_in, dolly_out, zoom_in, zoom_out, crash_zoom, dolly_zoom, crane_up, crane_down, truck_left, truck_right, pan_left, pan_right, tilt_up, tilt_down, arc_left, arc_right, orbit, spiral, drone_reveal, drone_flyover, drone_orbit, drone_descend, top_down_spin, fpv_dive, dutch_tilt, whip_pan, rack_focus, handheld, follow, lead.
- Script: `{cam:drone_reveal}` on any line (kit shots too). No tag + not a hook shot -> `auto_move` (first = crash_zoom, last =
  dolly_out, words -> MOVE_AUTO, else MOVE_CYCLE). `apply_moves` runs in zack_pass before zack_camera_energy.
- `cam_move(cam, move, f0, f1)`: keeps the camera's subject + distance, starts from eye-line (elev clamp -8..30, never > 80),
  re-keys location/lens; roll/pan/tilt via `_view_rig` (COPY_ROTATION after Track-To, local); zoom moves aim at the head bone
  (`_face_aim`). Whip-in frames at a cut start look empty in stills - that is the whip.
- Test project: SsTestCameraMoves (every move once, 32 shots, measured + looked at).

## 18. 2.31.0 (14 Dec 2026) - real scanned materials
- `real_materials(s)` runs after `zack_pass` in every build. Flat SS_* kit materials (asphalt, sidewalk/path, concrete/roof,
  grass, dirt/mud, rock, planks, floor, wood, brick, wall/plaster/facade, cloth) get real CC0 photo-scanned PBR maps
  (colour, roughness, normal GL, AO) from ambientCG (no key, `acg_pick` = most popular of the category), Poly Haven texture as fallback.
- Maps are box-projected in world metres (`REAL_MATS` tile size), and tinted so the average colour stays the kit's designed colour.
- Brick/window pattern materials (roof facade) keep the pattern; the real surface goes into the Mortar (wall) part only.
- Skipped: materials that already have image textures, skin/glow/fx/glass/line etc., unknown node recipes. Cache: ~/ShortsStudio/library/acg_<id>.
- Tested: roof-umbrella rebuilt by the app, 5 surfaces upgraded (Asphalt033, Concrete049, Ground111, Plaster001, PH hexagonal paving), viewport QC ok.

## 19. 2.32.0 (14 Dec 2026) - real building facades
- Window-pattern facade materials (TEX_BRICK in a material named *facade*) are replaced whole by real photographed facades from
  ambientCG: day = Facade018A / 020A / 019A (brick + concrete with real windows), 12 m world tile, box projection,
  a different facade per building via Object Info > Random.
- Night (city_night SS_Facade -> Facade013/017/012 with Emission) is coded but OFF (`REAL_NIGHT_FACADES = False`) until QC'd.
- Laptop iGPU (AMD Radeon): first draw after opening a file compiles many texture shaders and can take >2 min;
  switch the viewport to Material Preview first, wait, then take offscreen snapshots.
- Tested: roof-umbrella built by the app, 10 shots viewed - brick buildings, window size right against the man.

## 20. 2.33.0 (23 Dec 2026) - mud_escape kit
- HOOK: mud_escape, fx mstep mpull msink mgrip mpullfoot mface mlean mfloat mwiggle mwater mleg mslide mfree (repeat an fx on the next line = second angle).
- Pool + scanned leaf floor (PH forest_leaves_03), ferns/nettles/fallen trunk (PH, `ph_plants`), use ENV: forest_floor. Man rides an empty at his hips
  (SS_M_Man), feet/hands are world-space IK. Cut-away: clay wall behind his real legs under the surface; cams carry `ss_under` so the ground guard and auto_check leave them alone.
- `_mud_zack_post`: exposure 1.15, muddy trousers (must run after all material passes). `face_life` and quake `qcover` ship in this release too.
- Microsoft Store Blender: its AppData is virtual - outside programs (curl) cannot write there; download to a normal folder, then unzip from inside Blender.
