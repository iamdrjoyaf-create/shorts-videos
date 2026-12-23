# Shorts Studio (Blender add-on)

Script ya topic se Zack D Films style 3D YouTube Short banata hai: scene, character, camera, animation, captions, sound aur voiceover text. Video render nahi karta, sirf banake save karta hai.

## Install (kisi bhi laptop pe)

1. **Blender 5.3** install karo (kam se kam 4.2).
2. Is repo se `release/shorts_studio-2.25.0.zip` download karo. Zip ko unzip **mat** karna.
3. Blender me **Edit > Preferences > Get Extensions** kholo. Upar right ke chhote arrow (⌄) pe click karke **Install from Disk** chuno, phir zip select karo.
4. Insaan wale characters ke liye **Get Extensions** me "MPFB" search karke **Install** karo (free hai).
5. **Edit > Preferences > Add-ons > Shorts Studio** kholo:
   - **AI:** "Gemini free API" chuno, aistudio.google.com se free key banao aur paste karo. "Test AI" dabao.
   - **Projects folder:** jahan videos save honi chahiye.
   - **Sketchfab token** (optional): zyada free 3D models ke liye.

## Video kaise banaye

1. 3D view me **N** dabao, phir right panel me **Shorts** tab kholo.
2. Do tareeke hain:
   - **Sirf topic se:** sabse upar ke box me topic likho, phir **TOPIC SE POORI VIDEO** dabao.
   - **Apni script se:** **Script likho / kholo** dabao, script paste karo (examples `scripts/` folder me hain), phir **SAB KHUD BANAO** dabao.
3. Build ke end me app khud **poora check** karta hai: har frame (chehra, haath, kapde) aur har shot (light, focus, framing). Status me **CHECK OK** ya **NOT OK** aata hai. Poori report `SS_CHECK_ALL` text me milti hai.
4. **Voiceover text (time ke saath)** button dabao. Har line ka time milega, usi hisaab se apni awaaz record karo.
5. Render ke liye **SS_EDIT** scene chuno, phir **Render > Render Animation** dabao (1080x1920, 30 fps, captions + sound).



## Sirf title do (TOPIC SE POORI VIDEO)

1. App khud dekhta hai ki title **asli topic** hai (facts) ya **kahani**.
2. **Research:** Wikipedia se, aur Gemini key ho to Google Search se bhi. Sources `Research` me milte hain.
3. **Script:** asli topic me sirf research ke facts, kahani me realistic details ke saath. Fit ho to ready kit (sher, earthquake, wheelie...) chunta hai.
4. **Shot-list:** har shot, har second ka movie script: camera, action, chehra, haath, roshni, awaaz.
5. **Animation:** Blender me banta hai. Shot-list ke chehre aur camera scene pe lagte hain, phir har frame check hota hai.
6. **Voiceover:** timing ke saath text `Voiceover` me milta hai.

Iske liye ek free AI chahiye: Gemini API key (Preferences > Shorts Studio), ya laptop pe Ollama.


## Naya in 2.33 - mud kit aur zinda chehre
`HOOK: mud_escape`: aadmi deep mud me dhansta hai, zameen ke andar pair jakde dikhte hain, peeche jhuk ke tairta hai aur nikal aata hai.
Example: scripts/escape_mud_script.txt. Saath me har video me palkein, aankhein aur chehra poore time halka hilta rehta hai.

## Naya in 2.32 - asli buildings
Neele rectangle wali nakli khidkiyon ki jagah ab asli photo wali buildings (ambientCG, CC0): brick aur concrete, asli khidkiyan,
har building alag. Pehli baar file kholne pe viewport thoda der le sakta hai (GPU shaders bana raha hota hai).

## Naya in 2.31 - asli scanned materials
Har build ke end me app saari flat surfaces (sadak, footpath, concrete chhat, ghaas, mitti, patthar, lakdi, deewar, kapda) ko
ambientCG / Poly Haven ke free CC0 photo-scanned materials se badal deta hai: asli daraar, dana, ghaas, wood grain, normal + roughness.
Rang wahi rehta hai jo kit ne design kiya, sirf detail asli ho jati hai. Koi key nahi chahiye.

## Naya in 2.30 - 31 camera moves
Script ki kisi bhi line me `{cam:naam}`: `static`, `dolly_in`, `dolly_out`, `zoom_in`, `zoom_out`, `crash_zoom`, `dolly_zoom`, `crane_up`, `crane_down`, `truck_left`, `truck_right`, `pan_left`, `pan_right`, `tilt_up`, `tilt_down`, `arc_left`, `arc_right`, `orbit`, `spiral`, `drone_reveal`, `drone_flyover`, `drone_orbit`, `drone_descend`, `top_down_spin`, `fpv_dive`, `dutch_tilt`, `whip_pan`, `rack_focus`, `handheld`, `follow`, `lead`.
Tag na ho to app sentence dekh ke khud move chunta hai (pehla shot crash zoom, "city/world" pe drone reveal, "tall" pe crane up...).

## Naya in 2.29 - free add-ons + asli assets
- **Camera Shakify** (free, GPL): har shot pe asli camera se record kiya hua hilna, apne-aap install/on.
- **BlenderKit free models** bina login: Poly Haven + Sketchfab ke saath teesra source (realistic pehle).
- Camera kabhi zameen ke neeche nahi jaata (ground guard).

