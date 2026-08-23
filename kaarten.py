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
from reportlab.lib.colors import Color, white, black, HexColor
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.pdfbase import pdfmetrics


# ─────────────────────────────────────────────────────────────────────────────
# MODELLEN
# ─────────────────────────────────────────────────────────────────────────────

MODEL_TEKST = "gemini-2.5-flash"
MODEL_BEELD = "gemini-2.5-flash-image"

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


def _post(model: str, body: dict, api_key: str, timeout: int = 180) -> dict:
    r = requests.post(
        ENDPOINT.format(model=model),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=body,
        timeout=timeout,
    )
    if r.status_code == 429:
        raise _lees_429(r)
    if r.status_code in (400, 403, 404):
        raise ApiFout(
            f"Het model '{model}' werkt niet ({r.status_code}). Waarschijnlijk bestaat "
            f"het niet meer onder deze naam, of is het niet vrijgegeven op dit account. "
            f"Kies links in de zijbalk een ander model."
        )
    if r.status_code != 200:
        raise ApiFout(f"API-fout {r.status_code}: {r.text[:300]}")
    return r.json()


# ─────────────────────────────────────────────────────────────────────────────
# BEGRIPPENLIJST INLEZEN
# ─────────────────────────────────────────────────────────────────────────────

SCHEMA_PROMPT = """\
Hieronder staat de tekst van een begrippenlijst uit een lesmethode voor het basisonderwijs.

Haal hier twee dingen uit:
1. Het thema van het hoofdstuk. Dat staat meestal als kop op de pagina, los van de lessen.
2. Alle begrippen, per les.

Geef uitsluitend JSON terug, zonder toelichting en zonder markdown-backticks, in deze vorm:

{"thema": "...", "begrippen": [{"les": "Les 1", "begrip": "...", "uitleg": "...", "engels": "...", "fries": "...", "fries_onzeker": false}]}

Regels:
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
    return resultaat


# ─────────────────────────────────────────────────────────────────────────────
# BEELDGENERATIE
# ─────────────────────────────────────────────────────────────────────────────

STIJL_BEGRIP = (
    "Eenvoudige, duidelijke kinderboek-illustratie. Eén centraal onderwerp, groot in "
    "beeld. Vriendelijke heldere kleuren, zachte dikke lijnen. Effen lichte achtergrond, "
    "geen decor eromheen. Geen tekst, geen letters, geen cijfers. Vierkante "
    "beeldverhouding. Geschikt voor kinderen van 6 tot 8 jaar."
)


def prompt_begrip(begrip: str, uitleg: str) -> str:
    kern = re.sub(r"^(de|het)\s+", "", begrip)
    return (
        f"Maak een illustratie van het begrip: {kern}.\n"
        f"Betekenis: {uitleg}\n\n{STIJL_BEGRIP}\n"
        f"Houd het simpel en herkenbaar. Bij het woord 'wortel' teken je gewoon een wortel, "
        f"niet een heel tuinlandschap. Toon precies waar het woord over gaat, niet meer."
    )


def prompt_achtergrond(thema: str) -> str:
    return (
        f"Maak een achtergrondillustratie voor lesmateriaal met het thema: {thema}.\n\n"
        f"Sfeervol en kleurrijk, passend bij het thema. Rustige compositie zonder druk "
        f"detail in het midden, want daar komen witte kaarten overheen. Geen tekst, geen "
        f"letters, geen mensen, geen dieren. Staande beeldverhouding. Illustratiestijl, "
        f"geschikt voor kinderen van 6 tot 8 jaar."
    )


def genereer_beeld(prompt: str, api_key: str, pogingen: int = 3) -> bytes:
    """Vraagt één afbeelding op en geeft de ruwe PNG-bytes terug."""
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    laatste = None
    for poging in range(1, pogingen + 1):
        try:
            data = _post(MODEL_BEELD, body, api_key)
        except QuotaFout as e:
            if e.wacht is None:
                raise          # harde limiet: doorproberen heeft geen zin
            if poging == pogingen:
                raise
            time.sleep(min(e.wacht + 2, 30))
            laatste = e
            continue
        except ApiFout:
            raise
        for kandidaat in data.get("candidates", []):
            for deel in kandidaat.get("content", {}).get("parts", []):
                inline = deel.get("inlineData") or deel.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
        laatste = ApiFout("Het antwoord bevatte geen afbeelding.")
        time.sleep(2)
    raise laatste or ApiFout("Onbekende fout bij het genereren.")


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

KAART_B = 88 * mm
KAART_H = 128 * mm
MARGE_X = 12 * mm
MARGE_Y = 12 * mm
VOOR_H = 76 * mm
ACHTER_H = 34 * mm
INSET = 5 * mm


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


def _plaats_beeld(c, blob, x, y, b, h, radius=2 * mm):
    from reportlab.lib.utils import ImageReader
    c.saveState()
    p = c.beginPath()
    p.roundRect(x, y, b, h, radius)
    c.clipPath(p, stroke=0)
    c.drawImage(ImageReader(io.BytesIO(blob)), x, y, b, h,
                preserveAspectRatio=True, anchor="c", mask="auto")
    c.restoreState()


def _teken_kaart(c, x, y, rij, plaatje, achtergrond, snijlijnen):
    if achtergrond:
        c.saveState()
        p = c.beginPath()
        p.rect(x, y, KAART_B, KAART_H)
        c.clipPath(p, stroke=0)
        from reportlab.lib.utils import ImageReader
        c.drawImage(ImageReader(io.BytesIO(achtergrond)), x, y, KAART_B, KAART_H,
                    preserveAspectRatio=True, anchor="c", mask="auto")
        c.restoreState()
    else:
        c.setFillColor(HexColor("#C1440E"))
        c.rect(x, y, KAART_B, KAART_H, stroke=0, fill=1)

    binnen_b = KAART_B - 2 * INSET

    # voorkant
    vy = y + KAART_H - INSET - VOOR_H
    _afgerond(c, x + INSET, vy, binnen_b, VOOR_H)

    c.setFillColor(HexColor("#444444"))
    c.setFont("Helvetica", 8)
    c.drawRightString(x + INSET + binnen_b - 4 * mm, vy + VOOR_H - 8 * mm, rij.get("les", ""))

    beeld_b, beeld_h = 44 * mm, 34 * mm
    bx = x + INSET + (binnen_b - beeld_b) / 2
    by = vy + VOOR_H - 6 * mm - beeld_h
    if plaatje:
        _plaats_beeld(c, plaatje, bx, by, beeld_b, beeld_h)
    else:
        c.setFillColor(HexColor("#e8e8e8"))
        c.roundRect(bx, by, beeld_b, beeld_h, 2 * mm, stroke=0, fill=1)

    vlag_b, vlag_h = 12 * mm, 8 * mm
    fx = x + INSET + 5 * mm
    fy = by - 13 * mm
    vlag(c, "nl", fx, fy, vlag_b, vlag_h)

    tekst_x = fx + vlag_b + 3 * mm
    ruimte = (x + INSET + binnen_b - 4 * mm) - tekst_x
    g = _pas(rij["begrip"], "Helvetica-Bold", 15, ruimte)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", g)
    c.drawString(tekst_x, fy + 2.2 * mm, rij["begrip"])

    c.setFillColor(HexColor("#222222"))
    ug = 7.6
    regels = _wikkel(rij["uitleg"], "Helvetica-Oblique", ug, binnen_b - 12 * mm)
    while len(regels) > 4 and ug > 5.5:
        ug -= 0.3
        regels = _wikkel(rij["uitleg"], "Helvetica-Oblique", ug, binnen_b - 12 * mm)
    c.setFont("Helvetica-Oblique", ug)
    uy = fy - 7 * mm
    for regel in regels:
        c.drawCentredString(x + INSET + binnen_b / 2, uy, regel)
        uy -= ug * 1.35

    # achterkant
    ay = y + INSET
    _afgerond(c, x + INSET, ay, binnen_b, ACHTER_H)
    for i, (code, veld) in enumerate([("en", "engels"), ("fy", "fries")]):
        ry = ay + ACHTER_H - (i + 1) * (ACHTER_H / 2) + (ACHTER_H / 2 - vlag_h) / 2
        vlag(c, code, fx, ry, vlag_b, vlag_h)
        g = _pas(rij[veld], "Helvetica-Bold", 14, ruimte)
        c.setFillColor(black)
        c.setFont("Helvetica-Bold", g)
        c.drawString(tekst_x, ry + 2.2 * mm, rij[veld])

    fold_y = ay + ACHTER_H + (vy - ay - ACHTER_H) / 2
    c.setStrokeColor(Color(1, 1, 1, alpha=0.75))
    c.setLineWidth(0.6)
    c.setDash(2, 2)
    c.line(x + 3 * mm, fold_y, x + KAART_B - 3 * mm, fold_y)
    c.setDash()

    if snijlijnen:
        c.setStrokeColor(HexColor("#999999"))
        c.setLineWidth(0.3)
        c.rect(x, y, KAART_B, KAART_H)


def bouw_pdf(rijen, plaatjes: dict, achtergrond: bytes | None,
             snijlijnen: bool = True) -> bytes:
    """Bouwt de PDF en geeft hem terug als bytes."""
    buffer = io.BytesIO()
    c = pdfcanvas.Canvas(buffer, pagesize=A4)
    pb, ph = A4
    kolommen, rijen_pp = 2, 2
    per_pagina = kolommen * rijen_pp
    tussen_x = (pb - 2 * MARGE_X - kolommen * KAART_B) / max(kolommen - 1, 1)
    tussen_y = (ph - 2 * MARGE_Y - rijen_pp * KAART_H) / max(rijen_pp - 1, 1)

    for i, rij in enumerate(rijen):
        pos = i % per_pagina
        if i and pos == 0:
            c.showPage()
        kol, rj = pos % kolommen, pos // kolommen
        x = MARGE_X + kol * (KAART_B + tussen_x)
        y = ph - MARGE_Y - (rj + 1) * KAART_H - rj * tussen_y
        _teken_kaart(c, x, y, rij, plaatjes.get(rij["begrip"]), achtergrond, snijlijnen)

    c.save()
    return buffer.getvalue()
