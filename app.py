#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py — webformulier voor de woordkaarten.

Starten:   streamlit run app.py
"""

import os
import io
import csv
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
                st.session_state["groep"] = resultaat.get("groep", "") or "groep 5/6"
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

    vak_thema, vak_groep = st.columns([3, 2])
    with vak_thema:
        st.session_state["thema"] = st.text_input(
            "Thema van het hoofdstuk",
            value=st.session_state.get("thema", ""),
            help="Bepaalt de achtergrond van de kaarten.",
        )
    with vak_groep:
        huidige = st.session_state.get("groep", "groep 5/6")
        st.session_state["groep"] = st.selectbox(
            "Voor welke groep?",
            kaarten.GROEPEN,
            index=kaarten.GROEPEN.index(huidige) if huidige in kaarten.GROEPEN else 1,
            help="Bepaalt hoe de afbeeldingen eruit komen te zien: van eenvoudig en "
                 "helder tot realistisch en fotografisch.",
        )
    st.caption(
        {
            "groep 3/4": "Heldere, eenvoudige afbeeldingen met duidelijke vormen.",
            "groep 5/6": "Informatieve afbeeldingen zoals in een leerboek, natuurlijke kleuren.",
            "groep 7/8": "Realistische, fotografische afbeeldingen met veel detail.",
        }[st.session_state["groep"]]
    )

    onzeker = st.session_state.get("onzeker") or []
    if onzeker:
        st.warning(
            "Laat deze Friese vertalingen even nakijken: " + ", ".join(onzeker) + "."
        )

    st.caption(
        "Klopt er iets niet? Klik in een vakje en pas het aan. Onderaan de tabel staat "
        "een lege regel: daar voeg je een eigen begrip toe. Vul dan alle vijf de kolommen "
        "in — de illustratie wordt straks gemaakt op basis van het begrip én de uitleg. "
        "Een rij weghalen doe je door hem links te selecteren en op je delete-toets te drukken."
    )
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

    with st.expander("Eerder gemaakte illustraties hergebruiken"):
        st.caption(
            "Heb je dit hoofdstuk eerder gemaakt, of heeft een collega een pakket? "
            "Upload de zip hier. Illustraties die erin zitten worden overgenomen en "
            "hoeven niet opnieuw gemaakt te worden."
        )
        eerder = st.file_uploader("Een eerder gedownload pakket (zip)", type=["zip"],
                                  key="hergebruik")
        if eerder and st.button("Illustraties overnemen"):
            overgenomen = 0
            bestaand = st.session_state.get("plaatjes", {})
            try:
                with zipfile.ZipFile(eerder) as z:
                    namen = {n.rsplit("/", 1)[-1].rsplit(".", 1)[0]: n
                             for n in z.namelist() if n.lower().endswith(".png")}
                    if "_achtergrond" in namen:
                        st.session_state["achtergrond"] = z.read(namen.pop("_achtergrond"))
                    for r in tabel.fillna("").to_dict("records"):
                        begrip = str(r.get("begrip", "")).strip()
                        if not begrip or begrip in bestaand:
                            continue
                        veilig = "".join(t if t.isalnum() else "-" for t in begrip).strip("-")
                        if veilig in namen:
                            bestaand[begrip] = z.read(namen[veilig])
                            overgenomen += 1
                st.session_state["plaatjes"] = bestaand
                st.success(f"{overgenomen} illustratie(s) overgenomen. Die worden niet opnieuw gemaakt.")
            except zipfile.BadZipFile:
                st.error("Dit is geen geldig zip-bestand.")

    beeld_mogelijk = st.session_state.get("beeld_mogelijk", True)
    met_beeld = st.toggle(
        "Met illustraties",
        value=beeld_mogelijk,
        disabled=not beeld_mogelijk,
        help="Uit: sneller en gratis, maar met lege vakjes."
        if beeld_mogelijk else "Dit account heeft geen beeldmodel beschikbaar.",
    )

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
                        kaarten.prompt_achtergrond(st.session_state["thema"],
                                                   st.session_state["groep"]), sleutel
                    )
                    st.session_state["achtergrond"] = achtergrond
                except kaarten.QuotaFout as e:
                    geblokkeerd = str(e)
                except kaarten.ApiFout as e:
                    st.warning(f"De achtergrond lukte niet: {e}")

            if not geblokkeerd:
                op_rij = 0
                for i, rij in enumerate(rijen, start=1):
                    begrip = rij["begrip"]
                    balk.progress(i / totaal, f"Illustratie {i} van {len(rijen)}: {begrip}")
                    if begrip in plaatjes:
                        continue
                    try:
                        plaatjes[begrip] = kaarten.genereer_beeld(
                            kaarten.prompt_begrip(begrip, rij.get("uitleg", ""),
                                                  st.session_state["groep"]), sleutel
                        )
                        op_rij = 0
                    except kaarten.QuotaFout as e:
                        geblokkeerd = str(e)
                        break
                    except kaarten.DrukFout as e:
                        op_rij += 1
                        mislukt.append(begrip)
                        if op_rij >= 3:
                            geblokkeerd = str(e)
                            break
                    except kaarten.ApiFout as e:
                        mislukt.append(f"{begrip} ({e})")

            st.session_state["plaatjes"] = plaatjes
            balk.empty()

            if geblokkeerd:
                st.error(geblokkeerd)
                st.info(
                    "Wat al gelukt is blijft bewaard. Klik straks opnieuw op *Maak de "
                    "kaarten* — dan worden alleen de ontbrekende illustraties gemaakt, "
                    "dus je betaalt niets dubbel."
                )

        st.session_state["pdf"] = kaarten.bouw_pdf(rijen, plaatjes, achtergrond)
        st.session_state["rijen"] = rijen

        if mislukt:
            st.warning("Deze illustraties lukten niet: " + "; ".join(mislukt))
        st.success(f"{len(rijen)} kaarten gemaakt.")


# ── stap 4: bijsturen en downloaden ─────────────────────────────────────────

def herbouw_pdf():
    """Bouwt de PDF opnieuw met de huidige plaatjes."""
    if st.session_state.get("rijen"):
        st.session_state["pdf"] = kaarten.bouw_pdf(
            st.session_state["rijen"],
            st.session_state.get("plaatjes", {}),
            st.session_state.get("achtergrond"),
        )


if st.session_state.get("pdf"):
    plaatjes = st.session_state.get("plaatjes") or {}

    # ── bijsturen ───────────────────────────────────────────────────────────
    if plaatjes:
        st.subheader("4. Illustraties bijsturen")
        st.caption(
            "Niet tevreden over een plaatje? Zeg hieronder wat er anders moet. "
            "De rest blijft ongemoeid."
        )

        kolommen = st.columns(5)
        for i, (begrip, blob) in enumerate(plaatjes.items()):
            with kolommen[i % 5]:
                st.image(blob, caption=begrip, use_container_width=True)

        keuze = st.selectbox("Welke illustratie?", sorted(plaatjes.keys()))
        wens = st.text_area(
            "Wat moet er anders?",
            placeholder="Bijvoorbeeld: maak de wortel oranjer en haal het groen weg. "
                        "Of: laat alleen één dier zien in plaats van twee.",
            height=80,
            key="wens",
        )

        knop1, knop2 = st.columns(2)

        with knop1:
            if st.button("Pas deze illustratie aan", use_container_width=True):
                if not wens.strip():
                    st.warning("Schrijf eerst op wat er anders moet.")
                else:
                    with st.spinner("Bezig met aanpassen…"):
                        try:
                            st.session_state["plaatjes"][keuze] = kaarten.bewerk_beeld(
                                plaatjes[keuze], wens, sleutel, st.session_state.get("groep", "groep 5/6")
                            )
                            herbouw_pdf()
                            st.success(f"'{keuze}' is aangepast.")
                        except kaarten.ApiFout as e:
                            st.error(str(e))

        with knop2:
            if st.button("Maak helemaal opnieuw", use_container_width=True):
                rij = next((r for r in st.session_state.get("rijen", [])
                            if r["begrip"] == keuze), None)
                with st.spinner("Bezig met maken…"):
                    try:
                        st.session_state["plaatjes"][keuze] = kaarten.genereer_beeld_extra(
                            keuze, (rij or {}).get("uitleg", ""), wens, sleutel,
                            st.session_state.get("groep", "groep 5/6")
                        )
                        herbouw_pdf()
                        st.success(f"'{keuze}' is opnieuw gemaakt.")
                    except kaarten.ApiFout as e:
                        st.error(str(e))

        with st.expander("De achtergrond aanpassen"):
            achtergrond_wens = st.text_input(
                "Wat moet er anders aan de achtergrond?",
                placeholder="Bijvoorbeeld: donkerder, en meer rotsen aan de onderkant.",
            )
            if st.button("Nieuwe achtergrond maken"):
                with st.spinner("Bezig…"):
                    try:
                        basis = kaarten.prompt_achtergrond(st.session_state.get("thema", ""),
                                                          st.session_state.get("groep", "groep 5/6"))
                        if achtergrond_wens.strip():
                            basis += f"\n\nExtra aanwijzing: {achtergrond_wens.strip()}"
                        st.session_state["achtergrond"] = kaarten.genereer_beeld(basis, sleutel)
                        herbouw_pdf()
                        st.success("Nieuwe achtergrond gemaakt.")
                    except kaarten.ApiFout as e:
                        st.error(str(e))

    # ── downloaden ──────────────────────────────────────────────────────────
    st.subheader("5. Downloaden")

    naam = (st.session_state.get("thema") or "woordkaarten").lower()
    naam = "".join(t if t.isalnum() else "-" for t in naam).strip("-") or "woordkaarten"

    kolom_a, kolom_b = st.columns(2)

    with kolom_a:
        st.download_button(
            "PDF om te printen",
            data=st.session_state["pdf"],
            file_name=f"{naam}.pdf",
            mime="application/pdf",
            type="primary",
            use_container_width=True,
        )

    with kolom_b:
        pakket = io.BytesIO()
        with zipfile.ZipFile(pakket, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"{naam}.pdf", st.session_state["pdf"])

            for begrip, blob in plaatjes.items():
                veilig = "".join(t if t.isalnum() else "-" for t in begrip).strip("-")
                z.writestr(f"illustraties/{veilig}.png", blob)

            if st.session_state.get("achtergrond"):
                z.writestr("illustraties/_achtergrond.png", st.session_state["achtergrond"])

            regels = st.session_state.get("rijen", [])
            if regels:
                uit = io.StringIO()
                schrijver = csv.writer(uit, quoting=csv.QUOTE_ALL)
                schrijver.writerow(["Les", "Begrip", "Uitleg", "Engels", "Fries", "Afbeelding"])
                for r in regels:
                    veilig = "".join(t if t.isalnum() else "-" for t in r["begrip"]).strip("-")
                    schrijver.writerow([
                        r.get("les", ""), r["begrip"], r.get("uitleg", ""),
                        r.get("engels", ""), r.get("fries", ""), f"{veilig}.png",
                    ])
                z.writestr("begrippen.csv", "\ufeff" + uit.getvalue())

            z.writestr("LEESMIJ.txt", (
                f"Woordkaarten — {st.session_state.get('thema', '')}\n"
                f"{'=' * 60}\n\n"
                f"IN CANVA OPENEN\n"
                f"Ga naar canva.com, klik rechtsboven op 'Een ontwerp maken' en kies\n"
                f"'Bestand importeren'. Selecteer {naam}.pdf. Canva bouwt elke pagina om\n"
                f"tot een bewerkbaar ontwerp: de teksten worden gewone tekstvakken en de\n"
                f"illustraties losse elementen die je kunt verplaatsen of vervangen.\n\n"
                f"BULK CREATE\n"
                f"Wil je liever je eigen Canva-sjabloon gebruiken: begrippen.csv is klaar\n"
                f"voor Bulk Create. De kolom 'Afbeelding' vertelt welk bestand uit de map\n"
                f"illustraties bij welke rij hoort.\n\n"
                f"MAP ILLUSTRATIES\n"
                f"Alle plaatjes los, plus de achtergrond. Sleep de hele map in één keer\n"
                f"naar je Canva-uploads.\n"
            ))

        st.download_button(
            "Compleet pakket (zip)",
            data=pakket.getvalue(),
            file_name=f"{naam}-pakket.zip",
            mime="application/zip",
            use_container_width=True,
            help="PDF, alle losse illustraties en een CSV — om in Canva te importeren "
                 "of te bewaren als dossier.",
        )

    st.caption(
        "Het PDF-bestand kun je rechtstreeks in Canva openen via *Een ontwerp maken → "
        "Bestand importeren*. Canva zet elke pagina om in een bewerkbaar ontwerp."
    )
