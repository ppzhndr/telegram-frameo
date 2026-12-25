# Prozessablauf & Datenschutz (Wo landen meine Familienfotos?)

Dieses Dokument erklärt transparent, wie der **Telegram → Frameo Bot** funktioniert, an welchen Stellen ein Foto kurzzeitig verarbeitet wird und **warum der Bot selbst keine Fotos dauerhaft speichert**.

---

## 1. Entscheidungsablauf im Bot

```mermaid
flowchart TD
    A["Nachricht in Telegram<br/>(Familiengruppe oder Direktchat)"] --> B{"Chat-ID in<br/>ALLOWED_CHAT_IDS?"}
    B -- "Nein (Fremder)" --> X1["Sofort ignoriert<br/>(Kein Download)"]
    B -- "Ja (Familie)" --> C{"Neues statisches Bild?<br/>(Foto oder JPG/PNG/WebP <= 20 MB,<br/>keine Bearbeitung)"}
    C -- "Nein (Video, GIF, Sticker, Text)" --> X2["Sofort ignoriert<br/>(Kein Download)"]
    C -- "Ja" --> M{"Direktchat oder<br/>Gruppen-Trigger aktiv?<br/>(/frameo Caption, /frameo Reply,<br/>Emoji-Reaktion)"}
    M -- "Gruppe ohne Trigger" --> X3["Nur Telegram file_id im RAM gemerkt<br/>(KEIN Foto-Download)"]
    M -- "Ja (Ausgelöst)" --> D["Download NUR in Arbeitsspeicher<br/>(/dev/shm, nie auf Festplatte)"]
    D --> E["unframeo verschlüsselt Foto<br/>Ende-zu-Ende (NaCl crypto_box)"]
    E --> F{"Rahmen im selben WLAN<br/>per mDNS erreichbar?"}
    F -- "Ja" --> G1["Direktübertragung im LAN<br/>(kein Internet-Relay)"]
    F -- "Nein" --> G2["Übertragung via Frameo-Relay<br/>(E2E-verschlüsselt, Key-Pinning)"]
    G1 --> H["Frameo 112K speichert & zeigt Foto"]
    G2 --> H
    H --> I["Temp-Datei im RAM sofort gelöscht<br/>(auch im Fehlerfall via finally)"]
    I --> J["Optional: 👍 Reaktion in Telegram"]
```

---

## 2. Datenfluss & Speicherorte („Wer hat das Foto wann und wo?“)

```mermaid
sequenceDiagram
    participant Fam as "Familie (Telegram App)"
    participant TG as "Telegram-Server"
    participant Bot as "Dein Bot-Server (z. B. Oracle / Pi)"
    participant Relay as "Frameo-Relay (nur wenn nicht im selben WLAN)"
    participant Frame as "Frameo 112K Bilderrahmen"

    Fam->>TG: Foto in Gruppe / Direktchat senden (TLS-verschlüsselt)
    Note over TG: Speicherort: Telegram-Cloud<br/>Dauer: Dauerhaft (solange im Chat)<br/>Lesbarkeit: Für Telegram lesbar (kein E2E)

    Bot->>TG: Pollt neue Updates (ausgehendes HTTPS, kein offener Port)
    TG-->>Bot: Foto-Download erst bei Auslösung (TLS-verschlüsselt)
    Note over Bot: Speicherort: NUR RAM (/dev/shm)<br/>Dauer: ca. 1–3 Sekunden<br/>Festplatte: 0 Bytes (read_only Container)

    Bot->>Bot: unframeo verschlüsselt Bild (NaCl crypto_box mit Rahmen-Key)

    alt Rahmen in anderem WLAN
        Bot->>Relay: E2E-verschlüsseltes Bild (Port 443, gepinnter Server-Key)
        Note over Relay: Speicherort: Kein dauerhafter Speicher (nur Durchleitung)<br/>Lesbarkeit: NICHT lesbar (E2E-verschlüsselt)
        Relay->>Frame: E2E-verschlüsseltes Bild
    else Rahmen im selben WLAN
        Bot->>Frame: Direkt im lokalen WLAN (E2E-verschlüsselt)
    end

    Note over Frame: Speicherort: Interner Speicher des Frameo 112K<br/>Dauer: Dauerhaft (bis am Rahmen gelöscht)

    Bot->>Bot: Temp-Datei aus RAM sofort gelöscht (0 Byte verbleibend)
```

