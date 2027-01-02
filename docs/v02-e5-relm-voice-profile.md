# E5 local Japanese ReLM speech profile

The approved private export is step 111000. The profile at
`adapters/chibi_tts/relm-ja-111000.json` pins the exact original two export bytes,
selected speaker `relay` (index 2; the model contains yamato and mio as well),
phase noise 0.4, 24 kHz, engine revision
`00266a2db566cfd335278b7a91e7ea3b7fd276a2` and trainer revision
`3434ee5d6ce0ce844a524ae7e73387c321b34867`. It allows only Japanese, and
exposes the explicit aliases `tts-1` and `relm-ja-111000`. English and
Chinese voices are not deployed or inferred from this model.

The operator supplies the authorized local export, an existing explicit
parent directory and a **new** destination, a local server executable from
the pinned engine revision, a private token file, and a local Japanese
reader directory (config.json, model.safetensors, words.tsv as regular
files). `VoiceProfile.load`, `verify_source`, `stage_voice`, `verify_voice`
and `startup_argv` are pure local provisioning interfaces; they never
download or start a process. Verification does not mutate the original.
The staged voice has exactly two verified export files and generated
voice.json, no language or laugh model, and no implicit default speaker.

The operator must independently match the installed engine revision to the
profile; executable filename/argv construction does not prove its revision.
The constructed command binds only 127.0.0.1 and explicitly supplies the
staged directory, voice, default language, token file and Japanese reader,
with 1 worker, 2 threads and 0 queued requests (capacity 1).
It does not place the token's value in argv. No synthesis, speaker playback,
WSL installation, public deployment, or actual startup is performed here.
