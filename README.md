# ytmetaconverter

A local web application that converts YouTube videos into high-quality MP3 files with embedded ID3v2.3 metadata (Title, Artist, Album, Year, Source URL) and HD thumbnail cover art.

## Features
- **Original Audio Extraction**: Pulls the highest-bitrate native audio stream (`bestaudio`) via `yt-dlp`.
- **Quality Presets**:
  - **MP3 320 kbps CBR** (maximum MP3 fidelity, preserves original sample rate)
  - **MP3 V0 VBR** (~245 kbps transparent quality)
  - **MP3 192 kbps** (balanced size)
  - **Original Source Stream** (M4A/WebM with zero re-encoding)
- **Full ID3 Metadata & Thumbnail Art**: Embeds `TIT2` (Title), `TPE1` (Artist), `TALB` (Album), `TDRC` (Year), `WOAS` (Source URL), and `APIC` (JPEG Front Cover) via `mutagen` + `Pillow`.
- **Editable Metadata Preview**: Edit Title, Artist, and Album before converting, or download the HD cover thumbnail directly.

## Run Locally
```powershell
cd ytmetaconverter
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```
Then open http://127.0.0.1:5050 in your browser (or double-click `start.bat` on Windows after installing dependencies).