## Naya in 2.28 - car_skate kit
- "What if you jump out of a moving car onto a skateboard?" - Sketchfab pickup truck, skateboard, bullet time, pebble macro, 14 m comparison.
- Mixamo library (2.27): `_mixamo/characters` + `_mixamo/moves`, har kit apne-aap use karta hai.

## Naya in 2.26 - "Zack pass" (asli Zack D Films videos naap ke)
- 13 Zack videos (12 min) har second dekhe aur naape: brightness 0.39, gehre kaale, saturation 0.45, camera hamesha hilta.
  Hamari purani video: 0.58 / fika (0.19) / static. Ab har video pe **Zack pass** chalta hai:
- Look: AgX Punchy, saturation 1.38, din me haze band, glare sirf asli chamak pe.
- Camera: handheld (lens shift, kisi bhi Track-To ke saath), har shot me push-in, har doosre cut pe whip pan.
- `fx_speedlines` (gire/tez shot pe hawa ki white lakeerein), `fx_gauge` (Zack jaisa dial, needle kahani ke saath), `zack_measure` / `zack_label`
  (bold label + shadow, hamesha camera ki taraf).
- Roof kit: low-angle hero, asli POV (joote edge pe, neeche 10 manzil), face-cam scream, flip upar se, speed dial, neeche dekhti bheed.

## Naya in 2.25

- **Long take (science):** `STYLE: long_take` (skin / khoon ki nali / body ke andar wale topics me khud on). Ek chalti camera, 30 s me 1-2 cut. `{take:new}` = yahan cut.
- **Mood:** `MOOD: night | warm | science | day` - asli colour grade + vignette + dhund + roshni scene pe lagti hai.
- **Glow FX:** `{fx:glowdots}` (chamakte particles: pus, germs, energy), `{fx:arrows}` (chamakte force/pressure arrows).
- **Bheed:** `CROWD: 8 | cheer` (cheer, clap, wave, look, scared, walk) - alag-alag log, har ek pe asli CMU mocap.
- **Haath close-up:** `{fx:hand_point}` `hand_grab` `hand_pinch` `hand_hold` `hand_fist` `hand_open` `hand_write`.
- **Do log saath:** `{fx:shake_hands}` `pull_up` `pass_object` `pull_arm` (CMU me saath record hue clips). Hug/ladai nahi.
- **Sets:** `SET: living_room | kitchen | classroom | hospital | stadium | trench` (Poly Haven ke free models).
- **Space:** `SPACE: earth | moon | mars | sun | reentry` (Solar System Scope textures, CC BY 4.0).
- **VFX:** `{fx:fire}` (Mantaflow aag + dhuan), `{fx:pour}` (paani), `{fx:debris}` (deewar tootna), `{fx:confetti}`.
- **Naya kit:** `HOOK: roof_jump` - chhat se chhatri le ke koodna (example: `scripts/umbrella_jump_script.txt`).
- Sher wali kit theek: sher sahi disha me chalta/bhaagta hai, kadam zameen se match, aadmi se takraav nahi.

## Asli movement (mocap)

- Video banate waqt app har line me dekhta hai ki character kya kar raha hai (girna, koodna, mudna, darna, uthna...).
- Phir CMU ki 2500+ asli motion-capture clips me se sahi clip dhoondh ke character pe lagata hai. Free hai, login nahi lagta.
- Editor me: box me kaam likho (jaise `dive`) aur **Box wala kaam** dabao. Ya Mixamo se "FBX, Without Skin" download karke **Mixamo FBX** dabao.
- Shot-list me `MOVEMENT:` line batati hai kaunsi clip lagi.

## Kuch pasand nahi? Badlo (Shorts tab me sabse upar)

1. **Shot** list se shot chuno, aankh wala button dabao. Wo shot camera view me khul jayega.
2. Buttons se badlo:
   - **Camera:** Paas, Door, Upar, Neeche, Left, Right, Zoom +/-, Blur on/off
   - **Roshni:** Roshni +/- (sirf us shot me)
   - **Chehra:** Dard, Darr, Khushi, Gussa, Hairani, Rahat, Normal
   - **Cheez:** 3D view me click karke chuno, phir "Is shot me hatao", Bada, Chhota
3. Ya box me likho, jaise `shot 4 camera paas, thoda upar, chehra darr wala`, aur ▶ dabao.
4. Galti ho to **Ctrl+Z**.
5. Sab theek lage to **Ho gaya: save karo** dabao. File final view (SS_EDIT) pe save ho jayegi, render ke liye ready.

## Ready kits (`HOOK:` line)

| HOOK | Scene |
|---|---|
| `sleep_pain` / `transfusion` | bed pe sota insaan, dard, IV drip |
| `touch_pain` | fence ko chhoona, kaanta chubhna |
| `wheelie` | cycle wheelie, park, balance graphics |
| `hair_lift` | baal se crate uthana + magnified baal, keratin, root |
| `lion_attack` | ghaati ke kinare aadmi, sher chhupke dekhta, hamla, bachna, rahat (asli Sketchfab sher, token chahiye) |
| `quake` | shehar me bhookamp, globe pe plates, fault (atakna -> dabaav -> khisakna), seismic waves |

Body ke andar ke environments (`ENV:`): `blood_vessel`, `skin_section`.

## Folder

- `shorts_studio/`: add-on ka source code
- `release/`: install karne wala zip
- `scripts/`: example scripts

Free tools only. API keys code me nahi hain, wo sirf Blender preferences me rehti hain.
