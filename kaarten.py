#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kaarten.py — de motor achter de woordkaarten.

Bevat het inlezen van de begrippenlijst, het genereren van illustraties via de
Gemini API, en het opmaken van de print-klare PDF. Deze module heeft geen
gebruikersinterface; die zit in app.py.
"""

import io
import re
import json
import math
import time
import base64
from pathlib import Path

import requests
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.colors import white, black, HexColor
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.pdfbase import pdfmetrics


# ─────────────────────────────────────────────────────────────────────────────
# MODELLEN
# ─────────────────────────────────────────────────────────────────────────────

MODEL_TEKST = "gemini-2.5-flash"
MODEL_BEELD = "gemini-2.5-flash-image"

# Verhoudingen: moeten overeenkomen met de vakken in de PDF-opmaak hieronder,
# anders wordt er onnodig van de afbeelding weggesneden.
VERHOUDING_BEELD = "4:3"          # het illustratievak op de kaart
VERHOUDING_ACHTERGROND = "3:4"    # de staande achtergrond van de hele kaart

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
LIJST_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

VLAGGEN = Path("vlaggen")


class ApiFout(Exception):
    pass


class QuotaFout(ApiFout):
    """Google weigert wegens quotum (429). Vaak: geen beeldquotum op dit account."""

    def __init__(self, boodschap, wacht=None):
        super().__init__(boodschap)
        self.wacht = wacht


class DrukFout(ApiFout):
    """Google heeft het te druk (5xx). Gaat vanzelf over."""


class ModelFout(ApiFout):
    """Het model weigert het verzoek (400/403/404)."""

    def __init__(self, boodschap, code=None):
        super().__init__(boodschap)
        self.code = code


def _lees_429(r) -> QuotaFout:
    """Haalt uit een 429-antwoord of dit tijdelijk is of een harde limiet."""
    wacht, limiet = None, None
    try:
        details = r.json().get("error", {}).get("details", [])
        for d in details:
            if d.get("@type", "").endswith("RetryInfo"):
                m = re.match(r"(\d+(?:\.\d+)?)s", d.get("retryDelay", ""))
                if m:
                    wacht = float(m.group(1))
            if d.get("@type", "").endswith("QuotaFailure"):
                for v in d.get("violations", []):
                    if str(v.get("quotaValue", "")) == "0":
                        limiet = v.get("quotaId", "quotum")
    except Exception:
        pass

    if limiet is not None:
        return QuotaFout(
            "Dit account heeft geen quotum voor dit model (de limiet staat op nul). "
            "Dat is bijna altijd omdat beeldgeneratie niet in de gratis tier zit. "
            "Zet in Google AI Studio onder Billing betaald tegoed klaar, of maak de "
            "kaarten zonder illustraties."
        )
    return QuotaFout(
        "De limiet is even bereikt. Dit gaat vanzelf over — wacht een minuut en "
        "probeer opnieuw.",
        wacht=wacht,
    )


# ─────────────────────────────────────────────────────────────────────────────
# MODELLEN OPZOEKEN
# ─────────────────────────────────────────────────────────────────────────────
# Google hernoemt en pensioneert modellen regelmatig. In plaats van een vaste
# naam vragen we het account gewoon welke modellen er zijn en kiezen we de beste.

def _versie(naam: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", naam)
    return float(m.group(1)) if m else 0.0


def lijst_modellen(api_key: str) -> list[dict]:
    """Haalt op welke modellen dit account mag gebruiken."""
    modellen, token = [], None
    for _ in range(5):
        params = {"pageSize": 200}
        if token:
            params["pageToken"] = token
        r = requests.get(LIJST_ENDPOINT, headers={"x-goog-api-key": api_key},
                         params=params, timeout=60)
        if r.status_code == 403:
            raise ApiFout(
                "De sleutel wordt niet geaccepteerd (403). Controleer of je hem goed "
                "hebt overgenomen in de Secrets van de app."
            )
        if r.status_code != 200:
            raise ApiFout(f"Kon de modellenlijst niet ophalen ({r.status_code}).")
        data = r.json()
        modellen += data.get("models", [])
        token = data.get("nextPageToken")
        if not token:
            break

    resultaat = []
    for m in modellen:
        naam = m.get("name", "").replace("models/", "")
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        resultaat.append({
            "naam": naam,
            "omschrijving": m.get("displayName", naam),
            "versie": _versie(naam),
        })
    return resultaat


def _uit(naam: str, *woorden) -> bool:
    return not any(w in naam for w in woorden)


def kies_tekstmodel(modellen: list[dict]) -> str | None:
    kandidaten = [m for m in modellen if _uit(
        m["naam"], "image", "embedding", "aqa", "tts", "live", "native-audio", "veo")]
    if not kandidaten:
        return None
    kandidaten.sort(key=lambda m: (
        m["versie"],
        "flash" in m["naam"],
        "lite" not in m["naam"],
        "preview" not in m["naam"],
        "exp" not in m["naam"],
    ), reverse=True)
    return kandidaten[0]["naam"]


def kies_beeldmodel(modellen: list[dict]) -> str | None:
    kandidaten = [m for m in modellen
                  if "image" in m["naam"] and _uit(m["naam"], "embedding")]
    if not kandidaten:
        return None
    kandidaten.sort(key=lambda m: (
        m["versie"],
        "flash" in m["naam"],
        "preview" not in m["naam"],
    ), reverse=True)
    return kandidaten[0]["naam"]


def _post(model: str, body: dict, api_key: str, timeout: int = 180,
          pogingen: int = 5) -> dict:
    """Eén API-verzoek, met geduld voor tijdelijke storingen."""
    for poging in range(1, pogingen + 1):
        laatste_wacht = min(4 * 2 ** (poging - 1), 45)   # 4, 8, 16, 32, 45 seconden
        try:
            r = requests.post(
                ENDPOINT.format(model=model),
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=body,
                timeout=timeout,
            )
        except requests.Timeout:
            if poging == pogingen:
                raise DrukFout("Het verzoek duurde te lang. Probeer het straks opnieuw.")
            time.sleep(laatste_wacht)
            continue
        except requests.RequestException as e:
            raise ApiFout(f"Geen verbinding met de API: {e}") from e

        if r.status_code == 200:
            return r.json()

        if r.status_code == 429:
            fout = _lees_429(r)
            if fout.wacht is None or poging == pogingen:
                raise fout
            time.sleep(min(fout.wacht + 2, 45))
            continue

        if r.status_code >= 500:
            if poging == pogingen:
                raise DrukFout(
                    "Het model heeft het te druk bij Google. Dat is tijdelijk. Probeer "
                    "het over een paar minuten opnieuw, of kies in de zijbalk een ander "
                    "model — een minder populair model heeft er vaak geen last van."
                )
            time.sleep(laatste_wacht)
            continue

        if r.status_code in (400, 403, 404):
            raise ModelFout(
                f"Het model '{model}' werkt niet ({r.status_code}). Waarschijnlijk bestaat "
                f"het niet meer onder deze naam, of is het niet vrijgegeven op dit account. "
                f"Kies links in de zijbalk een ander model.",
                code=r.status_code,
            )

        raise ApiFout(f"API-fout {r.status_code}: {r.text[:300]}")

    raise ApiFout("Onbekende fout.")


# ─────────────────────────────────────────────────────────────────────────────
# BEGRIPPENLIJST INLEZEN
# ─────────────────────────────────────────────────────────────────────────────

SCHEMA_PROMPT = """\
Hieronder staat de tekst van een begrippenlijst uit een lesmethode voor het basisonderwijs.

