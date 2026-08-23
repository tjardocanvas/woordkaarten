# Woordkaarten

Een leerkracht uploadt de begrippenlijst van een hoofdstuk en krijgt een print-klare PDF
terug: één kaart per begrip, met illustratie, uitleg en de Engelse en Friese vertaling.

## Bestanden

| Bestand | Wat het doet |
|---|---|
| `app.py` | Het webformulier dat de leerkracht ziet |
| `kaarten.py` | De motor: inlezen, plaatjes maken, PDF opmaken |
| `requirements.txt` | De benodigde pakketten |
| `vlaggen/` | Optioneel: `nl.png`, `en.png`, `fy.png` |

## Online zetten

1. Zet deze map in een GitHub-repository. **Zet de API-sleutel er niet in.**
2. Ga naar share.streamlit.io, log in met GitHub en kies de repo.
3. Bij *Advanced settings → Secrets* zet je:

   ```
   GEMINI_API_KEY = "jouw_sleutel"
   ```

4. Deploy. Je krijgt een link die je kunt doorsturen.

Zet de app op **private** als je wilt dat alleen collega's erbij kunnen. De sleutel blijft
op de server; niemand die de link opent kan erbij.

## Lokaal draaien

```bash
pip install -r requirements.txt
export GEMINI_API_KEY="jouw_sleutel"     # Windows: set GEMINI_API_KEY=...
streamlit run app.py
```

## Wat de leerkracht doet

1. Begrippenlijst als PDF uploaden, op *Lees de lijst in* klikken.
2. De tabel nalopen. Alles is aanpasbaar; rijen toevoegen of weghalen kan ook.
   Twijfelt het model aan een Friese vertaling, dan staat dat er als waarschuwing bij.
3. Op *Maak de kaarten* klikken en wachten. Reken op een minuut of twee.
4. PDF downloaden. Printen, uitknippen langs de grijze lijn, vouwen op de stippellijn.

Illustraties die tegenvallen kunnen per stuk opnieuw, onder *De illustraties bekijken*.
De rest blijft staan, dus dat kost niets extra.

## Kosten

Het inlezen van de begrippenlijst gebruikt een tekstmodel en valt onder de gratis tier.
De illustraties zijn betaald: reken op een paar dubbeltjes per hoofdstuk. Zet *Met
illustraties* uit voor een gratis proefdruk met lege vakjes.

## Onderhoud

In `kaarten.py` staan bovenin twee modelnamen:

```python
MODEL_TEKST = "gemini-2.5-flash"
MODEL_BEELD = "gemini-2.5-flash-image"
```

Google wisselt beeldmodellen regelmatig; `gemini-2.5-flash-image` heeft een
afloopdatum in oktober 2026. Krijgt de app een foutmelding dat het model niet bestaat
of niet is vrijgegeven, kijk dan op ai.google.dev/gemini-api/docs/pricing welk model
actueel is en pas die regel aan.

Wil je andere kaartafmetingen of een andere indeling: de maten staan onder
`PDF-OPMAAK` in `kaarten.py`.