---

## 3. Warum speichert der Bot nirgendwo Fotos?

1. **Keine Festplatten-Speicherung (`tmpfs` / `/dev/shm`):**  
   Unter Linux und Docker legt der Bot heruntergeladene Bilder ausschließlich in einer reinen **Arbeitsspeicher-Ramdisk** (`/dev/shm/telegram-frameo`, Rechte `0700`) ab. Der Docker-Container selbst läuft zusätzlich mit `read_only: true` – er *kann* gar keine Fotos auf die Festplatte schreiben.
2. **Sofortiges Löschen (`finally`-Garantie):**  
   Unmittelbar nach der Übertragung an `unframeo` – und auch bei jedem möglichen Fehler – wird die temporäre Datei im RAM sofort gelöscht (`_secure_delete` im `finally`-Block). Ein Foto existiert auf dem Bot-Server typischerweise nur **1 bis 3 Sekunden**.
3. **Reaktions-Cache speichert keine Bilder:**  
   Für Emoji-Reaktionen auf Gruppenfotos merkt sich der Bot im Arbeitsspeicher ausschließlich die Telegram-interne Text-ID (`file_id`), **niemals** das Bild selbst. Der eigentliche Download erfolgt erst in dem Moment, in dem das Foto wirklich an den Rahmen geschickt wird.
4. **Keine sensiblen Logs:**  
   Weder Bilddaten noch Bildunterschriften (Captions) oder Benutzernamen werden in Logdateien geschrieben.

---

## 4. Wer kann die Fotos sehen – und wer NICHT?

| Beteiligte Partei | Kann die Fotos sehen? | Erklärung |
| :--- | :--- | :--- |
| **Entwickler von `unframeo` (`borje`)** | **Nein** | Quellcode (`v0.1.0`) geprüft: keine Telemetrie, kein „Phone-Home“, keine Server des Entwicklers. Das Release ist im `Dockerfile` fest auf `v0.1.0` gepinnt. |
| **Entwickler von `python-telegram-bot` / Python / Docker** | **Nein** | Reine Bibliotheken ohne eigene Server-Verbindung. |
| **Frameo / Trifork (Relay-Server)** | **Nein** | Die Übertragung zwischen `unframeo` und deinem Frameo 112K ist **Ende-zu-Ende-verschlüsselt** (`NaCl crypto_box`), der Server-Key ist fest gepinnt (`FrameoServerKey`). Das Relay leitet nur verschlüsselte Pakete durch und speichert sie nicht. Im selben WLAN wird das Relay gar nicht genutzt. |
| **Fremde im Internet / andere Telegram-Nutzer** | **Nein** | Der Bot öffnet **keinen Port** nach außen (reines ausgehendes Long-Polling), ignoriert alle nicht freigegebenen Chats (`ALLOWED_CHAT_IDS`) und hat `/id` nach dem Setup deaktiviert. *(Voraussetzung: `.env` und `unframeo-config/config.json` bleiben privat.)* |
| **Telegram** | **Ja (technisch möglich)** | Normale Telegram-Gruppen und Bot-Chats sind *nicht* Ende-zu-Ende-verschlüsselt – Telegram speichert die Bilder ohnehin schon ab dem Moment, in dem sie in der Familiengruppe gepostet werden. Der Bot fügt hier kein neues Risiko hinzu. |
| **Cloud-Hoster (z. B. Oracle Cloud Frankfurt)** | **Theoretisch ja, praktisch extrem unwahrscheinlich** | Während der 1–3 Sekunden Umschlüsselung liegt das Foto kurzzeitig im RAM der VM (nie auf der Festplatte). Ein Cloud-Anbieter hat theoretisch Hypervisor-Zugriff auf VM-RAM; in einem DSGVO-/ISO-zertifizierten Rechenzentrum in Frankfurt findet das im Normalbetrieb nicht statt. *Für 0 % Cloud-Risiko lässt sich exakt derselbe Container zuhause (z. B. auf einem Raspberry Pi oder einer NAS) betreiben.* |