Haal hier drie dingen uit:
1. Het thema van het hoofdstuk. Dat staat meestal als kop op de pagina, los van de lessen.
2. Voor welke groep de lijst bedoeld is, als dat ergens vermeld staat (vaak in de
   voettekst, bijvoorbeeld "Groep 3/4").
3. Alle begrippen, per les.

Geef uitsluitend JSON terug, zonder toelichting en zonder markdown-backticks, in deze vorm:

{"thema": "...", "groep": "groep 3/4", "begrippen": [{"les": "Les 1", "begrip": "...", "uitleg": "...", "engels": "...", "fries": "...", "fries_onzeker": false}]}

Regels:
- groep: exact een van "groep 3/4", "groep 5/6" of "groep 7/8". Staat het er niet in,
  laat het veld dan leeg.
- begrip: letterlijk overnemen inclusief lidwoord ("de wortel", "het voedsel").
  Werkwoorden in het hele werkwoord ("groeien").
- uitleg: letterlijk overnemen uit de tekst. Niets samenvatten, niets verzinnen.
  Alles op één regel, zonder regelafbrekingen.
- engels: de Engelse vertaling. Zelfstandige naamwoorden met "the", werkwoorden met "to",
  niet-telbare begrippen zonder lidwoord ("nature", "oxygen", "food").
