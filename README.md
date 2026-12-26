# Dictionary Generator

## Setup

Create a virtual environment and install the dependencies:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Set `GEMINI_API_KEY` for lore generation:

```bash
export GEMINI_API_KEY="your-new-gemini-api-key"
```

Install the Kobo-compatible `dictgen` binary:

```bash
curl -fL \
  https://github.com/pgaskin/dictutil/releases/download/v0.3.2/dictgen-linux-64bit \
  -o .venv/bin/dictgen-kobo
chmod 755 .venv/bin/dictgen-kobo
```

Create or verify the key in Google AI Studio. Do not reuse the key shown in
terminal history or commit it to this repository. The key can be omitted only
when another supported Google credentials source is configured.

## Run

```bash
.venv/bin/python src/main.py \
  --title "The Hobbit" \
  --author "J.R.R. Tolkien"
```

The generated JSON and `.df` files are written under `build/`. The
The project automatically uses `.venv/bin/dictgen-kobo` when present.
Set `DICTGEN_BIN` or pass `--dictgen-bin` to use another Kobo-compatible
binary. The system `dictgen` from the zxcvbn-c package is not a Kobo dictionary
generator and will be rejected as invalid output.

## Install on Kobo

Connect the Kobo by USB and copy the generated `dicthtml-*.zip` from `build/`
to the Kobo's `.adds/dict/` directory. Safely eject the device and restart it.
The dictionary should then be available in the in-book lookup menu.

