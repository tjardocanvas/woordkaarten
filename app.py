#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py — webformulier voor de woordkaarten.

Starten:   streamlit run app.py
"""

import os
import io
import zipfile

import pandas as pd
import streamlit as st

import kaarten


st.set_page_config(page_title="Woordkaarten maken", page_icon="🃏", layout="centered")


def api_key() -> str:
    try:
        if "GEMINI_API_KEY" in st.secrets:
            return st.secrets["GEMINI_API_KEY"]
    except Exception:
        pass
    return os.environ.get("GEMINI_API_KEY", "")


KOLOMMEN = ["les", "begrip", "uitleg", "engels", "fries"]


@st.cache_data(show_spinner=False, ttl=3600)
def zoek_modellen(sleutel: str):
    return kaarten.lijst_modellen(sleutel)


def kies_modellen(sleutel: str) -> bool:
    """Zoekt uit welke modellen dit account mag gebruiken en zet ze klaar.
    Geeft False terug als er iets mis is."""
    try:
        modellen = zoek_modellen(sleutel)
    except kaarten.ApiFout as e:
        st.sidebar.error(str(e))
        return False

    if not modellen:
        st.sidebar.error("Dit account heeft geen bruikbare modellen.")
        return False

    tekstopties = sorted(m["naam"] for m in modellen
                         if "image" not in m["naam"] and "embedding" not in m["naam"])
    beeldopties = sorted(m["naam"] for m in modellen if "image" in m["naam"])

    st.sidebar.subheader("Modellen")
    st.sidebar.caption(
        "Automatisch gekozen uit wat jouw account mag gebruiken. Meestal hoef je hier niets aan te doen."
    )

    standaard_tekst = kaarten.kies_tekstmodel(modellen)
    kaarten.MODEL_TEKST = st.sidebar.selectbox(
        "Voor het inlezen van de lijst",
        tekstopties,
        index=tekstopties.index(standaard_tekst) if standaard_tekst in tekstopties else 0,
    )

    if beeldopties:
        standaard_beeld = kaarten.kies_beeldmodel(modellen)
        kaarten.MODEL_BEELD = st.sidebar.selectbox(
            "Voor de illustraties",
            beeldopties,
            index=beeldopties.index(standaard_beeld) if standaard_beeld in beeldopties else 0,
        )
        st.session_state["beeld_mogelijk"] = True
    else:
        st.session_state["beeld_mogelijk"] = False
        st.sidebar.info(
            "Dit account heeft geen beeldmodel. Je kunt wel kaarten maken, maar zonder "
            "illustraties. Zet in Google AI Studio betaald tegoed klaar om beeld vrij te geven."
        )

    if st.sidebar.button("Opnieuw zoeken"):
        zoek_modellen.clear()
        st.rerun()

    return True


def leeg_geheugen(*sleutels):
    for s in sleutels:
        st.session_state.pop(s, None)


# ─────────────────────────────────────────────────────────────────────────────

st.title("Woordkaarten maken")
st.caption(
    "Upload de begrippenlijst van het hoofdstuk. Je krijgt een PDF terug met een "
    "kaart per begrip, klaar om te printen, uit te knippen en te vouwen."
)

sleutel = api_key()
if not sleutel:
    st.error(
        "Er is geen API-sleutel ingesteld. Zet `GEMINI_API_KEY` in de secrets van deze "
        "app (of als omgevingsvariabele wanneer je lokaal draait)."
    )
    st.stop()

with st.spinner("Verbinding maken…"):
    if not kies_modellen(sleutel):
        st.error(
            "Er kon geen verbinding worden gemaakt met de API. Kijk in de zijbalk links "
            "wat er misgaat."
        )
        st.stop()


# ── stap 1: begrippenlijst inlezen ──────────────────────────────────────────

st.subheader("1. Begrippenlijst")

bestand = st.file_uploader(
    "De begrippenlijst als PDF",
    type=["pdf"],
    help="De pdf uit de lesmethode. Het thema en alle begrippen worden er automatisch uitgehaald.",
)

if bestand and st.button("Lees de lijst in", type="primary"):
    leeg_geheugen("pdf", "plaatjes", "achtergrond")
    with st.spinner("Bezig met lezen…"):
        try:
            tekst = kaarten.tekst_uit_pdf(bestand)
            if len(tekst) < 50:
                st.error(
                    "Er zit nauwelijks tekst in deze pdf. Waarschijnlijk is het een scan. "
                    "Vul de tabel hieronder dan met de hand in."
                )
            else:
                resultaat = kaarten.lees_begrippenlijst(tekst, sleutel)
                st.session_state["thema"] = resultaat.get("thema", "")
                st.session_state["tabel"] = pd.DataFrame(
                    [{k: b.get(k, "") for k in KOLOMMEN} for b in resultaat["begrippen"]]
                )
                onzeker = [b["begrip"] for b in resultaat["begrippen"] if b.get("fries_onzeker")]
                st.session_state["onzeker"] = onzeker
        except kaarten.ApiFout as e:
            st.error(str(e))


# ── stap 2: controleren en bijwerken ────────────────────────────────────────

if "tabel" in st.session_state:
    st.subheader("2. Controleren")

    st.session_state["thema"] = st.text_input(
        "Thema van het hoofdstuk",
        value=st.session_state.get("thema", ""),
        help="Bepaalt de achtergrond van de kaarten.",
    )

    onzeker = st.session_state.get("onzeker") or []
    if onzeker:
        st.warning(
            "Laat deze Friese vertalingen even nakijken: " + ", ".join(onzeker) + "."
        )

    st.caption("Klopt er iets niet? Klik in een vakje en pas het aan.")
    tabel = st.data_editor(
        st.session_state["tabel"],
        num_rows="dynamic",
        use_container_width=True,
        column_config={
            "les": st.column_config.TextColumn("Les", width="small"),
            "begrip": st.column_config.TextColumn("Begrip", width="medium"),
            "uitleg": st.column_config.TextColumn("Uitleg", width="large"),
            "engels": st.column_config.TextColumn("Engels", width="medium"),
            "fries": st.column_config.TextColumn("Fries", width="medium"),
        },
        key="editor",
    )
    st.session_state["tabel"] = tabel

    # ── stap 3: kaarten maken ───────────────────────────────────────────────

    st.subheader("3. Kaarten maken")

    kolom1, kolom2 = st.columns(2)
    beeld_mogelijk = st.session_state.get("beeld_mogelijk", True)
    with kolom1:
        met_beeld = st.toggle(
            "Met illustraties",
            value=beeld_mogelijk,
            disabled=not beeld_mogelijk,
            help="Uit: sneller en gratis, maar met lege vakjes."
            if beeld_mogelijk else "Dit account heeft geen beeldmodel beschikbaar.",
        )
    with kolom2:
        snijlijnen = st.toggle("Snijlijnen tonen", value=True)

    if st.button("Maak de kaarten", type="primary"):
        rijen = tabel.fillna("").to_dict("records")
        rijen = [r for r in rijen if str(r.get("begrip", "")).strip()]

        if not rijen:
            st.error("De tabel is leeg.")
            st.stop()

        plaatjes = st.session_state.get("plaatjes", {})
        achtergrond = st.session_state.get("achtergrond")
        mislukt = []

        if met_beeld:
            balk = st.progress(0.0, "Achtergrond maken…")
            totaal = len(rijen) + 1
            geblokkeerd = None

            if not achtergrond and st.session_state.get("thema"):
                try:
                    achtergrond = kaarten.genereer_beeld(
                        kaarten.prompt_achtergrond(st.session_state["thema"]), sleutel
                    )
                    st.session_state["achtergrond"] = achtergrond
                except kaarten.QuotaFout as e:
                    geblokkeerd = str(e)
                except kaarten.ApiFout as e:
                    st.warning(f"De achtergrond lukte niet: {e}")

            if not geblokkeerd:
                for i, rij in enumerate(rijen, start=1):
                    begrip = rij["begrip"]
                    balk.progress(i / totaal, f"Illustratie {i} van {len(rijen)}: {begrip}")
                    if begrip in plaatjes:
                        continue
                    try:
                        plaatjes[begrip] = kaarten.genereer_beeld(
                            kaarten.prompt_begrip(begrip, rij.get("uitleg", "")), sleutel
                        )
                    except kaarten.QuotaFout as e:
                        geblokkeerd = str(e)
                        break
                    except kaarten.ApiFout as e:
                        mislukt.append(f"{begrip} ({e})")

            st.session_state["plaatjes"] = plaatjes
            balk.empty()

            if geblokkeerd:
                st.error(geblokkeerd)
                st.info(
                    "De kaarten hieronder zijn wel gemaakt, met lege vakjes waar de "
                    "illustraties komen. Zodra beeldgeneratie werkt kun je ze opnieuw "
                    "maken; de tabel blijft staan."
                )

        pdf = kaarten.bouw_pdf(rijen, plaatjes, achtergrond, snijlijnen)
        st.session_state["pdf"] = pdf

        if mislukt:
            st.warning("Deze illustraties lukten niet: " + "; ".join(mislukt))
        st.success(f"{len(rijen)} kaarten gemaakt.")


# ── stap 4: downloaden ──────────────────────────────────────────────────────

if st.session_state.get("pdf"):
    st.subheader("4. Downloaden")

    naam = (st.session_state.get("thema") or "woordkaarten").lower()
    naam = "".join(t if t.isalnum() else "-" for t in naam).strip("-") or "woordkaarten"

    st.download_button(
        "Download de PDF",
        data=st.session_state["pdf"],
        file_name=f"{naam}.pdf",
        mime="application/pdf",
        type="primary",
    )

    plaatjes = st.session_state.get("plaatjes") or {}
    if plaatjes:
        with st.expander(f"De {len(plaatjes)} illustraties bekijken"):
            st.caption(
                "Vink aan wat je opnieuw wilt laten maken. De rest blijft staan, "
                "dus dat kost niets extra."
            )
            opnieuw = []
            kolommen = st.columns(4)
            for i, (begrip, blob) in enumerate(plaatjes.items()):
                with kolommen[i % 4]:
                    st.image(blob, caption=begrip, use_container_width=True)
                    if st.checkbox("opnieuw", key=f"herkans-{begrip}"):
                        opnieuw.append(begrip)

            if opnieuw and st.button(f"Maak {len(opnieuw)} illustratie(s) opnieuw"):
                for begrip in opnieuw:
                    st.session_state["plaatjes"].pop(begrip, None)
                    st.session_state.pop(f"herkans-{begrip}", None)
                st.session_state.pop("pdf", None)
                st.rerun()

            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, "w") as z:
                for begrip, blob in plaatjes.items():
                    veilig = "".join(t if t.isalnum() else "-" for t in begrip).strip("-")
                    z.writestr(f"{veilig}.png", blob)
            st.download_button(
                "Download de losse illustraties (zip)",
                data=zip_buffer.getvalue(),
                file_name=f"{naam}-illustraties.zip",
                mime="application/zip",
            )