- fries: de West-Friese vertaling met het juiste lidwoord, "de" of "it".
- fries_onzeker: true als je twijfelt aan de Friese vertaling, anders false.
  Wees hier eerlijk over; de gebruiker laat die woorden nakijken.
- Neem alle lessen mee, in dezelfde volgorde als in de tekst.

TEKST:
"""


def tekst_uit_pdf(bestand) -> str:
    from pypdf import PdfReader
    lezer = PdfReader(bestand)
    delen = [(bladzijde.extract_text() or "") for bladzijde in lezer.pages]
    return "\n".join(delen).strip()


def raad_groep(tekst: str) -> str:
    """Zoekt in de tekst naar een groepsaanduiding zoals 'Groep 3/4'."""
    m = re.search(r"groep\s*(\d)\s*[/\-–]\s*(\d)", tekst, re.I)
    if m:
        kandidaat = f"groep {m.group(1)}/{m.group(2)}"
        if kandidaat in GROEPEN:
            return kandidaat
    m = re.search(r"groep\s*(\d)\b", tekst, re.I)
    if m:
        n = int(m.group(1))
        for g in GROEPEN:
            if str(n) in g.replace("groep ", "").split("/"):
                return g
    return ""


def lees_begrippenlijst(tekst: str, api_key: str) -> dict:
    """Zet de ruwe tekst van een begrippenlijst om in thema + begrippen."""
    body = {
        "contents": [{"parts": [{"text": SCHEMA_PROMPT + tekst}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.2,
        },
    }
    data = _post(MODEL_TEKST, body, api_key, timeout=120)

    ruw = ""
    for kandidaat in data.get("candidates", []):
        for deel in kandidaat.get("content", {}).get("parts", []):
            ruw += deel.get("text", "")

    ruw = ruw.strip()
    ruw = re.sub(r"^```(?:json)?|```$", "", ruw, flags=re.MULTILINE).strip()

    try:
        resultaat = json.loads(ruw)
    except json.JSONDecodeError as e:
        raise ApiFout(f"Het antwoord was geen geldige JSON: {e}") from e

    if not resultaat.get("begrippen"):
        raise ApiFout("Er zijn geen begrippen gevonden in dit bestand.")

    if resultaat.get("groep") not in GROEPEN:
        resultaat["groep"] = raad_groep(tekst)
    return resultaat


# ─────────────────────────────────────────────────────────────────────────────
# BEELDGENERATIE
# ─────────────────────────────────────────────────────────────────────────────

GROEPEN = ["groep 3/4", "groep 5/6", "groep 7/8"]

BASISREGELS = (
    "Eén onderwerp, groot en centraal in beeld. Effen lichte achtergrond zonder decor. "
    "Geen tekst, geen letters, geen cijfers, geen bijschriften. Vierkante beeldverhouding."
)

STIJLEN = {
    "groep 3/4": (
        "Heldere, eenvoudige illustratie met duidelijke vormen en rustige kleuren. "
        "Herkenbaar en zakelijk, zoals in een schoolboek. "
        "GEEN cartoonstijl: geen gezichtjes op voorwerpen, geen grote glanzende ogen, "
        "geen glimlachende dieren, geen schattige of zoetsappige weergave, geen glitter "
        "of sterretjes. Natuurgetrouwe verhoudingen."
    ),
    "groep 5/6": (
        "Informatieve illustratie zoals in een leerboek of natuurgids. Natuurlijke "
        "kleuren, correcte verhoudingen, weinig stilering. "
        "GEEN cartoonstijl, geen vermenselijkte voorwerpen of dieren, niets schattigs. "
        "Neutraal en feitelijk, alsof het uit een encyclopedie komt."
    ),
    "groep 7/8": (
        "Realistische, zakelijke weergave: een natuurgetrouwe illustratie of een "
        "fotografisch beeld. Natuurlijke kleuren en belichting, correcte verhoudingen, "
        "veel detail. "
        "GEEN cartoonstijl, geen stilering, geen vermenselijking. Neutraal en informatief, "
        "zoals beeldmateriaal in een schoolboek voor de bovenbouw."
    ),
}

STIJLEN_ACHTERGROND = {
    "groep 3/4": "Illustratiestijl met rustige, heldere kleuren. Vriendelijk maar niet kinderachtig.",
    "groep 5/6": "Realistische illustratiestijl met natuurlijke kleuren.",
    "groep 7/8": "Fotografisch of fotorealistisch, met natuurlijke belichting en kleuren.",
}


def _stijl(groep: str) -> str:
    return STIJLEN.get(groep, STIJLEN["groep 5/6"])


def prompt_begrip(begrip: str, uitleg: str, groep: str = "groep 5/6") -> str:
    kern = re.sub(r"^(de|het)\s+", "", begrip)
    return (
        f"Maak een afbeelding van het begrip: {kern}.\n"
        f"Betekenis: {uitleg}\n\n"
        f"{_stijl(groep)}\n{BASISREGELS}\n\n"
        f"Houd het simpel en letterlijk. Bij het woord 'wortel' toon je gewoon een wortel, "
        f"niet een heel tuinlandschap. Toon precies waar het woord over gaat, niet meer. "
        f"Bedoeld voor leerlingen in {groep} van de basisschool."
    )


def prompt_achtergrond(thema: str, groep: str = "groep 5/6") -> str:
    return (
        f"Maak een achtergrondafbeelding voor lesmateriaal met het thema: {thema}.\n\n"
        f"{STIJLEN_ACHTERGROND.get(groep, STIJLEN_ACHTERGROND['groep 5/6'])} "
        f"Rustige compositie zonder druk detail in het midden, want daar komen witte "
        f"kaarten overheen. Geen tekst, geen letters, geen mensen, geen dieren. "
        f"Staande beeldverhouding. Bedoeld voor {groep} van de basisschool."
    )


def _vraag_beeld(delen: list, api_key: str, verhouding: str = "1:1",
                 zuinig: bool = True, pogingen: int = 3) -> bytes:
    """Het eigenlijke beeldverzoek. Vraagt zuinig om een 1K-beeld in de gevraagde
    verhouding; kent het model die instelling niet, dan gaat het zonder opnieuw."""
    def bouw(met_config: bool) -> dict:
        cfg = {"responseModalities": ["IMAGE"]}
        if met_config:
            cfg["imageConfig"] = {"aspectRatio": verhouding, "imageSize": "1K"}
        return {"contents": [{"parts": delen}], "generationConfig": cfg}

    met_config = zuinig
    for _ in range(pogingen):
        try:
            data = _post(MODEL_BEELD, bouw(met_config), api_key)
        except ModelFout as e:
            if met_config and e.code == 400:
                met_config = False      # dit model kent imageConfig niet
                continue
            raise
        for kandidaat in data.get("candidates", []):
            for deel in kandidaat.get("content", {}).get("parts", []):
                inline = deel.get("inlineData") or deel.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
        time.sleep(2)

    raise ApiFout(
        "Het model gaf geen afbeelding terug. Soms weigert het een onderwerp; "
        "probeer dit begrip apart opnieuw of formuleer de uitleg anders."
    )


def genereer_beeld(prompt: str, api_key: str, verhouding: str = VERHOUDING_BEELD,
                   zuinig: bool = True) -> bytes:
    """Vraagt een nieuwe afbeelding op en geeft de ruwe PNG-bytes terug."""
    return _vraag_beeld([{"text": prompt}], api_key, verhouding, zuinig)


def genereer_achtergrond(thema: str, groep: str, api_key: str, wens: str = "") -> bytes:
    """Maakt de staande achtergrond voor de kaarten."""
    prompt = prompt_achtergrond(thema, groep)
    if wens and wens.strip():
        prompt += f"\n\nExtra aanwijzing: {wens.strip()}"
    return _vraag_beeld([{"text": prompt}], api_key, VERHOUDING_ACHTERGROND)


def bewerk_beeld(blob: bytes, wens: str, api_key: str,
                 groep: str = "groep 5/6", zuinig: bool = True) -> bytes:
    """Past een bestaande illustratie aan volgens de wens van de gebruiker."""
    opdracht = (
        f"Pas deze afbeelding aan. Wat er anders moet: {wens}\n\n"
        f"Verander verder zo min mogelijk aan het beeld. Houd deze stijl aan: "
        f"{_stijl(groep)}"
    )
    delen = [
        {"inline_data": {"mime_type": "image/png",
                         "data": base64.b64encode(blob).decode()}},
        {"text": opdracht},
    ]
    return _vraag_beeld(delen, api_key, VERHOUDING_BEELD, zuinig)


def genereer_beeld_extra(begrip: str, uitleg: str, wens: str, api_key: str,
                         groep: str = "groep 5/6", zuinig: bool = True) -> bytes:
    """Maakt een nieuwe illustratie, met een extra aanwijzing van de leerkracht."""
    prompt = prompt_begrip(begrip, uitleg, groep)
    if wens and wens.strip():
        prompt += f"\n\nExtra aanwijzing van de leerkracht: {wens.strip()}"
    return genereer_beeld(prompt, api_key, zuinig)


# ─────────────────────────────────────────────────────────────────────────────
# VLAGGEN
# ─────────────────────────────────────────────────────────────────────────────

def pompeblêd(c, cx, cy, r):
    p = c.beginPath()
    p.moveTo(cx, cy - r)
    p.curveTo(cx + r * 1.25, cy - r * 0.35, cx + r * 0.85, cy + r * 1.05, cx, cy + r * 0.30)
    p.curveTo(cx - r * 0.85, cy + r * 1.05, cx - r * 1.25, cy - r * 0.35, cx, cy - r)
    p.close()
    c.drawPath(p, stroke=0, fill=1)


def vlag(c, code, x, y, b, h):
    eigen = VLAGGEN / f"{code}.png"
    if eigen.exists():
        c.drawImage(str(eigen), x, y, b, h, mask="auto")
        c.setStrokeColor(HexColor("#bbbbbb"))
        c.setLineWidth(0.4)
        c.rect(x, y, b, h)
        return

    c.saveState()
    p = c.beginPath()
    p.rect(x, y, b, h)
    c.clipPath(p, stroke=0)

    if code == "nl":
        for i, kleur in enumerate(["#21468B", "#FFFFFF", "#AE1C28"]):
            c.setFillColor(HexColor(kleur))
            c.rect(x, y + i * h / 3, b, h / 3, stroke=0, fill=1)

    elif code == "en":
        c.setFillColor(HexColor("#012169"))
        c.rect(x, y, b, h, stroke=0, fill=1)
        c.setStrokeColor(white)
        c.setLineWidth(h * 0.30)
        c.line(x, y, x + b, y + h)
        c.line(x, y + h, x + b, y)
        c.setStrokeColor(HexColor("#C8102E"))
        c.setLineWidth(h * 0.12)
        c.line(x, y, x + b, y + h)
        c.line(x, y + h, x + b, y)
        c.setStrokeColor(white)
        c.setLineWidth(h * 0.36)
        c.line(x, y + h / 2, x + b, y + h / 2)
        c.line(x + b / 2, y, x + b / 2, y + h)
        c.setStrokeColor(HexColor("#C8102E"))
        c.setLineWidth(h * 0.20)
        c.line(x, y + h / 2, x + b, y + h / 2)
        c.line(x + b / 2, y, x + b / 2, y + h)

    elif code == "fy":
        hoek = 34.0
        rad = math.radians(hoek)
        c.setFillColor(HexColor("#0B71CE"))
        c.rect(x, y, b, h, stroke=0, fill=1)
        c.translate(x, y)
        c.rotate(hoek)
        span = b * math.sin(rad) + h * math.cos(rad)
        baan = span / 7.0
        start = -b * math.sin(rad)
        c.setFillColor(white)
        for i in (1, 3, 5):
            c.rect(-b, start + i * baan, b * 3, baan, stroke=0, fill=1)
        c.setFillColor(HexColor("#D6001C"))
        blad = baan * 0.34
        cos, sin = math.cos(rad), math.sin(rad)
        for i, aantal in ((1, 2), (3, 3), (5, 2)):
            cy = start + (i + 0.5) * baan
            zichtbaar = [u for u in [k * 0.002 * (b + h) for k in range(1000)]
                         if 0 <= u * cos - cy * sin <= b and 0 <= u * sin + cy * cos <= h]
            if not zichtbaar:
                continue
            u0, u1 = min(zichtbaar), max(zichtbaar)
            for k in range(aantal):
                pompeblêd(c, u0 + (u1 - u0) * (k + 1) / (aantal + 1), cy, blad)
        c.rotate(-hoek)
        c.translate(-x, -y)

    c.restoreState()
    c.setStrokeColor(HexColor("#bbbbbb"))
    c.setLineWidth(0.4)
    c.rect(x, y, b, h)


# ─────────────────────────────────────────────────────────────────────────────
# PDF-OPMAAK
# ─────────────────────────────────────────────────────────────────────────────

KAART_B = 128 * mm
KAART_H = 184 * mm
MARGE_Y = 13 * mm
VOOR_H = 110 * mm
ACHTER_H = 50 * mm
INSET = 7 * mm

BEELD_B = 72 * mm
BEELD_H = 54 * mm          # exact 4:3, gelijk aan VERHOUDING_BEELD
VLAG_B = 17 * mm
VLAG_H = 11 * mm


def _afgerond(c, x, y, b, h, radius=4 * mm):
    c.setFillColor(white)
    c.setStrokeColor(HexColor("#333333"))
    c.setLineWidth(1.1)
    c.roundRect(x, y, b, h, radius, stroke=1, fill=1)


def _pas(tekst, font, maxgrootte, maxbreedte, mingrootte=5):
    g = maxgrootte
    while g > mingrootte and pdfmetrics.stringWidth(tekst, font, g) > maxbreedte:
        g -= 0.4
    return g


def _wikkel(tekst, font, grootte, maxbreedte):
    regels, huidig = [], ""
    for w in tekst.split():
        probeer = (huidig + " " + w).strip()
        if pdfmetrics.stringWidth(probeer, font, grootte) <= maxbreedte:
            huidig = probeer
        else:
            if huidig:
                regels.append(huidig)
            huidig = w
    if huidig:
        regels.append(huidig)
    return regels


def _dek_beeld(c, blob, x, y, b, h, radius=None):
    """Vult het vak volledig met de afbeelding en snijdt het overschot weg."""
    from reportlab.lib.utils import ImageReader
    lezer = ImageReader(io.BytesIO(blob))
    iw, ih = lezer.getSize()
    schaal = max(b / iw, h / ih)
    nb, nh = iw * schaal, ih * schaal

    c.saveState()
    p = c.beginPath()
    if radius:
        p.roundRect(x, y, b, h, radius)
    else:
        p.rect(x, y, b, h)
    c.clipPath(p, stroke=0)
    c.drawImage(lezer, x - (nb - b) / 2, y - (nh - h) / 2, nb, nh,
                preserveAspectRatio=False, mask="auto")
    c.restoreState()


def _teken_kaart(c, x, y, rij, plaatje, achtergrond):
    if achtergrond:
        _dek_beeld(c, achtergrond, x, y, KAART_B, KAART_H)
    else:
        c.setFillColor(HexColor("#C1440E"))
        c.rect(x, y, KAART_B, KAART_H, stroke=0, fill=1)

    binnen_b = KAART_B - 2 * INSET

    # voorkant
    vy = y + KAART_H - INSET - VOOR_H
    _afgerond(c, x + INSET, vy, binnen_b, VOOR_H, 6 * mm)

    c.setFillColor(HexColor("#444444"))
    c.setFont("Helvetica", 11)
    c.drawRightString(x + INSET + binnen_b - 6 * mm, vy + VOOR_H - 11 * mm, rij.get("les", ""))

    bx = x + INSET + (binnen_b - BEELD_B) / 2
    by = vy + VOOR_H - 9 * mm - BEELD_H
    if plaatje:
        _dek_beeld(c, plaatje, bx, by, BEELD_B, BEELD_H, radius=3 * mm)
    else:
        c.setFillColor(HexColor("#e8e8e8"))
        c.roundRect(bx, by, BEELD_B, BEELD_H, 3 * mm, stroke=0, fill=1)

    fx = x + INSET + 7 * mm
    fy = by - 18 * mm
    vlag(c, "nl", fx, fy, VLAG_B, VLAG_H)

    tekst_x = fx + VLAG_B + 4 * mm
    ruimte = (x + INSET + binnen_b - 6 * mm) - tekst_x
    g = _pas(rij["begrip"], "Helvetica-Bold", 21, ruimte)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", g)
    c.drawString(tekst_x, fy + 3 * mm, rij["begrip"])

    c.setFillColor(HexColor("#222222"))
    ug = 10.5
    regels = _wikkel(rij["uitleg"], "Helvetica-Oblique", ug, binnen_b - 16 * mm)
    while len(regels) > 4 and ug > 7.5:
        ug -= 0.3
        regels = _wikkel(rij["uitleg"], "Helvetica-Oblique", ug, binnen_b - 16 * mm)
    c.setFont("Helvetica-Oblique", ug)
    uy = fy - 10 * mm
    for regel in regels:
        c.drawCentredString(x + INSET + binnen_b / 2, uy, regel)
        uy -= ug * 1.35

    # achterkant
    ay = y + INSET
    _afgerond(c, x + INSET, ay, binnen_b, ACHTER_H, 6 * mm)
    for i, (code, veld) in enumerate([("en", "engels"), ("fy", "fries")]):
        ry = ay + ACHTER_H - (i + 1) * (ACHTER_H / 2) + (ACHTER_H / 2 - VLAG_H) / 2
        vlag(c, code, fx, ry, VLAG_B, VLAG_H)
        g = _pas(rij[veld], "Helvetica-Bold", 19, ruimte)
        c.setFillColor(black)
        c.setFont("Helvetica-Bold", g)
        c.drawString(tekst_x, ry + 3 * mm, rij[veld])


def bouw_pdf(rijen, plaatjes: dict, achtergrond: bytes | None) -> bytes:
    """Bouwt de PDF liggend, twee kaarten per pagina, en geeft hem terug als bytes."""
    buffer = io.BytesIO()
    liggend = (A4[1], A4[0])
    c = pdfcanvas.Canvas(buffer, pagesize=liggend)
    pb, ph = liggend

    marge_x = (pb - 2 * KAART_B) / 3
    y = (ph - KAART_H) / 2

    for i, rij in enumerate(rijen):
        pos = i % 2
        if i and pos == 0:
            c.showPage()
        x = marge_x + pos * (KAART_B + marge_x)
        _teken_kaart(c, x, y, rij, plaatjes.get(rij["begrip"]), achtergrond)

    c.save()
    return buffer.getvalue()
