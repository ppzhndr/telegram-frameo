# Telegram → Frameo Bot

Ein datenschutzfreundlicher Telegram-Bot, der **automatisch alle Fotos (keine Videos)** aus deiner Telegram-Familiengruppe sowie aus Direktnachrichten an deinen **Frameo-Bilderrahmen** (z. B. Frameo 112K) weiterleitet.

Der Versand an den Bilderrahmen erfolgt über das Open-Source-Tool [`unframeo`](https://github.com/borje/unframeo) – ganz ohne Basteln oder Modifizieren der Rahmen-Firmware.

## Features & Datenschutz
- **Gruppen & Direktnachrichten:** Funktioniert in deiner Familiengruppe und wenn du dem Bot direkt Bilder schickst.
- **Nur Bilder, keine Videos:** Komprimierte Telegram-Fotos sowie optional unkomprimierte Bilddateien (JPG/PNG/WebP) werden weitergeleitet. Videos, GIFs, Sticker und Sprachnachrichten werden ignoriert.
- **Strikte Allowlist:** Nur Nachrichten aus explizit freigegebenen `ALLOWED_CHAT_IDS` werden verarbeitet. Fremde werden komplett ignoriert.
- **Kein dauerhaftes Speichern:** Fotos werden unter Linux/Docker ausschließlich im **Arbeitsspeicher (`tmpfs` / `/dev/shm`)** zwischengespeichert und sofort nach dem Versand wieder gelöscht.
- **Verschlüsselter Transport:** Im selben WLAN lokal, sonst über Frameos verschlüsseltes Peer-to-Peer-Relay (`-net auto`).
- **Keine sensiblen Logs:** Weder Bildinhalte noch Bildunterschriften oder Benutzernamen werden geloggt.

---

## 1. Telegram-Bot einrichten

1. Öffne in Telegram **`@BotFather`** und sende `/newbot`.
2. Vergib einen Namen und Benutzernamen und kopiere den **Bot-Token**.
3. **Wichtig für Gruppen:** Sende bei `@BotFather`:
   - `/setprivacy` → deinen Bot auswählen → **`Disable`**  
   *(Ohne diesen Schritt darf der Bot keine Fotos in Gruppen sehen!)*
4. Füge den Bot zu deiner Familiengruppe hinzu.

---

## 2. Konfiguration anlegen

```bash
cp .env.example .env
```

Trage in `.env` deinen `TELEGRAM_BOT_TOKEN` ein.

### Chat-IDs herausfinden (für `ALLOWED_CHAT_IDS`)
1. Starte den Bot zunächst mit leerem `ALLOWED_CHAT_IDS`.
2. Sende `/id` in deiner **Familiengruppe** (ergibt eine negative Zahl, z. B. `-1001234567890`).
3. Sende `/id` im **Direktchat** an den Bot (ergibt deine positive User-ID, z. B. `123456789`).
4. Trage alle erlaubten IDs kommagetrennt in `.env` ein:
   ```env
   ALLOWED_CHAT_IDS=-1001234567890,123456789
   ENABLE_ID_COMMAND=false
   ```

---

## 3. Frameo 112K einmalig koppeln (`unframeo`)

Auf deinem Frameo-Bilderrahmen:
1. Tippe auf das **„Freund hinzufügen“**-Symbol (oben links).
2. Merke dir den angezeigten Code.

### Mit Docker (empfohlen):
```bash
mkdir -p unframeo-config
docker compose build
docker compose run --rm telegram-frameo-bot unframeo -config /config/config.json pair DEIN_CODE
```

### Lokal ohne Docker (macOS / Linux):
```bash
go install github.com/borje/unframeo/cmd/unframeo@v0.1.0
mkdir -p unframeo-config
~/go/bin/unframeo -config ./unframeo-config/config.json pair DEIN_CODE
```

Danach kannst du den Bot starten:

```bash
# Mit Docker:
docker compose up -d

# Oder lokal mit Python:
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m src.bot
```

---

## 4. Kostenloses Cloud-Hosting (Oracle Cloud „Always Free“, Frankfurt / EU)

1. Erstelle einen kostenlosen Account bei **Oracle Cloud** und wähle als Home Region **Germany Central (Frankfurt)**.
2. Erstelle eine **Always Free** Ubuntu-VM (AMD `VM.Standard.E2.1.Micro` oder ARM `VM.Standard.A1.Flex`).
3. Verbinde dich per SSH und installiere Docker (`sudo apt update && sudo apt install -y docker.io docker-compose-v2 git`).
4. Klone dein privates GitHub-Repo auf die VM:
   ```bash
   git clone https://github.com/ppzhndr/telegram-frameo.git
   cd telegram-frameo
   cp .env.example .env
   nano .env
   ```
5. Kopple den Frameo wie oben beschrieben (`docker compose run --rm telegram-frameo-bot unframeo -config /config/config.json pair DEIN_CODE`) und starte den Bot dauerhaft:
   ```bash
   docker compose up -d
   ```

### Hinweis für Stateless PaaS (z. B. Koyeb / Render)
Falls du kein persistentes Volume hast, kannst du deine lokal erzeugte `unframeo-config/config.json` einmalig als Base64-Secret hinterlegen:
```bash
base64 -i unframeo-config/config.json | tr -d '\n'
```
und den Wert als Umgebungsvariable `UNFRAMEO_CONFIG_B64` setzen.

---

## Tests ausführen

```bash
python3 -m unittest discover -s tests -v
```
